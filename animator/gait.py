"""Walking and running, planned foot-first (docs/design.md "Gait").

A walk is laid out as footsteps on the floor. Each foot lands heel first with the toes up, rolls flat, peels off over
the ball of the foot and swings through to its next footstep. Meanwhile the pelvis travels the path: it rises over each
standing leg and dips as the weight passes to the other, shifts over the standing foot, turns with the stepping leg and
drops on the swinging side. The chest turns the other way, the arms swing against the legs a little behind them
(follow-through), the head stays level and faces the way of travel, and the trunk leans into the start and carries
past the stop. Every leg is then solved exactly onto its foot (an analytic two-bone leg with the knee over the toes),
so standing feet never slide and the soles the image model sees stay on the floor. A run is the same plan with a short
stance, flight between steps and a pelvis that compresses on each landing.

Step length follows speed (Alexander's relation for legged animals, stride = 2.3 leg (v^2 / g leg)^0.3), so the
duration and distance the director gives choose the number of steps and the cadence.
"""

import math

from . import rig

G = 9.81

# Per gait (lengths in units of the body's height, angles in degrees, times in steps; a stride is two steps):
# stance: how long each foot stays down; mid: how long after landing the pelvis passes over the foot; strike: toes up
# as the heel lands; push_knee: the standing knee's bend as the foot leaves the floor (the heel rises over the toes
# as far as that takes); heel_off: share of the stance before the heel rises; lift: how high the
# ankle rises in swing; width: each foot's distance from the line of travel; sway/twist/chest/list/lean: pelvis shift,
# pelvis turn, chest counter-turn, swing-side hip drop and forward lean; arm, arm_bias, arm_out, elbow (bend, extra
# bend when forward), lag (arm swing behind the legs); swing_knee / knee_peak_at: the swinging knee's peak bend and
# when in the swing (0..1) it comes; hip_reach: how far the thigh swings past its landing angle (high knees in a run); a run's stance and mid come from ahead / behind instead (how far in
# front of the pelvis the foot lands and behind it the foot leaves, units of leg height): faster runs touch down shorter; knee_strike / knee_mid: knee bend at landing and mid-stance;
# start / stop: weight shift before the first step and settling after the last; brake: steps of slowing down.
GAITS = {
    "walk": {"stance": 1.2, "mid": 0.44, "strike": 18.0, "push_knee": 40.0, "heel_off": 0.45, "lift": 0.045,
             "width": 0.035, "sway": 0.012, "twist": 4.0, "chest": 6.0, "list": 4.0, "lean": 3.0,
             "arm": 17.0, "arm_bias": 3.0, "arm_out": 7.0, "elbow": (14.0, 16.0), "lag": 0.08,
             "swing_knee": 62.0, "knee_peak_at": 0.33, "hip_reach": 4.0,
             "knee_strike": 5.0, "knee_mid": 6.0, "load": 0.006, "out_toe": 6.0,
             "start": 0.35, "stop": 0.35, "brake": 0.3, "lean_start": 3.0, "lean_stop": 3.5},
    "run": {"stance": 0.76, "mid": 0.15, "ahead": 0.12, "behind": 0.27, "strike": 6.0, "push_knee": 25.0, "heel_off": 0.5, "lift": 0.15,
            "width": 0.012, "sway": 0.006, "twist": 8.0, "chest": 11.0, "list": 3.0, "lean": 9.0,
            "arm": 34.0, "arm_bias": 12.0, "arm_out": 10.0, "elbow": (78.0, 14.0), "lag": 0.06,
            "swing_knee": 105.0, "knee_peak_at": 0.38, "hip_reach": 18.0,
            "knee_strike": 20.0, "knee_mid": 42.0, "load": 0.0, "out_toe": 3.0,
            "start": 0.3, "stop": 0.45, "brake": 1.0, "lean_start": 6.0, "lean_stop": 7.0},
}


# Walk styles, applied over the gait: ("*", k) scales a value, ("+", d) adds to it, anything else replaces it. step
# scales the step length, crouch lowers the pelvis (leg lengths), head_pitch tips the head down (degrees).
STYLES = {
    "normal": {},
    "tired": {"lean": ("+", 6.0), "arm": ("*", 0.4), "lift": ("*", 0.55), "swing_knee": ("*", 0.8), "strike": ("*", 0.4),
              "load": ("*", 1.4), "head_pitch": 14.0, "step": 0.8, "crouch": 0.03},
    "sneak": {"lean": ("+", 14.0), "lift": ("*", 1.5), "strike": 4.0, "arm": ("*", 0.25), "arm_bias": 22.0,
              "elbow": (45.0, 8.0), "step": 0.75, "crouch": 0.12, "sway": ("*", 0.6), "head_pitch": -6.0},
    "confident": {"lean": ("+", -1.5), "arm": ("*", 1.3), "twist": ("*", 1.3), "chest": ("*", 1.4), "sway": ("*", 1.2),
                  "step": 1.08, "head_pitch": -4.0},
    "happy": {"lift": ("*", 1.35), "arm": ("*", 1.4), "elbow": (24.0, 26.0), "sway": ("*", 1.3), "load": ("*", 0.4),
              "swing_knee": ("*", 1.1), "step": 1.05, "head_pitch": -5.0},
    "march": {"arm": ("*", 2.0), "arm_bias": 6.0, "elbow": (8.0, 4.0), "swing_knee": ("*", 1.25), "hip_reach": ("+", 12.0),
              "lean": 0.0, "twist": ("*", 0.5), "list": ("*", 0.5), "sway": ("*", 0.5), "lift": ("*", 1.6)},
    "waddle": {"strike": 0.0, "push_knee": 8.0, "heel_off": 0.9, "hips_width": True, "hips_sway": 0.6,
               "list": ("*", 2.5), "twist": ("*", 2.0), "arm": ("*", 0.3), "arm_out": 26.0, "lift": ("*", 0.5),
               "swing_knee": ("*", 0.5), "out_toe": 20.0, "step": 0.6, "crouch": 0.06},
}


def styled(gait: str, style: str) -> dict:
    g = dict(GAITS[gait])
    for k, v in STYLES.get(style or "normal", {}).items():
        if isinstance(v, tuple) and len(v) == 2 and v[0] in ("*", "+"):
            g[k] = g.get(k, 0.0) * v[1] if v[0] == "*" else g.get(k, 0.0) + v[1]
        else:
            g[k] = v
    return g


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _smooth(u):
    u = _clamp(u, 0.0, 1.0)
    return u * u * (3.0 - 2.0 * u)


def _cosine(knots, t):
    """Value at t of [(t, v)] knots joined by half-cosines (flat at every knot: extremes of a bobbing curve)."""
    if t <= knots[0][0]:
        return knots[0][1]
    for (t0, v0), (t1, v1) in zip(knots, knots[1:]):
        if t <= t1:
            u = (t - t0) / max(1e-9, t1 - t0)
            return v0 + (v1 - v0) * (1.0 - math.cos(math.pi * u)) / 2.0
    return knots[-1][1]


def _pchip(knots, t):
    """Value at t of [(t, v)] knots joined by a monotone cubic (Fritsch-Carlson): smooth, flat only at peaks and
    troughs, never overshooting a knot."""
    if t <= knots[0][0]:
        return knots[0][1]
    if t >= knots[-1][0]:
        return knots[-1][1]
    xs, ys = [k[0] for k in knots], [k[1] for k in knots]
    n = len(xs)
    d = [(ys[i + 1] - ys[i]) / max(1e-9, xs[i + 1] - xs[i]) for i in range(n - 1)]
    m = [d[0]] + [0.0 if d[i - 1] * d[i] <= 0 else
                  3 * (xs[i + 1] - xs[i - 1]) / ((2 * xs[i + 1] - xs[i] - xs[i - 1]) / d[i - 1]
                                                + (xs[i + 1] + xs[i] - 2 * xs[i - 1]) / d[i]) for i in range(1, n - 1)] + [d[-1]]
    i = max(j for j in range(n - 1) if xs[j] <= t)
    hh = xs[i + 1] - xs[i]
    u = (t - xs[i]) / hh
    h00, h10, h01, h11 = 2 * u ** 3 - 3 * u ** 2 + 1, u ** 3 - 2 * u ** 2 + u, -2 * u ** 3 + 3 * u ** 2, u ** 3 - u ** 2
    return h00 * ys[i] + h10 * hh * m[i] + h01 * ys[i + 1] + h11 * hh * m[i + 1]


# Height of the swinging ankle above its straight path, over the swing (0..1): the heel kicks up early, behind the
# body, and the foot comes through low (real gait: highest ankle early in the swing, least toe clearance mid-swing).
SWING_LIFT = [(0.0, 0.0), (0.22, 1.0), (0.45, 0.55), (0.7, 0.28), (1.0, 0.0)]
PIVOT = 38.0  # a standing foot turns on its ball rather than twist the hip further than this (degrees)


def _sub(a, b):
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def _norm(v):
    return math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])


def _unit(v):
    n = _norm(v) or 1.0
    return [v[0] / n, v[1] / n, v[2] / n]


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _tapply(m, v):
    """m transposed times v (into a rotation's own frame)."""
    return [m[0][0] * v[0] + m[1][0] * v[1] + m[2][0] * v[2],
            m[0][1] * v[0] + m[1][1] * v[1] + m[2][1] * v[2],
            m[0][2] * v[0] + m[1][2] * v[1] + m[2][2] * v[2]]


def _transpose(m):
    return [[m[j][i] for j in range(3)] for i in range(3)]


def _wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def _euler(m, name):
    """Pose angles [x, y, z] of a joint whose local rotation is the matrix m (rig.local_rotation inverted). Every
    rotation has two angle sets (bend b, or 180 - b with twist and spread turned half round); the one with the least
    twist and spread is the natural one (a thigh raised past horizontal is a deep bend, not a bend plus a half turn)."""
    sx, sy, sz = rig._signs(name)
    b = math.asin(_clamp(-m[1][2], -1.0, 1.0))
    a = math.atan2(m[0][2], m[2][2])
    c = math.atan2(m[1][0], m[1][1])
    b2, a2, c2 = (math.pi - b if b > 0 else -math.pi - b), _wrap(a + math.pi), _wrap(c + math.pi)
    if abs(a2) + abs(c2) < abs(a) + abs(c):
        b, a, c = b2, a2, c2
    return [math.degrees(b) / sx, math.degrees(a) / sy, math.degrees(c) / sz]


def leg_lengths(body) -> tuple:
    w = rig.solve(rig.blank_pose(), body)
    return _norm(_sub(w["l_knee"]["pos"], w["l_hip"]["pos"])), _norm(_sub(w["l_ankle"]["pos"], w["l_knee"]["pos"]))


def reach_length(l1, l2, knee):
    """Hip-to-ankle distance with the knee bent `knee` degrees."""
    return math.sqrt(max(0.0, l1 * l1 + l2 * l2 + 2 * l1 * l2 * math.cos(math.radians(knee))))


def solve_leg(world, side, target, heading, foot_rot, l1, l2, ankle=None):
    """Hip, knee and ankle angles that put the `side` ankle at `target` (world) with the knee over the toes (pointing
    along the horizontal `heading`, degrees about the vertical) and the foot turned to the world rotation `foot_rot`.
    world: rig.solve of the pose (only the pelvis and hip are read). An unreachable target straightens the leg toward
    it."""
    rp, hip = world["pelvis"]["rot"], world[f"{side}_hip"]["pos"]
    v = _tapply(rp, _sub(target, hip))                       # the leg in the pelvis frame
    d = _clamp(_norm(v), abs(l1 - l2) + 1e-4, l1 + l2 - 1e-6)
    k = math.acos(_clamp((d * d - l1 * l1 - l2 * l2) / (2 * l1 * l2), -1.0, 1.0))
    u = [0.0, -(l1 + l2 * math.cos(k)), -l2 * math.sin(k)]   # the leg in the thigh frame (knee bends the shin back)
    e1 = _unit(u)
    e2 = _unit(_sub([0.0, 0.0, 1.0], [c * e1[2] for c in e1]))
    e3 = _cross(e1, e2)
    g1 = _unit(v)
    h = math.radians(heading)
    # The knee turns about the foot's own left-right axis: it points forward when the leg hangs down and down when the
    # heel is kicked up behind, whatever the leg's direction.
    left = _tapply(rp, [math.cos(h), 0.0, -math.sin(h)])
    g2 = _cross(g1, left)
    if _norm(g2) < 1e-6:  # a leg pointing straight out sideways: keep the knee forward
        g2 = _tapply(rp, [math.sin(h), 0.0, math.cos(h)])
    g2 = _unit(_sub(g2, [c * _dot(g2, g1) for c in g1]))
    g3 = _cross(g1, g2)
    hip_m = [[g1[i] * e1[j] + g2[i] * e2[j] + g3[i] * e3[j] for j in range(3)] for i in range(3)]
    hip_a = _euler(hip_m, f"{side}_hip")
    knee_a = [math.degrees(k), 0.0, 0.0]
    if ankle is None:
        knee_world = rig._mul(rig._mul(rp, rig.local_rotation(f"{side}_hip", hip_a)),
                              rig.local_rotation(f"{side}_knee", knee_a))
        ankle = _euler(rig._mul(_transpose(knee_world), foot_rot), f"{side}_ankle")
    return {f"{side}_hip": hip_a, f"{side}_knee": knee_a, f"{side}_ankle": rig.limit(f"{side}_ankle", ankle)}


def foot_rot(heading, toe_up):
    """World rotation of a foot pointing along `heading` (degrees about the vertical) with its toes `toe_up` degrees
    above level (negative: the heel raised)."""
    return rig._mul(rig.rot_y(heading), rig.rot_x(-toe_up))


def ankle_at(sole, pivot_world, pivot, heading, toe_up):
    """Ankle position for a foot turned (heading, toe_up) resting on the sole point `pivot` ("heel", "ball", "tip")
    placed at pivot_world."""
    z = {"heel": -sole["heel"], "ball": sole["ball"], "tip": sole["tip"]}[pivot]
    off = rig._apply(foot_rot(heading, toe_up), [0.0, -sole["depth"], z])
    return [pivot_world[i] - off[i] for i in range(3)]


def sole_point(sole, ankle, heading, toe_up, pivot):
    z = {"heel": -sole["heel"], "ball": sole["ball"], "tip": sole["tip"]}[pivot]
    off = rig._apply(foot_rot(heading, toe_up), [0.0, -sole["depth"], z])
    return [ankle[i] + off[i] for i in range(3)]


class FloorPath:
    """A walk's route along the floor through [x, z] points: corners rounded (Chaikin), measured by distance, with the
    heading (degrees, continuous: never jumping by 360) and its rate of turn at any distance."""

    def __init__(self, points, radius=0.8):
        pts = [[float(p[0]), float(p[1])] for p in points]
        pts = [q for i, q in enumerate(pts) if i == 0 or math.dist(q, pts[i - 1]) > 1e-6] or [pts[0]]
        out = [pts[0]]
        for i in range(1, len(pts) - 1):  # each corner becomes an arc of `radius` (smaller only where segments are short)
            a, b, c = pts[i - 1], pts[i], pts[i + 1]
            u1 = [(b[0] - a[0]) / math.dist(a, b), (b[1] - a[1]) / math.dist(a, b)]
            u2 = [(c[0] - b[0]) / math.dist(b, c), (c[1] - b[1]) / math.dist(b, c)]
            th = math.acos(_clamp(u1[0] * u2[0] + u1[1] * u2[1], -1.0, 1.0))
            if th < 1e-3:
                out.append(b)
                continue
            t = min(radius * math.tan(th / 2), 0.5 * math.dist(a, b), 0.5 * math.dist(b, c))
            p1, p2 = [b[0] - u1[0] * t, b[1] - u1[1] * t], [b[0] + u2[0] * t, b[1] + u2[1] * t]
            k = max(4, math.ceil(math.degrees(th) / 4))
            for j in range(k + 1):  # a quadratic Bezier through the corner: tangent to both sides, round enough
                u = j / k
                out.append([(1 - u) ** 2 * p1[0] + 2 * u * (1 - u) * b[0] + u * u * p2[0],
                            (1 - u) ** 2 * p1[1] + 2 * u * (1 - u) * b[1] + u * u * p2[1]])
        out.append(pts[-1])
        self.pts = pts = [q for i, q in enumerate(out) if i == 0 or math.dist(q, out[i - 1]) > 1e-6]
        self.s = [0.0]
        for a, b in zip(pts, pts[1:]):
            self.s.append(self.s[-1] + math.dist(a, b))
        self.length = self.s[-1]
        yaws, prev = [], None
        for i in range(len(pts)):
            a, b = pts[max(0, i - 1)], pts[min(len(pts) - 1, i + 1)]
            y = math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) if math.dist(a, b) > 1e-9 else (prev or 0.0)
            if prev is not None:
                y = prev + (y - prev + 180.0) % 360.0 - 180.0
            yaws.append(y)
            prev = y
        self.yaws = yaws

    def _at(self, s):
        s = _clamp(s, 0.0, self.length)
        if len(self.pts) == 1 or self.length <= 0:
            return 0, 0.0
        lo, hi = 0, len(self.s) - 1
        while hi - lo > 1:
            m = (lo + hi) // 2
            if self.s[m] <= s:
                lo = m
            else:
                hi = m
        return lo, (s - self.s[lo]) / max(1e-12, self.s[lo + 1] - self.s[lo])

    def point(self, s):
        i, u = self._at(s)
        if len(self.pts) == 1:
            return list(self.pts[0])
        a, b = self.pts[i], self.pts[i + 1]
        return [a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u]

    def yaw(self, s):
        i, u = self._at(s)
        if len(self.pts) == 1:
            return self.yaws[0]
        return self.yaws[i] + (self.yaws[i + 1] - self.yaws[i]) * u

    def fwd(self, s):
        y = math.radians(self.yaw(s))
        return math.sin(y), math.cos(y)

    def left(self, s):
        ux, uz = self.fwd(s)
        return uz, -ux

    def turn(self, s, ds=0.25):
        """Rate of turn (radians per meter; positive: turning to the walker's left)."""
        a, b = max(0.0, s - ds), min(self.length, s + ds)
        return math.radians(self.yaw(b) - self.yaw(a)) / max(1e-6, b - a)


def _extra_frames(start, end, a, b, body, run, stride, fps, via, style, guess) -> int:
    """The least number of frames to add to start..end so that the plan has nothing to say about its speed (a walk that is
    not too fast to be a walk, a run that is not too fast to run), found with the planner itself: its own estimate (`guess`)
    is right for ordinary legs and short for short ones (a penguin's)."""
    def fine(extra):
        q = plan(start, end + extra, a, b, body, run, stride, fps, via, style, _probe=True)
        return not q.get("became_run") and not q.get("more_frames")

    lo, hi = 0, max(1, int(guess))
    while not fine(hi):
        lo, hi = hi, hi * 2
        if hi > 4000:
            return max(1, int(guess))
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if fine(mid):
            hi = mid
        else:
            lo = mid
    return hi


def plan(start, end, a, b, body=None, run=False, stride=None, fps=24.0, via=(), style="normal", turn=0.0,
         yaw0=None, _probe=False) -> dict:
    """The footsteps and timing of a walk (or run) from floor point a=[x, z] at frame `start` to b at `end`. A walk that
    is too fast for these legs becomes a run (`became_run`; `walk_more_frames` is how many more frames keep it a walk),
    a run that is too fast for them may skate (`more_frames` fix it); both say so in `note`. _probe: only whether it does."""
    body = body or {}
    if style not in STYLES:
        raise ValueError(f"walk style is one of {', '.join(STYLES)}")
    sole0, (k1, k2) = rig.foot_sole(body), leg_lengths(body)
    if style == "normal" and not run and sole0["heel"] + sole0["tip"] > 0.9 * (k1 + k2):
        style = "waddle"  # feet longer than the legs: no heel-to-toe roll, a rocking waddle
    g = styled("run" if run else "walk", style)
    shape = rig.body_shape(body)
    h = shape["h"]
    rest = rig.solve(rig.blank_pose(), body)
    leg = rest["l_hip"]["pos"][1]
    T = float(end - start)
    if T < 4:
        raise ValueError("a walk needs at least 4 frames")
    shape = rig.body_shape(body)
    route = FloorPath([a, *via, b], radius=(0.75 if run else 0.5) * shape["h"] * rig.leg_scale(body))
    D = route.length
    yaw = route.yaw(0.0) if D > 1e-6 else 0.0
    swing = 2.0 - g["stance"]
    extra = g["start"] + swing + 1.0 + g["stop"]   # steps beyond the regular ones: start, first swing, closing, settle
    l1, l2 = leg_lengths(body)
    if D < 0.05 * h:  # turning on the spot: a step for every 55 degrees or so, alternating feet, opening into the turn
        n = max(2, math.ceil(abs(turn) / 55.0)) if abs(turn) > 1.0 else 1
        span = T / (n - 1 + extra)
        first = 0 if turn >= 0 else 1                 # turning left: the left foot opens first
        td = [start + g["start"] * span + swing * span + i * span for i in range(n)]
        td.append(td[-1] + span)
        to = [start + g["start"] * span] + [td[k - 1] + (g["stance"] - 1.0) * span if k < n else td[k - 1] + 0.15 * span
                                            for k in range(1, n + 1)]
        return {"gait": "walk", "g": g, "start": float(start), "end": float(end), "a": list(a), "b": list(a), "via": [],
                "route": FloorPath([a, a]), "D": 0.0, "yaw": float(yaw0 or 0.0), "steps": n, "span": span, "td": td,
                "to": to, "fps": fps, "stance": g["stance"], "mid": g["mid"], "note": "", "style": style,
                "turn": float(turn), "yaw0": float(yaw0 or 0.0), "first": first}
    lo_step, hi_step = ((0.6, 2.4) if run else (0.25, 1.0))
    best = None
    for n in range(1, 400):
        span = T / (n - 1 + extra)
        L = D / max(0.5, n - 0.3)
        v = L / max(1e-6, span / fps)
        want = stride or g.get("step", 1.0) * (0.5 * 2.3 * leg * (v * v / (G * leg)) ** 0.3 if v > 1e-3 else 0.5 * (l1 + l2))
        want = want if stride else _clamp(want, lo_step * (l1 + l2), hi_step * (l1 + l2))
        err = abs(math.log(max(1e-6, L) / want)) if D > 1e-3 else n
        if best is None or err < best[0]:
            best = (err, n, span)
        if L < 0.5 * want and n > 1:
            break
    _e, n, span = best
    L = D / max(0.5, n - 0.3)
    v = L / max(1e-6, span / fps)
    froude = v * v / (G * leg)
    note = ""
    pendulum = math.sqrt(0.88 / max(0.05, leg))  # short legs swing faster (cadence scales like a pendulum's)
    over = max(math.sqrt(froude / 0.6), L / (1.1 * (l1 + l2)), fps / span / (3.6 * pendulum))
    if not run and over > 1.0 and D > 0.3 * h:
        # Too fast to walk on these legs (people change to a run near Froude 0.5): run instead, and say so.
        if _probe:
            return {"gait": "run", "became_run": True}
        p = plan(start, end, a, b, body, True, stride, fps, via, "normal")
        more = _extra_frames(start, end, a, b, body, False, stride, fps, via, style, max(1, math.ceil(T * (over - 1))))
        p["note"] = (f"{v:.1f} m/s is too fast to walk on these legs, so this is a run; give it "
                     f"{more} more frames to keep it a walk.") + (" " + p["note"] if p.get("note") else "")
        p["became_run"], p["walk_more_frames"] = True, more      # (for the interface: it offers the longer time)
        return p
    over = max(fps / span / (5.2 * pendulum), L / (2.6 * (l1 + l2)))
    more = 0
    if run and over > 1.0:
        more = max(1, math.ceil(T * (over - 1)))
        if _probe:
            return {"gait": "run", "more_frames": more}
        more = _extra_frames(start, end, a, b, body, True, stride, fps, via, style, more)
        note = (f"{v:.1f} m/s is faster than these legs can run; the feet may skate. Give it "
                f"{more} more frames to fix it.")
    if _probe:
        return {"gait": "run" if run else "walk"}
    stance, mid = g["stance"], g["mid"]
    if run:  # the foot is down while the body travels from just behind it to its reach behind: shorter when faster
        legs = h * rig.leg_scale(body)
        for _ in range(2):
            L = D / max(0.5, n - 0.3)
            stance = _clamp((g["ahead"] + g["behind"]) * legs / max(1e-6, L), 0.45, 0.85)
            mid = _clamp(g["ahead"] * legs / max(1e-6, L), 0.05, stance / 2)
            swing = 2.0 - stance
            span = T / (n - 1 + g["start"] + swing + 1.0 + g["stop"])
    to1 = start + g["start"] * span
    td = [to1 + swing * span + i * span for i in range(n)]
    td.append(td[-1] + 1.0 * span)                     # the closing step brings the other foot alongside
    to = [to1]
    for k in range(1, n + 1):
        to.append(td[k - 1] + (stance - 1.0) * span if k < n else td[k - 1] + 0.15 * span)
    if run and n > 1:
        to[1] = max(to[1], td[0] + 0.05 * span)        # the first step from standing has no flight
    return {"gait": "run" if run else "walk", "g": g, "start": float(start), "end": float(end), "a": list(a),
            "b": list(b), "via": [list(v) for v in via], "route": route, "D": D, "yaw": yaw, "steps": n, "span": span, "td": td, "to": to, "fps": fps,
            "stance": stance, "mid": mid, "note": note, "style": style, "more_frames": more}


class _Walk:
    """Evaluates a plan: root, upper body and legs at any frame."""

    def __init__(self, p, body, pitch0, light=False):
        self.p, self.g, self.body, self.pitch0 = p, p["g"], body or {}, pitch0
        shape = rig.body_shape(self.body)
        self.h = shape["h"]
        self.sole = rig.foot_sole(self.body)
        self.l1, self.l2 = leg_lengths(self.body)
        self.reach = reach_length(self.l1, self.l2, 1.0)
        self.legs = rig.leg_scale(self.body)
        self._lifts = {}
        rest = rig.solve(rig.blank_pose(), self.body)
        self.stand_w = abs(rest["l_hip"]["pos"][0])
        self.route = p["route"]
        self._speed()
        self._footsteps()
        if light:   # the footsteps and when they land, nothing more: enough for describe(), milliseconds instead of a second
            return
        self._heights()
        self._lift_by_reach()

    # -- travel along the path ---------------------------------------------------------------------------------------
    def _speed(self):
        p, g = self.p, self.g
        td = p["td"]
        up_end = td[1] if p["gait"] == "run" and len(td) > 2 else td[0]
        down0 = max(up_end, td[-2] - g["brake"] * p["span"])
        stop = td[-1]
        self.t0, self.t_stop = p["start"], stop
        n = 600
        ts = [p["start"] + (stop - p["start"]) * i / n for i in range(n + 1)]

        def r(t):
            return min(_smooth((t - p["start"]) / max(1e-6, up_end - p["start"])),
                       1.0 - _smooth((t - down0) / max(1e-6, stop - down0)))

        acc, s = [0.0], 0.0
        for i in range(1, n + 1):
            s += (r(ts[i - 1]) + r(ts[i])) / 2 * (ts[i] - ts[i - 1])
            acc.append(s)
        k = p["D"] / s if s > 0 else 0.0
        self._ts, self._s = ts, [x * k for x in acc]
        self._vmax = k                                    # meters per frame at full speed
        self._r = r

    def along(self, t):
        ts, s = self._ts, self._s
        if t <= ts[0]:
            return 0.0
        if t >= ts[-1]:
            return s[-1]
        i = min(len(ts) - 2, int((t - ts[0]) / (ts[-1] - ts[0]) * (len(ts) - 1)))
        u = (t - ts[i]) / max(1e-9, ts[i + 1] - ts[i])
        return s[i] + (s[i + 1] - s[i]) * u

    def accel(self, t):
        e = 0.5
        return (self.along(t + e) - 2 * self.along(t) + self.along(t - e)) / (e * e)

    def heading(self, t):
        """The way the body faces at t (degrees): along the route, or turning on the spot."""
        p = self.p
        if "turn" not in p:
            return self.route.yaw(self.along(t))
        u = (t - p["to"][0]) / max(1e-6, p["td"][-1] - p["to"][0])
        return p["yaw0"] + p["turn"] * _smooth(u)

    def floor(self, along, lateral, y=0.0, yaw=None):
        c = self.route.point(along)
        if yaw is None:
            lx, lz = self.route.left(along)
        else:
            lx, lz = math.cos(math.radians(yaw)), -math.sin(math.radians(yaw))
        return [c[0] + lx * lateral, y, c[1] + lz * lateral]

    def ahead_of(self, t, p, hip):
        """How far point p is in front of the hip along the way of travel at t (meters)."""
        y = math.radians(self.heading(t))
        return (p[0] - hip[0]) * math.sin(y) + (p[2] - hip[2]) * math.cos(y)

    # -- strength of the gait (0 standing .. 1 full stride) and the step phase ------------------------------------------
    def strength(self, t, fast=False):
        p = self.p
        td, span = p["td"], p["span"]
        if fast:  # weight shift and hip drop: full by the first toe-off, gone when the closing foot lands
            up = _smooth((t - p["start"]) / max(1e-6, p["to"][0] - p["start"]))
            down = 1.0 - _smooth((t - (td[-2] + 0.3 * span)) / max(1e-6, td[-1] - td[-2] - 0.3 * span))
        else:
            up = _smooth((t - p["start"]) / max(1e-6, td[0] + 0.5 * span - p["start"]))
            down = 1.0 - _smooth((t - (td[-2] - 0.5 * span)) / max(1e-6, td[-1] - td[-2] + 0.5 * span))
        return max(0.0, min(up, down))

    def phase(self, t):
        """Steps since the first landing (0 at each left landing, 1 at each right one, ...), continuous."""
        td, span = self.p["td"], self.p["span"]
        if t <= td[0]:
            return (t - td[0]) / span
        for k in range(len(td) - 1):
            if t <= td[k + 1]:
                return k + (t - td[k]) / (td[k + 1] - td[k])
        return len(td) - 1 + (t - td[-1]) / span

    # -- footsteps ---------------------------------------------------------------------------------------------------
    def _footsteps(self):
        p, g, h = self.p, self.g, self.h
        n, span = p["steps"], p["span"]
        self.steps = {"l": [], "r": []}  # per leg: [land frame, lift frame, along, lateral, heading, lateral's yaw]
        y0 = self.heading(p["start"])
        for sd, sign in (("l", 1), ("r", -1)):
            self.steps[sd].append([-1e9, None, 0.0, sign * self.stand_w, y0, y0])
        for k in range(n + 1):
            sd = "l" if (k + p.get("first", 0)) % 2 == 0 else "r"
            sign = 1 if sd == "l" else -1
            if k < n - 1:
                al = self.along(p["td"][k] + self.p["mid"] * span)
            else:
                al = p["D"]
            st = self.strength(p["td"][k])
            lat = sign * (self.stand_w + (g["width"] * h - self.stand_w) * st) if k < n and not g.get("hips_width") \
                else sign * self.stand_w  # a waddle keeps each foot under its hip and rocks the body over it
            base = self.heading(p["td"][k] + self.p["mid"] * span) if "turn" in p else self.route.yaw(al)
            if "turn" in p and k >= n - 1:
                base = self.heading(p["end"])
            head = base + sign * g["out_toe"] * st
            self.steps[sd][-1][1] = p["to"][k]
            self.steps[sd].append([p["td"][k], None, al, lat, head, base])
        for sd in ("l", "r"):
            self.steps[sd][-1][1] = 1e9

    def _lift_by_reach(self):
        """A foot leaves the floor once the body has travelled past where the leg can still reach it, even on its toes
        (a walk too fast for short legs turns into a scurry rather than dragging the feet); a run's foot leaves once the
        body is its reach `behind` past it. The plan's timing assumes full speed; starts and stops differ."""
        g, span = self.g, self.p["span"]
        behind = g.get("behind", 9.9) * self.h * self.legs
        for sd in ("l", "r"):
            for i, st in enumerate(self.steps[sd]):
                land, lift, al = st[0], st[1], st[2]
                if lift > 1e8:
                    continue
                t0 = max(self.p["start"], land)
                cut = lift
                if self.along(lift) - al > behind:
                    lo, hi = t0, lift
                    for _ in range(30):
                        mid = (lo + hi) / 2
                        if self.along(mid) - al > behind:
                            hi = mid
                        else:
                            lo = mid
                    cut = hi
                t = t0
                while t < cut:  # can the leg still reach this foot, rolled up onto its toes?
                    hip = self.world(t)[f"{sd}_hip"]["pos"]
                    flat = self.floor(al, st[3], self.sole["depth"], yaw=st[5])
                    tip = sole_point(self.sole, flat, st[4], 0.0, "tip")
                    if _norm(_sub(ankle_at(self.sole, tip, "tip", st[4], -70.0), hip)) > self.reach:
                        cut = t
                        break
                    t += 0.25
                floor_t = t0 + 0.3 * self.p["stance"] * span
                if self.p["gait"] == "walk":  # a walk keeps this foot down until the other one has landed
                    floor_t = max(floor_t, min((x for x in self.p["td"] if x > t0 + 1e-6), default=t0) + 0.05 * span)
                st[1] = min(lift, max(cut, floor_t))

    def foot(self, sd, t):
        """("stance", step index) or ("swing", index of the step it left, progress 0..1) of a leg at frame t."""
        steps = self.steps[sd]
        for i, (land, lift, *_rest) in enumerate(steps):
            if land <= t < lift:
                return "stance", i, 0.0
            if i + 1 < len(steps) and lift <= t < steps[i + 1][0]:
                return "swing", i, (t - lift) / max(1e-6, steps[i + 1][0] - lift)
        return "stance", len(steps) - 1, 0.0

    def stance_foot(self, sd, i, t):
        """(pivot, pivot point, heading, toes up) of a standing foot at frame t: the heel rocker just after landing
        (toes coming down onto the floor), flat, and the heel rising over the ball of the foot before it lifts."""
        g, span = self.g, self.p["span"]
        land, lift, al, lat, head, ly = self.steps[sd][i]
        flat = self.floor(al, lat, self.sole["depth"], yaw=ly)
        rocker = 0.17 * self.p["stance"] * span
        closing = land == self.p["td"][-1]
        if land > -1e8 and not closing and t - land < rocker:
            toe = g["strike"] * (1.0 - _smooth((t - land) / rocker))
            return "heel", sole_point(self.sole, flat, head, 0.0, "heel"), head, toe
        return "flat", flat, head, 0.0

    def knee_target(self, sd, i, t):
        """The standing knee's bend late in the stance: nearly straight until the heel starts to rise, then bending
        smoothly to `push_knee` as the foot leaves the floor (pre-swing); the heel rises as far as that takes."""
        g, span = self.g, self.p["span"]
        land, lift = self.steps[sd][i][0], self.steps[sd][i][1]
        if lift > 1e8:
            return 1.0
        peel = (1.0 - g["heel_off"]) * self.p["stance"] * span
        u = _clamp(1.0 - (lift - t) / peel, 0.0, 1.0)
        k = g["push_knee"] * (0.6 if land < -1e8 else 1.0)
        return 1.0 + (k - 1.0) * _smooth(u) ** 1.3

    def stance_target(self, sd, i, t, hip=None):
        """Ankle, heading, toes up and pivot of a standing foot at t. Behind the body (hip given), the heel rises over
        the toes as far as the knee's bend late in the stance (knee_target) and the leg's reach require. In a tight
        turn the foot pivots on its ball so the hip never twists past PIVOT degrees."""
        pivot, at, head, toe = self.stance_foot(sd, i, t)
        ank = at if pivot == "flat" else ankle_at(self.sole, at, pivot, head, toe)
        body_yaw = self.heading(t)
        off = (head - body_yaw + 180.0) % 360.0 - 180.0
        if abs(off) > PIVOT:
            ball = sole_point(self.sole, ank, head, toe, "ball")
            head = body_yaw + math.copysign(PIVOT, off)
            ank = ankle_at(self.sole, ball, "ball", head, toe)
            if pivot == "flat":
                at = ank
        if hip is None or pivot != "flat":
            return ank, head, toe, pivot
        ahead = self.ahead_of(t, ank, hip)
        L = reach_length(self.l1, self.l2, self.knee_target(sd, i, t))
        if ahead > 0 or _norm(_sub(ank, hip)) <= L:
            return ank, head, toe, pivot      # under or ahead of the body: flat (a leading foot keeps the body low, y)
        tip = sole_point(self.sole, ank, head, 0.0, "tip")
        lo, hi = -80.0, 0.0
        for _ in range(26):
            mid = (lo + hi) / 2
            if _norm(_sub(ankle_at(self.sole, tip, "tip", head, mid), hip)) > L:
                hi = mid
            else:
                lo = mid
        return ankle_at(self.sole, tip, "tip", head, lo), head, lo, "tip"

    def _lift_target(self, sd, i):
        """Where the foot is as it leaves the floor (the end of stance i), cached."""
        key = (sd, i)
        if key not in self._lifts:
            t = self.steps[sd][i][1]
            world = self.world(t)
            self._lifts[key] = self.stance_target(sd, i, t, world[f"{sd}_hip"]["pos"])
        return self._lifts[key]

    def _ends(self, sd, i):
        """The leg as it leaves the floor and as it lands again (swing i): ankle positions, headings and joint angles,
        cached."""
        key = ("ends", sd, i)
        if key not in self._lifts:
            a0, h0, toe0, _p = self._lift_target(sd, i)
            lift = self.steps[sd][i][1]
            leg0 = solve_leg(self.world(lift), sd, a0, h0, foot_rot(h0, toe0), self.l1, self.l2)
            land = self.steps[sd][i + 1][0]
            a1, h1, toe1, _p = self.stance_target(sd, i + 1, land + 1e-6)
            leg1 = solve_leg(self.world(land), sd, a1, h1, foot_rot(h1, toe1), self.l1, self.l2)
            self._lifts[key] = (a0, h0, leg0, a1, h1, leg1)
        return self._lifts[key]

    def swing_leg(self, sd, i, u, world):
        """Joint angles of a swinging leg. The thigh swings through and the knee folds to its peak and opens again on
        gait curves (from the push-off angles to the landing ones, so nothing jumps); over the last part of the swing
        the leg is blended into an exact solve onto the next footstep, so the heel lands where it was planned. The
        ankle's own bend blends from push-off to landing; the toes are kept clear of the floor."""
        g = self.g
        a0, h0, leg0, a1, h1, leg1 = self._ends(sd, i)
        hp, kn, an = f"{sd}_hip", f"{sd}_knee", f"{sd}_ankle"
        k0, k1, x0, x1 = leg0[kn][0], leg1[kn][0], leg0[hp][0], leg1[hp][0]
        nxt = self.steps[sd][i + 1]
        closing = nxt[0] == self.p["td"][-1]
        st = 0.5 + 0.5 * self.strength(nxt[0])
        peak = max(k0 + 8.0, k1 + 8.0, g["swing_knee"] * st * (0.6 if closing else 1.0))
        knee = _pchip([(0.0, k0), (g["knee_peak_at"], peak), (0.75, max(k1, 0.35 * peak)), (1.0, k1)], u)
        reach = max(x1 + g["hip_reach"] * st, x1)
        hipx = _pchip([(0.0, x0), (0.45, (x0 + reach) / 2 + 4.0), (0.82, reach), (1.0, x1)], u)
        s = _smooth(u)
        hip = [hipx, leg0[hp][1] + (leg1[hp][1] - leg0[hp][1]) * s, leg0[hp][2] + (leg1[hp][2] - leg0[hp][2]) * s]
        e = 1.0 - (1.0 - u) ** 2
        ankle = [leg0[an][k] + (leg1[an][k] - leg0[an][k]) * e for k in range(3)]
        out = {hp: hip, kn: [knee, 0.0, 0.0], an: ankle}
        w = _smooth((u - 0.55) / 0.45)
        if w > 0:  # land exactly: blend into the leg solved onto the path to the footstep
            r = _clamp((u - 0.06) / 0.94, 0.0, 1.0)
            sp = _smooth(r)
            pos = [a0[k] + (a1[k] - a0[k]) * sp for k in range(3)]
            lift_h = g["lift"] * self.h * (0.6 if closing else 1.0) * st
            pos[1] = a0[1] + (a1[1] - a0[1]) * sp + lift_h * _pchip(SWING_LIFT, u)
            ik = solve_leg(world, sd, pos, h0 + (h1 - h0) * sp, None, self.l1, self.l2, ankle=ankle)
            out[hp] = [a + (b - a) * w for a, b in zip(out[hp], ik[hp])]
            out[kn] = [out[kn][0] + (ik[kn][0] - out[kn][0]) * w, 0.0, 0.0]
        clear = 0.012 * self.h * min(1.0, 6 * u, 6 * (1 - u))
        for _ in range(12):  # toes catching the floor: fold the knee a little more
            wd = rig.solve({"root": world["_root"], "joints": {**world["_joints"], **out}}, self.body)
            if min(c[1] for c in rig.sole_corners(wd, sd, self.sole)) >= clear - 1e-4:
                break
            out[kn] = [out[kn][0] + 3.0, 0.0, 0.0]
            out[hp] = [out[hp][0] + 1.5, out[hp][1], out[hp][2]]
            out[an] = rig.limit(an, [out[an][0] - 4.0, out[an][1], out[an][2]])   # and lift the toes
        return out

    # -- the pelvis's height -------------------------------------------------------------------------------------------
    def _hip0(self, t, sd):
        w = rig.solve({"root": self.root(t, 0.0), "joints": self.upper(t)}, self.body)
        return w[f"{sd}_hip"]["pos"]

    def _top(self, t, sd, ankle, knee):
        """Highest root height at which the `sd` leg reaches `ankle` with the knee bent `knee` degrees."""
        hip = self._hip0(t, sd)
        L = reach_length(self.l1, self.l2, knee)
        dxz = (hip[0] - ankle[0]) ** 2 + (hip[2] - ankle[2]) ** 2
        return ankle[1] + math.sqrt(max(0.0, L * L - dxz)) - hip[1]

    def _heights(self):
        p, g, h = self.p, self.g, self.h
        td, span, n = p["td"], p["span"], p["steps"]
        self.td_top = []
        for k in range(n + 1):
            sd = "l" if (k + p.get("first", 0)) % 2 == 0 else "r"
            i = next(j for j, s in enumerate(self.steps[sd]) if s[0] == td[k])
            ank, *_r = self.stance_target(sd, i, td[k] + 1e-6)
            self.td_top.append(self._top(td[k], sd, ank, g["knee_strike"]))
        if p["gait"] == "walk":
            knots = [(p["start"], 0.0), (p["to"][0], -0.004 * h)]
            for k in range(n):
                sd = "l" if (k + p.get("first", 0)) % 2 == 0 else "r"
                i = next(j for j, s in enumerate(self.steps[sd]) if s[0] == td[k])
                knots.append((td[k], self.td_top[k] - 0.0015 * h))     # the heel lands on a nearly straight knee
                knots.append((td[k] + 0.15 * span, self.td_top[k] - g["load"] * h))   # and the knee takes the weight
                if k < n - 1:
                    tm = td[k] + self.p["mid"] * span
                    flat = self.floor(self.steps[sd][i][2], self.steps[sd][i][3], self.sole["depth"],
                                      yaw=self.steps[sd][i][5])
                    knots.append((tm, min(0.0, self._top(tm, sd, flat, g["knee_mid"]))))
            knots += [(td[-1], min(-0.004 * h, self.td_top[-1])), (p["end"], 0.0)]
            self.knots = sorted(knots)
        else:
            stance_s, flight_s = self.p["stance"] * span / p["fps"], (1.0 - self.p["stance"]) * span / p["fps"]
            self.compress = G * flight_s * stance_s / (2 * math.pi)
            self.rise = G * flight_s * flight_s / 8.0
            self.knots = [(p["start"], 0.0), (p["to"][0], -0.03 * h), (td[0], self.td_top[0])]
            self.end_knots = [(td[-2] + 0.4 * self.p["stance"] * span, self.td_top[-2] - 1.5 * self.compress),
                              (td[-1], min(-0.02 * h, self.td_top[-1])), (p["end"], 0.0)]

    def y(self, t):
        """The root's height at t: the planned bob, never higher than the leading standing leg reaches."""
        y = self.height(t) - self.g.get("crouch", 0.0) * (self.l1 + self.l2) * self.strength(t)
        w0 = rig.solve({"root": self.root(t, 0.0), "joints": self.upper(t)}, self.body)
        for sd in ("l", "r"):
            mode, i, _u = self.foot(sd, t)
            if mode != "stance":
                continue
            ank, _h, _toe, pivot = self.stance_target(sd, i, t)
            hip0 = w0[f"{sd}_hip"]["pos"]
            ahead = self.ahead_of(t, ank, hip0)
            if ahead > -0.02 * self.h:
                L = self.reach
                dxz = (hip0[0] - ank[0]) ** 2 + (hip0[2] - ank[2]) ** 2
                y = min(y, ank[1] + math.sqrt(max(0.0, L * L - dxz)) - hip0[1])
        return y

    def world(self, t):
        return rig.solve({"root": self.root(t, self.y(t)), "joints": self.upper(t)}, self.body)

    def height(self, t):
        p, g = self.p, self.g
        if p["gait"] == "walk":
            return _pchip(self.knots, t)
        td, span = p["td"], p["span"]
        if t <= td[0]:
            return _cosine(self.knots, t)
        if t >= td[-2]:
            k = len(td) - 2
            stance_end = td[k] + 0.4 * self.p["stance"] * span
            if t <= stance_end:
                u = (t - td[k]) / max(1e-6, stance_end - td[k])
                return self.td_top[k] - 1.5 * self.compress * math.sin(math.pi / 2 * u)
            return _cosine(self.end_knots, t)
        k = max(i for i in range(len(td) - 1) if td[i] <= t)
        to = td[k] + self.p["stance"] * span
        if t <= to:
            return self.td_top[k] - self.compress * math.sin(math.pi * (t - td[k]) / (to - td[k]))
        u = (t - to) / max(1e-6, td[k + 1] - to)
        nxt = self.td_top[k + 1]
        return self.td_top[k] + (nxt - self.td_top[k]) * u + 4 * self.rise * u * (1 - u)

    # -- the body ------------------------------------------------------------------------------------------------------
    def root(self, t, y):
        g = self.g
        ph = self.phase(t)
        amp = g["hips_sway"] * self.stand_w if g.get("hips_sway") else g["sway"] * self.h
        sway = amp * self.strength(t, fast=True) * math.sin(math.pi * ph)
        if self.p.get("first"):
            sway = -sway   # the right foot opened the turn: the first weight shift is onto the left
        x = self.floor(self.along(t), sway, yaw=self.heading(t))
        al = self.along(t)
        # Lean into a curve as speed and tightness ask (half of what balance needs in a walk: walkers also step wide).
        v = (self.along(t + 0.5) - self.along(t - 0.5)) * self.p["fps"]
        lean = math.degrees(math.atan(v * v * self.route.turn(al) / G)) * (1.0 if self.p["gait"] == "run" else 0.5)
        return {"pos": [x[0], y, x[2]], "yaw": self.heading(t), "pitch": self.pitch0, "roll": _clamp(lean, -20, 20)}

    def upper(self, t):
        g, p = self.g, self.p
        st, fast = self.strength(t), self.strength(t, fast=True)
        ph = self.phase(t)
        flip = -1.0 if p.get("first") else 1.0          # the right foot stepped first
        quiet = 0.4 if "turn" in p else 1.0             # turning on the spot: little arm swing or twist
        c = flip * math.cos(math.pi * ph) * st * quiet  # +1: left leg forward, -1: right leg forward
        s = flip * math.sin(math.pi * ph) * fast        # +1: standing on the left foot, -1: on the right
        ca = flip * math.cos(math.pi * (ph - g["lag"])) * st * quiet   # the arms, a little behind the legs
        span = p["span"]
        start_lean = g["lean_start"] * math.sin(math.pi * _clamp((t - p["start"]) / max(1e-6, p["td"][0] + 0.5 * span
                                                                                         - p["start"]), 0, 1))
        stop_lean = g["lean_stop"] * math.sin(math.pi * _clamp((t - p["td"][-1] + 0.4 * span)
                                                               / max(1e-6, p["end"] - p["td"][-1] + 0.4 * span), 0, 1))
        lean = g["lean"] * st + start_lean + stop_lean
        tw, ch, ls = g["twist"] * c, g["chest"] * c, g["list"] * s
        al = self.along(t)
        if "turn" in p:
            look = _clamp(self.heading(t + 0.8 * p["span"]) - self.heading(t), -40.0, 40.0)   # eyes lead the turn
        else:
            look = _clamp(self.route.yaw(al + 0.8 * self.h) - self.route.yaw(al), -40.0, 40.0)
        e0, e1 = g["elbow"]
        return {
            "pelvis": [0.0, -tw, -ls],
            "spine": [lean * 0.6, tw * 0.5, ls * 0.6 + 1.5 * s],
            "chest": [lean * 0.4, tw * 0.5 + ch, ls * 0.4],
            "neck": [-lean * 0.7 + 0.6 * g.get("head_pitch", 0.0) * st, -ch * 0.8 + 0.6 * look, -1.5 * s * 0.7],
            "head": [-lean * 0.3 + 0.4 * g.get("head_pitch", 0.0) * st, -ch * 0.2 + 0.4 * look, -1.5 * s * 0.3],
            "l_shoulder": [g["arm_bias"] - g["arm"] * ca, 0.0, g["arm_out"]],
            "r_shoulder": [g["arm_bias"] + g["arm"] * ca, 0.0, g["arm_out"]],
            "l_elbow": [e0 * (0.5 + 0.5 * st) + e1 * (1 - ca) / 2, 0.0, 0.0],
            "r_elbow": [e0 * (0.5 + 0.5 * st) + e1 * (1 + ca) / 2, 0.0, 0.0],
        }

    def pose(self, t):
        joints = self.upper(t)
        root = self.root(t, self.y(t))
        world = rig.solve({"root": root, "joints": joints}, self.body)
        world["_root"], world["_joints"] = root, dict(joints)
        legs = {}
        for sd in ("l", "r"):
            mode, i, u = self.foot(sd, t)
            if mode == "stance":
                ank, head, toe, _p = self.stance_target(sd, i, t, world[f"{sd}_hip"]["pos"])
                legs.update(solve_leg(world, sd, ank, head, foot_rot(head, toe), self.l1, self.l2))
            else:
                legs.update(self.swing_leg(sd, i, u, world))
        joints.update(legs)
        low = rig.lowest_point({"root": root, "joints": joints}, self.body)
        if low < -0.001:  # a plan the legs cannot keep (too fast): never through the floor
            root["pos"][1] -= low
        return root, joints


def turn_keys(start, end, at, yaw0, turn, body=None, pitch0=0.0, fps=24.0, style="normal") -> list:
    """Pose keys for turning on the spot at floor point at=[x, z] from facing yaw0 by `turn` degrees (positive: to the
    left), stepping around: a step for every 55 degrees or so, feet opening into the turn, the head leading, a standing
    foot pivoting on its ball; standing at both ends."""
    p = plan(start, end, at, at, body, False, None, fps, (), style, turn=turn, yaw0=yaw0)
    w = _Walk(p, body, pitch0)
    keys = []
    for f in range(int(start), int(end) + 1):
        root, joints = w.pose(float(f))
        keys.append({"f": f, "root": {**root, "pos": [round(v, 4) for v in root["pos"]]},
                     "joints": {k: [round(x, 2) for x in v] for k, v in joints.items()},
                     "expression": "", "ease": "linear"})
    return thin(keys, body)


def gait_keys(start, end, a, b, body=None, run=False, stride=None, pitch0=0.0, fps=24.0, every=2, via=(),
              style="normal") -> list:
    """Pose keys for walking (or running) from floor point a=[x, z] at frame `start` to b=[x, z] at `end` (through the
    [x, z] points `via`, corners rounded), standing at both ends; keys on twos where contacts allow."""
    p = plan(start, end, a, b, body, run, stride, fps, via, style)
    w = _Walk(p, body, pitch0)
    gait_keys.note = p.get("note", "")
    keys = []
    for f in range(int(start), int(end) + 1):
        root, joints = w.pose(float(f))
        keys.append({"f": f, "root": {**root, "pos": [round(v, 4) for v in root["pos"]]},
                     "joints": {k: [round(x, 2) for x in v] for k, v in joints.items()},
                     "expression": "", "ease": "linear"})
    return thin(keys, body, every)


def flying_keys(start, end, a, b, body=None, run=False, stride=None, pitch0=0.0, fps=24.0, every=2, via=(), style="normal",
                moving_in=False, moving_out=False) -> list:
    """gait_keys for a walk or run that is already under way at `start` (moving_in) and/or still going at `end` (moving_out):
    a cut that catches a character mid-run. The plan gets a run-up before `start` and a run-out after `end`, straight along the
    route's first and last directions, and only frames start..end are kept, so the picture shows the cruise and not the
    start-up or the stop. The run-up and run-out are fitted (a few passes) so the character still passes `a` at `start` and
    `b` at `end`, where the staging put them."""
    if not (moving_in or moving_out):
        return gait_keys(start, end, a, b, body, run, stride, pitch0, fps, every, via, style)
    start, end = int(start), int(end)
    pts = [[float(a[0]), float(a[1])], *[[float(v[0]), float(v[1])] for v in via], [float(b[0]), float(b[1])]]

    def unit(p, q):
        dx, dz = q[0] - p[0], q[1] - p[1]
        n = math.hypot(dx, dz) or 1.0
        return dx / n, dz / n

    d0, d1 = unit(pts[0], pts[1]), unit(pts[-2], pts[-1])
    length = sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))
    speed = length / max(1e-3, (end - start) / fps)
    lead = max(8, round(0.9 * fps))                     # longer than the plan's start-up or stop
    s0, s1 = (start - lead if moving_in else start), (end + lead if moving_out else end)
    ext0 = speed * lead / fps if moving_in else 0.0     # metres of run-up before a, of run-out after b
    ext1 = speed * lead / fps if moving_out else 0.0
    keys = None
    for _ in range(8):
        a2 = [pts[0][0] - d0[0] * ext0, pts[0][1] - d0[1] * ext0]
        b2 = [pts[-1][0] + d1[0] * ext1, pts[-1][1] + d1[1] * ext1]
        through = ([pts[0]] if moving_in else []) + pts[1:-1] + ([pts[-1]] if moving_out else [])
        keys = gait_keys(s0, s1, a2, b2, body, run, stride, pitch0, fps, 1, through, style)
        at = {k["f"]: k["root"]["pos"] for k in keys}
        miss0 = miss1 = 0.0
        if moving_in:   # the run-up is what the character covers before `start`: then `start` finds them at a
            p = at[start]
            covered = (p[0] - a2[0]) * d0[0] + (p[2] - a2[1]) * d0[1]
            miss0, ext0 = covered - ext0, max(0.0, covered)
        if moving_out:  # the run-out is what they cover after `end`: then `end` finds them at b
            p = at[end]
            left = (b2[0] - p[0]) * d1[0] + (b2[1] - p[2]) * d1[1]
            miss1, ext1 = left - ext1, max(0.0, left)
        if abs(miss0) < 0.02 and abs(miss1) < 0.02:
            break
    kept = [k for k in keys if start <= k["f"] <= end]
    return thin(kept, body, every)


# How fast people go, as the Froude number v^2 / (g leg) the plan itself judges a walk by (leg: the hip's height): a walk
# becomes a run at about 0.6. The interface offers these four; a pace chooses how long a route takes (pace_frames).
PACES = {
    "stroll": {"froude": 0.10, "run": False},
    "walk": {"froude": 0.20, "run": False},
    "brisk": {"froude": 0.36, "run": False},
    "run": {"froude": 1.20, "run": True},
}


def pace_speed(pace, body=None) -> float:
    """The cruising speed (m/s) of a pace on this body's legs."""
    if pace not in PACES:
        raise ValueError(f"pace is one of {', '.join(PACES)}")
    leg = rig.solve(rig.blank_pose(), body or {})["l_hip"]["pos"][1]
    return math.sqrt(PACES[pace]["froude"] * G * leg)


def _cruise(p) -> float:
    """The speed (m/s) a plan cruises at: the route over the regular steps, in the time they take."""
    return p["D"] / max(0.5, p["steps"] - 0.3) / (p["span"] / p["fps"])


def pace_frames(a, b, body=None, pace="walk", fps=24.0, via=(), style="normal") -> dict:
    """How many frames a walk (a run, for the pace "run") from floor point a=[x, z] to b through `via` takes at a pace:
    the frame count whose plan cruises at the pace's speed (the start and stop are extra). A walking pace that these legs
    cannot walk at (a penguin's brisk walk) takes the fastest time they can still walk in instead: `capped`.
    {frames, speed, gait, capped}."""
    body = body or {}
    run = PACES[pace]["run"] if pace in PACES else False
    target = pace_speed(pace, body)
    shape = rig.body_shape(body)
    route = FloorPath([a, *via, b], radius=(0.75 if run else 0.5) * shape["h"] * rig.leg_scale(body))
    if route.length < 0.05 * shape["h"]:
        raise ValueError("that is too close to walk: pick a point further away")
    T, best = max(8.0, route.length / target * fps + 1.2 * fps), None
    for _ in range(10):            # the step count is whole, so the speed does not follow the time exactly: keep the best
        n = max(4, round(T))
        p = plan(0, n, a, b, body, run, None, fps, via, style)
        v = _cruise(p)
        err = abs(math.log(max(1e-6, v) / target))
        if best is None or err < best[0]:
            best = (err, n, v, p["gait"], p)
        if err < 0.04:
            break
        T *= v / target
    frames, speed, gait_, _p = best[1], best[2], best[3], best[4]
    capped = False
    if not run and gait_ == "run":   # too fast for these legs to walk: the fastest walk they have
        frames += _p.get("walk_more_frames") or 1
        q = plan(0, frames, a, b, body, False, None, fps, via, style)
        frames, speed, gait_, capped = frames, _cruise(q), q["gait"], True
    return {"frames": frames, "speed": speed, "gait": gait_, "capped": capped}


def _spaced(points, gap=0.02):
    out = []
    for q in points:
        if not out or math.dist(q, out[-1]) >= gap:
            out.append([round(q[0], 3), round(q[1], 3)])
    last = [round(points[-1][0], 3), round(points[-1][1], 3)]
    if out and out[-1] != last:
        out.append(last)
    return out


def describe(p, body=None) -> dict:
    """A plan as the interface shows it before anything is applied: the route on the floor, every footstep (`side`, the
    frame it lands `f`, the floor point under the ankle `x` `z` and the way the foot points `yaw`), the foot's size,
    the cruising speed, how the walk ended up (a walk too fast for the legs becomes a run) and the plan's `note`.
    Nothing is solved but the footsteps, so this takes milliseconds."""
    w = _Walk(p, body, 0.0, light=True)
    steps = []
    for sd in ("l", "r"):
        for land, _lift, al, lat, head, ly in w.steps[sd][1:]:   # [0] is where the foot stands before the walk begins
            x, _y, z = w.floor(al, lat, yaw=ly)
            steps.append({"side": sd, "f": round(land, 1), "x": round(x, 3), "z": round(z, 3), "yaw": round(head, 1)})
    steps.sort(key=lambda s: (s["f"], s["side"]))
    sole = rig.foot_sole(body)
    turning = "turn" in p
    speed = None if turning else _cruise(p)
    return {"gait": p["gait"], "style": p["style"], "steps": len(steps), "length": round(p["D"], 2),
            "speed": None if speed is None else round(speed, 2),
            "path": [[round(p["a"][0], 3), round(p["a"][1], 3)]] if turning else _spaced(p["route"].pts),
            "footsteps": steps, "foot": {k: round(sole[k], 4) for k in ("heel", "tip", "width")},
            "end_yaw": round(p["yaw0"] + p["turn"] if turning else p["route"].yaw(p["route"].length), 1),
            "note": p.get("note", ""), "became_run": bool(p.get("became_run")),
            "walk_more_frames": p.get("walk_more_frames", 0), "more_frames": p.get("more_frames", 0)}


def thin(keys, body=None, every=2, angle=1.5, contact=0.004) -> list:
    """Drop keys that the keys around them already give (on twos, `every` frames apart at most) wherever in-between
    poses stay within `angle` degrees and the soles within `contact` m; contacts and fast turns keep a key every frame."""
    if len(keys) < 3 or every < 2:
        return keys
    sole = rig.foot_sole(body)

    def corners(k):
        w = rig.solve(k, body)
        return [c for sd in ("l", "r") for c in rig.sole_corners(w, sd, sole)]

    kept, i = [keys[0]], 1
    while i < len(keys) - 1:
        prev, cur, nxt = kept[-1], keys[i], keys[i + 1]
        if nxt["f"] - prev["f"] <= every:
            mid = rig.evaluate([prev, nxt], cur["f"])
            ok = all(abs(a - b) <= angle for n, v in cur["joints"].items() for a, b in zip(v, mid["joints"].get(n, v)))
            ok = ok and all(math.dist(a, b) <= contact for a, b in zip(corners(cur), corners(mid)))
            if ok:
                i += 1
                continue
        kept.append(cur)
        i += 1
    kept.append(keys[-1])
    return kept
