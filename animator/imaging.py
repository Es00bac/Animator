"""Post-processing of generated images: transparency, chroma keying and canvas fitting."""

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


def key_out(img: Image.Image, key: str = "#00ff00", inner: float = 60.0, outer: float = 140.0) -> Image.Image:
    """Remove a flat key color: pixels near the key become transparent, edges get soft alpha and despill."""
    rgb = np.asarray(img.convert("RGB")).astype(np.float32)
    k = np.array(hex_rgb(key), dtype=np.float32)
    dist = np.sqrt(((rgb - k) ** 2).sum(axis=2))
    alpha = np.clip((dist - inner) / (outer - inner), 0.0, 1.0)
    # Despill: pull the key's dominant channel down to the other channels on semi-transparent edges.
    dominant = int(np.argmax(k))
    others = [c for c in range(3) if c != dominant]
    limit = rgb[:, :, others].max(axis=2)
    spill = alpha < 1.0
    rgb[:, :, dominant] = np.where(spill, np.minimum(rgb[:, :, dominant], limit), rgb[:, :, dominant])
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


def register(img: Image.Image, target: dict | None, k: float = 1.0, max_change: float = 0.35):
    """Scale and move a drawing so its silhouette has the rig's height (times k) and stands where the rig's feet are.

    The image model drifts in size and placement from frame to frame; the pose guide fixes both, so each drawing is
    conformed to the mannequin it was drawn from. Returns (image, info); info is None or says why it was skipped.
    """
    if not target or target.get("edge"):
        return img, {"skipped": "the rig is cut off by the frame edge"} if target else None
    own = silhouette(img.getchannel("A"))
    if not own:
        return img, {"skipped": "no drawing found"}
    if own["edge"]:
        return img, {"skipped": "the drawing is cut off at the top or bottom of its canvas"}
    s = k * target["height"] / own["height"]
    if abs(s - 1) > max_change:
        return img, {"skipped": f"a {s:.2f}x correction is too large to trust"}
    dx = target["foot_x"] - s * own["foot_x"]
    dy = target["bottom"] - s * own["bottom"]
    data = (1 / s, 0, -dx / s, 0, 1 / s, -dy / s)
    out = img.convert("RGBa").transform(img.size, Image.AFFINE, data, resample=Image.BICUBIC).convert("RGBA")
    return out, {"scale": round(s, 4), "dx": round(dx, 1), "dy": round(dy, 1)}
