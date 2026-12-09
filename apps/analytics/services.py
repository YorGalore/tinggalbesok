"""Service layer untuk transisi alert (Plan 01-04).

Semua perubahan status alert MUST lewat service ini (FR-LC-002).
View, admin action, signal MUST NOT menulis alert.status langsung.

Matriks transisi dari SRS §5.2 dan 00-discovery.md.
"""

from django.db import transaction
from django.contrib.auth.models import User

from .models import Alert, AlertTransition
from .exceptions import (
    InvalidTransitionError,
    InvalidAssigneeError,
    NoteRequiredError,
    PermissionDeniedError,
)


# Matriks transisi dari SRS §5.2
ALLOWED_TRANSITIONS = {
    (Alert.STATUS_NEW, "acknowledge"): Alert.STATUS_ACKNOWLEDGED,
    (Alert.STATUS_ACKNOWLEDGED, "assign"): Alert.STATUS_ASSIGNED,
    (Alert.STATUS_REOPENED, "assign"): Alert.STATUS_ASSIGNED,
    (Alert.STATUS_ASSIGNED, "reassign"): Alert.STATUS_ASSIGNED,
    (Alert.STATUS_ASSIGNED, "resolve"): Alert.STATUS_RESOLVED,
    (Alert.STATUS_RESOLVED, "reopen"): Alert.STATUS_REOPENED,
}


@transaction.atomic
def acknowledge_alert(alert_id: int, actor: User, note: str = "") -> Alert:
    """FR-LC-004: NEW → ACKNOWLEDGED.
    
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
    raise NotImplementedError("Plan 02")


@transaction.atomic
def assign_alert(alert_id: int, actor: User, assignee: User, note: str = "") -> Alert:
    """FR-AS-001: ACKNOWLEDGED/REOPENED → ASSIGNED.
    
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
    raise NotImplementedError("Plan 02")


@transaction.atomic
def reassign_alert(alert_id: int, actor: User, new_assignee: User, note: str = "") -> Alert:
    """FR-AS-006: ASSIGNED → ASSIGNED (ganti pemilik).
    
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
    raise NotImplementedError("Plan 02")


@transaction.atomic
def resolve_alert(alert_id: int, actor: User, note: str) -> Alert:
    """FR-LC-005: ASSIGNED → RESOLVED.
    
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
    raise NotImplementedError("Plan 03")


@transaction.atomic
def reopen_alert(alert_id: int, actor: User, note: str) -> Alert:
    """FR-LC-006: RESOLVED → REOPENED.
    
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
    raise NotImplementedError("Plan 03")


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
