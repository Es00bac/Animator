"""What the image model is given, in plain words.

A drawing job carries the words (its prompt) and the numbered pictures that `Studio.freeze` chose. `Studio.job_inputs` returns
them as stored, or as they would be chosen now for a job that has not started; this module says in plain words what each
picture is for and what each paragraph of the prompt is. It works from the label prefixes `freeze` writes and the paragraphs
`prompts.py` builds. A label or paragraph it does not recognise is still shown, only without an explanation.

Keep the two tables in step with `Studio.freeze` and `prompts.py`: tests/test_sees.py classifies every label and paragraph a real
job produces. Nothing here promises a result: the pictures and words improve the model's consistency, they do not guarantee it.
"""

import re

# One entry per kind of picture, in the order a drawing job attaches them:
#   (kind, pattern the label starts with, short name, why it is given, the model is told not to draw it)
# The name and the explanation may use the pattern's named groups. Explanations are one line, in words a person who
# is not an animator understands. First match wins.
IMAGE_KINDS = [
    ("start", r"START drawing \(frame (?P<f>\d+)\)", "Start drawing, frame {f}",
     "Where the movement begins: the approved drawing, already placed on this canvas where it belongs.", False),
    ("end", r"END drawing \(frame (?P<f>\d+)\)", "End drawing, frame {f}",
     "Where the movement ends: the approved drawing, placed on this canvas where it belongs.", False),
    ("neighbour", r"Approved drawing of this character at frame (?P<f>\d+) \((?P<when>earlier|later)",
     "Neighbouring drawing, frame {f}",
     "A nearby approved drawing of the same character ({when} in the shot), so design, line and colour stay the same.", False),
    ("sheet", r"Model sheet of (?P<who>.+?), (?P<view>[\w ]+) view", "Model sheet, {view} view",
     "The approved design of {who} from this angle: the reference for face, hair, body and colours.", False),
    ("pose_guide", r"POSE GUIDE", "Pose guide",
     "A 3D mannequin posed for this frame, seen through the shot camera: where every limb and the head go.", False),
    ("held_design", r"Design of the held (?P<who>.+?), (?P<view>[\w ]+) view", "Design of what is held, {view} view",
     "The approved design of {who}, which the character holds in this frame: it is drawn in the hand as this.", False),
    ("motion", r"MOTION STRIP.*?frames (?P<a>\d+)-(?P<b>\d+)", "Motion strip, frames {a} to {b}",
     "The mannequin over the frames around this one, so the model sees where each limb comes from and where it goes.", True),
    ("overlay", r"The (?P<word>start|end|earlier|later) drawing \(frame (?P<f>\d+)\) with ITS mannequin",
     "{word} drawing (frame {f}) with its mannequin",
     "That drawing with its mannequin laid over it, showing which mannequin part is which part of the body.", False),
    ("labeled", r"LABELED copy", "Labeled pose guide",
     "The pose guide with left and right marked and arrows from where each hand and foot was to where it goes.", True),
    ("light", r"LIGHT STUDY", "Light study",
     "The mannequin lit by this shot's lights, so the character is lit the same way on every frame.", False),
    ("turnaround", r"The SAME POSE from three more angles", "The same pose, three more angles",
     "Three-quarter, side and from above: which arm and leg are nearer the camera and how the body twists.", True),
    ("backdrop", r"The background behind the character", "Backdrop",
     "The set behind the character, only to judge scale, perspective and light.", True),
    ("style", r"Art style reference", "Art style",
     "A sample of the project's look (line, colour and shading). Only the style is meant to be copied.", False),
    ("edit_crop", r"EDIT CROP of (?P<who>.+?), frame (?P<f>\d+)", "The part to change",
     "The exact piece of the approved drawing to edit, cut around the marked area with some of its surroundings. Only the marked area may change.", False),
    ("edit_mask", r"MASK of the edit", "The mask",
     "White is the only area that may change; black must stay exactly as it is. The studio also keeps everything outside it itself.", True),
    ("edit_whole", r"WHOLE DRAWING with the area to change outlined", "The whole drawing, area outlined",
     "The whole drawing with the part to change outlined in magenta, so the model sees where the crop belongs and what is around it.", True),
    ("part", r"The character's (?P<part>\w+) drawing on its own layer \(frame (?P<f>\d+)\)", "The {part} drawing, frame {f}",
     "This character is drawn in layers. This is another layer's drawing, placed on this canvas: a new head or body has to join it; a mouth or eyes drawing is a patch of it, copied exactly except for the feature that changes.", False),
    ("expressions", r"EXPRESSION SHEET of (?P<who>.+?):", "Expression sheet",
     "The approved faces of {who} in each expression, so the face drawn here has the mood the frame asks for.", False),
    ("mouths", r"MOUTH SHAPES of (?P<who>.+?) \(", "Mouth shapes",
     "The approved mouth shapes of {who}, labeled, so the mouth drawn is the one the sound needs.", False),
    ("hands", r"HANDS of (?P<who>.+?) in common poses", "Hands",
     "The approved hands of {who} in common poses, so the hands drawn have the right fingers, skin and sleeves.", False),
    ("face_area", r"FACE AREA copy", "Face area",
     "The close-up pose guide with a dashed outline round the patch to draw: where the mouth or eyes go, how big and how tilted.", True),
    ("layout", r"LAYOUT GUIDE", "Layout guide",
     "The set blocked out from the shot camera: floor grid, horizon and gray blocks where things stand.", False),
    ("painted", r"ALREADY PAINTED", "Neighbouring background plates",
     "Background plates already painted next to this one, so the new one carries on without a seam.", False),
    ("location", r"Location reference “(?P<who>.+?)”, (?P<view>[\w ]+) view", "Location, {view} view",
     "An approved view of the place being painted: its architecture, materials and palette to follow.", False),
    ("block_design", r"Design of the (?P<shape>\w+) block “(?P<block>.+?)”: (?P<item>.+?) \(", "Design for the block “{block}”",
     "The library design this gray block stands for ({item}), painted at the block's place, size and angle.", False),
    ("prop_design", r"Design of (?P<who>.+?), (?P<view>[\w ]+) view — exact design", "Design, {view} view",
     "The approved design of {who} from this angle, to be followed exactly.", False),
    ("placement", r"PLACEMENT GUIDE", "Placement guide",
     "A gray block showing where, how large and at what angle the piece goes in the shot.", False),
    ("hero", r"Approved (?P<view>[\w ]+) view of (?P<who>.+?) — the source of truth", "Approved {view} view",
     "The first approved view of this design, the source of truth that the other views are drawn from.", False),
    ("sibling", r"Approved (?P<view>[\w ]+) view of (?P<who>.+)", "Approved {view} view",
     "Another approved view of the same design, so the new view stays consistent with it.", False),
    ("parent", r"(?P<kind>\w+) reference “(?P<who>.+?)”, (?P<view>[\w ]+) view", "{kind} “{who}”, {view} view",
     "A part this design is made from, to be copied exactly (cut, colour, pattern, fit).", False),
]
_IMAGE_KINDS = [(k, re.compile(p, re.S), n, w, r) for k, p, n, w, r in IMAGE_KINDS]
GHOSTS = " Faint ghosts mark the start and end poses."


def kind_names() -> list:
    """Every kind `describe_image` can answer, "other" (a label it does not recognise) included."""
    return [k for k, *_ in IMAGE_KINDS] + ["other"]


def describe_image(label: str) -> dict:
    """{"kind", "name", "why", "reading_only"} for one picture, from its label."""
    for kind, rx, name, why, reading_only in _IMAGE_KINDS:
        m = rx.match(label or "")
        if m:
            g = m.groupdict()
            if g.get("word"):
                g["word"] = g["word"].capitalize()
            text = why.format(**g)
            if kind == "pose_guide" and "ghosts" in label:
                text += GHOSTS
            return {"kind": kind, "name": name.format(**g), "why": text, "reading_only": reading_only}
    short = re.split(r"\s+[—:]\s+|\.\s", label or "", maxsplit=1)[0].strip()
    return {"kind": "other", "name": short[:60] + ("…" if len(short) > 60 else "") or "Picture",
            "why": "A picture the studio attached for the model to look at.", "reading_only": False}


# The paragraphs of a prompt, by what they start with. (pattern, plain title). First match wins.
PROMPT_PARTS = [
    (r"Attached images, in order:|No images are attached", "The pictures, numbered"),
    (r"Draw the (?:key|in-between) animation drawing|Create one reference image|Paint the background plate|"
     r"Draw .+ as a cut-out set piece|Draw the (?:mouth|eyes and brows) drawing of|Edit one part of an existing animation drawing", "The job"),
    (r"This is a local edit", "What to change, and what to leave alone"),
    (r"Inside the white area, match", "Matching the drawing"),
    (r"Draw the character's base body design|Draw the character exactly as the description says", "What to draw"),
    (r"This is a combination of existing approved designs", "What it is made from"),
    (r"This is a variation of the referenced location", "What it varies"),
    (r"What happens in this shot:|Shot context \(", "What happens in the shot"),
    (r"This moment:", "The moment of the story"),
    (r"Body check from the 3D rig", "The pose in words (from the 3D rig)"),
    (r"HELD:", "What the character holds"),
    (r"These things move in this shot", "Things that move (left out of the background)"),
    (r"LIGHTING", "Lighting"),
    (r"Facial expression:", "Expression"),
    (r"Mouth \(lip sync", "Mouth shape (lip sync)"),
    (r"FACE ON SEPARATE CELS:", "Face drawn on cels of its own"),
    (r"Character design:|Design description:", "The design"),
    (r"Body:", "Body proportions"),
    (r"View:", "The view wanted"),
    (r"Location:", "Location"),
    (r"The pose guide is a (?:jointed mannequin|close-up of the jointed mannequin)", "How to read the pose guide"),
    (r"The layout guide shows|The placement guide shows", "How to read the guide"),
    (r"Camera:", "Camera"),
    (r"SCALE:", "Scale"),
    (r"These layout blocks stand for", "Set pieces from the library"),
    (r"Canvas:", "Canvas"),
    (r"Even, neutral studio lighting|Fill the whole frame", "Framing"),
    (r"SPLIT CEL:", "Split drawing"),
    (r"Background: a perfectly flat", "Flat background colour (removed afterwards)"),
    (r"Treat approved references as the source of truth", "Rule about the references"),
    (r"High-end Japanese animation", "Style"),
    (r"TV anime background art", "Background style"),
    (r"Additional direction:", "Extra direction"),
    (r"Correct these problems", "Corrections from the last attempt"),
    (r"Output exactly one image", "Output"),
]
_PROMPT_PARTS = [(re.compile(p, re.S), t) for p, t in PROMPT_PARTS]


def prompt_parts(prompt: str) -> list:
    """The prompt as its paragraphs, each with a plain title where it is recognised: [{"title", "text"}]. Joining the texts
    with a blank line gives the prompt back exactly."""
    out = []
    for block in (prompt or "").split("\n\n"):
        title = next((t for rx, t in _PROMPT_PARTS if rx.match(block)), None)
        out.append({"title": title, "text": block})
    return out if prompt else []


PHRASE = {"review": "needs approval first", "running": "is being drawn", "queued": "is in line to be drawn",
          "waiting": "is waiting too", "rejected": "was rejected and needs a redraw", "failed": "failed and needs a retry",
          "cancelled": "was cancelled", "planned": "has not been requested yet", "missing": "has not been requested yet"}


def waiting_text(what: str, status: str) -> str:
    """One plain sentence about something a job waits for: "Mara · side view needs approval first"."""
    return f"{what} {PHRASE.get(status, 'is not ready')}"
