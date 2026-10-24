"""Layer effects that work on a layer's pixels: blur (depth of field) and glow (bloom). docs/design.md "Effects".

compose.render_frame applies them to a layer's picture where it lands in the output (after its placement, a face part's cut and its
motion blur) and before the layer's flash, opacity and blend. web/js/compositor-fx.js is the browser's twin: it takes the same steps
with the same arithmetic (Pillow's own reduction, box blur and bilinear enlargement, ported), so a preview and an export agree within a
level or two of 255 (tests/test_layer_fx.py runs both).

  blur  sigma, frame pixels (a number, or keys [{f, v, ease}]): a Gaussian of that standard deviation over the picture, the frame's
        edge pixels repeated outward (a plate that ends at the frame edge does not darken there; a figure cut by it stays cut)
  glow  {threshold, radius, strength, tint} (each number may be keys): the picture's bright parts (straight luminance above
        `threshold`, ramping up to full at white; `tint` recolours them, as bright as they are) blurred by `radius` frame pixels and
        added over the layer as light, `strength` times, at the layer's opacity

A blur of s output pixels is worked out on cells of d x d pixels, d = clamp(floor(s / 2), 1, 6) (`cell`): the cells' mean, Pillow's
GaussianBlur(s / d) on them (three passes of an extended box blur), enlarged back bilinearly. Within the picture that is within a few
levels of a full-resolution blur, at up to 36 times less work.
"""

import math
import threading
from collections import OrderedDict

import numpy as np
from PIL import Image, ImageColor, ImageFilter

from . import timing
from .model import EASES

BLUR_MAX = 200.0        # frame pixels
BLUR_MIN = 0.25         # output pixels: a softer blur than this is none
CELL_MAX = 6            # the largest cell a blur is worked out on
GLOW_DEFAULT = {"threshold": 0.6, "radius": 24.0, "strength": 1.0, "tint": None}
GLOW_RANGE = {"threshold": (0.0, 0.99), "radius": (0.5, 400.0), "strength": (0.0, 10.0)}
LUMA16 = (13933, 46871, 4732)   # Rec. 709 (0.2126, 0.7152, 0.0722) in 16-bit fixed point: they sum to 65536

BLUR_WORDS = ("blur is how soft the layer is, in frame pixels: a number from 0 to 200, or keys [{f, v, ease}] to change it over "
              "time (null or 0: none)")
GLOW_WORDS = ("glow is {threshold: 0 to 0.99, how bright a part must be to glow (0.6), radius: 0.5 to 400 frame pixels, how far "
              "its light spreads (24), strength: 0 to 10 (1), tint: '#rrggbb' or null (the glow's own colour, else the colours of "
              "what glows)}; each number may be keys [{f, v, ease}]; null removes it")


# Values ------------------------------------------------------------------------------------------------------------------------------
def value(v, f: float, default: float = 0.0) -> float:
    """A number, or keys [{f, v, ease}] (in frame order) at frame f; `default` for None."""
    if v is None:
        return float(default)
    if isinstance(v, (int, float)):
        return float(v)
    return float(timing.track(v, f, default))


def blur_at(layer: dict, f: float) -> float:
    """The layer's blur (frame pixels) at frame f."""
    return max(0.0, value(layer.get("blur"), f, 0.0))


def tint_rgb(tint):
    """'#rrggbb' as (r, g, b) in 0..1, None for none."""
    if not tint:
        return None
    r, g, b = ImageColor.getrgb(str(tint))[:3]
    return (r / 255.0, g / 255.0, b / 255.0)


def glow_at(layer: dict, f: float):
    """The layer's glow at frame f: {threshold, radius (frame pixels), strength, tint ((r, g, b) 0..1 or None)}, None when it has none
    or it adds nothing."""
    g = layer.get("glow")
    if not isinstance(g, dict):
        return None
    out = {k: value(g.get(k), f, GLOW_DEFAULT[k]) for k in ("threshold", "radius", "strength")}
    if out["strength"] <= 0 or out["radius"] <= 0:
        return None
    out["threshold"] = min(GLOW_RANGE["threshold"][1], max(0.0, out["threshold"]))
    out["tint"] = tint_rgb(g.get("tint"))
    return out


# Checking what is asked for ------------------------------------------------------------------------------------------------------------
def _number(v, lo, hi, words):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) or not lo <= float(v) <= hi:
        raise ValueError(words)
    return float(v)


def _keys(v, lo, hi, words):
    """Keys [{f, v, ease}] checked and put in frame order (one key per frame; the last one given wins)."""
    if not isinstance(v, list) or not v:
        raise ValueError(words)
    out = []
    for k in v:
        if not isinstance(k, dict) or "f" not in k or "v" not in k:
            raise ValueError(words)
        try:
            f = int(k["f"])
        except (TypeError, ValueError):
            raise ValueError(words) from None
        if f < 0 or f != k["f"]:
            raise ValueError(words + "; a key's f is a whole frame number, 0 or more")
        ease = k.get("ease", "linear")
        if ease not in EASES:
            raise ValueError(f"a key's ease is one of {', '.join(EASES)}")
        out = timing.upsert_key(out, {"f": f, "v": _number(k["v"], lo, hi, words), "ease": ease})
    return out


def _amount(v, lo, hi, words):
    """A number or keys."""
    return _keys(v, lo, hi, words) if isinstance(v, list) else _number(v, lo, hi, words)


def clean_blur(v):
    """A layer's `blur` as asked for, checked: None (no blur), a number of frame pixels or keys. Raises ValueError in plain words."""
    if v is None or v == 0 or v == []:
        return None
    return _amount(v, 0.0, BLUR_MAX, BLUR_WORDS)


def clean_glow(v, old=None):
    """A layer's `glow` as asked for, merged into the one it has (`old`) by field and checked; None removes it. Raises ValueError in
    plain words."""
    if v is None or v is False:
        return None
    if v is True:
        v = {}
    if not isinstance(v, dict):
        raise ValueError(GLOW_WORDS)
    bad = set(v) - set(GLOW_DEFAULT)
    if bad:
        raise ValueError(f"glow has no {', '.join(sorted(bad))}: " + GLOW_WORDS)
    out = {**GLOW_DEFAULT, **(old if isinstance(old, dict) else {}), **v}
    for k, (lo, hi) in GLOW_RANGE.items():
        if out[k] is None:
            out[k] = GLOW_DEFAULT[k]
        out[k] = _amount(out[k], lo, hi, GLOW_WORDS)
    if out["tint"] is not None:
        if not isinstance(out["tint"], str) or len(out["tint"]) != 7 or out["tint"][0] != "#":
            raise ValueError("a glow's tint is a colour '#rrggbb', or null for the colours of what glows")
        try:
            int(out["tint"][1:], 16)
        except ValueError:
            raise ValueError("a glow's tint is a colour '#rrggbb', or null for the colours of what glows") from None
        out["tint"] = out["tint"].lower()
    return out


# The pixels ----------------------------------------------------------------------------------------------------------------------------
def cell(s: float) -> int:
    """Pixels per side of the cells a blur of s output pixels is worked out on."""
    return max(1, min(CELL_MAX, int(s // 2)))


def reach(s: float) -> int:
    """How far (output pixels) a blur of s carries a picture's pixels, with room to spare: the three boxes, the cells and the
    enlargement."""
    return math.ceil(3 * s) + 4 * cell(s) + 2


def region(box, s: float, ow: int, oh: int) -> tuple:
    """The part [x0, y0, x1, y1) of an ow x oh output a blur of s works on, for a picture whose pixels are within box (x0, y0, x1, y1):
    the box grown by the blur's reach, in whole cells counted from the output's top-left corner, cut at its top and left edges and at its
    right and bottom ones rounded up to whole cells (the cells past them repeat its last column and row)."""
    d, r = cell(s), reach(s)
    x0, y0 = max(0, (box[0] - r) // d * d), max(0, (box[1] - r) // d * d)
    x1 = min(-(-ow // d) * d, -(-(box[2] + r) // d) * d)
    y1 = min(-(-oh // d) * d, -(-(box[3] + r) // d) * d)
    return int(x0), int(y0), int(x1), int(y1)


def canvas(x: int, y: int, px: np.ndarray, reg, ow: int, oh: int) -> np.ndarray:
    """The region `reg` of the output as an array with the picture px (its top-left at (x, y)) in it, transparent elsewhere, and the
    output's last column and row repeated where the region reaches past its right and bottom edges."""
    x0, y0, x1, y1 = reg
    out = np.zeros((y1 - y0, x1 - x0, 4), np.uint8)
    h, w = px.shape[:2]
    ax0, ay0, ax1, ay1 = max(x, x0), max(y, y0), min(x + w, x1, ow), min(y + h, y1, oh)
    if ax1 > ax0 and ay1 > ay0:
        out[ay0 - y0:ay1 - y0, ax0 - x0:ax1 - x0] = px[ay0 - y:ay1 - y, ax0 - x:ax1 - x]
    if x1 > ow > x0:
        out[:, ow - x0:] = out[:, ow - x0 - 1:ow - x0]
    if y1 > oh > y0:
        out[oh - y0:] = out[oh - y0 - 1:oh - y0]
    return out


def soft(a: np.ndarray, s: float) -> np.ndarray:
    """A Gaussian blur of s output pixels of a premultiplied RGBA array whose sides are whole cells (`region`): the cells' mean, Pillow's
    GaussianBlur(s / d), enlarged back bilinearly (Pillow's resize). The array's edges repeat outward."""
    d = cell(s)
    im = Image.fromarray(np.ascontiguousarray(a), "RGBa")
    if d > 1:
        im = im.reduce(d)
    im = im.filter(ImageFilter.GaussianBlur(s / d))
    if d > 1:
        im = im.resize((a.shape[1], a.shape[0]), Image.BILINEAR)
    return np.asarray(im)


def bright(a: np.ndarray, threshold: float, tint=None) -> np.ndarray:
    """The parts of a premultiplied RGBA picture that glow: each pixel times w = min(1, (L - threshold) / (1 - threshold)) where its
    straight luminance L = Y / (65536 A) is above the threshold, Y = 13933 R + 46871 G + 4732 B (Rec. 709 in 16-bit fixed point, of the
    premultiplied bytes) and A its alpha; with a tint (r, g, b in 0..1) the colour is the tint times Y / 65536 times w. Rounded half up;
    alpha is the largest of r, g and b (the light is added: alpha is never used). Only the pixels above the threshold are worked on."""
    out = np.zeros(a.shape, np.uint8)
    y = a[..., 0].astype(np.uint32) * LUMA16[0]
    y += a[..., 1].astype(np.uint32) * LUMA16[1]
    y += a[..., 2].astype(np.uint32) * LUMA16[2]
    alpha = a[..., 3]
    rows, cols = np.nonzero(y > np.float64(threshold) * 65536.0 * alpha)
    if not len(rows):
        return out
    ys, al = y[rows, cols].astype(np.float64), alpha[rows, cols].astype(np.float64)
    w = np.minimum(1.0, (ys / (65536.0 * al) - threshold) / (1.0 - threshold))
    if tint is None:
        rgb = a[rows, cols, :3].astype(np.float64) * w[:, None]
    else:
        rgb = (ys / 65536.0 * w)[:, None] * np.asarray(tint, np.float64)
    v = np.minimum(255.0, np.floor(rgb + 0.5)).astype(np.uint8)
    out[rows, cols, :3] = v
    out[rows, cols, 3] = v.max(axis=1)
    return out


def _cut(a: np.ndarray, reg, ow: int, oh: int) -> np.ndarray:
    """The part of a region's array that is in the output (the cells past its right and bottom edges are not shown)."""
    x0, y0, x1, y1 = reg
    return a[:min(y1, oh) - y0, :min(x1, ow) - x0]


_FX: OrderedDict = OrderedDict()   # (picture, matrix, effects, size) -> what apply() answered, for layers that hold still
_FX_LOCK = threading.Lock()
FX_BUDGET = 192 << 20


def apply(x: int, y: int, px: np.ndarray, ow: int, oh: int, blur: float = 0.0, glow=None, key=None):
    """A layer's picture (premultiplied RGBA px, its top-left at (x, y) of an ow x oh output) blurred by `blur` output pixels, and the
    light its glow (glow_at, with radius in output pixels) adds before its strength: ((x, y, px), light), light (x, y, rgb uint8 array)
    or None (add_light adds it). key: what identifies the picture, where it lands and the effects (a still picture through one matrix),
    to keep the answer for the next frame."""
    if key is not None:
        with _FX_LOCK:
            hit = _FX.get(key)
            if hit is not None:
                _FX.move_to_end(key)
                return hit[0]
    h, w = px.shape[:2]
    if blur >= BLUR_MIN:
        reg = region((x, y, x + w, y + h), blur, ow, oh)
        px = _cut(soft(canvas(x, y, px, reg, ow, oh), blur), reg, ow, oh)
        x, y = reg[0], reg[1]
        h, w = px.shape[:2]
    light = None
    if glow and glow["strength"] > 0 and glow["radius"] >= BLUR_MIN:
        s = glow["radius"]
        reg = region((x, y, x + w, y + h), s, ow, oh)
        g = _cut(soft(canvas(x, y, bright(px, glow["threshold"], glow["tint"]), reg, ow, oh), s), reg, ow, oh)
        if g[..., 3].any():
            light = (reg[0], reg[1], np.ascontiguousarray(g[..., :3]))
    out = ((x, y, px), light)
    if key is not None:
        cost = px.nbytes + (light[2].nbytes if light else 0)
        with _FX_LOCK:
            _FX[key] = (out, cost)
            total = sum(v[1] for v in _FX.values())
            while total > FX_BUDGET and len(_FX) > 1:
                total -= _FX.popitem(last=False)[1][1]
    return out


def add_light(out: np.ndarray, light, strength: float, opacity: float):
    """Add a glow's light (apply()) to the opaque float picture `out` (0..255) in place: min(255, strength x the blurred bright parts)
    at the layer's opacity, clipped at white."""
    lx, ly, rgb = light
    h, w = rgb.shape[:2]
    oh, ow = out.shape[:2]
    x1, y1 = min(ow, lx + w), min(oh, ly + h)
    if x1 <= lx or y1 <= ly or opacity <= 0:
        return
    src, view = rgb[:y1 - ly, :x1 - lx], out[ly:y1, lx:x1]
    if strength <= 1:   # (strength x 255 is never over 255)
        view += src * np.float32(strength * opacity)
    else:
        add = src * np.float32(strength)
        np.minimum(add, 255, out=add)
        if opacity < 1:
            add *= np.float32(opacity)
        view += add
    np.minimum(view, 255, out=view)
