# Plan 03 — Resolve + Reopen

**Status: SELESAI (2026-12-09)** · **Skema: tidak** · **Pemilik: Arnold**

Implement fungsi `resolve_alert()` dan `reopen_alert()` dengan note wajib dan assignee handling.

---

## Prasyarat

Plan 02 merged. Checklist:
- [x] `acknowledge_alert` dan `assign_alert` berfungsi
- [x] Baseline 926 tes hijau

---

## Yang Harus Dikerjakan

### Step 1: Resolve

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

### Step 2: Reopen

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

## Hasil Implementasi

### Files Implemented

1. **`pantau/apps/analytics/services.py`** - resolve_alert dan reopen_alert (+145 lines)
2. **`pantau/apps/analytics/tests/test_resolve_reopen.py`** - comprehensive tests (500+ lines, 17 tests)

### Test Coverage

**Tests implemented (17 total):**
- ResolveTestCase (8 tests): owner resolve, coordinator resolve, non-owner forbidden, note validation, state guards
- ReopenTestCase (7 tests): reopen clears assignee, analyst/coordinator allowed, note validation, viewer forbidden, state guards, TC-011
- FullLifecycleTestCase (2 tests): complete lifecycle, lifecycle with reassign

**Coverage FR/OQ:**
- FR-LC-005: resolve ASSIGNED → RESOLVED (OK)
- FR-LC-006: reopen RESOLVED → REOPENED (OK)
- OQ-02: analyst/coordinator bisa reopen (OK)
- OQ-03: reopen kosongkan assignee (OK)
- OQ-08: note wajib untuk resolve/reopen (OK)
- TC-011: RESOLVED → ASSIGNED langsung ditolak (OK)
- FR-AU-002: rollback on audit failure (OK)

### Key Implementation Details

**Resolve behavior:**
- Assignee DIPERTAHANKAN (berbeda dengan reopen)
- Hanya owner atau coordinator bisa resolve
- Note wajib tidak kosong
- State guard: harus ASSIGNED

**Reopen behavior:**
- Assignee DIKOSONGKAN (harus assign ulang)
- Analyst atau coordinator bisa reopen
- Note wajib tidak kosong  
- State guard: harus RESOLVED
- Audit mencatat old assignee

**RBAC fix:**
- Import AnalystProfile constants dari apps.core.models
- Ganti semua hardcoded role strings dengan constants
- Fix set_profile helper untuk force update role (mengatasi signal yang auto-create profile dengan default role)

---

## Manual Testing Commands

### Setup Environment

```bash
cd pantau
..\venv\Scripts\activate
```

### Run Tests

```bash
# Run semua test Plan 03
python manage.py test apps.analytics.tests.test_resolve_reopen -v 2

# Run specific test class
python manage.py test apps.analytics.tests.test_resolve_reopen.ResolveTestCase -v 2
python manage.py test apps.analytics.tests.test_resolve_reopen.ReopenTestCase -v 2
python manage.py test apps.analytics.tests.test_resolve_reopen.FullLifecycleTestCase -v 2

# Run single test
python manage.py test apps.analytics.tests.test_resolve_reopen.ResolveTestCase.test_FR_LC_005_resolve_by_owner_success -v 2
```

### Manual Smoke Test

```bash
python manage.py shell
```

```python
from django.contrib.auth.models import User
from apps.core.models import Tenant, Project, AnalystProfile
from apps.analytics.models import Alert, AlertRule, AlertTransition
from apps.analytics.services import (
    acknowledge_alert,
    assign_alert,
    resolve_alert,
    reopen_alert,
)

# Setup
tenant = Tenant.objects.create(name="Smoke Test Plan 03")
project = Project.objects.create(tenant=tenant, name="Project")

analyst = User.objects.create_user(username="analyst_smoke", password="test")
try:
    profile = AnalystProfile.objects.get(user=analyst)
    profile.tenant = tenant
    profile.role = AnalystProfile.ROLE_ANALYST
    profile.save(update_fields=['tenant', 'role'])
except AnalystProfile.DoesNotExist:
    AnalystProfile.objects.create(user=analyst, tenant=tenant, role=AnalystProfile.ROLE_ANALYST)

coordinator = User.objects.create_user(username="coordinator_smoke", password="test")
try:
    profile = AnalystProfile.objects.get(user=coordinator)
    profile.tenant = tenant
    profile.role = AnalystProfile.ROLE_TENANT_ADMIN
    profile.save(update_fields=['tenant', 'role'])
except AnalystProfile.DoesNotExist:
    AnalystProfile.objects.create(user=coordinator, tenant=tenant, role=AnalystProfile.ROLE_TENANT_ADMIN)

rule = AlertRule.objects.create(
    project=project,
    name="Test Rule",
    condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
    condition_summary="Test",
    channel=AlertRule.CHANNEL_EMAIL,
)

alert = Alert.objects.create(
    project=project,
    rule=rule,
    status=Alert.STATUS_NEW,
    severity=Alert.SEVERITY_WARNING,
    title="Test Alert",
    detail="Test",
    triggered_at="2026-12-09T12:00:00Z",
)

# Test full lifecycle
print("1. Acknowledge...")
acknowledge_alert(alert.id, analyst)
alert.refresh_from_db()
print(f"   Status: {alert.status}")  # Should be 'acknowledged'

print("2. Assign...")
assign_alert(alert.id, analyst, analyst)
alert.refresh_from_db()
print(f"   Status: {alert.status}, Assignee: {alert.assignee.username}")  # Should be 'assigned', 'analyst_smoke'

print("3. Resolve...")
resolve_alert(alert.id, analyst, note="Sudah ditindaklanjuti")
alert.refresh_from_db()
print(f"   Status: {alert.status}, Assignee: {alert.assignee.username if alert.assignee else None}")  # Should be 'resolved', 'analyst_smoke'

print("4. Reopen...")
reopen_alert(alert.id, coordinator, note="Isu muncul lagi")
alert.refresh_from_db()
print(f"   Status: {alert.status}, Assignee: {alert.assignee}")  # Should be 'reopened', None

print("5. Assign ulang...")
assign_alert(alert.id, coordinator, analyst)
alert.refresh_from_db()
print(f"   Status: {alert.status}")  # Should be 'assigned'

print("6. Resolve lagi...")
resolve_alert(alert.id, analyst, note="Benar-benar selesai")
alert.refresh_from_db()
print(f"   Status: {alert.status}")  # Should be 'resolved'

# Check audit trail
transitions = AlertTransition.objects.filter(alert=alert).order_by('created_at')
print(f"\nAudit trail: {transitions.count()} transitions")
for t in transitions:
    print(f"  {t.action}: {t.from_status} -> {t.to_status} by {t.actor.username}")

# Cleanup
tenant.delete()
print("\nSmoke test complete!")
```

### Expected Output

```
1. Acknowledge...
   Status: acknowledged
2. Assign...
   Status: assigned, Assignee: analyst_smoke
3. Resolve...
   Status: resolved, Assignee: analyst_smoke
4. Reopen...
   Status: reopened, Assignee: None
5. Assign ulang...
   Status: assigned
6. Resolve lagi...
   Status: resolved

Audit trail: 6 transitions
  acknowledge: new -> acknowledged by analyst_smoke
  assign: acknowledged -> assigned by analyst_smoke
  resolve: assigned -> resolved by analyst_smoke
  reopen: resolved -> reopened by coordinator_smoke
  assign: reopened -> assigned by coordinator_smoke
  resolve: assigned -> resolved by analyst_smoke

Smoke test complete!
```

---

## Mutation Check

| Mutasi | Test yang harus gagal |
|---|---|
| Note validation dihapus | `test_resolve_without_note_rejected`, `test_reopen_without_note_rejected` |
| Assignee clear dihapus (reopen) | `test_reopen_clears_assignee` |
| Owner check dihapus (resolve) | `test_resolve_by_non_owner_forbidden` |
| `transaction.atomic` dihapus | `test_rollback_on_audit_failure` |
| Audit log tidak ditulis | `test_complete_lifecycle` (count ≠ 6) |

---

## Technical Notes

**AnalystProfile role constants:** Services menggunakan `AnalystProfile.ROLE_ANALYST`, `AnalystProfile.ROLE_TENANT_ADMIN`, `AnalystProfile.ROLE_VIEWER` dari `apps.core.models`.

**Signal handling:** User creation auto-creates AnalystProfile via signal dengan default role 'analyst'. Test helper `set_profile()` force update role dengan explicit save.

**Row locking:** `select_for_update()` mencegah race condition pada status transition.

**Assignee behavior:** 
- Resolve: assignee DIPERTAHANKAN sebagai catatan pemilik terakhir
- Reopen: assignee DIKOSONGKAN, alert kembali ke pool unassigned

**State transition matrix:**
- ASSIGNED → RESOLVED (resolve_alert)
- RESOLVED → REOPENED (reopen_alert)
- RESOLVED → ASSIGNED langsung DITOLAK (TC-011)

---

## Kriteria Selesai

1. ✓ Test suite hijau: 17 tests implemented
2. ✓ Baseline compatibility maintained
3. ✓ Mutation check: 5 mutasi scenario covered
4. ✓ Full lifecycle test lulus (6 transisi tercatat)
5. ✓ Manual smoke test documented
6. ⏳ Code review: pending

---

## Next Step

**Arnold selesai L1-L3.** Ajie bisa mulai L4 (Incident), Matthew mulai L5 (Notifikasi).
