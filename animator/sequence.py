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

from . import compose, imaging, rig, timing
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
SWAP = 20.0               # a colour with no colour of the other drawing within this distance is gone (or new)
SWAP_WEIGHT = 0.04        # ... if it covers this much of the figure
SHIFT_HARD = 12.0         # mean nearest-colour distance between two drawings that is a flicker on its own
SHIFT_SOFT = 5.0          # ... or this much when it is also RELATIVE times the run's median change
RELATIVE = 4.0
OFF_MODEL = 26.0          # a colour of a drawing this far from every colour of the front sheet is off-model ...
OFF_WEIGHT = 0.06         # ... if it covers this much of the figure
LOST_WEIGHT = 0.25        # a sheet colour that covers this much and is gone from the drawing
SLIP = 0.03               # a planted foot's drawn contact drifts this much from its first planted frame
SCALE_OFF = 0.08          # a drawing's height over its guide's differs from the run's median by this much
SCALE_TREND = 0.10        # ... or changes this much across the run
PLANT_HEIGHT = 0.01       # every corner of the sole is this close to the floor (m): the foot is flat on it ...
PLANT_STILL = 0.015       # ... and its centre moves less than this (m) between frames
PLANT_FRAMES = 3          # for at least this many frames
SEVERITY = ((2.6, "high"), (1.6, "medium"), (1.0, "low"))   # a score (measured / threshold) from here up
THRESHOLDS = {k: v for k, v in dict(pop_shift=POP_SHIFT, pop_size=POP_SIZE, pop_shape=POP_SHAPE, colour_swap=SWAP,
                                   colour_shift=SHIFT_HARD, off_model=OFF_MODEL, slip=SLIP, scale_off=SCALE_OFF,
                                   scale_trend=SCALE_TREND).items()}

LABEL = {"silhouette": "Pop", "palette": "Colour flicker", "contact": "Foot slip", "scale": "Size drift",
         "design": "Off-model colours", "missing": "No drawing"}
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

    def mask(self, size) -> np.ndarray:
        """The mannequin's silhouette (bones as capsules, the head an ellipse) on the working canvas."""
        img = Image.new("L", size, 0)
        d = ImageDraw.Draw(img)
        for b in rig.bones(self.world, self.member.get("body")):
            if not rig.in_part(b, self.part):
                continue
            if b["kind"] == "bone":
                pa, pb = self.point(b["a"]), self.point(b["b"])
                if pa and pb:
                    _capsule(d, pa[:2], b["radius"] * self.focal / pa[2] * self.scale, pb[:2],
                             b["radius"] * self.focal / pb[2] * self.scale)
            else:
                c = self.point(b["center"])
                if c:
                    rx, ry = (r * self.focal / c[2] * self.scale for r in b["radii"][:2])
                    d.ellipse([c[0] - rx, c[1] - ry, c[0] + rx, c[1] + ry], fill=255)
        return np.asarray(img) > 127

    def sole(self, side: str, sole: dict):
        """The foot's sole on the working canvas: (its four corners in world, their projections) or None."""
        world = rig.sole_corners(self.world, side, sole)
        pts = [self.point(p) for p in world]
        return (world, pts) if all(pts) else None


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


def drawings_of(store, shot_id: str, layer_id: str, cache: dict | None = None):
    """(sorted frames, {frame: (blob, placement)}) of a layer's drawings that have approved pixels, as compose._drawings has
    it, but a blob is looked for on disk only the first time (a picture request is many frames of one layer). With a cache dict
    the answer is put where compose reads it, so everything drawn with that cache sees the same drawings."""
    key = ("drawings", shot_id, layer_id)
    if cache is not None and key in cache:
        return cache[key]
    by_frame = {}
    for d in store.list("drawings", shot_id=shot_id, layer_id=layer_id):   # oldest first: the newest wins
        blob = d.get("blob")
        if blob and ((str(store.root), blob) in _SEEN or (store.has_blob(blob) and not _SEEN.add((str(store.root), blob)))):
            by_frame[int(d["frame"])] = (blob, d.get("placement"))
    out = (sorted(by_frame), by_frame)
    if cache is not None:
        cache[key] = out
    return out


def shown(store, shot: dict, layer: dict, start: int, end: int, cache: dict | None = None) -> list:
    """The drawing a cel layer shows at each frame start..end, as compose.render_frame decides it (the latest approved drawing
    at or before the frame, a cycle re-exposing others): [{f, shown, held, cycle, blob, placement}], shown None before the
    first drawing."""
    frames, by = drawings_of(store, shot["id"], layer["id"], cache)
    plain = layer.get("cycle")
    out = []
    for f in range(start, end + 1):
        d = timing.exposure(frames, f, plain)
        row = {"f": f, "shown": d, "held": d is not None and d != f,
               "cycle": d is not None and d != timing.exposure(frames, f, None)}
        if d is not None:
            row["blob"], row["placement"] = by[d]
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


class _Review:
    """Everything one review works out for one cel layer; `flags` is what it found."""

    def __init__(self, store, shot, layer, rows, cache, sheet, drawings, size, k):
        self.store, self.shot, self.layer, self.rows, self.cache = store, shot, layer, rows, cache
        self.member = _member(shot, layer)
        self.who = _who(self.member, layer)
        self.name = self.member["name"]
        self.sheet, self.drawings, self.size, self.k = sheet, drawings, size, k
        self.runs = _runs_of_drawings(rows)
        self.flags = []

    # -- helpers ----------------------------------------------------------------------------------------------------
    def job_of(self, d):
        """The job whose approval made the drawing at frame d (a redraw of it keeps its place), or None."""
        return (self.drawings.get(d) or {}).get("job_id")

    def pending_of(self, d):
        """{job_id, status} of an attempt at the drawing at frame d that is already waiting, queued, running or in review."""
        return (self.drawings.get(d) or {}).get("pending")

    def palette_of(self, blob):
        key = ("palette", blob)
        if key not in self.cache:
            img = compose._blob_image(self.store, blob)
            self.cache[key] = palette(img) if img is not None else None
        return self.cache[key]

    def flag(self, kind, frames, score, text, note, frame, draw_frame=None, numbers=None, also=(), do="redraw"):
        """Record a fault. frames [first, last] are the frames to look at, `frame` the one to jump to; the action is to redraw
        the drawing at `draw_frame` (its own frame number) with `note`, or to draw (do="draw") a new one there."""
        d = draw_frame if draw_frame is not None else frame
        self.flags.append({
            "kind": kind, "label": LABEL[kind], "severity": _sev(score), "score": round(float(score), 2),
            "layer_id": self.layer["id"], "layer": self.layer["name"], "cast": self.name,
            "frames": [int(frames[0]), int(frames[-1])], "frame": int(frame), "text": text,
            "action": {"do": do, "frame": int(d), "also": sorted({int(x) for x in also if x != d}), "layer_id": self.layer["id"],
                       "job_id": self.job_of(d) if do == "redraw" else None, "pending": self.pending_of(d), "note": note},
            "numbers": numbers or {}})

    def offset(self, row):
        """Where the drawn silhouette sits against the rig's at a frame, as fractions of the figure's height: (x, bottom)."""
        m, g = row["mf"], row["gf"]
        if not (m and g and _on_screen(g, self.size) and _on_screen(m, self.size)):
            return None
        h = max(1.0, g["y1"] - g["y0"])
        return ((m["cx"] - g["cx"]) / h, (m["y1"] - g["y1"]) / h)

    # -- 1. the silhouette ------------------------------------------------------------------------------------------
    def silhouette(self):
        runs, rows, k = self.runs, self.rows, self.k
        # Where each drawing sits against the rig (at the frame it was made for if the run has it) and how tall it is next to it:
        # the odd one out of a pair of drawings is the one that strays from what the run does.
        stats = []
        for r in runs:
            part = rows[r["i0"]:r["i1"] + 1]
            row = next((x for x in part if x["shown"] == x["f"]), part[0])
            m, g = row["mf"], row["gf"]
            ratio = (m["y1"] - m["y0"]) / max(1.0, g["y1"] - g["y0"]) if m and g and _on_screen(g, self.size) else None
            stats.append({"o": self.offset(row), "ratio": ratio})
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
            fa, fb, ga, gb = ra["mf"], rb["mf"], ra["gf"], rb["gf"]
            if not (fa and fb and ga and gb) or not (_on_screen(gb, self.size) and _on_screen(ga, self.size)):
                continue
            h = max(1.0, gb["y1"] - gb["y0"])
            ux = ((fb["cx"] - fa["cx"]) - (gb["cx"] - ga["cx"])) / h
            uy = ((fb["cy"] - fa["cy"]) - (gb["cy"] - ga["cy"])) / h
            ub = ((fb["y1"] - fa["y1"]) - (gb["y1"] - ga["y1"])) / h
            size_c = ((fb["y1"] - fb["y0"]) / (fa["y1"] - fa["y0"])) / ((gb["y1"] - gb["y0"]) / max(1.0, ga["y1"] - ga["y0"])) - 1
            iou = _aligned_iou(ra["m"], fa, rb["m"], fb)
            rig_iou = _aligned_iou(ra["g"], ga, rb["g"], gb)
            parts = {"shift": max(math.hypot(ux, uy), abs(ub)) / POP_SHIFT, "size": abs(size_c) / POP_SIZE,
                     "shape": ((1 - iou) - (1 - rig_iou)) / POP_SHAPE}
            score = max(parts.values())
            if score < 1.0:
                continue
            # Which of the two is off? A held drawing that has wandered from the rig jumps back when the next one comes.
            oa, ob = self.offset(ra), self.offset(rb)
            hold = bool(ra["held"] and not rb["held"] and typical and oa and ob and
                        math.dist(oa, typical) > max(math.dist(ob, typical), POP_SHIFT / 2))
            kind = max(parts, key=parts.get)
            odd = ia if kind != "shape" and stray(ia, kind) > stray(ia + 1, kind) else ia + 1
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
            note = (f"Redraw frame {fix} at the size of the drawing at frame {da if fix == db else db}: the figure should be exactly "
                    f"as tall as the pose guide, {_pct(abs(s))} {'smaller' if too_big else 'bigger'} than this one.")
        else:
            text = (f"{who}’s outline changes shape between frames {a} and {b}: it overlaps the frame before by only "
                    f"{w['iou'] * 100:.0f}% (once they are lined up), where the guide's outline would overlap by "
                    f"{w['rig_iou'] * 100:.0f}%.")
            note = (f"Redraw frame {fix} so the outline follows the pose guide: it should differ from the drawing at frame "
                    f"{da if fix == db else db} only by the pose change, with no limb or garment appearing, vanishing or changing shape.")
        self.flag("silhouette", [min(p["a"] for p in ps), max(p["b"] for p in ps)], w["score"], text, note,
                  b if fix == db else a, draw_frame=draw,
                  also=also, do=do, numbers={"dominant": w["kind"], "hold": w["hold"], "iou": round(w["iou"], 3),
                                             "rig_iou": round(w["rig_iou"], 3), "shift_px": round(math.hypot(w["ux"], w["uy"]), 1),
                                             "bottom_px": round(w["ub"], 1), "size": round(w["size"], 3), "pairs": len(ps)})

    # -- 2. the colours ---------------------------------------------------------------------------------------------
    def colours(self):
        runs = self.runs
        pals = [self.palette_of(r["blob"]) for r in runs]
        pairs = [(i, compare(pals[i], pals[i + 1])) for i in range(len(runs) - 1)
                 if pals[i] and pals[i + 1] and runs[i]["blob"] != runs[i + 1]["blob"]]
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

        for group in _grouped([runs[i + 1]["f0"] for i, _ in bad], 3):
            gb = [(i, c) for i, c in bad if runs[i + 1]["f0"] in group]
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
                text = (f"The colour of {self.who}’s {_band(should['y'])} is {colour_name(is_['rgb'])} instead of "
                        f"{colour_name(should['rgb'])} from frame {runs[span[0]]['f0']} to {runs[span[-1]]['f1']}, and in the frames "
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
            vals = [(row["mf"]["y1"] - row["mf"]["y0"]) / max(1.0, row["gf"]["y1"] - row["gf"]["y0"])
                    for row in rows[r["i0"]:r["i1"] + 1]
                    if row["mf"] and row["gf"] and _on_screen(row["gf"], self.size) and _on_screen(row["mf"], self.size)]
            if vals:
                ratios.append((i, float(np.median(vals))))
        if len(ratios) < 3:
            return
        xs = np.array([runs[i]["f0"] for i, _ in ratios], float)
        logs = np.log([v for _, v in ratios])
        change = 0.0
        if len(ratios) >= 4 and xs.max() > xs.min():
            slope, icpt = np.polyfit(xs, logs, 1)
            change = math.exp(slope * (xs.max() - xs.min())) - 1
        if abs(change) >= SCALE_TREND:   # the whole run grows or shrinks: say so once, then look for drawings off the trend
            resid = logs - (slope * xs + icpt)
            i0, i1 = ratios[0][0], ratios[-1][0]
            text = (f"{self.who} is drawn {_pct(abs(change))} {'bigger' if change > 0 else 'smaller'} by frame {runs[i1]['f0']} than at "
                    f"frame {runs[i0]['f0']}, compared with the guide: the size drifts across the run.")
            note = (f"Redraw frame {runs[i1]['d']} at the size of the pose guide: the drawings have been getting "
                    f"{'bigger' if change > 0 else 'smaller'} one after the other.")
            self.flag("scale", [runs[i0]["f0"], runs[i1]["f1"]], abs(change) / SCALE_TREND, text, note, runs[i1]["f0"],
                      draw_frame=runs[i1]["d"], numbers={"change": round(change, 3)})
        else:
            resid = logs - np.median(logs)
        off = [(ratios[n][0], math.exp(resid[n]) - 1) for n in range(len(ratios)) if abs(math.exp(resid[n]) - 1) >= SCALE_OFF]
        for group in _grouped([runs[i]["f0"] for i, _ in off], 3):
            gb = [(i, e) for i, e in off if runs[i]["f0"] in group]
            i, e = max(gb, key=lambda t: abs(t[1]))
            text = (f"{self.who} is drawn {_pct(abs(e))} {'bigger' if e > 0 else 'smaller'} than the rest of the run, compared with "
                    f"the guide, at frame {runs[i]['d']}.")
            note = (f"Redraw frame {runs[i]['d']} so the figure is exactly as tall as the pose guide (this one is {_pct(abs(e))} "
                    f"{'too big' if e > 0 else 'too small'}).")
            self.flag("scale", [runs[gb[0][0]]["f0"], runs[gb[-1][0]]["f1"]], abs(e) / SCALE_OFF, text, note, runs[i]["f0"],
                      draw_frame=runs[i]["d"], also=[runs[t[0]]["d"] for t in gb], numbers={"off": round(e, 3)})

    # -- 5. the feet ------------------------------------------------------------------------------------------------
    def contact(self):
        if self.layer.get("part") == "head":
            return
        sole = rig.foot_sole(self.member.get("body"))
        feet = {}
        for side in ("l", "r"):
            feet[side] = []
            for r in self.rows:
                world = rig.sole_corners(r["rig"].world, side, sole)
                got = r["rig"].sole(side, sole)
                feet[side].append({"high": max(p[1] for p in world), "c": (sum(p[0] for p in world) / 4, sum(p[2] for p in world) / 4),
                                   "pts": got[1] if got else None})
        found = []
        for side, name in (("l", "left"), ("r", "right")):
            info, other = feet[side], feet["r" if side == "l" else "l"]
            planted = []
            for i, x in enumerate(info):
                still = [math.dist(x["c"], info[j]["c"]) <= PLANT_STILL for j in (i - 1, i + 1) if 0 <= j < len(info)]
                planted.append(x["high"] <= PLANT_HEIGHT and bool(still) and all(still))
            for a, b in _runs(planted, PLANT_FRAMES):
                got = self._slip(name, a, b, info, other)
                if got:
                    found.append(got)
        self._slips(found)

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
                "drawings": sorted({rows[s_["i"]]["shown"] for s_ in seen})}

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

    # -- 6. frames with nothing -------------------------------------------------------------------------------------
    def missing(self):
        """Frames where the layer shows nothing though the character is in the picture (a figure still out of frame needs none)."""
        for group in _grouped([r["f"] for r in self.rows if r["shown"] is None and r["gf"]], 1):
            n = len(group)
            where = f"frame {group[0]}" if n == 1 else f"frames {group[0]}–{group[-1]}"
            self.flag("missing", [group[0], group[-1]], 1.6 + min(1.0, n / 12),
                      f"Nothing is drawn for {self.who} at {where}: the layer shows no drawing there.",
                      f"Draw a key for {self.name} at frame {group[0]}.", group[0], do="draw", numbers={"frames": n})

    def finish(self):
        """One cause, one flag: a drawing the wrong size is a pop in size and a size fault; say it once."""
        sized = {f["action"]["frame"] for f in self.flags if f["kind"] == "silhouette" and f["numbers"].get("dominant") == "size"}
        feet = [f["frames"] for f in self.flags if f["kind"] == "contact" and f["numbers"].get("held")]
        near = lambda f: any(f["frames"][0] <= b + 1 and a - 1 <= f["frames"][1] for a, b in feet)
        self.flags = [f for f in self.flags
                      if not (f["kind"] == "scale" and "off" in f["numbers"] and f["action"]["frame"] in sized)
                      and not (f["kind"] == "silhouette" and f["numbers"].get("hold") and near(f))]


def _drawing_info(store, shot, layer, rows) -> dict:
    """{drawing frame: {id, blob, job_id, placement, candidates}} for the drawings the rows show. Candidates are what could be
    put in its place: its earlier approved versions and redraws waiting for review."""
    docs = {x["frame"]: x for x in store.list("drawings", shot_id=shot["id"], layer_id=layer["id"])}   # (the newest wins)
    jobs = store.list("jobs", shot_id=shot["id"])
    by_id = {j["id"]: j for j in jobs}
    out = {}
    for d in {r["shown"] for r in rows if r["shown"] is not None}:
        doc = docs.get(d)
        if not doc:
            continue

        def placement_of(job_id):
            j = by_id.get(job_id)
            return ((j.get("result") or {}).get("placement") or (j.get("frozen") or {}).get("placement")) if j else None

        cands = [{"kind": "earlier", "label": "Earlier approved version", "blob": h["blob"], "job_id": h.get("job"),
                  "placement": placement_of(h.get("job"))} for h in reversed(doc.get("history") or []) if h.get("blob")]
        for j in jobs:
            if j.get("drawing_id") == doc["id"] and j["status"] == "review" and (j.get("result") or {}).get("blob"):
                cands.append({"kind": "redraw", "label": "Redraw waiting for review", "blob": j["result"]["blob"], "job_id": j["id"],
                              "placement": placement_of(j["id"]), "note": (j.get("request") or {}).get("note", "")})
        latest = by_id.get(doc.get("job_id"))   # the newest job asked for this drawing: still being made?
        pending = {"job_id": latest["id"], "status": latest["status"]} if latest and latest["id"] != doc.get("approved_job") \
            and latest["status"] in ("waiting", "queued", "running", "review") else None
        out[d] = {"id": doc["id"], "frame": d, "blob": doc.get("blob"), "job_id": doc.get("approved_job"), "pending": pending,
                  "placement": doc.get("placement"), "candidates": cands}
    return out


def swap_for(store, shot: dict, layer_id: str, at: int, blob: str) -> dict:
    """What `cell` takes as `swap` to show the picture `blob` in place of the drawing at frame `at` of a layer: the drawing's own
    earlier version or a redraw waiting for review (with the window it was approved or drawn for), never any other picture."""
    layer = next((l for l in shot.get("layers") or [] if l["id"] == layer_id and l.get("kind") == "cel"), None)
    if layer is None:
        raise SequenceError(f"no drawing layer {layer_id} in this shot")
    doc = next((x for x in reversed(store.list("drawings", shot_id=shot["id"], layer_id=layer_id)) if x["frame"] == int(at)), None)
    if doc is None:
        raise SequenceError(f"there is no drawing at frame {at} on “{layer['name']}”")
    if blob == doc.get("blob"):
        return {layer_id: {int(at): (blob, doc.get("placement"))}}
    info = _drawing_info(store, shot, layer, [{"shown": int(at)}])[int(at)]
    for c in info["candidates"]:
        if c["blob"] == blob:
            return {layer_id: {int(at): (blob, c.get("placement") or doc.get("placement"))}}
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


def _digest(store, shot, layers, start, end) -> str:
    docs = [[d["id"], d.get("blob"), d.get("placement"), len(d.get("history") or []), d.get("approved_job"), d.get("job_id")]
            for l in layers for d in store.list("drawings", shot_id=shot["id"], layer_id=l["id"])]
    sheets = []
    for l in layers:
        m = next((c for c in shot.get("cast") or [] if c["id"] == l.get("cast_id")), None)
        a = store.get("assets", m["asset_id"]) if m else None
        sheets.append({k: (v.get("approved") or {}).get("blob") for k, v in ((a or {}).get("views") or {}).items()})
    waiting = sorted((j["id"], j["status"]) for j in store.list("jobs", shot_id=shot["id"])
                     if j.get("drawing_id") and j["status"] in ("waiting", "queued", "running", "review"))
    raw = json.dumps([shot, docs, sheets, waiting, [l["id"] for l in layers], start, end], sort_keys=True, default=str)
    return hashlib.sha1(raw.encode()).hexdigest()


def review(store, shot: dict, layer_id: str | None = None, start: int = 0, end: int | None = None,
           max_frames: int = MAX_FRAMES) -> dict:
    """Judge a run of frames of a shot's cel layer (or of every character layer) from the drawn pixels. Returns
    {shot_id, shot, fps, start, end, frames, layers: [{id, name, cast, rows, drawings}], flags, counts, summary, limits,
    thresholds}: every flag has its frames, kind, severity, a plain sentence and a suggested redraw (action) with a note."""
    layers = cel_layers(shot, layer_id)
    duration = int(shot["duration"])
    start = 0 if start is None else int(start)
    end = duration - 1 if end is None else int(end)
    if duration < 1 or start < 0 or start > end or end >= duration:
        raise SequenceError(f"frames run from 0 to {duration - 1} in this shot; ask for a start and an end inside them")
    if (end - start + 1) > max_frames:
        raise SequenceError(f"that is {end - start + 1} frames; review at most {max_frames} at a time (a shorter range, e.g. start "
                            f"{start}, end {start + max_frames - 1}, then the next)")
    key = _digest(store, shot, layers, start, end)
    with _LOCK:
        if key in _RESULTS:
            _RESULTS.move_to_end(key)
            return _RESULTS[key]
    cache: dict = {}
    out_layers, flags = [], []
    for layer in layers:
        member = _member(shot, layer)
        rows = shown(store, shot, layer, start, end, cache)
        info = _drawing_info(store, shot, layer, rows)
        sheet, _blob = _sheet_palette(store, shot, layer)
        k = _scale(shot, member, layer, start, end)
        m = _measure(store, shot, layer, member, rows, k, cache)
        r = _Review(store, shot, layer, rows, cache, sheet, info, m["size"], k)
        r.missing()
        if any(x["shown"] is not None for x in rows):
            r.silhouette()
            r.colours()
            r.design()
            r.scale()
            r.contact()
        r.finish()
        window = _window(shot, rows, m["size"], k)
        flags += r.flags
        out_layers.append({"id": layer["id"], "name": layer["name"], "cast": member["name"], "cast_id": member["id"],
                           "carry": bool(layer.get("carry")), "part": layer.get("part"), "sheet": bool(sheet),
                           "window": window,
                           "rows": [{k_: v for k_, v in row.items() if k_ in ("f", "shown", "held", "cycle", "blob")} for row in rows],
                           "drawings": info})
    flags.sort(key=lambda x: (x["frame"], -x["score"]))
    for i, fl in enumerate(flags):
        fl["id"] = f"flag{i + 1}"
    counts = {s: sum(1 for x in flags if x["severity"] == s) for _, s in SEVERITY}
    result = {"shot_id": shot["id"], "shot": shot["name"], "fps": shot.get("fps", 24), "start": start, "end": end,
              "frames": end - start + 1, "layers": out_layers, "flags": flags, "counts": counts,
              "summary": _summary(flags, counts, start, end), "limits": LIMITS, "thresholds": THRESHOLDS}
    with _LOCK:
        _RESULTS[key] = result
        while len(_RESULTS) > 6:
            _RESULTS.popitem(last=False)
    return result


def _summary(flags, counts, start, end) -> str:
    where = f"frames {start}–{end}"
    if not flags:
        return f"Nothing flagged in {where}: the drawings hold together by these numbers. Look at the sheet anyway."
    parts = [f"{n} {s}" for s, n in counts.items() if n]
    return f"{len(flags)} flag{'s' if len(flags) != 1 else ''} in {where} ({', '.join(parts)})."


def _window(shot, rows, size, k):
    """The part of the frame to show for the run, [x, y, w, h] in frame pixels: the figure's boxes over the range, padded."""
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    boxes = [r["gf"] for r in rows if r.get("gf")]
    if not boxes:
        return [0, 0, W, H]
    x0, y0 = min(b["x0"] for b in boxes) / k, min(b["y0"] for b in boxes) / k
    x1, y1 = max(b["x1"] for b in boxes) / k, max(b["y1"] for b in boxes) / k
    pad = 0.12 * max(x1 - x0, y1 - y0)
    x0, y0, x1, y1 = max(0, x0 - pad), max(0, y0 - pad), min(W, x1 + pad), min(H, y1 + pad)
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
TAGS = {"silhouette": "pop", "palette": "colour", "contact": "slip", "scale": "size", "design": "model", "missing": "empty"}
_BACKDROP = "#e4e1da"


def _font(size: int):
    try:
        return ImageFont.load_default(size)
    except TypeError:   # Pillow without FreeType
        return ImageFont.load_default()


def cell(store, shot: dict, layers: list, f: int, window, width: int, backdrop: str = "shot", overlay: float = 0.0,
         swap: dict | None = None, cache: dict | None = None) -> Image.Image:
    """Frame f of the given cel layers over the shot's backgrounds (or a plain ground), cut to `window` ([x, y, w, h] frame
    pixels) and `width` pixels wide, with the mannequins faintly over them when overlay > 0. swap {layer_id: {drawing frame:
    (blob, placement)}} shows those pictures in place of the layer's own (a candidate, to compare with it)."""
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
        frames, by = drawings_of(store, shot["id"], layer["id"], use)
        if swap and layer["id"] in swap:
            by = {**by, **{d: v for d, v in swap[layer["id"]].items()}}
            use[("drawings", shot["id"], layer["id"])] = (sorted(set(frames) | set(by)), by)
    view = {**shot, "layers": ground + [{**l, "visible": True} for l in layers], "transition_in": None, "transition_out": None}
    img = compose.render_frame(store, view, f, "final", full, use, rig=overlay)
    pic = img.crop((round(wx * s), round(wy * s), round((wx + ww) * s), round((wy + wh) * s)))
    target = (max(8, round(width)), max(8, round(width * wh / ww)))
    return pic if pic.size == target else pic.resize(target, Image.LANCZOS)


def _layout(n: int, ratio: float, width: int, label_h: int, pad: int):
    """(columns, cell width, cell height) for n cells of height/width `ratio` in a sheet about `width` wide: as many columns as
    make the whole sheet close to 3:2, so a tall cut-out (a standing figure) goes in more columns than a wide one (a walk)."""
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


def sheet(store, shot: dict, result: dict, overlay: bool = False, backdrop: str = "shot", width: int = 1280,
          cache: dict | None = None) -> Image.Image:
    """The contact sheet: the frames of the review side by side in order, each with its number (and the drawing it shows when
    that is another frame), flagged frames outlined in the colour of their worst flag and tagged with its kind."""
    if backdrop not in BACKDROPS:
        raise SequenceError("backdrop is shot (the shot's background) or plain")
    layers = [next(l for l in shot["layers"] if l["id"] == x["id"]) for x in result["layers"]]
    frames = list(range(result["start"], result["end"] + 1))[:SHEET_FRAMES]
    n = len(frames)
    window = _merge_windows([x["window"] for x in result["layers"] if x.get("window")], shot)
    label_h, pad = 18, 4
    cols, cw, ch = _layout(n, window[3] / window[2], width, label_h, pad)
    rows_n = math.ceil(n / cols)
    img = Image.new("RGB", (cols * (cw + pad) + pad, rows_n * (ch + label_h + pad) + pad), (30, 30, 34))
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
    shown_at = {}
    for x in result["layers"]:
        for row in x["rows"]:
            shown_at.setdefault(row["f"], row["shown"])
    use = cache if cache is not None else {}
    for i, f in enumerate(frames):
        cx, cy = pad + (i % cols) * (cw + pad), pad + (i // cols) * (ch + label_h + pad)
        pic = cell(store, shot, layers, f, window, cw, backdrop, 0.5 if overlay else 0.0, None, use)
        img.paste(pic.resize((cw, ch), Image.LANCZOS), (cx, cy + label_h))
        flag = worst.get(f)
        if flag:
            col = COLOURS[flag[1]]
            for t in range(3):
                draw.rectangle([cx - 1 + t, cy + label_h - 1 + t, cx + cw - t, cy + label_h + ch - t], outline=col)
        d = shown_at.get(f)
        label = f"f{f}" + (f" · d{d}" if d is not None and d != f else "" if d is not None else " · none")
        draw.text((cx + 2, cy + 1), label, font=font, fill=(235, 235, 235))
        if flag:
            text = " ".join(tags[f][:2])
            tw = draw.textlength(text, font=small)
            draw.rectangle([cx + cw - tw - 8, cy + 1, cx + cw, cy + label_h - 1], fill=COLOURS[flag[1]])
            draw.text((cx + cw - tw - 4, cy + 3), text, font=small, fill=(255, 255, 255))
    return img


def _merge_windows(windows: list, shot: dict) -> list:
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    if not windows:
        return [0, 0, W, H]
    x0, y0 = min(w[0] for w in windows), min(w[1] for w in windows)
    x1, y1 = max(w[0] + w[2] for w in windows), max(w[1] + w[3] for w in windows)
    return [x0, y0, x1 - x0, y1 - y0]
