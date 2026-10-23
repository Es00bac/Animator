"""Sitting down and standing up as motions (docs/design.md "Gait"), not two poses blended: the feet stay planted, the
legs are solved onto them every frame (gait.solve_leg), and the hips and trunk follow how people do it.

Sitting down: the hips go back first and the trunk hinges forward over the feet (the arms come forward to balance),
the knees fold as the hips lower onto the seat, the body settles with a small give and leans back upright.
Standing up: the trunk hinges forward until the nose is over the toes while the hips slide to the seat's edge, the
legs push the hips up and forward over the feet, and the trunk straightens last.
"""

import math

from . import gait, rig


def _smooth(u):
    u = min(1.0, max(0.0, u))
    return u * u * (3.0 - 2.0 * u)


def _hump(u):
    """0 at both ends, 1 in the middle: a movement out and back."""
    return math.sin(math.pi * min(1.0, max(0.0, u)))


def _feet(world, body, yaw):
    """Each planted ankle and the point between them on the floor."""
    a = {sd: list(world[f"{sd}_ankle"]["pos"]) for sd in ("l", "r")}
    mid = [(a["l"][0] + a["r"][0]) / 2, (a["l"][2] + a["r"][2]) / 2]
    return a, mid


def _legs(root, joints, body, ankles, yaw, l1, l2, knee_min=5.0):
    """Solve both legs onto their planted ankles (flat feet pointing along yaw); lower the root first if a leg cannot
    reach its foot with the knee bent at least knee_min."""
    world = rig.solve({"root": root, "joints": joints}, body)
    L = gait.reach_length(l1, l2, knee_min)
    lift = 0.0
    for sd in ("l", "r"):
        hip, ank = world[f"{sd}_hip"]["pos"], ankles[sd]
        dxz = (hip[0] - ank[0]) ** 2 + (hip[2] - ank[2]) ** 2
        top = ank[1] + math.sqrt(max(0.0, L * L - dxz))
        lift = min(lift, top - hip[1])
    if lift < 0:
        root = {**root, "pos": [root["pos"][0], root["pos"][1] + lift, root["pos"][2]]}
        world = rig.solve({"root": root, "joints": joints}, body)
    out = dict(joints)
    for sd in ("l", "r"):
        out.update(gait.solve_leg(world, sd, ankles[sd], yaw, gait.foot_rot(yaw, 0.0), l1, l2))
    return root, out


def _key(f, root, joints):
    return {"f": int(f), "root": {**root, "pos": [round(v, 4) for v in root["pos"]]},
            "joints": {k: [round(x, 2) for x in v] for k, v in joints.items()}, "expression": "", "ease": "linear"}


def sit_down_keys(keys, body, f0, f1, seat=0.45, forward=0.3, only_end=False) -> list:
    """Keys from standing at f0 to seated on a surface `seat` m high at f1, the feet staying where they stand. The seat
    is behind the character: the hips travel back by `forward` (m for a 1.7 m figure, scaled by the legs) over it.
    only_end: just the seated key at f1 (a preview wants to know where the hips land, not the whole motion)."""
    body = body or {}
    start = rig.evaluate(keys, f0)
    root0 = dict(start["root"])
    yaw = float(root0.get("yaw", 0.0))
    shape = rig.body_shape(body)
    k = shape["h"] / 1.7 * rig.leg_scale(body)
    l1, l2 = gait.leg_lengths(body)
    w0 = rig.solve(start, body)
    ankles, mid = _feet(w0, body, yaw)
    fx, fz = math.sin(math.radians(yaw)), math.cos(math.radians(yaw))
    seated = rig.preset("sit_chair")["joints"]
    # The seated root: hips over the seat behind the feet, resting on it (rig.sit puts the hip joints just above it).
    end_xy = [mid[0] - fx * forward * k, mid[1] - fz * forward * k]
    probe = rig.sit({"root": {**root0, "pos": [end_xy[0], 0.0, end_xy[1]]}, "joints": seated}, body, seat=seat,
                    forward=forward, apart=0.09)
    y1 = probe["root"]["pos"][1]
    p0 = list(root0.get("pos", [0, 0, 0]))
    upper0 = {j: list(v) for j, v in (start.get("joints") or {}).items() if not j[2:] in ("hip", "knee", "ankle")}
    out = []
    for f in ([int(f1)] if only_end else range(int(f0), int(f1) + 1)):
        u = (f - f0) / max(1, f1 - f0)
        back = _smooth(u / 0.75)                         # the hips go back first...
        down = _smooth((u - 0.12) / 0.8) ** 1.15         # ...and lower as the knees fold
        settle = 0.012 * k * _hump((u - 0.82) / 0.18)    # a small give as the seat takes the weight
        pos = [p0[0] + (end_xy[0] - p0[0]) * back, p0[1] + (y1 - p0[1]) * down - settle,
               p0[2] + (end_xy[1] - p0[2]) * back]
        hinge = 32.0 * _hump(u / 0.9)                    # trunk forward over the feet, upright again on the seat
        joints = {}
        for j in set(upper0) | set(seated):
            if j[2:] in ("hip", "knee", "ankle"):
                continue
            a, b = upper0.get(j, [0, 0, 0]), seated.get(j, [0, 0, 0])
            joints[j] = [a[i] + (b[i] - a[i]) * _smooth(u) for i in range(3)]
        sp = joints.get("spine", [0, 0, 0])
        joints["spine"] = [sp[0] + hinge * 0.7, sp[1], sp[2]]
        ch = joints.get("chest", [0, 0, 0])
        joints["chest"] = [ch[0] + hinge * 0.3, ch[1], ch[2]]
        nk = joints.get("neck", [0, 0, 0])
        joints["neck"] = [nk[0] - hinge * 0.6, nk[1], nk[2]]   # the eyes stay up
        for sd in ("l", "r"):                            # the arms reach forward to balance
            s_ = joints.get(f"{sd}_shoulder", [0, 0, 6])
            joints[f"{sd}_shoulder"] = [s_[0] + 34.0 * _hump(u / 0.9), s_[1], s_[2]]
            e_ = joints.get(f"{sd}_elbow", [0, 0, 0])
            joints[f"{sd}_elbow"] = [e_[0] + 22.0 * _hump(u / 0.9), e_[1], e_[2]]
        root = {**root0, "pos": pos}
        root, joints = _legs(root, joints, body, ankles, yaw, l1, l2)
        out.append(_key(f, root, joints))
    return out if only_end else gait.thin(out, body)


def stand_up_keys(keys, body, f0, f1) -> list:
    """Keys from seated at f0 to standing at f1 over the feet: lean until the nose is over the toes, push up and
    forward, straighten last."""
    body = body or {}
    start = rig.evaluate(keys, f0)
    root0 = dict(start["root"])
    yaw = float(root0.get("yaw", 0.0))
    shape = rig.body_shape(body)
    k = shape["h"] / 1.7 * rig.leg_scale(body)
    l1, l2 = gait.leg_lengths(body)
    w0 = rig.solve(start, body)
    ankles, mid = _feet(w0, body, yaw)
    fx, fz = math.sin(math.radians(yaw)), math.cos(math.radians(yaw))
    p0 = list(root0.get("pos", [0, 0, 0]))
    stand = rig.preset("stand")["joints"]
    upper0 = {j: list(v) for j, v in (start.get("joints") or {}).items() if not j[2:] in ("hip", "knee", "ankle")}
    edge = [p0[0] + fx * 0.08 * k, p0[2] + fz * 0.08 * k]   # the hips slide to the front of the seat first
    out = []
    for f in range(int(f0), int(f1) + 1):
        u = (f - f0) / max(1, f1 - f0)
        slide = _smooth(u / 0.3)
        rise = _smooth((u - 0.25) / 0.6)
        hx = p0[0] + (edge[0] - p0[0]) * slide + (mid[0] - edge[0]) * _smooth((u - 0.2) / 0.65)
        hz = p0[2] + (edge[1] - p0[2]) * slide + (mid[1] - edge[1]) * _smooth((u - 0.2) / 0.65)
        pos = [hx, p0[1] + (0.0 - p0[1]) * rise, hz]
        hinge = 40.0 * _smooth(u / 0.35) * (1.0 - _smooth((u - 0.55) / 0.45))   # nose over toes, then straighten
        joints = {}
        for j in set(upper0) | set(stand):
            if j[2:] in ("hip", "knee", "ankle"):
                continue
            a, b = upper0.get(j, [0, 0, 0]), stand.get(j, [0, 0, 0])
            joints[j] = [a[i] + (b[i] - a[i]) * _smooth(u) for i in range(3)]
        sp = joints.get("spine", [0, 0, 0])
        joints["spine"] = [sp[0] + hinge * 0.7, sp[1], sp[2]]
        ch = joints.get("chest", [0, 0, 0])
        joints["chest"] = [ch[0] + hinge * 0.3, ch[1], ch[2]]
        nk = joints.get("neck", [0, 0, 0])
        joints["neck"] = [nk[0] - hinge * 0.6, nk[1], nk[2]]
        for sd in ("l", "r"):
            s_ = joints.get(f"{sd}_shoulder", [0, 0, 6])
            joints[f"{sd}_shoulder"] = [s_[0] + 30.0 * _hump(u / 0.8), s_[1], s_[2]]
        root = {**root0, "pos": pos}
        root, joints = _legs(root, joints, body, ankles, yaw, l1, l2, knee_min=1.0)
        out.append(_key(f, root, joints))
    return gait.thin(out, body)
