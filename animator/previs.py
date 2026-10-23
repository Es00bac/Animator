"""Previs: the approval gate between a staged, animated shot and every drawing made for it (docs/design.md "Previs").

A shot is staged and animated completely in 3D first (the cast's pose keys, layout blocks, staging camera, lights) and plays as
an animatic. Nothing is drawn for it until the person has watched that animatic and approved it. This module only decides what
"the same staging" means: a fingerprint of everything the drawings of a shot depend on, in five parts that are hashed on their
own so an approval that no longer holds can say what changed. The service layer (studio_previs.py) stores the approval and
applies the gate.

What the fingerprint covers:
  poses    each cast member's pose keys, body and markers (not its name, its layer or which library item plays it: staging is
           approved first and the character is recast as its composite before drawing; nor its blinks, a detail of the
           performance like the sound)
  set      the layout blocks (not their names)
  lights   the light rig, the look (sky, fog, bloom) and the cast's palettes: the colour and mood of the lit animatic
  cameras  the staging camera's keys
  frames   the shot's length, frame rate and size, and where it starts in its scene
Not covered: the action text, layers, the 2D camera move, transitions, sound and the environment: none of them moves the
staged animation the person watched.

It is worked out from the stored documents as they are, without copying them (a heavy shot is hundreds of pose keys): a shot linked
to a scene sees the scene's cast, set and lights and its linked camera, which `staging` reads in the scene's own frames (what
scenes.resolve would shift by the shot's start); the start is part of `frames`, so shifted and unshifted say the same thing.
The numbers of a stored fingerprint are the person's approvals: changing what is hashed or how asks every approval again.
"""

import hashlib
import json

from . import lit

PARTS = ("poses", "set", "lights", "cameras", "frames")
# How each part is named to the person: "the cameras and poses changed".
WORDS = {"poses": "poses", "set": "set", "lights": "lights", "cameras": "cameras", "frames": "length or size"}
# The job types that are drawings of a shot. They wait for the previs; reference sheets (no shot) and takes of sound never do.
GATED = ("key", "inbetween", "background", "prop")
_NUM = (float, int)


def _norm(v):
    """The value with every number a float rounded to 4 decimals, so 5, 5.0 and 5.00001 are the same staging (a list of numbers,
    which is most of a pose key, is done in one go rather than a call per number)."""
    t = type(v)
    if t is float:
        return round(v, 4) + 0.0   # + 0.0: no negative zero
    if t is int:
        return float(v)
    if t is dict:
        return {k if type(k) is str else str(k): _norm(x) for k, x in v.items()}
    if t is list or t is tuple:
        if all(type(x) in _NUM for x in v):
            return [round(x, 4) + 0.0 for x in v]
        return [_norm(x) for x in v]
    if t is str or t is bool or v is None:
        return v
    return str(v)


def digest(obj) -> str:
    raw = json.dumps(_norm(obj), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _by_id(items, drop=()):
    return sorted(({k: v for k, v in it.items() if k not in drop} for it in items or []), key=lambda it: str(it.get("id") or ""))


def staging(doc: dict, scene: dict | None = None) -> dict:
    """What the drawings of a stored shot depend on, as stored (nothing is copied): {cast, objects, lights, cameras (the staging
    camera's keys), start (where the shot starts in its scene, 0 without one)}. `scene` is the stored scene the shot is linked to."""
    ln = doc.get("scene") if scene is not None else None
    if not ln:
        return {"cast": doc.get("cast"), "objects": doc.get("objects"), "lights": doc.get("lights"), "look": doc.get("look"),
                "cameras": (doc.get("camera3d") or {}).get("keys"), "start": 0}
    cam = next((c for c in scene.get("cameras") or [] if c.get("id") == ln.get("camera_id")), None)
    start = int(ln.get("start") or 0)
    cut = next((c for c in scene.get("cuts") or [] if c.get("camera_id") == ln.get("camera_id") and int(c.get("start", -1)) == start), None) or {}
    # (a cut may have a light rig and a look of its own over its range: scenes.resolve)
    return {"cast": scene.get("cast"), "objects": scene.get("objects"), "lights": cut.get("lights") or scene.get("lights"),
            "look": lit.over_look(scene.get("look"), cut.get("look")),
            "cameras": cam.get("keys") if cam else (doc.get("camera3d") or {}).get("keys"), "start": start}


def _shared(cast, objects) -> dict:
    return {"poses": digest(_by_id(cast, drop=("layer_id", "name", "asset_id", "blinks", "palette"))),
            "set": digest(_by_id(objects, drop=("name",)))}


def scene_parts(scene: dict) -> dict:
    """The digests every cut of a scene shares: {poses, set}. A scene's cast is the heaviest thing hashed (an episode scene: a
    megabyte of pose keys, a second to hash) and it has dozens of cuts, so the studio works these out once per revision of the
    scene and hands them to `parts`. (A cut may light itself, so its lights are hashed with the cut.)"""
    return _shared(scene.get("cast"), scene.get("objects"))


def parts(doc: dict, scene: dict | None = None, shared: dict | None = None) -> dict:
    """{part: digest} of a stored shot (and the stored scene it is linked to, if any). `shared` is scene_parts(scene) when the
    caller keeps it; it is used only for a shot linked to that scene, and gives the same digests as working them out here."""
    st = staging(doc, scene)
    common = shared if shared is not None and scene is not None and doc.get("scene") else _shared(st["cast"], st["objects"])
    palettes = {m.get("id"): m["palette"] for m in st["cast"] or [] if m.get("palette")}
    return {
        "poses": common["poses"],
        "set": common["set"],
        # the light rig, and with it the look (sky, fog, bloom) and the costume colors of the lit animatic: a shot with neither
        # keeps the digest it always had
        "lights": digest({"lights": st["lights"] or [], "look": st["look"], "palettes": palettes}) if st["look"] or palettes
        else digest(st["lights"] or []),
        "cameras": digest(st["cameras"] or []),
        "frames": digest([doc.get("duration"), doc.get("fps"), doc.get("width"), doc.get("height"), st["start"]]),
    }


def signature(p: dict) -> str:
    return digest([p.get(k) for k in PARTS])


def fingerprint(doc: dict, scene: dict | None = None, shared: dict | None = None) -> dict:
    """{"signature", "parts"} of a stored shot: what an approval records and what it is compared with."""
    p = parts(doc, scene, shared)
    return {"signature": signature(p), "parts": p}


def changed(old: dict | None, new: dict) -> list:
    """The parts (in PARTS order) that differ between an approved fingerprint's parts and the current ones."""
    return [k for k in PARTS if (old or {}).get(k) != new.get(k)]


def words(names) -> str:
    """["cameras", "poses", "set"] -> "cameras, poses and set" (the names as WORDS gives them)."""
    out = [WORDS.get(n, n) for n in names]
    return ", ".join(out[:-1]) + (" and " if len(out) > 1 else "") + out[-1] if out else ""
