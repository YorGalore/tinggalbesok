# Plan 08 — Dashboard Beban Kerja

**Status: SELESAI (2026-12-16)** · **Skema: tidak** · **Pemilik: Ajie**

**Prioritas: Could** — kerjakan kalau L1-L7 selesai lebih cepat.

Dashboard agregasi alert per analis per status, alert tanpa pemilik.

---

## Prasyarat

Plan 02-03 merged. Checklist:
- [x] Service layer berfungsi
- [x] Alert dengan assignee ada
- [x] Baseline 1016+ tes hijau

**L8 bisa paralel L7.**

---

## Yang Harus Dikerjakan

### Step 1: Agregasi Query

**File:** `apps/analytics/selectors.py` (atau buat `dashboards.py`)

```python
def get_workload_dashboard(project: Project) -> dict:
    """FR-DB-001: Dashboard beban kerja per analis.
    
    Returns:
        {
            "by_analyst": [
                {
                    "analyst": User,
                    "new": int,
                    "acknowledged": int,
                    "assigned": int,
                    "resolved": int,
                    "reopened": int,
                    "total": int,
                },
                ...
            ],
            "unassigned": {
                "new": int,
                "acknowledged": int,
                "reopened": int,
                "total": int,
            },
        }
    """
    from django.db.models import Count, Q, F
    
    # Agregasi per analis
    analyst_workload = (
        Alert.objects
        .filter(project=project, assignee__isnull=False)
        .values('assignee')
        .annotate(
            new=Count('id', filter=Q(status=Alert.STATUS_NEW)),
            acknowledged=Count('id', filter=Q(status=Alert.STATUS_ACKNOWLEDGED)),
            assigned=Count('id', filter=Q(status=Alert.STATUS_ASSIGNED)),
            resolved=Count('id', filter=Q(status=Alert.STATUS_RESOLVED)),
            reopened=Count('id', filter=Q(status=Alert.STATUS_REOPENED)),
            total=Count('id'),
        )
        .order_by('-assigned', '-total')
    )
    
    # Enrich dengan user object
    analyst_ids = [a['assignee'] for a in analyst_workload]
    analysts_map = {
        u.id: u
        for u in User.objects.filter(id__in=analyst_ids).select_related('analystprofile')
    }
    
    by_analyst = []
    for row in analyst_workload:
        analyst = analysts_map.get(row['assignee'])
        if analyst:
            by_analyst.append({
                'analyst': analyst,
                'new': row['new'],
                'acknowledged': row['acknowledged'],
                'assigned': row['assigned'],
                'resolved': row['resolved'],
                'reopened': row['reopened'],
                'total': row['total'],
            })
    
    # Alert tanpa pemilik
    unassigned = Alert.objects.filter(
        project=project,
        assignee__isnull=True,
    ).aggregate(
        new=Count('id', filter=Q(status=Alert.STATUS_NEW)),
        acknowledged=Count('id', filter=Q(status=Alert.STATUS_ACKNOWLEDGED)),
        reopened=Count('id', filter=Q(status=Alert.STATUS_REOPENED)),
        total=Count('id'),
    )
    
    return {
        "by_analyst": by_analyst,
        "unassigned": unassigned,
    }
```

---

### Step 2: View + Template

**File:** `apps/analytics/views.py`

```python
@login_required
@page_permission_required('view_dashboard')
def workload_dashboard(request):
    """FR-DB-001: Dashboard beban kerja."""
    from apps.analytics.dashboards import get_workload_dashboard
    
    project = get_active_project(request)
    data = get_workload_dashboard(project)
    
    return render(request, 'analytics/workload_dashboard.html', {
        'by_analyst': data['by_analyst'],
        'unassigned': data['unassigned'],
    })
```

**Template baru:** `templates/analytics/workload_dashboard.html`

```django
{% extends "core/base_dashboard.html" %}

{% block content %}
<div class="container-fluid">
  <div class="row mb-3">
    <div class="col-md-12">
      <h2>Dashboard Beban Kerja</h2>
      <p class="text-muted">Distribusi alert per analis</p>
    </div>
  </div>
  
  <!-- Alert Tanpa Pemilik -->
  <div class="row mb-3">
    <div class="col-md-12">
      <div class="card border-warning">
        <div class="card-header bg-warning text-dark">
          <h5>Alert Belum Ditugaskan</h5>
        </div>
        <div class="card-body">
          <div class="row text-center">
            <div class="col-md-3">
              <h3>{{ unassigned.new }}</h3>
              <p class="text-muted">NEW</p>
            </div>
            <div class="col-md-3">
              <h3>{{ unassigned.acknowledged }}</h3>
              <p class="text-muted">ACKNOWLEDGED</p>
            </div>
            <div class="col-md-3">
              <h3>{{ unassigned.reopened }}</h3>
              <p class="text-muted">REOPENED</p>
            </div>
            <div class="col-md-3">
              <h3 class="text-warning"><strong>{{ unassigned.total }}</strong></h3>
              <p class="text-muted">Total</p>
            </div>
          </div>
          <a href="{% url 'analytics:alert_list' %}?assignee=unassigned" class="btn btn-warning">
            Lihat Semua
          </a>
        </div>
      </div>
    </div>
  </div>
  
  <!-- Beban Kerja per Analis -->
  <div class="row">
    <div class="col-md-12">
      <div class="card">
        <div class="card-header">
          <h5>Beban Kerja per Analis</h5>
        </div>
        <div class="card-body">
          <table class="table table-hover">
            <thead>
              <tr>
                <th>Analis</th>
                <th>NEW</th>
                <th>ACK</th>
                <th class="bg-primary text-white">ASSIGNED</th>
                <th>RESOLVED</th>
                <th>REOPENED</th>
                <th>Total</th>
              </tr>
            </thead>
            <tbody>
              {% for item in by_analyst %}
              <tr>
                <td>
                  <strong>{{ item.analyst.username }}</strong>
                  <br>
                  <small class="text-muted">{{ item.analyst.analystprofile.get_role_display }}</small>
                </td>
                <td>{{ item.new }}</td>
                <td>{{ item.acknowledged }}</td>
                <td class="bg-light"><strong>{{ item.assigned }}</strong></td>
                <td>{{ item.resolved }}</td>
                <td>{{ item.reopened }}</td>
                <td><strong>{{ item.total }}</strong></td>
              </tr>
              {% empty %}
              <tr>
                <td colspan="7" class="text-center text-muted">
                  Belum ada alert yang ditugaskan.
                </td>
              </tr>
              {% endfor %}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
  
  <!-- Chart (opsional) -->
  <div class="row mt-3">
    <div class="col-md-6">
      <div class="card">
        <div class="card-header">
          <h6>Alert Assigned (Top 5)</h6>
        </div>
        <div class="card-body">
          <canvas id="chart-assigned" height="200"></canvas>
        </div>
      </div>
    </div>
    <div class="col-md-6">
      <div class="card">
        <div class="card-header">
          <h6>Status Distribution</h6>
        </div>
        <div class="card-body">
          <canvas id="chart-status" height="200"></canvas>
        </div>
      </div>
    </div>
  </div>
</div>

<script src="https://cdn.jsdelivr.net/npm/chart.js@3"></script>
<script>
  // Chart: Top 5 analis dengan assigned terbanyak
  const ctxAssigned = document.getElementById('chart-assigned').getContext('2d');
  new Chart(ctxAssigned, {
    type: 'bar',
    data: {
      labels: [
        {% for item in by_analyst|slice:":5" %}
          "{{ item.analyst.username }}",
        {% endfor %}
      ],
      datasets: [{
        label: 'Alert Assigned',
        data: [
          {% for item in by_analyst|slice:":5" %}
            {{ item.assigned }},
          {% endfor %}
        ],
        backgroundColor: 'rgba(54, 162, 235, 0.5)',
      }]
    },
    options: {
      scales: {
        y: { beginAtZero: true }
      }
    }
  });
  
  // Chart: Status distribution (semua analis)
  const ctxStatus = document.getElementById('chart-status').getContext('2d');
  new Chart(ctxStatus, {
    type: 'doughnut',
    data: {
      labels: ['NEW', 'ACK', 'ASSIGNED', 'RESOLVED', 'REOPENED'],
      datasets: [{
        data: [
          {% for item in by_analyst %}{{ item.new }}+{% endfor %}0,
          {% for item in by_analyst %}{{ item.acknowledged }}+{% endfor %}0,
          {% for item in by_analyst %}{{ item.assigned }}+{% endfor %}0,
          {% for item in by_analyst %}{{ item.resolved }}+{% endfor %}0,
          {% for item in by_analyst %}{{ item.reopened }}+{% endfor %}0,
        ],
        backgroundColor: [
          'rgba(255, 99, 132, 0.5)',
          'rgba(255, 159, 64, 0.5)',
          'rgba(54, 162, 235, 0.5)',
          'rgba(75, 192, 192, 0.5)',
          'rgba(153, 102, 255, 0.5)',
        ]
      }]
    }
  });
</script>
{% endblock %}
```

**URL:** `apps/analytics/urls.py`

```python
path('dashboard/workload/', workload_dashboard, name='workload_dashboard'),
```

---

### Step 3: Test

**File:** `apps/analytics/tests/test_dashboard.py` (new)

```python
class WorkloadDashboardTestCase(TestCase):
    """Test dashboard beban kerja."""
    
    def test_FR_DB_001_aggregates_by_analyst(self):
        """FR-DB-001: Dashboard agregasi per analis."""
        from apps.analytics.dashboards import get_workload_dashboard
        
        # Setup: 2 analis dengan alert berbeda
        analyst_a = self._create_user("a", role='ANALYST')
        analyst_b = self._create_user("b", role='ANALYST')
        
        # Analyst A: 2 assigned, 1 resolved
        self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=analyst_a)
        self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=analyst_a)
        self._create_alert(status=Alert.STATUS_RESOLVED, assignee=analyst_a)
        
        # Analyst B: 1 assigned
        self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=analyst_b)
        
        # Query
        data = get_workload_dashboard(self.project)
        
        # By analyst
        self.assertEqual(len(data['by_analyst']), 2)
        
        # Analyst A
        a_data = next(d for d in data['by_analyst'] if d['analyst'] == analyst_a)
        self.assertEqual(a_data['assigned'], 2)
        self.assertEqual(a_data['resolved'], 1)
        self.assertEqual(a_data['total'], 3)
        
        # Analyst B
        b_data = next(d for d in data['by_analyst'] if d['analyst'] == analyst_b)
        self.assertEqual(b_data['assigned'], 1)
        self.assertEqual(b_data['total'], 1)
    
    def test_FR_DB_002_unassigned_count(self):
        """FR-DB-002: Dashboard menghitung alert tanpa pemilik."""
        from apps.analytics.dashboards import get_workload_dashboard
        
        # 2 NEW, 1 ACK, semua tanpa assignee
        self._create_alert(status=Alert.STATUS_NEW)
        self._create_alert(status=Alert.STATUS_NEW)
        self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
        
        # 1 assigned (tidak masuk unassigned)
        self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst)
        
        data = get_workload_dashboard(self.project)
        
        self.assertEqual(data['unassigned']['new'], 2)
        self.assertEqual(data['unassigned']['acknowledged'], 1)
        self.assertEqual(data['unassigned']['total'], 3)
    
    def test_FR_DB_003_sorted_by_workload(self):
        """FR-DB-003: Analis diurutkan assigned desc."""
        from apps.analytics.dashboards import get_workload_dashboard
        
        analyst_a = self._create_user("a", role='ANALYST')
        analyst_b = self._create_user("b", role='ANALYST')
        
        # A: 5 assigned
        for _ in range(5):
            self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=analyst_a)
        
        # B: 2 assigned
        for _ in range(2):
            self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=analyst_b)
        
        data = get_workload_dashboard(self.project)
        
        # A pertama (assigned lebih banyak)
        self.assertEqual(data['by_analyst'][0]['analyst'], analyst_a)
        self.assertEqual(data['by_analyst'][1]['analyst'], analyst_b)
    
    def test_NFR_PERF_004_dashboard_efficient(self):
        """NFR-PERF-004: Dashboard tanpa N+1."""
        from apps.analytics.dashboards import get_workload_dashboard
        
        # 10 analis dengan alert
        for i in range(10):
            analyst = self._create_user(f"analyst{i}", role='ANALYST')
            for _ in range(5):
                self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=analyst)
        
        with self.assertNumQueries(3):  # Agregasi + user select + profile
            data = get_workload_dashboard(self.project)
        
        self.assertEqual(len(data['by_analyst']), 10)
    
    def test_view_workload_dashboard_renders(self):
        """View dashboard render tanpa error."""
        self._create_alert(status=Alert.STATUS_ASSIGNED, assignee=self.analyst)
        
        response = self.client.get(reverse('analytics:workload_dashboard'))
        
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Dashboard Beban Kerja")
        self.assertContains(response, self.analyst.username)
```

**Test count:** +5 tes

---

## Mutation Check

| Mutasi | Test yang harus gagal |
|---|---|
| Agregasi filter assignee dihapus | `test_aggregates_by_analyst` (count salah) |
| Filter `assignee__isnull=True` dihapus | `test_unassigned_count` |
| Order_by dihapus | `test_sorted_by_workload` |
| `select_related` dihapus | `test_dashboard_efficient` (query naik) |

---

## Jebakan

**N+1 di enrich user.** Pakai `select_related('analystprofile')` saat fetch user.

**Chart JS sum formula.** Template loop `{% for %}{{ item.new }}+{% endfor %}0` jadi string "5+3+2+0", bukan 10. Perlu sum di view.

**Alert tanpa project.** Filter `project=project` wajib (tenant isolation).

**Dashboard lambat dengan data besar.** Agregasi DB aman, tetapi kalau >1000 analis, perlu pagination.

---

## Kriteria Selesai

1. Test suite hijau: 1016 + 5 = 1021 tes
2. Baseline tetap hijau
3. Mutation check: 4 mutasi tertangkap
4. Manual smoke test: dashboard render, angka akurat, chart tampil
5. Dashboard tanpa data tidak error (empty state)
6. Code review: Arnold + Matthew approve

---

## Perkiraan

**2 hari:**
- Hari 1: Agregasi query + view
- Hari 2: Template + chart + test (5 tes)

**L8 opsional.** Bisa dilewat kalau waktu terbatas.

---

## Next Step

**L9 (UAT)** setelah L1-L8 merged.

---

## Catatan Realisasi (2026-12-16)

Penyesuaian faktual terhadap codebase berjalan di atas `origin/staging` (`989985e`, pasca PR #53, #54, #55):

- **Selector & Performa:** `get_workload_dashboard(project)` ditempatkan di `apps/analytics/selectors.py` (konsisten dengan selector analitik lainnya), menjalankan ≤ 3 query konstan dengan `select_related("analyst_profile")`, menghitung `status_totals` & `assigned_pct` di Python, dan memetakan status legacy `active` ke bucket `Baru`.
- **URL, RBAC & BUG-02:** Route `GET /peringatan/beban-kerja/` (`analytics:workload_dashboard`) dilindungi `@require_page("insiden")`, `@require_role_at_least(ROLE_TENANT_ADMIN, ROLE_SUPER_ADMIN)`, `@require_GET`, dan memakai `_active_alert_project(request)` agar menegakkan isolasi lintas proyek BUG-02 dalam 1 tenant sekaligus tetap kompatibel dengan profil legacy (`project=None`). Tautan **Dashboard Beban Kerja** ditambahkan secara kondisional di `templates/analytics/alert_list.html`.
- **UI On-Premise & Temuan Browser Check:** `templates/analytics/workload_dashboard.html` memakai bar proporsi CSS murni (tanpa CDN Chart.js) agar berjalan penuh offline/on-premise, serta menampilkan kolom `Teratasi (Tanpa Pemilik)` agar rincian *Belum Ditugaskan* selalu klop dengan total.
- **Verifikasi:** +13 tes baru di `apps/analytics/tests/test_dashboard.py` (termasuk tes BUG-02 lintas proyek & regresi status legacy `active`), `check`, `makemigrations --check --dry-run`, `check --deploy --fail-level WARNING`, dan verifikasi browser langsung (`dewi.anjani` 200 & `analis.demo` 403) lulus.
