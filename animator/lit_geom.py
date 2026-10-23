"""Geometry of the lit look: the mannequin as smooth-shaded triangles with a material per part (docs/design.md "Lit look").

The same body as the guide mannequin (guide_mesh.py: tapered prisms with the SEGMENTS sizes, a head ellipsoid, ears, feet with
soles, the character's markers) but built for shading: every vertex has a normal (so limbs are round and a light's terminator
is a clean curve, not an eight-sided step), the head is a sphere mesh whose vertices carry their unit-sphere direction (the
face, hair, eyes and mouth are painted from it per pixel), and hands are a palm, one block for the four fingers and a thumb.
The browser's twin is web/js/lit-geom.js: it follows this file step for step, so change both together.

A figure is `Figure`: triangles `tri` (T, 3, 3) world positions wound counter-clockwise seen from outside, their vertex normals
`nrm` (T, 3, 3), the head's `sph` (T, 3, 3) (zeros elsewhere), `mat` (T,) an index into `table`, the materials (M, MAT_COLS):

  0-2 albedo (linear rgb)  3 emissive  4 specular strength  5 kind (0 surface, 1 head)  6-8 hair color (linear rgb, head only)
  9 mouth shape code (MOUTH)  10 eyes shut (1: a blink)  11 the hair's specular strength (head only)
"""

import math

import numpy as np

from . import lit, rig
from .guide_mesh import SEGMENTS

SIDES = 8                 # sides of a limb's prism
HAND_SIDES = 6
SPHERE_LAT, SPHERE_LON = 10, 18
MAT_COLS = 12
DISC = math.cos(math.radians(36))        # the face disc of the head (guide_mesh.DISC)
EYE_DIRS = [(-0.33, 0.14, 0.93), (0.33, 0.14, 0.93)]
EYE_R, EYE_SHUT = 0.085, 0.017
MOUTH = {"rest": 0, "closed": 1, "small": 2, "wide": 3, "round": 4, "teeth": 5, "ee": 6}
SPEC = {"skin": 0.24, "hair": 0.75, "body": 0.14, "accent": 0.6, "shoe": 0.3, "sole": 0.15}
EYE_COLOR = (0.02, 0.015, 0.02)           # linear
SHOE_DARK = 0.45                           # shoes: the body color darkened
SOLE_COLOR = (0.012, 0.012, 0.016)


def _norm(v):
    n = np.sqrt((v * v).sum(axis=-1, keepdims=True))
    return v / np.maximum(n, 1e-12)


def _cross(a, b):
    """np.cross for 3-vectors, several times faster for the small arrays this module is made of."""
    return np.stack([a[..., 1] * b[..., 2] - a[..., 2] * b[..., 1], a[..., 2] * b[..., 0] - a[..., 0] * b[..., 2],
                     a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]], axis=-1)


_SOLES = {}


def foot_sole(body):
    """rig.foot_sole, kept for the bodies it was asked about (it solves a whole skeleton)."""
    key = repr(sorted((body or {}).items(), key=lambda kv: kv[0]))
    if key not in _SOLES:
        if len(_SOLES) > 64:
            _SOLES.clear()
        _SOLES[key] = rig.foot_sole(body)
    return _SOLES[key]


def _frame_axis(rot, d):
    """The lateral axis of a segment along unit direction d: the parent's x axis made perpendicular to d (its z axis when
    that degenerates, else the world up), unit; the depth axis completes it toward the parent's front (guide_mesh.segment_mesh)."""
    a = None
    for axis in (rot[:, 0], rot[:, 2], np.array([0.0, 1.0, 0.0])):
        t = axis - d * (axis @ d)
        n = math.sqrt(float(t @ t))
        if n > 1e-4:
            a = t / n
            break
    b = _cross(a, d)
    if b @ rot[:, 2] < -1e-9:   # (not for a depth axis square to the front: rounding must not choose)
        b = -b
    return a, b


def _wind(tris, nrm, sph=None):
    """Turn triangles whose geometric normal points against their vertex normals around, so every triangle is wound
    counter-clockwise seen from outside (the renderer culls the ones that face away by it)."""
    g = _cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    flip = (g * nrm.sum(axis=1)).sum(axis=1) < 0
    for arr in (tris, nrm) + ((sph,) if sph is not None else ()):
        arr[flip] = arr[flip][:, [0, 2, 1]]
    return tris, nrm


_PRISM = {}


def _prism_tables(sides, caps):
    """For a prism of `sides` sides: the cos and sin of its ring angles and the index tables that turn its vertices
    (ring 0, ring 1, the two cap centers) and normals (ring 0, ring 1, minus d, plus d) into triangles."""
    key = (sides, caps)
    if key not in _PRISM:
        ang = np.linspace(0, 2 * np.pi, sides, endpoint=False) + np.pi / sides
        tv, tn = [], []
        for i in range(sides):
            j = (i + 1) % sides
            tv += [(i, sides + i, sides + j), (i, sides + j, j)]
            tn += [(i, sides + i, sides + j), (i, sides + j, j)]
        if caps[0]:
            for i in range(sides):
                tv.append((2 * sides, (i + 1) % sides, i))
                tn.append((2 * sides, 2 * sides, 2 * sides))
        if caps[1]:
            for i in range(sides):
                tv.append((2 * sides + 1, sides + i, sides + (i + 1) % sides))
                tn.append((2 * sides + 1, 2 * sides + 1, 2 * sides + 1))
        _PRISM[key] = (np.cos(ang), np.sin(ang), np.array(tv), np.array(tn))
    return _PRISM[key]


def prism(p, c, a, b, ra, rb, sides=SIDES, ext=(0.0, 0.0), caps=(True, True)):
    """A tapered prism from p to c with elliptical sections (lateral half-width along unit axis a, depth half-width along b):
    ra at p, rb at c, `ext` = (back, forward) lengthening it past its ends. Returns (tris, normals): smooth normals on the sides
    (an ellipse's, tilted by the taper), flat ones on the end caps."""
    p, c = np.asarray(p, float), np.asarray(c, float)
    v = c - p
    L = math.sqrt(float(v @ v))
    if L < 1e-9:
        return None
    d = v / L
    p0, c0 = p - ext[0] * d, c + ext[1] * d
    ca, sa, tv, tn = _prism_tables(sides, tuple(caps))
    ring0 = p0 + np.outer(ra[0] * ca, a) + np.outer(ra[1] * sa, b)
    ring1 = c0 + np.outer(rb[0] * ca, a) + np.outer(rb[1] * sa, b)
    dd = c0 - p0
    slope = ((ra[0] + ra[1]) - (rb[0] + rb[1])) / 2 / max(math.sqrt(float(dd @ dd)), 1e-9)
    n0 = _norm(np.outer(ca / max(ra[0], 1e-6), a) + np.outer(sa / max(ra[1], 1e-6), b) + slope * d)
    n1 = _norm(np.outer(ca / max(rb[0], 1e-6), a) + np.outer(sa / max(rb[1], 1e-6), b) + slope * d)
    V = np.concatenate([ring0, ring1, p0[None], c0[None]])
    N = np.concatenate([n0, n1, -d[None], d[None]])
    return _wind(V[tv], N[tn])


def prisms(specs):
    """prism() for many at once: specs are (p, c, a, b, ra, rb, sides, ext, caps); the answers are the same as one by one and in the same order
    ((tris, normals), or None for a prism that has no length). The prisms with the same number of sides are made together: a figure is thirty of
    them, and what each costs is not the arithmetic but the many small array calls."""
    out = [None] * len(specs)
    groups = {}
    for i, s in enumerate(specs):
        groups.setdefault((s[6], tuple(s[8])), []).append(i)
    for (sides, caps), idx in groups.items():
        P = np.array([specs[i][0] for i in idx], float)
        C = np.array([specs[i][1] for i in idx], float)
        v = C - P
        L = np.sqrt((v * v).sum(axis=1))
        keep = np.flatnonzero(L >= 1e-9)
        if not len(keep):
            continue
        idx = [idx[k] for k in keep]
        P, C, v, L = P[keep], C[keep], v[keep], L[keep]
        A = np.array([specs[i][2] for i in idx], float)
        B = np.array([specs[i][3] for i in idx], float)
        RA = np.array([specs[i][4] for i in idx], float)
        RB = np.array([specs[i][5] for i in idx], float)
        EXT = np.array([specs[i][7] for i in idx], float)
        d = v / L[:, None]
        p0, c0 = P - EXT[:, 0:1] * d, C + EXT[:, 1:2] * d
        ca, sa, tv, tn = _prism_tables(sides, caps)
        a3, b3 = A[:, None, :], B[:, None, :]
        ring0 = p0[:, None, :] + (RA[:, 0:1] * ca)[:, :, None] * a3 + (RA[:, 1:2] * sa)[:, :, None] * b3
        ring1 = c0[:, None, :] + (RB[:, 0:1] * ca)[:, :, None] * a3 + (RB[:, 1:2] * sa)[:, :, None] * b3
        dd = c0 - p0
        slope = ((RA[:, 0] + RA[:, 1]) - (RB[:, 0] + RB[:, 1])) / 2 / np.maximum(np.sqrt((dd * dd).sum(axis=1)), 1e-9)
        tilt = (slope[:, None] * d)[:, None, :]
        n0 = _norm(((ca / np.maximum(RA[:, 0:1], 1e-6))[:, :, None] * a3) + ((sa / np.maximum(RA[:, 1:2], 1e-6))[:, :, None] * b3) + tilt)
        n1 = _norm(((ca / np.maximum(RB[:, 0:1], 1e-6))[:, :, None] * a3) + ((sa / np.maximum(RB[:, 1:2], 1e-6))[:, :, None] * b3) + tilt)
        V = np.concatenate([ring0, ring1, p0[:, None, :], c0[:, None, :]], axis=1)
        N = np.concatenate([n0, n1, -d[:, None, :], d[:, None, :]], axis=1)
        tris, nrm = V[:, tv], N[:, tn]                                          # (K, T, 3, 3)
        g = _cross(tris[:, :, 1] - tris[:, :, 0], tris[:, :, 2] - tris[:, :, 0])
        flip = ((g * nrm.sum(axis=2)).sum(axis=2) < 0)[:, :, None, None]       # (the winding of _wind, for all of them)
        tris, nrm = np.where(flip, tris[:, :, [0, 2, 1]], tris), np.where(flip, nrm[:, :, [0, 2, 1]], nrm)
        for n, i in enumerate(idx):
            out[i] = (tris[n], nrm[n])
    return out


_UNIT_SPHERE = None


def unit_sphere():
    """The triangles of the unit sphere (T, 3, 3), the pole axis along +y, +z the front: lat rings from the top down."""
    global _UNIT_SPHERE
    if _UNIT_SPHERE is None:
        ring = []
        for i in range(SPHERE_LAT + 1):
            phi = math.pi * i / SPHERE_LAT
            ring.append([(math.sin(phi) * math.sin(2 * math.pi * j / SPHERE_LON), math.cos(phi),
                          math.sin(phi) * math.cos(2 * math.pi * j / SPHERE_LON)) for j in range(SPHERE_LON)])
        tris = []
        for i in range(SPHERE_LAT):
            for j in range(SPHERE_LON):
                k = (j + 1) % SPHERE_LON
                a, b, c, d = ring[i][j], ring[i][k], ring[i + 1][k], ring[i + 1][j]
                if i > 0:
                    tris.append((a, b, d))
                if i < SPHERE_LAT - 1:
                    tris.append((b, c, d))
        _UNIT_SPHERE = np.array(tris, float)
    return _UNIT_SPHERE


def ellipsoid(center, rot, radii):
    """The sphere mesh stretched to an ellipsoid (center, orientation matrix, radii): (tris, normals, s) with s the unit-sphere
    direction of each vertex (the head paints its face from it)."""
    s = unit_sphere().copy()
    r = np.asarray(radii, float)
    R = np.asarray(rot, float)
    tris = np.asarray(center, float) + (s * r) @ R.T
    nrm = _norm((s / r) @ R.T)
    sph = s.copy()
    g = _cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    flip = (g * nrm.sum(axis=1)).sum(axis=1) < 0
    for arr in (tris, nrm, sph):
        arr[flip] = arr[flip][:, [0, 2, 1]]
    return tris, nrm, sph


def cone(item_center, rot, radii, sides=8):
    """The nose: a cone from just inside the face (0.93 of the depth radius) to a point at 1.38 of it (guide_mesh._nose)."""
    r, R, c = np.asarray(radii, float), np.asarray(rot, float), np.asarray(item_center, float)
    ring = 0.17 * min(r[0], r[1])
    ang = np.linspace(0, 2 * np.pi, sides, endpoint=False)
    base = c + np.stack([ring * np.cos(ang), ring * np.sin(ang), np.full(sides, 0.93 * r[2])], axis=1) @ R.T
    apex = c + R @ np.array([0.0, 0.0, 1.38 * r[2]])
    tris = np.array([(apex, base[i], base[(i + 1) % sides]) for i in range(sides)])
    inside = c + R @ np.array([0.0, 0.0, 0.93 * r[2]])
    g = _cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    nrm = _norm(g)
    flip = ((tris.mean(axis=1) - inside) * nrm).sum(axis=1) < 0
    nrm[flip] *= -1
    tris[flip] = tris[flip][:, [0, 2, 1]]
    return tris, np.repeat(nrm[:, None, :], 3, axis=1)


def _at(origin, rot, local):
    return [origin[i] + sum(rot[i][j] * local[j] for j in range(3)) for i in range(3)]


class Figure:
    """One cast member posed at frame f as triangles with materials (see the module docstring). `index` is its place in the
    cast (it picks the default colors); mouth is a lipsync shape name or None, blink True while its eyes are shut."""

    def __init__(self, member: dict, f: float, index: int = 0, mouth=None, blink: bool = False, part=None):
        body = member.get("body") or {}
        self.height = float(body.get("height_m", 1.7))
        pose = rig.evaluate(member.get("keys") or [], f)
        world = rig.solve(pose, body)
        shape = rig.body_shape(body)
        pal = lit.palette_of(member, index)
        self.pos = world["pelvis"]["pos"]
        self.shape = shape
        rows = []
        self._queue = []   # the parts in order: ("add", tris, nrm, mats, sph), or ("prism", spec, finish) made together with the others at the end

        def material(albedo, kind=0, spec=0.0, hair=(0, 0, 0), mouth_code=0, shut=0, hair_spec=0.0):
            rows.append([albedo[0], albedo[1], albedo[2], 0.0, spec, kind, hair[0], hair[1], hair[2], mouth_code, shut, hair_spec])
            return len(rows) - 1

        skin = material(pal["skin"], 0, SPEC["skin"])
        body_m = material(pal["body"], 0, SPEC["body"])
        accent = material(pal["accent"], 0, SPEC["accent"]) if pal["accent"] else None
        shoe = material(pal["accent"] if pal["accent"] else tuple(c * SHOE_DARK for c in pal["body"]), 0, SPEC["shoe"])
        sole = material(SOLE_COLOR, 0, SPEC["sole"])
        head_m = material(pal["skin"], 1, SPEC["skin"], pal["hair"], MOUTH.get(mouth or "rest", 0), 1 if blink else 0, SPEC["hair"])
        roles = {"spine": body_m, "chest": body_m, "neck": body_m, "head": accent if accent is not None else skin, "shoulder": body_m, "elbow": body_m,
                 "wrist": body_m, "hand": skin, "hip": body_m, "knee": body_m, "ankle": body_m, "toe": shoe}
        self.hands = pose.get("hands")
        sole_geo = None
        for item in rig.bones(world, body):
            if not rig.in_part(item, part):
                continue
            if item["kind"] != "bone":
                self._head(item, shape, head_m, skin)
                continue
            joint = item["joint"]
            name = joint[2:] if joint[:2] in ("l_", "r_") else joint
            size = SEGMENTS.get(name)
            if not size:
                continue
            prot = np.asarray(world[rig.JOINT_INDEX[joint][1]]["rot"], float)
            if name == "hand":
                self._hand(world, joint[0], shape, skin)
                continue
            (la, da), (lb, db) = size
            h, build = shape["h"], shape["build"]
            ga, gb = rig.girth_ends(joint, shape)
            dk = shape["girth"]["depth"] if name in ("spine", "chest", "neck") else 1.0
            ra, rb = (la * h * build * ga, da * h * ga * dk), (lb * h * build * gb, db * h * gb * dk)
            ext = (0.0, 0.0)
            a_pt, b_pt = item["a"], item["b"]
            if name == "toe":
                sole_geo = sole_geo or foot_sole(body)
                hd = sole_geo["depth"] / 2 / math.cos(math.pi / SIDES)
                td = min(hd, rb[1])
                ra, rb = (ra[0], hd), (rb[0], td)
                a_pt = _at(item["a"], prot, [0.0, -sole_geo["depth"] + hd * math.cos(math.pi / SIDES), -sole_geo["heel"]])
                b_pt = _at(item["a"], prot, [0.0, -sole_geo["depth"] + td * math.cos(math.pi / SIDES), sole_geo["tip"]])
            if name == "hip":
                ext = (0.0, 0.03 * h * shape["length"]["hip_width"])
            d = np.asarray(b_pt, float) - np.asarray(a_pt, float)
            if np.linalg.norm(d) < 1e-9:
                continue
            a_axis, b_axis = _frame_axis(prot, d / np.linalg.norm(d))
            mat = roles[name]

            def finish(tris, nrm, mat=mat, toe=name == "toe"):
                mats = np.full(len(tris), mat)
                if toe:   # the sole: the side facet that faces most downward
                    down = nrm[:2 * SIDES].reshape(SIDES, 2, 3, 3).sum(axis=(1, 2))[:, 1]
                    mats[:2 * SIDES].reshape(SIDES, 2)[int(np.argmin(down))] = sole
                return tris, nrm, mats

            self._prism((a_pt, b_pt, a_axis, b_axis, ra, rb, SIDES, ext, (True, True)), finish)
        if part in (None, "head", "body"):
            for mk in member.get("markers") or []:
                self._marker(mk, world, shape, material)
        self.table = np.array(rows, np.float32)
        pending = [e for e in self._queue if e[0] == "prism"]
        made = iter(prisms([e[1] for e in pending]))
        tris_l, nrm_l, sph_l, mat_l = [], [], [], []
        for e in self._queue:
            if e[0] == "prism":
                m = next(made)
                if m is None:
                    continue
                t, n, ms = e[2](*m)
                s = None
            else:
                _, t, n, ms, s = e
            tris_l.append(t)
            nrm_l.append(n)
            sph_l.append(s if s is not None else np.zeros_like(t))
            mat_l.append(ms)
        del self._queue
        cat = lambda xs, shp: np.concatenate(xs) if xs else np.zeros(shp)  # noqa: E731
        self.tri = cat(tris_l, (0, 3, 3))
        self.nrm = cat(nrm_l, (0, 3, 3))
        self.sph = cat(sph_l, (0, 3, 3))
        self.mat = np.concatenate(mat_l) if mat_l else np.zeros(0, int)

    def _add(self, tris, nrm, mats, sph=None):
        self._queue.append(("add", tris, nrm, mats, sph))

    def _prism(self, spec, finish):
        """A prism for the batch at the end: finish(tris, normals) -> (tris, normals, materials) says what it is made of."""
        self._queue.append(("prism", spec, finish))

    def _head(self, item, shape, head_m, skin):
        tris, nrm, sph = ellipsoid(item["center"], item["rot"], item["radii"])
        self._add(tris, nrm, np.full(len(tris), head_m), sph)
        if shape["ears"]:
            r, R, c = np.array(item["radii"], float), np.array(item["rot"], float), np.array(item["center"], float)
            for sgn in (1, -1):
                base = c + R @ np.array([sgn * 0.9 * r[0], -0.05 * r[1], -0.05 * r[2]])
                tip = c + R @ np.array([sgn * 1.12 * r[0], -0.05 * r[1], -0.08 * r[2]])
                d = (tip - base) / np.linalg.norm(tip - base)
                a, b = _frame_axis(R, d)
                self._prism((base, tip, a, b, (0.22 * r[1], 0.12 * r[2]), (0.24 * r[1], 0.13 * r[2]), 6, (0.0, 0.0), (True, True)),
                            lambda t, n, skin=skin: (t, n, np.full(len(t), skin)))
        t, n = cone(item["center"], item["rot"], item["radii"])
        self._add(t, n, np.full(len(t), skin))

    def _hand(self, world, side, shape, skin):
        """Palm, the four fingers as one block bent by their mean curl, and a thumb of two segments."""
        h = shape["h"] * shape["length"]["hand"]
        thick = shape["girth"]["arm"]
        sd = rig.hand_shape((self.hands or {}).get(side))
        R = np.asarray(world[f"{side}_wrist"]["rot"], float)
        wrist = np.asarray(world[f"{side}_wrist"]["pos"], float)
        down, front = -R[:, 1], R[:, 2]
        medial = R[:, 0] * (-1.0 if side == "l" else 1.0)
        knuck = wrist + down * 0.068 * h

        def add(p0, p1, a, b, r0, r1, sides=HAND_SIDES):
            self._prism((p0, p1, a, b, r0, r1, sides, (0.0, 0.0), (True, True)), lambda t, n: (t, n, np.full(len(t), skin)))

        add(wrist + down * 0.005 * h, knuck, front, medial, (0.026 * h * thick, 0.010 * h * thick),
            (0.030 * h * thick, 0.009 * h * thick))
        curl = sum(sd["curl"][1:]) / 4.0
        d, n, p0 = down, medial, knuck
        for k, (frac, bend, w0, w1) in enumerate(((0.55, 85.0, 0.027, 0.024), (0.45, 100.0, 0.024, 0.019))):
            th = math.radians(bend * curl)
            d, n = d * math.cos(th) + n * math.sin(th), n * math.cos(th) - d * math.sin(th)
            p1 = p0 + d * 0.05 * frac * h
            a = _cross(d, n)
            a = a / max(np.linalg.norm(a), 1e-9)
            add(p0, p1, a, n, (w0 * h * thick, 0.0075 * h * thick), (w1 * h * thick, 0.0065 * h * thick))
            p0 = p1
        p0 = wrist + down * 0.022 * h + front * 0.024 * h + medial * 0.006 * h
        d = down * 0.55 + front * 0.75 + medial * 0.35
        d = d / np.linalg.norm(d)
        n = medial - d * (medial @ d)
        n = n / np.linalg.norm(n)
        for k, (length, bend, r0, r1) in enumerate(((0.022, 35.0, 0.0068, 0.0064), (0.019, 45.0, 0.0064, 0.0058))):
            th = math.radians(bend * sd["curl"][0])
            d, n = d * math.cos(th) + n * math.sin(th), n * math.cos(th) - d * math.sin(th)
            p1 = p0 + d * length * h
            a = _cross(d, n)
            a = a / max(np.linalg.norm(a), 1e-9)
            add(p0, p1, a, n, (r0 * h * thick, r0 * 0.85 * h * thick), (r1 * h * thick, r1 * 0.85 * h * thick))
            p0 = p1

    def _marker(self, mk, world, shape, material):
        j = world.get(mk.get("joint"))
        if not j:
            return
        k = shape["h"] / 1.7
        R = np.asarray(j["rot"], float)
        c = np.asarray(j["pos"], float) + R @ (np.asarray(mk.get("at") or [0, 0, 0], float) * k)
        nrm = R @ np.asarray(mk.get("normal") or [0, 0, 1], float)
        nl = np.linalg.norm(nrm)
        if nl < 1e-9:
            return
        nrm = nrm / nl
        r = float(mk.get("size", 0.02)) * k
        a, b = _frame_axis(R, nrm)
        p, q = c - nrm * r * 0.3, c + nrm * r * 0.5
        if math.sqrt(float((q - p) @ (q - p))) < 1e-9:   # (a prism of no length is left out, and its material is not made)
            return
        mat = material(lit.lin(lit.parse(mk.get("color"), (1.0, 0.0, 1.0))), 0, SPEC["accent"])
        self._prism((p, q, a, b, (r, r), (r * 0.8, r * 0.8), 8, (0.0, 0.0), (True, True)), lambda t, n, mat=mat: (t, n, np.full(len(t), mat)))
