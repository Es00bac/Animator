"""HTTP API, live event stream (SSE) and static web interface.

Every request may name its caller with the header `X-Animator-Agent` (default "user").
Agents connect through the MCP server, which sets it to e.g. "claude" or "codex".
The server binds to localhost only.
"""

import io
import os
import json
import mimetypes
import re
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, parse_qs, urlparse

from . import config, rig, scenes
from .events import EventBus
from .jobs import JobEngine
from .store import CONTENT_TYPES, Store, new_id
from .studio import NeedsReason, Studio, StudioError

ROUTES = []


def route(method: str, pattern: str):
    regex = re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", pattern) + "$")

    def deco(fn):
        ROUTES.append((method, regex, fn))
        return fn
    return deco


def _int(q, name, default=None):
    v = q.get(name)
    return int(float(v)) if v not in (None, "") else default


# State and library --------------------------------------------------------------------------
@route("GET", "/api/state")
def _state(s, a, q, b, by):
    return s.overview()


@route("GET", "/api/settings")
def _settings(s, a, q, b, by):
    return s.settings()


@route("PATCH", "/api/settings")
def _settings_patch(s, a, q, b, by):
    return s.update_settings(b, by)


@route("POST", "/api/queue/{action}")
def _queue(s, a, q, b, by):
    if a["action"] not in ("pause", "resume"):
        raise StudioError("use pause or resume")
    s.update_settings({"queue_paused": a["action"] == "pause"}, "user" if by == "user" else by)
    return s.settings()


@route("GET", "/api/codex")
def _codex(s, a, q, b, by):
    return s.engine.codex_status()


@route("GET", "/api/rig")
def _rig(s, a, q, b, by):
    return {"joints": [{"name": n, "parent": p, "offset": o, "radius": r,
                        "length": rig.JOINT_LENGTH.get(rig.part_name(n)), "girth": rig.JOINT_GIRTH.get(rig.part_name(n))}
                       for n, p, o, r in rig.JOINTS],
            "body_presets": rig.BODY_PRESETS, "stand_top": rig.STAND_TOP, "rest_lowest": rig.REST_LOWEST,
            "body_keys": {"proportions": rig.LENGTH_KEYS, "girth": rig.GIRTH_KEYS + ("head_radii",)},
            "posable": rig.POSABLE, "presets": {k: v.get("note", "") for k, v in rig.PRESETS.items()},
            "head": {"center": rig.HEAD_CENTER, "radii": rig.HEAD_RADII}, "pelvis_height": rig.PELVIS_HEIGHT,
            "face": {"parts": rig.FACE_PARTS, "order": rig.PART_ORDER, "seen": rig.FACE_SEEN},
            "limits": {k: [list(r) for r in v] for k, v in rig.LIMITS.items()}, "conventions": rig.__doc__}


@route("GET", "/api/assets")
def _assets(s, a, q, b, by):
    return s.list_assets(q.get("kind"), q.get("q"))


@route("POST", "/api/assets")
def _asset_new(s, a, q, b, by):
    return s.create_asset(b.pop("kind", ""), b.pop("name", ""), b.pop("description", ""), by=by,
                          request_sheet=b.pop("request_sheet", False), **b)


@route("GET", "/api/assets/{id}")
def _asset(s, a, q, b, by):
    return s.asset(a["id"])


@route("PATCH", "/api/assets/{id}")
def _asset_patch(s, a, q, b, by):
    return s.update_asset(a["id"], b, by)


@route("DELETE", "/api/assets/{id}")
def _asset_del(s, a, q, b, by):
    return s.delete_asset(a["id"], by)


@route("POST", "/api/assets/{id}/sheet")
def _sheet(s, a, q, b, by):
    return s.request_sheet(a["id"], b.get("views"), b.get("direction", ""), by)


@route("POST", "/api/assets/{id}/variant")
def _variant(s, a, q, b, by):
    return s.create_variant(a["id"], b.get("name", ""), b.get("description", ""), by, b.get("request_sheet", True))


@route("POST", "/api/composites")
def _composite(s, a, q, b, by):
    return s.create_composite(b.get("name", ""), b.get("character_id", ""), b.get("wear_ids", []),
                              b.get("description", ""), by, b.get("request_sheet", True))


# Projects and shots -----------------------------------------------------------------------------
@route("GET", "/api/projects")
def _projects(s, a, q, b, by):
    return s.list_projects()


@route("POST", "/api/projects")
def _project_new(s, a, q, b, by):
    return s.create_project(b.pop("name", ""), b.pop("description", ""), by, **b)


SHOT_SUMMARY = ("id", "name", "duration", "project_id", "scene", "environment_id", "action", "source")


@route("GET", "/api/projects/{id}")
def _project(s, a, q, b, by):
    """The project with `shot_docs`: a short summary of each shot in edit order (what the shot list, the focus chip and
    the watch window read; an episode has hundreds of shots and their staging is megabytes, so it is not sent here:
    GET /api/shots/{id} has the whole shot). docs=full sends each shot resolved as before; previs=1 adds each shot's
    previs_state (docs/design.md "Previs")."""
    p = s.project(a["id"])
    full = q.get("docs") == "full"
    docs = []
    for i in p["shots"]:
        doc = s.store.get("shots", i)
        if doc is None:
            docs.append(None)
        elif full:
            docs.append(scenes.resolve(s.store, doc))
        else:
            docs.append({k: doc[k] for k in SHOT_SUMMARY if k in doc})
    p["shot_docs"] = docs
    if full or q.get("previs") in ("1", "true"):
        required = s.previs_required()
        for doc in docs:
            if doc:
                doc["previs_state"] = s.previs_state(doc["id"], required=required)
    return p


@route("PATCH", "/api/projects/{id}")
def _project_patch(s, a, q, b, by):
    return s.update_project(a["id"], b, by)


@route("POST", "/api/projects/{id}/shots")
def _shot_new(s, a, q, b, by):
    return s.create_shot(a["id"], b.get("name", ""), b.get("action", ""), int(b.get("duration", 72)), by,
                         b.get("environment_id"), b.get("seconds"), source=b.get("source"))


@route("GET", "/api/shots/{id}")
def _shot(s, a, q, b, by):
    shot = s.shot(a["id"])
    shot["previs_state"] = s.previs_state(a["id"])   # computed here for the reader: the stored record is `previs`
    return shot


@route("GET", "/api/shots/{id}/summary")
def _shot_summary(s, a, q, b, by):
    return s.shot_summary(a["id"])


@route("PATCH", "/api/shots/{id}")
def _shot_patch(s, a, q, b, by):
    return s.update_shot(a["id"], b, by)


@route("DELETE", "/api/shots/{id}")
def _shot_del(s, a, q, b, by):
    return s.delete_shot(a["id"], by)


@route("POST", "/api/shots/{id}/cast")
def _cast_new(s, a, q, b, by):
    return s.add_cast(a["id"], b.get("asset_id", ""), b.get("name"), by, b.get("pos"), b.get("yaw", 0),
                      b.get("preset", "stand"), b.get("source"))


@route("PATCH", "/api/shots/{id}/cast/{cid}")
def _cast_patch(s, a, q, b, by):
    return s.update_cast(a["id"], a["cid"], b, by)


@route("DELETE", "/api/shots/{id}/cast/{cid}")
def _cast_del(s, a, q, b, by):
    return s.remove_cast(a["id"], a["cid"], by)


@route("PUT", "/api/shots/{id}/cast/{cid}/keys")
def _pose_key(s, a, q, b, by):
    return s.set_pose_key(a["id"], a["cid"], int(b.get("f", 0)), b.get("joints"), b.get("root"), b.get("expression"),
                          b.get("ease"), bool(b.get("replace", False)), by, b.get("hands"))


@route("PUT", "/api/shots/{id}/cast/{cid}/keys/bulk")
def _pose_keys(s, a, q, b, by):
    """Many pose keys of one cast member in one write: {keys: [{f, joints, root, expression, ease, replace, hands}], clear?: [f0, f1]}."""
    return s.set_pose_keys(a["id"], a["cid"], b.get("keys"), b.get("clear"), by)


@route("DELETE", "/api/shots/{id}/cast/{cid}/keys/{f}")
def _pose_key_del(s, a, q, b, by):
    return s.delete_pose_key(a["id"], a["cid"], int(a["f"]), by)


@route("POST", "/api/shots/{id}/cast/{cid}/preset")
def _preset(s, a, q, b, by):
    return s.apply_preset(a["id"], a["cid"], int(b.get("f", 0)), b.get("preset", ""), bool(b.get("mirror")),
                          b.get("expression"), by)


def _wants_preview(b) -> bool:
    """Does the request only ask for the plan (`"preview": true`)? Only a JSON true or false is understood: a flag that is not
    would otherwise decide between changing the shot and not changing it."""
    v = b.get("preview")
    if v is None:
        return False
    if not isinstance(v, bool):
        raise StudioError("preview is true or false")
    return v


# The motion routes (turn, walk, jump, sit, stand) take `"preview": true`: they answer with the plan (the footsteps, the arc, where
# the hips land, any note) and change nothing, so the interface can show a motion before it is applied.
@route("POST", "/api/shots/{id}/cast/{cid}/turn")
def _turn(s, a, q, b, by):
    return s.turn(a["id"], a["cid"], int(b["start"]), int(b["end"]), b.get("yaw"), b.get("toward"), by,
                  preview=_wants_preview(b))


@route("POST", "/api/shots/{id}/cast/{cid}/walk")
def _walk(s, a, q, b, by):
    # `end` or a `pace` (stroll, walk, brisk, run: the time follows from the length of the route)
    return s.walk(a["id"], a["cid"], int(b["start"]), None if b.get("end") is None else int(b["end"]), b["to"], b.get("from"),
                  bool(b.get("run")), b.get("stride"), by, via=b.get("via") or (), style=b.get("style") or "normal",
                  preview=_wants_preview(b), pace=b.get("pace") or None, moving_in=bool(b.get("moving_in")),
                  moving_out=bool(b.get("moving_out")))


@route("POST", "/api/shots/{id}/cast/{cid}/jump")
def _jump(s, a, q, b, by):
    return s.jump(a["id"], a["cid"], int(b["start"]), int(b["end"]), b["to"], b.get("from"), float(b.get("height", 1.0)),
                  float(b.get("flips", 0)), float(b.get("twist", 0)), b.get("land", "superhero_landing"), by,
                  preview=_wants_preview(b))


@route("GET", "/api/shots/{id}/cast/{cid}/pose")
def _pose(s, a, q, b, by):
    return s.pose_at(a["id"], a["cid"], _int(q, "f", 0))


@route("PUT", "/api/shots/{id}/camera3d/keys")
def _cam3d(s, a, q, b, by):
    return s.set_camera3d_key(a["id"], int(b.get("f", 0)), b.get("pos"), b.get("target"), b.get("fov"),
                              b.get("ease"), by, b.get("roll"), b.get("look_at"), b.get("follow"))


@route("PUT", "/api/shots/{id}/camera/keys")
def _cam2d(s, a, q, b, by):
    f = int(b.pop("f", 0))
    ease = b.pop("ease", None)
    return s.set_camera_key(a["id"], f, b, ease, by)


@route("DELETE", "/api/shots/{id}/{which}/keys/{f}")
def _cam_key_del(s, a, q, b, by):
    if a["which"] not in ("camera", "camera3d"):
        raise StudioError("unknown camera")
    return s.delete_camera_key(a["id"], "3d" if a["which"] == "camera3d" else "2d", int(a["f"]), by)


@route("POST", "/api/shots/{id}/objects")
def _obj_new(s, a, q, b, by):
    return s.add_object(a["id"], b.get("name", "Block"), b.get("shape", "box"), b.get("pos"), b.get("size"),
                        b.get("rot_y", 0), b.get("color", "#9aa0a6"), b.get("asset_id"), by, b.get("emissive"), b.get("opacity"))


@route("PATCH", "/api/shots/{id}/objects/{oid}")
def _obj_patch(s, a, q, b, by):
    return s.update_object(a["id"], a["oid"], b, by)


@route("POST", "/api/shots/{id}/objects/{oid}/fit")
def _obj_fit(s, a, q, b, by):
    return s.fit_object(a["id"], a["oid"], int(b.get("frame") or 0), b["base"], b.get("top"), b.get("depth"),
                        float(b.get("floor") or 0), by)


@route("POST", "/api/shots/{id}/objects/{oid}/draw")
def _obj_draw(s, a, q, b, by):
    return s.request_prop(a["id"], a["oid"], b.get("direction", ""), bool(b.get("front", True)), by,
                          int(b.get("frame") or 0), bool(b.get("mapped")))


@route("DELETE", "/api/shots/{id}/objects/{oid}")
def _obj_del(s, a, q, b, by):
    return s.delete_object(a["id"], a["oid"], by)


@route("PUT", "/api/shots/{id}/objects/{oid}/keys")
def _obj_key(s, a, q, b, by):
    return s.set_object_key(a["id"], a["oid"], int(b.get("f", 0)), b.get("pos"), b.get("rot"), b.get("rot_y"),
                            b.get("ease"), by)


@route("DELETE", "/api/shots/{id}/objects/{oid}/keys/{f}")
def _obj_key_del(s, a, q, b, by):
    return s.delete_object_key(a["id"], a["oid"], int(a["f"]), by)


@route("POST", "/api/shots/{id}/objects/{oid}/release")
def _obj_release(s, a, q, b, by):
    return s.release_object(a["id"], a["oid"], int(b.get("f", 0)), by)


@route("DELETE", "/api/shots/{id}/objects/{oid}/holds/{start}")
def _obj_hold_del(s, a, q, b, by):
    return s.delete_hold(a["id"], a["oid"], int(a["start"]), by)


@route("POST", "/api/shots/{id}/layers")
def _layer_new(s, a, q, b, by):
    return s.add_layer(a["id"], b.pop("kind", ""), b.pop("name", ""), b.pop("index", None), by, **b)


@route("PATCH", "/api/shots/{id}/layers/{lid}")
def _layer_patch(s, a, q, b, by):
    return s.update_layer(a["id"], a["lid"], b, by)


@route("DELETE", "/api/shots/{id}/layers/{lid}")
def _layer_del(s, a, q, b, by):
    return s.delete_layer(a["id"], a["lid"], by)


@route("PUT", "/api/shots/{id}/layers/{lid}/keys")
def _layer_key(s, a, q, b, by):
    return s.set_layer_key(a["id"], a["lid"], b.get("prop", ""), int(b.get("f", 0)), float(b.get("v", 0)),
                           b.get("ease", "ease_in_out"), by)


@route("DELETE", "/api/shots/{id}/layers/{lid}/keys/{prop}/{f}")
def _layer_key_del(s, a, q, b, by):
    return s.delete_layer_key(a["id"], a["lid"], a["prop"], int(a["f"]), by)


# Titles and credits ---------------------------------------------------------------------------
@route("GET", "/api/fonts")
def _fonts(s, a, q, b, by):
    return s.font_catalog()


@route("GET", "/api/title-templates")
def _title_templates(s, a, q, b, by):
    return s.title_templates()


@route("POST", "/api/shots/{id}/titles")
def _title_new(s, a, q, b, by):
    return s.add_title(a["id"], b.pop("template", ""), b.pop("text", None), by, **b)


@route("PATCH", "/api/shots/{id}/titles/{lid}")
def _title_patch(s, a, q, b, by):
    return s.update_title(a["id"], a["lid"], b, by)


@route("POST", "/api/titles/preview")
def _title_preview(s, a, q, b, by):
    """What a title would look like (its shapes), nothing saved: the interface draws it while the person types."""
    return s.preview_title(b.pop("shot_id", ""), b.pop("layer_id", None), b.pop("template", None), b.pop("text", None),
                           b.pop("frame", None), **b)


@route("POST", "/api/projects/{id}/credits")
def _credits(s, a, q, b, by):
    return s.generate_credits(a["id"], b.get("shot_id"), b.get("seconds"), bool(b.get("replace")), by, b.get("text"))


# Generation -------------------------------------------------------------------------------------
@route("GET", "/api/shots/{id}/drawings")
def _drawings(s, a, q, b, by):
    # (what each drawing was made from stays in the studio: outdated() and /outdated say what it means)
    return [{k: v for k, v in d.items() if k != "made_from"} for d in s.drawings(a["id"], q.get("layer"))]


@route("GET", "/api/shots/{id}/outdated")
def _outdated(s, a, q, b, by):
    return s.outdated_view(a["id"])


@route("POST", "/api/shots/{id}/redraw-outdated")
def _redraw_outdated(s, a, q, b, by):
    return s.redraw_outdated(a["id"], b.get("layer_id"), b.get("frames"), by)


@route("POST", "/api/shots/{id}/layers/{lid}/key-drawing")
def _key_drawing(s, a, q, b, by):
    return s.request_key(a["id"], a["lid"], int(b.get("f", 0)), b.get("direction", ""), by, b.get("after") or ())


@route("POST", "/api/shots/{id}/layers/{lid}/inbetweens")
def _inbetweens(s, a, q, b, by):
    return s.plan_inbetweens(a["id"], a["lid"], int(b["start"]), int(b["end"]), b.get("step"),
                             b.get("direction", ""), by, b.get("frames"))


@route("POST", "/api/shots/{id}/depth-order")
def _depth_order(s, a, q, b, by):
    return s.depth_order(a["id"], int(b.get("frame") or 0), by)


@route("POST", "/api/shots/{id}/cast/{cid}/part-layer")
def _part_layer(s, a, q, b, by):
    return s.add_part_layer(a["id"], a["cid"], b.get("part") or "head", by)


@route("POST", "/api/shots/{id}/layers/{lid}/clear")
def _clear(s, a, q, b, by):
    return s.clear_drawings(a["id"], a["lid"], b.get("frames"), b.get("keep") or (), by)


@route("POST", "/api/shots/{id}/layers/{lid}/fill")
def _fill(s, a, q, b, by):
    return s.fill_motion(a["id"], a["lid"], float(b.get("bound") or 0.03), b.get("direction", ""), by,
                         b.get("every", 2), int(b.get("key_every") or 0))


@route("GET", "/api/shots/{id}/qa")
def _qa(s, a, q, b, by):
    report = s.qa_report(a["id"], float(q.get("pose_bound") or 0.06), float(q.get("jump_bound") or 0.05))
    return {"acceptance": s.acceptance(a["id"]), **report}   # (the plan's acceptance criteria, measured: docs/design.md "Shot plans")


@route("GET", "/api/shots/{id}/acceptance")
def _acceptance(s, a, q, b, by):
    return s.acceptance(a["id"])


# Sequence review (docs/design.md "Sequence review"): the drawn pixels of a run of frames judged together. Read-only.
def _candidates(s, shot, q):
    """candidates=<job id>,<job id> (or all): drawings waiting for review, shown in place of their frames as if approved."""
    from . import sequence

    raw = (q.get("candidates") or "").strip()
    return sequence.candidate_jobs(s.store, shot["id"], "all" if raw in ("all", "review") else [x for x in raw.split(",") if x]) if raw else ()


def _sequence_args(s, a, q):
    from . import sequence

    shot = s.shot(a["id"])
    return shot, sequence.review(s.store, shot, q.get("layer") or None, _int(q, "start", 0), _int(q, "end"),
                                 candidates=_candidates(s, shot, q))


@route("GET", "/api/shots/{id}/sequence")
def _sequence(s, a, q, b, by):
    return _sequence_args(s, a, q)[1]


@route("GET", "/api/shots/{id}/sequence.png")
def _sequence_sheet(s, a, q, b, by):
    """The contact sheet: the frames side by side, flagged ones outlined. overlay=1 draws the mannequins over the drawings,
    backdrop=plain leaves the shot's background out, w is its width in pixels."""
    from . import sequence

    shot, result = _sequence_args(s, a, q)
    w = min(2048, max(480, _int(q, "w", 1280)))
    return _png(sequence.sheet(s.store, shot, result, q.get("overlay") in ("1", "true"), q.get("backdrop") or "shot", w))


@route("GET", "/api/shots/{id}/sequence/frame.png")
def _sequence_frame(s, a, q, b, by):
    """One frame of the review as the sheet draws it (layer: one layer, else every character layer). win=x,y,w,h is the part of
    the frame to show (the review's `window`); use=<blob>&at=<drawing frame> shows an earlier version or a redraw in place of
    that drawing, to compare it."""
    from . import sequence

    shot = s.shot(a["id"])
    layers = sequence.cel_layers(shot, q.get("layer") or None)
    win = [float(x) for x in q["win"].split(",")] if q.get("win") else None
    if win and (len(win) != 4 or win[2] < 8 or win[3] < 8):
        raise StudioError("win is x,y,w,h in frame pixels")
    f = _int(q, "f", 0)
    if not 0 <= f < int(shot["duration"]):
        raise StudioError(f"frames run from 0 to {int(shot['duration']) - 1} in this shot")
    cands = _candidates(s, shot, q)
    swap = sequence.swap_for(s.store, shot, layers[0]["id"], _int(q, "at", 0), q["use"], cands) if q.get("use") else None
    w = min(1600, max(120, _int(q, "w", 640)))
    return _png(sequence.cell(s.store, shot, layers, f, win, w, q.get("backdrop") or "shot",
                              0.5 if q.get("overlay") in ("1", "true") else 0.0, swap, None, cands))


def _context_args(s, a, q):
    """(shot, job id, around, neighbours): neighbours=approved judges the drawing among approved drawings only (by default the other
    drawings of its layer waiting for review stand in their frames too)."""
    job = s._get("jobs", a["id"])
    if not job.get("shot_id"):
        raise StudioError("this job is not a drawing in a shot")
    which = q.get("neighbours") or "waiting"
    if which not in ("waiting", "approved"):
        raise StudioError("neighbours is waiting (the drawings waiting for review count too, the default) or approved")
    return s.shot(job["shot_id"]), job["id"], min(6, max(1, _int(q, "around", 3))), which == "waiting"


@route("GET", "/api/jobs/{id}/context")
def _job_context(s, a, q, b, by):
    """A key, in-between or edit waiting for review as a frame of its shot (docs/design.md "Sequence review"): the drawing in place
    as if approved among its neighbours, and the checks of that window: pop, colour, feet, size and pose against the guide."""
    from . import sequence

    shot, jid, around, neighbours = _context_args(s, a, q)
    return sequence.context(s.store, shot, jid, around, neighbours)


@route("GET", "/api/jobs/{id}/context.png")
def _job_context_strip(s, a, q, b, by):
    """The strip of that window: the frames with the drawing under review outlined, then the same with the guide over them."""
    from . import sequence

    shot, jid, around, neighbours = _context_args(s, a, q)
    return _png(sequence.strip(s.store, shot, jid, min(2048, max(480, _int(q, "w", 1600))), around, neighbours))


@route("POST", "/api/shots/{id}/layers/{lid}/reregister")
def _reregister(s, a, q, b, by):
    return s.reregister(a["id"], a["lid"], by, bool(b.get("refit")))


@route("POST", "/api/shots/{id}/background")
def _background(s, a, q, b, by):
    return s.request_background(a["id"], b.get("layer_id"), b.get("environment_id"), b.get("direction", ""), by,
                                b.get("extend"), b.get("frame"), bool(b.get("mapped")), b.get("cover"), b.get("depth"),
                                b.get("name"), b.get("view"), b.get("after"), b.get("blocks"), b.get("context", True))


@route("POST", "/api/shots/{id}/plates")
def _plates(s, a, q, b, by):
    if b.get("plan_only"):
        return {"plates": s.plan_plates(a["id"], b["first"], b["last"], float(b.get("min_res") or 0.4), b.get("depth"))}
    return s.paint_plates(a["id"], b["first"], b["last"], b.get("name") or "BG", b.get("direction", ""),
                          float(b.get("min_res") or 0.4), b.get("depth"), b.get("start") or "first", by, b.get("after"),
                          b.get("blocks"))


@route("GET", "/api/jobs")
def _jobs(s, a, q, b, by):
    return s.list_jobs(q.get("status"), q.get("shot"), _int(q, "limit", 300), q.get("type"))


@route("GET", "/api/jobs/{id}")
def _job(s, a, q, b, by):
    return s._get("jobs", a["id"])


@route("GET", "/api/jobs/{id}/inputs")
def _job_inputs(s, a, q, b, by):
    return s.job_inputs(a["id"])


@route("POST", "/api/jobs/{id}/{action}")
def _job_action(s, a, q, b, by):
    act, jid = a["action"], a["id"]
    if act == "approve":
        return s.approve(jid, by, b.get("note", ""))
    if act == "reject":
        return s.reject(jid, b.get("note", ""), by, bool(b.get("regenerate")))
    if act == "redraw":
        return s.redraw(jid, b.get("note", ""), by, b.get("region"))   # region: only that part of the drawing (docs/design.md "Reviewing in the shot")
    if act == "cancel":
        return s.cancel(jid, by)
    if act == "retry":
        return s.retry(jid, by)
    if act == "bump":
        return s.bump(jid, by)
    raise StudioError("actions: approve, reject, redraw, cancel, retry, bump")


@route("GET", "/api/review")
def _review(s, a, q, b, by):
    return s.list_jobs("review", q.get("shot"))


@route("GET", "/api/metrics")
def _metrics(s, a, q, b, by):
    """Throughput (docs/design.md "Throughput"): ?project=prj_… for one project, ?hours=24 or ?since=<epoch seconds> for a window
    (neither: the whole history)."""
    since = None
    if q.get("since"):
        since = float(q["since"])
    elif q.get("hours"):
        since = time.time() // 60 * 60 - float(q["hours"]) * 3600   # (starting on the minute: the answer can be kept for a while)
    return s.metrics(q.get("project") or None, since)


# Sound (docs/design.md "Audio") ---------------------------------------------------------------------
@route("GET", "/api/audio/quota")
def _audio_quota(s, a, q, b, by):
    return s.audio_quota(q.get("live") != "0")  # live=0: the studio's own count only, no call to ElevenLabs


@route("GET", "/api/voices")
def _voices(s, a, q, b, by):
    return s.list_voices(q.get("search"), q.get("category"), _int(q, "limit", 25), q.get("page_token"))


@route("GET", "/api/voices/library")
def _voice_library(s, a, q, b, by):
    """ElevenLabs' public Voice Library: ?search&gender&age&accent&language&use_case&category&limit&page_token."""
    return s.voice_library(q.get("search"), q.get("gender"), q.get("age"), q.get("accent"), q.get("language"),
                           q.get("use_case"), q.get("category"), q.get("limit") or 25, q.get("page_token"))


@route("POST", "/api/voices/design")
def _voice_design(s, a, q, b, by):
    return s.design_voice(b.get("description", ""), b.get("text"), b.get("asset_id"), by)


@route("GET", "/api/voices/designs")
def _voice_designs(s, a, q, b, by):
    return s.voice_designs(q.get("asset"))


@route("GET", "/api/voices/designs/{id}")
def _voice_design_get(s, a, q, b, by):
    return s.voice_design(a["id"])


@route("POST", "/api/assets/{id}/voice")
def _asset_voice(s, a, q, b, by):
    return s.assign_voice(a["id"], b.get("voice_id"), b.get("design_id"), int(b.get("index") or 0), b.get("name"),
                          b.get("description"), b.get("settings"), b.get("model"), by, b.get("public_owner_id"))


@route("DELETE", "/api/assets/{id}/voice")
def _asset_voice_clear(s, a, q, b, by):
    return s.clear_voice(a["id"], by)


@route("GET", "/api/shots/{id}/audio")
def _audio(s, a, q, b, by):
    return s.audio_view(a["id"])


@route("POST", "/api/shots/{id}/audio")
def _cue_new(s, a, q, b, by):
    return s.add_cue(a["id"], b.get("kind", ""), b.get("text", ""), b.get("start") or 0, b.get("cast_id"),
                     b.get("direction", ""), b.get("length"), b.get("volume_db"), b.get("fade_in") or 0,
                     b.get("fade_out") or 0, b.get("loop"), by, b.get("source"), b.get("plan"))


@route("PATCH", "/api/shots/{id}/audio/{cid}")
def _cue_patch(s, a, q, b, by):
    return s.update_cue(a["id"], a["cid"], b, by)


@route("DELETE", "/api/shots/{id}/audio/{cid}")
def _cue_del(s, a, q, b, by):
    return s.delete_cue(a["id"], a["cid"], by)


@route("POST", "/api/shots/{id}/audio/{cid}/take")
def _cue_take(s, a, q, b, by):
    return s.queue_take(a["id"], a["cid"], int(b.get("count") or 1), b.get("note", ""), by)


@route("POST", "/api/shots/{id}/audio/{cid}/use")
def _cue_use(s, a, q, b, by):
    return s.use_take(a["id"], a["cid"], b.get("job_id", ""), by)


# Script (docs/design.md "Script") ----------------------------------------------------------------------
# project_id is optional for an agent: its conversation's project, or the only project, is meant.
@route("GET", "/api/script")
def _script(s, a, q, b, by):
    return s.script_view(q.get("project_id"), _int(q, "version"), by)


@route("PUT", "/api/script")
def _script_put(s, a, q, b, by):
    # The person's edit of lines that things were made from needs X-Animator-Why (the studio answers 428 and says which).
    return s.update_script(b.get("project_id"), b.get("text"), b.get("append"), b.get("find"), b.get("replace"),
                           b.get("base_version"), by)


@route("POST", "/api/script/link")
def _script_link(s, a, q, b, by):
    return s.link_script(b.get("project_id"), b.get("element_id", ""), b.get("items") or [], bool(b.get("remove")), by)


# Notes and agents -------------------------------------------------------------------------------
def _where(b):
    return {k: b[k] for k in ("target", "object_id", "other", "joint", "at") if b.get(k) is not None}


@route("POST", "/api/shots/{id}/cast/{cid}/reach")
def _pose_reach(s, a, q, b, by):
    return s.pose_reach(a["id"], a["cid"], int(b.get("f", 0)), b.get("side", "r"), b.get("limb", "hand"), by,
                        **_where(b))


@route("POST", "/api/shots/{id}/cast/{cid}/look")
def _pose_look(s, a, q, b, by):
    return s.pose_look(a["id"], a["cid"], int(b.get("f", 0)), by, **_where(b))


@route("POST", "/api/shots/{id}/cast/{cid}/sit")
def _pose_sit(s, a, q, b, by):
    return s.pose_sit(a["id"], a["cid"], int(b.get("f", 0)), b.get("seat"), b.get("object_id"),
                      float(b.get("forward", 0.3)), float(b.get("apart", 0.09)), by,
                      start=None if b.get("start") is None else int(b["start"]), preview=_wants_preview(b))


@route("POST", "/api/shots/{id}/cast/{cid}/stand")
def _pose_stand(s, a, q, b, by):
    return s.pose_stand(a["id"], a["cid"], int(b["start"]), int(b["f"]), by, preview=_wants_preview(b))


@route("POST", "/api/shots/{id}/cast/{cid}/plant")
def _pose_plant(s, a, q, b, by):
    return s.pose_plant(a["id"], a["cid"], b.get("frames"), by)


@route("POST", "/api/shots/{id}/cast/{cid}/pick-up")
def _pick_up(s, a, q, b, by):
    return s.pick_up(a["id"], a["cid"], b.get("object_id", ""), int(b.get("f", 0)), b.get("side"),
                     int(b.get("frames") or 8), b.get("carry") is not False, by)


@route("POST", "/api/shots/{id}/cast/{cid}/put-down")
def _put_down(s, a, q, b, by):
    return s.put_down(a["id"], a["cid"], int(b.get("f", 0)), b.get("object_id"), b.get("onto"), b.get("at"),
                      int(b.get("frames") or 8), by)


@route("GET", "/api/assets/{id}/mannequin.png")
def _mannequin(s, a, q, b, by):
    body = json.loads(q["body"]) if q.get("body") else None
    markers = json.loads(q["markers"]) if q.get("markers") else None   # unsaved markers (an empty list shows none)
    w = max(64, min(1536, _int(q, "w", 512)))
    return _png(s.mannequin_preview(a["id"], q.get("view", "front"), q.get("preset", "stand"), (w, round(w * 4 / 3)), body,
                                    markers))


@route("POST", "/api/shots/{id}/stage-plan")
def _stage_plan(s, a, q, b, by):
    return s.stage_plan(a["id"], b.get("environment_id"), by)


@route("POST", "/api/shots/{id}/plan-camera")
def _plan_camera(s, a, q, b, by):
    return s.plan_camera(a["id"], b.get("name") or "", int(b.get("f", 0)), by)


@route("GET", "/api/projects/{id}/scenes")
def _scenes(s, a, q, b, by):
    return s.list_scenes(a["id"])


@route("POST", "/api/projects/{id}/scenes")
def _scene_new(s, a, q, b, by):
    return s.create_scene(a["id"], b.get("name") or "Scene", int(b.get("duration") or 120), by, b.get("source"))


@route("POST", "/api/shots/{id}/to-scene")
def _scene_from_shot(s, a, q, b, by):
    return s.scene_from_shot(a["id"], by)


@route("GET", "/api/scenes/{id}")
def _scene(s, a, q, b, by):
    return s.scene_view(a["id"])


@route("PATCH", "/api/scenes/{id}")
def _scene_patch(s, a, q, b, by):
    return s.update_scene(a["id"], b, by)


@route("POST", "/api/scenes/{id}/cameras")
def _scene_cam(s, a, q, b, by):
    return s.add_camera(a["id"], b.get("name") or "", b.get("copy_from"), by, b.get("pos"), b.get("target"),
                        b.get("fov"), b.get("roll"))


@route("PATCH", "/api/scenes/{id}/cameras/{cid}")
def _scene_cam_patch(s, a, q, b, by):
    return s.update_camera(a["id"], a["cid"], b, by)


@route("PUT", "/api/scenes/{id}/cameras/{cid}/keys")
def _scene_cam_key(s, a, q, b, by):
    return s.set_scene_camera_key(a["id"], a["cid"], int(b.get("f", 0)), b.get("pos"), b.get("target"), b.get("fov"),
                                  b.get("roll"), b.get("ease"), by, b.get("look_at"), b.get("follow"))


@route("DELETE", "/api/scenes/{id}/cameras/{cid}/keys/{f}")
def _scene_cam_key_del(s, a, q, b, by):
    return s.delete_scene_camera_key(a["id"], a["cid"], int(a["f"]), by)


@route("PUT", "/api/scenes/{id}/cuts")
def _scene_cuts(s, a, q, b, by):
    return s.set_cuts(a["id"], b.get("cuts") or [], by)


@route("GET", "/api/actions")
def _actions(s, a, q, b, by):
    return s.recent_actions(float(q.get("since") or 0), q.get("project"), _int(q, "limit", 60))


@route("GET", "/api/shots/{id}/frames")
def _frames(s, a, q, b, by):
    return s.frame_states(a["id"])


@route("POST", "/api/projects/{id}/focus")
def _focus(s, a, q, b, by):
    return s.set_focus(a["id"], b.get("shot_id"), by)


# The previs gate (docs/design.md "Previs"): reading it is open to agents, deciding is the person's alone.
@route("GET", "/api/shots/{id}/previs")
def _previs(s, a, q, b, by):
    return s.previs_state(a["id"])


@route("POST", "/api/shots/{id}/previs")
def _previs_approve(s, a, q, b, by):
    return s.approve_previs(a["id"], by, b.get("signature"))


@route("DELETE", "/api/shots/{id}/previs")
def _previs_revoke(s, a, q, b, by):
    return s.revoke_previs(a["id"], by)


@route("GET", "/api/notes")
def _notes(s, a, q, b, by):
    return s.list_notes(q.get("shot"), q.get("status"))


@route("POST", "/api/notes")
def _note_new(s, a, q, b, by):
    return s.add_note(b.pop("shot_id", ""), b.pop("text", ""), by, **b)


@route("PATCH", "/api/notes/{id}")
def _note_patch(s, a, q, b, by):
    return s.update_note(a["id"], b, by)


@route("POST", "/api/notes/{id}/replies")
def _note_reply(s, a, q, b, by):
    return s.reply_note(a["id"], b.get("text", ""), by, bool(b.get("resolve")))


@route("GET", "/api/agents")
def _agents(s, a, q, b, by):
    return s.list_agents()


@route("POST", "/api/agents/status")
def _agent_status(s, a, q, b, by):
    """Agents announce what they are doing; the interface shows it live."""
    return s.agent_status(by if by != "user" else b.get("agent", "agent"), b.get("state", "working"),
                          b.get("task", ""), kind=b.get("kind"))


@route("POST", "/api/agents/say")
def _agent_say(s, a, q, b, by):
    """A short narration line from an agent ('Posing Bob's reach at frame 12')."""
    return s.bus.publish("agent.said", b.get("message", ""), by, shot_id=b.get("shot_id"), frame=b.get("frame"))


@route("GET", "/api/events/recent")
def _events(s, a, q, b, by):
    return s.bus.since(_int(q, "since", 0), _int(q, "limit", 300))


# Directors (conversation with agents) ------------------------------------------------------------
@route("GET", "/api/directors")
def _directors(s, a, q, b, by):
    return s.directors.list() if s.directors else []


@route("POST", "/api/directors")
def _director_new(s, a, q, b, by):
    return s.directors.create(b.get("backend"), b.get("title", ""), b.get("project_id"), b.get("shot_id"),
                              b.get("workspace"), b.get("asset_id"))


@route("GET", "/api/directors/{id}")
def _director(s, a, q, b, by):
    return s.directors.get(a["id"])


@route("POST", "/api/directors/{id}/message")
def _director_msg(s, a, q, b, by):
    return s.directors.send(a["id"], b.get("text", ""), b.get("context"))


@route("POST", "/api/directors/{id}/stop")
def _director_stop(s, a, q, b, by):
    return s.directors.stop(a["id"])


# Rendering --------------------------------------------------------------------------------------
@route("GET", "/api/shots/{id}/guide.png")
def _guide_png(s, a, q, b, by):
    from . import guide

    shot = s.shot(a["id"])
    size = tuple(int(x) for x in q.get("size", "x".join(map(str, s.settings()["gen_size"]))).split("x"))
    cast = q.get("cast")
    f = _int(q, "f", 0)
    onion = [int(x) for x in q.get("onion", "").split(",") if x != ""]
    window = None
    if q.get("cutout") == "1" and cast:  # exactly the canvas a drawing of this character at f is generated on
        window, size = s.cel_window(shot, s._cast(shot, cast), f, onion)
    img = guide.render_pose_guide(shot, f, size=size, cast_ids=[cast] if cast else None, onion=onion, window=window)
    if q.get("frame_lines") == "1" and window is None:
        _frame_lines(img, shot)
    return _png(img)


def _frame_lines(img, shot):
    """Mark the finished frame (the shot's aspect, cut from the middle of the drawing) on a preview guide.
    Never on images sent to the image model."""
    from PIL import ImageDraw

    W, H = img.size
    aspect = shot["width"] / shot["height"]
    iw = min(W, H * aspect)
    ih = iw / aspect
    x0, y0 = (W - iw) / 2, (H - ih) / 2
    d = ImageDraw.Draw(img)
    for i in range(0, int(iw), 18):  # dashed rectangle
        d.line([(x0 + i, y0), (x0 + min(i + 10, iw), y0)], fill=(230, 160, 0), width=2)
        d.line([(x0 + i, y0 + ih), (x0 + min(i + 10, iw), y0 + ih)], fill=(230, 160, 0), width=2)
    for i in range(0, int(ih), 18):
        d.line([(x0, y0 + i), (x0, y0 + min(i + 10, ih))], fill=(230, 160, 0), width=2)
        d.line([(x0 + iw, y0 + i), (x0 + iw, y0 + min(i + 10, ih))], fill=(230, 160, 0), width=2)


@route("GET", "/api/shots/{id}/layout.png")
def _layout_png(s, a, q, b, by):
    from . import guide

    shot = s.shot(a["id"])
    size = tuple(int(x) for x in q.get("size", "x".join(map(str, s.settings()["gen_size"]))).split("x"))
    return _png(guide.render_layout(shot, _int(q, "f", 0), size=size))


@route("GET", "/api/shots/{id}/frame.png")
def _frame_png(s, a, q, b, by):
    from . import compose

    shot = s.shot(a["id"])
    w = _int(q, "w")
    img = compose.render_frame(s.store, shot, _int(q, "f", 0), mode=q.get("mode", "animatic"),
                               size=(w, round(w * shot["height"] / shot["width"])) if w else None,
                               rig=float(q.get("rig") or 0), candidates=q.get("candidates") in ("1", "true"),
                               look=_look_flag(q.get("look")))
    return _png(img)


def _look_flag(v):
    """The animatic's look asked for by a call: "lit", "plain" or "auto" (None: the studio's setting animatic_look)."""
    from . import lit

    if v in (None, ""):
        return None
    if v not in lit.MODES:
        raise StudioError(f"look is one of {', '.join(lit.MODES)}")
    return v


@route("POST", "/api/shots/{id}/export")
def _export(s, a, q, b, by):
    from . import compose

    shot = s.shot(a["id"])
    task = new_id("exp")
    fmt = b.get("format", "mp4")
    mode = b.get("mode", "final")
    rig_overlay = max(0.0, min(1.0, float(b.get("rig") or 0)))
    look = _look_flag(b.get("look"))
    name = f"{re.sub(r'[^A-Za-z0-9_-]+', '_', shot['name'])}_{task}.{'mp4' if fmt == 'mp4' else 'zip'}"
    out = s.store.root / "exports" / name
    s.exports[task] = {"id": task, "shot_id": shot["id"], "status": "running", "progress": 0, "file": name}
    if fmt == "mp4":  # which sound goes in, and which cues are silent for want of an approved take
        from . import audio as sound
        report = sound.export_report(s.store, [(shot, 0.0)], int(shot["duration"]) / float(shot.get("fps") or 24))
        if report:
            s.exports[task]["audio"] = report

    def run():
        try:
            def progress(done, total):
                s.exports[task]["progress"] = round(done / max(1, total), 3)
                if done % 12 == 0 or done == total:
                    s.bus.publish("export.progress", f"Exporting “{shot['name']}”: {done}/{total} frames", by,
                                  export_id=task, done=done, total=total)
            compose.export(s.store, shot, out, fmt=fmt, mode=mode, progress=progress, rig=rig_overlay, look=look)
            s.exports[task].update(status="done", progress=1.0, url=f"/exports/{name}")
            s.bus.publish("export.done", f"Exported “{shot['name']}” → {name}", by, export_id=task, url=f"/exports/{name}")
        except Exception as e:  # noqa: BLE001
            s.exports[task].update(status="failed", error=str(e))
            s.bus.publish("export.failed", f"Export failed: {e}", by, export_id=task)

    threading.Thread(target=run, daemon=True).start()
    return s.exports[task]


@route("POST", "/api/projects/{id}/export")
def _export_project(s, a, q, b, by):
    from . import compose

    project = s.project(a["id"])
    task = new_id("exp")
    mode = b.get("mode", "final")
    look = _look_flag(b.get("look"))
    name = f"{re.sub(r'[^A-Za-z0-9_-]+', '_', project['name'])}_{task}.mp4"
    out = s.store.root / "exports" / name
    s.exports[task] = {"id": task, "project_id": project["id"], "status": "running", "progress": 0, "file": name}
    from . import audio as sound
    placed, at = [], 0.0
    for sid in project["shots"]:
        sh = scenes.resolve(s.store, s.store.get("shots", sid))
        if sh and int(sh.get("duration") or 0) > 0:
            placed.append((sh, at))
            at += int(sh["duration"]) / float(sh.get("fps") or 24)
    report = sound.export_report(s.store, placed, at)
    if report:
        s.exports[task]["audio"] = report

    def run():
        try:
            def progress(done, total):
                s.exports[task]["progress"] = round(done / max(1, total), 3)
                if done % 24 == 0 or done == total:
                    s.bus.publish("export.progress", f"Exporting “{project['name']}”: {done}/{total} frames", by,
                                  export_id=task, done=done, total=total)
            compose.export_project(s.store, project, out, mode=mode, progress=progress, look=look)
            s.exports[task].update(status="done", progress=1.0, url=f"/exports/{name}")
            s.bus.publish("export.done", f"Exported the whole of “{project['name']}” → {name}", by, export_id=task,
                          url=f"/exports/{name}")
        except Exception as e:  # noqa: BLE001
            s.exports[task].update(status="failed", error=str(e))
            s.bus.publish("export.failed", f"Export failed: {e}", by, export_id=task)

    threading.Thread(target=run, daemon=True).start()
    return s.exports[task]


@route("GET", "/api/exports/{id}")
def _export_status(s, a, q, b, by):
    if a["id"] not in s.exports:
        raise StudioError("unknown export")
    return s.exports[a["id"]]


@route("POST", "/api/assets/{id}/model")
def _asset_model(s, a, q, b, by):
    return s.make_model(a["id"], float(b.get("yaw") or 0), by)


@route("GET", "/api/watch")
def _watch(s, a, q, b, by):
    return {"items": s.previews.feed()}


@route("POST", "/api/watch")
def _watch_post(s, a, q, b, by):
    import base64
    png = base64.b64decode(b["png"]) if b.get("png") else None
    return s.previews.post(b.get("title") or "", b.get("text") or "", png, b.get("shot_id"), b.get("frame"), by)


@route("GET", "/api/shots/{id}/preview")
def _preview(s, a, q, b, by):
    kind = q.get("kind") or "final"
    if q.get("first") and kind == "final":
        s.previews.want(a["id"], first=True)
    return s.previews.get(a["id"], kind)


@route("POST", "/api/blobs")
def _blob_upload(s, a, q, b, by):
    raise StudioError("send raw PNG bytes with Content-Type: image/png")


# The person's edits of a shot's content (cast, poses, cameras, set, layers, sound cues) need a reason (X-Animator-Why);
# requests for drawings, plates, takes and exports carry their own direction text and need none.
EDIT_SUFFIX = re.compile(r"^/api/shots/[^/]+(/cast(/[^/]+(/keys(/[^/]+)?|/preset|/walk|/turn|/jump|/part-layer|/reach"
                         r"|/look|/sit|/stand|/plant|/pick-up|/put-down)?)?"
                         r"|/(camera3d|camera)/keys(/[^/]+)?|/(?:[^/]+)/keys/[^/]+"
                         r"|/objects(/[^/]+(/fit|/keys(/[^/]+)?|/release|/holds/[^/]+)?)?"
                         r"|/layers(/[^/]+(/keys(/[^/]+/[^/]+)?|/clear)?)?|/titles(/[^/]+)?|/depth-order|/lights|/stage-plan|/plan-camera"
                         r"|/drawings/[^/]+/placement"
                         r"|/audio(/[^/]+)?|/to-scene)?$")
# A scene's cameras, their keys and its cuts: the same kind of edit, with the scene's own routes.
SCENE_EDIT = re.compile(r"^/api/scenes/[^/]+(/cuts|/cameras(/[^/]+(/keys(/[^/]+)?)?)?)?$")


# A request to preview a motion changes nothing, so the person is not asked why (the plan is shown; applying it asks).
PREVIEW_PATH = re.compile(r"^/api/shots/[^/]+/cast/[^/]+/(walk|turn|jump|sit|stand)$")


def is_preview(method: str, path: str, raw: bytes) -> bool:
    """Is this a request for the plan of a motion (and nothing else)? It is then answered without asking why."""
    if method != "POST" or not PREVIEW_PATH.match(path):
        return False
    try:
        return _wants_preview(json.loads(raw or b"{}"))
    except (ValueError, AttributeError, StudioError):
        return False


def is_plan_edit(method: str, path: str, raw: bytes) -> bool:
    """Is this a change to nothing but a shot's plan? The plan is the person's own words about what the shot is for (and their
    ticks of its criteria), so they are not asked why."""
    if method != "PATCH" or not re.match(r"^/api/shots/[^/]+$", path):
        return False
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        return False
    return isinstance(body, dict) and set(body) == {"plan"}


def is_edit(method: str, path: str) -> bool:
    if path.startswith("/api/scenes/"):
        return method in ("POST", "PUT", "PATCH", "DELETE") and bool(SCENE_EDIT.match(path))
    if method not in ("POST", "PUT", "PATCH", "DELETE") or not path.startswith("/api/shots/"):
        return False
    if method == "POST" and re.match(r"^/api/shots/[^/]+$", path):
        return False
    return bool(EDIT_SUFFIX.match(path))


class _Png:
    def __init__(self, data: bytes):
        self.data = data


def _png(img) -> _Png:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return _Png(buf.getvalue())


class Handler(BaseHTTPRequestHandler):
    studio: Studio = None
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store" if ctype.startswith("application/json") else "max-age=60")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj):
        self._send(code, json.dumps(obj).encode(), "application/json; charset=utf-8")

    def _dispatch(self, method: str):
        url = urlparse(self.path)
        path = url.path
        q = {k: v[-1] for k, v in parse_qs(url.query).items()}
        by = (self.headers.get("X-Animator-Agent") or "user").strip()[:40] or "user"
        why = unquote(self.headers.get("X-Animator-Why") or "").strip()[:500]
        self.studio.set_why(why)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""   # (read first: a refused request's unread body would be taken
            # for the start of the browser's retry on this keep-alive connection, 501)
            if by == "user" and is_edit(method, path) and not why and not is_preview(method, path, raw) and not is_plan_edit(method, path, raw):
                raise NeedsReason("Say why you are making this change: the director reads every change you make, "
                                  "and the reason tells it what you are after.")
            if method == "GET" and path == "/api/events":
                return self._sse(int(q.get("since", self.studio.bus.seq)))
            if method == "GET" and path.startswith("/blobs/"):
                digest, _dot, ext = path[7:].partition(".")  # <hash>.png for images, <hash>.mp3 / .wav for audio takes
                return self._file(self.studio.store.blob_path(digest, ext or "png"), immutable=True)
            if method == "GET" and path.startswith("/previews/"):
                name = path[10:]
                if "/" in name or name.startswith("."):
                    raise StudioError("bad preview name")
                return self._file(self.studio.store.root / "previews" / name)
            if method == "GET" and path == "/watch":
                return self._static("/watch.html")
            if method == "GET" and path.startswith("/exports/"):
                name = path[9:]
                if "/" in name or name.startswith("."):
                    raise StudioError("bad export name")
                return self._file(self.studio.store.root / "exports" / name)
            if method == "POST" and path == "/api/blobs":
                return self._json(200, {"blob": self.studio.store.put_blob(raw)})
            m = re.match(r"^/api/assets/([^/]+)/views/([^/]+)$", path)
            if method == "PUT" and m:
                return self._json(200, self.studio.import_view(m.group(1), m.group(2), raw, by))
            body = json.loads(raw) if raw else {}
            for meth, regex, fn in ROUTES:
                if meth == method:
                    match = regex.match(path)
                    if match:
                        result = fn(self.studio, match.groupdict(), q, body, by)
                        if isinstance(result, _Png):
                            return self._send(200, result.data, "image/png", {"Cache-Control": "no-store"})
                        return self._json(200, result)
            if method == "GET" and not path.startswith("/api/"):
                return self._static(path)
            self._json(404, {"error": f"no route {method} {path}"})
        except StudioError as e:
            self._json(e.status, {"error": str(e)})
        except (ValueError, KeyError, TypeError) as e:
            self._json(400, {"error": f"bad request: {e}"})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self._json(500, {"error": str(e)})

    def _file(self, path: Path, immutable: bool = False):
        if not path.exists():
            return self._json(404, {"error": "not found"})
        ctype = CONTENT_TYPES.get(path.suffix[1:]) or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        extra = {"Cache-Control": "public, max-age=31536000, immutable"} if immutable else {}
        extra["Accept-Ranges"] = "bytes"
        data = path.read_bytes()
        span = re.match(r"^bytes=(\d*)-(\d*)$", self.headers.get("Range") or "")  # players seek in audio and video
        if span and (span.group(1) or span.group(2)):
            size = len(data)
            first = int(span.group(1)) if span.group(1) else max(0, size - int(span.group(2)))
            last = min(size - 1, int(span.group(2))) if span.group(1) and span.group(2) else size - 1
            if first > last:
                return self._send(416, b"", ctype, {"Content-Range": f"bytes */{size}"})
            return self._send(206, data[first:last + 1], ctype, {**extra, "Content-Range": f"bytes {first}-{last}/{size}"})
        self._send(200, data, ctype, extra)

    def _static(self, path: str):
        rel = path.lstrip("/") or "index.html"
        target = (config.WEB_DIR / rel).resolve()
        if config.WEB_DIR.resolve() not in target.parents and target != config.WEB_DIR.resolve():
            return self._json(404, {"error": "not found"})
        if target.is_dir():
            target = target / "index.html"
        if not target.exists():
            return self._json(404, {"error": "not found"})
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if target.suffix == ".js":
            ctype = "text/javascript"
        self._send(200, target.read_bytes(), ctype, {"Cache-Control": "no-cache"})

    def _sse(self, since: int):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        seq = since
        try:
            while True:
                events = self.studio.bus.wait(seq, timeout=15)
                if not events:
                    self.wfile.write(b": ping\n\n")
                for ev in events:
                    self.wfile.write(f"id: {ev['seq']}\ndata: {json.dumps(ev)}\n\n".encode())
                    seq = ev["seq"]
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_DELETE(self):
        self._dispatch("DELETE")


def build(data_dir: Path | None = None, worker_factory=None, start_engine: bool = True) -> Studio:
    root = Path(data_dir or config.data_dir())
    store = Store(root)
    bus = EventBus(root / "events.jsonl")
    studio = Studio(store, bus)
    if os.environ.get("ANIMATOR_PAUSED") == "1":
        # Development and inspection runs: nothing queued may reach Codex until the person resumes.
        studio.update_settings({"queue_paused": True}, "user")
    from .preview import Previews
    studio.previews = Previews(studio)
    engine = JobEngine(studio, worker_factory)
    try:
        from .director import DirectorManager
        DirectorManager(studio)
    except ImportError:
        pass
    if start_engine:
        engine.start()
    return studio


def serve(host: str = config.HOST, port: int = config.PORT, data_dir=None):
    os.environ["ANIMATOR_URL"] = f"http://{host}:{port}"  # director sessions reach this studio through it
    studio = build(data_dir)
    Handler.studio = studio
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    studio.bus.publish("studio.started", f"Studio open at http://{host}:{port}", "studio")
    print(f"Animator studio: http://{host}:{port}  (data: {studio.store.root})", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        studio.engine.stop()
        if studio.directors:
            studio.directors.shutdown()


from . import server_review  # noqa: E402,F401 - the routes of "Reviewing in the shot" (docs/design.md), registered ahead of the generic job actions
