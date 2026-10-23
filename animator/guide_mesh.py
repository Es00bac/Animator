"""Octahedral-bone mannequin for the pose guide: mesh, z-buffer rasterizer and shading (numpy only).

Implements docs/design.md ("Mannequin look"). A figure is a list of triangles (eight per bone: a "diamond") plus the
head ellipsoid, which is ray-cast analytically. `render` rasterizes figures into one z-buffer at the supersampled
resolution, shades every visible pixel from its face (flat light) and its depth, and darkens the pixels where the
visible face changes, so a hidden edge never shows. Layout blocks hide figure pixels by ray casting.
"""

import math

import numpy as np
from PIL import Image

from . import rig

NEAR = 0.05
COLORS = {"center": (138, 143, 152), "left": (59, 123, 217), "right": (217, 72, 59)}
GHOST_GRAY = (150, 153, 160)
FACE = (238, 236, 229)
NOSE = (70, 70, 75)
EDGE = 0.55          # facet edges are this fraction of the face color
SQUARE_AT = 0.22     # the bone's square cross-section sits this far from the parent joint (fraction of the length)
SQUARE_MAX = 0.35    # and is at most this fraction of the length (half-width)
DISC = math.cos(math.radians(36))  # the face disc: a cap of the head surface around the facing direction
EYES = [tuple(float(c) for c in np.array(v) / np.linalg.norm(v)) for v in ((-0.33, 0.14, 0.93), (0.33, 0.14, 0.93))]
EYE_R2 = 0.085 ** 2
EYE_SHUT = 0.017   # a shut eye (a blink) is a bar this high (half height) and as wide as the open eye, in the same units


def _eye_pixels(d, e, shut):
    """Which face-disc pixels (local unit-sphere coordinates d) belong to the eye at e: a dot, or a bar while it is shut."""
    if shut:
        return (np.abs(d[0] - np.float32(e[0])) < 0.085) & (np.abs(d[1] - np.float32(e[1])) < EYE_SHUT)
    return (d[0] - e[0]) ** 2 + (d[1] - e[1]) ** 2 + (d[2] - e[2]) ** 2 < EYE_R2


def light_dir(cam) -> np.ndarray:
    """Unit vector toward the light: above and to the left of the camera."""
    v = -np.array(cam.fwd) + 0.6 * np.array(cam.up) - 0.35 * np.array(cam.right)
    return v / np.linalg.norm(v)


def depth_factor(z, zmin, zinv):
    """Near parts brighter, far parts darker: 1.18 at the figure's nearest vertex, 0.68 at 0.6 m or more behind it."""
    return 1.18 - 0.5 * np.clip((z - zmin) * zinv, 0.0, 1.0)


def _lit(normals, light):
    return 0.55 + 0.45 * np.maximum(0.0, normals @ light)


def _outward(tris, inside):
    """Unit normals of triangles, flipped to point away from the point `inside`."""
    n = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
    n[(n * (tris.mean(axis=1) - inside)).sum(axis=1) < 0] *= -1
    return n


def bone_mesh(p, c, rot, radius, girth=1.0):
    """The eight triangles of the octahedral bone from joint p to joint c with their outward unit normals.

    The square cross-section is centered 0.22 L from p and spanned by the parent's world x axis (made perpendicular
    to the bone), so it follows the parent's twist. Its half-width is min(radius, 0.35 L), plus radius (1 - 1/girth)
    on the cap for a thick reshaped body (as rig3d.js diamond). Returns None for a zero-length bone.
    """
    p, c, rot = np.asarray(p, float), np.asarray(c, float), np.asarray(rot, float)
    v = c - p
    length = float(np.linalg.norm(v))
    if length < 1e-9:
        return None
    d = v / length
    a = None
    for axis in (rot[:, 0], rot[:, 2], np.array([0.0, 1.0, 0.0])):  # the parent's x, then z axis if that degenerates
        t = axis - d * (axis @ d)
        if np.linalg.norm(t) > 1e-4:
            a = t / np.linalg.norm(t)
            break
    b = np.cross(d, a)
    w = min(float(radius), SQUARE_MAX * length + (radius * (1 - 1 / girth) if girth > 1 else 0.0))
    s = p + SQUARE_AT * length * d
    q = np.array([s + w * a, s + w * b, s - w * a, s - w * b])
    tris = np.array([t for i in range(4) for t in ((p, q[i], q[(i + 1) % 4]), (c, q[(i + 1) % 4], q[i]))])
    return tris, _outward(tris, s)


# The "body" mannequin of the guides sent to the image model (docs/design.md "Guide mannequin"): tapered 8-sided
# segments with body volume, a torso with a light front panel and darker back, forward-pointing feet with dark soles,
# paddle hands with a thumb, and hair on the back of the head, so front and back, facing and which limb is nearer read
# without ambiguity. Sizes are (lateral, front-to-back) half-widths at the parent and at the child end, in units of
# body height (the lateral ones times build).
SEGMENTS = {
    "spine": ((0.072, 0.050), (0.076, 0.050)),      # abdomen
    "chest": ((0.076, 0.050), (0.086, 0.056)),      # lower rib cage
    "neck": ((0.086, 0.056), (0.098, 0.048)),       # upper chest to the shoulder line
    "head": ((0.024, 0.024), (0.022, 0.022)),       # neck
    "shoulder": ((0.036, 0.036), (0.036, 0.036)),   # deltoid
    "elbow": ((0.034, 0.034), (0.027, 0.027)),      # upper arm
    "wrist": ((0.027, 0.027), (0.020, 0.018)),      # forearm
    "hand": ((0.028, 0.011), (0.024, 0.010)),       # paddle hand
    "hip": ((0.040, 0.040), (0.058, 0.056)),        # hip
    "knee": ((0.060, 0.058), (0.043, 0.043)),       # thigh
    "ankle": ((0.042, 0.042), (0.028, 0.028)),      # shin
    "toe": ((0.030, 0.026), (0.028, 0.018)),        # foot
}
FRONT = (236, 226, 204)   # the torso's front panel and the pelvis buckle
STUDY_ALBEDO = 225.0      # light-study material (neutral, lit only by the shot's lights)
# Body-style limb colors: each limb its own hue (arms blue / red as in the interface, legs green / orange), the upper
# segment darkest and the hand or foot lightest, so crossing limbs and bent elbows and knees read without doubt.
LIMB = {("left", "arm"): (40, 100, 215), ("right", "arm"): (215, 55, 45),
        ("left", "leg"): (40, 160, 80), ("right", "leg"): (235, 140, 25)}
SEGMENT_SHADE = {"shoulder": 0.85, "elbow": 0.85, "wrist": 1.0, "hand": 1.18,  # bone named by its child joint:
                 "knee": 0.85, "ankle": 1.0, "toe": 1.18}                       # knee = thigh, ankle = shin, toe = foot
ARM_PARTS = {"shoulder", "elbow", "wrist", "hand"}
SOLE = (52, 54, 60)
HAIR = (58, 60, 68)
SIDES = 8


def _at(origin, rot, local):
    """origin + rot @ local, as a list."""
    return [origin[i] + sum(rot[i][j] * local[j] for j in range(3)) for i in range(3)]


def segment_mesh(p, c, rot, ra, rb, sides=SIDES, ext=(0.0, 0.0)):
    """A tapered prism from p to c with elliptical cross-sections ra = (lateral, depth) at p and rb at c, capped at both
    ends. The lateral axis is the parent's world x made perpendicular to the segment, the depth axis completes it toward
    the parent's front. ext = (back, forward) lengthens the segment past p and c. Returns (tris, normals, facet, dirs):
    facet numbers the faces (0..sides-1 around, sides and sides+1 the caps) and dirs is each side face's outward
    direction in (lateral, depth) terms."""
    p, c, rot = np.asarray(p, float), np.asarray(c, float), np.asarray(rot, float)
    v = c - p
    length = float(np.linalg.norm(v))
    if length < 1e-9:
        return None
    d = v / length
    a = None
    for axis in (rot[:, 0], rot[:, 2], np.array([0.0, 1.0, 0.0])):
        t = axis - d * (axis @ d)
        if np.linalg.norm(t) > 1e-4:
            a = t / np.linalg.norm(t)
            break
    b = np.cross(a, d)
    if b @ rot[:, 2] < 0:  # the depth axis points to the parent's front
        b = -b
    p0, c0 = p - ext[0] * d, c + ext[1] * d
    ang = np.linspace(0, 2 * np.pi, sides, endpoint=False) + np.pi / sides
    ca, sa = np.cos(ang), np.sin(ang)
    ring0 = p0 + np.outer(ra[0] * ca, a) + np.outer(ra[1] * sa, b)
    ring1 = c0 + np.outer(rb[0] * ca, a) + np.outer(rb[1] * sa, b)
    tris, facet = [], []
    for i in range(sides):
        j = (i + 1) % sides
        tris += [(ring0[i], ring1[i], ring1[j]), (ring0[i], ring1[j], ring0[j])]
        facet += [i, i]
    for i in range(sides):
        j = (i + 1) % sides
        tris += [(p0, ring0[j], ring0[i]), (c0, ring1[i], ring1[j])]
        facet += [sides, sides + 1]
    tris = np.array(tris)
    mid = (p0 + c0) / 2
    dirs = np.stack([np.cos(ang + np.pi / sides), np.sin(ang + np.pi / sides)], axis=1)
    return tris, _outward(tris, mid), np.array(facet), dirs


class _Head:
    """The head ellipsoid in its local unit-sphere space, where camera rays are easy to intersect with it."""

    def __init__(self, item, cam):
        self.R = np.array(item["rot"], float)
        self.c = np.array(item["center"], float)
        self.r = np.array(item["radii"], float)
        rt = self.R.T
        self.O = rt @ (np.array(cam.pos) - self.c) / self.r  # camera and ray basis in local, unit-sphere coordinates
        self.Ar, self.Br, self.Fr = (rt @ np.array(v) / self.r for v in (cam.right, cam.up, cam.fwd))
        self.cc = float(self.O @ self.O) - 1.0  # > 0: the camera is outside the head
        self.box = self._box(cam)

    def _box(self, cam):
        """Screen bounding box (1x px) of the projected ellipsoid, from the tangent lines of its silhouette conic."""
        if self.cc <= 0:
            return None
        basis = np.array([cam.right, cam.up, cam.fwd])
        rc = basis @ self.R
        cz = basis @ (self.c - np.array(cam.pos))
        n = rc @ np.diag(self.r ** 2) @ rc.T - np.outer(cz, cz)
        if n[2, 2] >= -1e-9:
            return None
        out = []
        for i, sign, centre in ((0, 1.0, cam.cx), (1, -1.0, cam.cy)):
            disc = n[i, 2] ** 2 - n[i, i] * n[2, 2]
            if disc < 0:
                return None
            roots = [cam.focal * (n[i, 2] + e * math.sqrt(disc)) / n[2, 2] for e in (-1, 1)]
            out += sorted(centre + sign * r for r in roots)
        return out[0], out[2], out[1], out[3]

    def shading_vectors(self, light):
        """For a light: the weights that turn a local surface point into n . l (up to |s / r|), and 1 / radii."""
        return [float(v) for v in (self.R.T @ light) / self.r], [float(v) for v in 1.0 / self.r]


class Figure:
    """One cast member posed at one frame and seen from `cam` (a guide._Cam): bone triangles and a head ellipsoid."""

    def __init__(self, member, f, cam, ghost=None, style="body", part=None, lights=None, mouth=None, eyes=None):
        body = member.get("body") or {}
        self.style = style
        self.mouth = mouth  # lip sync: a lipsync.SHAPES name while the character speaks; None draws the resting line
        self.eyes = eyes    # "blink": the eyes are shut (a dark bar each); None draws them open
        self.study = lights  # a light study: neutral material lit by the shot's lights (lights.evaluate)
        self.markers = member.get("markers") or []
        self.ghost = ghost  # None | "onion" | "gray"
        self.height = float(body.get("height_m", 1.7))
        self.head = self.base = None
        self.nose_color = np.array(NOSE, np.float32)
        self.face = np.array(FACE, np.float32) * (0.8 if ghost == "gray" else 1.0)
        pose = rig.evaluate(member.get("keys") or [], f)
        self.hands = pose.get("hands")
        world = rig.solve(pose, body)
        light = light_dir(cam)
        verts, tri_face, face_col, nrms, nose = [], [], [], [], None
        nface = 0
        for item in rig.bones(world, body):
            if not rig.in_part(item, part):
                continue
            if item["kind"] != "bone":
                self.head, nose = _Head(item, cam), self._nose(item)
                self.base = self._tone("center")
                if style == "body" and rig.body_shape(body)["ears"]:
                    for tris, normals, facet, colors in self._ears(item):
                        verts.append(tris); nrms.append(normals)
                        first = np.unique(facet, return_index=True)[1]
                        face_col.append(self._shade(colors, normals[first], light))
                        tri_face.append(nface + facet); nface += len(first)
                continue
            prot = world[rig.JOINT_INDEX[item["joint"]][1]]["rot"]
            if style != "body":
                m = bone_mesh(item["a"], item["b"], prot, item["radius"], item.get("girth", 1.0))
                if m:
                    verts.append(m[0])
                    nrms.append(m[1])
                    face_col.append(self._tone(item["side"]) * _lit(m[1], light)[:, None])
                    tri_face.append(nface + np.arange(8))  # every face has its own color and edges
                    nface += 8
                continue
            for tris, normals, facet, colors in self._body_parts(item, world, body, prot):
                verts.append(tris)
                nrms.append(normals)
                # one face per facet: light per facet from its first triangle's normal
                first = np.unique(facet, return_index=True)[1]
                face_col.append(self._shade(colors, normals[first], light))
                tri_face.append(nface + facet)
                nface += len(first)
        if style == "body" and self.markers and (part in (None, "head", "body")):
            for tris, normals, facet, colors in self._markers(world, body):
                verts.append(tris); nrms.append(normals)
                first = np.unique(facet, return_index=True)[1]
                face_col.append(self._shade(colors, normals[first], light))
                tri_face.append(nface + facet); nface += len(first)
        self.nose_face, self.head_face = nface, nface + 1  # faces after the bones' faces
        self.nfaces = self.head_face + 1
        if nose:  # the nose is a single flat face: no edges inside it
            verts.append(nose[0])
            nrms.append(nose[1])
            tri_face.append(np.full(len(nose[0]), self.nose_face))
        self.face_col = np.zeros((self.nfaces, 3), np.float32)
        if face_col:
            self.face_col[:self.nose_face] = np.concatenate(face_col)
        self.face_col[self.nose_face] = self.nose_color * 0.85
        self.verts = np.concatenate(verts) if verts else np.zeros((0, 3, 3))
        self.normals = np.concatenate(nrms) if nrms else np.zeros((0, 3))
        self.tri_face = np.concatenate(tri_face) if tri_face else np.zeros(0, int)
        self._camera_space(cam)
        if self.study:
            self.zinv = 0.0  # no depth shading: the light alone

    def _body_parts(self, item, world, body, prot):
        """The body-style meshes for one rig bone: [(tris, normals, facet, facet colors)]."""
        shape = rig.body_shape(body)
        h, build = shape["h"], shape["build"]
        joint = item["joint"]
        part = joint[2:] if joint[:2] in ("l_", "r_") else joint
        size = SEGMENTS.get(part)
        if not size:
            return []
        (la, da), (lb, db) = size
        ga, gb = rig.girth_ends(joint, shape)  # body.girth (docs/design.md "Character proportions"); 1 for the human
        dk = shape["girth"]["depth"] if part in ("spine", "chest", "neck") else 1.0  # a rounder belly, front to back
        ra, rb = (la * h * build * ga, da * h * ga * dk), (lb * h * build * gb, db * h * gb * dk)
        ext = (0.0, 0.0)
        a, b = item["a"], item["b"]
        if part == "toe":  # the foot: a flat sole from the heel (behind the ankle) to the toe tip (rig.foot_sole)
            sole = rig.foot_sole(body)
            hd = sole["depth"] / 2 / math.cos(math.pi / SIDES)       # the heel reaches from the sole up to the ankle
            td = min(hd, rb[1])
            ra, rb = (ra[0], hd), (rb[0], td)
            a = _at(item["a"], prot, [0.0, -sole["depth"] + hd * math.cos(math.pi / SIDES), -sole["heel"]])
            b = _at(item["a"], prot, [0.0, -sole["depth"] + td * math.cos(math.pi / SIDES), sole["tip"]])
        if part == "hip":  # the pelvis: from the hip joint toward the center, drawn by both sides as one block
            ext = (0.0, 0.03 * h * shape["length"]["hip_width"])
        m = segment_mesh(a, b, prot, ra, rb, ext=ext)
        if m is None:
            return []
        tris, normals, facet, dirs = m
        base = self._tone(item["side"] if part not in ("spine", "chest", "neck", "head") else "center")
        if part in SEGMENT_SHADE and item["side"] in ("left", "right") and self.ghost is None:
            limb = "arm" if part in ARM_PARTS else "leg"
            base = np.minimum(255, np.array(LIMB[(item["side"], limb)], np.float32) * SEGMENT_SHADE[part])
        if part == "hip":  # the pelvis block stays neutral
            base = self._tone("center")
        cols = np.repeat(base[None], SIDES + 2, axis=0)
        if self.ghost != "gray":
            depth_dir = dirs[:, 1]
            if part in ("chest", "neck", "spine"):
                front = int(np.argmax(depth_dir))
                cols[front] = np.array(FRONT, np.float32)          # the front panel: chest and belly
                cols[np.argmin(depth_dir)] *= 0.72                  # the back, darker
            if part == "hip":
                cols[int(np.argmax(depth_dir))] = np.array(FRONT, np.float32) * 0.9  # the buckle on the front
            if part == "toe":
                down = np.array([np.asarray(t).mean(axis=0) for t in tris[:2 * SIDES:2]])  # side faces' centers
                cols[int(np.argmin(down[:, 1]))] = np.array(SOLE, np.float32)          # the sole underneath
                cols[SIDES + 1] = base * 1.15                                          # the toe cap
        out = [(tris, normals, facet, cols)]
        if part == "hand" and self.style == "body":
            out = self._hand(item, world, body, base)
        return out

    def _hand(self, item, world, body, col):
        """Palm and five fingers (three segments each, the thumb on the front edge) shaped by the pose's hand curl and
        spread. Fingers run down the hand; the knuckle line runs front to back; the palm faces the body's midline."""
        shape = rig.body_shape(body)
        h = shape["h"] * shape["length"]["hand"]  # the whole hand scales with its length
        thick = shape["girth"]["arm"]               # and its thickness with the arm's
        side = item["joint"][0]
        shape = rig.hand_shape((self.hands or {}).get(side))
        R = np.asarray(world[f"{side}_wrist"]["rot"], float)
        wrist = np.asarray(world[f"{side}_wrist"]["pos"], float)
        down, front = -R[:, 1], R[:, 2]
        medial = R[:, 0] * (-1.0 if side == "l" else 1.0)          # toward the body's midline: the palm side
        parts = []

        def puck(a, b, frame, r0, r1, c):
            m = segment_mesh(a, b, frame, (r0, r0 * 0.85), (r1, r1 * 0.85), sides=6)
            if m is not None:
                t, n, fc, _d = m
                parts.append((t, n, fc, np.repeat(np.asarray(c, np.float32)[None], 8, axis=0)))

        # Palm: a flat block from the wrist to the knuckles, wide front to back, thin palm-to-back.
        knuck = wrist + down * 0.068 * h
        pal = np.stack([front, medial, down], axis=1)
        m = segment_mesh(wrist + down * 0.005 * h, knuck, np.stack([front, medial, -down], axis=1),
                         (0.026 * h * thick, 0.010 * h * thick), (0.030 * h * thick, 0.009 * h * thick))
        if m is not None:
            t, n, fc, _d = m
            parts.append((t, n, fc, np.repeat(np.asarray(col, np.float32)[None], SIDES + 2, axis=0)))
        fingers = [(0.019, 0.050, 9), (0.0065, 0.056, 0), (-0.0065, 0.052, -7), (-0.018, 0.042, -14)]
        segs = (0.45, 0.30, 0.25)
        bends = (80, 100, 70)
        for i, (z, length, spread) in enumerate(fingers):
            c = np.minimum(255, np.asarray(col, np.float32) * (1.0 + 0.04 * i))
            p0 = knuck + front * z * h
            ang = math.radians(spread * shape["spread"])
            d = down * math.cos(ang) + front * math.sin(ang)
            n = medial
            curl = shape["curl"][i + 1]
            for k, frac in enumerate(segs):
                th = math.radians(bends[k] * curl)
                d, n = d * math.cos(th) + n * math.sin(th), n * math.cos(th) - d * math.sin(th)
                p1 = p0 + d * length * frac * h
                puck(p0, p1, np.stack([np.cross(d, n), n, d], axis=1), 0.0060 * h * thick, 0.0050 * h * thick, c)
                p0 = p1
        # Thumb: from the base of the palm's front edge, pointing down and forward, curling across the palm.
        p0 = wrist + down * 0.022 * h + front * 0.024 * h + medial * 0.006 * h
        d = (down * 0.55 + front * 0.75 + medial * 0.35)
        d /= np.linalg.norm(d)
        n = medial - d * (medial @ d)
        n /= np.linalg.norm(n)
        tc = np.minimum(255, np.asarray(col, np.float32) * 1.12)
        for k, length in enumerate((0.022, 0.019, 0.016)):
            th = math.radians((35, 45, 50)[k] * shape["curl"][0])
            d, n = d * math.cos(th) + n * math.sin(th), n * math.cos(th) - d * math.sin(th)
            p1 = p0 + d * length * h
            puck(p0, p1, np.stack([np.cross(d, n), n, d], axis=1), 0.0068 * h * thick, 0.0058 * h * thick, tc)
            p0 = p1
        return parts

    def _markers(self, world, body):
        """Character markers (implants, accessories, identifying marks): small colored pucks fixed to a joint, facing
        out along the joint's front. marker: {name, joint, at: [x, y, z] meters in the joint's frame for a 1.7 m body,
        size (m), color}."""
        k = rig.body_shape(body)["h"] / 1.7  # markers are placed for a 1.7 m human; they follow the skeleton's scale
        out = []
        for mk in self.markers or []:
            j = world.get(mk.get("joint"))
            if not j:
                continue
            R = np.asarray(j["rot"], float)
            c = np.asarray(j["pos"], float) + R @ (np.asarray(mk.get("at") or [0, 0, 0], float) * k)
            nrm = R @ np.asarray(mk.get("normal") or [0, 0, 1], float)
            r = float(mk.get("size", 0.02)) * k
            m = segment_mesh(c - nrm * r * 0.3, c + nrm * r * 0.5, R, (r, r), (r * 0.8, r * 0.8), sides=8)
            if m is None:
                continue
            col = mk.get("color") or "#ff00ff"
            rgb = tuple(int(col.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
            t, n, fc, _d = m
            out.append((t, n, fc, np.repeat(np.asarray(rgb, np.float32)[None], SIDES + 2, axis=0)))
        return out

    def _ears(self, item):
        """Two ear pucks on the sides of the head ellipsoid."""
        r, rot, c = np.array(item["radii"], float), np.array(item["rot"], float), np.array(item["center"], float)
        out = []
        for sgn in (1, -1):
            base = c + rot @ np.array([sgn * 0.9 * r[0], -0.05 * r[1], -0.05 * r[2]])
            tip = c + rot @ np.array([sgn * 1.12 * r[0], -0.05 * r[1], -0.08 * r[2]])
            m = segment_mesh(base, tip, rot, (0.22 * r[1], 0.12 * r[2]), (0.24 * r[1], 0.13 * r[2]), sides=8)
            if m is not None:
                t, n, fc, _d = m
                out.append((t, n, fc, np.repeat(np.asarray(self._tone("center"), np.float32)[None] * 1.05, SIDES + 2,
                                                  axis=0)))
        return out

    def _shade(self, colors, normals, light):
        """Face colors: the guide's colors with its soft studio light, or for a light study a neutral material cel-lit
        by the shot's lights (one hard step per light: lit or not)."""
        if not self.study:
            return colors * _lit(normals, light)[:, None]
        return self._study_rgb(normals)

    def _study_rgb(self, normals):
        normals = np.asarray(normals, float)
        acc = np.zeros((len(normals), 3), np.float32)
        amb = [L for L in self.study if L["role"] == "ambient"]
        acc += np.asarray(amb[0]["rgb"] if amb else (0.16, 0.17, 0.22), np.float32) * (amb[0]["intensity"] if amb else 1.0)
        for L in self.study:
            if not L.get("dir"):
                continue
            ndl = normals @ np.asarray(L["dir"], float)
            step = (ndl > 0.08).astype(np.float32)  # a hard cel terminator
            acc += step[:, None] * np.asarray(L["rgb"], np.float32) * float(L["intensity"])
        return np.clip(STUDY_ALBEDO * acc / 1.18, 0, 255).astype(np.float32)

    def _tone(self, side):
        base = np.array(GHOST_GRAY if self.ghost == "gray" else COLORS[side], np.float32)
        return (base + base.mean()) / 2 if self.ghost == "onion" else base

    @staticmethod
    def _nose(item, sides=8):
        """A small cone from just inside the face surface out along the facing direction (local +z)."""
        r, rot, c = np.array(item["radii"], float), np.array(item["rot"], float), np.array(item["center"], float)
        ring = 0.17 * min(r[0], r[1])
        ang = np.linspace(0, 2 * np.pi, sides, endpoint=False)
        base = c + np.stack([ring * np.cos(ang), ring * np.sin(ang), np.full(sides, 0.93 * r[2])], axis=1) @ rot.T
        apex = c + rot @ np.array([0.0, 0.0, 1.38 * r[2]])
        tris = np.array([(apex, base[i], base[(i + 1) % sides]) for i in range(sides)])
        return tris, _outward(tris, c + rot @ np.array([0.0, 0.0, 0.93 * r[2]]))

    def _camera_space(self, cam):
        """Camera-space triangles that face the camera, clipped to the near plane: `ctri` and their source index `src`.

        Also the depth range of the figure (`zmin`, `zinv`) that the depth shading is relative to."""
        rel = self.verts - np.array(cam.pos)
        cs = rel @ np.array([cam.right, cam.up, cam.fwd]).T  # (T, 3, 3): x right, y up, z depth
        z = cs[..., 2]
        ahead = z[z > NEAR]
        self.zmin = float(ahead.min()) if len(ahead) else 0.0
        self.zinv = 1.0 / max(float(ahead.max() - ahead.min()) if len(ahead) else 0.0, 0.6)
        self.zfar = float(z.max()) if z.size else 0.0  # the farthest camera depth anything of the figure reaches
        if self.head:
            self.zfar = max(self.zfar, float(np.array(cam.fwd) @ (self.head.c - np.array(cam.pos)) + self.head.r.max()))
        front = ((-rel[:, 0]) * self.normals).sum(axis=1) > 0
        n_in = (z > NEAR).sum(axis=1)
        whole = front & (n_in == 3)
        keep, src = [cs[whole]], [np.flatnonzero(whole)]
        for t in np.flatnonzero(front & (n_in > 0) & (n_in < 3)):  # straddles the near plane: clip the polygon
            poly = []
            for i in range(3):
                a, b = cs[t, i], cs[t, (i + 1) % 3]
                if a[2] > NEAR:
                    poly.append(a)
                if (a[2] > NEAR) != (b[2] > NEAR):
                    poly.append(a + (b - a) * ((NEAR - a[2]) / (b[2] - a[2])))
            for i in range(1, len(poly) - 1):
                keep.append(np.array([poly[0], poly[i], poly[i + 1]])[None])
                src.append(np.array([t]))
        self.ctri = np.concatenate(keep)
        self.src = np.concatenate(src)

    def bounds(self, cam):
        """(x0, y0, x1, y1) in 1x px covering everything drawn, or None."""
        boxes = []
        if len(self.ctri):
            k = cam.focal / self.ctri[..., 2]
            u, v = cam.cx + self.ctri[..., 0] * k, cam.cy - self.ctri[..., 1] * k
            boxes.append((u.min(), v.min(), u.max(), v.max()))
        if self.head and self.head.box:
            boxes.append(self.head.box)
        if not boxes:
            return None
        return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


class ModelFigure(Figure):
    """A set piece's 3D model in the guide's z-buffer: flat-shaded facets grouped by the direction they face (one tone
    and one outline per group), so mannequins and models hide each other correctly."""

    def __init__(self, model, cam, color=(196, 190, 180)):
        tris, shade = model
        self.ghost, self.style, self.markers, self.hands = None, "model", [], None
        self.height = float(np.ptp(tris[..., 1])) or 1.0
        self.head = self.base = None
        light = light_dir(cam)
        tris = np.asarray(tris, float)
        n = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
        n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
        toward = np.array(cam.pos) - tris.mean(axis=1)  # kept two-sided: back faces are hidden by the z-buffer
        n[(n * toward).sum(axis=1) < 0] *= -1
        sn = np.asarray(shade, float)  # smooth normals: two-sided, turned the same way as the faces
        sn[(sn * toward).sum(axis=1) < 0] *= -1
        lam = np.maximum(0.0, sn @ light)
        inv = np.digitize(lam, (0.25, 0.6))  # three cel tones: shadow, mid, light (the outlines fall between them)
        tones = (0.62, 0.84, 1.04)
        self.verts, self.normals, self.tri_face = tris, n, inv
        self.nfaces = 3 + 2
        self.nose_face, self.head_face = 3, 4
        self.face_col = np.zeros((self.nfaces, 3), np.float32)
        self.face_col[:3] = np.asarray(color, np.float32)[None] * np.array(tones, np.float32)[:, None]
        self.nose_color = np.zeros(3, np.float32)
        self.face = np.zeros(3, np.float32)
        self._camera_space(cam)


# Rasterizer ----------------------------------------------------------------------------------------
def _rows(u, v, ylo, yhi, w):
    """For every triangle, the covered pixel span [j0, j1) of each of its rows (centers at j + 0.5), as flat arrays."""
    nrows = np.maximum(yhi - ylo, 0)
    start = np.cumsum(nrows) - nrows
    tri = np.repeat(np.arange(len(nrows)), nrows)
    yc = ylo[tri] + (np.arange(len(tri)) - start[tri]) + 0.5
    xl = np.full(len(tri), np.inf)
    xr = np.full(len(tri), -np.inf)
    for e in range(3):
        a, b = e, (e + 1) % 3
        ax, ay, bx, by = u[tri, a], v[tri, a], u[tri, b], v[tri, b]
        dy = by - ay
        cross = (yc >= np.minimum(ay, by)) & (yc < np.maximum(ay, by))
        x = ax + (yc - ay) * (bx - ax) / np.where(dy == 0, 1.0, dy)
        xl, xr = np.where(cross, np.minimum(xl, x), xl), np.where(cross, np.maximum(xr, x), xr)
    j0 = np.ceil(xl - 0.5 - 1e-6)
    j1 = np.ceil(xr - 0.5 + 1e-6)
    empty = ~((xr >= xl) & (j1 > j0))
    j0 = np.where(empty, w, np.clip(j0, 0, w)).astype(np.int32)  # empty rows: j0 > j1, so they never widen a box
    j1 = np.where(empty, 0, np.clip(j1, 0, w)).astype(np.int32)
    return nrows, start, yc, j0, j1


def _raster(zb, ib, u, v, iz, ids, ylo, yhi, w):
    """Draw triangles (screen x, y in `u`, `v`, inverse depth `iz`, face ids; rows ylo..yhi) into the z-buffer."""
    nrows, start, yc, j0, j1 = _rows(u, v, ylo, yhi, w)
    x0, y0 = u[:, 0], v[:, 0]
    dx1, dy1, dx2, dy2 = u[:, 1] - x0, v[:, 1] - y0, u[:, 2] - x0, v[:, 2] - y0
    area = dx1 * dy2 - dx2 * dy1
    d1, d2 = iz[:, 1] - iz[:, 0], iz[:, 2] - iz[:, 0]
    ok = np.abs(area) > 0.02  # thinner slivers cover no pixel
    area = np.where(ok, area, 1.0)
    pa, pb = (d1 * dy2 - d2 * dy1) / area, (d2 * dx1 - d1 * dx2) / area  # inverse depth is linear on the screen
    idt = ib.dtype.type
    for t in np.flatnonzero(ok & (nrows > 0)):
        s, e = start[t], start[t] + nrows[t]
        step = 40 if nrows[t] > 120 else nrows[t]  # long slivers go in strips so their boxes stay tight
        for a in range(s, e, step):
            b = min(a + step, e)
            r0, r1 = j0[a:b], j1[a:b]
            lo, hi = int(r0.min()), int(r1.max())
            if hi <= lo:
                continue
            cols = np.arange(lo, hi, dtype=np.int32)
            ys = int(ylo[t] + a - s)
            zr = (iz[t, 0] + pb[t] * (yc[a:b] - y0[t])).astype(np.float32)
            zc = (pa[t] * (cols + 0.5 - x0[t])).astype(np.float32)
            z = zr[:, None] + zc[None, :]
            zs = zb[ys:ys + b - a, lo:hi]
            win = (cols >= r0[:, None]) & (cols < r1[:, None]) & (z > zs)
            np.copyto(zs, z, where=win)
            np.copyto(ib[ys:ys + b - a, lo:hi], idt(ids[t]), where=win)


def _raster_head(zb, ib, h, cam, ss, ox, oy, slot):
    """Ray-cast the head ellipsoid into the z-buffer: the ray parameter is the camera depth."""
    if h.box is None:
        return
    height, width = zb.shape
    c0, c1 = max(0, math.floor(h.box[0] * ss - ox)), min(width, math.ceil(h.box[2] * ss - ox))
    r0, r1 = max(0, math.floor(h.box[1] * ss - oy)), min(height, math.ceil(h.box[3] * ss - oy))
    if c1 <= c0 or r1 <= r0:
        return
    f = np.float32
    dx = (((ox + np.arange(c0, c1) + 0.5) / ss - cam.cx) / cam.focal).astype(f)
    dy = (-((oy + np.arange(r0, r1) + 0.5) / ss - cam.cy) / cam.focal).astype(f)
    ar, br, fr, o = h.Ar, h.Br, h.Fr, h.O
    # |o + t (dx ar + dy br + fr)|^2 = 1 is a t^2 + 2 b t + cc = 0, with a and b quadratic and linear in (dx, dy)
    a = (dx * dx * f(ar @ ar))[None, :] + (f(2 * (ar @ br)) * dy + f(2 * (ar @ fr)))[:, None] * dx[None, :] \
        + (dy * dy * f(br @ br) + f(2 * (br @ fr)) * dy + f(fr @ fr))[:, None]
    b = (dx * f(o @ ar))[None, :] + (dy * f(o @ br) + f(o @ fr))[:, None]
    disc = b * b - a * f(h.cc)
    t = (-b - np.sqrt(np.maximum(disc, f(0)))) / a
    hit = (disc > 0) & (t > NEAR)
    inv = f(1) / np.where(hit, t, f(1))
    zs = zb[r0:r1, c0:c1]
    win = hit & (inv > zs)
    np.copyto(zs, inv, where=win)
    np.copyto(ib[r0:r1, c0:c1], ib.dtype.type(slot), where=win)


# Edges, occlusion and shading ----------------------------------------------------------------------
def _grow(m):
    """4-neighborhood dilation of a boolean mask."""
    out = m.copy()
    out[:, 1:] |= m[:, :-1]
    out[:, :-1] |= m[:, 1:]
    out[1:] |= m[:-1]
    out[:-1] |= m[1:]
    return out


def _edges(g, width):
    """Pixels on a facet or silhouette line. g holds the visible face (group id, -1 = nothing) of every pixel.

    A line is `width` supersampled pixels wide (2 to 4): centered on the boundary between two faces, or just inside
    the figure along its outline.
    """
    dx, dy = g[:, 1:] != g[:, :-1], g[1:] != g[:-1]  # a boundary lies between columns j, j + 1 (rows i, i + 1)
    edge = np.zeros(g.shape, bool)
    edge[:, 1:] |= dx
    edge[:, :-1] |= dx
    edge[1:] |= dy
    edge[:-1] |= dy
    if width >= 3:  # one more pixel on one side, and on both sides for 4
        edge[:, 2:] |= dx[:, :-1]
        edge[2:] |= dy[:-1]
    if width >= 4:
        edge[:, :-2] |= dx[:, 1:]
        edge[:-2] |= dy[1:]
    fig = g >= 0
    outline = _grow(~fig) & fig  # along the outline the line lies inside the figure
    for _ in range(width - 1):
        outline = _grow(outline) & fig
    return edge | outline


def _hide_behind_blocks(alpha, zb, cam, ss, ox, oy, blocks, bias, zfar):
    """Clear `alpha` (the figure's alpha plane) where the camera ray enters a layout block (at camera depth t)
    before reaching the figure. A block that starts deeper than `zfar`, the farthest the figure reaches, cannot hide
    anything."""
    right, up, fwd = np.array(cam.right), np.array(cam.up), np.array(cam.fwd)
    height, width = alpha.shape
    for b in blocks:
        if b.zmin >= zfar:
            continue
        r0, r1, c0, c1 = 0, height, 0, width
        if b.rect is not None:  # only the part of the figure inside the block's screen rectangle can be hidden
            c0, c1 = max(0, math.floor(b.rect[0] * ss - ox)), min(width, math.ceil(b.rect[2] * ss - ox))
            r0, r1 = max(0, math.floor(b.rect[1] * ss - oy)), min(height, math.ceil(b.rect[3] * ss - oy))
            if c1 <= c0 or r1 <= r0:
                continue
        sub = alpha[r0:r1, c0:c1]
        rr, cc = np.nonzero(sub)
        if not len(rr):
            continue
        x = ((ox + c0 + cc + 0.5) / ss - cam.cx) / cam.focal
        y = -((oy + r0 + rr + 0.5) / ss - cam.cy) / cam.focal
        t = b.entry(cam.pos, x[:, None] * right + y[:, None] * up + fwd)  # unit depth along the axis: t is camera depth
        hidden = t < 1.0 / zb[r0:r1, c0:c1][rr, cc] - bias
        sub[rr[hidden], cc[hidden]] = 0


def _mouth_mask(x, y, shape):
    """Which face-disc points are mouth, in the head's unit-sphere coordinates (x across, y = height above the resting
    line's center, which sits 0.47 below the middle). None and rest are the plain line the mannequin always had; the other
    shapes are the lip-sync shapes of animator/lipsync.py: a pressed line, a small oval, a wide open oval, a round O, a
    slit with teeth and a wide flat grin."""
    f = np.float32
    if shape == "closed":
        return (np.abs(x) < 0.2) & (np.abs(y) < 0.03)
    if shape == "small":
        return (x / f(0.12)) ** 2 + (y / f(0.055)) ** 2 < 1
    if shape == "wide":
        return (x / f(0.17)) ** 2 + ((y - f(0.01)) / f(0.10)) ** 2 < 1
    if shape == "round":
        return (x / f(0.085)) ** 2 + ((y - f(0.01)) / f(0.095)) ** 2 < 1
    if shape == "teeth":
        return (np.abs(x) < 0.2) & (np.abs(y) < 0.04)
    if shape == "ee":
        return (np.abs(x) < 0.3) & (np.abs(y) < 0.05)
    return (np.abs(x) < 0.24) & (np.abs(y) < 0.045)


def _shade_head(fg, h, cam, light, ss, cols, rows, z, edge):
    """Colors (N, 3) of head pixels (absolute supersampled pixel columns, rows; camera depth z).

    A gray ellipsoid lit like the bones, with a lighter face disc and two small eyes painted on its surface so that
    they foreshorten properly. All float32."""
    f = np.float32
    dx = ((cols + f(0.5)) / f(ss) - f(cam.cx)) / f(cam.focal)
    dy = -((rows + f(0.5)) / f(ss) - f(cam.cy)) / f(cam.focal)
    s = [o + z * (dx * ar + dy * br + fr)  # the surface point in the local unit-sphere space
         for o, ar, br, fr in zip(h.O.tolist(), h.Ar.tolist(), h.Br.tolist(), h.Fr.tolist())]
    lc, ir = h.shading_vectors(light)  # n . l = sum(s_j lc_j) / |s / r|, the surface normal pointing along s / r
    ndl = (s[0] * lc[0] + s[1] * lc[1] + s[2] * lc[2]) / np.sqrt(
        (s[0] * ir[0]) ** 2 + (s[1] * ir[1]) ** 2 + (s[2] * ir[2]) ** 2)
    lit = f(0.55) + f(0.45) * np.maximum(ndl, f(0))
    depth = depth_factor(z, f(fg.zmin), f(fg.zinv))
    col = fg.base * (lit * depth)[:, None]
    if fg.study:  # light study: the head's surface normals lit like the body (normal ~ s / r, in world space)
        nl = np.stack([s[0] * ir[0], s[1] * ir[1], s[2] * ir[2]], axis=1)
        nl = nl @ h.R.T.astype(f)
        nl /= np.maximum(np.linalg.norm(nl, axis=1, keepdims=True), f(1e-9))
        col = fg._study_rgb(nl) * f(1.18)
        col[edge] *= f(EDGE)
        disc = np.flatnonzero(s[2] >= DISC)
        d = [x[disc] for x in s]
        for e in EYES:
            dark = disc[_eye_pixels(d, e, getattr(fg, "eyes", None) == "blink")]
            col[dark] *= f(0.35)
        return col
    if fg.style == "body":  # hair over the back and the crown: the head's facing reads even from behind
        hair = np.flatnonzero((s[2] < -0.15) | ((s[1] > 0.55) & (s[2] < 0.35)))
        col[hair] = np.array(HAIR, np.float32) * (lit[hair] * depth[hair])[:, None]
    disc = np.flatnonzero(s[2] >= DISC)  # the face stays light even when turned from the light, so it reads from any side
    col[disc] = fg.face * np.minimum(f(1), (f(0.8) + f(0.2) * lit[disc]) * depth[disc])[:, None]
    d = [x[disc] for x in s]
    if fg.style == "body":  # the mouth: a short dark line below the nose, open or round while the character speaks
        shape = getattr(fg, "mouth", None)
        mouth = disc[_mouth_mask(d[0], d[1] + f(0.47), shape)]
        col[mouth] = fg.nose_color * np.minimum(f(1), lit[mouth] * depth[mouth])[:, None]
        if shape == "teeth":  # a row of upper teeth over the lower lip
            teeth = disc[(np.abs(d[0]) < 0.17) & (np.abs(d[1] + f(0.47)) < 0.012)]
            col[teeth] = fg.face * np.minimum(f(1), (f(0.8) + f(0.2) * lit[teeth]) * depth[teeth])[:, None]
    for e in EYES:
        dark = disc[_eye_pixels(d, e, getattr(fg, "eyes", None) == "blink")]
        col[dark] = fg.nose_color * np.minimum(f(1), lit[dark] * depth[dark])[:, None]
    col[edge] *= f(EDGE)
    return col


def _shade_band(rgba, ib, zb, r0, r1, margin, line, tcol, tfig, depth, heads, cam, light, ss, ox, oy, opacity):
    """Shade the covered pixels of rows r0..r1 into `rgba` (flat, packed R, G, B, A); the rows above and below that
    the facet edges need are `margin` more. Working on bands keeps the temporaries small. Returns the pixel count."""
    height, width = ib.shape
    a = max(0, r0 - margin)
    sub = ib[a:min(height, r1 + margin)]
    band = sub[r0 - a:r1 - a]
    flat = np.flatnonzero(band >= 0)
    if not len(flat):
        return 0
    edge = _edges(sub, line)[r0 - a:r1 - a].ravel()[flat]
    tid = np.take(band.ravel(), flat).astype(np.intp)
    z = np.take(zb[r0:r1].ravel(), flat)
    np.reciprocal(z, out=z)
    if len(depth[0]) == 1:  # the depth shading is relative to each figure's own depth range
        k = z - depth[0][0]
        k *= depth[1][0]
    else:
        k = z - depth[0][tfig[tid]]
        k *= depth[1][tfig[tid]]
    np.clip(k, 0, 1, out=k)
    k *= -0.5
    k += 1.18
    k[edge] *= EDGE
    col = np.take(tcol, tid, axis=1)  # (3, N)
    col *= k
    for fg, slot in heads:
        sel = np.flatnonzero(tid == slot)
        if len(sel):
            rows, cols = np.divmod(flat[sel], width)
            col[:, sel] = _shade_head(fg, fg.head, cam, light, ss, (cols + ox).astype(np.float32),
                                      (rows + (r0 + oy)).astype(np.float32), z[sel], edge[sel]).T
    col += 0.5
    np.clip(col, 0, 255, out=col)
    px = np.empty((len(flat), 4), np.uint8)
    px[:, :3] = col.T
    px[:, 3] = round(opacity * 255)
    rgba[r0 * width:r1 * width][flat] = px.view(np.uint32).reshape(-1)
    return len(flat)


def render(figs, cam, ss, region, line, blocks=(), opacity=1.0):
    """Rasterize figures into one z-buffer over region (x0, y0, x1, y1 in 1x px) at ss times the resolution.

    line: width of facet edges in supersampled pixels (2 to 4). Returns a Pillow RGBA image (region height * ss by
    region width * ss) with the figures' colors, alpha = opacity where they are and 0 elsewhere; None when nothing
    shows. Paste it with itself as the mask: image.paste(rgba, box, rgba). Layout blocks hide what is behind them
    (`blocks`: objects with `rect`, a screen rectangle in 1x px, `zmin`, the camera depth of their nearest point, and
    `entry(eye, dirs)`).
    """
    x0, y0, x1, y1 = region
    ox, oy = x0 * ss, y0 * ss
    width, height = (x1 - x0) * ss, (y1 - y0) * ss
    faces = sum(fg.nfaces for fg in figs)  # every figure's faces, then one more slot per head
    idt = np.int16 if faces < 32000 else np.int32
    zb = np.zeros((height, width), np.float32)  # inverse depth: larger is nearer, 0 is empty
    ib = np.full((height, width), -1, idt)  # face (or head) in front at each pixel
    tcol = np.zeros((3, faces), np.float32)  # face colors by channel, before depth shading
    tfig = np.zeros(faces, np.intp)
    ids, tris = [], []
    base = 0
    for i, fg in enumerate(figs):
        tcol[:, base:base + fg.nfaces] = fg.face_col.T
        tfig[base:base + fg.nfaces] = i
        ids.append(fg.tri_face[fg.src] + base)
        tris.append(fg.ctri)
        base += fg.nfaces
    ids, tris = np.concatenate(ids), np.concatenate(tris)
    if len(ids):
        k = cam.focal * ss / tris[..., 2]
        u, v = cam.cx * ss - ox + tris[..., 0] * k, cam.cy * ss - oy - tris[..., 1] * k
        ylo = np.maximum(np.ceil(v.min(axis=1) - 0.5), 0).astype(np.intp)
        yhi = np.minimum(np.ceil(v.max(axis=1) - 0.5), height).astype(np.intp)
        _raster(zb, ib, u, v, 1.0 / tris[..., 2], ids, ylo, yhi, width)
    heads, base = [], 0
    for fg in figs:
        if fg.head:
            _raster_head(zb, ib, fg.head, cam, ss, ox, oy, base + fg.head_face)
            heads.append((fg, base + fg.head_face))
        base += fg.nfaces
    depth = (np.array([fg.zmin for fg in figs], np.float32), np.array([fg.zinv for fg in figs], np.float32))
    rgba = np.zeros(height * width, np.uint32)  # one little-endian R, G, B, A element per pixel
    light, drawn = light_dir(cam), 0
    step = max(32, 400_000 // width)
    for r0 in range(0, height, step):
        drawn += _shade_band(rgba, ib, zb, r0, min(height, r0 + step), line, line, tcol, tfig, depth, heads, cam, light,
                             ss, ox, oy, opacity)
    if not drawn:
        return None
    if blocks:
        _hide_behind_blocks(rgba.view(np.uint8).reshape(height, width, 4)[..., 3], zb, cam, ss, ox, oy, blocks,
                            0.025 * max(fg.height for fg in figs), max(fg.zfar for fg in figs))
    return Image.frombuffer("RGBA", (width, height), rgba, "raw", "RGBA", 0, 1)
