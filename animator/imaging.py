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
