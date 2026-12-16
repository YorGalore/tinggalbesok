# Rencana Implementasi Tanggap — PANTAU

**Tim:** Arnold (Lifecycle), Ajie (Incident/UI), Matthew (Notifikasi/QA)  
**Ground Truth:** `../PRD.md`, `../SRS.md`  
**Baseline Test:** 886 tes (codebase eksisting)  
**Target:** +164 tes → ~1050 tes

---

## Pemetaan Proyek

| Dokumen | Topik | Tim |
|---|---|---|
| `docs/capstone1/` | **Provenance** (collected_at, checksum, ekspor) | Proyek lain |
| `docs/capstone/PRD.md`, `SRS.md` | **Tanggap** (alert lifecycle, audit, War Room) | **Arnold/Ajie/Matthew** |

**⚠️ Capstone1 ≠ Capstone Arnold/Ajie/Matthew.** Dua proyek berbeda, satu codebase.

---

## Langkah Implementasi (9 Plan)

| # | Plan | Pemilik | Hari | Test Target | Status |
|---|---|---|---|---|---|
| 00 | Discovery & Kontrak | Semua | 1 | — | SELESAI |
| 01 | State Machine + Migrasi | Arnold | 3 | +15 | SELESAI (+21 tests) |
| 02 | Acknowledge + Assign | Arnold | 3 | +25 | SELESAI (+21 tests) |
| 03 | Resolve + Reopen | Arnold | 2 | +15 | SELESAI (+17 tests) |
| 04 | Incident + War Room | Ajie | 4 | +20 | SELESAI (+39 tests) |
| 05 | Notifikasi Outbox + Retry | Matthew | 4 | +18 | Belum |
| 06 | Perluasan UI | Ajie | 3 | +12 | SELESAI (+25 tests) |
| 07 | Pengujian Keamanan | Matthew | 3 | +25 | Belum |
| 08 | Dashboard Beban Kerja | Ajie | 2 | +5 | SELESAI (+13 tests) |
| 09 | UAT | Semua | 2 minggu | — | Belum |

**Total:** ~25 hari kerja, ~2 minggu kalender dengan paralel

---

## Jalur Kritis

```
00 → 01 → 02 → 03 (Arnold: 9 hari)
         ├─→ 04 (Ajie: paralel setelah 01)
         └─→ 05 (Matthew: paralel setelah 01)
              → 06 (Ajie)
              → 07 (Matthew)
              → 08 (Ajie, opsional)
              → 09 (UAT semua)
```

**L4/L5 bisa paralel L2-L3** setelah kontrak AlertTransition (L1) landing.

---

## Prasyarat Setiap Plan

| Plan | Prasyarat | Blocker |
|---|---|---|
| 01 | 00 selesai | Kontrak AlertTransition disepakati |
| 02 | 01 migrasi landing, service skeleton ada | — |
| 03 | 02 acknowledge/assign berfungsi | — |
| 04 | 01 AlertTransition ada (untuk timeline) | — |
| 05 | 01 service layer ada (untuk outbox hook) | — |
| 06 | 02-04 berfungsi (untuk UI render) | — |
| 07 | 01-06 selesai (untuk security test) | — |
| 08 | 02-03 selesai (untuk agregasi) | — |
| 09 | 01-08 selesai | — |

---

## Pemetaan ke SRS

| Plan | FR Coverage | Test Count |
|---|---|---|
| 01 | FR-LC-001..008, DR-001..044, FR-MG-001..003 | +15 |
| 02 | FR-LC-004, FR-AS-001..007, FR-AU-001..003 | +25 |
| 03 | FR-LC-005..006, FR-AU-001 | +15 |
| 04 | FR-IN-001..008, FR-AU-005 | +20 |
| 05 | FR-NT-001..009, DR-030..031 | +18 |
| 06 | FR-UI-001..007 | +12 |
| 07 | FR-SEC-001..004, TC-040..047 | +25 |
| 08 | FR-DB-001..003 | +5 |
| 09 | UAT-01..06 | — |

**Total FR:** 60+ requirement terpetakan

---

## Kriteria Lulus Global

Setiap plan MUST memenuhi (SRS §13.4):

- [ ] Test baru hijau
- [ ] Baseline 886 tes tetap hijau
- [ ] Audit log akurat (pelaku, waktu, asal, tujuan)
- [ ] Tidak ada bypass service layer (TC-047)
- [ ] Tenant isolation teruji
- [ ] Migrasi teruji (maju + mundur bila aman)
- [ ] PR cross-review anggota lain
- [ ] ID requirement di nama test/docstring
- [ ] TBD-REPO yang dikerjakan dicatat di Decision Log

---

## Risiko (dari SRS §12)

| ID | Risiko | Mitigasi | Plan Terdampak |
|---|---|---|---|
| R-1 | Migrasi konflik dengan tim lain | Feature branch + cross-review | 01, 04, 05 |
| R-2 | Alert lama tanpa status rusak | Backfill ke NEW, test data lama | 01 |
| R-3 | Race condition assign | Row lock + constraint DB + test PostgreSQL | 02 |
| R-4 | Notifikasi gagal menggagalkan transisi | Outbox pattern (tulis dulu, kirim terpisah) | 05 |
| R-7 | UAT tidak ada peserta | Konfirmasi dini, fallback internal | 09 |
| R-8 | Migrasi mundur tidak aman | Test maju aja, mundur bila aman | 01, 04, 05 |

---

## Konvensi

**Nama test:** `test_<id_requirement>_<deskripsi>`

Contoh:
```python
def test_FR_LC_003_invalid_transition_rejected(self):
    """FR-LC-003: RESOLVED → ASSIGNED langsung ditolak."""
    alert = self._create_alert(status=Alert.STATUS_RESOLVED)
    with self.assertRaises(InvalidTransitionError):
        assign_alert(alert.id, self.analyst, self.analyst)
```

**Mutation check:** Setiap plan punya tabel mutasi → test yang harus gagal.

**TDD:** Test ditulis dulu (gagal) → implementasi → hijau → refactor.

---

## File Baru yang Akan Dibuat

```
pantau/
├── apps/analytics/
│   ├── models.py              # Extend Alert, tambah AlertTransition
│   ├── services.py            # BARU: satu-satunya jalur transisi
│   ├── exceptions.py          # BARU: InvalidTransitionError, dll
│   ├── migrations/
│   │   ├── 0029_alert_lifecycle.py
│   │   ├── 0030_alert_transition.py
│   │   ├── 0031_alert_resolved_at.py
│   │   ├── 0032_incident_alert_link.py
│   │   └── 00ZZ_notification_outbox_fields.py
│   ├── tests/
│   │   ├── test_alert_lifecycle.py          # Plan 01
│   │   ├── test_acknowledge_assign.py       # Plan 02
│   │   ├── test_resolve_reopen.py           # Plan 03
│   │   ├── test_war_room.py                 # Plan 04
│   │   ├── test_incident_alert_migration.py # Plan 04 (migrasi 2 tenant)
│   │   ├── test_alert_ui.py                 # Plan 06
│   │   ├── test_dashboard.py                # Plan 08
│   │   ├── test_alert_security.py           # Plan 07
│   │   └── test_notification_outbox.py      # Plan 05
│   └── views.py               # Extend untuk war_room_incident, alert_list, alert_detail
├── templates/analytics/
│   ├── alert_list.html        # Plan 06
│   ├── alert_detail.html      # Plan 06
│   ├── workload_dashboard.html # Plan 08
│   └── war_room_incident.html # Plan 04
└── docs/capstone/tanggap/
    ├── 00-discovery.md        # ✓ Selesai
    ├── 01-state-machine.md
    ├── 02-acknowledge-assign.md
    ├── 03-resolve-reopen.md
    ├── 04-incident-warroom.md
    ├── 05-notifikasi-outbox.md
    ├── 06-perluasan-ui.md
    ├── 07-pengujian-keamanan.md
    ├── 08-dashboard.md
    ├── 09-uat.md
    └── README.md              # Dokumen ini
```

---

## Versi

**v0.1** — 2026-12-09: Plan awal (Arnold/Ajie/Matthew)
**v0.2** — 2026-12-15: Update status Plan 02–04 selesai dan daftar file aktual Plan 04 (Ajie)
**v0.3** — 2026-12-16: Update status Plan 06 selesai di atas staging pasca PR #54 (Ajie)
**v0.4** — 2026-12-16: Update status Plan 08 selesai di atas staging pasca PR #55 — seluruh bagian Ajie (Plan 04, 06, 08) tuntas (Ajie)
