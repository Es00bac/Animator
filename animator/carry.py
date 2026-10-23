"""Picking things up, carrying them and putting them down (docs/design.md "Props that move").

A character picks a layout block up with a hand: the arm reaches for it over a few frames (`rig.reach`, with the body bent
over when the block is low), the hand takes the block at its side with the palm toward it, and from that frame the block
follows the hand (a hold, `rig.object_at`). The hold keeps the relation the hand and the block had at the grasp, so the
block does not jump; the arm then comes to a carry pose, forearm level in front of the chest and the wrist turned so the
block stays as it was. Putting down is the same in reverse: the hand reaches the place (the floor, the top of another
block), the hold ends there, and the arm goes back to rest.

Everything here only makes pose keys and a hold; `Studio.pick_up` and `Studio.put_down` store them.
"""

import math

from . import gait, rig, transitions

SETTLE = 6            # frames from the grasp to the carry pose, and from letting go to the arm at rest
PALM_MID = 0.037      # the middle of the palm below the wrist, in hand lengths (guide_mesh._hand)
PALM_HALF = 0.012     # the palm's half thickness, in hand lengths
EXACT = 0.012            # meters: a hand this close to its place is there (a less bent-over pose is tried first)
REACH_TOLERANCE = 0.04    # meters the hand may miss its place by before the tools refuse
# How far the body bends over to reach, tried in turn: standing as they are, leaning forward more and more, then squatting.
STOOPS = ((0.0, 0.0), (0.25, 0.0), (0.5, 0.0), (0.75, 0.0), (1.0, 0.0), (1.0, 0.2), (1.0, 0.4), (1.0, 0.6),
          (1.0, 0.8), (1.0, 1.0))
RELAXED_ARM = {"shoulder": [0.0, 0.0, 6.0], "elbow": [8.0, 0.0, 0.0], "wrist": [0.0, 0.0, 0.0]}


class CannotReach(ValueError):
    """The hand cannot get where the block is (or goes); the message says by how much."""


# Small helpers -------------------------------------------------------------------------------------------------------
def _axes(yaw: float):
    """(forward, left) horizontal unit vectors of a body facing `yaw` degrees."""
    a = math.radians(yaw)
    return (math.sin(a), 0.0, math.cos(a)), (math.cos(a), 0.0, -math.sin(a))


def _copy_joints(joints) -> dict:
    return {n: list(v) for n, v in (joints or {}).items()}


def _hand_dims(body) -> tuple:
    """(hand length, wrist-to-hand-joint distance) in meters: the guide's hand is that long, the rig's hand joint sits
    at the knuckles."""
    shape = rig.body_shape(body)
    hl = shape["h"] * shape["length"]["hand"]
    drop = -rig.JOINT_INDEX["l_hand"][2][1] * shape["h"] * rig.offset_scale("l_hand", shape)[1]
    return hl, drop


def support(obj: dict, d) -> float:
    """How far a block reaches from its middle along the world direction d (a unit vector)."""
    R = rig.block_matrix(obj)
    u = [sum(R[k][i] * d[k] for k in range(3)) for i in range(3)]   # d in the block's own frame
    hx, hy, hz = (float(c) / 2 for c in obj["size"])
    shape = obj.get("shape")
    if shape == "cylinder":
        return hy * abs(u[1]) + math.hypot(hx * u[0], hz * u[2])
    if shape == "sphere":
        return math.sqrt((hx * u[0]) ** 2 + (hy * u[1]) ** 2 + (hz * u[2]) ** 2)
    return hx * abs(u[0]) + hy * abs(u[1]) + hz * abs(u[2])


def grip_frame(yaw: float) -> list:
    """The hand's world rotation when it holds something: forearm level toward `yaw`, the palm facing the body's middle."""
    return rig._mul(rig.rot_y(yaw), rig.rot_x(-90.0))


def _key(f, root, joints, expression="", hands=None, ease="ease_in_out") -> dict:
    k = {"f": int(f), "root": {**root, "pos": [round(float(c), 4) for c in root["pos"]]},
         "joints": {n: [round(float(c), 2) for c in v] for n, v in joints.items()}, "expression": expression, "ease": ease}
    if hands:
        k["hands"] = hands
    return k


def _key_of(f, pose, hands=None, ease="ease_in_out") -> dict:
    """A pose key at frame f with exactly the pose rig.evaluate gives there (plus the hand shapes asked for)."""
    h = {sd: rig.hand_shape(v) for sd, v in (pose.get("hands") or {}).items()}
    h.update({sd: rig.hand_shape(v) for sd, v in (hands or {}).items()})
    return _key(f, pose["root"], pose.get("joints") or {}, pose.get("expression", ""), h or None, ease)


# Where the wrist goes ----------------------------------------------------------------------------------------------
def relation(R_hand, p_hand, obj: dict) -> tuple:
    """(offset, rot) of a block relative to a hand: the hold that keeps them as they are. R_hand and p_hand are the hand
    joint's world rotation and position, obj the block as it is (rig.object_at)."""
    d = [obj["pos"][i] - p_hand[i] for i in range(3)]
    offset = gait._tapply(R_hand, d)
    rot = rig.matrix_euler(rig._mul(gait._transpose(R_hand), rig.block_matrix(obj)))
    return [round(c, 4) for c in offset], [round(c, 3) for c in rot]


def hand_for(offset, rot, p_obj, R_obj, body) -> tuple:
    """(wrist position, hand rotation) that put the block's origin at p_obj with the rotation R_obj, given the hold's
    offset and rot."""
    _hl, drop = _hand_dims(body)
    R_hand = rig._mul(R_obj, gait._transpose(rig.euler_matrix(rot)))
    d = rig._apply(R_hand, offset)
    p_hand = [p_obj[i] - d[i] for i in range(3)]
    down = rig._apply(R_hand, [0.0, -drop, 0.0])      # the hand joint is this far from the wrist
    return [p_hand[i] - down[i] for i in range(3)], R_hand


def grasp(obj: dict, side: str, yaw: float, body) -> tuple:
    """(wrist position, hand rotation) of a hand on `side` that holds the block at its side: the hand level toward
    `yaw`, the palm toward the block, the fingers wrapping it."""
    hl, _drop = _hand_dims(body)
    R = grip_frame(yaw)
    medial = [R[i][0] * (-1.0 if side == "l" else 1.0) for i in range(3)]
    down = [-R[i][1] for i in range(3)]
    c = rig.block_center(obj)
    s = support(obj, medial)
    return [c[i] - medial[i] * (s + PALM_HALF * hl) - down[i] * PALM_MID * hl for i in range(3)], R


# Reaching ---------------------------------------------------------------------------------------------------------
def solve_arm(pose: dict, body, side: str, wrist, R_hand) -> dict:
    """The pose's joints with the `side` arm putting its wrist at `wrist` and the hand turned to the world rotation R_hand
    (as near as the wrist's range of motion allows)."""
    arm = rig.reach(pose, body, side, wrist, joint="wrist")
    joints = _copy_joints(pose.get("joints"))
    joints.update(arm)
    world = rig.solve({**pose, "joints": joints}, body)
    want = rig._mul(gait._transpose(world[f"{side}_elbow"]["rot"]), R_hand)
    joints[f"{side}_wrist"] = rig.limit(f"{side}_wrist", gait._euler(want, f"{side}_wrist"))
    return joints


def hand_miss(pose: dict, body, side: str, wrist) -> float:
    """How far the wrist is from `wrist` in this pose, meters."""
    return math.dist(rig.solve(pose, body)[f"{side}_wrist"]["pos"], wrist)


def stoop(pose: dict, body, lean: float, squat: float = 0.0) -> dict:
    """The pose bent over: hinged forward at the hips by `lean` (0 upright, 1 a deep bow: the hips tipped, the spine and
    chest curled over, the head looking down) and the hips coming down and back by `squat` (0 none, 1 a deep squat), the
    feet staying where they are (the legs are solved onto them) and the arms hanging straight down."""
    if lean <= 0 and squat <= 0:
        return {**pose, "joints": _copy_joints(pose.get("joints"))}
    root0 = dict(pose.get("root") or {})
    pos0, yaw = list(root0.get("pos") or [0.0, 0.0, 0.0]), float(root0.get("yaw", 0.0))
    shape = rig.body_shape(body)
    l1, l2 = gait.leg_lengths(body)
    ankles, _mid = transitions._feet(rig.solve(pose, body), body, yaw)
    (fx, _fy, fz), _left = _axes(yaw)
    drop, back = 0.62 * (l1 + l2) * squat, shape["h"] * (0.09 * lean + 0.08 * squat)
    root = {**root0, "pos": [pos0[0] - fx * back, pos0[1] - drop, pos0[2] - fz * back]}
    joints = _copy_joints(pose.get("joints"))
    bend = {"pelvis": 38.0 * lean, "spine": 26.0 * lean, "chest": 16.0 * lean, "neck": -22.0 * lean, "head": -10.0 * lean}
    for name, d in bend.items():
        v = joints.get(name, [0.0, 0.0, 0.0])
        joints[name] = [v[0] + d, v[1], v[2]]
    for sd in ("l", "r"):   # the arms hang from the shoulders: they swing forward as the trunk goes over
        v = joints.get(f"{sd}_shoulder", [0.0, 0.0, 6.0])
        joints[f"{sd}_shoulder"] = [v[0] + 0.9 * (bend["pelvis"] + bend["spine"] + bend["chest"]), v[1], v[2]]
    root, joints = transitions._legs(root, joints, body, ankles, yaw, l1, l2)
    return {**pose, "root": root, "joints": joints}


def reach_pose(pose: dict, body, side: str, wrist, R_hand) -> tuple:
    """(pose, miss, bend): the pose with the `side` hand reaching the wrist to `wrist`, standing as they are if the arm
    gets there, else hinging forward and then squatting as little as it takes (bend = (lean, squat)). Raises CannotReach
    when not even a deep squat gets there."""
    arm, best = {}, None
    for lean, squat in STOOPS:
        p = stoop(pose, body, lean, squat)
        w = rig.solve(p, body)
        s, e, r = (w[f"{side}_{n}"]["pos"] for n in ("shoulder", "elbow", "wrist"))
        length = math.dist(s, e) + math.dist(e, r)
        want = math.dist(s, wrist)
        arm = {"length": length, "distance": want}
        if want > 0.97 * length:
            continue
        q = {**p, "joints": solve_arm(p, body, side, wrist, R_hand)}
        miss = hand_miss(q, body, side, wrist)
        if miss <= EXACT:
            return q, miss, (lean, squat)
        if best is None or miss < best[1]:
            best = (q, miss, (lean, squat))
    if best is not None and best[1] <= REACH_TOLERANCE:
        return best
    raise CannotReach(f"the hand would have to reach {arm['distance']:.2f} m from the shoulder, and the arm reaches "
                      f"{arm['length']:.2f} m even bent over")


# Keys ---------------------------------------------------------------------------------------------------------------
def _ending_arm(pose: dict, side: str) -> dict:
    return {n: list((pose.get("joints") or {}).get(f"{side}_{n}", [0.0, 0.0, 0.0])) for n in ("shoulder", "elbow", "wrist")}


def carry_center(pose: dict, body, side: str, obj: dict) -> list:
    """Where the middle of a carried block is held: in front of the chest, a little to the hand's side."""
    shape = rig.body_shape(body)
    h = shape["h"]
    world = rig.solve(pose, body)
    pelvis = world["pelvis"]["pos"]
    (fx, _fy, fz), (lx, _ly, lz) = _axes(float((pose.get("root") or {}).get("yaw", 0.0)))
    back = support(obj, (-fx, 0.0, -fz))
    ahead = 0.19 * h + max(0.0, back - 0.12)
    wide = support(obj, (lx, 0.0, lz))
    lat = (0.07 * h if wide < 0.10 else 0.0) * (1 if side == "l" else -1)
    return [pelvis[0] + fx * ahead + lx * lat, pelvis[1] + 0.19 * h, pelvis[2] + fz * ahead + lz * lat]


def _origin(center, R_obj, obj: dict) -> list:
    """Where a block's origin (the middle of its base) is when its middle is at `center` and it is turned R_obj."""
    d = rig._apply(R_obj, [0.0, float(obj["size"][1]) / 2, 0.0])
    return [center[i] - d[i] for i in range(3)]


def pick_up_plan(shot: dict, member: dict, obj: dict, f: int, side: str | None = None, frames: int = 8,
                 carry: bool = True) -> dict:
    """What it takes for `member` to pick `obj` up at frame f (the hold starts then), changing nothing: {"side", "keys"
    (pose keys: the start of the reach, the grasp and, with carry, the carry pose), "start", "end" (frames the keys
    replace), "hold", "miss" (meters), "bend"}. Raises CannotReach."""
    body, keys = member.get("body"), member.get("keys") or []
    f = int(f)
    f0, fc = max(0, f - max(1, int(frames))), f + SETTLE
    pose = rig.evaluate(keys, f)
    blk = rig.object_at(shot, obj, f)
    yaw = float((pose.get("root") or {}).get("yaw", 0.0))
    world = rig.solve(pose, body)
    c = rig.block_center(blk)
    if side not in ("l", "r"):   # the hand on the side the block is nearer to
        side = min(("l", "r"), key=lambda sd: math.dist(world[f"{sd}_shoulder"]["pos"], c))
    # The hand faces the block when it is ahead, within a quarter turn of where the body points.
    s = world[f"{side}_shoulder"]["pos"]
    bearing = math.degrees(math.atan2(c[0] - s[0], c[2] - s[2]))
    turn = (bearing - yaw + 180.0) % 360.0 - 180.0
    wrist, R_hand = grasp(blk, side, yaw + max(-35.0, min(35.0, turn)), body)
    try:
        grab, miss, bend = reach_pose(pose, body, side, wrist, R_hand)
    except CannotReach as e:
        raise CannotReach(f"{member['name']} cannot reach “{obj['name']}” at frame {f}: {e}. Walk them closer first "
                          "(pose_walk) or pick a frame after they arrive.") from None
    hand = rig.solve(grab, body)[f"{side}_hand"]
    offset, rot = relation(hand["rot"], hand["pos"], blk)
    hold = {"cast_id": member["id"], "joint": f"{side}_hand", "from": f, "to": None, "offset": offset, "rot": rot}
    out = [_key_of(f0, rig.evaluate(keys, f0)),
           _key_of(f, {**grab, "expression": pose.get("expression", "")}, {side: "grip"})]
    if carry:
        after = rig.evaluate(keys, fc)
        yaw_c = float((after.get("root") or {}).get("yaw", 0.0))
        R_obj = rig._mul(rig.rot_y(yaw_c - yaw), rig.block_matrix(blk))      # the block turns with the body
        center = carry_center(after, body, side, blk)
        w2, R2 = hand_for(offset, rot, _origin(center, R_obj, blk), R_obj, body)
        arm = solve_arm(after, body, side, w2, R2)
        out.append(_key_of(fc, {**after, "joints": arm}, {side: "grip"}))
        hold["carry"] = {f"{side}_{n}": [round(float(c_), 2) for c_ in v] for n, v in _ending_arm({"joints": arm}, side).items()}
    return {"side": side, "keys": out, "start": f0, "end": fc if carry else f, "hold": hold, "miss": miss, "bend": bend}


def put_down_plan(shot: dict, member: dict, obj: dict, hold: dict, f: int, target, frames: int = 8) -> dict:
    """What it takes for `member` to put the block they hold (`hold`) down at `target` = [x, y, z], the middle of its
    base, upright, with the hand reaching there at frame f (the hold ends then), changing nothing: {"keys", "start",
    "end", "miss", "bend", "rot"}. Raises CannotReach."""
    body, keys = member.get("body"), member.get("keys") or []
    f = int(f)
    side = hold["joint"][0]
    f0, fr = max(0, f - max(1, int(frames))), f + SETTLE
    pose = rig.evaluate(keys, f)
    blk = rig.object_at(shot, obj, f0)
    yaw_obj = float((blk.get("rot") or [0.0, blk.get("rot_y", 0.0), 0.0])[1])
    R_obj = rig.euler_matrix([0.0, yaw_obj, 0.0])
    wrist, R_hand = hand_for(hold["offset"], hold["rot"], target, R_obj, body)
    try:
        down, miss, bend = reach_pose(pose, body, side, wrist, R_hand)
    except CannotReach as e:
        raise CannotReach(f"{member['name']} cannot put “{obj['name']}” down there: {e}. Walk them closer first "
                          "(pose_walk) or choose a place nearer to them.") from None
    after = rig.evaluate(keys, fr)
    rest = _copy_joints(after.get("joints"))
    for n, v in RELAXED_ARM.items():
        rest[f"{side}_{n}"] = list(v)
    out = [_key_of(f0, rig.evaluate(keys, f0)),
           _key_of(f, {**down, "expression": pose.get("expression", "")}, {side: "grip"}),
           _key_of(fr, {**after, "joints": rest}, {side: "relaxed"})]
    return {"keys": out, "start": f0, "end": fr, "miss": miss, "bend": bend, "rot": [0.0, yaw_obj, 0.0]}


def surface_spot(shot: dict, member: dict, f: int, side: str, onto: dict | None, at, obj: dict) -> list:
    """The place on the floor or on top of block `onto` where `member` puts a block down at frame f, the middle of its base:
    `at` = [x, z] or [x, y, z] when given, else in front of them on the hand's side (on a block: the point of its top
    nearest to there, kept inside the edge)."""
    body = member.get("body")
    pose = rig.evaluate(member.get("keys") or [], f)
    shape = rig.body_shape(body)
    world = rig.solve(pose, body)
    pelvis = world["pelvis"]["pos"]
    (fx, _fy, fz), (lx, _ly, lz) = _axes(float((pose.get("root") or {}).get("yaw", 0.0)))
    lat = 0.10 * shape["h"] * (1 if side == "l" else -1)
    front = [pelvis[0] + fx * 0.30 * shape["h"] + lx * lat, pelvis[2] + fz * 0.30 * shape["h"] + lz * lat]
    if at is not None:
        at = [float(c) for c in at]
        return [at[0], 0.0, at[1]] if len(at) == 2 else at[:3]
    if onto is None:
        return [front[0], 0.0, front[1]]
    top = rig.object_at(shot, onto, f)
    R = rig.block_matrix(top)
    inv = gait._transpose(R)
    local = rig._apply(inv, [front[0] - top["pos"][0], 0.0, front[1] - top["pos"][2]])
    hx, hz = float(top["size"][0]) / 2, float(top["size"][2]) / 2
    foot = max(float(obj["size"][0]), float(obj["size"][2])) / 2
    mx, mz = max(0.0, hx - foot - 0.03), max(0.0, hz - foot - 0.03)
    local = [max(-mx, min(mx, local[0])), 0.0, max(-mz, min(mz, local[2]))]
    p = rig._apply(R, local)
    return [top["pos"][0] + p[0], top["pos"][1] + float(top["size"][1]), top["pos"][2] + p[2]]


def carry_arm(key: dict, hold: dict) -> dict:
    """The pose key with the arm of `hold` in its carry pose and the fingers gripping: the arm a walk keeps still while the
    block is carried (the other arm swings as it does). The key's frame decides how far it has come from the grasp."""
    side = hold["joint"][0]
    u = max(0.0, min(1.0, (key["f"] - hold["from"]) / SETTLE))
    w = u * u * (3.0 - 2.0 * u)
    joints = key.get("joints") or {}
    for name, v in hold["carry"].items():
        cur = joints.get(name, [0.0, 0.0, 0.0])
        joints[name] = [round(cur[i] + (v[i] - cur[i]) * w, 2) for i in range(3)]
    key["joints"] = joints
    key["hands"] = {**(key.get("hands") or {}), side: rig.hand_shape("grip")}
    return key
