# UAT F-05 — Notifikasi Alert dan War Room

## Persiapan

- Jalankan versi staging dengan akun analis dan koordinator pada tenant Kulon Progo.
- Aktifkan `PANTAU_NOTIFICATIONS_ENABLED=true`.
- Pastikan kanal email/webhook/push yang dipakai sudah dikonfigurasi.
- Pastikan service `scheduler` aktif dan dapat mengakses database.

## Checklist Skenario

| ID | Peran | Tindakan | Hasil yang diharapkan | Status |
|---|---|---|---|---|
| UAT-01 | Analis | Buka daftar alert baru. | Alert menampilkan status `New/Baru`. | [ ] |
| UAT-02 | Analis | Acknowledge alert baru. | Status menjadi `Acknowledged`; audit transition mencatat pelaku dan catatan. | [ ] |
| UAT-03 | Analis | Self-assign alert yang sudah di-acknowledge. | Status menjadi `Assigned`; analis tersebut tercatat sebagai pemilik. | [ ] |
| UAT-04 | Koordinator | Assign alert kepada analis tenant yang sama. | Alert menjadi `Assigned`; outbox mencatat penerima dan event `alert_assigned`. | [ ] |
| UAT-05 | Koordinator | Coba assign kepada user tenant lain. | Akses ditolak; status, assignee, dan audit tidak berubah. | [ ] |
| UAT-06 | Pemilik/Koordinator | Resolve alert dengan catatan. | Status menjadi `Resolved`; audit menyimpan alasan dan pemilik terakhir. | [ ] |
| UAT-07 | Analis/Koordinator | Reopen alert dengan catatan. | Status menjadi `Reopened`; assignee dikosongkan untuk penugasan ulang. | [ ] |
| UAT-08 | Analis | Konversi alert acknowledged/assigned/reopened menjadi Incident. | Incident terhubung satu-ke-satu; history alert tetap ada di War Room. | [ ] |
| UAT-09 | Koordinator | Tambahkan catatan pada War Room. | Aktivitas incident dan transition alert tersaji dalam urutan kronologis. | [ ] |
| UAT-10 | Analis | Amati alert baru dan tunggu tick scheduler. | Notifikasi `alert_created` tercatat dan status delivery menunjukkan sent atau retrying. | [ ] |
| UAT-11 | Analis | Amati alert yang ditugaskan. | Notifikasi assignment masuk ke outbox dengan recipient yang benar dan scheduler memprosesnya. | [ ] |
| UAT-12 | Operator | Ulangi assignment dengan `PANTAU_NOTIFICATIONS_ENABLED=false`. | Tidak ada record outbox baru. | [ ] |

## Pemeriksaan Akhir

- Akses ID lintas tenant ditolak dengan 403/404.
- Kegagalan kanal tersimpan sebagai `retrying`, lalu menjadi `failed` setelah batas retry.
- `GET /healthz/` mengembalikan HTTP 200 dan `{"status":"ok","database":"ok"}`.

Catat versi aplikasi, akun/peran yang diuji, waktu pelaksanaan, hasil tiap ID, serta bukti kegagalan atau retry untuk tindak lanjut.
