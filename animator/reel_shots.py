"""What the quality reel is made of: its library and its six shots (docs/design.md "Quality reel").

Everything here is plain data and staging calls on a `Studio`: no picture is drawn and nothing random is chosen, so building the reel
twice gives the same documents (`animator/reel.py` builds it, runs it and reports on it). Each shot is staged with the studio's own
motion tools (walk, jump, pick up, pose keys, cameras) and is given a plan with acceptance criteria that the studio measures itself or
the person ticks.

The shots are the hard cases of a drawn film, each with the thing that usually goes wrong with it:

  1 dialogue   a close-up of one fixed line, split into body, head, eyes and mouth cels: lip sync and blinks that must stay on the head
  2 walk       a planted walk across a static frame: feet that must not slide (contacts)
  3 turn       a head turning from three-quarters left to three-quarters right in close-up: the design across angles
  4 mug        picking up a mug from a counter and lifting it: the hand and the prop in contact
  5 jump       a jump with anticipation and landing: fast action, poses far apart
  6 pillar     a camera move while a character walks behind a foreground pillar: occlusion (depth sort)
"""

from . import model, rig, shotplan

BY = "reel"                      # who the build says it is (never "user": nothing here is the person's edit)
FPS, WIDTH, HEIGHT = 24, 1280, 720
FRAMES = 96                      # every shot is four seconds

# The library: two characters, one simple environment, a mug and a pillar. `details` are the sheets a character is also drawn with
# beyond its four base views (drawn from its front view, and given to a drawing only where the frame needs one). The characters are
# `dressed`: drawn in the costume the description gives, not as the neutral base body an outfit would be put over.
LIBRARY = {
    "mara": {
        "kind": "character", "name": "Mara",
        "description": ("Mara, a woman in her early thirties with a short black bob haircut that ends at her jaw, a round friendly face, "
                        "warm medium-brown skin, dark brown eyes and a small gold stud earring. She wears a mustard-yellow hooded rain "
                        "jacket (the hood down), open over a teal t-shirt, dark navy trousers and white canvas sneakers with red laces. "
                        "Plain TV-anime character design: clean line art, flat cel colors, one hard shadow tone."),
        "body": {"height_m": 1.68, "build": 1.0}, "base": "dressed",
        "details": ("expressions", "mouths", "hands"),
    },
    "otis": {
        "kind": "character", "name": "Otis",
        "description": ("Otis, a stocky man in his sixties, bald on top, with a short gray beard, a thick gray moustache, bushy gray "
                        "eyebrows and round black-framed glasses; pale pink skin. He wears a rust-red knitted cardigan with three brown "
                        "buttons over a cream collared shirt, olive-green trousers and brown leather boots. Plain TV-anime character "
                        "design: clean line art, flat cel colors, one hard shadow tone."),
        "body": {"height_m": 1.76, "build": 1.12}, "base": "dressed",
        "details": (),
    },
    "courtyard": {
        "kind": "environment", "name": "Courtyard",
        "description": ("A small quiet stone courtyard in warm late-afternoon light: pale cream plaster walls with terracotta trim, a "
                        "flagstone floor, an arched doorway with a wooden door at the back, a few potted green plants and a strip of "
                        "soft sky above the walls. Calm and uncluttered, in TV-anime background style."),
    },
    "mug": {
        "kind": "prop", "name": "Mug",
        "description": ("A chunky ceramic mug, glossy tomato-red glaze with a cream-colored inside and a thick loop handle on one side, "
                        "about nine centimeters wide and ten tall."),
    },
    "pillar": {
        "kind": "furniture", "name": "Stone pillar",
        "description": ("A square stone pillar of pale sandstone blocks with a slightly wider base and a plain capital, about three "
                        "meters tall and half a meter wide, with soft weathering and a few chips at the corners."),
    },
}

LINE = "Okay. Maybe we should have brought a map."
LINE_DIRECTION = "wry, a little amused"

# How the drawings between the keys are timed (Studio.fill_motion): on twos, the cadence of a cel layer, which is how limited animation is
# drawn; a drawing is added in between only where a held one would stray from the rig by more than 5% of the figure's height. That is
# under the 6% (sequence.HOLD_POSE) at which the sequence review calls a held drawing a fault, so that a complete run is never flagged for
# its own timing: a bound of 0.15 would draw about an eighth fewer pictures and leave the walk, the jump and the pillar shot flagged as holds.
# (The studio's own default, 0.03, draws about a fifth more pictures than this: the walk on ones where the legs fly.)
FILL = {"bound": 0.05, "every": 2}


# Staging helpers ---------------------------------------------------------------------------------------------------------------
def camera(s, shot_id, f, pos, target, fov=35.0):
    return s.set_camera3d_key(shot_id, f, pos=pos, target=target, fov=fov, by=BY)


def pose(s, shot_id, cast_id, f, joints=None):
    return s.set_pose_key(shot_id, cast_id, f, joints=joints or {}, by=BY)


def wall(s, shot_id, z=-3.2):
    """The back wall of the courtyard as a layout block: the plate painter puts the wall where the 3D scene has it."""
    return s.add_object(shot_id, "Back wall", "box", pos=[0, 0, z], size=[14.0, 3.6, 0.3], color="#d8cdb8", by=BY)


def cut_out_layer(s, shot_id, block, name, front):
    """The empty image layer a set piece's cut-out will be drawn on (Studio.approve finds it by its block): behind the characters or in
    front of them. Made now so that its opacity can be keyed before anything is drawn."""
    shot = s.shot(shot_id)
    layer = model.new_layer("image", name, fit="none", step=0, object_id=block["id"])
    at = len(shot["layers"]) if front else max((i + 1 for i, l in enumerate(shot["layers"]) if l["kind"] == "background"), default=0)
    shot["layers"].insert(at, layer)
    s._save_shot(shot, BY, f"Made a layer for “{name}”", layer_id=layer["id"])
    return layer


def cels(shot: dict, cast_id: str) -> dict:
    """{part: layer id} of a cast member's drawing layers: 'whole' for a layer that is not split, else body, head, eyes, mouth."""
    return {l.get("part") or "whole": l["id"] for l in shot["layers"] if l.get("kind") == "cel" and l.get("cast_id") == cast_id}


# 1. Dialogue close-up ---------------------------------------------------------------------------------------------------------
def stage_dialogue(ctx):
    s, shot, mara = ctx.studio, ctx.shot, ctx.assets["mara"]
    camera(s, shot["id"], 0, [0.0, 1.45, 1.35], [0.0, 1.43, 0.0], fov=30.0)
    wall(s, shot["id"], z=-1.4)
    cid = s.add_cast(shot["id"], mara["id"], pos=[0, 0, 0], yaw=0, by=BY)["id"]
    # She says the first words to the lens, then turns her head about 20 degrees toward the friend beside it for the rest of the line:
    # past the 15 degrees a mouth drawn on one head drawing can follow, so the second half needs a head of its own and mouths of its own.
    for f, head, neck in ((0, [0, 0, 0], [0, 0, 0]), (22, [2, 0, 0], [0, 0, 0]), (38, [3, -12, 2], [1, -8, 0]),
                          (72, [-2, -12, -2], [0, -8, 0]), (95, [0, -3, 0], [0, -2, 0])):
        pose(s, shot["id"], cid, f, joints={"head": head, "neck": neck})
    s.update_cast(shot["id"], cid, {"blinks": [22, 70]}, by=BY)
    cue = s.add_cue(shot["id"], "dialog", LINE, start=8, cast_id=cid, direction=LINE_DIRECTION, by=BY)
    for part in ("head", "eyes", "mouth"):
        s.add_part_layer(shot["id"], cid, part, by=BY)
    layers = cels(s.shot(shot["id"]), cid)
    for part in ("body", "head"):   # an extreme close-up: the canvas holds what the frame shows, not the whole figure
        s.update_layer(shot["id"], layers[part], {"crop": True}, by=BY)
    # The body and head hold until the rig leaves them far behind or the head turns past what its mouths follow: not on every other frame
    # because a nod moves it a millimeter (the mouths and the eyes, drawn small and shown again, are what changes while she talks).
    hold = {"bound": 0.12, "every": FRAMES}
    return {"cast": {"mara": cid}, "cue": cue["id"], "layers": {"mara": layers}, "keys": {"mara": {"body": [0], "head": [0]}},
            "fill": {"body": hold, "head": hold}}


# 2. A planted walk across the frame -------------------------------------------------------------------------------------------
def walk_keys(s, shot_id: str, cid: str, start: int, end: int, a, b) -> list:
    """Walk from a to b over start..end with the studio's walk tool and name the frames a key drawing goes on: the start, every other
    heel strike (the contact poses, a whole stride apart) and the stop."""
    plan = s.walk(shot_id, cid, start, end, b, frm=a, preview=True)
    s.walk(shot_id, cid, start, end, b, frm=a, by=BY)
    strikes = [round(f["f"]) for f in plan["footsteps"][1::2]]
    return sorted({start, *[f for f in strikes if start + 6 <= f <= end - 6], end})


def stage_walk(ctx):
    s, shot, otis = ctx.studio, ctx.shot, ctx.assets["otis"]
    camera(s, shot["id"], 0, [0.0, 1.2, 5.6], [0.0, 0.95, 0.0], fov=35.0)
    wall(s, shot["id"])
    cid = s.add_cast(shot["id"], otis["id"], pos=[-1.8, 0, 0], yaw=90, by=BY)["id"]
    keys = walk_keys(s, shot["id"], cid, 10, 86, [-1.8, 0], [1.8, 0])   # (a pace these legs walk without slipping: a faster one skates in the rig itself)
    return {"cast": {"otis": cid}, "layers": {"otis": cels(s.shot(shot["id"]), cid)}, "keys": {"otis": {"whole": keys}}}


# 3. A head turn in close-up ---------------------------------------------------------------------------------------------------
def stage_turn(ctx):
    s, shot, otis = ctx.studio, ctx.shot, ctx.assets["otis"]
    camera(s, shot["id"], 0, [0.0, 1.52, 1.35], [0.0, 1.5, 0.0], fov=30.0)
    wall(s, shot["id"], z=-1.4)
    cid = s.add_cast(shot["id"], otis["id"], pos=[0, 0, 0], yaw=0, by=BY)["id"]
    # Three-quarters to the viewer's left (a negative yaw turns the face toward the left of the picture), through the front, to
    # three-quarters right: the neck leads, the head follows, the chest turns a little with them.
    left = {"neck": [0, -16, 0], "head": [0, -26, 0], "chest": [0, -5, 0]}
    mid = {"neck": [1, 0, 0], "head": [3, 0, 0], "chest": [0, 0, 0]}
    right = {"neck": [0, 16, 0], "head": [0, 26, 0], "chest": [0, 5, 0]}
    for f, joints in ((0, left), (14, left), (38, mid), (62, right), (95, right)):
        pose(s, shot["id"], cid, f, joints=joints)
    layers = cels(s.shot(shot["id"]), cid)
    s.update_layer(shot["id"], layers["whole"], {"crop": True}, by=BY)
    return {"cast": {"otis": cid}, "layers": {"otis": layers}, "keys": {"otis": {"whole": [0, 38, 66]}}}


# 4. Picking up a mug and lifting it -------------------------------------------------------------------------------------------
def stage_mug(ctx):
    s, shot, mara = ctx.studio, ctx.shot, ctx.assets["mara"]
    camera(s, shot["id"], 0, [0.1, 1.1, 3.4], [0.05, 0.92, 0.0], fov=35.0)
    wall(s, shot["id"], z=-2.4)
    s.add_object(shot["id"], "Counter", "box", pos=[-0.5, 0, 0], size=[1.2, 0.9, 0.7], color="#a07850", by=BY)
    mug = s.add_object(shot["id"], "Mug", "cylinder", pos=[-0.04, 0.9, 0.04], size=[0.09, 0.1, 0.09], color="#d8452f",
                       asset_id=ctx.assets["mug"]["id"], by=BY)
    cid = s.add_cast(shot["id"], mara["id"], pos=[0.26, 0, 0.04], yaw=-90, by=BY)["id"]
    s.pick_up(shot["id"], cid, mug["id"], 36, side="l", by=BY)
    s.pose_reach(shot["id"], cid, 68, "l", target=[0.26 - 0.36, 1.32, 0.04], by=BY)   # then she lifts it in front of her, and holds it to look
    # Until her hand takes it the mug stands on the counter as a drawing of its own (a block that moves is left out of the plate):
    # that layer is seen until the frame she takes hold of it, and the drawing of her hand has the mug from then on.
    layer = cut_out_layer(s, shot["id"], mug, "Mug", front=False)
    s.set_layer_key(shot["id"], layer["id"], "opacity", 0, 1.0, "hold", by=BY)
    s.set_layer_key(shot["id"], layer["id"], "opacity", 36, 0.0, "hold", by=BY)
    return {"cast": {"mara": cid}, "mug": mug["id"], "layers": {"mara": cels(s.shot(shot["id"]), cid)}, "props": {mug["id"]: layer["id"]},
            "keys": {"mara": {"whole": [0, 36, 68]}}}


# 5. A jump ----------------------------------------------------------------------------------------------------------------------
def stage_jump(ctx):
    s, shot, mara = ctx.studio, ctx.shot, ctx.assets["mara"]
    camera(s, shot["id"], 0, [0.0, 1.5, 5.6], [0.0, 1.45, 0.0], fov=35.0)
    wall(s, shot["id"])
    cid = s.add_cast(shot["id"], mara["id"], pos=[-1.4, 0, 0], yaw=90, by=BY)["id"]
    s.apply_preset(shot["id"], cid, 8, "stand", by=BY)   # she stands a moment, then goes down into the crouch
    s.jump(shot["id"], cid, 22, 62, [1.4, 0.0], frm=[-1.4, 0.0], height=0.8, land="crouch", by=BY)
    s.apply_preset(shot["id"], cid, 82, "stand", by=BY)
    return {"cast": {"mara": cid}, "layers": {"mara": cels(s.shot(shot["id"]), cid)},
            "keys": {"mara": {"whole": [0, 22, 32, 47, 62, 82]}}}


# 6. A camera move past a pillar -------------------------------------------------------------------------------------------------
def stage_pillar(ctx):
    s, shot, otis = ctx.studio, ctx.shot, ctx.assets["otis"]
    camera(s, shot["id"], 0, [0.0, 1.3, 6.2], [-1.0, 1.0, 0.0], fov=35.0)
    camera(s, shot["id"], 95, [0.0, 1.3, 6.2], [1.4, 1.0, 0.0], fov=35.0)
    back = wall(s, shot["id"])
    pillar = s.add_object(shot["id"], "Pillar", "box", pos=[0.0, 0, 2.3], size=[0.7, 3.4, 0.7], color="#cdbf9f",
                          asset_id=ctx.assets["pillar"]["id"], by=BY)
    cid = s.add_cast(shot["id"], otis["id"], pos=[-1.8, 0, 0], yaw=90, by=BY)["id"]
    keys = walk_keys(s, shot["id"], cid, 12, 88, [-1.8, 0], [1.8, 0])
    layer = cut_out_layer(s, shot["id"], pillar, "Pillar", front=True)   # the pillar is a drawing of its own, in front of him
    s.update_shot(shot["id"], {"depth_sort": True}, by=BY)               # and stays in front: it is nearer the lens than he is
    return {"cast": {"otis": cid}, "pillar": pillar["id"], "props": {pillar["id"]: layer["id"]}, "plate_blocks": [back["id"]],
            "layers": {"otis": cels(s.shot(shot["id"]), cid)}, "keys": {"otis": {"whole": keys}}}


# Plans ----------------------------------------------------------------------------------------------------------------------------
def planted_feet(s, shot_id: str, cast_id: str, who: str) -> list:
    """The contacts of a walk: every stretch of at least five frames where a foot is on the floor (some corner of its sole within the
    studio's own tolerance of it: a heel strike, the foot rolling flat, the toes before they lift), each checked with the studio's
    own contact measure and kept only if the foot holds still. A planted walk is a list of these."""
    shot = s.shot(shot_id)
    member = next(m for m in shot["cast"] if m["id"] == cast_id)
    ctx = shotplan.Ctx(shot, s.store, s)
    sole, scale = ctx.sole(member), ctx.scale(member)
    out = []
    for side in ("l", "r"):
        down = []
        for f in range(int(shot["duration"])):
            corners = rig.sole_corners(ctx.world(member, f), side, sole)
            down.append(any(c[1] <= 0.012 * scale for c in corners))
        start = None
        for f, on in enumerate(down + [False]):
            if on and start is None:
                start = f
            elif not on and start is not None:
                a, b, start = start, f - 1, None
                contact = {"who": who, "part": "left foot" if side == "l" else "right foot", "start": a, "end": b}
                if b - a >= 4 and shotplan.measure_contact(ctx, contact)["status"] == "pass":
                    out.append(contact)
    return sorted(out, key=lambda c: (c["start"], c["part"]))


def _all_drawn():
    return {"text": "Every frame shows an approved drawing on every cel of the character", "kind": "measured", "check": {"type": "coverage"}}


def _length():
    return {"text": "The shot runs about four seconds", "kind": "measured", "check": {"type": "duration", "min": 3.5, "max": 4.5}}


def _reads(text="The drawn frames hold together in a row: no pop, flicker, size drift or off-model colours"):
    # the studio's own sequence review of the drawn pixels; the reel registers the check (animator/reel.py), a plain studio reads "cannot measure yet"
    return {"text": text, "kind": "measured", "check": {"type": "sequence"}}


def _judged(text):
    return {"text": text, "kind": "judged"}


def plan_dialogue(s, shot, built):
    return {
        "purpose": ("A close-up of Mara saying one fixed line, to test lip sync, blinks and the split into body, head, eyes and mouth cels: "
                    "the body and head hold, and only the small mouth and eye drawings are redrawn. Halfway she turns her head toward her "
                    "friend, far enough that the second half needs a head drawing, and mouths and eyes, of its own."),
        "composition": "Head and shoulders at eye level, her face about a third of the frame high, the courtyard wall soft behind her.",
        "screen_direction": "She looks just past the lens at first, then turns her head to the left of the picture, toward a friend beside the camera.",
        "timing": "The line starts at frame 8 and takes about three seconds. She blinks at frames 22 and 70. Her head turns between frames 22 and 38.",
        "layer_strategy": ("Four cels on twos: body, head, eyes and mouth. One body drawing holds the whole shot; one head drawing holds for each way "
                           "her head faces; each mouth shape and each blink is drawn once for a head and shown again wherever the voice or a "
                           "blink calls for it."),
        "beats": [
            {"start": 0, "end": 7, "text": "Mara listens, calm, her mouth closed, looking just past the lens."},
            {"start": 8, "end": 37, "text": "Mara starts her line, wry and a little amused: “Okay. Maybe…”"},
            {"start": 38, "end": 72, "text": "Mara turns her head toward her friend and finishes the line: “…we should have brought a map.”"},
            {"start": 73, "end": 95, "text": "Mara's mouth closes in a small smile, her eyes on her friend."},
        ],
        "key_poses": [{"frame": 0, "text": "Calm, looking just past the lens."},
                      {"frame": 38, "text": "Head turned toward the friend as she makes her point."}],
        "acceptance": [
            _all_drawn(), _length(), _reads("The body and head drawings hold together: no pop, flicker or off-model colours"),
            _judged("The lips close for m, b and p, and every mouth shape fits the sound of the line"),
            _judged("The two blinks read as blinks, not winks or glitches"),
            _judged("Head, eyes and mouth look like one drawing: no seam where a patch meets the head"),
        ],
    }


def plan_walk(s, shot, built):
    cid = built["cast"]["otis"]
    return {
        "purpose": ("Otis walks across the frame from left to right, a steady unhurried walk. The hard case is that every planted foot "
                    "stays planted, drawing after drawing, while he travels."),
        "composition": "Static camera at about chest height, side on; he is about two-fifths of the frame high and crosses most of its width.",
        "screen_direction": "Left to right.",
        "timing": "He stands until frame 10, shifts his weight, then walks for about three seconds at one pace, eases to a stop and stands.",
        "layer_strategy": "One whole-figure cel on twos, a key drawing on every other heel strike and in-betweens drawn between them: no cycle, no carry.",
        "beats": [
            {"start": 0, "end": 10, "text": "Otis stands at the left of the courtyard, then shifts his weight onto one foot."},
            {"start": 11, "end": 46, "text": "Otis walks to the right with a calm stride, his arms swinging, looking ahead."},
            {"start": 47, "end": 80, "text": "Otis keeps walking, his weight rolling from heel to toe, and begins to slow."},
            {"start": 81, "end": 95, "text": "Otis comes to a stop at the right of the frame, his feet together."},
        ],
        "contacts": planted_feet(s, shot["id"], cid, "Otis"),
        "key_poses": [{"frame": built["keys"]["otis"]["whole"][1], "text": "A heel strike, the arms swinging in opposition."},
                      {"frame": built["keys"]["otis"]["whole"][-1], "text": "The stop, feet together."}],
        "acceptance": [
            _all_drawn(), _length(),
            {"text": "Otis walks from left to right", "kind": "measured", "check": {"type": "direction", "who": "Otis", "dir": "right"}},
            {"text": "Each planted foot stays where it lands until it lifts", "kind": "measured", "check": {"type": "contacts"}},
            {"text": "Otis stays inside the frame", "kind": "measured", "check": {"type": "framing", "who": "Otis", "area": "frame"}},
            _reads("The drawn feet stay planted: no foot slip, no pop or flicker in the walk"),
            _judged("It reads as a relaxed, steady walk with weight, and the feet do not skate"),
        ],
    }


def plan_turn(s, shot, built):
    return {
        "purpose": ("Otis turns his head slowly from three-quarters left, through the front, to three-quarters right, in close-up. The hard "
                    "case is his design (bald head, glasses, moustache, beard, ears) staying the same at every angle."),
        "composition": "Head and shoulders, level with his eyes, his head about a third of the frame high, the wall soft behind.",
        "screen_direction": "His face turns from the left of the picture to the right.",
        "timing": "He holds three-quarters left until frame 14, turns until frame 62, then holds three-quarters right.",
        "layer_strategy": "One whole-figure cel on twos: a key drawing at each angle, in-betweens drawn between them from the model sheet's views.",
        "beats": [
            {"start": 0, "end": 14, "text": "Otis looks three-quarters to the left, calm."},
            {"start": 15, "end": 61, "text": "Otis turns his head slowly through the front toward the right."},
            {"start": 62, "end": 95, "text": "Otis holds, looking three-quarters to the right."},
        ],
        "key_poses": [{"frame": 0, "text": "Three-quarters left."}, {"frame": 38, "text": "Facing the camera."},
                      {"frame": 66, "text": "Three-quarters right."}],
        "acceptance": [
            _all_drawn(), _length(), _reads("The drawn head keeps one design through the turn: no pop, flicker or off-model colours"),
            _judged("Glasses, moustache, beard and ears keep one design at every angle"),
            _judged("The turn is smooth, with no jump between one angle and the next"),
        ],
    }


def plan_mug(s, shot, built):
    return {
        "purpose": ("Mara takes a red mug from a counter and lifts it. The hard case is the hand and the prop in contact: the hand closes "
                    "around the mug before it lifts, and the mug stays the same object from the counter to her hand."),
        "composition": "A medium shot from the front; she stands in profile at the right, the counter and the mug at the left.",
        "screen_direction": "She faces the left of the picture, toward the counter.",
        "timing": "She stands until frame 28, reaches and takes the mug at frame 36, lifts it to frame 68 and holds it.",
        "layer_strategy": ("One whole-figure cel on twos. The mug on the counter is a cut-out layer of its own until frame 36; from then "
                           "on it is drawn in her hand with the character."),
        "beats": [
            {"start": 0, "end": 27, "text": "Mara stands at the counter, looking at the red mug."},
            {"start": 28, "end": 36, "text": "Mara reaches out with her left hand and takes the mug by its handle."},
            {"start": 37, "end": 67, "text": "Mara lifts the red mug in front of her chest, then higher."},
            {"start": 68, "end": 95, "text": "Mara holds the red mug up at shoulder height and looks at it."},
        ],
        "key_poses": [{"frame": 36, "text": "The hand closes on the handle of the mug."}, {"frame": 68, "text": "The mug held up at shoulder height."}],
        "acceptance": [
            _all_drawn(), _length(),
            {"text": "Mara stays inside the frame", "kind": "measured", "check": {"type": "framing", "who": "Mara", "area": "frame"}},
            _reads("Mara's drawings hold together while she reaches and lifts: no pop, flicker or off-model colours"),
            _judged("The hand closes around the mug before it lifts, and the mug rises with it"),
            _judged("The mug in her hand is the same red mug as the one on the counter"),
        ],
    }


def plan_jump(s, shot, built):
    return {
        "purpose": ("Mara crouches, leaps across the courtyard from left to right with her arms thrown up and lands in a crouch. The hard "
                    "case is fast action: the poses are far apart and the arms and legs fly."),
        "composition": "Wide, static camera at chest height; the whole jump, from the crouch to the top of the arc, fits in the frame.",
        "screen_direction": "Left to right.",
        "timing": "She stands until frame 8, crouches by frame 22, pushes off by 29, is in the air until 59, lands by 62 and straightens by 82.",
        "layer_strategy": "One whole-figure cel, on ones where the motion is fast and on twos elsewhere, with a key drawing at each extreme.",
        "beats": [
            {"start": 0, "end": 7, "text": "Mara stands at the left of the courtyard, relaxed."},
            {"start": 8, "end": 21, "text": "Mara bends her knees and swings her arms back, getting ready to jump."},
            {"start": 22, "end": 28, "text": "Mara is in a deep crouch, then pushes off hard."},
            {"start": 29, "end": 58, "text": "Mara flies through the air across the frame, arms thrown overhead, then reaching forward."},
            {"start": 59, "end": 66, "text": "Mara lands in a deep crouch, her knees bent to take the weight."},
            {"start": 67, "end": 95, "text": "Mara straightens up and stands at the right of the frame."},
        ],
        "key_poses": [{"frame": 22, "text": "The deepest crouch, arms swung back."}, {"frame": 32, "text": "Just after push-off, fully stretched."},
                      {"frame": 47, "text": "The top of the arc."}, {"frame": 62, "text": "The landing crouch."}],
        "acceptance": [
            _all_drawn(), _length(),
            {"text": "Mara travels from left to right", "kind": "measured", "check": {"type": "direction", "who": "Mara", "dir": "right"}},
            {"text": "Mara stays inside the frame, even at the top of the jump", "kind": "measured",
             "check": {"type": "framing", "who": "Mara", "area": "frame"}},
            _reads("Mara's drawings hold together through the jump: no pop, flicker or off-model colours"),
            _judged("The crouch before the jump reads, and the landing takes her weight"),
        ],
    }


def plan_pillar(s, shot, built):
    return {
        "purpose": ("Otis walks left to right past a stone pillar in the foreground while the camera pans right with him; for a moment the "
                    "pillar hides him. The hard case is occlusion: he must pass behind it, never in front, and come out whole."),
        "composition": "Medium-wide, the camera at chest height panning from left to right; the pillar stands in the foreground at about the middle.",
        "screen_direction": "Left to right, for the character and the camera.",
        "timing": "He walks from frame 12 to 88; the camera pans across the whole shot; the pillar hides him from about frame 34 to 60.",
        "layer_strategy": ("One whole-figure cel on twos, drawn whole even where the pillar hides him; the pillar is a cut-out layer of its own, "
                           "kept in front by the depth sort; the courtyard is a camera-mapped plate."),
        "beats": [
            {"start": 0, "end": 12, "text": "Otis stands at the left of the courtyard, the stone pillar standing ahead of him."},
            {"start": 13, "end": 33, "text": "Otis walks to the right toward the pillar, the camera panning with him."},
            {"start": 34, "end": 60, "text": "Otis walks behind the stone pillar and is hidden by it."},
            {"start": 61, "end": 95, "text": "Otis comes out from behind the pillar and keeps walking right, then slows to a stop."},
        ],
        "key_poses": [{"frame": built["keys"]["otis"]["whole"][2], "text": "Coming out from behind the pillar, mid-stride."},
                      {"frame": built["keys"]["otis"]["whole"][-1], "text": "The stop at the right."}],
        "acceptance": [
            _all_drawn(), _length(),
            {"text": "Otis walks from left to right", "kind": "measured", "check": {"type": "direction", "who": "Otis", "dir": "right"}},
            {"text": "Otis stays inside the frame while the camera pans", "kind": "measured",
             "check": {"type": "framing", "who": "Otis", "area": "frame"}},
            _reads("Otis's drawings hold together while the camera moves: no pop, flicker or off-model colours"),
            _judged("Otis passes behind the pillar, never in front of it, and comes out whole"),
            _judged("The courtyard behind him moves with the camera, with no seam between plates"),
        ],
    }


# The six shots ------------------------------------------------------------------------------------------------------------------------
SHOTS = [
    {"key": "dialogue", "number": 1, "name": "Dialogue close-up", "roles": ("mara",), "stage": stage_dialogue, "plan": plan_dialogue,
     "action": f"Mara, in close-up, says one line to a friend just beside the camera: “{LINE}”", "hard": "lip sync, blinks and split cels"},
    {"key": "walk", "number": 2, "name": "Planted walk", "roles": ("otis",), "stage": stage_walk, "plan": plan_walk,
     "action": "Otis walks calmly from the left side of the courtyard to the right side, steady and unhurried, looking ahead.",
     "hard": "contacts: planted feet"},
    {"key": "turn", "number": 3, "name": "Head turn", "roles": ("otis",), "stage": stage_turn, "plan": plan_turn,
     "action": "In close-up, Otis slowly turns his head from three-quarters left, through the front, to three-quarters right.",
     "hard": "design across angles"},
    {"key": "mug", "number": 4, "name": "Mug", "roles": ("mara", "mug"), "stage": stage_mug, "plan": plan_mug,
     "action": "Mara stands beside a counter in the courtyard, takes a red mug from it by the handle and lifts it in front of her.",
     "hard": "hand and prop in contact"},
    {"key": "jump", "number": 5, "name": "Jump", "roles": ("mara",), "stage": stage_jump, "plan": plan_jump,
     "action": "Mara crouches, then leaps across the courtyard from left to right with her arms thrown up, lands in a crouch and straightens.",
     "hard": "fast action"},
    {"key": "pillar", "number": 6, "name": "Pillar", "roles": ("otis", "pillar"), "stage": stage_pillar, "plan": plan_pillar,
     "action": ("Otis walks from left to right past a stone pillar in the foreground while the camera pans right with him; for a moment "
                "the pillar hides him."), "hard": "camera move and occlusion"},
]
KEYS = [s["key"] for s in SHOTS]
