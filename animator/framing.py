"""Windows: where a generated piece of the scene sits in the shot frame.

The staging camera's field of view describes the shot frame (shot width x height). A *window* is a
rectangle [x, y, w, h] in shot-frame pixels, possibly reaching outside the frame. Each character drawing
is generated for a window fitted around that character (a tight cut-out on its own canvas: tall for a
standing figure), and the compositor puts it back at that window. Backgrounds use the whole frame plus
overscan. So the image model's canvas shape never dictates the shot's framing.
"""

import math

import numpy as np
from PIL import Image

# Canvas shapes the image model draws well.
CANVASES = [(1024, 1536), (1024, 1024), (1536, 1024)]


def frame_window(W: float, H: float, size) -> list:
    """The shot frame, centered and expanded to the canvas shape (the canvas covers the frame plus overscan)."""
    a = size[0] / size[1]
    w, h = (W, W / a) if W / H > a else (H * a, H)
    return [(W - w) / 2, (H - h) / 2, w, h]


def fit_window(box, margin: float = 0.08, canvases=CANVASES, min_size: float = 48) -> tuple:
    """A window around box [x0, y0, x1, y1] with a margin, shaped like the best-fitting canvas.

    Returns (window, canvas size).
    """
    x0, y0, x1, y1 = box
    bw, bh = max(x1 - x0, min_size), max(y1 - y0, min_size)
    pad = margin * max(bw, bh)
    bw, bh = bw + 2 * pad, bh + 2 * pad
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    a = bw / bh
    canvas = min(canvases, key=lambda c: abs(math.log((c[0] / c[1]) / a)))
    ca = canvas[0] / canvas[1]
    if a > ca:
        bh = bw / ca
    else:
        bw = bh * ca
    return [round(cx - bw / 2, 2), round(cy - bh / 2, 2), round(bw, 2), round(bh, 2)], tuple(canvas)


def union(*boxes) -> list:
    boxes = [b for b in boxes if b]
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def rect_box(rect) -> list:
    """[x, y, w, h] -> [x0, y0, x1, y1]."""
    return [rect[0], rect[1], rect[0] + rect[2], rect[1] + rect[3]]


def cover_placement(W: float, H: float, iw: int, ih: int) -> list:
    """Where an image without a stored window sits when it covers the frame (legacy full-frame pieces)."""
    s = max(W / iw, H / ih)
    return [(W - iw * s) / 2, (H - ih * s) / 2, iw * s, ih * s]


def place_into(img: Image.Image, placement, window, size, carry=None) -> Image.Image:
    """Re-project an image that sits at `placement` (shot-frame rect) into a canvas showing `window` at `size`. carry: a
    3x3 matrix of the shot frame (compose.carry_matrix, face_matrix) that moves the image first, as the compositor does."""
    sx, sy = size[0] / window[2], size[1] / window[3]
    a = placement[2] / img.width * sx
    e = placement[3] / img.height * sy
    ox, oy = (placement[0] - window[0]) * sx, (placement[1] - window[1]) * sy
    data = (1 / a, 0, -ox / a, 0, 1 / e, -oy / e)
    if carry is not None:   # image pixels -> canvas pixels = window scale . T(-window) . carry . placement; sampled backwards
        to_frame = np.array([[placement[2] / img.width, 0, placement[0]], [0, placement[3] / img.height, placement[1]], [0, 0, 1]], float)
        to_canvas = np.array([[sx, 0, -window[0] * sx], [0, sy, -window[1] * sy], [0, 0, 1]], float)
        inv = np.linalg.inv(to_canvas @ np.asarray(carry, float) @ to_frame)
        data = tuple(float(v) for v in (*inv[0], *inv[1]))
    return img.convert("RGBA").convert("RGBa").transform(tuple(size), Image.AFFINE, data,
                                                         resample=Image.BICUBIC).convert("RGBA")


def legacy_window(W: float, H: float, size) -> list:
    """Where a drawing made before windows existed belongs: it was drawn on the whole generation canvas, with the
    staging camera's field of view spanning the canvas height, so the canvas maps to a frame-high window."""
    w = size[0] * H / size[1]
    return [(W - w) / 2, 0.0, w, float(H)]
