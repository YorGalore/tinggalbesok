"""Exceptions untuk service layer Tanggap (Plan 01-04).

Semua exception inherit dari TanggapError untuk error handling terpusat.
"""


class TanggapError(Exception):
    """Base exception untuk service layer Tanggap."""
    pass


class InvalidTransitionError(TanggapError):
    """Transisi tidak diizinkan oleh state machine.
    
    Contoh: NEW → ASSIGNED langsung, RESOLVED → ASSIGNED tanpa reopen.
    """
    def __init__(self, from_status, action):
        self.from_status = from_status
        self.action = action
        super().__init__(f"Tidak bisa {action} dari status {from_status}")


class InvalidAssigneeError(TanggapError):
    """Assignee tidak valid.
    
    Alasan:
    - User tidak aktif
    - User bukan analis
    - User beda project/tenant
    """
    pass


class AlreadyConvertedError(TanggapError):
    """Alert sudah punya Incident (1:1 constraint).
    
    FR-IN-003: Satu alert hanya bisa dikonversi sekali.
    """
    pass


class NoteRequiredError(TanggapError):
    """Note wajib untuk aksi ini.
    
    FR-LC-005, FR-LC-006: resolve dan reopen perlu note.
    """
    pass


class PermissionDeniedError(TanggapError):
    """Actor tidak punya hak untuk aksi ini.
    
    Contoh:
    - Analis assign ke orang lain (hanya ke diri sendiri)
    - Reviewer coba edit
    - Tenant isolation violation
    """
    pass
