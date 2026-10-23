"""Face layers: a talking or emoting character is a held body drawing, a held head drawing and, on top, small drawings of the
eyes (with the brows) and the mouth that change on their own cels (docs/design.md "Face layers"), the way limited animation
flaps a mouth and blinks.

This module holds what is not rig geometry (that is `rig.face_view`): the *state* a face part shows at a frame (which mouth
shape, whether the eyes are open or blinking, under which expression), a cast member's blinks and a schedule of natural ones,
which frames a part layer needs a drawing at (`needed`), which drawing can stand in for a frame (`reusable`) and the layers a
part sits on. A drawing of a face part is a drawing record like any other (`frame`, `blob`, `placement`) with

    face     {part, key, label, yaw, pitch, frame, on}  what it shows, the frame `on` of the head (or whole-figure) drawing it was
             drawn on, and the attitude the head had in that drawing
    made_for the frame it was drawn for (the drawing's own frame unless it is a reuse)
    reuse_of the drawing it shares its picture with (a mouth shape drawn once serves every later frame that wants it)

A part is glued to the base drawing that is shown, not to the rig's head: while the same head drawing is under it, it stays
where it was drawn on that drawing, whatever the rig's head does; where the head layer shows another drawing it moves to that
drawing's face (compose.face_glue). So a part serves as long as the head drawing under it is the one it was drawn on, or
one at the same attitude within FACE_YAW / FACE_PITCH, and a head drawing at another attitude needs parts of its own.
"""

import math
import random
import zlib

from . import audio, rig, timing

BLINK_FRAMES = 2          # a blink shows the closed eyes for this many frames (at least one step of the layer's cadence)
BLINK_EVERY = (2.0, 5.0)  # seconds between natural blinks
TURN_BLINK = 25.0         # degrees a head turns within TURN_WINDOW seconds for a blink to go with it
TURN_WINDOW = 0.5
LIVE = ("waiting", "queued", "running", "review")


def live(d: dict) -> bool:
    """A drawing that has pixels or is on its way to having them."""
    return bool(d.get("blob")) or d.get("status") in LIVE


def step_of(layer: dict) -> int:
    return max(1, int(layer.get("step") or 2))


def slot(f, step: int) -> int:
    """The frame of the layer's cadence a frame belongs to: on twos, 7 shows what frame 6 shows."""
    return int(f) - int(f) % max(1, int(step))


# The layers a part sits on ------------------------------------------------------------------------------------------
def member_layers(shot: dict, cast_id: str) -> list:
    return [l for l in shot.get("layers") or [] if l.get("kind") == "cel" and l.get("cast_id") == cast_id]


def parts_of(shot: dict, cast_id: str) -> set:
    """The parts a cast member is split into (head, body, eyes, mouth)."""
    return {l["part"] for l in member_layers(shot, cast_id) if l.get("part")}


def base_layer(shot: dict, layer: dict):
    """The layer a face part sits on: its character's head layer, else its whole-figure layer (None when it has neither)."""
    mine = [l for l in member_layers(shot, layer.get("cast_id")) if l is not layer and l["id"] != layer["id"]]
    for part in ("head", None):
        for l in mine:
            if (l.get("part") or None) == part:
                return l
    return None


def base_frames(store, shot: dict, base, pending: bool = False) -> list:
    """Sorted frames of the base layer's drawings that have pixels (with pending, those on their way too): the frames the base
    layer can expose, which is what the parts are glued to."""
    if base is None:
        return []
    return sorted({int(d["frame"]) for d in store.list("drawings", shot_id=shot["id"], layer_id=base["id"])
                   if (live(d) if pending else d.get("blob"))})


def head_of(base, frames):
    """head(x): the frame of the base drawing that shows at frame x (the layer's hold and cycle), None when it shows none or
    there is no base layer."""
    return lambda x: None if base is None else timing.exposure(frames, x, base.get("cycle"))


# What a part shows ----------------------------------------------------------------------------------------------------
def expression_of(member: dict, f) -> str:
    """The expression of the pose at frame f; "" for none or neutral."""
    e = (rig.evaluate(member.get("keys") or [], f).get("expression") or "").strip()
    return "" if e.lower() in ("", "neutral") else e


def blinking(member: dict, f, step: int = 1) -> bool:
    """Whether the eyes are closed at frame f: a blink starts at each frame of the member's `blinks` and lasts BLINK_FRAMES,
    or one step of the layer's cadence if that is longer (so that a blink always lands on a frame the layer draws)."""
    n = max(BLINK_FRAMES, int(step))
    return any(b <= f < b + n for b in member.get("blinks") or [])


def state(shot: dict, member: dict, part: str, f, step: int = 1) -> dict:
    """What a face part shows at frame f (a layer on a cadence asks at the frames of its slots, `slot`): {key, label, shape,
    expression}. `key` is what two frames share when one drawing serves both: the mouth shape (lipsync.SHAPES; `rest` while
    nobody speaks) or the eyes `open` / `blink` (a blink lasts at least one `step`), each with the expression of the pose
    when it is not neutral."""
    ex = expression_of(member, f)
    if part == "mouth":
        shape = audio.mouth_at(shot, member["id"], f) or "rest"
    else:
        shape = "blink" if blinking(member, f, step) else "open"
    return {"key": shape + (f"|{ex}" if ex else ""), "label": shape + (f" · {ex}" if ex else ""), "shape": shape,
            "expression": ex}


def attitude(shot: dict, member: dict, part: str, f):
    """{yaw, pitch, seen} of the head at frame f (rig.face_view), None when the part is behind the camera."""
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    v = rig.face_at(shot, member, part, f, W, H)
    return None if v is None else {"yaw": v["yaw"], "pitch": v["pitch"], "seen": v["seen"]}


def record(shot: dict, member: dict, part: str, f, step: int = 1, on=None) -> dict:
    """The `face` of a drawing made for frame f on the base drawing of frame `on` (f when there is none): what it shows, the
    base drawing it was drawn on and the attitude the head has in that drawing."""
    on = int(f if on is None else on)
    s, a = state(shot, member, part, f, step), attitude(shot, member, part, on) or {"yaw": 0.0, "pitch": 0.0}
    return {"part": part, "key": s["key"], "label": s["label"], "yaw": round(a["yaw"], 3), "pitch": round(a["pitch"], 3),
            "frame": int(f), "on": on}


def drawn_state(shot: dict, member: dict, part: str, d: dict, step: int, head=None) -> dict:
    """{key, label, yaw, pitch, on} of a drawing: as recorded, else as it would be recorded for the frame it was made for (on
    the base drawing that shows there, `head`)."""
    made = d.get("made_for", d.get("frame", 0))
    face = d.get("face")
    on = head(made) if head else None   # (an older drawing does not say: the base drawing that shows where it was made)
    if face and "key" in face and "yaw" in face:
        return face if "on" in face else {**face, "on": made if on is None else on}
    return record(shot, member, part, made, step, on=on)


def fits(here: dict, d: dict) -> bool:
    """Whether a part drawn on the base drawing `d["on"]` (at attitude d["yaw"], d["pitch"]) can show on the base drawing now
    under it, `here` = {on: its frame, yaw, pitch}: the same drawing, or one at an attitude within the limits."""
    return d["on"] == here["on"] or not rig.face_turned(here, d)


def stale(shot: dict, member: dict, layer: dict, d: dict, f, now=None, head=None) -> bool:
    """Whether the drawing shown at frame f no longer fits it: it shows another mouth shape or other eyes than the frame wants
    (on the layer's cadence), or it was drawn on a head drawing at another attitude than the one that shows now. now: the
    attitude of the head drawing under f ({yaw, pitch, on}), when the caller has it; head: see head_of."""
    part, step = layer["part"], step_of(layer)
    shows = drawn_state(shot, member, part, d, step, head)
    if shows["key"] != state(shot, member, part, slot(f, step), step)["key"]:
        return True
    if now is None:
        hf = head(slot(f, step)) if head else None
        x = slot(f, step) if hf is None else hf
        a = attitude(shot, member, part, x)
        now = None if a is None else {**a, "on": x}
    return now is not None and not fits(now, shows)


def visible(shot: dict, v) -> bool:
    """Whether a face part (rig.face_view) is turned toward the lens enough to be shown."""
    return v is not None and v["seen"] >= rig.FACE_SEEN


def rows(store, shot: dict, layer: dict, member: dict, docs=None, cache=None, bases=None) -> list:
    """What a mouth or eyes layer does at each frame of the shot: [{f, shown (the frame of the drawing exposed, None when there
    is none or the face is turned away), seen, want (the label of what the frame wants), shows (the label of the drawing shown),
    stale}]. A layer on a cadence decides at its slots. The face is seen, and the drawing fits, by the base drawing the part is
    laid on (the head layer's, else the whole figure's), not by the rig's head. docs: {frame: drawing} of the layer; cache: a
    dict that remembers the rig's answers (see _view), shared between the parts of a character and between calls while the shot
    is as it was; bases: {layer id: sorted frames with pixels}, when the caller has them."""
    part, step = layer["part"], step_of(layer)
    if docs is None:
        docs = {int(d["frame"]): d for d in store.list("drawings", shot_id=shot["id"], layer_id=layer["id"])}
    frames = sorted(f for f, d in docs.items() if d.get("blob"))
    base = base_layer(shot, layer)
    head = head_of(base, (bases or {}).get(base["id"]) if base is not None and bases and base["id"] in bases
                   else base_frames(store, shot, base))
    out = []
    for f in range(int(shot["duration"])):
        at = slot(f, step)
        hf = head(at)
        x = at if hf is None else hf                        # the frame of the head drawing the part is laid on
        v = _view(shot, member, "eyes", x, cache)           # (the head turns the same for both parts)
        row = {"f": f, "shown": None, "seen": visible(shot, v), "want": None, "shows": None, "stale": False}
        if row["seen"]:
            want = _state(shot, member, part, at, step, cache)
            row["want"] = want["label"]
            shown = timing.exposure(frames, f, layer.get("cycle"))
            if shown is not None:
                shows = drawn_state(shot, member, part, docs[shown], step, head)
                row.update(shown=shown, shows=shows["label"],
                           stale=shows["key"] != want["key"] or not fits({"yaw": v["yaw"], "pitch": v["pitch"], "on": x}, shows))
        out.append(row)
    return out


def report(store, shot: dict, layer: dict, member: dict) -> dict:
    """shot_qa for a mouth or eyes layer: how many drawings it has, how many frames show its face, which of them have no drawing
    (`missing_frames`) or show a shape the frame does not want (`wrong_frames`, `wrong_runs`: the first and last frame of each
    stretch, up to 5) and how many are hidden (the face turned away)."""
    rs = rows(store, shot, layer, member)
    seen = [r for r in rs if r["seen"]]
    wrong, runs = [r["f"] for r in seen if r["stale"]], []
    for f in wrong:
        if runs and f == runs[-1][1] + 1:
            runs[-1][1] = f
        else:
            runs.append([f, f])
    docs = store.list("drawings", shot_id=shot["id"], layer_id=layer["id"])
    return {"part": layer["part"], "drawings": len([d for d in docs if d.get("blob")]),
            "pictures": len({d["blob"] for d in docs if d.get("blob")}), "frames": len(seen),
            "missing_frames": len([r for r in seen if r["shown"] is None]), "wrong_frames": len(wrong), "wrong_runs": runs[:5],
            "hidden_frames": len(rs) - len(seen)}


def _on_screen(box, W, H) -> bool:
    return bool(box) and box[2] > 0 and box[0] < W and box[3] > 0 and box[1] < H


# Which frames need a drawing ------------------------------------------------------------------------------------------
def _view(shot: dict, member: dict, part: str, f, cache):
    """rig.face_at, remembered in `cache` (a dict) when the caller passes one: planning asks for every frame again and again."""
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    if cache is None:
        return rig.face_at(shot, member, part, f, W, H)
    key = (member["id"], part, f)
    if key not in cache:
        cache[key] = rig.face_at(shot, member, part, f, W, H)
    return cache[key]


def _state(shot: dict, member: dict, part: str, f, step: int, cache):
    """state, remembered in `cache` like _view."""
    if cache is None:
        return state(shot, member, part, f, step)
    key = ("state", member["id"], part, f, step)
    if key not in cache:
        cache[key] = state(shot, member, part, f, step)
    return cache[key]


def needed(store, shot: dict, layer: dict, member: dict, extra=(), limit=None, cache=None, span=None) -> list:
    """Frames where a mouth or eyes layer must show a different drawing (docs/design.md "Face layers"): the first frame the
    face is seen, then wherever what the part shows changes (another mouth shape, eyes closing or opening, a new expression)
    or the head layer shows a drawing at another attitude than the one the drawing shown was drawn on (FACE_YAW / FACE_PITCH;
    the head layer turning in the rig while it holds one drawing asks for nothing: the part stays on that drawing). Only frames
    on the layer's cadence count (twos: even frames). Given the approved and planned drawings of the layer (and of the base
    layer: with none, the rig's head stands in for it) and `extra` planned frames. Whether a new picture is drawn or an earlier
    one is reused, one drawn on that head drawing or one like it, is `Studio.fill_motion`'s business (which asks for one frame
    at a time, `limit`=1, since a reused picture was drawn on another head drawing). cache: see _view. span: (first, last)
    frames, to plan only a stretch (plan_inbetweens)."""
    part, step = layer["part"], step_of(layer)
    W, H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
    docs = {int(d["frame"]): d for d in store.list("drawings", shot_id=shot["id"], layer_id=layer["id"])}
    have = {f for f, d in docs.items() if live(d)} | {int(x) for x in extra}
    base = base_layer(shot, layer)
    head = head_of(base, base_frames(store, shot, base, pending=True))
    every = list(range(int(shot["duration"]) + 1))
    known, need, cur = {}, [], None

    def drawn(f):
        if f not in known:
            known[f] = drawn_state(shot, member, part, docs.get(f) or {"frame": f}, step, head)
        return known[f]
    for f in range(int(shot["duration"])):
        if f in have:
            cur = f
            continue
        if f % step or timing.exposure(every, f, layer.get("cycle")) != f or (span and not span[0] <= f <= span[1]):
            continue                       # between two slots a drawing holds; a cycle shows another frame's drawing here
        hf = head(f)
        x = f if hf is None else hf
        v = _view(shot, member, part, f, cache)                          # where the rig has the part: where it can be drawn
        under = v if x == f else _view(shot, member, part, x, cache)     # the head drawing it is laid on
        if not visible(shot, under) or not _on_screen(v["box"] if v else None, W, H):
            continue                       # turned away or out of the frame: nothing to draw
        if cur is None:
            need.append(f)
            cur = f
        else:
            d = drawn(cur)
            if d["key"] != _state(shot, member, part, f, step, cache)["key"] or not fits({"yaw": under["yaw"], "pitch": under["pitch"], "on": x}, d):
                need.append(f)
                cur = f
        if limit and len(need) >= limit:
            break
    return need


def reusable(shot: dict, member: dict, layer: dict, docs: list, f: int, exclude=None, cache=None, head=None):
    """The drawing of a part layer that can show at frame f instead of a new one: the same key (mouth shape or eyes, with the
    expression) drawn on the head drawing that is under f, else on one at an attitude within FACE_YAW / FACE_PITCH of it
    (head: see head_of; with none, the rig's head stands in). The same head drawing wins, then the closest attitude, then
    a drawing that has pixels, then the nearer frame; a drawing that is itself a reuse gives its source. None when nothing
    fits."""
    part, step = layer["part"], step_of(layer)
    hf = head(f) if head else None
    x = f if hf is None else hf
    v = _view(shot, member, part, x, cache)
    if not visible(shot, v):
        return None
    here = {"yaw": v["yaw"], "pitch": v["pitch"], "on": x}
    want = _state(shot, member, part, f, step, cache)["key"]
    by_id = {d["id"]: d for d in docs}
    best = None
    for d in docs:
        if d["id"] == exclude or int(d["frame"]) == f or not live(d):
            continue
        face = drawn_state(shot, member, part, d, step, head)
        if face["key"] != want or not fits(here, face):
            continue
        dist = 0.0 if face["on"] == x else math.hypot(((v["yaw"] - face["yaw"] + 180.0) % 360.0 - 180.0) / rig.FACE_YAW,
                                                       (v["pitch"] - face["pitch"]) / rig.FACE_PITCH)
        score = (round(dist, 6), 0 if d.get("blob") else 1, abs(int(d["frame"]) - f))
        if best is None or score < best[0]:
            best = (score, d)
    if best is None:
        return None
    d = best[1]
    root = by_id.get(d.get("reuse_of"))
    return root if root is not None and live(root) else d


# Blinks ------------------------------------------------------------------------------------------------------------------
def head_heading(member: dict, f) -> float:
    """Degrees the head faces in the world at frame f (atan2 of its facing direction in the floor plane)."""
    world = rig.solve(rig.evaluate(member.get("keys") or [], f), member.get("body"))
    R = world["head"]["rot"]
    return math.degrees(math.atan2(R[0][2], R[2][2]))


def blink_schedule(shot: dict, member: dict, seed=None) -> list:
    """Natural blinks for a cast member over the shot: one every 2 to 5 seconds (the gaps are random but fixed by the seed,
    the member's id unless given, so asking twice gives the same blinks) and one in the middle of every head turn that is
    big enough to look away (TURN_BLINK degrees within TURN_WINDOW seconds), since people blink as they turn. Frames."""
    fps = float(shot.get("fps") or 24)
    n = int(shot["duration"])
    last = n - BLINK_FRAMES - 1
    if last < 1:
        return []
    rnd = random.Random(zlib.crc32(str(seed if seed is not None else member["id"]).encode()))
    out, t = [], min(rnd.uniform(0.8, 2.5), 0.85 * last / fps)   # (the first one within the shot, even a short one)
    while round(t * fps) <= last:
        out.append(round(t * fps))
        t += rnd.uniform(*BLINK_EVERY)
    w = max(2, round(TURN_WINDOW * fps))
    heading = [head_heading(member, f) for f in range(n)]
    f = 0
    while f + w < n:
        if abs((heading[f + w] - heading[f] + 180.0) % 360.0 - 180.0) >= TURN_BLINK:
            mid = f + w // 2                                   # the turn's middle: a blink goes with it
            out = [b for b in out if abs(b - mid) > fps // 2] + [min(mid, last)]   # (not two in half a second)
            f += w
        else:
            f += 1
    return sorted(set(b for b in out if 0 <= b <= last))


def parse_blinks(value, shot: dict, member: dict) -> list:
    """The `blinks` a request sets, as stored: a list of frames of the shot, or "auto" / {"auto": true, "seed": n} for a
    natural schedule; blinks of a scene outside this shot's frames are kept. Raises ValueError with a sentence."""
    n = int(shot["duration"])
    outside = [b for b in member.get("blinks") or [] if not 0 <= b < n]
    if value is None or value == [] or value is False:
        return outside
    if value == "auto" or (isinstance(value, dict) and value.get("auto")):
        seed = value.get("seed") if isinstance(value, dict) else None
        return sorted(outside + blink_schedule(shot, member, seed))
    if not isinstance(value, (list, tuple)):
        raise ValueError('blinks is a list of frames like [34, 110], or "auto" for natural blinks')
    out = []
    for b in value:
        try:
            frame = int(round(float(b)))
        except (TypeError, ValueError):
            raise ValueError("every blink is a frame number") from None
        if not 0 <= frame < n:
            raise ValueError(f"a blink at frame {frame} is outside the shot (0 to {n - 1})")
        out.append(frame)
    return sorted(set(outside + out))
