"""The lit look of the 3D animatic: colour, light and mood judged in 3D before anything is drawn (docs/design.md "Lit look").

This module is the data side, shared by the studio (validation, storage) and the renderer (`lit_render.py`, geometry in
`lit_geom.py`; the browser's twin is web/js/lit-data.js, lit-geom.js, lit-cpu.js and lit-gl.js, which must give the same
pictures: change both sides together, tests/test_lit.py runs them under node):

  shot["look"] = scene["look"] = {sky: ["#top", "#horizon"], fog: {color, near, far}, bloom: 0..1}   (each key optional)
  block (shot["objects"][i])    color "#rrggbb", emissive 0..1 (it glows, unlit), opacity 0..1 (glass, a projection)
  cast member                   palette {skin, hair, body, accent}  (costume colors of the lit mannequin)
  shot["lights"]                the light rig of lights.py, which now also light the whole scene, not only the light study

Colors are `#rrggbb`. All lighting is done in a "linear" space that squares the stored values (gamma 2) and the picture is
square-rooted again, so that lights mix like light does.
"""

import math
import re

from . import lights as lightrig

HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
HEX3 = re.compile(r"^#[0-9a-fA-F]{3}$")
MAX_LIGHTS = 8                      # the browser's shader has this many slots: the first lights on at a frame get them, there and here
DEFAULT_BLOCK = "#9aa0a6"
LOOK_KEYS = ("sky", "fog", "bloom")
PALETTE_KEYS = ("skin", "hair", "body", "accent")
MODES = ("auto", "lit", "plain")    # the setting animatic_look, and the `look` flag of a render: auto = lit when the shot has a look or lights

# What a shot without a look, a palette or lights gets when it is shown lit anyway.
DEFAULT_SKY = ("#46506a", "#8b93a6")                  # top, horizon
DEFAULT_GROUND = (0.28, 0.29, 0.36)                    # (sRGB 0..1) the floor, before the look's horizon tints it
GROUND_MIX = 0.5                                       # how much of the floor's color is the horizon's (times GROUND_HORIZON of its brightness)
GROUND_HORIZON = 0.65
DEFAULT_AMBIENT = (0.30, 0.32, 0.40)
DEFAULT_SKIN = "#d9a984"
# Two characters without palettes must not be told apart by their name tags only: the body and hair colors go round.
BODY_CYCLE = ("#5f7fb0", "#b0675f", "#6aa07a", "#a58a55", "#8a6fb0", "#5f9ea8")
HAIR_CYCLE = ("#2f2a33", "#5a3a28", "#c9a86a", "#1d1d24", "#7a3a30", "#3a3f52")
DEFAULT_FOG = {"near": 4.0, "far": 60.0}


# Checking what the person or the director writes ------------------------------------------------------------------------
def hex_color(v, what: str = "a color") -> str:
    """`#rrggbb` (any case, a leading # is added when missing) as lower-case `#rrggbb`; ValueError with a sentence otherwise."""
    s = str(v if v is not None else "").strip()
    if not s.startswith("#"):
        s = "#" + s
    if len(s) == 4 and HEX3.match(s):   # #f80 is #ff8800
        s = "#" + "".join(c * 2 for c in s[1:])
    if not HEX.match(s):
        raise ValueError(f"{what} must be a color like #ff8800, not {v!r}")
    return s.lower()


def _number(v, what: str, lo: float, hi: float) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be a number from {lo:g} to {hi:g}") from None
    if not math.isfinite(x) or not lo <= x <= hi:
        raise ValueError(f"{what} must be a number from {lo:g} to {hi:g}, not {v!r}")
    return x


def check_sky(v) -> list:
    if isinstance(v, str):
        v = [v, v]
    if not isinstance(v, (list, tuple)) or len(v) != 2:
        raise ValueError('look.sky is two colors, from the top to the horizon: ["#1a2a5a", "#e8a070"]')
    return [hex_color(v[0], "look.sky top"), hex_color(v[1], "look.sky horizon")]


def check_fog(v) -> dict:
    if not isinstance(v, dict):
        raise ValueError('look.fog is {"color": "#8090a8", "near": 6, "far": 60} (meters from the camera)')
    bad = set(v) - {"color", "near", "far"}
    if bad:
        raise ValueError(f"look.fog has no {', '.join(sorted(bad))}: use color, near, far")
    out = {"near": _number(v.get("near", DEFAULT_FOG["near"]), "look.fog.near", 0, 100000),
           "far": _number(v.get("far", DEFAULT_FOG["far"]), "look.fog.far", 0, 100000)}
    if out["far"] <= out["near"]:
        raise ValueError("look.fog.far must be farther than look.fog.near")
    if v.get("color") is not None:
        out["color"] = hex_color(v["color"], "look.fog.color")
    return {"color": out.pop("color"), **out} if "color" in out else out


def merge_look(old, new):
    """A shot's or scene's look with `new` merged in by key (sky, fog, bloom: each given key replaces that whole key, a key
    given as null is removed); look = null removes the whole look. Returns the stored look, or None when nothing is left."""
    if new is None:
        return None
    if not isinstance(new, dict):
        raise ValueError('look is {"sky": ["#top", "#horizon"], "fog": {"color", "near", "far"}, "bloom": 0..1}')
    bad = set(new) - set(LOOK_KEYS)
    if bad:
        raise ValueError(f"look has no {', '.join(sorted(bad))}: use sky, fog, bloom")
    out = dict(old or {})
    for k, v in new.items():
        if v is None:
            out.pop(k, None)
        elif k == "sky":
            out[k] = check_sky(v)
        elif k == "fog":
            out[k] = check_fog(v)
        else:
            out[k] = _number(v, "look.bloom", 0, 1)
    return out or None


def check_cut_look(v):
    """A cut's own look over its scene's (scene["cuts"][i]["look"]): the keys of a look, each checked as merge_look does, and a key
    given as null stays (it takes that key off for this cut: no fog in the flash). None when it says nothing."""
    if v is None:
        return None
    if not isinstance(v, dict):
        raise ValueError('a cut\'s look is {"sky": [...], "fog": {...}, "bloom": 0..1}, like a scene\'s')
    bad = set(v) - set(LOOK_KEYS)
    if bad:
        raise ValueError(f"look has no {', '.join(sorted(bad))}: use sky, fog, bloom")
    out = merge_look(None, {k: x for k, x in v.items() if x is not None}) or {}
    out.update({k: None for k, x in v.items() if x is None})
    return out or None


def over_look(base, over):
    """The look of a cut: its scene's with the cut's own keys over it (a key the cut gives as null is taken off); None when empty."""
    if not over:
        return base
    out = dict(base or {})
    for k, v in over.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = v
    return out or None


def diff_look(base, view):
    """What `view` (a cut's look as shown) says over `base` (its scene's): the keys it changed, null for a key it took off; None when it
    is the scene's look. The inverse of over_look."""
    base, view = base or {}, view or {}
    out = {k: view[k] for k in LOOK_KEYS if k in view and view[k] != base.get(k)}
    out.update({k: None for k in LOOK_KEYS if k in base and k not in view})
    return out or None


def check_cut_lights(v):
    """A cut's own light rig (scene["cuts"][i]["lights"]), which stands in for the scene's during that cut (spotlights, flashes): a
    list of lights like the scene's, keys in scene frames. None when it is empty."""
    if v is None or v == []:
        return None
    if not isinstance(v, list) or not all(isinstance(L, dict) for L in v):
        raise ValueError("a cut's lights are a list of lights like the scene's: [{name, role, color, intensity, dir | pos, keys}]")
    return v


def merge_palette(old, new):
    """A cast member's palette with `new` merged in (a key given as null goes back to the default); None when nothing is left."""
    if new is None:
        return None
    if not isinstance(new, dict):
        raise ValueError('palette is {"skin": "#d9a984", "hair": "#2f2a33", "body": "#5f7fb0", "accent": "#d65a4a"}')
    bad = set(new) - set(PALETTE_KEYS)
    if bad:
        raise ValueError(f"palette has no {', '.join(sorted(bad))}: use skin, hair, body, accent")
    out = dict(old or {})
    for k, v in new.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = hex_color(v, f"palette.{k}")
    return out or None


def check_block(changes: dict) -> dict:
    """The lit-look fields of a layout block's changes, checked: {color?, emissive?, opacity?} as stored (None: take it off,
    so the block is the default again)."""
    out = {}
    if "color" in changes:
        out["color"] = DEFAULT_BLOCK if changes["color"] is None else hex_color(changes["color"], "color")
    if "emissive" in changes:
        out["emissive"] = None if changes["emissive"] is None else _number(changes["emissive"], "emissive", 0, 1)
    if "opacity" in changes:
        out["opacity"] = None if changes["opacity"] is None else _number(changes["opacity"], "opacity", 0, 1)
    return out


# Reading it back for rendering (never raises: a malformed value is the default) -------------------------------------------
def parse(h, default=(0.6, 0.6, 0.6)):
    """`#rrggbb` -> (r, g, b) in 0..1 (sRGB, as written); the default for anything else."""
    if isinstance(h, str) and HEX.match(h.strip()):
        s = h.strip()
        return tuple(int(s[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
    return tuple(default)


def lin(c):
    """sRGB-ish (0..1) -> the linear working space (squared)."""
    return tuple(x * x for x in c)


def effective_look(shot: dict) -> dict:
    """The look a renderer uses: {sky_top, sky_hor (linear rgb), fog: {color (linear), near, far} | None, bloom 0..1,
    ground (linear), has_sky}."""
    look = shot.get("look") or {}
    sky = look.get("sky") if isinstance(look.get("sky"), (list, tuple)) and len(look["sky"]) == 2 else None
    top = parse((sky or DEFAULT_SKY)[0], parse(DEFAULT_SKY[0]))
    hor = parse((sky or DEFAULT_SKY)[1], parse(DEFAULT_SKY[1]))
    fog = look.get("fog") if isinstance(look.get("fog"), dict) else None
    out_fog = None
    if fog:
        try:
            near, far = float(fog.get("near", DEFAULT_FOG["near"])), float(fog.get("far", DEFAULT_FOG["far"]))
        except (TypeError, ValueError):
            near, far = DEFAULT_FOG["near"], DEFAULT_FOG["far"]
        if not far > near:
            far = near + 1.0
        out_fog = {"color": lin(parse(fog.get("color"), hor)), "near": near, "far": far}
    try:
        bloom = max(0.0, min(1.0, float(look.get("bloom") or 0.0)))
    except (TypeError, ValueError):
        bloom = 0.0
    ground = tuple((1 - GROUND_MIX) * g + GROUND_MIX * GROUND_HORIZON * h for g, h in zip(DEFAULT_GROUND, hor))
    mid = tuple((a + b) / 2 for a, b in zip(top, hor))
    ambient = tuple(0.55 * (0.52 * a + 0.48 * m) for a, m in zip(DEFAULT_AMBIENT, mid))
    return {"sky_top": lin(top), "sky_hor": lin(hor), "fog": out_fog, "bloom": bloom, "ground": lin(ground),
            "ambient": lin(ambient), "has_sky": sky is not None}


def palette_of(member: dict, index: int = 0) -> dict:
    """{skin, hair, body, accent} as linear rgb for a cast member: its own palette over the defaults (the body and hair colors of a
    member without one go round with its place in the cast). accent is None unless the palette has one: then the scarf area (the
    neck) and the shoes are skin and darkened body color."""
    p = member.get("palette") if isinstance(member.get("palette"), dict) else {}
    dflt = {"skin": DEFAULT_SKIN, "hair": HAIR_CYCLE[index % len(HAIR_CYCLE)], "body": BODY_CYCLE[index % len(BODY_CYCLE)]}
    out = {k: lin(parse(p.get(k), parse(dflt[k]))) for k in ("skin", "hair", "body")}
    out["accent"] = lin(parse(p["accent"])) if isinstance(p.get("accent"), str) and HEX.match(p["accent"].strip()) else None
    return out


def block_look(o: dict) -> dict:
    """{color (linear), emissive, opacity} of a layout block."""
    def unit(v, d):
        try:
            return max(0.0, min(1.0, float(d if v is None else v)))
        except (TypeError, ValueError):
            return d
    return {"color": lin(parse(o.get("color"), parse(DEFAULT_BLOCK))), "emissive": unit(o.get("emissive"), 0.0),
            "opacity": unit(o.get("opacity"), 1.0)}


def _unit(v):
    n = math.sqrt(sum(c * c for c in v))
    return None if n < 1e-9 else [c / n for c in v]


def lights_at(shot: dict, f: float, cam: dict | None = None) -> list:
    """The shot's light rig at frame f, ready for shading: [{role, rgb (linear 0..1), intensity, dir (unit, toward the light) or
    None, pos [x, y, z] or None, radius (a practical light's reach, meters)}], at most MAX_LIGHTS. A rig without lights gets the
    default one (key, fill, rim from the camera's side: `cam` is the staging camera), and a rig without an ambient light the look's
    default shadow color. A light without a direction or a position is left out (as in lights.evaluate).

    Only the lights on at f take places: a scene keyed for many cuts has dozens of lights and a few of them on at once (the Root
    and Relay opening: 92), and a light at zero adds nothing. An ambient light that is off still says the shadows are black when no
    other ambient light is on, so one of those is kept."""
    out = []
    for raw in shot.get("lights") or []:
        try:
            L = lightrig._at(raw, f)
            role = L.get("role") if L.get("role") in lightrig.ROLE_WORD else "key"
            rgb = lin(parse(L.get("color"), (1.0, 1.0, 1.0)))
            inten = max(0.0, min(4.0, float(L.get("intensity", 1.0))))
            d = _unit([float(c) for c in L["dir"]][:3]) if L.get("dir") is not None else None
            p = [float(c) for c in L["pos"]][:3] if L.get("pos") is not None else None
            radius = float(L["radius"]) if L.get("radius") else 3.0 * math.sqrt(max(inten, 0.05))
        except (TypeError, ValueError, KeyError, IndexError):
            continue
        if role != "ambient" and d is None and (p is None or len(p) != 3):
            continue
        if inten <= 0.0 and role != "ambient":
            continue
        out.append({"role": role, "rgb": list(rgb), "intensity": inten, "dir": d, "pos": p if d is None else None,
                    "radius": max(0.05, radius)})
    dark = [L for L in out if L["role"] == "ambient" and L["intensity"] <= 0.0]
    if dark:
        lit_amb = any(L["role"] == "ambient" and L["intensity"] > 0.0 for L in out)
        out = [L for L in out if not (L["role"] == "ambient" and L["intensity"] <= 0.0) or (not lit_amb and L is dark[0])]
    out = out[:MAX_LIGHTS]
    if not shot.get("lights"):
        out = default_lights(cam or {"pos": [0, 1.4, 6], "target": [0, 1, 0]}, effective_look(shot))
    return out


def default_lights(cam: dict, look: dict) -> list:
    """The light rig of a lit shot that has none: a warm key from the camera's upper left, a cool fill from its right and a rim
    from behind and above the subject in the color of the horizon, so that characters stand out whatever the sky is."""
    from . import rig

    right, up, fwd = rig.camera_basis(cam)
    key = _unit([-fwd[i] + 0.6 * up[i] - 0.35 * right[i] for i in range(3)])
    fill = _unit([-fwd[i] + 0.1 * up[i] + 0.6 * right[i] for i in range(3)])
    rim = _unit([fwd[i] * 0.55 + 0.55 * up[i] + 0.35 * right[i] for i in range(3)])
    hor = look["sky_hor"]
    top = look["sky_top"]
    return [
        {"role": "key", "rgb": [1.0, 0.86, 0.72], "intensity": 0.95, "dir": key, "pos": None, "radius": 3.0},
        {"role": "fill", "rgb": [0.5 * top[0] + 0.1, 0.5 * top[1] + 0.12, 0.5 * top[2] + 0.2], "intensity": 0.42, "dir": fill,
         "pos": None, "radius": 3.0},
        {"role": "rim", "rgb": [min(1.0, 1.4 * hor[0] + 0.2), min(1.0, 1.4 * hor[1] + 0.2), min(1.0, 1.4 * hor[2] + 0.2)],
         "intensity": 0.8, "dir": rim, "pos": None, "radius": 3.0},
    ]


# Which look an animatic frame has -----------------------------------------------------------------------------------------
def wanted(shot: dict) -> bool:
    """The shot has a look or lights: the animatic is lit unless the person or the call says plain."""
    return bool(shot.get("look")) or bool(shot.get("lights"))


def is_lit(shot: dict, flag=None, setting=None) -> bool:
    """Whether an animatic frame of the shot is drawn lit: `flag` (the call's: lit | plain | auto | None) over the studio's setting
    animatic_look (lit | plain | auto), and auto means lit when the shot has a look or lights."""
    mode = flag if flag in MODES else setting if setting in MODES else "auto"
    if mode == "lit":
        return True
    if mode == "plain":
        return False
    return wanted(shot)
