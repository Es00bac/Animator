"""Library kinds, reference-sheet views, and default shapes of project documents.

Collections in the store:
  assets    library items (characters, outfits, props, environments, composites ...)
  projects  a film or episode: ordered shots and global look
  shots     one continuous camera setup: cast, rig keys, cameras, layers, transitions, sound cues (`audio`)
  scenes    one continuous action filmed by several cameras; its shots share its cast, set, lights and sound
  drawings  one generated image placed on a cel/background layer at one frame
  jobs      a frozen generation request and its outcome: an image (reference, key, in-between, background, prop) or a
            take of a sound cue (type "audio", see animator/audio.py)
  voice_designs  voice previews designed from a description, to audition and keep as a character's voice
  scripts   the screenplay of a project (Fountain text and a version; animator/script.py), script_versions its history
  notes     review annotations pinned to a shot, frame, layer or region
  agents    registry of agent sessions (directors and image workers)
  settings  the single "studio" settings document
"""

from .store import new_id

# Each kind lists the views its reference sheet needs. The first view is the "hero" view.
# A view is (key, label, how to draw it).
VIEW_SPECS = {
    "character": [
        ("front", "Front", "full body, standing straight, facing the viewer, arms relaxed slightly away from the body"),
        ("side", "Side", "full body, exact left profile, standing straight, arms relaxed"),
        ("back", "Back", "full body, seen directly from behind, standing straight, arms relaxed"),
        ("three_quarter_bust", "3/4 bust", "head and shoulders, three-quarter view turned toward the viewer's left, neutral expression"),
    ],
    "composite": [
        ("front", "Front", "full body, standing straight, facing the viewer, arms relaxed slightly away from the body"),
        ("side", "Side", "full body, exact left profile, standing straight, arms relaxed"),
        ("back", "Back", "full body, seen directly from behind, standing straight, arms relaxed"),
        ("three_quarter_bust", "3/4 bust", "head and shoulders, three-quarter view turned toward the viewer's left, neutral expression"),
    ],
    "outfit": [
        ("front", "Front", "the garments only, shown from the front on an invisible ghost mannequin, no person, no head, no skin"),
        ("back", "Back", "the garments only, shown from behind on an invisible ghost mannequin, no person, no head, no skin"),
    ],
    "accessory": [
        ("front", "Front", "the item alone, product view from the front, centered"),
        ("side", "Side", "the item alone, product view from the side, centered"),
    ],
    "prop": [
        ("front", "Front", "the object alone, straight-on front view, centered, whole object visible"),
        ("three_quarter", "3/4", "the object alone, three-quarter view from slightly above, centered, whole object visible"),
    ],
    "furniture": [
        ("front", "Front", "the piece alone, straight-on front view, centered, whole piece visible"),
        ("three_quarter", "3/4", "the piece alone, three-quarter view from slightly above, centered, whole piece visible"),
    ],
    "architecture": [
        ("exterior", "Exterior", "a representative building in this architectural style, eye-level three-quarter exterior view"),
        ("detail", "Details", "a style sheet of characteristic details: windows, doors, trim, materials and roofline"),
    ],
    "environment": [
        ("establishing", "Establishing", "wide establishing view of the location, empty of characters, eye level"),
        ("reverse", "Reverse angle", "the same location seen from the opposite direction, empty of characters, eye level"),
    ],
    "style": [
        ("sample", "Style sample", "a style sample: a simple scene with one generic figure demonstrating line, color and shading"),
    ],
}
KINDS = list(VIEW_SPECS)
# Kinds whose sheets are drawn on a transparent background (cut-out references).
CUTOUT_KINDS = {"character", "composite", "outfit", "accessory", "prop", "furniture"}
LAYER_KINDS = ["background", "cel", "vector", "image", "guide"]
BLENDS = ["normal", "multiply", "screen", "add"]
EASES = ["linear", "ease_in", "ease_out", "ease_in_out", "hold"]
# Transform properties that can be keyframed on a layer.
LAYER_PROPS = ["x", "y", "scale_x", "scale_y", "rotation", "skew_x", "skew_y", "opacity"]
CAMERA2D_PROPS = ["pan_x", "pan_y", "zoom", "rotation"]
ID_PREFIX = {"assets": "ast", "projects": "prj", "shots": "sht", "drawings": "drw", "jobs": "job",
             "notes": "note", "agents": "agt"}


# Detail sheets a character may also have (asked for on their own, drawn from the approved front view): what the face does
# in each expression, the mouth shapes lip sync uses (lipsync.SHAPES, by their names) and the hands in common poses. A drawing
# job shows one only when its frame needs it (an expression, a spoken line, a hand shape).
_DETAILS = [
    ("expressions", "Expressions", "one sheet: six head-and-shoulders drawings of the character in a 3 x 2 grid, all the same "
     "size and the same three-quarter angle, each with a small plain label under it: neutral, happy, sad, angry, surprised, "
     "worried; the same face, hair and colors as the approved views, clean cel lines and flat colors on a plain light background"),
    ("mouths", "Mouth shapes", "one sheet: seven close-ups of the character's lower face from the front in a 4 x 2 grid, the "
     "same size and angle, each with a small plain label under it: rest (lips together, relaxed), closed (M B P, lips pressed), "
     "small (slightly open), wide (A, open wide), round (O U W, lips rounded), teeth (F V, upper teeth on the lower lip), ee "
     "(E I, wide with teeth showing); the same face and colors as the approved views, clean cel lines, plain light background"),
    ("hands", "Hands", "one sheet: the character's hands in a grid, each with a small plain label: left and right hand relaxed, "
     "open with fingers spread, fist, pointing, gripping, seen from the back of the hand; five fingers on every hand (four "
     "fingers and a thumb), the same skin, gloves, rings or sleeves as the approved views, clean cel lines, plain light background"),
]
DETAIL_SPECS = {"character": _DETAILS, "composite": _DETAILS}


def view_keys(kind: str) -> list:
    return [v[0] for v in VIEW_SPECS.get(kind, [])]


def detail_keys(kind: str) -> list:
    return [v[0] for v in DETAIL_SPECS.get(kind, [])]


def view_spec(kind: str, key: str):
    for v in VIEW_SPECS.get(kind, []) + DETAIL_SPECS.get(kind, []):
        if v[0] == key:
            return v
    return None


def new_asset(kind: str, name: str, description: str = "", **extra) -> dict:
    if kind not in VIEW_SPECS:
        raise ValueError(f"unknown kind {kind!r}; use one of {', '.join(KINDS)}")
    if not name.strip():
        raise ValueError("an asset needs a name")
    asset = {
        "id": new_id("ast"),
        "kind": kind,
        "name": name.strip(),
        "description": description.strip(),
        "tags": [],
        "parents": [],          # ids this asset is derived from (composite parts, variant source)
        "style_id": None,       # optional style asset whose sample is passed as a reference
        "key_color": "#00ff00",  # chroma key used when the model ignores transparency
        "views": {k: {"approved": None, "history": []} for k in view_keys(kind)},
        "created_by": "user",
    }
    if kind in ("character", "composite"):
        asset["body"] = {"height_m": 1.7, "head_scale": 1.0, "build": 1.0}
    asset.update({k: v for k, v in extra.items() if v is not None})
    return asset


def asset_ready(asset: dict) -> bool:
    """Every view has an approved image."""
    return all(v.get("approved") for v in asset.get("views", {}).values())


def new_project(name: str, description: str = "", **extra) -> dict:
    project = {
        "id": new_id("prj"),
        "name": name.strip() or "Untitled",
        "description": description,
        "style_id": None,
        "fps": 24,
        "width": 1920,
        "height": 1080,
        "shots": [],
    }
    project.update({k: v for k, v in extra.items() if v is not None})
    return project


def new_shot(project: dict, name: str, action: str = "", duration_frames: int = 72, **extra) -> dict:
    shot = {
        "id": new_id("sht"),
        "project_id": project["id"],
        "name": name.strip() or "Shot",
        "action": action,                # what happens, in words; drives frame prompts
        "fps": project.get("fps", 24),
        "width": project.get("width", 1920),
        "height": project.get("height", 1080),
        "duration": int(duration_frames),  # frames; frame indices 0 .. duration-1
        "environment_id": None,
        # 3D staging camera: the viewpoint of pose guides and therefore of the drawings.
        "camera3d": {"keys": [{"f": 0, "pos": [0, 1.4, 6.0], "target": [0, 1.0, 0], "fov": 35, "ease": "ease_in_out"}]},
        # 2D compositing camera: pans, zooms and roll applied over the layers (multiplane).
        "camera": {"keys": [{"f": 0, "pan_x": 0, "pan_y": 0, "zoom": 1.0, "rotation": 0, "ease": "ease_in_out"}]},
        "objects": [],     # layout blocks: {id,name,shape:box|cylinder|sphere,pos,size,rot_y,color,asset_id} and, when a block
                           # moves, keys [{f,pos,rot,ease}] and holds [{cast_id,joint,from,to,offset,rot}] (rig.object_at)
        "cast": [],        # {id,asset_id,name,body,keys:[pose keys],layer_id}
        "audio": [],       # sound cues (animator/audio.py): dialogue, effects, music, ambience at start frames
        "layers": [],      # bottom to top
        "transition_in": {"type": "cut", "frames": 0},
        "transition_out": {"type": "cut", "frames": 0},
    }
    shot.update({k: v for k, v in extra.items() if v is not None})
    return shot


def new_layer(kind: str, name: str, **extra) -> dict:
    if kind not in LAYER_KINDS:
        raise ValueError(f"unknown layer kind {kind!r}; use one of {', '.join(LAYER_KINDS)}")
    layer = {
        "id": new_id("lyr"),
        "kind": kind,
        "name": name or kind.title(),
        "visible": True,
        "opacity": 1.0,
        "blend": "normal",
        # How strongly the 2D camera moves this layer: 1 = with the stage, <1 = far away, 0 = fixed to screen.
        "parallax": 1.0,
        # Drawing cadence for this layer: 1 = on ones, 2 = on twos, 3 = on threes.
        "step": 2,
        # Image placement: "cover" fills the frame, "contain" fits inside, "none" uses pixel size.
        "fit": "cover",
        "anchor": [0.5, 0.5],
        "transform": {
            "base": {"x": 0, "y": 0, "scale_x": 1, "scale_y": 1, "rotation": 0, "skew_x": 0, "skew_y": 0, "opacity": 1},
            "keys": {},  # prop -> [{f, v, ease}]
        },
        "effects": [],   # {type:"shake",amplitude,frequency,start,end} | {type:"flash",f,frames,color}
        "cycle": None,   # {start, end, until}: re-expose drawings in [start,end) repeatedly until `until`
        "blob": None,    # background/image layers: a still image
        "cast_id": None,  # cel layers: the cast member drawn on this layer
        # Cel layers: conform each new drawing to the rig's size and foot position (times register_k).
        "register": True,
        "register_k": 1.0,
        # Cel layers: carry a held drawing along with the rig (its pelvis and neck) until the next drawing shows.
        "carry": False,
        # Background/image layers: {camera, depth} pins the plate in the 3D world (a camera-mapped plate), and
        # motion_blur (a fraction of a frame) smears it while the staging camera turns.
        "projection": None,
        "motion_blur": 0.0,
        # Image layers: {layer_id, objects, grow} shows that background layer only where those layout blocks are (a
        # holdout), so set pieces painted in the plate can stand in front of the characters.
        "matte": None,
        "shapes": [],    # vector layers
        # Vector layers made by title_add: {template, text, style, start, end, ...} the shapes are built from (animator/titles.py).
        "title": None,
    }
    layer.update({k: v for k, v in extra.items() if v is not None})
    return layer


def new_cast(asset: dict, name: str | None = None) -> dict:
    body = dict(asset.get("body") or {"height_m": 1.7, "head_scale": 1.0, "build": 1.0})
    return {
        "id": new_id("cst"),
        "asset_id": asset["id"],
        "name": name or asset["name"],
        "body": body,
        "markers": list(asset.get("markers") or []),
        "keys": [],   # [{f, root:{pos:[x,y,z], yaw}, joints:{name:[x,y,z]}, expression, ease}]
        "layer_id": None,
    }


def new_note(shot_id: str, text: str, frame: int | None = None, **extra) -> dict:
    note = {
        "id": new_id("note"),
        "shot_id": shot_id,
        "frame": frame,
        "frame_end": None,
        "layer_id": None,
        "x": None, "y": None,      # normalized position on the frame, if pinned to a region
        "verdict": "fix",          # good | fix | idea | question
        "text": text,
        "author": "user",
        "status": "open",          # open | resolved
        "replies": [],
    }
    note.update({k: v for k, v in extra.items() if v is not None})
    return note


# Design workspaces: where each kind of thing is made. A director conversation opened in a workspace may only create and
# edit those kinds there; items remember the workspace they came from (asset["workspace"]).
# The Script workspace is a desk, not a place where things live: its conversation may create every kind (it breaks the
# screenplay down into the production), but an item made there belongs to the design workspace of its kind.
WORKSPACES = {
    "character": ("character", "composite"),
    "outfit": ("outfit",),
    "accessory": ("accessory",),
    "prop": ("prop", "furniture"),
    "environment": ("environment", "architecture"),
    "style": ("style",),
    "script": tuple(KINDS),
}
DESKS = ("script",)
