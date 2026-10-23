"""The pixel work behind marking one part of a drawing (docs/design.md "Reviewing in the shot").

A drawing is an RGBA picture; the person (or the director) marks a part of it. The image model is given a crop around the mark and
returns one picture, with no mask parameter to say "leave the rest alone", so the studio enforces that itself: the new piece is
scaled to the crop, aligned to the drawing and pasted in under a feathered copy of the mark, and every pixel farther from the mark
than the feather reaches is copied from the drawing byte for byte (`composite`). Two fixes need no model at all and use the same
paste: recolouring the part from the character's sheet (`match_colors`) and taking the part from another drawing (`take`).

A face part (a mouth or eyes drawing, docs/design.md "Face layers") is the same edit with a mark the studio makes itself, from the rig:
what is kept of the model's answer is only the picture under the feathered mark (`cutout`), which is laid over the drawing it was made
from instead of replacing it.

Everything here is numpy and Pillow; masks are "L" images the size of the drawing (255 inside the mark).
"""

import math

import numpy as np
from PIL import Image, ImageDraw

from . import framing
from .errors import StudioError

MARGIN = 0.45            # context cut around the mark, as a fraction of its larger side
MIN_CROP = 0.22          # the crop is at least this fraction of the drawing's larger side (a hand alone says too little)
FEATHER = 0.006          # the soft edge's sigma, as a fraction of the crop's larger side
SIGMA_MIN, SIGMA_MAX = 1.5, 6.0
FACE_FEATHER, FACE_SIGMA_MAX = 0.016, 12.0   # a face part's mark is generous (its features are well inside it): its edge can be as soft as
                                              # the model's drift needs, so that a shade a little off does not end in a line
LINE_LUMA = 0.30         # darker than this (0..1) is line art, which a recolouring leaves alone
OUTLINE = (255, 0, 255)  # the colour the region is outlined in on the whole drawing the model is shown


# ---- The mark -----------------------------------------------------------------------------------------------------------------
def _numbers(*values):
    try:
        out = [float(v) for v in values]
    except (TypeError, ValueError):
        raise StudioError("the region has to be numbers") from None
    if not all(math.isfinite(v) for v in out):
        raise StudioError("the region has to be finite numbers")
    return out


def region_mask(region, size, placement) -> Image.Image:
    """The mask ("L", `size`) of a region given in frame pixels: {x, y, w, h} or a polygon ([[x, y], ...] or {points}), for a drawing
    of `size` pixels placed at `placement` [x, y, w, h] of the frame. 255 inside."""
    w, h = size
    px, py, pw, ph = (float(v) for v in placement)
    sx, sy = w / max(pw, 1e-6), h / max(ph, 1e-6)

    def at(X, Y):
        X, Y = _numbers(X, Y)
        return ((X - px) * sx, (Y - py) * sy)

    mask = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(mask)
    if isinstance(region, dict) and all(k in region for k in ("x", "y", "w", "h")):
        x, y, rw, rh = _numbers(region["x"], region["y"], region["w"], region["h"])
        (x0, y0), (x1, y1) = at(x, y), at(x + rw, y + rh)
        d.rectangle([round(x0), round(y0), round(x1) - 1, round(y1) - 1], fill=255)   # (the far edge is not part of it)
    else:
        pts = region.get("points") if isinstance(region, dict) else region
        if not isinstance(pts, (list, tuple)) or len(pts) < 3 or not all(isinstance(p, (list, tuple)) and len(p) >= 2 for p in pts):
            raise StudioError("region is {x, y, w, h} or a polygon [[x, y], ...] of at least three points, in frame pixels")
        d.polygon([at(p[0], p[1]) for p in pts], fill=255)
    return mask


def mask_from_picture(img: Image.Image, size) -> Image.Image:
    """A mask the interface painted: its alpha where it has any, else its brightness; scaled to `size`."""
    rgba = img.convert("RGBA")
    a = rgba.getchannel("A")
    m = a if a.getextrema() != (255, 255) else rgba.convert("L")
    return m.resize(tuple(size), Image.BILINEAR) if m.size != tuple(size) else m


def mask_box(mask: Image.Image, threshold: int = 127):
    """[x0, y0, x1, y1) of the marked pixels, or None when nothing is marked."""
    ys, xs = np.nonzero(np.asarray(mask) > threshold)
    if not len(xs):
        return None
    return [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1]


def covers(mask: Image.Image) -> float:
    """The fraction of the drawing the mark covers."""
    a = np.asarray(mask)
    return float((a > 127).mean())


# ---- The crop the model is given ------------------------------------------------------------------------------------------------
def crop_window(box, size, margin: float = MARGIN):
    """([x, y, w, h] in the drawing's pixels, canvas (cw, ch)): a window around the marked `box` with some of its surroundings, shaped
    like the nearest canvas the image model draws well, at least MIN_CROP of the drawing's larger side, slid inside the drawing where
    it fits (and reaching past its edge, which is transparent there, where it does not). The mark is always inside it."""
    w, h = size
    win, canvas = framing.fit_window(list(box), margin=margin, min_size=48)
    cw, ch = canvas
    want = MIN_CROP * max(w, h)
    grow = max(1.0, want / max(win[2], win[3]))
    cx, cy = win[0] + win[2] / 2, win[1] + win[3] / 2
    bw = max(8, int(round(win[2] * grow)))
    bh = max(8, int(round(bw * ch / cw)))
    bx, by = int(round(cx - bw / 2)), int(round(cy - bh / 2))
    if bw <= w:
        bx = min(max(bx, 0), w - bw)
    if bh <= h:
        by = min(max(by, 0), h - bh)
    return [bx, by, bw, bh], canvas


def crop(img: Image.Image, window) -> Image.Image:
    """The part of `img` inside the window [x, y, w, h], transparent where the window reaches past the picture."""
    x, y, w, h = window
    return img.convert("RGBA").crop((x, y, x + w, y + h))


def flat(img: Image.Image, color) -> Image.Image:
    """`img` over a flat colour, opaque (what the model is shown: the colour is the key the studio removes afterwards)."""
    ground = Image.new("RGBA", img.size, tuple(color) + (255,))
    ground.alpha_composite(img.convert("RGBA"))
    return ground.convert("RGB")


def outlined(img: Image.Image, mask: Image.Image, color=OUTLINE, width: int = 3, tint: float = 0.18) -> Image.Image:
    """`img` (RGB) with the marked area outlined and faintly tinted, for the picture that shows the model where the crop belongs."""
    inside = np.asarray(mask) > 127
    p = np.pad(inside, 1)
    edge = inside & ~(p[:-2, 1:-1] & p[2:, 1:-1] & p[1:-1, :-2] & p[1:-1, 2:])   # the marked pixels that touch an unmarked one
    px = np.asarray(img.convert("RGB"), np.float32).copy()
    px[inside] = px[inside] * (1 - tint) + np.array(color, np.float32) * tint
    px[_grow(edge, max(1, width // 2))] = color
    return Image.fromarray(px.astype(np.uint8), "RGB")


# ---- The soft edge ------------------------------------------------------------------------------------------------------------
def sigma_for(window, feather: float = FEATHER, top: float = SIGMA_MAX) -> float:
    """The feather's sigma (pixels of the drawing) for a crop window: a small fraction of the crop, never a smear and never a seam."""
    return float(min(top, max(SIGMA_MIN, feather * max(window[2], window[3]))))


def radius(sigma: float) -> int:
    """How far (pixels, square distance) the feather reaches beyond the mark: nothing farther than this from the mark ever changes."""
    return max(1, int(math.ceil(3.0 * sigma)))


def _conv(a: np.ndarray, k: np.ndarray, axis: int) -> np.ndarray:
    r = len(k) // 2
    pad = [(0, 0), (0, 0)]
    pad[axis] = (r, r)
    p = np.pad(a, pad)
    n = a.shape[axis]
    out = np.zeros_like(a)
    for i, wgt in enumerate(k):
        out += wgt * (p[i:i + n] if axis == 0 else p[:, i:i + n])
    return out


def weights(mask: Image.Image, sigma: float):
    """(float32 array of the mask's size, band): ~1 inside the mark, falling off over about `sigma` pixels across its edge, and
    exactly 0 farther than radius(sigma) from it; `band` is [x0, y0, x1, y1) around everything that is not 0 (None for an empty mark)."""
    m = np.asarray(mask) > 127
    box = mask_box(mask)
    out = np.zeros(m.shape, np.float32)
    if box is None:
        return out, None
    r = radius(sigma)
    H, W = m.shape
    x0, y0, x1, y1 = max(0, box[0] - r), max(0, box[1] - r), min(W, box[2] + r), min(H, box[3] + r)
    k = np.exp(-0.5 * (np.arange(-r, r + 1, dtype=np.float32) / sigma) ** 2)
    k /= k.sum()
    part = m[y0:y1, x0:x1].astype(np.float32)
    out[y0:y1, x0:x1] = np.clip(_conv(_conv(part, k, 1), k, 0), 0, 1)
    out[out < 1 / 512] = 0.0   # (the kernel's far tail: a weight under half a level of 255 changes nothing)
    return out, [x0, y0, x1, y1]


def composite(base: Image.Image, new: Image.Image, mask: Image.Image, sigma: float, valid: np.ndarray | None = None):
    """`base` with `new` (the same size) pasted in under the mark, with a soft edge: premultiplied, so a piece that is partly
    transparent blends as it should. Returns (image, band). Pixels outside `band` (the mark grown by radius(sigma)) are the base's own
    bytes: nothing outside the feather can change. valid (0..1, the size of the base) says where `new` has pixels at all; it adds nothing
    where it is 0."""
    B = np.asarray(base.convert("RGBA")).copy()
    N = np.asarray(new.convert("RGBA"))
    w, band = weights(mask, sigma)
    if band is None:
        return Image.fromarray(B, "RGBA"), None
    x0, y0, x1, y1 = band
    sub = (slice(y0, y1), slice(x0, x1))
    wb = w[sub][..., None]
    if valid is not None:
        wb = wb * valid[sub][..., None]
    bb, nb = B[sub].astype(np.float32), N[sub].astype(np.float32)
    ab, an = bb[..., 3:4] / 255.0, nb[..., 3:4] / 255.0
    a = ab * (1 - wb) + an * wb
    p = bb[..., :3] * ab * (1 - wb) + nb[..., :3] * an * wb
    rgb = np.where(a > 1e-6, p / np.maximum(a, 1e-6), 0.0)
    res = np.concatenate([rgb, a * 255.0], axis=-1)
    res = np.clip(res + 0.5, 0, 255).astype(np.uint8)
    keep = (wb <= 0) | ((a <= 1e-6) & (ab <= 1e-6))   # untouched, or nothing there before and nothing after: the base's own bytes
    out = B.copy()
    out[sub] = np.where(keep, B[sub], res)
    return Image.fromarray(out, "RGBA"), band


def cutout(new: Image.Image, mask: Image.Image, sigma: float, valid: np.ndarray | None = None):
    """Only the part of `new` (the size of the drawing it was made for) under the feathered mark: the picture a face part is
    (docs/design.md "Face layers"). Its pixels are `new`'s, its alpha is `new`'s alpha times the feather's weight (times `valid`,
    where `new` has pixels at all), and it is transparent from `radius(sigma)` pixels outside the mark on. Laid over the drawing the
    mark was made on it gives what `composite` gives (where `new` is opaque): the drawing's own pixels outside the feather, byte for
    byte, and inside it `new`. Returns (image, band): `band` is [x0, y0, x1, y1) around every pixel that is not transparent (None
    for an empty mark)."""
    N = np.asarray(new.convert("RGBA")).copy()
    w, band = weights(mask, sigma)
    out = np.zeros_like(N)
    if band is not None:
        x0, y0, x1, y1 = band
        sub = (slice(y0, y1), slice(x0, x1))
        k = w[sub] if valid is None else w[sub] * valid[sub]
        piece = N[sub].copy()
        piece[..., 3] = np.clip(np.rint(piece[..., 3] * k), 0, 255).astype(np.uint8)
        piece[piece[..., 3] == 0] = 0   # (nothing is stored under a transparent pixel)
        out[sub] = piece
    return Image.fromarray(out, "RGBA"), band


# ---- Aligning the piece with the drawing ---------------------------------------------------------------------------------------------
def _features(img: Image.Image) -> np.ndarray:
    """What a picture looks like for alignment: its brightness over mid-gray and its alpha, (H, W, 2) in 0..1."""
    a = np.asarray(img.convert("RGBA"), np.float32) / 255.0
    al = a[..., 3]
    luma = (0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]) * al + 0.5 * (1 - al)
    return np.stack([luma, al], axis=-1)


def _grow(m: np.ndarray, n: int) -> np.ndarray:
    """The boolean mask grown by n pixels (a running maximum along each axis)."""
    out = m
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[axis] = (n, n)
        p = np.pad(out, pad)
        size = out.shape[axis]
        acc = np.zeros_like(out)
        for i in range(2 * n + 1):
            acc |= p[i:i + size] if axis == 0 else p[:, i:i + size]
        out = acc
    return out


def _fast_len(n: int) -> int:
    """The next size an FFT is quick at (only the factors 2, 3 and 5)."""
    while True:
        m = n
        for p in (2, 3, 5):
            while m % p == 0:
                m //= p
        if m == 1:
            return n
        n += 1


def align(new: Image.Image, base: Image.Image, mask: Image.Image, reach: int | None = None, ring: int | None = None):
    """(dx, dy, info): the whole-pixel shift that, applied to `new`, best lays its surroundings over `base`'s. `new` and `base` are the
    same size (the crop). The unmarked pixels near the mark are where the model was told to change nothing, so they are the evidence:
    the picture's brightness and alpha there are compared for every shift within `reach` pixels (default 4 % of the crop's larger
    side) by cross-correlation, the way registration finds where a drawing sits. A shift that does not beat staying put by a clear
    margin is not taken. info says how good the fit was."""
    W, H = base.size
    reach = int(reach if reach is not None else max(3, round(0.04 * max(W, H))))
    box = mask_box(mask)
    if box is None:
        return 0, 0, {"skipped": "nothing is marked"}
    ring = int(ring if ring is not None else max(24, round(0.6 * max(box[2] - box[0], box[3] - box[1]))))
    m = np.asarray(mask) > 127
    near = np.kron(_grow(m[::4, ::4], max(1, ring // 4)), np.ones((4, 4), bool))[:H, :W]   # close to the mark (to the nearest 4 pixels)
    wt = (near & ~_grow(m, 2)).astype(np.float32)                                          # ... but not on it, nor at its very edge
    fb, fn = _features(base), _features(new)
    wt *= ((fb[..., 1] > 0.02) | (fn[..., 1] > 0.02))                                      # empty space on both sides says nothing
    total = float(wt.sum())
    if total < 200:
        return 0, 0, {"skipped": "too little of the drawing is left unmarked to align on"}
    P = (_fast_len(H + reach + 1), _fast_len(W + reach + 1))
    rows = np.array([d % P[0] for d in range(-reach, reach + 1)])
    cols = np.array([d % P[1] for d in range(-reach, reach + 1)])
    FW = np.fft.rfft2(wt, P)
    cost = np.zeros((2 * reach + 1, 2 * reach + 1), np.float64)
    for c in range(2):
        b = fn[..., c]
        cross = np.fft.irfft2(np.fft.rfft2(wt * fb[..., c], P) * np.conj(np.fft.rfft2(b, P)), P)   # sum over p of w(p) base(p) new(p - s)
        power = np.fft.irfft2(FW * np.conj(np.fft.rfft2(b * b, P)), P)                              # sum over p of w(p) new(p - s)^2
        cost += (power - 2 * cross)[np.ix_(rows, cols)] + float((wt * fb[..., c] ** 2).sum())
    iy, ix = np.unravel_index(int(np.argmin(cost)), cost.shape)
    dy, dx = int(iy) - reach, int(ix) - reach
    before, after = float(cost[reach, reach]) / total, float(cost[iy, ix]) / total
    info = {"dx": dx, "dy": dy, "error_before": round(before, 5), "error_after": round(after, 5), "reach": reach}
    if (dx, dy) != (0, 0) and not (before - after > 2e-5 and after < 0.85 * before):
        info["skipped"] = "no shift beats leaving it where it is"
        return 0, 0, info
    return dx, dy, info


def shifted(img: Image.Image, dx: int, dy: int):
    """(`img` moved by (dx, dy), transparent where it moved from; a 0..1 array saying where it has pixels)."""
    w, h = img.size
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    out.paste(img.convert("RGBA"), (int(dx), int(dy)))
    ok = np.zeros((h, w), np.float32)
    ok[max(0, dy):min(h, h + dy), max(0, dx):min(w, w + dx)] = 1.0
    return out, ok


def paste_back(piece: Image.Image, window, size, valid: np.ndarray | None = None):
    """(a transparent picture of `size` with `piece` at `window`, a 0..1 array of where the piece reached)."""
    x, y, w, h = window
    full = Image.new("RGBA", tuple(size), (0, 0, 0, 0))
    full.paste(piece.convert("RGBA"), (x, y))
    ok = np.zeros((size[1], size[0]), np.float32)
    part = np.ones((h, w), np.float32) if valid is None else valid
    x0, y0, x1, y1 = max(0, x), max(0, y), min(size[0], x + w), min(size[1], y + h)
    if x1 > x0 and y1 > y0:
        ok[y0:y1, x0:x1] = part[y0 - y:y1 - y, x0 - x:x1 - x]
    return full, ok


# ---- Recolouring from the character's sheet -----------------------------------------------------------------------------------------
def _luma(rgb: np.ndarray) -> np.ndarray:
    return (0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]) / 255.0


def palette(sheet: Image.Image, colors: int = 14, min_share: float = 0.004) -> np.ndarray:
    """The colours of a character sheet (n, 3) float: the solid, non-line-art pixels quantized to `colors`, the rare ones dropped."""
    a = np.asarray(sheet.convert("RGBA"))
    keep = (a[..., 3] >= 250) & (_luma(a[..., :3].astype(np.float32)) >= LINE_LUMA)
    px = a[..., :3][keep]
    if len(px) < 50:
        return np.zeros((0, 3), np.float32)
    if len(px) > 120000:
        px = px[np.random.default_rng(1).choice(len(px), 120000, replace=False)]
    q = Image.fromarray(px.reshape(-1, 1, 3).astype(np.uint8), "RGB").quantize(colors=colors, method=Image.Quantize.MEDIANCUT)
    pal = np.asarray(q.getpalette(), np.float32)[:3 * colors].reshape(-1, 3)
    counts = np.bincount(np.asarray(q).ravel(), minlength=len(pal))[:len(pal)] / max(1, len(px))
    return pal[counts >= min_share]


def _near(colors: np.ndarray, pal: np.ndarray) -> np.ndarray:
    """Index of the palette colour nearest each colour (redmean distance, which tracks how colours look better than plain RGB)."""
    c = colors[:, None, :]
    p = pal[None, :, :]
    rm = (c[..., 0] + p[..., 0]) / 2
    d = c - p
    dist = (2 + rm / 256) * d[..., 0] ** 2 + 4 * d[..., 1] ** 2 + (2 + (255 - rm) / 256) * d[..., 2] ** 2
    return dist.argmin(axis=1)


def match_colors(img: Image.Image, mask: Image.Image, pal: np.ndarray, clusters: int = 6):
    """(`img` recoloured, how many colours were changed): the marked part's colours (not its line art) moved to the nearest colours of
    the character sheet's palette. Each colour of the part is found (a few clusters), sent to the palette colour nearest it, and every
    pixel of that cluster shifted by the same amount, so soft edges and shading keep their shape. Only the marked pixels are returned
    changed; paste the result with `composite`."""
    if not len(pal):
        raise StudioError("the character sheet has no colours to match: approve its front view first")
    a = np.asarray(img.convert("RGBA")).copy()
    m = (np.asarray(mask) > 127) & (a[..., 3] > 8) & (_luma(a[..., :3].astype(np.float32)) >= LINE_LUMA)
    ys, xs = np.nonzero(m)
    if len(xs) < 20:
        return Image.fromarray(a, "RGBA"), 0
    px = a[ys, xs, :3].astype(np.float32)
    sample = px if len(px) <= 60000 else px[np.random.default_rng(2).choice(len(px), 60000, replace=False)]
    q = Image.fromarray(sample.reshape(-1, 1, 3).astype(np.uint8), "RGB").quantize(colors=clusters, method=Image.Quantize.MEDIANCUT)
    centers = np.asarray(q.getpalette(), np.float32)[:3 * clusters].reshape(-1, 3)
    used = np.bincount(np.asarray(q).ravel(), minlength=len(centers))[:len(centers)]
    centers = centers[used > 0.01 * len(sample)]
    if not len(centers):
        return Image.fromarray(a, "RGBA"), 0
    target = pal[_near(centers, pal)]
    which = ((px[:, None, :] - centers[None, :, :]) ** 2).sum(axis=2).argmin(axis=1)
    moved = px + (target - centers)[which]
    a[ys, xs, :3] = np.clip(moved + 0.5, 0, 255).astype(np.uint8)
    changed = int((np.abs(target - centers).sum(axis=1) > 6).sum())
    return Image.fromarray(a, "RGBA"), changed
