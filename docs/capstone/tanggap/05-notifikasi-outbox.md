# Plan 05 — Notifikasi Outbox + Retry

**Status: Belum** · **Skema: ya** · **Pemilik: Matthew**

Outbox pattern untuk notifikasi (tulis dalam transaksi, kirim terpisah), retry dengan backoff eksponensial.

---

## Prasyarat

Plan 01 merged. Checklist:
- [x] Service layer ada (untuk hook outbox)
- [x] Baseline 901+ tes hijau

**L5 bisa paralel L2-L3** setelah L1 merged.

---

## Yang Harus Dikerjakan

### Hari 1: Extend NotificationDelivery Model

**Gap:** Model ada tetapi tanpa retry mechanism.

**File:** `apps/analytics/migrations/0032_notification_outbox_fields.py`

```python
# Tambah field untuk retry
NotificationDelivery.add_field(
    "attempt_count",
    models.PositiveSmallIntegerField(default=0)
)

NotificationDelivery.add_field(
    "max_attempts",
    models.PositiveSmallIntegerField(default=3)
)

NotificationDelivery.add_field(
    "next_attempt_at",
    models.DateTimeField(db_index=True)  # Untuk scheduler poll
)

NotificationDelivery.add_field(
    "last_error",
    models.TextField(blank=True, default="")
)

# Untuk dedup (FR-NT-006)
NotificationDelivery.add_field(
    "event_type",
    models.CharField(max_length=32, default="ALERT_ASSIGNED")  # ALERT_CREATED, ALERT_ASSIGNED
)

NotificationDelivery.add_field(
    "alert_transition",
    models.ForeignKey(
        AlertTransition,
        on_delete=models.CASCADE,
        null=True,  # NULL untuk ALERT_CREATED
    )
)

# UniqueConstraint dedup (DR-030)
UniqueConstraint(
    fields=["event_type", "alert", "recipient"],
    condition=Q(alert_transition__isnull=True),
    name="dedup_alert_created"
)

UniqueConstraint(
    fields=["event_type", "alert", "recipient", "alert_transition"],
    condition=Q(alert_transition__isnull=False),
    name="dedup_alert_assigned"
)

# Index scheduler (DR-031)
Index(fields=["status", "next_attempt_at"], name="notif_pending_idx")
```

**Update status choices:**
```python
STATUS_PENDING = "pending"
STATUS_SENT = "sent"
STATUS_FAILED = "failed"
```

---

### Hari 2: Outbox Writer

**File:** `apps/analytics/services.py` (helper internal)

```python
# Config (dari settings atau hardcode)
NOTIFICATIONS_ENABLED = getattr(settings, 'TANGGAP_NOTIFICATIONS_ENABLED', False)
NOTIFY_MAX_ATTEMPTS = getattr(settings, 'TANGGAP_NOTIFY_MAX_ATTEMPTS', 3)
NOTIFY_BACKOFF_SECONDS = getattr(settings, 'TANGGAP_NOTIFY_BACKOFF_SECONDS', [60, 300, 900])

def _create_notification_outbox(
    event_type: str,
    alert: Alert,
    recipient: User,
    transition: AlertTransition = None
) -> NotificationDelivery | None:
    """FR-NT-002: Buat outbox notifikasi dalam transaksi yang sama.
    
    Dipanggil dari assign_alert/reassign_alert.
    
    Returns:
        NotificationDelivery atau None (jika notif disabled)
    """
    if not NOTIFICATIONS_ENABLED:
        return None
    
    # Dedup check (FR-NT-006)
    existing = NotificationDelivery.objects.filter(
        event_type=event_type,
        alert=alert,
        recipient=recipient,
        alert_transition=transition,
    ).first()
    
    if existing:
        logger.debug(f"Notification {event_type} already exists for alert {alert.id}")
        return existing
    
    # Content (FR-NT-009)
    if event_type == "ALERT_CREATED":
        message = (
            f"Alert baru: {alert.title}\n"
            f"Severity: {alert.get_severity_display()}\n"
            f"Lihat: /analytics/alerts/{alert.id}/"
        )
    elif event_type == "ALERT_ASSIGNED":
        message = (
            f"Anda ditugaskan alert: {alert.title}\n"
            f"Severity: {alert.get_severity_display()}\n"
            f"Lihat: /analytics/alerts/{alert.id}/"
        )
    else:
        message = f"Event {event_type} untuk alert {alert.id}"
    
    # Buat outbox
    delivery = NotificationDelivery.objects.create(
        alert=alert,
        recipient=recipient,
        channel="email",  # Default, bisa extend
        status=NotificationDelivery.STATUS_PENDING,
        message=message,
        event_type=event_type,
        alert_transition=transition,
        attempt_count=0,
        max_attempts=NOTIFY_MAX_ATTEMPTS,
        next_attempt_at=timezone.now(),  # Kirim segera
    )
    
    logger.info(
        "Notification outbox created",
        extra={
            "event_type": event_type,
            "alert_id": alert.id,
            "recipient": recipient.username,
            "delivery_id": delivery.id,
        }
    )
    
    return delivery


def _notify_coordinators_alert_created(alert: Alert):
    """FR-NT-002: Notif ALERT_CREATED ke semua koordinator (OQ-06)."""
    if not NOTIFICATIONS_ENABLED:
        return
    
    # Semua COORDINATOR di project yang sama
    coordinators = User.objects.filter(
        analystprofile__role='COORDINATOR',
        analystprofile__project=alert.project,
        is_active=True,
    )
    
    for coord in coordinators:
        _create_notification_outbox("ALERT_CREATED", alert, coord)
```

**Update assign_alert:** Uncomment hook outbox

```python
@transaction.atomic
def assign_alert(alert_id, actor, assignee, note=""):
    # ... existing code ...
    
    # Audit log
    trans = AlertTransition.objects.create(...)
    
    # Outbox notifikasi (FR-NT-002)
    _create_notification_outbox("ALERT_ASSIGNED", alert, assignee, transition=trans)
    
    return alert
```

**Update reassign_alert:** Sama, tambah hook.

---

### Hari 2-3: Scheduler Processor

**File:** `apps/analytics/services.py`

```python
def process_pending_notifications(
    now: datetime = None,
    batch_size: int = None
) -> dict:
    """FR-NT-003: Proses outbox notifikasi (dipanggil scheduler).
    
    Retry logic (FR-NT-004):
    - Attempt 1: immediate
    - Attempt 2: +60s
    - Attempt 3: +300s
    - After 3: FAILED
    
    Returns:
        {"sent": int, "failed": int, "pending": int}
    """
    if now is None:
        now = timezone.now()
    
    if batch_size is None:
        batch_size = getattr(settings, 'TANGGAP_NOTIFY_BATCH_SIZE', 50)
    
    # Query outbox ready (FR-NT-006: skip_locked untuk paralel)
    pending = (
        NotificationDelivery.objects
        .filter(
            status=NotificationDelivery.STATUS_PENDING,
            next_attempt_at__lte=now,
        )
        .select_for_update(skip_locked=True)  # PostgreSQL safe
        [:batch_size]
    )
    
    sent_count = 0
    failed_count = 0
    
    for delivery in pending:
        try:
            # Kirim (FR-NT-003: proses terpisah)
            _send_notification(delivery)
            
            # Sukses
            delivery.status = NotificationDelivery.STATUS_SENT
            delivery.sent_at = now
            delivery.save(update_fields=['status', 'sent_at'])
            
            sent_count += 1
            
            logger.info(
                "Notification sent",
                extra={"delivery_id": delivery.id, "attempt": delivery.attempt_count + 1}
            )
        
        except Exception as e:
            # Gagal
            delivery.attempt_count += 1
            delivery.last_error = str(e)[:500]  # Truncate
            
            # Retry atau failed?
            if delivery.attempt_count < delivery.max_attempts:
                # Retry (FR-NT-004)
                backoff_seconds = NOTIFY_BACKOFF_SECONDS[delivery.attempt_count - 1]
                delivery.next_attempt_at = now + timedelta(seconds=backoff_seconds)
                delivery.status = NotificationDelivery.STATUS_PENDING
                
                logger.warning(
                    "Notification failed, will retry",
                    extra={
                        "delivery_id": delivery.id,
                        "attempt": delivery.attempt_count,
                        "next_at": delivery.next_attempt_at,
                        "error": str(e)[:100],
                    }
                )
            else:
                # Failed final (FR-NT-005)
                delivery.status = NotificationDelivery.STATUS_FAILED
                failed_count += 1
                
                logger.error(
                    "Notification failed permanently",
                    extra={
                        "delivery_id": delivery.id,
                        "attempts": delivery.attempt_count,
                        "error": str(e)[:100],
                    }
                )
            
            delivery.save(update_fields=[
                'attempt_count', 'last_error', 'next_attempt_at', 'status'
            ])
    
    # Count pending (tersisa)
    pending_count = NotificationDelivery.objects.filter(
        status=NotificationDelivery.STATUS_PENDING
    ).count()
    
    return {
        "sent": sent_count,
        "failed": failed_count,
        "pending": pending_count,
    }


def _send_notification(delivery: NotificationDelivery):
    """FR-NT-009: Kirim notifikasi lewat channel.
    
    Raises:
        Exception: Jika gagal kirim (akan di-catch untuk retry)
    """
    if delivery.channel == "email":
        # Email SMTP eksisting
        from django.core.mail import send_mail
        
        send_mail(
            subject=f"PANTAU Alert: {delivery.alert.title}",
            message=delivery.message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[delivery.recipient.email],
            fail_silently=False,  # Raise exception
        )
    
    elif delivery.channel == "in_app":
        # In-app banner (implementasi existing)
        from apps.core.notifications import create_in_app_notification
        create_in_app_notification(delivery.recipient, delivery.message)
    
    else:
        raise ValueError(f"Unknown channel: {delivery.channel}")
```

**Scheduler job:** `apps/governance/jobs.py`

```python
def job_process_notifications():
    """Scheduler job untuk notifikasi (FR-NT-003)."""
    from apps.analytics.services import process_pending_notifications
    
    result = process_pending_notifications()
    
    logger.info(
        "Notification batch processed",
        extra={
            "sent": result["sent"],
            "failed": result["failed"],
            "pending": result["pending"],
        }
    )
```

Tambah job type di `ScheduledJob.JOB_TYPES`:
```python
JOB_PROCESS_NOTIFICATIONS = "process_notifications"
```

---

### Hari 3-4: Test

**File:** `apps/analytics/tests/test_notification_outbox.py` (new)

```python
class NotificationOutboxTestCase(TestCase):
    """Test outbox pattern."""
    
    def test_FR_NT_001_disabled_no_outbox(self):
        """FR-NT-001: Notifikasi disabled → tidak ada outbox."""
        from apps.analytics.services import assign_alert
        from django.conf import settings
        
        # Disable
        with self.settings(TANGGAP_NOTIFICATIONS_ENABLED=False):
            alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
            assign_alert(alert.id, self.coordinator, self.analyst)
            
            # Tidak ada delivery
            self.assertEqual(NotificationDelivery.objects.count(), 0)
    
    def test_FR_NT_002_assign_creates_outbox(self):
        """FR-NT-002: Assign membuat outbox ALERT_ASSIGNED."""
        from apps.analytics.services import assign_alert
        
        with self.settings(TANGGAP_NOTIFICATIONS_ENABLED=True):
            alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
            assign_alert(alert.id, self.coordinator, self.analyst)
            
            # Outbox ada
            delivery = NotificationDelivery.objects.get(
                event_type="ALERT_ASSIGNED",
                alert=alert,
                recipient=self.analyst,
            )
            
            self.assertEqual(delivery.status, NotificationDelivery.STATUS_PENDING)
            self.assertEqual(delivery.attempt_count, 0)
    
    def test_FR_NT_002_outbox_in_same_transaction(self):
        """FR-NT-002: Outbox ditulis dalam transaksi assign."""
        from apps.analytics.services import assign_alert
        from unittest.mock import patch
        
        with self.settings(TANGGAP_NOTIFICATIONS_ENABLED=True):
            alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
            
            # Mock alert.save() gagal setelah outbox dibuat
            with patch.object(Alert, 'save') as mock_save:
                mock_save.side_effect = Exception("DB error")
                
                with self.assertRaises(Exception):
                    assign_alert(alert.id, self.coordinator, self.analyst)
            
            # Outbox rollback (tidak ada)
            self.assertEqual(NotificationDelivery.objects.count(), 0)
    
    def test_FR_NT_006_dedup_prevents_duplicate(self):
        """FR-NT-006: Dedup constraint mencegah notifikasi ganda."""
        from apps.analytics.services import _create_notification_outbox
        
        with self.settings(TANGGAP_NOTIFICATIONS_ENABLED=True):
            alert = self._create_alert()
            trans = AlertTransition.objects.create(
                alert=alert,
                action=AlertTransition.ACTION_ASSIGN,
                from_status=Alert.STATUS_ACKNOWLEDGED,
                to_status=Alert.STATUS_ASSIGNED,
            )
            
            # Pertama
            d1 = _create_notification_outbox("ALERT_ASSIGNED", alert, self.analyst, trans)
            self.assertIsNotNone(d1)
            
            # Kedua (duplikat)
            d2 = _create_notification_outbox("ALERT_ASSIGNED", alert, self.analyst, trans)
            
            # Return existing, bukan error
            self.assertEqual(d1.id, d2.id)
            self.assertEqual(NotificationDelivery.objects.count(), 1)


class NotificationProcessorTestCase(TestCase):
    """Test processor + retry."""
    
    def test_FR_NT_003_processor_sends_pending(self):
        """FR-NT-003: Processor kirim notifikasi pending."""
        from apps.analytics.services import process_pending_notifications
        from unittest.mock import patch
        
        # Buat outbox
        delivery = NotificationDelivery.objects.create(
            alert=self._create_alert(),
            recipient=self.analyst,
            channel="email",
            status=NotificationDelivery.STATUS_PENDING,
            message="Test",
            event_type="ALERT_ASSIGNED",
            next_attempt_at=timezone.now() - timedelta(minutes=1),  # Ready
        )
        
        # Mock send berhasil
        with patch('apps.analytics.services._send_notification'):
            result = process_pending_notifications()
        
        self.assertEqual(result["sent"], 1)
        
        # Status SENT
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, NotificationDelivery.STATUS_SENT)
        self.assertIsNotNone(delivery.sent_at)
    
    def test_FR_NT_004_retry_with_backoff(self):
        """FR-NT-004: Gagal → retry dengan backoff."""
        from apps.analytics.services import process_pending_notifications
        from unittest.mock import patch
        
        delivery = NotificationDelivery.objects.create(
            alert=self._create_alert(),
            recipient=self.analyst,
            channel="email",
            status=NotificationDelivery.STATUS_PENDING,
            message="Test",
            event_type="ALERT_ASSIGNED",
            next_attempt_at=timezone.now(),
            max_attempts=3,
        )
        
        # Mock send gagal
        now = timezone.now()
        with patch('apps.analytics.services._send_notification') as mock_send:
            mock_send.side_effect = Exception("SMTP error")
            
            # Percobaan 1
            with patch('apps.analytics.services.timezone.now', return_value=now):
                process_pending_notifications(now=now)
        
        delivery.refresh_from_db()
        self.assertEqual(delivery.attempt_count, 1)
        self.assertEqual(delivery.status, NotificationDelivery.STATUS_PENDING)
        
        # next_attempt_at = now + 60s
        expected_next = now + timedelta(seconds=60)
        self.assertAlmostEqual(
            delivery.next_attempt_at.timestamp(),
            expected_next.timestamp(),
            delta=1
        )
        self.assertIn("SMTP error", delivery.last_error)
    
    def test_FR_NT_005_max_retry_then_failed(self):
        """FR-NT-005: Retry habis → FAILED."""
        from apps.analytics.services import process_pending_notifications
        from unittest.mock import patch
        
        delivery = NotificationDelivery.objects.create(
            alert=self._create_alert(),
            recipient=self.analyst,
            channel="email",
            status=NotificationDelivery.STATUS_PENDING,
            message="Test",
            event_type="ALERT_ASSIGNED",
            next_attempt_at=timezone.now(),
            max_attempts=3,
            attempt_count=2,  # Sudah 2 kali gagal
        )
        
        # Gagal ketiga kali
        with patch('apps.analytics.services._send_notification') as mock_send:
            mock_send.side_effect = Exception("Still failing")
            
            result = process_pending_notifications()
        
        self.assertEqual(result["failed"], 1)
        
        # Status FAILED
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, NotificationDelivery.STATUS_FAILED)
        self.assertEqual(delivery.attempt_count, 3)
    
    def test_FR_NT_007_notification_failure_does_not_block_transition(self):
        """FR-NT-007: Gagal notifikasi tidak menggagalkan assign."""
        from apps.analytics.services import assign_alert
        from unittest.mock import patch
        
        with self.settings(TANGGAP_NOTIFICATIONS_ENABLED=True):
            alert = self._create_alert(status=Alert.STATUS_ACKNOWLEDGED)
            
            # Mock SMTP gagal (dipanggil di processor, bukan di assign)
            # Assign harus tetap sukses karena outbox hanya ditulis
            result = assign_alert(alert.id, self.coordinator, self.analyst)
            
            # Assign sukses
            self.assertEqual(result.status, Alert.STATUS_ASSIGNED)
            
            # Outbox pending (belum dikirim)
            delivery = NotificationDelivery.objects.get(alert=alert)
            self.assertEqual(delivery.status, NotificationDelivery.STATUS_PENDING)
    
    @skipUnless(connection.vendor == 'postgresql', "skip_locked needs PostgreSQL")
    def test_FR_NT_006_parallel_processor_no_duplicate_send(self):
        """FR-NT-006: Dua processor paralel tidak kirim ganda (skip_locked)."""
        from apps.analytics.services import process_pending_notifications
        from unittest.mock import patch
        import threading
        
        # Buat outbox
        NotificationDelivery.objects.create(
            alert=self._create_alert(),
            recipient=self.analyst,
            channel="email",
            status=NotificationDelivery.STATUS_PENDING,
            message="Test",
            event_type="ALERT_ASSIGNED",
            next_attempt_at=timezone.now(),
        )
        
        sent_count = []
        
        def run_processor():
            from django.db import connection
            connection.close()
            with patch('apps.analytics.services._send_notification'):
                result = process_pending_notifications()
                sent_count.append(result["sent"])
        
        # Jalankan dua processor bersamaan
        t1 = threading.Thread(target=run_processor)
        t2 = threading.Thread(target=run_processor)
        
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        
        # Total sent = 1 (hanya satu processor yang dapat lock)
        self.assertEqual(sum(sent_count), 1)


class NotificationContentTestCase(TestCase):
    """Test isi notifikasi."""
    
    def test_FR_NT_009_content_includes_alert_info(self):
        """FR-NT-009: Notifikasi membawa ID/ringkasan/severity/link."""
        from apps.analytics.services import _create_notification_outbox
        
        with self.settings(TANGGAP_NOTIFICATIONS_ENABLED=True):
            alert = self._create_alert(
                title="Banjir Kulon Progo",
                severity=Alert.SEVERITY_HIGH,
            )
            
            delivery = _create_notification_outbox("ALERT_ASSIGNED", alert, self.analyst)
            
            # Konten
            self.assertIn("Banjir Kulon Progo", delivery.message)
            self.assertIn("High", delivery.message)  # Severity display
            self.assertIn(f"/analytics/alerts/{alert.id}/", delivery.message)  # Link
```

**Test count:** +18 tes

---

## Mutation Check

| Mutasi | Test yang harus gagal |
|---|---|
| Outbox tidak ditulis di assign | `test_assign_creates_outbox` |
| `transaction.atomic` dihapus | `test_outbox_in_same_transaction` |
| Dedup constraint dihapus | `test_dedup_prevents_duplicate` (IntegrityError) |
| Retry backoff tidak diset | `test_retry_with_backoff` |
| Max retry tidak dicek | `test_max_retry_then_failed` (loop forever) |
| `skip_locked` dihapus | `test_parallel_processor_no_duplicate_send` |
| Notifikasi dikirim sinkron | `test_notification_failure_does_not_block_transition` (gagal) |

---

## Jebakan

**Outbox dikirim dari view.** JANGAN. Outbox hanya ditulis, pengiriman terpisah (scheduler).

**SMTP blocking di processor.** Timeout perlu diset. Kalau SMTP hang, scheduler stuck.

**skip_locked di SQLite.** Diabaikan (no-op). Test paralel MUST PostgreSQL.

**Last_error mengandung kredensial.** Sanitize error message, jangan simpan password/token.

**Backoff array out of bound.** `NOTIFY_BACKOFF_SECONDS[attempt - 1]` perlu guard bila attempt > len.

---

## Kriteria Selesai

1. Test suite hijau: 961 + 18 = 979 tes
2. Baseline tetap hijau
3. Mutation check: 7 mutasi tertangkap
4. Scheduler job `JOB_PROCESS_NOTIFICATIONS` terdaftar
5. Manual test: assign → outbox dibuat → processor kirim (atau FAILED setelah retry)
6. Notifikasi disabled default (`TANGGAP_NOTIFICATIONS_ENABLED=False`)
7. Code review: Arnold + Ajie approve

---

## Perkiraan

**4 hari:**
- Hari 1: Migrasi model (extend NotificationDelivery)
- Hari 2: Outbox writer + hook ke assign/reassign
- Hari 3: Processor + retry logic
- Hari 4: Test (18 tes) + scheduler job + review

---

## Next Step

**L7 bisa mulai** setelah L1-L5 merged. Matthew lanjut security test.
