# Logbook Capstone PANTAU — Provenance & Evidence

Satu berkas per minggu, `YYYY-Www.md`, di-commit. Lima butir per minggu:

1. Yang selesai, dengan SHA commit
2. Jumlah test, sebelum → sesudah
3. Yang rusak dan bagaimana diperbaiki
4. Yang terhambat, dan oleh apa
5. Rencana minggu depan

Logbook ini adalah **luaran**, bukan diary. Tulis hari Jumat. Jangan direkonstruksi
di akhir semester — rekonstruksi selalu menghasilkan logbook yang terlalu rapi
untuk dipercaya.

## Indeks

| Minggu | Fokus | Berkas |
|---|---|---|
| 43 | Fondasi sampai pengujian integrasi | [2026-W43.md](2026-W43.md) |
| 50 | Portal berita baru dan skenario UAT | [2026-W50.md](2026-W50.md) |
| 51 | Plan 04 War Room, Plan 06 UI Alert, & Plan 08 Dashboard Beban Kerja (Tanggap) | [2026-W51.md](2026-W51.md) |

## Cara mengisi

```markdown
# Minggu NN — <fokus>

**Tanggal:** YYYY-MM-DD s.d. YYYY-MM-DD
**Branch aktif:** feat/provenance-identity

## 1. Selesai
- <hal> (`abc1234`)
- <hal> (`def5678`)

## 2. Test
`python manage.py test` → sebelum 693, sesudah 701 (+8)

## 3. Yang rusak
- <gejala> → <penyebab> → <perbaikan> (`sha`)

## 4. Terhambat
- <hal> — menunggu <siapa/apa> sejak <tanggal>

## 5. Rencana minggu depan
- <hal>
```

Butir 3 dan 4 adalah bagian yang paling berguna saat sidang. Logbook yang hanya
berisi keberhasilan tidak membuktikan apa pun tentang proses; logbook yang mencatat
apa yang salah dan bagaimana diperbaiki membuktikannya.
