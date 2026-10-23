"""The studio's errors, in one module so that the service layer can be split across files without import cycles.

`animator.studio` re-exports them: `from .studio import StudioError` keeps working everywhere.
"""


class StudioError(Exception):
    status = 400


class NotFound(StudioError):
    status = 404


class NeedsReason(StudioError):
    status = 428


class Forbidden(StudioError):
    status = 403


class Conflict(StudioError):
    """The thing changed since the caller read it (the script was edited by someone else in between)."""
    status = 409


class Upstream(StudioError):
    """An outside service (ElevenLabs) failed or refused: not the caller's mistake."""
    status = 502
