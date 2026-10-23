"""Prompt assembly for image generation.

Every request names each attached image by number and says what it is for. Approved
references are the source of truth; the prompt tells the model to copy them rather
than reinterpret them. Cut-out drawings (characters, props) come back on a transparent
background, or a flat key color the studio removes, so they composite onto separate layers.
"""

from . import model, rig, shotplan

HOUSE_STYLE = (
    "High-end Japanese animation production quality: confident clean line art with consistent line weight, "
    "flat cel coloring with one hard-edged shadow tone and sparing highlights, accurate anatomy and perspective, "
    "on-model proportions."
)

# Backgrounds are made to sit behind cel-animated characters, like the art of a TV anime episode, not as finished
# illustrations of their own.
BG_STYLE = (
    "TV anime background art, made for cel-animated characters to stand in: clean simple shapes with crisp edges, "
    "flat or softly graded color areas, a limited palette, and detail placed deliberately where the eye goes and left "
    "out elsewhere (do more with less). No photographic texture, grime noise, film grain, lens flare, haze-everywhere "
    "or hyper-detailed rendering; it must not look like a standalone illustration or wallpaper. Attached location and "
    "neighbouring images show what is there, not how densely to render it."
)


def _style_line(project: dict | None, style_asset: dict | None) -> str:
    parts = [HOUSE_STYLE]
    if project and project.get("description"):
        parts.append(f"Project look: {project['description']}")
    if style_asset:
        parts.append(f"Art style: {style_asset['name']}. {style_asset.get('description', '')}".strip())
    return " ".join(parts)


def _cutout_rule(key_color: str) -> str:
    # Asking for alpha first made the model redraw on a key color anyway; the studio keys it out itself.
    return (
        f"Background: a perfectly flat, uniform chroma-key {key_color} everywhere around the subject, including "
        "gaps between limbs, with no gradient, texture, floor, cast shadow, halo or vignette. The studio removes "
        f"it, so do not attempt transparency, and never use {key_color} anywhere on the subject."
    )


def image_list(images: list) -> str:
    lines = [f"Image {i + 1}: {img['label']}" for i, img in enumerate(images)]
    return "Attached images, in order:\n" + "\n".join(lines) if lines else "No images are attached."


def reference_view(asset: dict, view: str, images: list, parents: list, project=None, style=None,
                   direction: str = "", note: str = "") -> str:
    """Prompt for one view of a reference sheet. `images` were chosen by the caller (with labels)."""
    spec = model.view_spec(asset["kind"], view)
    kind = asset["kind"]
    lines = [f"Create one reference image for an animation production library: {asset['name']} ({kind})."]
    if kind == "character" and asset.get("base") == "dressed":
        lines.append(
            "Draw the character exactly as the description says, in their complete costume, gear and body parts "
            "(machines and androids as built), as a character model sheet view for animation: clean, readable "
            "shapes and every costume detail placed consistently."
        )
    elif kind == "character":
        lines.append(
            "Draw the character's base body design in a plain, neutral gray base layer: a fitted crew-neck tank top "
            "and mid-thigh shorts, presented as a non-sexual model sheet, so the body, proportions, skin, face and "
            "hair can be reused under any outfit. Bare feet. No other clothing, shoes or accessories."
        )
    if kind == "composite":
        names = ", ".join(f"{p['name']} ({p['kind']})" for p in parents)
        lines.append(
            f"This is a combination of existing approved designs: {names}. Dress the character exactly as the "
            "outfit and accessory references show. The person's face, hair, skin, body proportions and height must "
            "match the character references exactly; the garments must match their references in cut, color, "
            "pattern, trim and fit. Do not invent new garments or details."
        )
    if kind == "environment" and parents:
        lines.append("This is a variation of the referenced location: keep its architecture, layout, materials and "
                     "palette recognizable while applying the changes described below.")
    lines.append(f"Design description: {asset.get('description') or asset['name']}")
    if asset.get("body") and kind in ("character", "composite"):
        b = asset["body"]
        shaped = rig.describe_body(b)
        if shaped:  # a stylized or non-human mannequin (body.preset / proportions / girth)
            lines.append(f"Body: about {b.get('height_m', 1.7):.2f} m tall, stylized proportions: {shaped}. Keep these "
                         "proportions; do not draw realistic human proportions.")
        else:
            lines.append(f"Body: about {b.get('height_m', 1.7):.2f} m tall; head size factor "
                         f"{b.get('head_scale', 1.0):.2f} relative to realistic proportions.")
    lines.append(f"View: {spec[2] if spec else view}.")
    if kind in model.CUTOUT_KINDS:
        lines.append("Even, neutral studio lighting. Center the subject with a small margin; show the whole subject "
                     "unless the view is a bust.")
        lines.append(_cutout_rule(asset.get("key_color", "#00ff00")))
    else:
        lines.append("Fill the whole frame. Landscape composition.")
    if images:
        lines.append(image_list(images))
        lines.append("Treat approved references as the source of truth for identity and design. Keep every detail "
                     "consistent with them; change only the viewpoint requested.")
    lines.append(_style_line(project, style))
    if direction:
        lines.append(f"Additional direction: {direction}")
    if note:
        lines.append(f"Correct these problems from the previous attempt: {note}")
    lines.append("Output exactly one image. No text, labels, watermark, grid or turnaround collage.")
    return "\n\n".join(lines)


GUIDE_EXPLAINER = (
    "The pose guide is a jointed mannequin rendered from the exact shot camera. Each limb has its own color (the "
    "character's own left and right): LEFT arm blue, RIGHT arm red, LEFT leg green, RIGHT leg orange, each limb "
    "darkest at the shoulder or hip and lightest at the hand or foot; the torso is gray with a light panel on the FRONT "
    "of the chest and belly and "
    "a light buckle on the front of the pelvis (the back is darker). The head has a light face (two dark eyes and a "
    "small nose cone where the face points) and dark hair on the back and top. Feet point the way the toes go, with "
    "dark soles underneath; hands are flat with a thumb. Where the mannequin's eyes are, the character's eyes go; where "
    "its hands and feet are, theirs go. Match the pose, body scale, position on the canvas and camera angle exactly, "
    "but never draw the mannequin, its colors or the floor grid."
)
PART_RULE = {
    "head": ("SPLIT CEL: draw ONLY the head of the character (face, hair, ears and the neck down to the collar) for "
             "this frame; the body is a separate held drawing on its own layer (attached, placed on this canvas). Your "
             "neck must join that body exactly, with the same size, line and color. No shoulders, arms or body."),
    "body": ("SPLIT CEL: draw the character WITHOUT the head: the body, arms, legs, clothes and the neck up to the "
             "collar only. The head (with hair) is drawn on a separate layer and placed on top."),
    # Face parts (docs/design.md "Face layers"): a small patch of the held head drawing, laid back over it; {shape} / {looks} say what
    # the feature shows. Everything else on the patch is that drawing's own, so that the patch blends in.
    "mouth": ("SPLIT CEL: draw ONLY the mouth of the character, in the shape {shape}, as a small PATCH OF THE HEAD DRAWING "
              "(attached, placed on this canvas): around the mouth the patch must reproduce exactly what that drawing shows "
              "there, the same skin tone and shading, the cheek and chin lines and shadows, and any hair strands that cross "
              "the lower face, each in the same place, at the same size and in the same color, so that laid over the head "
              "drawing it blends in without a seam. Only the mouth itself changes: draw it big enough to cover the mouth "
              "that drawing already has, the patch's edge soft and plain, without an outline. No nose, eyes, ears or any "
              "other change. The patch sits where the mannequin's mouth is, and the studio lays it over the head drawing."),
    "eyes": ("SPLIT CEL: draw ONLY the eyes and brows of the character, {looks}, as a small PATCH OF THE HEAD DRAWING "
             "(attached, placed on this canvas): around the eyes and brows the patch must reproduce exactly what that drawing "
             "shows there, the same skin tone and shading, the lids', nose bridge's and cheeks' lines and shadows, and any hair "
             "strands that cross the brows or the cheeks, each in the same place, at the same size and in the same color, so "
             "that laid over the head drawing it blends in without a seam. Only the eyes and brows themselves change: draw "
             "them big enough to cover those that drawing already has, the patch's edge soft and plain, without an outline. "
             "No mouth, ears or any other change. The patch sits where the mannequin's eyes are, and the studio lays it over "
             "the head drawing."),
}
# What a head or whole-figure drawing is told when its eyes and/or mouth are drawn on cels of their own (laid over it).
LAYERED_FACE = {
    "eyes": "the eyes open and calm and the brows relaxed",
    "mouth": "the mouth as a small plain closed line",
}


def part_rule(part: str, **ctx) -> str:
    """The rule for drawing one part of a split character (PART_RULE), with the face parts' {placeholders} filled in."""
    return PART_RULE[part].format(**ctx) if "{" in PART_RULE[part] else PART_RULE[part]


FACE_EXPLAINER = (
    "The pose guide is a close-up of the jointed mannequin's head, rendered from the exact shot camera and canvas: a "
    "light face disc with two dark eyes (a short dark bar each when they are shut) and a small nose cone where the face "
    "points, a dark mouth line or shape below the nose, dark hair on the back and top. Where the mannequin's eyes and "
    "mouth are, the character's go: match their place, size, tilt and turn exactly, but never draw the mannequin, its "
    "colors, the dashed area or the words on the labeled copy."
)


def cel_drawing(subject: dict, shot: dict, frame: int, images: list, *, mode: str, expression: str = "",
                t: float | None = None, project=None, style=None, direction: str = "", note: str = "",
                size=(1536, 1024), part: str | None = None, limbs: str = "", lighting: str = "",
                mouth: str = "", holding=(), layered=()) -> str:
    """Prompt for a character drawing on a cel layer. mode: 'key' or 'inbetween'. mouth: the lip-sync mouth shape of
    this frame (audio.mouth_phrase) when the character is speaking. holding: what the character holds in this frame, each
    "the Cup (a cylinder) in the right hand" (a layout block that a hold carries: Studio._holding_words). layered: the face
    parts ("eyes", "mouth") drawn on cels of their own over this one, which this drawing keeps calm and plain."""
    seconds = frame / max(1, shot.get("fps", 24))
    lines = []
    if mode == "inbetween":
        pct = round((t or 0.5) * 100)
        lines.append(
            f"Draw the in-between animation drawing of {subject['name']} for frame {frame} "
            f"({seconds:.2f} s) of the shot \"{shot['name']}\". It sits {pct}% of the way from the start drawing to "
            "the end drawing. Every line must belong to the same character model as those two drawings: identical "
            "design, colors, line weight, lighting and size. Move only what the motion requires, following the pose "
            "guide for the exact position of every body part. Keep clothing folds, hair and accessories continuous "
            "between the two drawings."
        )
    else:
        lines.append(
            f"Draw the key animation drawing of {subject['name']} for frame {frame} ({seconds:.2f} s) of the shot "
            f"\"{shot['name']}\"."
        )
    if shot.get("action"):
        lines.append(f"What happens in this shot: {shot['action']}")
    moment = shotplan.moment_at(shot, frame)   # the shot's plan names the story moment this frame belongs to (docs/design.md "Shot plans")
    if moment:
        lines.append(f"This moment: {moment}")
    if limbs:
        lines.append(f"Body check from the 3D rig (left and right are the character's own): {limbs}.")
    if holding and part != "head":
        lines.append(
            f"HELD: in this frame the character holds {'; and '.join(holding)}. The gray block at that hand in the pose "
            "guide shows where the object is and how big: draw the real object there (the attached design, if there is "
            "one), gripped naturally and part of this character's cut-out. Never draw the gray block itself.")
    if lighting:
        lines.append(lighting)
    if expression:
        lines.append(f"Facial expression: {expression}.")
    if mouth and part != "body":
        lines.append(f"Mouth (lip sync: the character is speaking and this frame's sound needs this mouth shape): "
                     f"{mouth}. Draw exactly this mouth shape, keeping the expression above in the rest of the face.")
    lines.append(f"Character design: {subject.get('description') or subject['name']}")
    lines.append(GUIDE_EXPLAINER)
    lines.append(image_list(images))
    shape = "portrait" if size[1] > size[0] else "landscape" if size[0] > size[1] else "square"
    lines.append(
        f"Canvas: {size[0]}x{size[1]} ({shape}), exactly the canvas of the pose guide. This drawing is a cut-out "
        "layer that the studio places into the scene, so the character must have exactly the mannequin's size and "
        "position on this canvas: head where the mannequin's head is, feet where its feet are, and the same empty "
        "margin all around. Do not enlarge the character to fill the canvas. Draw only this character, nothing "
        "else: no background, no other characters, no props unless they are worn or held. Frame the character exactly "
        "as the mannequin is framed on this canvas: in a close-up draw only what the canvas shows, never a smaller "
        "full figure. Where gray layout blocks (counters, walls, railings) stand in front of the mannequin, draw the "
        "character's hidden parts anyway: the studio places those set pieces over the drawing itself."
    )
    if part in PART_RULE:
        lines.append(part_rule(part))
    if layered and part != "body":
        lines.append("FACE ON SEPARATE CELS: the character's " + " and ".join("eyes and brows" if p == "eyes" else p for p in layered)
                     + " are drawn on cels of their own that the studio lays over this drawing, so draw "
                     + " and ".join(LAYERED_FACE[p] for p in layered) + ", in every drawing of this character, whatever the "
                     "words above say about the face.")
    lines.append(_cutout_rule(subject.get("key_color", "#00ff00")))
    lines.append(_style_line(project, style))
    if direction:
        lines.append(f"Additional direction: {direction}")
    if note:
        lines.append(f"Correct these problems from the previous attempt: {note}")
    lines.append("Output exactly one image. No text, labels or watermark.")
    return "\n\n".join(lines)


def face_drawing(subject: dict, shot: dict, frame: int, images: list, *, part: str, state: dict, project=None, style=None,
                 direction: str = "", note: str = "", size=(1536, 1024)) -> str:
    """Prompt for a mouth or eyes drawing (a face part, docs/design.md "Face layers"): a small patch drawn over a close-up of
    the head, laid by the studio over the character's held head drawing. state: faces.state of the frame (shape, expression)."""
    from . import lipsync

    seconds = frame / max(1, shot.get("fps", 24))
    name = "mouth" if part == "mouth" else "eyes and brows"
    shut = part == "eyes" and state["shape"] == "blink"
    ex = state.get("expression") or ""
    if part == "mouth":
        shape = f"“{state['shape']}” ({lipsync.phrase(state['shape'])})"
        looks = ""
    else:
        shape = ""
        looks = "shut in a blink (the lids closed, a curved lash line each, brows as the expression has them)" if shut else \
            "open, looking the way the head faces (the pupils centered)"
    lines = [f"Draw the {name} drawing of {subject['name']} for frame {frame} ({seconds:.2f} s) of the shot \"{shot['name']}\": "
             f"a small cut-out patch of the character's held head drawing, with only the {name} redrawn, that the studio lays "
             f"back over it, so that this one drawing serves every frame that wants the same "
             f"{'mouth shape' if part == 'mouth' else 'eyes'} on that head drawing.",
             part_rule(part, shape=shape, looks=looks)]
    if shot.get("action"):
        lines.append(f"What happens in this shot: {shot['action']}")
    if ex:
        lines.append(f"Facial expression: {ex}. Show it in the {name}.")
    lines.append(f"Character design: {subject.get('description') or subject['name']}")
    lines.append(FACE_EXPLAINER)
    lines.append(image_list(images))
    kind = "portrait" if size[1] > size[0] else "landscape" if size[0] > size[1] else "square"
    lines.append(
        f"Canvas: {size[0]}x{size[1]} ({kind}), a close-up window of the character's face, exactly the canvas of the pose "
        f"guide. The dashed area on the labeled copy marks where the {name} patch goes: draw it there at that size, tilt "
        "and turn, and keep the rest of the canvas empty. Do not enlarge it or move it to fill the canvas. Draw only this "
        "part of this character: no body, no background, no other characters.")
    lines.append(_cutout_rule(subject.get("key_color", "#00ff00")))
    lines.append(_style_line(project, style))
    if direction:
        lines.append(f"Additional direction: {direction}")
    if note:
        lines.append(f"Correct these problems from the previous attempt: {note}")
    lines.append("Output exactly one image. No text, labels or watermark.")
    return "\n\n".join(lines)


def cel_edit(subject: dict, shot: dict, frame: int, images: list, instruction: str, *, size=(1024, 1024), project=None,
             style=None) -> str:
    """Prompt for changing one part of an existing character drawing. The first three attached images are always the edit crop, the
    mask and the whole drawing (Studio.freeze_edit). The image model has no mask parameter: the studio pastes the answer back under the
    mask itself, so what this asks for is the same canvas, the same everything, and one changed part."""
    lines = [f"Edit one part of an existing animation drawing of {subject['name']} (frame {frame} of the shot \"{shot['name']}\"): "
             f"{instruction.strip().rstrip('.')}."]
    if shot.get("action"):
        lines.append(f"What happens in this shot: {shot['action']}")
    moment = shotplan.moment_at(shot, frame)
    if moment:
        lines.append(f"This moment: {moment}")
    lines.append(f"Character design: {subject.get('description') or subject['name']}")
    lines.append(image_list(images))
    lines.append(
        "This is a local edit. Image 1 is the exact picture to edit, Image 2 is the mask of the part to change and Image 3 shows the "
        "whole drawing for context. Change ONLY what the white area of the mask covers, to do what is asked above. Everything outside "
        "the white area must stay exactly as it is in Image 1: the same lines, colors, shading, position, size and crop. Do not move, "
        "scale, redraw, restyle or tidy anything outside it, and add nothing outside it."
    )
    lines.append(
        "Inside the white area, match the rest of the drawing: the same line weight and line color, the same flat cel colors and shadow "
        "tone, and the character's design from the model sheets, so the new part joins the drawing invisibly at the edge of the area. "
        "The studio pastes your picture back into the drawing under the mask, so the canvas, framing and position must be identical "
        "to Image 1."
    )
    shape = "portrait" if size[1] > size[0] else "landscape" if size[0] > size[1] else "square"
    lines.append(f"Canvas: {size[0]}x{size[1]} ({shape}), exactly the canvas of Image 1.")
    lines.append(_cutout_rule(subject.get("key_color", "#00ff00")))
    lines.append(_style_line(project, style))
    lines.append("Output exactly one image. No text, labels, outlines or watermark.")
    return "\n\n".join(lines)


def camera_words(cam: dict, window, frame) -> str:
    """Plain words for where a plate's camera points and how much of the world its canvas spans."""
    import math

    from . import rig

    _r, _u, fwd = rig.camera_basis(cam)
    pitch = math.degrees(math.asin(max(-1.0, min(1.0, fwd[1]))))
    if pitch > 70:
        look = "looks almost straight up into the sky"
    elif pitch > 25:
        look = f"is tilted steeply upward, {pitch:.0f}° above level"
    elif pitch > 6:
        look = f"is tilted slightly upward, {pitch:.0f}° above level"
    elif pitch >= -6:
        look = "is level with the ground"
    else:
        look = f"is tilted downward, {-pitch:.0f}° below level"
    half = math.tan(math.radians(cam.get("fov", 35)) / 2)
    W, H = frame
    vfov = 2 * math.degrees(math.atan(half * window[3] / H))
    hfov = 2 * math.degrees(math.atan(half * window[2] / H))
    low = "a low camera close to the ground, " if cam["pos"][1] < 0.8 else ""
    return (f"Camera: {low}{cam['pos'][1]:.1f} m above the ground; it {look}. The canvas spans about {hfov:.0f}° "
            f"across and {vfov:.0f}° from top to bottom (rectilinear perspective, straight lines stay straight).")


def background(shot: dict, images: list, env: dict | None, project=None, style=None, direction: str = "",
               note: str = "", size=(1536, 1024), furnished=(), camera: str = "", people=(), lighting: str = "",
               moving=()) -> str:
    lines = [f"Paint the background plate for the shot \"{shot['name']}\"."]
    if env:
        lines.append(f"Location: {env['name']}. {env.get('description', '')}")
    if shot.get("action"):
        lines.append(f"Shot context (do not draw the characters): {shot['action']}")
    lines.append(
        "The layout guide shows the shot camera's exact viewpoint: the floor grid gives the ground plane and "
        "horizon, and gray blocks mark where set pieces stand. Match that perspective, horizon height and "
        "placement exactly, but paint finished scenery instead of the blocks and never draw the grid. Leave the "
        "space where characters will stand clear and believable. No people or animals."
    )
    if moving:
        lines.append(
            "These things move in this shot, so they are not part of this still background and are not in the layout "
            f"guide: {', '.join(moving)}. Do not paint them anywhere, not on a counter, a table or the floor, even if the "
            "shot context mentions them: the characters carry them or they are drawn separately.")
    if camera:
        lines.append(camera)
    if lighting:
        lines.append(lighting)
    if people:
        tall = " and ".join(f"{h:.2f} m" for h in people)
        lines.append(
            f"SCALE: the plain gray human figures in the layout guide are the people who will be in this place "
            f"({tall} tall), standing exactly where they will be. Paint every door, counter, machine, vehicle, step "
            "and railing at true size next to them (a door is a little taller than a tall person, a counter reaches "
            "the hip, an arcade cabinet is about head height). Do not paint the figures themselves: leave the "
            "places where they stand as empty set.")
    if furnished:
        lines.append("These layout blocks stand for specific library designs shown in the attached images: "
                     + ", ".join(furnished) + ". Paint each one as its design, at that block's position, size and angle.")
    lines.append(image_list(images))
    shape = "portrait" if size[1] > size[0] else "landscape" if size[0] > size[1] else "square"
    lines.append(f"Canvas: {size[0]}x{size[1]} ({shape}), fill the whole canvas, painted anime background art.")
    lines.append(_style_line(project, style))
    lines.append(BG_STYLE)
    if direction:
        lines.append(f"Additional direction: {direction}")
    if note:
        lines.append(f"Correct these problems from the previous attempt: {note}")
    lines.append("Output exactly one image. No text, labels or watermark.")
    return "\n\n".join(lines)


def prop_cutout(item: dict, obj: dict, shot: dict, images: list, project=None, style=None, direction: str = "",
                note: str = "", size=(1024, 1024)) -> str:
    """Prompt for one set piece drawn as a cut-out layer of a shot."""
    shape = "portrait" if size[1] > size[0] else "landscape" if size[0] > size[1] else "square"
    lines = [
        f"Draw {item['name']} ({item['kind']}) as a cut-out set piece for the shot \"{shot['name']}\".",
        f"Design description: {item.get('description') or item['name']}",
        "The placement guide shows the shot camera's exact viewpoint; the gray block marks where the piece stands. "
        "Draw the finished piece filling exactly that block's position, size and angle, in the camera's perspective. "
        "Never draw the block, the floor grid or any floor.",
        image_list(images),
        f"Canvas: {size[0]}x{size[1]} ({shape}), exactly the canvas of the placement guide. Draw only this piece.",
        _cutout_rule(item.get("key_color", "#00ff00")),
        _style_line(project, style),
    ]
    if direction:
        lines.append(f"Additional direction: {direction}")
    if note:
        lines.append(f"Correct these problems from the previous attempt: {note}")
    lines.append("Output exactly one image. No text, labels or watermark.")
    return "\n\n".join(lines)
