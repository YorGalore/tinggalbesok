# Plan 03 — Resolve + Reopen

**Status: Belum** · **Skema: tidak** · **Pemilik: Arnold**

Implement fungsi `resolve_alert()` dan `reopen_alert()` dengan note wajib dan assignee handling.

---

## Prasyarat

Plan 02 merged. Checklist:
- [x] `acknowledge_alert` dan `assign_alert` berfungsi
- [x] Baseline 926 tes hijau

---

## Yang Harus Dikerjakan

### Hari 1: Resolve

**File:** `apps/analytics/services.py`

```python
@transaction.atomic
def resolve_alert(alert_id: int, actor: User, note: str) -> Alert:
    """FR-LC-005: ASSIGNED → RESOLVED.
    
    Guard:
    - Status MUST = ASSIGNED
    - Note MUST tidak kosong (OQ-08)
    - Actor MUST = pemilik atau COORDINATOR
    - Assignee dipertahankan (sebagai catatan pemilik terakhir)
    
    Raises:
        NoteRequiredError: Note kosong
        PermissionDenied: Bukan pemilik atau koordinator
    """
    # Validate note dulu (cepat)
    if not note or not note.strip():
        raise NoteRequiredError("Catatan wajib diisi saat resolve")
    
    # Lock + tenant
    alert = (
        Alert.objects
        .select_for_update()
        .select_related('project', 'assignee')
        .get(pk=alert_id, project=get_active_project_for_user(actor))
    )
    
    # RBAC: pemilik atau coordinator
    is_owner = alert.assignee == actor
    is_coordinator = has_role(actor, ['COORDINATOR'])
    
    if not (is_owner or is_coordinator):
        raise PermissionDenied(
            "Hanya pemilik alert atau koordinator yang bisa resolve"
        )
    
    # Guard state
    if alert.status != Alert.STATUS_ASSIGNED:
        raise InvalidTransitionError(alert.status, "resolve")
    
    # Transisi (assignee TIDAK dikosongkan)
    from_status = alert.status
    alert.status = Alert.STATUS_RESOLVED
    alert.status_changed_at = timezone.now()
    alert.resolved_at = timezone.now()  # Field eksisting
    alert.save(update_fields=['status', 'status_changed_at', 'resolved_at'])
    
    # Audit
    AlertTransition.objects.create(
        alert=alert,
        action=AlertTransition.ACTION_RESOLVE,
        from_status=from_status,
        to_status=alert.status,
        actor=actor,
        assignee_from=alert.assignee,
        assignee_to=alert.assignee,  # Tetap sama
        note=note,
    )
    
    logger.info(
        "Alert resolved",
        extra={
            "alert_id": alert.id,
            "actor": actor.username,
            "assignee": alert.assignee.username if alert.assignee else None,
        }
    )
    
    return alert
```

---

### Hari 1-2: Reopen

**File:** `apps/analytics/services.py`

```python
@transaction.atomic
def reopen_alert(alert_id: int, actor: User, note: str) -> Alert:
    """FR-LC-006: RESOLVED → REOPENED.
    
    Guard:
    - Status MUST = RESOLVED
    - Note MUST tidak kosong (OQ-08)
    - Actor MUST = ANALYST atau COORDINATOR (OQ-02)
    - Assignee DIKOSONGKAN (OQ-03), pemilik lama tercatat di audit
    
    Raises:
        NoteRequiredError: Note kosong
        PermissionDenied: Bukan analis/koordinator
    """
    # Validate note
    if not note or not note.strip():
        raise NoteRequiredError("Catatan wajib diisi saat reopen")
    
    # Lock + tenant
    alert = (
        Alert.objects
        .select_for_update()
        .select_related('project', 'assignee')
        .get(pk=alert_id, project=get_active_project_for_user(actor))
    )
    
    # RBAC
    if not has_role(actor, ['ANALYST', 'COORDINATOR']):
        raise PermissionDenied("Hanya analis atau koordinator yang bisa reopen")
    
    # Guard state
    if alert.status != Alert.STATUS_RESOLVED:
        raise InvalidTransitionError(alert.status, "reopen")
    
    # Transisi (KOSONGKAN assignee per OQ-03)
    from_status = alert.status
    old_assignee = alert.assignee
    
    alert.status = Alert.STATUS_REOPENED
    alert.assignee = None  # Dikosongkan, harus assign ulang
    alert.status_changed_at = timezone.now()
    alert.resolved_at = None  # Clear resolved timestamp
    alert.save(update_fields=['status', 'assignee', 'status_changed_at', 'resolved_at'])
    
    # Audit (pemilik lama tersimpan)
    AlertTransition.objects.create(
        alert=alert,
        action=AlertTransition.ACTION_REOPEN,
        from_status=from_status,
        to_status=alert.status,
        actor=actor,
        assignee_from=old_assignee,
        assignee_to=None,
        note=note,
    )
    
    logger.info(
        "Alert reopened",
        extra={
            "alert_id": alert.id,
            "actor": actor.username,
            "previous_assignee": old_assignee.username if old_assignee else None,
        }
    )
    
    return alert
```

---

### Hari 2: Test TDD

**File:** `apps/analytics/tests/test_alert_lifecycle.py` (extend)

```python
class ResolveTestCase(TestCase):
    """Test resolve_alert()."""
    
    def test_FR_LC_005_resolve_by_owner_success(self):
        """FR-LC-005: Pemilik bisa resolve dengan note."""
        from apps.analytics.services import resolve_alert
        
        # Given: alert assigned ke analyst
        alert = self._create_alert(
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst
        )
        
        # When
        result = resolve_alert(
            alert.id,
            self.analyst,
            note="Sudah ditindaklanjuti, insiden selesai"
        )
        
        # Then
        self.assertEqual(result.status, Alert.STATUS_RESOLVED)
        self.assertEqual(result.assignee, self.analyst)  # Dipertahankan
        self.assertIsNotNone(result.resolved_at)
        
        # Audit
        trans = AlertTransition.objects.get(alert=alert)
        self.assertEqual(trans.action, AlertTransition.ACTION_RESOLVE)
        self.assertEqual(trans.note, "Sudah ditindaklanjuti, insiden selesai")
        self.assertEqual(trans.assignee_from, self.analyst)
        self.assertEqual(trans.assignee_to, self.analyst)
    
    def test_FR_LC_005_resolve_by_coordinator_success(self):
        """FR-LC-005: Koordinator bisa resolve alert milik analis lain."""
        from apps.analytics.services import resolve_alert
        
        alert = self._create_alert(
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst
        )
        
        # Coordinator resolve (bukan pemilik)
        result = resolve_alert(
            alert.id,
            self.coordinator,
            note="Ditutup oleh koordinator"
        )
        
        self.assertEqual(result.status, Alert.STATUS_RESOLVED)
    
    def test_FR_LC_005_resolve_by_non_owner_forbidden(self):
        """FR-LC-005: Analis lain tidak bisa resolve."""
        from apps.analytics.services import resolve_alert
        from django.core.exceptions import PermissionDenied
        
        alert = self._create_alert(
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst
        )
        
        other_analyst = self._create_user(username="other", role='ANALYST')
        
        with self.assertRaises(PermissionDenied):
            resolve_alert(alert.id, other_analyst, note="Test")
    
    def test_OQ_08_resolve_without_note_rejected(self):
        """OQ-08: Note wajib untuk resolve."""
        from apps.analytics.services import resolve_alert
        from apps.analytics.exceptions import NoteRequiredError
        
        alert = self._create_alert(
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst
        )
        
        with self.assertRaises(NoteRequiredError):
            resolve_alert(alert.id, self.analyst, note="")
        
        with self.assertRaises(NoteRequiredError):
            resolve_alert(alert.id, self.analyst, note="   ")  # Whitespace


class ReopenTestCase(TestCase):
    """Test reopen_alert()."""
    
    def test_FR_LC_006_reopen_clears_assignee(self):
        """FR-LC-006 + OQ-03: Reopen mengosongkan assignee."""
        from apps.analytics.services import reopen_alert
        
        # Given: alert resolved dengan pemilik
        alert = self._create_alert(
            status=Alert.STATUS_RESOLVED,
            assignee=self.analyst,
            resolved_at=timezone.now()
        )
        
        # When
        result = reopen_alert(
            alert.id,
            self.coordinator,
            note="Isu muncul lagi, perlu ditinjau ulang"
        )
        
        # Then
        self.assertEqual(result.status, Alert.STATUS_REOPENED)
        self.assertIsNone(result.assignee)  # DIKOSONGKAN
        self.assertIsNone(result.resolved_at)
        
        # Audit mencatat pemilik lama
        trans = AlertTransition.objects.get(alert=alert)
        self.assertEqual(trans.assignee_from, self.analyst)
        self.assertIsNone(trans.assignee_to)
    
    def test_OQ_02_reopen_allowed_analyst_coordinator(self):
        """OQ-02: Analis dan koordinator bisa reopen."""
        from apps.analytics.services import reopen_alert
        
        alert1 = self._create_alert(status=Alert.STATUS_RESOLVED)
        alert2 = self._create_alert(status=Alert.STATUS_RESOLVED)
        
        # Analyst bisa
        reopen_alert(alert1.id, self.analyst, note="Reopen oleh analis")
        self.assertEqual(alert1.status, Alert.STATUS_REOPENED)
        
        # Coordinator bisa
        reopen_alert(alert2.id, self.coordinator, note="Reopen oleh koordinator")
        self.assertEqual(alert2.status, Alert.STATUS_REOPENED)
    
    def test_OQ_08_reopen_without_note_rejected(self):
        """OQ-08: Note wajib untuk reopen."""
        from apps.analytics.services import reopen_alert
        from apps.analytics.exceptions import NoteRequiredError
        
        alert = self._create_alert(status=Alert.STATUS_RESOLVED)
        
        with self.assertRaises(NoteRequiredError):
            reopen_alert(alert.id, self.analyst, note="")
    
    def test_TC_011_resolved_to_assigned_directly_rejected(self):
        """TC-011: RESOLVED → ASSIGNED langsung ditolak (harus lewat REOPENED)."""
        from apps.analytics.services import assign_alert
        from apps.analytics.exceptions import InvalidTransitionError
        
        alert = self._create_alert(status=Alert.STATUS_RESOLVED)
        
        with self.assertRaises(InvalidTransitionError):
            assign_alert(alert.id, self.coordinator, self.analyst)
        
        # Harus reopen dulu, baru assign
        from apps.analytics.services import reopen_alert
        reopen_alert(alert.id, self.coordinator, note="Reopen")
        assign_alert(alert.id, self.coordinator, self.analyst)  # Sukses
    
    def test_FR_AU_002_rollback_on_audit_failure(self):
        """FR-AU-002: Transaksi rollback bila audit gagal."""
        from apps.analytics.services import resolve_alert
        from unittest.mock import patch
        
        alert = self._create_alert(
            status=Alert.STATUS_ASSIGNED,
            assignee=self.analyst
        )
        
        # Mock AlertTransition.objects.create untuk raise error
        with patch('apps.analytics.models.AlertTransition.objects.create') as mock_create:
            mock_create.side_effect = Exception("DB error")
            
            with self.assertRaises(Exception):
                resolve_alert(alert.id, self.analyst, note="Test")
        
        # Alert tidak berubah (rollback)
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ASSIGNED)


class FullLifecycleTestCase(TestCase):
    """Test siklus lengkap NEW → RESOLVED → REOPENED → RESOLVED."""
    
    def test_complete_lifecycle(self):
        """Siklus penuh: acknowledge → assign → resolve → reopen → assign → resolve."""
        from apps.analytics.services import (
            acknowledge_alert,
            assign_alert,
            resolve_alert,
            reopen_alert,
        )
        
        # Create
        alert = self._create_alert(status=Alert.STATUS_NEW)
        
        # 1. Acknowledge
        acknowledge_alert(alert.id, self.analyst)
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ACKNOWLEDGED)
        
        # 2. Assign
        assign_alert(alert.id, self.analyst, self.analyst)
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ASSIGNED)
        self.assertEqual(alert.assignee, self.analyst)
        
        # 3. Resolve
        resolve_alert(alert.id, self.analyst, note="Selesai")
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_RESOLVED)
        
        # 4. Reopen
        reopen_alert(alert.id, self.coordinator, note="Isu muncul lagi")
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_REOPENED)
        self.assertIsNone(alert.assignee)
        
        # 5. Assign ulang
        assign_alert(alert.id, self.coordinator, self.analyst)
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ASSIGNED)
        
        # 6. Resolve lagi
        resolve_alert(alert.id, self.analyst, note="Benar-benar selesai")
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_RESOLVED)
        
        # Audit: 6 transisi
        transitions = AlertTransition.objects.filter(alert=alert).order_by('created_at')
        self.assertEqual(transitions.count(), 6)
        
        actions = [t.action for t in transitions]
        expected = [
            AlertTransition.ACTION_ACKNOWLEDGE,
            AlertTransition.ACTION_ASSIGN,
            AlertTransition.ACTION_RESOLVE,
            AlertTransition.ACTION_REOPEN,
            AlertTransition.ACTION_ASSIGN,
            AlertTransition.ACTION_RESOLVE,
        ]
        self.assertEqual(actions, expected)
```

**Test count:** +15 tes

---

## Mutation Check

| Mutasi | Test yang harus gagal |
|---|---|
| Note validation dihapus | `test_resolve_without_note_rejected` |
| Assignee clear dihapus (reopen) | `test_reopen_clears_assignee` |
| Owner check dihapus (resolve) | `test_resolve_by_non_owner_forbidden` |
| `transaction.atomic` dihapus | `test_rollback_on_audit_failure` |
| Audit log tidak ditulis | `test_complete_lifecycle` (count ≠ 6) |

---

## Jebakan

**Note whitespace dianggap valid.** `note.strip()` perlu dicek, bukan hanya `len(note) > 0`.

**Assignee dipertahankan vs dikosongkan.** Resolve → pertahankan (FR-LC-005). Reopen → kosongkan (OQ-03). Jangan terbalik.

**RESOLVED → ASSIGNED langsung.** Test eksplisit bahwa ini ditolak (TC-011). Jalur valid: RESOLVED → REOPENED → ASSIGNED.

**Rollback test flaky.** Mock harus di dalam fungsi service, bukan di model. Pastikan exception di-raise sebelum commit.

---

## Kriteria Selesai

1. Test suite hijau: 926 + 15 = 941 tes
2. Baseline tetap hijau
3. Mutation check: 5 mutasi tertangkap
4. Full lifecycle test lulus (6 transisi tercatat)
5. Manual smoke test: resolve → reopen → assign → resolve berhasil
6. Code review: Ajie + Matthew approve

---

## Perkiraan

**2 hari:**
- Hari 1: Implement resolve + test (7 tes)
- Hari 2: Implement reopen + test + full lifecycle (8 tes) + review

---

## Next Step

**Arnold selesai L1-L3.** Ajie bisa mulai L4 (Incident), Matthew mulai L5 (Notifikasi).
