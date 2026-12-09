# Plan 09 — User Acceptance Testing (UAT)

**Status: Belum** · **Skema: tidak** · **Pemilik: Semua (Arnold/Ajie/Matthew)**

UAT bersama analis atau perwakilan pengguna untuk validasi fitur alert lifecycle, incident conversion, dan War Room.

---

## Prasyarat

Plan 01-07 selesai (L8 opsional). Checklist:
- [ ] Test suite hijau (baseline 1016+)
- [ ] Data UAT siap (5 jenis skenario)
- [ ] UI tidak error untuk data lama
- [ ] Error message jelas
- [ ] Dokumentasi akurat
- [ ] Security checklist pass

**Jangan mulai UAT sebelum prasyarat terpenuhi.** UAT bukan untuk menemukan bug teknis yang seharusnya sudah ditangkap test.

---

## Persiapan Sebelum Sesi

### 1. Data yang Harus Ada

Verifikasi database punya kelima jenis data:

```python
from apps.analytics.models import Alert, AlertTransition, Incident

# 1. Alert dengan lifecycle lengkap (NEW → RESOLVED)
lengkap = Alert.objects.filter(
    status=Alert.STATUS_RESOLVED,
    transitions__action=AlertTransition.ACTION_RESOLVE
).count()
print(f"1. Lifecycle lengkap: {lengkap}")  # harus > 0

# 2. Alert tanpa assignee (NEW/ACK/REOPENED)
unassigned = Alert.objects.filter(
    status__in=[Alert.STATUS_NEW, Alert.STATUS_ACKNOWLEDGED, Alert.STATUS_REOPENED],
    assignee__isnull=True
).count()
print(f"2. Belum ditugaskan: {unassigned}")  # harus > 0

# 3. Alert dengan incident (converted)
converted = Alert.objects.filter(
    incident__isnull=False
).count()
print(f"3. Sudah dikonversi: {converted}")  # harus > 0

# 4. Alert dengan banyak transisi (>5)
many_trans = Alert.objects.annotate(
    trans_count=Count('transitions')
).filter(trans_count__gt=5).count()
print(f"4. Banyak transisi: {many_trans}")  # harus > 0

# 5. Alert dari berbagai severity
severities = Alert.objects.values('severity').annotate(count=Count('id'))
print(f"5. Per severity: {list(severities)}")  # harus ada CRITICAL, HIGH, MEDIUM, LOW
```

Kalau ada yang 0, siapkan datanya dulu (prosedur di bawah).

---

### 2. Akun untuk Setiap Peran

Buat 3 akun:

```python
from django.contrib.auth.models import User
from apps.core.models import AnalystProfile, Tenant, Project

tenant = Tenant.objects.first()
project = Project.objects.filter(tenant=tenant).first()

# Analis
analis = User.objects.create_user("analis_uat", password="uat123")
AnalystProfile.objects.create(
    user=analis,
    role='ANALYST',
    project=project,
)

# Koordinator
koordinator = User.objects.create_user("koordinator_uat", password="uat123")
AnalystProfile.objects.create(
    user=koordinator,
    role='COORDINATOR',
    project=project,
)

# Peninjau (Viewer)
peninjau = User.objects.create_user("peninjau_uat", password="uat123")
AnalystProfile.objects.create(
    user=peninjau,
    role='VIEWER',
    project=project,
)
```

**Verifikasi:** login dengan ketiga akun, pastikan hak akses sesuai peran.

---

### 3. Skenario Tertulis

**Format:** satu tugas per skenario, kriteria berhasil yang bisa dinilai ya/tidak.

#### Skenario A: Acknowledge Alert Baru

**Persona:** Analis  
**Goal:** Menandai alert baru bahwa sedang diperiksa

**Langkah:**
1. Login sebagai `analis_uat`
2. Buka `/analytics/alerts/`
3. Filter status = NEW
4. Pilih satu alert, buka detail
5. Klik tombol "Acknowledge"
6. Periksa status berubah menjadi ACKNOWLEDGED
7. Periksa riwayat transisi mencatat aksi

**Kriteria berhasil:**
- Tombol "Acknowledge" muncul untuk alert NEW ✓/✗
- Status berubah setelah klik ✓/✗
- Riwayat transisi mencatat pelaku dan waktu ✓/✗
- Tidak ada error message ✓/✗

**Catatan temuan:**
- (isi saat sesi)

---

#### Skenario B: Assign Alert ke Diri Sendiri

**Persona:** Analis  
**Goal:** Mengambil alert untuk ditangani

**Langkah:**
1. Login sebagai `analis_uat`
2. Filter alert status = ACKNOWLEDGED atau REOPENED
3. Buka detail alert
4. Klik "Ambil / Assign ke Saya"
5. Periksa status berubah ASSIGNED, pemilik = analis_uat
6. Periksa notifikasi (bila enabled)

**Kriteria berhasil:**
- Tombol "Assign" muncul untuk status ACK/REOPENED ✓/✗
- Pemilik terisi setelah assign ✓/✗
- Filter "Milik Saya" menampilkan alert ini ✓/✗
- Analis **tidak bisa** assign ke analis lain ✓/✗

**Catatan temuan:**
- (isi saat sesi)

---

#### Skenario C: Resolve Alert dengan Note

**Persona:** Analis (pemilik)  
**Goal:** Menyelesaikan alert dengan catatan tindakan

**Langkah:**
1. Login sebagai `analis_uat`
2. Filter "Milik Saya" + status ASSIGNED
3. Buka detail alert
4. Klik "Selesaikan"
5. **Tanpa** isi catatan → submit
6. Verifikasi error "Catatan wajib diisi"
7. Isi catatan "Sudah ditindaklanjuti, tidak ada isu"
8. Submit → status berubah RESOLVED

**Kriteria berhasil:**
- Catatan wajib diisi (error jelas) ✓/✗
- Status berubah RESOLVED setelah submit ✓/✗
- Pemilik dipertahankan (tidak dikosongkan) ✓/✗
- Riwayat transisi membawa catatan ✓/✗

**Catatan temuan:**
- (isi saat sesi)

---

#### Skenario D: Reopen Alert yang Salah Ditutup

**Persona:** Koordinator  
**Goal:** Membuka kembali alert yang ternyata belum selesai

**Langkah:**
1. Login sebagai `koordinator_uat`
2. Filter status = RESOLVED
3. Pilih alert, buka detail
4. Klik "Buka Kembali"
5. Isi catatan "Isu muncul lagi, perlu ditinjau ulang"
6. Submit → status berubah REOPENED
7. Periksa pemilik dikosongkan (NULL)

**Kriteria berhasil:**
- Tombol "Reopen" muncul untuk status RESOLVED ✓/✗
- Catatan wajib diisi ✓/✗
- Status berubah REOPENED ✓/✗
- Pemilik dikosongkan (harus assign ulang) ✓/✗

**Catatan temuan:**
- (isi saat sesi)

---

#### Skenario E: Konversi Alert ke Incident

**Persona:** Analis  
**Goal:** Meningkatkan alert menjadi incident untuk koordinasi

**Langkah:**
1. Login sebagai `analis_uat`
2. Buka alert status ASSIGNED (milik sendiri)
3. Klik "Konversi ke Incident"
4. Redirect ke War Room
5. Periksa timeline menampilkan riwayat alert + incident
6. Tambah catatan "Sudah koordinasi dengan BPBD"
7. Periksa catatan muncul di timeline

**Kriteria berhasil:**
- Tombol "Konversi" muncul untuk ACK/ASSIGNED/REOPENED ✓/✗
- Tombol **tidak muncul** bila sudah dikonversi (1:1) ✓/✗
- War Room menampilkan timeline gabungan ✓/✗
- Status alert **tidak berubah** setelah konversi ✓/✗

**Catatan temuan:**
- (isi saat sesi)

---

#### Skenario F: Reassign oleh Koordinator

**Persona:** Koordinator  
**Goal:** Mendistribusikan ulang alert ke analis berbeda

**Langkah:**
1. Login sebagai `koordinator_uat`
2. Buka alert ASSIGNED (milik analis_uat)
3. (Tidak ada tombol reassign di UI — gunakan assign ke analis lain)
4. Manual: test via admin atau API (bila ada)
5. Verifikasi pemilik berubah
6. Verifikasi audit mencatat pemilik lama dan baru

**Kriteria berhasil:**
- Koordinator bisa reassign ✓/✗
- Analis **tidak bisa** reassign (PermissionDenied) ✓/✗
- Audit mencatat assignee_from dan assignee_to ✓/✗

**Catatan temuan:**
- (isi saat sesi)

---

#### Skenario G: Batas Peran Viewer

**Persona:** Peninjau (Viewer)  
**Goal:** Memastikan viewer hanya bisa lihat, tidak bisa edit

**Langkah:**
1. Login sebagai `peninjau_uat`
2. Buka `/analytics/alerts/`
3. Periksa: daftar alert terlihat
4. Buka detail alert
5. Periksa: tidak ada tombol aksi (acknowledge, assign, resolve)
6. Buka War Room (bila ada incident)
7. Periksa: timeline terlihat, form catatan **tidak ada**

**Kriteria berhasil:**
- Viewer bisa **lihat** daftar alert ✓/✗
- Viewer **tidak bisa** acknowledge/assign/resolve ✓/✗
- Viewer bisa **lihat** War Room (read-only) ✓/✗
- Viewer **tidak bisa** tambah catatan ✓/✗

**Catatan temuan:**
- (isi saat sesi)

---

#### Skenario H: Dashboard Beban Kerja (Opsional)

**Persona:** Koordinator  
**Goal:** Melihat distribusi alert per analis

**Langkah:**
1. Login sebagai `koordinator_uat`
2. Buka `/analytics/dashboard/workload/`
3. Periksa: tabel menampilkan analis dan jumlah alert per status
4. Periksa: alert tanpa pemilik terlihat
5. Klik link "Lihat Semua" (unassigned) → filter berfungsi

**Kriteria berhasil:**
- Dashboard menampilkan agregasi per analis ✓/✗
- Alert tanpa pemilik terhitung ✓/✗
- Chart tampil (bila ada) ✓/✗
- Link ke filter berfungsi ✓/✗

**Catatan temuan:**
- (isi saat sesi)

---

## Cara Mencatat Temuan

Setiap temuan dicatat dengan 4 kolom:

| Skenario | Apa yang dilakukan | Harapan | Kenyataan | Tingkat |
|---|---|---|---|---|
| B | Assign ke analis lain | Error "hanya diri sendiri" | Tombol tidak muncul sama sekali | Mengganggu |
| C | Resolve tanpa catatan | Error "catatan wajib" | Submit berhasil, catatan kosong | Menghalangi |

**Tingkat:**
- **Menghalangi:** tugas tidak bisa diselesaikan
- **Mengganggu:** tugas bisa selesai tetapi sulit
- **Kosmetik:** tidak mempengaruhi tugas

**Hanya tingkat "menghalangi" yang wajib diperbaiki sebelum UAT dinyatakan lulus.**

---

## Setelah Sesi

### 1. Klasifikasi Temuan

Sortir temuan menurut tingkat. Prioritas perbaikan:
1. Menghalangi → perbaiki sebelum sesi berikutnya
2. Mengganggu → perbaiki kalau waktu cukup
3. Kosmetik → catat, tidak wajib

### 2. Perbaiki, Lalu Ulangi Skenario yang Gagal

Jangan ulangi seluruh UAT. Ulangi skenario yang gagal saja:

```
Iterasi 1: skenario A-H
Temuan: C menghalangi (resolve tanpa note berhasil)
Perbaikan: tambah validasi note
Iterasi 2: skenario C saja
Hasil: lulus
```

### 3. Tulis Hasil UAT

Dokumen `docs/capstone/UAT-RESULTS.md`:

```markdown
# Hasil User Acceptance Testing — Tanggap

Tanggal: [tanggal sesi]  
Peserta: [nama analis/pengguna]  
Durasi: [jam]

## Skenario yang Diuji

| Skenario | Lulus | Catatan |
|---|---|---|
| A. Acknowledge | ✓ | — |
| B. Assign self | ✗ → ✓ | Tombol tidak tampil di UI, diperbaiki |
| C. Resolve + note | ✗ → ✓ | Validasi note tidak bekerja, diperbaiki |
| D. Reopen | ✓ | — |
| E. Convert incident | ✓ | — |
| F. Reassign | ✓ | — |
| G. Viewer batas peran | ✓ | — |
| H. Dashboard workload | ✗ | L8 belum selesai, ditunda |

## Temuan

| # | Tingkat | Deskripsi | Status |
|---|---|---|---|
| 1 | Menghalangi | Resolve tanpa note berhasil (harus error) | Diperbaiki |
| 2 | Mengganggu | Tombol assign tidak tampil untuk ACK | Diperbaiki |
| 3 | Kosmetik | Label "Ambil" ambigu, sebaiknya "Assign ke Saya" | Dicatat |

## Yang Diperbaiki

1. **Validasi note resolve** — tambah check `if not note.strip()` di service
   - Verifikasi: skenario C iterasi 2 lulus

2. **Tombol assign hilang** — conditional `_get_available_actions` salah
   - Verifikasi: skenario B iterasi 2 lulus

## Yang Tidak Diperbaiki

1. **Label tombol ambigu** — "Ambil" cukup dipahami, tidak menghalangi tugas
2. **Dashboard belum selesai** — L8 opsional, tidak mempengaruhi fitur inti

## Kesimpulan

6 dari 7 skenario lulus tanpa perbaikan. 2 skenario lulus setelah perbaikan. 1 skenario ditunda (L8). UAT dinyatakan lulus dengan catatan L8 bisa dikerjakan iterasi berikutnya.
```

---

## Kriteria Selesai UAT

1. Ketujuh skenario inti (A-G) dijalankan dengan analis/pengguna sungguhan ✓/✗
2. Setiap temuan "menghalangi" sudah diperbaiki dan diverifikasi ulang ✓/✗
3. Dokumen hasil UAT terisi, memuat temuan yang **tidak** diperbaiki beserta alasannya ✓/✗
4. Test suite tetap hijau setelah perbaikan UAT ✓/✗
5. Minimal 5 dari 7 skenario inti lulus (71%) ✓/✗

**UAT tidak perlu 100% lulus.** Target 71% (5/7) realistis. Yang penting: temuan menghalangi diperbaiki, dan yang tidak diperbaiki punya alasan tertulis.

---

## Jebakan

**Memperbaiki semua temuan.** UAT bukan todo list perbaikan. Temuan "kosmetik" boleh dicatat tanpa diperbaiki. Prioritas: menghalangi > mengganggu > kosmetik.

**Menganggap "pengguna bingung" sebagai kegagalan pengguna.** Kalau analis salah membaca UI, itu temuan desain. UI yang benar tetapi tidak dipahami = UI yang belum selesai.

**UAT sebelum fitur selesai.** Kalau L8 belum selesai, skenario H akan gagal — tetapi itu bukan temuan UAT, itu fitur yang memang belum ada. Selesaikan L1-L7 dulu.

**Melewati dokumentasi hasil.** Dokumen hasil UAT bukan formalitas — ia membuktikan UAT benar-benar dijalankan dan temuannya ditanggapi.

---

## Prosedur Data UAT

Kalau data tidak ada, buat manual:

```python
from apps.analytics.services import (
    acknowledge_alert,
    assign_alert,
    resolve_alert,
    reopen_alert,
    convert_alert_to_incident,
)

# 1. Alert NEW
alert_new = Alert.objects.create(
    project=project,
    title="Alert UAT - Banjir Kulon Progo",
    severity=Alert.SEVERITY_HIGH,
    status=Alert.STATUS_NEW,
)

# 2. Alert ASSIGNED
alert_assigned = Alert.objects.create(
    project=project,
    title="Alert UAT - Jalan Rusak",
    severity=Alert.SEVERITY_MEDIUM,
    status=Alert.STATUS_NEW,
)
acknowledge_alert(alert_assigned.id, analis, note="Diperiksa")
assign_alert(alert_assigned.id, analis, analis, note="Saya tangani")

# 3. Alert RESOLVED
alert_resolved = Alert.objects.create(
    project=project,
    title="Alert UAT - Layanan Air Mati",
    severity=Alert.SEVERITY_LOW,
    status=Alert.STATUS_NEW,
)
acknowledge_alert(alert_resolved.id, analis)
assign_alert(alert_resolved.id, analis, analis)
resolve_alert(alert_resolved.id, analis, note="Sudah ditindaklanjuti")

# 4. Alert dengan Incident
alert_incident = Alert.objects.create(
    project=project,
    title="Alert UAT - Kebakaran Hutan",
    severity=Alert.SEVERITY_CRITICAL,
    status=Alert.STATUS_NEW,
)
acknowledge_alert(alert_incident.id, koordinator)
assign_alert(alert_incident.id, koordinator, analis)
incident = convert_alert_to_incident(alert_incident.id, analis, note="Perlu koordinasi")

# 5. Alert REOPENED
alert_reopened = Alert.objects.create(
    project=project,
    title="Alert UAT - Listrik Padam",
    severity=Alert.SEVERITY_HIGH,
    status=Alert.STATUS_NEW,
)
acknowledge_alert(alert_reopened.id, analis)
assign_alert(alert_reopened.id, analis, analis)
resolve_alert(alert_reopened.id, analis, note="Done")
reopen_alert(alert_reopened.id, koordinator, note="Isu muncul lagi")
```

---

## Perkiraan

**2 minggu** (sesuai SRS §13.1):
- Minggu 1: persiapan data, sesi UAT pertama, perbaikan temuan menghalangi, iterasi kedua
- Minggu 2: perbaikan temuan mengganggu (kalau waktu cukup), dokumentasi hasil, verifikasi akhir

Kalau temuan menghalangi banyak, tambah waktu. Kalau sedikit, 2 minggu lebih dari cukup.

---

## Next Step

**Setelah UAT lulus:** sistem siap produksi (atau iterasi berikutnya).
