# Plan 01 — State Machine + Migrasi

**Status: Belum** · **Skema: ya** · **Pemilik: Arnold**

Extend model `Alert` dengan 5 status, `assignee`, audit log. Buat service layer skeleton dengan matriks transisi.

---

## Prasyarat

Plan 00 selesai. Checklist:
- [x] Kontrak `AlertTransition` disepakati
- [x] Matriks transisi diverifikasi
- [x] Decision log dimulai

---

## Yang Harus Dikerjakan

### Hari 1: Migrasi Alert

**File:** `apps/analytics/migrations/0028_alert_lifecycle.py`

**Operasi:**

1. **Extend Alert.status choices:**
```python
# Tambah 3 nilai baru
STATUS_NEW = "new"
STATUS_ACKNOWLEDGED = "acknowledged"  
STATUS_ASSIGNED = "assigned"
# STATUS_RESOLVED tetap (backward compat)
STATUS_REOPENED = "reopened"

# Max length masih cukup (16 char)
```

2. **Tambah field baru:**
```python
Alert.add_field(
    "assignee",
    models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name="assigned_alerts",
    )
)

Alert.add_field(
    "status_changed_at",
    models.DateTimeField(null=True, db_index=True)
)
```

3. **CheckConstraint DB:**
```python
CheckConstraint(
    check=~Q(status="assigned") | Q(assignee__isnull=False),
    name="assigned_must_have_assignee",
)

CheckConstraint(
    check=~Q(status__in=["new", "acknowledged", "reopened"]) | Q(assignee__isnull=True),
    name="unassigned_states_no_assignee",
)
```

4. **Index gabungan:**
```python
Index(fields=["project", "status"], name="alert_proj_status")
Index(fields=["assignee", "status"], name="alert_assignee_status")
```

5. **Backfill data lama:**
```python
def backfill_status(apps, schema_editor):
    Alert = apps.get_model("analytics", "Alert")
    # ACTIVE → NEW
    Alert.objects.filter(status="active").update(status="new")
    # RESOLVED tetap
```

**Migrasi mundur:**
```python
def reverse_backfill(apps, schema_editor):
    Alert = apps.get_model("analytics", "Alert")
    # Kembalikan status lama
    Alert.objects.filter(status__in=["new", "acknowledged", "assigned", "reopened"]).update(status="active")
```

**Warning:** Mundur kehilangan info assignment. Aman hanya jika belum production.

---

### Hari 1: Model AlertTransition

**File:** `apps/analytics/models.py` (tambah di akhir)

```python
class AlertTransition(models.Model):
    """Audit log append-only untuk setiap transisi alert.
    
    Memenuhi FR-AU-001, FR-AU-003, DR-010, DR-011.
    """
    
    # (Implementasi sesuai kontrak Plan 00)
    
    class Meta:
        db_table = "analytics_alert_transition"
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["alert", "created_at", "id"]),
        ]
        
    def save(self, *args, **kwargs):
        """FR-AU-003: Append-only."""
        if self.pk:
            raise ValueError("AlertTransition tidak bisa diubah")
        super().save(*args, **kwargs)
    
    def delete(self, *args, **kwargs):
        """FR-AU-003: Append-only."""
        raise ValueError("AlertTransition tidak bisa dihapus")
```

**Migrasi:** `0029_alert_transition.py`

---

### Hari 2: Service Layer Skeleton

**File baru:** `apps/analytics/services.py`

```python
"""Service layer untuk transisi alert.

Semua perubahan status alert MUST lewat service ini (FR-LC-002).
View, admin action, signal MUST NOT menulis alert.status langsung.
"""

from django.db import transaction
from django.contrib.auth.models import User
from .models import Alert, AlertTransition
from .exceptions import (
    InvalidTransitionError,
    InvalidAssigneeError,
    NoteRequiredError,
)

# Matriks transisi dari SRS §5.2
ALLOWED_TRANSITIONS = {
    (Alert.STATUS_NEW, "acknowledge"): Alert.STATUS_ACKNOWLEDGED,
    (Alert.STATUS_ACKNOWLEDGED, "assign"): Alert.STATUS_ASSIGNED,
    (Alert.STATUS_REOPENED, "assign"): Alert.STATUS_ASSIGNED,
    (Alert.STATUS_ASSIGNED, "reassign"): Alert.STATUS_ASSIGNED,
    (Alert.STATUS_ASSIGNED, "resolve"): Alert.STATUS_RESOLVED,
    (Alert.STATUS_RESOLVED, "reopen"): Alert.STATUS_REOPENED,
}

@transaction.atomic
def acknowledge_alert(alert_id: int, actor: User, note: str = "") -> Alert:
    """FR-LC-004: NEW → ACKNOWLEDGED.
    
    Raises:
        Alert.DoesNotExist: Alert tidak ditemukan atau beda tenant
        InvalidTransitionError: Status bukan NEW
        PermissionDenied: Actor tidak punya hak
    """
    raise NotImplementedError("Plan 02")

@transaction.atomic
def assign_alert(alert_id: int, actor: User, assignee: User, note: str = "") -> Alert:
    """FR-AS-001: ACKNOWLEDGED/REOPENED → ASSIGNED.
    
    Raises:
        InvalidTransitionError: Status bukan ACK/REOPENED
        InvalidAssigneeError: Assignee tidak valid
        PermissionDenied: Analis assign ke orang lain
    """
    raise NotImplementedError("Plan 02")

@transaction.atomic
def reassign_alert(alert_id: int, actor: User, new_assignee: User, note: str = "") -> Alert:
    """FR-AS-006: ASSIGNED → ASSIGNED (ganti pemilik)."""
    raise NotImplementedError("Plan 02")

@transaction.atomic
def resolve_alert(alert_id: int, actor: User, note: str) -> Alert:
    """FR-LC-005: ASSIGNED → RESOLVED."""
    raise NotImplementedError("Plan 03")

@transaction.atomic
def reopen_alert(alert_id: int, actor: User, note: str) -> Alert:
    """FR-LC-006: RESOLVED → REOPENED."""
    raise NotImplementedError("Plan 03")

@transaction.atomic
def convert_alert_to_incident(alert_id: int, actor: User, title: str = None, note: str = "") -> "Incident":
    """FR-IN-001: Konversi alert menjadi incident."""
    raise NotImplementedError("Plan 04")
```

**File baru:** `apps/analytics/exceptions.py`

```python
"""Exceptions untuk service layer Tanggap."""

class TanggapError(Exception):
    """Base exception."""
    pass

class InvalidTransitionError(TanggapError):
    """Transisi tidak diizinkan oleh state machine."""
    def __init__(self, from_status, action):
        self.from_status = from_status
        self.action = action
        super().__init__(f"Tidak bisa {action} dari status {from_status}")

class InvalidAssigneeError(TanggapError):
    """Assignee tidak valid (nonaktif/beda project/bukan analis)."""
    pass

class AlreadyConvertedError(TanggapError):
    """Alert sudah punya Incident (1:1)."""
    pass

class NoteRequiredError(TanggapError):
    """Note wajib untuk aksi ini."""
    pass
```

---

### Hari 3: Test Migrasi dan Model

**File baru:** `apps/analytics/tests/test_alert_lifecycle.py`

```python
from django.test import TestCase, TransactionTestCase
from django.contrib.auth.models import User
from apps.core.models import Project
from apps.analytics.models import Alert, AlertTransition

class AlertMigrationTestCase(TestCase):
    """Test migrasi dan backfill data lama."""
    
    def test_FR_MG_001_migration_forward_no_data_loss(self):
        """FR-MG-001: Migrasi maju tidak menghilangkan data."""
        # Setup: buat alert "lama" dengan status ACTIVE
        alert = Alert.objects.create(
            project=self.project,
            status="active",  # nilai lama
            title="Test",
        )
        
        # Migrasi (manual call backfill function)
        # ... atau test via migrate command
        
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_NEW)
        self.assertIsNotNone(alert.title)
    
    def test_FR_LC_008_old_alerts_still_readable(self):
        """FR-LC-008: Alert lama tetap bisa dibaca setelah migrasi."""
        # Data lama dari DB (pre-migrasi)
        old_alert = Alert.objects.create(
            project=self.project,
            status=Alert.STATUS_NEW,  # hasil backfill
            title="Old Alert",
        )
        
        # Harus bisa query tanpa error
        alerts = Alert.objects.filter(project=self.project)
        self.assertIn(old_alert, alerts)

class AlertTransitionModelTestCase(TestCase):
    """Test model AlertTransition."""
    
    def test_DR_010_append_only_save_rejected(self):
        """DR-010: AlertTransition tidak bisa diubah setelah dibuat."""
        trans = AlertTransition.objects.create(
            alert=self.alert,
            action=AlertTransition.ACTION_ACKNOWLEDGE,
            from_status=Alert.STATUS_NEW,
            to_status=Alert.STATUS_ACKNOWLEDGED,
        )
        
        # Coba update
        trans.note = "Modified"
        with self.assertRaises(ValueError, msg="tidak bisa diubah"):
            trans.save()
    
    def test_DR_010_append_only_delete_rejected(self):
        """DR-010: AlertTransition tidak bisa dihapus."""
        trans = AlertTransition.objects.create(
            alert=self.alert,
            action=AlertTransition.ACTION_ACKNOWLEDGE,
            from_status=Alert.STATUS_NEW,
            to_status=Alert.STATUS_ACKNOWLEDGED,
        )
        
        with self.assertRaises(ValueError, msg="tidak bisa dihapus"):
            trans.delete()
    
    def test_DR_011_index_efficient_timeline_query(self):
        """DR-011: Index (alert, created_at, id) untuk timeline."""
        # Buat 100 transisi
        for i in range(100):
            AlertTransition.objects.create(
                alert=self.alert,
                action=AlertTransition.ACTION_ACKNOWLEDGE,
                from_status=Alert.STATUS_NEW,
                to_status=Alert.STATUS_ACKNOWLEDGED,
            )
        
        with self.assertNumQueries(1):
            timeline = list(
                AlertTransition.objects
                .filter(alert=self.alert)
                .order_by("created_at", "id")
            )
        
        self.assertEqual(len(timeline), 100)

class AlertConstraintTestCase(TransactionTestCase):
    """Test constraint DB (perlu TransactionTestCase)."""
    
    def test_DR_003_assigned_without_assignee_rejected(self):
        """DR-003: ASSIGNED tanpa assignee ditolak DB."""
        from django.db import IntegrityError
        
        with self.assertRaises(IntegrityError):
            Alert.objects.create(
                project=self.project,
                status=Alert.STATUS_ASSIGNED,
                assignee=None,  # Constraint akan gagal
                title="Test",
            )
    
    def test_DR_003_new_with_assignee_rejected(self):
        """DR-003: NEW dengan assignee ditolak DB."""
        from django.db import IntegrityError
        
        with self.assertRaises(IntegrityError):
            Alert.objects.create(
                project=self.project,
                status=Alert.STATUS_NEW,
                assignee=self.user,  # Constraint akan gagal
                title="Test",
            )

class ServiceSkeletonTestCase(TestCase):
    """Test skeleton service (NotImplementedError expected)."""
    
    def test_acknowledge_raises_not_implemented(self):
        """Skeleton: acknowledge belum diimplementasi."""
        from apps.analytics.services import acknowledge_alert
        
        with self.assertRaises(NotImplementedError):
            acknowledge_alert(self.alert.id, self.user)
```

**Test count:** +15 tes

---

## Mutation Check

| Mutasi | Test yang harus gagal |
|---|---|
| Field `assignee` dihapus | Migrasi gagal compile |
| Backfill tidak dijalankan | `test_old_alerts_still_readable` (alert lama status NULL) |
| `save()` override dihapus dari AlertTransition | `test_append_only_save_rejected` |
| `delete()` override dihapus | `test_append_only_delete_rejected` |
| CheckConstraint dihapus | `test_assigned_without_assignee_rejected` lulus (seharusnya gagal) |
| Index tidak dibuat | `test_index_efficient_timeline_query` lambat (tidak gagal, perlu profile) |

---

## Jebakan

**Migrasi mundur kehilangan data assignment.** Jangan anggap mundur selalu aman. Test mundur hanya bila status assignment belum dipakai produksi.

**Backfill satu UPDATE besar.** Kalau alert >100K baris, batch jadi chunk 1000. Django tidak otomatis batch `UPDATE`.

**CheckConstraint tidak di-enforce SQLite <3.37.** Test constraint perlu PostgreSQL atau SQLite ≥3.37. Skip di CI lama dengan warning.

**AlertTransition.delete() di admin.** Override `delete()` di model cukup untuk form, tetapi bulk delete di admin perlu override `get_actions()` untuk nonaktifkan.

**Status lama "active" bukan "new".** Pastikan backfill case-insensitive atau normalize dulu.

---

## Kriteria Selesai

1. Migrasi 0028 dan 0029 diterapkan tanpa error
2. Test suite hijau: 886 (baseline) + 15 (baru) = 901 tes
3. Alert lama (pre-migrasi) tetap terbaca, status = NEW
4. Mutation check: 6 mutasi tertangkap
5. `makemigrations --check` → "No changes detected"
6. `AlertTransition` tidak bisa edit/delete dari admin (verify manual)
7. Service skeleton ada tetapi raise `NotImplementedError`
8. File `services.py`, `exceptions.py` di-review Ajie + Matthew

---

## Perkiraan

**3 hari:**
- Hari 1: Migrasi (maju + mundur + backfill)
- Hari 2: Service skeleton, exceptions
- Hari 3: Test (15 tes), mutation check, review

Kalau backfill lambat (data besar), tambah 0.5 hari untuk optimasi batch.

---

## Next Step

**L2 bisa dimulai** setelah L1 merged. Arnold lanjut implement `acknowledge` dan `assign`.
