"""Post-processing of generated images: transparency, chroma keying and canvas fitting."""

import math

import numpy as np
from PIL import Image


def hex_rgb(color: str):
    c = color.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def has_real_alpha(img: Image.Image, min_fraction: float = 0.01) -> bool:
    if img.mode not in ("RGBA", "LA", "PA"):
        return False
    a = np.asarray(img.getchannel("A"))
    return float((a < 250).mean()) >= min_fraction


def key_out(img: Image.Image, key: str = "#00ff00", inner: float = 60.0, outer: float = 140.0, band: int = 2) -> Image.Image:
    """Remove a flat key color: pixels near the key become transparent, edges get soft alpha and despill.

    Along the silhouette (within `band` px of what the key made see-through) a dark pixel tinted toward the key is unmixed too:
    the antialiased edge of the line art on the key is a mix of ink and key, which the distance test keeps opaque (a thin dark
    green line round every outline on a green key). Its share of key is the excess of the key's strong channels over its weak
    ones, against the key's own, faded out for brighter colours; the pixel becomes the ink it was, at the coverage it had.
    Bright colours, and everything inside the figure, are left as they are: a green leaf, an orc's skin, a gold rim."""
    rgb = np.asarray(img.convert("RGB")).astype(np.float32)
    k = np.array(hex_rgb(key), dtype=np.float32)
    dist = np.sqrt(((rgb - k) ** 2).sum(axis=2))
    alpha = np.clip((dist - inner) / (outer - inner), 0.0, 1.0)
    high = [c for c in range(3) if k[c] > 127]
    low = [c for c in range(3) if k[c] <= 127]
    if band > 0 and high and low:
        kex = float(k[high].min() - k[low].max())
        weak = rgb[:, :, low].max(axis=2)
        near = _slide(_slide(alpha < 1.0, band, 0, np.maximum), band, 1, np.maximum)
        share = np.clip((rgb[:, :, high].min(axis=2) - weak) / kex, 0.0, 1.0) * np.clip((96.0 - weak) / 64.0, 0.0, 1.0)
        share = np.where(near, share, 0.0)
        cover = 1.0 - share
        unmix = (share > 0.02) & (cover < alpha)
        ink = (rgb - share[:, :, None] * k) / np.maximum(cover, 1e-3)[:, :, None]
        rgb = np.where(unmix[:, :, None], np.clip(ink, 0.0, 255.0), rgb)
        alpha = np.where(unmix, cover, alpha)
    # Despill: pull the key's strong channels down to its weak ones on semi-transparent edges.
    if low:
        limit = rgb[:, :, low].max(axis=2)
        spill = alpha < 1.0
        for c in high:
            rgb[:, :, c] = np.where(spill, np.minimum(rgb[:, :, c], limit), rgb[:, :, c])
    out = np.dstack([rgb, alpha * 255.0]).clip(0, 255).astype(np.uint8)
    return Image.fromarray(out, "RGBA")


def fit_canvas(img: Image.Image, size, mode: str = "contain") -> Image.Image:
    """Place img on a transparent canvas of `size`. Nearly matching aspect ratios are scaled exactly."""
    w, h = size
    img = img.convert("RGBA")
    if img.size == (w, h):
        return img
    sx, sy = w / img.width, h / img.height
    if abs(sx - sy) / max(sx, sy) < 0.02:
        return img.resize((w, h), Image.LANCZOS)
    s = max(sx, sy) if mode == "cover" else min(sx, sy)
    nw, nh = round(img.width * s), round(img.height * s)
    scaled = img.resize((nw, nh), Image.LANCZOS)
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    canvas.paste(scaled, ((w - nw) // 2, (h - nh) // 2), scaled)
    return canvas


def prepare(path, *, cutout: bool, key_color: str, size=None, fit: str = "contain") -> Image.Image:
    img = Image.open(path)
    img.load()
    if cutout:
        img = img.convert("RGBA") if img.mode in ("RGBA", "LA", "PA", "P") else img
        if not has_real_alpha(img):
            img = key_out(img, key_color)
    else:
        img = img.convert("RGB").convert("RGBA")
    if size:
        img = fit_canvas(img, size, fit)
    return img


def _slide(a: np.ndarray, r: int, axis: int, fn) -> np.ndarray:
    """Running min or max over a window of 2r+1 along one axis (edges padded with the border value)."""
    pad = [(0, 0), (0, 0)]
    pad[axis] = (r, r)
    p = np.pad(a, pad, mode="edge")
    n = a.shape[axis]
    out = p.take(range(0, n), axis=axis)
    for i in range(1, 2 * r + 1):
        out = fn(out, p.take(range(i, i + n), axis=axis))
    return out


def solid(alpha, width: int = 9):
    """The alpha mask without thin features (cables, strands, streaks narrower than about `width` px): a morphological
    opening (separable, at half resolution for big images), so a silhouette is measured on the body, not on a cable that
    runs off the canvas. Returns an "L" image the size of the input."""
    m = alpha if isinstance(alpha, Image.Image) else Image.fromarray(np.asarray(alpha, np.uint8))
    f = 2 if min(m.size) > 512 else 1
    small = np.asarray(m.reduce(f) if f > 1 else m) > 128
    r = max(1, int(width) // (2 * f))
    a = _slide(_slide(small, r, 0, np.minimum), r, 1, np.minimum)
    a = _slide(_slide(a, r, 0, np.maximum), r, 1, np.maximum)
    out = Image.fromarray((a * 255).astype(np.uint8), "L")
    return out.resize(m.size, Image.NEAREST) if f > 1 else out


def silhouette(alpha, threshold: int = 128):
    """Extent of an alpha mask: top, bottom, height, horizontal center of the lowest 12% (the feet),
    and whether it touches the image border (then it cannot be measured reliably)."""
    a = np.asarray(alpha)
    ys, xs = np.nonzero(a > threshold)
    if len(xs) < 50:
        return None
    top, bottom, left, right = int(ys.min()), int(ys.max()), int(xs.min()), int(xs.max())
    height = bottom - top + 1
    feet = ys >= bottom - max(2, int(height * 0.12))
    H, W = a.shape
    return {"top": top, "bottom": bottom, "left": left, "right": right, "height": height,
            "foot_x": round(float(xs[feet].mean()), 2),
            # Height is only trustworthy when the top and bottom of the figure are on the canvas; a hand touching
            # a side does not matter.
            "edge": top <= 1 or bottom >= H - 2}


def _best_shift(target_mask, drawn_mask, s: float, f: int = 4, reach: float = 0.3):
    """Translation (full-resolution pixels) that best overlaps the drawn silhouette, scaled by s about the origin, with
    the rig's silhouette: cross-correlation of the two masks at 1/f resolution. Returns (dx, dy, overlap ratio)."""
    t = np.asarray(target_mask.reduce(f), np.float32) / 255
    d = drawn_mask.resize((max(1, round(drawn_mask.width * s / f)), max(1, round(drawn_mask.height * s / f))),
                          Image.BILINEAR)
    d = np.asarray(d, np.float32) / 255
    H, W = t.shape[0] + d.shape[0], t.shape[1] + d.shape[1]
    corr = np.fft.irfft2(np.fft.rfft2(t, (H, W)) * np.conj(np.fft.rfft2(d, (H, W))), (H, W))
    # corr[y, x] = overlap with the drawing moved by (x, y), wrapping negative moves to the far end.
    ys = np.where(np.arange(H) < t.shape[0], np.arange(H), np.arange(H) - H)
    xs = np.where(np.arange(W) < t.shape[1], np.arange(W), np.arange(W) - W)
    ry, rx = reach * t.shape[0], reach * t.shape[1]
    ok = (np.abs(ys)[:, None] <= ry + d.shape[0]) & (np.abs(xs)[None, :] <= rx + d.shape[1])
    corr = np.where(ok, corr, -np.inf)
    iy, ix = np.unravel_index(int(np.argmax(corr)), corr.shape)
    best = corr[iy, ix]
    ratio = float(best / max(1e-6, min(t.sum(), d.sum())))
    iou = float(best / max(1e-6, t.sum() + d.sum() - best))
    return float(xs[ix] * f), float(ys[iy] * f), ratio, iou


def _edge_fit(target_mask, drawn_mask, edge: str, f: int = 4, lo: float = 0.55, hi: float = 1.8, n: int = 31):
    """For a rig cut off by the canvas's top or bottom edge, and a drawing cut at the same edge: the scale (about that
    edge, so the cut stays on it) and horizontal shift that best overlap the two. Returns (scale, dx, dy, iou) in
    full-resolution pixels, or None."""
    t = np.asarray(target_mask.reduce(f), np.float32) / 255
    Hc, Wc = t.shape
    h_full = drawn_mask.height
    best = None
    for s in np.exp(np.linspace(np.log(lo), np.log(hi), n)):
        d = drawn_mask.resize((max(1, round(drawn_mask.width * s / f)), max(1, round(drawn_mask.height * s / f))),
                              Image.BILINEAR)
        d = np.asarray(d, np.float32) / 255
        dh, dw = d.shape
        oy = Hc - dh if edge == "bottom" else 0
        # Rows of the canvas the scaled drawing covers (clipped to the canvas).
        y0, y1 = max(0, oy), min(Hc, oy + dh)
        if y1 <= y0:
            continue
        tr, dr = t[y0:y1], d[y0 - oy:y1 - oy]
        Wf = Wc + dw
        corr = np.fft.irfft(np.fft.rfft(tr, Wf, axis=1) * np.conj(np.fft.rfft(dr, Wf, axis=1)), Wf, axis=1).sum(axis=0)
        xs = np.where(np.arange(Wf) < Wc, np.arange(Wf), np.arange(Wf) - Wf)
        ok = np.abs(xs) <= Wc
        corr = np.where(ok, corr, -np.inf)
        ix = int(np.argmax(corr))
        inter = float(corr[ix])
        # The drawing's area inside the canvas at that shift.
        x0, x1 = max(0, xs[ix]), min(Wc, xs[ix] + dw)
        inside = float(dr[:, x0 - xs[ix]:x1 - xs[ix]].sum()) if x1 > x0 else 0.0
        iou = inter / max(1e-6, float(t.sum()) + inside - inter)
        if best is None or iou > best[3]:
            dy = h_full * (1 - s) if edge == "bottom" else 0.0
            best = (float(s), float(xs[ix] * f), float(dy), iou)
    return best


def register(img: Image.Image, target: dict | None, k: float = 1.0, max_change: float = 0.35, mask=None):
    """Scale and move a drawing so its silhouette has the rig's height (times k) and sits on the rig.

    The image model drifts in size and placement from frame to frame; the pose guide fixes both, so each drawing is
    conformed to the mannequin it was drawn from: the scale from the silhouettes' heights, the horizontal position from
    the best overlap of the drawing's silhouette with the rig's `mask` (an alpha image; without one, by the feet), the
    vertical position from the lowest point while the rig touches the floor (target["grounded"]), else from the
    overlap too. When the
    result would spill off the canvas, the canvas grows instead and info["pad"] = [left, top, right, bottom] says by
    how many pixels, so the caller can widen the drawing's window. Returns (image, info); info is None or says why it
    was skipped.
    """
    if not target:
        return img, None
    if target.get("edge"):
        return _register_cut(img, target, mask)
    width = max(9, round(0.015 * min(img.size)))
    alpha = solid(img.getchannel("A"), width)  # cables and strands are not the figure
    if mask is not None:  # measure the rig the same way as the drawing
        opened = silhouette(solid(mask, width))
        if opened:
            target = {**opened, "grounded": target.get("grounded", True), "edge": target.get("edge", False)}
    own = silhouette(alpha)
    if not own:
        return img, {"skipped": "no drawing found"}
    if own["edge"]:
        return img, {"skipped": "the drawing is cut off at the top or bottom of its canvas"}
    s = k * target["height"] / own["height"]
    shift = _best_shift(mask, alpha, s) if mask is not None else None
    if abs(s - 1) > max_change and not (shift and shift[2] >= 0.6 and 0.4 <= s <= 2.5):
        # A big correction is trusted only when the corrected drawing then lies squarely on the rig.
        return img, {"skipped": f"a {s:.2f}x correction is too large to trust"}
    how = "feet"
    dx = target["foot_x"] - s * own["foot_x"]
    dy = target["bottom"] - s * own["bottom"]
    iou = None
    if shift:
        mx, my, ratio, iou = shift
        if ratio >= 0.35:  # a convincing overlap; otherwise keep the feet
            dx, how = mx, f"overlap {ratio:.2f}"
            if not target.get("grounded", True):  # airborne: nothing to stand on, so the overlap places it vertically
                dy = my
    # Grow the canvas where the moved drawing would leave it.
    w, h = img.size
    x0, y0, x1, y1 = own["left"] * s + dx, own["top"] * s + dy, (own["right"] + 1) * s + dx, (own["bottom"] + 1) * s + dy
    pad = [max(0, math.ceil(-x0) + 2), max(0, math.ceil(-y0) + 2), max(0, math.ceil(x1 - w) + 2),
           max(0, math.ceil(y1 - h) + 2)]
    pad = [p if p > 2 else 0 for p in pad]
    size = (w + pad[0] + pad[2], h + pad[1] + pad[3])
    ox, oy = dx + pad[0], dy + pad[1]
    data = (1 / s, 0, -ox / s, 0, 1 / s, -oy / s)
    out = img.convert("RGBa").transform(size, Image.AFFINE, data, resample=Image.BICUBIC).convert("RGBA")
    info = {"scale": round(s, 4), "dx": round(dx, 1), "dy": round(dy, 1), "by": how}
    if iou is not None:
        info["iou"] = round(iou, 3)
    if any(pad):
        info["pad"] = pad
    return out, info


def _register_cut(img: Image.Image, target: dict, mask):
    """Registration when the rig runs off the top or bottom of the canvas (a close shot): if the drawing is cut at the
    same edge, scale it about that edge and shift it sideways to best overlap the rig (_edge_fit); otherwise leave it."""
    skipped = {"skipped": "the rig is cut off by the frame edge"}
    if mask is None:
        return img, skipped
    H = img.height
    bottom, top = target["bottom"] >= H - 2, target["top"] <= 1
    edge = "bottom" if bottom else "top"
    alpha = img.getchannel("A")
    a = np.asarray(alpha)
    rows = a[-2:] if edge == "bottom" else a[:2]
    if bottom != top and (rows > 128).sum() >= 3:
        fit = _edge_fit(mask, alpha, edge)
        how, need = f"edge {edge}", 0.25  # anchored on the cut edge: the scale range is constrained, so trust it sooner
    else:  # the drawing ends inside the canvas where the rig runs on: search scale and shift freely
        fit = _free_fit(mask, solid(alpha, max(9, round(0.015 * min(img.size)))))
        how, need = "free fit", 0.3
        if fit and not 0.56 < fit[0] < 1.78:
            fit = None  # stuck at the end of the search range: no real optimum
    if not fit or fit[3] < need:
        return img, skipped
    s, dx, dy, iou = fit
    w = img.width
    own = silhouette(alpha)
    pad = [0, 0, 0, 0]
    if own:
        x0, x1 = own["left"] * s + dx, (own["right"] + 1) * s + dx
        pad = [max(0, math.ceil(-x0) + 2), 0, max(0, math.ceil(x1 - w) + 2), 0]
        pad = [p if p > 2 else 0 for p in pad]
    if (edge == "top" or how == "free fit") and own:  # grow downward when the figure reaches past the canvas
        y1 = (own["bottom"] + 1) * s + dy
        pad[3] = max(0, math.ceil(y1 - H) + 2) if y1 > H + 2 else 0
    size = (w + pad[0] + pad[2], H + pad[1] + pad[3])
    ox, oy = dx + pad[0], dy + pad[1]
    data = (1 / s, 0, -ox / s, 0, 1 / s, -oy / s)
    out = img.convert("RGBa").transform(size, Image.AFFINE, data, resample=Image.BICUBIC).convert("RGBA")
    info = {"scale": round(s, 4), "dx": round(dx, 1), "dy": round(dy, 1), "by": how, "iou": round(iou, 3)}
    if any(pad):
        info["pad"] = pad
    return out, info


def _free_fit(target_mask, drawn_mask, lo: float = 0.55, hi: float = 1.8, n: int = 21):
    """(scale, dx, dy, iou) of the scale about the origin and shift that best overlap a drawing with the rig."""
    best = None
    for s in np.exp(np.linspace(np.log(lo), np.log(hi), n)):
        dx, dy, _ratio, iou = _best_shift(target_mask, drawn_mask, float(s))
        if best is None or iou > best[3]:
            best = (float(s), dx, dy, iou)
    return best


def register_best(img: Image.Image, candidates, k: float = 1.0):
    """Register against whichever target fits the drawing best: candidates are (target, mask) pairs, e.g. the whole rig
    and only its parts not hidden by set pieces (the model may draw either). Returns (image, info) of the best overlap."""
    best = None
    for i, (target, mask) in enumerate(candidates):
        if not target:
            continue
        if i == 0 and target.get("edge"):
            # The whole rig runs off the frame: register against it alone (anchored on the cut edge); matching the
            # drawing to a smaller part of it (what set pieces leave visible) would shrink a whole drawn figure.
            return register(img, target, k, mask=mask)
        out, info = register(img, target, k, mask=mask)
        # The overlap quality, penalized by how far the size correction is from 1:1 (the drawing is asked to match the
        # guide's size): a whole drawn figure is not matched to a much smaller visible part, nor the reverse.
        score = (info.get("iou", 0.0) - 0.5 * abs(math.log(max(1e-3, info.get("scale", 1.0))))) \
            if info and "skipped" not in info else -9.0
        if best is None or score > best[0]:
            best = (score, out, info)
    if best is None:
        return img, None
    return best[1], best[2]
