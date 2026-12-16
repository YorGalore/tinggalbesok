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
from .models import Alert, AlertTransition
from .exceptions import (
    InvalidTransitionError,
    InvalidAssigneeError,
    NoteRequiredError,
    PermissionDeniedError,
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
    try:
        return user.analyst_profile.project
    except AttributeError:
        return None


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
    
    # 8. Outbox notifikasi (stub dulu, Plan 05 implement)
    # _create_notification_outbox('ALERT_ASSIGNED', alert, assignee)
    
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
    
    # Outbox notifikasi
    # _create_notification_outbox('ALERT_ASSIGNED', alert, new_assignee)
    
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


@transaction.atomic
def convert_alert_to_incident(alert_id: int, actor: User, title: str = None, note: str = "") -> "Incident":
    """FR-IN-001: Konversi alert menjadi incident.
    
    Args:
        alert_id: ID alert yang akan dikonversi
        actor: User yang melakukan konversi
        title: Judul incident (default: pakai title alert)
        note: Catatan opsional
    
    Returns:
        Incident yang baru dibuat
    
    Raises:
        AlreadyConvertedError: Alert sudah punya incident
        PermissionDeniedError: Actor tidak punya hak
    """
    raise NotImplementedError("Plan 04")
