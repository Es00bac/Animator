"""Pose guide, layout guide and mannequin stand-ins drawn from the 3D staging camera.

Follows docs/design.md ("Pose guide image"); the mannequin looks like web/js/rig3d.js. Shapes are
drawn with Pillow on a 2x/3x supersampled canvas and box-filtered down. The floor tone and grid fade
are vectorized with numpy. Projection is a vectorizable copy of `rig.project` (same math).

Public API:
  render_pose_guide(shot, f, size, cast_ids, onion, others) -> RGB   image sent to the image model
  render_layout(shot, f, size)                              -> RGB   floor grid and layout blocks only
  render_mannequins(shot, f, size, cast_ids)                -> RGBA  figures on transparency
"""

import functools
import math

import numpy as np
from PIL import Image, ImageColor, ImageDraw

from . import framing, rig

BG = (242, 241, 238)
FLOOR_FAR = (228, 227, 223)
GRID = (150, 152, 158)
COLORS = {"center": (138, 143, 152), "left": (59, 123, 217), "right": (217, 72, 59)}
GHOST_GRAY = (150, 153, 160)
FACE = (238, 236, 229)
NOSE = (70, 70, 75)
BLOCK_COLOR = (154, 160, 166)
LIGHT = (-0.406, 0.767, 0.496)  # toward the light: upper left, in front
GHOST_ALPHA = 0.30
NEAR = 0.05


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
        self.d, self.ss, self.ox, self.oy = ImageDraw.Draw(image), ss, ox, oy

    def _p(self, pts):
        return [(x * self.ss - self.ox, y * self.ss - self.oy) for x, y in pts]

    def poly(self, pts, fill, edge=None, width=0.0):
        if len(pts) >= 3:
            self.d.polygon(self._p(pts), fill=fill, outline=edge, width=max(1, round(width * self.ss)) if edge else 1)

    def line(self, pts, fill, width):
        if len(pts) >= 2:
            self.d.line(self._p(pts), fill=fill, width=max(1, round(width * self.ss)), joint="curve")

    def circle(self, c, r, fill):
        x, y = c[0] * self.ss - self.ox, c[1] * self.ss - self.oy
        r *= self.ss
        self.d.ellipse([x - r, y - r, x + r, y + r], fill=fill)

    def capsule(self, a, b, ra, rb, fill):
        """Round-capped segment whose radius tapers from ra at a to rb at b (perspective)."""
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        if length <= abs(ra - rb) + 1e-6:
            self.circle(a if ra >= rb else b, max(ra, rb), fill)
            return
        ux, uy = dx / length, dy / length
        s = (ra - rb) / length
        c = math.sqrt(1 - s * s)
        n1 = (s * ux - c * uy, s * uy + c * ux)
        n2 = (s * ux + c * uy, s * uy - c * ux)
        self.poly([(a[0] + ra * n1[0], a[1] + ra * n1[1]), (b[0] + rb * n1[0], b[1] + rb * n1[1]),
                   (b[0] + rb * n2[0], b[1] + rb * n2[1]), (a[0] + ra * n2[0], a[1] + ra * n2[1])], fill)
        self.circle(a, ra, fill)
        self.circle(b, rb, fill)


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
    """A layout block: pos is the base center, size is [w, h, d], rotated about Y by rot_y degrees."""

    def __init__(self, o: dict):
        self.shape = o.get("shape") if o.get("shape") in ("box", "cylinder", "sphere") else "box"
        self.pos = tuple(float(c) for c in (o.get("pos") or [0, 0, 0]))
        self.size = tuple(max(abs(float(c)), 1e-3) for c in (o.get("size") or [1, 1, 1]))
        ang = float(o.get("rot_y") or 0)
        self.rot, self.inv = rig.rot_y(ang), rig.rot_y(-ang)
        self.color = _rgb(o.get("color"), BLOCK_COLOR)
        self.rect = self.near = None

    def world(self, p):
        r = _mv(self.rot, p)
        return r[0] + self.pos[0], r[1] + self.pos[1], r[2] + self.pos[2]

    def center(self):
        return self.world((0, self.size[1] / 2, 0))

    def half(self):
        return self.size[0] / 2, self.size[1] / 2, self.size[2] / 2

    def prepare(self, cam: _Cam):
        """Screen rectangle and nearest distance of the bounding box, to skip blocks that cannot hide a figure."""
        hx, hy, hz = self.half()
        cs = [cam.to_cam(self.world((sx * hx, y, sz * hz))) for sx in (-1, 1) for sz in (-1, 1) for y in (0, 2 * hy)]
        self.near = max(0.0, math.dist(cam.pos, self.center()) - math.sqrt(hx * hx + hy * hy + hz * hz))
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
        if cam.pos[1] > b.pos[1] + 2 * hy:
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


# Mannequins ----------------------------------------------------------------------------------------
class _Figure:
    """One cast member posed at one frame, as drawable primitives."""

    def __init__(self, member: dict, f: float, cam: _Cam, ghost: str | None = None):
        self.ghost = ghost  # None | "onion" | "gray"
        self.prims = []
        body = member.get("body") or {}
        world = rig.solve(rig.evaluate(member.get("keys") or [], f), body)
        for item in rig.bones(world, body):
            p = self._bone(item, cam) if item["kind"] == "bone" else self._head(item, cam, body)
            if p:
                self.prims.append(p)

    @staticmethod
    def _bone(item, cam):
        pa, pb = cam.project(item["a"]), cam.project(item["b"])
        if pa is None or pb is None:
            return None
        z = (pa[2] + pb[2]) / 2
        r = item["radius"] * cam.focal
        return {"kind": "bone", "side": item["side"], "a": pa[:2], "b": pb[:2], "ra": r / pa[2], "rb": r / pb[2],
                "z": z, "sort": z, "radius": item["radius"],
                "dist": (math.dist(cam.pos, item["a"]), math.dist(cam.pos, item["b"]))}

    @staticmethod
    def _head(item, cam, body):
        center, rot, radii = item["center"], item["rot"], item["radii"]
        e = _ellipsoid(cam, center, rot, radii)
        if e is None:
            return None
        R, E, Minv = np.array(rot, float), np.array([cam.right, cam.up]), np.linalg.inv(e["M"])
        c, eye, rr = np.array(center), np.array(cam.pos), np.array(radii)

        def to2(world_pts, hidden=None):
            d = E @ (world_pts - c[:, None])
            if hidden is not None and hidden.any():  # points behind the limb slide onto the silhouette
                q = Minv @ d
                q[:, hidden] /= np.maximum(np.linalg.norm(q[:, hidden], axis=0), 1e-6)
                d = e["M"] @ q
            return [(e["c2"][0] + x * e["k"], e["c2"][1] - y * e["k"]) for x, y in d.T]

        def facing_camera(local_dir, world_pt):
            n = R @ (local_dir / rr)
            return float(n @ (eye - world_pt)) / (np.linalg.norm(n) * np.linalg.norm(eye - world_pt) or 1)

        th = math.radians(36)  # the face disc: a cap of the head surface around the facing direction
        phi = np.linspace(0, 2 * np.pi, 30, endpoint=False)
        u = np.stack([math.sin(th) * np.cos(phi), math.sin(th) * np.sin(phi), np.full_like(phi, math.cos(th))])
        world = c[:, None] + R @ (u * rr[:, None])
        hidden = ((R @ (u / rr[:, None])) * (eye[:, None] - world)).sum(0) <= 0
        face = None if hidden.all() else to2(world, hidden)
        toward = float(np.array(item["facing"]) @ (eye - c)) / (np.linalg.norm(eye - c) or 1)
        nose = None
        if toward > -0.35:  # a small cone from the face surface out along the facing direction
            ring, ang = 0.17 * min(rr[0], rr[1]), np.linspace(0, 2 * np.pi, 10, endpoint=False)
            loc = np.concatenate([np.stack([ring * np.cos(ang), ring * np.sin(ang), np.full_like(ang, 0.93 * rr[2])]),
                                  [[0.0], [0.0], [1.38 * rr[2]]]], axis=1)
            nose = _hull(to2(c[:, None] + R @ loc))
        eyes = []
        for sx in (-1, 1):  # two small dots on the face where it is turned toward the camera
            ue = np.array([sx * 0.33, 0.14, 0.93])
            ue /= np.linalg.norm(ue)
            we = c + R @ (ue * rr)
            if facing_camera(ue, we) > 0.08:
                eyes.append((*to2(we[:, None])[0], 0.07 * rr[0] * e["k"]))
        dc = math.dist(cam.pos, center)
        return {"kind": "head", "side": "center", "sil": e["pts"], "face": face, "nose": nose, "eyes": eyes,
                "toward": toward, "z": e["z"], "sort": e["z"] - 0.08 * float(body.get("height_m", 1.7)),
                "radius": max(radii), "a": e["c2"], "b": e["c2"], "dist": (dc, dc)}


def _paint(pen: _Pen, fig: _Figure, p: dict, ew: float):
    shade = max(0.75, min(1.1, 1.25 - p["z"] * 0.06))  # nearer is brighter, as in rig3d.js
    base = GHOST_GRAY if fig.ghost == "gray" else COLORS[p["side"]]
    if fig.ghost == "onion":
        m = sum(base) / 3
        base = tuple((c + m) / 2 for c in base)
    fill = _mul(base, shade)
    edge = _mul(fill, 0.55)
    if p["kind"] == "bone":
        ra, rb = max(0.75, p["ra"]), max(0.75, p["rb"])
        pen.capsule(p["a"], p["b"], ra + ew, rb + ew, edge)
        pen.capsule(p["a"], p["b"], ra, rb, fill)
        return
    nose_col = _mul(NOSE, min(1.0, shade))
    if p["nose"] and p["toward"] < 0:
        pen.poly(p["nose"], nose_col)  # behind the head: only what sticks out past the silhouette shows
    pen.line(p["sil"] + p["sil"][:2], edge, 2 * ew)
    pen.poly(p["sil"], fill)
    if p["face"]:
        pen.poly(p["face"], _mul(FACE, min(1.0, shade) * (0.8 if fig.ghost == "gray" else 1.0)))
    for ex, ey, er in p["eyes"]:
        pen.circle((ex, ey), max(0.9, er), nose_col)
    if p["nose"] and p["toward"] >= 0:
        pen.poly(p["nose"], nose_col)


def _clip_box(box, x0, y0, x1, y1):
    """Integer pixel box covering `box`, clipped to [x0, x1) x [y0, y1); None when empty."""
    b = (max(x0, int(box[0])), max(y0, int(box[1])), min(x1, math.ceil(box[2])), min(y1, math.ceil(box[3])))
    return b if b[2] > b[0] and b[3] > b[1] else None


def _bounds(prims, pad):
    pts = []
    for p in prims:
        if p["kind"] == "bone":
            r = max(p["ra"], p["rb"])
            pts += [(p["a"][0] - r, p["a"][1] - r), (p["a"][0] + r, p["a"][1] + r),
                    (p["b"][0] - r, p["b"][1] - r), (p["b"][0] + r, p["b"][1] + r)]
        else:
            pts += p["sil"] + (p["nose"] or [])
    if not pts:
        return None
    xs, ys = zip(*pts)
    return min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad


def _draw_figure(target: Image.Image, ss: int, origin, fig: _Figure, ew: float, solids, cam: _Cam):
    """Paint a figure far to near onto `target` (supersampled, top-left at `origin` in 1x px).

    A primitive is painted into its own layer when a layout block might hide part of it; pixels whose
    camera ray enters a block before reaching the primitive are left unpainted.
    """
    pen = _Pen(target, ss, origin[0] * ss, origin[1] * ss)
    for p in sorted(fig.prims, key=lambda q: -q["sort"]):
        box = _bounds([p], ew + 2)
        near = [b for b in solids if b.near < max(p["dist"]) and (b.rect is None or (
            b.rect[0] < box[2] and b.rect[2] > box[0] and b.rect[1] < box[3] and b.rect[3] > box[1]))]
        if not near:
            _paint(pen, fig, p, ew)
            continue
        region = _clip_box(box, origin[0], origin[1], origin[0] + target.width // ss, origin[1] + target.height // ss)
        if region is None:
            continue
        x0, y0, x1, y1 = region
        layer = Image.new("RGBA", ((x1 - x0) * ss, (y1 - y0) * ss), (0, 0, 0, 0))
        _paint(_Pen(layer, ss, x0 * ss, y0 * ss), fig, p, ew)
        gy, gx = np.mgrid[y0:y1, x0:x1]  # camera rays at 1x; the hidden mask is upsampled smoothly
        px, py = gx.ravel() + 0.5, gy.ravel() + 0.5
        ax, ay = p["a"]
        bx, by = p["b"]
        span = (bx - ax) ** 2 + (by - ay) ** 2
        s = np.clip(((px - ax) * (bx - ax) + (py - ay) * (by - ay)) / span, 0, 1) if span > 1e-6 else 0.0
        dist = p["dist"][0] + (p["dist"][1] - p["dist"][0]) * s
        rays = cam.rays(px, py)
        hit = np.full(len(px), np.inf)
        for b in near:
            hit = np.minimum(hit, b.entry(cam.pos, rays))
        hidden = (hit < dist - 0.6 * p["radius"]).reshape(y1 - y0, x1 - x0)
        alpha = layer.getchannel("A")
        if hidden.any():
            soft = Image.fromarray(hidden.astype(np.uint8) * 255).resize(layer.size, Image.BILINEAR)
            alpha = Image.fromarray(np.where(np.asarray(soft) < 128, np.asarray(alpha), 0).astype(np.uint8))
        target.paste(layer, (x0 * ss - pen.ox, y0 * ss - pen.oy), alpha)


# Rendering -----------------------------------------------------------------------------------------
def _camera(shot, f, size, window=None):
    frame = (int(shot.get("width", 1920)), int(shot.get("height", 1080)))
    return _Cam(rig.camera_at(shot, f), int(size[0]), int(size[1]), frame, window)


def _render(shot, f, size, figures, floor, blocks, transparent=False, cam=None):
    w, h = int(size[0]), int(size[1])
    if not (8 <= w <= 8192 and 8 <= h <= 8192):
        raise ValueError("guide size must be between 8 and 8192 pixels each way")
    ss = 3 if w * h <= 800_000 else 2
    cam = cam or _camera(shot, f, size)
    ew = max(1.0, 1.3 * w / 1536)
    solids = _block_order([_Block(o) for o in (shot.get("objects") or [])], cam) if blocks else []
    for b in solids:
        b.prepare(cam)
    if transparent:
        box = _bounds([p for fg in figures for p in fg.prims], ew + 3)
        region = _clip_box(box, 0, 0, w, h) if box else None
        if region is None:
            return Image.new("RGBA", (w, h), (0, 0, 0, 0))
        origin = region[:2]
        canvas = Image.new("RGBA", ((region[2] - region[0]) * ss, (region[3] - region[1]) * ss), (0, 0, 0, 0))
    else:
        base = _floor_image(cam, w, h, ss) if floor else Image.new("RGB", (w, h), BG)
        canvas, origin = base.resize((w * ss, h * ss), Image.NEAREST), (0, 0)
    pen = _Pen(canvas, ss)
    for b in solids:
        _draw_block(pen, cam, b, ew)
    for fg in figures:
        if fg.ghost is None:
            _draw_figure(canvas, ss, origin, fg, ew, solids, cam)
            continue
        box = _bounds(fg.prims, ew + 3)
        region = _clip_box(box, 0, 0, w, h) if box else None
        if region is None:
            continue
        layer = Image.new("RGBA", ((region[2] - region[0]) * ss, (region[3] - region[1]) * ss), (0, 0, 0, 0))
        _draw_figure(layer, ss, region[:2], fg, ew, solids, cam)
        faint = layer.getchannel("A").point(lambda a: int(a * GHOST_ALPHA + 0.5))
        canvas.paste(layer.convert("RGB"), (region[0] * ss, region[1] * ss), faint)
    out = canvas.reduce(ss)
    if transparent:
        full = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        full.paste(out, origin)
        return full
    return out


def _cast(shot, cast_ids):
    cast = shot.get("cast") or []
    chosen = [c for c in cast if cast_ids is None or c["id"] in cast_ids]
    return chosen, [c for c in cast if c not in chosen]


def render_pose_guide(shot: dict, f: float, size=(1536, 1024), cast_ids=None, onion=(), others="hide",
                      window=None) -> Image.Image:
    """The pose guide image for frame f from the staging camera (RGB, no text).

    cast_ids: cast members drawn solid (None = all). onion: other frames whose poses of those members are
    drawn first as faint desaturated ghosts. others: "ghost" draws unselected members as faint gray,
    "hide" omits them. window: the part of the shot frame to show ([x, y, w, h] frame pixels, see framing.py);
    by default the whole frame plus overscan.
    """
    chosen, rest = _cast(shot, cast_ids)
    cam = _camera(shot, f, size, window)
    figures = []
    if others == "ghost":
        figures += [_Figure(c, f, cam, "gray") for c in rest]
    for of in onion or ():
        if of != f:
            figures += [_Figure(c, of, cam, "onion") for c in chosen]
    figures += [_Figure(c, f, cam) for c in chosen]
    return _render(shot, f, size, figures, floor=True, blocks=True, cam=cam)


def render_layout(shot: dict, f: float, size=(1536, 1024), window=None) -> Image.Image:
    """Floor grid and layout blocks only, from the staging camera (RGB): the guide for background art."""
    return _render(shot, f, size, [], floor=True, blocks=True, cam=_camera(shot, f, size, window))


def render_mannequins(shot: dict, f: float, size=(1536, 1024), cast_ids=None, window=None) -> Image.Image:
    """The mannequins alone on a transparent background (RGBA): stand-ins for undrawn cels."""
    chosen, _ = _cast(shot, cast_ids)
    cam = _camera(shot, f, size, window)
    return _render(shot, f, size, [_Figure(c, f, cam) for c in chosen], floor=False, blocks=False, transparent=True,
                   cam=cam)


def block_bounds(shot: dict, obj: dict, f: float, W: int, H: int):
    """[x0, y0, x1, y1] in shot-frame pixels covering a layout block (None if it is partly behind the camera)."""
    b = _Block(obj)
    b.prepare(_camera(shot, f, (W, H), [0, 0, W, H]))
    return list(b.rect) if b.rect else None
