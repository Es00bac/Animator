"""Shot QA: does every frame show each character where, how big and in what pose the rig says?

Measured per cel layer of a cast member and per frame f (docs/design.md "Shot QA"):

  shown     the drawing exposed at f (x-sheet hold, cycles)
  pose_err  how far the shown drawing's pose is from the rig's pose at f: the rig's joints at the drawing's frame,
            carried to f exactly as the compositor carries the drawing, against the rig's joints at f, over the
            figure's screen height (the largest over head, hands, elbows, feet and knees). A held drawing whose limbs
            the rig has moved on from reads as a slideshow; this is the number that says so.
  scale     the drawn silhouette's height on screen over the mannequin's at f
  jump      the frame-to-frame change of the drawn silhouette's box (center, height) that the rig's motion does not
            explain, over the figure height: a pop in position or size

Nothing here reads a drawing's colours or outline, only its alpha bounding box: a figure that turns from red to blue between two
frames passes. `sequence.py` (docs/design.md "Sequence review") judges a run of frames from the drawn pixels.

`report(store, shot)` summarizes every cast layer; `needed_frames` says where new drawings must go so that the pose
error stays under a bound (auto-timing: ones in fast motion, twos or threes in slower motion, holds when still).
"""

import math

import numpy as np
from PIL import Image

from . import audio, compose, faces, rig, timing

JOINTS = ("head", "face", "l_wrist", "r_wrist", "l_elbow", "r_elbow", "l_ankle", "r_ankle", "l_knee", "r_knee")
# Which points time a split cel (rig.PARTS): the head layer follows the head and where the face points; the body all
# the rest. "face" is a point in front of the face, so turning the head counts as motion.
PART_POINTS = {"head": ("head", "face"), "body": tuple(j for j in JOINTS if j not in ("head", "face"))}


class _Rig:
    """Projected joints and screen box of one cast member, memoized per frame."""

    def __init__(self, shot: dict, member: dict):
        self.shot, self.member = shot, member
        self.W, self.H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
        self.cache = {}

    def at(self, f: float):
        if f not in self.cache:
            cam = rig.camera_at(self.shot, f)
            world = rig.solve(rig.evaluate(self.member.get("keys") or [], f), self.member.get("body"))
            shape = rig.body_shape(self.member.get("body"))
            h, gy, gz = shape["h"], shape["head"][1], shape["head"][2]  # a bigger head puts the face further out
            hr = world["head"]["rot"]
            world = {**world, "face": {"pos": [world["head"]["pos"][i] + 0.07 * h * gy * hr[i][1]
                                               + 0.08 * h * gz * hr[i][2] for i in range(3)]}}
            pts = {}
            for j in JOINTS:
                x, y, z = rig.project(cam, world[j]["pos"], self.W, self.H)
                if x is not None:
                    pts[j] = (x, y)
            box = rig.screen_bounds(self.shot, self.member, f, self.W, self.H)
            self.cache[f] = (pts, box)
        return self.cache[f]


def _carry(shot, layer, member, d, f):
    if not layer.get("carry") or d == f:
        return np.eye(3)
    c = compose.carry_matrix(shot, member, d, f)
    return np.eye(3) if c is None else c


def pose_error(r: _Rig, shot, layer, member, d, f):
    """Largest distance between the rig's joints at d (carried to f) and at f, over the rig's screen height at f (only
    the points of the layer's part for a split cel)."""
    pd, _ = r.at(d)
    pf, box = r.at(f)
    if not box:
        return None
    h = max(1.0, box[3] - box[1])
    C = _carry(shot, layer, member, d, f)
    err = 0.0
    points = PART_POINTS.get(layer.get("part") or "", JOINTS)
    for j, (x, y) in pd.items():
        if j not in pf or j not in points:
            continue
        q = C @ np.array([x, y, 1.0])
        err = max(err, math.hypot(q[0] - pf[j][0], q[1] - pf[j][1]) / h)
    return err


def _alpha_box(store, blob, cache):
    if blob not in cache:
        with Image.open(store.blob_path(blob)) as im:
            a = im.getchannel("A") if "A" in im.getbands() else None
            cache[blob] = (im.size, a.point(lambda v: 255 if v > 128 else 0).getbbox() if a else (0, 0, *im.size))
    return cache[blob]


def _drawn_box(store, shot, layer, member, d, f, blob, placement, cache):
    """The drawn silhouette's box on screen at frame f (placement and carry applied)."""
    (iw, ih), bb = _alpha_box(store, blob, cache)
    if not bb or not placement:
        return None
    x, y, w, h = placement
    sx, sy = w / iw, h / ih
    C = _carry(shot, layer, member, d, f)
    pts = np.array([[x + bb[0] * sx, x + bb[2] * sx, x + bb[2] * sx, x + bb[0] * sx],
                    [y + bb[1] * sy, y + bb[1] * sy, y + bb[3] * sy, y + bb[3] * sy], [1, 1, 1, 1]], float)
    q = C @ pts
    return [float(q[0].min()), float(q[1].min()), float(q[0].max()), float(q[1].max())]


def layer_frames(store, shot: dict, layer: dict, member: dict, drawings: dict | None = None, cache=None):
    """Per-frame measurements for one cast layer: [{f, shown, pose_err, box, rig_box, scale}].
    drawings: {frame: (blob, placement)} to measure (default: the approved drawings of the layer)."""
    cache = {} if cache is None else cache
    if drawings is None:
        _frames, by = compose._drawings(store, shot["id"], layer["id"], None)
        drawings = by
    frames = sorted(drawings)
    r = _Rig(shot, member)
    out = []
    for f in range(int(shot["duration"])):
        d = timing.exposure(frames, f, layer.get("cycle"))
        pf, rbox = r.at(f)
        row = {"f": f, "shown": d, "pose_err": None, "box": None, "rig_box": rbox, "scale": None}
        if d is not None and rbox:
            row["pose_err"] = pose_error(r, shot, layer, member, d, f)
            blob, placement = drawings[d]
            box = _drawn_box(store, shot, layer, member, d, f, blob, placement, cache)
            row["box"] = box
            if box:
                row["scale"] = (box[3] - box[1]) / max(1.0, rbox[3] - rbox[1])
        out.append(row)
    return out


def _on_screen(box, W, H):
    return box and box[2] > 0 and box[0] < W and box[3] > 0 and box[1] < H


def summarize(rows, W, H, pose_bound=0.06, jump_bound=0.05) -> dict:
    """Numbers for a layer: drawings, pose error percentiles, under-drawn frames and runs, scale spread, pops."""
    seen = [r for r in rows if r["pose_err"] is not None and _on_screen(r["rig_box"], W, H)]
    errs = np.array([r["pose_err"] for r in seen]) if seen else np.zeros(0)
    over = [r["f"] for r in seen if r["pose_err"] > pose_bound]
    runs, run = [], []
    for f in over:
        if run and f == run[-1] + 1:
            run.append(f)
        else:
            if run:
                runs.append(run)
            run = [f]
    if run:
        runs.append(run)
    jumps = []
    for a, b in zip(rows, rows[1:]):
        if not (a["box"] and b["box"] and a["rig_box"] and b["rig_box"]) or not _on_screen(b["rig_box"], W, H):
            continue
        h = max(1.0, b["rig_box"][3] - b["rig_box"][1])
        dc = [((b["box"][i] + b["box"][i + 2]) - (a["box"][i] + a["box"][i + 2])) / 2
              - ((b["rig_box"][i] + b["rig_box"][i + 2]) - (a["rig_box"][i] + a["rig_box"][i + 2])) / 2 for i in (0, 1)]
        ha, hb = a["box"][3] - a["box"][1], b["box"][3] - b["box"][1]
        ra, rb = a["rig_box"][3] - a["rig_box"][1], b["rig_box"][3] - b["rig_box"][1]
        dh = (hb / max(1.0, ha)) / (rb / max(1.0, ra)) - 1 if ha > 1 and ra > 1 else 0.0
        jumps.append({"f": b["f"], "move": math.hypot(*dc) / h, "size": dh, "new": a["shown"] != b["shown"]})
    pops = [j for j in jumps if j["move"] > jump_bound or abs(j["size"]) > jump_bound]
    scales = np.array([r["scale"] for r in seen if r["scale"]]) if seen else np.zeros(0)
    shown = sorted({r["shown"] for r in rows if r["shown"] is not None})
    return {
        "drawings": len(shown),
        "frames": len(rows),
        "pose_err_p50": round(float(np.percentile(errs, 50)), 4) if len(errs) else None,
        "pose_err_p95": round(float(np.percentile(errs, 95)), 4) if len(errs) else None,
        "pose_err_max": round(float(errs.max()), 4) if len(errs) else None,
        "under_drawn_frames": len(over),
        "longest_under_drawn": [max(runs, key=len)[0], max(runs, key=len)[-1]] if runs else [],
        "under_drawn_runs": len(runs),
        "scale_median": round(float(np.median(scales)), 3) if len(scales) else None,
        "scale_spread": round(float(np.percentile(scales, 90) - np.percentile(scales, 10)), 3) if len(scales) else None,
        "pops": len(pops),
        "worst_pops": sorted(pops, key=lambda j: -max(j["move"], abs(j["size"])))[:5],
        "missing_frames": len([r for r in rows if r["shown"] is None]),
    }


def report(store, shot: dict, pose_bound=0.06, jump_bound=0.05) -> dict:
    """{layer name: summary} for every cast member's cel layer of a shot."""
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    out, cache = {}, {}
    for member in shot.get("cast") or []:
        layer = next((l for l in shot["layers"] if l["id"] == member.get("layer_id")), None)
        if not layer or not layer.get("visible", True):
            continue
        rows = layer_frames(store, shot, layer, member, cache=cache)
        out[layer["name"]] = summarize(rows, W, H, pose_bound, jump_bound)
        for part in faces.member_layers(shot, member["id"]):   # a split character's mouth and eyes: do the frames show the right ones?
            if part.get("part") in rig.FACE_PARTS and part.get("visible", True):
                out[part["name"]] = faces.report(store, shot, part, member)
    return out


def needed_frames(store, shot: dict, layer: dict, member: dict, bound=0.04, extra=(), every: int | None = None,
                  still: float = 0.004) -> list:
    """Frames where new drawings must go so that the shown drawing never strays more than `bound` (pose error, a
    fraction of the figure height) from the rig, given the approved drawings plus `extra` planned frames. Greedy:
    walking forward from each drawing, the next one goes at the first frame whose error would exceed the bound.
    every: also no drawing is held longer than this many frames while the rig moves at all (pose error above
    `still`): every=2 animates all motion at least on twos. Frames re-exposed by a cycle are left to the cycle.
    Faces count too: where the expression changes (pose keys) or, while the character speaks, the lip-sync mouth
    changes, a drawing goes there even if the body holds still (except on a split body layer, which has no face).
    A face split off onto its own layers (part_layer mouth / eyes) is theirs to redraw: the mouth layer asks for a
    drawing where the mouth shape changes, the eyes layer where the expression changes or at a blink (faces.needed, in
    both: wherever the head layer shows another drawing than the one the part shown was cut from), and the head or
    whole-figure layer then holds through all of that, being redrawn only for the pose and for the head turning past
    FACE_YAW / FACE_PITCH from the drawing shown (the parts stay on the head drawing that holds)."""
    if layer.get("part") in rig.FACE_PARTS:
        return faces.needed(store, shot, layer, member, extra)
    _f, by = compose._drawings(store, shot["id"], layer["id"], None)
    have = set(by) | set(int(x) for x in extra)
    r = _Rig(shot, member)
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    need = []
    cur = None  # the drawing shown at the frame being examined (walking forward)
    face = layer.get("part") != "body"
    keys = member.get("keys") or []
    own = faces.parts_of(shot, member["id"]) & set(rig.FACE_PARTS) if face else set()   # parts with layers of their own
    watch = next(iter(sorted(own)), None)   # (the head turns the same for every part)
    looks = {}

    def attitude(f):
        if f not in looks:
            looks[f] = faces.attitude(shot, member, watch, f)
        return looks[f]

    def face_at(f):
        if not face:
            return None
        pose = rig.evaluate(keys, f)
        return ("" if "eyes" in own else pose.get("expression") or "", None if "mouth" in own else audio.mouth_at(shot, member["id"], f))
    all_frames = list(range(int(shot["duration"]) + 1))
    for f in range(int(shot["duration"])):
        if f in have:
            cur = f
            continue
        if timing.exposure(all_frames, f, layer.get("cycle")) != f:
            continue  # a cycle re-exposes another frame's drawing here
        _pf, box = r.at(f)
        if not _on_screen(box, W, H):
            continue
        if cur is None:
            need.append(f)
            cur = f
            continue
        if face and face_at(f) != face_at(cur):   # a new expression or mouth: the face must be drawn again
            need.append(f)
            cur = f
            continue
        if watch and attitude(f) and attitude(cur) and rig.face_turned(attitude(f), attitude(cur)):
            need.append(f)   # the head has turned past where this drawing stands for it (the parts are cut from it)
            cur = f
            continue
        e = pose_error(r, shot, layer, member, cur, f)
        if e is not None and (e > bound or (every and f - cur >= every and e > still)):
            need.append(f)
            cur = f
    return need
