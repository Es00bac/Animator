"""Frame compositor and exporter: layers, 2D camera move, effects, transitions, mp4 and PNG export.

The math follows docs/design.md ("Coordinates and math"). Each layer image is placed by M_layer, moved
by the camera move with parallax, shaken, then warped onto the output with one affine transform
(bicubic, premultiplied alpha) and blended over black. Everything in pixels (offsets, pans, shake,
vector shapes) is expressed in the shot's width x height and scaled when a different `size` is asked for.

  render_frame(store, shot, f, mode, size, cache) -> RGB image
  export(store, shot, out_path, fmt, mode, progress) -> Path   (mp4 through ffmpeg, or a zip of PNGs)

mode "animatic" fills gaps so a shot can be judged early: a background without a picture shows the
layout guide and a cel without an approved drawing shows the mannequin. mode "final" skips them. A shot with a look or lights
(docs/design.md "Lit look") is shown lit instead: the layout and the mannequins are one lit picture of the 3D scene (look="plain"
brings the grey guide back; look="lit" lights a shot that has no look or lights).

Camera-mapped plates (layer.projection) are re-projected through the staging camera at every frame, so a plate
stays put in the 3D world while the camera pans, tilts and rolls across it. Cel layers with `carry` move a held
drawing along with the rig until the next drawing is exposed.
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
from PIL import Image, ImageColor, ImageDraw, ImageFont

from . import faces, framing, fx, guide, lit, rig, timing, vector
from .model import CAMERA2D_PROPS, LAYER_PROPS

FACE_PARTS = rig.FACE_PARTS   # (render_frame has a parameter that hides the module `rig`)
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
                out = _premultiplied(im)
                out.info["animator.blob"] = digest   # (the picture says what it is: fx results of a still picture are kept by it)
                return out
        except (OSError, ValueError):
            return None
    return _IMAGES.get(("blob", str(store.root), digest), load)


# Camera-mapped plates and carry (docs/design.md "Camera-mapped plates", "Carry") --------------------------
def _axes(cam: dict) -> np.ndarray:
    """Rows right, up, fwd of a staging camera: world directions -> camera coordinates."""
    return np.array(rig.camera_basis(cam), float)


def _intrinsics(cam: dict, W: float, H: float) -> np.ndarray:
    """Camera coordinates -> homogeneous shot-frame pixels (vertical fov over the frame height, y down)."""
    F = (H / 2) / math.tan(math.radians(cam.get("fov", 35)) / 2)
    return np.array([[F, 0, W / 2], [0, -F, H / 2], [0, 0, 1]], float)


def plate_homography(projection: dict, placement, iw: float, ih: float, cam: dict, W: float, H: float):
    """3x3 H taking homogeneous shot-frame pixels seen through the staging camera `cam` to pixels of a plate (iw x ih)
    painted through projection["camera"] for the window `placement`. A frame pixel p sees the plate only where
    (H·p)[2] > 0. depth (meters) puts the plate on a card that far in front of its camera; without it the plate is at
    infinity, which is exact for a camera that only turns. None when the camera has passed through the card."""
    pc = projection["camera"]
    Rp, Rf = _axes(pc), _axes(cam)
    depth = projection.get("depth")
    if depth:
        D = float(depth)
        d = np.subtract(cam["pos"], pc["pos"]).astype(float)
        e = float(d @ Rp[2])
        if D - e <= 1e-6:
            return None
        M = Rp @ (np.outer(d, Rp[2]) / D + (1 - e / D) * np.eye(3)) @ Rf.T
    else:
        M = Rp @ Rf.T
    x, y, w, h = placement
    A = np.array([[iw / w, 0, -x * iw / w], [0, ih / h, -y * ih / h], [0, 0, 1]], float)
    return A @ _intrinsics(pc, W, H) @ M @ np.linalg.inv(_intrinsics(cam, W, H))


def _sees_plate(Hm: np.ndarray, iw: int, ih: int, ow: int, oh: int, n: int = 17) -> bool:
    """Whether any of an n x n grid of output pixels lands on the plate."""
    xs, ys = np.meshgrid(np.linspace(0, ow, n), np.linspace(0, oh, n))
    q = Hm @ np.stack([xs.ravel(), ys.ravel(), np.ones(n * n)])
    ok = q[2] > 1e-9
    u, v = q[0][ok] / q[2][ok], q[1][ok] / q[2][ok]
    return bool(((u >= 0) & (u <= iw) & (v >= 0) & (v <= ih)).any())


def _perspective(img: Image.Image, Hm: np.ndarray, ow: int, oh: int):
    """Sample a premultiplied image through Hm (output pixels -> image pixels) as a float array (oh, ow, 4), blank where
    the output pixel looks away from the plate ((Hm·p)[2] <= 0). None when nothing lands on the plate."""
    if not _sees_plate(Hm, img.width, img.height, ow, oh):
        return None
    Hm = Hm / np.abs(Hm).max()
    if abs(Hm[2, 2]) < 1e-12:
        Hm[2, 2] = 1e-12
    c = (Hm / Hm[2, 2]).ravel()
    out = np.asarray(img.transform((ow, oh), Image.PERSPECTIVE, tuple(c[:8]), Image.BICUBIC), np.float32)
    corners = [c[6] * x + c[7] * y + 1 for x in (0.5, ow - 0.5) for y in (0.5, oh - 0.5)]
    if Hm[2, 2] < 0 or min(corners) <= 0:  # part of the output looks away from the plate: blank it
        w = (c[6] * (np.arange(ow, dtype=np.float32) + 0.5))[None, :] + \
            (c[7] * (np.arange(oh, dtype=np.float32) + 0.5))[:, None] + 1
        out *= ((w * np.sign(Hm[2, 2])) > 0)[..., None]
    return out


def _blur_times(shot, projection, rect, iw, ih, f, shutter, W, H):
    """Sample times for a mapped plate's motion blur: enough that the plate moves at most ~4 px between samples."""
    a, b = f - shutter / 2, f + shutter / 2
    Ha = plate_homography(projection, rect, iw, ih, rig.camera_at(shot, a), W, H)
    Hb = plate_homography(projection, rect, iw, ih, rig.camera_at(shot, b), W, H)
    n = 16
    if Ha is not None and Hb is not None:
        try:
            G = np.linalg.inv(Hb) @ Ha  # frame pixel at time a -> frame pixel showing the same plate point at time b
            pts = np.array([[0, W, W, 0, W / 2], [0, 0, H, H, H / 2], [1, 1, 1, 1, 1]], float)
            q = G @ pts
            if (q[2] > 1e-9).all():
                moved = np.hypot(q[0] / q[2] - pts[0], q[1] / q[2] - pts[1]).max()
                if moved < 1:
                    return [f]  # the plate hardly moves: no blur needed
                n = int(min(16, max(2, math.ceil(moved / 4))))
        except np.linalg.LinAlgError:
            pass
    return [a + (b - a) * i / (n - 1) for i in range(n)]


def feather_bands(feather) -> tuple:
    """[left, top, right, bottom] feather widths (fractions of the plate's shorter side) from a number or a list."""
    if isinstance(feather, (list, tuple)):
        return tuple(max(0.0, float(x or 0)) for x in (list(feather) + [0, 0, 0, 0])[:4])
    return (max(0.0, float(feather or 0)),) * 4


def feathered(img: Image.Image, feather, key=None) -> Image.Image:
    """The plate with its alpha faded to 0 toward its edges (smoothstep over `feather` x its shorter side; a number for
    every edge or [left, top, right, bottom]), so plates that overlap blend instead of meeting at a hard edge.
    Premultiplied in, premultiplied out."""
    bands = feather_bands(feather)
    if not any(bands):
        return img

    def make():
        w, h = img.size
        short = min(w, h)

        def ramp(n, lo, hi):
            i = np.arange(n, dtype=np.float32) + 0.5
            d = np.ones(n, np.float32)
            if lo > 0:
                d = np.minimum(d, i / max(1.0, lo * short))
            if hi > 0:
                d = np.minimum(d, (n - i) / max(1.0, hi * short))
            d = np.clip(d, 0, 1)
            return d * d * (3 - 2 * d)

        k = ramp(h, bands[1], bands[3])[:, None] * ramp(w, bands[0], bands[2])[None, :]
        px = np.asarray(img, np.float32) * k[..., None]
        return Image.fromarray(np.clip(px + 0.5, 0, 255).astype(np.uint8), "RGBa")

    return _IMAGES.get(("feather", key, bands), make) if key else make()


def mapped_image(shot, layer, img: Image.Image, f: float, ow: int, oh: int, window=None, cam=None):
    """A camera-mapped plate as the staging camera sees it at frame f: premultiplied RGBa of ow x oh covering
    `window` of the shot frame (default the whole frame), motion-blurred over layer.motion_blur of a frame. cam replaces
    the staging camera (and the blur): e.g. a new plate's camera, to show what neighboring plates already cover."""
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    proj = layer["projection"]
    rect = layer.get("placement") or [0, 0, W, H]
    win = window or [0, 0, W, H]
    img = feathered(img, proj.get("feather") or 0, layer.get("blob"))
    to_frame = np.array([[win[2] / ow, 0, win[0]], [0, win[3] / oh, win[1]], [0, 0, 1]], float)
    shutter = 0.0 if cam is not None else float(layer.get("motion_blur") or 0)
    times = _blur_times(shot, proj, rect, img.width, img.height, f, shutter, W, H) if shutter > 0 else [f]
    acc, n = None, 0
    for t in times:
        Hm = plate_homography(proj, rect, img.width, img.height, cam or rig.camera_at(shot, t), W, H)
        piece = None if Hm is None else _perspective(img, Hm @ to_frame, ow, oh)
        n += 1
        if piece is not None:
            acc = piece if acc is None else acc + piece
    if acc is None:
        return None
    if n > 1:
        acc *= 1 / n
    return Image.fromarray(np.clip(acc + 0.5, 0, 255).astype(np.uint8), "RGBa")


CARRY_JOINTS = ("pelvis", "neck")


def carry_matrix(shot: dict, member: dict, d: float, f: float):
    """Similarity (3x3, shot-frame pixels) that carries a drawing made for frame d to frame f: it moves the drawing's
    torso center (midway between pelvis and neck) to where it projects at f, scales it by the change in perspective
    (focal length over depth of that point), and turns it with the projected spine (pelvis to neck) unless the spine
    is foreshortened at either frame (shorter than half its unforeshortened length), where its angle means little.
    None when the torso is behind the camera at d or f."""
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    keys = member.get("keys") or []
    out = []
    for x in (d, f):
        cam = rig.camera_at(shot, x)
        world = rig.solve(rig.evaluate(keys, x), member.get("body"))
        a, b = world["pelvis"]["pos"], world["neck"]["pos"]
        c = [(a[i] + b[i]) / 2 for i in range(3)]
        cx, cy, z = rig.project(cam, c, W, H)
        ax, ay, za = rig.project(cam, a, W, H)
        bx, by, zb = rig.project(cam, b, W, H)
        if cx is None:
            return None
        ppm = rig.pixels_per_meter(cam, z, H)  # pixels per meter at the torso's depth
        spine = None
        if ax is not None and bx is not None:
            full = math.dist(a, b) * ppm
            vx, vy = bx - ax, by - ay
            if full > 1 and math.hypot(vx, vy) >= 0.5 * full:
                spine = math.atan2(vy, vx)
        out.append((cx, cy, ppm, spine))
    (cx0, cy0, p0, s0), (cx1, cy1, p1, s1) = out
    k = min(4.0, max(0.25, p1 / p0))
    th = (s1 - s0) if s0 is not None and s1 is not None else 0.0
    c, s = math.cos(th) * k, math.sin(th) * k
    return _T(cx1, cy1) @ np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]], float) @ _T(-cx0, -cy0)


def face_stand(shot: dict, member: dict, layer: dict, base, bframes, on, f: float, animatic: bool = False, cache=None):
    """What a face layer's drawing, cut from the base drawing of frame `on` (None for one that says nothing of it), does at frame f.
    A mouth or eyes drawing is a region edit of its base drawing (the head layer's, else the whole figure's): its picture is in that
    drawing's pixels and has its placement, so it is shown on that drawing only and moves exactly as that drawing does. None when it
    is not shown: no base drawing shows, the one that shows is not the one it was cut from, in the animatic a mannequin stands in for
    that drawing (held too far from the rig, `_stale`), or the face points away from the lens in it. Else (hf, carry, clip): the
    frame of the base drawing that shows, the 3x3 matrix that carries it from there to f when its layer carries (the identity
    otherwise), and the base layer the part is cut to (None when it is hidden). bframes: the sorted frames of the base layer that
    have pixels."""
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    if base is None:
        return None
    hf = timing.exposure(bframes, f, base.get("cycle"))
    if hf is None or on is None or hf != on:
        return None
    if animatic and hf != f and base.get("cast_id") and _stale(shot, base, hf, f, cache):
        return None
    v = rig.face_at(shot, member, layer["part"], hf, W, H)
    if v is None or v["seen"] < rig.FACE_SEEN:
        return None
    C = carry_matrix(shot, member, hf, f) if base.get("carry") and hf != f else None
    return hf, np.eye(3) if C is None else C, (base if base.get("visible", True) else None)


def block_grid(shot: dict, objects: list, f: float, ow: int, oh: int, grow: float = 0.0, window=None):
    """The half-resolution grid block_matte smooths up: (mw, mh, hit), hit a boolean array of mw x mh pixels (one ray through
    each pixel's center; the blocks are as the caller gives them, see rig.objects_at)."""
    from . import guide

    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    mw, mh = max(8, ow // 2), max(8, oh // 2)
    cam = guide._Cam(rig.camera_at(shot, f), mw, mh, (W, H), window or [0, 0, W, H])
    ys, xs = np.mgrid[0:mh, 0:mw]
    dirs = cam.rays(xs.ravel() + 0.5, ys.ravel() + 0.5)
    hit = np.zeros(len(dirs), bool)
    for o in objects:
        if grow:
            size = [float(c) + 2 * grow for c in (o.get("size") or [1, 1, 1])]
            pos = list(o.get("pos") or [0, 0, 0])
            down = rig._apply(rig.block_matrix(o), [0.0, -grow, 0.0])   # (straight down for a block that stands upright)
            o = {**o, "size": size, "pos": [pos[0] + down[0], pos[1] + down[1], pos[2] + down[2]]}
        hit |= np.isfinite(guide._Block(o).entry(cam.pos, dirs))
    return mw, mh, hit.reshape(mh, mw)


def block_matte(shot: dict, objects: list, f: float, ow: int, oh: int, grow: float = 0.0, window=None):
    """Where the given layout blocks cover the frame at f through the staging camera: an "L" mask ow x oh (255 inside),
    ray-cast at half resolution and smoothed up, so its edge is antialiased. grow (meters) enlarges each block, to cover
    a painted object a little larger than its block. The blocks are as they are at f (rig.objects_at)."""
    mw, mh, hit = block_grid(shot, objects, f, ow, oh, grow, window)
    mask = Image.fromarray((hit * 255).astype(np.uint8), "L")
    return mask.resize((ow, oh), Image.BILINEAR)


def matte_image(store, shot: dict, layer: dict, f: float, ow: int, oh: int):
    """A holdout: the pixels of another (background) layer, only where the listed layout blocks are, so a counter, desk
    or railing painted in the plate can stand in front of the characters. layer.matte = {layer_id, objects, grow,
    invert}; invert shows the layer everywhere except the blocks (a vehicle's interior with its windows cut out, so the
    world outside shows through and characters can pass in front of or behind the frame)."""
    m = layer.get("matte") or {}
    src = next((l for l in shot.get("layers") or [] if l["id"] == m.get("layer_id")), None)
    objs = [o for o in rig.objects_at(shot, f) if o["id"] in (m.get("objects") or [])]   # (a block that moves, where it is at f)
    if not src or not objs or not src.get("blob") or not store.has_blob(src["blob"]):
        return None
    img = _blob_image(store, src["blob"])
    if src.get("projection"):
        pic = mapped_image(shot, src, img, f, ow, oh)
    else:
        from . import framing

        W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
        rect = src.get("placement") or framing.cover_placement(W, H, img.width, img.height)
        pic = framing.place_into(img, rect, [0, 0, W, H], (ow, oh)).convert("RGBa")
    if pic is None:
        return None
    mask = np.asarray(block_matte(shot, objs, f, ow, oh, float(m.get("grow") or 0)), np.float32) / 255
    if m.get("invert"):
        mask = 1 - mask
    px = np.asarray(pic, np.float32) * mask[..., None]
    return Image.fromarray(np.clip(px + 0.5, 0, 255).astype(np.uint8), "RGBa")


def render_backdrop(store, shot: dict, f: float, window, size, cam=None, skip=()):
    """The shot's visible background layers at frame f, as seen through `window` of the shot frame on a canvas of
    `size` (RGB): what a character drawn for that window stands in front of. Layer transforms and the 2D camera move
    are ignored. cam: look through this camera instead of the staging camera (camera-mapped plates only). skip: layer
    ids to leave out. None when no background layer has a picture."""
    from . import framing

    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    out, any_ = np.zeros((int(size[1]), int(size[0]), 3), np.float32), False
    for layer in shot.get("layers") or []:
        if layer.get("kind") != "background" or not layer.get("visible", True) or layer["id"] in skip:
            continue
        blob = layer.get("blob")
        img = _blob_image(store, blob) if blob and store.has_blob(blob) else None
        if img is None or (cam is not None and not layer.get("projection")):
            continue
        if layer.get("projection"):
            piece = mapped_image(shot, layer, img, f, int(size[0]), int(size[1]), window, cam)
        else:
            rect = layer.get("placement") or framing.cover_placement(W, H, img.width, img.height)
            piece = framing.place_into(img, rect, window, size).convert("RGBa")
        if piece is None:
            continue
        any_ = True
        _blend(out, np.asarray(piece), float(layer.get("opacity", 1.0)), "normal", [])
    if not any_:
        return None
    return Image.fromarray(np.clip(out + 0.5, 0, 255).astype(np.uint8), "RGB")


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


def job_placement(job: dict, W: int = 1920, H: int = 1080):
    """The window [x, y, w, h] a drawing job's result will have once approved, as Studio.approve stores it: the window of the registered
    result (registration may have grown the canvas), else the one the job was frozen with, else the whole-canvas window of a drawing
    requested before windows existed."""
    res, fz = job.get("result") or {}, job.get("frozen") or {}
    p = res.get("placement") or fz.get("placement")
    if not p and fz.get("size"):
        p = framing.legacy_window(W, H, fz["size"])
    return list(p) if p else None


def _candidates(store, shot, layer_id: str, cache):
    """{frame: (blob, placement, job id, face or None)} of the drawings of a cel layer waiting for review (the newest job wins a frame):
    what render_frame(candidates=True) shows in place of the layer's own. The last is what a new mouth or eyes drawing says it shows and
    which base drawing it is cut from (its job's `face`); None for any other, which is what the approved drawing at its frame says."""
    key = ("candidates", shot.get("id"), layer_id)
    if cache is not None and key in cache:
        return cache[key]
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    out = {}
    jobs = sorted(store.list("jobs", shot_id=shot.get("id"), layer_id=layer_id, status="review"), key=lambda j: j.get("created", 0))
    for j in jobs:
        blob = (j.get("result") or {}).get("blob")
        if j.get("type") in ("key", "inbetween", "edit") and j.get("frame") is not None and blob and store.has_blob(blob):
            out[int(j["frame"])] = (blob, job_placement(j, W, H), j["id"], (j.get("frozen") or {}).get("face"))
    if cache is not None:
        cache[key] = out
    return out


def plate_candidates(store, shot, cache=None) -> dict:
    """{layer id: {job_id, blob, placement, projection}} of the background plates waiting for review in a shot (a background job in
    `review` with a picture; the newest of a layer wins): what render_frame(candidates=True) shows on those layers, as approving them
    would (Studio.approve gives the layer the job's picture, window and projection)."""
    key = ("plates", shot.get("id"))
    if cache is not None and key in cache:
        return cache[key]
    ids = {l["id"] for l in shot.get("layers") or []}
    out = {}
    for j in sorted(store.list("jobs", shot_id=shot.get("id"), status="review"), key=lambda j: j.get("created", 0)):
        blob = (j.get("result") or {}).get("blob")
        if j.get("type") == "background" and j.get("layer_id") in ids and blob and store.has_blob(blob):
            fz = j.get("frozen") or {}
            out[j["layer_id"]] = {"job_id": j["id"], "blob": blob, "placement": fz.get("placement"), "projection": fz.get("projection")}
    if cache is not None:
        cache[key] = out
    return out


def with_plates(shot: dict, plates: dict) -> dict:
    """The shot as it would be with those plates approved: each of their layers shows its plate (picture, window and projection) and
    says which job it is (`candidate`)."""
    if not plates:
        return shot
    return {**shot, "layers": [{**l, "blob": p["blob"], "placement": p["placement"], "projection": p["projection"], "candidate": p["job_id"]}
                               if (p := plates.get(l["id"])) else l for l in shot.get("layers") or []]}


def _face_notes(store, shot_id: str, layer_id: str, cache):
    """{frame: face} for the drawings of a face layer that have pixels: what each says it shows and the base drawing it is cut from."""
    key = ("face_notes", shot_id, layer_id)
    if cache is not None and key in cache:
        return cache[key]
    out = {int(d["frame"]): d.get("face") for d in store.list("drawings", shot_id=shot_id, layer_id=layer_id) if d.get("blob")}
    if cache is not None:
        cache[key] = out
    return out


def _layout_image(shot, f, size, plan=None):
    """The layout stand-in of a background without a picture: the grey guide, or (plan: the lit plan of the frame) the lit scene,
    with the characters standing in when the plan is unified, else without them."""
    cam = rig.camera_at(shot, f)
    if plan is not None:
        figures = sorted(plan["standing"]) if plan["unified"] else []
        sig = json.dumps(["lit", rig.objects_at(shot, f), cam, list(size), shot.get("width"), shot.get("height"), shot.get("look"),
                          lit.lights_at(shot, f, cam), figures,
                          [guide_mesh_state(shot, c, f) for c in shot.get("cast") or [] if c["id"] in figures]], sort_keys=True,
                         default=str)
        return _IMAGES.get(("layout", hashlib.sha1(sig.encode()).hexdigest()),
                           lambda: _premultiplied(guide.render_lit(shot, f, size, cast_ids=figures, scene=True)))
    sig = json.dumps([rig.objects_at(shot, f), cam, list(size), shot.get("width"), shot.get("height")], sort_keys=True,
                     default=str)
    return _IMAGES.get(("layout", hashlib.sha1(sig.encode()).hexdigest()),
                       lambda: _premultiplied(guide.render_layout(shot, f, size)))


def guide_mesh_state(shot, member, f):
    """What a character's lit picture depends on at frame f besides the shot's look, lights and set: its pose, body, markers,
    palette, place in the cast and the face it makes (a spoken mouth shape, a blink)."""
    return [member.get("id"), rig.evaluate(member.get("keys") or [], f), member.get("body"), member.get("markers"), member.get("palette"),
            [c["id"] for c in shot.get("cast") or []].index(member["id"]), guide._mouth(shot, member, f), guide._eyes(member, f)]


def _stand_in(shot, f, size, cast_ids, plan=None):
    """The mannequins (cast_ids, None = all) as a premultiplied picture the size of the frame, or None when nothing shows: the grey
    guide mannequins, or (plan: the lit plan of the frame) lit ones, hidden by the blocks in front of them."""
    img = guide.render_lit(shot, f, size, cast_ids=cast_ids, scene=False) if plan is not None else guide.render_mannequins(shot, f, size, cast_ids)
    return _premultiplied(img) if img.getbbox() else None


def _standing(store, shot, layer, f, cache, candidates=False) -> bool:
    """Whether a cast member's cel layer shows its mannequin at frame f in the animatic: nothing is drawn for it yet, or the drawing
    that holds is too far from the pose (_stale). Same rule as _source's."""
    frames, _ = _drawings(store, shot.get("id"), layer["id"], cache)
    cand = _candidates(store, shot, layer["id"], cache) if candidates else None
    if cand:
        frames = sorted(set(frames) | set(cand))
    shown = timing.exposure(frames, f, layer.get("cycle"))
    return shown is None or (shown != f and _stale(shot, layer, shown, f, cache))


def lit_plan(store, shot, f, cache=None, candidates=False, look=None):
    """How an animatic frame is lit, or None when it is grey (docs/design.md "Lit look"): the shot has a look or lights, or the call
    (look="lit") or the setting animatic_look asks for it. {standing: the cast ids whose cel layer shows a mannequin, unified: the
    layout stand-in is one lit picture that holds them all (every cast member in view is a mannequin, no layer of theirs is
    moved, faded or blended, and a background without a picture carries it): otherwise each mannequin is a lit layer of its own}."""
    setting = ((store.get("settings", "studio") if store is not None else None) or {}).get("animatic_look")
    if not lit.is_lit(shot, look, setting):
        return None
    layers = [l for l in shot.get("layers") or [] if l.get("visible", True)]
    cels = [l for l in layers if l.get("kind") == "cel" and l.get("cast_id") and l.get("part") not in FACE_PARTS]
    stand = [l for l in cels if _standing(store, shot, l, f, cache, candidates)]
    painted = any(l.get("kind") == "background" and l.get("blob") for l in layers)
    carriers = [l for l in layers if l.get("kind") == "background" and not l.get("blob")]

    def plain(l, parallax):   # a layer the lit picture can stand in for: where it is, as strong as it is, like the layer that carries it
        p = _props(l, f)   # (and nothing done to its pixels alone: no shake, flash, blur, glow or smear)
        return all(abs(p[k] - PROP_DEFAULT[k]) < 1e-9 for k in PROP_DEFAULT) and not l.get("effects") \
            and not (l.get("blur") or l.get("glow") or l.get("motion_blur")) \
            and (l.get("blend") or "normal") == "normal" and float(l.get("opacity", 1.0)) == 1.0 and l.get("parallax", 1.0) == parallax
    unified = bool(carriers) and not painted and len(stand) == len(cels) and all(plain(l, carriers[0].get("parallax", 1.0)) for l in stand)
    return {"standing": {l["cast_id"] for l in stand}, "unified": unified}


def _frame_sized(shot, scale):
    """Render size for a full-frame helper picture at the output resolution."""
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    return max(8, round(W * min(scale, 1.0))), max(8, round(H * min(scale, 1.0)))


STALE_POSE = 0.12  # pose error (fraction of figure height) beyond which a held drawing no longer stands for the rig


STALE_JOINTS = ("head", "l_wrist", "r_wrist", "l_elbow", "r_elbow", "l_knee", "r_knee", "l_ankle", "r_ankle")


def _stale(shot, layer, shown, f, cache) -> bool:
    """Whether the drawing made for frame `shown` is too far from the rig's pose at f to show (animatic only): the
    largest screen distance between a joint at `shown` (carried to f when the layer carries) and the same joint at f,
    over the height those joints span at f, exceeds STALE_POSE. Same as web/js/compositor-plate.js isStale."""
    member = next((c for c in shot.get("cast") or [] if c["id"] == layer["cast_id"]), None)
    if not member:
        return False
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))

    def joints(t):
        cam = rig.camera_at(shot, t)
        w = rig.solve(rig.evaluate(member.get("keys") or [], t), member.get("body"))
        out = {}
        for j in STALE_JOINTS:
            x, y, z = rig.project(cam, w[j]["pos"], W, H)
            if x is not None:
                out[j] = (x, y)
        return out

    a, b = joints(shown), joints(f)
    if len(b) < 2:
        return False
    C = carry_matrix(shot, member, shown, f) if layer.get("carry") else None
    ys = [p[1] for p in b.values()]
    h = max(1.0, max(ys) - min(ys))
    err = 0.0
    for j, (x, y) in a.items():
        if j not in b:
            continue
        if C is not None:
            x, y = C[0][0] * x + C[0][1] * y + C[0][2], C[1][0] * x + C[1][1] * y + C[1][2]
        err = max(err, math.hypot(x - b[j][0], y - b[j][1]) / h)
    return err > STALE_POSE


def _source(store, shot, layer, f, mode, scale, cache, candidates=False, marks=None, lit=None):
    """What a layer shows at frame f: (premultiplied image, nominal width, nominal height, (ox, oy, sx, sy)) or None.
    lit: the frame's lit plan (lit_plan), None for the grey animatic.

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
        cand = _candidates(store, shot, layer["id"], cache) if candidates else None
        if cand:   # drawings awaiting review stand where they will once approved: they take the frames they are for, and hold like any
            frames = sorted(set(frames) | set(cand))
            blobs = {**blobs, **{n: (b, p) for n, (b, p, _j, _f) in cand.items()}}
        shown = timing.exposure(frames, f, layer.get("cycle"))
        if layer.get("part") in FACE_PARTS and layer.get("cast_id"):   # eyes or mouth cut from the head (never a stand-in)
            member = next((c for c in shot.get("cast") or [] if c["id"] == layer["cast_id"]), None)
            if member is None or shown is None:
                return None                      # nothing drawn
            base = faces.base_layer(shot, layer)
            bframes, bblobs = _drawings(store, shot.get("id"), base["id"], cache) if base is not None else ([], {})
            bcand = _candidates(store, shot, base["id"], cache) if candidates and base is not None else None
            if bcand:   # (a head drawing waiting for review shows where it will, and the parts are cut from the one that shows)
                bframes = sorted(set(bframes) | set(bcand))
                bblobs = {**bblobs, **{n: (b, p) for n, (b, p, _j, _f) in bcand.items()}}
            face = (cand[shown][3] if cand and shown in cand and cand[shown][3] else
                    _face_notes(store, shot.get("id"), layer["id"], cache).get(shown)) or {}
            if cand and shown in cand and marks is not None:
                marks[layer["id"]] = cand[shown][2]
            glued = face_stand(shot, member, layer, base, bframes, face.get("on") if face.get("cut") else None, f, animatic, cache)
            if glued is None:
                return None                      # not on the drawing it was cut from, or the face is turned away from the lens
            blob, own = blobs[shown]
            rect = bblobs[glued[0]][1] or own    # its picture is in the pixels of the base drawing, and goes where that drawing goes
            img = _blob_image(store, blob)
            src = placed(img, rect) if rect else plain(img)
            if src and rect:                     # carried as the base drawing is, and cut to its outline
                src = (*src, glued[1], glued[2])
            return src
        if shown is not None and animatic and shown != f and layer.get("cast_id") and \
                _stale(shot, layer, shown, f, cache):
            # A drawing held far from the rig's pose (its in-betweens are still being drawn) would only be warped by
            # carry into nonsense: the animatic shows the moving mannequin there instead.
            if lit and lit["unified"]:
                return None   # (it is in the lit picture the layout stands in with)
            return placed(_stand_in(shot, f, _frame_sized(shot, scale), [layer["cast_id"]], lit), None)
        if shown is not None:
            blob, rect = blobs[shown]
            if cand and shown in cand and marks is not None:
                marks[layer["id"]] = cand[shown][2]
            img = _blob_image(store, blob)
            src = placed(img, rect) if rect else plain(img)
            if src and rect and layer.get("carry") and shown != f and layer.get("cast_id"):
                member = next((c for c in shot.get("cast") or [] if c["id"] == layer["cast_id"]), None)
                carry = carry_matrix(shot, member, shown, f) if member else None
                if carry is not None:
                    src = (*src, carry)
            return src
        if animatic and layer.get("cast_id"):
            if lit and lit["unified"]:
                return None
            return placed(_stand_in(shot, f, _frame_sized(shot, scale), [layer["cast_id"]], lit), None)
        return None
    if kind == "guide" and not animatic:
        return None
    if layer.get("matte"):
        ow, oh = _frame_sized(shot, scale)
        return placed(matte_image(store, shot, layer, f, ow, oh), None)
    blob = layer.get("blob")
    img = _blob_image(store, blob) if blob and store.has_blob(blob) else None
    if img is not None and layer.get("projection"):
        ow, oh = _frame_sized(shot, scale)
        return placed(mapped_image(shot, layer, img, f, ow, oh), None)
    if img is not None:
        return placed(img, layer["placement"]) if layer.get("placement") else plain(img)
    if animatic:
        if kind == "background":  # the layout stands in only while no background layer has a picture
            if any(l.get("kind") == "background" and l.get("blob") and l.get("visible", True)
                   for l in shot.get("layers") or []):
                return None
            return placed(_layout_image(shot, f, _frame_sized(shot, scale), lit), None)
        if kind == "guide":
            if lit and lit["unified"]:
                return None
            return placed(_stand_in(shot, f, _frame_sized(shot, scale), None, lit), None)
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


def effect_layer(shot, layer):
    """The layer whose blur and motion blur a layer takes: a mouth or eyes cel those of the drawing it is cut from (its base layer, the
    head's else the whole figure's), so a face is never sharper than the head it is on; any other layer its own."""
    if layer.get("part") in FACE_PARTS and layer.get("cast_id"):
        base = faces.base_layer(shot, layer)
        if base is not None:
            return base
    return layer


def _effects(shot, layer, f, x, y, px, ow, oh, img=None, m=None):
    """A layer's blur and glow at frame f (fx.py) on its picture where it landed (premultiplied px, top-left at x, y of an ow x oh
    output): ((x, y, px), light, strength). img and m: the still picture the layer shows and the matrix it went through, when the answer
    may be kept for the next frame (the same picture through the same matrix: a layer that holds still)."""
    k = ow / float(shot.get("width", 1920))   # (blur and radius are frame pixels)
    blur = fx.blur_at(effect_layer(shot, layer), f) * k
    glow = fx.glow_at(layer, f)
    if glow:
        glow = {**glow, "radius": glow["radius"] * k}
    if blur < fx.BLUR_MIN and not glow:
        return (x, y, px), None, 0.0
    blob = img.info.get("animator.blob") if img is not None else None
    key = ("fx", blob, tuple(np.round(m.ravel(), 6)), ow, oh, round(blur, 4),
           (round(glow["threshold"], 6), round(glow["radius"], 4), glow["tint"]) if glow else None) if blob and m is not None else None
    (x, y, px), light = fx.apply(x, y, px, ow, oh, blur, glow, key)
    return (x, y, px), light, (glow["strength"] if glow else 0.0)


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


def _clipped(px: np.ndarray, x: int, y: int, base) -> np.ndarray:
    """A premultiplied RGBA piece placed at (x, y), multiplied by the alpha of the piece `base` (x, y, premultiplied image) of the same
    output, or by nothing where that piece is not: a face part never paints outside the outline of the drawing it is laid on."""
    h, w = px.shape[:2]
    a = np.zeros((h, w), np.float32)
    if base is not None:
        bx, by, im = base
        alpha = np.asarray(im)[..., 3]
        x0, y0, x1, y1 = max(x, bx), max(y, by), min(x + w, bx + alpha.shape[1]), min(y + h, by + alpha.shape[0])
        if x1 > x0 and y1 > y0:
            a[y0 - y:y1 - y, x0 - x:x1 - x] = alpha[y0 - by:y1 - by, x0 - bx:x1 - bx]
    return np.rint(px.astype(np.float32) * (a[..., None] * (1 / 255))).astype(np.uint8)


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


def plate_order(layers: list, f: float, shot: dict | None = None) -> list:
    """Layers in drawing order: within the run of background layers at the bottom, camera-mapped plates painted for
    frame f (projection.cover contains f) are drawn after (over) the others, so the plate made for this moment wins
    where neighboring plates overlap. With shot["depth_sort"], the cast's cel layers and the set pieces' cut-out layers
    are re-stacked every frame by their distance from the staging camera (depth_keys). Everything else keeps its
    order."""
    n = 0
    while n < len(layers) and layers[n].get("kind") == "background":
        n += 1

    def now(layer):
        cover = (layer.get("projection") or {}).get("cover")
        return 1 if cover and cover[0] <= f <= cover[1] else 0

    out = sorted(layers[:n], key=now) + list(layers[n:])
    if shot and shot.get("depth_sort"):
        keys = depth_keys(shot, f)
        slots = [i for i, l in enumerate(out) if l.get("id") in keys]
        movers = sorted((out[i] for i in slots), key=lambda l: (-keys[l["id"]][0], keys[l["id"]][1]))
        for i, l in zip(slots, movers):
            out[i] = l
    return out


def depth_keys(shot: dict, f: float) -> dict:
    """{layer id: (camera depth, tie order)} for depth sorting: a cast member's cel layer by its pelvis depth less
    0.25 m (someone on a stool or at a counter goes in front of it), its head, eyes and mouth right after its body in that order, a set piece's
    cut-out by the camera depth of its block's nearest corner."""
    cam = rig.camera_at(shot, f)
    _r, _u, fw = rig.camera_basis(cam)

    def depth(p):
        return sum((p[i] - cam["pos"][i]) * fw[i] for i in range(3))

    cast = {c["id"]: c for c in shot.get("cast") or []}
    objs = {o["id"]: o for o in rig.objects_at(shot, f)}
    out = {}
    for l in shot.get("layers") or []:
        if l.get("kind") == "cel" and l.get("cast_id") in cast:
            m = cast[l["cast_id"]]
            w = rig.solve(rig.evaluate(m.get("keys") or [], f), m.get("body"))
            out[l["id"]] = (depth(w["pelvis"]["pos"]) - 0.25, rig.PART_ORDER.index(l["part"]) if l.get("part") in rig.PART_ORDER
                            and l["part"] != "body" else 0)   # a head after its body, the eyes after the head, the mouth last
        elif l.get("kind") == "image" and l.get("object_id") in objs:
            o = objs[l["object_id"]]
            sx, sy, sz = o["size"]
            R = rig.block_matrix(o)   # (only turned about the vertical unless the block moves and tilts)
            corners = [[o["pos"][i] + sum(R[i][k] * c for k, c in enumerate((dx, dy, dz))) for i in range(3)]
                       for dx in (-sx / 2, sx / 2) for dy in (0, sy) for dz in (-sz / 2, sz / 2)]
            out[l["id"]] = (min(depth(c) for c in corners), 0)
    return out


def frame_matrix(shot: dict, layer: dict, f: float, size=None) -> np.ndarray:
    """3x3 taking shot-frame pixels to composition pixels (of `size`, default the shot's) for a layer at frame f: the layer's
    shake, the 2D camera move with its parallax and the layer's own transform, as render_frame composes them for a
    picture generated for a window of the frame (the carry of a held drawing comes after it, see carry_matrix). A point
    the staging camera projects (rig.project) lands where the layer would draw it."""
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    ow, oh = (int(size[0]), int(size[1])) if size else (W, H)
    cam = timing.keyed((shot.get("camera") or {}).get("keys") or [], f, CAMERA2D_PROPS, CAMERA_DEFAULT)
    dx, dy = _shake(layer, f, float(shot.get("fps") or 24))
    return _S(ow / W, oh / H) @ _T(dx, dy) @ _camera_matrix(cam, layer.get("parallax", 1.0), W, H) \
        @ _layer_matrix(layer, _props(layer, f), W, H, W, H, "none")


def _place(store, shot: dict, layer: dict, f: float, mode: str, ow: int, oh: int, cam: dict, cache, given=None, props=None,
           candidates: bool = False, marks: dict | None = None, lit=None, pad: int = 0):
    """Where a layer's picture lands in a render of ow x oh at frame f: ((x, y, premultiplied piece), m, picture, clip), m taking
    the picture's pixels to the output's, clip the base layer a face part is cut to (else None); None when the layer shows
    nothing there. `given` is a picture to place instead of
    the layer's own (render_frame's rig overlay). candidates and marks: see _source. pad: see _put."""
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    src = given or _source(store, shot, layer, f, mode, ow / W, cache, candidates, marks, lit)
    if src is None:
        return None
    return _put(shot, layer, f, src, ow, oh, cam, props, pad)


def _parts(layer, src):
    """A _source answer as (picture, nominal w, h, (ox, oy, sx, sy), fit, carry, clip, on the frame): on the frame is a picture the
    layer holds as a full-frame one (a piece at its window, a stand-in), not an image placed by its own size and the layer's fit."""
    img, nw, nh, crop, *placed = src
    fit = placed[0] if placed else "none" if layer.get("kind") == "vector" else layer.get("fit") or "cover"
    carry = placed[1] if len(placed) > 1 else np.eye(3)  # a held drawing carried along with the rig
    clip = placed[2] if len(placed) > 2 else None   # a face part: the base layer whose outline it is cut to
    return img, nw, nh, crop, fit, carry, clip, bool(placed)


def _view(shot, layer, t, ow, oh, nw, nh, fit, cam=None, props=None):
    """Nominal picture pixels -> output pixels for a layer at time t (any fraction of a frame): its shake, the 2D camera move with its
    parallax and its own transform. cam and props: the 2D camera and the layer's values at t, when the caller has them."""
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    cam = cam or timing.keyed((shot.get("camera") or {}).get("keys") or [], t, CAMERA2D_PROPS, CAMERA_DEFAULT)
    dx, dy = _shake(layer, t, float(shot.get("fps") or 24))
    return _S(ow / W, oh / H) @ _T(dx, dy) @ _camera_matrix(cam, layer.get("parallax", 1.0), W, H) \
        @ _layer_matrix(layer, props or _props(layer, t), W, H, nw, nh, fit)


def _put(shot, layer, f, src, ow, oh, cam, props=None, pad: int = 0):
    """_place for a picture already had (`src`, a _source answer). pad: room of that many output pixels around the output (the
    piece's position is then in an output pad pixels bigger on every side), for a smear to draw from what is just outside it."""
    img, nw, nh, (ox, oy, sx, sy), fit, carry, clip, _frame = _parts(layer, src)
    m = _view(shot, layer, f, ow, oh, nw, nh, fit, cam, props) @ carry @ _T(ox, oy) @ _S(sx, sy)  # image pixels -> output pixels
    if not np.isfinite(m).all() or abs(np.linalg.det(m)) < 1e-12:
        return None  # collapsed or broken placement: nothing to draw
    try:
        piece = _warp(img, _T(pad, pad) @ m if pad else m, ow + 2 * pad, oh + 2 * pad)
    except (ArithmeticError, ValueError):  # a placement too extreme to sample (e.g. numerically singular)
        return None
    return None if piece is None else (piece, m, img, clip)


SMEAR_MAX = 16   # samples of a shutter, at most (as for a mapped plate's)


def smear_plan(shot, layer, f, src):
    """A layer's motion blur at frame f (docs/design.md "Effects"): {times, deltas, pad} or None when it has none or nothing moves.
    The shutter is the motion_blur of effect_layer (frames, centred on f); the layer's picture (`src`, as _source gives it) is where
    the layer puts it at each time t: its shake, the 2D camera and its own transform at t, and for a character's cel showing a drawing
    or its stand-in the move of the rig's torso through the staging camera from f to t (carry_matrix). deltas: 3x3 shot-frame pixels,
    where the picture is at each time from where it is at f. pad: how far (frame pixels) a time reaches outside the frame for what it shows."""
    shutter = max(0.0, float(effect_layer(shot, layer).get("motion_blur") or 0))
    if shutter <= 0:
        return None
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    img, nw, nh, (ox, oy, sx, sy), fit, carry, _clip, on_frame = _parts(layer, src)
    member = next((c for c in shot.get("cast") or [] if c["id"] == layer.get("cast_id")), None) \
        if layer.get("kind") == "cel" and on_frame else None

    def at(t):   # nominal picture pixels -> frame pixels at time t
        M = _view(shot, layer, t, W, H, nw, nh, fit)
        if member is not None and t != f:
            R = carry_matrix(shot, member, f, t)
            if R is not None:
                M = M @ R
        return M @ carry

    box = (0.0, 0.0, float(nw), float(nh)) if layer.get("kind") == "vector" else \
        (ox, oy, ox + sx * img.width, oy + sy * img.height)
    pts = np.array([[box[0], box[2], box[2], box[0], (box[0] + box[2]) / 2],
                    [box[1], box[1], box[3], box[3], (box[1] + box[3]) / 2], [1, 1, 1, 1, 1]], float)
    a, b = f - shutter / 2, f + shutter / 2
    Ma, Mf, Mb = at(a), at(f), at(b)
    qa, qf, qb = Ma @ pts, Mf @ pts, Mb @ pts
    moved = float(np.max(np.hypot(*(qf - qa)[:2]) + np.hypot(*(qb - qf)[:2])))
    if not moved >= 1:
        return None
    n = int(min(SMEAR_MAX, max(2, math.ceil(moved / 4))))
    try:
        back = np.linalg.inv(Mf)
    except np.linalg.LinAlgError:
        return None
    times = [a + (b - a) * i / (n - 1) for i in range(n)]
    deltas = [at(t) @ back for t in times]
    corners = np.array([[0, W, W, 0], [0, 0, H, H], [1, 1, 1, 1]], float)
    pad = 0.0
    for D in deltas:
        try:
            q = np.linalg.inv(D) @ corners
        except np.linalg.LinAlgError:
            continue
        pad = max(pad, float(np.max(np.hypot(q[0] - corners[0], q[1] - corners[1]))))
    return {"times": times, "deltas": deltas, "pad": pad}


def _smeared(x, y, px, deltas, ow, oh):
    """The mean of a placed picture (premultiplied px, its top-left at (x, y) of an ow x oh output, which may be outside it) moved by
    each of `deltas` (3x3, output pixels): what the shutter saw, as (x, y, px) in the output; None when none of it lands there."""
    img = Image.fromarray(np.ascontiguousarray(px), "RGBa")
    pieces = []
    for D in deltas:
        try:
            got = _warp(img, D @ _T(x, y), ow, oh)
        except (ArithmeticError, ValueError):
            got = None
        if got is not None:
            pieces.append(got)
    if not pieces:
        return None
    x0, y0 = min(p[0] for p in pieces), min(p[1] for p in pieces)
    x1, y1 = max(p[0] + p[2].width for p in pieces), max(p[1] + p[2].height for p in pieces)
    acc = np.zeros((y1 - y0, x1 - x0, 4), np.float32)
    for px_, py_, im in pieces:
        acc[py_ - y0:py_ - y0 + im.height, px_ - x0:px_ - x0 + im.width] += np.asarray(im, np.float32)
    acc *= np.float32(1.0 / len(deltas))
    acc += 0.5
    return x0, y0, np.clip(acc, 0, 255).astype(np.uint8)


def layer_rgba(store, shot: dict, layer: dict, f: float, size=None, mode: str = "final", cache: dict | None = None):
    """One layer alone, placed exactly as render_frame places it at frame f (exposure, cycles, carry, the layer's transform,
    the camera move, shake): (RGBA picture of `size`, transparent where the layer draws nothing, m) with m taking the layer's
    own picture (the drawing's pixels) to the output's, or None when the layer shows nothing at f."""
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    ow, oh = (int(size[0]), int(size[1])) if size else (W, H)
    cam = timing.keyed((shot.get("camera") or {}).get("keys") or [], f, CAMERA2D_PROPS, CAMERA_DEFAULT)
    placed = _place(store, shot, layer, f, mode, ow, oh, cam, cache)
    if placed is None:
        return None
    (x, y, im), m, _img, clip = placed
    if clip is not None:   # a face part, cut to the outline of the drawing it is laid on (as render_frame does)
        base = _place(store, shot, clip, f, mode, ow, oh, cam, cache)
        if base is not None:
            im = Image.fromarray(_clipped(np.asarray(im), x, y, base[0]), "RGBa")
    out = Image.new("RGBa", (ow, oh))
    out.paste(im, (x, y))
    return out.convert("RGBA"), m


def render_frame(store, shot: dict, f: float, mode: str = "animatic", size=None, cache: dict | None = None,
                 rig: float = 0.0, trace: list | None = None, candidates: bool = False, look: str | None = None) -> Image.Image:
    """Composite frame f of a shot (RGB) at the shot's size or `size` (width, height).

    cache: optional dict reused across the frames of one render (the export passes one); decoded images
    are cached process-wide regardless. rig: opacity (0..1) of the animated mannequins drawn over every visible
    cel layer at this exact frame, following that layer's transform and camera move, so the rig moves on every
    frame even while drawings are held. candidates: show the drawings and background plates awaiting review in place of what their
    layers would show (drawings at their frames, with their windows, holds and carry; a plate with its window, or re-projected when it is
    camera-mapped, on its layer), each outlined and marked "IN REVIEW"; a preview aid for judging a picture in context. Exports never
    pass it, so a finished render never holds an unapproved picture. look: "lit" or "plain" for the animatic's stand-ins (None: the
    studio's setting animatic_look, whose default lights a shot that has a look or lights).
    """
    if mode not in ("animatic", "final"):
        raise ValueError("mode must be 'animatic' or 'final'")
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    ow, oh = (int(size[0]), int(size[1])) if size else (W, H)
    if not (8 <= ow <= 8192 and 8 <= oh <= 8192):
        raise ValueError("frame size must be between 8 and 8192 pixels each way")
    if candidates:   # plates waiting for review stand on their layers as approving them would put them (and holdouts of them show them)
        shot = with_plates(shot, plate_candidates(store, shot, cache))
    cam = timing.keyed((shot.get("camera") or {}).get("keys") or [], f, CAMERA2D_PROPS, CAMERA_DEFAULT)
    out = np.zeros((oh, ow, 3), np.float32)
    layers = [(layer, None) for layer in plate_order(shot.get("layers") or [], f, shot)]
    plan = lit_plan(store, shot, f, cache, candidates, look) if mode == "animatic" else None   # (None: grey stand-ins)
    marks, outlines = {}, []   # layer id -> the job of the candidate it shows; where those candidates landed (candidates=True)
    if rig > 0:  # the rig overlay: each cast member's mannequin, on top, through its cel layer's placement
        for layer in shot.get("layers") or []:
            if layer.get("kind") == "cel" and layer.get("cast_id") and layer.get("visible", True) \
                    and layer.get("part") not in FACE_PARTS:   # (a mouth or eyes cel has no mannequin of its own)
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
        src = given or _source(store, shot, layer, f, mode, ow / W, cache, candidates, marks, plan)
        if src is None:
            continue
        smear = smear_plan(shot, layer, f, src) if given is None else None   # motion blur: where the picture is over the shutter
        pad = min(max(ow, oh), int(math.ceil(smear["pad"] * ow / W)) + 2) if smear else 0
        placed = _put(shot, layer, f, src, ow, oh, cam, props, pad)
        if placed is None:
            continue
        (x, y, im), m, img, clip = placed
        if candidates and (layer["id"] in marks or layer.get("candidate")) and given is None:
            outlines.append((m, img))
        pixels = np.asarray(im)
        if clip is not None:   # a face part: cut to the outline of the base drawing it is laid on
            base = _place(store, shot, clip, f, mode, ow, oh, cam, cache, None, None, candidates, None, plan, pad)
            if base is not None:
                pixels = _clipped(pixels, x, y, base[0])
        if smear:   # the picture, from the room around the output, moved to where it is at each time of the shutter, averaged
            S, Si = _S(ow / W, oh / H), _S(W / ow, H / oh)
            got = _smeared(x - pad, y - pad, pixels, [S @ D @ Si for D in smear["deltas"]], ow, oh)
            if got is None:
                continue
            x, y, pixels = got
        light = None
        if given is None:   # blur and glow (fx.py), on the picture where it landed
            still = None if clip is not None or smear else img
            (x, y, pixels), light, strength = _effects(shot, layer, f, x, y, pixels, ow, oh, still, m)
        h, w = pixels.shape[:2]
        if trace is not None and given is None:  # where each layer landed: the corners of its picture and its pixels
            corners = [m @ np.array([cx, cy, 1.0]) for cx, cy in ((0, 0), (img.width, 0), (img.width, img.height),
                                                                    (0, img.height))]
            trace.append({"layer": layer, "quad": [(c[0] / c[2], c[1] / c[2]) for c in corners],
                          "box": (x, y, x + w, y + h), "opacity": opacity, "clip": (clip or {}).get("id"),
                          "smear": {"times": smear["times"], "deltas": [D.tolist() for D in smear["deltas"]]} if smear else None})
        _blend(out[y:y + h, x:x + w], pixels, opacity, layer.get("blend") or "normal", _flashes(layer, f))
        if light is not None:   # the glow: light added over the layer
            fx.add_light(out, light, strength, opacity)
    k = _fade(shot, f)
    if k < 1:
        out *= k
    out += 0.5
    np.clip(out, 0, 255, out=out)
    frame = Image.fromarray(out.astype(np.uint8), "RGB")
    if outlines:
        _mark_candidates(frame, outlines)
    return frame


def _mark_candidates(frame: Image.Image, outlines: list):
    """Outline each drawing awaiting review where it landed (its pixels' box through the matrix that placed it) and label it, so a
    picture of the shot says which part of it is not approved yet."""
    d = ImageDraw.Draw(frame)
    w = max(1, round(frame.width / 640))
    try:
        font = ImageFont.load_default(size=max(11, round(frame.width / 90)))
    except (OSError, TypeError):
        font = ImageFont.load_default()
    W, H = frame.size
    for m, img in outlines:
        box = img.getchannel(3).getbbox()
        if not box:
            continue
        pts = [tuple(m @ np.array([cx, cy, 1.0]))[:2] for cx, cy in ((box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3]))]
        pts = [(min(max(px_, w / 2), W - 1 - w / 2), min(max(py_, w / 2), H - 1 - w / 2)) for px_, py_ in pts]   # (a plate past the frame: its edge)
        d.line(pts + [pts[0]], fill=(255, 190, 40), width=w)
        tw = d.textlength("IN REVIEW", font=font)
        th = font.size if hasattr(font, "size") else 11
        x, y = min(max(0, min(p[0] for p in pts)), W - tw - 8), min(p[1] for p in pts)
        y = y - th - 4 if y - th - 4 >= 0 else y + w   # above the outline, or inside it at the top of the frame
        d.rectangle([x, y, x + tw + 8, y + th + 4], fill=(255, 190, 40))
        d.text((x + 4, y + 2), "IN REVIEW", fill=(30, 30, 30), font=font)


# Export -------------------------------------------------------------------------------------------
def _frames(store, shot, mode, size, workers, rig=0.0, look=None):
    """Rendered frames 0..duration-1 in order, a few rendered ahead on worker threads."""
    total, cache = int(shot["duration"]), {}
    if workers <= 1:
        for f in range(total):
            yield render_frame(store, shot, f, mode, size, cache, rig, look=look)
        return
    with ThreadPoolExecutor(workers) as pool:
        pending, nxt = deque(), 0
        try:
            while nxt < total or pending:
                while nxt < total and len(pending) < workers * 2:
                    pending.append(pool.submit(render_frame, store, shot, nxt, mode, size, cache, rig, None, False, look))
                    nxt += 1
                yield pending.popleft().result()
        finally:
            for fut in pending:
                fut.cancel()


def _ffmpeg_tail(log) -> str:
    log.seek(0)
    lines = log.read().decode("utf-8", "replace").strip().splitlines()
    return "\n".join(lines[-8:]) or "no output"


def _export_mp4(store, shot, tmp: Path, mode, progress, workers, rig=0.0, look=None):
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
            for i, img in enumerate(_frames(store, shot, mode, size if size != (W, H) else None, workers, rig, look), 1):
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


def _export_png(store, shot, tmp: Path, mode, progress, workers, rig=0.0, look=None):
    total = int(shot["duration"])
    meta = {"fps": shot.get("fps") or 24, "duration": total, "width": int(shot["width"]), "height": int(shot["height"])}
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as zf:
        for i, img in enumerate(_frames(store, shot, mode, None, workers, rig, look)):
            buf = io.BytesIO()
            img.save(buf, "PNG")
            zf.writestr(f"frame_{i:04d}.png", buf.getvalue())
            if progress:
                progress(i + 1, total)
        zf.writestr("timing.json", json.dumps(meta, indent=2), compress_type=zipfile.ZIP_DEFLATED)


def _add_sound(store, shots: list, total: float, video: Path) -> dict:
    """Mix the approved takes of `shots` ([(resolved shot, offset seconds)]) into a finished mp4 in place: the picture is
    copied, the sound is every cue's slice delayed to its start, set to its level and faded, summed without
    normalizing and encoded as AAC (animator/audio.py `mix_graph`). Returns {tracks, skipped}: the cues mixed and
    those left out, with why."""
    from . import audio as sound

    tracks, skipped = sound.mix_tracks(store, shots, total)
    if not tracks:
        return {"tracks": 0, "skipped": skipped}
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ExportError("ffmpeg was not found; install it to export mp4 video")
    mixed = video.with_name(video.name + ".sound")
    with tempfile.TemporaryFile() as log:
        code = subprocess.run(sound.mux(ffmpeg, video, tracks, total, mixed), stdout=subprocess.DEVNULL, stderr=log).returncode
        if code != 0:
            mixed.unlink(missing_ok=True)
            raise ExportError(f"ffmpeg failed mixing the sound (exit {code}): {_ffmpeg_tail(log)}")
    os.replace(mixed, video)
    return {"tracks": len(tracks), "skipped": skipped}


def export(store, shot: dict, out_path, fmt: str = "mp4", mode: str = "final", progress=None, rig: float = 0.0,
           sound: bool = True, look: str | None = None) -> Path:
    """Render frames 0..duration-1 of a shot to `out_path`.

    fmt "mp4": H.264 yuv420p through ffmpeg (frames are piped as raw RGB), with the shot's approved sound mixed in
    (sound=False leaves it out; a shot with no approved takes has no audio stream at all). fmt "png": a zip of
    frame_0000.png... plus timing.json {fps, duration, width, height}. progress(done, total) is called
    after every frame. Raises ExportError when ffmpeg is missing or fails. look: "lit" or "plain" for an animatic's stand-ins (see
    render_frame).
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
        (_export_mp4 if fmt == "mp4" else _export_png)(store, shot, tmp, mode, progress, workers, rig, look)
        if fmt == "mp4" and sound and shot.get("audio"):
            _add_sound(store, [(shot, 0.0)], int(shot["duration"]) / float(shot.get("fps") or 24), tmp)
        os.replace(tmp, out_path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return out_path


def export_project(store, project: dict, out_path, mode: str = "final", progress=None, look: str | None = None) -> Path:
    """Render every shot of a project in order and join them into one H.264 mp4 (the episode cut).

    Shots are conformed to the project's size and frame rate. progress(done, total) counts frames
    across all shots.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ExportError("ffmpeg was not found; install it to export mp4 video")
    from . import scenes
    shots = [s for s in (scenes.resolve(store, store.get("shots", i)) for i in project.get("shots", []))
             if s and int(s.get("duration") or 0) > 0]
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

            export(store, shot, part, "mp4", mode, step, sound=False, look=look)  # the sound is mixed once, over the joined picture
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
        if any(s.get("audio") for s in shots):  # each shot's slice of its sound, at its place in the cut
            at, placed = 0.0, []
            for s in shots:
                placed.append((s, at))
                at += int(s["duration"]) / float(s.get("fps") or 24)
            try:
                _add_sound(store, placed, at, tmp)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
        os.replace(tmp, out_path)
    return out_path
