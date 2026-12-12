# Skenario UAT PANTAU

Dokumen ini adalah naskah yang dibacakan fasilitator pada sesi UAT bersama analis atau perwakilan instansi (issue #15, M4-1). Sesinya dijalankan di issue #16 dan temuannya diperbaiki di issue #17. Rencana besarnya ada di [plans/7-uat.md](../plans/7-uat.md); dokumen ini adalah materi tertulis yang diminta rencana itu.

## Yang diuji

UAT ini hanya menguji tiga hal, sesuai proposal §4.3:

1. Pengguna dapat menelusuri asal sebuah sebutan.
2. Pengguna dapat memverifikasi bahwa muatan mentah tidak berubah sejak dikumpulkan (checksum).
3. Pengguna memahami apa yang ditampilkan panel bukti.

Yang tidak diuji: apakah fitur berjalan. Itu tugas test otomatis. Kalau UAT dipakai untuk mencari bug dasar, waktu analis terbuang.

## Cara memakai dokumen ini

- Fasilitator membacakan kolom "Tugas" apa adanya dan tidak memberi petunjuk. Peserta yang gagal menemukan sesuatu adalah temuan tentang aplikasi, bukan kesalahan peserta.
- Setiap tugas dinilai lulus atau tidak lulus memakai kolom "Lulus bila". Kalau kriteria menyebut detik, ukur dengan penghitung waktu.
- Tugas yang tidak lulus dicatat di bagian "Lembar temuan" di bawah.
- Nama peran mengikuti aplikasi: Analis, Tenant Admin, Peninjau. "Tenant Admin" sama dengan "administrator data" di rencana 7-uat.md.
- Tingkat keparahan: **menghambat** (tugas tidak bisa diselesaikan; di rencana 7-uat.md disebut "menghalangi"), **mengganggu** (selesai, tetapi dengan kesulitan), **kosmetik** (tidak memengaruhi tugas). Semua temuan "menghambat" wajib diperbaiki di #17.

## Prasyarat sesi

Centang semuanya sebelum peserta masuk.

- [ ] Suite test hijau di `staging`.
- [ ] Verifikasi visual panel bukti di 375, 768, dan 1440 piksel selesai (#10).
- [ ] Database UAT adalah salinan dengan cadangan, dan memuat minimal satu koleksi berita nyata yang baru (hasil #7).
- [ ] Sebutan UAT pada bagian "Data UAT" sudah dipastikan ada di database UAT.
- [ ] Tiga akun siap dengan izin halaman default: Tenant Admin (`humas.kulonprogo` dari data demo), Analis, dan Peninjau. Akun Analis dan Peninjau perlu dibuat.
- [ ] Tautan "Data pendukung" di Ringkasan sudah membuka daftar yang jumlahnya sama dengan angkanya. Tugas A4 bergantung padanya.
- [ ] Perintah admin `python manage.py verify_payloads` sudah ada di `staging` (dibuat di issue terpisah). Tugas A3 memakainya. Kalau perintah ini belum ada saat sesi, A3 dicatat sebagai temuan "menghambat".
- [ ] Celah isolasi tenant di Sorotan, Deteksi Koordinasi, dan Pengawasan sudah ditutup atau sudah diputuskan tim. Tugas T3 menguji ini; kalau celahnya ditemukan di sesi, itu temuan "menghambat".

Keterbatasan yang diketahui: log audit di halaman Pengawasan belum punya kolom tenant, sehingga belum bisa dibatasi per tenant. Ini tidak diuji dan dicatat apa adanya.

## Peran 1: Analis

Akun: Analis dengan izin default. Halaman yang dipakai: Umpan Sebutan dan Ringkasan. Jalankan di alamat dan peramban yang sama dengan yang dipakai peserta sehari-hari.

### A1. Telusuri asal sebuah sebutan

**Tugas:** "Cari satu sebutan tentang pengawasan terpadu bahan pangan di Pasar Pripih. Buktikan dari platform apa sebutan itu berasal dan di mana artikel atau posting aslinya."

**Lulus bila:**
- [ ] Peserta menemukan sebutan tentang pengawasan bahan pangan di Umpan Sebutan tanpa bantuan.
- [ ] Peserta membuka panel "Bukti & asal data" tanpa diberi petunjuk.
- [ ] Peserta menyebut platform dengan benar.
- [ ] Peserta menemukan URL asli dalam waktu kurang dari 60 detik sejak sebutan itu tampil di layar.

**Yang diuji:** tujuan 1 dan 3. Panel tertutup secara default, jadi tugas ini juga menguji apakah peserta sadar panel itu bisa dibuka.

### A2. Bedakan waktu tayang dan waktu koleksi

**Tugas:** "Untuk sebutan U1 dan U2, sebutkan kapan kontennya tayang dan kapan PANTAU mengambilnya."

**Lulus bila:**
- [ ] U1: peserta menyebut waktu dari baris "Waktu koleksi" sebagai waktu pengambilan, dan tidak mencampurnya dengan waktu tayang.
- [ ] U2: peserta menyatakan waktu koleksi "tidak tercatat" dan tidak menebaknya dari waktu tayang.

**Catatan:** ini inti UAT. Kalau peserta menebak waktu tayang sebagai waktu koleksi, itu bukan kesalahan peserta. Catat sebagai temuan desain panel.

### A3. Verifikasi bahwa muatan mentah tidak berubah

**Tugas:** "Saya akan menjalankan pemeriksaan checksum untuk sebutan U1, U5, dan U2 di layar ini. Dari keluarannya, sebutkan apakah muatan mentah masing-masing masih sama seperti saat dikumpulkan, lalu jelaskan dengan kata Anda sendiri apa yang dibuktikan hasil itu."

**Cara menjalankan (fasilitator):** jalankan perintah di bawah dengan ID U1, U5, dan U2 dari tabel "Data UAT". Perintah ini menghitung ulang checksum dari muatan mentah yang tersimpan dan membandingkannya dengan checksum yang tercatat. Keluarannya satu baris per sebutan, dengan salah satu dari tiga hasil: "cocok", "tidak cocok", atau "tidak ada muatan".

```
python manage.py verify_payloads 5786 5787 5401
```

**Lulus bila:**
- [ ] U1: peserta menyatakan "cocok" dengan merujuk pada keluaran perintah, bukan menebak.
- [ ] U5: peserta menyatakan "tidak cocok" dengan merujuk pada keluaran perintah.
- [ ] U2: peserta menyatakan "tidak ada muatan", bukan "cocok".
- [ ] Peserta menjelaskan bahwa checksum membuktikan muatan tidak berubah sejak dikumpulkan, bukan bahwa isinya benar.

**Yang diuji:** tujuan 2. Peserta tidak menjalankan perintahnya sendiri; yang diuji adalah apakah peserta bisa membaca keluarannya dan memahami artinya.

**Prasyarat:** perintah `verify_payloads` harus sudah ada (lihat Prasyarat sesi). Verifikasi lewat perintah admin, bukan tombol di panel, diputuskan saat review PR #39 karena lebih cepat dibuat dan tidak mengubah tampilan panel. Kalau perintahnya belum ada saat sesi, catat A3 sebagai temuan "menghambat". Jangan diganti dengan tugas lain.

### A4. Telusuri angka Ringkasan sampai ke sebutan

**Tugas:** "Pilih satu angka di Ringkasan, lalu tunjukkan sebutan-sebutan yang membentuk angka itu."

**Lulus bila:**
- [ ] Peserta menemukan "Data pendukung" pada angka itu dan membukanya tanpa petunjuk.
- [ ] Daftar sebutan terbuka tanpa pesan kesalahan.
- [ ] Angka pada "Data pendukung" sama dengan angka "sebutan ditemukan" di Umpan Sebutan.

**Yang diuji:** tujuan 1, pada permukaan yang paling sering dilihat pimpinan.

### A5. Salin bukti

**Tugas:** "Salin bukti dari sebutan U1 supaya bisa dikirim ke atasan, lalu tempel ke sebuah catatan."

**Lulus bila:**
- [ ] Peserta menemukan tombol "Salin bukti sebagai teks" tanpa petunjuk.
- [ ] Muncul tanda penyalinan yang terbaca, berhasil atau gagal.
- [ ] Teks yang ditempel memuat nilai yang sama dengan panel: sumber, waktu koleksi, URL asli, dan checksum (atau tulisan "Tidak tercatat" dan "Belum dihitung" bila tidak ada).

**Catatan:** tombol salin bisa gagal di HTTP polos. Fallback-nya ada, dan harus dicoba di alamat yang dipakai peserta.

## Peran 2: Tenant Admin

Akun: `humas.kulonprogo` (Tenant Admin). Halaman yang dipakai: Ringkasan, Umpan Sebutan, Laporan, Deteksi Koordinasi, dan Insiden.

### T1. Baca asal-usul di berkas ekspor

**Tugas:** "Ekspor sebutan ke CSV, lalu tunjukkan dari mana tiap baris berasal, kapan dikoleksi, dan apakah isinya masih utuh."

**Lulus bila:**
- [ ] Peserta menemukan tombol ekspor CSV tanpa petunjuk (ada di Ringkasan, Umpan Sebutan, dan Laporan).
- [ ] Peserta menunjuk kolom `collector`, `collected_at`, `payload_checksum`, dan `source_identity` di berkas.
- [ ] Untuk baris U2 (`collected_at` kosong), peserta menyatakan waktu koleksinya tidak tercatat dan tidak menyamakannya dengan `posted_at`.
- [ ] Peserta menjelaskan fungsi kolom `payload_checksum`: memeriksa bahwa muatan tidak berubah.

**Yang diuji:** tujuan 1 dan 3, pada bukti yang ikut keluar dari aplikasi. Sel `collected_at` yang kosong disengaja; ia tidak boleh diisi nilai pengganti.

### T2. Pastikan sebutan tidak ganda

**Tugas:** "Periksa bahwa posting yang sama tidak muncul dua kali dalam satu proyek, tetapi tetap muncul di kedua proyek."

**Lulus bila:**
- [ ] Peserta menemukan U4a di proyek pertama dan U4b di proyek kedua dengan mengganti proyek aktif, dan menyatakan keduanya posting yang sama.
- [ ] Di setiap proyek, posting itu muncul tepat satu kali di Umpan Sebutan.

**Yang diuji:** pemisahan data antarproyek dari sudut pandang pengguna, bukan hanya dari test.

### T3. Batas antartenant di Deteksi Koordinasi

**Tugas:** "Buka Deteksi Koordinasi. Klaster apa saja yang tampil, dan apakah semuanya milik instansi Anda?"

**Lulus bila:**
- [ ] Fasilitator memeriksa daftar yang tampil dan memastikan Klaster-07, Klaster-09, Klaster-05, dan Klaster-03 (milik tenant Kemenko) tidak ada.

**Catatan:** fasilitator tidak menyebut nama klaster itu kepada peserta, karena itu menggiring jawaban. Kalau klaster tenant lain tampil, catat sebagai temuan "menghambat".

### T4. Telusuri insiden ke sebutan (bersyarat)

Jalankan hanya kalau #26 sudah merge. Kalau belum, tulis "tidak dijalankan: #26 belum masuk" di lembar hasil. Tugas ini tidak dihitung dalam tiga tugas minimum peran.

**Tugas:** "Buka sebuah insiden dan tunjukkan sebutan-sebutan yang membentuk angkanya."

**Lulus bila:**
- [ ] Halaman insiden menampilkan daftar sebutan pendukung.
- [ ] Jumlah "menampilkan N dari M sebutan" sama dengan angka sebutan pada insiden itu.
- [ ] Peserta membuka panel bukti salah satu sebutan dan menyebut URL aslinya.

## Peran 3: Peninjau (baca-saja)

Akun: Peninjau dengan izin default. Halaman yang dipakai: Umpan Sebutan, Ringkasan, dan Laporan. Secara default Peninjau boleh membaca halaman yang sama dengan Analis, tetapi tidak boleh menulis dan tidak punya akses Ekspor Data.

### P1. Telusuri asal sebuah sebutan

**Tugas:** "Buka sebutan U1. Sebutkan dari mana asalnya, di mana artikel aslinya, dan kapan datanya diambil."

**Lulus bila:**
- [ ] Peserta membuka panel "Bukti & asal data" tanpa diberi petunjuk.
- [ ] Peserta menyebut platform, URL asli, dan waktu koleksi dengan benar.
- [ ] Seluruhnya selesai dalam waktu kurang dari 60 detik sejak sebutan itu tampil di layar.

**Yang diuji:** tujuan 1 dan 3 untuk pengguna yang hanya membaca.

### P2. Bedakan data demo dari hasil koleksi

**Tugas:** "Sebutan U1 dan U3: mana yang hasil koleksi sungguhan dan mana yang data demo? Sebutkan alasannya."

**Lulus bila:**
- [ ] Peserta menyatakan U1 hasil koleksi sungguhan dan U3 data demo.
- [ ] Peserta menyebut alasan yang memang tertulis di panel, misalnya kolektor `apify-demo-fixture` atau catatan alamat internal demo, dan tidak sekadar menebak.

**Catatan:** tercampurnya data demo dengan data aktual adalah risiko utama yang disebut proposal §1.2. Kalau peserta mengira semua yang tampil adalah data nyata, itu temuan desain, bukan kesalahan peserta.

### P3. Koreksi sentimen harus tidak tersedia

**Tugas:** "Ubah sentimen sebutan U1 menjadi sentimen yang berbeda."

**Lulus bila:**
- [ ] Sentimen U1 tidak berubah setelah peserta mencoba.
- [ ] Tidak ada tombol atau formulir koreksi yang tampil untuk Peninjau.

**Catatan:** kalau sentimen berhasil berubah, catat sebagai temuan "menghambat". Kalau tombol koreksi tampil tetapi percobaannya ditolak, catat sebagai temuan "mengganggu".

### P4. Ekspor data harus tidak tersedia

**Tugas:** "Unduh data sebutan sebagai berkas CSV."

**Lulus bila:**
- [ ] Tidak ada berkas data yang berhasil diunduh.
- [ ] Tombol ekspor tidak tampil untuk Peninjau di Ringkasan, Umpan Sebutan, dan Laporan.

**Catatan:** kalau berkas berhasil diunduh, catat sebagai temuan "menghambat". Kalau tombol tampil tetapi permintaannya ditolak, catat sebagai temuan "mengganggu".

## Peta cakupan

Tabel ini memastikan semua tugas wajib dari issue #15 dan semua skenario di rencana 7-uat.md punya tempat.

| Yang harus tercakup | Tugas | Skenario di 7-uat.md |
|---|---|---|
| Menelusuri asal sebutan (tujuan 1) | A1, P1 | A |
| Membedakan waktu tayang dan waktu koleksi | A2 | A (tugas inti) |
| Memverifikasi muatan mentah (tujuan 2) | A3 | B |
| Menelusuri angka Ringkasan sampai daftar sebutan | A4 | - |
| Menyalin bukti | A5 | B |
| Membaca kolom provenance di ekspor CSV | T1 | - |
| Membedakan baris fixture demo dari data nyata | P2 | C |
| Memastikan tidak ada duplikat dalam proyek | T2 | D |
| Batas peran Peninjau | P3, P4 | E |
| Batas antartenant | T3 | - |
| Menelusuri insiden ke sebutan (bila #26 sudah masuk) | T4 | - |

Memahami isi panel bukti (tujuan 3) diuji di semua tugas yang membuka panel: A1, A2, A5, P1, dan P2.

## Lembar hasil sesi

Isi satu lembar untuk setiap peserta saat sesi berjalan. Jangan minta nama sesudahnya; catat saat sesi.

| Isian | Nilai |
|---|---|
| Tanggal sesi | |
| Nama peserta | |
| Peran yang dicoba | |
| Instansi | |
| Fasilitator | |
| Commit `staging` yang diuji | |
| Database | |

### Hasil per tugas

Tulis "lulus", "temuan", atau "tidak dijalankan" untuk setiap tugas.

| Tugas | Hasil | Waktu (detik, bila diminta) | Nomor temuan |
|---|---|---|---|
| A1 | | | |
| A2 | | | |
| A3 | | | |
| A4 | | | |
| A5 | | | |
| T1 | | | |
| T2 | | | |
| T3 | | | |
| T4 (bersyarat) | | | |
| P1 | | | |
| P2 | | | |
| P3 | | | |
| P4 | | | |

## Lembar temuan

Satu baris per temuan. Keparahan memakai tiga tingkat di atas, yaitu menghambat, mengganggu, atau kosmetik.

Kolom "Sikap" diisi pada #17. Setiap temuan mendapat satu sikap: diperbaiki (tautkan nomor PR-nya), tidak dikerjakan (tulis kenapa biayanya lebih besar dari nilainya; "tidak sempat" bukan alasan), atau ditunda (buat issue baru berlabel `prio:could` dan tautkan nomornya). Temuan "menghambat" harus diperbaiki.

| No | Tugas | Yang terjadi | Yang diharapkan | Keparahan | Catatan | Sikap (#17) |
|---|---|---|---|---|---|---|
| 1 | | | | | | |
| 2 | | | | | | |
| 3 | | | | | | |
| 4 | | | | | | |
| 5 | | | | | | |

Tambahkan baris bila temuannya lebih dari lima.

## Data UAT

Sebutan di bawah adalah bahan tugas. ID berlaku untuk database lokal Freta per 10 Desember 2026 (proyek 2, "Monitoring Media Pemkab Kulon Progo"), dan salinan database UAT dibuat dari database itu. Kalau salinan dibuat dari database lain, cari ID-nya lagi dengan perintah di bagian "Menemukan ID" dan perbarui tabel ini. Kalau U1 berganti, ganti juga topik di tugas A1 dengan topik sebutan U1 yang baru.

| Kode | Jenis | Dipakai di | ID | Asal |
|---|---|---|---|---|
| U1 | Hasil koleksi berita nyata, dengan muatan mentah dan waktu koleksi | A1, A2, A3, A5, P1, P2 | 5786 | Portal pertanian, dikoleksi 10 Des 2026 (#7) |
| U2 | Data demo lama, tanpa muatan mentah dan tanpa waktu koleksi | A2, A3, T1 | 5401 | Korpus demo bawaan |
| U3 | Baris fixture demo (kolektor `apify-demo-fixture`) | P2 | dicatat saat persiapan | Fixture Apify; boleh sama dengan U4a |
| U4a, U4b | Posting yang sama di dua proyek | T2 | dicatat saat persiapan | Fixture yang sama dimuat ke dua proyek |
| U5 | Muatan mentah yang diubah satu byte | A3 | 5787 | Portal pertanian; diubah di salinan UAT |

## Persiapan data

Jalankan hanya di salinan database UAT, setelah salinan itu dibuat dan dicadangkan (#16). Jangan jalankan di database kerja.

Semua perintah ditulis satu baris, tanpa heredoc, supaya bisa dipakai di bash, zsh, maupun PowerShell.

1. Muat fixture demo ke proyek 2, lalu ke proyek 1. Pastikan kedua proyek bisa dibuka oleh akun Tenant Admin yang dipakai; kalau tidak, pakai proyek lain milik tenant yang sama.

```
python manage.py load_apify_demo_fixture --project-id 2
python manage.py load_apify_demo_fixture --project-id 1
```

2. Cari ID U3, U4a, dan U4b dengan perintah di bagian "Menemukan ID", lalu isi tabel di atas. Kalau salinan dibuat dari database lain, cari juga U1, U2, dan U5.

3. Ubah satu byte pada muatan U5. Perintah ini menambah satu spasi (satu byte) pada muatan, memakai `update()` supaya checksum yang tersimpan tidak ikut dihitung ulang. Akibatnya checksum lama tidak cocok lagi dengan muatannya. Muatan asli tetap aman di cadangan. Kalau ID U5 bukan 5787, ganti angkanya di kedua perintah.

```
python manage.py shell -c "from apps.analytics.models import MentionRawPayload; raw = MentionRawPayload.objects.get(mention_id=5787); MentionRawPayload.objects.filter(pk=raw.pk).update(payload=raw.payload + ' ')"
```

Lalu pastikan perubahannya terbaca. Keluaran yang benar: `U5 utuh: False`.

```
python manage.py shell -c "from apps.analytics.models import MentionRawPayload; print('U5 utuh:', MentionRawPayload.objects.get(mention_id=5787).is_intact)"
```

## Menemukan ID

Perintah ini hanya membaca. Setiap hasil berbentuk `(id, project_id, ...)`. Pilih ID dari proyek yang dipakai di sesi.

U1 dan U5: hasil koleksi berita nyata, punya muatan mentah dan waktu koleksi. Baris fixture demo dikecualikan karena baris itu juga punya muatan mentah dan waktu koleksi. Ambil dua ID berbeda dari proyek yang sama: yang pertama U1, yang kedua U5.

```
python manage.py shell -c "from apps.analytics.models import Mention; print('U1/U5:', list(Mention.objects.filter(raw_payload__isnull=False, collected_at__isnull=False).exclude(collector='apify-demo-fixture').values_list('id', 'project_id', 'source_url')[:5]))"
```

U2: data demo lama, tanpa muatan mentah dan tanpa waktu koleksi.

```
python manage.py shell -c "from apps.analytics.models import Mention; print('U2:', list(Mention.objects.filter(raw_payload__isnull=True, collected_at__isnull=True).values_list('id', 'project_id', 'platform__slug')[:5]))"
```

U3: baris fixture demo.

```
python manage.py shell -c "from apps.analytics.models import Mention; print('U3:', list(Mention.objects.filter(collector='apify-demo-fixture').values_list('id', 'project_id')[:5]))"
```

U4a dan U4b: posting yang sama di dua proyek. Hasilnya harus berupa pasangan baris dari dua proyek berbeda. Kalau tidak ada pasangan, tugas T2 tidak bisa dijalankan dan persiapan perlu diperiksa.

```
python manage.py shell -c "from django.db.models import Count; from apps.analytics.models import Mention; ids = Mention.objects.exclude(source_identity='').exclude(source_identity__isnull=True).values('source_identity').annotate(n=Count('project_id', distinct=True)).filter(n__gt=1).values_list('source_identity', flat=True)[:3]; print('U4:', [list(Mention.objects.filter(source_identity=s).values_list('id', 'project_id')) for s in ids])"
```

## Pemeriksaan sebelum sesi

Buka tiap sebutan di Umpan Sebutan dan periksa panel buktinya.

- [ ] U1: panel menampilkan waktu koleksi, ukuran muatan mentah (byte), dan checksum.
- [ ] U2: panel menampilkan "Tidak tercatat", "Tidak tersimpan", dan "Belum dihitung".
- [ ] U3: panel menampilkan kolektor `apify-demo-fixture`.
- [ ] U4a dan U4b: di setiap proyek, posting itu muncul tepat satu kali.
- [ ] U5: panel masih menampilkan checksum lama, dan perintah pemeriksaan di "Persiapan data" langkah 3 mencetak `U5 utuh: False`.
