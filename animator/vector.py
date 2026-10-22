"""Vector layers: shapes, text and speed lines drawn onto a transparent frame-sized canvas.

Shapes follow docs/design.md ("Vector shapes"): {type, geometry, fill, stroke, stroke_width, opacity,
from, to, keys} in frame pixel coordinates (the shot's width x height). A shape is visible for
from <= f < to. `keys` animates any numeric (or list) field: {field: [{f, v, ease}]}.

Defaults: rect, ellipse, polygon and text are filled white (fill null = no fill) and have no stroke;
line, polyline and path are stroked white and not filled; stroke_width is 4. Text is anchored at (x, y)
horizontally by `align` (left, center, right) and at the vertical middle of the text block.
Speed lines are radial wedges around (cx, cy), re-randomized from `seed` on every cadence step
(`layer["step"]`) so they flicker on twos or threes like hand-drawn ones.
"""

import functools
import math
import random
import threading
import zlib

from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFont

from . import timing

TEXT_FONTS = ("DejaVuSans.ttf", "LiberationSans-Regular.ttf", "Arial.ttf")
_TEXT_LOCK = threading.Lock()  # FreeType faces are shared between frames, so one text draw at a time
_BAD_SHAPE = (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, OSError)


@functools.lru_cache(maxsize=64)
def _font(size: int):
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

    def text(self, x, y, text, font, anchor, align, color, sw, sc):
        with _TEXT_LOCK:
            self.d.text((x - self.ox, y - self.oy), text, font=font, fill=color, anchor=anchor, align=align,
                        stroke_width=sw, stroke_fill=sc)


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
        size = max(1, round(float(s.get("font_size", 48)) * k))
        align = s.get("align") if s.get("align") in ("left", "center", "right") else "left"
        anchor = {"left": "lm", "center": "mm", "right": "rm"}[align]
        sw = round(width) if stroke else 0
        return [("text", float(s.get("x", 0)) * k, float(s.get("y", 0)) * k, text, _font(size), anchor, align,
                 closed_fill or (255, 255, 255), sw, stroke)]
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
                                                                         align=align, stroke_width=op[8])
            pts = [(box[0], box[1]), (box[2], box[3])]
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


def render_shapes(layer: dict, f: float, W: int, H: int, fps: float = 24, scale: float = 1.0) -> Image.Image:
    """Render a vector layer's shapes at frame f as RGBA, W x H frame pixels (times `scale`).

    `fps` is accepted for symmetry with the compositor and is not used by the current shape types.
    A malformed shape is skipped rather than failing the frame.
    """
    ow, oh = max(1, round(W * scale)), max(1, round(H * scale))
    ss = 4 if ow * oh <= 150_000 else 3 if ow * oh <= 700_000 else 2
    k = scale * ss
    step = max(1, int(layer.get("step") or 1))
    drawn = []  # (ops, opacity, extent)
    for shape in layer.get("shapes") or []:
        try:
            s = _animate(shape, f)
            if not _visible(s, f):
                continue
            ops = _ops(s, f, step, W, H, k)
            opacity = max(0.0, min(1.0, float(s.get("opacity", 1.0))))
            box = _extent(ops, float(s.get("stroke_width", 4) or 0) * k + 2) if ops and opacity > 0 else None
            if box:
                drawn.append((ops, opacity, box))
        except _BAD_SHAPE:
            continue
    full = Image.new("RGBA", (ow, oh), (0, 0, 0, 0))
    if not drawn:
        return full
    # Paint only the area the shapes cover (on a supersampled canvas), then drop it into the frame.
    x0 = max(0, int(min(b[2][0] for b in drawn)) // ss * ss)
    y0 = max(0, int(min(b[2][1] for b in drawn)) // ss * ss)
    x1 = min(ow * ss, -(-math.ceil(max(b[2][2] for b in drawn)) // ss) * ss)
    y1 = min(oh * ss, -(-math.ceil(max(b[2][3] for b in drawn)) // ss) * ss)
    if x1 <= x0 or y1 <= y0:
        return full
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
    full.paste(canvas.reduce(ss), (x0 // ss, y0 // ss))
    return full
