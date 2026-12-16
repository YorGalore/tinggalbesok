"""Persistent lifecycle notification outbox and retry engine."""

from django.conf import settings
from django.db import models, transaction
from django.utils import timezone

from apps.core.models import AnalystProfile

from .models import AlertNotification


def notifications_enabled():
    return getattr(settings, "PANTAU_NOTIFICATIONS_ENABLED", True)


def queue_alert_notification(alert, trigger_event, recipient=None):
    """Persist a lifecycle notification within its caller's transaction."""
    if not notifications_enabled():
        return None

    return AlertNotification.objects.create(
        alert=alert,
        recipient=recipient,
        trigger_event=trigger_event,
        channel=alert.rule.channel,
    )


def deliver_notification(notification):
    """Deliver one lifecycle notification over its configured channel."""
    from . import notifications

    alert = notification.alert
    project = alert.project
    subject = f"[PANTAU] {alert.get_severity_display()}: {alert.title}"
    body = (
        f"{alert.detail}\n\n"
        f"Proyek: {project.name}\n"
        f"Terpicu: {alert.triggered_at:%d %b %Y %H:%M %Z}\n"
        f"Peristiwa: {notification.get_trigger_event_display()}"
    )

    if notification.channel == "email":
        if notification.recipient_id:
            email = notification.recipient.email
            recipients = [email] if email else []
        else:
            recipients = list(
                AnalystProfile.objects.filter(tenant=project.tenant)
                .exclude(user__email="")
                .values_list("user__email", flat=True)
                .distinct()
            )
        status, detail = notifications._send_email(subject, body, sorted(recipients))
        if status != "sent":
            raise RuntimeError(detail)
        return

    if notification.channel == "webhook":
        status, detail, _url = notifications._send_webhook({
            "kind": notification.trigger_event,
            "alert_id": alert.id,
            "severity": alert.severity,
            "title": alert.title,
            "detail": alert.detail,
            "project": project.name,
        })
        if status != "sent":
            raise RuntimeError(detail)
        return

    if notification.channel == "push":
        status, detail, _recipients = notifications._send_push(project, {
            "kind": notification.trigger_event,
            "title": subject,
            "body": alert.detail,
            "severity": alert.severity,
            "url": "/insiden/",
        })
        if status != "sent":
            raise RuntimeError(detail)
        return

    raise RuntimeError(f"Kanal notifikasi tidak dikenal: {notification.channel}")


def dispatch_notification(notification):
    """Attempt one notification and persist its result or retry schedule."""
    now = timezone.now()
    with transaction.atomic():
        item = (
            AlertNotification.objects.select_for_update(of=("self",))
            .select_related("alert", "recipient", "alert__rule", "alert__project")
            .get(pk=notification.pk)
        )
        if item.status in (AlertNotification.STATUS_SENT, AlertNotification.STATUS_FAILED):
            return item
        if item.status == AlertNotification.STATUS_RETRYING and item.next_retry_at:
            if item.next_retry_at > now:
                return item

        item.attempt_count += 1
        try:
            deliver_notification(item)
        except Exception as exc:
            item.last_error = str(exc)[:500]
            if item.attempt_count >= item.max_retries:
                item.status = AlertNotification.STATUS_FAILED
                item.next_retry_at = None
            else:
                item.status = AlertNotification.STATUS_RETRYING
                item.next_retry_at = now + timezone.timedelta(
                    minutes=min(60, 5 * (2 ** (item.attempt_count - 1)))
                )
            item.save(update_fields=[
                "attempt_count",
                "status",
                "next_retry_at",
                "last_error",
                "updated_at",
            ])
            return item

        item.status = AlertNotification.STATUS_SENT
        item.sent_at = now
        item.next_retry_at = None
        item.last_error = ""
        item.save(update_fields=[
            "attempt_count",
            "status",
            "sent_at",
            "next_retry_at",
            "last_error",
            "updated_at",
        ])
        return item


def dispatch_due_notifications(now=None):
    """Dispatch pending and retrying outbox rows whose due time has arrived."""
    now = now or timezone.now()
    due_ids = AlertNotification.objects.filter(
        status__in=[AlertNotification.STATUS_PENDING, AlertNotification.STATUS_RETRYING],
    ).filter(
        models.Q(next_retry_at__isnull=True) | models.Q(next_retry_at__lte=now)
    ).values_list("pk", flat=True)

    return [
        dispatch_notification(item)
        for item in AlertNotification.objects.filter(pk__in=list(due_ids))
        .select_related("alert", "recipient", "alert__rule", "alert__project")
        .order_by("created_at", "id")
    ]
