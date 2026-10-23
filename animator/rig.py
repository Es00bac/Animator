"""Humanoid mannequin rig, forward kinematics, pose presets and the 3D staging camera.

World: meters, +Y up, floor at y=0. The default camera sits at +Z looking toward -Z,
so screen right is +X. A character with yaw 0 faces the camera.

Joint rotations are degrees [x, y, z] with body-relative meanings that are the same
on both sides of the body (the code mirrors the right side for you):
  x  flex: positive swings the part below the joint toward the character's front.
     Shoulder/hip +x = arm/thigh forward. Elbow +x = bend. Knee +x = bend (shin back).
     Spine/chest/neck/head +x = bend or nod forward. Wrist +x = flex palm-side.
     Ankle +x = point the toes down; negative lifts the toes.
  z  spread: on limbs, positive swings away from the body's midline (shoulder z 90 =
     arm straight out to the side). On the spine, neck and head, positive leans or
     tilts toward the character's own left.
  y  twist: on the spine, neck and head, positive turns toward the character's own
     left. On limbs, positive rotates the limb outward.
A joint rotates everything below it: rotating l_shoulder moves the left upper arm,
forearm and hand.

Root: {"pos": [x, y, z], "yaw": deg, "pitch": deg, "roll": deg}. pos is the floor point under
the pelvis; raise y to jump. yaw 0 faces the camera (+Z), 90 faces screen right (+X), -90
screen left, 180 faces away. pitch turns the whole body about the pelvis: positive pitches
forward (360 is a front flip, -360 a back flip). roll tips the whole body toward the
character's own left (a cartwheel). Angles accumulate: keep counting past 360 rather than
wrapping, so a later key does not spin back.
"""

import math

from . import timing

# name, parent, rest offset from parent (units of body height), bone radius (units of height)
JOINTS = [
    ("pelvis", None, (0.0, 0.53, 0.0), 0.0),
    ("spine", "pelvis", (0.0, 0.09, 0.0), 0.060),
    ("chest", "spine", (0.0, 0.13, 0.0), 0.075),
    ("neck", "chest", (0.0, 0.09, 0.0), 0.070),
    ("head", "neck", (0.0, 0.04, 0.0), 0.026),
    ("l_shoulder", "chest", (0.11, 0.075, 0.0), 0.030),
    ("l_elbow", "l_shoulder", (0.0, -0.17, 0.0), 0.032),
    ("l_wrist", "l_elbow", (0.0, -0.15, 0.0), 0.026),
    ("l_hand", "l_wrist", (0.0, -0.075, 0.0), 0.024),
    ("r_shoulder", "chest", (-0.11, 0.075, 0.0), 0.030),
    ("r_elbow", "r_shoulder", (0.0, -0.17, 0.0), 0.032),
    ("r_wrist", "r_elbow", (0.0, -0.15, 0.0), 0.026),
    ("r_hand", "r_wrist", (0.0, -0.075, 0.0), 0.024),
    ("l_hip", "pelvis", (0.085, -0.03, 0.0), 0.055),
    ("l_knee", "l_hip", (0.0, -0.23, 0.0), 0.050),
    ("l_ankle", "l_knee", (0.0, -0.225, 0.0), 0.040),
    ("l_toe", "l_ankle", (0.0, -0.03, 0.09), 0.030),
    ("r_hip", "pelvis", (-0.085, -0.03, 0.0), 0.055),
    ("r_knee", "r_hip", (0.0, -0.23, 0.0), 0.050),
    ("r_ankle", "r_knee", (0.0, -0.225, 0.0), 0.040),
    ("r_toe", "r_ankle", (0.0, -0.03, 0.09), 0.030),
]
JOINT_INDEX = {j[0]: j for j in JOINTS}
# Joints that accept rotations in pose keys.
POSABLE = ["pelvis", "spine", "chest", "neck", "head",
           "l_shoulder", "l_elbow", "l_wrist", "r_shoulder", "r_elbow", "r_wrist",
           "l_hip", "l_knee", "l_ankle", "r_hip", "r_knee", "r_ankle"]
# Human range of motion per posable joint, degrees, as (min, max) for [bend, twist, side-bend or spread]. solve() clamps
# every pose to it (no twisted necks, broken spines, backward feet or knees bending the wrong way) unless the
# character's body says {"limits": false}. Whole-body turns and flips go on the root, which is never limited.
LIMITS = {
    "pelvis": ((-40, 40), (-45, 45), (-30, 30)),
    "spine": ((-30, 60), (-35, 35), (-30, 30)),
    "chest": ((-25, 40), (-35, 35), (-25, 25)),
    "neck": ((-70, 60), (-60, 60), (-35, 35)),
    "head": ((-35, 35), (-30, 30), (-25, 25)),
    "shoulder": ((-60, 180), (-90, 90), (-40, 180)),
    "elbow": ((0, 150), (-85, 85), (-10, 10)),
    "wrist": ((-80, 80), (-25, 25), (-30, 40)),
    "hip": ((-30, 140), (-45, 45), (-40, 75)),
    "knee": ((0, 155), (-10, 10), (-5, 5)),
    "ankle": ((-50, 45), (-30, 30), (-30, 30)),
}


def limit(name: str, xyz) -> list:
    """The joint's angles clamped to the human range (LIMITS)."""
    part = name[2:] if name[:2] in ("l_", "r_") else name
    lim = LIMITS.get(part)
    v = list(xyz or [0, 0, 0])[:3] + [0] * (3 - len(xyz or []))
    if not lim:
        return v
    return [min(hi, max(lo, a)) for a, (lo, hi) in zip(v, lim)]


def violations(pose: dict, tolerance: float = 0.5) -> list:
    """[(joint, axis, value, (min, max))] for every angle of a pose outside the human range."""
    out = []
    for name, xyz in (pose.get("joints") or {}).items():
        clamped = limit(name, xyz)
        for i, (a, c) in enumerate(zip(list(xyz) + [0] * 3, clamped)):
            if abs(a - c) > tolerance:
                part = name[2:] if name[:2] in ("l_", "r_") else name
                out.append((name, "xyz"[i], round(a, 1), LIMITS[part][i]))
    return out


# Bones whose sole child points down: positive flex is a negative raw X rotation.
_DOWN = {"shoulder", "elbow", "wrist", "hip"}
# Head ellipsoid relative to the head joint (units of height): center offset and radii.
HEAD_CENTER = (0.0, 0.055, 0.008)
HEAD_RADII = (0.062, 0.075, 0.068)
PELVIS_HEIGHT = 0.53

# Per-character skeleton (docs/design.md "Character proportions"). body.proportions multiplies segment lengths,
# body.girth bone thickness, body.preset names a ready-made set (explicit keys override it). The default (no keys, or
# all 1) is the human above, bit for bit.
# AGENT-CONTRACT: web/js/rig3d.js bodyShape/solve/bones read JOINT_LENGTH, JOINT_GIRTH and BODY_PRESETS from /api/rig
# and repeat body_shape() step for step; change both sides together.
LENGTH_KEYS = ("torso", "neck", "upper_arm", "forearm", "hand", "thigh", "shin", "foot", "shoulder_width", "hip_width")
GIRTH_KEYS = ("torso", "arm", "leg", "foot", "depth")  # + head_radii [x, y, z]; torso: number or 4 levels
# Which proportion scales each joint's rest offset, per axis (None: 1). Bones are named by their child joint.
JOINT_LENGTH = {
    "spine": (None, "torso", None), "chest": (None, "torso", None), "neck": (None, "torso", None),
    "head": (None, "neck", None), "shoulder": ("shoulder_width", "torso", None),
    "elbow": ("upper_arm",) * 3, "wrist": ("forearm",) * 3, "hand": ("hand",) * 3,
    "hip": ("hip_width", None, None), "knee": ("thigh",) * 3, "ankle": ("shin",) * 3, "toe": ("foot",) * 3,
}
# Which girth thickens each bone: an arm, leg or foot girth, or a level of the torso profile (0 pelvis, 1 waist,
# 2 chest, 3 neck: a bone between two levels takes their mean).
JOINT_GIRTH = {
    "spine": (0, 1), "chest": (1, 2), "neck": (2, 3), "head": (3, 3), "hip": (0, 0),
    "shoulder": "arm", "elbow": "arm", "wrist": "arm", "hand": "arm", "knee": "leg", "ankle": "leg", "toe": "foot",
}
BODY_PRESETS = {
    # AGENT-NOTE: values were tuned by eye on pose-guide renders (GET /api/shots/{id}/guide.png); re-render after
    # changing them. shoulder_width must clear the torso girth or the arms vanish inside the body.
    "chibi": {"note": "big-headed chibi human, about three heads tall",
              "proportions": {"torso": 0.8, "neck": 0.5, "upper_arm": 0.62, "forearm": 0.62, "hand": 0.8, "thigh": 0.55,
                              "shin": 0.55, "foot": 0.9, "shoulder_width": 0.9, "hip_width": 0.9},
              "girth": {"torso": 1.15, "arm": 1.2, "leg": 1.25, "head_radii": [1.9, 1.85, 1.9]}},
    "penguin": {"note": "egg-bodied chibi penguin: huge round head and belly, stubby legs in big boots, short flippers",
                "proportions": {"torso": 0.75, "neck": 0.3, "upper_arm": 0.45, "forearm": 0.45, "hand": 0.9,
                                "thigh": 0.3, "shin": 0.3, "foot": 1.4, "shoulder_width": 2.1, "hip_width": 1.3},
                "girth": {"torso": [1.3, 2.3, 2.2, 1.7], "depth": 1.45, "arm": 1.3, "leg": 1.5, "foot": 1.8,
                          "head_radii": [2.35, 2.05, 2.25]}, "ears": False},
    "duck": {"note": "small round rubber duck: big round body, round head, tiny legs, small wings",
             "proportions": {"torso": 0.6, "neck": 0.5, "upper_arm": 0.4, "forearm": 0.4, "hand": 0.8, "thigh": 0.2,
                             "shin": 0.2, "foot": 1.0, "shoulder_width": 2.1, "hip_width": 1.2},
             "girth": {"torso": [1.4, 2.6, 2.3, 1.2], "depth": 1.7, "arm": 1.2, "leg": 1.15, "foot": 1.35,
                       "head_radii": [1.75, 1.7, 1.75]}, "ears": False},
}
_ONES = (1.0, 1.0, 1.0, 1.0)


def _girth_value(v):
    if isinstance(v, (list, tuple)):
        return tuple(float(x) for x in (list(v) + [v[-1]] * 4)[:4])
    return (float(v),) * 4


def body_shape(body: dict | None) -> dict:
    """The resolved skeleton of a body: {"h", "build", "head_scale", "length": {key: k}, "girth": {"torso": (4 levels),
    "arm", "leg", "foot", "depth"}, "head": [x, y, z], "pelvis": rest pelvis height in units of h, "default": bool,
    "ears": bool (guide mannequin only)}.

    h is the scale of every offset and radius in meters. For a reshaped body it is height_m times STAND_TOP / its own
    rest top, so height_m stays the character's standing height (head top) whatever the proportions; head_scale is
    left out of that, as before. The pelvis follows the leg chain so the feet stand on the floor at rest as the human's
    do (_leg_low lands at REST_LOWEST)."""
    body = body or {}
    preset = BODY_PRESETS.get(body.get("preset") or "") or {}
    length = {k: 1.0 for k in LENGTH_KEYS}
    girth = {"torso": _ONES, "arm": 1.0, "leg": 1.0, "foot": None, "depth": 1.0}
    head = [1.0, 1.0, 1.0]
    for src in (preset, body):
        for k, v in (src.get("proportions") or {}).items():
            if k in length:
                length[k] = float(v)
        for k, v in (src.get("girth") or {}).items():
            if k == "torso":
                girth["torso"] = _girth_value(v)
            elif k == "head_radii":
                head = [float(x) for x in (list(v) + [1.0, 1.0, 1.0])[:3]]
            elif k in girth:
                girth[k] = float(v[0] if isinstance(v, (list, tuple)) else v)
    if girth["foot"] is None:
        girth["foot"] = girth["leg"]
    h = float(body.get("height_m", 1.7))
    default = (all(v == 1.0 for v in length.values()) and girth["torso"] == _ONES and head == [1.0, 1.0, 1.0]
               and girth["arm"] == girth["leg"] == girth["foot"] == girth["depth"] == 1.0)
    out = {"h": h, "build": float(body.get("build", 1.0)), "head_scale": float(body.get("head_scale", 1.0)),
           "length": length, "girth": girth, "head": head, "pelvis": PELVIS_HEIGHT, "default": default,
           "ears": bool(body.get("ears", preset.get("ears", True)))}
    if not default:
        out["pelvis"] = REST_LOWEST - _leg_low(out)
        out["h"] = h * STAND_TOP / _rest_top(out)
    return out


def part_name(name: str) -> str:
    """The joint name without its side: "l_knee" -> "knee"."""
    return name[2:] if name[:2] in ("l_", "r_") else name


def offset_scale(name: str, shape: dict):
    """Multipliers (x, y, z) of a joint's rest offset."""
    keys = JOINT_LENGTH.get(part_name(name))
    return tuple(shape["length"][k] if k else 1.0 for k in keys) if keys else (1.0, 1.0, 1.0)


def girth_ends(name: str, shape: dict):
    """Girth multipliers (at the parent end, at the joint end) of the bone named by its child joint."""
    g = JOINT_GIRTH.get(part_name(name))
    if g is None:
        return 1.0, 1.0
    if isinstance(g, str):
        return shape["girth"][g], shape["girth"][g]
    t = shape["girth"]["torso"]
    return t[g[0]], t[g[1]]


def girth_of(name: str, shape: dict) -> float:
    """One girth for the whole bone (the diamond rig and rig.bones radius): the mean of its ends."""
    a, b = girth_ends(name, shape)
    return (a + b) / 2


def _leg_low(shape: dict) -> float:
    """Lowest point of the leg bones (thigh, shin, foot: joint height minus bone radius) below the pelvis at rest, in
    units of h (build left out). The pelvis is set so this lands at REST_LOWEST, where the human's toe bone is."""
    y, low = {"pelvis": 0.0}, math.inf
    for name in ("l_hip", "l_knee", "l_ankle", "l_toe"):
        _n, parent, off, r = JOINT_INDEX[name]
        y[name] = y[parent] + off[1] * offset_scale(name, shape)[1]
        if name != "l_hip":  # the hip bone is the pelvis block, not a leg
            low = min(low, min(y[parent], y[name]) - r * girth_of(name, shape))
    return low


def _rest_top(shape: dict) -> float:
    """Height of the head's top at rest, in units of h (head_scale left out)."""
    y, name = shape["pelvis"], "head"
    while name != "pelvis":
        _n, parent, off, _r = JOINT_INDEX[name]
        y += off[1] * offset_scale(name, shape)[1]
        name = parent
    gy = shape["head"][1]
    return y + HEAD_CENTER[1] + (gy - 1.0) * HEAD_RADII[1] + HEAD_RADII[1] * gy


STAND_TOP = _rest_top(body_shape({}))  # the human's rest head top, units of height (1.01)
REST_LOWEST = PELVIS_HEIGHT + _leg_low(body_shape({}))  # the human's lowest point at rest (-0.015: the toe bone)


def check_body(body: dict | None) -> dict:
    """A body dict with its numbers parsed and its shape keys checked; raises ValueError on unknown names."""
    out = dict(body or {})
    for k in ("height_m", "head_scale", "build"):
        if k in out:
            out[k] = float(out[k])
    if "ears" in out and out["ears"] is not None:
        out["ears"] = bool(out["ears"])
    if out.get("preset") not in (None, "") and out["preset"] not in BODY_PRESETS:
        raise ValueError(f"unknown body preset {out['preset']!r}; presets: {', '.join(BODY_PRESETS)}")
    prop = out.get("proportions")
    if prop is not None:
        bad = [k for k in prop if k not in LENGTH_KEYS]
        if bad:
            raise ValueError(f"unknown proportions {bad}; use {', '.join(LENGTH_KEYS)}")
        out["proportions"] = {k: max(0.05, min(5.0, float(v))) for k, v in prop.items()}
    girth = out.get("girth")
    if girth is not None:
        bad = [k for k in girth if k not in GIRTH_KEYS + ("head_radii",)]
        if bad:
            raise ValueError(f"unknown girth keys {bad}; use {', '.join(GIRTH_KEYS + ('head_radii',))}")
        clean = {}
        for k, v in girth.items():
            vals = [max(0.05, min(5.0, float(x))) for x in (v if isinstance(v, (list, tuple)) else [v])]
            if k == "head_radii" and len(vals) != 3:
                raise ValueError("girth.head_radii is [x, y, z]")
            if k == "torso" and len(vals) not in (1, 4):
                raise ValueError("girth.torso is a number or [pelvis, waist, chest, neck]")
            clean[k] = vals if k == "head_radii" or len(vals) > 1 else vals[0]
        out["girth"] = clean
    return out


def describe_body(body: dict | None) -> str:
    """Words for a reshaped body (empty for the human default), for prompts."""
    shape = body_shape(body)
    if shape["default"]:
        return ""
    words = []
    preset = (body or {}).get("preset")
    if preset in BODY_PRESETS:
        words.append(BODY_PRESETS[preset]["note"])
    L = shape["length"]
    legs = (L["thigh"] * 0.23 + L["shin"] * 0.225) / 0.455
    if legs < 0.7:
        words.append("very short legs" if legs < 0.4 else "short legs")
    arms = (L["upper_arm"] * 0.17 + L["forearm"] * 0.15) / 0.32
    if arms < 0.7:
        words.append("very short arms" if arms < 0.45 else "short arms")
    if shape["head"][1] > 1.3:
        words.append("a very large head" if shape["head"][1] > 1.6 else "a large head")
    if max(shape["girth"]["torso"]) > 1.5:
        words.append("a round, wide body")
    return ", ".join(dict.fromkeys(words))


def _signs(name: str):
    side = name[:2] if name[:2] in ("l_", "r_") else ""
    part = name[2:] if side else name
    sx = -1.0 if part in _DOWN else 1.0
    if side == "r_":
        return sx, -1.0, -1.0
    if side == "l_":
        return sx, 1.0, 1.0
    return sx, 1.0, -1.0


# Small 3x3 matrix helpers (row-major lists) so this module needs no numpy.
def _mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def _apply(m, v):
    return [m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
            m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
            m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2]]


def rot_x(d):
    c, s = math.cos(math.radians(d)), math.sin(math.radians(d))
    return [[1, 0, 0], [0, c, -s], [0, s, c]]


def rot_y(d):
    c, s = math.cos(math.radians(d)), math.sin(math.radians(d))
    return [[c, 0, s], [0, 1, 0], [-s, 0, c]]


def rot_z(d):
    c, s = math.cos(math.radians(d)), math.sin(math.radians(d))
    return [[c, -s, 0], [s, c, 0], [0, 0, 1]]


IDENTITY = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]


def local_rotation(name: str, xyz) -> list:
    sx, sy, sz = _signs(name)
    x, y, z = (xyz or [0, 0, 0])[:3]
    return _mul(_mul(rot_y(sy * y), rot_x(sx * x)), rot_z(sz * z))


def solve(pose: dict, body: dict | None = None) -> dict:
    """Forward kinematics. Returns {joint: {"pos": [x,y,z], "rot": 3x3}} in world space."""
    body = body or {}
    shape = body_shape(body)
    h, build = shape["h"], shape["build"]
    root = pose.get("root") or {}
    rpos = root.get("pos") or [0, 0, 0]
    joints = pose.get("joints") or {}
    if body.get("limits", True):
        joints = {n: limit(n, v) for n, v in joints.items()}
    out = {}
    for name, parent, off, _r in JOINTS:
        local = local_rotation(name, joints.get(name)) if name in POSABLE else IDENTITY
        # AGENT-GUARD: multiplying by the proportion last keeps default bodies bit-identical (x * 1.0 == x).
        sx, sy, sz = offset_scale(name, shape)
        offset = [off[0] * h * build * sx, off[1] * h * sy, off[2] * h * sz]
        if parent is None:
            # Whole-body orientation: yaw (facing), then pitch (positive = forward flip) and roll (positive = tip
            # toward the character's own left, as in a cartwheel), all about the pelvis.
            base = _mul(_mul(rot_y(root.get("yaw", 0)), rot_x(root.get("pitch", 0))), rot_z(-root.get("roll", 0)))
            pos = [rpos[0], rpos[1] + shape["pelvis"] * h, rpos[2]]
            out[name] = {"pos": pos, "rot": _mul(base, local)}
            continue
        p = out[parent]
        delta = _apply(p["rot"], offset)
        out[name] = {"pos": [p["pos"][i] + delta[i] for i in range(3)], "rot": _mul(p["rot"], local)}
    return out


def side_of(name: str) -> str:
    return "left" if name.startswith("l_") else "right" if name.startswith("r_") else "center"


def bones(world: dict, body: dict | None = None) -> list:
    """Drawable capsules: {joint, a, b, radius, side}. Plus the head ellipsoid as kind 'head'."""
    shape = body_shape(body)
    h, build = shape["h"], shape["build"]
    out = []
    for name, parent, _off, r in JOINTS:
        if parent is None or r <= 0:
            continue
        g = girth_of(name, shape)
        out.append({"kind": "bone", "joint": name, "a": world[parent]["pos"], "b": world[name]["pos"],
                    "radius": r * h * build * g, "side": side_of(name)})
        if not shape["default"]:
            out[-1]["girth"] = g  # widens the diamond's cap (docs/design.md "Mannequin look")
    head = world["head"]
    center_local, radii = head_local(shape)
    c = _apply(head["rot"], center_local)
    center = [head["pos"][i] + c[i] for i in range(3)]
    out.append({"kind": "head", "joint": "head", "center": center, "rot": head["rot"],
                "radii": radii, "side": "center",
                "facing": _apply(head["rot"], [0, 0, 1]), "up": _apply(head["rot"], [0, 1, 0])})
    return out


def head_local(shape: dict):
    """(center in the head joint's frame, radii), meters. A bigger head (head_scale, head_radii y) grows upward from
    where the human's chin is, so it never swallows the neck."""
    h, hs, g = shape["h"], shape["head_scale"], shape["head"]
    lift = (hs * g[1] - 1.0) * HEAD_RADII[1] * h
    return ([HEAD_CENTER[0] * h, HEAD_CENTER[1] * h + lift, HEAD_CENTER[2] * h],
            [r * h * hs * k for r, k in zip(HEAD_RADII, g)])


# Poses ---------------------------------------------------------------------------
def _mirror(joints: dict) -> dict:
    out = {}
    for name, v in joints.items():
        if name.startswith("l_"):
            out["r_" + name[2:]] = list(v)
        elif name.startswith("r_"):
            out["l_" + name[2:]] = list(v)
        else:  # center joints: lean and twist flip direction
            out[name] = [v[0], -v[1], -v[2]]
    return out


def _arms(sx=0, sz=6, ex=8):
    return {"l_shoulder": [sx, 0, sz], "r_shoulder": [sx, 0, sz], "l_elbow": [ex, 0, 0], "r_elbow": [ex, 0, 0]}


# Each preset: joints (degrees, body-relative), optional root_dy (units of height) and note.
PRESETS = {
    "stand": {"joints": _arms(), "note": "relaxed standing"},
    "t_pose": {"joints": {"l_shoulder": [0, 0, 90], "r_shoulder": [0, 0, 90]}, "note": "arms straight out"},
    "a_pose": {"joints": {"l_shoulder": [0, 0, 45], "r_shoulder": [0, 0, 45]}, "note": "arms 45 degrees down"},
    "contrapposto": {"joints": {**_arms(), "pelvis": [0, 0, -4], "chest": [0, 0, 5], "l_hip": [0, 0, 3],
                                "r_knee": [10, 0, 0], "r_hip": [4, 0, -2], "head": [0, 0, -4]},
                     "note": "weight on left leg, relaxed"},
    "walk_contact": {"joints": {"l_hip": [28, 0, 0], "l_knee": [4, 0, 0], "l_ankle": [-12, 0, 0],
                                "r_hip": [-16, 0, 0], "r_knee": [12, 0, 0], "r_ankle": [14, 0, 0],
                                "l_shoulder": [-20, 0, 6], "r_shoulder": [22, 0, 6],
                                "l_elbow": [10, 0, 0], "r_elbow": [22, 0, 0], "chest": [2, -6, 0], "pelvis": [0, 5, 0]},
                     "root_dy": -0.012, "note": "left heel strikes; mirror for right"},
    "walk_passing": {"joints": {"l_hip": [-2, 0, 0], "l_knee": [6, 0, 0], "r_hip": [22, 0, 0],
                                "r_knee": [48, 0, 0], "r_ankle": [12, 0, 0],
                                "l_shoulder": [2, 0, 6], "r_shoulder": [-2, 0, 6],
                                "l_elbow": [14, 0, 0], "r_elbow": [14, 0, 0], "chest": [2, 0, 0]},
                     "root_dy": 0.012, "note": "left leg supports, right leg swings through"},
    "run_stride": {"joints": {"spine": [8, 0, 0], "chest": [6, -10, 0], "l_hip": [45, 0, 0], "l_knee": [35, 0, 0],
                              "r_hip": [-30, 0, 0], "r_knee": [85, 0, 0], "r_ankle": [20, 0, 0],
                              "l_shoulder": [-40, 0, 10], "r_shoulder": [50, 0, 10],
                              "l_elbow": [85, 0, 0], "r_elbow": [85, 0, 0]},
                   "root_dy": 0.02, "note": "airborne run stride, left leg leading"},
    "sit_chair": {"joints": {**_arms(sx=20, sz=8, ex=45), "l_hip": [90, 0, 5], "r_hip": [90, 0, 5],
                             "l_knee": [90, 0, 0], "r_knee": [90, 0, 0], "spine": [-4, 0, 0]},
                  "root_dy": -0.255, "note": "seated on a chair-height seat; arms on thighs"},
    "crouch": {"joints": {"spine": [25, 0, 0], "chest": [10, 0, 0], "l_hip": [105, 0, 12], "r_hip": [105, 0, 12],
                          "l_knee": [125, 0, 0], "r_knee": [125, 0, 0], "l_ankle": [-25, 0, 0], "r_ankle": [-25, 0, 0],
                          "l_shoulder": [35, 0, 10], "r_shoulder": [35, 0, 10], "l_elbow": [30, 0, 0], "r_elbow": [30, 0, 0],
                          "neck": [-15, 0, 0]},
               "root_dy": -0.26, "note": "low crouch"},
    "kneel": {"joints": {"l_hip": [90, 0, 0], "l_knee": [90, 0, 0], "r_hip": [0, 0, 0], "r_knee": [90, 0, 0],
                         "r_ankle": [40, 0, 0], **_arms(ex=15)},
              "root_dy": -0.22, "note": "right knee on the ground, left foot planted"},
    "wave_right": {"joints": {**_arms(), "r_shoulder": [10, 0, 140], "r_elbow": [45, 0, 0], "r_wrist": [0, 0, 10],
                              "head": [0, -8, -5]},
                   "note": "right hand raised waving; mirror for left"},
    "point_right": {"joints": {**_arms(), "r_shoulder": [80, 0, 18], "r_elbow": [6, 0, 0], "chest": [0, -12, 0],
                               "head": [0, -15, 0]},
                    "note": "right arm points forward toward screen left"},
    "hands_on_hips": {"joints": {"l_shoulder": [-10, -25, 40], "r_shoulder": [-10, -25, 40],
                                 "l_elbow": [100, 0, 0], "r_elbow": [100, 0, 0]},
                      "note": "fists on hips, elbows out"},
    "arms_crossed": {"joints": {"l_shoulder": [35, 0, 12], "r_shoulder": [35, 0, 12], "l_elbow": [115, -55, 0],
                                "r_elbow": [115, -55, 0], "chest": [-3, 0, 0]},
                     "note": "arms folded across the chest"},
    "think": {"joints": {**_arms(), "r_shoulder": [45, 0, 10], "r_elbow": [140, 0, 0], "l_shoulder": [30, 0, 8],
                         "l_elbow": [95, -40, 0], "head": [8, 0, -8]},
              "note": "hand to chin, thinking"},
    "surprised": {"joints": {"l_shoulder": [20, 0, 40], "r_shoulder": [20, 0, 40], "l_elbow": [70, 0, 0],
                             "r_elbow": [70, 0, 0], "spine": [-6, 0, 0], "head": [-6, 0, 0]},
                  "note": "startled, hands up"},
    "dejected": {"joints": {**_arms(sx=10, sz=4, ex=5), "spine": [14, 0, 0], "chest": [10, 0, 0], "neck": [15, 0, 0],
                            "head": [20, 0, 0]},
                 "note": "slumped, head down"},
    "jump_up": {"joints": {"l_shoulder": [10, 0, 160], "r_shoulder": [10, 0, 160], "l_hip": [-8, 0, 4],
                           "r_hip": [-8, 0, 4], "l_ankle": [35, 0, 0], "r_ankle": [35, 0, 0], "head": [-10, 0, 0]},
                "root_dy": 0.2, "note": "airborne, arms thrown up"},
    "bow": {"joints": {**_arms(sx=5, sz=2, ex=5), "spine": [25, 0, 0], "chest": [25, 0, 0], "neck": [10, 0, 0]},
            "note": "formal bow"},
    "sprint": {"joints": {"spine": [14, 0, 0], "chest": [6, -12, 0], "neck": [-12, 0, 0], "head": [-6, 0, 0],
                          "l_hip": [62, 0, 0], "l_knee": [55, 0, 0], "l_ankle": [-10, 0, 0],
                          "r_hip": [-28, 0, 0], "r_knee": [95, 0, 0], "r_ankle": [25, 0, 0],
                          "l_shoulder": [-55, 0, 8], "l_elbow": [95, 0, 0], "r_shoulder": [65, 0, 8], "r_elbow": [85, 0, 0]},
               "root_dy": 0.03, "note": "all-out sprint, left knee driving up, body leaning in"},
    "takeoff_crouch": {"joints": {"spine": [32, 0, 0], "chest": [12, 0, 0], "neck": [-20, 0, 0],
                                  "l_hip": [85, 0, 8], "r_hip": [85, 0, 8], "l_knee": [105, 0, 0], "r_knee": [105, 0, 0],
                                  "l_ankle": [-28, 0, 0], "r_ankle": [-28, 0, 0],
                                  "l_shoulder": [-55, 0, 12], "r_shoulder": [-55, 0, 12], "l_elbow": [15, 0, 0],
                                  "r_elbow": [15, 0, 0]},
                       "root_dy": -0.2, "note": "anticipation before a jump: deep crouch, arms swung back"},
    "takeoff_extend": {"joints": {"spine": [-6, 0, 0], "neck": [-12, 0, 0], "l_hip": [-8, 0, 0], "r_hip": [-8, 0, 0],
                                  "l_knee": [4, 0, 0], "r_knee": [4, 0, 0], "l_ankle": [40, 0, 0], "r_ankle": [40, 0, 0],
                                  "l_shoulder": [165, 0, 18], "r_shoulder": [165, 0, 18], "l_elbow": [8, 0, 0],
                                  "r_elbow": [8, 0, 0]},
                       "root_dy": 0.06, "note": "explosive push-off: fully extended, arms thrown overhead"},
    "tuck": {"joints": {"spine": [32, 0, 0], "chest": [22, 0, 0], "neck": [25, 0, 0], "head": [10, 0, 0],
                        "l_hip": [125, 0, 10], "r_hip": [125, 0, 10], "l_knee": [145, 0, 0], "r_knee": [145, 0, 0],
                        "l_ankle": [30, 0, 0], "r_ankle": [30, 0, 0],
                        "l_shoulder": [75, 0, 12], "r_shoulder": [75, 0, 12], "l_elbow": [95, 0, 0], "r_elbow": [95, 0, 0]},
             "note": "tight tuck for flips: knees to chest, hands on shins"},
    "superhero_landing": {"joints": {"spine": [60, 0, 0], "chest": [18, 0, 0], "neck": [-57, 0, 0], "head": [-15, 0, 0],
                                     "l_hip": [100, 0, 16], "l_knee": [115, 0, 0], "l_ankle": [-12, 0, 0],
                                     "r_hip": [25, 0, 8], "r_knee": [125, 0, 0], "r_ankle": [45, 0, 0],
                                     "r_shoulder": [90, 0, 6], "r_elbow": [5, 0, 0], "r_wrist": [-20, 0, 0],
                                     "l_shoulder": [-25, 0, 65], "l_elbow": [20, 0, 0]},
                          "root_dy": -0.3, "note": "three-point landing: right fist and knee down, left foot planted, "
                                                   "left arm out behind, eyes up"},
    "knee_slide": {"joints": {"spine": [-22, 0, 0], "chest": [-12, 0, 0], "neck": [-10, 0, 0], "head": [-8, 0, 0],
                              "l_hip": [-5, 0, 12], "r_hip": [-5, 0, 12], "l_knee": [105, 0, 0], "r_knee": [105, 0, 0],
                              "l_ankle": [45, 0, 0], "r_ankle": [45, 0, 0],
                              "l_shoulder": [25, 0, 75], "r_shoulder": [25, 0, 75], "l_elbow": [15, 0, 0],
                              "r_elbow": [15, 0, 0]},
                   "root_dy": -0.25, "note": "sliding on both knees, leaning back, arms flung wide"},
    "look_left": {"joints": {**_arms(), "neck": [0, 20, 0], "head": [0, 25, 0]}, "note": "head turned to own left"},
    "look_right": {"joints": {**_arms(), "neck": [0, -20, 0], "head": [0, -25, 0]}, "note": "head turned to own right"},
}


def preset(name: str, mirror: bool = False) -> dict:
    if name not in PRESETS:
        raise ValueError(f"unknown preset {name!r}; presets: {', '.join(PRESETS)}")
    p = PRESETS[name]
    joints = {k: list(v) for k, v in p["joints"].items()}
    return {"joints": _mirror(joints) if mirror else joints, "root_dy": p.get("root_dy", 0.0)}


def blank_pose() -> dict:
    return {"root": {"pos": [0, 0, 0], "yaw": 0}, "joints": {}, "expression": ""}


# Hand shapes: curl of thumb, index, middle, ring and pinky (0 straight .. 1 fully bent) and spread (0..1).
HAND_SHAPES = {
    "relaxed": {"curl": [0.25, 0.25, 0.3, 0.35, 0.4], "spread": 0.2},
    "open": {"curl": [0.0, 0.0, 0.0, 0.0, 0.0], "spread": 1.0},
    "flat": {"curl": [0.0, 0.0, 0.0, 0.0, 0.0], "spread": 0.0},
    "fist": {"curl": [0.75, 1.0, 1.0, 1.0, 1.0], "spread": 0.0},
    "point": {"curl": [0.7, 0.0, 1.0, 1.0, 1.0], "spread": 0.0},
    "grip": {"curl": [0.55, 0.7, 0.72, 0.75, 0.78], "spread": 0.1},
    "pinch": {"curl": [0.45, 0.5, 0.75, 0.85, 0.9], "spread": 0.0},
    "claw": {"curl": [0.4, 0.55, 0.55, 0.55, 0.55], "spread": 0.9},
    "peace": {"curl": [0.7, 0.0, 0.0, 1.0, 1.0], "spread": 0.6},
}


def hand_shape(spec) -> dict:
    """{curl: [5], spread} from a shape name or a {shape, curl, spread} dict (curl and spread override the shape)."""
    if isinstance(spec, str):
        spec = {"shape": spec}
    spec = spec or {}
    base = HAND_SHAPES.get(spec.get("shape") or "relaxed", HAND_SHAPES["relaxed"])
    curl = list(spec.get("curl") or base["curl"])[:5]
    curl += base["curl"][len(curl):]
    return {"curl": [max(0.0, min(1.0, float(c))) for c in curl], "spread": float(spec.get("spread", base["spread"]))}


def evaluate(keys: list, f: float) -> dict:
    """Pose of a cast member at frame f from its pose keys."""
    if not keys:
        return blank_pose()
    k0, k1, t = timing.segment(keys, f)
    if k1 is None:
        out = {"root": k0.get("root") or blank_pose()["root"], "joints": k0.get("joints") or {},
               "expression": k0.get("expression", "")}
        if k0.get("hands"):
            out["hands"] = {sd: hand_shape(v) for sd, v in k0["hands"].items()}
        return out
    r0, r1 = k0.get("root") or blank_pose()["root"], k1.get("root") or blank_pose()["root"]
    j0, j1 = k0.get("joints") or {}, k1.get("joints") or {}
    joints = {}
    for name in set(j0) | set(j1):
        joints[name] = timing.lerp(list(j0.get(name, [0, 0, 0])), list(j1.get(name, [0, 0, 0])), t)
    root = {"pos": timing.lerp(list(r0.get("pos", [0, 0, 0])), list(r1.get("pos", [0, 0, 0])), t),
            "yaw": timing.lerp(r0.get("yaw", 0), r1.get("yaw", 0), t),
            "pitch": timing.lerp(r0.get("pitch", 0), r1.get("pitch", 0), t),
            "roll": timing.lerp(r0.get("roll", 0), r1.get("roll", 0), t)}
    expression = k0.get("expression", "") if t < 0.5 else k1.get("expression", "")
    hands = {}
    h0, h1 = k0.get("hands") or {}, k1.get("hands") or {}
    for side in ("l", "r"):
        if side in h0 or side in h1:
            a, b = hand_shape(h0.get(side)), hand_shape(h1.get(side))
            hands[side] = {"curl": [timing.lerp(x, y, t) for x, y in zip(a["curl"], b["curl"])],
                           "spread": timing.lerp(a["spread"], b["spread"], t)}
    return {"root": root, "joints": joints, "expression": expression, **({"hands": hands} if hands else {})}


def reach(pose: dict, body: dict | None, side: str, target, joint: str = "wrist", iters: int = 6) -> dict:
    """Angles that put a hand or foot (the `side` "l" or "r" `joint`: wrist or hand for the arm, ankle or toe for the
    leg) at the world point `target`, starting from the pose's current limb and changing it as little as needed:
    coordinate descent over the shoulder's (hip's) three angles and the elbow's (knee's) bend. Returns
    {"<side>_shoulder": [x, y, z], "<side>_elbow": [x, 0, 0]} (or _hip and _knee)."""
    leg = joint in ("ankle", "toe")
    sh, el = (f"{side}_hip", f"{side}_knee") if leg else (f"{side}_shoulder", f"{side}_elbow")
    joints = {k: list(v) for k, v in (pose.get("joints") or {}).items()}
    vec = list(joints.get(sh, [0, 0, 0])) + [joints.get(el, [0, 0, 0])[0]]
    a, b = LIMITS["hip" if leg else "shoulder"], LIMITS["knee" if leg else "elbow"]
    limits = [a[0], a[1], a[2], b[0]]
    end = f"{side}_{joint}"

    start = list(vec)

    def parts(v):
        j = {**joints, sh: [v[0], v[1], v[2]], el: [v[3], 0, 0]}
        w = solve({**pose, "joints": j}, body)
        p = w[end]["pos"]
        miss = sum((p[i] - target[i]) ** 2 for i in range(3))
        up = 0.0
        if not leg:  # a natural arm: the elbow hangs below the line from the shoulder to the hand, never points up
            s_, h_, k_ = w[sh]["pos"], w[end]["pos"], w[el]["pos"]
            up = max(0.0, k_[1] - (s_[1] + h_[1]) / 2 - 0.02) ** 2
        return miss, up

    def err(v):
        miss, up = parts(v)
        return miss + 1e-9 * sum((v[i] - start[i]) ** 2 for i in range(4))

    def descend(v0):
        vec_, best_ = list(v0), err(v0)
        step = 16.0
        for _ in range(iters):
            improved = True
            while improved:
                improved = False
                for i in range(4):
                    for d in (step, -step):
                        v = list(vec_)
                        v[i] = min(limits[i][1], max(limits[i][0], v[i] + d))
                        e = err(v)
                        if e < best_:
                            vec_, best_, improved = v, e, True
            step /= 2
        return vec_, best_

    seeds = [vec] if leg else [vec, [20, 0, 15, 40], [70, 0, 15, 70], [120, 0, 20, 30]]
    found = [descend(v0)[0] for v0 in seeds]
    scored = [(v, *parts(v)) for v in found]
    best_miss = min(m for _v, m, _u in scored)
    # Reaching the target comes first; among solutions as exact (within 5 mm), the most natural elbow wins.
    ok = [x for x in scored if x[1] ** 0.5 <= best_miss ** 0.5 + 0.005]
    vec = min(ok, key=lambda x: (x[2], x[1]))[0]
    return {sh: [round(vec[0], 2), round(vec[1], 2), round(vec[2], 2)], el: [round(vec[3], 2), 0, 0]}


def flat_feet(pose: dict, body: dict | None = None, sides=("l", "r")) -> dict:
    """Ankle bends that lay each foot flat (heel and toe at the same height), whatever the knee and hip are doing: a
    planted foot never tips its toes into the floor or lifts them off it. Returns {"<side>_ankle": [x, y, z]}."""
    shape = body_shape(body)
    # How far the toe sits below the ankle on a level sole.
    level = -JOINT_INDEX["l_toe"][2][1] * shape["h"] * offset_scale("l_toe", shape)[1]
    joints = {k: list(v) for k, v in (pose.get("joints") or {}).items()}
    out = {}
    for side in sides:
        name = f"{side}_ankle"
        cur = list(joints.get(name, [0, 0, 0]))
        lo, hi = LIMITS["ankle"][0]

        def drop(x):
            w = solve({**pose, "joints": {**joints, name: [x, cur[1], cur[2]]}}, body)
            return w[f"{side}_toe"]["pos"][1] - (w[name]["pos"][1] - level)  # 0 when the sole is level

        a, b = lo, hi
        for _ in range(30):  # the toe height rises monotonically with the bend over the ankle's range
            mid = (a + b) / 2
            if (drop(mid) > 0) == (drop(a) > 0):
                a = mid
            else:
                b = mid
        x = round((a + b) / 2, 2)
        joints[name] = [x, cur[1], cur[2]]
        out[name] = joints[name]
    return out


def describe_hands(pose: dict) -> str:
    """Words for the hand shapes of a pose (nearest named shape), e.g. 'left hand a fist, right hand pointing'."""
    names = {"relaxed": "relaxed, fingers loosely bent", "open": "open, fingers spread", "flat": "flat, fingers together",
             "fist": "a fist", "point": "pointing with the index finger", "grip": "gripping (fingers wrapped)",
             "pinch": "pinching between thumb and index", "claw": "clawed, fingers bent and spread",
             "peace": "index and middle finger raised"}
    out = []
    for side, word in (("l", "left"), ("r", "right")):
        h = (pose.get("hands") or {}).get(side)
        if not h:
            continue
        h = hand_shape(h)
        best = min(HAND_SHAPES, key=lambda n: sum((a - b) ** 2 for a, b in zip(HAND_SHAPES[n]["curl"], h["curl"]))
                   + 0.3 * (HAND_SHAPES[n]["spread"] - h["spread"]) ** 2)
        out.append(f"her {word.upper()} hand {names[best]}")
    return "; ".join(out)


def describe_limbs(pose: dict, body: dict | None, cam: dict) -> str:
    """Plain words for what one camera view of the mannequin leaves ambiguous: which foot and hand are forward (in the
    character's own facing), which are nearer the camera, which foot bears weight and which is lifted, and which way
    the face points relative to the camera."""
    w = solve(pose, body)
    h = float((body or {}).get("height_m", 1.7))
    pr = w["pelvis"]["rot"]
    fwd = [pr[0][2], pr[1][2], pr[2][2]]
    r, u, cf = camera_basis(cam)

    def ahead(p):
        return sum((p[i] - w["pelvis"]["pos"][i]) * fwd[i] for i in range(3))

    def depth(p):
        return sum((p[i] - cam["pos"][i]) * cf[i] for i in range(3))

    out = []
    la, ra = w["l_ankle"]["pos"], w["r_ankle"]["pos"]
    if abs(ahead(la) - ahead(ra)) > 0.08 * h:
        lead = "LEFT" if ahead(la) > ahead(ra) else "RIGHT"
        out.append(f"her {lead} foot is the forward one (in her own direction of travel)")
    if abs(depth(la) - depth(ra)) > 0.06 * h:
        out.append(f"her {'LEFT' if depth(la) < depth(ra) else 'RIGHT'} leg is the one nearer the camera")
    for side, a in (("LEFT", la), ("RIGHT", ra)):
        if a[1] > 0.12 * h and min(la[1], ra[1]) < 0.08 * h:
            out.append(f"her {side} foot is lifted off the ground")
    if max(la[1], ra[1]) > 0.12 * h and min(la[1], ra[1]) > 0.12 * h:
        out.append("both feet are off the ground")
    lw, rw = w["l_wrist"]["pos"], w["r_wrist"]["pos"]
    if abs(ahead(lw) - ahead(rw)) > 0.1 * h:
        out.append(f"her {'LEFT' if ahead(lw) > ahead(rw) else 'RIGHT'} arm swings forward, the other back")
    hr = w["head"]["rot"]
    face = [hr[0][2], hr[1][2], hr[2][2]]
    toward = -sum(face[i] * cf[i] for i in range(3))
    out.append("her face points " + ("toward the camera" if toward > 0.5 else "away from the camera (we see the back of her head)"
                                     if toward < -0.5 else "to the side (profile or three-quarter)"))
    if describe_hands(pose):
        out.append(describe_hands(pose))
    return "; ".join(out)


def look_at(pose: dict, body: dict | None, target, share: float = 0.6, iters: int = 6) -> dict:
    """Neck and head angles that turn the face toward the world point `target` (the neck takes `share` of the turn, the
    head the rest), within the human range. Returns {"neck": [x, y, z], "head": [x, y, z]}."""
    joints = {k: list(v) for k, v in (pose.get("joints") or {}).items()}
    neck0, head0 = list(joints.get("neck", [0, 0, 0])), list(joints.get("head", [0, 0, 0]))

    def make(v):  # v = [pitch, yaw]: split between neck and head
        return ({"neck": [v[0] * share, v[1] * share, neck0[2]], "head": [v[0] * (1 - share), v[1] * (1 - share), head0[2]]})

    def err(v):
        j = {**joints, **make(v)}
        w = solve({**pose, "joints": j}, body)
        h = w["head"]
        R = h["rot"]
        fwd = [R[0][2], R[1][2], R[2][2]]
        d = [target[i] - h["pos"][i] for i in range(3)]
        n = math.sqrt(sum(c * c for c in d)) or 1.0
        return -sum(fwd[i] * d[i] / n for i in range(3)) + 1e-6 * (v[0] ** 2 + v[1] ** 2)

    vec = [neck0[0] + head0[0], neck0[1] + head0[1]]
    best = err(vec)
    lim = [(LIMITS["neck"][0][0] + LIMITS["head"][0][0], LIMITS["neck"][0][1] + LIMITS["head"][0][1]),
           (LIMITS["neck"][1][0] + LIMITS["head"][1][0], LIMITS["neck"][1][1] + LIMITS["head"][1][1])]
    step = 16.0
    for _ in range(iters):
        improved = True
        while improved:
            improved = False
            for i in range(2):
                for dd in (step, -step):
                    v = list(vec)
                    v[i] = min(lim[i][1], max(lim[i][0], v[i] + dd))
                    e = err(v)
                    if e < best:
                        vec, best, improved = v, e, True
        step /= 2
    out = make(vec)
    return {k: [round(c, 2) for c in v] for k, v in out.items()}


def face_point(pose: dict, body: dict | None = None, where: str = "lips", out: float = 0.0) -> list:
    """A point on the front of the head in world space ("lips", "eyes", "chin", "nose"), `out` meters further along
    where the face points (e.g. a finger's length in front of the lips)."""
    w = solve(pose, body)
    R = w["head"]["rot"]
    c, radii = head_local(body_shape(body))
    ry, rz = radii[1], radii[2]
    local = {"lips": (0.0, -0.45 * ry, 0.92 * rz), "eyes": (0.0, 0.1 * ry, 0.9 * rz), "chin": (0.0, -0.8 * ry, 0.6 * rz),
             "nose": (0.0, -0.15 * ry, 1.0 * rz)}[where]
    p = [c[i] + local[i] for i in range(3)]
    p[2] += out
    d = _apply(R, p)
    return [w["head"]["pos"][i] + d[i] for i in range(3)]


def sit(pose: dict, body: dict | None = None, seat: float = 0.0, forward: float = 0.3, apart: float = 0.09) -> dict:
    """The pose seated on a surface `seat` meters high (0: the floor): the root moves so the hip joints rest just above
    the surface, and each foot is solved (reach) onto the floor `forward` meters in front of its hip and `apart` meters
    out to its side. Distances are for a 1.7 m figure and scale with the body. Returns {"root", "joints"}."""
    shape = body_shape(body)
    k = shape["h"] / 1.7
    legs, wide = leg_scale(body), shape["length"]["hip_width"]  # 1.0 for the human
    root = {**pose.get("root", {}), "pos": list((pose.get("root") or {}).get("pos", [0, 0, 0]))}
    joints = {j: list(v) for j, v in (pose.get("joints") or {}).items()}
    w = solve({"root": root, "joints": joints}, body)
    root["pos"][1] += seat + 0.1 * k - (w["l_hip"]["pos"][1] + w["r_hip"]["pos"][1]) / 2
    yaw = math.radians(root.get("yaw", 0))
    fwd, left = (math.sin(yaw), math.cos(yaw)), (math.cos(yaw), -math.sin(yaw))
    w = solve({"root": root, "joints": joints}, body)
    for side, sign in (("l", 1), ("r", -1)):
        h = w[f"{side}_hip"]["pos"]
        target = [h[0] + forward * k * legs * fwd[0] + sign * apart * k * wide * left[0], 0.075 * k,
                  h[2] + forward * k * legs * fwd[1] + sign * apart * k * wide * left[1]]
        joints.update(reach({"root": root, "joints": joints}, body, side, target, joint="ankle"))
    return {"root": root, "joints": joints}


def foot_sole(body: dict | None = None) -> dict:
    """The mannequin's foot as the guide draws it (guide_mesh): a flat sole `depth` m below the ankle when the foot is
    level (the rest pose, which stands on the floor with the root at 0), from `heel` m behind the ankle to `tip` m in
    front, with the ball of the foot (where it bends at push-off) `ball` m in front and the sole `width` m to each side
    of its center line."""
    shape = body_shape(body)
    h, foot = shape["h"], shape["length"]["foot"]
    depth = solve(blank_pose(), body)["l_ankle"]["pos"][1]
    tip = JOINT_INDEX["l_toe"][2][2] * h * offset_scale("l_toe", shape)[2] + 0.02 * h * foot
    return {"depth": depth, "heel": 0.045 * h * foot, "ball": 0.7 * tip, "tip": tip,
            "width": 0.383 * 0.029 * h * shape["build"] * girth_of("l_toe", shape)}


def sole_corners(world: dict, side: str, sole: dict) -> list:
    """World positions of the four corners of one foot's sole (heel and toe tip, inner and outer edge)."""
    R, A = world[f"{side}_ankle"]["rot"], world[f"{side}_ankle"]["pos"]
    out = []
    for z in (-sole["heel"], sole["tip"]):
        for x in (-sole["width"], sole["width"]):
            v = _apply(R, [x, -sole["depth"], z])
            out.append([A[0] + v[0], A[1] + v[1], A[2] + v[2]])
    return out


def lowest_point(pose: dict, body: dict | None = None) -> float:
    """Height (m) of the lowest point of the mannequin's surface for a pose: the soles of its feet, its other bones and
    its head; e.g. to plant feet."""
    world = solve(pose, body)
    sole = foot_sole(body)

    def bottom(b):  # bones are drawn as prisms with flat ends: an upright bone reaches no lower than its end joint
        if b["kind"] != "bone":
            return b["center"][1] - max(b["radii"])
        d = _sub3(b["b"], b["a"])
        n = math.sqrt(sum(c * c for c in d)) or 1.0
        return min(b["a"][1], b["b"][1]) - b["radius"] * math.sqrt(max(0.0, 1.0 - (d[1] / n) ** 2))

    low = min(bottom(b) for b in bones(world, body) if b["joint"] not in ("l_toe", "r_toe"))
    return min([low] + [c[1] for sd in ("l", "r") for c in sole_corners(world, sd, sole)])


def _sub3(a, b):
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def leg_scale(body: dict | None) -> float:
    """Rest pelvis height of a body relative to a human of the same height_m (exactly 1.0 for the human): how much
    shorter strides are on short legs."""
    shape = body_shape(body)
    return shape["pelvis"] * shape["h"] / (PELVIS_HEIGHT * float((body or {}).get("height_m", 1.7)))


def stand_y(joints: dict, body: dict | None, root_dy: float = 0.0, root: dict | None = None) -> float:
    """Root height (pos y) for a preset's joints: root_dy (units of height, the human's value) for the default body;
    for a reshaped body the height that puts its lowest point where the human's would be with the same joints, so a
    crouch, a kneel or a landing touches the floor on any legs."""
    shape = body_shape(body)
    if shape["default"]:
        return root_dy * shape["h"]
    root = {"yaw": 0, **(root or {}), "pos": [0.0, 0.0, 0.0]}
    human = {k: (body or {})[k] for k in ("build", "head_scale", "limits") if k in (body or {})}
    human["height_m"] = shape["h"]
    pose = {"root": root, "joints": joints}
    return root_dy * shape["h"] + lowest_point(pose, human) - lowest_point(pose, body)


def walk_keys(start: int, end: int, a, b, height_m: float = 1.7, stride: float | None = None,
              run: bool = False, pitch0: float = 0.0, body: dict | None = None, fps: float = 24.0, via=(),
              style: str = "normal") -> list:
    """Pose keys for walking (or running) along the floor from a=[x,z] to b=[x,z], standing at both ends: footsteps
    planned first and the legs solved onto them (gait.py). body (default {height_m}) is the mannequin."""
    from . import gait

    body = body if body is not None else {"height_m": height_m}
    return gait.gait_keys(start, end, a, b, body, run=run, stride=stride, pitch0=pitch0, fps=fps, via=via, style=style)


def jump_keys(start: int, end: int, a, b, height: float = 1.0, flips: float = 0.0, height_m: float = 1.7,
              yaw: float | None = None, land: str = "superhero_landing", twist: float = 0.0,
              pitch0: float = 0.0, body: dict | None = None) -> list:
    """Pose keys for a jump from floor point a=[x,z] at `start` to b=[x,z] at `end`.

    The first sixth is the anticipation crouch and push-off, the last key is the landing pose; in between the pelvis
    follows a ballistic arc `height` meters above the floor. flips > 0 adds front flips (negative: back flips) and twist
    adds degrees of spin about the vertical, spread over the airborne frames. pitch0 is the body pitch already
    accumulated (keep counting past 360 so later keys never spin back). body (default {height_m}) is the
    mannequin: the crouch, push-off and landing stand on the floor on any legs (stand_y).
    """
    body = body if body is not None else {"height_m": height_m}
    span = max(6, end - start)
    dx, dz = b[0] - a[0], b[1] - a[1]
    if yaw is None:
        yaw = math.degrees(math.atan2(dx, dz)) if math.hypot(dx, dz) > 1e-6 else 0.0
    crouch, extend = preset("takeoff_crouch"), preset("takeoff_extend")
    t_off, t_land = start + round(span / 6), end
    air = t_land - t_off

    def key(f, u, joints, dy, pitch, spin, ease="linear", lift=0.0):
        pos = [a[0] + dx * u, stand_y(joints, body, dy, {"yaw": yaw + spin, "pitch": pitch0 + pitch}) + lift,
               a[1] + dz * u]
        return {"f": int(f), "root": {"pos": pos, "yaw": yaw + spin, "pitch": pitch0 + pitch, "roll": 0.0},
                "joints": joints, "expression": "", "ease": ease}

    keys = [key(start, 0.0, crouch["joints"], crouch["root_dy"], 0, 0, "ease_in"),
            key(t_off, 0.04, extend["joints"], extend["root_dy"], 0, 0)]
    steps = max(2, round(air / 3))
    tucked = preset("tuck")["joints"] if flips else extend["joints"]
    for i in range(1, steps):
        u = i / steps
        joints = tucked if 0.15 < u < 0.85 else extend["joints"]
        keys = timing.upsert_key(keys, key(t_off + round(air * u), 0.04 + 0.92 * u, joints, 0.0, 360 * flips * u,
                                           twist * u, lift=4 * height * u * (1 - u)))
    landing = preset(land)
    return timing.upsert_key(keys, key(t_land, 1.0, landing["joints"], landing["root_dy"], 360 * flips, twist, "ease_out"))


def jump_arc(a, b, height: float = 1.0, n: int = 24) -> list:
    """The flight of a jump from floor point a=[x, z] to b (jump_keys): [x, lift, z] points from take-off (4 % of the way
    along the ground) to the landing at b, `lift` meters above the floor on a parabola whose top is `height`."""
    out = []
    for i in range(n + 1):
        u = i / n
        s = 0.04 + 0.96 * u
        out.append([round(a[0] + (b[0] - a[0]) * s, 4), round(4.0 * height * u * (1.0 - u), 4),
                    round(a[1] + (b[1] - a[1]) * s, 4)])
    return out


# Staging camera ----------------------------------------------------------------------
CAMERA_DEFAULT = {"pos": [0, 1.4, 6.0], "target": [0, 1.0, 0], "fov": 35}


def _joint_world(shot: dict, rel: dict, f: float):
    """World position of a cast member's joint at frame f plus an offset ({cast_id, joint, offset})."""
    member = next((c for c in shot.get("cast") or [] if c["id"] == rel.get("cast_id")), None)
    if not member:
        return None
    world = solve(evaluate(member.get("keys") or [], f), member.get("body"))
    p = world.get(rel.get("joint") or "chest", world["chest"])["pos"]
    o = rel.get("offset") or [0, 0, 0]
    return [p[0] + o[0], p[1] + o[1], p[2] + o[2]]


def _camera_key_at(shot: dict, key: dict, f: float) -> dict:
    """A camera key's values at frame f. look_at aims it at a character's joint and follow carries it along with one
    (a chase camera), both evaluated at f, so a key keeps tracking its subject through its segment."""
    out = {"pos": list(key.get("pos") or CAMERA_DEFAULT["pos"]), "target": list(key.get("target") or CAMERA_DEFAULT["target"]),
           "fov": key.get("fov", CAMERA_DEFAULT["fov"]), "roll": key.get("roll", 0.0)}
    if key.get("follow"):
        p = _joint_world(shot, key["follow"], f)
        if p:
            out["pos"] = p
    if key.get("look_at"):
        p = _joint_world(shot, key["look_at"], f)
        if p:
            out["target"] = p
    return out


def camera_at(shot: dict, f: float) -> dict:
    """The staging camera at frame f: {pos, target, fov, roll} (roll in degrees, positive tilts the picture clockwise)."""
    keys = (shot.get("camera3d") or {}).get("keys") or []
    if not keys:
        return {**CAMERA_DEFAULT, "roll": 0.0}
    k0, k1, t = timing.segment(keys, f)
    a = _camera_key_at(shot, k0, f)
    if k1 is None:
        return a
    return timing.lerp(a, _camera_key_at(shot, k1, f), t)


def camera_basis(cam: dict):
    pos, target = cam["pos"], cam["target"]
    fwd = [target[i] - pos[i] for i in range(3)]
    n = math.sqrt(sum(c * c for c in fwd)) or 1.0
    fwd = [c / n for c in fwd]
    up0 = [0, 1, 0] if abs(fwd[1]) < 0.999 else [0, 0, -1]
    right = [fwd[1] * up0[2] - fwd[2] * up0[1], fwd[2] * up0[0] - fwd[0] * up0[2], fwd[0] * up0[1] - fwd[1] * up0[0]]
    n = math.sqrt(sum(c * c for c in right)) or 1.0
    right = [c / n for c in right]
    up = [right[1] * fwd[2] - right[2] * fwd[1], right[2] * fwd[0] - right[0] * fwd[2], right[0] * fwd[1] - right[1] * fwd[0]]
    roll = math.radians(cam.get("roll") or 0.0)
    if roll:
        c, s = math.cos(roll), math.sin(roll)
        right, up = [right[i] * c + up[i] * s for i in range(3)], [up[i] * c - right[i] * s for i in range(3)]
    return right, up, fwd


def project(cam: dict, p, width: int, height: int):
    """World point -> (screen x px, screen y px, depth m). Depth <= 0 means behind the camera."""
    right, up, fwd = camera_basis(cam)
    d = [p[i] - cam["pos"][i] for i in range(3)]
    x = sum(d[i] * right[i] for i in range(3))
    y = sum(d[i] * up[i] for i in range(3))
    z = sum(d[i] * fwd[i] for i in range(3))
    if z <= 1e-4:
        return None, None, z
    focal = (height / 2) / math.tan(math.radians(cam.get("fov", 35)) / 2)
    return width / 2 + x / z * focal, height / 2 - y / z * focal, z


def screen_ray(cam: dict, sx: float, sy: float, width: int, height: int):
    """(origin, unit direction) of the world ray through screen pixel (sx, sy) of the shot frame (inverse of project)."""
    right, up, fwd = camera_basis(cam)
    focal = (height / 2) / math.tan(math.radians(cam.get("fov", 35)) / 2)
    x, y = (sx - width / 2) / focal, -(sy - height / 2) / focal
    d = [x * right[i] + y * up[i] + fwd[i] for i in range(3)]
    n = math.sqrt(sum(c * c for c in d))
    return list(cam["pos"]), [c / n for c in d]


def floor_point(cam: dict, sx: float, sy: float, width: int, height: int, y: float = 0.0):
    """Where the ray through screen pixel (sx, sy) meets the horizontal plane at height y, or None (parallel/behind)."""
    o, d = screen_ray(cam, sx, sy, width, height)
    if abs(d[1]) < 1e-9:
        return None
    t = (y - o[1]) / d[1]
    return None if t <= 0 else [o[0] + d[0] * t, y, o[2] + d[2] * t]


def height_above(cam: dict, base, sx: float, sy: float, width: int, height: int) -> float:
    """Height above the world point `base` of the vertical line point seen at screen pixel (sx, sy)."""
    o, d = screen_ray(cam, sx, sy, width, height)
    # Closest point between the ray o + t d and the vertical line base + h (0, 1, 0).
    w = [o[i] - base[i] for i in range(3)]
    a, b, c = sum(x * x for x in d), d[1], 1.0
    dd, e = sum(d[i] * w[i] for i in range(3)), w[1]
    den = a * c - b * b
    if abs(den) < 1e-12:
        return 0.0
    t = (b * e - c * dd) / den
    return o[1] + d[1] * t - base[1]


def pixels_per_meter(cam: dict, depth: float, height: int) -> float:
    return (height / 2) / math.tan(math.radians(cam.get("fov", 35)) / 2) / max(depth, 1e-4)


# Split cels: a cast member can be drawn as a held body plus a separately animated head (head, hair, face and neck), and
# on the head small face parts: the eyes (with the brows) and the mouth, which are the only drawings that change while
# someone talks or blinks. PART_ORDER is how they stack: body below head below eyes below mouth.
FACE_PARTS = ("eyes", "mouth")
PARTS = ("head", "body") + FACE_PARTS
PART_ORDER = ("body", "head") + FACE_PARTS
PART_JOINTS = {"head": ("head",), "body": tuple(j for j in ("l_wrist", "r_wrist", "l_elbow", "r_elbow", "l_ankle",
                                                         "r_ankle", "l_knee", "r_knee"))}


def in_part(item: dict, part: str | None) -> bool:
    """Whether a drawable item of bones() belongs to a part: the head part is the head and the neck bone (so are the face
    parts, which live on it)."""
    if not part:
        return True
    head = item["kind"] == "head" or item.get("joint") == "head"
    return head if part in ("head", *FACE_PARTS) else not head


def screen_bounds(shot: dict, member: dict, f: float, W: int, H: int, part: str | None = None):
    """[x0, y0, x1, y1] in shot-frame pixels covering a cast member's mannequin at frame f (None if unseen); part
    limits it to the head or the body."""
    cam = camera_at(shot, f)
    world = solve(evaluate(member.get("keys") or [], f), member.get("body"))
    focal = (H / 2) / math.tan(math.radians(cam.get("fov", 35)) / 2)
    xs, ys = [], []
    for b in bones(world, member.get("body")):
        if not in_part(b, part):
            continue
        pts = [(b["a"], b["radius"]), (b["b"], b["radius"])] if b["kind"] == "bone" else [(b["center"], max(b["radii"]) * 1.3)]
        for p, r in pts:
            x, y, d = project(cam, p, W, H)
            if x is None:
                continue
            rp = r * focal / d
            xs += [x - rp, x + rp]
            ys += [y - rp, y + rp]
    return [min(xs), min(ys), max(xs), max(ys)] if xs else None


# Face parts (docs/design.md "Face layers") ----------------------------------------------------------------------------
# The eyes (with the brows) and the mouth are *regions of the head drawing*: a mouth or eyes drawing is the head (or whole-figure)
# drawing's own pixels inside a generous mask, redrawn by the image model (Studio._freeze_face), and nothing else. The mask is made
# here, from where the mannequin's face is at the frame of the head drawing, and laid on that drawing through its placement. The
# image model draws a face with its features at slightly different heights than the mannequin's (anime proportions put the eyes
# well below it), so the regions are far more generous than the features: the eyes' one band runs from above the brows to below
# the lower lids across both eyes and a little beyond, the mouth's ellipse from under the nose to above the chin and 1.5 times as
# wide as the mannequin's resting mouth. A flat drawing cannot follow a head turning, so a part is made for one head drawing and
# shown on that drawing only; the head layer is drawn again when the head turns past FACE_YAW and FACE_PITCH degrees from the
# drawing shown (face_turned), and a part is hidden while its head drawing's face points away from the lens (FACE_SEEN).
# AGENT-CONTRACT: web/js/rig3d.js faceView repeats the yaw, pitch and seen steps; change both sides together (tests/test_face_layers.py).
# Where each part's region sits on the head ellipsoid, as the box [x0, y0, x1, y1] it covers in the unit-sphere coordinates the
# mannequin's face is drawn in (guide_mesh EYES and _mouth_mask: x across, y up, the face out along z; the mannequin's eyes are at
# (+-0.33, 0.14), its resting mouth line is 0.48 wide at y = -0.47, its nose tip is near y = -0.15 and its chin near y = -0.8).
# The eyes' region is the box, the mouth's the ellipse inscribed in it. On a head that is turned, the region also reaches FACE_FLAT of the
# way from where the mannequin's face is to the head's own center line: the image model draws a turned face less turned than the mannequin's
# (measured on Mara's real drawings, a 15 degree turn: her mouth 24 and 62 pixels of the 66 the mannequin has it from the head's center
# toward the way it faces, her eyes 13), so the region is the hull of the one on the mannequin's face and the same moved toward the center.
FACE_SPEC = {"eyes": (-0.65, -0.40, 0.65, 0.40), "mouth": (-0.36, -0.72, 0.36, -0.28)}
FACE_SHAPE = {"eyes": "band", "mouth": "ellipse"}
FACE_EDGE, FACE_ARC = 8, 48         # points along each side of a band, and around an ellipse: the region follows the head's surface
FACE_FLAT = 1.0                     # how far toward the head's center line the region reaches on a turned head (1: all the way)
FACE_YAW, FACE_PITCH = 15.0, 12.0   # degrees the head may turn from the drawing shown before the head layer is drawn again
FACE_SEEN = 0.2                     # a part shows while the cosine of the face's angle to the lens is at least this


def face_outline(part: str) -> list:
    """The outline of a face part's region in the head's unit-sphere coordinates, [(x, y)] clockwise on a face looking at us."""
    x0, y0, x1, y1 = FACE_SPEC[part]
    if FACE_SHAPE[part] == "ellipse":
        cx, cy, ax, ay = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2
        return [(cx + ax * math.cos(2 * math.pi * i / FACE_ARC), cy + ay * math.sin(2 * math.pi * i / FACE_ARC)) for i in range(FACE_ARC)]
    n = FACE_EDGE
    return ([(x0 + (x1 - x0) * i / n, y1) for i in range(n)] + [(x1, y1 - (y1 - y0) * i / n) for i in range(n)]
            + [(x1 - (x1 - x0) * i / n, y0) for i in range(n)] + [(x0, y0 + (y1 - y0) * i / n) for i in range(n)])


def face_geometry(world: dict, body: dict | None, part: str) -> dict:
    """World points of a face part on the head: the outline of its region laid on the head's surface and the middle of it, the
    direction the face points, the head's own horizontal axis and the center of the head."""
    (cx, cy, cz), (rx, ry, rz) = head_local(body_shape(body))
    R, hp = world["head"]["rot"], world["head"]["pos"]
    x0, y0, x1, y1 = FACE_SPEC[part]
    mx, my = (x0 + x1) / 2, (y0 + y1) / 2

    def at(x, y, z):
        d = _apply(R, [cx + rx * x, cy + ry * y, cz + rz * z])
        return [hp[i] + d[i] for i in range(3)]
    return {"outline": [at(x, y, math.sqrt(max(0.05, 1.0 - x * x - y * y))) for x, y in face_outline(part)],
            "mid": at(mx, my, math.sqrt(max(0.05, 1.0 - mx * mx - my * my))), "right": [R[i][0] for i in range(3)],
            "facing": [R[i][2] for i in range(3)], "center": at(0.0, 0.0, 0.0)}


def _hull(points: list) -> list:
    """The convex hull of 2D points [(x, y)], counter-clockwise (Andrew's monotone chain)."""
    pts = sorted(set(points))
    if len(pts) < 3:
        return pts

    def half(seq):
        out = []
        for p in seq:
            while len(out) >= 2 and (out[-1][0] - out[-2][0]) * (p[1] - out[-2][1]) - (out[-1][1] - out[-2][1]) * (p[0] - out[-2][0]) <= 0:
                out.pop()
            out.append(p)
        return out
    lower, upper = half(pts), half(pts[::-1])
    return lower[:-1] + upper[:-1]


def _toward_center_line(region: list, cam: dict, g: dict, W: int, H: int) -> list:
    """A region on a turned head reaches toward the head's center line: the hull of the region and the same moved, along the head's own
    horizontal axis as the screen sees it, by FACE_FLAT of the way from the middle of the region to the head's center (the head's
    center projects onto the center line of a face that looks at the lens). A head that faces the lens moves it by nothing."""
    c0, c1 = project(cam, g["center"], W, H), project(cam, g["mid"], W, H)
    r = project(cam, [g["center"][i] + 0.05 * g["right"][i] for i in range(3)], W, H)
    if c0[0] is None or c1[0] is None or r[0] is None:
        return region
    ux, uy = r[0] - c0[0], r[1] - c0[1]
    n = math.hypot(ux, uy)
    if n < 1e-9:
        return region
    ux, uy = ux / n, uy / n
    d = ((c0[0] - c1[0]) * ux + (c0[1] - c1[1]) * uy) * FACE_FLAT
    if abs(d) < 1.0:
        return region
    return _hull(region + [(x + d * ux, y + d * uy) for x, y in region])


def face_view(cam: dict, world: dict, body: dict | None, part: str, W: int, H: int):
    """A face part as the camera sees it: {"yaw", "pitch", "seen", "region", "box"} or None when the head is behind the camera.
    yaw and pitch (degrees) are where the face points, measured from the line from the lens to the head (yaw + toward screen
    right, pitch + up); seen is the cosine of the angle between the face and the lens; region is the part's outline on the
    screen, [(x, y)] in shot-frame pixels (reaching toward the head's center line where the head is turned: FACE_FLAT), and box
    [x0, y0, x1, y1] its bounds (both None when a point of it is behind the camera)."""
    g = face_geometry(world, body, part)
    if project(cam, g["center"], W, H)[0] is None:
        return None
    right, up, fwd = camera_basis({"pos": cam["pos"], "target": g["center"], "roll": cam.get("roll", 0)})
    n = g["facing"]
    x, y, z = (sum(n[i] * v[i] for i in range(3)) for v in (right, up, fwd))
    pts = [project(cam, c, W, H) for c in g["outline"]]
    region = None if any(p[0] is None for p in pts) else _toward_center_line([(p[0], p[1]) for p in pts], cam, g, W, H)
    box = None if region is None else [min(p[0] for p in region), min(p[1] for p in region),
                                       max(p[0] for p in region), max(p[1] for p in region)]
    return {"yaw": math.degrees(math.atan2(x, -z)), "pitch": math.degrees(math.atan2(y, math.hypot(x, z))), "seen": -z,
            "region": region, "box": box}


def face_at(shot: dict, member: dict, part: str, f: float, W: int, H: int):
    """face_view of a cast member's part at frame f of a shot (the staging camera and the pose of that frame)."""
    world = solve(evaluate(member.get("keys") or [], f), member.get("body"))
    return face_view(camera_at(shot, f), world, member.get("body"), part, W, H)


def face_turned(a: dict, b: dict) -> bool:
    """Whether two attitudes ({"yaw", "pitch"} in degrees) differ by more than one flat drawing of a head can stand for the other."""
    return abs((a["yaw"] - b["yaw"] + 180.0) % 360.0 - 180.0) > FACE_YAW or abs(a["pitch"] - b["pitch"]) > FACE_PITCH


# Layout blocks that move ----------------------------------------------------------------------------------------------
# docs/design.md "Props that move". A block (a cup, a pot, a chair, a door) stands where its `pos` and `rot_y` say until
# it is given `keys` ({f, pos, rot [x, y, z] degrees, ease}, evaluated like camera keys) and/or `holds` ({cast_id, joint,
# from, to, offset, rot, land}: for frames from..to it follows that joint of that character, `offset` meters and `rot`
# degrees in the joint's frame; `to` null = until it is let go; `land` {pos, rot}, when it has one, is the exact pose the
# block is left in, where the hand only brings it, as when it is set down on a table). object_at is the one place that says
# where a block is at a frame; every drawing of blocks, the viewport and the holdout mattes ask it.
# AGENT-CONTRACT: web/js/rig3d.js objectAt repeats these steps; change both sides together (tests/test_props.py).
def euler_matrix(rot) -> list:
    """The rotation of a block turned `rot` = [x, y, z] degrees: Ry(y) · Rx(x) · Rz(z), the order of a joint's local
    rotation. With only y it is Ry, the turn about the vertical that rot_y has always meant."""
    x, y, z = (list(rot or []) + [0.0, 0.0, 0.0])[:3]
    return _mul(_mul(rot_y(y), rot_x(x)), rot_z(z))


def matrix_euler(m) -> list:
    """[x, y, z] degrees whose euler_matrix is m (x within ±90; at x = ±90, where y and z turn the same way, z is 0)."""
    s = max(-1.0, min(1.0, -m[1][2]))
    if abs(s) > 0.9999999:
        return [math.copysign(90.0, s), math.degrees(math.atan2(-m[2][0], m[0][0])), 0.0]
    return [math.degrees(math.asin(s)), math.degrees(math.atan2(m[0][2], m[2][2])), math.degrees(math.atan2(m[1][0], m[1][1]))]


def is_animated(obj: dict) -> bool:
    """Whether a block moves: it has keys or holds."""
    return bool(obj.get("keys") or obj.get("holds"))


def block_matrix(obj: dict) -> list:
    """The rotation of a block as it is drawn: its `rot` when it has one (a block from object_at), else its rot_y."""
    rot = obj.get("rot")
    if rot is not None:
        return euler_matrix(rot)
    return rot_y(float(obj.get("rot_y") or 0))


def _held_pose(shot: dict, hold: dict, f: float):
    """(pos, rot) of a held block's origin at frame f, or None when the holder or its joint is gone."""
    member = next((c for c in shot.get("cast") or [] if c["id"] == hold.get("cast_id")), None)
    if not member or hold.get("joint") not in JOINT_INDEX:
        return None
    j = solve(evaluate(member.get("keys") or [], f), member.get("body"))[hold["joint"]]
    d = _apply(j["rot"], hold.get("offset") or [0.0, 0.0, 0.0])
    return [j["pos"][i] + d[i] for i in range(3)], matrix_euler(_mul(j["rot"], euler_matrix(hold.get("rot"))))


def _short(d: float) -> float:
    """An angle difference turned into -180 <= d < 180: the short way round."""
    return d - 360.0 * math.floor((d + 180.0) / 360.0)


def _key_rot(key: dict, base_rot: list) -> list:
    if key.get("rot") is not None:
        return [float(c) for c in (list(key["rot"]) + [0.0, 0.0, 0.0])[:3]]
    if key.get("rot_y") is not None:
        return [0.0, float(key["rot_y"]), 0.0]
    return list(base_rot)


def _free_pose(shot: dict, obj: dict, f: float):
    """(pos, rot) of a block that no hold has: its keys (the first holds before it, the last after it), with one more key
    where each hold lets go (the pose it was let go in, which then holds until the next key), and no motion towards
    the place where a hold takes it (it stays put until then). Without keys or holds, its own pos and rot_y."""
    base_pos, base_rot = list(obj.get("pos") or [0.0, 0.0, 0.0]), [0.0, float(obj.get("rot_y") or 0), 0.0]
    holds = [h for h in obj.get("holds") or [] if _held_pose(shot, h, h["from"]) is not None]
    entries = []     # kind 0: where a hold takes the block (nothing moves towards it), 1: a key, 2: where a hold let go
    for k in obj.get("keys") or []:
        if not any(h["from"] <= k["f"] and (h.get("to") is None or k["f"] <= h["to"]) for h in holds):
            entries.append({"f": k["f"], "pos": list(k.get("pos") or base_pos), "rot": _key_rot(k, base_rot),
                            "ease": k.get("ease", "linear"), "kind": 1})
    for h in holds:
        entries.append({"f": h["from"], "kind": 0})
        if h.get("to") is not None:
            land = h.get("land")
            if land:
                pos, rot = [float(c) for c in land["pos"]], [float(c) for c in land["rot"]]
            else:
                pos, rot = _held_pose(shot, h, h["to"])
            entries.append({"f": h["to"], "pos": pos, "rot": rot, "ease": "linear", "kind": 2})
    if not entries:
        return base_pos, base_rot
    entries.sort(key=lambda e: (e["f"], e["kind"]))
    if entries[0]["kind"] != 1:       # before its first hold lets go, it stands where it was set
        entries.insert(0, {"f": -math.inf, "pos": base_pos, "rot": base_rot, "ease": "linear", "kind": 2})
    i = -1
    for n, e in enumerate(entries):
        if e["f"] <= f:
            i = n
    if i < 0:
        return list(entries[0]["pos"]), list(entries[0]["rot"])
    while entries[i]["kind"] == 0 and i > 0:
        i -= 1
    a = entries[i]
    b = entries[i + 1] if i + 1 < len(entries) else None
    if b is None or b["kind"] == 0 or a["f"] == -math.inf:
        return list(a["pos"]), list(a["rot"])
    span = b["f"] - a["f"]
    t = timing.ease(a["ease"], (f - a["f"]) / span if span else 1.0)
    to_rot = list(b["rot"])
    if a["kind"] == 2:   # from where it was let go, the short way round to the key's turn
        to_rot = [a["rot"][c] + _short(to_rot[c] - a["rot"][c]) for c in range(3)]
    return timing.lerp(list(a["pos"]), list(b["pos"]), t), timing.lerp(list(a["rot"]), to_rot, t)


def object_at(shot: dict, obj: dict, f: float) -> dict:
    """The block as it is at frame f: the block itself when it never moves, else a copy with `pos`, `rot` ([x, y, z]
    degrees) and `rot_y` (= rot[1]) of that frame, and `held` ({cast_id, joint, from, to}) while a character holds it."""
    if not is_animated(obj):
        return obj
    f = float(f)
    for h in sorted(obj.get("holds") or [], key=lambda h: h["from"], reverse=True):   # the latest hold that covers f
        if h["from"] <= f and (h.get("to") is None or f <= h["to"]):
            pose = _held_pose(shot, h, f)
            if pose:
                return {**obj, "pos": pose[0], "rot": pose[1], "rot_y": pose[1][1],
                        "held": {k: h.get(k) for k in ("cast_id", "joint", "from", "to")}}
    pos, rot = _free_pose(shot, obj, f)
    return {**obj, "pos": pos, "rot": rot, "rot_y": rot[1]}


def objects_at(shot: dict, f: float) -> list:
    """Every block of the shot as it is at frame f (the shot's own list when none of them moves)."""
    objs = shot.get("objects") or []
    if not any(is_animated(o) for o in objs):
        return objs
    return [object_at(shot, o, f) for o in objs]


def block_center(obj: dict) -> list:
    """The middle of a block's volume in the world (obj as returned by object_at)."""
    d = _apply(block_matrix(obj), [0.0, float(obj["size"][1]) / 2, 0.0])
    return [obj["pos"][i] + d[i] for i in range(3)]
