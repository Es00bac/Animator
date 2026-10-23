"""Titles and credits: text on the picture from templates, made of ordinary vector shapes.

A *title* is a vector layer (kind "vector", parallax 0, so camera moves leave it alone) that carries its source in
`layer["title"]` and its picture in `layer["shapes"]`. The source is the words, a template and a few style and timing
choices; `build()` turns it into shapes and every edit goes through `build()` again, so the shapes never disagree with
the source. Nothing about titles is special to the renderers: vector.py draws the shapes for exports and
web/js/stage-vector.js for the preview, which is why both always show the same thing (docs/design.md "Titles and credits").

  title = {template, text, style, start, end, in, in_frames, out, out_frames, side, motion, parts, info}
  style = {font, weight, size, color, accent, outline, shadow, box, line_spacing, align, anchor, dx, dy, width, caps}

Units follow the frame: `size` is a percentage of the shorter side of the frame; outline, shadow and padding are in em
(fractions of the line's font size); `dx`, `dy` and `width` are percentages of the frame. Placement is relative to the
**title-safe area** (TITLE_SAFE inset on every side, the dashed line of the Safe areas overlay): `anchor` is one of tl tc
tr ml mc mr bl bc br, and the block of text touches that edge or corner of it.

Animation presets turn into shape keys (docs/design.md "Vector shapes"):
  in  fade | slide | type | none      out  fade | slide | none      side (slide) left | right | top | bottom
  motion roll   a credits roll: the block enters under the frame and leaves over it at one constant speed,
                (H + block height) / (end - start) pixels per frame; every line fades near the top and bottom edges
  motion crawl  one line (the parts joined) crossing the frame right to left on a band, constant speed (W + width) / (end - start)

Wrapping, line widths and block heights are measured here with Pillow (the faces vector.py draws with) and stored as
explicit lines, so the browser never has to wrap.
"""

import copy
import math
import re

from PIL import ImageColor

from . import fonts, vector

TITLE_SAFE = 0.10      # inset of the title-safe area on each side, a fraction of the frame
ROLL_SPEED = 0.10      # a comfortable credits roll: this fraction of the frame height per second
SLIDE = (0.10, 0.12)   # how far a slide in/out travels: a fraction of the frame width (left, right) or height (top, bottom)
EDGE_FADE = 0.12       # a rolling line fades over this fraction of the frame height at the top and at the bottom
BASELINE = 0.35        # a line's baseline is this many ems below its middle (web/js/stage-vector.js BASELINE_EM): where capitals look centered
MEASURE = 8            # widths are measured on a face this many times larger and scaled back: hinting rounds advances to pixels
MAX_CHARS = 20000      # the most words one title takes (a long film's credits are about a tenth of that)
MAX_PARTS = 800        # and the most lines
ANCHORS = ("tl", "tc", "tr", "ml", "mc", "mr", "bl", "bc", "br")
INS = ("none", "fade", "slide", "type")
OUTS = ("none", "fade", "slide")
SIDES = ("left", "right", "top", "bottom")


class TitleError(ValueError):
    """The request cannot become a title; the message says why in plain words."""


# Templates ------------------------------------------------------------------------------------------------------------
# style.font is a look id here (fonts.LOOKS) and becomes an installed family when a title is made. Roles style the parts:
# scale (times the main size), weight (None: the style's), color ("main" | "accent"), caps (None: the style's), gap (in main
# sizes before the part).
_MAIN = {"scale": 1.0, "weight": None, "color": "main", "caps": None, "gap": 0.0}
_BASE = {"font": "sans", "weight": 700, "size": 7.0, "color": "#ffffff", "accent": "#ffc94d", "outline": None, "shadow": None,
         "box": None, "line_spacing": 1.2, "align": "center", "anchor": "mc", "dx": 0.0, "dy": 0.0, "width": 80.0, "caps": False}
_SOFT = {"dx": 0.03, "dy": 0.05, "blur": 0.10, "color": "#000000", "opacity": 0.65}
_PLATE = {"kind": "plate", "color": "#0b0f1a", "opacity": 0.72, "pad": 0.5, "radius": 0.14, "bar": False}

TEMPLATES = {
    "opening_title": {
        "label": "Opening title",
        "hint": "The film's name in big letters in the middle of the picture, with a line underneath for a tagline.",
        "fields": [
            {"key": "title", "label": "Title", "hint": "The name of the film", "placeholder": "Blue Hour"},
            {"key": "subtitle", "label": "Subtitle", "hint": "A tagline or the season. Optional.", "placeholder": "A film by you"}],
        "style": {"font": "display", "weight": 700, "size": 12.0, "caps": True, "shadow": _SOFT, "line_spacing": 1.05},
        "roles": [_MAIN, {"scale": 0.32, "weight": 400, "color": "accent", "caps": True, "gap": 0.45}],
        "anim": {"in": "fade", "in_s": 0.9, "out": "fade", "out_s": 0.9}, "seconds": 4.0},
    "title_card": {
        "label": "Title card",
        "hint": "A few words alone on the screen, like “Three weeks later” or a quote.",
        "fields": [{"key": "text", "label": "Words", "hint": "One or more lines", "placeholder": "Three weeks later…",
                    "multiline": True}],
        "style": {"font": "serif", "weight": 400, "size": 6.5, "shadow": _SOFT, "line_spacing": 1.25},
        "roles": [_MAIN],
        "anim": {"in": "fade", "in_s": 0.8, "out": "fade", "out_s": 0.8}, "seconds": 3.0},
    "lower_third": {
        "label": "Lower third",
        "hint": "A name and a role in the lower left corner, on a dark plate: who is on screen.",
        "fields": [
            {"key": "name", "label": "Name", "hint": "Who appears", "placeholder": "Ada Lovelace"},
            {"key": "role", "label": "Role", "hint": "What they do. Optional.", "placeholder": "Mathematician"}],
        "style": {"font": "sans", "weight": 700, "size": 4.6, "align": "left", "anchor": "bl", "width": 46,
                  "box": dict(_PLATE, bar=True), "line_spacing": 1.2},
        "roles": [_MAIN, {"scale": 0.62, "weight": 400, "color": "main", "caps": None, "gap": 0.12}],
        "anim": {"in": "slide", "in_s": 0.45, "out": "slide", "out_s": 0.35, "side": "left"}, "seconds": 4.0},
    "caption": {
        "label": "Caption",
        "hint": "Subtitles along the bottom of the picture, readable over anything.",
        "fields": [{"key": "text", "label": "Words", "hint": "What is said or read", "placeholder": "I did not expect you here.",
                    "multiline": True}],
        "style": {"font": "sans", "weight": 700, "size": 4.0, "anchor": "bc", "width": 72, "line_spacing": 1.18,
                  "outline": {"color": "#000000", "width": 0.07}, "shadow": _SOFT},
        "roles": [_MAIN],
        "anim": {"in": "fade", "in_s": 0.2, "out": "fade", "out_s": 0.2}, "seconds": 3.0},
    "chapter_card": {
        "label": "Chapter card",
        "hint": "A heading that opens a new part of the film, with a small label above it.",
        "fields": [
            {"key": "label", "label": "Label", "hint": "A small line above, like Chapter 2", "placeholder": "Chapter 2"},
            {"key": "name", "label": "Chapter name", "hint": "The heading", "placeholder": "The Long Way Home"}],
        "style": {"font": "elegant", "weight": 700, "size": 8.0, "shadow": _SOFT, "line_spacing": 1.15,
                  "box": {"kind": "dim", "color": "#000000", "opacity": 0.6, "pad": 0.0, "radius": 0.0, "bar": False}},
        "roles": [{"scale": 0.4, "weight": 700, "color": "accent", "caps": True, "gap": 0.0}, dict(_MAIN, gap=0.3)],
        "anim": {"in": "fade", "in_s": 0.8, "out": "fade", "out_s": 0.8}, "seconds": 3.5},
    "end_credits": {
        "label": "End credits",
        "hint": "A list of credits rolling up the screen at an even speed. It starts from your project; you can edit the list.",
        "fields": [{"key": "text", "label": "Credits", "multiline": True, "placeholder": "# Director\nYour name",
                    "hint": "A line starting with # is a heading; a blank line leaves a gap; every other line is a name"}],
        "style": {"font": "sans", "weight": 400, "size": 3.6, "line_spacing": 1.4, "anchor": "mc"},
        "roles": [_MAIN],
        "credit_roles": {"heading": {"scale": 0.72, "weight": 700, "color": "accent", "caps": True, "gap": 2.6},
                         "entry": {"scale": 1.0, "weight": None, "color": "main", "caps": None, "gap": 0.14}},
        "anim": {"in": "none", "in_s": 0, "out": "none", "out_s": 0}, "motion": "roll", "seconds": None},
}
LABELS = {k: v["label"] for k, v in TEMPLATES.items()}


def template_list() -> list:
    """The templates as the interface and the director see them, with their fonts resolved for this machine."""
    out = []
    for tid, t in TEMPLATES.items():
        style = _style(t["style"], dict(_BASE))
        out.append({"id": tid, "label": t["label"], "hint": t["hint"], "fields": t["fields"], "seconds": t["seconds"],
                    "motion": t.get("motion"), "style": style, "anim": t["anim"]})
    return out


# Small helpers --------------------------------------------------------------------------------------------------------
def _num(v, lo, hi, what, default=None):
    if v is None or v == "":
        return default
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise TitleError(f"{what} must be a number") from None
    if not math.isfinite(x):
        raise TitleError(f"{what} must be a number")
    return min(hi, max(lo, x))


def _hex(v, what, default=None):
    if v is None or v == "":
        return default
    try:
        r, g, b = ImageColor.getrgb(str(v))[:3]
    except ValueError:
        raise TitleError(f"{what} must be a color like #ffcc00") from None
    return f"#{r:02x}{g:02x}{b:02x}"


def _r(v, n=2):
    v = round(float(v), n)
    return int(v) if v == int(v) else v


def _frame(v):
    """A frame number as an int when whole, else a short float (key frames of a typewriter are fractional)."""
    v = round(float(v), 3)
    return int(v) if v == int(v) else v


def _track(points):
    """A key list [{f, v, ease}] from (frame, value, ease) points in time order (a frame given twice keeps the last)."""
    out = {}
    for f, v, ease in points:
        out[_frame(f)] = {"f": _frame(f), "v": _r(v, 3), "ease": ease}
    return [out[f] for f in sorted(out)]


def _measure_fn(family, weight, px):
    face = vector._font(max(1, round(px * MEASURE)), family, weight)

    def width(text):
        with vector._TEXT_LOCK:  # faces are shared with the frames being drawn on other threads
            return face.getlength(text, features=vector.PLAIN) / MEASURE
    return width


def wrap(text: str, width: float, measure) -> list:
    """Greedy word wrap of one paragraph into lines no wider than `width` (a word wider than that is cut by characters)."""
    lines, cur = [], ""
    for word in text.split(" "):
        trial = f"{cur} {word}" if cur else word
        if not cur or measure(trial) <= width:
            cur = trial
        else:
            lines.append(cur)
            cur = word
        if " " not in cur and len(cur) > 1 and measure(cur) > width:  # one word that does not fit: break it where it overflows
            while len(cur) > 1:
                cut = _fit(cur, width, measure)
                if cut >= len(cur):
                    break
                lines.append(cur[:cut])
                cur = cur[cut:]
    lines.append(cur)
    return lines


def _fit(text: str, width: float, measure) -> int:
    """How many characters of `text` fit in `width`: at least one, all of them when the whole fits. Doubling the probe and then
    bisecting keeps the cost to the line's length, however long `text` is."""
    n = len(text)
    lo, hi = 1, 2
    while True:
        probe = min(n, hi)
        if measure(text[:probe]) > width:
            hi = probe - 1
            break
        lo = probe
        if probe == n:
            return n
        hi *= 2
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if measure(text[:mid]) <= width:
            lo = mid
        else:
            hi = mid - 1
    return lo


# Style ----------------------------------------------------------------------------------------------------------------
_OUTLINES = {"thin": 0.04, "thick": 0.09}
_SHADOWS = {"soft": dict(_SOFT), "hard": {"dx": 0.05, "dy": 0.05, "blur": 0.0, "color": "#000000", "opacity": 0.85},
            "glow": {"dx": 0.0, "dy": 0.0, "blur": 0.2, "color": "#000000", "opacity": 0.95}}
_BOXES = {"plate": _PLATE, "band": {"kind": "band", "color": "#0b0f1a", "opacity": 0.72, "pad": 0.35, "radius": 0.0, "bar": False},
          "dim": {"kind": "dim", "color": "#000000", "opacity": 0.55, "pad": 0.0, "radius": 0.0, "bar": False}}


def _off(v):
    return v is None or v is False or v == "none" or v == ""


def _outline(v, old):
    if _off(v):
        return None
    base = dict(old) if isinstance(old, dict) else {"color": "#000000", "width": 0.06}
    if isinstance(v, str):
        if v not in _OUTLINES:
            raise TitleError("outline is none, thin, thick or {color, width}")
        return {**base, "width": _OUTLINES[v]}
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return {**base, "width": _num(v, 0, 0.4, "outline width", 0.06)} if v > 0 else None
    if not isinstance(v, dict):
        raise TitleError("outline is none, thin, thick or {color, width}")
    out = {"color": _hex(v.get("color", base["color"]), "outline color", "#000000"),
           "width": _num(v.get("width", base["width"]), 0, 0.4, "outline width", 0.06)}
    return out if out["width"] > 0 else None


def _shadow(v, old):
    if _off(v):
        return None
    base = dict(old) if isinstance(old, dict) else dict(_SOFT)
    if isinstance(v, str):
        if v not in _SHADOWS:
            raise TitleError("shadow is none, soft, hard, glow or {dx, dy, blur, color, opacity}")
        return {**_SHADOWS[v], "color": base["color"]}
    if not isinstance(v, dict):
        raise TitleError("shadow is none, soft, hard, glow or {dx, dy, blur, color, opacity}")
    return {"dx": _num(v.get("dx", base["dx"]), -1, 1, "shadow dx", 0.03), "dy": _num(v.get("dy", base["dy"]), -1, 1, "shadow dy", 0.05),
            "blur": _num(v.get("blur", base["blur"]), 0, 1, "shadow blur", 0.1),
            "color": _hex(v.get("color", base["color"]), "shadow color", "#000000"),
            "opacity": _num(v.get("opacity", base["opacity"]), 0, 1, "shadow opacity", 0.65)}


def _box(v, old):
    if _off(v):
        return None
    base = dict(old) if isinstance(old, dict) else dict(_PLATE)
    if isinstance(v, str):
        if v not in _BOXES:
            raise TitleError("box is none, plate, band, dim or {kind, color, opacity, pad, radius, bar}")
        return {**_BOXES[v], "color": base["color"] if isinstance(old, dict) else _BOXES[v]["color"]}
    if not isinstance(v, dict):
        raise TitleError("box is none, plate, band, dim or {kind, color, opacity, pad, radius, bar}")
    kind = v.get("kind", base.get("kind", "plate"))
    if kind not in ("plate", "band", "dim"):
        raise TitleError("box kind is plate, band or dim")
    return {"kind": kind, "color": _hex(v.get("color", base["color"]), "box color", "#0b0f1a"),
            "opacity": _num(v.get("opacity", base["opacity"]), 0, 1, "box opacity", 0.7),
            "pad": _num(v.get("pad", base["pad"]), 0, 3, "box pad", 0.5), "radius": _num(v.get("radius", base["radius"]), 0, 1, "box radius", 0.14),
            "bar": bool(v.get("bar", base.get("bar", False)))}


def _style(changes: dict, old: dict) -> dict:
    """The style after applying `changes` to `old`. An unknown key or a value that is not a number or color is explained,
    never ignored; a font that is not installed quietly falls back to the best installed one (fonts.resolve)."""
    unknown = sorted(set(changes) - set(_BASE))
    if unknown:
        raise TitleError(f"unknown style: {', '.join(unknown)}. Styles: {', '.join(_BASE)}")
    s = dict(old)
    for k, v in changes.items():
        if k == "font":
            s[k] = str(v or "").strip() or old["font"]
        elif k == "weight":
            s[k] = int(_num(v, 100, 900, "weight", old["weight"]))
        elif k == "size":
            s[k] = _num(v, 0.5, 40, "size", old["size"])
        elif k in ("color", "accent"):
            s[k] = _hex(v, k, old[k])
        elif k == "outline":
            s[k] = _outline(v, old.get("outline"))
        elif k == "shadow":
            s[k] = _shadow(v, old.get("shadow"))
        elif k == "box":
            s[k] = _box(v, old.get("box"))
        elif k == "line_spacing":
            s[k] = _num(v, 0.8, 3, "line_spacing", old[k])
        elif k == "align":
            if v not in ("left", "center", "right"):
                raise TitleError("align is left, center or right")
            s[k] = v
        elif k == "anchor":
            if v not in ANCHORS:
                raise TitleError(f"anchor is one of {', '.join(ANCHORS)} (top, middle or bottom, then left, center or right)")
            s[k] = v
        elif k in ("dx", "dy"):
            s[k] = _num(v, -100, 100, k, 0.0)
        elif k == "width":
            s[k] = _num(v, 10, 100, "width", old[k])
        elif k == "caps":
            s[k] = bool(v)
    s["font"], s["weight"] = fonts.resolve(s["font"], s["weight"])
    return s


# Parts: the text cut into styled lines --------------------------------------------------------------------------------
def parse(template: str, text: str) -> list:
    """The text as parts [{text, scale, weight, color, caps, gap}] following the template's roles. Credits read their own
    little markup: `# Heading`, a blank line for a gap, any other line is an entry."""
    t = TEMPLATES[template]
    if len(str(text or "")) > MAX_CHARS:
        raise TitleError(f"That is a lot of text for one title (at most {MAX_CHARS:,} characters): split it into several titles")
    lines = str(text or "").replace("\r", "").split("\n")
    parts = []
    if template == "end_credits":
        roles, blank, after_heading = t["credit_roles"], False, False
        for raw in lines:
            line = raw.strip()
            if not line:
                blank = blank or bool(parts)
                continue
            heading = line.startswith("#")
            body = line.lstrip("#").strip() if heading else line
            if not body:
                continue
            role = dict(roles["heading" if heading else "entry"])
            if not parts:
                role["gap"] = 0.0
            elif not heading:
                role["gap"] = 1.1 if blank else 0.5 if after_heading else role["gap"]
            parts.append({**role, "text": body})
            blank, after_heading = False, heading
    else:
        roles = t["roles"]
        for raw in lines:
            line = raw.strip()
            if line:
                parts.append({**roles[min(len(parts), len(roles) - 1)], "text": line})
    if not parts:
        raise TitleError("The title has no words yet: write something for it to say")
    if len(parts) > MAX_PARTS:
        raise TitleError(f"That is too many lines for one title (at most {MAX_PARTS}): split it into several titles")
    return parts


# Building the shapes --------------------------------------------------------------------------------------------------
def _layout(parts, style, W, H):
    """Measure and wrap: ([line {text, part, fs, weight, color, y, w}], block height, block width). y is the middle of the
    line in pixels from the top of the block."""
    S = style["size"] / 100 * min(W, H)
    limit = style["width"] / 100 * W
    family, lines, cursor = style["font"], [], 0.0
    for i, part in enumerate(parts):
        fs = max(8, round(S * part["scale"]))
        weight = fonts.snap_weight(family, part.get("weight") or style["weight"])
        measure = _measure_fn(family, weight, fs)
        text = part["text"].upper() if (style["caps"] if part.get("caps") is None else part["caps"]) else part["text"]
        if i:
            cursor += part["gap"] * S
        lh = fs * style["line_spacing"]
        for line in wrap(text, limit, measure):
            lines.append({"text": line, "part": i, "fs": fs, "weight": weight, "color": part["color"], "y": cursor + lh / 2,
                          "w": measure(line)})
            cursor += lh
    return lines, cursor, max((ln["w"] for ln in lines), default=0.0)


def _plan(spec):
    """(first frame, one past the last, frames of the in, frames of the out) of a title; the in and out fit inside it."""
    t0 = max(0, int(spec["start"]))
    t1 = max(t0 + 1, int(spec["end"]))
    n_in = max(0, min(int(spec["in_frames"]), t1 - t0)) if spec["in"] != "none" else 0
    n_out = max(0, min(int(spec["out_frames"]), t1 - t0 - n_in)) if spec["out"] != "none" else 0
    return t0, t1, n_in, n_out


def _fade_points(base, t0, t1, n_in, n_out, fade_in, fade_out):
    pts = []
    if fade_in and n_in > 0:
        pts += [(t0, 0.0, "ease_in_out"), (t0 + n_in, base, "linear")]
    if fade_out and n_out > 0:
        pts += [(t1 - n_out, base, "ease_in_out"), (t1, 0.0, "linear")]
    return pts


def _slide_points(v0, off, t0, t1, n_in, n_out, slide_in, slide_out):
    pts = []
    if slide_in and n_in > 0:
        pts += [(t0, v0 + off, "ease_out"), (t0 + n_in, v0, "linear")]
    if slide_out and n_out > 0:
        pts += [(t1 - n_out, v0, "ease_in"), (t1, v0 + off, "linear")]
    return pts


def _animate(shape, spec, W, H, role, chars=None):
    """Give a shape the spec's in and out: visible from start to end, a fade, a slide and, for text, a typewriter.
    role "plate" is a backing shape that slides with the text, "backdrop" one that only fades (a band, a dim of the whole
    frame), "text" a line of text; `chars` = (characters before this line, its characters, all characters) for the typewriter."""
    t0, t1, n_in, n_out = _plan(spec)
    shape["from"], shape["to"] = t0, t1
    mode_in, mode_out = spec["in"], spec["out"]
    typing = mode_in == "type"
    keys = {}
    base = shape.get("opacity", 1.0)
    pts = _fade_points(base, t0, t1, min(n_in, 8) if typing else n_in, n_out, mode_in in ("fade", "slide") or (typing and role != "text"),
                       mode_out in ("fade", "slide"))
    if pts:
        keys["opacity"] = _track(pts)
    if role != "backdrop" and "slide" in (mode_in, mode_out):
        side = spec["side"]
        axis = "x" if side in ("left", "right") else "y"
        dist = (SLIDE[0] * W if axis == "x" else SLIDE[1] * H) * (-1 if side in ("left", "top") else 1)
        pts = _slide_points(shape[axis], dist, t0, t1, n_in, n_out, mode_in == "slide", mode_out == "slide")
        if pts:
            keys[axis] = _track(pts)
    if typing and role == "text" and chars is not None and n_in > 0:
        before, count, total = chars
        rate = total / n_in
        keys["reveal"] = _track([(t0 + before / rate, 0, "linear"), (t0 + (before + count) / rate, count, "linear")])
        shape["reveal"] = 0
    if keys:
        shape["keys"] = keys


def _roll(shape, line, block_h, H, t0, t1):
    """Make a text line part of a credits roll: its middle climbs at one constant speed from below the frame (the block's
    top on the bottom edge at t0) to above it (the block's bottom on the top edge at t1), it fades in over the bottom edge band
    and out over the top one, and it is a shape only while it can be in the picture."""
    speed = (H + block_h) / (t1 - t0)
    y0 = H + line["y"]                       # the line's middle at t0 (the shape's y is its baseline, BASELINE ems lower)
    low = BASELINE * line["fs"]
    half = line["fs"] * 0.75
    band = EDGE_FADE * H

    def when(y):  # the frame at which the line's middle is at y
        return t0 + (y0 - y) / speed

    enter, full_in, full_out, leave = when(H + half), when(H - band), when(band), when(-half)
    shape["y"] = _r(y0 + low)
    shape["from"] = max(t0, math.floor(enter) - 1)
    shape["to"] = min(t1, math.ceil(leave) + 1)
    shape["keys"] = {"y": _track([(t0, y0 + low, "linear"), (t1, y0 + low - (H + block_h), "linear")]),
                     "opacity": _track([(enter, 0.0, "linear"), (full_in, 1.0, "linear"), (full_out, 1.0, "linear"), (leave, 0.0, "linear")])}


def build(title: dict, shot: dict) -> tuple:
    """(shapes, info) for a normalized title in `shot` (its width, height and fps). Nothing is stored here."""
    W, H, fps = int(shot.get("width", 1920)), int(shot.get("height", 1080)), float(shot.get("fps") or 24)
    style, parts, motion = title["style"], title["parts"], title.get("motion")
    if motion == "crawl":  # one long line: the parts one after another
        parts = [{**parts[0], "text": "   •   ".join(p["text"] for p in parts), "gap": 0.0}]
        style = {**style, "width": 10000.0}
    lines, bh, bw = _layout(parts, style, W, H)
    S = style["size"] / 100 * min(W, H)
    t0, t1, n_in, n_out = _plan(title)
    box = style["box"] if motion != "roll" else None
    if box and motion == "crawl":
        box = {**box, "kind": "band"}
    kind = box["kind"] if box else None
    # where the block goes: its outer box (the text and a plate's padding) against the title-safe area
    padx = box["pad"] * S if kind == "plate" else 0.0
    pady = box["pad"] * S * 0.85 if kind in ("plate", "band") else 0.0
    bar = max(4.0, S * 0.14) if kind == "plate" and box["bar"] else 0.0
    ow, oh = bw + 2 * padx + bar, bh + 2 * pady
    v, h = style["anchor"]
    sx0, sx1, sy0, sy1 = W * TITLE_SAFE, W * (1 - TITLE_SAFE), H * TITLE_SAFE, H * (1 - TITLE_SAFE)
    ox = {"l": sx0, "c": (sx0 + sx1 - ow) / 2, "r": sx1 - ow}[h] + style["dx"] / 100 * W
    oy = {"t": sy0, "m": (sy0 + sy1 - oh) / 2, "b": sy1 - oh}[v] + style["dy"] / 100 * H
    bx, by = ox + bar + padx, oy + pady
    ax = {"left": bx, "center": bx + bw / 2, "right": bx + bw}[style["align"]]
    shapes = []

    def backing(shape, role):
        shape["opacity"] = shape.get("opacity", box["opacity"])
        _animate(shape, title, W, H, role)
        shapes.append(shape)

    if kind == "dim":
        backing({"type": "rect", "x": 0, "y": 0, "w": W, "h": H, "fill": box["color"], "stroke": None}, "backdrop")
    elif kind == "band":
        backing({"type": "rect", "x": 0, "y": _r(oy), "w": W, "h": _r(oh), "fill": box["color"], "stroke": None}, "backdrop")
    elif kind == "plate":
        backing({"type": "rect", "x": _r(ox), "y": _r(oy), "w": _r(ow), "h": _r(oh), "radius": _r(box["radius"] * S),
                 "fill": box["color"], "stroke": None}, "plate")
        if bar:
            backing({"type": "rect", "x": _r(ox), "y": _r(oy), "w": _r(bar), "h": _r(oh), "radius": 0, "fill": style["accent"],
                     "stroke": None, "opacity": 1.0}, "plate")
    color = {"main": style["color"], "accent": style["accent"]}
    outline, shadow = style["outline"], style["shadow"]
    total, before = sum(len(ln["text"]) for ln in lines), 0
    for ln in lines:
        fs = ln["fs"]
        shape = {"type": "text", "x": _r(ax), "y": _r(by + ln["y"] + BASELINE * fs), "text": ln["text"], "font_size": fs, "baseline": True,
                 "align": style["align"], "font": style["font"], "weight": ln["weight"], "fill": color.get(ln["color"], ln["color"]),
                 "stroke": None, "opacity": 1.0}
        if outline:
            shape["stroke"], shape["stroke_width"] = outline["color"], max(1, round(outline["width"] * fs))
        if shadow:
            shape["shadow"] = {"dx": _r(shadow["dx"] * fs), "dy": _r(shadow["dy"] * fs), "blur": _r(shadow["blur"] * fs),
                               "color": shadow["color"], "opacity": shadow["opacity"]}
        if motion == "roll":
            if style["align"] == "center":
                shape["x"] = _r(W / 2 + style["dx"] / 100 * W)
            _roll(shape, ln, bh, H, t0, t1)
        elif motion == "crawl":
            shape["align"], shape["x"], shape["from"], shape["to"] = "left", W, t0, t1
            shape["keys"] = {"x": _track([(t0, W, "linear"), (t1, -bw, "linear")])}
        else:
            _animate(shape, title, W, H, "text", (before, len(ln["text"]), total))
        before += len(ln["text"])
        shapes.append(shape)
    info = {"lines": len(lines), "block": [_r(bx), _r(by), _r(bw), _r(bh)], "font": [style["font"], style["weight"]],
            "seconds": _r((t1 - t0) / fps, 2)}
    if motion == "roll":
        comfortable = (H + bh) / (ROLL_SPEED * H / fps)
        info["roll"] = {"px_per_second": _r((H + bh) / (t1 - t0) * fps, 1), "comfortable_seconds": _r(comfortable / fps, 1),
                        "comfortable_frames": math.ceil(comfortable), "block_height": _r(bh)}
    return shapes, info


# Making and revising titles -------------------------------------------------------------------------------------------
def layer_name(title: dict) -> str:
    """The layer's name: the template and the first words, e.g. "Lower third: Ada Lovelace"."""
    first = next((ln.strip() for ln in str(title.get("text", "")).splitlines() if ln.strip()), "").lstrip("# ").strip()
    label = LABELS.get(title.get("template"), "Title")
    name = f"{label}: {first}" if first else label
    return name if len(name) <= 48 else name[:47] + "…"


def reading_seconds(text: str) -> float:
    """How long a caption stays up: 15 characters a second, at least 1.5 s and at most 7 s."""
    return max(1.5, min(7.0, len(re.sub(r"\s+", "", text)) / 15.0))


def _base(template: str) -> dict:
    t = TEMPLATES[template]
    a = t["anim"]
    return {"template": template, "text": "", "style": _style(t["style"], dict(_BASE)), "start": 0, "end": 0, "in": a["in"],
            "in_frames": 0, "out": a["out"], "out_frames": 0, "side": a.get("side", "left"), "motion": t.get("motion"),
            "parts": [], "info": {}}


_SETTINGS = {"template", "text", "style", "start", "start_s", "end", "seconds", "in", "in_frames", "out", "out_frames", "side", "motion"}


def make(template: str, text: str | None, shot: dict, opts: dict | None = None) -> tuple:
    """A new title as (title, shapes). opts may hold style, start (frame), end (frame) or seconds (the length), in, out,
    in_frames, out_frames, side and motion. Without a length the template's own applies; a roll gets the comfortable
    length for its text, which may be longer than the shot (info["warning"] says so and the caller decides what to do)."""
    if template not in TEMPLATES:
        raise TitleError(f"unknown template {template!r}; use one of {', '.join(TEMPLATES)}")
    title = _base(template)
    title["text"] = str(text or "")
    return revise(title, opts or {}, shot, fresh=True)


def revise(title: dict, changes: dict, shot: dict, fresh: bool = False) -> tuple:
    """(title, shapes): `title` with `changes` applied (any of make()'s settings plus template and text) and its shapes
    rebuilt. A different template restyles the title as that template, keeping its words and timing."""
    ch = {k: v for k, v in dict(changes).items() if v is not None}
    unknown = sorted(set(ch) - _SETTINGS)
    if unknown:
        raise TitleError(f"unknown title setting: {', '.join(unknown)}. Settings: {', '.join(sorted(_SETTINGS))}")
    fps, W, H = float(shot.get("fps") or 24), int(shot.get("width", 1920)), int(shot.get("height", 1080))
    new = copy.deepcopy(title)
    if ch.get("template") and ch["template"] != new["template"]:
        if ch["template"] not in TEMPLATES:
            raise TitleError(f"unknown template {ch['template']!r}; use one of {', '.join(TEMPLATES)}")
        was_roll = new.get("motion") == "roll"
        new = {**_base(ch["template"]), "text": new["text"], "start": new["start"], "end": new["end"]}
        switched, relength = True, was_roll or new["motion"] == "roll"   # a roll runs as long as its words need; anything else keeps its time
    else:
        switched = relength = False
    tpl = TEMPLATES[new["template"]]
    if "text" in ch:
        new["text"] = str(ch["text"])
    if "style" in ch:
        if not isinstance(ch["style"], dict):
            raise TitleError('style must be an object like {"size": 6, "color": "#ffffff"}')
        new["style"] = _style(ch["style"], new["style"])
    else:
        new["style"] = _style({}, new["style"])  # a font that is no longer installed falls back
    for key, allowed in (("in", INS), ("out", OUTS), ("side", SIDES)):
        if key in ch:
            if ch[key] not in allowed:
                raise TitleError(f"{key} is one of {', '.join(allowed)}")
            new[key] = ch[key]
    if "motion" in ch:
        if ch["motion"] not in ("roll", "crawl", "none"):
            raise TitleError("motion is roll, crawl or none")
        new["motion"] = None if ch["motion"] == "none" else ch["motion"]
        if new["motion"] == "crawl" and "style" not in ch and not new["style"]["box"]:
            new["style"] = _style({"box": "band", "anchor": "bc", "align": "left"}, new["style"])  # a crawl needs a band to be readable
    if new["template"] == "end_credits" and not new["text"].strip():
        raise TitleError("The credits are empty: use credits_generate, or write the list")
    new["parts"] = parse(new["template"], new["text"])
    # timing: start and end are frames of the shot; a roll may run past it (info says so), anything else is clipped to it
    duration = max(1, int(shot.get("duration") or 1))
    old_len = max(1, new["end"] - new["start"]) if new["end"] else None
    start = new["start"]
    if "start" in ch:
        start = int(_num(ch["start"], 0, 10 ** 7, "start"))
    elif "start_s" in ch:
        start = round(_num(ch["start_s"], 0, 10 ** 5, "start_s") * fps)
    if start >= duration:
        raise TitleError(f"start (frame {start}) is after the end of the shot ({duration} frames)")
    if "end" in ch:
        end = int(_num(ch["end"], 1, 10 ** 7, "end"))
    elif "seconds" in ch:
        end = start + max(1, round(_num(ch["seconds"], 0.05, 10 ** 5, "seconds") * fps))
    elif old_len and not fresh and not relength:
        end = start + old_len  # moved, not resized
    elif new["motion"] == "roll":
        _lines, bh, _w = _layout(new["parts"], new["style"], W, H)
        end = start + math.ceil((H + bh) / (ROLL_SPEED * H / fps))
    elif new["template"] == "caption":
        end = start + round(reading_seconds(new["text"]) * fps)
    else:
        end = start + round((tpl["seconds"] or 3.0) * fps)
    if end <= start:
        raise TitleError("end must be after start")
    new["start"], new["end"] = start, (end if new["motion"] == "roll" else min(end, max(duration, start + 1)))
    length = new["end"] - new["start"]
    a = tpl["anim"]
    for key, frames_key, secs in (("in", "in_frames", a["in_s"]), ("out", "out_frames", a["out_s"])):
        if frames_key in ch:
            new[frames_key] = int(_num(ch[frames_key], 0, 10 ** 6, frames_key))
        elif fresh or switched or key in ch or not new[frames_key]:
            new[frames_key] = max(1, round(secs * fps)) if secs else 0
    if new["in"] == "type" and "in_frames" not in ch and (fresh or "in" in ch):
        new["in_frames"] = max(6, round(sum(len(p["text"]) for p in new["parts"]) * fps / 16))
    new["in_frames"] = min(new["in_frames"], length)
    new["out_frames"] = min(new["out_frames"], max(0, length - new["in_frames"]))
    shapes, new["info"] = build(new, shot)
    if new["motion"] == "roll":
        roll = new["info"]["roll"]
        if new["end"] > duration:
            new["info"]["warning"] = (f"The roll needs about {roll['comfortable_seconds']} s to read comfortably but the shot ends before "
                                      f"it finishes: make the shot {math.ceil(roll['comfortable_frames'] / fps)} s long, or give the "
                                      "credits a shot of their own (credits_generate)")
        elif roll["px_per_second"] > 1.7 * ROLL_SPEED * H:
            new["info"]["warning"] = f"The roll is fast: about {roll['comfortable_seconds']} s would be comfortable to read"
    return new, shapes


def describe(layer: dict) -> dict | None:
    """What a title layer says about itself, for summaries: template, words and when it shows."""
    t = layer.get("title")
    if not t:
        return None
    return {"template": t["template"], "text": t["text"], "start": t["start"], "end": t["end"], "motion": t.get("motion"),
            "in": t["in"], "out": t["out"], "font": t["style"]["font"], "size": t["style"]["size"], "anchor": t["style"]["anchor"]}


# Credits --------------------------------------------------------------------------------------------------------------
TOOLS_MADE_WITH = (("Image generation", "Codex"), ("Direction", "Claude"))
SOUND_TOOL = ("Voices and sound", "ElevenLabs")


def credits_markup(name: str, roles: list, characters: list, music: list, sound: bool) -> str:
    """The credits text (the `# Heading` markup that parse() reads) for a project.
    characters: [(name, voice name or None)]; music: [text]; sound: whether voices or sound effects are in the film."""
    blocks = []
    name = (name or "").strip()
    roles = [str(r).strip() for r in roles or [] if str(r).strip()]
    dot = " · "
    if name:
        blocks.append([("# " + dot.join(roles)) if roles else "# Created by", name])
    if characters:
        blocks.append(["# Characters"] + [f"{c} — voiced by {v}" if v else c for c, v in characters])
    if music:
        blocks.append(["# Music"] + [str(m) for m in music])
    made = [f"{a} — {b}" for a, b in TOOLS_MADE_WITH] + ([f"{SOUND_TOOL[0]} — {SOUND_TOOL[1]}"] if sound else [])
    blocks.append(["# Made with Animator"] + made)
    return "\n\n".join("\n".join(b) for b in blocks)
