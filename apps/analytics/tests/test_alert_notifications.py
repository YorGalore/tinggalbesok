from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.analytics import alerting
from apps.analytics.models import Alert, AlertNotification, AlertRule, Mention
from apps.analytics.notification_outbox import dispatch_due_notifications, dispatch_notification
from apps.analytics.services import assign_alert
from apps.core.models import AnalystProfile, Platform, Project, Tenant


class AlertNotificationTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name="Notif Tenant")
        self.project = Project.objects.create(tenant=self.tenant, name="Notif Project")
        self.rule = AlertRule.objects.create(
            project=self.project,
            name="Notif Rule",
            condition_summary="x",
            channel=AlertRule.CHANNEL_EMAIL,
            condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
            threshold=1,
            window_minutes=60,
        )
        self.actor = User.objects.create_user("notif-coordinator")
        self.analyst = User.objects.create_user("notif-analyst", email="analyst@example.test")
        AnalystProfile.objects.update_or_create(
            user=self.actor,
            defaults={
                "tenant": self.tenant,
                "project": self.project,
                "role": AnalystProfile.ROLE_TENANT_ADMIN,
            },
        )
        AnalystProfile.objects.update_or_create(
            user=self.analyst,
            defaults={
                "tenant": self.tenant,
                "project": self.project,
                "role": AnalystProfile.ROLE_ANALYST,
            },
        )
        self.actor.refresh_from_db()
        self.analyst.refresh_from_db()
        self.alert = Alert.objects.create(
            project=self.project,
            rule=self.rule,
            status=Alert.STATUS_ACKNOWLEDGED,
            severity=Alert.SEVERITY_INFO,
            title="Notif Alert",
            detail="Test notification",
            triggered_at=timezone.now(),
        )

    def test_assignment_creates_persistent_outbox_record(self):
        assign_alert(self.alert.id, self.actor, self.analyst)

        notification = AlertNotification.objects.get(alert=self.alert)
        self.assertEqual(notification.trigger_event, AlertNotification.EVENT_ALERT_ASSIGNED)
        self.assertEqual(notification.recipient, self.analyst)
        self.assertEqual(notification.channel, AlertRule.CHANNEL_EMAIL)
        self.assertEqual(notification.status, AlertNotification.STATUS_PENDING)

    def test_alert_creation_records_notification(self):
        platform = Platform.objects.create(slug="notif-test", display_name="Notif Test")
        AlertRule.objects.create(
            project=self.project,
            name="Creation Rule",
            condition_summary="x",
            channel=AlertRule.CHANNEL_EMAIL,
            condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
            threshold=1,
            window_minutes=60,
        )
        Mention.objects.create(
            project=self.project,
            platform=platform,
            author_handle="warga",
            content_snippet="uji",
            sentiment=Mention.SENTIMENT_NEGATIVE,
            emotion=Mention.EMOTION_ANGER,
            posted_at=timezone.now(),
            reach_estimate=100,
            engagement_count=10,
        )

        [created_alert] = alerting.evaluate_rules(self.project)

        notification = AlertNotification.objects.get(alert=created_alert)
        self.assertEqual(created_alert.status, Alert.STATUS_NEW)
        self.assertEqual(notification.trigger_event, AlertNotification.EVENT_ALERT_CREATED)
        self.assertEqual(notification.attempt_count, 1)

    @override_settings(PANTAU_NOTIFICATIONS_ENABLED=False)
    @mock.patch("apps.analytics.notifications.deliver_alert")
    def test_disabled_notifications_skip_alert_delivery(self, deliver_alert):
        platform = Platform.objects.create(slug="notif-disabled", display_name="Notif Disabled")
        AlertRule.objects.create(
            project=self.project,
            name="Disabled Rule",
            condition_summary="x",
            channel=AlertRule.CHANNEL_EMAIL,
            condition_type=AlertRule.CONDITION_VOLUME_SPIKE,
            threshold=1,
            window_minutes=60,
        )
        Mention.objects.create(
            project=self.project,
            platform=platform,
            author_handle="warga",
            content_snippet="uji",
            sentiment=Mention.SENTIMENT_NEGATIVE,
            emotion=Mention.EMOTION_ANGER,
            posted_at=timezone.now(),
            reach_estimate=100,
            engagement_count=10,
        )

        [created_alert] = alerting.evaluate_rules(self.project)

        self.assertEqual(created_alert.status, Alert.STATUS_NEW)
        self.assertFalse(AlertNotification.objects.filter(alert=created_alert).exists())
        deliver_alert.assert_not_called()

    @override_settings(PANTAU_NOTIFICATIONS_ENABLED=True)
    @mock.patch("apps.analytics.notification_outbox.deliver_notification")
    def test_successful_delivery_marks_sent(self, deliver):
        notification = AlertNotification.objects.create(
            alert=self.alert,
            recipient=self.analyst,
            trigger_event=AlertNotification.EVENT_ALERT_ASSIGNED,
            channel=AlertRule.CHANNEL_EMAIL,
        )

        dispatch_notification(notification)

        notification.refresh_from_db()
        self.assertEqual(notification.status, AlertNotification.STATUS_SENT)
        self.assertEqual(notification.attempt_count, 1)
        self.assertIsNotNone(notification.sent_at)

    @override_settings(PANTAU_NOTIFICATIONS_ENABLED=True)
    @mock.patch("apps.analytics.notification_outbox.deliver_notification")
    def test_failure_then_retry_sends(self, deliver):
        deliver.side_effect = [RuntimeError("relay unavailable"), None]
        notification = AlertNotification.objects.create(
            alert=self.alert,
            recipient=self.analyst,
            trigger_event=AlertNotification.EVENT_ALERT_ASSIGNED,
            channel=AlertRule.CHANNEL_EMAIL,
        )

        dispatch_notification(notification)
        notification.refresh_from_db()
        self.assertEqual(notification.status, AlertNotification.STATUS_RETRYING)
        self.assertEqual(notification.attempt_count, 1)
        self.assertIn("relay unavailable", notification.last_error)

        notification.next_retry_at = timezone.now()
        notification.save(update_fields=["next_retry_at"])
        dispatch_due_notifications()

        notification.refresh_from_db()
        self.assertEqual(notification.status, AlertNotification.STATUS_SENT)
        self.assertEqual(notification.attempt_count, 2)

    @override_settings(PANTAU_NOTIFICATIONS_ENABLED=True)
    @mock.patch("apps.analytics.notification_outbox.deliver_notification")
    def test_retry_not_due_is_not_dispatched(self, deliver):
        notification = AlertNotification.objects.create(
            alert=self.alert,
            recipient=self.analyst,
            trigger_event=AlertNotification.EVENT_ALERT_ASSIGNED,
            channel=AlertRule.CHANNEL_EMAIL,
            status=AlertNotification.STATUS_RETRYING,
            attempt_count=1,
            next_retry_at=timezone.now() + timezone.timedelta(minutes=5),
        )

        dispatch_due_notifications()

        notification.refresh_from_db()
        self.assertEqual(notification.status, AlertNotification.STATUS_RETRYING)
        self.assertEqual(notification.attempt_count, 1)
        deliver.assert_not_called()

    @override_settings(PANTAU_NOTIFICATIONS_ENABLED=True)
    @mock.patch("apps.analytics.notification_outbox.deliver_notification")
    def test_persistent_failure_exhausts_retries(self, deliver):
        deliver.side_effect = RuntimeError("persistent outage")
        notification = AlertNotification.objects.create(
            alert=self.alert,
            recipient=self.analyst,
            trigger_event=AlertNotification.EVENT_ALERT_ASSIGNED,
            channel=AlertRule.CHANNEL_EMAIL,
            max_retries=2,
        )

        dispatch_notification(notification)
        notification.refresh_from_db()
        notification.next_retry_at = timezone.now()
        notification.save(update_fields=["next_retry_at"])
        dispatch_due_notifications()

        notification.refresh_from_db()
        self.assertEqual(notification.status, AlertNotification.STATUS_FAILED)
        self.assertEqual(notification.attempt_count, 2)
        self.assertIn("persistent outage", notification.last_error)

    @override_settings(PANTAU_NOTIFICATIONS_ENABLED=False)
    def test_disabled_notifications_do_not_create_outbox_record(self):
        assign_alert(self.alert.id, self.actor, self.analyst)
        self.assertFalse(AlertNotification.objects.filter(alert=self.alert).exists())
