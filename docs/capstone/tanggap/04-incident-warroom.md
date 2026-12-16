# Plan 04 — Incident + War Room

**Status: SELESAI (2026-12-16)** · **Skema: ya (`0032_incident_alert_link`)** · **Pemilik: Ajie**

Konversi alert menjadi Incident, War Room dengan timeline gabungan AlertTransition + IncidentActivity.

---

## Prasyarat

Plan 01 merged. Checklist:
- [x] `AlertTransition` ada dan berfungsi
- [x] Baseline 901+ tes hijau

**L4 bisa paralel L2-L3** setelah L1 merged.

---

## Yang Harus Dikerjakan

### Step 1: Migrasi Incident

**Gap:** `Incident` sudah ada (auto-detect dari mentions), perlu tambah `alert` FK.

**File:** `apps/analytics/migrations/0030_incident_alert_link.py`

```python
# Tambah field nullable
Incident.add_field(
    "alert",
    models.OneToOneField(
        Alert,
        on_delete=models.PROTECT,  # Incident tidak boleh hilang jika alert dihapus
        null=True,  # Existing incidents tidak punya alert
        related_name="incident",
    )
)

# UniqueConstraint: satu alert max satu incident (DR-020)
# OneToOneField sudah enforce ini di DB level
```

**Migrasi mundur:** Drop field `alert` (aman, karena nullable).

**Verifikasi:** Incident lama (auto-detect) tetap berfungsi tanpa alert FK.

---

### Step 2: Model IncidentActivity

**Gap:** `IncidentEvent` sudah ada tetapi tidak append-only.

**Keputusan:** Extend `IncidentEvent` dengan override `save()`/`delete()` seperti `AlertTransition`.

**File:** `apps/analytics/models.py` (modify existing IncidentEvent)

```python
class IncidentEvent(models.Model):
    """Timeline append-only untuk Incident.
    
    Memenuhi FR-IN-004, FR-AU-005, DR-021.
    """
    
    incident = models.ForeignKey(
        Incident,
        on_delete=models.PROTECT,
        related_name="events",
    )
    
    # Extend kind choices
    KIND_DETECTED = "detected"
    KIND_ASSIGNED = "assigned"
    KIND_CLOSED = "closed"
    KIND_REOPENED = "reopened"
    KIND_NOTE = "note"  # Manual note dari War Room
    KIND_CONVERTED = "converted"  # NEW: dari convert_alert_to_incident
    
    kind = models.CharField(max_length=32, choices=[...])
    description = models.TextField()
    logged_by = models.CharField(max_length=150, null=True)  # Username atau "system"
    occurred_at = models.DateTimeField(auto_now_add=True, db_index=True)
    
    class Meta:
        ordering = ["occurred_at", "id"]
        indexes = [
            models.Index(fields=["incident", "occurred_at", "id"]),
        ]
    
    def save(self, *args, **kwargs):
        """FR-AU-005: Append-only."""
        if self.pk:
            raise ValueError("IncidentEvent tidak bisa diubah")
        super().save(*args, **kwargs)
    
    def delete(self, *args, **kwargs):
        """FR-AU-005: Append-only."""
        raise ValueError("IncidentEvent tidak bisa dihapus")
```

**Migrasi:** `0031_incident_event_append_only.py` (data migration untuk add override).

---

### Step 3: Service Convert

**File:** `apps/analytics/services.py`

```python
@transaction.atomic
def convert_alert_to_incident(
    alert_id: int,
    actor: User,
    title: str = None,
    note: str = ""
) -> Incident:
    """FR-IN-001: Konversi alert menjadi Incident.
    
    Guard:
    - Status alert MUST = ACKNOWLEDGED, ASSIGNED, atau REOPENED
    - Alert belum punya Incident (1:1)
    - Actor MUST = ANALYST atau COORDINATOR
    
    Status alert TIDAK berubah (DD-06).
    
    Returns:
        Incident baru dengan alert FK terisi
        
    Raises:
        AlreadyConvertedError: Alert sudah punya Incident
        InvalidTransitionError: Status NEW atau RESOLVED (tidak bisa convert)
    """
    # Lock + tenant
    alert = (
        Alert.objects
        .select_for_update()
        .select_related('project')
        .get(pk=alert_id, project=get_active_project_for_user(actor))
    )
    
    # RBAC
    if not has_role(actor, ['ANALYST', 'COORDINATOR']):
        raise PermissionDenied("Hanya analis atau koordinator")
    
    # Guard: status valid untuk convert
    if alert.status not in [
        Alert.STATUS_ACKNOWLEDGED,
        Alert.STATUS_ASSIGNED,
        Alert.STATUS_REOPENED,
    ]:
        raise InvalidTransitionError(
            alert.status,
            "convert",
            "Alert hanya bisa dikonversi dari status ACKNOWLEDGED/ASSIGNED/REOPENED"
        )
    
    # Guard: belum punya incident (FR-IN-002)
    if hasattr(alert, 'incident') and alert.incident is not None:
        raise AlreadyConvertedError(
            f"Alert #{alert.id} sudah dikonversi menjadi Incident #{alert.incident.id}"
        )
    
    # Title default dari alert
    if not title:
        title = alert.title or f"Insiden dari Alert #{alert.id}"
    
    # Buat Incident
    incident = Incident.objects.create(
        project=alert.project,
        alert=alert,  # 1:1 link
        title=title,
        status=Incident.STATUS_OPEN,
        created_by=actor,
    )
    
    # Audit: AlertTransition CONVERT (status tidak berubah)
    AlertTransition.objects.create(
        alert=alert,
        action=AlertTransition.ACTION_CONVERT,
        from_status=alert.status,
        to_status=alert.status,  # Tidak berubah
        actor=actor,
        note=note or f"Dikonversi menjadi Incident #{incident.id}",
    )
    
    # Audit: IncidentEvent CONVERTED
    IncidentEvent.objects.create(
        incident=incident,
        kind=IncidentEvent.KIND_CONVERTED,
        description=f"Dibuat dari Alert #{alert.id}: {alert.title}",
        logged_by=actor.username,
    )
    
    logger.info(
        "Alert converted to Incident",
        extra={
            "alert_id": alert.id,
            "incident_id": incident.id,
            "actor": actor.username,
        }
    )
    
    return incident


def add_incident_note(incident_id: int, actor: User, body: str) -> IncidentEvent:
    """FR-IN-005: Tambah catatan manual di War Room.
    
    Raises:
        PermissionDenied: Actor bukan ANALYST/COORDINATOR
    """
    if not body or not body.strip():
        raise ValueError("Catatan tidak boleh kosong")
    
    # Tenant check
    incident = Incident.objects.select_related('project').get(
        pk=incident_id,
        project=get_active_project_for_user(actor)
    )
    
    # RBAC
    if not has_role(actor, ['ANALYST', 'COORDINATOR']):
        raise PermissionDenied("Hanya analis atau koordinator")
    
    # Buat event
    event = IncidentEvent.objects.create(
        incident=incident,
        kind=IncidentEvent.KIND_NOTE,
        description=body,
        logged_by=actor.username,
    )
    
    return event


def close_incident(incident_id: int, actor: User, note: str = "") -> Incident:
    """FR-IN-006: Tutup incident (Should).
    
    Penutupan Incident TIDAK otomatis resolve alert (DD-06).
    """
    incident = Incident.objects.select_related('project', 'alert').get(
        pk=incident_id,
        project=get_active_project_for_user(actor)
    )
    
    # RBAC: coordinator atau pembuat
    is_creator = incident.created_by == actor
    is_coordinator = has_role(actor, ['COORDINATOR'])
    
    if not (is_creator or is_coordinator):
        raise PermissionDenied("Hanya koordinator atau pembuat incident")
    
    incident.status = Incident.STATUS_CLOSED
    incident.closed_at = timezone.now()
    incident.save(update_fields=['status', 'closed_at'])
    
    # Event
    IncidentEvent.objects.create(
        incident=incident,
        kind=IncidentEvent.KIND_CLOSED,
        description=note or "Incident ditutup",
        logged_by=actor.username,
    )
    
    return incident
```

---

### Step 4: War Room Timeline

**Lokasi:** `apps/analytics/selectors.py` (atau di service)

```python
def get_war_room_timeline(incident_id: int, actor: User) -> list:
    """FR-IN-004: Timeline gabungan AlertTransition + IncidentEvent.
    
    Returns:
        List[dict] dengan keys: timestamp, kind, actor, title, body, source_id
        
    DD-03: Query gabungan, bukan copy baris.
    """
    from django.db.models import Q, Value, CharField
    
    # Tenant check
    incident = Incident.objects.select_related('project', 'alert').get(
        pk=incident_id,
        project=get_active_project_for_user(actor)
    )
    
    if not incident.alert:
        # Incident lama tanpa alert (auto-detect)
        # Hanya tampilkan IncidentEvent
        events = incident.events.all()
        return [
            {
                'timestamp': e.occurred_at,
                'kind': 'incident_event',
                'actor': e.logged_by,
                'title': e.get_kind_display(),
                'body': e.description,
                'source_id': e.id,
            }
            for e in events
        ]
    
    # Incident dari alert: gabungkan timeline
    alert = incident.alert
    
    # AlertTransition
    alert_transitions = AlertTransition.objects.filter(alert=alert).annotate(
        timeline_kind=Value('alert_transition', output_field=CharField()),
    ).values(
        'id', 'created_at', 'timeline_kind', 'action', 'from_status',
        'to_status', 'actor__username', 'note'
    )
    
    # IncidentEvent
    incident_events = incident.events.all().annotate(
        timeline_kind=Value('incident_event', output_field=CharField()),
    ).values(
        'id', 'occurred_at', 'timeline_kind', 'kind', 'description',
        'logged_by'
    )
    
    # Gabung dan sort
    timeline = []
    
    for t in alert_transitions:
        timeline.append({
            'timestamp': t['created_at'],
            'kind': 'alert_transition',
            'actor': t['actor__username'],
            'title': f"Alert {t['action']}: {t['from_status']} → {t['to_status']}",
            'body': t['note'],
            'source_id': f"alert_trans_{t['id']}",
        })
    
    for e in incident_events:
        timeline.append({
            'timestamp': e['occurred_at'],
            'kind': 'incident_event',
            'actor': e['logged_by'],
            'title': e['kind'].replace('_', ' ').title(),
            'body': e['description'],
            'source_id': f"incident_event_{e['id']}",
        })
    
    # Sort kronologis (FR-IN-004)
    timeline.sort(key=lambda x: (x['timestamp'], x['source_id']))
    
    return timeline
```

---

### Step 5: View + Template War Room

**File:** `apps/analytics/views.py`

```python
@login_required
@page_permission_required('view_incident')
def war_room_incident(request, incident_id):
    """FR-IN-004, FR-IN-007: War Room dengan timeline gabungan."""
    from apps.analytics.services import get_war_room_timeline, add_incident_note
    
    # Tenant isolation built-in di get_war_room_timeline
    try:
        incident = Incident.objects.select_related('project', 'alert').get(
            pk=incident_id,
            project=get_active_project(request)
        )
    except Incident.DoesNotExist:
        return HttpResponseNotFound("Incident tidak ditemukan")
    
    # Timeline
    timeline = get_war_room_timeline(incident_id, request.user)
    
    # Form catatan (POST)
    if request.method == 'POST':
        body = request.POST.get('body', '').strip()
        if body:
            try:
                add_incident_note(incident_id, request.user, body)
                messages.success(request, "Catatan ditambahkan")
                return redirect('analytics:war_room_incident', incident_id=incident_id)
            except PermissionDenied as e:
                messages.error(request, str(e))
        else:
            messages.error(request, "Catatan tidak boleh kosong")
    
    # RBAC: check write permission
    can_add_note = has_role(request.user, ['ANALYST', 'COORDINATOR'])
    
    return render(request, 'analytics/war_room_incident.html', {
        'incident': incident,
        'timeline': timeline,
        'can_add_note': can_add_note,
    })
```

**File baru:** `templates/analytics/war_room_incident.html`

```django
{% extends "core/base_dashboard.html" %}

{% block content %}
<div class="container-fluid">
  <div class="row">
    <div class="col-12">
      <h2>War Room: {{ incident.title }}</h2>
      
      <div class="card mb-3">
        <div class="card-body">
          <dl class="row">
            <dt class="col-sm-3">Status</dt>
            <dd class="col-sm-9">
              <span class="badge bg-{{ incident.status == 'open'|yesno:'danger,secondary' }}">
                {{ incident.get_status_display }}
              </span>
            </dd>
            
            {% if incident.alert %}
            <dt class="col-sm-3">Alert Asal</dt>
            <dd class="col-sm-9">
              <a href="{% url 'analytics:alert_detail' incident.alert.id %}">
                Alert #{{ incident.alert.id }}: {{ incident.alert.title }}
              </a>
              (Status: {{ incident.alert.get_status_display }})
            </dd>
            {% endif %}
            
            <dt class="col-sm-3">Dibuat</dt>
            <dd class="col-sm-9">{{ incident.created_at|date:"d M Y H:i" }} WIB</dd>
            
            <dt class="col-sm-3">Pembuat</dt>
            <dd class="col-sm-9">{{ incident.created_by.username }}</dd>
          </dl>
        </div>
      </div>
      
      <!-- Timeline -->
      <div class="card">
        <div class="card-header">
          <h5>Timeline & Aktivitas</h5>
        </div>
        <div class="card-body">
          {% for entry in timeline %}
          <div class="timeline-entry mb-3 pb-3 border-bottom">
            <div class="d-flex justify-content-between">
              <strong>{{ entry.title }}</strong>
              <small class="text-muted">
                {{ entry.timestamp|date:"d M Y H:i" }} WIB
              </small>
            </div>
            
            {% if entry.body %}
            <p class="mt-2 mb-1">{{ entry.body }}</p>
            {% endif %}
            
            {% if entry.actor %}
            <small class="text-muted">— {{ entry.actor }}</small>
            {% endif %}
          </div>
          {% empty %}
          <p class="text-muted">Belum ada aktivitas.</p>
          {% endfor %}
        </div>
      </div>
      
      <!-- Form catatan -->
      {% if can_add_note %}
      <div class="card mt-3">
        <div class="card-header">
          <h6>Tambah Catatan</h6>
        </div>
        <div class="card-body">
          <form method="post">
            {% csrf_token %}
            <div class="mb-3">
              <textarea name="body" class="form-control" rows="3" 
                        placeholder="Tulis catatan koordinasi atau update..." required></textarea>
            </div>
            <button type="submit" class="btn btn-primary">Tambah Catatan</button>
          </form>
        </div>
      </div>
      {% endif %}
      
    </div>
  </div>
</div>
{% endblock %}
```

**URL:** `apps/analytics/urls.py`

```python
path('incidents/<int:incident_id>/war-room/', war_room_incident, name='war_room_incident'),
```

---

### Step 6: Test

**File:** `apps/analytics/tests/test_war_room.py` (new)

```python
class ConvertTestCase(TestCase):
    """Test convert_alert_to_incident()."""
    
    def test_FR_IN_001_convert_from_acknowledged_success(self):
        """FR-IN-001: Alert ACKNOWLEDGED bisa dikonversi."""
        from apps.analytics.services import convert_alert_to_incident
        
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        
        incident = convert_alert_to_incident(
            alert.id,
            self.analyst,
            title="Insiden Banjir Kulon Progo"
        )
        
        self.assertIsNotNone(incident)
        self.assertEqual(incident.alert, alert)
        self.assertEqual(incident.title, "Insiden Banjir Kulon Progo")
        self.assertEqual(incident.status, Incident.STATUS_OPEN)
        
        # Alert status tidak berubah (DD-06)
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ACKNOWLEDGED)
    
    def test_FR_IN_002_convert_twice_rejected(self):
        """FR-IN-002: Satu alert max satu incident."""
        from apps.analytics.services import convert_alert_to_incident
        from apps.analytics.exceptions import AlreadyConvertedError
        
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        
        # Convert pertama
        incident1 = convert_alert_to_incident(alert.id, self.analyst)
        
        # Convert kedua → error
        with self.assertRaises(AlreadyConvertedError):
            convert_alert_to_incident(alert.id, self.analyst)
        
        # Hanya satu incident
        self.assertEqual(Incident.objects.filter(alert=alert).count(), 1)
    
    def test_FR_IN_001_convert_from_new_rejected(self):
        """FR-IN-001: NEW tidak bisa dikonversi (belum acknowledged)."""
        from apps.analytics.services import convert_alert_to_incident
        from apps.analytics.exceptions import InvalidTransitionError
        
        alert = self._create_alert(status=Alert.STATUS_NEW)
        
        with self.assertRaises(InvalidTransitionError):
            convert_alert_to_incident(alert.id, self.analyst)
    
    def test_FR_IN_003_convert_creates_audit_both_sides(self):
        """FR-IN-003: Konversi menulis AlertTransition + IncidentEvent atomik."""
        from apps.analytics.services import convert_alert_to_incident
        
        alert = self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst)
        
        incident = convert_alert_to_incident(alert.id, self.analyst, note="Perlu koordinasi")
        
        # AlertTransition CONVERT
        trans = AlertTransition.objects.get(alert=alert, action=AlertTransition.ACTION_CONVERT)
        self.assertEqual(trans.from_status, Alert.STATUS_ASSIGNED)
        self.assertEqual(trans.to_status, Alert.STATUS_ASSIGNED)  # Tidak berubah
        
        # IncidentEvent CONVERTED
        event = incident.events.get(kind=IncidentEvent.KIND_CONVERTED)
        self.assertIn(str(alert.id), event.description)


class WarRoomTimelineTestCase(TestCase):
    """Test get_war_room_timeline()."""
    
    def test_FR_IN_004_timeline_includes_all_alert_transitions(self):
        """FR-IN-004: Timeline membawa seluruh transisi alert asal."""
        from apps.analytics.services import (
            acknowledge_alert,
            assign_alert,
            resolve_alert,
            reopen_alert,
            convert_alert_to_incident,
            get_war_room_timeline,
        )
        
        # Create alert dengan 4 transisi
        alert = self._create_alert(status=Alert.STATUS_NEW)
        acknowledge_alert(alert.id, self.analyst)
        assign_alert(alert.id, self.analyst, self.analyst)
        resolve_alert(alert.id, self.analyst, note="Done")
        reopen_alert(alert.id, self.coordinator, note="Issue kembali")
        
        # Convert
        incident = convert_alert_to_incident(alert.id, self.analyst)
        
        # Timeline
        timeline = get_war_room_timeline(incident.id, self.analyst)
        
        # Harus ada 5 alert trans + 1 incident event CONVERTED = 6
        self.assertEqual(len(timeline), 6)
        
        # Urutan kronologis
        timestamps = [e['timestamp'] for e in timeline]
        self.assertEqual(timestamps, sorted(timestamps))
    
    def test_FR_IN_008_transitions_after_convert_still_appear(self):
        """FR-IN-008: Transisi setelah konversi tetap muncul di War Room."""
        from apps.analytics.services import (
            acknowledge_alert,
            convert_alert_to_incident,
            assign_alert,
            get_war_room_timeline,
        )
        
        alert = self._create_alert(status=Alert.STATUS_NEW)
        acknowledge_alert(alert.id, self.analyst)
        
        # Convert
        incident = convert_alert_to_incident(alert.id, self.analyst)
        
        # Transisi SETELAH convert
        assign_alert(alert.id, self.coordinator, self.analyst)
        
        # Timeline harus include transisi baru
        timeline = get_war_room_timeline(incident.id, self.analyst)
        
        # ACK + CONVERT + ASSIGN = 3
        self.assertGreaterEqual(len(timeline), 3)
        
        # Entry terakhir adalah ASSIGN
        last_entry = timeline[-1]
        self.assertIn('assign', last_entry['title'].lower())
    
    def test_FR_IN_005_add_note_creates_event(self):
        """FR-IN-005: Catatan manual muncul di timeline."""
        from apps.analytics.services import (
            convert_alert_to_incident,
            add_incident_note,
            get_war_room_timeline,
        )
        
        alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        incident = convert_alert_to_incident(alert.id, self.analyst)
        
        # Tambah catatan
        add_incident_note(
            incident.id,
            self.coordinator,
            body="Sudah hubungi BPBD, koordinasi besok pagi"
        )
        
        timeline = get_war_room_timeline(incident.id, self.analyst)
        
        # Harus ada entry NOTE
        note_entries = [e for e in timeline if e['kind'] == 'incident_event' and 'bpbd' in e['body'].lower()]
        self.assertEqual(len(note_entries), 1)
    
    def test_NFR_PERF_003_war_room_no_n_plus_1(self):
        """NFR-PERF-003: War Room tanpa N+1 query."""
        from apps.analytics.services import convert_alert_to_incident, get_war_room_timeline
        
        # Buat 50 transisi
        alert = self._create_alert(status=Alert.STATUS_NEW)
        for i in range(50):
            AlertTransition.objects.create(
                alert=alert,
                action=AlertTransition.ACTION_ACKNOWLEDGE,
                from_status=Alert.STATUS_NEW,
                to_status=Alert.STATUS_ACKNOWLEDGED,
            )
        
        incident = convert_alert_to_incident(alert.id, self.analyst)
        
        with self.assertNumQueries(3):  # 1 incident, 1 alert_trans, 1 incident_event
            timeline = get_war_room_timeline(incident.id, self.analyst)
        
        self.assertGreater(len(timeline), 50)


class IncidentEventAppendOnlyTestCase(TestCase):
    """Test append-only IncidentEvent."""
    
    def test_DR_021_incident_event_append_only(self):
        """DR-021: IncidentEvent tidak bisa edit/delete."""
        incident = self._create_incident()
        event = IncidentEvent.objects.create(
            incident=incident,
            kind=IncidentEvent.KIND_NOTE,
            description="Test",
            logged_by="test",
        )
        
        # Update rejected
        event.description = "Modified"
        with self.assertRaises(ValueError, msg="tidak bisa diubah"):
            event.save()
        
        # Delete rejected
        with self.assertRaises(ValueError, msg="tidak bisa dihapus"):
            event.delete()
```

**Test count:** +20 tes

---

## Mutation Check

| Mutasi | Test yang harus gagal |
|---|---|
| Alert FK di Incident dihapus | Migrasi gagal |
| 1:1 constraint dihapus | `test_convert_twice_rejected` (dua incident bisa dibuat) |
| Status alert berubah saat convert | `test_convert_from_acknowledged_success` (status ≠ ACK) |
| AlertTransition CONVERT tidak ditulis | `test_convert_creates_audit_both_sides` |
| Timeline tidak include alert transitions | `test_timeline_includes_all_alert_transitions` |
| `save()` override dihapus IncidentEvent | `test_incident_event_append_only` |

---

## Jebakan

**Incident lama tanpa alert.** Auto-detect incident tetap jalan. War Room harus handle `incident.alert == None`.

**Timeline query N+1.** Pakai `.values()` atau `select_related`, jangan loop per-entry.

**Sort unstable untuk timestamp sama.** Tie-break dengan `source_id` untuk urutan deterministik.

**OneToOneField vs FK.** OneToOne sudah enforce 1:1 di DB, tidak perlu constraint tambahan.

---

## Kriteria Selesai

1. Test suite hijau: 941 + 20 = 961 tes
2. Baseline tetap hijau
3. Mutation check: 6 mutasi tertangkap
4. War Room manual test: convert → tambah note → timeline lengkap
5. Incident lama (tanpa alert) tetap bisa dibuka tanpa error
6. Code review: Arnold + Matthew approve

---

## Perkiraan

**4 hari:**
- Hari 1: Migrasi Incident.alert + IncidentEvent append-only
- Hari 2: Service convert + close
- Hari 3: Timeline selector (DD-03)
- Hari 4: View + template + test (20 tes)

---

## Next Step

**L6 bisa mulai** setelah L4 merged. Ajie lanjut UI alert list/detail.

---

## Catatan Realisasi (2026-12-15)

Penyesuaian faktual terhadap codebase berjalan (sesuai SRS §0.1):

- **Migrasi:** `apps/analytics/migrations/0032_incident_alert_link.py` (dinomori `0032` setelah PR #53 `staging` menambahkan `0031_alert_resolved_at.py`). Menambahkan `Incident.alert` (`OneToOneField`, `null=True`, `blank=True`, `on_delete=PROTECT`, `related_name="incident"`) dan `IncidentEvent.KIND_CONVERTED`.
- **Kompatibilitas BUG-02 (`AnalystProfile.project`):** `convert_alert_to_incident`, `add_incident_note`, dan `get_war_room_timeline` menggunakan `_resolve_war_room_project(actor)` (`select_related('analyst_profile__project', 'analyst_profile__tenant')`) sehingga menegakkan isolasi lintas-proyek dalam satu tenant sekaligus tetap kompatibel dengan profil legacy/demo (`project=None`).
- **Kompatibilitas `Incident` & `IncidentEvent` eksisting:**
  - `IncidentEvent` dibuat append-only (`save()` menolak baris lama dengan `not self._state.adding`, `delete()` selalu menolak `ValueError`), sementara `on_delete=CASCADE` pada FK `incident` dipertahankan agar teardown/test `Incident` eksisting tetap utuh.
  - Lifecycle status Incident eksisting tetap memakai `apps/analytics/incidents.py` tanpa menambah field baru yang tidak diperlukan di Plan 04.
- **URL & Decorator:** Mengikuti mount root `pantau/urls.py` (konsisten dengan `/insiden/<id>/`):
  - `GET /insiden/<int:incident_id>/war-room/` (`analytics:war_room_incident`, `@require_page("insiden")`, `@require_GET`).
  - `POST /insiden/<int:incident_id>/war-room/catat/` (`analytics:war_room_incident_note`, `@require_page("insiden")`, `@require_writer_role`, `@require_POST`, `record_audit_entry`).
  - Satu tautan **Buka War Room** ditambahkan pada `templates/analytics/insiden_detail.html`; `templates/analytics/war_room.html` tidak diubah.
  - Tautan ke `analytics:alert_detail` di blok Alert Asal memakai `reverse()` dengan fallback aman (`None`) sampai Plan 06 mendarat.
- **RBAC `super_admin`:** `AnalystProfile.ROLE_SUPER_ADMIN` disertakan bersama `ROLE_ANALYST` dan `ROLE_TENANT_ADMIN` pada `convert_alert_to_incident`, `add_incident_note`, dan `war_room_incident` agar selaras dengan `FR-1A.3` di `apps/core/permissions.py` dan mendukung akun demo `dewi.anjani`.
- **Verifikasi:**
  - Commit TDD di branch `feat/tanggap-incident-warroom`: `50de88a`, `8e615e9`, `d417c34`.
  - Total tes: baseline `953` → `991` (**+38 tes**: 37 di `test_war_room.py` + 1 di `test_incident_alert_migration.py`).
  - Uji migrasi `0031 → 0030 → 0031` dengan 2 tenant terverifikasi di PostgreSQL 17.12 (`docker-compose.test.yml`); full suite `989/989 OK` di PostgreSQL 17.12 (0 skipped), dilanjutkan `53/53 OK` pada `test_war_room` + `test_alert_lifecycle` setelah +2 tes `super_admin`.
  - `makemigrations --check --dry-run` dan `check --deploy --fail-level WARNING` bersih; manual browser check lulus.
