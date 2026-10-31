"""Pose guide, layout guide and mannequin stand-ins drawn from the 3D staging camera.

Follows docs/design.md ("Pose guide image" and "Mannequin look"; the mannequin looks like web/js/rig3d.js). The floor
and layout blocks are drawn with Pillow on a 2x/3x supersampled canvas that is box-filtered down. The floor tone and
grid fade are vectorized with numpy. The mannequin (octahedral bones, head ellipsoid) is a triangle mesh rasterized by
`guide_mesh` into a z-buffer at the same supersampled resolution. Projection is a vectorizable copy of `rig.project`.

Public API:
  render_pose_guide(shot, f, size, cast_ids, onion, others) -> RGB   image sent to the image model
  render_layout(shot, f, size)                              -> RGB   floor grid and layout blocks only
  render_mannequins(shot, f, size, cast_ids)                -> RGBA  figures on transparency
"""

import functools
import math

import numpy as np
from PIL import Image, ImageColor, ImageDraw

from . import framing, guide_mesh, rig

BG = (242, 241, 238)
FLOOR_FAR = (228, 227, 223)
GRID = (150, 152, 158)
BLOCK_COLOR = (154, 160, 166)
LIGHT = (-0.406, 0.767, 0.496)  # toward the light: upper left, in front
GHOST_ALPHA = 0.30
NEAR = guide_mesh.NEAR
COLORS, GHOST_GRAY, FACE, NOSE = (guide_mesh.COLORS, guide_mesh.GHOST_GRAY, guide_mesh.FACE,
                                  guide_mesh.NOSE)  # the mannequin palette (see guide_mesh)


def _mv(m, v):
    return (m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
            m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
            m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _rgb(value, default):
    try:
        return ImageColor.getrgb(str(value))[:3]
    except ValueError:
        return default


def _mul(color, k):
    return tuple(max(0, min(255, int(c * k + 0.5))) for c in color)


class _Cam:
    """The staging camera for one render; `project` is `rig.project` for one point."""

    def __init__(self, cam: dict, w: int, h: int, frame=None, window=None):
        """frame: the shot frame (W, H) the camera's field of view describes; window: the [x, y, w, h] part of it
        (in frame pixels) this w x h image shows. Without a window the image covers the frame plus overscan."""
        self.pos = tuple(float(c) for c in cam["pos"])
        self.right, self.up, self.fwd = rig.camera_basis(cam)
        half = math.tan(math.radians(cam.get("fov", 35)) / 2)
        if frame is None:
            self.focal = (h / 2) / half
            self.cx, self.cy = w / 2, h / 2
            return
        FW, FH = frame
        win = window or framing.frame_window(FW, FH, (w, h))
        k = w / win[2]
        self.focal = (FH / 2) / half * k
        self.cx, self.cy = (FW / 2 - win[0]) * k, (FH / 2 - win[1]) * k

    def to_cam(self, p):
        d = (p[0] - self.pos[0], p[1] - self.pos[1], p[2] - self.pos[2])
        return _dot(d, self.right), _dot(d, self.up), _dot(d, self.fwd)

    def screen(self, c):
        k = self.focal / c[2]
        return self.cx + c[0] * k, self.cy - c[1] * k

    def project(self, p):
        c = self.to_cam(p)
        return None if c[2] <= NEAR else (*self.screen(c), c[2])

    def polygon(self, pts):
        """Project a world polygon, clipped at the near plane. Returns screen points (maybe empty)."""
        cs = [self.to_cam(p) for p in pts]
        out = []
        for i, a in enumerate(cs):
            b = cs[(i + 1) % len(cs)]
            if a[2] > NEAR:
                out.append(a)
            if (a[2] > NEAR) != (b[2] > NEAR):
                t = (NEAR - a[2]) / (b[2] - a[2])
                out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, NEAR))
        return [self.screen(c) for c in out]

    def rays(self, px, py):
        """Unit world directions through 1x pixel positions (arrays)."""
        x, y = (px - self.cx) / self.focal, -(py - self.cy) / self.focal
        d = x[:, None] * np.array(self.right) + y[:, None] * np.array(self.up) + np.array(self.fwd)
        return d / np.linalg.norm(d, axis=1, keepdims=True)


class _Pen:
    """Draws in 1x pixel coordinates onto a supersampled image whose top-left is (ox, oy) supersampled px."""

    def __init__(self, image, ss, ox=0, oy=0):
        self.image, self.d, self.ss, self.ox, self.oy = image, ImageDraw.Draw(image), ss, ox, oy

    def _p(self, pts):
        return [(x * self.ss - self.ox, y * self.ss - self.oy) for x, y in pts]

    def poly(self, pts, fill, edge=None, width=0.0):
        if len(pts) < 3:
            return
        xy, w = self._p(pts), max(1, round(width * self.ss)) if edge else 1
        if w == 1:
            self.d.polygon(xy, fill=fill, outline=edge, width=1)
            return
        # Pillow keeps a wide outline inside its polygon with a mask the size of the whole picture, made anew for every
        # polygon: 15 s for the 1,600 blocks of an episode's set at 1080p. Drawn on the polygon's own box (the same pixels,
        # moved by whole pixels) it costs what the polygon covers; a polygon over an eighth of the picture or more is drawn
        # in place, where the mask costs less than copying the box out and back.
        W, H = self.image.size
        x0, y0 = max(0, math.floor(min(p[0] for p in xy)) - w - 2), max(0, math.floor(min(p[1] for p in xy)) - w - 2)
        x1, y1 = min(W, math.ceil(max(p[0] for p in xy)) + w + 3), min(H, math.ceil(max(p[1] for p in xy)) + w + 3)
        if x1 <= x0 or y1 <= y0:
            return
        if (x1 - x0) * (y1 - y0) * 8 >= W * H:
            self.d.polygon(xy, fill=fill, outline=edge, width=w)
            return
        part = self.image.crop((x0, y0, x1, y1))
        ImageDraw.Draw(part).polygon([(x - x0, y - y0) for x, y in xy], fill=fill, outline=edge, width=w)
        self.image.paste(part, (x0, y0))

    def line(self, pts, fill, width):
        if len(pts) >= 2:
            self.d.line(self._p(pts), fill=fill, width=max(1, round(width * self.ss)), joint="curve")

    def circle(self, c, r, fill):
        x, y = c[0] * self.ss - self.ox, c[1] * self.ss - self.oy
        r *= self.ss
        self.d.ellipse([x - r, y - r, x + r, y + r], fill=fill)


# Floor ---------------------------------------------------------------------------------------------
def _floor_image(cam: _Cam, w: int, h: int, ss: int) -> Image.Image:
    """Background with the floor darkening toward the horizon and the 0.5 m grid fading with distance."""
    img = np.empty((h, w, 3), np.uint8)
    img[:] = BG
    py = cam.pos[1]
    if py <= 0.02:
        return Image.fromarray(img)
    r, u, fw = cam.right, cam.up, cam.fwd
    ys = -(np.arange(h, dtype=np.float32) + 0.5 - cam.cy) / cam.focal
    eps = max((abs(r[1]) + abs(u[1])) / cam.focal, 1e-6)
    cover = np.clip(0.5 - (ys * u[1] + fw[1]) / eps, 0.0, 1.0)  # per row: 1 below the horizon, antialiased
    if abs(r[1]) > 1e-9:  # looking almost straight down: the floor fills the frame
        cover[:] = 1.0
    if not cover.any():
        return Image.fromarray(img)
    row0 = int(np.argmax(cover > 0))
    lw, lh = max(2, w // 4), max(2, h // 4)
    xl = ((np.arange(lw, dtype=np.float32) + 0.5) * (w / lw) - cam.cx) / cam.focal
    yl = -((np.arange(lh, dtype=np.float32) + 0.5) * (h / lh) - cam.cy) / cam.focal
    d = [xl[None, :] * r[i] + yl[:, None] * u[i] + fw[i] for i in range(3)]
    t = np.where(d[1] < -1e-4, py / np.maximum(-d[1], 1e-4), 1e4)
    dist = t * np.hypot(d[0], d[2])  # ground distance from the camera
    packed = np.zeros((lh, lw, 3), np.uint8)
    packed[..., 0] = np.clip((dist - 4.0) / 56.0, 0.0, 1.0) ** 0.8 * 255 + 0.5  # floor tone
    packed[..., 1] = np.clip(1.0 - (dist - 4.0) / 26.0, 0.0, 1.0) ** 1.3 * 255 + 0.5  # grid fade
    fields = np.asarray(Image.fromarray(packed).resize((w, h - row0), Image.BILINEAR,
                                                              box=(0, row0 * lh / h, lw, lh)), np.float32) / 255.0
    cov = cover[row0:, None]
    tone = fields[..., 0] * cov
    lines = _grid_mask(cam, w, h, ss, row0)
    wgt = lines * fields[..., 1] * cov * 0.9 if lines is not None else np.zeros_like(tone)
    tone *= 1 - wgt
    for c in range(3):
        ch = BG[c] + (FLOOR_FAR[c] - BG[c]) * tone + (GRID[c] - BG[c]) * wgt
        img[row0:, :, c] = np.clip(ch + 0.5, 0, 255).astype(np.uint8)
    return Image.fromarray(img)


def _grid_mask(cam: _Cam, w: int, h: int, ss: int, row0: int = 0):
    """Antialiased coverage (0..1) of the grid lines to +-12 m from row0 down: 1 m lines strong, 0.5 m faint."""
    mask = Image.new("L", (w * ss, (h - row0) * ss), 0)
    draw = ImageDraw.Draw(mask)
    width = max(1, round(max(0.5, w / 1536) * ss))
    for strong in (False, True):
        for i in range(-24, 25):
            if (i % 2 == 0) != strong:
                continue
            v = i * 0.5
            for p0, p1 in (((v, 0, -12), (v, 0, 12)), ((-12, 0, v), (12, 0, v))):
                c0, c1 = cam.to_cam(p0), cam.to_cam(p1)
                if c0[2] <= 0.1 and c1[2] <= 0.1:
                    continue
                if c0[2] <= 0.1 or c1[2] <= 0.1:
                    a, b = (c0, c1) if c0[2] > 0.1 else (c1, c0)
                    t = (0.1 - b[2]) / (a[2] - b[2])
                    c0, c1 = a, tuple(b[k] + (a[k] - b[k]) * t for k in range(3))
                draw.line([(x * ss, (y - row0) * ss) for x, y in (cam.screen(c0), cam.screen(c1))],
                          fill=200 if strong else 105, width=width)
    return np.asarray(mask.reduce(ss), np.float32) / 255.0 if mask.getbbox() else None


# Layout blocks -------------------------------------------------------------------------------------
class _Block:
    """A layout block: pos is the base center, size is [w, h, d], rotated about Y by rot_y degrees (or, for a block
    that moves, as `rot` [x, y, z] says: rig.object_at)."""

    def __init__(self, o: dict):
        self.shape = o.get("shape") if o.get("shape") in ("box", "cylinder", "sphere") else "box"
        self.pos = tuple(float(c) for c in (o.get("pos") or [0, 0, 0]))
        self.size = tuple(max(abs(float(c)), 1e-3) for c in (o.get("size") or [1, 1, 1]))
        rot = o.get("rot")
        self.tilted = rot is not None and (abs(float(rot[0])) > 1e-9 or abs(float(rot[2])) > 1e-9)
        if self.tilted:
            self.rot = rig.euler_matrix(rot)
            self.inv = [[self.rot[j][i] for j in range(3)] for i in range(3)]
        else:
            ang = float(rot[1] if rot is not None else o.get("rot_y") or 0)
            self.rot, self.inv = rig.rot_y(ang), rig.rot_y(-ang)
        self.color = _rgb(o.get("color"), BLOCK_COLOR)
        self.held = bool(o.get("held"))   # in a character's hand (rig.object_at): it hides the hand parts behind it
        self.rect = self.zmin = None

    def world(self, p):
        r = _mv(self.rot, p)
        return r[0] + self.pos[0], r[1] + self.pos[1], r[2] + self.pos[2]

    def center(self):
        return self.world((0, self.size[1] / 2, 0))

    def half(self):
        return self.size[0] / 2, self.size[1] / 2, self.size[2] / 2

    def prepare(self, cam: _Cam):
        """Screen rectangle and nearest camera depth of the bounding box, to skip blocks that cannot hide a figure."""
        hx, hy, hz = self.half()
        cs = [cam.to_cam(self.world((sx * hx, y, sz * hz))) for sx in (-1, 1) for sz in (-1, 1) for y in (0, 2 * hy)]
        self.zmin, self.zmax = min(c[2] for c in cs), max(c[2] for c in cs)
        if all(c[2] > NEAR for c in cs):
            pts = [cam.screen(c) for c in cs]
            self.rect = (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))

    def entry(self, eye, dirs):
        """Distance along each unit ray eye + t*dirs[i] to where it enters the block (inf: misses or starts inside)."""
        lo = np.array(_mv(self.inv, (eye[0] - self.pos[0], eye[1] - self.pos[1], eye[2] - self.pos[2])))
        ld = dirs @ np.array(self.inv).T
        hx, hy, hz = self.half()
        if self.shape == "sphere":
            oo, dd = lo / (hx, hy, hz) - (0, 1, 0), ld / (hx, hy, hz)
            return _quad((dd * dd).sum(1), 2 * (dd @ oo), oo @ oo - 1, -np.inf, np.inf)
        t0, t1 = np.full(len(dirs), -np.inf), np.full(len(dirs), np.inf)
        for k, mn, mx in [(1, 0.0, 2 * hy)] + ([(0, -hx, hx), (2, -hz, hz)] if self.shape == "box" else []):
            d = np.where(np.abs(ld[:, k]) < 1e-12, 1e-12, ld[:, k])
            ta, tb = (mn - lo[k]) / d, (mx - lo[k]) / d
            t0, t1 = np.maximum(t0, np.minimum(ta, tb)), np.minimum(t1, np.maximum(ta, tb))
        if self.shape == "cylinder":
            oo, dd = np.array([lo[0] / hx, lo[2] / hz]), np.stack([ld[:, 0] / hx, ld[:, 2] / hz], 1)
            return _quad((dd * dd).sum(1), 2 * (dd @ oo), oo @ oo - 1, t0, t1)
        return np.where((t0 > 0) & (t0 < t1), t0, np.inf)


def _quad(A, B, C, t0, t1):
    """Entry of rays into a quadric (A t^2 + B t + C < 0), clipped to the interval [t0, t1]."""
    disc = B * B - 4 * A * C
    ok = (A > 1e-12) & (disc > 0)
    s = np.sqrt(np.where(ok, disc, 0.0))
    A2 = np.where(ok, 2 * A, 1.0)
    lo, hi = np.maximum(t0, (-B - s) / A2), np.minimum(t1, (-B + s) / A2)
    return np.where(ok & (lo > 0) & (lo < hi), lo, np.inf)


def _in_view(blocks, cam: _Cam, w: int, h: int) -> list:
    """The blocks any part of which can be on the w x h picture, prepared: not wholly behind the camera, nor wholly off one
    side of the frame. A scene holds every set its cuts visit (an episode's: 1,600 blocks) and each cut sees one of them."""
    out = []
    for b in blocks:
        b.prepare(cam)
        if b.rect is None:
            if b.zmax > NEAR:   # through the near plane: its outline on the picture is not a simple box
                out.append(b)
        elif b.rect[2] >= 0 and b.rect[3] >= 0 and b.rect[0] <= w and b.rect[1] <= h:
            out.append(b)
    return out


def _block_order(blocks, cam: _Cam):
    """Far to near. Uses a separating face plane between two blocks when one exists (so a crate on a
    platform is drawn after it), else the distance between centers."""
    info = [(b.center(), [tuple(b.rot[i][k] for i in range(3)) for k in range(3)], b.half()) for b in blocks]

    def span(i, n):
        c, axes, h = info[i]
        return _dot(c, n), sum(abs(_dot(n, a)) * hk for a, hk in zip(axes, h))

    def nearer(i, j):
        """+1 when block i is in front of block j, -1 when behind, 0 when no face plane separates them."""
        for a, b in ((i, j), (j, i)):
            for n in info[a][1]:
                (ca, ra), (cb, rb) = span(a, n), span(b, n)
                if ca + ra <= cb - rb:  # a lies below b along n
                    front = b if _dot(cam.pos, n) > (ca + ra + cb - rb) / 2 else a
                elif cb + rb <= ca - ra:
                    front = a if _dot(cam.pos, n) > (cb + rb + ca - ra) / 2 else b
                else:
                    continue
                return 1 if front == i else -1
        return 0

    def cmp(i, j):
        s = nearer(i, j)
        if s:
            return s
        return 1 if math.dist(cam.pos, info[i][0]) < math.dist(cam.pos, info[j][0]) else -1

    return [blocks[i] for i in sorted(range(len(blocks)), key=functools.cmp_to_key(cmp))]


def _hull(pts):
    pts = sorted(set((round(x, 2), round(y, 2)) for x, y in pts))
    if len(pts) < 3:
        return pts

    def half(seq):
        out = []
        for p in seq:
            while len(out) >= 2 and (out[-1][0] - out[-2][0]) * (p[1] - out[-2][1]) \
                    - (out[-1][1] - out[-2][1]) * (p[0] - out[-2][0]) <= 0:
                out.pop()
            out.append(p)
        return out
    lo, hi = half(pts), half(reversed(pts))
    return lo[:-1] + hi[:-1]


def _ellipsoid(cam: _Cam, center, rot, radii, n=40):
    """Screen silhouette of an ellipsoid (orthographic around its center): points, center, scale."""
    cc = cam.project(center)
    if cc is None:
        return None
    k = cam.focal / cc[2]
    R, E = np.array(rot, float), np.array([cam.right, cam.up])
    ev, V = np.linalg.eigh(E @ (R @ np.diag([r * r for r in radii]) @ R.T) @ E.T)
    M = V @ np.diag(np.sqrt(np.maximum(ev, 1e-12)))  # unit circle -> silhouette, meters in (right, up)
    ang = np.linspace(0, 2 * np.pi, n, endpoint=False)
    pts = [(cc[0] + x * k, cc[1] - y * k) for x, y in (M @ np.stack([np.cos(ang), np.sin(ang)])).T]
    return {"pts": pts, "c2": (cc[0], cc[1]), "scale": k * math.sqrt(abs(np.linalg.det(M))), "M": M, "k": k,
            "z": cc[2]}


def _draw_block(pen: _Pen, cam: _Cam, b: _Block, ew: float):
    def paint(pts, n, edge=True):
        if _dot(n, tuple(cam.pos[i] - pts[0][i] for i in range(3))) <= 0:
            return
        shade = 0.62 + 0.38 * max(0.0, _dot(n, LIGHT))
        pen.poly(cam.polygon(pts), _mul(b.color, shade), _mul(b.color, 0.45) if edge else None, ew)

    hx, hy, hz = b.half()
    nrm = lambda v: _mv(b.rot, v)  # noqa: E731
    if b.shape == "box":
        c = [b.world((sx * hx, y, sz * hz)) for y in (0, 2 * hy) for sx, sz in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
        for idx, n in (((0, 3, 2, 1), (0, -1, 0)), ((3, 2, 6, 7), (0, 0, 1)), ((0, 1, 5, 4), (0, 0, -1)),
                       ((1, 2, 6, 5), (1, 0, 0)), ((0, 3, 7, 4), (-1, 0, 0)), ((4, 5, 6, 7), (0, 1, 0))):
            paint([c[i] for i in idx], nrm(n))
        return
    edge = _mul(b.color, 0.45)
    if b.shape == "cylinder":
        angles = [2 * math.pi * i / 40 for i in range(41)]
        cs = [b.world((hx * math.cos(a), y, hz * math.sin(a))) for y in (0, 2 * hy) for a in angles[:40]]
        sil = _hull(cam.polygon(cs[:40]) + cam.polygon(cs[40:]))
        pen.line(sil + sil[:2], edge, 2 * ew)
        pen.poly(sil, _mul(b.color, 0.7))
        for i in range(40):
            j = (i + 1) % 40
            am = (angles[i] + angles[i + 1]) / 2
            n = nrm((math.cos(am) / hx, 0, math.sin(am) / hz))
            m = math.sqrt(_dot(n, n)) or 1
            paint([cs[i], cs[j], cs[40 + j], cs[40 + i]], tuple(v / m for v in n), edge=False)
        paint(cs[40:], nrm((0, 1, 0)), edge=False)
        if b.tilted:   # a cylinder lying or leaning shows its base as well
            paint(cs[:40], nrm((0, -1, 0)), edge=False)
        up = nrm((0, 1, 0))
        if _dot(up, tuple(cam.pos[i] - b.world((0, 2 * hy, 0))[i] for i in range(3))) > 0:   # (the camera above the top)
            top = cam.polygon(cs[40:])
            pen.line(top + top[:2], edge, ew)
        return
    ell = _ellipsoid(cam, b.world((0, hy, 0)), b.rot, (hx, hy, hz))
    if not ell:
        return
    pts, c2, k = ell["pts"], ell["c2"], ell["scale"]
    pen.line(pts + pts[:2], edge, 2 * ew)
    lx, ly = _dot(LIGHT, cam.right), -_dot(LIGHT, cam.up)
    for s, off, shade in ((1.0, 0.0, 0.64), (0.92, 0.06, 0.74), (0.74, 0.16, 0.86), (0.46, 0.28, 1.0)):
        dx, dy = lx * off * k, ly * off * k
        pen.poly([(c2[0] + (x - c2[0]) * s + dx, c2[1] + (y - c2[1]) * s + dy) for x, y in pts], _mul(b.color, shade))


def _clip_box(box, x0, y0, x1, y1):
    """Integer pixel box covering `box`, clipped to [x0, x1) x [y0, y1); None when empty."""
    b = (max(x0, int(box[0])), max(y0, int(box[1])), min(x1, math.ceil(box[2])), min(y1, math.ceil(box[3])))
    return b if b[2] > b[0] and b[3] > b[1] else None


# Rendering -----------------------------------------------------------------------------------------
def _camera(shot, f, size, window=None, camera=None):
    frame = (int(shot.get("width", 1920)), int(shot.get("height", 1080)))
    return _Cam(camera or rig.camera_at(shot, f), int(size[0]), int(size[1]), frame, window)


def _figure_box(figs, cam, pad, x0, y0, x1, y1):
    """Integer pixel box (1x) covering the figures with `pad` around them, clipped to [x0, x1) x [y0, y1); or None."""
    boxes = [b for b in (fg.bounds(cam) for fg in figs) if b]
    if not boxes:
        return None
    return _clip_box((min(b[0] for b in boxes) - pad, min(b[1] for b in boxes) - pad,
                      max(b[2] for b in boxes) + pad, max(b[3] for b in boxes) + pad), x0, y0, x1, y1)


def _render_figures(figs, cam: _Cam, ss: int, ew: float, region, solids=(), opacity: float = 1.0):
    """The figures rasterized (they share one z-buffer) over `region` of the image, supersampled: an RGBA picture to
    paste with itself as the mask, or None. Layout blocks hide what is behind them; opacity < 1 draws faintly."""
    line = max(2, min(4, round(ew * ss)))
    return guide_mesh.render(figs, cam, ss, region, line, solids, opacity) if region else None


def _render(shot, f, size, figures, floor, blocks, transparent=False, cam=None, occlude=True, objects=None, show=()):
    """objects: the layout blocks to draw (default every block of the shot as it is at frame f, rig.objects_at). show: for
    the figures alone (transparent), blocks to draw with them, the ones the figures hold, hiding the parts behind them."""
    w, h = int(size[0]), int(size[1])
    if not (8 <= w <= 8192 and 8 <= h <= 8192):
        raise ValueError("guide size must be between 8 and 8192 pixels each way")
    ss = 3 if w * h <= 800_000 else 2
    cam = cam or _camera(shot, f, size)
    ew = max(1.0, 1.3 * w / 1536)
    objs = (rig.objects_at(shot, f) if objects is None else objects) if blocks else []
    if transparent:  # the figures alone: nothing to paste them on (blocks, if asked, only hide them)
        # (only the blocks that can be on the picture: one wholly behind the lens has no screen box and was tested against
        # every pixel of the figures, two minutes a drawing for the 1,667 blocks of an episode's opening)
        solids = _block_order(_in_view([_Block(o) for o in objs], cam, w, h), cam) if blocks else []
        shown = _block_order([_Block(o) for o in show], cam) if show else []
        for b in shown:
            b.prepare(cam)
        region = _figure_box(figures, cam, ew + 3, 0, 0, w, h)
        drawn = _render_figures(figures, cam, ss, ew, region, solids or shown)
        full = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        if shown:  # what the figures hold goes under them, the parts in front of it drawn over it
            layer = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
            pen = _Pen(layer, ss)
            for b in shown:
                _draw_block(pen, cam, b, ew)
            full = layer.reduce(ss)
            if drawn is not None:
                full.alpha_composite(drawn.reduce(ss), region[:2])
            return full
        if drawn is not None:
            full.paste(drawn.reduce(ss), region[:2])
        return full
    from . import meshes

    models = {}
    if blocks:
        for o in objs:
            tris = meshes.for_object(o)
            if tris is not None:
                models[o.get("id") or id(o)] = guide_mesh.ModelFigure(tris, cam)
    solids = _block_order(_in_view([_Block(o) for o in objs if (o.get("id") or id(o)) not in models], cam, w, h), cam) \
        if blocks else []
    base = _floor_image(cam, w, h, ss) if floor else Image.new("RGB", (w, h), BG)
    canvas = base.resize((w * ss, h * ss), Image.NEAREST)
    pen = _Pen(canvas, ss)
    for b in solids:
        _draw_block(pen, cam, b, ew)
    solid = [fg for fg in figures if not fg.ghost] + list(models.values())
    # Set pieces hide the figure behind them unless it is drawn whole for a cut-out; what a character holds always does, so
    # the fingers in front of a cup show over it and the ones behind it do not.
    hiding = solids if occlude else [b for b in solids if b.held]
    for group, opacity in [([fg], GHOST_ALPHA) for fg in figures if fg.ghost] + [(solid, 1.0)]:  # faint ghosts first
        region = _figure_box(group, cam, ew + 3, 0, 0, w, h)
        drawn = _render_figures(group, cam, ss, ew, region, hiding, opacity)
        if drawn is not None:
            canvas.paste(drawn, (region[0] * ss, region[1] * ss), drawn)
    return canvas.reduce(ss)


def _cast(shot, cast_ids):
    cast = shot.get("cast") or []
    chosen = [c for c in cast if cast_ids is None or c["id"] in cast_ids]
    return chosen, [c for c in cast if c not in chosen]


def render_pose_guide(shot: dict, f: float, size=(1536, 1024), cast_ids=None, onion=(), others="hide",
                      window=None, occlude: bool = True) -> Image.Image:
    """The pose guide image for frame f from the staging camera (RGB, no text).

    cast_ids: cast members drawn solid (None = all). onion: other frames whose poses of those members are
    drawn first as faint desaturated ghosts. others: "ghost" draws unselected members as faint gray,
    "hide" omits them. window: the part of the shot frame to show ([x, y, w, h] frame pixels, see framing.py);
    by default the whole frame plus overscan. occlude=False draws the figures whole, in front of the layout blocks
    (the guide for a cut-out drawing: set pieces are composited over it separately).
    """
    chosen, rest = _cast(shot, cast_ids)
    cam = _camera(shot, f, size, window)
    figures = []
    if others == "ghost":
        figures += [guide_mesh.Figure(c, f, cam, "gray") for c in rest]
    for of in onion or ():
        if of != f:
            figures += [guide_mesh.Figure(c, of, cam, "onion") for c in chosen]
    figures += [guide_mesh.Figure(c, f, cam, mouth=_mouth(shot, c, f), eyes=_eyes(c, f)) for c in chosen]
    return _render(shot, f, size, figures, floor=True, blocks=True, cam=cam, occlude=occlude)


def _mouth(shot: dict, member: dict, f: float):
    """The lip-sync mouth shape of a cast member at frame f (animator/lipsync.py), None when no line of theirs sounds."""
    from . import audio

    return audio.mouth_at(shot, member.get("id"), f)


def _eyes(member: dict, f: float):
    """"blink" while a cast member's eyes are shut at frame f (their `blinks`, docs/design.md "Face layers"), else None."""
    from . import faces

    return "blink" if faces.blinking(member, f) else None


LABEL_JOINTS = (("l_hand", "LEFT HAND", (40, 100, 215)), ("r_hand", "RIGHT HAND", (215, 55, 45)),
                ("l_toe", "LEFT FOOT", (40, 160, 80)), ("r_toe", "RIGHT FOOT", (235, 140, 25)))


def render_motion_strip(shot: dict, member: dict, f: int, frames, window, panel_w: int = 420) -> Image.Image:
    """The mannequin over the frames around f (e.g. f-3 ... f+3), one panel per frame, all on the same window of the
    shot frame and each through its own frame's camera, so the motion reads left to right as it plays: where every
    limb comes from and where it is going. f's panel is outlined and marked THIS FRAME; the others carry their offset
    and frame number. For reading only (never drawn)."""
    from PIL import ImageDraw
    from . import vector

    frames = sorted({int(x) for x in frames} | {int(f)})
    ww, wh = max(1.0, window[2]), max(1.0, window[3])
    ph = max(64, round(panel_w * wh / ww))
    if ph > 640:  # a tall cut-out: keep the strip a sensible size
        panel_w, ph = max(64, round(panel_w * 640 / ph)), 640
    pad, top, n = 12, 40, len(frames)
    out = Image.new("RGB", (n * panel_w + (n + 1) * pad, ph + top + 2 * pad), (246, 246, 243))
    d = ImageDraw.Draw(out)
    font = vector._font(max(14, min(22, panel_w // 14)))
    for i, x in enumerate(frames):
        ox, oy = pad + i * (panel_w + pad), top + pad
        im = render_pose_guide(shot, x, size=(panel_w, ph), cast_ids=[member["id"]], window=window, occlude=False)
        out.paste(im.convert("RGB"), (ox, oy))
        if x == f:
            d.rectangle([ox - 5, oy - 5, ox + panel_w + 4, oy + ph + 4], outline=(214, 36, 150), width=6)
            d.text((ox + 2, pad + 4), f"THIS FRAME ({x})", fill=(214, 36, 150), font=font)
        else:
            d.rectangle([ox - 1, oy - 1, ox + panel_w, oy + ph], outline=(150, 150, 150), width=2)
            d.text((ox + 2, pad + 4), f"{x - f:+d}  (frame {x})", fill=(70, 70, 70), font=font)
    return out


def render_pose_labeled(shot: dict, f: float, member: dict, size, window=None, motion_from=()) -> Image.Image:
    """The pose guide with words on it, for reading only: each hand and foot named (the character's own left and
    right), an arrow from the head along where the face points, a legend of the limb colors, and, for each frame in
    `motion_from` (the neighbouring drawings), arrows from where each hand and foot was then to where it is now."""
    from PIL import ImageDraw
    from . import vector

    img = render_pose_guide(shot, f, size=size, cast_ids=[member["id"]], window=window, occlude=False).convert("RGB")
    cam = _camera(shot, f, size, window)
    body = member.get("body")
    W, H = img.size
    d = ImageDraw.Draw(img)
    fs = max(14, round(W / 48))
    font = vector._font(fs)
    small = vector._font(max(12, round(fs * 0.8)))
    world = rig.solve(rig.evaluate(member.get("keys") or [], f), body)

    def at(p):
        q = cam.project(p)   # None behind the camera: a neighbour's pose can be there when the camera has moved a lot
        return None if q is None or q[0] is None else (q[0], q[1])

    for other in motion_from or ():
        ow = rig.solve(rig.evaluate(member.get("keys") or [], other), body)
        for j, _name, col in LABEL_JOINTS:
            a, b = at(ow[j]["pos"]), at(world[j]["pos"])
            if a and b and math.dist(a, b) > 6:
                d.line([a, b], fill=col, width=max(2, fs // 6))
                d.ellipse([a[0] - 5, a[1] - 5, a[0] + 5, a[1] + 5], outline=col, width=2)
                ang = math.atan2(b[1] - a[1], b[0] - a[0])
                for da in (2.6, -2.6):
                    d.line([b, (b[0] + 14 * math.cos(ang + da), b[1] + 14 * math.sin(ang + da))], fill=col,
                           width=max(2, fs // 6))
    used = []
    for j, name, col in LABEL_JOINTS:
        q = at(world[j]["pos"])
        if not q:
            continue
        tx, ty = q[0] + fs, q[1] - fs * 0.6
        while any(abs(ty - u) < fs * 1.1 and abs(tx - v) < fs * 6 for v, u in used):
            ty += fs * 1.2
        used.append((tx, ty))
        d.line([q, (tx, ty + fs * 0.5)], fill=(30, 30, 30), width=2)
        tw = d.textlength(name, font=font)
        d.rectangle([tx - 3, ty - 2, tx + tw + 3, ty + fs + 3], fill=(255, 255, 255), outline=col, width=2)
        d.text((tx, ty), name, fill=col, font=font)
    k = rig.body_shape(body)["h"] / 1.7  # markers are placed for a 1.7 m human (as guide_mesh._markers)
    for mk in member.get("markers") or []:  # named markers: implants, accessories, marks
        j = world.get(mk["joint"])
        if not j:
            continue
        R = j["rot"]
        pos = [j["pos"][i] + sum(R[i][c] * mk["at"][c] * k for c in range(3)) for i in range(3)]
        q = at(pos)
        if not q:
            continue
        nrm = [sum(R[i][c] * (mk.get("normal") or [0, 0, 1])[c] for c in range(3)) for i in range(3)]
        if sum(nrm[i] * (cam.pos[i] - pos[i]) for i in range(3)) < 0:
            continue  # facing away from the camera: not seen, not labeled
        col = tuple(int(mk["color"].lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
        tx, ty = q[0] - fs * 7, q[1] - fs * 1.5
        while any(abs(ty - u) < fs * 1.1 and abs(tx - v) < fs * 6 for v, u in used):
            ty -= fs * 1.2
        used.append((tx, ty))
        d.line([q, (tx + fs * 3, ty + fs)], fill=(30, 30, 30), width=2)
        tw = d.textlength(mk["name"], font=small)
        d.rectangle([tx - 3, ty - 2, tx + tw + 3, ty + fs], fill=(255, 255, 255), outline=col, width=2)
        d.text((tx, ty), mk["name"], fill=(20, 20, 20), font=small)
    face = at(rig.face_point(rig.evaluate(member.get("keys") or [], f), body, "nose", out=0.0))
    tip = at(rig.face_point(rig.evaluate(member.get("keys") or [], f), body, "nose", out=0.25))
    if face and tip:
        d.line([face, tip], fill=(20, 20, 20), width=max(3, fs // 5))
        d.text((tip[0] + 4, tip[1] - fs / 2), "FACE", fill=(20, 20, 20), font=font)
    legend = [("LEFT arm", LABEL_JOINTS[0][2]), ("RIGHT arm", LABEL_JOINTS[1][2]), ("LEFT leg", LABEL_JOINTS[2][2]),
              ("RIGHT leg", LABEL_JOINTS[3][2]), ("light panel = FRONT of body", (150, 140, 110)),
              ("dark cap = hair / BACK of head", (60, 60, 68))]
    y = 6
    for text, col in legend:
        d.rectangle([6, y, 6 + fs, y + fs], fill=col)
        d.text((12 + fs, y - 1), text, fill=(20, 20, 20), font=small)
        y += fs + 6
    return img


def render_light_study(shot: dict, f: float, member: dict, size, window=None) -> Image.Image:
    """The character's mannequin from the shot camera in a neutral material, cel-lit by the shot's lights at frame f
    (shot["lights"], see lights.py) on a dark backdrop: where the light falls, what color it is, where the shadow
    side and the rim highlights are. None when the shot has no lights."""
    from . import lights as L

    ls = L.evaluate(shot, member, f)
    if not any(x.get("dir") for x in ls):
        return None
    cam = _camera(shot, f, size, window)
    fig = guide_mesh.Figure(member, f, cam, lights=ls)
    out = _render(shot, f, size, [fig], floor=False, blocks=False, transparent=True, cam=cam)
    bg = Image.new("RGBA", out.size, (34, 36, 42, 255))
    bg.alpha_composite(out)
    return bg.convert("RGB")


def render_overlay(shot: dict, member: dict, frame: int, drawing_img, size, window=None) -> Image.Image:
    """A neighbouring drawing (already placed on this canvas) with its own frame's mannequin over it at 45%: shows the
    image model exactly how the mannequin's parts map onto the character's body."""
    base = Image.new("RGBA", tuple(size), (128, 128, 128, 255))
    base.alpha_composite(drawing_img.convert("RGBA"))
    man = render_mannequins(shot, frame, size, [member["id"]], window=window)
    a = man.getchannel("A").point(lambda v: int(v * 0.45))
    man.putalpha(a)
    base.alpha_composite(man)
    return base.convert("RGB")


def render_pose_side(shot: dict, f: float, member: dict, size=(768, 768), turn: float = 90.0,
                     elevation: float = 0.0) -> Image.Image:
    """The same pose seen from the side: the camera swung `turn` degrees around the figure (positive: to the shot
    camera's right) at the figure's height, framing the whole body on a plain floor. Shows the image model which
    limbs are nearer and which farther, and how far forward each one reaches, which one view cannot."""
    world = rig.solve(rig.evaluate(member.get("keys") or [], f), member.get("body"))
    h = float((member.get("body") or {}).get("height_m", 1.7))
    shot_cam = rig.camera_at(shot, f)
    fwd = [shot_cam["target"][i] - shot_cam["pos"][i] for i in range(3)] if shot_cam.get("target") else [0, 0, -1]
    yaw = math.atan2(fwd[0], fwd[2]) + math.radians(turn)
    pts = [w["pos"] for w in world.values()]
    if not rig.body_shape(member.get("body"))["default"]:  # a reshaped head can stand far above its joint: frame it too
        hd = next(b for b in rig.bones(world, member.get("body")) if b["kind"] == "head")
        pts += [[hd["center"][0], hd["center"][1] + s * max(hd["radii"]), hd["center"][2]] for s in (1, -1)]
    cx = sum(p[0] for p in pts) / len(pts)
    cz = sum(p[2] for p in pts) / len(pts)
    ys = [p[1] for p in pts]
    cy = (min(ys) + max(ys)) / 2
    span = max(max(ys) - min(ys) + 0.25 * h, max(abs(p[0] - cx) for p in pts) * 2 + 0.3 * h, 0.9 * h)
    fov = 28.0
    dist = (span * 0.62) / math.tan(math.radians(fov / 2))
    el = math.radians(elevation)  # looking down on the figure from this many degrees above
    pos = [cx - math.sin(yaw) * dist * math.cos(el), cy + 0.08 * h + dist * math.sin(el), cz - math.cos(yaw) * dist * math.cos(el)]
    cam = _Cam({"pos": pos, "target": [cx, cy, cz], "fov": fov, "roll": 0.0}, int(size[0]), int(size[1]))
    figures = [guide_mesh.Figure(member, f, cam, mouth=_mouth(shot, member, f), eyes=_eyes(member, f))]
    held = held_by(shot, member, f)  # what the character carries goes with them into these views; the set does not
    return _render(shot, f, size, figures, floor=True, blocks=bool(held), cam=cam, occlude=False, objects=held)


TURNAROUND = (("THREE-QUARTER (camera 45° to the right)", 45.0, 8.0), ("SIDE (camera 90° to the right)", 90.0, 0.0),
              ("FROM ABOVE (camera high, in front)", 0.0, 62.0))


def render_pose_turnaround(shot: dict, f: float, member: dict, panel=(480, 600)) -> Image.Image:
    """The same pose from three more angles side by side (TURNAROUND: three-quarter, side, from above), each labeled:
    which limbs are nearer and farther, how far each reaches and how the body twists, which the shot camera alone
    cannot show. For reading only (never drawn)."""
    from PIL import ImageDraw
    from . import vector

    pad, top = 10, 34
    out = Image.new("RGB", (len(TURNAROUND) * (panel[0] + pad) + pad, panel[1] + top + pad), (246, 246, 243))
    d = ImageDraw.Draw(out)
    font = vector._font(max(13, min(20, panel[0] // 24)))
    for i, (label, turn, elev) in enumerate(TURNAROUND):
        ox = pad + i * (panel[0] + pad)
        im = render_pose_side(shot, f, member, size=panel, turn=turn, elevation=elev).convert("RGB")
        out.paste(im, (ox, top))
        d.rectangle([ox - 1, top - 1, ox + panel[0], top + panel[1]], outline=(150, 150, 150), width=2)
        d.text((ox + 2, 8), label, fill=(60, 60, 60), font=font)
    return out


def render_layout(shot: dict, f: float, size=(1536, 1024), window=None, camera=None, figures=()) -> Image.Image:
    """Floor grid and layout blocks, from the staging camera (RGB): the guide for background art. camera overrides
    the staging camera at f (e.g. a plate painted with a level horizon). figures: (cast member, frame) pairs drawn as
    plain gray mannequins, so the painter sees how big people are in this place and paints the set to scale."""
    cam = _camera(shot, f, size, window, camera)
    figs = [guide_mesh.Figure(m, x, cam, "gray") for m, x in figures]
    for fg in figs:
        fg.ghost = None  # solid, not faint: a scale reference
    return _render(shot, f, size, figs, floor=True, blocks=True, cam=cam)


def render_mannequins(shot: dict, f: float, size=(1536, 1024), cast_ids=None, window=None,
                      occlude: bool = False, part: str | None = None) -> Image.Image:
    """The mannequins alone on a transparent background (RGBA): stand-ins for undrawn cels, with what they hold in their
    hands. occlude: layout blocks hide the parts behind them (what the pose guide shows), without drawing the blocks."""
    chosen, _ = _cast(shot, cast_ids)
    cam = _camera(shot, f, size, window)
    figures = [guide_mesh.Figure(c, f, cam, part=part, mouth=_mouth(shot, c, f), eyes=_eyes(c, f)) for c in chosen]
    held = [o for c in chosen for o in held_by(shot, c, f)] if part != "head" else []   # what they carry goes with them
    return _render(shot, f, size, figures, floor=False, blocks=occlude, transparent=True, cam=cam, show=held)


def render_lit(shot: dict, f: float, size=(1536, 1024), cast_ids=None, scene: bool = True, window=None, camera=None) -> Image.Image:
    """The lit animatic of frame f (RGBA; docs/design.md "Lit look"): sky, floor, the layout blocks and the mannequins, cel-shaded by
    the shot's lights and fogged by its look, from the staging camera. scene=False: the mannequins alone on transparency (blocks in
    front of them hide them, what they hold is drawn), a stand-in over a painted background. cast_ids: the mannequins drawn
    (None: all)."""
    from . import lit_render

    return lit_render.render(shot, f, size, cast_ids=cast_ids, scene=scene, window=window, camera=camera)


def held_by(shot: dict, member: dict, f: float) -> list:
    """The layout blocks a cast member holds at frame f, as they are then (rig.object_at)."""
    return [o for o in rig.objects_at(shot, f) if (o.get("held") or {}).get("cast_id") == member["id"]]


def block_bounds(shot: dict, obj: dict, f: float, W: int, H: int):
    """[x0, y0, x1, y1] in shot-frame pixels covering a layout block as it is at frame f (None if it is partly behind
    the camera)."""
    b = _Block(rig.object_at(shot, obj, f))
    b.prepare(_camera(shot, f, (W, H), [0, 0, W, H]))
    return list(b.rect) if b.rect else None
