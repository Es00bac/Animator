"""Scenes: one continuous piece of action filmed by several cameras (docs/design.md "Scenes and cameras").

A scene holds the action in scene frames: cast (with their pose keys), layout blocks, lights, environment and a list
of cameras (each with staging-camera keys); a cut list picks which camera is live over which frames. A shot linked to a
scene ({"scene": {"id", "camera_id", "start"}}) is the stretch [start, start + duration) of that scene through one
camera: it keeps its own layers and drawings (they depend on the camera), and borrows everything else from the scene.

`resolve` returns the shot as every other part of the studio expects it (cast keys, light keys and camera keys shifted
into shot frames, each cast member's cel layer from the shot's cast_layers); `split` writes such a view back: the action
to the scene (shifted back into scene frames), the shot's own fields to the shot. Unlinked shots pass through untouched.
"""

import copy
import json

from . import lit, model
from .store import new_id

SCENE_FIELDS = ("cast", "objects", "lights", "environment_id", "audio", "look")   # (look: docs/design.md "Lit look")


def camera_name(scene: dict, wanted: str = "") -> str:
    """A name for a new camera: the wanted one (which no other camera of the scene may have), else the first free
    "Camera A", "Camera B"..."""
    taken = {c["name"].strip().lower() for c in scene.get("cameras") or []}
    wanted = " ".join((wanted or "").split())
    if wanted:
        if wanted.lower() in taken:
            raise ValueError(f"this scene already has a camera called {wanted!r}")
        return wanted
    n = 0
    while True:
        name = f"Camera {chr(ord('A') + n) if n < 26 else n + 1}"
        if name.lower() not in taken:
            return name
        n += 1


def new_scene(project: dict, name: str, duration: int) -> dict:
    cam = {"id": new_id("cam"), "name": "Camera A",
           "keys": [{"f": 0, "pos": [0, 1.4, 6.0], "target": [0, 1.0, 0], "fov": 35, "ease": "ease_in_out"}]}
    return {"id": new_id("scn"), "project_id": project["id"], "name": name.strip() or "Scene",
            "duration": int(duration), "fps": project.get("fps", 24), "width": project.get("width", 1920),
            "height": project.get("height", 1080), "environment_id": None, "cast": [], "objects": [], "lights": [],
            "audio": [], "cameras": [cam], "cuts": [{"camera_id": cam["id"], "start": 0, "end": int(duration)}]}


def _shift_keys(keys, d):
    out = []
    for k in keys or []:
        k = dict(k)
        k["f"] = k["f"] + d
        out.append(k)
    return out


def _shift_lights(lights, d):
    out = []
    for L in lights or []:
        L = dict(L)
        if L.get("keys"):
            L["keys"] = _shift_keys(L["keys"], d)
        out.append(L)
    return out


def _shift_objects(objects, d):
    """Layout blocks with the frames of their keys and holds moved by d (a hold that never lets go keeps no end)."""
    out = []
    for o in objects or []:
        o = dict(o)
        if o.get("keys"):
            o["keys"] = _shift_keys(o["keys"], d)
        if o.get("holds"):
            o["holds"] = [{**h, "from": h["from"] + d, "to": None if h.get("to") is None else h["to"] + d} for h in o["holds"]]
        out.append(o)
    return out


def _shift_cues(cues, d):
    """Sound cues moved by d frames: a scene's cues are in scene frames, a linked shot sees them in its own."""
    out = []
    for c in cues or []:
        c = dict(c)
        c["start"] = c["start"] + d
        out.append(c)
    return out


def link(shot: dict) -> dict | None:
    return shot.get("scene") if shot else None


def cut_of(scene: dict, ln: dict) -> dict | None:
    """The cut a linked shot is: the one with the shot's camera and first frame (a shot is tied to both)."""
    start = int(ln.get("start") or 0)
    return next((c for c in scene.get("cuts") or [] if c.get("camera_id") == ln.get("camera_id") and int(c.get("start", -1)) == start), None)


def resolve(store, shot: dict | None, fresh: bool = False) -> dict | None:
    """The shot with its scene's action, in shot frames (for a linked shot a copy that shares nothing with `shot` or with any
    stored document; the shot itself otherwise). The scene is parsed afresh from the store here and nothing else holds it, so
    its parts go into the view as they are: copying a whole episode scene (a megabyte of pose keys) cost a second a read."""
    ln = link(shot)
    if not ln:
        return shot
    sc = store.get("scenes", ln["id"])
    if not sc:
        return shot
    start = int(ln.get("start") or 0)
    # fresh: the caller parsed `shot` from the store just now and keeps nothing of it, so the view may be it (a shot whose vector layers
    # hold thousands of shapes is megabytes, and copying it took a second a read)
    out = dict(shot) if fresh else copy.deepcopy(shot)
    layers = shot.get("cast_layers") or {}
    out["cast"] = []
    for m in sc.get("cast") or []:
        m["keys"] = _shift_keys(m.get("keys"), -start)
        if m.get("blinks"):
            m["blinks"] = [b - start for b in m["blinks"]]   # (frames like the keys: scene frames in the scene, shot frames here)
        m["layer_id"] = layers.get(m["id"])
        out["cast"].append(m)
    out["objects"] = _shift_objects(sc.get("objects") or [], -start)   # (keys and holds are in frames)
    cut = cut_of(sc, ln) or {}   # (a cut may have a light rig and look of its own: spotlights, flashes; docs/design.md "Lit look")
    out["lights"] = _shift_lights(cut.get("lights") or sc.get("lights") or [], -start)
    look = lit.over_look(sc.get("look"), cut.get("look"))
    if look:
        out["look"] = look
    else:
        out.pop("look", None)
    out["audio"] = _shift_cues(sc.get("audio") or [], -start)  # every cue, even before or after this shot
    out["environment_id"] = sc.get("environment_id")
    cam = next((c for c in sc.get("cameras") or [] if c["id"] == ln.get("camera_id")), None)
    if cam:
        out["camera3d"] = {"keys": _shift_keys(cam["keys"], -start)}
    return out


def split(store, view: dict) -> dict:
    """Write a resolved view back: the action to its scene, the rest to the shot. Returns the stored shot document.
    Every other shot of the scene gets a cel layer for any cast member it does not have yet.

    The scene is written only when its action changed: a change to the shot's own layers or notes leaves the scene (an
    episode scene is a megabyte of pose keys) and everything kept under its revision alone. What goes into the scene is
    serialised at once and nothing holds it afterwards, so the view's parts are not copied for it."""
    ln = link(view)
    if not ln:
        store.put("shots", view)
        return view
    sc = store.get("scenes", ln["id"])
    if not sc:
        store.put("shots", view)
        return view
    before = json.dumps(sc, separators=(",", ":"))
    start = int(ln.get("start") or 0)
    cast, cast_layers = [], {}
    for m in view.get("cast") or []:
        m = dict(m)
        lid = m.pop("layer_id", None)
        if lid:
            cast_layers[m["id"]] = lid
        m["keys"] = _shift_keys(m.get("keys"), start)
        if m.get("blinks"):
            m["blinks"] = [b + start for b in m["blinks"]]
        cast.append(m)
    sc["cast"] = cast
    sc["objects"] = _shift_objects(view.get("objects") or [], start)
    cut = cut_of(sc, ln) or {}   # (what a cut with a rig or a look of its own shows is written back to the cut, the rest to the scene)
    if cut.get("lights"):
        cut["lights"] = _shift_lights(view.get("lights") or [], start)
    else:
        sc["lights"] = _shift_lights(view.get("lights") or [], start)
    if cut.get("look"):
        over = lit.diff_look(sc.get("look"), view.get("look"))
        if over:
            cut["look"] = over
        else:
            cut.pop("look")
    elif view.get("look"):
        sc["look"] = view["look"]
    else:
        sc.pop("look", None)
    if "audio" in view:  # a view built without sound must not wipe the scene's
        sc["audio"] = _shift_cues(view["audio"], start)
    sc["environment_id"] = view.get("environment_id")
    if view.get("camera3d"):
        for c in sc.get("cameras") or []:
            if c["id"] == ln.get("camera_id"):
                c["keys"] = _shift_keys(view["camera3d"]["keys"], start)
    changed = json.dumps(sc, separators=(",", ":")) != before
    if changed:
        store.put("scenes", sc)
    shot = {k: v for k, v in view.items() if k not in SCENE_FIELDS and k != "camera3d"}   # (serialised at once: not copied)
    shot["cast_layers"] = cast_layers
    store.put("shots", shot)
    if changed:
        sync_layers(store, sc, skip=shot["id"])
    return shot


def sync_layers(store, scene: dict, skip: str | None = None):
    """Each shot of the scene has one cel layer per cast member (created on demand) and none for removed members'
    bookkeeping."""
    members = {m["id"] for m in scene.get("cast") or []}
    for sh in store.list("shots"):
        ln = link(sh)
        if not ln or ln.get("id") != scene["id"] or sh["id"] == skip:
            continue
        layers = sh.setdefault("cast_layers", {})
        changed = False
        for cid in [c for c in layers if c not in members]:  # a member removed from the scene: its layers go too
            gone = layers.pop(cid)
            sh["layers"] = [l for l in sh["layers"] if l["id"] != gone and l.get("cast_id") != cid]
            changed = True
        for m in scene.get("cast") or []:
            if m["id"] not in layers:
                layer = model.new_layer("cel", m["name"], cast_id=m["id"], fit="cover")
                sh["layers"].append(layer)
                layers[m["id"]] = layer["id"]
                changed = True
        if changed:
            store.put("shots", sh)


def shots_of(store, scene_id: str) -> list:
    return [s for s in store.list("shots") if (link(s) or {}).get("id") == scene_id]


def normalize_cuts(cuts: list, scene: dict) -> list:
    """The scene's edit as stored: [{camera_id, start, end}] in order of time, each inside the scene, none overlapping, each with
    the `look` and `lights` of its own when it has them (a cut that leaves them out keeps those of the cut that had its camera and
    first frame; null takes them off). Raises ValueError (with a sentence for the person) when it is not a usable edit."""
    cams = {c["id"] for c in scene.get("cameras") or []}
    had = {(c.get("camera_id"), int(c.get("start", -1))): c for c in scene.get("cuts") or []}
    out = []
    for c in cuts or []:
        a, b = int(c["start"]), int(c["end"])
        if c["camera_id"] not in cams:
            raise ValueError(f"no camera {c['camera_id']} in this scene")
        if not 0 <= a < b <= scene["duration"]:
            raise ValueError(f"a cut must lie within the scene's 0..{scene['duration']} frames")
        cut = {"camera_id": c["camera_id"], "start": a, "end": b}
        before = had.get((c["camera_id"], a)) or {}
        for key, check in (("look", lit.check_cut_look), ("lights", lit.check_cut_lights)):
            v = check(c[key]) if key in c else before.get(key)
            if v:
                cut[key] = v
        out.append(cut)
    if not out:
        raise ValueError("a scene needs at least one cut")
    out.sort(key=lambda c: c["start"])
    for p, q in zip(out, out[1:]):
        if q["start"] < p["end"]:
            raise ValueError(f"cuts overlap: frames {q['start']}-{p['end']} are in two cuts")
    return out


def match_shots(shots: list, cuts: list) -> list:
    """The shot behind each cut, or None when the cut has none yet: a shot of the scene with the cut's camera and start
    (each shot serves one cut). A shot's drawings were made for those exact scene frames, so nothing else matches."""
    used, out = set(), []
    for c in cuts:
        sh = next((x for x in shots if x["id"] not in used and x["scene"]["camera_id"] == c["camera_id"]
                   and int(x["scene"]["start"]) == int(c["start"])), None)
        if sh:
            used.add(sh["id"])
        out.append(sh)
    return out


def view(store, scene: dict) -> dict:
    """The scene as the interface and agents read it: every cut says which shot it is (`shot_id`), `shots` lists the
    scene's shots in the order of the edit, and `aside` the ones no cut uses now (kept, with their drawings, in case a
    cut returns to them)."""
    shots = shots_of(store, scene["id"])
    hit = match_shots(shots, scene.get("cuts") or [])
    cuts = [{**c, "shot_id": sh["id"] if sh else None} for c, sh in zip(scene.get("cuts") or [], hit)]
    used = {sh["id"] for sh in hit if sh}

    def brief(x):
        return {"id": x["id"], "name": x["name"], "camera_id": x["scene"]["camera_id"],
                "start": int(x["scene"]["start"]), "duration": x["duration"]}

    return {**scene, "cuts": cuts, "shots": [brief(sh) for sh in hit if sh],
            "aside": [{**brief(x), "drawings": sum(1 for d in store.list("drawings", shot_id=x["id"]) if d.get("blob"))}
                      for x in shots if x["id"] not in used]}
