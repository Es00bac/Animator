"""The lit renderer: the 3D animatic in color, lit by the shot's lights (docs/design.md "Lit look").

  render(shot, f, size, ...) -> RGBA picture: sky, floor, layout blocks and mannequins, cel-shaded by the shot's lights at
  frame f, fogged, bloomed, with an outline round every character. The browser's twin is web/js/lit-cpu.js (the same arithmetic
  on the CPU, for tests and for browsers without WebGL) and lit-gl.js (WebGL2): change them together.

How it is made (so that a 1280 x 720 frame of six characters and sixty blocks takes about half a second):
  * Opaque blocks are painted far to near as polygons into an id picture at twice the resolution (Pillow draws them in C): every
    flat face has an id, a cylinder's side and a sphere an id of their own, solved exactly per pixel afterwards.
  * Characters are triangle meshes (lit_geom.Figure) rasterized into a z-buffer at the same resolution, so a block hides what
    is behind it and a limb hides another; each visible sample is shaded on its own.
  * Every pixel is the mean of its four samples; what a pixel's samples show is block, floor, sky or character. A pixel whose
    four samples are one block face is shaded once.
  * Light is added in a linear space (values squared). What does not change over a flat face (the cel steps of the key and fill
    lights) is worked out once per face; fog, the practical lights' pools, the sky and the floor are smooth, so they are worked out
    per pixel (the floor and the sky at half the resolution); the hard-edged steps (rim, highlights) per sample.
  * Arrays are worked on in chunks that stay in the processor's cache, and what a pixel needs of its face is fetched with one row
    of a table, not a dozen lookups: together that is several times faster than the plain way.
  * What does not depend on the rest runs on threads (numpy and Pillow let go of the interpreter lock in their loops): the floor and the sky
    and the characters' z-buffer while the blocks are painted, the characters' shading while the blocks are shaded. The same picture comes
    out whether it is done on one thread or on several (THREADS); on a machine with free cores that is a fifth of the time.
"""

import concurrent.futures
import math

import numpy as np
from PIL import Image, ImageDraw

from . import guide, guide_mesh, lit, lit_geom, rig

SS = 2
NEAR = guide_mesh.NEAR
BIG = 1e9
CH = 1 << 15

# The look's numbers; web/js/lit-data.js repeats them.
KEY_EDGE = (-0.02, 0.02)          # the key light's terminator, in N.L
FILL_EDGE = (-0.14, -0.08)        # the fill light wraps a little past it
RIM_FRES = (0.40, 0.48)           # rim highlight: where the surface turns away from the eye (1 - N.V)...
RIM_FACE = (-0.05, 0.25)          # ...and toward the rim light
RIM_BASE = 0.4                    # a rim light shows on any color: albedo * (1 - RIM_BASE) + RIM_BASE
SPEC_EDGE = (0.972, 0.982)        # a highlight is a hard disc: N.H above this
SKY_RIM = 0.30                    # characters get a little of the horizon's light on their edges
SKY_RIM_FRES = (0.55, 0.90)
OUTLINE = 0.55                    # the dark line round a character: how much it darkens
BLOOM_FROM = 0.72                 # (linear) brightness where a pixel starts to glow
BLOOM_GAIN = 1.5
FLOOR_SPEC = 0.35
FLOOR_SPEC_EDGE = (0.975, 0.998)      # the floor's sheen: a soft glow under each lamp and sign, like a wet street
GRID_ALPHA = 0.16
GRID_FADE = 45.0
GRID_SOFT = 2.0                   # a grid line is filtered over this many pixels (the floor is worked out at half the resolution)
CONTACT = 0.45                    # the dark pool under a character's feet
HAZE = 140.0                      # without fog the floor still fades into the horizon: 1 - exp(-d / HAZE)
SKY_LIFT = 0.7                    # the sky's elevation (sine) at which it reaches its top color
FOG_SKY_BAND = 0.25               # the sky's lowest part takes the fog's color
EYE_COLOR = lit_geom.EYE_COLOR
MOUTH_COLOR = (0.05, 0.016, 0.02)
TEETH_COLOR = (0.8, 0.76, 0.7)
MOUTHS = {"rest": ("rect", 0.24, 0.045, 0.0), "closed": ("rect", 0.2, 0.03, 0.0), "small": ("ellipse", 0.12, 0.055, 0.0),
          "wide": ("ellipse", 0.17, 0.10, 0.01), "round": ("ellipse", 0.085, 0.095, 0.01), "teeth": ("rect", 0.2, 0.04, 0.0),
          "ee": ("rect", 0.3, 0.05, 0.0)}
F1 = np.float32(1.0)


def _f32(x):
    return np.asarray(x, np.float32)


def sstep(a, b, x):
    t = (x - np.float32(a)) * np.float32(1.0 / (b - a))
    np.clip(t, 0.0, 1.0, out=t)
    return t * t * (np.float32(3.0) - np.float32(2.0) * t)


def _dot3(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _rows(table, idx):
    """Rows of a table for many indices, as (columns, K) contiguous arrays: one take instead of a lookup per column. When there are many
    more lookups than rows the table is turned on its side first, and each column is gathered along its own row (several times faster than
    taking whole rows and turning the answer over)."""
    if len(idx) >= len(table):
        return np.take(np.ascontiguousarray(table.T), idx, axis=1)
    return np.take(table, idx, axis=0).T.copy()


# The scene ---------------------------------------------------------------------------------------------------------------
class Scene:
    """What one render looks at: the camera and its pixel rays, the look, the lights worked out for shading."""

    def __init__(self, shot, f, size, window=None, camera=None):
        self.w, self.h = int(size[0]), int(size[1])
        self.camd = camera or rig.camera_at(shot, f)
        self.cam = guide._camera(shot, f, size, window, camera)
        self.E = np.array(self.cam.pos, float)
        self.right, self.up, self.fwd = (np.array(v, float) for v in (self.cam.right, self.cam.up, self.cam.fwd))
        self.focal = float(self.cam.focal)
        self.look = lit.effective_look(shot)
        self.lights = lit.lights_at(shot, f, self.camd)
        amb = np.zeros(3)
        lit_sum = np.zeros(3)
        n_amb = 0
        for L in self.lights:
            c = np.array(L["rgb"]) * L["intensity"]
            if L["role"] == "ambient":
                amb += c
                n_amb += 1
            elif L["role"] in ("key", "fill"):
                lit_sum += c
        if not n_amb:
            amb = np.array(self.look["ambient"])
        self.amb = amb
        self.expo = 1.0 / max(1.0, float((amb + lit_sum).max()))
        self.floor = float(self.E[1]) > 0.02
        self.inv_w = np.float32(1.0 / self.w)
        self.inv_f = np.float32(1.0 / self.focal)

    def xy(self, pix):
        """The view-plane coordinates (x right, y up, in units of the focal length) of the centers of flat pixel indices."""
        py = np.floor((pix + np.float32(0.5)) * self.inv_w)
        px = pix - py * np.float32(self.w)
        return ((px + np.float32(0.5 - self.cam.cx)) * self.inv_f, (np.float32(self.cam.cy - 0.5) - py) * self.inv_f)

    def rays(self, pix):
        """Unnormalized rays (right * x + up * y + fwd) through the centers of flat pixel indices: (rx, ry, rz, |r|)."""
        xs, ys = self.xy(pix.astype(np.float32))
        return self.rays_xy(xs, ys)

    def rays_xy(self, xs, ys):
        out = [xs * np.float32(self.right[k]) + ys * np.float32(self.up[k]) + np.float32(self.fwd[k]) for k in range(3)]
        rn = np.sqrt(xs * xs + ys * ys + F1)
        return out[0], out[1], out[2], rn


# Blocks ------------------------------------------------------------------------------------------------------------------
class Faces:
    """The faces the id picture has painted: kind 0 a flat face (a point on its plane and its normal), kind 1 a cylinder's side,
    kind 2 a sphere; `blk` the block each belongs to. After finish(): `plane` (faces, 4): the normal and n.(p - eye)."""

    def __init__(self):
        self.kind, self.blk, self.n, self.p = [], [], [], []
        self.key = {}    # (block, which face of it) -> face id

    def add(self, kind, blk, n=(0, 0, 0), p=(0, 0, 0), tag=None):
        self.kind.append(kind)
        self.blk.append(blk)
        self.n.append(n)
        self.p.append(p)
        self.key[(blk, tag)] = len(self.kind) - 1
        return len(self.kind) - 1

    def finish(self, eye):
        self.kind = np.array(self.kind, np.int8)
        self.blk = np.array(self.blk, np.int32)
        self.n = np.array(self.n, np.float64).reshape(-1, 3)
        self.p = np.array(self.p, np.float64).reshape(-1, 3)
        self.plane = np.concatenate([self.n, ((self.p - eye) * self.n).sum(axis=1, keepdims=True)], axis=1).astype(np.float32)


class Block(guide._Block):
    """A layout block with the look's color, emissive and opacity."""

    def __init__(self, o):
        super().__init__(o)
        look = lit.block_look(o)
        self.A, self.emissive, self.opacity = look["color"], look["emissive"], look["opacity"]
        self.spec = 0.0 if self.shape == "box" else 0.28
        self.holder = (o.get("held") or {}).get("cast_id")    # the character whose hand it is in (rig.object_at)


def _paint_order(blocks, cam):
    """The blocks far to near. As guide._block_order decides which of two blocks is in front (a face plane that separates them,
    seen from the camera's side), but ordered as a whole: a block is painted after every block it stands in front of, the farthest
    of those that wait for nothing first (a comparison sort goes wrong, and loses a lamp behind a wall, when the pairs it is given
    do not agree). Blocks that cut through each other have no plane between them: the nearer middle is painted last."""
    n = len(blocks)
    if n < 2:
        return list(blocks), []
    cen = np.array([b.center() for b in blocks])
    ax = np.array([[[b.rot[r][k] for r in range(3)] for k in range(3)] for b in blocks])        # (block, axis, xyz)
    hf = np.array([b.half() for b in blocks])
    eye = np.array(cam.pos)
    proj = np.einsum("oad,pd->oap", ax, cen)                                                   # the centers along each block's axes
    rad = (np.abs(np.einsum("oad,pkd->oapk", ax, ax)) * hf[None, None, :, :]).sum(axis=3)    # the half extent of each block along each axis
    own_c = np.einsum("oao->oa", proj)
    own_r = hf
    lo = own_c[:, :, None] + own_r[:, :, None] <= proj - rad                                   # the owner lies below the partner along the axis
    hi = proj + rad <= own_c[:, :, None] - own_r[:, :, None]
    where = ax @ eye                                                                           # the camera along each axis
    mid_lo = (own_c[:, :, None] + own_r[:, :, None] + proj - rad) / 2
    mid_hi = (proj + rad + own_c[:, :, None] - own_r[:, :, None]) / 2
    owner_front = np.where(lo, where[:, :, None] <= mid_lo, where[:, :, None] > mid_hi)        # the owner is the nearer of the two
    valid = lo | hi
    # for the pair (i, j): the axes of i first, then those of j; the first that separates them says who is in front
    v6 = np.concatenate([valid.transpose(0, 2, 1), valid.transpose(2, 0, 1)], axis=2)           # (i, j, 6): axes of i, then axes of j seen from i
    f6 = np.concatenate([owner_front.transpose(0, 2, 1), ~owner_front.transpose(2, 0, 1)], axis=2)
    first = v6.argmax(axis=2)
    rel = np.where(v6.any(axis=2), np.where(np.take_along_axis(f6, first[:, :, None], axis=2)[:, :, 0], 1, -1), 0)   # +1: i in front of j
    dist = np.linalg.norm(cen - eye, axis=1)
    after = [set(np.flatnonzero(rel[i] == 1)) for i in range(n)]       # painted before i: the blocks i stands in front of
    done, order = set(), []
    while len(order) < n:
        ready = [i for i in range(n) if i not in done and after[i] <= done]
        pick = max(ready or [i for i in range(n) if i not in done], key=lambda i: dist[i])
        done.add(pick)
        order.append(blocks[pick])
    return order, [(int(i), int(j)) for i, j in zip(*np.nonzero(np.triu(rel == 0, 1)))]


def _painter(scene, blocks, faces, ss=SS, box=None):
    """Paint the blocks (far to near) into an id picture: (h * ss, w * ss) int32, -1 where nothing is. `box` (x0, y0, x1, y1)
    paints only that part of the frame (the picture is as big as the part)."""
    cam = scene.cam
    x0, y0, x1, y1 = box or (0, 0, scene.w, scene.h)
    img = Image.new("I", ((x1 - x0) * ss, (y1 - y0) * ss), -1)
    d = ImageDraw.Draw(img)

    def poly(pts, fid):
        if len(pts) >= 3:
            d.polygon([((x - x0) * ss, (y - y0) * ss) for x, y in pts], fill=fid)

    index = {id(b): i for i, b in enumerate(blocks)}
    order, undecided = _paint_order(blocks, cam)
    for b in order:
        bi = index[id(b)]
        hx, hy, hz = b.half()
        nrm = lambda v: guide._mv(b.rot, v)   # noqa: E731
        if b.shape == "box":
            c = [b.world((sx * hx, y, sz * hz)) for y in (0, 2 * hy) for sx, sz in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
            for k, (idx, n) in enumerate((((0, 3, 2, 1), (0, -1, 0)), ((3, 2, 6, 7), (0, 0, 1)), ((0, 1, 5, 4), (0, 0, -1)),
                                          ((1, 2, 6, 5), (1, 0, 0)), ((0, 3, 7, 4), (-1, 0, 0)), ((4, 5, 6, 7), (0, 1, 0)))):
                pts = [c[i] for i in idx]
                wn = nrm(n)
                if guide._dot(wn, tuple(cam.pos[i] - pts[0][i] for i in range(3))) <= 0:
                    continue
                poly(cam.polygon(pts), faces.add(0, bi, wn, pts[0], k))
        elif b.shape == "cylinder":
            angles = [2 * math.pi * i / 40 for i in range(40)]
            cs = [b.world((hx * math.cos(a), y, hz * math.sin(a))) for y in (0, 2 * hy) for a in angles]
            sil = guide._hull(cam.polygon(cs[:40]) + cam.polygon(cs[40:]))
            poly(sil, faces.add(1, bi, tag="side"))
            up = nrm((0, 1, 0))
            top = b.world((0, 2 * hy, 0))
            if guide._dot(up, tuple(cam.pos[i] - top[i] for i in range(3))) > 0:
                poly(cam.polygon(cs[40:]), faces.add(0, bi, up, top, "top"))
            bot = b.world((0, 0, 0))
            if guide._dot(up, tuple(cam.pos[i] - bot[i] for i in range(3))) < 0:
                poly(cam.polygon(cs[:40]), faces.add(0, bi, tuple(-v for v in up), bot, "bottom"))
        else:
            ell = guide._ellipsoid(cam, b.world((0, hy, 0)), b.rot, (hx, hy, hz))
            if ell:
                poly(ell["pts"], faces.add(2, bi, tag="sphere"))
    out = np.array(img)
    if undecided and box is None:
        _resolve_pairs(scene, blocks, faces, out, undecided, ss)
    return out


def _block_tris(b, bi, key):
    """The triangles (world positions, (T, 3, 3)) of the faces of block b that were painted, each with its face id ((T,)): what a z-buffer needs
    to say which of two blocks that cut through each other is in front at a sample."""
    hx, hy, hz = b.half()
    R, pos = np.asarray(b.rot, float), np.asarray(b.pos, float)
    world = lambda local: np.asarray(local, float) @ R.T + pos   # noqa: E731
    tris, fids = [], []
    if b.shape == "box":
        c = world([(sx * hx, y, sz * hz) for y in (0, 2 * hy) for sx, sz in ((-1, -1), (1, -1), (1, 1), (-1, 1))])
        for k, idx in enumerate(((0, 3, 2, 1), (3, 2, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (0, 3, 7, 4), (4, 5, 6, 7))):
            if (bi, k) in key:
                tris += [c[[idx[0], idx[1], idx[2]]], c[[idx[0], idx[2], idx[3]]]]
                fids += [key[(bi, k)]] * 2
    elif b.shape == "cylinder":
        ang = np.arange(40) * (2 * math.pi / 40)
        zero = np.zeros(40)
        lo, hi = world(np.stack([hx * np.cos(ang), zero, hz * np.sin(ang)], axis=1)), world(np.stack([hx * np.cos(ang), zero + 2 * hy, hz * np.sin(ang)], axis=1))
        nxt = (np.arange(40) + 1) % 40
        per, ids = [], []   # for each ring segment i, in this order: the two triangles of its side, one of the top, one of the bottom
        if (bi, "side") in key:
            per += [np.stack([lo, lo[nxt], hi[nxt]], axis=1), np.stack([lo, hi[nxt], hi], axis=1)]
            ids += [key[(bi, "side")]] * 2
        if (bi, "top") in key:
            per.append(np.stack([np.broadcast_to(world([(0, 2 * hy, 0)])[0], hi.shape), hi, hi[nxt]], axis=1))
            ids.append(key[(bi, "top")])
        if (bi, "bottom") in key:
            per.append(np.stack([np.broadcast_to(world([(0, 0, 0)])[0], lo.shape), lo, lo[nxt]], axis=1))
            ids.append(key[(bi, "bottom")])
        if per:
            tris.append(np.stack(per, axis=1).reshape(-1, 3, 3))
            fids.append(np.tile(np.array(ids, np.int64), 40))
    elif (bi, "sphere") in key:
        n_lat, n_lon = 16, 32
        phi = (math.pi * np.arange(n_lat + 1) / n_lat)[:, None]
        th = (2 * math.pi * np.arange(n_lon) / n_lon)[None, :]
        P = world(np.stack([hx * np.sin(phi) * np.cos(th), hy + hy * np.cos(phi) + 0 * th, hz * np.sin(phi) * np.sin(th)], axis=-1).reshape(-1, 3)).reshape(n_lat + 1, n_lon, 3)
        nxt = (np.arange(n_lon) + 1) % n_lon
        for i in range(n_lat):   # (per ring of cells: for each cell the triangle on its upper left, then the one on its lower right)
            up = np.stack([P[i], P[i + 1], P[i][nxt]], axis=1)
            down = np.stack([P[i][nxt], P[i + 1], P[i + 1][nxt]], axis=1)
            both = np.stack([up, down], axis=1)
            tris.append(both[:, 1:] if i == 0 else both[:, :1] if i == n_lat - 1 else both)
            tris[-1] = tris[-1].reshape(-1, 3, 3)
            fids.append(np.full(len(tris[-1]), key[(bi, "sphere")], np.int64))
    if not tris:
        return np.zeros((0, 3, 3)), np.zeros(0, np.int64)
    flat = [t if t.ndim == 3 else t[None] for t in tris]
    return np.concatenate(flat), np.concatenate([np.atleast_1d(np.asarray(f, np.int64)) for f in fids])


def _resolve_pairs(sc, blocks, faces, ids2, pairs, ss):
    """Blocks that cut through each other have no plane between them, so painting one over the other is wrong where they meet.
    Where their screen boxes overlap the two are rasterized again into a z-buffer and the nearer face wins, sample by sample
    (only where one of the two is what the id picture shows)."""
    cam = sc.cam
    for i, j in pairs:
        bi, bj = blocks[i], blocks[j]
        if bi.rect is None or bj.rect is None:
            continue
        x0, y0 = max(0, int(max(bi.rect[0], bj.rect[0])) - 1), max(0, int(max(bi.rect[1], bj.rect[1])) - 1)
        x1, y1 = min(sc.w, math.ceil(min(bi.rect[2], bj.rect[2])) + 1), min(sc.h, math.ceil(min(bi.rect[3], bj.rect[3])) + 1)
        if x1 <= x0 or y1 <= y0:
            continue
        parts = [_block_tris(b, k, faces.key) for b, k in ((bi, i), (bj, j))]
        tri, fids = np.concatenate([t for t, _ in parts]), np.concatenate([f for _, f in parts])
        if not len(tri):
            continue
        rel = tri - np.array(cam.pos)
        cs = rel @ np.array([cam.right, cam.up, cam.fwd]).T
        keep = np.flatnonzero((cs[..., 2] > NEAR).all(axis=1))
        if not len(keep):
            continue
        cs, fids = cs[keep], np.array(fids, np.int32)[keep]
        k = cam.focal * ss / cs[..., 2]
        u = cam.cx * ss + cs[..., 0] * k - x0 * ss
        v = cam.cy * ss - cs[..., 1] * k - y0 * ss
        W2, H2 = (x1 - x0) * ss, (y1 - y0) * ss
        zb = np.zeros((H2, W2), np.float32)
        ib = np.full((H2, W2), -1, np.int32)
        ylo = np.maximum(np.ceil(v.min(axis=1) - 0.5), 0).astype(np.intp)
        yhi = np.minimum(np.ceil(v.max(axis=1) - 0.5), H2).astype(np.intp)
        _raster(zb, ib, u, v, 1.0 / cs[..., 2], ylo, yhi, W2)
        target = ids2[y0 * ss:y1 * ss, x0 * ss:x1 * ss]
        mine = np.isin(target, [f for (b, _t), f in faces.key.items() if b in (i, j)])
        sel = (ib >= 0) & mine
        target[sel] = fids[ib[sel]]


class Entries:
    """What every pixel shows, as (pixel, id) entries: a pixel whose samples are all the same is one entry of weight 1 (the first
    `n_int` entries); any other (an edge) has an entry of weight 1/SS^2 for each of its samples that is not a character (-2).
    `epix` are the edge pixels and `epos` the position of each edge entry's pixel among them."""

    def __init__(self, ids2, ss=SS):
        H2, W2 = ids2.shape
        h, w = H2 // ss, W2 // ss
        s = [ids2[i::ss, j::ss] for i in range(ss) for j in range(ss)]
        same = s[0] == s[1]
        for k in s[2:]:
            same &= k == s[0]
        inter = np.flatnonzero((same & (s[0] >= -1)).ravel())
        edge = np.flatnonzero((~same).ravel())
        pix, ids, pos = [inter], [s[0].ravel()[inter]], []
        for k in s:
            v = k.ravel()[edge]
            keep = np.flatnonzero(v >= -1)
            pix.append(edge[keep])
            ids.append(v[keep])
            pos.append(keep)
        self.n_int = len(inter)
        self.pix = np.concatenate(pix)
        self.ids = np.concatenate(ids).astype(np.int32)
        self.epix = edge
        self.epos = np.concatenate(pos) if pos else np.zeros(0, np.intp)
        self.wt = np.float32(1.0 / (ss * ss))
        self.w, self.h = w, h

    def subset(self, keep):
        """The entries at positions `keep` (sorted)."""
        sub = Entries.__new__(Entries)
        sub.__dict__.update(self.__dict__)
        ni = int((keep < self.n_int).sum())
        sub.pix, sub.ids, sub.n_int = self.pix[keep], self.ids[keep], ni
        sub.epos = self.epos[keep[ni:] - self.n_int]
        return sub


def _block_hits(sc, blocks, faces, ids, rays):
    """The camera depth z (along the view axis) and unit normal N (3, K) of what the ids show at the rays (ids >= 0): a flat face by
    its plane, a cylinder's side and a sphere by the ray against the shape."""
    rx, ry, rz, rn = rays
    pl = _rows(faces.plane, ids)
    den = pl[0] * rx + pl[1] * ry + pl[2] * rz
    z = pl[3] / np.where(np.abs(den) < 1e-9, np.float32(1e-9), den)
    N = pl[:3]
    kind = faces.kind[ids]
    rnd = np.flatnonzero(kind > 0)
    if len(rnd):
        blk = faces.blk[ids]
        for bi in np.unique(blk[rnd]):
            b = blocks[bi]
            sel = rnd[blk[rnd] == bi]
            r = np.stack([rx[sel], ry[sel], rz[sel]]).astype(np.float64)
            inv = np.array(b.inv)
            o = inv @ (sc.E - np.array(b.pos))
            d = inv @ r
            hx, hy, hz = b.half()
            if b.shape == "sphere":
                rad = np.array([hx, hy, hz])
                oo = (o - np.array([0, hy, 0])) / rad
                dd = d / rad[:, None]
                A = (dd * dd).sum(0)
                B = 2 * (dd * oo[:, None]).sum(0)
                C = float(oo @ oo) - 1.0
                disc = B * B - 4 * A * C
                t = np.where(disc > 0, (-B - np.sqrt(np.maximum(disc, 0.0))) / (2 * A), -B / (2 * A))
                nl = ((o[:, None] + d * t) - np.array([0, hy, 0])[:, None]) / (rad[:, None] ** 2)
            else:
                ox, oz = o[0] / hx, o[2] / hz
                dx, dz = d[0] / hx, d[2] / hz
                A = np.maximum(dx * dx + dz * dz, 1e-12)
                B = 2 * (dx * ox + dz * oz)
                C = ox * ox + oz * oz - 1.0
                disc = B * B - 4 * A * C
                t = np.where(disc > 0, (-B - np.sqrt(np.maximum(disc, 0.0))) / (2 * A), -B / (2 * A))
                loc = o[:, None] + d * t
                nl = np.stack([loc[0] / (hx * hx), np.zeros_like(t), loc[2] / (hz * hz)])
            nw = np.array(b.rot) @ nl
            nw /= np.maximum(np.sqrt((nw * nw).sum(0)), 1e-12)
            z[sel] = t
            N[:, sel] = nw
    return z, N


# Surfaces ----------------------------------------------------------------------------------------------------------------
def light_coef(L, expo):
    """The color a light adds to what it lights: its color times its intensity (times the exposure for key and fill)."""
    k = L["intensity"] * (expo if L["role"] in ("key", "fill") else 1.0)
    return np.array(L["rgb"]) * k


def shade(sc, P, N, V, A, sp, figure=False, rim=False, spec_edge=SPEC_EDGE):
    """The light on surfaces: P positions (3, K), N unit normals, V unit vectors to the eye, A albedo (3, K), sp specular strength
    (K). Returns linear rgb (3, K): the shadow color (ambient), each key and fill light as a hard step, each practical light as a
    step with the falloff of a lamp, a hard highlight disc for key and practical lights, on round things (rim) a crisp rim
    highlight from each rim light, and on a character a little of the horizon on its edges."""
    irr = np.empty_like(N)
    irr[:] = _f32(sc.amb * sc.expo)[:, None]
    spec = None
    fres = None
    for L in sc.lights:
        role = L["role"]
        if role == "ambient":
            continue
        c = _f32(light_coef(L, sc.expo))
        if L["dir"] is not None:
            ld = [np.float32(v) for v in L["dir"]]
            ndl = N[0] * ld[0] + N[1] * ld[1] + N[2] * ld[2]
            ldir = ld
            d2 = None
        else:
            lp = L["pos"]
            dv = [np.float32(lp[k]) - P[k] for k in range(3)]
            d2 = dv[0] * dv[0] + dv[1] * dv[1] + dv[2] * dv[2]
            inv = F1 / np.sqrt(np.maximum(d2, np.float32(1e-8)))
            ldir = [dv[k] * inv for k in range(3)]
            ndl = N[0] * ldir[0] + N[1] * ldir[1] + N[2] * ldir[2]
        if role == "rim":
            if not rim:
                continue
            if fres is None:
                fres = F1 - np.clip(_dot3(N, V), 0.0, 1.0)
            m = sstep(*RIM_FRES, fres) * sstep(*RIM_FACE, ndl)
            spec = (spec if spec is not None else 0) + (A * np.float32(1 - RIM_BASE) + np.float32(RIM_BASE)) * m * c[:, None]
            continue
        step = sstep(*(FILL_EDGE if role == "fill" else KEY_EDGE), ndl)
        if role == "practical" and d2 is not None:
            step = step * (F1 / (F1 + d2 * np.float32(1.0 / (L["radius"] ** 2))))
        irr += c[:, None] * step
        if sp is not None and role in ("key", "practical"):
            H = [ldir[k] + V[k] for k in range(3)]
            hn = F1 / np.sqrt(np.maximum(H[0] * H[0] + H[1] * H[1] + H[2] * H[2], np.float32(1e-8)))
            ndh = (N[0] * H[0] + N[1] * H[1] + N[2] * H[2]) * hn
            hl = sstep(*spec_edge, ndh) * step * sp
            spec = (spec if spec is not None else 0) + c[:, None] * hl
    rgb = A * irr
    if spec is not None:
        rgb += spec
    if figure:
        if fres is None:
            fres = F1 - np.clip(_dot3(N, V), 0.0, 1.0)
        r = sstep(*SKY_RIM_FRES, fres) * np.float32(SKY_RIM)
        rgb += _f32(sc.look["sky_hor"])[:, None] * (A * np.float32(0.6) + np.float32(0.4)) * r
    return rgb


def fog_mix(sc, rgb, dist):
    fog = sc.look["fog"]
    if not fog:
        return rgb
    t = sstep(fog["near"], fog["far"], dist)
    fc = _f32(fog["color"])[:, None]
    return rgb + (fc - rgb) * t


def head_paint(A, sp, s, rows):
    """Paint the heads' own pixels (those whose material kind is 1) from their unit-sphere direction s (3, K): the hair over the
    back and the crown, two eyes (a bar while they are shut) and the mouth, over the skin. Returns the new albedo and specular
    strength."""
    x, y, z = s
    hair = np.maximum(F1 - sstep(-0.17, -0.13, z), sstep(0.53, 0.57, y) * (F1 - sstep(0.33, 0.37, z)))
    A = A + (rows[6:9] - A) * hair
    sp = sp + (rows[11] - sp) * hair
    on = sstep(0.78, 0.82, z)
    shut = rows[10] > 0.5
    eyes = np.zeros_like(z)
    for ex, ey, ez in lit_geom.EYE_DIRS:
        n = math.sqrt(ex * ex + ey * ey + ez * ez)
        ex, ey, ez = ex / n, ey / n, ez / n
        dist = np.sqrt((x - np.float32(ex)) ** 2 + (y - np.float32(ey)) ** 2 + (z - np.float32(ez)) ** 2)
        dot = F1 - sstep(0.065, 0.095, dist)
        bar = (F1 - sstep(0.075, 0.095, np.abs(x - np.float32(ex)))) * (F1 - sstep(0.012, 0.022, np.abs(y - np.float32(ey))))
        eyes = np.maximum(eyes, np.where(shut, bar, dot))
    A = A + (_f32(EYE_COLOR)[:, None] - A) * (eyes * on)
    code = rows[9]
    mx, my = x, y + np.float32(0.47)       # the resting line of the mouth sits 0.47 below the middle of the face
    sd = np.full_like(z, 9.0)
    teeth = np.zeros_like(z)
    for shape, (kind, a, b, dy) in MOUTHS.items():
        sel = code == lit_geom.MOUTH[shape]
        if not sel.any():
            continue
        if kind == "rect":
            d = np.maximum(np.abs(mx[sel]) - np.float32(a), np.abs(my[sel]) - np.float32(b))
        else:
            d = (np.sqrt((mx[sel] / np.float32(a)) ** 2 + ((my[sel] - np.float32(dy)) / np.float32(b)) ** 2) - F1) * np.float32(min(a, b))
        sd[sel] = d
        if shape == "teeth":
            teeth[sel] = F1 - sstep(-0.006, 0.006, np.maximum(np.abs(mx[sel]) - np.float32(0.17), np.abs(my[sel]) - np.float32(0.012)))
    mouth = (F1 - sstep(-0.008, 0.008, sd)) * on
    A = A + (_f32(MOUTH_COLOR)[:, None] - A) * mouth
    A = A + (_f32(TEETH_COLOR)[:, None] - A) * (teeth * on)
    return A, sp


# Flat faces: per face what does not change over it ------------------------------------------------------------------------
class FlatTables:
    """For every face: the plane in the camera's terms (a, b, c: n.right, n.up, n.fwd, and h = n.(p - eye), so that the depth at a
    pixel (x, y) is h / (a x + b y + c)), the color it has under the key, fill and ambient light (albedo already in it, emissive
    taken in) and, for each practical lamp, the color it adds at full strength where that lamp reaches. One table, so that a
    pixel fetches all of it with one row."""

    def __init__(self, sc, faces, blocks):
        n, p, blk = faces.n, faces.p, faces.blk
        A = np.array([b.A for b in blocks]).reshape(-1, 3)[blk]
        em = np.array([b.emissive for b in blocks])[blk]
        tone = np.tile(sc.amb * sc.expo, (len(n), 1))
        self.lamps, cols = [], []
        for L in sc.lights:
            role = L["role"]
            if role not in ("key", "fill", "practical"):
                continue
            if L["dir"] is not None:
                ld = np.array(L["dir"])[None, :]
            else:
                dv = np.array(L["pos"])[None, :] - p
                ld = dv / np.maximum(np.sqrt((dv * dv).sum(axis=1, keepdims=True)), 1e-9)
            ndl = (n * ld).sum(axis=1)
            edge = FILL_EDGE if role == "fill" else KEY_EDGE
            t = np.clip((ndl - edge[0]) / (edge[1] - edge[0]), 0, 1)
            step = t * t * (3 - 2 * t)
            coef = light_coef(L, sc.expo)
            if role == "practical" and L["dir"] is None:
                self.lamps.append(L)
                cols.append((1 - em)[:, None] * A * coef[None, :] * step[:, None])
            else:
                tone += coef[None, :] * step[:, None]
        base = A * ((1 - em)[:, None] * tone + em[:, None])
        self.table = np.concatenate([(n @ sc.right)[:, None], (n @ sc.up)[:, None], (n @ sc.fwd)[:, None],
                                     ((p - sc.E) * n).sum(axis=1)[:, None], base] + cols, axis=1).astype(np.float32)


def _flat_chunk(sc, tab, pix, fid):
    """Linear rgb, depth z and distance of flat faces at the pixel centers."""
    xs, ys = sc.xy(pix.astype(np.float32))
    r = _rows(tab.table, fid)
    z = r[3] / (r[0] * xs + r[1] * ys + r[2])
    dist = z * np.sqrt(xs * xs + ys * ys + F1)
    rgb = r[4:7]
    if tab.lamps:
        zz = dist * dist
        for i, L in enumerate(tab.lamps):
            D = np.array(L["pos"]) - sc.E
            k = np.float32(1.0 / (L["radius"] ** 2))
            a = (xs * np.float32(D @ sc.right) + ys * np.float32(D @ sc.up) + np.float32(D @ sc.fwd)) * z
            att = F1 / (F1 + (np.float32(D @ D) - np.float32(2.0) * a + zz) * k)
            rgb = rgb + r[7 + 3 * i:10 + 3 * i] * att
    return fog_mix(sc, rgb, dist), z


# Sky and floor ------------------------------------------------------------------------------------------------------------
def sky_color(sc, ry, rn):
    """The sky along rays (3, K): the horizon color to the top color by the sine of the elevation; its lowest part takes the fog's."""
    e = ry / rn
    t = np.clip(e * np.float32(1.0 / SKY_LIFT), 0.0, 1.0)
    t = t * t * (np.float32(3.0) - np.float32(2.0) * t)
    top, hor = _f32(sc.look["sky_top"])[:, None], _f32(sc.look["sky_hor"])[:, None]
    rgb = hor + (top - hor) * t
    fog = sc.look["fog"]
    if fog:
        band = F1 - sstep(0.0, FOG_SKY_BAND, e)
        rgb = rgb + (_f32(fog["color"])[:, None] - rgb) * band
    return rgb


def floor_color(sc, rays, figures, focal_scale=1.0):
    """The floor along rays that point down: (rgb (3, K), z). Its own light (the cel steps on an upward normal, the practical
    lights' pools and sheen), the 1 m grid, the dark pool under every character, and haze (or the fog) with distance."""
    rx, ry, rz, rn = rays
    E = sc.E
    t = np.float32(-E[1]) / ry
    P = np.stack([np.float32(E[0]) + rx * t, np.zeros_like(t), np.float32(E[2]) + rz * t])
    V = np.stack([-rx / rn, -ry / rn, -rz / rn])
    N = np.zeros_like(P)
    N[1] = 1.0
    A = np.empty_like(P)
    A[:] = _f32(sc.look["ground"])[:, None]
    rgb = shade(sc, P, N, V, A, np.full(len(t), np.float32(FLOOR_SPEC)), spec_edge=FLOOR_SPEC_EDGE)
    dist = t * rn
    gx = np.abs(P[0] - np.floor(P[0] + np.float32(0.5)))
    gz = np.abs(P[2] - np.floor(P[2] + np.float32(0.5)))
    fp = dist * np.float32(focal_scale / sc.focal) / np.maximum(-ry / rn, np.float32(0.2))
    line = np.maximum(np.clip(F1 - gx / (np.float32(0.8) * fp), 0.0, 1.0), np.clip(F1 - gz / (np.float32(0.8) * fp), 0.0, 1.0))
    fade = np.clip(F1 - dist * np.float32(1.0 / GRID_FADE), 0.0, 1.0)
    rgb *= F1 - np.float32(GRID_ALPHA) * line * fade
    for fg in figures:   # (a pool is only under a character: the pixels farther than 5 radii from its feet are what exp(-25) leaves untouched)
        r = 0.3 * fg.height / 1.7
        d2 = (P[0] - np.float32(fg.pos[0])) ** 2 + (P[2] - np.float32(fg.pos[2])) ** 2
        near = np.flatnonzero(d2 < np.float32(25.0 * r * r))
        if len(near):
            rgb[:, near] *= F1 - np.float32(CONTACT) * np.exp(-d2[near] * np.float32(1.0 / (r * r)))
    if sc.look["fog"]:
        rgb = fog_mix(sc, rgb, dist)
    else:
        haze = F1 - np.exp(-dist * np.float32(1.0 / HAZE))
        rgb = rgb + (_f32(sc.look["sky_hor"])[:, None] - rgb) * haze
    return rgb, t


def background(sc, figures):
    """The floor and the sky of the whole frame: rows (h*w, 4) of rgb and depth, worked out at half the resolution and scaled
    up (both are smooth), so the floor costs a quarter of what it would."""
    h, w = sc.h, sc.w
    h2, w2 = (h + 1) // 2, (w + 1) // 2
    xs = ((np.arange(w2, dtype=np.float32) + 0.5) * np.float32(w / w2) - np.float32(sc.cam.cx)) / np.float32(sc.focal)
    ys = -((np.arange(h2, dtype=np.float32) + 0.5) * np.float32(h / h2) - np.float32(sc.cam.cy)) / np.float32(sc.focal)
    n = h2 * w2
    out = np.empty((4, n), np.float32)
    for a in range(0, n, CH):
        iy, ix = np.divmod(np.arange(a, min(n, a + CH)), w2)
        rx, ry, rz, rn = sc.rays_xy(xs[ix], ys[iy])
        down = (ry < -1e-5) if sc.floor else np.zeros(len(ix), bool)
        fl, sk = np.flatnonzero(down), np.flatnonzero(~down)
        if len(fl):
            rgb, t = floor_color(sc, tuple(v[fl] for v in (rx, ry, rz, rn)), figures, focal_scale=GRID_SOFT)
            out[:3, a + fl] = rgb
            out[3, a + fl] = t
        if len(sk):
            out[:3, a + sk] = sky_color(sc, ry[sk], rn[sk])
            out[3, a + sk] = BIG
    img = np.empty((h, w, 4), np.float32)
    for c in range(4):
        img[..., c] = np.asarray(Image.fromarray(out[c].reshape(h2, w2), "F").resize((w, h), Image.BILINEAR), np.float32)
    return img.reshape(h * w, 4)


# Painting ----------------------------------------------------------------------------------------------------------------
def _paint_base(sc, blocks, faces, ent, acc, zmap, emap, bg):
    """Shade the entries (blocks, floor, sky) and put them into acc (3, h*w); zmap gets the depth and emap how much glows (both
    optional)."""
    n, n_int = len(ent.pix), ent.n_int
    n_edge = n - n_int
    e_rgb = np.zeros((3, n_edge), np.float32)
    e_z = np.zeros(n_edge, np.float32) if zmap is not None else None
    e_em = np.zeros(n_edge, np.float32) if emap is not None else None
    tab = FlatTables(sc, faces, blocks) if len(faces.kind) else None
    kind = np.where(ent.ids >= 0, faces.kind[np.maximum(ent.ids, 0)], -1) if len(faces.kind) else np.full(n, -1, np.int8)
    em_blk = np.array([b.emissive for b in blocks], np.float32)
    bl_tab = np.array([[*b.A, b.emissive, b.spec] for b in blocks], np.float32).reshape(-1, 5)
    for which in (0, 1, -1):       # flat faces, round ones, the sky and floor
        idx = np.flatnonzero(kind == which) if which >= 0 else np.flatnonzero(kind < 0)
        if which == 1:
            idx = np.flatnonzero(kind > 0)
        cut = int(np.searchsorted(idx, n_int))
        for part, interior in ((idx[:cut], True), (idx[cut:], False)):
            for lo in range(0, len(part), CH):
                sel = part[lo:lo + CH]
                pix, ids = ent.pix[sel], ent.ids[sel]
                k = len(sel)
                em = None
                if which == 0:
                    rgb, z = _flat_chunk(sc, tab, pix, ids)
                    if emap is not None:
                        em = em_blk[faces.blk[ids]]
                elif which == 1:
                    r = sc.rays(pix)
                    z, N = _block_hits(sc, blocks, faces, ids, r)
                    rx, ry, rz, rn = r
                    P = np.stack([np.float32(sc.E[0]) + rx * z, np.float32(sc.E[1]) + ry * z, np.float32(sc.E[2]) + rz * z])
                    V = np.stack([-rx / rn, -ry / rn, -rz / rn])
                    bl = _rows(bl_tab, faces.blk[ids])
                    col = shade(sc, P, N, V, bl[:3], bl[4], rim=True)
                    col = col + (bl[:3] - col) * bl[3]
                    rgb = fog_mix(sc, col, z * rn)
                    em = bl[3]
                else:
                    g = _rows(bg, pix)
                    rgb, z = g[:3], g[3]
                if interior:
                    for c in range(3):
                        acc[c][pix] = rgb[c]
                    if zmap is not None:
                        zmap[pix] = z
                    if emap is not None and em is not None:
                        emap[pix] = em
                else:
                    a = sel - n_int
                    e_rgb[:, a] = rgb
                    if e_z is not None:
                        e_z[a] = z
                    if e_em is not None and em is not None:
                        e_em[a] = em
    if n_edge:
        ne = len(ent.epix)
        for c in range(3):
            acc[c][ent.epix] += np.bincount(ent.epos, weights=e_rgb[c], minlength=ne).astype(np.float32) * ent.wt
        if zmap is not None:
            zmap[ent.epix] += np.bincount(ent.epos, weights=e_z, minlength=ne).astype(np.float32) * ent.wt
        if emap is not None:
            emap[ent.epix] += np.bincount(ent.epos, weights=e_em, minlength=ne).astype(np.float32) * ent.wt


def _paint_glass(sc, b, rgb, zref):
    """Blend one see-through block over the picture where it is nearer than what is there."""
    w = sc.w
    box = _screen_box(sc, b)
    if box is None:
        return
    x0, y0, x1, y1 = box
    faces = Faces()
    ids2 = _painter(sc, [b], faces, box=box)
    faces.finish(sc.E)
    ent = Entries(ids2)
    bw = x1 - x0
    keep = np.flatnonzero(ent.ids >= 0)
    if not len(keep):
        return
    pix, ids = ent.pix[keep], ent.ids[keep]
    wt = np.where(keep < ent.n_int, np.float32(1.0), ent.wt).astype(np.float32)
    gp = (pix // bw + y0) * w + (pix % bw + x0)
    rays = sc.rays(gp)
    z, N = _block_hits(sc, [b], faces, ids, rays)
    near = np.flatnonzero(z < zref[gp] + np.float32(1e-4))
    if not len(near):
        return
    gp, z, N, wt = gp[near], z[near], N[:, near], wt[near]
    rx, ry, rz, rn = (a[near] for a in rays)
    P = np.stack([np.float32(sc.E[0]) + rx * z, np.float32(sc.E[1]) + ry * z, np.float32(sc.E[2]) + rz * z])
    V = np.stack([-rx / rn, -ry / rn, -rz / rn])
    A = np.empty_like(P)
    A[:] = _f32(b.A)[:, None]
    col = shade(sc, P, N, V, A, np.full(len(near), np.float32(b.spec)), rim=b.shape != "box")
    col = col + (A - col) * np.float32(b.emissive)
    col = fog_mix(sc, col, z * rn)
    a = wt * np.float32(b.opacity)
    u, inv = np.unique(gp, return_inverse=True)
    cov = np.bincount(inv, weights=a, minlength=len(u)).astype(np.float32)
    flat = rgb.reshape(3, -1)
    for c in range(3):
        flat[c][u] = flat[c][u] * (F1 - cov) + np.bincount(inv, weights=col[c] * a, minlength=len(u)).astype(np.float32)


def _screen_box(sc, b):
    if b.rect is None:
        return (0, 0, sc.w, sc.h)
    x0, y0, x1, y1 = b.rect
    x0, y0, x1, y1 = max(0, int(x0) - 1), max(0, int(y0) - 1), min(sc.w, math.ceil(x1) + 1), min(sc.h, math.ceil(y1) + 1)
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


# The characters ----------------------------------------------------------------------------------------------------------
def _raster(zb, ib, u, v, iz, ylo, yhi, W, budget=1 << 19):
    """A z-buffer for triangles: u, v (T, 3) sample coordinates, iz (T, 3) inverse depths. Every covered sample of every triangle
    becomes a fragment (made together, not one triangle at a time); the nearest fragment per sample wins (ufunc.at) and its
    triangle is written. Same coverage rule as guide_mesh._raster, which this replaces for the lit look."""
    T = len(u)
    nrows, start, yc, j0, j1 = guide_mesh._rows(u, v, ylo, yhi, W)
    x0, y0 = u[:, 0], v[:, 0]
    dx1, dy1, dx2, dy2 = u[:, 1] - x0, v[:, 1] - y0, u[:, 2] - x0, v[:, 2] - y0
    area = dx1 * dy2 - dx2 * dy1
    ok = np.abs(area) > 0.02
    area = np.where(ok, area, 1.0)
    d1, d2 = iz[:, 1] - iz[:, 0], iz[:, 2] - iz[:, 0]
    pa, pb = (d1 * dy2 - d2 * dy1) / area, (d2 * dx1 - d1 * dx2) / area
    tri = np.repeat(np.arange(T), nrows)
    cnt = np.maximum(j1 - j0, 0) * ok[tri]
    row_y = ylo[tri] + (np.arange(len(tri)) - start[tri])
    row_iz = iz[tri, 0] + pb[tri] * (yc - y0[tri]) + pa[tri] * (j0 + 0.5 - x0[tri])    # inverse depth at the row's first sample
    row_pa = pa[tri]
    row_idx = row_y * W + j0
    zf, bf = zb.reshape(-1), ib.reshape(-1)
    csum = np.cumsum(cnt)
    if not len(csum) or csum[-1] == 0:
        return
    cuts = np.searchsorted(csum, np.arange(budget, csum[-1] + budget, budget))
    r0 = 0
    for r1 in list(dict.fromkeys(min(int(c) + 1, len(cnt)) for c in cuts)) + [len(cnt)]:
        if r1 <= r0:
            continue
        c = cnt[r0:r1]
        F = int(c.sum())
        if F:
            off = np.cumsum(c) - c
            within = np.arange(F) - np.repeat(off, c)
            idx = np.repeat(row_idx[r0:r1], c) + within
            izf = (np.repeat(row_iz[r0:r1], c) + np.repeat(row_pa[r0:r1], c) * within).astype(np.float32)
            np.maximum.at(zf, idx, izf)
            win = izf >= zf[idx]
            bf[idx[win]] = np.repeat(tri[r0:r1], c)[win]
        r0 = r1


def _figure_raster(sc, figures):
    """Rasterize the characters into a z-buffer at SS x the resolution (they do not look at the blocks: that is _figure_cull). Returns the
    visible samples and what shading needs of them, or None when nothing shows."""
    cam, ss = sc.cam, SS
    w, h = sc.w, sc.h
    tri, nrm, sph, mat, tabs = [], [], [], [], []
    base = 0
    for fg in figures:
        if not len(fg.tri):
            continue
        tri.append(fg.tri)
        nrm.append(fg.nrm)
        sph.append(fg.sph)
        mat.append(fg.mat + base)
        tabs.append(fg.table)
        base += len(fg.table)
    if not tri:
        return None
    tri, nrm, sph, mat = np.concatenate(tri), np.concatenate(nrm), np.concatenate(sph), np.concatenate(mat)
    table = np.concatenate(tabs)
    rel = tri - np.array(cam.pos)
    cs = rel @ np.array([cam.right, cam.up, cam.fwd]).T                 # (T, 3, 3): x right, y up, z depth
    g = lit_geom._cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    keep = np.flatnonzero(((g * (-rel[:, 0])).sum(axis=1) > 0) & (cs[..., 2] > NEAR).all(axis=1))
    if not len(keep):
        return None
    cs, nrm, sph, mat = cs[keep], nrm[keep], sph[keep], mat[keep]
    k = cam.focal * ss / cs[..., 2]
    u = cam.cx * ss + cs[..., 0] * k
    v = cam.cy * ss - cs[..., 1] * k
    x0, y0 = max(0, int(u.min() / ss) - 1), max(0, int(v.min() / ss) - 1)
    x1, y1 = min(w, math.ceil(u.max() / ss) + 1), min(h, math.ceil(v.max() / ss) + 1)
    if x1 <= x0 or y1 <= y0:
        return None
    ox, oy = x0 * ss, y0 * ss
    u, v = u - ox, v - oy
    W2, H2 = (x1 - x0) * ss, (y1 - y0) * ss
    zb = np.zeros((H2, W2), np.float32)
    ib = np.full((H2, W2), -1, np.int32)
    ylo = np.maximum(np.ceil(v.min(axis=1) - 0.5), 0).astype(np.intp)
    yhi = np.minimum(np.ceil(v.max(axis=1) - 0.5), H2).astype(np.intp)
    iz = 1.0 / cs[..., 2]
    _raster(zb, ib, u, v, iz, ylo, yhi, W2)
    vis = np.flatnonzero(ib.ravel() >= 0)
    if not len(vis):
        return None
    t = ib.ravel()[vis]
    # per triangle: its first corner (0, 1), the two edges from it (2 3: x; 4 5: y) and the inverse depths of the corners (6 7 8)
    setup = np.concatenate([u[:, :1], v[:, :1], u[:, 1:] - u[:, :1], v[:, 1:] - v[:, :1], iz], axis=1)        # (T, 9)
    s = _rows(setup, t)
    row, col = np.divmod(vis, W2)
    px, py = col + 0.5 - s[0], row + 0.5 - s[1]
    area = s[2] * s[5] - s[3] * s[4]
    b1 = (px * s[5] - py * s[3]) / area
    b2 = (py * s[2] - px * s[4]) / area
    q = np.stack([1.0 - b1 - b2, b1, b2]) * s[6:9]
    z = (1.0 / q.sum(axis=0)).astype(np.float32)
    q = (q / q.sum(axis=0)).astype(np.float32)
    sx, sy = col + ox, row + oy
    flat = sy * (w * ss) + sx
    rays = sc.rays_xy(*(a.astype(np.float32) for a in (((sx + 0.5) / ss - cam.cx) / cam.focal, -((sy + 0.5) / ss - cam.cy) / cam.focal)))
    per_tri = np.concatenate([nrm.reshape(len(nrm), 9), mat[:, None]], axis=1).astype(np.float32)
    return {"t": t, "q": q, "z": z, "flat": flat, "rflat": vis, "region": (x0, y0, x1, y1), "rays": rays, "tri": per_tri,
            "sph": sph.reshape(len(sph), 9).astype(np.float32), "table": table}


def _figure_cull(sc, s, blocks, faces, ids2):
    """The samples of _figure_raster that no block is in front of (None when none is left)."""
    if s is None or not len(faces.kind):
        return s
    z, flat, rays = s["z"], s["flat"], s["rays"]
    bid = ids2.reshape(-1)[flat]
    hit = np.flatnonzero(bid >= 0)
    if not len(hit):
        return s
    zb2, _ = _block_hits(sc, blocks, faces, bid[hit], tuple(a[hit] for a in rays))
    ok = np.ones(len(z), bool)
    ok[hit[zb2 < z[hit] * np.float32(1.0 - 1e-5)]] = False
    sel = np.flatnonzero(ok)
    if not len(sel):
        return None
    return {**s, "t": s["t"][sel], "q": s["q"][:, sel], "z": z[sel], "flat": flat[sel], "rflat": s["rflat"][sel], "rays": tuple(a[sel] for a in rays)}


def _figure_samples(sc, figures, blocks, faces, ids2):
    """The characters' visible samples: _figure_raster, without the ones a block is in front of."""
    return _figure_cull(sc, _figure_raster(sc, figures), blocks, faces, ids2)


def _paint_figures(sc, s, ss=SS):
    """Shade the visible samples and bring them down to pixels: (region, rgb (3, rh, rw), coverage (rh, rw), z (rh, rw)) with the
    samples' mean color (a sample no character covers adds nothing), their share of the pixel and their mean depth."""
    x0, y0, x1, y1 = s["region"]
    H2, W2 = (y1 - y0) * ss, (x1 - x0) * ss
    col = np.zeros((4, H2 * W2), np.float32)
    t_all = s["t"]
    tri_t = np.ascontiguousarray(s["tri"].T)                          # (10, T): the 3 corner normals (9) and the material row's index, a row each
    for lo in range(0, len(t_all), CH):
        sl = slice(lo, lo + CH)
        t, q, z = t_all[sl], s["q"][:, sl], s["z"][sl]
        rx, ry, rz, rn = (a[sl] for a in s["rays"])
        r = np.take(tri_t, t, axis=1)                                 # (10, K)
        N = np.empty((3, len(t)), np.float32)
        for c in range(3):                                            # the normal at the sample: the corners' by the barycentric weights
            N[c] = q[0] * r[c] + q[1] * r[3 + c] + q[2] * r[6 + c]
        N /= np.maximum(np.sqrt((N * N).sum(axis=0)), np.float32(1e-9))
        rows = _rows(s["table"], r[9].astype(np.int32))
        A, sp = rows[0:3].copy(), rows[4].copy()
        head = np.flatnonzero(rows[5] > 0.5)
        if len(head):
            sph = _rows(s["sph"], t[head])                            # (9, heads): the sphere direction of the corners
            sv = np.empty((3, len(head)), np.float32)
            for c in range(3):
                sv[c] = q[0, head] * sph[c] + q[1, head] * sph[3 + c] + q[2, head] * sph[6 + c]
            sv /= np.maximum(np.sqrt((sv * sv).sum(axis=0)), np.float32(1e-9))
            A[:, head], sp[head] = head_paint(A[:, head], sp[head], sv, rows[:, head])
        P = np.stack([np.float32(sc.E[0]) + rx * z, np.float32(sc.E[1]) + ry * z, np.float32(sc.E[2]) + rz * z])
        V = np.stack([-rx / rn, -ry / rn, -rz / rn])
        rgb = fog_mix(sc, shade(sc, P, N, V, A, sp, figure=True, rim=True), z * rn)
        at = s["rflat"][sl]
        for c in range(3):
            col[c][at] = rgb[c]
        col[3][at] = z
    col = col.reshape(4, H2, W2)
    cov = np.zeros((H2, W2), np.float32)
    cov.reshape(-1)[s["rflat"]] = 1.0
    quarter = np.float32(1.0 / (ss * ss))
    down = lambda a: sum(a[i::ss, j::ss] for i in range(ss) for j in range(ss)) * quarter   # noqa: E731
    return ((x0, y0, x1, y1), np.stack([down(col[c]) for c in range(3)]), down(cov), down(col[3]))


# After the picture is made -----------------------------------------------------------------------------------------------
def _outline(cov, px):
    """The dark line just inside a character's silhouette: its coverage where a pixel `px` away has less."""
    h, w = cov.shape
    p = np.pad(cov, px)
    inner = np.minimum(np.minimum(p[px:px + h, :w], p[px:px + h, 2 * px:2 * px + w]), np.minimum(p[:h, px:px + w], p[2 * px:2 * px + h, px:px + w]))
    return cov * (F1 - inner)


def _box_blur(a, r, axis):
    n = a.shape[axis]
    pad = [(0, 0)] * a.ndim
    pad[axis] = (r + 1, r)
    c = np.cumsum(np.pad(a, pad, mode="edge"), axis=axis, dtype=np.float32)
    ix = [slice(None)] * a.ndim
    ix[axis] = slice(2 * r + 1, 2 * r + 1 + n)
    out = c[tuple(ix)].copy()
    ix[axis] = slice(0, n)
    out -= c[tuple(ix)]
    out *= np.float32(1.0 / (2 * r + 1))
    return out


def _blur(a, r):
    """Three box blurs of radius r along both axes (edges repeated): a gaussian by another name, the same in the browser."""
    for _ in range(3):
        a = _box_blur(_box_blur(a, r, 1), r, 2)
    return a


def _bloom(rgb, emissive, amount):
    """The glow: what is brighter than BLOOM_FROM (and what glows) blurred at a quarter of the size, twice as wide, added back (into rgb)."""
    h, w = rgb.shape[1:]
    s = np.maximum(np.clip((rgb.max(axis=0) - np.float32(BLOOM_FROM)) * np.float32(1.0 / (1.0 - BLOOM_FROM)), 0, 1), emissive)
    q = 4
    small = np.stack([np.asarray(Image.fromarray(rgb[c] * s, "F").reduce(q), np.float32) for c in range(3)])
    glow = np.zeros_like(small)
    H4 = small.shape[1]
    for rad, wt in ((max(1, round(0.017 * H4)), 0.55), (max(2, round(0.06 * H4)), 0.45)):
        glow += _blur(small, rad) * np.float32(wt)
    glow *= np.float32(amount * BLOOM_GAIN)
    for c in range(3):   # (added to the picture a channel at a time: no three more full-size pictures)
        rgb[c] += np.asarray(Image.fromarray(glow[c], "F").resize((w, h), Image.BILINEAR), np.float32)


# The render --------------------------------------------------------------------------------------------------------------
_POOL = None


THREADS = True     # False: a render does everything on its own thread (to measure what the threads give)


def _pool():
    """Threads for what a render can do while it does something else (numpy lets go of the interpreter lock in its loops)."""
    global _POOL
    if _POOL is None:
        _POOL = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="lit")
    return _POOL


class _Done:
    def __init__(self, value):
        self.value = value

    def result(self):
        return self.value


def _later(fn, *args):
    """fn(*args) on another thread: an object whose result() waits for it."""
    return _pool().submit(fn, *args) if THREADS else _Done(fn(*args))


STAGES = None      # a dict: render() adds how long each of its stages took (seconds), for measuring
_LAP = [0.0]


def _lap(name):
    if STAGES is not None:
        import time
        now = time.perf_counter()
        STAGES[name] = STAGES.get(name, 0.0) + now - _LAP[0]
        _LAP[0] = now


def _mouth(shot, member, f):
    return guide._mouth(shot, member, f)


def _blink(member, f):
    return guide._eyes(member, f) == "blink"


def render(shot, f, size, cast_ids=None, scene=True, window=None, camera=None, mouths=None, eyes=None):
    """The lit frame at f from the staging camera (or `camera`) as an RGBA picture of `size`.

    scene=True: sky, floor, every layout block and the characters (cast_ids: those drawn, None = all), opaque. scene=False: the
    characters alone on transparency (the layout blocks only hide what is behind them, and what the characters hold is drawn), as
    a stand-in over a painted background. mouths, eyes: {cast id: lipsync shape / "blink"} instead of the shot's own."""
    w, h = int(size[0]), int(size[1])
    if not (8 <= w <= 8192 and 8 <= h <= 8192):
        raise ValueError("size must be between 8 and 8192 pixels each way")
    if STAGES is not None:
        import time
        _LAP[0] = time.perf_counter()
    sc = Scene(shot, f, size, window, camera)
    cast = shot.get("cast") or []
    chosen = [c for c in cast if cast_ids is None or c["id"] in cast_ids]
    # (prepared, and the ones that cannot be on the picture left out: a scene holds every set its cuts visit, and the paint order
    # compares every pair of blocks; blocks cast no shadows, so no pixel changes. web/js/lit-cpu.js inView)
    blocks = guide._in_view([Block(o) for o in rig.objects_at(shot, f)], sc.cam, w, h)
    solid = [b for b in blocks if b.opacity >= 0.999]
    glass = [b for b in blocks if b.opacity < 0.999]
    figures = [lit_geom.Figure(c, f, cast.index(c), (mouths or {}).get(c["id"]) if mouths is not None else _mouth(shot, c, f),
                               bool((eyes or {}).get(c["id"]) if eyes is not None else _blink(c, f))) for c in chosen]
    _lap("setup + figure meshes")
    # the floor and the sky need nothing of the blocks or the characters' pixels: they are worked out while those are painted
    bg_job = _later(background, sc, figures) if scene else None
    fig_job = _later(_figure_raster, sc, figures) if figures else None   # (and so is the characters' z-buffer)
    faces = Faces()
    ids2 = _painter(sc, solid, faces) if solid else np.full((h * SS, w * SS), -1, np.int32)
    faces.finish(sc.E)
    _lap("block polygons")
    # the characters: samples in the z-buffer; the ones a block is in front of are taken out
    samples = _figure_cull(sc, fig_job.result(), solid, faces, ids2) if figures else None
    if samples is not None:
        ids2.reshape(-1)[samples["flat"]] = -2
    paint_job = _later(_paint_figures, sc, samples) if samples is not None else None   # (the characters are shaded while the blocks are)
    _lap("figure z-buffer")
    ent = Entries(ids2)
    _lap("entries")
    acc = np.zeros((3, h * w), np.float32)
    zmap = np.zeros(h * w, np.float32) if (scene and glass) else None
    emap = np.zeros(h * w, np.float32) if (scene and sc.look["bloom"] > 0) else None
    base_cover = None
    if scene:
        bgimg = bg_job.result()
        _lap("floor + sky (what is left to wait for)")
        _paint_base(sc, solid, faces, ent, acc, zmap, emap, bgimg)
        _lap("blocks shading")
    else:   # a stand-in over a painted background: of the set only what the characters hold is drawn
        mine = {c["id"] for c in chosen}
        held = [i for i, b in enumerate(solid) if b.holder in mine]
        keep = np.flatnonzero((ent.ids >= 0) & np.isin(faces.blk[np.maximum(ent.ids, 0)], held)) if held and len(faces.kind) else np.zeros(0, int)
        sub = ent.subset(keep)
        _paint_base(sc, solid, faces, sub, acc, None, None, None)
        base_cover = np.zeros(h * w, np.float32)
        base_cover[sub.pix[:sub.n_int]] = 1.0
        if len(sub.epos):
            base_cover[ent.epix] += np.bincount(sub.epos, minlength=len(ent.epix)).astype(np.float32) * ent.wt
    rgb = acc.reshape(3, h, w)
    cov_f = np.zeros((h, w), np.float32)
    zfig = None
    if samples is not None:
        (x0, y0, x1, y1), col, cov, zs = paint_job.result()
        rgb[:, y0:y1, x0:x1] += col
        cov_f[y0:y1, x0:x1] = cov
        if scene and glass:
            zfig = np.zeros((h, w), np.float32)
            zfig[y0:y1, x0:x1] = zs / np.maximum(cov, np.float32(1e-6))
        _lap("figure shading")
    if scene and glass:
        zref = zmap / np.maximum(F1 - cov_f.reshape(-1), np.float32(1e-3))
        if zfig is not None:
            zref = np.where(cov_f.reshape(-1) >= 0.5, zfig.reshape(-1), zref)
        for b in sorted(glass, key=lambda b: -math.dist(sc.cam.pos, b.center())):
            _paint_glass(sc, b, rgb, zref)
        _lap("glass")
    if samples is not None and OUTLINE:
        px = max(1, round(h / 540))
        x0, y0, x1, y1 = samples["region"]
        a0, b0, a1, b1 = max(0, x0 - px), max(0, y0 - px), min(w, x1 + px), min(h, y1 + px)
        rgb[:, b0:b1, a0:a1] *= F1 - np.float32(OUTLINE) * _outline(cov_f[b0:b1, a0:a1], px)
        _lap("outline")
    if emap is not None:
        _bloom(rgb, emap.reshape(h, w), sc.look["bloom"])
        _lap("bloom")
    out = np.empty((h, w, 4), np.uint8)
    if scene:
        for c in range(3):
            out[..., c] = np.sqrt(np.clip(rgb[c], 0.0, 1.0)) * np.float32(255.0) + np.float32(0.5)
        out[..., 3] = 255
    else:
        alpha = np.clip(cov_f + (base_cover.reshape(h, w) if base_cover is not None else 0), 0, 1)
        inv = F1 / np.maximum(alpha, np.float32(1e-6))
        for c in range(3):
            out[..., c] = np.sqrt(np.clip(rgb[c] * inv, 0.0, 1.0)) * np.float32(255.0) + np.float32(0.5)
        out[..., 3] = alpha * np.float32(255.0) + np.float32(0.5)
    _lap("to 8 bit")
    return Image.fromarray(out, "RGBA")
