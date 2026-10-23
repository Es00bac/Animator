"""How a frame is built, as a picture: the composite with every layer outlined and labeled (what it is, its depth,
parallax, transform), the 3D mannequins over it, a top-down map of the staging (camera and view cone, characters,
set pieces, the cards the camera-mapped plates sit on) and the layer stack in compositing order."""

import math

from PIL import Image, ImageDraw

from . import compose, guide, rig, timing, vector

PALETTE = [(255, 99, 72), (72, 219, 251), (254, 202, 87), (95, 39, 205), (29, 209, 161), (255, 159, 243),
           (84, 160, 255), (238, 82, 83), (16, 172, 132), (243, 104, 224), (10, 189, 227), (255, 184, 0)]


def _color(i):
    return PALETTE[i % len(PALETTE)]


def _describe(shot, layer, f):
    kind = layer.get("kind")
    bits = [kind]
    if layer.get("projection"):
        bits.append(f"3D card {layer['projection'].get('depth') or 'far'} m")
    if layer.get("object_id"):
        bits.append("set piece")
    if layer.get("cast_id"):
        bits.append("character" + (f" ({layer['part']})" if layer.get("part") else ""))
        if layer.get("carry"):
            bits.append("carried by rig")
        if layer.get("cycle"):
            bits.append("cycle")
    par = float(layer.get("parallax", 1.0))
    if par != 1.0:
        bits.append(f"parallax {par:g}")
    p = compose._props(layer, f)
    if abs(p.get("scale_x", 1) - 1) > 0.01 or abs(p.get("scale_y", 1) - 1) > 0.01:
        bits.append(f"scale {p.get('scale_x', 1):.2f}")
    if abs(p.get("rotation", 0)) > 0.1:
        bits.append(f"rot {p['rotation']:.0f}°")
    if abs(p.get("x", 0)) > 0.5 or abs(p.get("y", 0)) > 0.5:
        bits.append(f"move {p.get('x', 0):.0f},{p.get('y', 0):.0f}")
    if layer.get("blend") not in (None, "normal"):
        bits.append(layer["blend"])
    return " · ".join(bits)


def _map(shot, f, size):
    """Top-down staging map (x right, -z up): camera, view cone, cast, blocks, plate cards."""
    w, h = size
    img = Image.new("RGB", size, (24, 26, 30))
    d = ImageDraw.Draw(img)
    cam = rig.camera_at(shot, f)
    pts = [cam["pos"]]
    blocks = rig.objects_at(shot, f)   # (where each block is at f)
    for m in shot.get("cast") or []:
        pts.append(rig.evaluate(m.get("keys") or [], f)["root"]["pos"])
    for o in blocks:
        pts.append(o["pos"])
    xs, zs = [p[0] for p in pts], [p[2] for p in pts]
    cx, cz = (min(xs) + max(xs)) / 2, (min(zs) + max(zs)) / 2
    span = max(max(xs) - min(xs), max(zs) - min(zs), 4.0) * 1.25
    k = min(w, h) / span

    def P(x, z):
        return (w / 2 + (x - cx) * k, h / 2 + (z - cz) * k)

    for gx in range(int(cx - span), int(cx + span) + 1):  # 1 m grid
        d.line([P(gx, cz - span), P(gx, cz + span)], fill=(34, 37, 42))
    for gz in range(int(cz - span), int(cz + span) + 1):
        d.line([P(cx - span, gz), P(cx + span, gz)], fill=(34, 37, 42))
    for o in blocks:
        a = math.radians(float(o.get("rot_y") or 0))
        sx, _sy, sz = o["size"]
        corners = [(o["pos"][0] + dx * math.cos(a) + dz * math.sin(a), o["pos"][2] - dx * math.sin(a) + dz * math.cos(a))
                   for dx, dz in ((-sx / 2, -sz / 2), (sx / 2, -sz / 2), (sx / 2, sz / 2), (-sx / 2, sz / 2))]
        d.polygon([P(*c) for c in corners], outline=(150, 150, 160), fill=(70, 72, 80))
    for i, layer in enumerate(shot.get("layers") or []):
        pr = layer.get("projection")
        if not pr or not pr.get("depth") or not layer.get("visible", True):
            continue
        pc = pr["camera"]
        r, _u, fw = rig.camera_basis(pc)
        c = [pc["pos"][j] + fw[j] * pr["depth"] for j in range(3)]
        half = pr["depth"] * math.tan(math.radians(pc.get("fov", 35)) / 2) * 1.8
        d.line([P(c[0] - r[0] * half, c[2] - r[2] * half), P(c[0] + r[0] * half, c[2] + r[2] * half)],
               fill=_color(i), width=3)
    for m in shot.get("cast") or []:
        pose = rig.evaluate(m.get("keys") or [], f)
        p = pose["root"]["pos"]
        yaw = math.radians(pose["root"].get("yaw", 0))
        q = P(p[0], p[2])
        d.ellipse([q[0] - 6, q[1] - 6, q[0] + 6, q[1] + 6], fill=(250, 250, 250))
        d.line([q, (q[0] + 14 * math.sin(yaw), q[1] + 14 * math.cos(yaw))], fill=(250, 250, 250), width=2)
        d.text((q[0] + 8, q[1] - 6), m["name"], fill=(250, 250, 250), font=vector._font(13))
    r, _u, fw = rig.camera_basis(cam)
    q = P(cam["pos"][0], cam["pos"][2])
    half = math.radians(cam.get("fov", 35)) / 2 * 16 / 9
    far = span * 0.6
    for sgn in (-1, 1):
        a = math.atan2(fw[0], fw[2]) + sgn * half
        d.line([q, (q[0] + math.sin(a) * far * k, q[1] + math.cos(a) * far * k)], fill=(255, 220, 0), width=1)
    d.polygon([(q[0] - 7, q[1] - 7), (q[0] + 7, q[1] - 7), (q[0] + 7, q[1] + 7), (q[0] - 7, q[1] + 7)],
              fill=(255, 220, 0))
    d.text((6, 4), "TOP VIEW (1 m grid)", fill=(200, 200, 200), font=vector._font(13))
    return img


def render_breakdown(store, shot: dict, f: int, width: int = 1280, cache: dict | None = None) -> Image.Image:
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    mw = round(width * 0.75)
    mh = round(mw * H / W)
    trace = []
    frame = compose.render_frame(store, shot, f, "animatic", (mw, mh), cache, rig=0.35, trace=trace).convert("RGB")
    d = ImageDraw.Draw(frame)
    font = vector._font(max(11, mw // 80))
    order = {l["id"]: i for i, l in enumerate(shot.get("layers") or [])}
    for t in trace:
        layer = t["layer"]
        if layer.get("kind") == "background" and not layer.get("projection"):
            continue
        col = _color(order.get(layer["id"], 0))
        quad = [(x, y) for x, y in t["quad"]]
        full = all(-5 <= x <= mw + 5 and -5 <= y <= mh + 5 for x, y in quad)
        if layer.get("projection") and not full:
            x0, y0, x1, y1 = t["box"]
            d.rectangle([x0 + 2, y0 + 2, x1 - 3, y1 - 3], outline=col, width=2)
        else:
            d.line(quad + [quad[0]], fill=col, width=2)
        bx0, by0, bx1, by1 = t["box"]
        lx = max(2, min(mw - 160, bx0 + 4))
        ly = max(2, min(mh - 16, by0 + 4 + 18 * (order.get(layer["id"], 0) % 3)))
        label = f"{layer['name']}"
        tw = d.textlength(label, font=font)
        d.rectangle([lx, ly, lx + tw + 6, ly + font.size + 4], fill=(0, 0, 0))
        d.text((lx + 3, ly + 1), label, fill=col, font=font)
    out = Image.new("RGB", (width, mh + 150), (16, 17, 20))
    out.paste(frame, (0, 0))
    out.paste(_map(shot, f, (width - mw, mh)), (mw, 0))
    d = ImageDraw.Draw(out)
    small = vector._font(12)
    y, x = mh + 6, 8
    d.text((x, y), f"LAYER STACK, bottom to top (frame {f}):", fill=(220, 220, 220), font=small)
    y += 18
    shown = {t["layer"]["id"] for t in trace}
    for i, layer in enumerate(shot.get("layers") or []):
        if not layer.get("visible", True):
            continue
        col = _color(i) if layer["id"] in shown else (90, 90, 90)
        text = f"{layer['name']} — {_describe(shot, layer, f)}"
        tw = d.textlength(text, font=small) + 22
        if x + tw > width:
            x, y = 8, y + 18
        d.rectangle([x, y + 2, x + 10, y + 12], fill=col)
        d.text((x + 14, y), text, fill=col, font=small)
        x += tw + 10
    return out
