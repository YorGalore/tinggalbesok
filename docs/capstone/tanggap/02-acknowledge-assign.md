# Plan 02 — Acknowledge + Assign

**Status: Belum** · **Skema: tidak** · **Pemilik: Arnold**

Implement fungsi `acknowledge_alert()` dan `assign_alert()` dengan guard lengkap, row lock, tenant check, RBAC, dan race condition test.

---

## Prasyarat

Plan 01 merged. Checklist:
- [x] Migrasi Alert + AlertTransition landing
- [x] Service skeleton ada di `services.py`
- [x] Baseline 901 tes hijau

---

## Yang Harus Dikerjakan

### Hari 1: Acknowledge

**File:** `apps/analytics/services.py`

**Implementasi:**

```python
@transaction.atomic
def acknowledge_alert(alert_id: int, actor: User, note: str = "") -> Alert:
    """FR-LC-004: NEW → ACKNOWLEDGED.
    
    Guard:
    - Status MUST = NEW
    - Actor MUST punya hak (ANALYST atau COORDINATOR)
    - Tenant MUST sama
    
    Returns:
        Alert dengan status ACKNOWLEDGED
        
    Raises:
        Alert.DoesNotExist: Alert tidak ditemukan (atau beda tenant → 404)
        InvalidTransitionError: Status bukan NEW
        PermissionDenied: Actor bukan ANALYST/COORDINATOR
    """
    # 1. Lock + filter tenant
    alert = (
        Alert.objects
        .select_for_update()  # FR-AS-005: row lock
        .select_related('project')
        .get(
            pk=alert_id,
            project=get_active_project_for_user(actor),  # FR-SEC-001
        )
    )
    
    # 2. RBAC check
    if not has_role(actor, ['ANALYST', 'COORDINATOR']):
        raise PermissionDenied("Hanya analis atau koordinator yang bisa acknowledge")
    
    # 3. Guard state
    if alert.status != Alert.STATUS_NEW:
        raise InvalidTransitionError(alert.status, "acknowledge")
    
    # 4. Transisi
    from_status = alert.status
    alert.status = Alert.STATUS_ACKNOWLEDGED
    alert.status_changed_at = timezone.now()
    alert.save(update_fields=['status', 'status_changed_at'])
    
    # 5. Audit log (FR-AU-001, FR-AU-002: atomik)
    AlertTransition.objects.create(
        alert=alert,
        action=AlertTransition.ACTION_ACKNOWLEDGE,
        from_status=from_status,
        to_status=alert.status,
        actor=actor,
        note=note,
    )
    
    # 6. Log structured
    logger.info(
        "Alert acknowledged",
        extra={
            "alert_id": alert.id,
            "from_status": from_status,
            "to_status": alert.status,
            "actor": actor.username,
        }
    )
    
    return alert
```

**Helper baru:** `apps/core/utils.py`

```python
def get_active_project_for_user(user):
    """FR-SEC-001: Tenant isolation helper."""
    # Implementasi sudah ada di context.py, wrapper saja
    from apps.core.context import get_active_project
    # Fallback: pakai project dari profile
    return user.analystprofile.project

def has_role(user, roles):
    """FR-SEC-002: RBAC helper."""
    if not hasattr(user, 'analystprofile'):
        return False
    return user.analystprofile.role in roles
```

---

### Hari 2: Assign dengan Guard Lengkap

**File:** `apps/analytics/services.py`

```python
@transaction.atomic
def assign_alert(alert_id: int, actor: User, assignee: User, note: str = "") -> Alert:
    """FR-AS-001: ACKNOWLEDGED/REOPENED → ASSIGNED.
    
    Guard:
    - Status MUST = ACKNOWLEDGED atau REOPENED
    - Assignee MUST aktif, role ANALYST, project sama
    - Analis hanya bisa assign ke diri sendiri (FR-AS-002)
    - Coordinator bisa assign ke analis mana pun
    
    Returns:
        Alert dengan status ASSIGNED, assignee terisi
        
    Raises:
        InvalidTransitionError: Status bukan ACK/REOPENED
        InvalidAssigneeError: Assignee tidak valid
        PermissionDenied: Analis assign ke orang lain
    """
    # 1. Lock + filter tenant
    alert = (
        Alert.objects
        .select_for_update()
        .select_related('project')
        .get(pk=alert_id, project=get_active_project_for_user(actor))
    )
    
    # 2. RBAC check
    if not has_role(actor, ['ANALYST', 'COORDINATOR']):
        raise PermissionDenied("Hanya analis atau koordinator")
    
    # 3. Guard state
    if alert.status not in [Alert.STATUS_ACKNOWLEDGED, Alert.STATUS_REOPENED]:
        raise InvalidTransitionError(alert.status, "assign")
    
    # 4. Validate assignee (FR-AS-003)
    if not assignee.is_active:
        raise InvalidAssigneeError("Pengguna tidak aktif")
    
    if not hasattr(assignee, 'analystprofile'):
        raise InvalidAssigneeError("Bukan analis")
    
    if assignee.analystprofile.role not in ['ANALYST', 'COORDINATOR']:
        raise InvalidAssigneeError("Harus berperan analis")
    
    if assignee.analystprofile.project != alert.project:
        raise InvalidAssigneeError("Beda project")
    
    # 5. Guard self-assign (FR-AS-002)
    actor_role = actor.analystprofile.role
    if actor_role == 'ANALYST' and assignee != actor:
        raise PermissionDenied("Analis hanya bisa menugaskan ke diri sendiri")
    
    # 6. Transisi
    from_status = alert.status
    assignee_from = alert.assignee
    
    alert.status = Alert.STATUS_ASSIGNED
    alert.assignee = assignee
    alert.status_changed_at = timezone.now()
    alert.save(update_fields=['status', 'assignee', 'status_changed_at'])
    
    # 7. Audit log
    AlertTransition.objects.create(
        alert=alert,
        action=AlertTransition.ACTION_ASSIGN,
        from_status=from_status,
        to_status=alert.status,
        actor=actor,
        assignee_from=assignee_from,
        assignee_to=assignee,
        note=note,
    )
    
    # 8. Outbox notifikasi (stub dulu, Plan 05 implement)
    # _create_notification_outbox('ALERT_ASSIGNED', alert, assignee)
    
    logger.info(
        "Alert assigned",
        extra={
            "alert_id": alert.id,
            "assignee": assignee.username,
            "actor": actor.username,
        }
    )
    
    return alert


@transaction.atomic
def reassign_alert(alert_id: int, actor: User, new_assignee: User, note: str = "") -> Alert:
    """FR-AS-006: ASSIGNED → ASSIGNED (ganti pemilik).
    
    Hanya COORDINATOR yang bisa reassign.
    """
    # Lock + tenant
    alert = (
        Alert.objects
        .select_for_update()
        .select_related('project')
        .get(pk=alert_id, project=get_active_project_for_user(actor))
    )
    
    # RBAC: hanya coordinator
    if not has_role(actor, ['COORDINATOR']):
        raise PermissionDenied("Hanya koordinator yang bisa reassign")
    
    # Guard state
    if alert.status != Alert.STATUS_ASSIGNED:
        raise InvalidTransitionError(alert.status, "reassign")
    
    # Guard: assignee baru ≠ lama
    if new_assignee == alert.assignee:
        raise InvalidAssigneeError("Assignee baru sama dengan yang lama")
    
    # Validate assignee (sama dengan assign)
    if not new_assignee.is_active:
        raise InvalidAssigneeError("Pengguna tidak aktif")
    if not has_role(new_assignee, ['ANALYST', 'COORDINATOR']):
        raise InvalidAssigneeError("Harus berperan analis")
    if new_assignee.analystprofile.project != alert.project:
        raise InvalidAssigneeError("Beda project")
    
    # Transisi
    old_assignee = alert.assignee
    alert.assignee = new_assignee
    alert.status_changed_at = timezone.now()
    alert.save(update_fields=['assignee', 'status_changed_at'])
    
    # Audit
    AlertTransition.objects.create(
        alert=alert,
        action=AlertTransition.ACTION_REASSIGN,
        from_status=alert.status,
        to_status=alert.status,  # Status tidak berubah
        actor=actor,
        assignee_from=old_assignee,
        assignee_to=new_assignee,
        note=note,
    )
    
    # Outbox notifikasi
    # _create_notification_outbox('ALERT_ASSIGNED', alert, new_assignee)
    
    return alert
```

---

### Hari 3: Test TDD Lengkap + Race Condition

**File:** `apps/analytics/tests/test_alert_lifecycle.py` (extend)

```python
class AcknowledgeTestCase(TestCase):
    """Test acknowledge_alert()."""
    
    def test_FR_LC_004_acknowledge_success(self):
        """FR-LC-004: NEW → ACKNOWLEDGED dengan audit."""
        from apps.analytics.services import acknowledge_alert
        
        # Given
        alert = self._create_alert(status=Alert.STATUS_NEW)
        
        # When
        result = acknowledge_alert(alert.id, self.analyst, note="Sedang diperiksa")
        
        # Then
        self.assertEqual(result.status, Alert.STATUS_ACKNOWLEDGED)
        self.assertIsNotNone(result.status_changed_at)
        
        # Audit log
        trans = AlertTransition.objects.get(alert=alert)
        self.assertEqual(trans.action, AlertTransition.ACTION_ACKNOWLEDGE)
        self.assertEqual(trans.from_status, Alert.STATUS_NEW)
        self.assertEqual(trans.to_status, Alert.STATUS_ACKNOWLEDGED)
        self.assertEqual(trans.actor, self.analyst)
        self.assertEqual(trans.note, "Sedang diperiksa")
    
    def test_FR_LC_003_acknowledge_from_assigned_rejected(self):
        """FR-LC-003: ASSIGNED → acknowledge ditolak."""
        from apps.analytics.services import acknowledge_alert
        from apps.analytics.exceptions import InvalidTransitionError
        
        alert = self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst)
        
        with self.assertRaises(InvalidTransitionError):
            acknowledge_alert(alert.id, self.analyst)
        
        # Status tidak berubah
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ASSIGNED)
        
        # Tidak ada audit baru
        self.assertEqual(AlertTransition.objects.filter(alert=alert).count(), 0)
    
    def test_FR_SEC_001_acknowledge_different_tenant_404(self):
        """FR-SEC-001: Alert tenant lain → DoesNotExist (404)."""
        from apps.analytics.services import acknowledge_alert
        
        # Setup: alert di project lain
        other_project = Project.objects.create(tenant=self.tenant, name="Other")
        alert = self._create_alert(project=other_project, status=Alert.STATUS_NEW)
        
        # Analyst di project berbeda
        with self.assertRaises(Alert.DoesNotExist):
            acknowledge_alert(alert.id, self.analyst)  # project-nya beda
    
    def test_FR_SEC_002_acknowledge_viewer_forbidden(self):
        """FR-SEC-002: VIEWER tidak bisa acknowledge."""
        from apps.analytics.services import acknowledge_alert
        from django.core.exceptions import PermissionDenied
        
        viewer = self._create_user(role='VIEWER')
        alert = self._create_alert(status=Alert.STATUS_NEW)
        
        with self.assertRaises(PermissionDenied):
            acknowledge_alert(alert.id, viewer)


class AssignTestCase(TestCase):
    """Test assign_alert()."""
    
    def test_FR_AS_001_assign_self_success(self):
        """FR-AS-001: Analis assign ke diri sendiri."""
        from apps.analytics.services import assign_alert
        
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        
        result = assign_alert(alert.id, self.analyst, self.analyst, note="Saya tangani")
        
        self.assertEqual(result.status, Alert.STATUS_ASSIGNED)
        self.assertEqual(result.assignee, self.analyst)
        
        # Audit
        trans = AlertTransition.objects.get(alert=alert)
        self.assertEqual(trans.assignee_to, self.analyst)
        self.assertIsNone(trans.assignee_from)
    
    def test_FR_AS_002_analyst_assign_other_forbidden(self):
        """FR-AS-002: Analis tidak bisa assign ke analis lain."""
        from apps.analytics.services import assign_alert
        from django.core.exceptions import PermissionDenied
        
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        other_analyst = self._create_user(username="other", role='ANALYST')
        
        with self.assertRaises(PermissionDenied, msg="hanya diri sendiri"):
            assign_alert(alert.id, self.analyst, other_analyst)
    
    def test_FR_AS_002_coordinator_assign_other_allowed(self):
        """FR-AS-002: Koordinator bisa assign ke analis mana pun."""
        from apps.analytics.services import assign_alert
        
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        
        result = assign_alert(alert.id, self.coordinator, self.analyst)
        
        self.assertEqual(result.assignee, self.analyst)
    
    def test_FR_AS_003_inactive_assignee_rejected(self):
        """FR-AS-003: Assignee nonaktif ditolak."""
        from apps.analytics.services import assign_alert
        from apps.analytics.exceptions import InvalidAssigneeError
        
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        inactive = self._create_user(username="inactive", is_active=False)
        
        with self.assertRaises(InvalidAssigneeError, msg="tidak aktif"):
            assign_alert(alert.id, self.coordinator, inactive)
    
    def test_FR_AS_003_different_project_assignee_rejected(self):
        """FR-AS-003: Assignee beda project ditolak."""
        from apps.analytics.services import assign_alert
        from apps.analytics.exceptions import InvalidAssigneeError
        
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        
        # Analyst di project lain
        other_project = Project.objects.create(tenant=self.tenant, name="Other")
        other_analyst = self._create_user(username="other", project=other_project)
        
        with self.assertRaises(InvalidAssigneeError, msg="beda project"):
            assign_alert(alert.id, self.coordinator, other_analyst)
    
    def test_FR_AS_007_reassign_audit_tracks_assignee_change(self):
        """FR-AS-007: Reassign mencatat pemilik lama dan baru."""
        from apps.analytics.services import assign_alert, reassign_alert
        
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        
        # Assign pertama
        assign_alert(alert.id, self.coordinator, self.analyst)
        
        # Reassign
        other = self._create_user(username="other", role='ANALYST')
        reassign_alert(alert.id, self.coordinator, other, note="Redistribusi")
        
        # Audit reassign
        trans = AlertTransition.objects.filter(
            alert=alert,
            action=AlertTransition.ACTION_REASSIGN
        ).first()
        
        self.assertEqual(trans.assignee_from, self.analyst)
        self.assertEqual(trans.assignee_to, other)
        self.assertEqual(trans.note, "Redistribusi")


class RaceConditionTestCase(TransactionTestCase):
    """FR-AS-005: Race condition test (PostgreSQL only)."""
    
    @skipUnless(connection.vendor == 'postgresql', "Race test needs PostgreSQL")
    def test_FR_AS_005_concurrent_assign_one_wins(self):
        """FR-AS-005: Dua assign bersamaan → satu menang, satu gagal."""
        from apps.analytics.services import assign_alert
        from apps.analytics.exceptions import InvalidTransitionError
        import threading
        
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        analyst_a = self._create_user(username="a", role='ANALYST')
        analyst_b = self._create_user(username="b", role='ANALYST')
        
        results = {}
        
        def try_assign(username, analyst):
            from django.db import connection
            connection.close()  # Fresh connection per thread
            try:
                assign_alert(alert.id, analyst, analyst)
                results[username] = "success"
            except (InvalidTransitionError, Exception) as e:
                results[username] = str(e)
        
        # Jalankan bersamaan
        t1 = threading.Thread(target=try_assign, args=("a", analyst_a))
        t2 = threading.Thread(target=try_assign, args=("b", analyst_b))
        
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        
        # Tepat satu sukses
        successes = [k for k, v in results.items() if v == "success"]
        self.assertEqual(len(successes), 1, "Tepat satu assign berhasil")
        
        # Alert punya tepat satu pemilik
        alert.refresh_from_db()
        self.assertIn(alert.assignee, [analyst_a, analyst_b])
        
        # Hanya satu audit ASSIGN
        assigns = AlertTransition.objects.filter(
            alert=alert,
            action=AlertTransition.ACTION_ASSIGN
        )
        self.assertEqual(assigns.count(), 1)
```

**Test count:** +25 tes

---

## Mutation Check

| Mutasi | Test yang harus gagal |
|---|---|
| `select_for_update()` dihapus | `test_concurrent_assign_one_wins` (dua assign sukses) |
| Tenant filter dihapus | `test_acknowledge_different_tenant_404` (tidak raise) |
| RBAC check dihapus | `test_acknowledge_viewer_forbidden` |
| Guard state dihapus | `test_acknowledge_from_assigned_rejected` |
| Audit log tidak ditulis | `test_acknowledge_success` (audit tidak ada) |
| `transaction.atomic` dihapus | Rollback test gagal (Plan 03) |
| Validasi assignee aktif dihapus | `test_inactive_assignee_rejected` |
| Self-assign check dihapus | `test_analyst_assign_other_forbidden` |

---

## Jebakan

**Race test di SQLite.** `select_for_update()` di SQLite diabaikan (no-op). Test MUST run di PostgreSQL. Skip di SQLite dengan pesan jelas.

**Tenant check di helper.** `get_active_project_for_user()` harus robust. Kalau user tanpa profile, jangan crash — return None atau raise jelas.

**PermissionDenied vs InvalidTransitionError.** Beda exception untuk beda error. RBAC → `PermissionDenied` (403), state guard → `InvalidTransitionError` (409).

**Thread test flaky.** Kalau race test kadang gagal kadang lulus, berarti lock tidak bekerja. Jangan skip — fix lock-nya.

**Audit ditulis sebelum save alert.** Kalau audit ditulis dulu, lalu `alert.save()` gagal, audit akan rollback. Urutan: save alert, lalu audit (dalam satu transaksi).

---

## Kriteria Selesai

1. Test suite hijau: 901 + 25 = 926 tes
2. Baseline tetap hijau
3. Race test lulus di PostgreSQL (skip di SQLite dengan warning)
4. Mutation check: 8 mutasi tertangkap
5. Manual smoke test: acknowledge → assign berhasil di UI dev
6. Code review: Ajie + Matthew approve
7. `acknowledge_alert` dan `assign_alert` tercatat di Decision Log

---

## Perkiraan

**3 hari:**
- Hari 1: Implement acknowledge + helper + test (8 tes)
- Hari 2: Implement assign + reassign + test (12 tes)
- Hari 3: Race condition test (5 tes) + mutation check + review

Kalau race test sulit setup PostgreSQL lokal, test di CI saja (GitHub Actions).

---

## Next Step

**L3 bisa dimulai.** Arnold lanjut `resolve` dan `reopen`.
