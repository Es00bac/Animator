"""Sequence review: judging a run of frames together, from the drawn pixels (docs/design.md "Sequence review").

shot_qa (qa.py) compares the mannequin's poses and never reads a drawing: a stable red rectangle and an identical one that
alternates red and blue were the same to it. This module reads the pixels of the drawings a cel layer actually shows over a
range of frames. Each is placed in frame space the way compose.render_frame places it (exposure, cycles, carry, the layer's
transform, the camera move: compose.layer_rgba), at a working size that makes the figure about WORK_HEIGHT pixels tall, and
measured against the rig's own silhouette at the same frames:

  silhouette  between consecutive distinct drawings: how much the outline overlaps (mask IoU) and where its centroid, bottom
              and height move, beyond what the rig's silhouette does between the same two frames -> a *pop*
  palette     the figure's dominant colours (line art left out) between consecutive distinct drawings: one colour swapped for
              another, or the whole range shifting beyond the run's typical change -> *flicker*; against the approved front
              sheet -> *design* drift
  contact     where the rig plants a foot (rig.sole_corners flat on the floor and still for 3+ frames), the lowest drawn pixels
              around that foot against the rig's sole there, relative to the first drawing made for the planting: the foot
              *slips*, in pixels
  scale       the drawn height over the mannequin's projected height across the run: a drawing the wrong size, or a drift
  pose        a drawing's outline against the guide's: it overlaps it much less than the drawings around it overlap theirs
  hold        a drawing held while the rig moves on from the pose it was made for (shot_qa's pose error, from the rig alone)

A figure the frame cuts off, or that something stands in front of (a counter, a pot), is measured by what shows of it: the guide
is laid on the drawing inside the part of the picture that shows (`_fit`, `_occluders`), the same cut for both, so its head,
shoulders and hands are compared. What a check could not look at, and why, is in the answer (`unchecked`) and its summary.

A drawing waiting for review is a *candidate*: shown at its frame, and held over its exposure, as if it were approved
(`drawings_of`, the one place that picks the drawing of a frame; the compositor reads what it puts in the cache), so a drawing is
judged as a frame of its shot, among its neighbours, and `context` gives the strip and the checks the director reads before it
approves one.

`review` returns the flags (frames, kind, severity, a plain sentence, a suggested redraw with a note) and the data the
interface needs; `sheet` draws the contact sheet and `cell` one frame (with an optional mannequin overlay, or a candidate
drawing in place of the one shown). The thresholds are constants below, with the reasons in docs/design.md. Numbers cannot
judge acting, appeal or timing: they find drawings that disagree with each other or with their guide, and the sheet is
there to be looked at.
"""

import colorsys
import hashlib
import json
import math
import threading
from collections import OrderedDict

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import compose, imaging, qa, rig, timing
from .errors import StudioError
from .model import new_layer


class SequenceError(StudioError):
    """A request the review cannot answer (no such layer, a range too long); the message says what to ask instead."""


# What is measured and when it is a fault. Reasons: docs/design.md "Sequence review". Distances are fractions of the figure's
# screen height unless they say otherwise; colour distances are CIE Lab distances (delta E 76).
WORK_HEIGHT = 220          # the figure is measured on a working canvas that makes it about this many pixels tall
MAX_FRAMES = 240           # frames one review covers (the contact sheet: SHEET_FRAMES)
SHEET_FRAMES = 48
POP_SHIFT = 0.05          # centroid or bottom moves this much more than the rig's does between two drawings (shot_qa's bound)
POP_SIZE = 0.05           # height changes this much more than the rig's does
POP_SHAPE = 0.20          # the outline loses this much more overlap (1 - IoU) than the rig's does
POP_SIZE_CUT = 0.08       # ... height changes this much, for a figure cut off (its size is then the area that shows: a rougher measure)
SWAP = 20.0               # a colour with no colour of the other drawing within this distance is gone (or new)
SWAP_WEIGHT = 0.04        # ... if it covers this much of the figure
SHIFT_HARD = 12.0         # mean nearest-colour distance between two drawings that is a flicker on its own
SHIFT_SOFT = 5.0          # ... or this much when it is also RELATIVE times the run's median change
RELATIVE = 4.0
OFF_MODEL = 26.0          # a colour of a drawing this far from every colour of the front sheet is off-model ...
OFF_WEIGHT = 0.06         # ... if it covers this much of the figure
LOST_WEIGHT = 0.25        # a sheet colour that covers this much and is gone from the drawing
SLIP = 0.03               # a planted foot's drawn contact drifts this much from its first planted frame
POSE_IOU = 0.10           # a drawing's outline overlaps the guide's this much less than the run's median drawing does
HOLD_POSE = 0.06          # a held drawing is this far (shot_qa's pose error, of the figure's height) from where the rig has moved on to
SCALE_OFF = 0.08          # a drawing's height over its guide's differs from the run's median by this much
SCALE_TREND = 0.10        # ... or changes this much across the run
SCALE_OFF_CUT = 0.12      # (for a figure that is cut off: its size is the area in view, which a change of pose moves by a few per cent)
SCALE_TREND_CUT = 0.15
PLANT_HEIGHT = 0.01       # every corner of the sole is this close to the floor under it (m): the foot is flat on it ...
PLANT_STILL = 0.015       # ... and its centre moves less than this (m) between frames
PLANT_FRAMES = 3          # for at least this many frames
FLOOR_TOL = 0.05          # a layout block's top this far above the sole is still what the foot stands on (a foot sunk into it)
LEVEL_AROUND = 12         # frames either side whose lowest sole is the floor where no block is under the foot
CONTEXT_AROUND = 3        # frames either side of a drawing under review that `context` shows and judges
CANDIDATE_TYPES = ("key", "inbetween", "edit")   # the jobs whose result is a drawing (an edit: of a part, a colour match, a part taken from another frame)
SEVERITY = ((2.6, "high"), (1.6, "medium"), (1.0, "low"))   # a score (measured / threshold) from here up
THRESHOLDS = {k: v for k, v in dict(pop_shift=POP_SHIFT, pop_size=POP_SIZE, pop_shape=POP_SHAPE, pop_size_cut=POP_SIZE_CUT, colour_swap=SWAP,
                                   colour_shift=SHIFT_HARD, off_model=OFF_MODEL, slip=SLIP, scale_off=SCALE_OFF,
                                   scale_trend=SCALE_TREND, scale_off_cut=SCALE_OFF_CUT, scale_trend_cut=SCALE_TREND_CUT, pose=POSE_IOU,
                                   hold=HOLD_POSE).items()}

LABEL = {"silhouette": "Pop", "palette": "Colour flicker", "contact": "Foot slip", "scale": "Size drift",
         "design": "Off-model colours", "pose": "Pose off the guide", "hold": "Held while the pose moves on", "missing": "No drawing"}
LIMITS = ("These numbers find drawings that disagree with each other or with their guide. They cannot judge acting, appeal "
          "or timing: look at the sheet, and trust your eyes over a flag.")
BACKDROPS = ("shot", "plain")


# Colour --------------------------------------------------------------------------------------------------------------
_XYZ = np.array([[0.4124564, 0.3575761, 0.1804375], [0.2126729, 0.7151522, 0.0721750], [0.0193339, 0.1191920, 0.9503041]])
_WHITE = np.array([0.95047, 1.0, 1.08883])


def lab(rgb) -> np.ndarray:
    """(N, 3) Lab (D65) of (N, 3) sRGB values 0..255."""
    c = np.asarray(rgb, np.float64).reshape(-1, 3) / 255.0
    c = np.where(c > 0.04045, ((c + 0.055) / 1.055) ** 2.4, c / 12.92)
    t = (c @ _XYZ.T) / _WHITE
    f = np.where(t > 216 / 24389, np.cbrt(t), (24389 / 27 * t + 16) / 116)
    return np.stack([116 * f[:, 1] - 16, 500 * (f[:, 0] - f[:, 1]), 200 * (f[:, 1] - f[:, 2])], axis=1)


def colour_name(rgb) -> str:
    """A plain word for a colour: 'red', 'dark blue', 'light gray', 'brown'..."""
    r, g, b = (float(v) / 255 for v in rgb)
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    h *= 360
    if v < 0.18:
        return "black"
    if s < 0.13:
        return "white" if v > 0.88 else "light gray" if v > 0.66 else "gray" if v > 0.34 else "dark gray"
    if 12 <= h < 50 and v < 0.62 and s > 0.28:
        return "brown"
    if 10 <= h < 40 and 0.18 < s < 0.6 and v >= 0.62:
        return "skin tone" if h < 32 else "tan"
    name = ("red" if h < 12 or h >= 345 else "orange" if h < 40 else "yellow" if h < 68 else "green" if h < 165
            else "cyan" if h < 200 else "blue" if h < 255 else "purple" if h < 290 else "pink")
    return ("dark " if v < 0.4 else "light " if s < 0.42 and v > 0.8 else "") + name


def _drop_lines(dark: np.ndarray) -> np.ndarray:
    """The dark pixels that are a fill (hair, a black coat), not a line: they survive an opening three pixels wide."""
    return np.asarray(imaging.solid(Image.fromarray(dark.astype(np.uint8) * 255), 3)) > 128


def palette(img: Image.Image, key_background: bool = False) -> dict | None:
    """The figure's dominant colours: {"colors": [{lab, rgb, w, y}], "n"}, weights adding to 1, y the mean height of the colour
    on the figure (0 top, 1 bottom). Only (nearly) opaque pixels count, and dark line art is left out (a dark pixel that is not
    part of a fill three pixels wide); colours within delta E 10 are one. key_background: the picture has no real alpha, so the
    colour of its border is not the figure."""
    im = img if img.mode == "RGBa" else img.convert("RGBA").convert("RGBa")
    k = max(1, math.ceil(max(im.size) / 192))
    px = np.asarray((im.reduce(k) if k > 1 else im).convert("RGBA"))
    rgb, alpha = px[..., :3].reshape(-1, 3).astype(np.float64), px[..., 3].reshape(-1)
    h, w = px.shape[:2]
    keep = alpha >= 250
    if key_background and keep.all():
        edge = np.concatenate([px[0], px[-1], px[:, 0], px[:, -1]])[:, :3].astype(np.float64)
        bg = lab(np.median(edge, axis=0))[0]
        keep &= np.linalg.norm(lab(rgb) - bg, axis=1) > 12
    L = lab(rgb)
    dark = (L[:, 0] < 38) & keep
    if dark.any():
        keep &= ~(dark & ~_drop_lines(dark.reshape(h, w)).reshape(-1))
    if keep.sum() < 40:
        return None
    L, rgb = L[keep], rgb[keep]
    ys = (np.nonzero(keep)[0] // w).astype(np.float64)
    ys = (ys - ys.min()) / max(1.0, ys.max() - ys.min())
    cells, inverse, counts = np.unique(np.floor(L / 8).astype(int), axis=0, return_inverse=True, return_counts=True)
    inverse = inverse.reshape(-1)
    sums = np.stack([np.bincount(inverse, weights=L[:, i]) for i in range(3)], axis=1)
    rsums = np.stack([np.bincount(inverse, weights=rgb[:, i]) for i in range(3)], axis=1)
    ysum = np.bincount(inverse, weights=ys)
    clusters = []   # leader clustering: the most common cell first, a cell within delta E 10 of a colour joins it
    for i in np.argsort(-counts, kind="stable"):
        c = sums[i] / counts[i]
        for cl in clusters:
            if np.linalg.norm(cl["sum"] / cl["n"] - c) < 10:
                cl["sum"] += sums[i]; cl["rgb"] += rsums[i]; cl["y"] += ysum[i]; cl["n"] += counts[i]
                break
        else:
            clusters.append({"sum": sums[i].copy(), "rgb": rsums[i].copy(), "y": float(ysum[i]), "n": float(counts[i])})
    total = float(keep.sum())
    colors = [{"lab": (c["sum"] / c["n"]).tolist(), "rgb": (c["rgb"] / c["n"]).round().astype(int).tolist(),
               "w": c["n"] / total, "y": c["y"] / c["n"]} for c in clusters if c["n"] / total >= 0.015]
    return {"colors": colors, "n": int(total)} if colors else None


def _nearest(c, others) -> float:
    return min((float(np.linalg.norm(np.subtract(c["lab"], o["lab"]))) for o in others), default=1e9)


def compare(p: dict, q: dict) -> dict:
    """Two palettes: `shift` (the mean distance from a colour to the nearest colour of the other, weighted, both ways),
    `lost` (colours of p that q has nothing like) and `new` (colours of q that p has nothing like), each with its weight."""
    pq = [(c, _nearest(c, q["colors"])) for c in p["colors"]]
    qp = [(c, _nearest(c, p["colors"])) for c in q["colors"]]
    shift = 0.5 * (sum(c["w"] * min(d, 100.0) for c, d in pq) + sum(c["w"] * min(d, 100.0) for c, d in qp))
    return {"shift": shift, "lost": [c for c, d in pq if d > SWAP and c["w"] >= SWAP_WEIGHT],
            "new": [c for c, d in qp if d > SWAP and c["w"] >= SWAP_WEIGHT]}


def _band(y: float) -> str:
    return "head and hair" if y < 0.2 else "upper body" if y < 0.55 else "legs and feet"


# Geometry ------------------------------------------------------------------------------------------------------------
def _capsule(d: ImageDraw.ImageDraw, a, ra: float, b, rb: float):
    d.ellipse([a[0] - ra, a[1] - ra, a[0] + ra, a[1] + ra], fill=255)
    d.ellipse([b[0] - rb, b[1] - rb, b[0] + rb, b[1] + rb], fill=255)
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = math.hypot(dx, dy)
    if n > 1e-6:
        nx, ny = -dy / n, dx / n
        d.polygon([(a[0] + nx * ra, a[1] + ny * ra), (b[0] + nx * rb, b[1] + ny * rb),
                   (b[0] - nx * rb, b[1] - ny * rb), (a[0] - nx * ra, a[1] - ny * ra)], fill=255)


def _raster(prims, size, sc: float = 1.0, ox: float = 0.0, oy: float = 0.0) -> np.ndarray:
    """Shapes (_RigAt.prims) drawn on a canvas of `size` after x -> sc * x + ox, y -> sc * y + oy (radii times sc)."""
    img = Image.new("L", (max(1, int(size[0])), max(1, int(size[1]))), 0)
    d = ImageDraw.Draw(img)
    for q in prims:
        if len(q) == 6:
            _capsule(d, (q[0] * sc + ox, q[1] * sc + oy), q[2] * sc, (q[3] * sc + ox, q[4] * sc + oy), q[5] * sc)
        else:
            cx, cy, rx, ry = q[0] * sc + ox, q[1] * sc + oy, q[2] * sc, q[3] * sc
            d.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=255)
    return np.asarray(img) > 127


class _RigAt:
    """One cast member's rig at one frame, seen through a layer: world solve, camera, and the matrix T that takes shot-frame
    pixels to the working canvas (compose.frame_matrix, the layer's transform and the camera move included)."""

    def __init__(self, shot, member, f, T, part=None):
        self.shot, self.member, self.f, self.T, self.part = shot, member, f, T, part
        self.W, self.H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
        self.cam = rig.camera_at(shot, f)
        self.world = rig.solve(rig.evaluate(member.get("keys") or [], f), member.get("body"))
        self.focal = (self.H / 2) / math.tan(math.radians(self.cam.get("fov", 35)) / 2)
        self.scale = math.sqrt(abs(np.linalg.det(T[:2, :2])))

    def point(self, p):
        """(x, y, depth) of a world point on the working canvas, or None behind the camera."""
        x, y, z = rig.project(self.cam, p, self.W, self.H)
        if x is None:
            return None
        q = self.T @ np.array([x, y, 1.0])
        return float(q[0] / q[2]), float(q[1] / q[2]), z

    def prims(self) -> list:
        """The mannequin's silhouette as shapes on the working canvas (they may run off it): capsules (ax, ay, ra, bx, by, rb), the
        head an ellipse (cx, cy, rx, ry)."""
        out = []
        for b in rig.bones(self.world, self.member.get("body")):
            if not rig.in_part(b, self.part):
                continue
            if b["kind"] == "bone":
                pa, pb = self.point(b["a"]), self.point(b["b"])
                if pa and pb:
                    out.append((pa[0], pa[1], b["radius"] * self.focal / pa[2] * self.scale,
                                pb[0], pb[1], b["radius"] * self.focal / pb[2] * self.scale))
            else:
                c = self.point(b["center"])
                if c:
                    out.append((c[0], c[1], *(r * self.focal / c[2] * self.scale for r in b["radii"][:2])))
        return out

    def mask(self, size) -> np.ndarray:
        """The mannequin's silhouette (bones as capsules, the head an ellipse) on the working canvas."""
        return _raster(self.prims(), size)

    def sole(self, side: str, sole: dict):
        """The foot's sole on the working canvas: (its four corners in world, their projections) or None."""
        world = rig.sole_corners(self.world, side, sole)
        pts = [self.point(p) for p in world]
        return (world, pts) if all(pts) else None


def occluding_layers(shot: dict, layer: dict, f: float) -> list:
    """The layers that can hide `layer` at frame f: above it as the compositor stacks them (compose.plate_order), a picture of
    their own (a cut-out, a holdout of the set, another character's drawing), shown at full strength in the normal way. Effects,
    glows and shadows (other blends, vector shapes) and a head layer of the same character do not hide it."""
    order = compose.plate_order(shot.get("layers") or [], f, shot)
    at = next((i for i, l in enumerate(order) if l.get("id") == layer.get("id")), None)
    out = []
    for up in order[at + 1:] if at is not None else []:
        if (not up.get("visible", True) or (up.get("blend") or "normal") != "normal"
                or up.get("kind") not in ("image", "background", "cel")
                or (up.get("kind") == "cel" and up.get("cast_id") == layer.get("cast_id"))):
            continue
        if float(up.get("opacity", 1.0)) * compose._props(up, f)["opacity"] >= 0.9:
            out.append(up)
    return out


def _occluders(store, shot, layer, f, size, cache):
    """The working-canvas pixels something stands in front of the layer on at frame f (a mask), or None when nothing does."""
    hide = None
    for up in occluding_layers(shot, layer, f):
        got = compose.layer_rgba(store, shot, up, f, size, "final", cache)
        if got is None:
            continue
        a = np.asarray(got[0].getchannel("A")) > 200
        hide = a if hide is None else hide | a
    return hide if hide is not None and hide.any() else None


def _features(mask: np.ndarray):
    ys, xs = np.nonzero(mask)
    if len(xs) < 30:
        return None
    return {"area": int(len(xs)), "x0": int(xs.min()), "x1": int(xs.max()) + 1, "y0": int(ys.min()), "y1": int(ys.max()) + 1,
            "cx": float(xs.mean()), "cy": float(ys.mean())}


def _iou(a: np.ndarray, b: np.ndarray) -> float:
    u = np.logical_or(a, b).sum()
    return float(np.logical_and(a, b).sum() / u) if u else 1.0


def _opened(alpha: np.ndarray, fig_h: float) -> np.ndarray:
    """The silhouette of a drawing: alpha above one half, thin features (strands, cables, streaks) opened away."""
    width = max(3, round(0.012 * fig_h))
    return np.asarray(imaging.solid(Image.fromarray(alpha), width)) > 128


def _contact(mask: np.ndarray, win, band: int):
    """Where the lowest pixels of a mask are inside a window (x0, y0, x1, y1): (mean x of the lowest `band` rows, the bottom
    edge), or None."""
    x0, y0, x1, y1 = win
    sub = mask[y0:y1, x0:x1]
    rows = np.nonzero(sub.any(axis=1))[0]
    if not len(rows):
        return None
    bottom = int(rows[-1])
    ys, xs = np.nonzero(sub[max(0, bottom - band + 1):bottom + 1])
    return float(x0 + xs.mean()), float(y0 + bottom + 1)


def _sole_mask(soles, size) -> np.ndarray:
    """The projected soles (each four corners, heel pair then toe pair) as a mask."""
    img = Image.new("L", size, 0)
    d = ImageDraw.Draw(img)
    for pts in soles:
        d.polygon([(p[0], p[1]) for p in (pts[0], pts[1], pts[3], pts[2])], fill=255)
    return np.asarray(img) > 127


def block_top(obj: dict, x: float, z: float):
    """The height of a layout block's top over the floor point (x, z), or None when that point is not over it: the block as the guide
    draws it, `pos` the middle of its base, `size` [w, h, d], turned about the vertical (a cylinder or sphere: an ellipse)."""
    a = math.radians(obj.get("rot_y") or 0.0)
    wx, wz = x - obj["pos"][0], z - obj["pos"][2]
    lx, lz = math.cos(a) * wx - math.sin(a) * wz, math.sin(a) * wx + math.cos(a) * wz
    hw, hd = max(1e-3, obj["size"][0] / 2), max(1e-3, obj["size"][2] / 2)
    inside = math.hypot(lx / hw, lz / hd) <= 1 if obj.get("shape") in ("cylinder", "sphere") else abs(lx) <= hw and abs(lz) <= hd
    if not inside:
        return None
    up = rig._apply(rig.block_matrix(obj), [0.0, float(obj["size"][1]), 0.0])   # (a block that moves may be tilted)
    return float(obj["pos"][1]) + up[1]


def floor_under(shot: dict, f: float, corners, level: float) -> float:
    """The height of the floor under a foot at frame f (its sole's four corners, world): the top of the highest layout block under the
    middle of the sole that the sole is on or above (within FLOOR_TOL: a roof, a stage, a step), or `level`, where the character's soles
    come down to around f (a floor with no block for it), whichever is higher. A block held by someone is no floor."""
    x, z = sum(p[0] for p in corners) / 4, sum(p[2] for p in corners) / 4
    sole = min(p[1] for p in corners)
    best = level
    for o in rig.objects_at(shot, f):
        if o.get("held") or not o.get("size") or not o.get("pos"):
            continue
        top = block_top(o, x, z)
        if top is not None and best < top <= sole + FLOOR_TOL:
            best = top
    return best


def _runs(flags, min_len: int):
    """[(first, last)] of the runs of True in a list, at least min_len long."""
    out, start = [], None
    for i, v in enumerate(list(flags) + [False]):
        if v and start is None:
            start = i
        elif not v and start is not None:
            if i - start >= min_len:
                out.append((start, i - 1))
            start = None
    return out


# Drawings in a layer -------------------------------------------------------------------------------------------------
def cel_layers(shot: dict, layer_id: str | None = None) -> list:
    """The cel layers a review looks at: the one asked for, else every visible cel layer of a cast member."""
    layers = shot.get("layers") or []
    if layer_id:
        layer = next((l for l in layers if l["id"] == layer_id), None)
        if layer is None:
            raise SequenceError(f"no layer {layer_id} in this shot (shot_get lists its layers)")
        if layer.get("kind") != "cel" or not layer.get("cast_id"):
            raise SequenceError(f"“{layer['name']}” is not a character's drawing (cel) layer; only those have drawings to review")
        return [layer]
    found = [l for l in layers if l.get("kind") == "cel" and l.get("cast_id") and l.get("visible", True)]
    if not found:
        raise SequenceError("this shot has no character drawing layers to review")
    if len(found) > 4:
        raise SequenceError("this shot has more than four character layers: name one with layer_id")
    return found


def _member(shot: dict, layer: dict) -> dict:
    m = next((c for c in shot.get("cast") or [] if c["id"] == layer.get("cast_id")), None)
    if m is None:
        raise SequenceError(f"the cast member of “{layer['name']}” is gone")
    return m


def _who(member: dict, layer: dict) -> str:
    return member["name"] + ("’s head" if layer.get("part") == "head" else "")


_SEEN: set = set()      # blobs known to be on disk: they are content-addressed and never change, so ask once
_GROUND: dict = {}      # {studio root: the blob of the plain ground}


def drawings_of(store, shot_id: str, layer_id: str, cache: dict | None = None, candidates=()):
    """(sorted frames, {frame: (blob, placement)}) of a layer's drawings that have approved pixels, as compose._drawings has
    it, but a blob is looked for on disk only the first time (a picture request is many frames of one layer). With a cache dict
    the answer is put where compose reads it, so everything drawn with that cache sees the same drawings. `candidates` (see
    candidate_jobs) are drawings waiting for review: each stands at its frame as if it were approved, in place of the drawing there
    (if any), so it is exposed over the frames after it like any drawing: this is the one place that choice is made."""
    key = ("drawings", shot_id, layer_id)
    if cache is not None and key in cache:
        return cache[key]
    by_frame = {}
    for d in store.list("drawings", shot_id=shot_id, layer_id=layer_id):   # oldest first: the newest wins
        blob = d.get("blob")
        if blob and ((str(store.root), blob) in _SEEN or (store.has_blob(blob) and not _SEEN.add((str(store.root), blob)))):
            by_frame[int(d["frame"])] = (blob, d.get("placement"))
    for c in candidates:
        if c["layer_id"] == layer_id:
            by_frame[int(c["frame"])] = (c["blob"], c["placement"])
    out = (sorted(by_frame), by_frame)
    if cache is not None:
        cache[key] = out
    return out


def candidate_jobs(store, shot_id: str, ids=None) -> list:
    """The drawings waiting for review in a shot (key, in-between and edit jobs in `review` that have a picture), as candidates:
    [{job_id, type, title, layer_id, frame, blob, placement, created}] by layer and frame, the newest of a frame last (it is the one
    that shows). ids: job ids to take (each must be one such job of this shot, else it is refused in words), or None / "all" for
    every one."""
    def one(j):
        shot = store.get("shots", shot_id) or {}
        place = compose.job_placement(j, shot.get("width", 1920), shot.get("height", 1080))   # (where Studio.approve puts it)
        if not place and j["type"] == "edit":   # (an edit is placed as the drawing it edits was: Studio._approve_edit)
            doc = store.get("drawings", j["drawing_id"]) if j.get("drawing_id") else None
            place = ((j.get("request") or {}).get("base") or {}).get("placement") or (doc or {}).get("placement")
        return {"job_id": j["id"], "type": j["type"], "title": j.get("title") or j["id"], "layer_id": j["layer_id"], "frame": int(j["frame"]),
                "blob": j["result"]["blob"], "placement": place, "created": j.get("created", 0)}

    def waiting(j):
        return (j.get("shot_id") == shot_id and j.get("type") in CANDIDATE_TYPES and j.get("status") == "review"
                and j.get("layer_id") and j.get("frame") is not None and (j.get("result") or {}).get("blob")
                and store.has_blob(j["result"]["blob"]))
    if ids in (None, "all", "review"):
        out = [one(j) for j in store.list("jobs", shot_id=shot_id) if waiting(j)]
    else:
        out = []
        for jid in ids:
            j = store.get("jobs", jid)
            if j is None:
                raise SequenceError(f"no job {jid}")
            if j.get("shot_id") != shot_id or j.get("type") not in CANDIDATE_TYPES:
                raise SequenceError(f"{jid} is not a key drawing, in-between or edit of this shot")
            if j.get("status") != "review":
                raise SequenceError(f"{jid} is not waiting for review ({j.get('status')}): it is not a candidate")
            if not waiting(j):
                raise SequenceError(f"{jid} has no picture to look at yet")
            out.append(one(j))
    return sorted(out, key=lambda c: (c["layer_id"], c["frame"], c["created"], c["job_id"]))


def shown(store, shot: dict, layer: dict, start: int, end: int, cache: dict | None = None, candidates=()) -> list:
    """The drawing a cel layer shows at each frame start..end, as compose.render_frame decides it (the latest approved drawing
    at or before the frame, a cycle re-exposing others): [{f, shown, held, cycle, blob, placement}], shown None before the
    first drawing. A row that shows a candidate says which job's (`candidate`)."""
    frames, by = drawings_of(store, shot["id"], layer["id"], cache, candidates)
    mine = {int(c["frame"]): c for c in candidates if c["layer_id"] == layer["id"]}
    plain = layer.get("cycle")
    out = []
    for f in range(start, end + 1):
        d = timing.exposure(frames, f, plain)
        row = {"f": f, "shown": d, "held": d is not None and d != f,
               "cycle": d is not None and d != timing.exposure(frames, f, None)}
        if d is not None:
            row["blob"], row["placement"] = by[d]
            if d in mine and mine[d]["blob"] == row["blob"]:
                row["candidate"] = mine[d]["job_id"]
        out.append(row)
    return out


def _grouped(items: list, gap: int = 1) -> list:
    """Sorted frame numbers in lists where neighbours are within `gap` frames."""
    out = []
    for f in sorted(set(items)):
        if out and f - out[-1][-1] <= gap:
            out[-1].append(f)
        else:
            out.append([f])
    return out


# The review ----------------------------------------------------------------------------------------------------------
def _scale(shot, member, layer, start, end) -> float:
    """The working scale (working pixels per frame pixel): the figure's median screen height maps to WORK_HEIGHT."""
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    fs = sorted({start + round(i * (end - start) / 4) for i in range(5)})
    hs = []
    for f in fs:
        box = rig.screen_bounds(shot, member, f, W, H, layer.get("part"))
        if box:
            hs.append(box[3] - box[1])
    h = float(np.median(hs)) if hs else H / 2
    return min(0.75, max(0.25, WORK_HEIGHT / max(h, 1.0)))


def _measure(store, shot, layer, member, rows, k, cache):
    """Add to each row of `shown` its mask and the rig's at the working size: m (drawn silhouette), g (the rig's), and the
    features of both; also T, the matrix from shot-frame pixels to the working canvas."""
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    size = (max(8, round(W * k)), max(8, round(H * k)))
    out = {"size": size, "k": k}
    part = layer.get("part")
    for r in rows:
        T = compose.frame_matrix(shot, layer, r["f"], size)
        at = _RigAt(shot, member, r["f"], T, part)
        r["rig"], r["g"] = at, at.mask(size)
        r["gf"] = _features(r["g"])
        r["m"] = r["mf"] = None
        if r["shown"] is None:
            continue
        got = compose.layer_rgba(store, shot, layer, r["f"], size, "final", cache)
        if got is None:
            continue
        alpha = np.asarray(got[0].getchannel("A"))
        fig_h = (r["gf"]["y1"] - r["gf"]["y0"]) if r["gf"] else WORK_HEIGHT
        r["m"] = _opened(alpha, fig_h)
        r["mf"] = _features(r["m"])
    return out


def _on_screen(feat, size) -> bool:
    return bool(feat) and feat["x0"] > 1 and feat["y0"] > 1 and feat["x1"] < size[0] - 1 and feat["y1"] < size[1] - 1


def _runs_of_drawings(rows: list) -> list:
    """[{d, f0, f1, blob, i0, i1}] consecutive frames that show the same drawing."""
    runs = []
    for i, r in enumerate(rows):
        if r["shown"] is None:
            continue
        if runs and runs[-1]["d"] == r["shown"] and runs[-1]["i1"] == i - 1 and runs[-1]["blob"] == r["blob"]:
            runs[-1].update(f1=r["f"], i1=i)
        else:
            runs.append({"d": r["shown"], "f0": r["f"], "f1": r["f"], "blob": r["blob"], "i0": i, "i1": i})
    return runs


def _sev(score: float) -> str:
    return next((name for lo, name in SEVERITY if score >= lo), "low")


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%" if abs(x) >= 0.1 else f"{x * 100:.1f}%"


def _mean_lab(p: dict) -> np.ndarray:
    return np.sum([np.array(c["lab"]) * c["w"] for c in p["colors"]], axis=0)


def _how(p: dict, q: dict) -> str:
    """In a word, how palette q looks next to p when no one colour was swapped for another."""
    a, b = _mean_lab(p), _mean_lab(q)
    dl, dc = b[0] - a[0], math.hypot(b[1], b[2]) - math.hypot(a[1], a[2])
    if abs(dl) >= max(6.0, abs(dc)):
        return "lighter" if dl > 0 else "darker"
    return ("more colourful" if dc > 0 else "greyer") if abs(dc) >= 6.0 else "tinted another way"


def _shift(mask: np.ndarray, dx: int, dy: int) -> np.ndarray:
    out = np.zeros_like(mask)
    h, w = mask.shape
    x0, x1, y0, y1 = max(0, dx), min(w, w + dx), max(0, dy), min(h, h + dy)
    if x1 > x0 and y1 > y0:
        out[y0:y1, x0:x1] = mask[y0 - dy:y1 - dy, x0 - dx:x1 - dx]
    return out


def _aligned_iou(a: np.ndarray, fa: dict, b: np.ndarray, fb: dict) -> float:
    """The overlap of two outlines once their centroids coincide: how much the shape changed, not where it went."""
    return _iou(a, _shift(b, round(fa["cx"] - fb["cx"]), round(fa["cy"] - fb["cy"])))


def _shape_iou(a: np.ndarray, fa: dict, b: np.ndarray, fb: dict) -> float:
    """The overlap of two outlines once the first is brought to the height of the second and their centroids coincide: the shape
    alone, not the size or the place (the other checks have those)."""
    ha, hb = fa["y1"] - fa["y0"], fb["y1"] - fb["y0"]
    if ha < 2 or hb < 2:
        return 0.0
    r = hb / ha
    crop = a[fa["y0"]:fa["y1"], fa["x0"]:fa["x1"]]
    w, h = max(1, round(crop.shape[1] * r)), max(1, round(crop.shape[0] * r))
    pic = np.asarray(Image.fromarray(crop.astype(np.uint8) * 255).resize((w, h), Image.BILINEAR)) > 127
    ox, oy = round(fb["cx"] - (fa["cx"] - fa["x0"]) * r), round(fb["cy"] - (fa["cy"] - fa["y0"]) * r)
    out = np.zeros_like(b)
    x0, y0, x1, y1 = max(0, ox), max(0, oy), min(b.shape[1], ox + w), min(b.shape[0], oy + h)
    if x1 > x0 and y1 > y0:
        out[y0:y1, x0:x1] = pic[y0 - oy:y1 - oy, x0 - ox:x1 - ox]
    return _iou(out, b)


FIT_SCALE = (0.55, 1.8)    # how much bigger or smaller than its guide a drawing can be and still be laid on it
FIT_REACH = 0.5           # how far (of the picture) it can lie from its guide
SEEN_MIN = 0.05           # at least this much of the guide's silhouette must be in view (the picture, less what stands in front)
LIE_MIN = 0.25            # a drawing that overlaps its guide less than this, as it stands, is not measured for its size and place


def _rig_area(prims) -> float:
    """The area of the guide's whole silhouette (shapes on the working canvas), wherever it runs to, in working pixels."""
    xs, ys = [], []
    for q in prims:
        if len(q) == 6:
            xs += [q[0] - q[2], q[0] + q[2], q[3] - q[5], q[3] + q[5]]
            ys += [q[1] - q[2], q[1] + q[2], q[4] - q[5], q[4] + q[5]]
        else:
            xs += [q[0] - q[2], q[0] + q[2]]
            ys += [q[1] - q[3], q[1] + q[3]]
    if not xs:
        return 1.0
    x0, y0 = min(xs), min(ys)
    w, h = max(xs) - x0 + 3, max(ys) - y0 + 3
    sc = min(1.0, 1500.0 / max(w, h))
    return max(1.0, float(_raster(prims, (int(w * sc) + 1, int(h * sc) + 1), sc, (1 - x0) * sc, (1 - y0) * sc).sum()) / (sc * sc))


def _peak(y0: float, y1: float, y2: float) -> float:
    """Where, in steps from the middle point, the parabola through three equally spaced samples peaks (within half a step)."""
    d = y0 - 2 * y1 + y2
    return 0.0 if d >= -1e-9 else max(-0.5, min(0.5, 0.5 * (y0 - y2) / d))


def _fit(prims, anchor, M: np.ndarray, V: np.ndarray | None):
    """Lay the mannequin's silhouette on what is drawn, inside the part of the picture that shows. The guide (shapes on the working
    canvas, `prims`) is scaled about `anchor` and moved, as the drawing sits against it; M is the drawn silhouette, V the pixels
    that are in view (the picture less what stands in front of it; None: all). Overlap is counted in view only, so a figure the frame
    or a counter cuts off is compared by what is seen of it: the head, the shoulders, the hands. Returns {s (the drawing's size over
    its guide's), tx, ty (where the anchor is, working pixels), iou, seen (the part of the guide in view)} or None."""
    h, w = M.shape
    q = max(1, round(max(w, h) / 170))
    qh, qw = -(-h // q), -(-w // q)
    Mq = np.asarray(Image.fromarray(M.astype(np.uint8) * 255).reduce(q)) > 127 if q > 1 else M
    Vq = (np.asarray(Image.fromarray(V.astype(np.uint8) * 255).reduce(q)) > 127 if q > 1 else V) if V is not None \
        else np.ones((qh, qw), bool)
    nM = int(Mq.sum())
    if nM < 12:
        return None
    rx, ry = int(FIT_REACH * qw), int(FIT_REACH * qh)
    BW, BH = qw + 2 * rx, qh + 2 * ry
    shape = (BH + qh, BW + qw)

    def put(a):
        out = np.zeros((BH, BW), np.float32)
        hh, ww = min(qh, a.shape[0]), min(qw, a.shape[1])
        out[ry:ry + hh, rx:rx + ww] = a[:hh, :ww]
        return out
    FM, FV = np.fft.rfft2(put(Mq), shape), np.fft.rfft2(put(Vq), shape)
    ax, ay = anchor
    iy = np.arange(shape[0])
    ix = np.arange(shape[1])
    ty = np.where(iy < shape[0] // 2, iy, iy - shape[0])
    tx = np.where(ix < shape[1] // 2, ix, ix - shape[1])
    inside = (np.abs(ty)[:, None] <= ry) & (np.abs(tx)[None, :] <= rx)

    def at(sc):
        g = _raster(prims, (BW, BH), sc / q, rx + (ax - sc * ax) / q, ry + (ay - sc * ay) / q)
        FG = np.conj(np.fft.rfft2(g.astype(np.float32), shape))
        cm = np.fft.irfft2(FG * FM, shape)
        cv = np.fft.irfft2(FG * FV, shape)
        iou = np.where(inside, cm / np.maximum(cv + nM - cm, 1.0), -1.0)
        k = int(np.argmax(iou))
        return float(iou.flat[k]), np.unravel_index(k, iou.shape), iou, cv

    lo, hi = FIT_SCALE
    coarse = [float(x) for x in np.exp(np.linspace(math.log(lo), math.log(hi), 13))]
    best = max((at(sc) + (sc,) for sc in coarse), key=lambda t: t[0])
    step = (hi / lo) ** (1 / 12)
    fine = [best[4] * step ** (j / 3) for j in range(-3, 4) if j]
    runs = [best] + [at(sc) + (sc,) for sc in fine if lo <= sc <= hi]
    runs.sort(key=lambda t: t[4])
    k = max(range(len(runs)), key=lambda i: runs[i][0])
    iou, (ky, kx), surf, cv, sc = runs[k]
    if 0 < k < len(runs) - 1:   # between its neighbours: where the overlap peaks, to a fraction of a step
        a, b, c = runs[k - 1], runs[k], runs[k + 1]
        sc = b[4] * math.exp(_peak(a[0], b[0], c[0]) * 0.5 * (math.log(c[4]) - math.log(a[4])))
    dy = _peak(surf[ky - 1, kx], surf[ky, kx], surf[ky + 1, kx]) if 0 < ky < shape[0] - 1 and surf[ky - 1, kx] > -1 and surf[ky + 1, kx] > -1 else 0.0
    dx = _peak(surf[ky, kx - 1], surf[ky, kx], surf[ky, kx + 1]) if 0 < kx < shape[1] - 1 and surf[ky, kx - 1] > -1 and surf[ky, kx + 1] > -1 else 0.0
    full = _raster(prims, (BW * 3, BH * 3), sc / q, BW + (ax - sc * ax) / q, BH + (ay - sc * ay) / q)
    area = max(1.0, float(full.sum()))
    seen = float(cv[ky, kx]) / area
    return {"s": float(sc), "tx": float((tx[kx] + dx) * q), "ty": float((ty[ky] + dy) * q), "iou": float(iou), "seen": min(1.0, seen)}


class _Review:
    """Everything one review works out for one cel layer; `flags` is what it found."""

    def __init__(self, store, shot, layer, rows, cache, sheet, drawings, size, k):
        self.store, self.shot, self.layer, self.rows, self.cache = store, shot, layer, rows, cache
        self.member = _member(shot, layer)
        self.who = _who(self.member, layer)
        self.name = self.member["name"]
        self.sheet, self.drawings, self.size, self.k = sheet, drawings, size, k
        self.runs = _runs_of_drawings(rows)
        for i, r in enumerate(rows):
            r["i"] = i
        self.by_f = {r["f"]: r["i"] for r in rows}
        self.flags = []
        self.overlap = {}   # {drawing frame: how well its outline lies on the guide's} (pose)
        self.checked = {"pairs": 0, "plants": 0, "sheet": bool(sheet), "poses": 0, "sizes": 0}   # what the checks had to look at
        self.fitting = False   # measured by what shows of the figure (see prepare)
        self._hide, self._look, self._fits, self.why, self._stray = {}, {}, {}, {}, {}
        self._qrig = None
        self.skipped = {}      # {(check, reason): {frames}}: what a check could not look at, and why

    # -- helpers ----------------------------------------------------------------------------------------------------
    def job_of(self, d):
        """The job whose approval made the drawing at frame d (a redraw of it keeps its place), or None."""
        return (self.drawings.get(d) or {}).get("job_id")

    def pending_of(self, d):
        """{job_id, status} of an attempt at the drawing at frame d that is already waiting, queued, running or in review."""
        return (self.drawings.get(d) or {}).get("pending")

    def under_review(self, d):
        """Whether the drawing at frame d is a candidate: waiting for review, judged as if approved."""
        return bool((self.drawings.get(d) or {}).get("candidate"))

    def palette_of(self, blob):
        key = ("palette", blob)
        if key not in self.cache:
            img = compose._blob_image(self.store, blob)
            self.cache[key] = palette(img) if img is not None else None
        return self.cache[key]

    def flag(self, kind, frames, score, text, note, frame, draw_frame=None, numbers=None, also=(), do="redraw", between=None):
        """Record a fault. frames [first, last] are the frames to look at, `frame` the one to jump to; the action is to redraw
        the drawing at `draw_frame` (its own frame number) with `note`, or to draw (do="draw") a new one there."""
        d = draw_frame if draw_frame is not None else frame
        self.flags.append({
            "kind": kind, "label": LABEL[kind], "severity": _sev(score), "score": round(float(score), 2),
            "layer_id": self.layer["id"], "layer": self.layer["name"], "cast": self.name,
            "frames": [int(frames[0]), int(frames[-1])], "frame": int(frame), "text": text,
            "action": {"do": do, "frame": int(d), "also": sorted({int(x) for x in also if x != d}), "layer_id": self.layer["id"],
                       "job_id": self.job_of(d) if do == "redraw" else None, "pending": self.pending_of(d),
                       "under_review": do == "redraw" and self.under_review(d), "between": list(between) if between else None,
                       "note": note},
            "numbers": numbers or {}})

    # -- how the figure is measured: all of it, or what shows of it -----------------------------------------------------------------
    def hidden(self, i):
        """The working-canvas pixels something stands in front of the layer on at row i (a mask), or None."""
        if i not in self._hide:
            self._hide[i] = _occluders(self.store, self.shot, self.layer, self.rows[i]["f"], self.size, self.cache)
        return self._hide[i]

    def visible(self, i):
        """The pixels of row i the layer is seen in: the picture, less what stands in front of it (None: all of it)."""
        hide = self.hidden(i)
        return None if hide is None else ~hide

    def prepare(self):
        """A figure all in the picture is judged by its whole outline. One that runs off the frame, or that something stands in
        front of (a counter, a pot), is judged by what shows of it: the drawing and its guide are cut the same way (`look`), so the
        head, the shoulders and the hands are compared and what is out of sight is not; the pose by laying the guide on the
        drawing in the part that shows (`fit`)."""
        self.fitting = False
        for i, row in enumerate(self.rows):
            if row["m"] is None:
                continue
            hide = self.hidden(i)
            if (not (_on_screen(row["mf"], self.size) and _on_screen(row["gf"], self.size))
                    or (hide is not None and ((row["g"] & hide).any() or (row["m"] & hide).any()))):
                self.fitting = True
                break

    def look(self, i):
        """What shows of the figure at row i, the drawing and its guide cut the same way (by the frame, and by what stands in front):
        {fm, fg (the features of the two silhouettes in view), h (the height of the guide's), ratio (how big the drawing is next to its
        guide: the square root of the areas, which a cut that is the same for both leaves alone), o (where it sits against it: the
        centroids, as fractions of h), seen (the part of the guide in view), iou (how they overlap as they stand)}, or None, and then
        `why[i]` says why not."""
        if i in self._look:
            return self._look[i]
        row, out, why = self.rows[i], None, None
        V = self.visible(i)
        g, m = row["g"], row["m"]
        gv = g if V is None else g & V
        mv = None if m is None else (m if V is None else m & V)
        fg = _features(gv)
        fm = None if mv is None else _features(mv)
        if m is None:
            why = f"no drawing of {self.who} shows there"
        elif fg is None:
            why = f"{self.who} is out of the picture, or hidden by what stands in front"
        elif fm is None:
            why = f"none of the drawing of {self.who} shows in the picture"
        else:
            seen = fg["area"] / _rig_area(row["rig"].prims())
            if seen < SEEN_MIN:
                why = (f"only {seen * 100:.0f}% of {self.who} is in the picture (the frame and what stands in front cut it off): "
                       f"too little to compare with the guide")
            else:
                h = float(fg["y1"] - fg["y0"])
                out = {"fm": fm, "fg": fg, "h": h, "seen": seen, "iou": _iou(mv, gv), "ratio": math.sqrt(fm["area"] / fg["area"]),
                       "o": ((fm["cx"] - fg["cx"]) / h, (fm["cy"] - fg["cy"]) / h)}
        if out is None:
            self.why[i] = why
        self._look[i] = out
        return out

    def fit(self, i):
        """The guide laid on the drawing at row i, in the part that shows, at the size and place that overlap best: {s, tx, ty, iou},
        or None. Its overlap is how well the pose follows the guide, whatever the size and the place."""
        if i in self._fits:
            return self._fits[i]
        v, out = self.look(i), None
        if v is not None:
            row, V = self.rows[i], self.visible(i)
            out = _fit(row["rig"].prims(), (v["fg"]["cx"], v["fg"]["cy"]), row["m"] if V is None else row["m"] & V, V)
            if out is None:
                self.why[i] = f"too little of the drawing of {self.who} shows in the picture to lay the guide on it"
        self._fits[i] = out
        return out

    def skip(self, check, i, why=None):
        """Note that `check` could not look at the frame of row i, and why (said in the answer: nothing is skipped silently)."""
        reason = why or self.why.get(i) or "it could not be measured there"
        self.skipped.setdefault((check, reason), set()).add(self.rows[i]["f"])

    def skip_all(self, check, reason):
        self.skipped.setdefault((check, reason), set()).update(r["f"] for r in self.rows)

    def moved(self, row, d) -> bool:
        """Whether the rig has moved on, at the frame of `row`, from the pose the drawing of frame d was made for (shot_qa's pose
        error, half its limit or more): only then can a held drawing be said to have been left behind by it."""
        if self._qrig is None:
            self._qrig = qa._Rig(self.shot, self.member)
        e = qa.pose_error(self._qrig, self.shot, self.layer, self.member, d, row["f"])
        return e is not None and e >= HOLD_POSE / 2

    def stat(self, row):
        """Where the drawing sits against its guide, as fractions of the figure's height, (x, y) and how big it is next to it:
        {o, ratio}, each None when it cannot be told."""
        if self.fitting:
            v = self.look(row["i"])
            if not v or v["iou"] < LIE_MIN:
                return {"o": None, "ratio": None}
            return {"o": v["o"], "ratio": v["ratio"]}
        m, g = row["mf"], row["gf"]
        ratio = (m["y1"] - m["y0"]) / max(1.0, g["y1"] - g["y0"]) if m and g and _on_screen(g, self.size) else None
        return {"o": self.offset(row), "ratio": ratio}

    def offset(self, row):
        """Where the drawn silhouette sits against the rig's at a frame, as fractions of the figure's height: (x, bottom)."""
        if self.fitting:
            return self.stat(row)["o"]
        m, g = row["mf"], row["gf"]
        if not (m and g and _on_screen(g, self.size) and _on_screen(m, self.size)):
            return None
        h = max(1.0, g["y1"] - g["y0"])
        return ((m["cx"] - g["cx"]) / h, (m["y1"] - g["y1"]) / h)

    def outlines(self, ra, rb):
        """The drawn outline of row rb against that of row ra, and the guide's against the guide's, each once the two are lined up by
        their centroids (a figure that is cut off: what shows in both rows): (drawn overlap, guide's overlap) and the features of
        the four silhouettes, or None."""
        if self.fitting:
            Va, Vb = self.visible(ra["i"]), self.visible(rb["i"])
            V = Va if Vb is None else Vb if Va is None else Va & Vb   # what shows in both
            ma, mb, ga, gb = ((ra["m"], rb["m"], ra["g"], rb["g"]) if V is None
                              else (ra["m"] & V, rb["m"] & V, ra["g"] & V, rb["g"] & V))
            fa, fb, fga, fgb = _features(ma), _features(mb), _features(ga), _features(gb)
        else:
            ma, mb, ga, gb, fa, fb, fga, fgb = ra["m"], rb["m"], ra["g"], rb["g"], ra["mf"], rb["mf"], ra["gf"], rb["gf"]
        if ma is None or mb is None or not (fa and fb and fga and fgb):
            return None
        return _aligned_iou(ma, fa, mb, fb), _aligned_iou(ga, fga, gb, fgb), (fa, fb, fga, fgb)

    def stray_shape(self, i):
        """How much less the drawing of run i looks like the drawings near it than their guides look like each other (the median
        over its neighbours; the higher, the odder), or None when there are fewer than two to compare it with."""
        if i not in self._stray:
            def rep(r):
                part = self.rows[r["i0"]:r["i1"] + 1]
                return next((x for x in part if x["shown"] == x["f"]), part[0])
            mine, loss = rep(self.runs[i]), []
            for j in range(max(0, i - 4), min(len(self.runs), i + 5)):
                got = self.outlines(mine, rep(self.runs[j])) if j != i else None
                if got:
                    loss.append((1 - got[0]) - (1 - got[1]))
            self._stray[i] = float(np.median(loss)) if len(loss) >= 2 else None
        return self._stray[i]

    def pair(self, ra, rb):
        """How the figure changes from row ra to the row after it, rb, beyond what its guide does, as fractions of its height:
        {ux, uy, ub (its place), size_c (its size), iou, rig_iou (its outline against the guide's), h}, or None."""
        if self.fitting:
            va, vb = self.look(ra["i"]), self.look(rb["i"])
            if not va or not vb:
                self.skip("pop", rb["i"] if not vb else ra["i"])
                return None
            low = min((va, vb), key=lambda v: v["iou"])
            if low["iou"] < LIE_MIN:
                self.skip("pop", rb["i"], f"{self.who} does not lie on its guide closely enough (overlap {low['iou'] * 100:.0f}% of "
                                          f"what shows) to tell how far it jumps")
                return None
            got = self.outlines(ra, rb)
            if got is None:
                self.skip("pop", rb["i"], f"too little of {self.who} shows in both of these frames to compare them")
                return None
            h = vb["h"]
            dy = ((vb["fm"]["cy"] - va["fm"]["cy"]) - (vb["fg"]["cy"] - va["fg"]["cy"])) / h
            return {"ux": ((vb["fm"]["cx"] - va["fm"]["cx"]) - (vb["fg"]["cx"] - va["fg"]["cx"])) / h, "uy": dy, "ub": dy,
                    "size_c": vb["ratio"] / va["ratio"] - 1, "iou": got[0], "rig_iou": got[1], "h": h}
        fa, fb, ga, gb = ra["mf"], rb["mf"], ra["gf"], rb["gf"]
        if not (fa and fb and ga and gb) or not (_on_screen(gb, self.size) and _on_screen(ga, self.size)):
            return None
        h = max(1.0, gb["y1"] - gb["y0"])
        return {"ux": ((fb["cx"] - fa["cx"]) - (gb["cx"] - ga["cx"])) / h, "uy": ((fb["cy"] - fa["cy"]) - (gb["cy"] - ga["cy"])) / h,
                "ub": ((fb["y1"] - fa["y1"]) - (gb["y1"] - ga["y1"])) / h,
                "size_c": ((fb["y1"] - fb["y0"]) / (fa["y1"] - fa["y0"])) / ((gb["y1"] - gb["y0"]) / max(1.0, ga["y1"] - ga["y0"])) - 1,
                "iou": _aligned_iou(ra["m"], fa, rb["m"], fb), "rig_iou": _aligned_iou(ra["g"], ga, rb["g"], gb), "h": h}

    # -- 1. the silhouette ------------------------------------------------------------------------------------------
    def silhouette(self):
        runs, rows, k = self.runs, self.rows, self.k
        # Where each drawing sits against the rig (at the frame it was made for if the run has it) and how tall it is next to it:
        # the odd one out of a pair of drawings is the one that strays from what the run does.
        stats = []
        for r in runs:
            part = rows[r["i0"]:r["i1"] + 1]
            row = next((x for x in part if x["shown"] == x["f"]), part[0])
            stats.append(self.stat(row))
        offs = [t["o"] for t in stats if t["o"]]
        ratios = [t["ratio"] for t in stats if t["ratio"]]
        typical = (float(np.median([o[0] for o in offs])), float(np.median([o[1] for o in offs]))) if offs else None
        median = float(np.median(ratios)) if ratios else None

        def stray(i, kind):
            t = stats[i]
            if kind == "shift":
                return math.dist(t["o"], typical) if t["o"] and typical else 0.0
            return abs(t["ratio"] / median - 1) if t["ratio"] and median else 0.0
        pops = []
        for ia, (a, b) in enumerate(zip(runs, runs[1:])):
            ra, rb = rows[a["i1"]], rows[b["i0"]]
            if b["i0"] != a["i1"] + 1 or ra["m"] is None or rb["m"] is None:
                continue
            got = self.pair(ra, rb)
            if got is None:
                continue
            ux, uy, ub, size_c, iou, rig_iou, h = (got[x] for x in ("ux", "uy", "ub", "size_c", "iou", "rig_iou", "h"))
            parts = {"shift": max(math.hypot(ux, uy), abs(ub)) / POP_SHIFT,
                     "size": abs(size_c) / (POP_SIZE_CUT if self.fitting else POP_SIZE),
                     "shape": ((1 - iou) - (1 - rig_iou)) / POP_SHAPE}
            score = max(parts.values())
            if score < 1.0:
                continue
            # Which of the two is off? A held drawing that has wandered from the rig jumps back when the next one comes.
            oa, ob = self.offset(ra), self.offset(rb)
            hold = bool(ra["held"] and not rb["held"] and typical and oa and ob and
                        math.dist(oa, typical) > max(math.dist(ob, typical), POP_SHIFT / 2) and self.moved(ra, a["d"]))
            kind = max(parts, key=parts.get)
            if kind == "shape":   # the drawing that looks least like the ones round it, once their guides' own changes are taken off
                sa, sb = self.stray_shape(ia), self.stray_shape(ia + 1)
                odd = ia if sa is not None and sb is not None and sa > sb else ia + 1
            else:
                odd = ia if stray(ia, kind) > stray(ia + 1, kind) else ia + 1
            pops.append({"a": ra["f"], "b": rb["f"], "da": a["d"], "db": b["d"], "odd": odd, "score": score, "kind": kind,
                         "ux": ux * h / k, "uy": uy * h / k, "ub": ub * h / k, "size": size_c, "iou": iou, "rig_iou": rig_iou,
                         "h": h / k, "hold": hold, "away": math.dist(oa, typical) * h / k if hold else 0.0})
        for group in _grouped([p["b"] for p in pops], 2):
            ps = [p for p in pops if p["b"] in group]
            # the drawing that is the odd one of most of its pairs (a glitch between two good drawings is odd in both of its pairs)
            odd = max({p["odd"] for p in ps}, key=lambda i: (sum(1 for p in ps if p["odd"] == i), max(p["score"] for p in ps if p["odd"] == i)))
            self._pop(max((p for p in ps if p["odd"] == odd), key=lambda p: p["score"]), ps, runs[odd])

    def _pop(self, w, ps, odd):
        a, b, da, db, who, name = w["a"], w["b"], w["da"], w["db"], self.who, self.name
        fix = odd["d"]   # the drawing that is off
        draw, do = fix, "redraw"
        also = sorted({d for p in ps for d in (p["da"], p["db"])} - {fix}) if len(ps) > 2 else []
        if w["hold"]:
            text = (f"The drawing of {who} held from frame {da} has wandered {w['away']:.0f} px from the guide by frame {a}, and "
                    f"jumps back when frame {b} is drawn.")
            note = (f"Draw {name} at frame {a}, between the drawing at frame {da} and the one at frame {db}: the held drawing no "
                    f"longer follows the pose guide before the next one comes.")
            draw, do, also = a, "draw", []
        elif w["kind"] == "shift":
            bottom = abs(w["ub"]) > math.hypot(w["ux"], w["uy"])
            move = w["ub"] if bottom else w["uy"] if abs(w["uy"]) >= abs(w["ux"]) else w["ux"]
            way = ("down" if move > 0 else "up") if (bottom or abs(w["uy"]) >= abs(w["ux"])) else ("right" if move > 0 else "left")
            px = max(abs(move), 1.0)
            text = (f"{who} jumps {way} by {px:.0f} px ({_pct(px / w['h'])} of the height) between frames {a} and {b}, more than "
                    f"the guide moves.")
            back = {"left": "right", "right": "left", "up": "down", "down": "up"}[way]
            note = (f"Redraw frame {fix} so the figure stands exactly where the pose guide puts it: it is {px:.0f} px too far "
                    f"{way if fix == db else back} next to the drawing at frame {da if fix == db else db}, and the guide did not move.")
        elif w["kind"] == "size":
            s = w["size"]
            text = (f"{who} changes size by {_pct(abs(s))} ({'bigger' if s > 0 else 'smaller'}) between frames {a} and {b}, "
                    f"which the guide does not.")
            too_big = (s > 0) == (fix == db)
            where = ("it should match the pose guide where the figure shows (the head, the shoulders, the hands)" if self.fitting
                     else "the figure should be exactly as tall as the pose guide")
            note = (f"Redraw frame {fix} at the size of the drawing at frame {da if fix == db else db}: {where}, "
                    f"{_pct(abs(s))} {'smaller' if too_big else 'bigger'} than this one.")
        else:
            text = (f"{who}’s outline changes shape between frames {a} and {b}: it overlaps the frame before by only "
                    f"{w['iou'] * 100:.0f}% (once they are lined up), where the guide's outline would overlap by "
                    f"{w['rig_iou'] * 100:.0f}%.")
            note = (f"Redraw frame {fix} so the outline follows the pose guide: it should differ from the drawing at frame "
                    f"{da if fix == db else db} only by the pose change, with no limb or garment appearing, vanishing or changing shape.")
        self.flag("silhouette", [min(p["a"] for p in ps), max(p["b"] for p in ps)], w["score"], text, note,
                  b if fix == db else a, draw_frame=draw,
                  also=also, do=do, numbers={"dominant": w["kind"], "hold": w["hold"], "da": da, "db": db, "iou": round(w["iou"], 3),
                                             "rig_iou": round(w["rig_iou"], 3), "shift_px": round(math.hypot(w["ux"], w["uy"]), 1),
                                             "bottom_px": round(w["ub"], 1), "size": round(w["size"], 3), "pairs": len(ps)})

    # -- 2. the colours ---------------------------------------------------------------------------------------------
    def colours(self):
        runs = self.runs
        pals = [self.palette_of(r["blob"]) for r in runs]
        pairs = [(i, compare(pals[i], pals[i + 1])) for i in range(len(runs) - 1)
                 if pals[i] and pals[i + 1] and runs[i]["blob"] != runs[i + 1]["blob"]]
        self.checked["pairs"] = len(pairs)
        if not pairs:
            return
        typical = float(np.median([c["shift"] for _, c in pairs]))
        bad = [(i, c) for i, c in pairs if (c["lost"] and c["new"]) or c["shift"] >= SHIFT_HARD
               or (c["shift"] >= SHIFT_SOFT and c["shift"] >= RELATIVE * max(typical, 1.2))]
        if not bad:
            return
        usable = [i for i, p in enumerate(pals) if p]
        memo = {}

        def dev(i, j):
            if (i, j) not in memo:
                memo[(i, j)] = compare(pals[i], pals[j])
            return memo[(i, j)]

        def judge(i):   # the drawing the others are judged by: nearest the approved sheet, else most like all the rest
            return (compare(pals[i], self.sheet)["shift"] if self.sheet else 0.0,
                    float(np.mean([dev(i, j)["shift"] for j in usable if j != i] or [0.0])))
        ref = min(usable, key=judge)

        def off(j):
            if j == ref or not pals[j]:
                return False
            c = dev(ref, j)
            return bool((c["lost"] and c["new"]) or c["shift"] >= SHIFT_SOFT)

        groups = []   # changes that follow one another (drawings in a row, or frames close together) are one fault
        for i, c in bad:
            if groups and (i - groups[-1][-1][0] <= 1 or runs[i + 1]["f0"] - runs[groups[-1][-1][0] + 1]["f0"] <= 3):
                groups[-1].append((i, c))
            else:
                groups.append([(i, c)])
        for gb in groups:
            first, last = gb[0][0], gb[-1][0] + 1
            culprits = [j for j in range(first, last + 1) if off(j)]
            j = last + 1
            while j < len(runs) and pals[j] and off(j) and compare(pals[last], pals[j])["shift"] < SHIFT_SOFT:
                culprits.append(j)
                j += 1
            culprits = culprits or [last]
            _pair, c = max(gb, key=lambda t: t[1]["shift"] + (40 if t[1]["lost"] and t[1]["new"] else 0))
            worst = max(culprits, key=lambda j_: dev(ref, j_)["shift"])
            cmp = dev(ref, worst)
            should = max(cmp["lost"], key=lambda x: x["w"]) if cmp["lost"] else None
            is_ = max(cmp["new"], key=lambda x: x["w"]) if cmp["new"] else None
            frm = max(c["lost"], key=lambda x: x["w"]) if c["lost"] else None
            to = max(c["new"], key=lambda x: x["w"]) if c["new"] else None
            flips = len(gb)
            a = runs[first]["f1"] if flips == 1 else runs[first]["f0"]
            b = runs[max(culprits + [last])]["f1"]
            ref_frame, fix = runs[ref]["d"], runs[min(culprits)]["d"]
            swap = bool(frm and to)
            span = sorted(culprits)
            together = span == list(range(span[0], span[-1] + 1))   # the odd drawings run together: a change, or one glitch
            glitch = together and span[0] > 0 and span[-1] < len(runs) - 1 and bool(should and is_)
            if swap and (flips >= 3 or not together):
                text = (f"The colours of {self.who} flicker: the colour of the {_band(frm['y'])} flips between {colour_name(frm['rgb'])} "
                        f"and {colour_name(to['rgb'])} {flips} times between frames {a} and {b}.")
            elif glitch:
                x, y = runs[span[0]]["f0"], runs[span[-1]]["f1"]
                text = (f"The colour of {self.who}’s {_band(should['y'])} is {colour_name(is_['rgb'])} instead of "
                        f"{colour_name(should['rgb'])} {f'at frame {x}' if x == y else f'from frame {x} to {y}'}, and in the frames "
                        f"either side it is not.")
            elif swap:
                stays = f", and stays {colour_name(to['rgb'])} to frame {b}" if len(culprits) > 1 and runs[last]["f1"] < b else ""
                text = (f"The colour of {self.who}’s {_band(frm['y'])} changes from {colour_name(frm['rgb'])} to {colour_name(to['rgb'])} "
                        f"between frames {runs[first]['f1']} and {runs[last]['f0']}{stays}.")
            elif flips >= 2:
                text = (f"The colours of {self.who} keep changing between frames {a} and {b}: the figure turns "
                        f"{_how(pals[first], pals[last])} and back.")
            else:
                text = (f"The colours of {self.who} change between frames {runs[first]['f1']} and {runs[last]['f0']}: the figure "
                        f"turns {_how(pals[first], pals[last])}{', and stays so to frame ' + str(b) if len(culprits) > 1 else ''}.")
            if should and is_:
                note = (f"Redraw frame {fix} with the {_band(should['y'])} {colour_name(should['rgb'])}, as in frame {ref_frame}"
                        + (" and the approved front sheet" if self.sheet else "") + f", not {colour_name(is_['rgb'])}; keep every other colour.")
            else:
                note = f"Redraw frame {fix} with exactly the colours of frame {ref_frame}: the same shades, none lighter or darker."
            score = max(c["shift"] / SHIFT_HARD, 1.0 + (min(c["shift"], 60.0) / 60 if swap else 0.0))
            self.flag("palette", [a, b], score, text, note, runs[min(culprits)]["f0"], draw_frame=fix,
                      also=[runs[j_]["d"] for j_ in culprits],
                      numbers={"colour_shift": round(float(c["shift"]), 1), "typical": round(typical, 1), "changes": flips,
                               "swap": swap, "reference_frame": ref_frame})

    # -- 3. the design sheet ----------------------------------------------------------------------------------------
    def design(self):
        if not self.sheet:
            return
        runs, bad = self.runs, []
        for i, r in enumerate(runs):
            p = self.palette_of(r["blob"])
            if not p:
                continue
            foreign = [c for c in p["colors"] if c["w"] >= OFF_WEIGHT and _nearest(c, self.sheet["colors"]) > OFF_MODEL]
            gone = [c for c in self.sheet["colors"] if c["w"] >= LOST_WEIGHT and _nearest(c, p["colors"]) > OFF_MODEL]
            if foreign or gone:
                bad.append((i, foreign, gone, max((_nearest(c, self.sheet["colors"]) for c in foreign), default=0.0)))
        for group in _grouped([runs[i]["f0"] for i, *_ in bad], 3):
            gb = [t for t in bad if runs[t[0]]["f0"] in group]
            i, foreign, gone, dist = max(gb, key=lambda t: (t[3], len(t[2])))
            d = runs[i]["d"]
            score = max(dist / OFF_MODEL, 1.0 + 0.5 * bool(gone))
            if foreign:
                c = max(foreign, key=lambda x: x["w"])
                near = min(self.sheet["colors"], key=lambda s_: np.linalg.norm(np.subtract(s_["lab"], c["lab"])))
                text = (f"The colour of {self.who}’s {_band(c['y'])} in frame {d} is {colour_name(c['rgb'])}, which the approved front "
                        f"sheet does not have (its nearest is {colour_name(near['rgb'])}).")
                note = (f"Redraw frame {d} following the approved front sheet: the {_band(c['y'])} is {colour_name(near['rgb'])} "
                        f"there, not {colour_name(c['rgb'])}.")
            else:
                c = max(gone, key=lambda x: x["w"])
                text = (f"{self.who} has no {colour_name(c['rgb'])} in frame {d}, though {_pct(c['w'])} of the approved front "
                        f"sheet is {colour_name(c['rgb'])}.")
                note = f"Redraw frame {d} following the approved front sheet: the {_band(c['y'])} should be {colour_name(c['rgb'])}."
            self.flag("design", [runs[gb[0][0]]["f0"], runs[gb[-1][0]]["f1"]], score, text, note, runs[i]["f0"], draw_frame=d,
                      also=[runs[t[0]]["d"] for t in gb], numbers={"colour_distance": round(float(dist), 1), "drawings": len(gb)})

    # -- 4. the size ------------------------------------------------------------------------------------------------
    def scale(self):
        runs, rows = self.runs, self.rows
        ratios = []
        for i, r in enumerate(runs):
            if self.fitting:   # what shows of the figure: its size over its guide's, where the drawing was made for if it is in the run
                part = rows[r["i0"]:r["i1"] + 1]
                row = next((x for x in part if x["shown"] == x["f"]), part[0])
                got = self.stat(row)["ratio"]
                if got:
                    ratios.append((i, got))
                elif self.look(row["i"]) is None:
                    self.skip("size", row["i"])
                else:
                    self.skip("size", row["i"], f"{self.who} does not lie on its guide closely enough to measure its size "
                                                f"(overlap {self.look(row['i'])['iou'] * 100:.0f}% of what shows)")
                continue
            vals = [(row["mf"]["y1"] - row["mf"]["y0"]) / max(1.0, row["gf"]["y1"] - row["gf"]["y0"])
                    for row in rows[r["i0"]:r["i1"] + 1]
                    if row["mf"] and row["gf"] and _on_screen(row["gf"], self.size) and _on_screen(row["mf"], self.size)]
            if vals:
                ratios.append((i, float(np.median(vals))))
        self.checked["sizes"] = len(ratios)
        if len(ratios) < 3:
            if len(runs) < 3:
                self.skip_all("size", "fewer than three drawings in these frames: there is no typical size to compare one with")
            return
        xs = np.array([runs[i]["f0"] for i, _ in ratios], float)
        logs = np.log([v for _, v in ratios])
        change = 0.0
        if len(ratios) >= 4 and xs.max() > xs.min():
            slope, icpt = np.polyfit(xs, logs, 1)
            change = math.exp(slope * (xs.max() - xs.min())) - 1
        off_limit, trend_limit = (SCALE_OFF_CUT, SCALE_TREND_CUT) if self.fitting else (SCALE_OFF, SCALE_TREND)
        if abs(change) >= trend_limit:   # the whole run grows or shrinks: say so once, then look for drawings off the trend
            resid = logs - (slope * xs + icpt)
            i0, i1 = ratios[0][0], ratios[-1][0]
            text = (f"{self.who} is drawn {_pct(abs(change))} {'bigger' if change > 0 else 'smaller'} by frame {runs[i1]['f0']} than at "
                    f"frame {runs[i0]['f0']}, compared with the guide: the size drifts across the run.")
            note = (f"Redraw frame {runs[i1]['d']} at the size of the pose guide: the drawings have been getting "
                    f"{'bigger' if change > 0 else 'smaller'} one after the other.")
            self.flag("scale", [runs[i0]["f0"], runs[i1]["f1"]], abs(change) / trend_limit, text, note, runs[i1]["f0"],
                      draw_frame=runs[i1]["d"], numbers={"change": round(change, 3)})
        else:
            resid = logs - np.median(logs)
        off = [(ratios[n][0], math.exp(resid[n]) - 1) for n in range(len(ratios)) if abs(math.exp(resid[n]) - 1) >= off_limit]
        for group in _grouped([runs[i]["f0"] for i, _ in off], 3):
            gb = [(i, e) for i, e in off if runs[i]["f0"] in group]
            i, e = max(gb, key=lambda t: abs(t[1]))
            text = (f"{self.who} is drawn {_pct(abs(e))} {'bigger' if e > 0 else 'smaller'} than the rest of the run, compared with "
                    f"the guide, at frame {runs[i]['d']}.")
            note = (f"Redraw frame {runs[i]['d']} so the figure is exactly as tall as the pose guide (this one is {_pct(abs(e))} "
                    f"{'too big' if e > 0 else 'too small'}).")
            self.flag("scale", [runs[gb[0][0]]["f0"], runs[gb[-1][0]]["f1"]], abs(e) / off_limit, text, note, runs[i]["f0"],
                      draw_frame=runs[i]["d"], also=[runs[t[0]]["d"] for t in gb], numbers={"off": round(e, 3)})

    # -- 5. the feet ------------------------------------------------------------------------------------------------
    def levels(self, sole):
        """{frame: the level the character's soles come down to around it}: the lowest corner of either sole over the frames within
        LEVEL_AROUND of it (the floor a character stands on with no block under it: a rooftop painted in the plate, the street)."""
        duration = int(self.shot.get("duration") or 0)
        frames = [r["f"] for r in self.rows]
        span = range(max(0, min(frames) - LEVEL_AROUND), min(max(duration - 1, max(frames)), max(frames) + LEVEL_AROUND) + 1)
        keys, body = self.member.get("keys") or [], self.member.get("body")
        low = {}
        for g in span:
            w = rig.solve(rig.evaluate(keys, g), body)
            low[g] = min(p[1] for sd in ("l", "r") for p in rig.sole_corners(w, sd, sole))
        return {f: min(low[g] for g in range(max(span.start, f - LEVEL_AROUND), min(span.stop - 1, f + LEVEL_AROUND) + 1)) for f in frames}

    def contact(self):
        if self.layer.get("part") == "head":
            return
        sole = rig.foot_sole(self.member.get("body"))
        level = self.levels(sole)
        feet = {}
        for side in ("l", "r"):
            feet[side] = []
            for r in self.rows:
                world = rig.sole_corners(r["rig"].world, side, sole)
                got = r["rig"].sole(side, sole)
                floor = floor_under(self.shot, r["f"], world, level[r["f"]])   # (a rooftop at 300 m is a floor like any)
                feet[side].append({"high": max(p[1] for p in world) - floor, "c": (sum(p[0] for p in world) / 4, sum(p[2] for p in world) / 4),
                                   "pts": got[1] if got else None})
        found = []
        self._unseen = set()
        for side, name in (("l", "left"), ("r", "right")):
            info, other = feet[side], feet["r" if side == "l" else "l"]
            planted = []
            for i, x in enumerate(info):
                still = [math.dist(x["c"], info[j]["c"]) <= PLANT_STILL for j in (i - 1, i + 1) if 0 <= j < len(info)]
                planted.append(x["high"] <= PLANT_HEIGHT and bool(still) and all(still))
            for a, b in _runs(planted, PLANT_FRAMES):
                self.checked["plants"] += 1
                got = self._slip(name, a, b, info, other)
                if got:
                    found.append(got)
        self._slips(found)
        if not self.checked["plants"]:
            low = min(x["high"] for side in feet.values() for x in side)
            self.skip_all("feet", f"no foot of {self.who} is planted flat on the floor under it in these frames (the lowest sole is "
                                  f"{low * 100:.0f} cm above it), so there is no foot to slide")
        elif self._unseen:
            self.skip_all("feet", f"the planted {' and '.join(sorted(self._unseen))} foot of {self.who} is out of the picture or "
                                  f"hidden, so where it stands cannot be measured")

    def _slip(self, name, a, b, info, other):
        """How far the drawn contact of a planted foot strays from where it was when the planting began, frame by frame."""
        rows, size, k = self.rows, self.size, self.k
        seen, prev = [], (0.0, 0.0)
        for i in range(a, b + 1):
            r, pts = rows[i], info[i]["pts"]
            if r["m"] is None or not r["gf"] or not pts or not _on_screen(r["gf"], size) or not _on_screen(r["mf"], size):
                continue   # (a drawing cut by the edge of the frame says nothing about where its feet are)
            fig = r["gf"]["y1"] - r["gf"]["y0"]
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            unit = max(max(xs) - min(xs), 0.08 * fig)
            band = max(2, round(0.015 * fig))

            def window(dx, dy, margin, xs=xs, ys=ys, unit=unit):
                return (max(0, int(min(xs) + dx - margin * unit)), max(0, int(min(ys) + dy - 0.8 * unit)),
                        min(size[0], int(max(xs) + dx + margin * unit) + 1), min(size[1], int(max(ys) + dy + 0.6 * unit) + 1))
            # the other foot, where it is near this one (feet together, a foot passing), is in the drawing's lowest pixels too: it is in
            # the guide's the same way
            soles = [pts] + ([other[i]["pts"]] if other[i]["pts"] else [])
            want = _contact(_sole_mask(soles, size), window(0, 0, 0.35), band)
            drawn = next((c for c in (_contact(r["m"], window(prev[0], prev[1], m_), band) for m_ in (0.35, 1.2)) if c), None)
            if not drawn or not want:
                continue
            for _ in range(2):   # the window followed the foot from the frame before: centre it on where the foot is now
                again = _contact(r["m"], window(drawn[0] - want[0], drawn[1] - want[1], 0.35), band)
                if not again or math.dist(again, drawn) < 0.5:
                    drawn = again or drawn
                    break
                drawn = again
            off = (drawn[0] - want[0], drawn[1] - want[1])
            prev = off
            seen.append({"i": i, "off": off, "fig": fig / k, "native": r["shown"] == r["f"]})
        if len(seen) < 2:
            self._unseen.add(name)
            return None
        # Where the foot was planted: its place in the first drawing made for this stretch (a held drawing, dragged along by
        # the carry, is not evidence of that), unless that drawing is the odd one out among the drawings made for it.
        native = [s_ for s_ in seen if s_["native"]]
        ref = (native or seen)[0]["off"]
        if len(native) >= 3:
            med = (float(np.median([s_["off"][0] for s_ in native])), float(np.median([s_["off"][1] for s_ in native])))
            spread = float(np.median([math.dist(s_["off"], med) for s_ in native]))
            if math.dist(ref, med) > 2 * max(spread, 1.0):
                ref = med
        for s_ in seen:
            s_["dx"], s_["dy"] = (s_["off"][0] - ref[0]) / k, (s_["off"][1] - ref[1]) / k
            s_["px"] = math.hypot(s_["dx"], s_["dy"])
        worst = max(seen, key=lambda s_: s_["px"])
        score = worst["px"] / worst["fig"] / SLIP
        if score < 1.0:
            return None
        over = [s_ for s_ in seen if s_["px"] / s_["fig"] / SLIP >= 1.0]
        return {"name": name, "planted": (rows[a]["f"], rows[b]["f"]), "worst": worst, "score": score,
                "frames": (rows[over[0]["i"]]["f"], rows[over[-1]["i"]]["f"]), "seen": seen,
                "drawings": sorted({rows[s_["i"]]["shown"] for s_ in over})}   # (the drawings that slide, not every one of the planting)

    def _slips(self, found):
        """One flag for a slip, or for both feet when they slide together (the whole drawing is off the floor)."""
        rows = self.rows
        merged = []
        for s_ in found:
            for m in merged:
                lo, hi = max(m["planted"][0], s_["planted"][0]), min(m["planted"][1], s_["planted"][1])
                if hi - lo >= 1 and m["frames"][0] <= s_["frames"][1] and s_["frames"][0] <= m["frames"][1]:
                    m["names"].append(s_["name"])
                    m["planted"] = (min(m["planted"][0], s_["planted"][0]), max(m["planted"][1], s_["planted"][1]))
                    m["frames"] = (min(m["frames"][0], s_["frames"][0]), max(m["frames"][1], s_["frames"][1]))
                    if s_["score"] > m["score"]:
                        m["worst"], m["score"] = s_["worst"], s_["score"]
                    m["drawings"] = sorted(set(m["drawings"]) | set(s_["drawings"]))
                    m["seen"] = m["seen"] + s_["seen"]
                    break
            else:
                merged.append({**s_, "names": [s_["name"]]})
        for m in merged:
            w, fig = m["worst"], m["worst"]["fig"]
            row = rows[w["i"]]
            d_worst, fw = row["shown"], row["f"]
            both = len(m["names"]) > 1
            held = d_worst != fw   # the worst of it is on a frame that shows an older drawing, held (and carried) from before
            way = "sideways" if abs(w["dx"]) >= abs(w["dy"]) else ("down" if w["dy"] > 0 else "up")
            foot = "feet" if both else f"{m['names'][0]} foot"
            text = (f"{self.who}’s {foot} {'are' if both else 'is'} planted from frame {m['planted'][0]} to {m['planted'][1]}, but "
                    f"the drawn {'feet slide' if both else 'foot slides'} {way} by {w['px']:.0f} px ({_pct(w['px'] / fig)} of the "
                    f"height) by frame {fw}.")
            natives = [rows[s_["i"]]["shown"] for s_ in m["seen"] if s_["native"]]
            if held:
                carry = " or turn carry off for this layer," if self.layer.get("carry") else ""
                note = (f"The drawing at frame {d_worst} is held to frame {fw} while {self.name}’s {foot} {'are' if both else 'is'} "
                        f"planted and the body moves: draw {self.name} at frame {m['frames'][0]} with the {foot} flat on the same "
                        f"spot,{carry} so the held drawing does not drag {'them' if both else 'it'} along.")
            else:
                ref = natives[0] if natives else rows[m["seen"][0]["i"]]["shown"]
                note = (f"Redraw frame {d_worst} with {self.name}’s {foot} flat on exactly the spot where {'they are' if both else 'it is'} "
                        f"in frame {ref}: {'they are' if both else 'it is'} planted from frame {m['planted'][0]} to "
                        f"{m['planted'][1]} and must not slide.")
            self.flag("contact", [m["frames"][0], max(m["frames"][1], m["frames"][0])], m["score"], text, note, fw,
                      draw_frame=m["frames"][0] if held else d_worst, do="draw" if held else "redraw",
                      also=[] if held else m["drawings"],
                      numbers={"feet": m["names"], "planted": list(m["planted"]), "drift_px": round(w["px"], 1),
                               "drift_pct": round(w["px"] / fig, 4), "frame": fw, "held": held})

    # -- 6. the pose ------------------------------------------------------------------------------------------------
    def pose(self):
        """Each drawing's outline against the guide's, at the frame it was made for (brought to the same height and lined up by their
        centroids, so the size and the place, which other checks have, are not counted twice): a drawing whose pose follows the guide
        overlaps it about as well as the drawings around it do."""
        runs, rows, vals, natives = self.runs, self.rows, [], 0
        for i, r in enumerate(runs):
            row = next((x for x in rows[r["i0"]:r["i1"] + 1] if x["shown"] == x["f"]), None)   # (the frame it was made for)
            if row is None or row["m"] is None:
                continue
            natives += 1
            if self.fitting:   # by what shows of the figure
                got = self.fit(row["i"])
                if got is None:
                    self.skip("pose", row["i"])
                else:
                    vals.append((i, got["iou"], row["f"]))
                continue
            fm, fg = row["mf"], row["gf"]
            if not (fm and fg) or not (_on_screen(fm, self.size) and _on_screen(fg, self.size)):
                continue
            vals.append((i, _shape_iou(row["m"], fm, row["g"], fg), row["f"]))
        self.overlap = {runs[i]["d"]: round(v, 3) for i, v, _f in vals}
        self.checked["poses"] = len(vals)
        if len(vals) < 3:
            if natives < 3:
                self.skip_all("pose", "fewer than three drawings at the frame they were made for in these frames: there is no "
                                      "typical drawing to compare one with")
            return
        med = float(np.median([v for _, v, _f in vals]))
        self.checked["pose_median"] = round(med, 3)
        bad = [t for t in vals if med - t[1] >= POSE_IOU]
        for group in _grouped([t[2] for t in bad], 3):
            gb = [t for t in bad if t[2] in group]
            i, v, f = min(gb, key=lambda t: t[1])
            d = runs[i]["d"]
            part = " of what shows" if self.fitting else ""
            text = (f"{self.who}’s pose in the drawing of frame {d} does not follow the guide: its outline overlaps the guide’s by "
                    f"{v * 100:.0f}%{part}, where the drawings around it overlap theirs by {med * 100:.0f}%.")
            note = (f"Redraw frame {d} so the pose matches the pose guide at that frame: every limb where the guide has it, the same "
                    f"bend of the body, nothing added or left out.")
            self.flag("pose", [runs[gb[0][0]]["f0"], runs[gb[-1][0]]["f1"]], (med - v) / POSE_IOU, text, note, runs[i]["f0"], draw_frame=d,
                      also=[runs[t[0]]["d"] for t in gb], numbers={"overlap": round(v, 3), "median": round(med, 3)})

    # -- 7. holds ---------------------------------------------------------------------------------------------------
    def in_view(self, f, point) -> bool:
        """Whether a point of the shot frame (pixels) is in the picture at frame f, and not hidden by what stands in front."""
        i = self.by_f[f]
        c = self.rows[i]["rig"].T @ np.array([point[0], point[1], 1.0])
        x, y = c[0] / c[2], c[1] / c[2]
        if not (0 <= x < self.size[0] and 0 <= y < self.size[1]):
            return False
        hide = self.hidden(i)
        return hide is None or not hide[int(y), int(x)]

    def pose_gap(self, d, f):
        """(shot_qa's pose error of the drawing of frame d at frame f, the same over the joints that show): `qa.pose_error`, the largest
        distance between a joint of the rig at d (carried to f as the compositor carries the drawing) and at f, over the figure's
        height; and the largest of those among the joints that are in the picture and not hidden at f, where the rig has them or where
        the drawing has them. (None, None) when the figure is not on screen."""
        r = self._qrig
        pd, _ = r.at(d)
        pf, box = r.at(f)
        if not box:
            return None, None
        h = max(1.0, box[3] - box[1])
        C = qa._carry(self.shot, self.layer, self.member, d, f)
        points = qa.PART_POINTS.get(self.layer.get("part") or "", qa.JOINTS)
        allj, shown = 0.0, 0.0
        for j, (x, y) in pd.items():
            if j not in pf or j not in points:
                continue
            q = C @ np.array([x, y, 1.0])
            e = math.hypot(q[0] - pf[j][0], q[1] - pf[j][1]) / h
            allj = max(allj, e)
            if self.in_view(f, pf[j]) or self.in_view(f, q[:2]):
                shown = max(shown, e)
        return allj, shown

    def holds(self):
        """A drawing held over frames while the rig moves on from the pose it was made for: the slideshow shot_qa's pose error
        says, from the rig alone (so a figure the frame cuts off is as measurable as any): the rig's joints at the drawing's frame,
        carried to the frame as the compositor carries it, against the rig's joints there, over the figure's height; of the joints that
        show (a foot out of the picture moving behind a counter is nobody's slideshow). shot_qa's own function, and the animatic's own
        `stale` test, so the numbers agree where the whole figure shows."""
        if self._qrig is None:
            self._qrig = qa._Rig(self.shot, self.member)
        r = self._qrig
        for run in self.runs:
            d = run["d"]
            held = [x["f"] for x in self.rows[run["i0"]:run["i1"] + 1] if x["shown"] != x["f"] and not x["cycle"]]
            if not held:
                continue
            seen = {}

            def gap(f, d=d):
                if f not in seen:
                    seen[f] = self.pose_gap(d, f)
                return seen[f]

            def err(f):   # (what shows of it)
                return gap(f)[1]
            step = 1 if len(held) <= 40 else len(held) // 20   # (every frame of a hold, every few of a very long one)
            errs = [(e, f) for f in dict.fromkeys(held[::step] + [held[-1]]) if (e := err(f)) is not None]
            if not errs:
                continue
            if max(errs)[0] < HOLD_POSE:
                every = max((gap(f)[0], f) for _e, f in errs)
                if every[0] >= HOLD_POSE:   # it moves, but only where nothing shows
                    self.skip("hold", self.by_f[every[1]], f"{self.who} moves on from the drawing of frame {d} (shot_qa's pose error "
                                                           f"{every[0]:.2f} by frame {every[1]}) only where nothing shows: out of the picture or "
                                                           f"behind what stands in front")
                continue
            worst, fw = max(errs)
            first = min(f for e, f in errs if e >= HOLD_POSE)
            for f in [f for f in held if f < first][-step:]:   # (the frame it passes the limit at, between two that were looked at)
                if (err(f) or 0.0) >= HOLD_POSE:
                    first = f
                    break
            last = run["f1"]
            stale_from = next((f for e, f in sorted(errs, key=lambda t: t[1]) if first <= f <= fw and e >= HOLD_POSE
                               and compose._stale(self.shot, self.layer, d, f, None)), None)   # (the animatic's own test of a stale drawing)
            stale = [] if stale_from is None else [stale_from]
            nxt = next((x for x in self.frames if x > d), None)
            span = f"frames {first}–{last}" if last > first else f"frame {first}"
            allj = gap(fw)[0]
            text = (f"{span} hold the drawing of frame {d} while {self.who}’s pose moves on: by frame {fw} the rig is {worst:.2f} of "
                    f"the figure’s height from it (shot_qa’s limit is {HOLD_POSE:.2f}"
                    + (f"; shot_qa counts {allj:.2f}, joints out of the picture too" if allj - worst > 0.005 else "")
                    + (f"; the animatic stops showing the drawing from frame {stale[0]}" if stale else "") + ")")
            if nxt is not None:
                text += f"; at frame {nxt} it jumps to the next drawing. Draw in-betweens between {d} and {nxt}."
                note = (f"Draw in-betweens between the drawing at frame {d} and the one at frame {nxt}: from frame {first} the "
                        f"held drawing no longer follows the pose guide (pose error {worst:.2f}). Start with the middle one.")
            else:
                text += ". Draw the next key where the pose arrives."
                note = (f"Draw {self.name} at frame {first}: the drawing at frame {d} no longer follows the pose guide "
                        f"(pose error {worst:.2f}) and nothing is drawn after it.")
            self.flag("hold", [first, last], max(worst / HOLD_POSE, 1.6 if stale else 0.0), text, note, fw,
                      draw_frame=(d + nxt) // 2 if nxt is not None else first, do="inbetween" if nxt is not None else "draw",
                      between=[d, nxt] if nxt is not None else None,
                      numbers={"pose_err": round(allj, 4), "in_view_err": round(worst, 4), "bound": HOLD_POSE,
                               "stale_from": stale[0] if stale else None,
                               "drawing": d, "next": nxt, "held": [first, last]})

    # -- 8. frames with nothing -------------------------------------------------------------------------------------
    def missing(self):
        """Frames where the layer shows nothing though the character is in the picture (a figure still out of frame needs none)."""
        for group in _grouped([r["f"] for r in self.rows if r["shown"] is None and r["gf"]], 1):
            n = len(group)
            where = f"frame {group[0]}" if n == 1 else f"frames {group[0]}–{group[-1]}"
            self.flag("missing", [group[0], group[-1]], 1.6 + min(1.0, n / 12),
                      f"Nothing is drawn for {self.who} at {where}: the layer shows no drawing there.",
                      f"Draw a key for {self.name} at frame {group[0]}.", group[0], do="draw", numbers={"frames": n})

    def unchecked(self) -> list:
        """What a check could not look at, and why: [{check, reason, frames [first, last], count, layer_id, layer, cast}]."""
        out = []
        for (check, why), frames in sorted(self.skipped.items(), key=lambda t: (t[0][0], min(t[1]), t[0][1])):
            fs = sorted(frames)
            out.append({"check": check, "reason": why, "frames": [fs[0], fs[-1]], "count": len(fs), "layer_id": self.layer["id"],
                        "layer": self.layer["name"], "cast": self.name})
        return out

    def finish(self):
        """One cause, one flag: a drawing the wrong size is a pop in size and a size fault; say it once."""
        sized = {f["action"]["frame"] for f in self.flags if f["kind"] == "silhouette" and f["numbers"].get("dominant") == "size"}
        posed = {d for f in self.flags if f["kind"] == "pose" for d in (f["action"]["frame"], *f["action"]["also"])}
        feet = [f["frames"] for f in self.flags if f["kind"] == "contact" and f["numbers"].get("held")]
        near = lambda f: any(f["frames"][0] <= b + 1 and a - 1 <= f["frames"][1] for a, b in feet)
        held = [f["frames"] for f in self.flags if f["kind"] == "hold"]
        on_hold = lambda f: any(f["frames"][0] <= b + 1 and a - 1 <= f["frames"][1] for a, b in held)   # in a hold, or at the cut that ends it
        self.flags = [f for f in self.flags
                      if not (f["kind"] in ("silhouette", "contact") and (f["kind"] == "silhouette" or f["numbers"].get("held"))
                              and held and on_hold(f))
                      ]
        self.flags = [f for f in self.flags
                      if not (f["kind"] == "scale" and "off" in f["numbers"] and f["action"]["frame"] in sized)
                      and not (f["kind"] == "silhouette" and {f["numbers"].get("da"), f["numbers"].get("db")} & posed
                               and (f["numbers"].get("dominant") == "shape"
                                    or (f["numbers"].get("dominant") == "size" and f["severity"] == "low")))   # (a pose off the guide)
                      and not (f["kind"] == "silhouette" and f["numbers"].get("hold") and near(f))]


def _drawing_info(store, shot, layer, rows, candidates=()) -> dict:
    """{drawing frame: {id, blob, job_id, placement, pending, candidate, candidates}} for the drawings the rows show. `candidates`
    of the drawing are what could be put in its place: its earlier approved versions and redraws waiting for review. A drawing
    under review (a candidate of the review, standing in its frame) says so (`candidate`, its job_id) and lists the approved
    drawing it would replace."""
    docs = {x["frame"]: x for x in store.list("drawings", shot_id=shot["id"], layer_id=layer["id"])}   # (the newest wins)
    jobs = store.list("jobs", shot_id=shot["id"])
    by_id = {j["id"]: j for j in jobs}
    mine = {int(c["frame"]): c for c in candidates if c["layer_id"] == layer["id"]}
    out = {}

    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))

    def placement_of(job_id):   # the window the job's picture has (or will have once approved): Studio.approve's own
        j = by_id.get(job_id)
        return (compose.job_placement(j, W, H) or ((j.get("request") or {}).get("base") or {}).get("placement")) if j else None

    for d in {r["shown"] for r in rows if r["shown"] is not None}:
        doc, cand = docs.get(d), mine.get(d)
        if not doc and not cand:
            continue
        cands = []
        if doc:
            cands = [{"kind": "earlier", "label": "Earlier approved version", "blob": h["blob"], "job_id": h.get("job"),
                      "placement": h.get("placement") or placement_of(h.get("job"))} for h in reversed(doc.get("history") or []) if h.get("blob")]
            for j in jobs:
                if (j.get("drawing_id") == doc["id"] and j["status"] == "review" and (j.get("result") or {}).get("blob")
                        and not (cand and j["id"] == cand["job_id"])):
                    cands.append({"kind": "redraw", "label": "Edit waiting for review" if j["type"] == "edit" else "Redraw waiting for review",
                                  "blob": j["result"]["blob"], "job_id": j["id"],
                                  "placement": placement_of(j["id"]), "note": (j.get("request") or {}).get("note", "")})
            if cand and doc.get("blob") and doc["blob"] != cand["blob"]:
                cands.insert(0, {"kind": "approved", "label": "Approved drawing it would replace", "blob": doc["blob"],
                                 "job_id": doc.get("approved_job"), "placement": doc.get("placement")})
        latest = by_id.get((doc or {}).get("job_id"))   # the newest job asked for this drawing: still being made?
        pending = {"job_id": latest["id"], "status": latest["status"]} if latest and latest["id"] != doc.get("approved_job") \
            and latest["status"] in ("waiting", "queued", "running", "review") else None
        info = {"id": doc["id"] if doc else None, "frame": d, "blob": (doc or {}).get("blob"), "job_id": (doc or {}).get("approved_job"),
                "pending": pending, "placement": (doc or {}).get("placement"), "candidate": False, "candidates": cands}
        if cand:
            info.update(blob=cand["blob"], job_id=cand["job_id"], placement=cand["placement"], pending=None, candidate=True)
        out[d] = info
    return out


def swap_for(store, shot: dict, layer_id: str, at: int, blob: str, candidates=()) -> dict:
    """What `cell` takes as `swap` to show the picture `blob` in place of the drawing at frame `at` of a layer: the drawing's own
    earlier version, the approved drawing a candidate would replace, or a redraw waiting for review (with the window it was approved
    or drawn for), never any other picture."""
    layer = next((l for l in shot.get("layers") or [] if l["id"] == layer_id and l.get("kind") == "cel"), None)
    if layer is None:
        raise SequenceError(f"no drawing layer {layer_id} in this shot")
    info = _drawing_info(store, shot, layer, [{"shown": int(at)}], candidates).get(int(at))
    if info is None:
        raise SequenceError(f"there is no drawing at frame {at} on “{layer['name']}”")
    if blob == info["blob"]:
        return {layer_id: {int(at): (blob, info["placement"])}}
    for c in info["candidates"]:
        if c["blob"] == blob:
            return {layer_id: {int(at): (blob, c.get("placement") or info["placement"])}}
    raise SequenceError("that picture is neither this drawing nor one of its earlier versions or redraws")


def _sheet_palette(store, shot, layer):
    """The palette of the cast member's approved front sheet (its hero view), or None without one."""
    member = next((c for c in shot.get("cast") or [] if c["id"] == layer.get("cast_id")), None)
    asset = store.get("assets", member["asset_id"]) if member else None
    if not asset:
        return None, None
    views = asset.get("views") or {}
    approved = (views.get("front") or {}).get("approved") or next(
        (v["approved"] for v in views.values() if v.get("approved")), None)
    if not approved or not store.has_blob(approved["blob"]):
        return None, None
    img = compose._blob_image(store, approved["blob"])
    return (palette(img, key_background=True) if img is not None else None), approved["blob"]


_RESULTS: OrderedDict = OrderedDict()
_LOCK = threading.Lock()


def _digest(store, shot, layers, start, end, candidates=()) -> str:
    """What an answer depends on: the shot, its drawings (with their windows), front sheets, waiting redraws and the candidates (their
    pictures and the windows they will have: a placement fixed while a drawing is in review is another answer)."""
    docs = [[d["id"], d.get("blob"), d.get("placement"), len(d.get("history") or []), d.get("approved_job"), d.get("job_id")]
            for l in layers for d in store.list("drawings", shot_id=shot["id"], layer_id=l["id"])]
    sheets = []
    for l in layers:
        m = next((c for c in shot.get("cast") or [] if c["id"] == l.get("cast_id")), None)
        a = store.get("assets", m["asset_id"]) if m else None
        sheets.append({k: (v.get("approved") or {}).get("blob") for k, v in ((a or {}).get("views") or {}).items()})
    waiting = sorted((j["id"], j["status"]) for j in store.list("jobs", shot_id=shot["id"])
                     if j.get("drawing_id") and j["status"] in ("waiting", "queued", "running", "review"))
    raw = json.dumps([shot, docs, sheets, waiting, [l["id"] for l in layers], start, end, [(c["job_id"], c["blob"], c.get("placement")) for c in candidates]],
                     sort_keys=True, default=str)
    return hashlib.sha1(raw.encode()).hexdigest()


def review(store, shot: dict, layer_id: str | None = None, start: int = 0, end: int | None = None,
           max_frames: int = MAX_FRAMES, candidates=()) -> dict:
    """Judge a run of frames of a shot's cel layer (or of every character layer) from the drawn pixels. Returns
    {shot_id, shot, fps, start, end, frames, layers: [{id, name, cast, rows, drawings}], flags, counts, summary, limits,
    thresholds, candidates}: every flag has its frames, kind, severity, a plain sentence and a suggested redraw (action) with a
    note. candidates (candidate_jobs): drawings waiting for review, judged as if they were approved."""
    layers = cel_layers(shot, layer_id)
    duration = int(shot["duration"])
    start = 0 if start is None else int(start)
    end = duration - 1 if end is None else int(end)
    if duration < 1 or start < 0 or start > end or end >= duration:
        raise SequenceError(f"frames run from 0 to {duration - 1} in this shot; ask for a start and an end inside them")
    if (end - start + 1) > max_frames:
        raise SequenceError(f"that is {end - start + 1} frames; review at most {max_frames} at a time (a shorter range, e.g. start "
                            f"{start}, end {start + max_frames - 1}, then the next)")
    candidates = [c for c in candidates if any(c["layer_id"] == l["id"] for l in layers)]
    key = _digest(store, shot, layers, start, end, candidates)
    with _LOCK:
        if key in _RESULTS:
            _RESULTS.move_to_end(key)
            return _RESULTS[key]
    cache: dict = {}
    out_layers, flags, unchecked = [], [], []
    for layer in layers:
        member = _member(shot, layer)
        rows = shown(store, shot, layer, start, end, cache, candidates)
        info = _drawing_info(store, shot, layer, rows, candidates)
        sheet, _blob = _sheet_palette(store, shot, layer)
        k = _scale(shot, member, layer, start, end)
        m = _measure(store, shot, layer, member, rows, k, cache)
        r = _Review(store, shot, layer, rows, cache, sheet, info, m["size"], k)
        r.frames = drawings_of(store, shot["id"], layer["id"], cache, candidates)[0]
        r.missing()
        if any(x["shown"] is not None for x in rows):
            r.prepare()
            r.silhouette()
            r.colours()
            r.design()
            r.scale()
            r.contact()
            r.pose()
            r.holds()
        r.finish()
        for d_, v in r.overlap.items():
            if d_ in info:
                info[d_]["overlap"] = v
        window = _window(shot, rows, m["size"], k)
        flags += r.flags
        unchecked += r.unchecked()
        out_layers.append({"id": layer["id"], "name": layer["name"], "cast": member["name"], "cast_id": member["id"],
                           "carry": bool(layer.get("carry")), "part": layer.get("part"), "sheet": bool(sheet),
                           "window": window, "checked": {**r.checked, "fitting": r.fitting},
                           "unchecked": r.unchecked(),
                           "rows": [_row_out(row, k) for row in rows],
                           "drawings": info})
    flags.sort(key=lambda x: (x["frame"], -x["score"]))
    for i, fl in enumerate(flags):
        fl["id"] = f"flag{i + 1}"
    counts = {s: sum(1 for x in flags if x["severity"] == s) for _, s in SEVERITY}
    result = {"shot_id": shot["id"], "shot": shot["name"], "fps": shot.get("fps", 24), "start": start, "end": end,
              "frames": end - start + 1, "layers": out_layers, "flags": flags, "counts": counts,
              "unchecked": unchecked, "summary": _summary(flags, counts, start, end, unchecked), "limits": LIMITS,
              "thresholds": THRESHOLDS,
              "candidates": [dict(c) for c in candidates]}
    with _LOCK:
        _RESULTS[key] = result
        while len(_RESULTS) > 6:
            _RESULTS.popitem(last=False)
    return result


def _row_out(row: dict, k: float) -> dict:
    out = {key: row[key] for key in ("f", "shown", "held", "cycle", "blob", "candidate") if key in row}
    boxes = [b for b in (row.get("gf"), row.get("mf")) if b]   # where the guide's figure and the drawn one are, in frame pixels
    if boxes:
        out["box"] = [round(min(b["x0"] for b in boxes) / k, 1), round(min(b["y0"] for b in boxes) / k, 1),
                      round(max(b["x1"] for b in boxes) / k, 1), round(max(b["y1"] for b in boxes) / k, 1)]
    return out


def not_checked(unchecked) -> str:
    """What could not be checked, in a sentence ('' when everything was): each check once, with the first reason it was not."""
    seen = {}
    for u in unchecked:
        seen.setdefault(u["check"], u["reason"])
    names = {"pop": "pops", "size": "size", "pose": "pose", "feet": "feet", "hold": "holds"}
    return "; ".join(f"{names.get(c, c)}: {why}" for c, why in seen.items())


def _summary(flags, counts, start, end, unchecked=()) -> str:
    where = f"frames {start}–{end}"
    skipped = not_checked(unchecked)
    if not flags:
        if skipped:
            return f"Nothing flagged in {where}, though not everything could be checked: {skipped}. Look at the sheet anyway."
        return f"Nothing flagged in {where}: the drawings hold together by these numbers. Look at the sheet anyway."
    parts = [f"{n} {s}" for s, n in counts.items() if n]
    return f"{len(flags)} flag{'s' if len(flags) != 1 else ''} in {where} ({', '.join(parts)}).{f' Not checked, and why: {skipped}.' if skipped else ''}"


def _window(shot, rows, size, k):
    """The part of the frame to show for the run, [x, y, w, h] in frame pixels: the figure's boxes over the range, padded."""
    return fit_window(shot, [[g["x0"] / k, g["y0"] / k, g["x1"] / k, g["y1"] / k]
                             for g in [r.get(key) for r in rows for key in ("gf", "mf")] if g])


def fit_window(shot, boxes):
    """[x, y, w, h] (frame pixels) that holds the boxes [x0, y0, x1, y1] with some air around, in a shape a sheet can use."""
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    if not boxes:
        return [0, 0, W, H]
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
    pad = 0.12 * max(x1 - x0, y1 - y0)
    x0, y0, x1, y1 = max(0, x0 - pad), max(0, y0 - pad), min(W, x1 + pad), min(H, y1 + pad)
    if (x1 - x0) >= 0.8 * W and (y1 - y0) >= 0.8 * H:   # most of the picture: all of it, so a tile is the frame
        return [0, 0, W, H]
    w, h = max(x1 - x0, 64), max(y1 - y0, 64)
    aspect = min(2.0, max(0.5, w / h))
    if w / h < aspect:
        w = h * aspect
    else:
        h = w / aspect
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    x, y = min(max(0, cx - w / 2), max(0, W - w)), min(max(0, cy - h / 2), max(0, H - h))
    return [round(x, 1), round(y, 1), round(min(w, W), 1), round(min(h, H), 1)]


# Pictures ------------------------------------------------------------------------------------------------------------
COLOURS = {"high": (214, 60, 52), "medium": (232, 140, 30), "low": (214, 168, 30)}
TAGS = {"silhouette": "pop", "palette": "colour", "contact": "slip", "scale": "size", "design": "model", "pose": "pose",
        "hold": "hold", "missing": "empty"}
UNDER_REVIEW = (66, 120, 255)   # the outline of the drawing under review
WAITING = (128, 136, 156)       # ... and of the other drawings waiting for review next to it (`context`)
_BACKDROP = "#e4e1da"


def _font(size: int):
    try:
        return ImageFont.load_default(size)
    except TypeError:   # Pillow without FreeType
        return ImageFont.load_default()


def cell(store, shot: dict, layers: list, f: int, window, width: int, backdrop: str = "shot", overlay: float = 0.0,
         swap: dict | None = None, cache: dict | None = None, candidates=()) -> Image.Image:
    """Frame f of the given cel layers over the shot's backgrounds (or a plain ground), cut to `window` ([x, y, w, h] frame
    pixels) and `width` pixels wide, with the mannequins faintly over them when overlay > 0. candidates (candidate_jobs) stand
    in their frames as if approved; swap {layer_id: {drawing frame: (blob, placement)}} shows those pictures in place of the
    layer's own (an earlier version or a redraw, to compare with it)."""
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    if backdrop not in BACKDROPS:
        raise SequenceError("backdrop is shot (the shot's background) or plain")
    wx, wy, ww, wh = window or [0, 0, W, H]
    s = min(1.0, width / ww)   # (no more detail than the frame has: a smaller window is made bigger afterwards)
    full = (max(8, round(W * s)), max(8, round(H * s)))
    ground = [l for l in shot.get("layers") or [] if l.get("kind") == "background" and l.get("visible", True) and l.get("blob")] \
        if backdrop == "shot" else []
    if not ground:   # a plain ground is a one-colour picture, which the compositor scales to the frame in an instant
        root = str(store.root)
        if root not in _GROUND or not store.has_blob(_GROUND[root]):
            _GROUND[root] = store.put_blob_image(Image.new("RGB", (16, 16), _BACKDROP))
        ground = [new_layer("background", "Ground", blob=_GROUND[root])]
    use = cache if cache is not None else {}
    for layer in layers:
        frames, by = drawings_of(store, shot["id"], layer["id"], use, candidates)
        if swap and layer["id"] in swap:
            by = {**by, **{d: v for d, v in swap[layer["id"]].items()}}
            use[("drawings", shot["id"], layer["id"])] = (sorted(set(frames) | set(by)), by)
    view = {**shot, "layers": ground + [{**l, "visible": True} for l in layers], "transition_in": None, "transition_out": None}
    img = compose.render_frame(store, view, f, "final", full, use, rig=overlay)
    pic = img.crop((round(wx * s), round(wy * s), round((wx + ww) * s), round((wy + wh) * s)))
    target = (max(8, round(width)), max(8, round(width * wh / ww)))
    return pic if pic.size == target else pic.resize(target, Image.LANCZOS)


def _layout(n: int, ratio: float, width: int, label_h: int, pad: int, columns: int | None = None):
    """(columns, cell width, cell height) for n cells of height/width `ratio` in a sheet about `width` wide: as many columns as
    make the whole sheet close to 3:2, so a tall cut-out (a standing figure) goes in more columns than a wide one (a walk), or
    the number of columns asked for."""
    if columns:
        cols = max(1, min(int(columns), n))
        cw = min(520, (width - pad * (cols + 1)) // cols)
        return cols, cw, max(60, round(cw * ratio))
    best = None
    for cols in range(1, min(n, 12) + 1):
        cw = min(520, (width - pad * (cols + 1)) // cols)
        if cw < 110 and cols > 1:
            break
        ch = max(60, round(cw * ratio))
        w, h = cols * (cw + pad) + pad, math.ceil(n / cols) * (ch + label_h + pad) + pad
        score = abs(math.log(w / h / 1.5))
        if best is None or score < best[0]:
            best = (score, cols, cw, ch)
    return best[1:]


def _outline(draw, box, colour, thickness: int, inset: int = 0):
    x0, y0, x1, y1 = box
    for t in range(thickness):
        draw.rectangle([x0 + inset + t, y0 + inset + t, x1 - inset - t, y1 - inset - t], outline=colour)


def _tag(draw, right: float, y: int, text: str, fill, font, height: int) -> float:
    """A small coloured label whose right edge is at `right`; returns where the next one to its left ends."""
    tw = draw.textlength(text, font=font)
    x0 = right - tw - 8
    draw.rectangle([x0, y, right, y + height], fill=fill)
    draw.text((x0 + 4, y + 2), text, font=font, fill=(255, 255, 255))
    return x0 - 3


def sheet(store, shot: dict, result: dict, overlay=False, backdrop: str = "shot", width: int = 1280,
          cache: dict | None = None, columns: int | None = None, frames: list | None = None, focus: str | None = None) -> Image.Image:
    """The contact sheet: the frames of the review side by side in order, each with its number (and the drawing it shows when
    that is another frame), flagged frames outlined in the colour of their worst flag and tagged with its kind. A drawing under
    review (result["candidates"], in place as if approved) is outlined in blue and tagged, thicker in its own frame.
    overlay: False, True (the mannequins faintly over the drawings) or "both" (a row of the frames as they are, then the same
    frames with the guide over them). columns: a fixed number of cells to a row (a strip). frames: these frames of the
    review (in order) instead of all of them. focus: the job of the one drawing being judged (`context`): only it is in blue;
    the other drawings waiting for review around it are outlined thin in grey and tagged "waiting"."""
    if backdrop not in BACKDROPS:
        raise SequenceError("backdrop is shot (the shot's background) or plain")
    layers = [next(l for l in shot["layers"] if l["id"] == x["id"]) for x in result["layers"]]
    frames = (list(frames) if frames else list(range(result["start"], result["end"] + 1)))[:SHEET_FRAMES]
    n = len(frames)
    window = _merge_windows([x["window"] for x in result["layers"] if x.get("window")], shot)
    label_h, pad = 18, 4
    cols, cw, ch = _layout(n, window[3] / window[2], width, label_h, pad, columns)
    variants = (0.0, 0.5) if overlay == "both" else (0.5 if overlay else 0.0,)
    block = math.ceil(n / cols)
    img = Image.new("RGB", (cols * (cw + pad) + pad, block * len(variants) * (ch + label_h + pad) + pad), (30, 30, 34))
    draw = ImageDraw.Draw(img)
    font, small = _font(13), _font(11)
    worst, tags = {}, {}
    for fl in result["flags"]:
        for f in range(fl["frames"][0], fl["frames"][1] + 1):
            if fl["kind"] == "missing" or f in frames:
                rank = [s for _, s in SEVERITY][::-1].index(fl["severity"])
                if f not in worst or rank > worst[f][0]:
                    worst[f] = (rank, fl["severity"])
                tags.setdefault(f, [])
                if TAGS[fl["kind"]] not in tags[f]:
                    tags[f].append(TAGS[fl["kind"]])
    shown_at, under = {}, {}
    for x in result["layers"]:
        for row in x["rows"]:
            shown_at.setdefault(row["f"], row["shown"])
            if row.get("candidate"):
                under.setdefault(row["f"], row["candidate"])
    own = {c["frame"] for c in result.get("candidates") or []}
    cands = list(result.get("candidates") or [])
    use = cache if cache is not None else {}
    for v, ov in enumerate(variants):
        for i, f in enumerate(frames):
            slot = v * block * cols + i
            cx, cy = pad + (slot % cols) * (cw + pad), pad + (slot // cols) * (ch + label_h + pad)
            pic = cell(store, shot, layers, f, window, cw, backdrop, ov, None, use, cands)
            img.paste(pic.resize((cw, ch), Image.LANCZOS), (cx, cy + label_h))
            box = (cx - 1, cy + label_h - 1, cx + cw, cy + label_h + ch)
            flag, is_under = worst.get(f), f in under
            nearby = is_under and focus is not None and under[f] != focus   # (another drawing waiting for review, next to the one judged)
            if nearby:
                _outline(draw, box, WAITING, 2)
            elif is_under:
                _outline(draw, box, UNDER_REVIEW, 4 if f in own else 2)
            if flag:
                _outline(draw, box, COLOURS[flag[1]], 3, inset=4 if is_under and not nearby and f in own else 2 if is_under else 0)
            d = shown_at.get(f)
            label = ("guide " if ov and len(variants) > 1 else "") + f"f{f}" + (
                f" · d{d}" if d is not None and d != f else "" if d is not None else " · none")
            draw.text((cx + 2, cy + 1), label, font=font, fill=(235, 235, 235))
            room = cw - draw.textlength(label, font=font) - 10
            right = cx + cw
            if nearby:
                if room >= draw.textlength("waiting", font=small) + 8:
                    right = _tag(draw, right, cy + 1, "waiting", WAITING, small, label_h - 2)
                    room -= cx + cw - right
            elif is_under:
                text = "under review" if room >= draw.textlength("under review", font=small) + 8 else "review"
                if room >= draw.textlength(text, font=small) + 8:
                    right = _tag(draw, right, cy + 1, text, UNDER_REVIEW, small, label_h - 2)
                    room -= cx + cw - right
            if flag:
                text = " ".join(tags[f][:2])
                if room >= draw.textlength(text, font=small) + 8:
                    _tag(draw, right, cy + 1, text, COLOURS[flag[1]], small, label_h - 2)
    return img


def _merge_windows(windows: list, shot: dict) -> list:
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    if not windows:
        return [0, 0, W, H]
    x0, y0 = min(w[0] for w in windows), min(w[1] for w in windows)
    x1, y1 = max(w[0] + w[2] for w in windows), max(w[1] + w[3] for w in windows)
    return [x0, y0, x1 - x0, y1 - y0]


# A drawing under review, in its shot -----------------------------------------------------------------------------------
CHECKS = (("pop", "Pop", ("silhouette", "hold")), ("colour", "Colour", ("palette", "design")), ("slip", "Feet", ("contact",)),
          ("size", "Size", ("scale",)), ("pose", "Pose", ("pose",)))


def _context_view(store, shot: dict, job_id: str, around: int = CONTEXT_AROUND, neighbours: bool = True):
    """(context, view): the context `context` returns, and the review result `sheet` draws the strip from."""
    mine = candidate_jobs(store, shot["id"], [job_id])
    cand = mine[0]
    layer = cel_layers(shot, cand["layer_id"])[0]
    # the other drawings of the layer waiting for review stand in their frames too (a batch is judged among its own drawings), but never in
    # this one's: it always shows itself there
    others = [c for c in candidate_jobs(store, shot["id"]) if c["layer_id"] == cand["layer_id"] and c["frame"] != cand["frame"]] if neighbours else []
    cands = others + mine
    duration, f = int(shot["duration"]), cand["frame"]
    if not 0 <= f < duration:
        raise SequenceError(f"this drawing is for frame {f}, but the shot has frames 0-{duration - 1}")
    frames, _by = drawings_of(store, shot["id"], layer["id"], None, cands)   # the layer's drawings with this one in place
    before, after = [x for x in frames if x < f], [x for x in frames if x > f]
    start, end = max(0, f - around), min(duration - 1, f + around)
    shown = set(range(start, end + 1))
    if after and end < after[0] <= min(duration - 1, f + 3 * around):
        shown |= {after[0] - 1, after[0]}   # (held for long: the cut to the next drawing is part of what the eye sees)
    start, end = min(shown), max(shown)
    # the checks look at up to three drawings either side of it, so there is a typical drawing to compare it with
    lo = min(start, before[-3] if len(before) >= 3 else before[0] if before else start)
    hi = max(end, after[2] if len(after) >= 3 else after[-1] if after else end)
    lo, hi = max(lo, f - 8 * around, 0), min(hi, f + 8 * around, duration - 1)
    res = review(store, shot, layer["id"], lo, hi, candidates=cands)
    lay = res["layers"][0]
    by_f = {r["f"]: r for r in lay["rows"]}
    mine = [r["f"] for r in lay["rows"] if r.get("candidate") == job_id]
    first, last = (min(mine), max(mine)) if mine else (f, f)

    def about(fl):   # a flag about this drawing: it is the one to redraw, or among the ones named, or it is seen where it is shown
        act = fl["action"]
        return fl["kind"] != "missing" and (act["frame"] == f or f in act["also"] or fl["numbers"].get("next") == f
                                            or (fl["frames"][0] <= last and fl["frames"][1] >= first))
    found = [fl for fl in res["flags"] if about(fl)]
    flags = sorted((fl for fl in found if fl["action"]["do"] == "redraw"), key=lambda x: -x["score"])   # faults of drawings, worst first
    gaps = [fl for fl in found if fl["action"]["do"] != "redraw"]    # frames that want a drawing of their own (in-betweens)
    side = [r for r in (by_f.get(first - 1), by_f.get(last + 1)) if r and r["shown"] is not None]   # (what is next to it)
    near = [r for r in side if r["blob"] != cand["blob"]]
    ck, ov = lay["checked"], (lay["drawings"].get(f) or {}).get("overlap")
    why = {e["check"]: e["reason"] for e in lay["unchecked"] if e["frames"][0] <= last and e["frames"][1] >= first}
    med = ck.get("pose_median")
    ok = {"pop": "it does not jump against the drawings next to it: position, size and shape move only as the guide does",
          "colour": "its colours agree with the drawings next to it" + (" and with the approved front sheet" if lay["sheet"] else
                                                                       " (there is no approved front sheet to check them against)"),
          "slip": "no planted foot slides in these frames",
          "size": "its height next to the guide's matches the drawings around it",
          "pose": f"its outline follows the guide's ({(ov or 0) * 100:.0f}% overlap; the drawings around it {(med or 0) * 100:.0f}%)"}
    skip = {"pop": "there is no other drawing next to it to compare with", "colour": "there is no other drawing next to it to compare with",
            "slip": "no foot is planted in these frames, so there is nothing to slip",
            "size": "too few drawings around it to see a drift",
            "pose": "too few drawings around it, or the figure is out of frame, to compare its outline with the guide's"}
    checks = []
    for kind, label, kinds in CHECKS:
        hit, gap = [fl for fl in flags if fl["kind"] in kinds], [fl for fl in gaps if fl["kind"] in kinds]
        if hit:
            top = max(hit, key=lambda x: x["score"])
            odd = "" if top["action"]["frame"] == f else (
                f" (The drawing to fix is the one of frame {top['action']['frame']}, also waiting for review: reject it with the note; "
                f"not this one.)" if top["action"]["under_review"] else
                f" (The drawing to fix is the one of frame {top['action']['frame']}, not this one.)")
            checks.append({"kind": kind, "label": label, "status": "flag", "severity": top["severity"], "text": top["text"] + odd,
                           "flag": top["id"]})
            continue
        if gap:   # not a fault of this drawing: what is held for long wants drawings between
            top = max(gap, key=lambda x: x["score"])
            checks.append({"kind": kind, "label": label, "status": "note", "text": top["text"] + f" It wants a drawing of its own at "
                           f"frame {top['action']['frame']} (in-betweens), not a redraw of this one.", "flag": top["id"]})
            continue
        if kind in ("pop", "colour") and side and not near:   # the very same picture is on both sides: nothing can change
            checks.append({"kind": kind, "label": label, "status": "ok", "text": "it is the same picture as the drawings next to it"})
            continue
        unchecked = ((kind in ("pop", "colour") and not side) or (kind == "slip" and not ck["plants"])
                     or (kind == "size" and ck.get("sizes", 0) < 3) or (kind == "pose" and (ov is None or med is None)))
        said = why.get({"pop": "pop", "slip": "feet", "size": "size", "pose": "pose"}.get(kind))   # (what the review itself found)
        checks.append({"kind": kind, "label": label, "status": "unchecked" if unchecked else "ok",
                       "text": (said or skip[kind]) if unchecked else ok[kind]})
    said = [c["label"].lower() for c in checks if c["status"] == "flag"]
    left = [c["label"].lower() for c in checks if c["status"] == "unchecked"]
    # the neighbours that are themselves waiting for review (judged as if approved, like this one)
    job_of = {c["frame"]: c["job_id"] for c in others}
    waiting = [{"frame": d, "job_id": job_of[d]} for d in sorted({r["shown"] for r in lay["rows"] if r.get("candidate") and r["candidate"] != job_id})
               if d in job_of]
    also = (f" The drawing{'s' if len(waiting) > 1 else ''} of frame{'s' if len(waiting) > 1 else ''} "
            f"{', '.join(str(w['frame']) for w in waiting[:-1])}{' and ' if len(waiting) > 1 else ''}{waiting[-1]['frame']} around it "
            f"{'are' if len(waiting) > 1 else 'is'} waiting for review too, judged as if approved.") if waiting else ""
    if flags:
        summary = (f"{len(flags)} flag{'s' if len(flags) != 1 else ''} on the drawing for frame {f} among its neighbours "
                   f"({', '.join(said)}): read them and look at the strip before approving it.{also}")
    else:
        summary = (f"Nothing flagged on the drawing for frame {f} among its neighbours" +
                   (f" ({', '.join(left)} could not be checked)" if left else "") +
                   ("; frames held beside it want drawings of their own" if gaps else "") + f". Look at the strip anyway.{also}")
    ctx = {"job_id": job_id, "type": cand["type"], "title": cand["title"], "shot_id": shot["id"], "shot": shot["name"],
           "layer_id": layer["id"], "layer": layer["name"], "cast": lay["cast"], "frame": f, "start": start, "end": end,
           "frames": sorted(shown), "shown": [first, last], "checked_frames": [lo, hi], "before": before[-1] if before else None,
           "after": after[0] if after else None, "checks": checks, "flags": flags, "gaps": gaps, "fits": not flags,
           "summary": summary, "limits": LIMITS, "overlap": ov, "overlap_median": med,
           "neighbours": "waiting" if neighbours else "approved", "waiting": waiting}
    boxes = [r["box"] for r in lay["rows"] if r["f"] in shown and r.get("box")]
    view = {**res, "start": start, "end": end, "flags": flags, "layers": [{**lay, "window": fit_window(shot, boxes)}]}
    return ctx, view


def context(store, shot: dict, job_id: str, around: int = CONTEXT_AROUND, neighbours: bool = True) -> dict:
    """A key, in-between or edit waiting for review, as a frame of its shot: {job_id, layer, frame, frames (those of the strip),
    shown (where it is shown), before / after (the drawings next to it), checks, flags, gaps, fits, summary, limits, neighbours,
    waiting}. The drawing is in place as if approved, among the drawings of its layer as they are exposed (`around` frames either side, to
    the next drawing if that is soon after), and each check answers a question about it: does it pop, flicker (colours), slip (feet),
    drift (size) against its neighbours, and does its pose follow the guide at its frame (status ok, flag or unchecked, with a sentence).
    neighbours (default): the other drawings of its layer waiting for review stand in their frames too, judged as if approved (a batch is
    judged among its own drawings), and are listed in `waiting` [{frame, job_id}]; False: its neighbours are the approved drawings only."""
    return _context_view(store, shot, job_id, around, neighbours)[0]


def strip(store, shot: dict, job_id: str, width: int = 1600, around: int = CONTEXT_AROUND, neighbours: bool = True) -> Image.Image:
    """The picture of `context`: the frames in a row as they are with the drawing under review outlined in blue (the other drawings
    waiting for review around it thin in grey, tagged "waiting"), and the same frames again with the guide's mannequins over them
    (flagged frames outlined as in the contact sheet)."""
    ctx, view = _context_view(store, shot, job_id, around, neighbours)
    n = len(ctx["frames"])
    return sheet(store, shot, view, overlay="both", width=width, columns=n if n <= 9 else math.ceil(n / 2), frames=ctx["frames"],
                 focus=job_id)
