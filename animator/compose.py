"""Frame compositor and exporter: layers, 2D camera move, effects, transitions, mp4 and PNG export.

The math follows docs/design.md ("Coordinates and math"). Each layer image is placed by M_layer, moved
by the camera move with parallax, shaken, then warped onto the output with one affine transform
(bicubic, premultiplied alpha) and blended over black. Everything in pixels (offsets, pans, shake,
vector shapes) is expressed in the shot's width x height and scaled when a different `size` is asked for.

  render_frame(store, shot, f, mode, size, cache) -> RGB image
  export(store, shot, out_path, fmt, mode, progress) -> Path   (mp4 through ffmpeg, or a zip of PNGs)

mode "animatic" fills gaps so a shot can be judged early: a background without a picture shows the
layout guide and a cel without an approved drawing shows the mannequin. mode "final" skips them.
"""

import hashlib
import io
import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
import zipfile
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image, ImageColor

from . import guide, rig, timing, vector
from .model import CAMERA2D_PROPS, LAYER_PROPS

CAMERA_DEFAULT = {"pan_x": 0, "pan_y": 0, "zoom": 1.0, "rotation": 0}
PROP_DEFAULT = {"x": 0, "y": 0, "scale_x": 1, "scale_y": 1, "rotation": 0, "skew_x": 0, "skew_y": 0, "opacity": 1}


class ExportError(RuntimeError):
    pass


# Decoded images ---------------------------------------------------------------------------------
class _LRU:
    """Byte-budgeted LRU of immutable premultiplied images, shared by every render in the process."""

    def __init__(self, budget: int):
        self.budget, self.size, self.items, self.lock = budget, 0, OrderedDict(), threading.Lock()

    def get(self, key, make):
        with self.lock:
            hit = self.items.get(key)
            if hit is not None:
                self.items.move_to_end(key)
                return hit[0]
        value = make()
        if value is None:
            return None
        cost = value.width * value.height * 4
        with self.lock:
            if key not in self.items:
                self.items[key] = (value, cost)
                self.size += cost
                while self.size > self.budget and len(self.items) > 1:
                    self.size -= self.items.popitem(last=False)[1][1]
        return value


_IMAGES = _LRU(256 << 20)


def _premultiplied(img: Image.Image) -> Image.Image:
    return img if img.mode == "RGBa" else (img if img.mode == "RGBA" else img.convert("RGBA")).convert("RGBa")


def _blob_image(store, digest: str):
    def load():
        try:
            with Image.open(store.blob_path(digest)) as im:
                im.load()
                return _premultiplied(im)
        except (OSError, ValueError):
            return None
    return _IMAGES.get(("blob", str(store.root), digest), load)


# Layer sources -------------------------------------------------------------------------------------
def _drawings(store, shot_id: str, layer_id: str, cache):
    """(sorted frames, {frame: (blob, placement)}) of the layer's drawings that have approved pixels.
    placement is the drawing's window in shot-frame pixels (None for legacy full-frame cels)."""
    key = ("drawings", shot_id, layer_id)
    if cache is not None and key in cache:
        return cache[key]
    by_frame = {}
    for d in store.list("drawings", shot_id=shot_id, layer_id=layer_id):  # oldest first: the newest wins
        if d.get("blob") and store.has_blob(d["blob"]):
            by_frame[int(d["frame"])] = (d["blob"], d.get("placement"))
    result = (sorted(by_frame), by_frame)
    if cache is not None:
        cache[key] = result
    return result


def _layout_image(shot, f, size):
    cam = rig.camera_at(shot, f)
    sig = json.dumps([shot.get("objects"), cam, list(size), shot.get("width"), shot.get("height")], sort_keys=True,
                     default=str)
    return _IMAGES.get(("layout", hashlib.sha1(sig.encode()).hexdigest()),
                       lambda: _premultiplied(guide.render_layout(shot, f, size)))


def _stand_in(shot, f, size, cast_ids):
    img = guide.render_mannequins(shot, f, size, cast_ids)
    return _premultiplied(img) if img.getbbox() else None


def _frame_sized(shot, scale):
    """Render size for a full-frame helper picture at the output resolution."""
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    return max(8, round(W * min(scale, 1.0))), max(8, round(H * min(scale, 1.0)))


def _source(store, shot, layer, f, mode, scale, cache):
    """What a layer shows at frame f: (premultiplied image, nominal width, nominal height, (ox, oy, sx, sy)) or None.

    The nominal size is the image the placement math sees; the image itself may be a cropped or resampled
    piece of it whose top-left sits at nominal (ox, oy) and whose pixels are sx, sy nominal units wide.
    """
    kind = layer.get("kind")
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    animatic = mode == "animatic"

    def plain(img):
        return None if img is None else (img, img.width, img.height, (0, 0, 1, 1))

    def placed(img, rect):
        """A piece generated for a window: the layer acts as a full-frame picture with the piece at `rect`."""
        if img is None:
            return None
        rect = rect or [0, 0, W, H]
        return img, W, H, (rect[0], rect[1], rect[2] / img.width, rect[3] / img.height), "none"

    if kind == "vector":
        full = vector.render_shapes(layer, f, W, H, shot.get("fps", 24), scale=scale)
        box = full.getbbox()  # most vector layers are mostly empty: composite only what they drew
        if box is None:
            return None
        sx, sy = W / full.width, H / full.height
        return _premultiplied(full.crop(box)), W, H, (box[0] * sx, box[1] * sy, sx, sy)
    if kind == "cel":
        frames, blobs = _drawings(store, shot.get("id"), layer["id"], cache)
        shown = timing.exposure(frames, f, layer.get("cycle"))
        if shown is not None:
            blob, rect = blobs[shown]
            img = _blob_image(store, blob)
            return placed(img, rect) if rect else plain(img)
        if animatic and layer.get("cast_id"):
            return placed(_stand_in(shot, f, _frame_sized(shot, scale), [layer["cast_id"]]), None)
        return None
    if kind == "guide" and not animatic:
        return None
    blob = layer.get("blob")
    img = _blob_image(store, blob) if blob and store.has_blob(blob) else None
    if img is not None:
        return placed(img, layer["placement"]) if layer.get("placement") else plain(img)
    if animatic:
        if kind == "background":
            return placed(_layout_image(shot, f, _frame_sized(shot, scale)), None)
        if kind == "guide":
            return placed(_stand_in(shot, f, _frame_sized(shot, scale), None), None)
    return None


# Placement and camera -------------------------------------------------------------------------------
def _T(x, y):
    return np.array([[1, 0, x], [0, 1, y], [0, 0, 1]], float)


def _R(deg):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]], float)


def _K(kx, ky):
    return np.array([[1, math.tan(math.radians(kx)), 0], [math.tan(math.radians(ky)), 1, 0], [0, 0, 1]], float)


def _S(sx, sy=None):
    return np.diag([sx, sx if sy is None else sy, 1.0])


def _props(layer, f):
    t = layer.get("transform") or {}
    base = {**PROP_DEFAULT, **(t.get("base") or {})}
    keys = t.get("keys") or {}
    out = {}
    for p in LAYER_PROPS:
        k = keys.get(p)
        out[p] = float(timing.track(sorted(k, key=lambda x: x["f"]), f, base[p]) if k else base[p])
    return out


def _layer_matrix(layer, p, W, H, w, h, fit):
    """M_layer: image pixels -> composition pixels."""
    scale = 1.0 if fit == "none" else min(W / w, H / h) if fit == "contain" else max(W / w, H / h)
    ax, ay = layer.get("anchor") or (0.5, 0.5)
    return (_T(W / 2 + p["x"], H / 2 + p["y"]) @ _R(p["rotation"]) @ _K(p["skew_x"], p["skew_y"])
            @ _S(p["scale_x"] * scale, p["scale_y"] * scale) @ _T(-ax * w, -ay * h))


def _camera_matrix(cam, parallax, W, H):
    """M_cam for a layer with the given parallax: zoom, pan and roll are scaled by it."""
    p = float(parallax if parallax is not None else 1.0)
    zoom = max(1e-3, 1 + (cam["zoom"] - 1) * p)
    roll = cam["rotation"] if p > 0 else 0.0
    return _T(W / 2, H / 2) @ _R(-roll) @ _S(zoom) @ _T(-W / 2 - cam["pan_x"] * p, -H / 2 - cam["pan_y"] * p)


def _shake(layer, f, fps):
    dx = dy = 0.0
    for e in layer.get("effects") or []:
        if e.get("type") == "shake" and f >= (e.get("start") or 0) and (e.get("end") is None or f < e["end"]):
            a, freq, t = float(e.get("amplitude", 0)), float(e.get("frequency", 0)), f / fps
            dx += a * math.sin(2 * math.pi * freq * t)
            dy += a * math.sin(2 * math.pi * freq * 1.37 * t + 1.7)
    return dx, dy


def _flashes(layer, f):
    out = []
    for e in layer.get("effects") or []:
        if e.get("type") == "flash":
            f0, n = e.get("f", 0), float(e.get("frames") or 0)
            if n > 0 and f0 <= f < f0 + n:
                try:
                    color = ImageColor.getrgb(str(e.get("color") or "#ffffff"))[:3]
                except ValueError:
                    color = (255, 255, 255)
                out.append((color, 1 - (f - f0) / n))
    return out


def _fade(shot, f):
    """Brightness factor from the shot's fade-in / fade-out transitions."""
    k = 1.0
    ti, to = shot.get("transition_in") or {}, shot.get("transition_out") or {}
    n = int(ti.get("frames") or 0)
    if ti.get("type") == "fade" and n > 0 and f < n:
        k = min(k, f / n)
    n = int(to.get("frames") or 0)
    if to.get("type") == "fade" and n > 0 and f >= shot.get("duration", 0) - n:
        k = min(k, (shot.get("duration", 0) - 1 - f) / n)
    return max(0.0, k)


def _warp(img: Image.Image, m: np.ndarray, ow: int, oh: int):
    """Resample a premultiplied image through m (image px -> output px), only where it lands in the output.

    Returns (x, y, piece) with the piece's top-left in the output, or None when nothing is visible.
    Placements without rotation or skew use the fast separable resize; others use an affine transform.
    """
    iw, ih = img.size
    corners = m @ np.array([[0, iw, iw, 0], [0, 0, ih, ih], [1, 1, 1, 1]], float)
    bx0, bx1 = max(0, math.floor(corners[0].min())), min(ow, math.ceil(corners[0].max()))
    by0, by1 = max(0, math.floor(corners[1].min())), min(oh, math.ceil(corners[1].max()))
    if bx1 <= bx0 or by1 <= by0:
        return None
    if abs(m[0, 1]) < 1e-9 and abs(m[1, 0]) < 1e-9 and m[0, 0] > 0 and m[1, 1] > 0:
        x0, x1 = max(0, math.ceil(m[0, 2] - 1e-6)), min(ow, math.floor(m[0, 0] * iw + m[0, 2] + 1e-6))
        y0, y1 = max(0, math.ceil(m[1, 2] - 1e-6)), min(oh, math.floor(m[1, 1] * ih + m[1, 2] + 1e-6))
        if x1 <= x0 or y1 <= y0:
            return None
        l, t = (x0 - m[0, 2]) / m[0, 0], (y0 - m[1, 2]) / m[1, 1]
        r, b = (x1 - m[0, 2]) / m[0, 0], (y1 - m[1, 2]) / m[1, 1]
        box = (max(0.0, l), max(0.0, t), min(float(iw), r), min(float(ih), b))
        return x0, y0, img.resize((x1 - x0, y1 - y0), Image.BICUBIC, box=box)
    scale = math.sqrt(abs(np.linalg.det(m[:2, :2])))
    if 0 < scale < 0.5 and int(1 / scale) >= 2:  # shrink first so bicubic sampling does not alias
        k = min(16, int(1 / scale))
        img, m = img.reduce(k), m @ _S(k)
    inv = np.linalg.inv(m)
    (a, b, c), (d, e, f) = inv[0], inv[1]
    coeffs = (a, b, c + a * bx0 + b * by0, d, e, f + d * bx0 + e * by0)
    return bx0, by0, img.transform((bx1 - bx0, by1 - by0), Image.AFFINE, coeffs, Image.BICUBIC)


# Blending -----------------------------------------------------------------------------------------
def _blend(out: np.ndarray, px: np.ndarray, opacity: float, mode: str, flashes):
    """Blend a premultiplied RGBA array (uint8) over the opaque backdrop `out` (float, 0..255), in place."""
    rgb, alpha = px[..., :3], px[..., 3:4]
    o = np.float32(opacity)
    if mode == "normal" and not flashes:
        if opacity >= 1 and alpha.min() == 255:
            out[...] = rgb
            return
        keep = alpha.astype(np.float32)
        keep *= -o / 255
        keep += 1
        out *= keep
        out += rgb * o if opacity < 1 else rgb
        return
    a = alpha.astype(np.float32) * (1 / 255)
    p = rgb.astype(np.float32)
    for color, amount in flashes:  # flash: pull the layer's own pixels toward the color
        p = p * (1 - amount) + a * (np.array(color, np.float32) * amount)
    if opacity < 1:
        a, p = a * o, p * o
    if mode == "multiply":
        out *= (1 - a) + p * (1 / 255)
    elif mode == "screen":
        out += p * (1 - out * (1 / 255))
    elif mode == "add":
        out += p
        np.minimum(out, 255, out=out)
    else:
        out *= 1 - a
        out += p


def render_frame(store, shot: dict, f: float, mode: str = "animatic", size=None, cache: dict | None = None,
                 rig: float = 0.0) -> Image.Image:
    """Composite frame f of a shot (RGB) at the shot's size or `size` (width, height).

    cache: optional dict reused across the frames of one render (the export passes one); decoded images
    are cached process-wide regardless. rig: opacity (0..1) of the animated mannequins drawn over every visible
    cel layer at this exact frame, following that layer's transform and camera move, so the rig moves on every
    frame even while drawings are held.
    """
    if mode not in ("animatic", "final"):
        raise ValueError("mode must be 'animatic' or 'final'")
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    ow, oh = (int(size[0]), int(size[1])) if size else (W, H)
    if not (8 <= ow <= 8192 and 8 <= oh <= 8192):
        raise ValueError("frame size must be between 8 and 8192 pixels each way")
    fps = float(shot.get("fps") or 24)
    cam = timing.keyed((shot.get("camera") or {}).get("keys") or [], f, CAMERA2D_PROPS, CAMERA_DEFAULT)
    to_out = _S(ow / W, oh / H)
    out = np.zeros((oh, ow, 3), np.float32)
    layers = [(layer, None) for layer in shot.get("layers") or []]
    if rig > 0:  # the rig overlay: each cast member's mannequin, on top, through its cel layer's placement
        for layer in shot.get("layers") or []:
            if layer.get("kind") == "cel" and layer.get("cast_id") and layer.get("visible", True):
                size_f = _frame_sized(shot, ow / W)
                stand = _stand_in(shot, f, size_f, [layer["cast_id"]])
                if stand is not None:
                    layers.append(({**layer, "blend": "normal", "effects": []},
                                   (stand, W, H, (0, 0, W / stand.width, H / stand.height), "none")))
    for layer, given in layers:
        if not layer.get("visible", True):
            continue
        props = _props(layer, f)
        opacity = max(0.0, min(1.0, float(layer.get("opacity", 1.0)) * props["opacity"]))
        if given is not None:
            opacity = max(0.0, min(1.0, float(rig)))
        if opacity <= 0:
            continue
        src = given or _source(store, shot, layer, f, mode, ow / W, cache)
        if src is None:
            continue
        img, nw, nh, (ox, oy, sx, sy), *placed = src
        fit = placed[0] if placed else "none" if layer.get("kind") == "vector" else layer.get("fit") or "cover"
        dx, dy = _shake(layer, f, fps)
        to_view = to_out @ _T(dx, dy) @ _camera_matrix(cam, layer.get("parallax", 1.0), W, H) \
            @ _layer_matrix(layer, props, W, H, nw, nh, fit)  # nominal image pixels -> output pixels
        m = to_view @ _T(ox, oy) @ _S(sx, sy)  # image pixels -> output pixels
        if not np.isfinite(m).all() or abs(np.linalg.det(m)) < 1e-12:
            continue  # collapsed or broken placement: nothing to draw
        try:
            piece = _warp(img, m, ow, oh)
        except (ArithmeticError, ValueError):  # a placement too extreme to sample (e.g. numerically singular)
            continue
        if piece is None:
            continue
        x, y, im = piece
        _blend(out[y:y + im.height, x:x + im.width], np.asarray(im), opacity, layer.get("blend") or "normal",
               _flashes(layer, f))
    k = _fade(shot, f)
    if k < 1:
        out *= k
    out += 0.5
    np.clip(out, 0, 255, out=out)
    return Image.fromarray(out.astype(np.uint8), "RGB")


# Export -------------------------------------------------------------------------------------------
def _frames(store, shot, mode, size, workers, rig=0.0):
    """Rendered frames 0..duration-1 in order, a few rendered ahead on worker threads."""
    total, cache = int(shot["duration"]), {}
    if workers <= 1:
        for f in range(total):
            yield render_frame(store, shot, f, mode, size, cache, rig)
        return
    with ThreadPoolExecutor(workers) as pool:
        pending, nxt = deque(), 0
        try:
            while nxt < total or pending:
                while nxt < total and len(pending) < workers * 2:
                    pending.append(pool.submit(render_frame, store, shot, nxt, mode, size, cache, rig))
                    nxt += 1
                yield pending.popleft().result()
        finally:
            for fut in pending:
                fut.cancel()


def _ffmpeg_tail(log) -> str:
    log.seek(0)
    lines = log.read().decode("utf-8", "replace").strip().splitlines()
    return "\n".join(lines[-8:]) or "no output"


def _export_mp4(store, shot, tmp: Path, mode, progress, workers, rig=0.0):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ExportError("ffmpeg was not found; install it to export mp4 video")
    W, H = int(shot["width"]), int(shot["height"])
    size = (W + W % 2, H + H % 2)  # yuv420p needs even dimensions
    total = int(shot["duration"])
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{size[0]}x{size[1]}", "-framerate", str(shot.get("fps") or 24), "-i", "-", "-an",
           "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
                  "setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv",
           "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-movflags", "+faststart", "-f", "mp4", str(tmp)]
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log)
        try:
            for i, img in enumerate(_frames(store, shot, mode, size if size != (W, H) else None, workers, rig), 1):
                proc.stdin.write(img.tobytes())
                if progress:
                    progress(i, total)
        except BrokenPipeError:
            pass  # ffmpeg stopped reading; its exit status and log explain why
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        finally:
            try:
                proc.stdin.close()
            except (BrokenPipeError, OSError):
                pass
        code = proc.wait()
        if code != 0:
            raise ExportError(f"ffmpeg failed (exit {code}): {_ffmpeg_tail(log)}")


def _export_png(store, shot, tmp: Path, mode, progress, workers, rig=0.0):
    total = int(shot["duration"])
    meta = {"fps": shot.get("fps") or 24, "duration": total, "width": int(shot["width"]), "height": int(shot["height"])}
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as zf:
        for i, img in enumerate(_frames(store, shot, mode, None, workers, rig)):
            buf = io.BytesIO()
            img.save(buf, "PNG")
            zf.writestr(f"frame_{i:04d}.png", buf.getvalue())
            if progress:
                progress(i + 1, total)
        zf.writestr("timing.json", json.dumps(meta, indent=2), compress_type=zipfile.ZIP_DEFLATED)


def export(store, shot: dict, out_path, fmt: str = "mp4", mode: str = "final", progress=None, rig: float = 0.0) -> Path:
    """Render frames 0..duration-1 of a shot to `out_path`.

    fmt "mp4": H.264 yuv420p through ffmpeg (frames are piped as raw RGB). fmt "png": a zip of
    frame_0000.png... plus timing.json {fps, duration, width, height}. progress(done, total) is called
    after every frame. Raises ExportError when ffmpeg is missing or fails.
    """
    if fmt not in ("mp4", "png"):
        raise ValueError("format must be 'mp4' or 'png'")
    if int(shot.get("duration") or 0) < 1:
        raise ExportError("the shot has no frames to export")
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".part")
    big = max(1, 16_000_000 // max(1, int(shot.get("width", 1920)) * int(shot.get("height", 1080))))  # memory per frame
    workers = max(1, min(4, big, (os.cpu_count() or 2) // 2))
    try:
        (_export_mp4 if fmt == "mp4" else _export_png)(store, shot, tmp, mode, progress, workers, rig)
        os.replace(tmp, out_path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return out_path


def export_project(store, project: dict, out_path, mode: str = "final", progress=None) -> Path:
    """Render every shot of a project in order and join them into one H.264 mp4 (the episode cut).

    Shots are conformed to the project's size and frame rate. progress(done, total) counts frames
    across all shots.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ExportError("ffmpeg was not found; install it to export mp4 video")
    shots = [s for s in (store.get("shots", i) for i in project.get("shots", [])) if s and int(s.get("duration") or 0) > 0]
    if not shots:
        raise ExportError("the project has no shots with frames to export")
    W, H = int(project.get("width", 1920)), int(project.get("height", 1080))
    W, H = W + W % 2, H + H % 2
    fps = project.get("fps") or 24
    total = sum(int(s["duration"]) for s in shots)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out_path.parent) as tmpdir:
        parts, done = [], 0
        for n, shot in enumerate(shots):
            part = Path(tmpdir) / f"shot_{n:03d}.mp4"
            base = done

            def step(i, _t, base=base):
                if progress:
                    progress(base + i, total)

            export(store, shot, part, "mp4", mode, step)
            parts.append(part)
            done += int(shot["duration"])
        inputs, chains = [], []
        for i, part in enumerate(parts):
            inputs += ["-i", str(part)]
            chains.append(f"[{i}:v]scale={W}:{H}:force_original_aspect_ratio=decrease,"
                          f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,fps={fps},setsar=1[v{i}]")
        graph = ";".join(chains) + ";" + "".join(f"[v{i}]" for i in range(len(parts))) + \
            f"concat=n={len(parts)}:v=1:a=0,format=yuv420p[out]"
        tmp = out_path.with_name(out_path.name + ".part")
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *inputs, "-filter_complex", graph,
               "-map", "[out]", "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-movflags", "+faststart",
               "-f", "mp4", str(tmp)]
        with tempfile.TemporaryFile() as log:
            code = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=log).returncode
            if code != 0:
                tmp.unlink(missing_ok=True)
                raise ExportError(f"ffmpeg failed joining shots (exit {code}): {_ffmpeg_tail(log)}")
        os.replace(tmp, out_path)
    return out_path
