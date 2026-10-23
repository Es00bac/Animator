#!/usr/bin/env python3
"""Draws the Animator icon: a film frame with a jointed figure leaping through it and two fading "onion skin" ghosts
behind it (the tracing-paper trail an animator flips between).

    python3 electron/icons/make_icons.py      # rewrites animator.svg and animator-{16,32,48,64,128,256,512}.png here

The picture is described once, in 512 x 512 units, and drawn twice: as SVG text, and with Pillow (supersampled, so edges
are smooth). Sizes below 64 leave out what would only be noise there (ghosts and joint pivots, then sprocket holes) and
thicken the figure so the icon stays legible in a panel or a title bar. Pillow is the only dependency.
"""

from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

HERE = Path(__file__).resolve().parent
SIZES = (16, 32, 48, 64, 128, 256, 512)

TILE, TILE_R = (24, 24, 488, 488), 104            # the film
TILE_COLORS = ("#4c54cc", "#1e2260")              # top, bottom: the studio's indigo, darkened
WINDOW, WINDOW_R = (118, 70, 394, 442), 34        # the picture
WINDOW_SMALL = (76, 70, 436, 442)                 # ... where there are no sprocket holes to leave room for
WINDOW_COLORS = ("#ffecc8", "#f5a45a")            # top, bottom: warm light
HOLE_COLOR, HOLE_W, HOLE_H, HOLE_R = "#e6e8ff", 38, 54, 11
HOLES = [(x, 100 + 64 * i) for x in (71, 441) for i in range(6)]   # sprocket hole centres
INK, PIVOT = "#1d2160", "#fff3d9"                 # the figure, and the dot inside each joint
GHOSTS = ((-50, 12, 0.26), (-100, 24, 0.13))      # dx, dy, opacity of the earlier drawings

# The figure mid-stride, facing right (units inside the window). Bones are (from, to, width); joints get a disc.
J = {"head": (292, 146), "neck": (279, 190), "shoulder": (273, 205), "hip": (245, 294),
     "elbow_f": (322, 228), "hand_f": (352, 180), "elbow_b": (229, 232), "hand_b": (182, 262),
     "knee_f": (312, 318), "foot_f": (328, 382), "knee_b": (212, 352), "foot_b": (150, 396)}
BONES = [("neck", "hip", 34), ("shoulder", "elbow_f", 25), ("elbow_f", "hand_f", 23), ("shoulder", "elbow_b", 25),
         ("elbow_b", "hand_b", 23), ("hip", "knee_f", 29), ("knee_f", "foot_f", 25), ("hip", "knee_b", 29),
         ("knee_b", "foot_b", 25)]
HEAD_R, JOINT_R, PIVOT_R = 31, 18, 8
JOINTS = ["shoulder", "elbow_f", "hand_f", "elbow_b", "hand_b", "hip", "knee_f", "foot_f", "knee_b", "foot_b"]


def detail(size):
    """What to draw at this size: sprocket holes, ghosts, joint pivots, and how much to thicken the figure."""
    return {"holes": size >= 48, "ghosts": size >= 64, "pivots": size >= 64,
            "bold": 1.0 if size >= 64 else 1.3 if size >= 32 else 1.7}


def geometry(size):
    """The film, picture and sprocket holes for this size. Up to 48 px their edges are moved onto whole pixels (and the
    film hugs the canvas edge) so they stay crisp; without sprocket holes the picture takes the whole width."""
    def snap(v):
        return v if size > 48 else int(v * size / 512 + 0.5) * 512 / size
    tile = TILE if size > 48 else (512 / size,) * 2 + (512 - 512 / size,) * 2
    window = WINDOW if size >= 48 else WINDOW_SMALL
    holes = [(snap(x - HOLE_W / 2), snap(y - HOLE_H / 2), snap(x + HOLE_W / 2), snap(y + HOLE_H / 2)) for x, y in HOLES]
    return {"tile": tuple(snap(v) for v in tile), "window": tuple(snap(v) for v in window), "holes": holes}


def figure(dx=0, dy=0, bold=1.0, pivots=True):
    """The figure as drawing steps: ('bone', a, b, width), ('disc', centre, radius, colour)."""
    p = {k: (x + dx, y + dy) for k, (x, y) in J.items()}
    steps = [("bone", p[a], p[b], w * bold) for a, b, w in BONES]
    steps.append(("disc", p["head"], HEAD_R * (1 + (bold - 1) * 0.5), INK))
    for name in JOINTS:
        steps.append(("disc", p[name], JOINT_R * bold if name != "hip" else JOINT_R * bold * 1.15, INK))
    if pivots:
        steps += [("disc", p[name], PIVOT_R, PIVOT) for name in JOINTS if name not in ("hand_f", "hand_b", "foot_f", "foot_b")]
    return steps


# ---------------------------------------------------------------------------------------------------- SVG
def svg():
    d = detail(512)
    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512">',
           "<title>Animator</title>", "<defs>",
           f'<linearGradient id="film" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{TILE_COLORS[0]}"/>'
           f'<stop offset="1" stop-color="{TILE_COLORS[1]}"/></linearGradient>',
           f'<linearGradient id="light" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{WINDOW_COLORS[0]}"/>'
           f'<stop offset="1" stop-color="{WINDOW_COLORS[1]}"/></linearGradient>',
           f'<clipPath id="window"><rect {rect(WINDOW, WINDOW_R)}/></clipPath>', "</defs>",
           f'<rect {rect(TILE, TILE_R)} fill="url(#film)"/>']
    out += [f'<rect x="{x - HOLE_W / 2:g}" y="{y - HOLE_H / 2:g}" width="{HOLE_W}" height="{HOLE_H}" rx="{HOLE_R}" fill="{HOLE_COLOR}"/>'
            for x, y in HOLES]
    out.append(f'<rect {rect(WINDOW, WINDOW_R)} fill="url(#light)"/>')
    out.append('<g clip-path="url(#window)">')
    for dx, dy, opacity in GHOSTS:
        out.append(f'<g opacity="{opacity}">' + "".join(svg_step(s) for s in figure(dx, dy, pivots=False)) + "</g>")
    out.append("</g>")
    out += [svg_step(s) for s in figure(pivots=d["pivots"])]
    out.append("</svg>")
    return "\n".join(out) + "\n"


def rect(box, r):
    x0, y0, x1, y1 = box
    return f'x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}" rx="{r}"'


def svg_step(s):
    if s[0] == "bone":
        (ax, ay), (bx, by), w = s[1:]
        return f'<line x1="{ax}" y1="{ay}" x2="{bx}" y2="{by}" stroke="{INK}" stroke-width="{w:g}" stroke-linecap="round"/>'
    (cx, cy), r, color = s[1:]
    return f'<circle cx="{cx}" cy="{cy}" r="{r:g}" fill="{color}"/>'


# ------------------------------------------------------------------------------------------------- Pillow
def hexrgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def gradient(w, h, top, bottom):
    img = Image.new("RGB", (w, h))
    t, b = hexrgb(top), hexrgb(bottom)
    px = ImageDraw.Draw(img)
    for y in range(h):
        f = y / max(1, h - 1)
        px.line([(0, y), (w, y)], fill=tuple(round(t[i] + (b[i] - t[i]) * f) for i in range(3)))
    return img


def edges(box, k):
    """A box in icon units as Pillow wants it on the supersampled canvas (it counts the last pixel as inside)."""
    return [box[0] * k, box[1] * k, box[2] * k - 1, box[3] * k - 1]


def mask_of(px, box, r, k):
    m = Image.new("L", (px, px), 0)
    ImageDraw.Draw(m).rounded_rectangle(edges(box, k), radius=r * k, fill=255)
    return m


def draw_steps(img, steps, k):
    g = ImageDraw.Draw(img)
    for s in steps:
        if s[0] == "bone":
            (ax, ay), (bx, by), w = s[1:]
            g.line([(ax * k, ay * k), (bx * k, by * k)], fill=INK, width=round(w * k))
            for cx, cy in ((ax, ay), (bx, by)):          # round caps
                g.ellipse([(cx - w / 2) * k, (cy - w / 2) * k, (cx + w / 2) * k, (cy + w / 2) * k], fill=INK)
        else:
            (cx, cy), r, color = s[1:]
            g.ellipse([(cx - r) * k, (cy - r) * k, (cx + r) * k, (cy + r) * k], fill=color)


def render(size):
    d, geo = detail(size), geometry(size)
    ss = 8 if size <= 64 else 4 if size <= 256 else 2      # supersampling factor
    px = size * ss
    k = px / 512
    img = Image.new("RGBA", (px, px), (0, 0, 0, 0))

    tile_mask = mask_of(px, geo["tile"], TILE_R, k)
    img.paste(gradient(px, px, *TILE_COLORS).convert("RGBA"), (0, 0), tile_mask)

    if d["holes"]:
        holes = Image.new("L", (px, px), 0)
        hg = ImageDraw.Draw(holes)
        for box in geo["holes"]:
            hg.rounded_rectangle(edges(box, k), radius=HOLE_R * k, fill=255)
        img.paste(Image.new("RGBA", (px, px), hexrgb(HOLE_COLOR) + (255,)), (0, 0), holes)

    window = mask_of(px, geo["window"], WINDOW_R, k)
    img.paste(gradient(px, px, *WINDOW_COLORS).convert("RGBA"), (0, 0), window)

    if d["ghosts"]:
        for dx, dy, opacity in GHOSTS:
            ghost = Image.new("RGBA", (px, px), (0, 0, 0, 0))
            draw_steps(ghost, figure(dx, dy, pivots=False), k)
            alpha = ImageChops.multiply(ghost.getchannel("A"), window).point(lambda v, o=opacity: round(v * o))
            ghost.putalpha(alpha)
            img = Image.alpha_composite(img, ghost)

    fig = Image.new("RGBA", (px, px), (0, 0, 0, 0))
    draw_steps(fig, figure(bold=d["bold"], pivots=d["pivots"]), k)
    img = Image.alpha_composite(img, fig)
    return img.resize((size, size), Image.BOX)    # an exact average of the supersampled pixels: no ringing at the edges


def main():
    (HERE / "animator.svg").write_text(svg())
    for size in SIZES:
        render(size).save(HERE / f"animator-{size}.png", optimize=True)
        print(f"animator-{size}.png")


if __name__ == "__main__":
    main()
