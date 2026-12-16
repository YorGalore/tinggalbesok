# Staging Port: F-05 Notification & QA

## What changed

Ported Feature F-05 onto `staging` while preserving the Incident/War Room implementation already merged there. The branch already contained `analytics.0032_incident_alert_link`; the notification outbox is therefore `analytics.0033_alertnotification`.

- Added `AlertNotification` for lifecycle events, recipients, channel, attempts, retry schedule, terminal failure, and sent timestamp.
- Assignment/reassignment services persist outbox rows in their existing atomic transactions.
- Alert creation queues the lifecycle event, retains the existing channel delivery/audit record, and records the result in the new outbox.
- The separate scheduler dispatches queued assignments and retries using deterministic backoff.
- Added `PANTAU_NOTIFICATIONS_ENABLED` and passed it, along with existing SMTP settings, to both Compose services.
- Added legacy lifecycle backfill and outbox forward/reverse migration tests.
- Alert creation now uses lifecycle status `New`; deduplication also recognizes active lifecycle states.
- Corrected timestamp ties in governance audit ordering with a `-pk` tie-breaker.
- Added the Kulon Progo UAT checklist at `docs/capstone/tanggap/UAT_F05_QA.md`.

## Files changed

- `.env.example`, `docker-compose.yml`, `pantau/settings.py`
- `apps/analytics/alerting.py`, `models.py`, `services.py`, `notification_outbox.py`
- `apps/analytics/migrations/0033_alertnotification.py`
- `apps/analytics/tests/test_alert_notifications.py`, `test_alerts_warroom.py`, `test_migrations.py`
- `apps/governance/management/commands/run_scheduler.py`, `models.py`
- `apps/governance/migrations/0017_alter_auditlogentry_options.py`
- This summary and `UAT_F05_QA.md`

## Verification

- `python manage.py check`: passed.
- `python manage.py makemigrations --check --dry-run`: no changes.
- `python manage.py test apps.analytics.tests.test_alert_notifications`: 8 tests passed.
- `python manage.py test apps.analytics.tests.test_migrations`: 3 tests passed.
- Touched alert/channel/incident suites: 116 tests, 115 passed, 1 skipped.
- Full staging suite: 1,079 tests, 1,078 passed, 1 skipped, 0 failures/errors.
- PostgreSQL 17 focused notification suite: 8 tests passed.
- Full PostgreSQL 17 suite: 1,079 tests passed, 0 failures/errors (839.753 seconds).
- `GET /healthz/`: HTTP 200, `{"status":"ok","database":"ok"}`.
- `docker compose config --quiet`: passed.

## Compatibility

The existing staging lifecycle, alert UI, workload dashboard, and War Room code were retained. No broker or new dependency was added, and detection thresholds were not changed.
