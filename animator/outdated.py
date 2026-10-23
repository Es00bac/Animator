"""Outdated drawings: a drawing that was made from something that has since changed (docs/design.md "Outdated drawings").

A key or an in-between is drawn from a pose guide, from the model sheet, and, for an in-between, from the drawings at both ends.
When the job is frozen (`Studio.freeze`) it records `frozen.made_from`, a small record of what the drawing depends on, and approval
copies it to the drawing. This module decides what "the same" means (signatures, with the numbers rounded so that saving the same
keys again changes nothing) and says in plain words what differs. The service layer (studio_outdated.py) reads the stored drawings,
shots and library items and keeps the answers; nothing here redraws anything: the person decides.

  pose      the cast member's evaluated pose at the drawing's frame (root, joints, expression, hand shapes)
  body      the member's proportions and markers
  camera    the staging camera at that frame
  ends      the drawings an in-between was drawn between (a mouth or eyes drawing: the drawing it is cut from): drawing id,
            blob and the job that approved it
  views     the character's reference views the model was given: library item, view, blob
  asset     the library item that played the character

Drawings approved before this existed have no record and are never flagged.
"""

from . import previs, rig

VERSION = 1
# Why a drawing can be out of date, in the order the reasons are told.
KINDS = ("pose", "body", "camera", "endpoint", "design")
# What a redraw asked for because of this is told apart from a redraw that is a second try (metrics).
REDRAW_FLAG = "outdated"


def _r(v):
    """A number rounded to 4 decimals (as the previs fingerprint does) and without a negative zero."""
    return round(float(v), 4) + 0.0


def pose_signature(member: dict, f) -> str:
    """The member's evaluated pose at frame f as a short hash. Numbers are rounded to 4 decimals and a joint at rest is the same as
    a joint not mentioned, so keys saved again, or an equal pose reached by other keys, change nothing."""
    pose = rig.evaluate(member.get("keys") or [], f)
    root = pose.get("root") or {}
    joints = {}
    for name, v in (pose.get("joints") or {}).items():
        v = [_r(c) for c in v]
        if any(v):
            joints[name] = v
    hands = {side: {"curl": [_r(c) for c in h.get("curl") or []], "spread": _r(h.get("spread") or 0)}
             for side, h in (pose.get("hands") or {}).items()}
    return previs.digest({"root": {"pos": [_r(c) for c in root.get("pos") or [0, 0, 0]], "yaw": _r(root.get("yaw") or 0),
                                   "pitch": _r(root.get("pitch") or 0), "roll": _r(root.get("roll") or 0)},
                          "joints": joints, "expression": str(pose.get("expression") or "").strip(), "hands": hands})


def body_signature(member: dict) -> str:
    """The member's body (proportions, girth, build) and markers."""
    return previs.digest({"body": member.get("body") or {}, "markers": member.get("markers") or []})


def camera_signature(shot: dict, f) -> str:
    """The staging camera at frame f: where it is, what it looks at, its lens and roll."""
    cam = rig.camera_at(shot, f)
    return previs.digest({k: cam.get(k) for k in ("pos", "target", "fov", "roll")})


def made_from(shot: dict, member: dict, f, ends=(), views=()) -> dict:
    """What a drawing of `member` at frame f is made from. ends: [(frame, drawing)] of the approved drawings an in-between is
    drawn between; views: [(library item id, view, blob)] of the character's reference views the model is given."""
    return {"v": VERSION, "frame": int(f), "asset": member.get("asset_id"),
            "pose": pose_signature(member, f), "body": body_signature(member), "camera": camera_signature(shot, f),
            "ends": [{"frame": int(x), "drawing": d["id"], "blob": d.get("blob"), "job": d.get("approved_job"), "origin": d.get("origin")}
                     for x, d in ends],
            "views": [{"asset": a, "view": v, "blob": b} for a, v, b in views]}


def made_from_drawing(member: dict, f, base: dict) -> dict:
    """What a face part made for frame f is made from: the drawing `base` it is cut from, and nothing else. The part is that
    drawing's own pixels under a mask, so the pose, the body and the camera say nothing about it, but the drawing being drawn
    again does (`ends`: the same record an in-between keeps of the drawings it was drawn between)."""
    return {"v": VERSION, "frame": int(f), "asset": member.get("asset_id"),
            "ends": [{"frame": int(base["frame"]), "drawing": base["id"], "blob": base.get("blob"), "job": base.get("approved_job"),
                      "origin": base.get("origin")}], "views": []}


# The words ------------------------------------------------------------------------------------------------------------------------
def _view_name(view: str) -> str:
    return str(view).replace("_", " ")


def pose_text(frame) -> str:
    return f"The pose at frame {frame} changed after this was drawn."


def body_text(name: str) -> str:
    return f"{name}'s body (proportions or markers) changed after this was drawn."


def camera_text(frame) -> str:
    return f"The camera at frame {frame} changed after this was drawn."


def endpoint_text(name: str, frame, key: bool, how: str = "redrawn") -> str:
    """"Drawn from Hana's key at 34 before that key was redrawn." (how: redrawn | replaced)"""
    what = "key" if key else "drawing"
    return f"Drawn from {name}'s {what} at {frame} before that {what} was {how}."


def design_text(asset: str, view: str) -> str:
    return f"The approved {_view_name(view)} view of {asset} was replaced after this was drawn."


def recast_text(name: str, now: str, then: str) -> str:
    return f"{name} is now played by {now}; this was drawn as {then}."


def redraw_note(texts) -> str:
    """The note a redraw of an outdated drawing carries (it reaches the image model as the correction of the last attempt)."""
    return " ".join(texts) + " Draw it again for the pose guide and references as they are now."


# One line for all the drawings out of date for the same reason (the shot report names the frames next to it).
GROUP_TEXT = {"pose": "The pose at these frames changed after the drawings were made.",
              "body": "The character's body (proportions or markers) changed after the drawings were made.",
              "camera": "The camera at these frames changed after the drawings were made."}
