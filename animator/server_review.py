"""Routes of "Reviewing in the shot" (docs/design.md): the drawings waiting for review, fixes of a marked part, and where a drawing sits.
Registered ahead of the generic job actions of server.py, which would otherwise answer `POST /api/jobs/{id}/fix` with "unknown action"."""

import re

from .errors import StudioError
from .server import ROUTES


def route_first(method: str, pattern: str):
    regex = re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", pattern) + "$")

    def deco(fn):
        ROUTES.insert(0, (method, regex, fn))
        return fn
    return deco


@route_first("GET", "/api/shots/{id}/candidates")
def _candidates(s, a, q, b, by):
    return s.candidates(a["id"])


@route_first("POST", "/api/jobs/{id}/fix")
def _fix(s, a, q, b, by):
    return s.fix_region(a["id"], b.get("kind"), b.get("region"), by, b.get("from_frame"), b.get("note", ""))


@route_first("POST", "/api/jobs/{id}/placement")
def _job_placement(s, a, q, b, by):
    return s.set_placement(b.get("placement"), job_id=a["id"], by=by)


@route_first("POST", "/api/jobs/{id}/feedback")
def _feedback(s, a, q, b, by):
    return s.note_job(a["id"], b.get("text"), b.get("action") or "other", by)


@route_first("POST", "/api/shots/{id}/drawings/{did}/placement")
def _drawing_placement(s, a, q, b, by):
    d = s._get("drawings", a["did"])
    if d["shot_id"] != a["id"]:
        raise StudioError("that drawing belongs to another shot")
    return s.set_placement(b.get("placement"), drawing_id=a["did"], by=by)
