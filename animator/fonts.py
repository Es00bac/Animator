"""Fonts for titles: the families installed on this machine, looks that pick the best of them, and clean fallbacks.

Only fonts that fontconfig (`fc-list`) knows are offered, because the studio draws text twice and both must find the
same letters: Pillow opens the face file (animator/vector.py), the browser asks for the family by name (web/js/
stage-vector.js). A *look* ("sans", "display", "serif", "elegant", "comic", "mono") is an ordered wish list; the first
family of the list that is installed is used, then DejaVu Sans / Liberation Sans, so a title always draws something.

A face is an upright, normal-width style of one family at one CSS weight (100..900). Variable fonts count as their named
instances (fontconfig lists "Inter Bold" with the instance in the high bits of its index, which FreeType understands).
Weights are snapped to ones the family really has, so the browser never fakes a bold the file does not contain.
"""

import functools
import shutil
import subprocess

# fontconfig weight -> CSS weight, the table of FcWeightToOpenType (linear in between).
_FC_TO_CSS = ((0, 100), (40, 200), (50, 300), (55, 350), (75, 380), (80, 400), (100, 500), (180, 600), (200, 700),
              (205, 800), (210, 900), (215, 1000))
FORMAT = r"%{family[0]}\t%{style[0]}\t%{weight}\t%{slant}\t%{width}\t%{variable}\t%{index}\t%{file}\t%{lang}\t%{fontformat}\n"
OPENTYPE = ("TrueType", "CFF")  # what both FreeType and the browser can open (Type 1 fonts only open in Pillow)
LAST_RESORT = ("DejaVu Sans", "Liberation Sans", "Arial")

# id -> (label, what it is for, families in order of preference). The first one installed wins.
LOOKS = {
    "sans": ("Clean sans", "Modern and easy to read: names, captions, credits",
             ["Montserrat", "Lato", "Open Sans", "Source Sans 3", "Noto Sans", "Liberation Sans", "Nimbus Sans", "Carlito",
              "DejaVu Sans"]),
    "display": ("Bold display", "Tall, heavy letters for big film titles",
                ["Bebas Neue", "Oswald", "Anton", "Staatliches", "Barlow", "Roboto Condensed", "Nimbus Sans Narrow",
                 "Liberation Sans", "DejaVu Sans"]),
    "serif": ("Classic serif", "Warm and bookish: title cards, quotes",
              ["Playfair Display", "Lora", "Libre Baskerville", "EB Garamond", "Source Serif 4", "P052", "Noto Serif",
               "Liberation Serif", "Nimbus Roman", "DejaVu Serif"]),
    "elegant": ("Elegant", "Fine and formal: chapter cards, dramas",
                ["Cinzel", "Cormorant Garamond", "DM Serif Display", "Noto Serif Display", "URW Bookman", "Liberation Serif",
                 "DejaVu Serif"]),
    "comic": ("Comic and action", "Loud and playful, like a comic book",
              ["Bangers", "Luckiest Guy", "Lilita One", "Comic Neue", "Nimbus Sans Narrow", "Liberation Sans", "DejaVu Sans"]),
    "mono": ("Typewriter", "Even letters, like a typed page or a computer",
             ["Cousine", "JetBrains Mono", "IBM Plex Mono", "Liberation Mono", "Nimbus Mono PS", "Hack", "DejaVu Sans Mono"]),
}
DEFAULT_LOOK = "sans"


def css_weight(fc: float) -> int:
    """The CSS weight (100..1000) of a fontconfig weight."""
    pts = _FC_TO_CSS
    if fc <= pts[0][0]:
        return pts[0][1]
    for (a, wa), (b, wb) in zip(pts, pts[1:]):
        if fc <= b:
            return round(wa + (wb - wa) * (fc - a) / (b - a))
    return pts[-1][1]


@functools.lru_cache(maxsize=1)
def _scan() -> dict:
    """{family: {"lang": set of language codes, "faces": {css weight: (file, index)}}} from fontconfig, or {} without it."""
    exe = shutil.which("fc-list")
    if not exe:
        return {}
    try:
        out = subprocess.run([exe, "--format", FORMAT], capture_output=True, text=True, timeout=30, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    found: dict = {}
    for line in out.splitlines():
        cols = line.split("\t")
        if len(cols) < 10:
            continue
        family, _style, weight, slant, width, variable, index, path, lang, kind = cols[:10]
        try:
            fc_w, fc_slant, fc_width, idx = float(weight), float(slant), float(width), int(index)
        except ValueError:
            continue  # a variable font's whole range ("[40 200]"): its named instances are listed on their own lines
        if not family or variable == "True" or fc_slant != 0 or fc_width != 100 or kind not in OPENTYPE:
            continue
        entry = found.setdefault(family, {"lang": set(), "faces": {}})
        entry["lang"].update(lang.split("|"))
        w = css_weight(fc_w)
        if w not in entry["faces"] or path < entry["faces"][w][0]:  # a family installed twice: the same pick every run
            entry["faces"][w] = (path, idx)
    return {k: found[k] for k in sorted(found, key=str.casefold)}


def clear_cache():
    """Forget what was scanned (tests; a font installed while the studio runs needs this or a restart)."""
    _scan.cache_clear()
    _by_lower.cache_clear()


@functools.lru_cache(maxsize=1)
def _by_lower() -> dict:
    return {name.casefold(): name for name in _scan()}


def installed(name: str | None) -> str | None:
    """The installed family called `name` (any capitals), or None."""
    return _by_lower().get(str(name or "").strip().casefold())


def weights(family: str) -> list:
    """The CSS weights the installed family has, light to heavy ([] when it is not installed)."""
    entry = _scan().get(installed(family) or "")
    return sorted(entry["faces"]) if entry else []


def snap_weight(family: str, weight) -> int:
    """The weight of `family` closest to `weight` (a heavier one on a tie), or `weight` itself when nothing is known."""
    try:
        want = int(round(float(weight)))
    except (TypeError, ValueError):
        want = 400
    want = max(100, min(900, want))
    have = weights(family)
    return min(have, key=lambda w: (abs(w - want), -w)) if have else want


def face(family: str, weight=400):
    """(file, face index, weight) of the installed family at the weight closest to `weight`, or None."""
    name = installed(family)
    if not name:
        return None
    w = snap_weight(name, weight)
    path, idx = _scan()[name]["faces"][w]
    return path, idx, w


def look_family(look: str) -> str | None:
    """The family a look stands for on this machine: the first of its list that is installed."""
    spec = LOOKS.get(look)
    if not spec:
        return None
    return next((installed(f) for f in spec[2] if installed(f)), None)


def resolve(font: str | None, weight=None) -> tuple:
    """(family, weight) to draw with. `font` is a look id, an installed family (any capitals) or empty (the default look);
    something that is not installed falls back to the default look, and then to DejaVu Sans / Liberation Sans, so there
    is always an answer. With no fontconfig at all the answer is ("DejaVu Sans", 400-ish) and the caller's own fallbacks
    (Pillow's list, the browser's CSS stack) apply."""
    want = 400 if weight is None else weight
    key = str(font or "").strip()
    family = look_family(key.casefold()) or installed(key) or look_family(DEFAULT_LOOK)
    if not family:
        family = next((installed(f) for f in LAST_RESORT if installed(f)), None) or LAST_RESORT[0]
    return family, snap_weight(family, want)


def english_families() -> list:
    """Installed families that cover English text (not the dozens of fonts for other scripts), alphabetical."""
    return [name for name, e in _scan().items() if "en" in e["lang"]]


def catalog() -> dict:
    """What the interface offers: the looks (with the family each uses here) and every installed family with its weights."""
    looks = [{"id": k, "label": v[0], "hint": v[1], "family": look_family(k) or resolve(k)[0]} for k, v in LOOKS.items()]
    return {"looks": looks, "default": look_family(DEFAULT_LOOK) or resolve(None)[0],
            "families": [{"family": n, "weights": weights(n)} for n in english_families()],
            "fontconfig": bool(_scan())}
