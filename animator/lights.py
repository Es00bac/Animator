"""Shot lighting: the light rig a shot is lit by, evaluated per frame and per character, described in words and drawn
as a light study (the guide mannequin cel-lit by exactly these lights), so every drawing of a character is lit the
same way from frame to frame.

shot["lights"] = [{name, role: key|fill|rim|practical|ambient, color: "#rrggbb", intensity: 0..2,
                   dir: [x, y, z] (a direction toward the light: sun, moon, sky, a distant sign)
                   | pos: [x, y, z] (a lamp, a screen, a sign: the direction is from the character to it),
                   keys: [{f, dir|pos|color|intensity}] (optional, linear between keys: a swinging lamp, a flicker)}]
An "ambient" light has no direction: the color of the shadows.
"""

import math

from . import rig, timing

ROLE_WORD = {"key": "KEY light", "fill": "fill light", "rim": "RIM light", "practical": "practical light",
             "ambient": "shadow / ambient color"}
NAMED = {(255, 176, 64): "warm amber", (255, 214, 150): "warm tungsten", (255, 236, 200): "soft warm white",
         (240, 244, 255): "cool white", (120, 200, 255): "cold cyan", (60, 220, 255): "electric cyan",
         (90, 140, 255): "cold blue", (40, 60, 140): "deep night blue", (230, 60, 200): "bruised magenta",
         (255, 80, 160): "neon pink", (255, 40, 40): "alarm red", (120, 255, 140): "institutional green",
         (255, 150, 90): "dawn gold-orange", (255, 200, 120): "golden", (30, 30, 50): "near-black blue",
         (70, 50, 90): "dusky violet"}


def _rgb(h):
    h = (h or "#ffffff").lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def color_name(h) -> str:
    c = _rgb(h)
    best = min(NAMED, key=lambda k: sum((a - b) ** 2 for a, b in zip(k, c)))
    return f"{NAMED[best]} ({h})"


def _at(light, f):
    out = {k: v for k, v in light.items() if k != "keys"}
    keys = sorted(light.get("keys") or [], key=lambda k: k["f"])
    if keys:
        prev = max((k for k in keys if k["f"] <= f), key=lambda k: k["f"], default=keys[0])
        nxt = min((k for k in keys if k["f"] >= f), key=lambda k: k["f"], default=keys[-1])
        t = 0.0 if nxt["f"] == prev["f"] else (f - prev["f"]) / (nxt["f"] - prev["f"])
        for k in ("dir", "pos"):
            if k in prev and k in nxt:
                out[k] = timing.lerp(list(prev[k]), list(nxt[k]), t)
            elif k in prev:
                out[k] = prev[k]
        if "intensity" in prev or "intensity" in nxt:
            out["intensity"] = timing.lerp(prev.get("intensity", out.get("intensity", 1.0)),
                                           nxt.get("intensity", out.get("intensity", 1.0)), t)
        if "color" in prev or "color" in nxt:
            a, b = _rgb(prev.get("color", out.get("color"))), _rgb(nxt.get("color", out.get("color")))
            out["color"] = "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(a, b))
    return out


def evaluate(shot: dict, member: dict, f: float) -> list:
    """The shot's lights at frame f as seen by a character: [{name, role, rgb (0..1), intensity, dir (unit, toward the
    light) or None for ambient}]. Point lights aim from the character's chest."""
    lights = shot.get("lights") or []
    if not lights:
        return []
    chest = None
    if member:
        w = rig.solve(rig.evaluate(member.get("keys") or [], f), member.get("body"))
        chest = w["chest"]["pos"]
    out = []
    for raw in lights:
        L = _at(raw, f)
        d, far = None, False
        if L.get("role") != "ambient":
            if L.get("pos") is not None and chest is not None:
                d = [L["pos"][i] - chest[i] for i in range(3)]
                # a light with a place lights what is within its reach (the lit look's: its radius, else 3 m x sqrt(intensity))
                reach = float(L.get("radius") or 3.0 * math.sqrt(max(float(L.get("intensity", 1.0)), 0.05)))
                far = math.sqrt(sum(c * c for c in d)) > reach
            elif L.get("dir") is not None:
                d = list(L["dir"])
            if d:
                n = math.sqrt(sum(c * c for c in d)) or 1.0
                d = [c / n for c in d]
        out.append({"name": L.get("name") or L.get("role", "light"), "role": L.get("role", "key"),
                    "color": L.get("color", "#ffffff"), "rgb": [c / 255 for c in _rgb(L.get("color"))],
                    "intensity": float(L.get("intensity", 1.0)), "dir": d, "far": far})
    return out


def _where(d, cam) -> str:
    r, u, fw = rig.camera_basis(cam)
    x = sum(d[i] * r[i] for i in range(3))
    y = sum(d[i] * u[i] for i in range(3))
    z = -sum(d[i] * fw[i] for i in range(3))   # toward the camera
    parts = []
    if y > 0.35:
        parts.append("above")
    elif y < -0.35:
        parts.append("below")
    if x > 0.3:
        parts.append("screen right")
    elif x < -0.3:
        parts.append("screen left")
    if z > 0.35:
        parts.append("the front (camera side)")
    elif z < -0.35:
        parts.append("behind the character")
    return "from " + (", ".join(parts) if parts else "the side")


def describe(shot: dict, member: dict, f: float, cel: bool = True) -> str:
    """One paragraph for the drawing prompt: each light's color, strength and where it comes from on screen (the lights on at
    f that reach the character: a scene keyed for many cuts has dozens, a few of them on at once, and a neon sign across the
    city lights nobody here). cel=False leaves out the cel-shading sentence (a shot drawn in a style of its own)."""
    ls = [L for L in evaluate(shot, member, f) if L["intensity"] > 0 and not L["far"]]
    if not ls:
        return ""
    cam = rig.camera_at(shot, f)
    bits = []
    for L in ls:
        if L["role"] == "ambient":
            bits.append(f"shadows are {color_name(L['color'])}")
            continue
        if not L["dir"]:
            continue
        strength = "strong" if L["intensity"] >= 1.2 else "soft" if L["intensity"] < 0.6 else "medium"
        bits.append(f"{ROLE_WORD.get(L['role'], 'light')} ({L['name']}): {strength} {color_name(L['color'])} "
                    f"{_where(L['dir'], cam)}")
    return ("LIGHTING (keep it exactly the same on every frame of this shot; the attached light study shows it on the "
            "mannequin): " + "; ".join(bits) + "." + (" Cel shading: one hard-edged shadow tone where the key light does not "
            "reach, colored rim highlights on the edges facing the rim light." if cel else ""))


def describe_set(shot: dict, f: float) -> str:
    """The lighting paragraph for a background plate: where each light is and what it colors (the lights on at f)."""
    ls = [L for L in evaluate(shot, None, f) if L["intensity"] > 0]
    if not ls:
        return ""
    cam = rig.camera_at(shot, f)
    bits = []
    for L in ls:
        if L["role"] == "ambient":
            bits.append(f"shadows are {color_name(L['color'])}")
        elif L["dir"]:
            bits.append(f"{ROLE_WORD.get(L['role'], 'light')} ({L['name']}): {color_name(L['color'])} {_where(L['dir'], cam)}")
        else:
            bits.append(f"{L['name']}: {color_name(L['color'])}")
    return ("LIGHTING of the scene (the characters are lit the same way, so paint the set lit by these): "
            + "; ".join(bits) + ".")
