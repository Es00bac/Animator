"""The quality reel: a repeatable reel of the hard cases of a drawn film, to compare how well different context strategies hold up
(docs/design.md "Quality reel").

A *context strategy* (animator/context.py) says what the image model is given with each drawing besides its pose guide: the model
sheet's views, the motion strip, the turnaround, the anchors... The reel is six shots of about four seconds, each the kind of thing
that goes wrong (a line of dialogue on split cels, a planted walk, a head turn, a hand on a prop, a jump, a camera move behind a
pillar). The same reel is drawn once for each strategy, and what the studio's own checks find in it is put side by side
(`animator/reel_report.py`) next to the pictures, because the numbers find faults but cannot judge acting: the person's eyes decide.

    reel build   --data DIR [--bundle B] [--shots 2,5]     the library, the project and the six shots, staged and planned (no picture)
    reel bundle  --data DIR --out B                        save the approved library and the approved dialogue take
    reel run     --data DIR --strategy NAME ...            a sandbox that builds the reel, draws all of it and reports
    reel report  --data DIR                                the report of what a data directory holds
    reel compare DIR...                                    a side-by-side video of runs and a table

Built by this module: `build` (deterministic: the same documents every time, `snapshot`), the bundle, `run`. The measuring and the
words are in reel_report.py, the shots in reel_shots.py. Never the person's studio: a run refuses its data directory.
"""

import argparse
import contextlib
import copy
import hashlib
import json
import os
import secrets
import shutil
import signal
import sys
import threading
import time
import types
from pathlib import Path

from . import config, context, model, previs, reel_shots as RS
from .errors import StudioError
from .store import new_id

VERSION = 1
HOME = Path.home() / ".local" / "share" / "animator-reel"     # where real runs live (never /tmp: a small shared tmpfs)
PROJECT = "Quality reel"
LOOK = "A calm courtyard in warm late-afternoon light, drawn in a clean TV-anime style."
MIN_FREE_GB = 2.0          # a run refuses to start with less than this free where it writes (a full reel keeps about 0.6 GB there) ...
STOP_FREE_GB = 0.6         # ... and stops, with its report, when it is down to this much
SPEAKER = "mara"           # who says the line


class ReelError(StudioError):
    """Something the reel cannot do, in a sentence that says what to change."""


# Deterministic ids ---------------------------------------------------------------------------------------------------------------
class _Ids:
    """Stands in for `secrets.token_hex` while the reel is built: an id is a hash of the scope it is made in and how many were made
    before it there, so two builds make the same ids, and a change to one shot leaves every other shot's ids alone."""

    def __init__(self):
        self.scope, self.n = "reel", 0

    def enter(self, scope: str):
        self.scope, self.n = scope, 0

    def token_hex(self, nbytes: int = 32) -> str:
        self.n += 1
        return hashlib.sha256(f"{self.scope}:{self.n}".encode()).hexdigest()[:2 * int(nbytes)]


_IDS_LOCK = threading.Lock()


@contextlib.contextmanager
def deterministic_ids():
    """While active, every id the studio makes (`store.new_id`, the plan's criteria) is deterministic. Only for building the reel: nothing
    else may be making ids on another thread meanwhile (the engine is not started until the build is done)."""
    ids, real = _Ids(), secrets.token_hex
    with _IDS_LOCK:
        secrets.token_hex = ids.token_hex
        try:
            yield ids
        finally:
            secrets.token_hex = real


# The reel in a studio -----------------------------------------------------------------------------------------------------------------
def find(studio) -> dict | None:
    """The reel's project in a studio, or None."""
    return next((p for p in studio.list_projects() if p.get("reel")), None)


def shots_of(studio, project: dict) -> list:
    """[(shot document, its `reel` record)] in the order of the reel."""
    out = []
    for sid in project["shots"]:
        doc = studio.store.get("shots", sid)
        if doc and doc.get("reel"):
            out.append((doc, doc["reel"]))
    return out


def pick_shots(spec) -> list:
    """The shots a spec names, in the reel's order: None is all six; else numbers or keys ("2,5", "walk,jump")."""
    if not spec:
        return list(RS.SHOTS)
    words = [w.strip().lower() for w in str(spec).replace(";", ",").split(",") if w.strip()]
    out = []
    for w in words:
        hit = next((s for s in RS.SHOTS if w in (str(s["number"]), s["key"])), None)
        if hit is None:
            raise ReelError(f"there is no shot {w!r} in the reel; the shots are "
                            + ", ".join(f"{s['number']} {s['key']}" for s in RS.SHOTS))
        if hit not in out:
            out.append(hit)
    if not out:
        raise ReelError("name at least one shot (numbers or keys, comma separated)")
    return sorted(out, key=lambda s: s["number"])


def roles_for(shots: list) -> list:
    """The library items the shots use, in library order (the courtyard is everybody's)."""
    need = {"courtyard"} | {r for s in shots for r in s["roles"]}
    return [r for r in RS.LIBRARY if r in need]


def _plain(doc: dict) -> dict:
    return {k: v for k, v in doc.items() if k not in ("created", "updated")}


def snapshot(store) -> dict:
    """What a build made, without its timestamps: {collection: [documents by id]}. Two builds are the same when these are equal."""
    out = {}
    for coll in ("assets", "projects", "shots"):
        docs = sorted(store.list(coll), key=lambda d: d["id"])
        out[coll] = [_plain({k: v for k, v in d.items() if not (coll == "projects" and k == "reel")}) for d in docs]
    return out


def fingerprint(store) -> str:
    return hashlib.sha1(json.dumps(snapshot(store), sort_keys=True, default=str).encode()).hexdigest()[:16]


# The bundle: the designs and the voice, fixed -----------------------------------------------------------------------------------------------
class Bundle:
    """A saved library and dialogue take. `build(bundle=...)` and `run(bundle=...)` start from it, so that every run draws the same
    characters, places and props, and speaks with the same voice, and the strategies are the only thing that differs."""

    def __init__(self, path: Path, doc: dict):
        self.path, self.doc = Path(path), doc
        self.assets = doc.get("assets") or {}
        self.dialogue = doc.get("dialogue")
        self.plates = doc.get("plates") or {}      # {shot key: {staging, layers}}: the backgrounds, so that every run has the same sets
        self.fingerprint = doc.get("fingerprint")

    def _file(self, folder: str, digest: str, ext: str) -> bytes:
        path = self.path / folder / digest[:2] / f"{digest}.{ext}"
        try:
            data = path.read_bytes()
        except OSError:
            raise ReelError(f"the bundle at {self.path} is missing {path.relative_to(self.path)}") from None
        if hashlib.sha256(data).hexdigest() != digest:
            raise ReelError(f"{path.relative_to(self.path)} in the bundle at {self.path} is not what its name says: the bundle is damaged")
        return data

    def picture(self, digest: str) -> bytes:
        return self._file("blobs", digest, "png")

    def sound(self, digest: str, ext: str) -> bytes:
        return self._file("audio", digest, ext)

    def import_asset(self, store, role: str) -> dict:
        """Put the library item of `role` (its document and every approved picture) in a studio's store, with the id it has here."""
        doc = copy.deepcopy(self.assets[role])
        for view in (doc.get("views") or {}).values():
            if (view.get("approved") or {}).get("blob"):
                store.put_blob(self.picture(view["approved"]["blob"]))
        for k in ("created", "updated"):
            doc.pop(k, None)
        store.put("assets", doc)
        return doc


def load_bundle(path) -> Bundle:
    path = Path(path).expanduser()
    try:
        doc = json.loads((path / "bundle.json").read_text(encoding="utf-8"))
    except OSError:
        raise ReelError(f"{path} is not a reel bundle (it has no bundle.json): make one with reel bundle --data DIR --out {path}") from None
    except ValueError as e:
        raise ReelError(f"the bundle.json in {path} is not readable ({e})") from None
    if doc.get("bundle") != 1:
        raise ReelError(f"the bundle at {path} was made by another version of the reel ({doc.get('bundle')!r}); make a new one")
    return Bundle(path, doc)


def _bundle_fingerprint(assets: dict, dialogue: dict | None, plates: dict | None = None) -> str:
    keep = {role: {"id": a["id"], "name": a["name"], "description": a.get("description"), "body": a.get("body"), "voice": a.get("voice"),
                   "views": {v: ((x.get("approved") or {}).get("blob")) for v, x in (a.get("views") or {}).items()}}
            for role, a in assets.items()}
    sound = dialogue and {"text": dialogue["text"], "audio": dialogue["audio"], "lipsync": (dialogue.get("lipsync") or {}).get("frames")}
    sets = {key: [l["blob"] for l in p["layers"]] for key, p in (plates or {}).items()}
    return hashlib.sha1(json.dumps([keep, sound, sets], sort_keys=True).encode()).hexdigest()[:16]


def save_bundle(studio, out, log=print) -> dict:
    """Save the reel library's approved pictures and the approved dialogue take of a studio into the folder `out` (new or empty).
    Returns {path, fingerprint, assets, missing: {role: [views not approved]}, dialogue: bool}."""
    project = find(studio)
    if project is None:
        raise ReelError("this data directory holds no reel: build one first (reel build --data DIR)")
    out = Path(out).expanduser()
    if out.exists() and any(out.iterdir()):
        raise ReelError(f"{out} already holds files: a bundle is never overwritten, because it is what keeps the designs fixed; "
                        "choose a new folder")
    (out / "blobs").mkdir(parents=True, exist_ok=True)
    assets, missing = {}, {}
    for role, aid in sorted((project["reel"].get("roles") or {}).items(), key=lambda kv: list(RS.LIBRARY).index(kv[0])):
        doc = studio.store.get("assets", aid)
        if not doc:
            continue
        doc = copy.deepcopy(_plain(doc))
        spec = RS.LIBRARY[role]
        wanted = [v for v in [*model.view_keys(doc["kind"]), *spec.get("details", ())]]
        for name, view in (doc.get("views") or {}).items():
            view["history"] = []
            ok = view.get("approved")
            if ok and studio.store.has_blob(ok["blob"]):
                data = studio.store.blob_path(ok["blob"]).read_bytes()
                dest = out / "blobs" / ok["blob"][:2] / f"{ok['blob']}.png"
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                view["approved"] = {k: ok[k] for k in ("blob", "version", "by", "ts") if k in ok}
            else:
                view["approved"] = None
        gone = [v for v in wanted if not ((doc.get("views") or {}).get(v) or {}).get("approved")]
        if gone:
            missing[role] = gone
        assets[role] = doc
    dialogue = _dialogue_of(studio, project, out)
    plates = _plates_of(studio, project, out)
    doc = {"bundle": 1, "reel": VERSION, "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "assets": assets,
           "dialogue": dialogue, "plates": plates}
    doc["fingerprint"] = _bundle_fingerprint(assets, dialogue, plates)
    (out / "bundle.json").write_text(json.dumps(doc, indent=1, sort_keys=True), encoding="utf-8")
    log(f"Saved {len(assets)} library items, {'the dialogue take' if dialogue else 'no dialogue take'} and "
        f"{sum(len(p['layers']) for p in plates.values())} background pictures to {out} (bundle {doc['fingerprint']}).")
    for role, views in missing.items():
        log(f"  not approved yet, so not in the bundle: {RS.LIBRARY[role]['name']} · {', '.join(views)}")
    return {"path": str(out), "fingerprint": doc["fingerprint"], "assets": sorted(assets), "missing": missing, "dialogue": bool(dialogue),
            "plates": sorted(plates)}


def _copy_blob(studio, digest: str, out: Path):
    dest = out / "blobs" / digest[:2] / f"{digest}.png"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(studio.store.blob_path(digest).read_bytes())


def staging_of(doc: dict) -> dict:
    """What a background depends on in the staging of its shot: the set, the cameras and the length (previs.parts)."""
    p = previs.parts(doc)
    return {k: p[k] for k in ("set", "cameras", "frames")}


def _plates_of(studio, project: dict, out: Path) -> dict:
    """The approved backgrounds of the reel's shots, with the staging each was painted for, so that a run that starts from the bundle
    has the same sets (the backdrop is one of the pictures a drawing is given: it must not differ between the runs compared)."""
    plates = {}
    for key, sid in (project["reel"].get("shots") or {}).items():
        doc = studio.store.get("shots", sid)
        layers = [l for l in (doc or {}).get("layers") or [] if l.get("kind") == "background" and l.get("blob") and studio.store.has_blob(l["blob"])]
        if not layers:
            continue
        entries = []
        for l in layers:
            _copy_blob(studio, l["blob"], out)
            entries.append({k: copy.deepcopy(v) for k, v in l.items() if k not in ("id", "history")})
        plates[key] = {"staging": staging_of(doc), "layers": entries}
    return plates


def _dialogue_of(studio, project: dict, out: Path) -> dict | None:
    sid = (project["reel"].get("shots") or {}).get("dialogue")
    doc = studio.store.get("shots", sid) if sid else None
    cue = next((c for c in (doc or {}).get("audio") or [] if c.get("kind") == "dialog" and c.get("take")), None)
    if cue is None:
        return None
    take = cue["take"]
    if not studio.store.has_blob(take["blob"], take["ext"]):
        return None
    dest = out / "audio" / take["blob"][:2] / f"{take['blob']}.{take['ext']}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(studio.store.blob_path(take["blob"], take["ext"]).read_bytes())
    return {"text": cue["text"], "direction": cue.get("direction") or "", "audio": take["blob"], "ext": take["ext"],
            "take": {k: take.get(k) for k in ("seconds", "channels", "alignment", "voice_id", "model", "ts")}, "lipsync": cue.get("lipsync")}


def _attach_take(studio, shot_id: str, cue_id: str, bundle: Bundle):
    """The bundle's approved take becomes the sound of the dialogue cue, with its lip sync: no ElevenLabs call, the same voice."""
    d = bundle.dialogue
    if d["text"] != RS.LINE or (d.get("direction") or "") != RS.LINE_DIRECTION:
        raise ReelError(f"the bundle's dialogue is “{d['text']}” but this reel's line is “{RS.LINE}”: make a new bundle")
    digest, ext = studio.store.put_audio(bundle.sound(d["audio"], d["ext"]))
    doc = studio.store.get("shots", shot_id)
    cue = next(c for c in doc["audio"] if c["id"] == cue_id)
    t = d.get("take") or {}
    cue["take"] = {"job": None, "blob": digest, "ext": ext, "seconds": t.get("seconds"), "channels": t.get("channels"),
                   "alignment": t.get("alignment"), "text": cue["text"], "direction": cue.get("direction") or "", "length": cue.get("length"),
                   "voice_id": t.get("voice_id"), "model": t.get("model"), "by": "bundle", "ts": t.get("ts")}
    cue["lipsync"] = d.get("lipsync")
    studio.store.put("shots", doc)


def _apply_plates(studio, shot_id: str, key: str, bundle: Bundle, log) -> bool:
    """The bundle's backgrounds of a shot take the place of its empty background layer, when the shot is staged as it was when they
    were painted (else they would be pictures of another camera or set: the shot's background is painted again)."""
    entry = bundle.plates.get(key)
    if not entry:
        return False
    doc = studio.store.get("shots", shot_id)
    if staging_of(doc) != entry.get("staging"):
        log(f"  the staging of the {key} shot has changed since the bundle was made: its background will be painted again")
        return False
    layers = []
    for spec in entry["layers"]:
        layer = copy.deepcopy(spec)
        layer["id"] = new_id("lyr")
        studio.store.put_blob(bundle.picture(layer["blob"]))
        layers.append(layer)
    doc["layers"] = layers + [l for l in doc["layers"] if l.get("kind") != "background"]
    studio.store.put("shots", doc)
    return True


# Building ---------------------------------------------------------------------------------------------------------------------------------
def _asset(studio, role: str, bundle, voice):
    spec = RS.LIBRARY[role]
    if bundle is not None and role in bundle.assets:
        doc = bundle.import_asset(studio.store, role)
    else:
        extra = {k: spec[k] for k in ("body", "base") if k in spec}
        doc = studio.create_asset(spec["kind"], spec["name"], spec["description"], by=RS.BY, **extra)
    doc = studio.store.get("assets", doc["id"])
    doc["reel"] = {"role": role}
    studio.store.put("assets", doc)
    if voice and role == SPEAKER:
        doc = studio.update_asset(doc["id"], {"voice": {"voice_id": voice, "name": "Reel voice"}}, RS.BY)
    return doc


def build(studio, bundle: Bundle | None = None, shots=None, voice: str | None = None, log=lambda *a: None) -> dict:
    """Create the reel in a studio: its library items (from the bundle, else new and undrawn), one project, the shots staged with the
    studio's motion tools and planned with acceptance criteria. Nothing is drawn, nothing random is chosen (ids included): the same
    code makes the same documents. Returns the project. A data directory holds one reel."""
    if find(studio) is not None:
        raise ReelError("this data directory already holds a reel: build into a new one (the reel is made once per directory)")
    selected = pick_shots(shots) if not isinstance(shots, list) else shots
    with deterministic_ids() as ids:
        assets = {}
        for role in roles_for(selected):
            ids.enter(f"asset:{role}")
            assets[role] = _asset(studio, role, bundle, voice)
            log(f"  library: {assets[role]['name']} ({assets[role]['kind']})"
                + (", from the bundle" if bundle is not None and role in bundle.assets else ""))
        ids.enter("project")
        project = studio.create_project(PROJECT, LOOK, by=RS.BY, fps=RS.FPS, width=RS.WIDTH, height=RS.HEIGHT)
        made = {}
        for spec in selected:
            ids.enter(f"shot:{spec['key']}")
            shot = studio.create_shot(project["id"], spec["name"], spec["action"], duration=RS.FRAMES,
                                      environment_id=assets["courtyard"]["id"], by=RS.BY)
            ctx = types.SimpleNamespace(studio=studio, shot=shot, assets=assets)
            built = spec["stage"](ctx)
            studio.update_shot(shot["id"], {"plan": spec["plan"](studio, studio.shot(shot["id"]), built)}, by=RS.BY)
            doc = studio.store.get("shots", shot["id"])
            doc["reel"] = {"key": spec["key"], "number": spec["number"], "hard": spec["hard"], "roles": list(spec["roles"]), **built}
            studio.store.put("shots", doc)
            if spec["key"] == "dialogue" and bundle is not None and bundle.dialogue:
                _attach_take(studio, shot["id"], built["cue"], bundle)
            if bundle is not None:
                _apply_plates(studio, shot["id"], spec["key"], bundle, log)
            made[spec["key"]] = shot["id"]
            log(f"  shot {spec['number']}: {spec['name']} ({RS.FRAMES} frames, {spec['hard']})")
        ids.enter("reel")
        doc = studio.store.get("projects", project["id"])
        doc["reel"] = {"version": VERSION, "shots": made, "roles": {r: a["id"] for r, a in assets.items()},
                       "bundle": bundle.fingerprint if bundle is not None else None}
        studio.store.put("projects", doc)
        doc["reel"]["fingerprint"] = fingerprint(studio.store)
        studio.store.put("projects", doc)
    return studio.project(project["id"])


# Running ------------------------------------------------------------------------------------------------------------------------------------
def guard(path, drawing: bool = True, allow_tmpfs: bool = False):
    """A reel never runs in the person's own studio, and what draws pictures never runs on a tmpfs (/tmp is small and shared)."""
    path = Path(path).expanduser().resolve()
    mine = Path(config.data_dir()).expanduser().resolve()
    default = (Path.home() / ".local" / "share" / "animator").resolve()
    for studio_dir in {mine, default}:
        if path == studio_dir or studio_dir in path.parents or path in studio_dir.parents:
            raise ReelError(f"{path} is (or holds) the person's own studio data: a reel is a sandbox. Use its own directory, e.g. {HOME / 'NAME'}")
    if drawing and not allow_tmpfs and _on_tmpfs(path):
        raise ReelError(f"{path} is on a tmpfs, which is small and shared: real runs go under {HOME}/NAME")
    return path


def _on_tmpfs(path: Path) -> bool:
    """Whether the file system a path will live on is a tmpfs or ramfs (the longest mount point that holds it)."""
    best = ("", "")
    try:
        with open("/proc/self/mountinfo", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                point = parts[4].replace("\\040", " ")
                kind = parts[parts.index("-") + 1]
                if (str(path) == point or str(path).startswith(point.rstrip("/") + "/")) and len(point) > len(best[0]):
                    best = (point, kind)
    except (OSError, ValueError, IndexError):
        return False
    return best[1] in ("tmpfs", "ramfs")


def free_gb(path) -> float:
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    st = os.statvfs(p)
    return st.f_bavail * st.f_frsize / 1e9


def prune_work(data) -> int:
    """Remove the image model's own output files (`work/<job>/`, bytes freed returned): each picture it made is kept in the blobs and these
    are the raw files it came in, which a reel run has no use for afterwards. (Only a remote worker leaves any there: a local worker's own
    copy stays in Codex's `~/.codex/generated_images`, which is Codex's and which this never touches.)"""
    freed, work = 0, Path(data) / "work"
    for child in sorted(work.iterdir()) if work.is_dir() else []:
        if child.is_dir() and child.name.startswith("job_"):
            freed += sum(f.stat().st_size for f in child.rglob("*") if f.is_file())
            shutil.rmtree(child, ignore_errors=True)
    return freed


def parse_remote(text) -> list:
    """`host:N` as the studio's remote_workers: [{"host": "qinda", "count": 4}]."""
    host, _, n = str(text).rpartition(":")
    if not host or host.startswith("-") or not n.isdigit() or int(n) < 1:
        raise ReelError(f"--remote is host:N, for example qinda:4 (N workers on that host over ssh), not {text!r}")
    return [{"host": host, "count": int(n)}]


def open_studio(data, start_engine: bool = False):
    """A studio on a data directory, as the server makes it."""
    from . import server

    return server.build(Path(data), start_engine=start_engine)


def approved_view(asset: dict, view: str) -> bool:
    return bool(((asset.get("views") or {}).get(view) or {}).get("approved"))


def request_library(studio, roles: dict, log=print) -> int:
    """Queue the reference sheets of the library items that have none (all but what the bundle gave): the base views and a
    character's detail sheets. Returns how many pictures were asked for."""
    n = 0
    for role, aid in roles.items():
        asset = studio.asset(aid)
        spec = RS.LIBRARY[role]
        wanted = [*model.view_keys(asset["kind"]), *spec.get("details", ())]
        missing = [v for v in wanted if not approved_view(asset, v)]
        if missing:
            studio.request_sheet(aid, missing, by=RS.BY)
            n += len(missing)
            log(f"  sheets: {asset['name']} · {', '.join(missing)}")
    return n


def pick_voice(studio) -> str:
    """The voice of the speaker when nobody chose one: the first female voice of the account's list (a live ElevenLabs call)."""
    try:
        page = studio.list_voices(limit=50)
    except StudioError as e:
        raise ReelError(f"could not look for a voice for {RS.LIBRARY[SPEAKER]['name']} ({e}); name one with --voice VOICE_ID") from None
    voices = page.get("voices") or []
    female = [v for v in voices if str((v.get("labels") or {}).get("gender", "")).lower() == "female"]
    found = (female or voices or [None])[0]
    if not found:
        raise ReelError("the ElevenLabs account lists no voice to speak the line: name one with --voice VOICE_ID")
    return found["voice_id"]


def plan_drawings(studio, project: dict, shots: list, log=print, fill: dict | None = None) -> dict:
    """Ask for every picture of the shots: backgrounds first (the drawings wait for them), cut-outs of the props, then for each cast
    member's layers a chain of key drawings at the frames the shot names and `fill_motion` for the rest (in-betweens, and for a split
    character the mouth and eyes by their own plan). `fill`: bound, every and key_every for fill_motion, over the reel's own timing
    (reel_shots.FILL: on twos) and a shot's for one of its layers. Returns {shot key: {"keys": n, "filled": n, "faces": n, "reused": n}}."""
    counts, fill = {}, dict(fill or {})
    for spec in shots:
        sid = project["reel"]["shots"][spec["key"]]
        meta = studio.store.get("shots", sid)["reel"]
        by = RS.BY
        if any(l.get("kind") == "background" and l.get("blob") for l in studio.shot(sid)["layers"]):
            pass   # the bundle gave the shot its background
        elif spec["key"] == "pillar":   # a camera move: plates pinned in the world, without the pillar (it is a cut-out of its own)
            studio.paint_plates(sid, 0, RS.FRAMES - 1, name="Courtyard", blocks=meta.get("plate_blocks") or [], by=by)
        else:
            studio.request_background(sid, by=by)
        for block_id in meta.get("props") or {}:
            studio.request_prop(sid, block_id, front=spec["key"] == "pillar", by=by)
        keys = filled = faces = reused = 0
        for role, parts in (meta.get("keys") or {}).items():
            layers = meta["layers"][role]
            body_first = None
            for part in ("whole", "body", "head"):
                if part not in parts:
                    continue
                prev = None
                for f in parts[part]:
                    job = studio.request_key(sid, layers[part], f, by=by, after=[prev] if prev is not None else ())
                    if part == "head" and body_first is not None and prev is None:   # the head is drawn to join the body, which is drawn first
                        job["deps"] = [*job["deps"], {"drawing": body_first}]
                        studio.store.put("jobs", job)
                    if part == "body" and body_first is None:
                        body_first = job["drawing_id"]
                    prev, keys = f, keys + 1
                own = {**RS.FILL, **((meta.get("fill") or {}).get(part) or {}), **fill}   # (the reel's timing, the shot's for a layer, the run's)
                filled += len(studio.fill_motion(sid, layers[part], by=by, **own).get("jobs") or [])
            for part in ("eyes", "mouth"):
                if part in layers:
                    r = studio.fill_motion(sid, layers[part], by=by, **fill)
                    faces += len(r.get("jobs") or [])
                    reused += len(r.get("reused") or [])
        counts[spec["key"]] = {"keys": keys, "filled": filled, "faces": faces, "reused": reused}
        log(f"  shot {spec['number']} {spec['name']}: {keys} key drawings asked for, {filled} more by fill_motion"
            + (f", {faces} mouth and eye drawings (and {reused} frames that show one again)" if faces or reused else ""))
    return counts


def _mine(project: dict):
    """A test for the rows of jobs that belong to this reel (its shots' and its library's)."""
    shots, assets = set(project["reel"]["shots"].values()), set(project["reel"]["roles"].values())
    return lambda r: r.get("shot_id") in shots or r.get("asset_id") in assets


def progress(studio, project: dict) -> dict:
    """Job counts of the reel: {"jobs": {status: n}, "drawings": key and in-between drawings approved, "total": n}."""
    mine = _mine(project)
    rows = [r for r in studio.store.rows("jobs", ["status", "type", "shot_id", "asset_id"]) if mine(r)]
    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"jobs": counts, "drawings": sum(1 for r in rows if r["status"] == "approved" and r["type"] in ("key", "inbetween")), "total": len(rows)}


def put_back(studio, project: dict, since: float) -> int:
    """Stopping a run closes the image model's connections, and the engine takes that for a dropped connection: it counts a retry against
    every picture that was being drawn and queues it again. The picture did nothing wrong, so the count is taken back (a run carried on in
    the same directory draws it with all its retries) and its history says what happened; the report does not count it as asked again.
    `since` is when the stop began. Returns how many pictures were put back."""
    mine, put = _mine(project), 0
    for job in studio.store.list("jobs", status="queued"):
        events = job.get("events") or []
        last = events[-1] if events else {}
        if not mine(job) or not str(last.get("message", "")).startswith("Retrying after a transient") or float(last.get("ts") or 0) < since:
            continue
        job["auto_retries"] = max(0, int(job.get("auto_retries") or 0) - 1)
        last["message"] = "Put back in the queue: the run was stopped while this was being drawn"
        studio.store.put("jobs", job)
        put += 1
    return put


def settled(studio, project: dict) -> bool:
    """Nothing is queued, running or in review, and nothing that waits can start: what is left behind a failure stays undrawn."""
    mine = _mine(project)
    rows = [r for r in studio.store.rows("jobs", ["status", "shot_id", "asset_id"]) if mine(r)]
    if any(r["status"] in ("queued", "running", "review") for r in rows):
        return False
    if not any(r["status"] == "waiting" for r in rows):
        return True
    drawings = {d["id"]: d for d in studio.store.list("drawings")}
    gate = studio.previs_gate()
    return not any(studio.deps_state(j, {"drawings": drawings}) == "ready" and gate(j)
                   for j in studio.store.list("jobs", status="waiting") if mine(j))


def stamp(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


class _Stop:
    """Ctrl-C or SIGTERM during a run asks it to stop cleanly (the engine closes its workers, the report is written from what is there);
    the handlers it found are put back when it ends."""

    def __enter__(self):
        self.asked, self.old = False, {}
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                self.old[sig] = signal.signal(sig, self._on)
            except ValueError:   # (not the main thread, as in a test)
                pass
        return self

    def __exit__(self, *_):
        for sig, handler in self.old.items():
            signal.signal(sig, handler)

    def _on(self, *_):
        self.asked = True


def _planned(studio, project: dict) -> bool:
    """Whether the shots already have drawings planned (a run that carries on does not ask twice)."""
    return any(studio.store.list("drawings", shot_id=sid) for sid in project["reel"]["shots"].values())


def _request_take(studio, project: dict):
    """Ask for a take of the dialogue line unless the bundle gave one (or one is on its way)."""
    sid = (project["reel"]["shots"] or {}).get("dialogue")
    doc = studio.store.get("shots", sid) if sid else None
    for cue in (doc or {}).get("audio") or []:
        busy = any((studio.store.get("jobs", j) or {}).get("status") in ("waiting", "queued", "running", "review") for j in cue.get("takes") or [])
        if cue.get("kind") == "dialog" and not cue.get("take") and not busy:
            studio.queue_take(sid, cue["id"], 1, by="user")


def prepare(studio, project: dict, strat, selected: list, workers: int, remote, voice, sheets_only: bool, settings: dict | None, log,
            fill: dict | None = None) -> dict:
    """Everything a run asks for before the engine starts: the review policy (auto), the workers, the strategy, a voice, the previs the
    person would approve, the reference sheets, the dialogue take and every drawing of the shots. Returns the plan's counts."""
    policy = {k: "auto" for k in ("reference", "key", "inbetween", "background", "audio")}
    studio.update_settings({"review_policy": policy, "image_workers": int(workers), "queue_paused": False,
                            "remote_workers": parse_remote(remote) if isinstance(remote, str) else list(remote or []), **(settings or {})}, by="user")
    studio.update_project(project["id"], {"context": strat.name}, by="user")
    speaker = project["reel"]["roles"].get(SPEAKER)
    if speaker and not studio.asset(speaker).get("voice") and any(s["key"] == "dialogue" for s in selected):
        studio.update_asset(speaker, {"voice": {"voice_id": voice or pick_voice(studio), "name": "Reel voice"}}, by="user")
    project = studio.project(project["id"])
    n = request_library(studio, project["reel"]["roles"], log)
    if n:
        log(f"  {n} reference pictures to draw first")
    _request_take(studio, project)
    if sheets_only:
        return {}
    for spec in selected:   # the person's gate before anything is drawn, passed as the sandbox's own person
        studio.approve_previs(project["reel"]["shots"][spec["key"]], by="user")
    if _planned(studio, project):
        return {}
    return plan_drawings(studio, project, selected, log, fill)


def run(data, strategy: str, bundle=None, workers: int = 1, remote=None, shots=None, sheets_only: bool = False,
        voice: str | None = None, retries: int = 1, max_minutes: float | None = None, settings: dict | None = None,
        allow_tmpfs: bool = False, log=print, poll: float = 2.0, export: bool = True, fill: dict | None = None) -> dict:
    """The sandbox: build the reel in `data` (or carry on in the one that is there), set the review policy to auto, ask for every
    picture, let the engine draw them all, wait, export the reel and write report.json and report.md. Returns the report (a dict).

    Never the person's studio: `data` must be a directory of its own. `sheets_only` stops once the library is drawn (the way to make
    the first bundle) and returns what was drawn. `retries`: how many times a failed picture is asked for again once the queue has
    settled. `max_minutes`: stop then and report what is there. `fill`: {bound, every, key_every} for fill_motion (a cheaper run draws
    fewer in-betweens; keep it the same for every strategy that is compared)."""
    strat = context.get(strategy)
    data = guard(data, allow_tmpfs=allow_tmpfs)
    if free_gb(data) < MIN_FREE_GB:
        raise ReelError(f"only {free_gb(data):.1f} GB is free where {data} is: a reel keeps about a gigabyte of pictures; free some space first")
    bundle = load_bundle(bundle) if isinstance(bundle, (str, Path)) else bundle
    studio = open_studio(data)
    try:
        return _drive(studio, data, strat, bundle, workers, remote, shots, sheets_only, voice, retries, max_minutes, settings, log, poll, export, fill)
    finally:
        close_studio(studio)


def stop_engine(studio, wait: float = 30.0):
    """Stop a studio's engine and wait (at most `wait` seconds) for the pictures being drawn to finish unwinding: stopping only closes the
    image model's connections, and each job's own thread then notices, writes down what happened and ends."""
    with contextlib.suppress(Exception):
        studio.engine.stop()
    end = time.time() + wait
    while getattr(studio.engine, "running", None) and time.time() < end:
        time.sleep(0.05)


def close_studio(studio):
    """Stop a studio's engine and close its files (a test opens many of them; a command ends with its process)."""
    stop_engine(studio)
    for handle in (getattr(studio.store, "_db", None), getattr(studio.bus, "_log", None)):
        with contextlib.suppress(Exception):
            if handle:
                handle.close()


def _drive(studio, data, strat, bundle, workers, remote, shots, sheets_only, voice, retries, max_minutes, settings, log, poll, export, fill) -> dict:
    """`run`, in a studio that is open on `data`."""
    from . import compose, reel_report

    project = find(studio)
    if project is not None and (project.get("context") or context.DEFAULT) != strat.name and _planned(studio, project):
        raise ReelError(f"{data} holds a reel that was drawn with the strategy {project.get('context') or context.DEFAULT!r}: "
                        "a directory is one strategy's run (use a new --data for another)")
    selected = pick_shots(shots) if project is None else [s for s in RS.SHOTS if s["key"] in project["reel"]["shots"]]
    started = time.time()
    log(f"Quality reel, strategy {strat.name}: {strat.summary}")
    if project is None:
        log("Building the reel…")
        project = build(studio, bundle, selected, voice, log)
    else:
        log(f"Carrying on in the reel already in {data}.")
    log("Asking for the pictures…")
    prepare(studio, project, strat, selected, workers, remote, voice, sheets_only, settings, log, fill)
    project = studio.project(project["id"])
    studio.engine.start()
    studio.engine.wake()
    deadline = time.time() + max_minutes * 60 if max_minutes else None
    why, tries, last, looked = "finished", {}, 0.0, 0.0
    mine = _mine(project)
    with _Stop() as stop:
        try:
            while True:
                time.sleep(poll)
                if stop.asked:
                    why = "interrupted"
                    break
                if deadline and time.time() > deadline:
                    why = f"stopped after {max_minutes:g} minutes"
                    break
                if time.time() - looked > 20:   # a full disk takes the person's other work down with it: stop well before it is full
                    looked = time.time()
                    if free_gb(data) < STOP_FREE_GB:
                        why = f"stopped: only {free_gb(data):.1f} GB is left on the disk (free some space, then run the same command to carry on)"
                        break
                if time.time() - last > 15:
                    last = time.time()
                    p = progress(studio, project)
                    log(f"  [{stamp(time.time() - started)}] " + (", ".join(f"{k} {v}" for k, v in sorted(p["jobs"].items())) or "nothing to draw"))
                if settled(studio, project):
                    failed = [j for j in studio.store.list("jobs", status="failed") if mine(j) and tries.get(j["id"], 0) < retries]
                    if not failed:
                        break
                    for j in failed:
                        tries[j["id"]] = tries.get(j["id"], 0) + 1
                        studio.retry(j["id"], by="user")
                    log(f"  asking again for {len(failed)} failed pictures")
        finally:
            stopping = time.time()
            stop_engine(studio)
            put_back(studio, project, stopping)
    freed = prune_work(data)
    if freed > 1e6:
        log(f"  removed the image model's raw output files ({freed / 1e6:.0f} MB): every picture it made is kept in the studio's blobs")
    if sheets_only:
        sheets = reel_report._library(studio, studio.project(project["id"]))
        log("Library drawn: " + "; ".join(f"{v['name']} {v['approved']} of {v['of']}" for v in sheets.values()))
        return {"sheets": sheets, "why": why}
    out = None
    if export:
        try:
            out = Path(data) / "reel.mp4"
            log("Exporting the reel…")
            compose.export_project(studio.store, studio.project(project["id"]), out, mode="final")
        except Exception as e:  # noqa: BLE001 - the report is worth more than the video
            log(f"  could not export the reel: {e}")
            out = None
    info = {"started": started, "finished": time.time(), "workers": int(workers), "remote": remote or None,
            "shots": [s["key"] for s in selected], "why": why, "retries": sum(tries.values()), "video": out.name if out else None}
    return reel_report.write(studio, data, info, log)


# The command line ------------------------------------------------------------------------------------------------------------------------------
def _strategy(text: str) -> str:
    try:
        return context.get(text).name
    except StudioError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def _count(text: str) -> int:
    try:
        n = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if not 0 <= n <= 10:
        raise argparse.ArgumentTypeError("workers is 0 to 10 (each is about a gigabyte)")
    return n


def _remote(text: str) -> str:
    try:
        parse_remote(text)
    except ReelError as e:
        raise argparse.ArgumentTypeError(str(e)) from None
    return text


def _shots(text: str) -> str:
    try:
        pick_shots(text)
    except ReelError as e:
        raise argparse.ArgumentTypeError(str(e)) from None
    return text


def _bound(text: str) -> float:
    try:
        x = float(text)
    except ValueError:
        x = -1.0
    if not 0 < x <= 1:
        raise argparse.ArgumentTypeError(f"bound is a fraction of the figure's height above 0 and at most 1 (0.03 is the studio's), not {text!r}")
    return x


def _every(text: str) -> int:
    try:
        n = int(text)
    except ValueError:
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError(f"every is a number of frames, 1 or more (2 is the studio's: at least twos), not {text!r}")
    return n


def _retries(text: str) -> int:
    try:
        n = int(text)
    except ValueError:
        n = -1
    if not 0 <= n <= 5:
        raise argparse.ArgumentTypeError(f"retries is 0 to 5, not {text!r}")
    return n


def _minutes(text: str) -> float:
    try:
        x = float(text)
    except ValueError:
        x = 0.0
    if x <= 0:
        raise argparse.ArgumentTypeError(f"max-minutes is a number of minutes above 0, not {text!r}")
    return x


def _existing(data) -> Path:
    """A data directory that already holds a studio (reporting on one that does not would make an empty one)."""
    path = Path(data).expanduser()
    if not (path / "studio.db").exists():
        raise ReelError(f"{path} holds no reel (there is no studio data there): build one first (reel build --data {path})")
    return path


def add_parsers(parser: argparse.ArgumentParser):
    """The `reel` sub-commands, on the `reel` parser of cli.py."""
    sub = parser.add_subparsers(dest="reel_cmd", required=True, metavar="build|bundle|run|report|compare")
    x = sub.add_parser("build", help="create the reel in a data directory (library, project, six staged and planned shots)")
    x.add_argument("--data", required=True, help="a new data directory")
    x.add_argument("--bundle", help="start from a saved library and dialogue take")
    x.add_argument("--shots", type=_shots, help="only these shots: numbers or keys, e.g. 2,5 or walk,jump")
    x.add_argument("--voice", help="an ElevenLabs voice id for the speaker (without a bundle)")
    x = sub.add_parser("bundle", help="save the approved library and dialogue take of a data directory")
    x.add_argument("--data", required=True)
    x.add_argument("--out", required=True, help="a new folder")
    x = sub.add_parser("run", help="build, draw and report the reel with one context strategy, in a sandbox data directory")
    x.add_argument("--data", required=True, help=f"the sandbox's own directory, e.g. {HOME}/NAME")
    x.add_argument("--strategy", required=True, type=_strategy, help="one of: " + ", ".join(context.names()))
    x.add_argument("--bundle", help="start from a saved library and dialogue take")
    x.add_argument("--shots", type=_shots, help="only these shots: numbers or keys, e.g. 2 or walk,jump")
    x.add_argument("--workers", type=_count, default=1, help="local image workers (default 1; about 1 GB each)")
    x.add_argument("--remote", type=_remote, help="more workers on another host over ssh: host:N")
    x.add_argument("--voice", help="an ElevenLabs voice id for the speaker (without a bundle; else the first female voice)")
    x.add_argument("--sheets-only", action="store_true", help="draw the library and stop (the way to make the first bundle)")
    x.add_argument("--retries", type=_retries, default=1, help="how often a failed picture is asked for again (default 1)")
    x.add_argument("--max-minutes", type=_minutes, help="stop after this long and report what is there")
    x.add_argument("--fill-bound", type=_bound, help="fill_motion's bound: how far a held drawing may stray from the rig, as a fraction of the "
                   f"figure's height, before another is drawn (default {RS.FILL['bound']}, under the 0.06 at which the sequence review flags a "
                   "hold, drawn on twos; the studio's own is 0.03, which draws about a fifth more pictures)")
    x.add_argument("--fill-every", type=_every, help=f"fill_motion's longest hold while the rig moves, in frames (default {RS.FILL['every']}: "
                   "at least twos)")
    x.add_argument("--allow-tmpfs", action="store_true", help="allow a data directory on a tmpfs (only for tests)")
    x = sub.add_parser("report", help="write report.json and report.md for a data directory")
    x.add_argument("--data", required=True)
    x = sub.add_parser("compare", help="a side-by-side video and a table of runs")
    x.add_argument("dirs", nargs="+", metavar="DIR", help="data directories of runs (each with a report.json and a reel.mp4)")
    x.add_argument("--out", help="where to write compare.mp4, compare.md and compare.json (default: a folder 'compare' beside the first)")


def main(a) -> int:
    """Run a parsed `reel` command; the exit code (1: the reel said no, in a sentence)."""
    from . import reel_report

    try:
        if a.reel_cmd == "build":
            data = guard(a.data, drawing=False)
            bundle = load_bundle(a.bundle) if a.bundle else None
            project = build(open_studio(data), bundle, pick_shots(a.shots) if a.shots else None, a.voice, print)
            print(f"Built the reel in {data}: {len(project['shots'])} shots, fingerprint {project['reel']['fingerprint']}.")
            return 0
        if a.reel_cmd == "bundle":
            save_bundle(open_studio(_existing(guard(a.data, drawing=False))), a.out)
            return 0
        if a.reel_cmd == "run":
            fill = {k: v for k, v in (("bound", a.fill_bound), ("every", a.fill_every)) if v is not None}
            run(a.data, a.strategy, a.bundle, a.workers, a.remote, a.shots, a.sheets_only, a.voice, a.retries, a.max_minutes,
                allow_tmpfs=a.allow_tmpfs, fill=fill or None)
            return 0
        if a.reel_cmd == "report":
            data = _existing(guard(a.data, drawing=False))
            try:   # how the run went (its workers, its wall time) is kept: only what the directory holds is measured again
                before = json.loads((data / "report.json").read_text(encoding="utf-8"))["run"]
            except (OSError, ValueError, KeyError):
                before = {}
            reel_report.write(open_studio(data), data, {**before, "why": before.get("why") or "report"}, print)
            return 0
        if a.reel_cmd == "compare":
            reel_report.compare(a.dirs, a.out, print)
            return 0
    except StudioError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 2
