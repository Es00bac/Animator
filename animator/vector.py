"""Vector layers: shapes, text, speed lines, rain and glows drawn onto a transparent frame-sized canvas.

Shapes follow docs/design.md ("Vector shapes"): {type, geometry, fill, stroke, stroke_width, opacity,
from, to, keys} in frame pixel coordinates (the shot's width x height). A shape is visible for
from <= f < to. `keys` animates any numeric (or list) field: {field: [{f, v, ease}]}.

Defaults: rect, ellipse, polygon and text are filled white (fill null = no fill) and have no stroke;
line, polyline and path are stroked white and not filled; stroke_width is 4. Text is anchored at (x, y)
horizontally by `align` (left, center, right) and at the vertical middle of the text block. Text may also name a
`font` (an installed family, animator/fonts.py) and a CSS `weight`, give a `shadow` {dx, dy, blur, color, opacity}
(blur is a Gaussian standard deviation in frame pixels), `reveal` (how many characters show: a typewriter) and `baseline`
(y is the alphabetic baseline, not the middle between ascender and descender, which depends on the font's own metrics and
on who reads them: a line then stands in the same place whatever the font and the renderer). Text is set plain: no kerning
and no optional ligatures, because Pillow without libraqm cannot shape and the browser twin then draws it the same way
(PLAIN below). Titles and credits (animator/titles.py) are made of such shapes.
Speed lines are radial wedges around (cx, cy), re-randomized from `seed` on every cadence step
(`layer["step"]`) so they flicker on twos or threes like hand-drawn ones.

Two lighting effects are drawn straight on the output pixel grid instead of the supersampled pen:
  rain {x, y, w, h, count, angle, length, length_jitter, width, speed, speed_jitter, color, seed}
      falling streaks that wrap around the area so the density never changes (rain_streaks, rain_travel);
  glow {cx, cy, r, ry, color, falloff}
      a soft light pool, alpha = opacity * (1 - d) ** falloff at normalized distance d (glow_alpha).
The browser twin (web/js/stage-vector.js) computes the same streak geometry and glow curve.
"""

import functools
import math
import random
import threading
import zlib

import numpy as np
from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFilter, ImageFont
from PIL import features as _pil_features

from . import fonts, timing

TEXT_FONTS = ("DejaVuSans.ttf", "LiberationSans-Regular.ttf", "Arial.ttf")
_TEXT_LOCK = threading.Lock()  # FreeType faces are shared between frames, so one text draw at a time
# Text is laid out plain: glyph advances only, no kerning and no optional ligatures. Pillow built without libraqm can do
# nothing else, and a browser would kern (and ligate "fi") by default, so web/js/stage-vector.js turns both off to put every
# letter where the export puts it. With libraqm the same is asked of it explicitly, so the two stay equal in any build.
PLAIN = ["-kern", "-liga", "-clig"] if _pil_features.check("raqm") else None
_BAD_SHAPE = (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, OSError)


@functools.lru_cache(maxsize=96)
def _font(size: int, family: str | None = None, weight: int = 400):
    """The face for text: the installed `family` at `weight` when it opens, else DejaVu Sans / Liberation Sans / Arial.
    A variable font opens as the named instance fontconfig listed (its index carries the instance), which is the very
    face the browser takes for that family and weight: its other axes, an optical size included, stay as the instance has them."""
    if family:
        found = fonts.face(family, weight)
        if found:
            try:
                return ImageFont.truetype(found[0], size, index=found[1])
            except OSError:
                pass
    for name in TEXT_FONTS:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:  # Pillow without FreeType: a fixed-size bitmap font
        return ImageFont.load_default()


def _color(value, default=None):
    if value is None:
        return default
    try:
        return ImageColor.getrgb(str(value))[:3]
    except ValueError:
        return default


def _points(v):
    if not v:
        return []
    if isinstance(v[0], (int, float)):
        return [(float(a), float(b)) for a, b in zip(v[0::2], v[1::2])]
    if isinstance(v[0], dict):
        return [(float(p["x"]), float(p["y"])) for p in v]
    return [(float(p[0]), float(p[1])) for p in v]


def _animate(shape: dict, f: float) -> dict:
    s = dict(shape)
    for field, keys in (shape.get("keys") or {}).items():
        if keys:
            s[field] = timing.track(sorted(keys, key=lambda k: k["f"]), f, s.get(field))
    return s


def _visible(s: dict, f: float) -> bool:
    lo, hi = s.get("from"), s.get("to")
    return (lo is None or f >= lo) and (hi is None or f < hi)


def _arc(cx, cy, rx, ry, a0, a1, n):
    return [(cx + rx * math.cos(a0 + (a1 - a0) * i / n), cy + ry * math.sin(a0 + (a1 - a0) * i / n))
            for i in range(n + 1)]


def _rect(s, k):
    x, y, w, h = (float(s.get(n, 0)) * k for n in ("x", "y", "w", "h"))
    r = min(max(float(s.get("radius", 0) or 0) * k, 0.0), abs(w) / 2, abs(h) / 2)
    if r < 0.5:
        return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    n = max(4, min(24, int(r / 3)))
    return (_arc(x + w - r, y + r, r, r, -math.pi / 2, 0, n) + _arc(x + w - r, y + h - r, r, r, 0, math.pi / 2, n)
            + _arc(x + r, y + h - r, r, r, math.pi / 2, math.pi, n) + _arc(x + r, y + r, r, r, math.pi, 1.5 * math.pi, n))


def _polygon(s, k):
    return [(x * k, y * k) for x, y in _points(s.get("points"))]


def _ellipse(s, k):
    cx, cy, rx, ry = (float(s.get(n, 0)) * k for n in ("cx", "cy", "rx", "ry"))
    n = max(16, min(512, int(2 * math.pi * max(abs(rx), abs(ry)) / 3)))
    return _arc(cx, cy, rx, ry, 0, 2 * math.pi, n)[:-1]


def _bezier(pts):
    length = sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))
    n = max(8, min(96, int(length / 5)))
    out = []
    for i in range(1, n + 1):
        t = i / n
        q = list(pts)
        while len(q) > 1:
            q = [((1 - t) * a[0] + t * b[0], (1 - t) * a[1] + t * b[1]) for a, b in zip(q, q[1:])]
        out.append(q[0])
    return out


def _path(commands, k):
    """Flatten M/L/Q/C/Z commands into [(points, closed)] subpaths (scaled by k)."""
    subs, cur, start = [], [], None
    for cmd in commands or []:
        op = str(cmd[0]).upper()
        nums = [float(v) * k for v in cmd[1:]]
        if op == "M":
            if len(cur) > 1:
                subs.append((cur, False))
            cur = [(nums[0], nums[1])]
            start = cur[0]
        elif op == "L" and cur:
            cur.append((nums[0], nums[1]))
        elif op == "Q" and cur:
            cur += _bezier([cur[-1], (nums[0], nums[1]), (nums[2], nums[3])])
        elif op == "C" and cur:
            cur += _bezier([cur[-1], (nums[0], nums[1]), (nums[2], nums[3]), (nums[4], nums[5])])
        elif op == "Z" and cur:
            subs.append((cur, True))
            cur = [start]
    if len(cur) > 1:
        subs.append((cur, False))
    return subs


def _speedlines(s, f, step, W, H, k):
    cx, cy = float(s.get("cx", W / 2)) * k, float(s.get("cy", H / 2)) * k
    count = max(1, min(400, int(s.get("count", 48))))
    inner = float(s.get("inner", min(W, H) * 0.25)) * k
    outer = float(s.get("outer", math.hypot(W, H) * 0.6)) * k
    width = float(s.get("width", 6)) * k
    seed = zlib.crc32(f"{s.get('seed', 0)}:{int(f) // step}".encode())
    rng = random.Random(seed)
    wedges = []
    for i in range(count):
        a = 2 * math.pi * (i + rng.random()) / count
        r0, r1 = inner * rng.uniform(1.0, 1.4), outer * rng.uniform(0.75, 1.0)
        hw = width * rng.uniform(0.5, 1.5) / 2
        ca, sa = math.cos(a), math.sin(a)
        wedges.append([(cx + r0 * ca, cy + r0 * sa), (cx + r1 * ca - hw * sa, cy + r1 * sa + hw * ca),
                       (cx + r1 * ca + hw * sa, cy + r1 * sa - hw * ca)])
    return wedges


class _Pen:
    """Paints shape operations onto an RGBA image whose top-left is (ox, oy) in canvas coordinates."""

    def __init__(self, image, ox=0, oy=0):
        self.im, self.d, self.ox, self.oy = image, ImageDraw.Draw(image), ox, oy

    def _p(self, pts):
        return [(x - self.ox, y - self.oy) for x, y in pts]

    def fill(self, polys, color):
        if len(polys) == 1:
            self.d.polygon(self._p(polys[0]), fill=color)
            return
        mask = None  # even-odd across subpaths, so a ring drawn as two circles has a hole
        for pts in polys:
            m = Image.new("1", self.im.size, 0)
            ImageDraw.Draw(m).polygon(self._p(pts), fill=1)
            mask = m if mask is None else ImageChops.logical_xor(mask, m)
        self.im.paste(color + (255,), (0, 0), mask.convert("L"))

    def stroke(self, pts, closed, width, color):
        w = max(1, round(width))
        if len(pts) < 2:
            return
        self.d.line(self._p(pts + (pts[:2] if closed else [])), fill=color, width=w, joint="curve")
        if w > 2 and not closed:
            for x, y in self._p([pts[0], pts[-1]]):
                self.d.ellipse([x - w / 2, y - w / 2, x + w / 2, y + w / 2], fill=color)

    def text(self, x, y, text, font, anchor, align, color, sw, sc, shadow=None):
        if shadow:
            self._shadow(x, y, text, font, anchor, align, sw, shadow)
        with _TEXT_LOCK:
            self.d.text((x - self.ox, y - self.oy), text, font=font, fill=color, anchor=anchor, align=align,
                        stroke_width=sw, stroke_fill=sc, features=PLAIN)

    def _shadow(self, x, y, text, font, anchor, align, sw, shadow):
        """The text (outline included) offset by (dx, dy), blurred by a Gaussian of standard deviation `blur`, in the
        shadow's color at its opacity, composited under the text. All numbers are canvas pixels."""
        dx, dy, blur, color, opacity = shadow
        if opacity <= 0:
            return
        x, y = x + dx, y + dy
        with _TEXT_LOCK:
            l, t, r, b = ImageDraw.Draw(Image.new("L", (1, 1))).textbbox((x, y), text, font=font, anchor=anchor,
                                                                          align=align, stroke_width=sw, features=PLAIN)
        m = math.ceil(3 * blur) + 2
        x0, y0 = math.floor(l) - m, math.floor(t) - m
        w, h = math.ceil(r) + m - x0, math.ceil(b) + m - y0
        if w <= 0 or h <= 0 or w * h > 60_000_000:
            return
        mask = Image.new("L", (w, h), 0)
        with _TEXT_LOCK:
            ImageDraw.Draw(mask).text((x - x0, y - y0), text, font=font, fill=255, anchor=anchor, align=align,
                                      stroke_width=sw, stroke_fill=255, features=PLAIN)
        if blur > 0:
            mask = mask.filter(ImageFilter.GaussianBlur(blur))
        if opacity < 1:
            mask = mask.point(lambda a: int(a * opacity + 0.5))
        layer = Image.new("RGBA", (w, h), color + (0,))
        layer.putalpha(mask)
        left, top = x0 - self.ox, y0 - self.oy
        cx0, cy0 = max(0, left), max(0, top)
        cx1, cy1 = min(self.im.width, left + w), min(self.im.height, top + h)
        if cx1 > cx0 and cy1 > cy0:
            self.im.alpha_composite(layer.crop((cx0 - left, cy0 - top, cx1 - left, cy1 - top)), (cx0, cy0))


def _shadow(spec, k):
    """A text shape's shadow as (dx, dy, blur, rgb, opacity) in canvas pixels (k per frame pixel), or None."""
    if not isinstance(spec, dict):
        return None
    return (float(spec.get("dx", 0)) * k, float(spec.get("dy", 0)) * k, max(0.0, float(spec.get("blur", 0))) * k,
            _color(spec.get("color"), (0, 0, 0)), max(0.0, min(1.0, float(spec.get("opacity", 0.5)))))


def _ops(s: dict, f: float, step: int, W: int, H: int, k: float) -> list:
    """Drawing operations for one animated shape: ("fill", polys, color), ("stroke", pts, closed, w, color),
    ("text", x, y, text, font, anchor, align, color, stroke_w, stroke_color)."""
    kind = s.get("type")
    open_default = "#ffffff" if kind == "line" or (kind in ("polyline", "path") and not s.get("fill")) else None
    stroke = _color(s["stroke"] if "stroke" in s else open_default)
    width = float(s.get("stroke_width", 4) or 0) * k
    closed_fill = _color(s["fill"] if "fill" in s else "#ffffff", None)
    ops = []
    if kind == "speedlines":
        color = _color(s.get("color"), (0, 0, 0))
        return [("fill", [w], color) for w in _speedlines(s, f, step, W, H, k)]
    if kind == "text":
        text = str(s.get("text", ""))
        base = float(s.get("font_size", 48))
        size = max(1, round(base * k))
        family = s.get("font") if isinstance(s.get("font"), str) and s.get("font").strip() else None
        font = _font(size, family, int(s.get("weight") or 400))
        align = s.get("align") if s.get("align") in ("left", "center", "right") else "left"
        row = "s" if s.get("baseline") else "m"
        anchor = {"left": "l" + row, "center": "m" + row, "right": "r" + row}[align]
        x, y = float(s.get("x", 0)) * k, float(s.get("y", 0)) * k
        if s.get("reveal") is not None:  # a typewriter: the first n characters, placed as the whole line would be
            chars = list(text)
            n = max(0, min(len(chars), math.floor(float(s["reveal"]) + 1e-9)))
            if n == 0:
                return []
            with _TEXT_LOCK:
                full = font.getlength(text, features=PLAIN)
            x -= {"left": 0.0, "center": 0.5, "right": 1.0}[align] * full
            text, align, anchor = "".join(chars[:n]), "left", "l" + row
        sw = round(width) if stroke else 0
        return [("text", x, y, text, font, anchor, align, closed_fill or (255, 255, 255), sw, stroke, _shadow(s.get("shadow"), k))]
    if kind in ("rect", "ellipse", "polygon"):
        pts = {"rect": _rect, "ellipse": _ellipse, "polygon": _polygon}[kind](s, k)
        if closed_fill and len(pts) >= 3:
            ops.append(("fill", [pts], closed_fill))
        if stroke and width > 0 and len(pts) >= 2:
            ops.append(("stroke", pts, True, width, stroke))
    elif kind in ("line", "polyline"):
        pts = [(x * k, y * k) for x, y in _points(s.get("points"))]
        fill = _color(s.get("fill"))
        if fill and kind == "polyline" and len(pts) >= 3:
            ops.append(("fill", [pts], fill))
        if stroke and width > 0:
            ops.append(("stroke", pts, False, width, stroke))
    elif kind == "path":
        subs = _path(s.get("commands"), k)
        fill = _color(s.get("fill"))
        polys = [p for p, _ in subs if len(p) >= 3]
        if fill and polys:
            ops.append(("fill", polys, fill))
        for pts, closed in subs:
            if stroke and width > 0:
                ops.append(("stroke", pts, closed, width, stroke))
    return ops


def _extent(ops, pad):
    xs, ys = [], []
    for op in ops:
        if op[0] == "fill":
            pts = [p for poly in op[1] for p in poly]
        elif op[0] == "stroke":
            pts = op[1]
        else:
            x, y, text, font, anchor, align = op[1:7]
            with _TEXT_LOCK:
                box = ImageDraw.Draw(Image.new("L", (1, 1))).textbbox((x, y), text, font=font, anchor=anchor,
                                                                         align=align, stroke_width=op[8], features=PLAIN)
            pts = [(box[0], box[1]), (box[2], box[3])]
            if op[10]:  # the shadow: the same box moved by (dx, dy) and grown by three standard deviations of the blur
                dx, dy, blur = op[10][:3]
                m = 3 * blur + 2
                pts += [(box[0] + dx - m, box[1] + dy - m), (box[2] + dx + m, box[3] + dy + m)]
        xs += [p[0] for p in pts]
        ys += [p[1] for p in pts]
    if not xs:
        return None
    return min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad


def _paint(pen: _Pen, ops):
    for op in ops:
        if op[0] == "fill":
            pen.fill(op[1], op[2])
        elif op[0] == "stroke":
            pen.stroke(*op[1:])
        else:
            pen.text(*op[1:])


# Rain and glow --------------------------------------------------------------------------------------------------
# Drawn straight on the output pixel grid (not on the supersampled pen), as a tile composited over the shapes
# before it. web/js/stage-vector.js repeats these constants, formulas and orders of operations: change both together.
RAIN_LEVELS = 12                     # a streak is this many equal segments, tail to head ...
RAIN_FADE = tuple(0.3 + 0.7 * i / (RAIN_LEVELS - 1) for i in range(RAIN_LEVELS))  # ... fading in from 0.3 to 1.0 of its alpha
RAIN_TAIL = 0.35                     # width at the tail end as a fraction of the width at the head
RAIN_MAX = 2000                      # most streaks a shape may ask for (`count` is clamped to it)
RAIN_POOL = 8000                     # most streaks simulated (a thin diagonal area needs extra for its density)


def _seed_text(v) -> str:
    """A seed as the text both sides hash: whole numbers without ".0" and null as "0" (JavaScript spells them so)."""
    if v is None:
        return "0"
    if isinstance(v, bool):
        return str(int(v))
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _num(s: dict, name: str, default: float) -> float:
    """A shape's number at this frame: missing or null is the default, anything not a finite number is an error."""
    v = s.get(name)
    v = float(default if v is None else v)
    if not math.isfinite(v):
        raise ValueError(f"{name} must be a finite number")
    return v


def _unit(v: float) -> float:
    """v clamped to 0..1."""
    return 0.0 if v < 0 else 1.0 if v > 1 else v


def _sum_track(keys: list, base: float, lo: int, hi: int) -> float:
    """Sum of a key track's value over the whole frames lo <= t < hi (keys sorted by frame; the value holds outside them)."""
    first, last = keys[0], keys[-1]
    a, b = math.ceil(first["f"]), math.ceil(last["f"])
    total = 0.0
    if min(hi, a) > lo:
        total += (min(hi, a) - lo) * float(first["v"])
    for t in range(max(lo, a), min(hi, b)):
        total += float(timing.track(keys, t, base))
    if hi > max(lo, b):
        total += (hi - max(lo, b)) * float(last["v"])
    return total


def rain_travel(shape: dict, frame: int) -> float:
    """Pixels a streak of speed factor 1 has fallen by `frame`: the shape's `speed` summed over the frames before it
    (speed x frame when `speed` has no keys; negative before frame 0). Summing keeps animated speeds smooth."""
    base = shape.get("speed")
    base = 60.0 if base is None else float(base)
    keys = (shape.get("keys") or {}).get("speed")
    if not keys:
        total = base * frame
    else:
        keys = sorted(keys, key=lambda k: k["f"])
        total = _sum_track(keys, base, 0, frame) if frame >= 0 else -_sum_track(keys, base, frame, 0)
    if not math.isfinite(total):
        raise ValueError("speed must be a finite number")
    return total


def rain_streaks(s: dict, travel: float, W: float, H: float) -> list:
    """Streaks of a `rain` shape (numbers already animated at the frame) after a fall of `travel` px (rain_travel).

    Returns [(head_x, head_y, tail_x, tail_y, half_width)] in frame pixels, one per simulated streak, wrapped into the
    area but not yet clipped to it. Each streak draws five numbers from Random(crc32("seed:rain")) in the order lane,
    phase, length, width, speed, so streak i never changes when `count` does. The fall direction is dir = (sin a, cos a)
    and the lanes run along (cos a, -sin a). docs/design.md ("Vector shapes") has the formulas.
    """
    x, y = _num(s, "x", 0), _num(s, "y", 0)
    w, h = _num(s, "w", W), _num(s, "h", H)
    count = max(0, min(RAIN_MAX, int(_num(s, "count", 260))))
    if w <= 0 or h <= 0 or count == 0:
        return []
    a = math.radians(_num(s, "angle", 12))
    length = max(0.0, _num(s, "length", 70))
    len_jit = _unit(_num(s, "length_jitter", 0.5))
    width = max(0.0, _num(s, "width", 1.6))
    spd_jit = _unit(_num(s, "speed_jitter", 0.3))
    sa, ca = math.sin(a), math.cos(a)
    half_u = (w * abs(ca) + h * abs(sa)) / 2          # half extent of the area across the fall direction
    half_v = (w * abs(sa) + h * abs(ca)) / 2          # ... and along it
    period = 2 * half_v + length * (1 + len_jit) + 2  # fall distance after which a streak is back at the top
    n = min(RAIN_POOL, int(count * 2 * half_u * period / (w * h) + 0.5))
    rng = random.Random(zlib.crc32(f"{_seed_text(s.get('seed'))}:rain".encode()))
    cx, cy = x + w / 2, y + h / 2
    out = []
    for _ in range(n):
        lane, phase, r_len, r_wid, r_spd = rng.random(), rng.random(), rng.random(), rng.random(), rng.random()
        u = (2 * lane - 1) * half_u
        q = phase * period + (1 + spd_jit * (2 * r_spd - 1)) * travel
        v = q - math.floor(q / period) * period - half_v - 1
        ln = length * (1 + len_jit * (2 * r_len - 1))
        hx, hy = cx + u * ca + v * sa, cy - u * sa + v * ca
        out.append((hx, hy, hx - ln * sa, hy - ln * ca, width * (0.35 + 0.3 * r_wid)))
    return out


def glow_alpha(d, falloff: float = 2.0):
    """Alpha of a glow at normalized distance d (0 at the center, 1 at the edge), before the shape's opacity:
    (1 - d) ** falloff clamped to 0..1 (a hard-edged disc when falloff is 0). Works on numbers and numpy arrays."""
    t = np.clip(1 - np.asarray(d), 0, 1)
    p = max(0.0, float(falloff))
    if p == 0:
        return (t > 0).astype(t.dtype)
    return t if p == 1 else t * t if p == 2 else t ** p


def _area_pixels(s: dict, W: float, H: float, scale: float):
    """The rain area x, y, w, h (frame px; default the whole frame) as an output pixel box (x0, y0, x1, y1) inside the frame."""
    x, y = _num(s, "x", 0), _num(s, "y", 0)
    w, h = _num(s, "w", W), _num(s, "h", H)
    ow, oh = max(1, round(W * scale)), max(1, round(H * scale))
    return max(0, round(x * scale)), max(0, round(y * scale)), min(ow, round((x + w) * scale)), min(oh, round((y + h) * scale))


def _rain_tile(shape, s, f, step, W, H, scale):
    """(RGBA tile, (x, y)) of the rain at frame f, positions held for the layer's cadence step; None if nothing shows."""
    opacity = _unit(_num(s, "opacity", 1))
    x0, y0, x1, y1 = _area_pixels(s, W, H, scale)
    color = _color(s.get("color"), (0xCF, 0xE3, 0xFF))
    if opacity <= 0 or x1 <= x0 or y1 <= y0:
        return None
    streaks = rain_streaks(s, rain_travel(shape, int(f) // step * step), W, H)
    a = math.radians(_num(s, "angle", 12))
    sa, ca = math.sin(a), math.cos(a)
    cw, ch = x1 - x0, y1 - y0
    ss = next((q for q in (4, 3, 2) if cw * ch * q * q <= 40_000_000), 1)  # thin streaks need fine supersampling
    k = scale * ss
    ox, oy = x0 * ss, y0 * ss
    lo_x, lo_y, hi_x, hi_y = x0 / scale, y0 / scale, x1 / scale, y1 / scale
    levels = len(RAIN_FADE)
    kept = []  # per streak that shows: the centers and half-width vectors of its cross sections, tail to head, in mask pixels
    for hx, hy, tx, ty, hw in streaks:
        if (max(hx, tx) + hw < lo_x or min(hx, tx) - hw > hi_x or max(hy, ty) + hw < lo_y or min(hy, ty) - hw > hi_y
                or math.hypot(hx - tx, hy - ty) * k <= 1):
            continue
        # Pillow's polygon fill also takes the pixels it touches, so pull every edge in by half a subpixel.
        hxm, hym = hx * k - ox - 0.5 * sa, hy * k - oy - 0.5 * ca
        txm, tym = tx * k - ox + 0.5 * sa, ty * k - oy + 0.5 * ca
        cuts = []
        for i in range(levels + 1):
            t = i / levels
            m = max(hw * k * (RAIN_TAIL + (1 - RAIN_TAIL) * t) - 0.5, 0.0)
            cuts.append((txm + (hxm - txm) * t, tym + (hym - tym) * t, ca * m, -sa * m))
        kept.append(cuts)
    mask = Image.new("L", (cw * ss, ch * ss), 0)
    draw = ImageDraw.Draw(mask)
    for i in range(levels):  # faint segments first, so where streaks cross the brighter one wins
        fill = round(255 * RAIN_FADE[i] * opacity)
        if fill <= 0:
            continue
        for cuts in kept:
            (ax, ay, aqx, aqy), (bx, by, bqx, bqy) = cuts[i], cuts[i + 1]
            draw.polygon([(ax - aqx, ay - aqy), (ax + aqx, ay + aqy), (bx + bqx, by + bqy), (bx - bqx, by - bqy)], fill=fill)
    tile = Image.new("RGBA", (cw, ch), color + (0,))
    tile.putalpha(mask.reduce(ss) if ss > 1 else mask)
    return tile, (x0, y0)


def _glow_tile(shape, s, f, step, W, H, scale):
    """(RGBA tile, (x, y)) of a glow: alpha = opacity * (1 - d) ** falloff at each pixel center's distance d."""
    cx, cy = _num(s, "cx", W / 2), _num(s, "cy", H / 2)
    r = _num(s, "r", min(W, H) / 4)
    ry = _num(s, "ry", r)
    falloff = _num(s, "falloff", 2)
    opacity = _unit(_num(s, "opacity", 1))
    color = _color(s.get("color"), (255, 255, 255))
    ow, oh = max(1, round(W * scale)), max(1, round(H * scale))
    if r <= 0 or ry <= 0 or opacity <= 0:
        return None
    x0, x1 = max(0, math.floor((cx - r) * scale)), min(ow, math.ceil((cx + r) * scale))
    y0, y1 = max(0, math.floor((cy - ry) * scale)), min(oh, math.ceil((cy + ry) * scale))
    if x1 <= x0 or y1 <= y0:
        return None
    dx = ((np.arange(x0, x1, dtype=np.float32) + 0.5) / scale - cx) / r
    dy = ((np.arange(y0, y1, dtype=np.float32) + 0.5) / scale - cy) / ry
    d = np.sqrt(dy[:, None] * dy[:, None] + dx[None, :] * dx[None, :])
    tile = np.empty((y1 - y0, x1 - x0, 4), np.uint8)
    tile[..., :3] = color
    tile[..., 3] = np.rint(glow_alpha(d, falloff) * (255 * opacity))
    return Image.fromarray(tile), (x0, y0)


_EFFECTS = {"rain": _rain_tile, "glow": _glow_tile}


def _paint_run(full: Image.Image, drawn: list, ow: int, oh: int, ss: int):
    """Paint consecutive pen shapes [(ops, opacity, extent)] on a supersampled canvas, then composite it into `full`."""
    x0 = max(0, int(min(b[2][0] for b in drawn)) // ss * ss)
    y0 = max(0, int(min(b[2][1] for b in drawn)) // ss * ss)
    x1 = min(ow * ss, -(-math.ceil(max(b[2][2] for b in drawn)) // ss) * ss)
    y1 = min(oh * ss, -(-math.ceil(max(b[2][3] for b in drawn)) // ss) * ss)
    if x1 <= x0 or y1 <= y0:
        return
    canvas = Image.new("RGBA", (x1 - x0, y1 - y0), (0, 0, 0, 0))
    pen = _Pen(canvas, x0, y0)
    for ops, opacity, box in drawn:
        try:
            if opacity >= 0.999:
                _paint(pen, ops)
                continue
            bx0, by0 = max(x0, int(box[0])), max(y0, int(box[1]))
            bx1, by1 = min(x1, math.ceil(box[2])), min(y1, math.ceil(box[3]))
            if bx1 <= bx0 or by1 <= by0:
                continue
            tmp = Image.new("RGBA", (bx1 - bx0, by1 - by0), (0, 0, 0, 0))
            _paint(_Pen(tmp, bx0, by0), ops)
            tmp.putalpha(tmp.getchannel("A").point(lambda a: int(a * opacity + 0.5)))
            canvas.alpha_composite(tmp, (bx0 - x0, by0 - y0))
        except _BAD_SHAPE:
            continue
    full.alpha_composite(canvas.reduce(ss), (x0 // ss, y0 // ss))


def render_shapes(layer: dict, f: float, W: int, H: int, fps: float = 24, scale: float = 1.0) -> Image.Image:
    """Render a vector layer's shapes at frame f as RGBA, W x H frame pixels (times `scale`).

    `fps` is accepted for symmetry with the compositor and is not used by the current shape types.
    A malformed shape is skipped rather than failing the frame.
    """
    ow, oh = max(1, round(W * scale)), max(1, round(H * scale))
    ss = 4 if ow * oh <= 150_000 else 3 if ow * oh <= 700_000 else 2
    k = scale * ss
    step = max(1, int(layer.get("step") or 1))
    parts = []  # in painting order: ("pen", ops, opacity, extent) or ("fx", tile, (x, y))
    for shape in layer.get("shapes") or []:
        try:
            s = _animate(shape, f)
            if not _visible(s, f):
                continue
            effect = _EFFECTS.get(s.get("type"))
            if effect:  # rain and glow scale their own alpha by the shape's opacity
                made = effect(shape, s, f, step, W, H, scale)
                if made:
                    parts.append(("fx",) + made)
                continue
            ops = _ops(s, f, step, W, H, k)
            opacity = max(0.0, min(1.0, float(s.get("opacity", 1.0))))
            box = _extent(ops, float(s.get("stroke_width", 4) or 0) * k + 2) if ops and opacity > 0 else None
            if box:
                parts.append(("pen", ops, opacity, box))
        except _BAD_SHAPE:
            continue
    full = Image.new("RGBA", (ow, oh), (0, 0, 0, 0))
    run = []  # pen shapes waiting for the next effect tile (or the end) so each effect lands at its place in the order
    for part in parts + [None]:
        if part is not None and part[0] == "pen":
            run.append(part[1:])
            continue
        if run:
            _paint_run(full, run, ow, oh, ss)
            run = []
        if part is not None:
            full.alpha_composite(part[1], part[2])
    return full
