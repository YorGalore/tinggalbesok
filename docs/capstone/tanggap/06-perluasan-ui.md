# Plan 06 — Perluasan UI

**Status: SELESAI (2026-12-16)** · **Skema: tidak** · **Pemilik: Ajie**

Tambah view dan template untuk daftar alert dengan filter, detail alert dengan riwayat transisi, tombol aksi conditional.

---

## Prasyarat

Plan 02-04 merged. Checklist:
- [x] Service layer berfungsi (acknowledge, assign, resolve, reopen, convert)
- [x] War Room berfungsi
- [x] Baseline 961+ tes hijau

---

## Yang Harus Dikerjakan

### Step 1: View Alert List dengan Filter

**File:** `apps/analytics/views.py` (extend existing `alerts_view`)

```python
@login_required
@page_permission_required('view_alert')
def alert_list(request):
    """FR-UI-001: Daftar alert dengan filter status/pemilik/"milik saya"."""
    project = get_active_project(request)
    
    # Base queryset (tenant isolation)
    queryset = (
        Alert.objects
        .filter(project=project)
        .select_related('assignee', 'alert_rule')
        .order_by('-status_changed_at', '-created_at')
    )
    
    # Filter status
    status_filter = request.GET.get('status', '')
    if status_filter:
        queryset = queryset.filter(status=status_filter)
    
    # Filter pemilik
    assignee_filter = request.GET.get('assignee', '')
    if assignee_filter == 'me':
        # "Milik saya"
        queryset = queryset.filter(assignee=request.user)
    elif assignee_filter == 'unassigned':
        # Belum ditugaskan
        queryset = queryset.filter(
            status__in=[Alert.STATUS_NEW, Alert.STATUS_ACKNOWLEDGED, Alert.STATUS_REOPENED],
            assignee__isnull=True
        )
    elif assignee_filter.isdigit():
        # User ID tertentu
        queryset = queryset.filter(assignee_id=int(assignee_filter))
    
    # Pagination
    paginator = Paginator(queryset, 25)
    page_number = request.GET.get('page', 1)
    alerts = paginator.get_page(page_number)
    
    # Analis list untuk filter dropdown
    analysts = User.objects.filter(
        analystprofile__project=project,
        analystprofile__role__in=['ANALYST', 'COORDINATOR'],
        is_active=True,
    ).order_by('username')
    
    # Counts per status
    status_counts = {
        Alert.STATUS_NEW: queryset.filter(status=Alert.STATUS_NEW).count(),
        Alert.STATUS_ACKNOWLEDGED: queryset.filter(status=Alert.STATUS_ACKNOWLEDGED).count(),
        Alert.STATUS_ASSIGNED: queryset.filter(status=Alert.STATUS_ASSIGNED).count(),
        Alert.STATUS_RESOLVED: queryset.filter(status=Alert.STATUS_RESOLVED).count(),
        Alert.STATUS_REOPENED: queryset.filter(status=Alert.STATUS_REOPENED).count(),
    }
    
    return render(request, 'analytics/alert_list.html', {
        'alerts': alerts,
        'analysts': analysts,
        'status_filter': status_filter,
        'assignee_filter': assignee_filter,
        'status_counts': status_counts,
        'status_choices': Alert.STATUS_CHOICES,
    })
```

**Template baru:** `templates/analytics/alert_list.html`

```django
{% extends "core/base_dashboard.html" %}

{% block content %}
<div class="container-fluid">
  <div class="row mb-3">
    <div class="col-md-12">
      <h2>Daftar Alert</h2>
    </div>
  </div>
  
  <!-- Filter -->
  <div class="row mb-3">
    <div class="col-md-12">
      <div class="card">
        <div class="card-body">
          <form method="get" class="row g-3">
            <div class="col-md-3">
              <label class="form-label">Status</label>
              <select name="status" class="form-select">
                <option value="">Semua</option>
                {% for value, label in status_choices %}
                <option value="{{ value }}" {% if status_filter == value %}selected{% endif %}>
                  {{ label }} ({{ status_counts|get_item:value|default:0 }})
                </option>
                {% endfor %}
              </select>
            </div>
            
            <div class="col-md-3">
              <label class="form-label">Pemilik</label>
              <select name="assignee" class="form-select">
                <option value="">Semua</option>
                <option value="me" {% if assignee_filter == 'me' %}selected{% endif %}>
                  Milik Saya
                </option>
                <option value="unassigned" {% if assignee_filter == 'unassigned' %}selected{% endif %}>
                  Belum Ditugaskan
                </option>
                <optgroup label="Analis">
                  {% for analyst in analysts %}
                  <option value="{{ analyst.id }}" {% if assignee_filter == analyst.id|stringformat:'s' %}selected{% endif %}>
                    {{ analyst.username }}
                  </option>
                  {% endfor %}
                </optgroup>
              </select>
            </div>
            
            <div class="col-md-2 d-flex align-items-end">
              <button type="submit" class="btn btn-primary">Filter</button>
              <a href="{% url 'analytics:alert_list' %}" class="btn btn-secondary ms-2">Reset</a>
            </div>
          </form>
        </div>
      </div>
    </div>
  </div>
  
  <!-- Tabel -->
  <div class="row">
    <div class="col-md-12">
      <div class="card">
        <div class="card-body">
          <table class="table table-hover">
            <thead>
              <tr>
                <th>ID</th>
                <th>Judul</th>
                <th>Status</th>
                <th>Severity</th>
                <th>Pemilik</th>
                <th>Terakhir Diubah</th>
                <th>Aksi</th>
              </tr>
            </thead>
            <tbody>
              {% for alert in alerts %}
              <tr>
                <td>{{ alert.id }}</td>
                <td>
                  <a href="{% url 'analytics:alert_detail' alert.id %}">
                    {{ alert.title|truncatewords:10 }}
                  </a>
                </td>
                <td>
                  <span class="badge bg-{% if alert.status == 'new' %}danger{% elif alert.status == 'assigned' %}primary{% elif alert.status == 'resolved' %}success{% else %}secondary{% endif %}">
                    {{ alert.get_status_display }}
                  </span>
                </td>
                <td>
                  <span class="badge bg-{% if alert.severity == 'critical' %}danger{% elif alert.severity == 'high' %}warning{% else %}info{% endif %}">
                    {{ alert.get_severity_display }}
                  </span>
                </td>
                <td>
                  {% if alert.assignee %}
                    {{ alert.assignee.username }}
                  {% else %}
                    <em class="text-muted">Belum ditugaskan</em>
                  {% endif %}
                </td>
                <td>{{ alert.status_changed_at|date:"d M Y H:i"|default:"—" }}</td>
                <td>
                  <a href="{% url 'analytics:alert_detail' alert.id %}" class="btn btn-sm btn-outline-primary">
                    Detail
                  </a>
                </td>
              </tr>
              {% empty %}
              <tr>
                <td colspan="7" class="text-center text-muted">
                  Tidak ada alert dengan filter ini.
                </td>
              </tr>
              {% endfor %}
            </tbody>
          </table>
          
          <!-- Pagination -->
          {% if alerts.has_other_pages %}
          <nav>
            <ul class="pagination">
              {% if alerts.has_previous %}
              <li class="page-item">
                <a class="page-link" href="?page={{ alerts.previous_page_number }}&status={{ status_filter }}&assignee={{ assignee_filter }}">Previous</a>
              </li>
              {% endif %}
              
              <li class="page-item disabled">
                <span class="page-link">Page {{ alerts.number }} of {{ alerts.paginator.num_pages }}</span>
              </li>
              
              {% if alerts.has_next %}
              <li class="page-item">
                <a class="page-link" href="?page={{ alerts.next_page_number }}&status={{ status_filter }}&assignee={{ assignee_filter }}">Next</a>
              </li>
              {% endif %}
            </ul>
          </nav>
          {% endif %}
        </div>
      </div>
    </div>
  </div>
</div>
{% endblock %}
```

---

### Step 2: View Alert Detail dengan Riwayat

**File:** `apps/analytics/views.py`

```python
@login_required
@page_permission_required('view_alert')
def alert_detail(request, alert_id):
    """FR-UI-003: Detail alert dengan riwayat transisi dan tombol aksi."""
    from apps.analytics.services import (
        acknowledge_alert,
        assign_alert,
        resolve_alert,
        reopen_alert,
        convert_alert_to_incident,
    )
    from apps.analytics.exceptions import (
        InvalidTransitionError,
        InvalidAssigneeError,
        NoteRequiredError,
    )
    
    project = get_active_project(request)
    
    try:
        alert = (
            Alert.objects
            .select_related('assignee', 'project', 'alert_rule')
            .prefetch_related('transitions__actor')
            .get(pk=alert_id, project=project)
        )
    except Alert.DoesNotExist:
        return HttpResponseNotFound("Alert tidak ditemukan")
    
    # Riwayat transisi (FR-UI-003)
    transitions = alert.transitions.all().order_by('-created_at')
    
    # Incident (bila ada)
    incident = getattr(alert, 'incident', None)
    
    # Tombol aksi (FR-UI-002: conditional)
    actions = _get_available_actions(alert, request.user)
    
    # Handle POST (aksi)
    if request.method == 'POST':
        action = request.POST.get('action')
        note = request.POST.get('note', '').strip()
        
        try:
            if action == 'acknowledge':
                acknowledge_alert(alert.id, request.user, note)
                messages.success(request, "Alert berhasil di-acknowledge")
            
            elif action == 'assign_self':
                assign_alert(alert.id, request.user, request.user, note)
                messages.success(request, "Alert berhasil diambil")
            
            elif action == 'resolve':
                if not note:
                    raise NoteRequiredError("Catatan wajib diisi")
                resolve_alert(alert.id, request.user, note)
                messages.success(request, "Alert berhasil diselesaikan")
            
            elif action == 'reopen':
                if not note:
                    raise NoteRequiredError("Catatan wajib diisi")
                reopen_alert(alert.id, request.user, note)
                messages.success(request, "Alert dibuka kembali")
            
            elif action == 'convert':
                incident = convert_alert_to_incident(alert.id, request.user, note=note)
                messages.success(request, f"Alert dikonversi menjadi Incident #{incident.id}")
                return redirect('analytics:war_room_incident', incident_id=incident.id)
            
            else:
                messages.error(request, "Aksi tidak dikenal")
            
            return redirect('analytics:alert_detail', alert_id=alert.id)
        
        except InvalidTransitionError as e:
            messages.error(request, f"Tidak dapat {action}: {str(e)}")
        except InvalidAssigneeError as e:
            messages.error(request, str(e))
        except NoteRequiredError as e:
            messages.error(request, str(e))
        except PermissionDenied as e:
            messages.error(request, str(e))
    
    return render(request, 'analytics/alert_detail.html', {
        'alert': alert,
        'transitions': transitions,
        'incident': incident,
        'actions': actions,
    })


def _get_available_actions(alert: Alert, user: User) -> list:
    """FR-UI-002: Tombol aksi yang diizinkan untuk user dan status saat ini."""
    actions = []
    
    user_role = getattr(user.analystprofile, 'role', None) if hasattr(user, 'analystprofile') else None
    is_analyst = user_role in ['ANALYST', 'COORDINATOR']
    is_coordinator = user_role == 'COORDINATOR'
    is_owner = alert.assignee == user
    
    # Acknowledge
    if alert.status == Alert.STATUS_NEW and is_analyst:
        actions.append({
            'id': 'acknowledge',
            'label': 'Acknowledge',
            'class': 'btn-secondary',
            'note_required': False,
        })
    
    # Assign self
    if alert.status in [Alert.STATUS_ACKNOWLEDGED, Alert.STATUS_REOPENED] and is_analyst:
        actions.append({
            'id': 'assign_self',
            'label': 'Ambil / Assign ke Saya',
            'class': 'btn-primary',
            'note_required': False,
        })
    
    # Resolve
    if alert.status == Alert.STATUS_ASSIGNED and (is_owner or is_coordinator):
        actions.append({
            'id': 'resolve',
            'label': 'Selesaikan',
            'class': 'btn-success',
            'note_required': True,
        })
    
    # Reopen
    if alert.status == Alert.STATUS_RESOLVED and is_analyst:
        actions.append({
            'id': 'reopen',
            'label': 'Buka Kembali',
            'class': 'btn-warning',
            'note_required': True,
        })
    
    # Convert
    if alert.status in [Alert.STATUS_ACKNOWLEDGED, Alert.STATUS_ASSIGNED, Alert.STATUS_REOPENED] and is_analyst:
        if not hasattr(alert, 'incident') or alert.incident is None:
            actions.append({
                'id': 'convert',
                'label': 'Konversi ke Incident',
                'class': 'btn-info',
                'note_required': False,
            })
    
    return actions
```

**Template baru:** `templates/analytics/alert_detail.html`

```django
{% extends "core/base_dashboard.html" %}

{% block content %}
<div class="container-fluid">
  <div class="row mb-3">
    <div class="col-md-12">
      <nav aria-label="breadcrumb">
        <ol class="breadcrumb">
          <li class="breadcrumb-item"><a href="{% url 'analytics:alert_list' %}">Alert</a></li>
          <li class="breadcrumb-item active">{{ alert.id }}</li>
        </ol>
      </nav>
    </div>
  </div>
  
  <!-- Header -->
  <div class="row mb-3">
    <div class="col-md-8">
      <h2>Alert #{{ alert.id }}: {{ alert.title }}</h2>
    </div>
    <div class="col-md-4 text-end">
      <span class="badge bg-{% if alert.status == 'new' %}danger{% elif alert.status == 'assigned' %}primary{% elif alert.status == 'resolved' %}success{% else %}secondary{% endif %} fs-6">
        {{ alert.get_status_display }}
      </span>
    </div>
  </div>
  
  <!-- Info -->
  <div class="row mb-3">
    <div class="col-md-6">
      <div class="card">
        <div class="card-header"><h5>Informasi</h5></div>
        <div class="card-body">
          <dl class="row">
            <dt class="col-sm-4">Severity</dt>
            <dd class="col-sm-8">
              <span class="badge bg-{% if alert.severity == 'critical' %}danger{% elif alert.severity == 'high' %}warning{% else %}info{% endif %}">
                {{ alert.get_severity_display }}
              </span>
            </dd>
            
            <dt class="col-sm-4">Status</dt>
            <dd class="col-sm-8">{{ alert.get_status_display }}</dd>
            
            <dt class="col-sm-4">Pemilik</dt>
            <dd class="col-sm-8">
              {% if alert.assignee %}
                {{ alert.assignee.username }}
              {% else %}
                <em class="text-muted">Belum ditugaskan</em>
              {% endif %}
            </dd>
            
            <dt class="col-sm-4">Dibuat</dt>
            <dd class="col-sm-8">{{ alert.created_at|date:"d M Y H:i" }} WIB</dd>
            
            <dt class="col-sm-4">Terakhir Diubah</dt>
            <dd class="col-sm-8">{{ alert.status_changed_at|date:"d M Y H:i"|default:"—" }}</dd>
          </dl>
        </div>
      </div>
    </div>
    
    <!-- Aksi -->
    <div class="col-md-6">
      <div class="card">
        <div class="card-header"><h5>Aksi</h5></div>
        <div class="card-body">
          {% if actions %}
          <form method="post" id="action-form">
            {% csrf_token %}
            
            <div class="mb-3">
              <label class="form-label">Pilih Aksi</label>
              <select name="action" id="action-select" class="form-select" required>
                <option value="">— Pilih —</option>
                {% for action in actions %}
                <option value="{{ action.id }}" data-note-required="{{ action.note_required }}">
                  {{ action.label }}
                </option>
                {% endfor %}
              </select>
            </div>
            
            <div class="mb-3" id="note-group" style="display: none;">
              <label class="form-label">Catatan <span class="text-danger">*</span></label>
              <textarea name="note" class="form-control" rows="3" placeholder="Wajib diisi untuk aksi tertentu"></textarea>
            </div>
            
            <button type="submit" class="btn btn-primary">Jalankan</button>
          </form>
          
          <script>
            document.getElementById('action-select').addEventListener('change', function() {
              const noteRequired = this.options[this.selectedIndex].dataset.noteRequired === 'True';
              document.getElementById('note-group').style.display = noteRequired ? 'block' : 'none';
            });
          </script>
          {% else %}
          <p class="text-muted">Tidak ada aksi yang tersedia untuk alert ini.</p>
          {% endif %}
          
          {% if incident %}
          <hr>
          <a href="{% url 'analytics:war_room_incident' incident.id %}" class="btn btn-info">
            Lihat War Room Incident #{{ incident.id }}
          </a>
          {% endif %}
        </div>
      </div>
    </div>
  </div>
  
  <!-- Deskripsi -->
  <div class="row mb-3">
    <div class="col-md-12">
      <div class="card">
        <div class="card-header"><h5>Deskripsi</h5></div>
        <div class="card-body">
          <p>{{ alert.description|linebreaks }}</p>
        </div>
      </div>
    </div>
  </div>
  
  <!-- Riwayat Transisi -->
  <div class="row">
    <div class="col-md-12">
      <div class="card">
        <div class="card-header"><h5>Riwayat Transisi</h5></div>
        <div class="card-body">
          {% if transitions %}
          <div class="timeline">
            {% for trans in transitions %}
            <div class="timeline-item mb-3 pb-3 border-bottom">
              <div class="d-flex justify-content-between">
                <strong>{{ trans.get_action_display }}: {{ trans.from_status|default:"—" }} → {{ trans.to_status }}</strong>
                <small class="text-muted">{{ trans.created_at|date:"d M Y H:i" }} WIB</small>
              </div>
              
              {% if trans.note %}
              <p class="mt-2 mb-1">{{ trans.note }}</p>
              {% endif %}
              
              {% if trans.assignee_to %}
              <small class="text-muted">Ditugaskan ke: {{ trans.assignee_to.username }}</small>
              {% endif %}
              
              {% if trans.actor %}
              <br><small class="text-muted">Oleh: {{ trans.actor.username }}</small>
              {% endif %}
            </div>
            {% endfor %}
          </div>
          {% else %}
          <p class="text-muted">Belum ada transisi.</p>
          {% endif %}
        </div>
      </div>
    </div>
  </div>
</div>
{% endblock %}
```

---

### Step 3: Test UI

**File:** `apps/analytics/tests/test_alert_ui.py` (new)

```python
from django.test import TestCase, Client
from django.urls import reverse

class AlertListViewTestCase(TestCase):
    """Test view alert_list."""
    
    def test_FR_UI_001_list_shows_all_alerts(self):
        """FR-UI-001: Daftar alert menampilkan semua alert project."""
        self._create_alert(title="Alert 1", status=Alert.STATUS_NEW)
        self._create_alert(title="Alert 2", status=Alert.STATUS_ASSIGNED, assignee=self.analyst)
        
        response = self.client.get(reverse('analytics:alert_list'))
        
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Alert 1")
        self.assertContains(response, "Alert 2")
    
    def test_FR_UI_001_filter_by_status(self):
        """FR-UI-001: Filter status berfungsi."""
        self._create_alert(title="New", status=Alert.STATUS_NEW)
        self._create_alert(title="Assigned", status=Alert.STATUS_ASSIGNED, assignee=self.analyst)
        
        response = self.client.get(reverse('analytics:alert_list'), {'status': Alert.STATUS_NEW})
        
        self.assertContains(response, "New")
        self.assertNotContains(response, "Assigned")
    
    def test_FR_UI_001_filter_my_alerts(self):
        """FR-UI-001: Filter 'milik saya' berfungsi."""
        self._create_alert(title="Mine", status=Alert.STATUS_ASSIGNED, assignee=self.analyst)
        self._create_alert(title="Other", status=Alert.STATUS_ASSIGNED, assignee=self.coordinator)
        
        # Login sebagai analyst
        self.client.force_login(self.analyst)
        
        response = self.client.get(reverse('analytics:alert_list'), {'assignee': 'me'})
        
        self.assertContains(response, "Mine")
        self.assertNotContains(response, "Other")
    
    def test_NFR_PERF_002_list_no_n_plus_1(self):
        """NFR-PERF-002: Daftar alert tanpa N+1."""
        # Buat 25 alert
        for i in range(25):
            self._create_alert(title=f"Alert {i}", assignee=self.analyst if i % 2 == 0 else None)
        
        with self.assertNumQueries(5):  # Base + count + select + related
            response = self.client.get(reverse('analytics:alert_list'))
        
        self.assertEqual(response.status_code, 200)


class AlertDetailViewTestCase(TestCase):
    """Test view alert_detail."""
    
    def test_FR_UI_003_detail_shows_transitions(self):
        """FR-UI-003: Detail menampilkan riwayat transisi."""
        from apps.analytics.services import acknowledge_alert, assign_alert
        
        alert = self._create_alert(status=Alert.STATUS_NEW)
        acknowledge_alert(alert.id, self.analyst, note="Diperiksa")
        assign_alert(alert.id, self.analyst, self.analyst, note="Saya tangani")
        
        response = self.client.get(reverse('analytics:alert_detail', args=[alert.id]))
        
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Riwayat Transisi")
        self.assertContains(response, "acknowledge")
        self.assertContains(response, "assign")
        self.assertContains(response, "Diperiksa")
    
    def test_FR_UI_002_actions_conditional_on_status_role(self):
        """FR-UI-002: Tombol aksi hanya tampil bila diizinkan."""
        # Alert NEW
        alert = self._create_alert(status=Alert.STATUS_NEW)
        
        # Analyst: bisa acknowledge
        self.client.force_login(self.analyst)
        response = self.client.get(reverse('analytics:alert_detail', args=[alert.id]))
        self.assertContains(response, "Acknowledge")
        
        # Viewer: tidak bisa
        self.client.force_login(self.viewer)
        response = self.client.get(reverse('analytics:alert_detail', args=[alert.id]))
        self.assertNotContains(response, "Acknowledge")
    
    def test_FR_UI_005_error_message_clear(self):
        """FR-UI-005: Pesan error jelas."""
        alert = self._create_alert(status=Alert.STATUS_RESOLVED)
        
        self.client.force_login(self.analyst)
        
        # Coba acknowledge (invalid transition)
        response = self.client.post(
            reverse('analytics:alert_detail', args=[alert.id]),
            {'action': 'acknowledge'}
        )
        
        # Redirect dengan message
        messages = list(response.wsgi_request._messages)
        self.assertTrue(any('Tidak dapat' in str(m) for m in messages))
    
    def test_FR_SEC_001_different_tenant_404(self):
        """FR-SEC-001: Alert tenant lain → 404."""
        other_project = Project.objects.create(tenant=self.tenant, name="Other")
        alert = self._create_alert(project=other_project)
        
        # Analyst di project berbeda
        response = self.client.get(reverse('analytics:alert_detail', args=[alert.id]))
        
        self.assertEqual(response.status_code, 404)
    
    def test_post_action_acknowledge_success(self):
        """POST acknowledge berhasil."""
        alert = self._create_alert(status=Alert.STATUS_NEW)
        
        self.client.force_login(self.analyst)
        response = self.client.post(
            reverse('analytics:alert_detail', args=[alert.id]),
            {'action': 'acknowledge', 'note': 'OK'}
        )
        
        # Redirect
        self.assertRedirects(response, reverse('analytics:alert_detail', args=[alert.id]))
        
        # Status berubah
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.STATUS_ACKNOWLEDGED)
```

**Test count:** +12 tes

---

## Mutation Check

| Mutasi | Test yang harus gagal |
|---|---|
| Tenant filter dihapus view | `test_different_tenant_404` |
| `select_related` dihapus | `test_list_no_n_plus_1` (query naik) |
| Filter status tidak diaplikasikan | `test_filter_by_status` |
| Action guard dihapus | `test_actions_conditional_on_status_role` |
| POST tidak redirect | `test_post_action_acknowledge_success` |

---

## Jebakan

**N+1 di template.** `{% for alert in alerts %}{{ alert.assignee.username }}` tanpa `select_related` = N+1.

**Filter "milik saya" tanpa login check.** `request.user` bisa AnonymousUser.

**URL hardcode.** Pakai `{% url 'analytics:alert_detail' alert.id %}`, jangan `/analytics/alerts/{{ alert.id }}/`.

**Badge warna hanya pakai warna.** Tambahkan teks label (accessibility).

---

## Kriteria Selesai

1. Test suite hijau: 979 + 12 = 991 tes
2. Baseline tetap hijau
3. Mutation check: 5 mutasi tertangkap
4. Manual smoke test: list → filter → detail → aksi berhasil
5. Template rendering tanpa error untuk data lama (alert tanpa assignee)
6. Code review: Arnold + Matthew approve

---

## Perkiraan

**3 hari:**
- Hari 1: View + template alert_list + filter
- Hari 2: View + template alert_detail + aksi
- Hari 3: Test (12 tes) + accessibility check + review

---

## Next Step

**L7 (Matthew) dan L8 (Ajie)** bisa paralel.

---

## Catatan Realisasi (2026-12-16)

Penyesuaian faktual terhadap codebase berjalan di atas `origin/staging` (`da2589a`, pasca PR #53 & #54):

- **URL & Endpoint Terpisah (selaras `SRS.md §8.2` & `CONTRIBUTING.md`):**
  - `GET /peringatan/` (`analytics:alert_list`) dan `GET /peringatan/<int:alert_id>/` (`analytics:alert_detail`, otomatis mengaktifkan tautan balik dari `war_room_incident`).
  - 5 endpoint POST terpisah dengan `@require_page("insiden")`, `@require_writer_role`, `@require_POST`, isolasi proyek/tenant BUG-02 (404), dan `record_audit_entry`: `alert_acknowledge`, `alert_assign` (menangani `assign_alert` & `reassign_alert`), `alert_resolve`, `alert_reopen`, dan `alert_convert` (redirect ke `war_room_incident`).
- **Isolasi Proyek BUG-02:** `_active_alert_project(request)` di `apps/analytics/views.py` menegakkan `AnalystProfile.project` dengan fallback aman ke `get_active_project(request)` untuk profil legacy (`project=None`).
- **Field Model Aktual:** Template & view menggunakan field asli `Alert` (`rule`, `detail`, `triggered_at`, `severity` `info`/`warning`/`critical`).
- **Performa & Guard Arsitektur:** `alert_list` memakai 1 query agregasi `Count(..., filter=Q(...))` dan `select_related("assignee", "rule", "incident")` (O(1) query, bebas N+1). Nol penulisan langsung ke `alert.status`/`alert.assignee` di `views.py` (`TC-047`); fungsi Plan 02–03 milik Arnold di `services.py` tidak diubah (`SRS.md` A-07).
- **UI & Navigasi:** `templates/analytics/alert_list.html` dan `templates/analytics/alert_detail.html` memakai kelas native PANTAU (`base_dashboard.html`) dengan badge berlabel teks aksesibel, ditambah tautan **Peringatan** pada `templates/core/_sidebar.html` (aditif).
- **Verifikasi:** +25 tes baru di `apps/analytics/tests/test_alert_ui.py` (termasuk tes BUG-02 lintas proyek dalam 1 tenant), `check`, `makemigrations --check --dry-run`, `check --deploy --fail-level WARNING`, dan manual browser check lulus.
