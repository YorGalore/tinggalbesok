"""Service layer untuk transisi alert (Plan 01-04).

Semua perubahan status alert MUST lewat service ini (FR-LC-002).
View, admin action, signal MUST NOT menulis alert.status langsung.

Matriks transisi dari SRS §5.2 dan 00-discovery.md.
"""

import logging

from django.db import transaction
from django.contrib.auth.models import User
from django.utils import timezone

from apps.core.models import AnalystProfile
from .models import Alert, AlertNotification, AlertTransition, Incident, IncidentEvent
from .notification_outbox import queue_alert_notification
from .exceptions import (
    InvalidTransitionError,
    InvalidAssigneeError,
    NoteRequiredError,
    PermissionDeniedError,
    AlreadyConvertedError,
)

logger = logging.getLogger(__name__)


# Matriks transisi dari SRS §5.2
ALLOWED_TRANSITIONS = {
    (Alert.STATUS_NEW, "acknowledge"): Alert.STATUS_ACKNOWLEDGED,
    (Alert.STATUS_ACKNOWLEDGED, "assign"): Alert.STATUS_ASSIGNED,
    (Alert.STATUS_REOPENED, "assign"): Alert.STATUS_ASSIGNED,
    (Alert.STATUS_ASSIGNED, "reassign"): Alert.STATUS_ASSIGNED,
    (Alert.STATUS_ASSIGNED, "resolve"): Alert.STATUS_RESOLVED,
    (Alert.STATUS_RESOLVED, "reopen"): Alert.STATUS_REOPENED,
}


def _get_active_project_for_user(user):
    """FR-SEC-001: Project isolation helper.
    
    Returns user's assigned project. If user has no project, returns None
    and service calls will raise Alert.DoesNotExist.
    """
    profile = AnalystProfile.objects.select_related("project").filter(user=user).first()
    return profile.project if profile is not None else None


def _has_role(user, roles):
    """FR-SEC-002: RBAC helper.
    
    Args:
        user: User to check
        roles: List of role strings to match against
    
    Returns:
        True if user has one of the roles
    """
    try:
        return user.analyst_profile.role in roles
    except AttributeError:
        return False


@transaction.atomic
def acknowledge_alert(alert_id: int, actor: User, note: str = "") -> Alert:
    """FR-LC-004: NEW → ACKNOWLEDGED.
    
    Guard:
    - Status MUST = NEW
    - Actor MUST punya hak (ANALYST atau COORDINATOR)
    - Tenant MUST sama
    
    Args:
        alert_id: ID alert yang akan diakui
        actor: User yang mengakui (harus ANALYST/COORDINATOR)
        note: Catatan opsional
    
    Returns:
        Alert yang sudah diupdate
    
    Raises:
        Alert.DoesNotExist: Alert tidak ditemukan atau beda tenant
        InvalidTransitionError: Status bukan NEW
        PermissionDeniedError: Actor tidak punya hak
    """
    # 1. Lock + filter tenant (FR-SEC-001, FR-AS-005)
    project = _get_active_project_for_user(actor)
    
    # Refetch actor to avoid stale cached profile
    actor = User.objects.select_related('analyst_profile__project').get(pk=actor.pk)
    
    alert = (
        Alert.objects
        .select_for_update()
        .select_related('project')
        .get(pk=alert_id, project=project)
    )
    
    # 2. RBAC check (FR-SEC-002)
    if not _has_role(actor, [AnalystProfile.ROLE_ANALYST, AnalystProfile.ROLE_TENANT_ADMIN]):
        raise PermissionDeniedError("Hanya analis atau koordinator yang bisa acknowledge")
    
    # 3. Guard state (FR-LC-003)
    if alert.status != Alert.STATUS_NEW:
        raise InvalidTransitionError(alert.status, "acknowledge")
    
    # 4. Transisi
    from_status = alert.status
    alert.status = Alert.STATUS_ACKNOWLEDGED
    alert.status_changed_at = timezone.now()
    alert.save(update_fields=['status', 'status_changed_at'])
    
    # 5. Audit log (FR-AU-001, FR-AU-002: atomik)
    AlertTransition.objects.create(
        alert=alert,
        action=AlertTransition.ACTION_ACKNOWLEDGE,
        from_status=from_status,
        to_status=alert.status,
        actor=actor,
        note=note,
    )
    
    # 6. Log structured
    logger.info(
        "Alert acknowledged",
        extra={
            "alert_id": alert.id,
            "from_status": from_status,
            "to_status": alert.status,
            "actor": actor.username,
        }
    )
    
    return alert


@transaction.atomic
def assign_alert(alert_id: int, actor: User, assignee: User, note: str = "") -> Alert:
    """FR-AS-001: ACKNOWLEDGED/REOPENED → ASSIGNED.
    
    Guard:
    - Status MUST = ACKNOWLEDGED atau REOPENED
    - Assignee MUST aktif, role ANALYST, project sama
    - Analis hanya bisa assign ke diri sendiri (FR-AS-002)
    - Coordinator bisa assign ke analis mana pun
    
    Args:
        alert_id: ID alert yang akan ditugaskan
        actor: User yang melakukan assign
        assignee: User yang menerima tugas
        note: Catatan opsional
    
    Returns:
        Alert yang sudah diupdate
    
    Raises:
        InvalidTransitionError: Status bukan ACK/REOPENED
        InvalidAssigneeError: Assignee tidak valid
        PermissionDeniedError: Analis assign ke orang lain
    """
    # 1. Lock + filter tenant
    project = _get_active_project_for_user(actor)
    
    # Refetch actor to avoid stale cached profile
    actor = User.objects.select_related('analyst_profile__project').get(pk=actor.pk)
    
    alert = (
        Alert.objects
        .select_for_update()
        .select_related('project')
        .get(pk=alert_id, project=project)
    )
    
    # 2. RBAC check
    if not _has_role(actor, [AnalystProfile.ROLE_ANALYST, AnalystProfile.ROLE_TENANT_ADMIN]):
        raise PermissionDeniedError("Hanya analis atau koordinator")
    
    # 3. Guard state
    if alert.status not in [Alert.STATUS_ACKNOWLEDGED, Alert.STATUS_REOPENED]:
        raise InvalidTransitionError(alert.status, "assign")
    
    # 4. Validate assignee (FR-AS-003)
    # Refetch assignee to avoid stale profile
    try:
        assignee = User.objects.select_related('analyst_profile__project').get(pk=assignee.pk)
    except User.DoesNotExist:
        raise InvalidAssigneeError("User tidak ditemukan")
    
    if not assignee.is_active:
        raise InvalidAssigneeError("Pengguna tidak aktif")
    
    try:
        assignee_profile = assignee.analyst_profile
    except (AttributeError, AnalystProfile.DoesNotExist):
        raise InvalidAssigneeError("Bukan analis")
    
    if assignee_profile.role not in [AnalystProfile.ROLE_ANALYST, AnalystProfile.ROLE_TENANT_ADMIN]:
        raise InvalidAssigneeError("Harus berperan analis")
    
    if assignee_profile.tenant != alert.project.tenant:
        raise InvalidAssigneeError("Beda project")
    
    # 5. Guard self-assign (FR-AS-002)
    # Analyst hanya bisa assign ke diri sendiri, coordinator bisa assign ke siapa pun
    is_coordinator = _has_role(actor, [AnalystProfile.ROLE_TENANT_ADMIN])
    if not is_coordinator and assignee != actor:
        raise PermissionDeniedError("Analis hanya bisa menugaskan ke diri sendiri")
    
    # 6. Transisi
    from_status = alert.status
    assignee_from = alert.assignee
    
    alert.status = Alert.STATUS_ASSIGNED
    alert.assignee = assignee
    alert.status_changed_at = timezone.now()
    alert.save(update_fields=['status', 'assignee', 'status_changed_at'])
    
    # 7. Audit log
    AlertTransition.objects.create(
        alert=alert,
        action=AlertTransition.ACTION_ASSIGN,
        from_status=from_status,
        to_status=alert.status,
        actor=actor,
        assignee_from=assignee_from,
        assignee_to=assignee,
        note=note,
    )
    
    queue_alert_notification(
        alert,
        AlertNotification.EVENT_ALERT_ASSIGNED,
        recipient=assignee,
    )
    
    logger.info(
        "Alert assigned",
        extra={
            "alert_id": alert.id,
            "assignee": assignee.username,
            "actor": actor.username,
        }
    )
    
    return alert


@transaction.atomic
def reassign_alert(alert_id: int, actor: User, new_assignee: User, note: str = "") -> Alert:
    """FR-AS-006: ASSIGNED → ASSIGNED (ganti pemilik).
    
    Hanya COORDINATOR yang bisa reassign.
    
    Args:
        alert_id: ID alert yang akan ditugaskan ulang
        actor: User yang melakukan reassign (harus COORDINATOR)
        new_assignee: User penerima baru
        note: Catatan opsional
    
    Returns:
        Alert yang sudah diupdate
    
    Raises:
        InvalidTransitionError: Status bukan ASSIGNED
        InvalidAssigneeError: Assignee tidak valid
        PermissionDeniedError: Actor bukan koordinator
    """
    # Lock + tenant
    project = _get_active_project_for_user(actor)
    
    # Refetch actor to avoid stale cached profile
    actor = User.objects.select_related('analyst_profile__project').get(pk=actor.pk)
    
    alert = (
        Alert.objects
        .select_for_update()
        .select_related('project')
        .get(pk=alert_id, project=project)
    )
    
    # RBAC: hanya coordinator
    if not _has_role(actor, [AnalystProfile.ROLE_TENANT_ADMIN]):
        raise PermissionDeniedError("Hanya koordinator yang bisa reassign")
    
    # Guard state
    if alert.status != Alert.STATUS_ASSIGNED:
        raise InvalidTransitionError(alert.status, "reassign")
    
    # Guard: assignee baru ≠ lama
    if new_assignee == alert.assignee:
        raise InvalidAssigneeError("Assignee baru sama dengan yang lama")
    
    # Validate assignee (sama dengan assign)
    # Refetch to avoid stale profile
    new_assignee = User.objects.select_related('analyst_profile__project').get(pk=new_assignee.pk)
    
    if not new_assignee.is_active:
        raise InvalidAssigneeError("Pengguna tidak aktif")
    if not _has_role(new_assignee, [AnalystProfile.ROLE_ANALYST, AnalystProfile.ROLE_TENANT_ADMIN]):
        raise InvalidAssigneeError("Harus berperan analis")
    if new_assignee.analyst_profile.tenant != alert.project.tenant:
        raise InvalidAssigneeError("Beda project")
    
    # Transisi
    old_assignee = alert.assignee
    alert.assignee = new_assignee
    alert.status_changed_at = timezone.now()
    alert.save(update_fields=['assignee', 'status_changed_at'])
    
    # Audit
    AlertTransition.objects.create(
        alert=alert,
        action=AlertTransition.ACTION_REASSIGN,
        from_status=alert.status,
        to_status=alert.status,  # Status tidak berubah
        actor=actor,
        assignee_from=old_assignee,
        assignee_to=new_assignee,
        note=note,
    )
    
    queue_alert_notification(
        alert,
        AlertNotification.EVENT_ALERT_ASSIGNED,
        recipient=new_assignee,
    )
    
    logger.info(
        "Alert reassigned",
        extra={
            "alert_id": alert.id,
            "from_assignee": old_assignee.username if old_assignee else None,
            "to_assignee": new_assignee.username,
            "actor": actor.username,
        }
    )
    
    return alert


@transaction.atomic
def resolve_alert(alert_id: int, actor: User, note: str) -> Alert:
    """FR-LC-005: ASSIGNED → RESOLVED.
    
    Guard:
    - Status MUST = ASSIGNED
    - Note MUST tidak kosong (OQ-08)
    - Actor MUST = pemilik atau COORDINATOR
    - Assignee dipertahankan (sebagai catatan pemilik terakhir)
    
    Args:
        alert_id: ID alert yang akan diselesaikan
        actor: User yang menyelesaikan (harus pemilik atau koordinator)
        note: Catatan wajib (alasan resolusi)
    
    Returns:
        Alert yang sudah diupdate
    
    Raises:
        InvalidTransitionError: Status bukan ASSIGNED
        NoteRequiredError: Note kosong
        PermissionDeniedError: Actor bukan pemilik/koordinator
    """
    # 1. Validate note dulu (cepat)
    if not note or not note.strip():
        raise NoteRequiredError("Catatan wajib diisi saat resolve")
    
    # 2. Lock + tenant
    project = _get_active_project_for_user(actor)
    
    # Refetch actor to avoid stale cached profile
    actor = User.objects.select_related('analyst_profile__project').get(pk=actor.pk)
    
    alert = (
        Alert.objects
        .select_for_update()
        .select_related('project')
        .get(pk=alert_id, project=project)
    )
    
    # 3. Guard state (cek dulu sebelum RBAC untuk error message yang tepat)
    if alert.status != Alert.STATUS_ASSIGNED:
        raise InvalidTransitionError(alert.status, "resolve")
    
    # 4. RBAC: pemilik atau coordinator
    is_owner = alert.assignee == actor
    is_coordinator = _has_role(actor, [AnalystProfile.ROLE_TENANT_ADMIN])
    
    if not (is_owner or is_coordinator):
        raise PermissionDeniedError(
            "Hanya pemilik alert atau koordinator yang bisa resolve"
        )
    
    # 5. Transisi (assignee TIDAK dikosongkan)
    from_status = alert.status
    alert.status = Alert.STATUS_RESOLVED
    alert.status_changed_at = timezone.now()
    alert.resolved_at = timezone.now()
    alert.save(update_fields=['status', 'status_changed_at', 'resolved_at'])
    
    # 6. Audit
    AlertTransition.objects.create(
        alert=alert,
        action=AlertTransition.ACTION_RESOLVE,
        from_status=from_status,
        to_status=alert.status,
        actor=actor,
        assignee_from=alert.assignee,
        assignee_to=alert.assignee,  # Tetap sama
        note=note,
    )
    
    # 7. Log structured
    logger.info(
        "Alert resolved",
        extra={
            "alert_id": alert.id,
            "actor": actor.username,
            "assignee": alert.assignee.username if alert.assignee else None,
        }
    )
    
    return alert


@transaction.atomic
def reopen_alert(alert_id: int, actor: User, note: str) -> Alert:
    """FR-LC-006: RESOLVED → REOPENED.
    
    Guard:
    - Status MUST = RESOLVED
    - Note MUST tidak kosong (OQ-08)
    - Actor MUST = ANALYST atau COORDINATOR (OQ-02)
    - Assignee DIKOSONGKAN (OQ-03), pemilik lama tercatat di audit
    
    Args:
        alert_id: ID alert yang akan dibuka kembali
        actor: User yang membuka kembali (ANALYST/COORDINATOR)
        note: Catatan wajib (alasan reopen)
    
    Returns:
        Alert yang sudah diupdate (assignee dikosongkan)
    
    Raises:
        InvalidTransitionError: Status bukan RESOLVED
        NoteRequiredError: Note kosong
        PermissionDeniedError: Actor tidak punya hak
    """
    # 1. Validate note
    if not note or not note.strip():
        raise NoteRequiredError("Catatan wajib diisi saat reopen")
    
    # 2. Lock + tenant
    project = _get_active_project_for_user(actor)
    
    # Refetch actor to avoid stale cached profile
    actor = User.objects.select_related('analyst_profile__project').get(pk=actor.pk)
    
    alert = (
        Alert.objects
        .select_for_update()
        .select_related('project')
        .get(pk=alert_id, project=project)
    )
    
    # 3. RBAC
    if not _has_role(actor, [AnalystProfile.ROLE_ANALYST, AnalystProfile.ROLE_TENANT_ADMIN]):
        raise PermissionDeniedError("Hanya analis atau koordinator yang bisa reopen")
    
    # 4. Guard state
    if alert.status != Alert.STATUS_RESOLVED:
        raise InvalidTransitionError(alert.status, "reopen")
    
    # 5. Transisi (KOSONGKAN assignee per OQ-03)
    from_status = alert.status
    old_assignee = alert.assignee
    
    alert.status = Alert.STATUS_REOPENED
    alert.assignee = None  # Dikosongkan, harus assign ulang
    alert.status_changed_at = timezone.now()
    alert.resolved_at = None  # Clear resolved timestamp
    alert.save(update_fields=['status', 'assignee', 'status_changed_at', 'resolved_at'])
    
    # 6. Audit (pemilik lama tersimpan)
    AlertTransition.objects.create(
        alert=alert,
        action=AlertTransition.ACTION_REOPEN,
        from_status=from_status,
        to_status=alert.status,
        actor=actor,
        assignee_from=old_assignee,
        assignee_to=None,
        note=note,
    )
    
    # 7. Log structured
    logger.info(
        "Alert reopened",
        extra={
            "alert_id": alert.id,
            "actor": actor.username,
            "previous_assignee": old_assignee.username if old_assignee else None,
        }
    )
    
    return alert


_CONVERTIBLE_STATUSES = (
    Alert.STATUS_ACKNOWLEDGED,
    Alert.STATUS_ASSIGNED,
    Alert.STATUS_REOPENED,
)

# Severity alert -> severity Incident (skala keduanya berbeda).
_ALERT_TO_INCIDENT_SEVERITY = {
    Alert.SEVERITY_INFO: Incident.SEVERITY_LOW,
    Alert.SEVERITY_WARNING: Incident.SEVERITY_MEDIUM,
    Alert.SEVERITY_CRITICAL: Incident.SEVERITY_CRITICAL,
}


def _resolve_war_room_project(actor):
    """Resolve active project for War Room services (BUG-02 + legacy demo compat).

    Uses direct AnalystProfile.project FK when set (enforcing cross-project
    isolation within a tenant), with fallback to the tenant's first project
    only when legacy profiles (e.g. demo super_admin) have project=None.
    """
    project = _get_active_project_for_user(actor)
    if project is not None:
        return project
    profile = getattr(actor, "analyst_profile", None)
    if profile is not None and profile.tenant_id:
        return profile.tenant.projects.first()
    return None


@transaction.atomic
def convert_alert_to_incident(alert_id: int, actor: User, title: str = None, note: str = "") -> Incident:
    """FR-IN-001: Konversi alert menjadi Incident (1:1, DR-020).

    Guard:
    - Actor MUST = ANALYST atau COORDINATOR
    - Status alert MUST = ACKNOWLEDGED, ASSIGNED, atau REOPENED
    - Alert belum punya Incident

    Status alert TIDAK berubah (DD-06). Audit ditulis di kedua sisi dalam satu
    transaksi: AlertTransition(convert) dan IncidentEvent(converted) (FR-IN-003).

    Raises:
        Alert.DoesNotExist: Alert tidak ditemukan atau beda tenant
        PermissionDeniedError: Actor tidak punya hak
        InvalidTransitionError: Status alert tidak boleh dikonversi
        AlreadyConvertedError: Alert sudah punya Incident
    """
    actor = User.objects.select_related('analyst_profile__project', 'analyst_profile__tenant').get(pk=actor.pk)
    project = _resolve_war_room_project(actor)

    alert = (
        Alert.objects
        .select_for_update()
        .select_related('project')
        .get(pk=alert_id, project=project)
    )

    if not _has_role(
        actor,
        [
            AnalystProfile.ROLE_ANALYST,
            AnalystProfile.ROLE_TENANT_ADMIN,
            AnalystProfile.ROLE_SUPER_ADMIN,
        ],
    ):
        raise PermissionDeniedError("Hanya analis atau koordinator yang bisa mengonversi alert")

    if Incident.objects.filter(alert=alert).exists():
        raise AlreadyConvertedError(f"Alert #{alert.id} sudah dikonversi menjadi Incident")

    if alert.status not in _CONVERTIBLE_STATUSES:
        raise InvalidTransitionError(alert.status, "convert")

    incident = Incident.objects.create(
        project=alert.project,
        alert=alert,
        title=(title or alert.title)[:250],
        severity=_ALERT_TO_INCIDENT_SEVERITY.get(alert.severity, Incident.SEVERITY_LOW),
        status=Incident.STATUS_OPEN,
        first_seen_at=alert.triggered_at,
    )

    AlertTransition.objects.create(
        alert=alert,
        action=AlertTransition.ACTION_CONVERT,
        from_status=alert.status,
        to_status=alert.status,  # Tidak berubah (DD-06)
        actor=actor,
        assignee_from=alert.assignee,
        assignee_to=alert.assignee,
        note=note or f"Dikonversi menjadi Incident #{incident.id}",
    )

    IncidentEvent.objects.create(
        incident=incident,
        kind=IncidentEvent.KIND_CONVERTED,
        description=f"Dibuat dari Alert #{alert.id}: {alert.title}"[:500],
        logged_by=actor.username,
    )

    logger.info(
        "Alert converted to incident",
        extra={"alert_id": alert.id, "incident_id": incident.id, "actor": actor.username},
    )
    return incident


@transaction.atomic
def add_incident_note(incident_id: int, actor: User, body: str) -> IncidentEvent:
    """FR-IN-005: Tambah catatan manual ke War Room.

    Raises:
        ValueError: Catatan kosong atau lebih dari 500 karakter
        Incident.DoesNotExist: Incident tidak ditemukan atau beda tenant
        PermissionDeniedError: Actor tidak punya hak
    """
    body = (body or "").strip()
    if not body:
        raise ValueError("Catatan tidak boleh kosong")
    if len(body) > 500:
        raise ValueError("Catatan maksimal 500 karakter")

    actor = User.objects.select_related('analyst_profile__project', 'analyst_profile__tenant').get(pk=actor.pk)
    project = _resolve_war_room_project(actor)
    incident = Incident.objects.get(pk=incident_id, project=project)

    if not _has_role(
        actor,
        [
            AnalystProfile.ROLE_ANALYST,
            AnalystProfile.ROLE_TENANT_ADMIN,
            AnalystProfile.ROLE_SUPER_ADMIN,
        ],
    ):
        raise PermissionDeniedError("Hanya analis atau koordinator yang bisa menambah catatan")

    return IncidentEvent.objects.create(
        incident=incident,
        kind=IncidentEvent.KIND_NOTE,
        description=body,
        logged_by=actor.username,
    )


def get_war_room_timeline(incident_id: int, actor: User) -> list:
    """FR-IN-004, FR-IN-008, DD-03: Timeline War Room.

    Gabungan AlertTransition (alert asal) dan IncidentEvent, dibaca langsung dari
    sumbernya (tanpa menyalin baris) sehingga transisi setelah konversi tetap
    muncul. Incident lama tanpa alert hanya menampilkan IncidentEvent.

    Urutan: (timestamp, urutan sumber, id numerik) agar deterministik. Tiga query
    tetap, tidak bergantung jumlah entri (NFR-PERF-003).

    Raises:
        Incident.DoesNotExist: Incident tidak ditemukan atau beda tenant (FR-SEC-001)
    """
    actor = User.objects.select_related('analyst_profile__project', 'analyst_profile__tenant').get(pk=actor.pk)
    project = _resolve_war_room_project(actor)
    incident = Incident.objects.get(pk=incident_id, project=project)

    entries = []

    if incident.alert_id:
        transitions = (
            AlertTransition.objects
            .filter(alert_id=incident.alert_id)
            .select_related('actor')
        )
        for t in transitions:
            entries.append({
                'timestamp': t.created_at,
                'kind': 'alert_transition',
                'actor': t.actor.username if t.actor else 'sistem',
                'title': f"Alert {t.action}: {t.from_status or '-'} → {t.to_status}",
                'body': t.note,
                'source_id': f"alert_trans_{t.id}",
                '_order': (0, t.id),
            })

    for e in incident.events.all():
        entries.append({
            'timestamp': e.occurred_at,
            'kind': 'incident_event',
            'actor': e.logged_by,
            'title': e.get_kind_display(),
            'body': e.description,
            'source_id': f"incident_event_{e.id}",
            '_order': (1, e.id),
        })

    entries.sort(key=lambda x: (x['timestamp'], x['_order']))
    for entry in entries:
        del entry['_order']
    return entries
