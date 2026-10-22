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
    h = float(body.get("height_m", 1.7))
    build = float(body.get("build", 1.0))
    root = pose.get("root") or {}
    rpos = root.get("pos") or [0, 0, 0]
    joints = pose.get("joints") or {}
    if body.get("limits", True):
        joints = {n: limit(n, v) for n, v in joints.items()}
    out = {}
    for name, parent, off, _r in JOINTS:
        local = local_rotation(name, joints.get(name)) if name in POSABLE else IDENTITY
        offset = [off[0] * h * build, off[1] * h, off[2] * h]
        if parent is None:
            # Whole-body orientation: yaw (facing), then pitch (positive = forward flip) and roll (positive = tip
            # toward the character's own left, as in a cartwheel), all about the pelvis.
            base = _mul(_mul(rot_y(root.get("yaw", 0)), rot_x(root.get("pitch", 0))), rot_z(-root.get("roll", 0)))
            pos = [rpos[0], rpos[1] + PELVIS_HEIGHT * h, rpos[2]]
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
    body = body or {}
    h = float(body.get("height_m", 1.7))
    build = float(body.get("build", 1.0))
    hs = float(body.get("head_scale", 1.0))
    out = []
    for name, parent, _off, r in JOINTS:
        if parent is None or r <= 0:
            continue
        out.append({"kind": "bone", "joint": name, "a": world[parent]["pos"], "b": world[name]["pos"],
                    "radius": r * h * build, "side": side_of(name)})
    head = world["head"]
    lift = (hs - 1.0) * HEAD_RADII[1] * h
    center_local = [HEAD_CENTER[0] * h, HEAD_CENTER[1] * h + lift, HEAD_CENTER[2] * h]
    c = _apply(head["rot"], center_local)
    center = [head["pos"][i] + c[i] for i in range(3)]
    out.append({"kind": "head", "joint": "head", "center": center, "rot": head["rot"],
                "radii": [r * h * hs for r in HEAD_RADII], "side": "center",
                "facing": _apply(head["rot"], [0, 0, 1]), "up": _apply(head["rot"], [0, 1, 0])})
    return out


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

    def err(v):
        j = {**joints, sh: [v[0], v[1], v[2]], el: [v[3], 0, 0]}
        p = solve({**pose, "joints": j}, body)[end]["pos"]
        return sum((p[i] - target[i]) ** 2 for i in range(3)) + 1e-6 * sum((v[i] - vec[i]) ** 2 for i in range(4))

    best = err(vec)
    step = 16.0
    for _ in range(iters):
        improved = True
        while improved:
            improved = False
            for i in range(4):
                for d in (step, -step):
                    v = list(vec)
                    v[i] = min(limits[i][1], max(limits[i][0], v[i] + d))
                    e = err(v)
                    if e < best:
                        vec, best, improved = v, e, True
        step /= 2
    return {sh: [round(vec[0], 2), round(vec[1], 2), round(vec[2], 2)], el: [round(vec[3], 2), 0, 0]}


def flat_feet(pose: dict, body: dict | None = None, sides=("l", "r")) -> dict:
    """Ankle bends that lay each foot flat (heel and toe at the same height), whatever the knee and hip are doing: a
    planted foot never tips its toes into the floor or lifts them off it. Returns {"<side>_ankle": [x, y, z]}."""
    h = float((body or {}).get("height_m", 1.7))
    joints = {k: list(v) for k, v in (pose.get("joints") or {}).items()}
    out = {}
    for side in sides:
        name = f"{side}_ankle"
        cur = list(joints.get(name, [0, 0, 0]))
        lo, hi = LIMITS["ankle"][0]

        def drop(x):
            w = solve({**pose, "joints": {**joints, name: [x, cur[1], cur[2]]}}, body)
            return w[f"{side}_toe"]["pos"][1] - (w[name]["pos"][1] - 0.03 * h)  # 0 when the sole is level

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


def face_point(pose: dict, body: dict | None = None, where: str = "lips", out: float = 0.0) -> list:
    """A point on the front of the head in world space ("lips", "eyes", "chin", "nose"), `out` meters further along
    where the face points (e.g. a finger's length in front of the lips)."""
    w = solve(pose, body)
    h = float((body or {}).get("height_m", 1.7))
    hs = float((body or {}).get("head_scale", 1.0))
    R = w["head"]["rot"]
    c = [HEAD_CENTER[0] * h, HEAD_CENTER[1] * h + (hs - 1.0) * HEAD_RADII[1] * h, HEAD_CENTER[2] * h]
    ry, rz = HEAD_RADII[1] * h * hs, HEAD_RADII[2] * h * hs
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
    k = float((body or {}).get("height_m", 1.7)) / 1.7
    root = {**pose.get("root", {}), "pos": list((pose.get("root") or {}).get("pos", [0, 0, 0]))}
    joints = {j: list(v) for j, v in (pose.get("joints") or {}).items()}
    w = solve({"root": root, "joints": joints}, body)
    root["pos"][1] += seat + 0.1 * k - (w["l_hip"]["pos"][1] + w["r_hip"]["pos"][1]) / 2
    yaw = math.radians(root.get("yaw", 0))
    fwd, left = (math.sin(yaw), math.cos(yaw)), (math.cos(yaw), -math.sin(yaw))
    w = solve({"root": root, "joints": joints}, body)
    for side, sign in (("l", 1), ("r", -1)):
        h = w[f"{side}_hip"]["pos"]
        target = [h[0] + forward * k * fwd[0] + sign * apart * k * left[0], 0.075 * k,
                  h[2] + forward * k * fwd[1] + sign * apart * k * left[1]]
        joints.update(reach({"root": root, "joints": joints}, body, side, target, joint="ankle"))
    return {"root": root, "joints": joints}


def lowest_point(pose: dict, body: dict | None = None) -> float:
    """Height (m) of the lowest point of the mannequin's surface for a pose (bones and head), e.g. to plant feet."""
    world = solve(pose, body)
    return min((min(b["a"][1], b["b"][1]) - b["radius"]) if b["kind"] == "bone" else b["center"][1] - max(b["radii"])
               for b in bones(world, body))


def walk_keys(start: int, end: int, a, b, height_m: float = 1.7, stride: float | None = None,
              run: bool = False, pitch0: float = 0.0) -> list:
    """Pose keys for walking (or running) along the floor from a=[x,z] to b=[x,z]."""
    stride = stride or (0.42 if not run else 0.7) * height_m
    dx, dz = b[0] - a[0], b[1] - a[1]
    dist = math.hypot(dx, dz)
    yaw = math.degrees(math.atan2(dx, dz)) if dist > 1e-6 else 0.0
    steps = max(1, round(dist / stride))
    span = (end - start) / steps
    keys = []
    contact = "run_stride" if run else "walk_contact"
    for i in range(steps + 1):
        for half in (0.0, 0.5):
            if i == steps and half:
                break
            f = round(start + (i + half) * span)
            u = (f - start) / max(1, end - start)
            mirror = i % 2 == 1
            name = contact if half == 0 or run else "walk_passing"
            p = preset(name, mirror=mirror)
            pos = [a[0] + dx * u, p["root_dy"] * height_m, a[1] + dz * u]
            key = {"f": f, "root": {"pos": pos, "yaw": yaw, "pitch": pitch0, "roll": 0.0}, "joints": p["joints"],
                   "expression": "", "ease": "linear"}
            # Plant the lowest foot on the floor (presets only approximate it), so steps and strides make contact.
            pos[1] -= lowest_point(key, {"height_m": height_m})
            keys = timing.upsert_key(keys, key)
    return keys


def jump_keys(start: int, end: int, a, b, height: float = 1.0, flips: float = 0.0, height_m: float = 1.7,
              yaw: float | None = None, land: str = "superhero_landing", twist: float = 0.0,
              pitch0: float = 0.0) -> list:
    """Pose keys for a jump from floor point a=[x,z] at `start` to b=[x,z] at `end`.

    The first sixth is the anticipation crouch and push-off, the last key is the landing pose; in between the pelvis
    follows a ballistic arc `height` meters above the floor. flips > 0 adds front flips (negative: back flips) and twist
    adds degrees of spin about the vertical, spread over the airborne frames. pitch0 is the body pitch already
    accumulated (keep counting past 360 so later keys never spin back).
    """
    span = max(6, end - start)
    dx, dz = b[0] - a[0], b[1] - a[1]
    if yaw is None:
        yaw = math.degrees(math.atan2(dx, dz)) if math.hypot(dx, dz) > 1e-6 else 0.0
    crouch, extend = preset("takeoff_crouch"), preset("takeoff_extend")
    t_off, t_land = start + round(span / 6), end
    air = t_land - t_off

    def key(f, u, joints, dy, pitch, spin, ease="linear", lift=0.0):
        pos = [a[0] + dx * u, dy * height_m + lift, a[1] + dz * u]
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


# Split cels: a cast member can be drawn as a held body plus a separately animated head (head, hair, face and neck).
PARTS = ("head", "body")
PART_JOINTS = {"head": ("head",), "body": tuple(j for j in ("l_wrist", "r_wrist", "l_elbow", "r_elbow", "l_ankle",
                                                         "r_ankle", "l_knee", "r_knee"))}


def in_part(item: dict, part: str | None) -> bool:
    """Whether a drawable item of bones() belongs to a part: the head part is the head and the neck bone."""
    if not part:
        return True
    head = item["kind"] == "head" or item.get("joint") == "head"
    return head if part == "head" else not head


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
