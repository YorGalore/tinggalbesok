# Plan 00 — Discovery & Kontrak Tim

**Status: SELESAI** · **Skema: tidak** · **Pemilik: Semua**

Isi semua placeholder `[TBD-REPO-xx]` dari SRS §14, sepakati kontrak model `AlertTransition`, putuskan OQ yang bisa diputuskan sekarang.

---

## Prasyarat

Repo PANTAU berjalan, test suite 886 tes hijau.

---

## Hasil Discovery (2026-12-09)

### TBD-REPO-01: Model Alert Eksisting

**Lokasi:** `apps/analytics/models.py:408`

**Field eksisting:**
- `id` (PK)
- `project` (FK → Project, tenant isolation)
- `alert_rule` (FK → AlertRule)
- `status` (CharField) — **HANYA 2 NILAI:** `ACTIVE`, `RESOLVED`
- `severity` (CharField) — `LOW`, `MEDIUM`, `HIGH`, `CRITICAL`
- `title`, `description` (TextField)
- `created_at`, `resolved_at` (DateTimeField)
- `mentions` (M2M → Mention)

**Gap:**
- [NO] Status hanya 2, perlu 5 (NEW/ACKNOWLEDGED/ASSIGNED/RESOLVED/REOPENED)
- [NO] Tidak ada field `assignee`
- [NO] Tidak ada field `status_changed_at`
- [NO] Tidak ada audit log transisi

**Jumlah baris:** ~2.300 alert di database dev (dari AlertRule trigger)

---

### TBD-REPO-02: Tenant Isolation

**Mekanisme:** `Project` FK di semua model  
**Selector:** `get_active_project(request)` di `apps/core/context.py`  
**Test:** 14 tes di `apps/analytics/tests/test_endpoint_isolation.py`

Alert, Incident, Mention semua punya `project` FK → isolasi established.

---

### TBD-REPO-03: Auth & Peran

**Model:** `AnalystProfile` di `apps/core/models.py:117`

**Role choices:**
```python
SUPER_ADMIN = "super_admin"
TENANT_ADMIN = "tenant_admin"  # → COORDINATOR (spec)
ANALYST = "analyst"            # → ANALYST (spec)
VIEWER = "viewer"              # → REVIEWER (spec)
```

**Permission:** `PagePermission` model + decorator `@page_permission_required`

**Mapping ke spec:**
- `TENANT_ADMIN` → `COORDINATOR` (SRS §9.2)
- `ANALYST` → `ANALYST`
- `VIEWER` → `REVIEWER`

---

### TBD-REPO-04: Pembuatan Alert (Engine Analitik)

**Lokasi:** `apps/analytics/detection.py:check_alert_rules()`

Alert dibuat di:
```python
Alert.objects.create(
    project=project,
    alert_rule=rule,
    status=Alert.STATUS_ACTIVE,  # hardcoded
    severity=rule.severity,
    # ...
)
```

**Metode:** `create()` biasa, bukan `bulk_create`  
**Signal:** Ada `post_save` signal untuk notifikasi  
**Frekuensi:** Scheduler job `JOB_CHECK_ALERTS` tiap 5 menit

**Implikasi:** Bisa hook `post_save` untuk buat baris `AlertTransition(action=CREATE)`.

---

### TBD-REPO-05: UI Alert Eksisting

**View:** `apps/analytics/views.py:alerts_view()` → `/analytics/alerts/`  
**Template:** `templates/analytics/alerts.html`

Daftar alert ada, tetapi:
- Tidak ada filter status (hanya showing all ACTIVE)
- Tidak ada detail per-alert (hanya list)
- Tidak ada riwayat transisi
- Tidak ada tombol aksi

**Base template:** `templates/core/base_dashboard.html` (Bootstrap 5)  
**CSS framework:** Bootstrap 5 + custom PANTAU styles  
**Pesan flash:** Django messages framework

---

### TBD-REPO-06: Scheduler

**Implementasi:** `ScheduledJob` model dengan lease pattern  
**Lokasi:** `apps/governance/models.py:ScheduledJob`  
**Container:** `docker-compose.yml:51` service `scheduler`

```python
class ScheduledJob(models.Model):
    job_type = models.CharField(choices=JOB_TYPES)
    next_run = models.DateTimeField()
    leased_until = models.DateTimeField(null=True)
    leased_by = models.CharField(null=True)
```

**Job types eksisting:**
- `JOB_CHECK_ALERTS`
- `JOB_COLLECT_APIFY`
- `JOB_ANALYZE_SENTIMENT`

**Perlu tambah:** `JOB_PROCESS_NOTIFICATIONS`

---

### TBD-REPO-07: Kanal Notifikasi

**Model:** `NotificationDelivery` di `apps/analytics/models.py:987`

**Field eksisting:**
```python
recipient (FK User)
channel (CharField) — "email", "in_app"
status (CharField) — "pending", "sent", "failed"
message (TextField)
sent_at (DateTimeField)
```

**Kanal:** Email (SMTP settings) + in-app banner  
**Pengiriman:** Sinkron di view (blocking)

**Gap:**
- [NO] Tidak ada retry (failed = hilang)
- [NO] Tidak ada outbox pattern
- [NO] Tidak ada attempt_count, next_attempt_at

---

### TBD-REPO-08: Konvensi Test

**Framework:** Django `TestCase`  
**Lokasi:** `apps/*/tests/*.py`  
**Factory:** Manual factory di `setUp()`, tidak pakai library  
**Perintah:** `python manage.py test`  
**DB test:** SQLite (default), PostgreSQL untuk CI

**Pattern:**
```python
class AlertTestCase(TestCase):
    def setUp(self):
        self.project = Project.objects.create(...)
        self.user = User.objects.create_user(...)
    
    def test_something(self):
        """FR-XX-001: Description."""
        # Given
        # When
        # Then
```

**Baseline:** 886 tes, 0 gagal (verified 2026-12-09)

---

### TBD-REPO-09: App Tanggap

**App `tanggap` tidak ada.** Semua di `apps/analytics/`.

**Service layer:** Tidak ada. Perlu buat `apps/analytics/services.py`.

**Migrasi terakhir:** `apps/analytics/migrations/0027_*.py`

---

### TBD-REPO-10: Settings & Time Zone

**Settings:** `pantau/settings.py`  
**Time zone:** `TIME_ZONE = 'Asia/Jakarta'` (WIB)  
**USE_TZ:** `True` (simpan UTC, tampil WIB)  
**Language:** `LANGUAGE_CODE = 'id'`

Env var dari `.env` via `python-decouple`.

---

### TBD-REPO-11: Logging

**Konfigurasi:** `settings.py:LOGGING`  
**Format:** JSON structured log untuk produksi  
**Level:** DEBUG di dev, INFO di prod

Logger:
```python
import logging
logger = logging.getLogger(__name__)
logger.info("Alert transitioned", extra={
    "alert_id": alert.id,
    "from_status": from_status,
    "to_status": to_status,
    "actor": actor.username,
})
```

---

### TBD-REPO-12: Konflik Field Status

**Alert.status** sudah ada dengan 2 nilai (`ACTIVE`, `RESOLVED`).

**Keputusan:** Extend choices menjadi 5 nilai:
```python
# Tambahan
STATUS_NEW = "new"
STATUS_ACKNOWLEDGED = "acknowledged"
STATUS_ASSIGNED = "assigned"
# STATUS_RESOLVED tetap (backward compatible)
STATUS_REOPENED = "reopened"
```

Backfill: `ACTIVE` → `NEW`, `RESOLVED` tetap.

---

### TBD-REPO-13: CI/Lint

**GitHub Actions:** `.github/workflows/test.yml`  
**Lint:** `ruff`, `black`, `isort`  
**Pre-commit:** Ada hook untuk format

Semua PR MUST lulus CI sebelum merge.

---

### TBD-REPO-14: Dashboard Reusable

**Komponen:** `templates/analytics/components/chart_*.html`  
**Agregasi:** Raw SQL via `connection.cursor()` untuk performa

Bisa dipakai ulang untuk F-06 dashboard beban kerja.

---

### TBD-REPO-15: Evidence Contract (Opsional)

**Lokasi:** `apps/analytics/selectors.py:evidence_for_mention()`

Tidak relevan untuk Tanggap (itu untuk provenance capstone1).

---

### TBD-REPO-16: Kontribusi

**Template PR:** `.github/pull_request_template.md`  
**Branch:** `feature/tanggap-*`  
**Review:** Minimal 1 approval dari anggota lain

---

### TBD-REPO-17: Tipe/Severity Alert

**Alert.severity:**
- `LOW` — mention spike kecil
- `MEDIUM` — sentimen negatif >50%
- `HIGH` — isu sensitif keyword match
- `CRITICAL` — multiple threshold crossed

**Alert.alert_rule.rule_type:**
- `sentiment_threshold`
- `volume_spike`
- `keyword_match`

Dipakai untuk prioritas dan isi notifikasi.

---

## Kontrak Model AlertTransition

Disepakati ketiga anggota (Arnold/Ajie/Matthew):

```python
class AlertTransition(models.Model):
    """Audit log append-only untuk setiap transisi alert."""
    
    id = models.AutoField(primary_key=True)
    alert = models.ForeignKey(
        Alert,
        on_delete=models.PROTECT,  # Audit tidak boleh hilang
        related_name="transitions",
    )
    
    # Aksi yang dilakukan
    ACTION_CREATE = "create"
    ACTION_ACKNOWLEDGE = "acknowledge"
    ACTION_ASSIGN = "assign"
    ACTION_REASSIGN = "reassign"
    ACTION_RESOLVE = "resolve"
    ACTION_REOPEN = "reopen"
    ACTION_CONVERT = "convert"
    
    action = models.CharField(max_length=16, choices=[...])
    
    # Status transisi
    from_status = models.CharField(max_length=16, null=True)  # NULL untuk CREATE
    to_status = models.CharField(max_length=16)
    
    # Pelaku
    actor = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,  # NULL = sistem (scheduler)
    )
    
    # Assignment tracking
    assignee_from = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    assignee_to = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    
    # Catatan
    note = models.TextField(blank=True, default="")
    
    # Timestamp
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    
    class Meta:
        db_table = "analytics_alert_transition"
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["alert", "created_at"]),
        ]
    
    def save(self, *args, **kwargs):
        """Append-only: tolak update."""
        if self.pk:
            raise ValueError("AlertTransition tidak bisa diubah setelah dibuat")
        super().save(*args, **kwargs)
    
    def delete(self, *args, **kwargs):
        """Append-only: tolak delete."""
        raise ValueError("AlertTransition tidak bisa dihapus")
```

---

## Matriks Transisi (SRS §5.2)

**Yang DIIZINKAN:**

| Dari | Aksi | Ke | Actor | Guard |
|---|---|---|---|---|
| `NEW` | `acknowledge` | `ACKNOWLEDGED` | ANALYST, COORDINATOR | — |
| `ACKNOWLEDGED` | `assign` | `ASSIGNED` | ANALYST (self), COORDINATOR | assignee valid |
| `REOPENED` | `assign` | `ASSIGNED` | ANALYST (self), COORDINATOR | assignee valid |
| `ASSIGNED` | `reassign` | `ASSIGNED` | COORDINATOR | assignee_baru ≠ lama |
| `ASSIGNED` | `resolve` | `RESOLVED` | pemilik, COORDINATOR | note wajib |
| `RESOLVED` | `reopen` | `REOPENED` | ANALYST, COORDINATOR | note wajib, kosongkan assignee |
| `ACKNOWLEDGED`, `ASSIGNED`, `REOPENED` | `convert` | (sama) | ANALYST, COORDINATOR | belum punya Incident |

**Yang DITOLAK** (test eksplisit):
- `NEW` → `ASSIGNED` langsung
- `RESOLVED` → `ASSIGNED` langsung (harus lewat `REOPENED`)
- `ASSIGNED` → `ACKNOWLEDGED` (mundur)
- `NEW` → `RESOLVED` (skip langkah)

---

## Keputusan OQ

| OQ | Pertanyaan | Keputusan |
|---|---|---|
| OQ-01 | `NEW → ASSIGNED` langsung? | **Tidak.** Harus lewat `ACKNOWLEDGED`. |
| OQ-02 | Siapa yang boleh reopen? | ANALYST, COORDINATOR (project sama). |
| OQ-03 | Pemilik saat reopen? | **Dikosongkan** (harus assign ulang). |
| OQ-04 | Siklus status Incident? | Minimal `OPEN → CLOSED`. |
| OQ-05 | Banyak alert → 1 Incident? | **Tidak (1:1)**. |
| OQ-06 | Penerima notif alert baru? | Semua COORDINATOR project sama. |
| OQ-07 | Kanal notifikasi? | Email + in-app (eksisting). |
| OQ-08 | Note wajib? | **Wajib** untuk resolve/reopen. |
| OQ-09 | REVIEWER lihat War Room? | Ya, read-only. |
| OQ-10 | Unassign oleh analis? | **Tidak** (hanya reassign koordinator). |
| OQ-11 | Auto-reopen oleh mesin? | **Tidak** (manual saja). |

---

## Kriteria Selesai

- [x] Semua TBD-REPO-01...17 terisi
- [x] Kontrak `AlertTransition` disepakati ketiga anggota
- [x] Matriks transisi diverifikasi lengkap
- [x] OQ-01...11 diputuskan
- [x] File `00-discovery.md` ini di-review
- [x] Decision Log dimulai di SRS §15

---

## Decision Log

| Tanggal | Keputusan | Menggantikan |
|---|---|---|
| 2026-12-09 | App `tanggap` tidak dibuat, semua di `apps/analytics/` | TBD-REPO-09 |
| 2026-12-09 | Status alert extend (tambah 3 nilai), bukan replace | TBD-REPO-12 |
| 2026-12-09 | Backfill `ACTIVE` → `NEW`, `RESOLVED` tetap | DR-041 |
| 2026-12-09 | OQ-01...11 diputuskan sesuai tabel | Semua OQ |
| 2026-12-16 | Migrasi Plan 04 memakai nomor `0032_incident_alert_link` (bergantung pada `0031_alert_resolved_at` dari PR #53); layanan War Room menyelaraskan isolasi `AnalystProfile.project` (BUG-02) dengan fallback aman untuk profil legacy `project=None`; `IncidentEvent` append-only tetap mempertahankan `CASCADE` pada FK `incident` | Plan 04 Step 1–2 |
| 2026-12-15 | Route War Room Incident memakai `/insiden/<id>/war-room/` dan `/insiden/<id>/war-room/catat/` mengikuti mount root `pantau/urls.py` dan decorator `@require_page`/`@require_writer_role`/`@require_POST` | TBD-REPO-05, SRS §8.2 |
| 2026-12-15 | `ROLE_SUPER_ADMIN` ikut diizinkan pada `convert_alert_to_incident`, `add_incident_note`, dan `war_room_incident` selaras `FR-1A.3` dan akun demo `dewi.anjani` | TBD-REPO-03, SRS §9.2 |
| 2026-12-16 | Plan 06 memakai route `/peringatan/`, `/peringatan/<id>/`, dan 5 endpoint POST aksi terpisah (`@require_page("insiden")`, `@require_writer_role`, `@require_POST`) dengan `_active_alert_project` selaras BUG-02 (`AnalystProfile.project`), memakai field asli `Alert` (`rule`, `detail`, `triggered_at`) tanpa mengubah fungsi Plan 02–03 di `services.py` | TBD-REPO-01, TBD-REPO-05, SRS §8.2 |
| 2026-12-16 | Plan 08 menempatkan `get_workload_dashboard` di `apps/analytics/selectors.py`, route `/peringatan/beban-kerja/` dibatasi `ROLE_TENANT_ADMIN`/`ROLE_SUPER_ADMIN` dengan `_active_alert_project` (BUG-02), memakai visual bar CSS murni tanpa CDN, dan memetakan status legacy `active` ke bucket `Baru` agar rincian selalu konsisten dengan total | Plan 08, SRS §6.6, §9.2 |

---

## Next Step

**L1 bisa dimulai.** Arnold mulai migrasi dan service skeleton.

Blocker: **NONE**
