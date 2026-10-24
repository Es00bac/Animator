"""Studio service layer: every operation a person or agent can perform.

The HTTP API is a thin wrapper over these methods. Each mutation publishes an event
naming who did it, so the interface can show agents at work in real time.
"""

import math
import re
import threading

import numpy as np
from PIL import Image

from . import audio, carry as carrying, context as strategies, faces, fonts, lights, lit, model, previs, prompts, rig, scenes, shotplan, timing, titles
from .config import DEFAULT_SETTINGS
from .errors import Forbidden, NeedsReason, NotFound, StudioError  # noqa: F401 - re-exported for the rest of the studio
from .events import EventBus
from .store import Store, new_id, now
from .studio_audio import AudioMixin
from .studio_edit import EditMixin
from .studio_metrics import MetricsMixin
from .studio_outdated import ACTIVE, OutdatedMixin
from .studio_plan import PlanMixin
from .studio_script import ScriptMixin
from .studio_previs import PrevisMixin


# What a note on a range of frames asks for.
NOTE_INTENTS = ("conform", "replace", "add", "retime", "other")


# Images attached to one drawing job, most important first: neighbouring drawings, the model sheet (up to four
# views), pose guide, motion strip, mannequin overlays of the neighbours, labeled copy, light study, side view,
# backdrop, style and a split cel's other part: sixteen when everything exists.
MAX_IMAGES = 16


def _footprint_gap(block: dict, x: float, z: float) -> float:
    """How far (m) the floor point (x, z) lies outside a layout block's footprint (0 over it): the block as the guide
    draws it, `pos` the base center, `size` [w, h, d], turned by `rot_y` about the vertical."""
    a = math.radians(block.get("rot_y") or 0.0)
    wx, wz = x - block["pos"][0], z - block["pos"][2]
    lx, lz = math.cos(a) * wx - math.sin(a) * wz, math.sin(a) * wx + math.cos(a) * wz
    hw, hd = max(1e-3, block["size"][0] / 2), max(1e-3, block["size"][2] / 2)
    if block.get("shape") in ("cylinder", "sphere"):
        return max(0.0, math.hypot(lx / hw, lz / hd) - 1.0) * min(hw, hd)
    return math.hypot(max(0.0, abs(lx) - hw), max(0.0, abs(lz) - hd))


class Studio(AudioMixin, ScriptMixin, PrevisMixin, PlanMixin, OutdatedMixin, MetricsMixin, EditMixin):
    def __init__(self, store: Store, bus: EventBus):
        self.store = store
        self.bus = bus
        self.lock = store.transaction()
        self.agents = {}   # live registry: id -> {id, kind, name, state, task, since, last}
        self.engine = None  # set by jobs.JobEngine
        self.directors = None  # set by director.DirectorManager
        self.exports = {}  # export task id -> status
        self._why = threading.local()
        from . import meshes
        meshes.ROOT = store.root  # 3D models of library items live in <data>/models

    # Settings ---------------------------------------------------------------------------
    def settings(self) -> dict:
        doc = self.store.get("settings", "studio") or {"id": "studio"}
        merged = dict(DEFAULT_SETTINGS)
        merged.update({k: v for k, v in doc.items() if k not in ("id", "created", "updated")})
        # review classes added later (audio) show up for studios that stored a policy of their own
        merged["review_policy"] = {**DEFAULT_SETTINGS["review_policy"], **(merged.get("review_policy") or {})}
        return merged

    def update_settings(self, changes: dict, by: str = "user") -> dict:
        allowed = set(DEFAULT_SETTINGS)
        bad = set(changes) - allowed
        if bad:
            raise StudioError(f"unknown settings: {', '.join(sorted(bad))}")
        if by != "user" and set(changes) & {"review_policy", "image_workers", "codex_model", "codex_effort",
                                           "max_directors", "claude_command", "codex_command", "min_free_memory_mb",
                                           "worker_recycle_after", "remote_workers", "ssh_command", "audio_enabled",
                                           "audio_workers", "elevenlabs_host", "elevenlabs_keyfile", "elevenlabs_url",
                                           "elevenlabs_month_chars", "tts_model", "sfx_model", "music_model",
                                           "audio_format", "director_host", "director_root"}:
            raise Forbidden("Only the person running the studio can change limits, models and review policy.")
        if "require_previs" in changes:
            if by != "user":
                raise Forbidden("Only the person can switch the previs approval on or off: it is their gate before anything is "
                                "drawn. Ask them.")
            if not isinstance(changes["require_previs"], bool):
                raise StudioError("require_previs is true or false")
        if "animatic_look" in changes and changes["animatic_look"] not in lit.MODES:
            raise StudioError(f"animatic_look is one of {', '.join(lit.MODES)}")
        self._check_audio_settings(changes)
        if by != "user" and set(changes) & {"credits_name", "credits_roles"}:
            raise Forbidden("Only the person can say how they are credited: it is their name.")
        if "credits_name" in changes:
            changes["credits_name"] = str(changes["credits_name"] or "").strip()[:120]
        if "credits_roles" in changes:
            roles = changes["credits_roles"]
            if isinstance(roles, str):
                roles = roles.split(",")
            if not isinstance(roles, (list, tuple)):
                raise StudioError('credits_roles is a list of words like ["Director", "Writer"]')
            changes["credits_roles"] = [str(r).strip()[:40] for r in roles if str(r).strip()][:8]
        with self.lock:
            doc = self.store.get("settings", "studio") or {"id": "studio"}
            doc.update(changes)
            self.store.put("settings", doc)
        self.bus.publish("settings.updated", f"Settings changed: {', '.join(changes)}", by, changes=changes)
        if self.engine:
            self.engine.wake()
        return self.settings()

    # Generic helpers ---------------------------------------------------------------------
    def _get(self, coll: str, id: str) -> dict:
        doc = self.store.get(coll, id)
        if not doc:
            raise NotFound(f"no {coll[:-1]} with id {id}")
        return doc

    def asset(self, id: str) -> dict:
        return self._get("assets", id)

    def shot(self, id: str) -> dict:
        """A shot as the studio works on it: a shot linked to a scene carries the scene's action in shot frames."""
        return scenes.resolve(self.store, self._get("shots", id), fresh=True)

    def project(self, id: str) -> dict:
        return self._get("projects", id)

    def style_of(self, shot: dict | None, project: dict | None) -> dict | None:
        """The style a drawing of the shot is made in: the shot's own (`style_id`: an opening drawn unlike its episode, one style
        per part of it), else the project's; None without either."""
        sid = (shot or {}).get("style_id") or (project or {}).get("style_id")
        return self.store.get("assets", sid) if sid else None

    def set_why(self, why: str):
        """The reason the person gave for the request being handled on this thread (X-Animator-Why)."""
        self._why.value = why or ""

    def _save_shot(self, shot: dict, by: str, message: str, _record: bool = True, **data) -> dict:
        scenes.split(self.store, shot)  # a linked shot's action goes back to its scene
        why = getattr(self._why, "value", "") if by == "user" else ""
        self.bus.publish("shot.updated", message, by, shot_id=shot["id"], **({"why": why} if why else {}), **data)
        if by == "user" and _record:  # the person's own change: the director reads these at the start of its next turn
            self.store.put("actions", {"id": new_id("act"), "ts": now(), "by": by, "shot_id": shot["id"],
                                       "project_id": shot.get("project_id"), "message": message, "why": why,
                                       **{k: v for k, v in data.items() if k in ("layer_id", "cast_id", "f")}})
        return shot

    def mannequin_preview(self, asset_id: str, view: str = "front", preset: str = "stand", size=(768, 1024),
                          body: dict | None = None, markers: list | None = None):
        """The character's own guide mannequin (body shape, proportions, markers) in a pose preset, from the front, side,
        back or three-quarter, exactly as the image model sees mannequins. body, markers: unsaved changes to preview
        (body keys are merged into the saved body; markers replace the saved list)."""
        from . import guide
        asset = self.asset(asset_id)
        if asset["kind"] not in ("character", "composite"):
            raise StudioError("mannequins are for characters")
        member = model.new_cast(asset)
        if body:
            member["body"] = {**member["body"], **self._check_body(body)}
        if markers is not None:
            member["markers"] = self._check_markers(markers)
        if preset not in rig.PRESETS:
            raise StudioError(f"unknown pose preset {preset!r}")
        p = rig.preset(preset)
        h = float(member["body"].get("height_m", 1.7))
        member["keys"] = [{"f": 0, "root": {"pos": [0, 0, 0], "yaw": 0}, "joints": p["joints"], "ease": "linear"}]
        pose = rig.evaluate(member["keys"], 0)
        low = rig.lowest_point(pose, member["body"])
        member["keys"][0]["root"]["pos"][1] = -low
        # Frame the figure: a human fits the usual framing (about 1.4 h tall); a big head or tall shape (a chibi's head
        # rises above height_m) backs the camera off so nothing is cut at the top.
        parts = rig.bones(rig.solve(pose, member["body"]), member["body"])
        top = max((max(b["a"][1], b["b"][1]) + b["radius"]) if b["kind"] == "bone" else b["center"][1] + max(b["radii"]) for b in parts) - low
        top *= 1.07  # headroom: a big head's near side stands out toward the camera and looks taller in perspective
        import math
        half = max(h * 0.6967, top * 0.56)
        mid = h * 0.5 if top <= h * 1.19 else top / 2          # the usual frame spans -0.2 h .. 1.2 h
        d = half / math.tan(math.radians(15))
        yaw = {"front": 0, "three_quarter": 35, "side": 90, "back": 180}.get(view, 0)
        a = math.radians(yaw)
        cam = {"pos": [math.sin(a) * d, mid + h * 0.05, math.cos(a) * d], "target": [0, mid, 0], "fov": 30}
        shot = {"id": "preview", "width": size[0], "height": size[1], "duration": 1, "objects": [], "cast": [member],
                "layers": [], "camera3d": {"keys": [{"f": 0, **cam, "ease": "linear"}]}}
        return guide.render_pose_guide(shot, 0, size=size, window=[0, 0, size[0], size[1]])

    # Floor plans ----------------------------------------------------------------------------------------------------
    def stage_plan(self, shot_id: str, environment_id: str | None = None, by: str = "user") -> dict:
        """Stage the shot's environment floor plan as layout blocks (blocks staged from the plan before are replaced;
        blocks placed by hand stay). Elements linked to library items carry them (and their 3D models)."""
        from . import plans
        with self.lock:
            shot = self.shot(shot_id)
            env_id = environment_id or shot.get("environment_id")
            if not env_id:
                raise StudioError("give the shot an environment (with a floor plan) first")
            env = self.asset(env_id)
            if not env.get("plan"):
                raise StudioError(f"“{env['name']}” has no floor plan yet: draw it in the Environment workspace")
            kept = [o for o in shot["objects"] if not o.get("from_plan")]
            new = []
            for b in plans.blocks(env["plan"]):
                o = {"id": new_id("obj"), "color": "#9aa0a6", **b}
                item = self.store.get("assets", o.get("asset_id") or "") if o.get("asset_id") else None
                if item and item.get("model"):
                    o["model"] = dict(item["model"])
                new.append(o)
            shot["objects"] = kept + new
            shot["environment_id"] = env_id
            self._save_shot(shot, by, f"Staged the floor plan of “{env['name']}” ({len(new)} blocks)")
        return {"blocks": len(new), "kept": len(kept)}

    def plan_camera(self, shot_id: str, name: str, f: int = 0, by: str = "user") -> dict:
        """Key the shot's staging camera at frame f from a camera position drawn on its environment's floor plan."""
        shot = self.shot(shot_id)
        env = self.asset(shot.get("environment_id") or "")
        cam = next((c for c in (env.get("plan") or {}).get("cameras") or [] if c["name"] == name), None)
        if not cam:
            raise StudioError(f"no plan camera called {name!r}")
        return self.set_camera3d_key(shot_id, int(f), pos=cam["pos"], target=cam["target"], fov=cam["fov"], by=by)

    # Scenes (one continuous action, several cameras, a cut list) -----------------------------------------------------
    def _why_data(self, by: str) -> dict:
        """The reason the person gave for the request being handled (X-Animator-Why), as event data."""
        why = getattr(self._why, "value", "") if by == "user" else ""
        return {"why": why} if why else {}

    def _act(self, by: str, message: str, **data):
        """Record the person's own change (with their reason) for the director to read at the start of its next turn, as
        _save_shot does for edits of a shot."""
        if by == "user":
            self.store.put("actions", {"id": new_id("act"), "ts": now(), "by": by, "message": message,
                                       "why": getattr(self._why, "value", ""), **data})

    def scene(self, id: str) -> dict:
        return self._get("scenes", id)

    def scene_view(self, id: str) -> dict:
        """The scene with the shot behind every cut, its shots in order and the ones kept aside (scenes.view)."""
        return scenes.view(self.store, self.scene(id))

    def list_scenes(self, project_id: str | None = None) -> list:
        return self.store.list("scenes", project_id=project_id)

    def create_scene(self, project_id: str, name: str, duration: int = 120, by: str = "user", source=None) -> dict:
        """A new scene with one camera and one cut covering it all (which makes its first shot). source: the script line it
        is made from (script_get)."""
        source = self.script_source(source, project_id, by)
        with self.lock:
            p = self.project(project_id)
            sc = scenes.new_scene(p, name, int(duration))
            if source:
                sc["source"] = source
            self.store.put("scenes", sc)
        self.bus.publish("scene.created", f"Created scene “{sc['name']}”", by, scene_id=sc["id"], project_id=project_id)
        self.set_cuts(sc["id"], sc["cuts"], by)
        return self.scene(sc["id"])

    def scene_from_shot(self, shot_id: str, by: str = "user") -> dict:
        """Turn a shot into a scene: its cast, set, lights and environment become the scene's action, its staging camera
        the scene's first camera; the shot stays (with its layers and drawings) as the scene's first cut."""
        with self.lock:
            shot = self._get("shots", shot_id)
            if shot.get("scene"):
                raise StudioError("this shot already belongs to a scene")
            p = self.project(shot["project_id"])
            sc = scenes.new_scene(p, shot["name"], int(shot["duration"]))
            cam = sc["cameras"][0]
            cam["keys"] = [dict(k) for k in shot["camera3d"]["keys"]]
            sc.update({"cast": [{k: v for k, v in m.items() if k != "layer_id"} for m in shot.get("cast") or []],
                       "objects": shot.get("objects") or [], "lights": shot.get("lights") or [],
                       "audio": shot.get("audio") or [],
                       "environment_id": shot.get("environment_id"), "fps": shot.get("fps", 24),
                       "width": shot.get("width", 1920), "height": shot.get("height", 1080),
                       **({"look": shot["look"]} if shot.get("look") else {})})
            self.store.put("scenes", sc)
            shot["cast_layers"] = {m["id"]: m["layer_id"] for m in shot.get("cast") or [] if m.get("layer_id")}
            shot["scene"] = {"id": sc["id"], "camera_id": cam["id"], "start": 0}
            for k in ("cast", "objects", "lights", "environment_id", "camera3d", "audio", "look"):
                shot.pop(k, None)
            approved = shot.pop("previs", None)
            self.store.put("shots", shot)
            if approved:   # the staging did not change, only where it lives: the person's approval moves to the scene with it
                fp = previs.fingerprint(shot, sc)
                if fp["signature"] == approved.get("signature"):
                    sc["previs"] = {"approved_at": approved["approved_at"], "by": approved["by"], "signature": fp["signature"],
                                    "shots": {shot["id"]: fp}}
                    self.store.put("scenes", sc)
        self.bus.publish("scene.created", f"“{shot['name']}” is now a scene with one camera", by, scene_id=sc["id"],
                         shot_id=shot_id, project_id=shot["project_id"], **self._why_data(by))
        self._act(by, f"Made shot “{shot['name']}” a scene: one action, filmed by {cam['name']} so far (more cameras and "
                      f"cuts can follow)", shot_id=shot_id, scene_id=sc["id"], project_id=shot["project_id"])
        return self.scene(sc["id"])

    def update_scene(self, scene_id: str, changes: dict, by: str = "user") -> dict:
        allowed = {"name", "duration", "look"}
        with self.lock:
            sc = self.scene(scene_id)
            for k, v in changes.items():
                if k not in allowed:
                    raise StudioError(f"cannot change {k} (cameras and cuts have their own calls)")
                if k == "look":   # the scene's color and mood: sky, fog, bloom (docs/design.md "Lit look")
                    self._set_look(sc, v)
                    continue
                sc[k] = int(v) if k == "duration" else v
            self.store.put("scenes", sc)
        self.bus.publish("scene.updated", f"Updated scene “{sc['name']}”", by, scene_id=scene_id,
                         project_id=sc["project_id"], **self._why_data(by))
        self._act(by, f"Changed scene “{sc['name']}”: {', '.join(changes)}", scene_id=scene_id, project_id=sc["project_id"])
        return sc

    @staticmethod
    def _set_look(doc: dict, v) -> None:
        """Merge a `look` change into a shot or scene document (lit.merge_look): by key, null removes a key or the whole look."""
        try:
            look = lit.merge_look(doc.get("look"), v)
        except ValueError as e:
            raise StudioError(str(e)) from None
        if look:
            doc["look"] = look
        else:
            doc.pop("look", None)

    @staticmethod
    def _vec3(v, what: str) -> list:
        try:
            out = [float(c) for c in v]
        except (TypeError, ValueError):
            out = []
        if len(out) != 3 or not all(math.isfinite(c) for c in out):
            raise StudioError(f"{what} must be three numbers [x, y, z]")
        return out

    def add_camera(self, scene_id: str, name: str = "", copy_from: str | None = None, by: str = "user", pos=None,
                   target=None, fov=None, roll=None) -> dict:
        """Another camera on the scene. Given `pos` and/or `target` (a camera placed by hand, say from the editor view)
        it is one key at the scene's first frame, so it films from there throughout, with the lens of `fov` (else of the
        camera it copies, else 35); otherwise it copies the keys of `copy_from`, or looks from a default three-quarter view."""
        with self.lock:
            sc = self.scene(scene_id)
            src = next((c for c in sc["cameras"] if c["id"] == copy_from), None)
            try:
                nm = scenes.camera_name(sc, name)
            except ValueError as e:
                raise StudioError(str(e)) from None
            if pos is not None or target is not None:
                base = src["keys"][0] if src else {"pos": [3.0, 1.5, 5.0], "target": [0, 1.0, 0], "fov": 35}
                keys = [{"f": 0, "pos": self._vec3(pos if pos is not None else base["pos"], "pos"),
                         "target": self._vec3(target if target is not None else base["target"], "target"),
                         "fov": float(fov if fov is not None else base.get("fov", 35)), "roll": float(roll or 0),
                         "ease": "ease_in_out"}]
            elif src:
                keys = [dict(k) for k in src["keys"]]
            else:
                keys = [{"f": 0, "pos": [3.0, 1.5, 5.0], "target": [0, 1.0, 0], "fov": 35, "ease": "ease_in_out"}]
            cam = {"id": new_id("cam"), "name": nm, "keys": keys}
            sc["cameras"].append(cam)
            self.store.put("scenes", sc)
        self.bus.publish("scene.updated", f"Added {cam['name']} to “{sc['name']}”", by, scene_id=scene_id,
                         camera_id=cam["id"], project_id=sc["project_id"], **self._why_data(by))
        self._act(by, f"Added {cam['name']} to scene “{sc['name']}”" + (f", placed at {keys[0]['pos']} looking at "
                  f"{keys[0]['target']}" if pos is not None or target is not None else ""),
                  scene_id=scene_id, project_id=sc["project_id"])
        return cam

    def update_camera(self, scene_id: str, camera_id: str, changes: dict, by: str = "user") -> dict:
        """Rename a camera of the scene (the only thing about a camera that is not a key)."""
        bad = set(changes) - {"name"}
        if bad:
            raise StudioError(f"cannot change {', '.join(sorted(bad))} of a camera (only its name; keys have their own call)")
        with self.lock:
            sc = self.scene(scene_id)
            cam = self._find(sc["cameras"], camera_id, "camera")
            old = cam["name"]
            if "name" in changes:
                if not str(changes["name"] or "").strip():
                    raise StudioError("a camera needs a name")
                others = {**sc, "cameras": [c for c in sc["cameras"] if c["id"] != camera_id]}
                try:
                    cam["name"] = scenes.camera_name(others, changes["name"])
                except ValueError as e:
                    raise StudioError(str(e)) from None
            self.store.put("scenes", sc)
        self.bus.publish("scene.updated", f"Renamed {old} to {cam['name']}", by, scene_id=scene_id, camera_id=camera_id,
                         project_id=sc["project_id"], **self._why_data(by))
        self._act(by, f"Renamed camera {old} to {cam['name']} in scene “{sc['name']}”", scene_id=scene_id,
                  project_id=sc["project_id"])
        return cam

    def set_scene_camera_key(self, scene_id: str, camera_id: str, f: int, pos=None, target=None, fov=None, roll=None,
                             ease=None, by: str = "user", look_at=None, follow=None) -> dict:
        """Key one of the scene's cameras at scene frame f (every shot cut from that camera follows). look_at / follow:
        {cast_id, joint, offset} to aim at, or ride along with, a character's joint (None keeps the key's current setting,
        False clears it), as for the staging camera of a shot."""
        with self.lock:
            sc = self.scene(scene_id)
            cam = self._find(sc["cameras"], camera_id, "camera")
            base = rig.camera_at({"camera3d": {"keys": cam["keys"]}, "cast": sc.get("cast") or []}, f)
            existing = next((k for k in cam["keys"] if k["f"] == int(f)), {})
            key = {"f": int(f), "pos": [float(c) for c in (pos or base["pos"])],
                   "target": [float(c) for c in (target or base["target"])],
                   "fov": float(fov if fov is not None else base.get("fov", 35)),
                   "roll": float(roll if roll is not None else base.get("roll", 0)),
                   "ease": ease or existing.get("ease") or "ease_in_out"}
            for name, rel in (("look_at", look_at), ("follow", follow)):
                rel = existing.get(name) if rel is None else rel
                if rel:
                    member = self._find(sc.get("cast") or [], rel.get("cast_id", ""), "cast member")
                    joint = rel.get("joint") or ("chest" if name == "look_at" else "pelvis")
                    if joint not in rig.JOINT_INDEX:
                        raise StudioError(f"unknown joint {joint!r}")
                    key[name] = {"cast_id": member["id"], "joint": joint,
                                 "offset": [float(c) for c in (rel.get("offset") or [0, 0, 0])][:3]}
            cam["keys"] = timing.upsert_key(cam["keys"], key)
            self.store.put("scenes", sc)
        self.bus.publish("scene.updated", f"Keyed {cam['name']} at scene frame {f}", by, scene_id=scene_id,
                         camera_id=camera_id, f=int(f), project_id=sc["project_id"], **self._why_data(by))
        self._act(by, f"Keyed {cam['name']} at scene frame {f} in scene “{sc['name']}”", scene_id=scene_id,
                  project_id=sc["project_id"], f=int(f))
        return cam

    def delete_scene_camera_key(self, scene_id: str, camera_id: str, f: int, by: str = "user") -> dict:
        """Remove a key of a scene camera (it keeps at least one)."""
        with self.lock:
            sc = self.scene(scene_id)
            cam = self._find(sc["cameras"], camera_id, "camera")
            if not any(k["f"] == int(f) for k in cam["keys"]):
                raise NotFound(f"{cam['name']} has no key at scene frame {f}")
            if len(cam["keys"]) <= 1:
                raise StudioError("a camera keeps at least one key")
            cam["keys"] = [k for k in cam["keys"] if k["f"] != int(f)]
            self.store.put("scenes", sc)
        self.bus.publish("scene.updated", f"Removed {cam['name']}'s key at scene frame {f}", by, scene_id=scene_id,
                         camera_id=camera_id, f=int(f), project_id=sc["project_id"], **self._why_data(by))
        self._act(by, f"Removed {cam['name']}'s key at scene frame {f} in scene “{sc['name']}”", scene_id=scene_id,
                  project_id=sc["project_id"], f=int(f))
        return {"removed": int(f)}

    def set_cuts(self, scene_id: str, cuts: list, by: str = "user") -> dict:
        """The scene's edit: [{camera_id, start, end}] in scene frames, in order of time and not overlapping (gaps are
        allowed: frames no shot shows). Each cut is a shot: kept when a shot of the scene has the cut's camera and start
        (its drawings were made for those frames), created otherwise, with a cel layer per cast member. The project's shot
        order follows the cuts. Shots no longer cut are kept, with their drawings, but leave the order: a cut with their
        camera and start brings them back. Returns {scene, shots (ids in order), created, aside}."""
        with self.lock:
            sc = self.scene(scene_id)
            try:
                norm = scenes.normalize_cuts(cuts, sc)
            except ValueError as e:
                raise StudioError(str(e)) from None
            sc["cuts"] = norm
            self.store.put("scenes", sc)
            p = self.project(sc["project_id"])
            existing = scenes.shots_of(self.store, scene_id)
            order, created = [], []
            for i, (c, sh) in enumerate(zip(norm, scenes.match_shots(existing, norm))):
                cam = next(x for x in sc["cameras"] if x["id"] == c["camera_id"])
                if sh is None:
                    sh = model.new_shot(p, f"{sc['name']} · {i + 1} ({cam['name']})", "", c["end"] - c["start"])
                    sh.update({"fps": sc["fps"], "width": sc["width"], "height": sc["height"]})
                    for k in ("cast", "objects", "camera3d", "environment_id", "audio"):
                        sh.pop(k, None)
                    sh["layers"] = [model.new_layer("background", "Background", step=0)]
                    sh["cast_layers"] = {}
                    sh["scene"] = {"id": scene_id, "camera_id": c["camera_id"], "start": c["start"]}
                    created.append(sh["id"])
                else:
                    sh["duration"] = c["end"] - c["start"]
                self.store.put("shots", sh)
                order.append(sh["id"])
            scenes.sync_layers(self.store, sc)
            old = [s for s in p["shots"] if s in {x["id"] for x in existing} or s in order]
            at = min((p["shots"].index(s) for s in old if s in p["shots"]), default=len(p["shots"]))
            rest = [s for s in p["shots"] if s not in old]
            p["shots"] = rest[:at] + order + rest[at:]
            lifted = bool(p.get("focus_shot_id")) and p["focus_shot_id"] not in p["shots"]   # the shot in production was cut away
            if lifted:
                p["focus_shot_id"] = None
            self.store.put("projects", p)
            view = scenes.view(self.store, sc)
        names = {c["id"]: c["name"] for c in sc["cameras"]}
        edit = ", ".join(f"{names[c['camera_id']]} {c['start']}–{c['end']}" for c in norm)
        self.bus.publish("scene.cuts", f"“{sc['name']}” cut into {len(norm)} shot{'s' if len(norm) != 1 else ''}", by,
                         scene_id=scene_id, project_id=sc["project_id"], **self._why_data(by))
        if lifted:
            self.bus.publish("project.focus", "The shot in production left the edit: every shot runs", by,
                             project_id=sc["project_id"], shot_id=None)
            if self.engine:
                self.engine.wake()
        self._act(by, f"Changed the edit of scene “{sc['name']}” to {len(norm)} cut{'s' if len(norm) != 1 else ''} "
                      f"(scene frames): {edit}", scene_id=scene_id, project_id=sc["project_id"])
        return {"scene": view, "shots": order, "created": created, "aside": view["aside"]}

    def set_focus(self, project_id: str, shot_id: str | None, by: str = "user") -> dict:
        """The one shot of a project in production: the image queue only runs that shot's drawings and plates (library
        work runs regardless). None lifts the focus. Only the person sets it."""
        if by != "user":
            raise Forbidden("only the person chooses which shot is in production")
        with self.lock:
            p = self.project(project_id)
            if shot_id and shot_id not in p["shots"]:
                raise StudioError("that shot is not in this project")
            p["focus_shot_id"] = shot_id or None
            self.store.put("projects", p)
        name = self.store.get("shots", shot_id)["name"] if shot_id else None
        self.bus.publish("project.focus", f"In production: {name}" if name else "No shot in focus: every shot runs",
                         by, project_id=project_id, shot_id=shot_id, **self._why_data(by))
        self._act(by, f"Now drawing only “{name}”: the image queue runs this shot's drawings (library sheets still run)"
                  if name else "Now drawing every shot again: the image queue has no focus", project_id=project_id,
                  shot_id=shot_id)
        if self.engine:
            self.engine.wake()
        return p

    def focus_allows(self, job: dict, focus: dict | None = None) -> bool:
        """Whether the production focus lets this job run (library jobs always may)."""
        sid = job.get("shot_id")
        if not sid:
            return True
        if focus is None:
            focus = {p["id"]: p.get("focus_shot_id") for p in self.store.list("projects")}
        shot = self.store.get("shots", sid)
        f = focus.get((shot or {}).get("project_id"))
        return not f or f == sid

    def frame_states(self, shot_id: str) -> dict:
        """Per cel layer and frame what the frame shows and where its drawing is: "drawn" (an approved drawing made for
        this frame), "outdated" (one made for this frame from something that has since changed: see outdated()), "held"
        (an earlier drawing still stands for the rig), "stale" (an earlier drawing held far from the rig's pose), "review" /
        "running" / "queued" / "waiting" / "failed" (a drawing for this frame in that state), "previs" (a drawing for this
        frame is waiting for the person to approve the shot's previs), "empty" (nothing yet). {layer_id: {"name",
        "states": [...], "jobs": {frame: job_id}, "outdated": {frame: {"why", "text", "redrawing"}}}} ("outdated" only for
        a layer that has such drawings, whatever their frames show now: a redraw may be on its way). A mouth or eyes layer
        adds "want" and "shows": [[frame, label]] where what the frame should show, and what it shows, change; it is
        "stale" where it shows another shape than the frame wants or is cut from another head drawing than the one under the frame."""
        sig = self._frames_signature(shot_id)   # what this answer is made from, so that Studio.acceptance can reuse it (studio_plan.py)
        key = self._shot_key(shot_id)   # what the held and stale frames of a layer are is kept under the shot's revisions
        kept = self._kept(key)
        lay = self._layout(key, kept)
        out = {}
        jobs = [j for j in self.store.list("jobs", shot_id=shot_id) if j.get("layer_id")
                and j["status"] in ("review", "running", "queued", "waiting", "failed")]
        gate = self.previs_gate()   # a waiting drawing the previs holds back shows as "previs", not "waiting"
        docs = self.store.list("drawings", shot_id=shot_id)   # (read once for everything below)
        flagged = self.outdated(shot_id, docs)
        approved = {}   # the frames of each layer that have a drawing with an approved picture
        for d in docs:
            if d.get("blob") and self.store.has_blob(d["blob"]):
                approved.setdefault(d["layer_id"], set()).add(int(d["frame"]))
        by_id, by_job = {d["id"]: d for d in docs}, {j["id"]: j for j in jobs}
        shot = None   # (the whole shot, for the mouth and eyes layers only)
        for lid, info in lay["layers"].items():
            if info["kind"] != "cel":
                continue
            frames = sorted(approved.get(lid, ()))
            member = None
            want, shows = [], []   # (face layers) what the part should show and what it shows: [[frame, label]] at each change
            if info.get("part") in rig.FACE_PARTS and info.get("cast_id"):
                shot = shot or self._staged(key)
                layer = next(l for l in shot["layers"] if l["id"] == lid)
                member = next((c for c in shot["cast"] if c["id"] == layer.get("cast_id")), None)
            if member:
                have = set(frames)
                rws = faces.rows(self.store, shot, layer, member, {d["frame"]: d for d in docs if d["layer_id"] == lid},
                                 kept.setdefault("faces", {}), {k: sorted(v) for k, v in approved.items()})
                kinds = []
                for f, r in enumerate(rws):   # a mouth or eyes drawing is stale when what it shows is not what the frame wants
                    shown = r["shown"]   # (None while the face is turned away from the lens: nothing is shown, nothing is wanted)
                    kinds.append(("drawn" if f in have else "empty") if shown is None else
                                 "stale" if r["stale"] else "drawn" if f in have else "held")
                    if r["want"] is not None and (not want or want[-1][1] != r["want"]):
                        want.append([f, r["want"]])
                    if not shows or shows[-1][1] != r["shows"]:
                        shows.append([f, r["shows"]])
            else:
                kinds, _shown = self._frame_kinds(key, kept, lid, frames)
            states, ids = [], {}
            pending = {}
            for j in jobs:
                if j["layer_id"] == lid and j.get("frame") is not None:
                    rank = ("failed", "waiting", "queued", "review", "running")
                    cur = pending.get(j["frame"])
                    if cur is None or rank.index(j["status"]) > rank.index(cur["status"]):
                        pending[j["frame"]] = j
            if member:
                for d in docs:   # a reused picture still to come waits for the job of its source
                    if d["layer_id"] != lid or not d.get("reuse_of") or d.get("blob"):
                        continue
                    j = by_job.get((by_id.get(d["reuse_of"]) or {}).get("job_id"))
                    if j and d["frame"] not in pending:
                        pending[d["frame"]] = j
            odd = flagged.get(lid) or {}
            for f in range(lay["duration"]):
                if f in pending:
                    held = pending[f]["status"] == "waiting" and not gate(pending[f])
                    states.append("previs" if held else pending[f]["status"])
                    ids[f] = pending[f]["id"]
                else:
                    states.append("outdated" if kinds[f] == "drawn" and f in odd else kinds[f])
            out[lid] = {"name": info["name"], "states": states, "jobs": ids}
            if member:
                out[lid].update(want=want, shows=shows)
            if odd:
                out[lid]["outdated"] = {f: {"why": e["why"], "text": e["text"], "redrawing": f in pending and pending[f]["status"] != "failed"}
                                        for f, e in odd.items()}
        self._keep_frames(shot_id, sig, out)
        return out

    def recent_actions(self, since: float = 0.0, project_id: str | None = None, limit: int = 60) -> list:
        """The person's own changes (with their reasons) since `since`, oldest first."""
        acts = [a for a in self.store.list("actions") if a["ts"] > since and
                (project_id is None or a.get("project_id") == project_id)]
        return acts[-limit:]

    @staticmethod
    def _find(items: list, id: str, what: str) -> dict:
        for it in items:
            if it["id"] == id:
                return it
        raise NotFound(f"no {what} with id {id}")

    def _layer(self, shot: dict, layer_id: str) -> dict:
        return self._find(shot["layers"], layer_id, "layer")

    def _cast(self, shot: dict, cast_id: str) -> dict:
        return self._find(shot["cast"], cast_id, "cast member")

    # Agents ------------------------------------------------------------------------------
    def agent_status(self, agent: str, state: str, task: str = "", kind: str | None = None, **extra) -> dict:
        a = self.agents.get(agent) or {"id": agent, "kind": kind or agent.split("-")[0], "name": agent, "since": now()}
        if kind:
            a["kind"] = kind
        if a.get("state") != state:
            a["since"] = now()
        a.update({"state": state, "task": task, "last": now(), **extra})
        self.agents[agent] = a
        self.bus.publish("agent.updated", task or state, agent, state=state, kind=a["kind"])
        return a

    def list_agents(self) -> list:
        return sorted(self.agents.values(), key=lambda a: a["id"])

    # Library -----------------------------------------------------------------------------
    def list_assets(self, kind: str | None = None, q: str | None = None) -> list:
        items = self.store.list("assets", kind=kind)
        if q:
            ql = q.lower()
            items = [a for a in items if ql in (a["name"] + " " + a.get("description", "") + " " +
                                                " ".join(a.get("tags", []))).lower()]
        return items

    def create_asset(self, kind: str, name: str, description: str = "", by: str = "user", request_sheet=False,
                     workspace: str | None = None, **extra) -> dict:
        source = self.script_source(extra.pop("source", None), by=by)   # the script line it is made from, if any
        extra = {k: v for k, v in extra.items() if k in ("tags", "parents", "style_id", "key_color", "body", "base")}
        if extra.get("base") not in (None, "skivvies", "dressed"):
            raise StudioError("base is 'skivvies' (a neutral base body for outfits) or 'dressed' (drawn as described)")
        if extra.get("body") is not None:
            extra["body"] = {"height_m": 1.7, "head_scale": 1.0, "build": 1.0, **self._check_body(extra["body"])}
        scope = self.directors.scope_of(by) if self.directors else None
        if scope is not None and kind not in scope:
            raise Forbidden(f"this conversation is in the {'/'.join(scope)} workspace: {kind} items are made in their own "
                            "workspace")
        if workspace and (workspace not in model.WORKSPACES or workspace in model.DESKS):
            raise StudioError(f"workspace is one of {', '.join(w for w in model.WORKSPACES if w not in model.DESKS)}")
        asset = model.new_asset(kind, name, description, created_by=by, **extra)
        asset["workspace"] = workspace or next((w for w, ks in model.WORKSPACES.items() if kind in ks and w not in model.DESKS), None)
        if source:
            asset["source"] = source
        self.store.put("assets", asset)
        self.bus.publish("asset.created", f"Added {kind} “{asset['name']}” to the library", by, asset_id=asset["id"])
        if request_sheet:
            self.request_sheet(asset["id"], by=by)
        return self.asset(asset["id"])

    BODY_KEYS = ("height_m", "head_scale", "build", "preset", "proportions", "girth", "ears", "limits")

    @classmethod
    def _check_body(cls, body) -> dict:
        """A character body with its numbers parsed and its mannequin shape (preset, proportions, girth) checked."""
        if not isinstance(body, dict):
            raise StudioError("body is an object: {height_m, head_scale, build, preset, proportions, girth}")
        bad = [k for k in body if k not in cls.BODY_KEYS]
        if bad:
            raise StudioError(f"unknown body keys {bad}; use {', '.join(cls.BODY_KEYS)}")
        try:
            return rig.check_body(body)
        except (TypeError, ValueError) as e:
            raise StudioError(str(e)) from None

    def update_asset(self, id: str, changes: dict, by: str = "user") -> dict:
        allowed = {"name", "description", "tags", "style_id", "key_color", "body", "base", "markers", "model", "plan",
                   "voice"}
        with self.lock:
            asset = self.asset(id)
            for k, v in changes.items():
                if k not in allowed:
                    raise StudioError(f"cannot change {k}")
                if k == "voice":
                    if asset["kind"] not in ("character", "composite"):
                        raise StudioError("only characters speak")
                    if v is None:  # null takes the voice away
                        asset.pop("voice", None)
                        continue
                    v = self._check_voice(v)
                if k == "markers":
                    v = self._check_markers(v)
                if k == "plan":
                    from . import plans
                    try:
                        v = plans.check(v)
                    except (ValueError, KeyError, TypeError) as e:
                        raise StudioError(f"floor plan: {e}")
                if k == "body":
                    v = self._check_body(v)
                asset[k] = v
            self.store.put("assets", asset)
            if "model" in changes or "markers" in changes:  # scenes hold the action of linked shots
                for sc in self.store.list("scenes"):
                    hit = False
                    for o in sc.get("objects") or []:
                        if "model" in changes and o.get("asset_id") == id:
                            o["model"] = dict(asset["model"]) if asset.get("model") else None
                            hit = True
                    for m in sc.get("cast") or []:
                        if "markers" in changes and m.get("asset_id") == id:
                            m["markers"] = list(asset["markers"])
                            hit = True
                    if hit:
                        self.store.put("scenes", sc)
            if "model" in changes:  # every layout block linked to this item shows the model
                for shot in self.store.list("shots"):
                    hit = False
                    for o in shot.get("objects") or []:
                        if o.get("asset_id") == id:
                            if asset.get("model"):
                                o["model"] = dict(asset["model"])
                            else:
                                o.pop("model", None)
                            hit = True
                    if hit:
                        self.store.put("shots", shot)
            if "markers" in changes:  # every cast member of this character carries the markers into its guides
                for shot in self.store.list("shots"):
                    hit = False
                    for m in shot.get("cast") or []:
                        if m.get("asset_id") == id:
                            m["markers"] = list(asset["markers"])
                            hit = True
                    if hit:
                        self.store.put("shots", shot)
        self.bus.publish("asset.updated", f"Updated “{asset['name']}”", by, asset_id=id)
        return asset

    def make_model(self, asset_id: str, yaw: float = 0.0, by: str = "user") -> dict:
        """Build a 3D reference model of a library item from its approved views with Hi3D (cheapest settings; costs
        the person's Hi3D credits) in the background; when done, every layout block linked to the item shows the model
        in the guides. yaw: degrees to turn the model so its front faces the block's front (+Z)."""
        from . import hi3d

        asset = self.asset(asset_id)
        views = {}
        for name, v in (("front", "front"), ("back", "back"), ("side", "left")):
            blob = ((asset["views"].get(name) or {}).get("approved") or {}).get("blob")
            if blob:
                views[v] = self.store.blob_path(blob).read_bytes()
        if "front" not in views:
            raise StudioError("approve the item's front view first")

        def run():
            try:
                glb = hi3d.image_to_model(views)
                digest = self.store.put_model(glb)
                self.update_asset(asset_id, {"model": {"id": digest, "yaw": float(yaw), "kind": asset["kind"]}}, by)
                self.bus.publish("asset.model", f"3D reference model of “{asset['name']}” is ready", by, asset_id=asset_id)
            except Exception as e:  # noqa: BLE001 - reported to the person
                self.bus.publish("asset.model_failed", f"Could not build a model of “{asset['name']}”: {e}", by,
                                 asset_id=asset_id)

        threading.Thread(target=run, daemon=True).start()
        self.bus.publish("asset.model_started", f"Building a 3D reference model of “{asset['name']}” (Hi3D)", by,
                         asset_id=asset_id)
        return {"started": True}

    @staticmethod
    def _check_markers(markers) -> list:
        """Markers: [{name, joint, at: [x, y, z] meters in the joint's frame for a 1.7 m body (x = the character's
        left, y = up the bone, z = front), size (m), color (#rrggbb), normal?}]."""
        out = []
        for m in markers or []:
            if not m.get("name") or m.get("joint") not in rig.JOINT_INDEX:
                raise StudioError(f"a marker needs a name and a joint ({', '.join(rig.JOINT_INDEX)})")
            out.append({"name": str(m["name"])[:60], "joint": m["joint"],
                        "at": [float(c) for c in (list(m.get("at") or [0, 0, 0]) + [0, 0, 0])[:3]],
                        "size": float(m.get("size", 0.02)), "color": str(m.get("color") or "#ff00ff"),
                        **({"normal": [float(c) for c in m["normal"][:3]]} if m.get("normal") else {})})
        return out

    def delete_asset(self, id: str, by: str = "user") -> dict:
        if by != "user":
            raise Forbidden("Only the person can delete library items.")
        asset = self.asset(id)
        users = [a["name"] for a in self.store.list("assets") if id in a.get("parents", [])]
        users += [s["name"] for s in self.store.list("shots") if any(c["asset_id"] == id for c in s["cast"])]
        if users:
            raise StudioError(f"“{asset['name']}” is still used by: {', '.join(users)}")
        self.store.delete("assets", id)
        self.bus.publish("asset.deleted", f"Deleted “{asset['name']}”", by, asset_id=id)
        return {"deleted": id}

    def create_composite(self, name: str, character_id: str, wear_ids: list, description: str = "",
                         by: str = "user", request_sheet: bool = True) -> dict:
        """A character wearing outfits/accessories. Its sheet is generated from the parts' approved references."""
        char = self.asset(character_id)
        if char["kind"] not in ("character", "composite"):
            raise StudioError("the base must be a character (or another composite)")
        parts = [self.asset(i) for i in wear_ids]
        for p in parts:
            if p["kind"] not in ("outfit", "accessory"):
                raise StudioError(f"“{p['name']}” is a {p['kind']}; only outfits and accessories can be worn")
        desc = description or f"{char['name']} wearing " + ", ".join(p["name"] for p in parts)
        return self.create_asset("composite", name, desc, by=by, parents=[char["id"]] + list(wear_ids),
                                 style_id=char.get("style_id"), key_color=char.get("key_color"),
                                 body=dict(char.get("body") or {}), request_sheet=request_sheet)

    def create_variant(self, source_id: str, name: str, description: str, by: str = "user",
                       request_sheet: bool = True) -> dict:
        src = self.asset(source_id)
        return self.create_asset(src["kind"], name, description, by=by, parents=[src["id"]],
                                 style_id=src.get("style_id"), key_color=src.get("key_color"),
                                 body=src.get("body"), request_sheet=request_sheet)

    def import_view(self, asset_id: str, view: str, png: bytes, by: str = "user") -> dict:
        """Use an existing picture as an approved reference view."""
        with self.lock:
            asset = self.asset(asset_id)
            if view not in asset["views"] and view in model.detail_keys(asset["kind"]):
                asset["views"][view] = {"approved": None, "history": []}   # a detail sheet joins on first use
            if view not in asset["views"]:
                raise StudioError(f"{asset['kind']} sheets have views: {', '.join(asset['views'])}")
            blob = self.store.put_blob(png)
            self._approve_view(asset, view, blob, None, by)
        return self.asset(asset_id)

    def _approve_view(self, asset: dict, view: str, blob: str, job_id, by: str):
        v = asset["views"][view]
        if v.get("approved"):
            v["history"].append(v["approved"])
        version = len(v["history"]) + 1
        v["approved"] = {"blob": blob, "job": job_id, "version": version, "by": by, "ts": now()}
        self.store.put("assets", asset)
        self.bus.publish("asset.view_approved", f"Approved {view} view of “{asset['name']}” (v{version})", by,
                         asset_id=asset["id"], view=view, blob=blob)

    def request_sheet(self, asset_id: str, views: list | None = None, direction: str = "", by: str = "user") -> list:
        """Queue reference-sheet views. The hero view goes first; other views wait for it to be approved."""
        asset = self.asset(asset_id)
        keys = model.view_keys(asset["kind"])
        details = model.detail_keys(asset["kind"])
        views = views or keys
        for v in views:
            if v not in keys and v not in details:
                raise StudioError(f"{asset['kind']} sheets have views: {', '.join(keys + details)}")
        if any(v in details and v not in asset["views"] for v in views):  # detail sheets join the asset when first asked for
            for v in views:
                asset["views"].setdefault(v, {"approved": None, "history": []})
            self.store.put("assets", asset)
        hero = keys[0]
        deps_parts = []
        for pid in asset.get("parents", []):
            parent = self.asset(pid)
            for pv in model.view_keys(parent["kind"]):
                if not parent["views"][pv].get("approved"):
                    deps_parts.append({"view": [pid, pv]})
        jobs = []
        for v in views:
            deps = list(deps_parts)
            if v != hero:
                deps.append({"view": [asset_id, hero]})
            jobs.append(self._new_job("reference_view", by, asset_id=asset_id, view=v, deps=deps,
                                      request={"direction": direction}, review_class="reference",
                                      title=f"{asset['name']} · {v.replace('_', ' ')}"))
        return jobs

    # Projects and shots ----------------------------------------------------------------------
    def list_projects(self) -> list:
        return self.store.list("projects")

    def create_project(self, name: str, description: str = "", by: str = "user", **extra) -> dict:
        extra = {k: v for k, v in extra.items() if k in ("fps", "width", "height", "style_id", "context")}
        if "context" in extra:   # what the image model is given with each drawing (animator/context.py): the person's to set
            if by != "user":
                raise Forbidden("Only the person can choose what the image model is given with each drawing (context).")
            extra["context"] = strategies.check(extra["context"])
        p = model.new_project(name, description, **extra)
        self.store.put("projects", p)
        self.bus.publish("project.created", f"Created project “{p['name']}”", by, project_id=p["id"])
        return p

    def update_project(self, id: str, changes: dict, by: str = "user") -> dict:
        allowed = {"name", "description", "fps", "width", "height", "style_id", "shots", "context"}
        with self.lock:
            p = self.project(id)
            for k, v in changes.items():
                if k not in allowed:
                    raise StudioError(f"cannot change {k}")
                if k == "shots" and sorted(v) != sorted(p["shots"]):
                    raise StudioError("shots may only be reordered here")
                if k == "context":   # what the image model is given with each drawing (animator/context.py): the person's to set
                    if by != "user":
                        raise Forbidden("Only the person can choose what the image model is given with each drawing (context).")
                    v = strategies.check(v)
                p[k] = v
            self.store.put("projects", p)
        self.bus.publish("project.updated", f"Updated project “{p['name']}”", by, project_id=id)
        return p

    def create_shot(self, project_id: str, name: str, action: str = "", duration: int = 72, by: str = "user",
                    environment_id: str | None = None, seconds: float | None = None, background: bool = True,
                    source=None) -> dict:
        source = self.script_source(source, project_id, by)
        with self.lock:
            p = self.project(project_id)
            if seconds:
                duration = max(1, round(seconds * p.get("fps", 24)))
            shot = model.new_shot(p, name, action, duration, environment_id=environment_id)
            if source:
                shot["source"] = source
            if background:  # the credits shot has none: a roll over black
                shot["layers"].append(model.new_layer("background", "Background", step=0))
            self.store.put("shots", shot)
            p["shots"].append(shot["id"])
            self.store.put("projects", p)
        self.bus.publish("shot.created", f"Created shot “{shot['name']}” ({duration} frames)", by,
                         shot_id=shot["id"], project_id=project_id)
        return shot

    def update_shot(self, id: str, changes: dict, by: str = "user") -> dict:
        allowed = {"name", "action", "duration", "fps", "environment_id", "transition_in", "transition_out",
                   "depth_sort", "lights", "plan", "look", "style_id"}
        with self.lock:
            shot = self.shot(id)
            planned = None   # what the plan's change was, in words (docs/design.md "Shot plans")
            for k, v in changes.items():
                if k not in allowed:
                    raise StudioError(f"cannot change {k} here")
                if k == "duration" and shot.get("scene") and int(v) != int(shot["duration"]):
                    # The cut list is the edit: a later set_cuts would put the length back, and the next shot would overlap.
                    raise StudioError("This shot is a cut of a scene, so its length is the length of its cut: move the cut "
                                      "point on the timeline's Cuts row (scene_cuts) instead.")
                if k == "look":   # sky, fog and bloom of the lit animatic (a shot of a scene: the scene's look)
                    self._set_look(shot, v)
                    continue
                if k == "style_id":   # the shot's own style, over the project's (style_of); empty: the project's again
                    if v:
                        if self.asset(v)["kind"] != "style":
                            raise StudioError("style_id names a style of the library (an asset of kind style)")
                        shot["style_id"] = v
                    else:
                        shot.pop("style_id", None)
                    continue
                if k == "plan":
                    plan, planned = shotplan.merge(shot.get("plan"), v, by)   # (the person alone ticks a judged criterion)
                    if plan:
                        shot["plan"] = plan
                    else:
                        shot.pop("plan", None)
                    continue
                shot[k] = v
            if set(changes) == {"plan"}:
                if not planned:
                    return shot   # nothing in it was new
                self.set_why("")   # the plan is the person's own words about the shot: a reason given for an earlier edit is not its reason
                return self._save_shot(shot, by, f"Updated the plan of “{shot['name']}”: {'; '.join(planned)}", plan=True)
            return self._save_shot(shot, by, f"Updated shot “{shot['name']}”: {', '.join(changes)}")

    def delete_shot(self, id: str, by: str = "user") -> dict:
        if by != "user":
            raise Forbidden("Only the person can delete shots.")
        with self.lock:
            shot = self.shot(id)
            p = self.store.get("projects", shot["project_id"])
            lifted = False
            if p:
                p["shots"] = [s for s in p["shots"] if s != id]
                lifted = p.get("focus_shot_id") == id   # the shot in production is gone: the queue must not wait on it
                if lifted:
                    p["focus_shot_id"] = None
                self.store.put("projects", p)
            self.store.delete("shots", id)
        self.bus.publish("shot.deleted", f"Deleted shot “{shot['name']}”", by, shot_id=id)
        if lifted:
            self.bus.publish("project.focus", "The shot in production was deleted: every shot runs", by, project_id=p["id"],
                             shot_id=None)
            if self.engine:
                self.engine.wake()
        return {"deleted": id}

    # Cast and rig ----------------------------------------------------------------------------
    def add_cast(self, shot_id: str, asset_id: str, name: str | None = None, by: str = "user",
                 pos=None, yaw: float = 0, preset: str = "stand", source=None) -> dict:
        asset = self.asset(asset_id)
        if asset["kind"] not in ("character", "composite"):
            raise StudioError("only characters and composites can be cast")
        source = self.script_source(source, self._get("shots", shot_id)["project_id"], by) if source else None
        with self.lock:
            shot = self.shot(shot_id)
            member = model.new_cast(asset, name)
            if source:
                member["source"] = source
            layer = model.new_layer("cel", member["name"], cast_id=member["id"], fit="cover")
            member["layer_id"] = layer["id"]
            p = rig.preset(preset)
            pos = self._vec3(pos or [0, 0, 0], "pos")
            pos[1] = pos[1] + rig.stand_y(p["joints"], member["body"], p["root_dy"], {"yaw": yaw})
            member["keys"] = [{"f": 0, "root": {"pos": pos, "yaw": yaw}, "joints": p["joints"], "expression": "",
                               "ease": "ease_in_out"}]
            shot["cast"].append(member)
            shot["layers"].append(layer)
            self._save_shot(shot, by, f"Cast “{member['name']}” in “{shot['name']}”", cast_id=member["id"])
        return member

    def update_cast(self, shot_id: str, cast_id: str, changes: dict, by: str = "user") -> dict:
        """Recast or rename a cast member, keeping their animation, layer and drawings: e.g. swap Bob for the
        composite “Bob in Uniform A” once the staging is approved. The rig keeps the member's body proportions."""
        with self.lock:
            shot = self.shot(shot_id)
            member = self._cast(shot, cast_id)
            for k, v in changes.items():
                if k == "asset_id":
                    asset = self.asset(v)
                    if asset["kind"] not in ("character", "composite"):
                        raise StudioError("only characters and composites can be cast")
                    member["asset_id"] = asset["id"]
                elif k == "name":
                    member["name"] = str(v).strip() or member["name"]
                    layer = next((l for l in shot["layers"] if l["id"] == member.get("layer_id")), None)
                    if layer:
                        layer["name"] = member["name"]
                    for l in faces.member_layers(shot, cast_id):   # the head, eyes and mouth cels keep "Name · part"
                        if l.get("part") in ("head", *rig.FACE_PARTS):
                            l["name"] = f"{member['name']} · {l['part']}"
                elif k == "body":  # merged into the member's body; a key set to null is removed
                    merged = {**member["body"], **self._check_body(v or {})}
                    member["body"] = {b: x for b, x in merged.items() if x is not None}
                elif k == "palette":   # the lit mannequin's costume colors: merged by key; null puts a key (or all of them) back
                    try:
                        palette = lit.merge_palette(member.get("palette"), v)
                    except ValueError as e:
                        raise StudioError(str(e)) from None
                    if palette:
                        member["palette"] = palette
                    else:
                        member.pop("palette", None)
                elif k in ("blinks", "auto_blinks"):   # frames where the eyes blink: a list, or natural ones (faces.parse_blinks)
                    if k == "auto_blinks" and not v:
                        continue
                    try:
                        member["blinks"] = faces.parse_blinks("auto" if k == "auto_blinks" else v, shot, member)
                    except ValueError as e:
                        raise StudioError(str(e)) from None
                else:
                    raise StudioError(f"cannot change {k}; use asset_id, name, body, palette, blinks or auto_blinks")
            if set(changes) <= {"palette"}:
                self._save_shot(shot, by, f"Colored “{member['name']}”: {', '.join((member.get('palette') or {}) or ['the default palette'])}",
                                cast_id=cast_id)
            elif set(changes) <= {"blinks", "auto_blinks"}:
                n = len([b for b in member.get("blinks") or [] if 0 <= b < shot["duration"]])
                self._save_shot(shot, by, f"“{member['name']}” blinks {n} time{'s' if n != 1 else ''} in “{shot['name']}”",
                                cast_id=cast_id)
            else:
                names = self.asset(member["asset_id"])["name"]
                self._save_shot(shot, by, f"“{member['name']}” is now played by “{names}”", cast_id=cast_id)
        return member

    def remove_cast(self, shot_id: str, cast_id: str, by: str = "user") -> dict:
        with self.lock:
            shot = self.shot(shot_id)
            member = self._cast(shot, cast_id)
            shot["cast"] = [c for c in shot["cast"] if c["id"] != cast_id]
            shot["layers"] = [l for l in shot["layers"] if l.get("cast_id") != cast_id]
            for o in shot["objects"]:   # what they held goes back to where its keys or its place say
                if o.get("holds"):
                    o["holds"] = [h for h in o["holds"] if h["cast_id"] != cast_id]
                    if not o["holds"]:
                        o.pop("holds")
            self._save_shot(shot, by, f"Removed “{member['name']}” from the shot")
        return {"removed": cast_id}

    @staticmethod
    def _check_pose_args(joints=None, ease=None, hands=None):
        for name in joints or {}:
            if name not in rig.POSABLE:
                raise StudioError(f"unknown joint {name!r}; posable joints: {', '.join(rig.POSABLE)}")
        if ease and ease not in model.EASES:
            raise StudioError(f"ease must be one of {', '.join(model.EASES)}")
        for side, spec in (hands or {}).items():
            if side not in ("l", "r"):
                raise StudioError("hands are 'l' and 'r'")
            if isinstance(spec, str) and spec not in rig.HAND_SHAPES:
                raise StudioError(f"unknown hand shape {spec!r}; shapes: {', '.join(rig.HAND_SHAPES)}")

    @staticmethod
    def _pose_key(member: dict, f: int, joints=None, root=None, expression=None, ease=None, replace=False, hands=None) -> dict:
        """The pose key at frame f with these changes over the key there, or over the pose evaluated there."""
        existing = next((k for k in member["keys"] if k["f"] == f), None)
        base = existing or rig.evaluate(member["keys"], f)
        key = {"f": f,
               "root": dict(base.get("root") or {"pos": [0, 0, 0], "yaw": 0}),
               "joints": {} if replace else {k: list(v) for k, v in (base.get("joints") or {}).items()},
               "expression": base.get("expression", ""),
               "ease": (existing or {}).get("ease", "ease_in_out")}
        if root:
            if "pos" in root:
                key["root"]["pos"] = [float(c) for c in root["pos"]][:3]
            for axis in ("yaw", "pitch", "roll"):
                if axis in root:
                    key["root"][axis] = float(root[axis])
        for name, v in (joints or {}).items():
            key["joints"][name] = [float(c) for c in (list(v) + [0, 0, 0])[:3]]
        if expression is not None:
            key["expression"] = expression
        if ease:
            key["ease"] = ease
        if base.get("hands"):
            key["hands"] = dict(base["hands"])
        for side, spec in (hands or {}).items():
            key.setdefault("hands", {})[side] = rig.hand_shape(spec)
        return key

    def set_pose_key(self, shot_id: str, cast_id: str, f: int, joints: dict | None = None, root: dict | None = None,
                     expression: str | None = None, ease: str | None = None, replace: bool = False,
                     by: str = "user", hands: dict | None = None) -> dict:
        """Create or edit the pose key at frame f. Unless replace, unspecified joints keep the evaluated pose. hands:
        {"l"|"r": shape name (rig.HAND_SHAPES) or {shape, curl: [thumb, index, middle, ring, pinky], spread}}."""
        self._check_pose_args(joints, ease, hands)
        with self.lock:
            shot = self.shot(shot_id)
            member = self._cast(shot, cast_id)
            f = int(f)
            key = self._pose_key(member, f, joints, root, expression, ease, replace, hands)
            member["keys"] = timing.upsert_key(member["keys"], key)
            self._save_shot(shot, by, f"Posed “{member['name']}” at frame {f}", cast_id=cast_id, frame=f)
        return key

    def set_pose_keys(self, shot_id: str, cast_id: str, keys: list, clear=None, by: str = "user") -> dict:
        """Many pose keys of one cast member in one write: each {f, joints, root, expression, ease, replace, hands} as
        set_pose_key takes it, applied in order (a key builds on the ones before it, as single calls would). clear = [f0, f1]
        first removes the member's keys in that range. One save, so a staging tool can put a whole performance at once
        (a scene of an episode is a megabyte: a call per key rewrote it a thousand times)."""
        if not isinstance(keys, list) or not keys:
            raise StudioError("keys is a list of pose keys ({f, joints, root, ...})")
        if len(keys) > 5000:
            raise StudioError("at most 5000 keys in one call")
        for k in keys:
            if not isinstance(k, dict) or "f" not in k:
                raise StudioError("every key needs its frame f")
            self._check_pose_args(k.get("joints"), k.get("ease"), k.get("hands"))
        with self.lock:
            shot = self.shot(shot_id)
            member = self._cast(shot, cast_id)
            removed = 0
            if clear is not None:
                f0, f1 = int(clear[0]), int(clear[1])
                before = len(member["keys"])
                member["keys"] = [k for k in member["keys"] if not (f0 <= k["f"] <= f1)]
                removed = before - len(member["keys"])
            for k in keys:
                key = self._pose_key(member, int(k["f"]), k.get("joints"), k.get("root"), k.get("expression"), k.get("ease"),
                                     bool(k.get("replace", False)), k.get("hands"))
                member["keys"] = timing.upsert_key(member["keys"], key)
            lo, hi = min(int(k["f"]) for k in keys), max(int(k["f"]) for k in keys)
            self._save_shot(shot, by, f"Posed “{member['name']}”: {len(keys)} keys, frames {lo} to {hi}", cast_id=cast_id)
        return {"keys": len(keys), "removed": removed, "start": lo, "end": hi}

    def apply_preset(self, shot_id: str, cast_id: str, f: int, preset: str, mirror: bool = False,
                     expression: str | None = None, by: str = "user") -> dict:
        p = rig.preset(preset, mirror)
        shot = self.shot(shot_id)
        member = self._cast(shot, cast_id)
        current = rig.evaluate(member["keys"], f)
        root = dict(current["root"])
        root["pos"] = [root["pos"][0], rig.stand_y(p["joints"], member["body"], p["root_dy"], root), root["pos"][2]]
        return self.set_pose_key(shot_id, cast_id, f, joints=p["joints"], root=root, expression=expression,
                                 replace=True, by=by)

    def delete_pose_key(self, shot_id: str, cast_id: str, f: int, by: str = "user") -> dict:
        with self.lock:
            shot = self.shot(shot_id)
            member = self._cast(shot, cast_id)
            member["keys"] = [k for k in member["keys"] if k["f"] != int(f)]
            self._save_shot(shot, by, f"Removed pose key at frame {f} for “{member['name']}”", cast_id=cast_id)
        return {"removed": f}

    @staticmethod
    def _continuous_yaw(before: float, new: list) -> list:
        """Generated keys face their direction of travel (atan2, -180..180): shift each by whole turns so it is within
        half a turn of the key before it, or 179 and -179 would spin the character all the way round in between.
        Intended turns (a jump's twist) are kept because they are spread over several keys."""
        prev = before
        for k in new:
            r = k.get("root") or {}
            if "yaw" in r:
                y = r["yaw"]
                y += 360 * round((prev - y) / 360)
                r["yaw"] = y
                prev = y
        return new

    @staticmethod
    def _planner_error(e: Exception) -> StudioError:
        """A planner's complaint (a ValueError) as the studio's own error, a sentence."""
        text = str(e)
        return StudioError(text[:1].upper() + text[1:])

    @staticmethod
    def _keys_between(member: dict, start: int, end: int) -> int:
        """How many pose keys a motion over start..end replaces."""
        return sum(1 for k in member["keys"] if start <= k["f"] <= end)

    @staticmethod
    def _low(member: dict, f: int) -> bool:
        """Is the character sitting (or crouching) at frame f: its hips well under where they are when it stands. A walk, a
        turn and a jump start from standing, so their previews say so when this is true at the first frame."""
        body = member.get("body")
        w = rig.solve(rig.evaluate(member["keys"], f), body)
        rest = rig.solve(rig.blank_pose(), body)["l_hip"]["pos"][1]
        return (w["l_hip"]["pos"][1] + w["r_hip"]["pos"][1]) / 2 < 0.78 * rest

    def walk(self, shot_id: str, cast_id: str, start: int, end: int | None, to, frm=None, run: bool = False,
             stride: float | None = None, by: str = "user", via=(), style: str = "normal", preview: bool = False,
             pace: str | None = None, moving_in: bool = False, moving_out: bool = False) -> dict:
        """Walk (or run) from where the character stands (or `frm`) through `via` to `to`, replacing the keys in
        start..end. Without `end`, a `pace` (gait.PACES: stroll, walk, brisk, run) sets the time from the length of the
        route. moving_in / moving_out: already under way at `start` / still going at `end` (a cut that catches someone
        mid-run: gait.flying_keys), still passing `frm` at `start` and `to` at `end`. preview: answer with the plan (route,
        footsteps and when they land, frames, note, how many keys it would replace) and change nothing."""
        from . import gait
        if (style or "normal") not in gait.STYLES:
            raise StudioError(f"walk style is one of {', '.join(gait.STYLES)}")
        if pace is not None and pace not in gait.PACES:
            raise StudioError(f"pace is one of {', '.join(gait.PACES)}")
        if end is None and pace is None:
            raise StudioError("say when the walk ends (end), or how fast it goes (pace)")
        with self.lock:
            shot = self.shot(shot_id)
            member = self._cast(shot, cast_id)
            start = int(start)
            now_root = rig.evaluate(member["keys"], start)["root"]
            if frm is None:
                frm = [now_root["pos"][0], now_root["pos"][2]]
            pitch0 = now_root.get("pitch", 0.0)
            via = [list(v)[:2] for v in via or ()]
            style, fps = style or "normal", shot.get("fps", 24)
            if pace is not None:
                run = gait.PACES[pace]["run"]
            capped = False
            try:
                if end is None:
                    paced = gait.pace_frames(frm, to, member["body"], pace, fps, via, style)
                    end, capped = start + paced["frames"], paced["capped"]
                end = int(end)
                if preview:
                    p = gait.plan(start, end, frm, to, member["body"], run, stride, fps, via, style)
                    return {"preview": True, "start": start, "end": end, "frames": end - start, "pace": pace, "capped": capped,
                            "from": [round(float(c), 3) for c in frm], "to": [round(float(c), 3) for c in to[:2]],
                            "via": via, **gait.describe(p, member["body"]), "seated": self._low(member, start),
                            "replaces": self._keys_between(member, start, end)}
                if moving_in or moving_out:
                    new = gait.flying_keys(start, end, frm, to, member["body"], run, stride, pitch0, fps, via=via, style=style,
                                           moving_in=bool(moving_in), moving_out=bool(moving_out))
                else:
                    new = rig.walk_keys(start, end, frm, to, member["body"].get("height_m", 1.7), stride, run, pitch0,
                                        body=member["body"], fps=fps, via=via, style=style)
            except ValueError as e:
                raise self._planner_error(e) from None
            note = getattr(gait.gait_keys, "note", "")
            new = self._continuous_yaw(now_root.get("yaw", 0.0), new)
            new = self._carrying(shot, member, new)   # what they carry rides along: its arm stays in the carry pose
            keys = [k for k in member["keys"] if not (start <= k["f"] <= end)]
            for k in new:
                keys = timing.upsert_key(keys, k)
            member["keys"] = keys
            self._save_shot(shot, by, f"“{member['name']}” {'runs' if run else 'walks'} from frame {start} to {end}"
                            + (f" ({note})" if note else ""), cast_id=cast_id)
        return {"keys": len(new), "start": start, "end": end, **({"note": note} if note else {})}

    def turn(self, shot_id: str, cast_id: str, start: int, end: int, yaw: float | None = None, toward=None,
             by: str = "user", preview: bool = False) -> dict:
        """Turn on the spot to face `yaw` degrees (0 faces +z, toward the default camera; 90 faces +x) or the floor
        point `toward` [x, z], stepping around (gait.turn_keys) rather than spinning on planted feet; replaces the keys
        in [start, end]. preview: answer with the steps it would take and change nothing."""
        from . import gait
        if yaw is None and toward is None:
            raise StudioError("give the direction to face (yaw) or a point to face (toward)")
        with self.lock:
            shot = self.shot(shot_id)
            member = self._cast(shot, cast_id)
            now = rig.evaluate(member["keys"], start)["root"]
            pos = [now["pos"][0], now["pos"][2]]
            yaw0 = float(now.get("yaw", 0.0))
            if toward is not None:
                if math.hypot(float(toward[0]) - pos[0], float(toward[1]) - pos[1]) < 0.05:
                    raise StudioError("That point is where the character stands; pick one further away to face it.")
                yaw = math.degrees(math.atan2(float(toward[0]) - pos[0], float(toward[1]) - pos[1]))
            turn = (float(yaw) - yaw0 + 180.0) % 360.0 - 180.0
            try:
                if preview:
                    p = gait.plan(int(start), int(end), pos, pos, member["body"], False, None, shot.get("fps", 24), (),
                                  "normal", turn=turn, yaw0=yaw0)
                    return {"preview": True, "start": int(start), "end": int(end), "frames": int(end) - int(start),
                            "at": [round(c, 3) for c in pos], "from_yaw": round(yaw0, 1), "to_yaw": round(yaw0 + turn, 1),
                            "turned": round(turn, 1), **gait.describe(p, member["body"]),
                            "seated": self._low(member, int(start)),
                            "replaces": self._keys_between(member, int(start), int(end))}
                new = gait.turn_keys(int(start), int(end), pos, yaw0, turn, member["body"], now.get("pitch", 0.0),
                                     shot.get("fps", 24))
            except ValueError as e:
                raise self._planner_error(e) from None
            new = self._carrying(shot, member, new)
            keys = [k for k in member["keys"] if not (start <= k["f"] <= end)]
            for k in new:
                keys = timing.upsert_key(keys, k)
            member["keys"] = keys
            self._save_shot(shot, by, f"“{member['name']}” turns {turn:+.0f}° from frame {start} to {end}",
                            cast_id=cast_id)
        return {"keys": len(new), "turned": round(turn, 1), "start": int(start), "end": int(end)}

    def jump(self, shot_id: str, cast_id: str, start: int, end: int, to, frm=None, height: float = 1.0,
             flips: float = 0.0, twist: float = 0.0, land: str = "superhero_landing", by: str = "user",
             preview: bool = False) -> dict:
        """Anticipation, push-off, a ballistic arc (optionally flipping and twisting) and a landing pose, replacing the
        keys in [start, end]. Later keys are turned by the same flips so nothing spins back afterwards. preview: answer
        with the arc and the hang time and change nothing."""
        if land not in rig.PRESETS:
            raise StudioError(f"unknown landing pose {land!r}; presets: {', '.join(rig.PRESETS)}")
        if int(end) - int(start) < 6:
            raise StudioError("A jump needs at least 6 frames.")
        with self.lock:
            shot = self.shot(shot_id)
            member = self._cast(shot, cast_id)
            before = rig.evaluate(member["keys"], start)["root"]
            if frm is None:
                frm = [before["pos"][0], before["pos"][2]]
            pitch0 = before.get("pitch", 0.0)
            if preview:
                fps = shot.get("fps", 24)
                air = (int(end) - (int(start) + round(max(6, int(end) - int(start)) / 6))) / fps
                return {"preview": True, "start": int(start), "end": int(end), "frames": int(end) - int(start),
                        "from": [round(float(c), 3) for c in frm], "to": [round(float(c), 3) for c in to[:2]],
                        "height": float(height), "land": land, "arc": rig.jump_arc(frm, to, float(height)),
                        "hang": round(air, 2), "natural_hang": round(2.0 * math.sqrt(2.0 * float(height) / 9.81), 2),
                        "seated": self._low(member, int(start)),
                        "replaces": self._keys_between(member, int(start), int(end))}
            new = rig.jump_keys(int(start), int(end), frm, to, float(height), float(flips),
                                member["body"].get("height_m", 1.7), land=land, twist=float(twist), pitch0=pitch0,
                                body=member["body"])
            if not twist:
                new = self._continuous_yaw(before.get("yaw", 0.0), new)
            keys = [k for k in member["keys"] if not (start <= k["f"] <= end)]
            for k in keys:
                if k["f"] > end:
                    k.setdefault("root", {})["pitch"] = k["root"].get("pitch", 0.0) + 360 * float(flips)
                    k["root"]["yaw"] = k["root"].get("yaw", 0.0) + float(twist)
            for k in new:
                keys = timing.upsert_key(keys, k)
            member["keys"] = keys
            what = f"{abs(flips):g} {'front' if flips > 0 else 'back'} flip" if flips else "a jump"
            self._save_shot(shot, by, f"“{member['name']}” leaps ({what}) from frame {start} to {end}", cast_id=cast_id)
        return {"keys": len(new)}

    def pose_at(self, shot_id: str, cast_id: str, f: int) -> dict:
        shot = self.shot(shot_id)
        member = self._cast(shot, cast_id)
        pose = rig.evaluate(member["keys"], f)
        world = rig.solve(pose, member["body"])
        cam = rig.camera_at(shot, f)
        w, h = shot["width"], shot["height"]
        screen = {}
        for name, j in world.items():
            x, y, d = rig.project(cam, j["pos"], w, h)
            screen[name] = None if x is None else [round(x / w, 4), round(y / h, 4)]
        return {"pose": pose, "world": {k: [round(c, 4) for c in v["pos"]] for k, v in world.items()},
                "screen": screen, "camera": cam}

    # Cameras, layout objects -------------------------------------------------------------------
    def set_camera3d_key(self, shot_id: str, f: int, pos=None, target=None, fov=None, ease=None, by="user",
                         roll=None, look_at=None, follow=None) -> dict:
        """Key the staging camera. roll: degrees (dutch angle, positive tilts the picture clockwise). look_at /
        follow: {cast_id, joint, offset} to aim at, or ride along with, a character's joint (None keeps the current
        setting, False clears it)."""
        with self.lock:
            shot = self.shot(shot_id)
            cur = rig.camera_at(shot, f)
            existing = next((k for k in shot["camera3d"]["keys"] if k["f"] == int(f)), {})
            key = {"f": int(f), "pos": self._vec3(pos or cur["pos"], "pos"),
                   "target": self._vec3(target or cur["target"], "target"),
                   "fov": float(fov if fov is not None else cur["fov"]),
                   "roll": float(roll if roll is not None else cur.get("roll", 0.0)),
                   "ease": ease or existing.get("ease") or "ease_in_out"}
            for name, rel in (("look_at", look_at), ("follow", follow)):
                rel = existing.get(name) if rel is None else rel
                if rel:
                    member = self._cast(shot, rel.get("cast_id", ""))
                    joint = rel.get("joint") or ("chest" if name == "look_at" else "pelvis")
                    if joint not in rig.JOINT_INDEX:
                        raise StudioError(f"unknown joint {joint!r}")
                    key[name] = {"cast_id": member["id"], "joint": joint,
                                 "offset": [float(c) for c in (rel.get("offset") or [0, 0, 0])][:3]}
            shot["camera3d"]["keys"] = timing.upsert_key(shot["camera3d"]["keys"], key)
            self._save_shot(shot, by, f"Set staging camera at frame {f}", frame=f)
        return key

    def set_camera_key(self, shot_id: str, f: int, values: dict, ease=None, by="user") -> dict:
        bad = set(values) - set(model.CAMERA2D_PROPS)
        if bad:
            raise StudioError(f"camera properties are {', '.join(model.CAMERA2D_PROPS)}")
        with self.lock:
            shot = self.shot(shot_id)
            keys = shot["camera"]["keys"]
            cur = timing.keyed(keys, f, model.CAMERA2D_PROPS, {"pan_x": 0, "pan_y": 0, "zoom": 1.0, "rotation": 0})
            key = {"f": int(f), **{k: float(values.get(k, cur[k])) for k in model.CAMERA2D_PROPS},
                   "ease": ease or "ease_in_out"}
            shot["camera"]["keys"] = timing.upsert_key(keys, key)
            self._save_shot(shot, by, f"Set camera move key at frame {f}", frame=f)
        return key

    def delete_camera_key(self, shot_id: str, which: str, f: int, by="user") -> dict:
        with self.lock:
            shot = self.shot(shot_id)
            cam = shot["camera3d" if which == "3d" else "camera"]
            if len(cam["keys"]) <= 1:
                raise StudioError("a camera keeps at least one key")
            cam["keys"] = [k for k in cam["keys"] if k["f"] != int(f)]
            self._save_shot(shot, by, f"Removed {which} camera key at frame {f}")
        return {"removed": f}

    @staticmethod
    def _block_look(changes: dict) -> dict:
        """color, emissive and opacity of a layout block, checked (lit.check_block); an emissive of 0 or an opacity of 1 is none."""
        try:
            out = lit.check_block(changes)
        except ValueError as e:
            raise StudioError(str(e)) from None
        for k, off in (("emissive", 0.0), ("opacity", 1.0)):
            if k in out and out[k] == off:
                out[k] = None
        return out

    def add_object(self, shot_id: str, name: str, shape: str = "box", pos=None, size=None, rot_y: float = 0,
                   color: str = "#9aa0a6", asset_id: str | None = None, by="user", emissive=None, opacity=None) -> dict:
        if shape not in ("box", "cylinder", "sphere"):
            raise StudioError("shape must be box, cylinder or sphere")
        look = self._block_look({"color": color, "emissive": emissive, "opacity": opacity})
        obj = {"id": new_id("obj"), "name": name, "shape": shape, "pos": self._vec3(pos or [0, 0, 0], "pos"),
               "size": self._vec3(size or [1, 1, 1], "size"), "rot_y": rot_y, "color": look["color"], "asset_id": asset_id,
               **{k: look[k] for k in ("emissive", "opacity") if look.get(k) is not None}}
        if asset_id and self.store.get("assets", asset_id) and self.store.get("assets", asset_id).get("model"):
            obj["model"] = dict(self.store.get("assets", asset_id)["model"])
        with self.lock:
            shot = self.shot(shot_id)
            shot["objects"].append(obj)
            self._save_shot(shot, by, f"Placed layout block “{name}”")
        return obj

    def update_object(self, shot_id: str, obj_id: str, changes: dict, by="user") -> dict:
        with self.lock:
            shot = self.shot(shot_id)
            obj = self._find(shot["objects"], obj_id, "object")
            if obj.get("keys") and {"pos", "rot_y"} & set(changes):
                raise StudioError(f"“{obj['name']}” moves (it has keys): where it stands at a frame is set with object_key, "
                                  "not by moving the block")
            for k, v in changes.items():
                if k not in ("name", "shape", "pos", "size", "rot_y", "color", "emissive", "opacity", "asset_id", "keys", "holds"):
                    raise StudioError(f"cannot change {k}")
                if k in ("color", "emissive", "opacity"):   # the lit look (docs/design.md "Lit look"): checked; none is the default
                    v = self._block_look({k: v})[k]
                    if v is None:
                        obj.pop(k, None)
                        continue
                if k in ("pos", "size"):
                    v = self._vec3(v, k)
                if k == "keys":
                    v = self._check_object_keys(v)
                elif k == "holds":
                    v = self._check_holds(shot, v)
                obj[k] = v
                if k in ("keys", "holds") and not v:
                    obj.pop(k)
                if k == "asset_id":  # a linked library item with a 3D model shows that model in the guides
                    item = self.store.get("assets", v) if v else None
                    if item and item.get("model"):
                        obj["model"] = dict(item["model"])
                    else:
                        obj.pop("model", None)
            self._save_shot(shot, by, f"Moved layout block “{obj['name']}”")
        return obj

    def fit_object(self, shot_id: str, obj_id: str, frame: int, base, top=None, depth: float | None = None,
                   floor: float = 0.0, by="user") -> dict:
        """Match a layout block to where a painted plate shows its object (a match-move by eye): base = [[x, y], [x, y]]
        frame pixels of the object's front-bottom left and right ends on the floor, as seen through the staging camera
        at `frame`; top = [x, y] of its top straight above the left end (sets the height); depth keeps the block's
        depth unless given. Characters posed against the block then line up with the painting."""
        shot = self.shot(shot_id)
        obj = self._find(shot["objects"], obj_id, "object")
        if rig.is_animated(obj):
            raise StudioError(f"“{obj['name']}” moves (keys or a hold), and a fit places a block that stands still: fit it "
                              "before it moves, or key it with object_key")
        cam = rig.camera_at(shot, int(frame))
        W, H = shot["width"], shot["height"]
        a = rig.floor_point(cam, base[0][0], base[0][1], W, H, floor)
        b = rig.floor_point(cam, base[1][0], base[1][1], W, H, floor)
        if not a or not b:
            raise StudioError("those base points do not reach the floor (they are at or above the horizon)")
        dx, dz = b[0] - a[0], b[2] - a[2]
        wide = math.hypot(dx, dz)
        if wide < 1e-3:
            raise StudioError("the two base points are the same place")
        ang = math.degrees(math.atan2(-dz, dx))
        size = list(obj["size"])
        if obj["shape"] == "box":
            size[0] = wide
        else:  # cylinders and spheres: the base points span the diameter
            size[0] = size[2] = wide
        if depth is not None:
            size[2] = float(depth)
        if top is not None:
            size[1] = max(0.01, rig.height_above(cam, a, top[0], top[1], W, H))
        # The front face is the measured line; the block extends away from the camera behind it.
        nx, nz = -dz / wide, dx / wide
        mid = [(a[0] + b[0]) / 2, (a[2] + b[2]) / 2]
        if (mid[0] - cam["pos"][0]) * nx + (mid[1] - cam["pos"][2]) * nz < 0:
            nx, nz = -nx, -nz
        back = size[2] / 2
        pos = [mid[0] + nx * back, floor, mid[1] + nz * back]
        return self.update_object(shot_id, obj_id, {"pos": [round(c, 4) for c in pos], "size": [round(c, 4) for c in size],
                                                    "rot_y": round(ang, 3)}, by)

    def delete_object(self, shot_id: str, obj_id: str, by="user") -> dict:
        with self.lock:
            shot = self.shot(shot_id)
            obj = self._find(shot["objects"], obj_id, "object")
            shot["objects"].remove(obj)
            self._save_shot(shot, by, f"Removed layout block “{obj['name']}”")
        return {"removed": obj_id}

    # Props that move: keys, holds, picking up and putting down (docs/design.md "Props that move") -------------------------
    def _check_object_keys(self, keys) -> list:
        """A block's keys as stored: [{f, pos?, rot?, ease}] in frame order, one per frame; rot_y stands for rot [0, y, 0]."""
        if not isinstance(keys, (list, tuple)):
            raise StudioError("keys is a list of {f, pos, rot [x, y, z], ease}")
        out = {}
        for k in keys:
            try:
                key = {"f": int(k["f"])}
            except (KeyError, TypeError, ValueError):
                raise StudioError("every key needs its frame f") from None
            if k.get("pos") is not None:
                key["pos"] = self._vec3(k["pos"], "pos")
            if k.get("rot") is not None:
                key["rot"] = self._vec3(k["rot"], "rot")
            elif k.get("rot_y") is not None:
                key["rot"] = [0.0, float(k["rot_y"]), 0.0]
            ease = k.get("ease") or "ease_in_out"
            if ease not in model.EASES:
                raise StudioError(f"ease must be one of {', '.join(model.EASES)}")
            key["ease"] = ease
            out[key["f"]] = key
        return [out[f] for f in sorted(out)]

    def _check_holds(self, shot: dict, holds) -> list:
        """A block's holds as stored: [{cast_id, joint, from, to, offset, rot}] (+ carry) by `from`; the holder must be cast
        in the shot and the joint one of the rig's."""
        if not isinstance(holds, (list, tuple)):
            raise StudioError("holds is a list of {cast_id, joint, from, to, offset, rot}")
        out = []
        for h in holds:
            try:
                start = int(h["from"])
                end = None if h.get("to") is None else int(h["to"])
                joint = h["joint"]
            except (KeyError, TypeError, ValueError):
                raise StudioError("every hold needs cast_id, joint and from (to is empty until the block is let go)") from None
            self._cast(shot, h.get("cast_id", ""))
            if joint not in rig.JOINT_INDEX:
                raise StudioError(f"unknown joint {joint!r}; try l_hand, r_hand, head, chest or pelvis")
            if end is not None and end < start:
                raise StudioError("a hold cannot end before it starts")
            hold = {"cast_id": h["cast_id"], "joint": joint, "from": start, "to": end,
                    "offset": self._vec3(h.get("offset") or [0, 0, 0], "offset"), "rot": self._vec3(h.get("rot") or [0, 0, 0], "rot")}
            if h.get("carry"):
                hold["carry"] = {str(n): self._vec3(v, "carry") for n, v in h["carry"].items() if n in rig.POSABLE}
            if h.get("land") and end is not None:
                hold["land"] = {"pos": self._vec3(h["land"].get("pos"), "land.pos"), "rot": self._vec3(h["land"].get("rot"), "land.rot")}
            out.append(hold)
        return sorted(out, key=lambda h: h["from"])

    def _holder_name(self, shot: dict, cast_id: str) -> str:
        return next((c["name"] for c in shot["cast"] if c["id"] == cast_id), "someone")

    @staticmethod
    def _limb(joint: str) -> str:
        """A joint in words: "left hand", "head"."""
        return joint.replace("l_", "left ", 1).replace("r_", "right ", 1).replace("_", " ")

    @staticmethod
    def _holding_words(o: dict) -> str:
        """What a character holds, for the drawing prompt: "the Cup (a cylinder) in the right hand"."""
        shape = {"box": "a box", "cylinder": "a cylinder", "sphere": "a sphere"}.get(o.get("shape"), "a block")
        joint = o["held"]["joint"]
        return f"the {o['name']} ({shape}) {'in' if joint.endswith('hand') else 'at'} the {Studio._limb(joint)}"

    @staticmethod
    def _moves_during(shot: dict, span) -> set:
        """Ids of the blocks that move, turn, change size or are held during frames span[0]..span[1] (seen every few frames)."""
        lo, hi = int(span[0]), int(span[1])
        frames = sorted({lo, hi, *range(lo, hi + 1, 4)})
        first, out = {}, set()
        for fr in frames:
            for o in rig.objects_at(shot, fr):
                if not rig.is_animated(o):
                    continue
                if o.get("held"):
                    out.add(o["id"])
                    continue
                state = (tuple(round(float(x), 3) for x in o.get("pos") or ()),
                         tuple(round(float(x), 2) for x in (o.get("rot") or (0.0, float(o.get("rot_y") or 0), 0.0))),
                         tuple(round(float(x), 3) for x in o.get("size") or ()))
                if first.setdefault(o["id"], state) != state:
                    out.add(o["id"])
        return out

    @staticmethod
    def _seen_in_plate(shot: dict, objs: list, span, f: int, size, window, cam) -> list:
        """The blocks of `objs` that the plate's camera can see at some frame of the span (sampled), in their order."""
        from . import guide

        if not objs:
            return []
        gcam = guide._camera(shot, f, size, window, cam)
        lo, hi = int(span[0]), int(span[1])
        ids, seen = {o["id"] for o in objs}, set()
        for fr in sorted({lo, hi, *range(lo, hi + 1, 4)}):
            blocks = []
            for o in rig.objects_at(shot, fr):
                if o["id"] in ids and o["id"] not in seen:
                    b = guide._Block(o)
                    b.oid = o["id"]
                    blocks.append(b)
            seen |= {b.oid for b in guide._in_view(blocks, gcam, size[0], size[1])}
        return [o for o in objs if o["id"] in seen]

    def _moving_words(self, shot: dict, obj: dict) -> str:
        """A block that moves, in a plain sentence: "“Cup” is held by Mara (right hand) from frame 12 to 40"."""
        bits = []
        for h in sorted(obj.get("holds") or [], key=lambda h: h["from"]):
            bits.append(f"is held by {self._holder_name(shot, h['cast_id'])} ({self._limb(h['joint'])}) from frame {h['from']}"
                        + (f" to {h['to']}" if h.get("to") is not None else " until it is put down"))
        keys = obj.get("keys") or []
        if keys:
            bits.append(f"moves between frames {keys[0]['f']} and {keys[-1]['f']}" if len(keys) > 1 else
                        f"is placed at frame {keys[0]['f']}")
        return f"“{obj['name']}” " + " and ".join(bits)

    def set_object_key(self, shot_id: str, obj_id: str, f: int, pos=None, rot=None, rot_y=None, ease: str | None = None,
                       by="user") -> dict:
        """Key where a layout block is and how it is turned at frame f: `pos` (the middle of its base, meters) and `rot`
        [x, y, z] degrees (y about the vertical, as rot_y; `rot_y` alone turns it about the vertical); what is not given
        stays what the block is at that frame. Between keys it moves by `ease` of the earlier key. A block that stood
        still gets a key at frame 0 first, where it stood, when this key is later. Refused where a character holds it."""
        if ease and ease not in model.EASES:
            raise StudioError(f"ease must be one of {', '.join(model.EASES)}")
        with self.lock:
            shot = self.shot(shot_id)
            obj = self._find(shot["objects"], obj_id, "layout block")
            f = int(f)
            cur = rig.object_at(shot, obj, f)
            if cur.get("held"):
                raise StudioError(f"“{obj['name']}” is in {self._holder_name(shot, cur['held']['cast_id'])}'s hand at frame {f}: "
                                  "let go of it (release) before keying it there")
            keys = [dict(k) for k in obj.get("keys") or []]
            if not keys and f > 0:
                at0 = rig.object_at(shot, obj, 0)
                if not at0.get("held"):
                    keys = [{"f": 0, "pos": [round(c, 4) for c in at0["pos"]],
                             "rot": [round(c, 3) for c in (at0.get("rot") or [0.0, at0.get("rot_y", 0.0), 0.0])],
                             "ease": "ease_in_out"}]
            now_rot = list(cur.get("rot") or [0.0, float(cur.get("rot_y") or 0), 0.0])
            if rot is not None:
                new_rot = self._vec3(rot, "rot")
            elif rot_y is not None:
                new_rot = [now_rot[0], float(rot_y), now_rot[2]]
            else:
                new_rot = now_rot
            existing = next((k for k in keys if k["f"] == f), {})
            key = {"f": f, "pos": self._vec3(pos, "pos") if pos is not None else [round(c, 4) for c in cur["pos"]],
                   "rot": [round(c, 3) for c in new_rot], "ease": ease or existing.get("ease") or "ease_in_out"}
            obj["keys"] = timing.upsert_key(keys, key)
            self._save_shot(shot, by, f"Keyed “{obj['name']}” at frame {f}", frame=f)
        return key

    def delete_object_key(self, shot_id: str, obj_id: str, f: int, by="user") -> dict:
        """Take a layout block's key at frame f away (with the last one gone it stands where it was first set again)."""
        with self.lock:
            shot = self.shot(shot_id)
            obj = self._find(shot["objects"], obj_id, "layout block")
            keys = [k for k in obj.get("keys") or [] if k["f"] != int(f)]
            if len(keys) == len(obj.get("keys") or []):
                raise StudioError(f"“{obj['name']}” has no key at frame {f}")
            if keys:
                obj["keys"] = keys
            else:
                obj.pop("keys", None)
            self._save_shot(shot, by, f"Removed a key of “{obj['name']}” at frame {f}", frame=int(f))
        return {"removed": int(f)}

    def release_object(self, shot_id: str, obj_id: str, f: int, by="user") -> dict:
        """The character holding a block at frame f lets go of it there: the hold ends at f and the block stays where it was
        let go (key it from there on, or use put_down to set it on a surface). A hold that has only just begun is removed."""
        with self.lock:
            shot = self.shot(shot_id)
            obj = self._find(shot["objects"], obj_id, "layout block")
            f = int(f)
            hold = next((h for h in sorted(obj.get("holds") or [], key=lambda h: h["from"], reverse=True)
                         if h["from"] <= f and (h.get("to") is None or f <= h["to"])), None)
            if not hold:
                raise StudioError(f"“{obj['name']}” is not held at frame {f}")
            who = self._holder_name(shot, hold["cast_id"])
            if f <= hold["from"]:
                obj["holds"].remove(hold)
                if not obj["holds"]:
                    obj.pop("holds")
            else:
                hold["to"] = f
                hold.pop("land", None)   # it stays where the hand is now, not where it was to be set down
            self._save_shot(shot, by, f"{who} lets go of “{obj['name']}” at frame {f}", frame=f)
            where = rig.object_at(shot, obj, f)["pos"]
        return {"object_id": obj_id, "released_at": f, "holder": who, "stays_at": [round(c, 3) for c in where]}

    def delete_hold(self, shot_id: str, obj_id: str, start: int, by="user") -> dict:
        """Take away the hold of a layout block that begins at frame `start` (the block is where its keys or its place say)."""
        with self.lock:
            shot = self.shot(shot_id)
            obj = self._find(shot["objects"], obj_id, "layout block")
            holds = [h for h in obj.get("holds") or [] if h["from"] != int(start)]
            if len(holds) == len(obj.get("holds") or []):
                raise StudioError(f"“{obj['name']}” has no hold from frame {start}")
            if holds:
                obj["holds"] = holds
            else:
                obj.pop("holds", None)
            self._save_shot(shot, by, f"Removed a hold of “{obj['name']}” from frame {start}", frame=int(start))
        return {"removed": int(start)}

    def pick_up(self, shot_id: str, cast_id: str, object_id: str, f: int, side: str | None = None, frames: int = 8,
                carry: bool = True, by="user") -> dict:
        """`cast_id` picks up a layout block with a hand at frame f: the hand reaches for it over the `frames` before (the
        arm solved with rig.reach, leaning forward or squatting when it is low or far), takes it at its side, and from f the
        block goes where the hand goes (a hold). With carry, the arm then comes to a carry pose in front of the chest, which
        walks (pose_walk, pose_turn) keep while the block is held. `side` l or r (default: the nearer hand). Replaces the
        character's keys over the reach and settle."""
        if side not in (None, "l", "r"):
            raise StudioError("side is l or r")
        f = int(f)
        if f < 1:
            raise StudioError("a block is picked up at frame 1 or later (the reach comes first)")
        with self.lock:
            shot = self.shot(shot_id)
            member = self._cast(shot, cast_id)
            obj = self._find(shot["objects"], object_id, "layout block")
            for h in obj.get("holds") or []:
                if h["from"] > f:
                    raise StudioError(f"“{obj['name']}” is picked up again at frame {h['from']}: pick it up after that, or "
                                      "remove that hold")
                if h["cast_id"] == member["id"] and (h.get("to") is None or h["to"] >= f):
                    raise StudioError(f"{member['name']} already holds “{obj['name']}” at frame {f}")
            try:
                plan = carrying.pick_up_plan(shot, member, obj, f, side, int(frames), bool(carry))
            except carrying.CannotReach as e:
                raise StudioError(str(e)) from None
            took_from = None
            for h in obj.get("holds") or []:   # someone else's hold of it ends where this one begins
                if h["from"] <= f and (h.get("to") is None or h["to"] > f):
                    h["to"] = f
                    took_from = self._holder_name(shot, h["cast_id"])
            obj["holds"] = sorted([*(obj.get("holds") or []), plan["hold"]], key=lambda h: h["from"])
            member["keys"] = self._with_keys(member["keys"], plan)
            self._save_shot(shot, by, f"“{member['name']}” picks up “{obj['name']}” at frame {f}", cast_id=cast_id, frame=f)
            held = rig.object_at(shot, obj, f)
        out = {"object_id": object_id, "name": obj["name"], "side": plan["side"], "holds_from": f,
               "keys": [k["f"] for k in plan["keys"]], "reach_miss_cm": round(plan["miss"] * 100, 1),
               "stands_at": [round(c, 3) for c in held["pos"]]}
        if any(plan["bend"]):
            out["bent_over"] = self._bend_words(plan["bend"])
        if took_from:
            out["took_it_from"] = took_from
        out["note"] = (f"It is in their {'left' if plan['side'] == 'l' else 'right'} hand from frame {f}; pose_walk or pose_turn "
                       "keeps the arm steady while they carry it; put_down sets it on the floor or a block." if carry else
                       f"It follows their {'left' if plan['side'] == 'l' else 'right'} hand from frame {f}.")
        return out

    def put_down(self, shot_id: str, cast_id: str, f: int, object_id: str | None = None, onto: str | None = None, at=None,
                 frames: int = 8, by="user") -> dict:
        """`cast_id` puts the block they hold down at frame f: the hand brings it to the floor in front of them (or to `at`
        [x, z] on the floor, or [x, y, z]) or onto the top of block `onto`, upright, bending over when it is low; the hold
        ends there and the arm goes back to rest. `object_id` names the block when they hold several. Replaces the
        character's keys over the lowering and the settle."""
        f = int(f)
        with self.lock:
            shot = self.shot(shot_id)
            member = self._cast(shot, cast_id)
            held = [(o, h) for o in shot["objects"] for h in o.get("holds") or []
                    if h["cast_id"] == member["id"] and h["from"] < f and (h.get("to") is None or h["to"] >= f)
                    and object_id in (None, o["id"])]
            if not held:
                raise StudioError(f"{member['name']} holds {'that' if object_id else 'nothing'} at frame {f}"
                                  + ("" if object_id else ": pick something up first (pick_up)"))
            if len(held) > 1:
                raise StudioError(f"{member['name']} holds {', '.join('“' + o['name'] + '”' for o, _h in held)} at frame {f}: "
                                  "say which with object_id")
            obj, hold = held[0]
            surface = self._find(shot["objects"], onto, "layout block") if onto else None
            if surface is not None and surface["id"] == obj["id"]:
                raise StudioError("a block cannot be put down on itself")
            frames = min(int(frames), f - hold["from"] - (carrying.SETTLE if hold.get("carry") else 1))
            if frames < 3:
                raise StudioError(f"“{obj['name']}” was only picked up at frame {hold['from']}: put it down later")
            target = carrying.surface_spot(shot, member, f, hold["joint"][0], surface, at, obj)
            try:
                plan = carrying.put_down_plan(shot, member, obj, hold, f, target, frames)
            except carrying.CannotReach as e:
                raise StudioError(str(e)) from None
            hold["to"] = f
            hold["land"] = {"pos": [round(c, 4) for c in target], "rot": [round(c, 3) for c in plan["rot"]]}   # left exactly there, upright
            member["keys"] = self._with_keys(member["keys"], plan)
            self._save_shot(shot, by, f"“{member['name']}” puts “{obj['name']}” down at frame {f}", cast_id=cast_id, frame=f)
            landed = rig.object_at(shot, obj, f)
        out = {"object_id": obj["id"], "name": obj["name"], "released_at": f, "keys": [k["f"] for k in plan["keys"]],
               "stands_at": [round(c, 3) for c in landed["pos"]],
               "off_the_spot_cm": round(math.dist(landed["pos"], target) * 100, 1)}
        if surface is not None:
            out["on"] = surface["name"]
        if any(plan["bend"]):
            out["bent_over"] = self._bend_words(plan["bend"])
        return out

    @staticmethod
    def _bend_words(bend) -> str:
        """How far a character bent to reach (carry.reach_pose's (lean, squat)), in words."""
        lean, squat = bend
        return "squatting" if squat >= 0.4 else "bending knees and hips" if squat else "bending forward at the hips"

    @staticmethod
    def _with_keys(keys: list, plan: dict) -> list:
        """A character's keys with a plan's keys in: those of the plan's frames replace the ones they cover."""
        keys = [k for k in keys if not (plan["start"] < k["f"] <= plan["end"])]
        for k in plan["keys"]:
            keys = timing.upsert_key(keys, k)
        return keys

    def _carrying(self, shot: dict, member: dict, keys: list) -> list:
        """The keys of a walk or turn with the arm of everything `member` holds in its carry pose and the fingers gripping, so
        what they carry rides along instead of swinging with the arm (carry.carry_arm)."""
        holds = [h for o in shot["objects"] for h in o.get("holds") or [] if h["cast_id"] == member["id"] and h.get("carry")]
        for k in keys:
            for h in holds:
                if k["f"] >= h["from"] and (h.get("to") is None or k["f"] <= h["to"]):
                    carrying.carry_arm(k, h)
        return keys

    # Layers ----------------------------------------------------------------------------------
    def add_layer(self, shot_id: str, kind: str, name: str = "", index: int | None = None, by="user",
                  **props) -> dict:
        layer = model.new_layer(kind, name)
        self._apply_layer_props(layer, props)
        with self.lock:
            shot = self.shot(shot_id)
            if index is None:
                shot["layers"].append(layer)
            else:
                shot["layers"].insert(max(0, min(index, len(shot["layers"]))), layer)
            self._save_shot(shot, by, f"Added {kind} layer “{layer['name']}”", layer_id=layer["id"])
        return layer

    LAYER_FIELDS = {"name", "visible", "opacity", "blend", "parallax", "step", "fit", "anchor", "effects",
                    "cycle", "blob", "shapes", "transform", "register", "register_k", "placement", "carry",
                    "projection", "motion_blur", "matte", "crop", "part", "blur", "glow"}

    def _apply_layer_props(self, layer: dict, props: dict):
        for k, v in props.items():
            if k == "title" or (k == "shapes" and layer.get("title")):
                raise StudioError("this layer is a title: change its words, style or timing with title_update (shapes are built from them)"
                                  if layer.get("title") or k == "shapes" else "titles are made with title_add")
            if k not in self.LAYER_FIELDS:
                raise StudioError(f"cannot set layer field {k}")
            if k == "blend" and v not in model.BLENDS:
                raise StudioError(f"blend must be one of {', '.join(model.BLENDS)}")
            if k == "blob" and v and not self.store.has_blob(v):
                raise StudioError("unknown image blob")
            if k == "motion_blur" and (isinstance(v, bool) or not isinstance(v or 0, (int, float)) or not 0 <= float(v or 0) <= 2):
                raise StudioError("motion_blur is how long the shutter is open, in frames: 0 (none) to 2; 0.5 is a film camera's")
            if k in ("blur", "glow"):   # (fx.py checks them, and merges a glow into the one the layer has)
                from . import fx
                try:
                    layer[k] = fx.clean_blur(v) if k == "blur" else fx.clean_glow(v, layer.get("glow"))
                except ValueError as e:
                    raise StudioError(str(e)) from None
                continue
            if k == "matte" and v and not (isinstance(v, dict) and v.get("layer_id") and isinstance(v.get("objects"), list)):
                raise StudioError("matte is {layer_id: a background layer, objects: [layout block ids], grow: meters, "
                                  "invert: bool}")
            if k == "projection" and v and not (isinstance(v, dict) and isinstance(v.get("camera"), dict)
                                                and {"pos", "target", "fov"} <= set(v["camera"])):
                raise StudioError("projection is {camera: {pos, target, fov, roll}, depth} or null")
            if k == "transform":
                base = layer["transform"]["base"]
                base.update({p: float(x) for p, x in (v.get("base") or {}).items() if p in model.LAYER_PROPS})
                for prop, keys in (v.get("keys") or {}).items():  # whole tracks at once, e.g. computed from the rig
                    if prop not in model.LAYER_PROPS:
                        raise StudioError(f"animatable layer properties: {', '.join(model.LAYER_PROPS)}")
                    track = []
                    for key in keys or []:
                        ease = key.get("ease", "ease_in_out")
                        if ease not in model.EASES:
                            raise StudioError(f"ease must be one of {', '.join(model.EASES)}")
                        track = timing.upsert_key(track, {"f": int(key["f"]), "v": float(key["v"]), "ease": ease})
                    layer["transform"]["keys"][prop] = track
                continue
            layer[k] = v

    def update_layer(self, shot_id: str, layer_id: str, changes: dict, by="user") -> dict:
        with self.lock:
            shot = self.shot(shot_id)
            layer = self._layer(shot, layer_id)
            index = changes.pop("index", None)
            self._apply_layer_props(layer, changes)
            if index is not None:
                shot["layers"].remove(layer)
                shot["layers"].insert(max(0, min(int(index), len(shot["layers"]))), layer)
            self._save_shot(shot, by, f"Changed layer “{layer['name']}”: {', '.join(changes) or 'order'}",
                            layer_id=layer_id)
        return layer

    def depth_order(self, shot_id: str, frame: int = 0, by: str = "user") -> dict:
        """Stack the cast's cel layers and the set pieces' cut-out layers by distance from the staging camera at
        `frame`, farthest first, the way they stand in the 3D scene (a person behind a counter, the counter, a stool,
        the person on it). Backgrounds stay at the bottom and effects keep their places above; a character's head, eyes
        and mouth layers stay right above its body, in that order. Within 0.25 m a character goes in front of a set piece
        (someone sitting on a stool)."""
        from . import guide

        with self.lock:
            shot = self.shot(shot_id)
            cam = rig.camera_at(shot, frame)
            r, u, fw = rig.camera_basis(cam)

            def depth(p):
                return sum((p[i] - cam["pos"][i]) * fw[i] for i in range(3))

            movable = []
            for layer in shot["layers"]:
                if layer["kind"] == "cel" and layer.get("cast_id") and layer.get("part") not in ("head", *rig.FACE_PARTS):
                    m = self._cast(shot, layer["cast_id"])
                    w = rig.solve(rig.evaluate(m["keys"], frame), m.get("body"))
                    movable.append((depth(w["pelvis"]["pos"]) - 0.25, layer))
                elif layer.get("object_id") and layer["kind"] == "image":
                    obj = next((o for o in shot["objects"] if o["id"] == layer["object_id"]), None)
                    if obj:  # a set piece's nearest point: a long counter is in front of what stands behind it
                        obj = rig.object_at(shot, obj, frame)   # (a block that moves: where it is at the frame)
                        sx, sy, sz = obj["size"]
                        R = rig.block_matrix(obj)
                        corners = [[obj["pos"][i] + sum(R[i][k] * c for k, c in enumerate((dx, dy, dz))) for i in range(3)]
                                   for dx in (-sx / 2, sx / 2) for dy in (0, sy) for dz in (-sz / 2, sz / 2)]
                        movable.append((min(depth(c) for c in corners), layer))
            if not movable:
                return {"order": []}
            ids = {id(l) for _, l in movable}
            on_top = {}   # a character's other cels (head, eyes, mouth) go right above its body, in that order
            for l in sorted(shot["layers"], key=lambda l: rig.PART_ORDER.index(l.get("part") or "body")):
                if l["kind"] == "cel" and l.get("cast_id") and l.get("part") in ("head", *rig.FACE_PARTS):
                    on_top.setdefault(l["cast_id"], []).append(l)
            ids |= {id(l) for ls in on_top.values() for l in ls}
            first = min(i for i, l in enumerate(shot["layers"]) if id(l) in ids)
            rest = [l for l in shot["layers"] if id(l) not in ids]
            ordered = []
            for _d, l in sorted(movable, key=lambda t: -t[0]):
                ordered.append(l)
                ordered += on_top.get(l.get("cast_id"), [])
            at = sum(1 for l in shot["layers"][:first] if id(l) not in ids)
            shot["layers"] = rest[:at] + ordered + rest[at:]
            self._save_shot(shot, by, "Stacked characters and set pieces by depth", )
        return {"order": [l["name"] for l in ordered]}

    def delete_layer(self, shot_id: str, layer_id: str, by="user") -> dict:
        with self.lock:
            shot = self.shot(shot_id)
            layer = self._layer(shot, layer_id)
            if layer.get("cast_id") and layer.get("part") not in rig.FACE_PARTS:
                raise StudioError("remove the cast member instead; its cel layer goes with it (a mouth or eyes layer can be deleted)")
            if layer.get("part") in rig.FACE_PARTS:
                self.clear_drawings(shot_id, layer_id, by=by)   # (its drawings, and what was queued for them, go with it)
            shot["layers"].remove(layer)
            self._save_shot(shot, by, f"Deleted layer “{layer['name']}”")
        return {"removed": layer_id}

    KEYED_FIELDS = ("blur",)   # layer fields keyed like the transform's properties (their keys live in the field: fx.py)

    def set_layer_key(self, shot_id: str, layer_id: str, prop: str, f: int, v: float, ease: str = "ease_in_out",
                      by="user") -> dict:
        if prop not in model.LAYER_PROPS and prop not in self.KEYED_FIELDS:
            raise StudioError(f"animatable layer properties: {', '.join(model.LAYER_PROPS + list(self.KEYED_FIELDS))}")
        if ease not in model.EASES:
            raise StudioError(f"ease must be one of {', '.join(model.EASES)}")
        with self.lock:
            shot = self.shot(shot_id)
            layer = self._layer(shot, layer_id)
            if prop == "blur":   # a constant blur becomes the key at frame 0, so the frames before this key keep it
                from . import fx
                old = layer.get("blur")
                keys = list(old) if isinstance(old, list) else ([{"f": 0, "v": float(old), "ease": ease}] if old and int(f) != 0 else [])
                try:
                    layer["blur"] = fx.clean_blur(timing.upsert_key(keys, {"f": int(f), "v": v, "ease": ease}))
                except ValueError as e:
                    raise StudioError(str(e)) from None
            else:
                keys = layer["transform"]["keys"].setdefault(prop, [])
                layer["transform"]["keys"][prop] = timing.upsert_key(keys, {"f": int(f), "v": float(v), "ease": ease})
            self._save_shot(shot, by, f"Keyed {prop} = {float(v):g} on “{layer['name']}” at frame {f}", layer_id=layer_id)
        return layer

    def delete_layer_key(self, shot_id: str, layer_id: str, prop: str, f: int, by="user") -> dict:
        with self.lock:
            shot = self.shot(shot_id)
            layer = self._layer(shot, layer_id)
            if prop in self.KEYED_FIELDS:
                old = layer.get(prop)
                layer[prop] = ([k for k in old if k["f"] != int(f)] or None) if isinstance(old, list) else old
            else:
                keys = [k for k in layer["transform"]["keys"].get(prop, []) if k["f"] != int(f)]
                layer["transform"]["keys"][prop] = keys
            self._save_shot(shot, by, f"Removed {prop} key at frame {f} on “{layer['name']}”", layer_id=layer_id)
        return layer

    # Titles and credits (animator/titles.py) ---------------------------------------------------------------------
    @staticmethod
    def _title_error(e: Exception) -> StudioError:
        return StudioError(str(e))

    def title_templates(self) -> list:
        return titles.template_list()

    def font_catalog(self) -> dict:
        return fonts.catalog()

    def _title_layer(self, shot: dict, layer_id: str) -> dict:
        layer = self._layer(shot, layer_id)
        if not layer.get("title"):
            raise StudioError(f"“{layer['name']}” is not a title: titles are made with title_add")
        return layer

    def _words(self, shot: dict, template: str | None, text: str | None):
        """The words of a new title: a credits roll given none gets the list made from the project."""
        if template == "end_credits" and not str(text or "").strip():
            return self.credits_text(shot["project_id"])[0]
        return text

    def add_title(self, shot_id: str, template: str, text: str | None = None, by: str = "user", **opts) -> dict:
        """Add on-screen text to a shot from a template (a vector layer on top of the stack). opts: style, start, end,
        seconds, in, out, in_frames, out_frames, side, motion (titles.make)."""
        with self.lock:
            shot = self.shot(shot_id)
            text = self._words(shot, template, text)
            try:
                title, shapes = titles.make(template, text, shot, opts)
            except titles.TitleError as e:
                raise self._title_error(e) from None
            layer = model.new_layer("vector", titles.layer_name(title), parallax=0.0, step=1, title=title, shapes=shapes)
            shot["layers"].append(layer)
            self._save_shot(shot, by, f"Added {titles.LABELS[template].lower()} “{layer['name'].split(': ', 1)[-1]}”",
                            layer_id=layer["id"])
        return layer

    def update_title(self, shot_id: str, layer_id: str, changes: dict, by: str = "user") -> dict:
        """Change a title's words, template, style, timing or animation (titles.revise); its shapes are rebuilt."""
        with self.lock:
            shot = self.shot(shot_id)
            layer = self._title_layer(shot, layer_id)
            try:
                title, shapes = titles.revise(layer["title"], changes, shot)
            except titles.TitleError as e:
                raise self._title_error(e) from None
            if layer["name"] == titles.layer_name(layer["title"]):  # a name the person chose stays
                layer["name"] = titles.layer_name(title)
            layer["title"], layer["shapes"] = title, shapes
            self._save_shot(shot, by, f"Changed title “{layer['name']}”: {', '.join(k for k in changes if changes[k] is not None)}",
                            layer_id=layer_id)
        return layer

    def preview_title(self, shot_id: str, layer_id: str | None = None, template: str | None = None, text: str | None = None,
                      frame: int | None = None, **opts) -> dict:
        """What add_title (or update_title, with layer_id) would make, without saving anything: {title, shapes, notes}.
        With `frame` (the playhead) a new title is shifted in time so that frame shows it as it looks once it has come in
        (a roll part-way up): the person is judging the look, not the first frame of a fade."""
        shot = self.shot(shot_id)
        notes = []
        try:
            if layer_id:
                layer = self._title_layer(shot, layer_id)
                changes = {**opts, **({"template": template} if template else {}), **({"text": text} if text is not None else {})}
                title, shapes = titles.revise(layer["title"], changes, shot)
            else:
                template = template or "title_card"
                if template == "end_credits" and not str(text or "").strip():
                    text, notes = self.credits_text(shot["project_id"])
                title, shapes = titles.make(template, text, shot, opts)
                if frame is not None and "start" not in opts and "start_s" not in opts:
                    length = title["end"] - title["start"]
                    lead = round(0.4 * length) if title["motion"] else title["in_frames"] + 2
                    start = max(0, int(frame) - min(lead, max(0, length - 1)))
                    if start != title["start"]:
                        title, shapes = titles.make(template, text, shot, {**opts, "start": start, "end": start + length})
        except titles.TitleError as e:
            raise self._title_error(e) from None
        return {"title": title, "shapes": shapes, "notes": notes}

    @staticmethod
    def _base_character(store, asset: dict) -> dict:
        """The character a cast member's asset is: a composite (Bob in uniform A) is its base character (Bob)."""
        seen = set()
        while asset.get("kind") == "composite" and asset["id"] not in seen:
            seen.add(asset["id"])
            parent = next((store.get("assets", pid) for pid in asset.get("parents") or []
                           if (store.get("assets", pid) or {}).get("kind") in ("character", "composite")), None)
            if not parent:
                break
            asset = parent
        return asset

    def credits_text(self, project_id: str) -> tuple:
        """(credits text, notes) for the project: the person and their roles (settings), the characters (and the voices
        that speak them), music and sound, and the tools the film was made with. The text is the `# Heading` markup of
        titles.parse; notes say what could not be filled in."""
        project, settings = self.project(project_id), self.settings()
        characters, seen, notes, heard = [], set(), [], set()
        for sid in project.get("shots") or []:
            doc = self.store.get("shots", sid)
            shot = scenes.resolve(self.store, doc) if doc else None
            for cue in (shot or {}).get("audio") or []:   # sound cues (a scene's shots share theirs): the kinds that have an approved take
                if isinstance(cue, dict) and isinstance(cue.get("take"), dict) and cue["take"].get("blob"):
                    heard.add(str(cue.get("kind") or ""))
            for member in (shot or {}).get("cast") or []:
                asset = self.store.get("assets", member.get("asset_id"))
                if not asset:
                    continue
                base = self._base_character(self.store, asset)
                if base["id"] in seen:
                    continue
                seen.add(base["id"])
                voice = ((asset.get("voice") or {}).get("name") or (base.get("voice") or {}).get("name") or "").strip()
                characters.append((base["name"], voice or None))
        music = []
        for m in project.get("music") or []:
            if isinstance(m, dict):
                title = str(m.get("title") or m.get("name") or "").strip()
                by_ = str(m.get("artist") or m.get("by") or "").strip()
                music.append(f"{title} — {by_}" if title and by_ else title or by_)
            elif str(m).strip():
                music.append(str(m).strip())
        if "music" in heard:
            music.append("Made with ElevenLabs Music")
        sound = any(v for _, v in characters) or bool(music) or bool(heard) or bool(project.get("sound"))
        if not settings.get("credits_name"):
            notes.append("Your name is not in the credits yet: add it in Settings, under Credits.")
        if not characters:
            notes.append("No characters are cast in this project's shots, so there is no Characters list.")
        text = titles.credits_markup(settings.get("credits_name"), settings.get("credits_roles"), characters, music, sound)
        return text, notes

    def generate_credits(self, project_id: str, shot_id: str | None = None, seconds: float | None = None,
                         replace: bool = False, by: str = "user", text: str | None = None) -> dict:
        """End credits rolling at a comfortable speed, made from the project (credits_text). Without a shot they get a shot of
        their own at the end of the project, as long as the roll needs (`seconds` overrides); with one, they go in that shot.
        A shot that already has credits is refused unless replace (the person may have edited them)."""
        project = self.project(project_id)
        made, notes = self.credits_text(project_id)
        text = text if str(text or "").strip() else made  # the person may have edited the list before asking
        with self.lock:
            shot = None
            if shot_id:
                shot = self.shot(shot_id)
                if shot["project_id"] != project_id:
                    raise StudioError("that shot is not in this project")
            else:
                for sid in project.get("shots") or []:
                    doc = self.store.get("shots", sid)
                    if doc and any((l.get("title") or {}).get("template") == "end_credits" for l in doc.get("layers") or []):
                        shot = self.shot(sid)
                        break
            old = next((l for l in (shot or {}).get("layers") or [] if (l.get("title") or {}).get("template") == "end_credits"), None)
            if old and not replace:
                raise StudioError(f"“{shot['name']}” already has end credits (you may have edited them): change them with title_update, "
                                  "or pass replace=true to make the list again from the project")
            opts = {"seconds": seconds} if seconds else {}
            if old:
                start = old["title"]["start"]
                if seconds:
                    end = start + max(1, round(seconds * shot["fps"]))
                else:  # a new list is as long as it is: the roll runs at the comfortable speed again
                    probe = {"width": shot["width"], "height": shot["height"], "fps": shot["fps"], "duration": 10 ** 6}
                    try:
                        end = start + titles.make("end_credits", text, probe, {})[0]["end"]
                    except titles.TitleError as e:
                        raise self._title_error(e) from None
                if end > shot["duration"] and len(shot["layers"]) == 1:   # credits over black fill their shot
                    self.update_shot(shot["id"], {"duration": end}, by)
                layer = self.update_title(shot["id"], old["id"], {"text": text, "end": end}, by)
            elif shot:
                layer = self.add_title(shot["id"], "end_credits", text, by, **opts)
            else:
                layer, shot = self._credits_shot(project, text, seconds, by)
        result = {"shot_id": shot["id"], "layer_id": layer["id"], "text": layer["title"]["text"], "start": layer["title"]["start"],
                  "end": layer["title"]["end"], "seconds": layer["title"]["info"]["seconds"], "notes": notes}
        if layer["title"]["info"].get("warning"):
            result["notes"].append(layer["title"]["info"]["warning"])
        return result

    def _credits_shot(self, project: dict, text: str, seconds, by: str):
        """A new shot at the end of the project holding a credits roll as long as the roll needs: (layer, shot)."""
        probe = {"width": project.get("width", 1920), "height": project.get("height", 1080), "fps": project.get("fps", 24), "duration": 10 ** 6}
        try:
            title, _shapes = titles.make("end_credits", text, probe, {"seconds": seconds} if seconds else {})
        except titles.TitleError as e:
            raise self._title_error(e) from None
        shot = self.create_shot(project["id"], "End credits", "The end credits roll over black.", title["end"], by, background=False)
        layer = self.add_title(shot["id"], "end_credits", text, by, **({"seconds": seconds} if seconds else {}))
        return layer, self.shot(shot["id"])

    # Drawings and generation ---------------------------------------------------------------------
    def drawings(self, shot_id: str, layer_id: str | None = None) -> list:
        items = self.store.list("drawings", shot_id=shot_id, layer_id=layer_id)
        return sorted(items, key=lambda d: (d["layer_id"], d["frame"]))

    def _drawing_at(self, shot_id: str, layer_id: str, f: int):
        for d in self.store.list("drawings", shot_id=shot_id, layer_id=layer_id):
            if d["frame"] == f:
                return d
        return None

    def _new_drawing(self, shot: dict, layer: dict, f: int, origin: str, level: int = 0) -> dict:
        d = {"id": new_id("drw"), "shot_id": shot["id"], "layer_id": layer["id"], "frame": int(f),
             "status": "planned", "origin": origin, "level": level, "blob": None, "job_id": None, "history": []}
        self.store.put("drawings", d)
        return d

    def add_part_layer(self, shot_id: str, cast_id: str, part: str = "head", by: str = "user") -> dict:
        """Split a cast member into cels the way animators do. "head": a separately animated head (head, hair, face and
        neck) stacked right above the member's layer, which becomes the body. "eyes" (with the brows) and "mouth": small
        face parts laid on the head, stacked body, head, eyes, mouth; they are the only drawings that change while the
        character talks, blinks or emotes, so the body and head hold (docs/design.md "Face layers"). Hair in the wind,
        blinks, glances and lip sync then need only small drawings over a held figure. Returns the new layer."""
        if part not in ("head", *rig.FACE_PARTS):
            raise StudioError("part is head (the head over a body layer), or eyes or mouth (small drawings on the head)")
        with self.lock:
            shot = self.shot(shot_id)
            member = self._cast(shot, cast_id)
            base = self._layer(shot, member["layer_id"])
            mine = faces.member_layers(shot, cast_id)
            if any(l.get("part") == part for l in mine):
                raise StudioError(f"{member['name']} already has a {part} layer")
            if part == "head":
                layer = model.new_layer("cel", f"{member['name']} · head", cast_id=cast_id, fit="cover")
                layer.update({"part": "head", "carry": base.get("carry", False)})
                base["part"] = "body"
                shot["layers"].insert(shot["layers"].index(base) + 1, layer)
                self._save_shot(shot, by, f"Split “{member['name']}” into body and head cels", cast_id=cast_id)
                return layer
            # A face part is cut from the head drawing and placed with it, not registered to the figure's silhouette; it sits
            # above every layer of the member that stacks below it (body, head, eyes, mouth).
            layer = model.new_layer("cel", f"{member['name']} · {part}", cast_id=cast_id, fit="cover", register=False, part=part)
            rank = rig.PART_ORDER.index(part)
            below = [shot["layers"].index(l) for l in mine if rig.PART_ORDER.index(l.get("part") or "body") < rank]
            shot["layers"].insert(max(below) + 1, layer)
            self._save_shot(shot, by, f"Gave “{member['name']}” a {part} cel over the head", cast_id=cast_id)
        return layer

    # Acting tools: solved poses on a cast member's key at frame f ------------------------------------------------------
    def _target_point(self, shot: dict, f: int, target=None, object_id: str | None = None, other: str | None = None,
                      joint: str | None = None, at: str = "center") -> list:
        """A world point: given directly, a layout block's top center (or center), or another cast member's joint."""
        if target is not None:
            return [float(c) for c in target][:3]
        if object_id:
            o = rig.object_at(shot, self._find(shot["objects"], object_id, "layout block"), f)   # where it is at f
            d = rig._apply(rig.block_matrix(o), [0.0, o["size"][1] if at == "top" else o["size"][1] / 2, 0.0])
            return [o["pos"][0] + d[0], o["pos"][1] + d[1], o["pos"][2] + d[2]]
        if other:
            m = self._cast(shot, other)
            w = rig.solve(rig.evaluate(m["keys"], f), m.get("body"))
            j = joint or "head"
            if j in ("lips", "eyes", "chin", "nose"):
                return rig.face_point(rig.evaluate(m["keys"], f), m.get("body"), j)
            return list(w[j]["pos"])
        raise StudioError("give a target point, an object_id, or another cast member (other, joint)")

    def pose_reach(self, shot_id: str, cast_id: str, f: int, side: str, limb: str = "hand", by: str = "user",
                   **where) -> dict:
        """Put a hand (or foot) of `cast_id` at frame f on a point (see _target_point): the arm or leg is solved within
        the human range, the elbow kept natural."""
        if side not in ("l", "r") or limb not in ("hand", "foot"):
            raise StudioError("side is l or r, limb hand or foot")
        shot = self.shot(shot_id)
        m = self._cast(shot, cast_id)
        pose = rig.evaluate(m["keys"], f)
        t = self._target_point(shot, f, **where)
        joints = rig.reach(pose, m.get("body"), side, t, joint="hand" if limb == "hand" else "ankle")
        return self.set_pose_key(shot_id, cast_id, f, joints=joints, by=by)

    def pose_look(self, shot_id: str, cast_id: str, f: int, by: str = "user", **where) -> dict:
        """Turn the head (neck and head together) of `cast_id` at frame f toward a point, within the human range."""
        shot = self.shot(shot_id)
        m = self._cast(shot, cast_id)
        t = self._target_point(shot, f, **where)
        joints = rig.look_at(rig.evaluate(m["keys"], f), m.get("body"), t)
        return self.set_pose_key(shot_id, cast_id, f, joints=joints, by=by)

    def pose_sit(self, shot_id: str, cast_id: str, f: int, seat: float | None = None, object_id: str | None = None,
                 forward: float = 0.3, apart: float = 0.09, by: str = "user", start: int | None = None,
                 preview: bool = False) -> dict:
        """Seat `cast_id` at frame f on the floor (seat 0), at a height, or on a layout block's top: the hips rest on it,
        both feet are solved flat onto the floor in front. With `start`, they sit down over start..f from where they
        stand (transitions.sit_down_keys: the seat is behind them). preview: answer with where the hips land, whether
        that is over the block and what could go wrong, and change nothing."""
        shot = self.shot(shot_id)
        m = self._cast(shot, cast_id)
        block = None
        if object_id:
            block = rig.object_at(shot, self._find(shot["objects"], object_id, "layout block"), f)   # a chair that moves: at f
            seat = block["pos"][1] + block["size"][1]
        if start is not None:
            from . import transitions
            if int(start) >= int(f):
                raise StudioError("The sitting down has to start before the frame where the character is seated.")
            height = 0.45 if seat is None else float(seat)
            if height < 0.1 * rig.body_shape(m.get("body"))["h"] / 1.7:
                raise StudioError("Sitting down over time needs something to sit on, at least 0.1 m high: a layout block, or "
                                  "a chair's height. For the floor, key the standing pose at the first frame and sit "
                                  "(without `start`) at the last: the studio blends between them.")

            def make(keys, body, only_end=False):
                return transitions.sit_down_keys(keys, body, int(start), int(f), seat=height, forward=forward, only_end=only_end)

            if preview:
                back = forward * rig.body_shape(m.get("body"))["h"] / 1.7 * rig.leg_scale(m.get("body"))   # (transitions.sit_down_keys)
                return self._sit_preview(m, block, height, int(start), int(f), make(m["keys"], m.get("body"), True)[-1], back)
            return self._replace_keys(shot_id, cast_id, int(start), int(f), make, by, "sits down")
        pose = rig.evaluate(m["keys"], f)
        out = rig.sit(pose, m.get("body"), seat=float(seat or 0.0), forward=forward, apart=apart)
        out["joints"].update(rig.flat_feet(out, m.get("body")))
        if preview:   # the hips stay where they are; only the feet go out in front
            return self._sit_preview(m, block, float(seat or 0.0), int(f), int(f), {"root": out["root"], "joints": out["joints"]}, 0.0)
        return self.set_pose_key(shot_id, cast_id, f, joints=out["joints"], root=out["root"], by=by)

    def _sit_preview(self, member: dict, block: dict | None, seat: float, start: int, f: int, last: dict, back: float) -> dict:
        """What sitting down would do, from the seated key it ends in: where the hips land (`back` m behind where the
        character stands when it sits down over time) and, said in words, what is wrong with it (the seat is not under
        the hips, the seat is too high for the legs to reach the floor)."""
        body = member.get("body")
        k = rig.body_shape(body)["h"] / 1.7
        world = rig.solve({"root": last["root"], "joints": last["joints"]}, body)
        hips = (world["l_hip"]["pos"][1] + world["r_hip"]["pos"][1]) / 2
        sunk = max(0.0, seat + 0.1 * k - hips)
        at = [round(last["root"]["pos"][0], 3), round(last["root"]["pos"][2], 3)]
        gap = _footprint_gap(block, at[0], at[1]) if block else 0.0
        who, warnings = member["name"], []
        if block and gap > 0.05:
            if gap <= 0.3:
                warnings.append(f"The hips would land {gap * 100:.0f} cm past the edge of “{block['name']}”, so {who} would sit "
                                f"half in the air. Move {who} a little closer to it.")
            else:
                warnings.append(f"“{block['name']}” is about {gap:.1f} m from where the hips would land. "
                                + (f"{who} sits down on the spot, so the seat has to be right behind {who}: line {who} up "
                                   f"with it, or walk {who} there first." if back else
                                   f"The seat has to be right under {who}: move {who} onto it first."))
        if sunk > 0.03:
            warnings.append(f"{'“' + block['name'] + '”' if block else 'That seat'} is {seat:.2f} m high, too high for these "
                            f"legs to sit on: the hips would sink {sunk * 100:.0f} cm into it. Seats are usually 0.4 to 0.6 m.")
        return {"preview": True, "start": start, "end": f, "frames": f - start, "seat": round(seat, 3),
                "on": block["name"] if block else "the floor" if seat < 0.05 * k else f"a seat {seat:.2f} m high",
                "object_id": block["id"] if block else None,
                "hips": [at[0], round(hips, 3), at[1]], "back": round(back, 3), "over_block": gap <= 0.05 if block else None,
                "gap": round(gap, 2), "sunk": round(sunk, 3), "warnings": warnings,
                "replaces": self._keys_between(member, start, f)}

    def pose_stand(self, shot_id: str, cast_id: str, start: int, f: int, by: str = "user", preview: bool = False) -> dict:
        """Stand up from sitting at `start` to standing over the feet at f (transitions.stand_up_keys). preview: answer
        with whether the character is sitting at `start` and change nothing."""
        from . import transitions
        if int(start) >= int(f):
            raise StudioError("The standing up has to start before the frame where the character is standing.")

        def make(keys, body):
            return transitions.stand_up_keys(keys, body, int(start), int(f))

        if preview:
            shot = self.shot(shot_id)
            m = self._cast(shot, cast_id)
            seated = self._low(m, int(start))
            return {"preview": True, "start": int(start), "end": int(f), "frames": int(f) - int(start), "seated": seated,
                    "warnings": [] if seated else [f"{m['name']} is not sitting at frame {int(start)}. Move the playhead to "
                                                   f"where {m['name']} sits, or sit {m['name']} down first."],
                    "replaces": self._keys_between(m, int(start), int(f))}
        return self._replace_keys(shot_id, cast_id, int(start), int(f), make, by, "stands up")

    def _replace_keys(self, shot_id, cast_id, start, end, make, by, what) -> dict:
        with self.lock:
            shot = self.shot(shot_id)
            m = self._cast(shot, cast_id)
            new = make(m["keys"], m.get("body"))
            keys = [k for k in m["keys"] if not (start <= k["f"] <= end)]
            for k in new:
                keys = timing.upsert_key(keys, k)
            m["keys"] = keys
            self._save_shot(shot, by, f"“{m['name']}” {what} from frame {start} to {end}", cast_id=cast_id)
        return {"keys": len(new)}

    def pose_plant(self, shot_id: str, cast_id: str, frames=None, by: str = "user") -> dict:
        """Ground the cast member's keys (all, or `frames`): soles flat, the lowest point on the floor (not through it,
        not floating)."""
        with self.lock:
            shot = self.shot(shot_id)
            m = self._cast(shot, cast_id)
            wanted = None if frames is None else {int(x) for x in frames}
            done = []
            for k in m["keys"]:
                if wanted is not None and k["f"] not in wanted:
                    continue
                pose = {"root": k.get("root") or {}, "joints": k.get("joints") or {}}
                k["joints"] = {**(k.get("joints") or {}), **rig.flat_feet(pose, m.get("body"))}
                low = rig.lowest_point({"root": k["root"], "joints": k["joints"]}, m.get("body"))
                k["root"] = {**k["root"], "pos": [k["root"]["pos"][0], k["root"]["pos"][1] - low, k["root"]["pos"][2]]}
                done.append(k["f"])
            self._save_shot(shot, by, f"Planted “{m['name']}” on the floor at {len(done)} keys", cast_id=cast_id)
        return {"planted": done}

    def clear_drawings(self, shot_id: str, layer_id: str, frames=None, keep=(), by: str = "user") -> dict:
        """Take drawings off a cel layer's x-sheet (all, or those at `frames`, except `keep`): after the character was
        re-animated and those poses no longer match the rig. Pending jobs for them are cancelled; approved pictures
        stay in the blob store and on their jobs."""
        shot = self.shot(shot_id)
        self._layer(shot, layer_id)
        keep = {int(x) for x in keep}
        wanted = None if frames is None else {int(x) for x in frames}
        removed = []
        for d in self.drawings(shot_id, layer_id):
            if d["frame"] in keep or (wanted is not None and d["frame"] not in wanted):
                continue
            for j in self.store.list("jobs", shot_id=shot_id):
                if j.get("drawing_id") == d["id"] and j["status"] in ("waiting", "queued", "running", "review"):
                    self.cancel(j["id"], by)
            with self.lock:
                self.store.delete("drawings", d["id"])
            removed.append(d["frame"])
        self._drop_dead_reuse(shot_id, layer_id)   # (a reused picture waiting for a source that is gone)
        self.bus.publish("drawings.cleared", f"Removed {len(removed)} drawings from the x-sheet", by, shot_id=shot_id,
                         layer_id=layer_id, frames=removed)
        return {"removed": sorted(removed)}

    def request_key(self, shot_id: str, layer_id: str, f: int, direction: str = "", by: str = "user",
                    after=()) -> dict:
        """Queue a key drawing for a cel layer at frame f (replaces any earlier drawing at f on approval). after:
        frames of drawings on the layer this key waits for, so it is drawn from them (never from text alone when a
        neighbouring drawing is on its way)."""
        shot = self.shot(shot_id)
        layer = self._layer(shot, layer_id)
        if layer["kind"] != "cel" or not layer.get("cast_id"):
            raise StudioError("key drawings go on a cast member's cel layer")
        if not 0 <= int(f) < shot["duration"] + 1:
            raise StudioError(f"frame must be within 0..{shot['duration']}")
        member = self._cast(shot, layer["cast_id"])
        subject = self.asset(member["asset_id"])
        deps = [{"view": [subject["id"], v]} for v in model.view_keys(subject["kind"])
                if not subject["views"][v].get("approved")]
        # Wait for background plates still being painted, so the drawing sees the scene's light and scale.
        painting = {j.get("layer_id") for j in self.store.list("jobs", shot_id=shot_id)
                    if j["type"] == "background" and j["status"] in ("waiting", "queued", "running", "review")}
        deps += [{"plate": [shot_id, l["id"]]} for l in shot["layers"]
                 if l["kind"] == "background" and l["id"] in painting and not l.get("blob")]
        for x in after:
            nd = self._drawing_at(shot_id, layer_id, int(x))
            if nd and not nd.get("blob"):
                deps.append({"drawing": nd["id"]})
        face = self._face_request(shot, layer, member, int(f), deps) if layer.get("part") in rig.FACE_PARTS else None
        with self.lock:
            d = self._drawing_at(shot_id, layer_id, int(f)) or self._new_drawing(shot, layer, f, "key")
            if face is not None:   # what this drawing will show, so that a later frame wanting the same can use it (reuse)
                d.pop("reuse_of", None)
                d["origin"] = "key"
                if not d.get("blob"):
                    d.update({"face": face, "made_for": int(f)})
                self.store.put("drawings", d)
        title = f"{member['name']} · {layer['part']} {face['label']} f{f}" if face else f"{member['name']} · key f{f}"
        job = self._new_job("key", by, shot_id=shot_id, layer_id=layer_id, drawing_id=d["id"], frame=int(f),
                            deps=deps, request={"direction": direction}, review_class="key", title=title)
        return job

    def _face_request(self, shot: dict, layer: dict, member: dict, f: int, deps: list) -> dict:
        """Checks that a mouth or eyes drawing can be asked for at frame f, makes it wait for the head (or whole-figure)
        drawing it will be cut from, and returns what the drawing will show (faces.record)."""
        part, W, H = layer["part"], shot["width"], shot["height"]
        base = faces.base_layer(shot, layer)
        if base is None:
            raise StudioError(f"{member['name']}'s {part} is cut from the head: split the head off first (part_layer head) or "
                              "give them a whole-figure layer")
        have = [d for d in self.drawings(shot["id"], base["id"]) if faces.live(d)]
        if not have:
            raise StudioError(f"draw {member['name']}'s {'head' if base.get('part') == 'head' else 'figure'} first: the {part} "
                              "is cut from the drawing it sits on")
        frames = sorted(d["frame"] for d in have)
        at = timing.exposure(frames, f, base.get("cycle"))   # the drawing of the base layer that shows at f (the first one before it starts)
        shown = next(d for d in have if d["frame"] == (frames[0] if at is None else at))
        v = rig.face_at(shot, member, part, shown["frame"], W, H)   # the face is the one that drawing has
        if v is None:
            raise StudioError(f"{member['name']}'s face is not in front of the staging camera at frame {shown['frame']}")
        if not faces.visible(shot, v):
            raise StudioError(f"{member['name']}'s face points away from the camera in the drawing of frame {shown['frame']}: "
                              f"there is no {part} to draw")
        if not shown.get("blob"):
            deps.append({"drawing": shown["id"]})
        return faces.record(shot, member, part, f, faces.step_of(layer), on=shown["frame"])

    def plan_inbetweens(self, shot_id: str, layer_id: str, start: int, end: int, step: int | None = None,
                        direction: str = "", by: str = "user", frames=None) -> dict:
        """Midpoint-first in-betweening between two drawings on a cel layer.

        The breakdown (middle) is drawn first from both ends; each half is then split again,
        until every slot on the layer's cadence (ones/twos/threes) has a drawing. A drawing
        only runs after both of its endpoint drawings are approved.
        """
        shot = self.shot(shot_id)
        layer = self._layer(shot, layer_id)
        member = self._cast(shot, layer["cast_id"]) if layer.get("cast_id") else None
        if not member:
            raise StudioError("in-betweens go on a cast member's cel layer")
        if layer.get("part") in rig.FACE_PARTS:   # no in-betweens: the face snaps from one drawing to the next; plan the stretch
            r = self._fill_face(shot, layer, member, direction, by, (int(start), int(end)))
            return {"step": faces.step_of(layer), **r, "order": []}
        step = int(step or layer.get("step") or 2)
        start, end = int(start), int(end)
        ends = {f: self._drawing_at(shot_id, layer_id, f) for f in (start, end)}
        missing = [f for f, d in ends.items() if not d]
        if missing:
            raise StudioError(f"request key drawings at frame(s) {missing} first")
        # Explicit frames (e.g. from qa.needed_frames: where the rig moves enough to need a drawing) or a cadence.
        slots = sorted({int(x) for x in frames if start < int(x) < end}) if frames is not None else \
            timing.slots(start, end, step)
        planned = []

        def split(lo: int, hi: int, level: int):
            inner = [s for s in slots if lo < s < hi]
            if not inner:
                return
            mid = min(inner, key=lambda s: (abs(s - (lo + hi) / 2), s))
            planned.append((mid, lo, hi, level))
            split(lo, mid, level + 1)
            split(mid, hi, level + 1)

        split(start, end, 0)
        jobs = []
        with self.lock:
            frames = {}
            for f in (start, end):
                frames[f] = ends[f]
            for mid, lo, hi, level in sorted(planned, key=lambda p: (p[3], p[0])):
                existing = self._drawing_at(shot_id, layer_id, mid)
                frames[mid] = existing or self._new_drawing(shot, layer, mid, "inbetween", level)
            for mid, lo, hi, level in sorted(planned, key=lambda p: (p[3], p[0])):
                d = frames[mid]
                if d.get("status") in ("approved", "queued", "waiting", "running", "review"):
                    continue
                deps = [{"drawing": frames[lo]["id"]}, {"drawing": frames[hi]["id"]}]
                jobs.append(self._new_job(
                    "inbetween", by, shot_id=shot_id, layer_id=layer_id, drawing_id=d["id"], frame=mid, deps=deps,
                    request={"start": lo, "end": hi, "direction": direction, "level": level},
                    review_class="inbetween", priority=10 + level,
                    title=f"{member['name']} · in-between f{mid} ({lo}→{hi})"))
        cadence = "at the frames the motion needs" if frames is not None else \
            f"on {['ones', 'twos', 'threes'][min(step, 3) - 1] if step <= 3 else f'{step}s'}"
        self.bus.publish("plan.inbetweens", f"Planned {len(jobs)} in-betweens on “{layer['name']}” from frame "
                         f"{start} to {end}, {cadence}", by, shot_id=shot_id, layer_id=layer_id,
                         frames=[p[0] for p in planned])
        return {"step": step, "frames": sorted(p[0] for p in planned), "jobs": [j["id"] for j in jobs],
                "order": [{"frame": p[0], "between": [p[1], p[2]], "level": p[3]} for p in planned]}

    def fill_motion(self, shot_id: str, layer_id: str, bound: float = 0.03, direction: str = "",
                    by: str = "user", every: int | None = 2, key_every: int = 0) -> dict:
        """Time a cast member's cel layer from its rig: find every frame where the shown drawing would stray more
        than `bound` (pose error, a fraction of the figure height) from the rig (qa.needed_frames), and plan
        in-betweens there between the approved or planned drawings around them. Fast motion gets ones, slow motion
        twos or threes, stillness holds. every=2 (default) keeps all motion at least on twos. Before the first or
        after the last drawing one key goes at the run's far end, drawn from that neighbouring drawing, and the frames
        between are in-betweened midpoint first (key_every > 0 adds keys that often instead)."""
        from . import qa

        shot = self.shot(shot_id)
        layer = self._layer(shot, layer_id)
        member = self._cast(shot, layer["cast_id"]) if layer.get("cast_id") else None
        if not member:
            raise StudioError("fill_motion works on a cast member's cel layer")
        if layer.get("part") in rig.FACE_PARTS:
            return self._fill_face(shot, layer, member, direction, by)
        # Drawings that have pixels or are on their way (a cancelled or rejected plan does not count).
        planned = [d["frame"] for d in self.drawings(shot_id, layer_id)
                   if d.get("blob") or d.get("status") in ("waiting", "queued", "running", "review")]
        need = qa.needed_frames(self.store, shot, layer, member, float(bound), extra=planned,
                                every=int(every) if every else None)
        if not need:
            return {"frames": [], "jobs": []}
        anchors = sorted(set(planned))
        if not anchors:
            raise StudioError("draw at least one key on this layer first")
        jobs, frames = [], []

        def sparse(run, seed=None, last=False):  # with key_every: keys that often; without, only the run's end
            if not key_every:
                return [run[-1]] if last else [run[0]]
            keys = [] if seed is None else [seed]
            for f in run:
                if not keys or f - keys[-1] >= key_every:
                    keys.append(f)
            if last and run and keys[-1] != run[-1]:
                keys.append(run[-1])  # nothing after the run's last frame to in-between toward
            return keys[1:] if seed is not None else keys

        before = [f for f in need if f < anchors[0]]
        after = [f for f in need if f > anchors[-1]]
        new_keys = (sparse(before) if before else []) + (sparse(after, seed=anchors[-1], last=True) if after else [])
        for f in new_keys:  # nothing to in-between from here: a key drawn from its neighbour, in-betweens after
            near = anchors[0] if f < anchors[0] else anchors[-1]
            jobs.append(self.request_key(shot_id, layer_id, f, direction, by, after=[near])["id"])
        frames += new_keys
        anchors = sorted(set(anchors) | set(new_keys))
        for a, b in zip(anchors, anchors[1:]):
            inside = [f for f in need if a < f < b]
            if inside:
                r = self.plan_inbetweens(shot_id, layer_id, a, b, direction=direction, by=by, frames=inside)
                jobs += r["jobs"]
                frames += r["frames"]
        return {"frames": sorted(frames), "jobs": jobs}

    # Face layers: a mouth or eyes layer holds small drawings that are drawn once and shown again ----------------------
    def _fill_face(self, shot: dict, layer: dict, member: dict, direction: str, by: str, span=None) -> dict:
        """fill_motion on a mouth or eyes layer (docs/design.md "Face layers"): wherever what the part shows changes (a new
        mouth shape, the eyes closing or opening, a new expression) or the head layer shows another drawing than the one the part
        shown was cut from (faces.needed, what qa.needed_frames answers for these layers), a drawing goes on the x-sheet.
        Where a drawing of the same shape or eyes, cut from the head drawing that is under the frame, already exists or is on
        its way, the frame shows that picture (no job: a ten second line costs a handful of mouths); only the rest are drawn,
        as key drawings cut from the head drawing they sit on. Returns {frames: where new drawings are drawn, jobs, reused:
        frames that show a picture made for another}. span: only the frames from first to last (plan_inbetweens)."""
        self._drop_dead_reuse(shot["id"], layer["id"])
        jobs, drawn, reused, seen = [], [], [], {}
        base = faces.base_layer(shot, layer)
        head = faces.head_of(base, faces.base_frames(self.store, shot, base, pending=True))   # the head drawing under each frame
        for _ in range(int(shot["duration"]) + 1):   # one frame at a time: what is drawn on the way is what the next frame reuses
            need = faces.needed(self.store, shot, layer, member, limit=1, cache=seen, span=span)
            if not need:
                break
            f = need[0]
            src = faces.reusable(shot, member, layer, self.drawings(shot["id"], layer["id"]), f, cache=seen, head=head)
            if src is not None:
                self._reuse_drawing(shot, layer, member, f, src, head)
                reused.append(f)
            else:
                jobs.append(self.request_key(shot["id"], layer["id"], f, direction, by)["id"])
                drawn.append(f)
        if jobs or reused:
            self.bus.publish("plan.faces", f"Planned {len(jobs)} {layer['part']} drawings on “{layer['name']}” and "
                             f"{len(reused)} more frames that show a drawing made for another", by, shot_id=shot["id"],
                             layer_id=layer["id"], frames=sorted(drawn + reused))
        return {"frames": drawn, "jobs": jobs, "reused": reused}

    def _reuse_drawing(self, shot: dict, layer: dict, member: dict, f: int, src: dict, head=None) -> dict:
        """Put a drawing on the x-sheet at frame f that shares the picture of `src` (a drawing of the same layer, cut from the head
        drawing that is under f): it has the pixels as soon as `src` has (`made_for` stays the frame it was drawn for, and
        `face.on` the head drawing it is cut from) and follows `src` if that is drawn again (_sync_reuse)."""
        with self.lock:
            d = self._drawing_at(shot["id"], layer["id"], int(f)) or self._new_drawing(shot, layer, f, "reuse")
            d.update({"origin": "reuse", "level": 0, "reuse_of": src["id"], "blob": None, "status": src.get("status") or "waiting",
                      "face": src.get("face") or faces.record(shot, member, layer["part"], src["frame"], faces.step_of(layer),
                                                              on=head(src["frame"]) if head else None),
                      "made_for": src.get("made_for", src["frame"])})
            self.store.put("drawings", d)
            self._sync_reuse(self.store.get("drawings", src["id"]))
            return self._get("drawings", d["id"])

    def _sync_reuse(self, root: dict):
        """Drawings that share the picture of `root` (reuse_of) take its pixels, its place and its progress."""
        for d in self.store.list("drawings", shot_id=root["shot_id"], layer_id=root["layer_id"]):
            if d.get("reuse_of") != root["id"]:
                continue
            if root.get("blob") and d.get("blob") != root["blob"]:
                if d.get("blob"):
                    d.setdefault("history", []).append({"blob": d["blob"], "job": d.get("approved_job"), "placement": d.get("placement")})
                d.update({"blob": root["blob"], "placement": root.get("placement"), "approved_job": root.get("approved_job"),
                          "face": root.get("face") or d.get("face"), "made_for": root.get("made_for", root["frame"])})
            d.update({"status": root.get("status") or d.get("status"), "job_id": root.get("approved_job") or root.get("job_id")})
            self.store.put("drawings", d)

    def _drop_dead_reuse(self, shot_id: str, layer_id: str):
        """Take off the x-sheet the reused drawings whose source has no picture and is not on its way (it was cancelled,
        rejected or cleared): they are planned again."""
        docs = self.drawings(shot_id, layer_id)
        alive = {d["id"] for d in docs if faces.live(d)}
        for d in docs:
            if d.get("reuse_of") and not d.get("blob") and d["reuse_of"] not in alive:
                with self.lock:
                    self.store.delete("drawings", d["id"])

    def request_background(self, shot_id: str, layer_id: str | None = None, environment_id: str | None = None,
                           direction: str = "", by: str = "user", extend=None, frame: int | None = None,
                           mapped: bool = False, cover=None, depth: float | None = None, name: str | None = None,
                           view: dict | None = None, after: str | None = None, blocks=None,
                           context: bool = True) -> dict:
        """Paint a background plate through the staging camera at `frame` (default 0).

        extend = [left, top, right, bottom] fractions of the frame to paint beyond it, so a 2D camera move can pan
        across the plate (e.g. [0, 0, 0.6, 0] for a pan to the right). mapped=True pins the approved plate in the 3D
        world (a camera-mapped plate): every frame re-projects it through the staging camera, so the camera can pan,
        tilt, roll and whip across it. cover = [first, last] frames a mapped plate must cover; its canvas grows to
        everything the camera sees over those frames. depth (meters) places a mapped plate on a card that far from
        its camera (parallax for a camera that travels); without it the plate is at infinity. view = {pos, target,
        fov} paints a mapped plate through that camera instead (e.g. straight up for a sky). name: paint onto a new
        background layer with this name (stacked above the other backgrounds) instead of the first one. blocks: the
        layout block ids the guide shows (default all; [] for none), e.g. to paint the view outside a vehicle without
        its windshield and console blocks. context=False leaves the shot's action text out of the prompt (for plates
        that are not what the action describes, e.g. the world outside a vehicle the action happens in)."""
        if extend is not None and (len(extend) != 4 or any(float(x) < 0 or float(x) > 3 for x in extend)):
            raise StudioError("extend is [left, top, right, bottom], each between 0 and 3 frame widths/heights")
        if cover is not None:
            if not mapped:
                raise StudioError("cover is for mapped plates (mapped=true)")
            if len(cover) != 2 or int(cover[0]) > int(cover[1]):
                raise StudioError("cover is [first, last] frames")
            if extend is not None:
                raise StudioError("use either cover or extend")
        if depth is not None and float(depth) <= 0:
            raise StudioError("depth is a distance in meters, above 0")
        if view is not None:
            if not mapped:
                raise StudioError("view is for mapped plates (mapped=true)")
            try:
                view = {"pos": [float(c) for c in view["pos"]][:3], "target": [float(c) for c in view["target"]][:3],
                        "fov": float(view.get("fov", 50)), "roll": 0.0}
            except (KeyError, TypeError, ValueError):
                raise StudioError("view is {pos: [x, y, z], target: [x, y, z], fov}")
            if not 5 <= view["fov"] <= 150:
                raise StudioError("view fov must be between 5 and 150 degrees")
        shot = self.shot(shot_id)
        f = int(frame or 0)
        if not 0 <= f <= shot["duration"]:
            raise StudioError(f"frame must be within 0..{shot['duration']}")
        if cover is not None:  # fail early when the frames sweep too far for one plate
            self.plate_window(shot, view or {**rig.camera_at(shot, f), "roll": 0.0}, [int(cover[0]), int(cover[1])],
                              float(depth) if depth else None)
        if layer_id:
            layer = self._layer(shot, layer_id)
        elif name:
            at = max((i + 1 for i, l in enumerate(shot["layers"]) if l["kind"] == "background"), default=0)
            layer = self.add_layer(shot_id, "background", name, index=at, by=by, step=0)
        else:
            layer = next((l for l in shot["layers"] if l["kind"] == "background"), None)
            if not layer:
                layer = self.add_layer(shot_id, "background", "Background", index=0, by=by)
        env_id = environment_id or shot.get("environment_id")
        deps = []
        if env_id:
            env = self.asset(env_id)
            deps = [{"view": [env_id, v]} for v in model.view_keys(env["kind"]) if not env["views"][v].get("approved")]
        if after:  # paint after that layer's plate is approved, so this one continues it
            self._layer(self.shot(shot_id), after)
            deps.append({"plate": [shot_id, after], "required": True})
        return self._new_job("background", by, shot_id=shot_id, layer_id=layer["id"], frame=f, deps=deps,
                             request={"direction": direction, "environment_id": env_id,
                                      "extend": [float(x) for x in extend] if extend else None,
                                      "mapped": bool(mapped), "cover": [int(c) for c in cover] if cover else None,
                                      "depth": float(depth) if depth else None, "view": view,
                                      "blocks": list(blocks) if blocks is not None else None,
                                      "context": bool(context)},
                             review_class="background",
                             title=f"{shot['name']} · {layer['name']}" + (f" (mapped, f{f})" if mapped else ""))

    def plan_plates(self, shot_id: str, first: int, last: int, min_res: float = 0.4, depth: float | None = None) -> list:
        """Split frames [first, last] into the fewest camera-mapped plates the staging camera can be covered with: each
        plate is painted through the camera at the middle of its frames (roll removed) and must keep at least `min_res`
        canvas pixels per frame pixel. Returns [{frame, cover, canvas, res}] in frame order."""
        shot = self.shot(shot_id)
        first, last = int(first), int(last)
        if not 0 <= first < last <= shot["duration"] - 1:
            raise StudioError(f"frames must be within 0..{shot['duration'] - 1}, first before last")

        def fit(a, b):
            m = (a + b) // 2
            try:
                win, size = self.plate_window(shot, {**rig.camera_at(shot, m), "roll": 0.0}, [a, b], depth)
            except StudioError:
                return None
            res = float(size[0] / win[2])
            return {"frame": m, "cover": [a, b], "canvas": [int(c) for c in size], "res": round(res, 3)} \
                if res >= min_res else None

        plan, a = [], first
        while a < last:
            best, b = None, a + 1
            while b <= last:
                got = fit(a, b)
                if not got:
                    break
                best, b = got, b + 1
            if not best:  # even one frame step is too much (a whip): give it its own plate anyway
                best = fit(a, a + 1) or {"frame": a, "cover": [a, a + 1], "canvas": None, "res": 0.0}
            plan.append(best)
            a = best["cover"][1]
        return plan

    def paint_plates(self, shot_id: str, first: int, last: int, name: str = "BG", direction: str = "",
                     min_res: float = 0.4, depth: float | None = None, start: str = "first", by: str = "user",
                     after: str | None = None, blocks=None) -> dict:
        """Plan the plates for frames [first, last] (plan_plates) and queue them as a chain: the `start` plate ("first",
        "last" or "middle") is painted first and each neighbor waits for the one before it, so every plate continues
        the approved ones and the seams match. Each goes on its own new background layer, the plates nearer the start
        stacked higher. after: a background layer whose plate the start plate waits for (and continues)."""
        plan = self.plan_plates(shot_id, first, last, min_res, depth)
        if any(p["canvas"] is None for p in plan):
            raise StudioError("the camera turns too fast somewhere for any plate; slow the move or add a cut")
        n = len(plan)
        i0 = {"first": 0, "last": n - 1, "middle": n // 2}.get(start, 0)
        order = [i0] + [j for d in range(1, n) for j in (i0 - d, i0 + d) if 0 <= j < n]
        jobs, layer_of = [], {}
        for rank, i in enumerate(order):
            p = plan[i]
            label = f"{name} {i + 1}/{n}" if n > 1 else name
            prev = after
            if rank:
                nb = [j for j in (i - 1, i + 1) if j in layer_of]
                prev = layer_of[nb[0]] if nb else None
            job = self.request_background(shot_id, direction=direction, by=by, frame=p["frame"], mapped=True,
                                          cover=p["cover"], depth=depth, name=label, after=prev, blocks=blocks)
            layer_of[i] = job["layer_id"]
            jobs.append({**p, "job": job["id"], "layer_id": job["layer_id"], "name": label})
        # Stack: the start plate (painted first, the reference the others continue) on top of its neighbors.
        shot = self.shot(shot_id)
        ids = [layer_of[i] for i in order]
        others = [l for l in shot["layers"] if l["id"] not in ids]
        bg_end = max((k + 1 for k, l in enumerate(others) if l["kind"] == "background"), default=0)
        mine = [next(l for l in shot["layers"] if l["id"] == lid) for lid in reversed(ids)]
        with self.lock:
            shot = self.shot(shot_id)
            others = [l for l in shot["layers"] if l["id"] not in ids]
            shot["layers"] = others[:bg_end] + mine + others[bg_end:]
            self._save_shot(shot, by, f"Planned {n} camera-mapped plates for frames {first}–{last}")
        return {"plates": jobs}

    PLATE_FEATHER = 0.04  # mapped plates fade out over this fraction of their shorter side

    def plate_window(self, shot: dict, cam: dict, cover, depth: float | None = None) -> tuple:
        """(window, canvas) of a mapped plate painted through `cam` (a card `depth` meters away, or at infinity) that
        covers what the staging camera sees on every frame of cover = [first, last]."""
        from . import compose, framing

        W, H = shot["width"], shot["height"]
        pts = np.array([[0, W / 2, W, W, W, W / 2, 0, 0], [0, 0, 0, H / 2, H, H, H, H / 2], [1] * 8], float)
        xs, ys = [], []
        for g in range(int(cover[0]), int(cover[1]) + 1):
            Hm = compose.plate_homography({"camera": cam, "depth": depth}, [0, 0, W, H], W, H, rig.camera_at(shot, g), W, H)
            q = Hm @ pts if Hm is not None else None
            if q is None or (q[2] <= 1e-6).any():
                raise StudioError(f"at frame {g} the camera looks too far from the plate's view for one plate; "
                                  "cover fewer frames and paint another plate for the rest")
            xs += list(q[0] / q[2])
            ys += list(q[1] / q[2])
        box = [min(xs), min(ys), max(xs), max(ys)]
        if box[2] - box[0] > 4 * W or box[3] - box[1] > 4 * H:
            raise StudioError("those frames sweep too wide for one plate; cover fewer frames and paint another plate")
        return framing.fit_window(box, margin=0.06)  # the feathered border (PLATE_FEATHER) stays outside the cover

    def request_prop(self, shot_id: str, object_id: str, direction: str = "", front: bool = True,
                     by: str = "user", frame: int = 0, mapped: bool = False) -> dict:
        """Draw a layout block's library item (furniture, prop, architecture) as its own cut-out layer, so characters
        can pass behind or in front of it. front=True stacks the new layer above the characters. It is drawn through the
        staging camera at `frame`; mapped=True pins the cut-out in the 3D world as a card at the block's depth, so it
        keeps its place (with parallax) while the staging camera moves."""
        shot = self.shot(shot_id)
        obj = self._find(shot["objects"], object_id, "layout block")
        if not obj.get("asset_id"):
            raise StudioError(f"link “{obj['name']}” to a library item first (layout block asset_id)")
        item = self.asset(obj["asset_id"])
        deps = [{"view": [item["id"], v]} for v in model.view_keys(item["kind"])[:1]
                if not item["views"][v].get("approved")]
        return self._new_job("prop", by, shot_id=shot_id, object_id=object_id, frame=int(frame), deps=deps,
                             request={"direction": direction, "front": bool(front), "mapped": bool(mapped)},
                             review_class="background", title=f"{shot['name']} · {obj['name']} cut-out")

    def redraw(self, job_id: str, note: str, by: str = "user", region=None, deps=None, flag: str | None = None) -> dict:
        """Queue a new attempt of a job with correction notes. With a `region` ({x, y, w, h} or a polygon [[x, y], ...], in frame
        pixels) only that part of the drawing is redrawn and the rest is kept exactly: an edit job ("Reviewing in the shot").
        deps: the dependencies of the new job where they are not those of the old one (a redraw of an outdated in-between waits for the
        new version of a drawing it is drawn between). flag: why it was asked, beyond the note ("outdated": what the drawing was made
        from changed, so it is not a second try; the throughput numbers tell them apart)."""
        old = self._get("jobs", job_id)
        if region is not None:
            return self.request_edit(job_id, region, note, by)
        if old["type"] == "audio":
            return self._redo_take(old, note, by)
        request = dict(old.get("request") or {})
        request["note"] = note
        request.pop("flag", None)   # (a second try of a redraw is a second try)
        if flag:
            request["flag"] = flag
        fields = {k: old.get(k) for k in ("shot_id", "layer_id", "drawing_id", "asset_id", "view", "frame", "object_id")}
        job = self._new_job(old["type"], by, deps=(old.get("deps") or []) if deps is None else deps, request=request,
                            review_class=old.get("review_class"), title=old.get("title"), priority=old.get("priority", 0),
                            attempt=old.get("attempt", 1) + 1, previous=job_id, **fields)
        if old["status"] != "approved":   # (nothing waits for a job that is approved: what waits for a redraw names a job that is on its way)
            self._follow_redraw(job_id, job["id"])
        return job

    # Jobs -----------------------------------------------------------------------------------------
    def _new_job(self, type: str, by: str, deps=None, request=None, review_class="key", title="", priority=0,
                 **fields) -> dict:
        job = {"id": new_id("job"), "type": type, "status": "waiting", "priority": priority, "deps": deps or [],
               "request": request or {}, "frozen": None, "result": None, "error": None, "attempt": 1,
               "requested_by": by, "review_class": review_class, "title": title, "worker": None,
               "review": None, "events": []}
        job.update(fields)
        held = not self.previs_allows(job)   # a drawing of a shot whose previs the person has not approved
        if held:
            job["events"].append({"ts": now(), "status": "waiting", "by": "studio",
                                  "message": f"Waiting for previs approval. {self.previs_hold_text(job)}."})
        self.store.put("jobs", job)
        if job.get("drawing_id") and type != "edit":   # (an edit leaves its drawing as it is until it is approved)
            d = self.store.get("drawings", job["drawing_id"])
            if d:
                d["job_id"] = job["id"]
                if d["status"] != "approved":
                    d["status"] = "waiting"
                self.store.put("drawings", d)
        self.bus.publish("job.created", f"Queued: {title}" + (" (waiting for previs approval)" if held else ""), by,
                         job_id=job["id"], shot_id=job.get("shot_id"), job_type=type, cue_id=job.get("cue_id"))
        if self.engine:
            self.engine.wake()
        return job

    def list_jobs(self, status: str | None = None, shot_id: str | None = None, limit: int = 300,
                  type: str | None = None) -> list:
        jobs = self.store.list("jobs", shot_id=shot_id, type=type)
        if status:
            wanted = set(status.split(","))
            jobs = [j for j in jobs if j["status"] in wanted]
        return jobs[-limit:]

    def deps_state(self, job: dict, cache: dict | None = None) -> str:
        """'ready', 'waiting' or 'blocked' (a dependency was rejected or failed). cache: {"drawings": {id: drawing}}
        read once for many jobs (the engine checks hundreds per tick)."""
        state = "ready"
        drawings = (cache or {}).get("drawings")
        for dep in job.get("deps") or []:
            if "drawing" in dep:
                d = drawings.get(dep["drawing"]) if drawings is not None else self.store.get("drawings", dep["drawing"])
                if not d:
                    return "blocked"
                if not d.get("blob"):  # approved pixels exist (a pending redraw does not block)
                    state = "blocked" if d["status"] in ("rejected", "failed", "cancelled") else "waiting"
                elif dep.get("after"):   # ... unless this is drawn from the redraw's result: it waits until that is decided
                    redo = self.store.get("jobs", dep["after"])
                    if redo and redo["status"] in ACTIVE:
                        state = "waiting"
            elif "plate" in dep:  # another background layer must have an approved picture first
                sid, lid = dep["plate"]
                shot = self.store.get("shots", sid)
                layer = next((l for l in (shot or {}).get("layers", []) if l["id"] == lid), None)
                if not layer:
                    return "blocked"
                if not layer.get("blob"):
                    painting = any(j.get("layer_id") == lid and j["status"] in ("waiting", "queued", "running", "review")
                                   for j in self.store.list("jobs", shot_id=sid) if j["type"] == "background")
                    if painting or dep.get("required"):
                        state = "waiting"
            elif "view" in dep:
                aid, view = dep["view"]
                a = self.store.get("assets", aid)
                if not a or view not in a["views"]:
                    return "blocked"
                if not a["views"][view].get("approved"):
                    state = "waiting"
        return state

    def set_job(self, job: dict, status: str, by: str = "studio", message: str = "", **fields) -> dict:
        job["status"] = status
        job.update(fields)
        if message:
            job.setdefault("events", []).append({"ts": now(), "status": status, "message": message, "by": by})
        self.store.put("jobs", job)
        if job.get("drawing_id") and job["type"] != "edit":
            d = self.store.get("drawings", job["drawing_id"])
            # A drawing that already has approved pixels keeps them while a redraw is pending or fails.
            keep = d and d.get("blob") and status not in ("approved", "review", "running")
            if d and d.get("job_id") == job["id"] and not keep:
                d["status"] = status
                self.store.put("drawings", d)
                if d.get("face"):   # drawings that share this picture (a mouth drawn once) follow its progress
                    self._sync_reuse(d)
        self.bus.publish(f"job.{status}", message or f"{job.get('title')}: {status}", by, job_id=job["id"],
                         shot_id=job.get("shot_id"), blob=(job.get("result") or {}).get("blob"), job_type=job["type"],
                         **({"cue_id": job.get("cue_id"), "audio_blob": ((job.get("result") or {}).get("audio") or {})
                             .get("blob")} if job["type"] == "audio" else {}))
        return job

    def can_review(self, job: dict, by: str) -> bool:
        if by == "user":
            return True
        policy = self.settings()["review_policy"].get(job.get("review_class") or "key", "human")
        return policy in ("agent", "auto") or (by == "auto" and policy == "auto")

    def approve(self, job_id: str, by: str = "user", note: str = "") -> dict:
        with self.lock:
            job = self._get("jobs", job_id)
            if job["status"] != "review":
                raise StudioError(f"only images awaiting review can be approved (this one is {job['status']})")
            if not self.can_review(job, by):
                raise Forbidden("The studio's review policy reserves this approval for the person. Leave a note "
                                "with your assessment instead.")
            if job["type"] == "audio":  # a take: it becomes the sound of its cue
                job["review"] = {"by": by, "verdict": "approved", "note": note, "ts": now()}
                self._approve_take(job, by)
                return self.set_job(job, "approved", by, f"Approved: {job['title']}" + (f" — {note}" if note else ""))
            blob = job["result"]["blob"]
            job["review"] = {"by": by, "verdict": "approved", "note": note, "ts": now()}
            if job["type"] == "reference_view":
                self._approve_view(self.asset(job["asset_id"]), job["view"], blob, job_id, by)
            elif job["type"] in ("key", "inbetween"):
                d = self._get("drawings", job["drawing_id"])
                if d.get("blob"):
                    d["history"].append({"blob": d["blob"], "job": d.get("approved_job")})
                frozen = job.get("frozen") or {}
                # Registration may have grown the canvas (and so the window) rather than clip the drawing.
                placement = (job.get("result") or {}).get("placement") or frozen.get("placement")
                if not placement and frozen.get("size"):  # requested before cut-out windows existed
                    from . import framing

                    shot = self.shot(job["shot_id"])
                    placement = framing.legacy_window(shot["width"], shot["height"], frozen["size"])
                d.update({"blob": blob, "approved_job": job_id, "status": "approved", "job_id": job_id,
                          "placement": placement, "made_from": frozen.get("made_from")})   # (outdated(): what it was drawn from)
                if frozen.get("face"):   # a mouth or eyes drawing: what it shows and the head it was drawn at
                    d.update({"face": frozen["face"], "made_for": job["frame"]})
                self.store.put("drawings", d)
                if d.get("face"):
                    self._sync_reuse(d)
            elif job["type"] == "edit":   # one part of a drawing changed: a new version of it (studio_edit.py)
                self._approve_edit(job, blob, by)
            elif job["type"] == "background":
                shot = self.shot(job["shot_id"])
                layer = self._layer(shot, job["layer_id"])
                if layer.get("blob"):
                    layer.setdefault("history", []).append(layer["blob"])
                layer["blob"] = blob
                layer["placement"] = (job.get("frozen") or {}).get("placement")
                layer["projection"] = (job.get("frozen") or {}).get("projection")
                self._save_shot(shot, by, f"New background on “{layer['name']}”", layer_id=layer["id"])
            elif job["type"] == "prop":
                shot = self.shot(job["shot_id"])
                obj = self._find(shot["objects"], job["object_id"], "layout block")
                layer = next((l for l in shot["layers"] if l.get("object_id") == obj["id"]), None)
                if layer is None:
                    layer = model.new_layer("image", obj["name"], fit="none", step=0, object_id=obj["id"])
                    if job["request"].get("front", True):
                        shot["layers"].append(layer)
                    else:  # just above the backgrounds, behind the characters
                        at = max((i + 1 for i, l in enumerate(shot["layers"]) if l["kind"] == "background"), default=0)
                        shot["layers"].insert(at, layer)
                elif layer.get("blob"):
                    layer.setdefault("history", []).append(layer["blob"])
                layer["blob"] = blob
                layer["placement"] = (job.get("frozen") or {}).get("placement")
                layer["projection"] = (job.get("frozen") or {}).get("projection")
                self._save_shot(shot, by, f"“{obj['name']}” drawn as its own layer", layer_id=layer["id"])
            self.set_job(job, "approved", by, f"Approved: {job['title']}" + (f" — {note}" if note else ""))
        if self.engine:
            self.engine.wake()
        return job

    def reject(self, job_id: str, note: str = "", by: str = "user", regenerate: bool = False) -> dict:
        with self.lock:
            job = self._get("jobs", job_id)
            if job["status"] != "review":
                raise StudioError(f"only images awaiting review can be rejected (this one is {job['status']})")
            if not self.can_review(job, by):
                raise Forbidden("The studio's review policy reserves this decision for the person. Leave a note "
                                "with your assessment instead.")
            job["review"] = {"by": by, "verdict": "rejected", "note": note, "ts": now()}
            self.set_job(job, "rejected", by, f"Rejected: {job['title']}" + (f" — {note}" if note else ""))
        result = {"rejected": job_id}
        if regenerate:
            result["retry"] = self.redraw(job_id, note or "The previous attempt was rejected.", by)["id"]
        return result

    def cancel(self, job_id: str, by: str = "user") -> dict:
        job = self._get("jobs", job_id)
        if job["status"] in ("approved", "rejected", "cancelled"):
            return job
        if job["status"] == "running" and self.engine:
            self.engine.cancel(job_id)
        return self.set_job(job, "cancelled", by, f"Cancelled: {job['title']}")

    def bump(self, job_id: str, by: str = "user") -> dict:
        """Move a waiting or queued job to the front of the queue."""
        with self.lock:
            job = self._get("jobs", job_id)
            if job["status"] not in ("waiting", "queued"):
                raise StudioError(f"only waiting or queued jobs can be moved up (this one is {job['status']})")
            pending = [j.get("priority", 0) for j in self.store.list("jobs") if j["status"] in ("waiting", "queued")]
            job["priority"] = min(pending + [0]) - 1
            self.store.put("jobs", job)
        self.bus.publish("job.bumped", f"Moved to the front of the queue: {job['title']}", by, job_id=job_id,
                         shot_id=job.get("shot_id"))
        if self.engine:
            self.engine.wake()
        return job

    def retry(self, job_id: str, by: str = "user") -> dict:
        job = self._get("jobs", job_id)
        if job["status"] not in ("failed", "cancelled"):
            raise StudioError("only failed or cancelled jobs can be retried")
        job["frozen"] = None
        job["error"] = None
        job["attempt"] = job.get("attempt", 1) + 1
        self.set_job(job, "waiting", by, f"Retrying: {job['title']}")
        if self.engine:
            self.engine.wake()
        return job

    # Freezing a job: decide exactly which images and words go to the model --------------------------
    def freeze(self, job: dict) -> dict:
        if job["type"] == "audio":
            return self.freeze_audio(job)
        if job["type"] == "edit":
            return self.freeze_edit(job)
        s = self.settings()
        size = tuple(s["gen_size"])
        images, dropped = [], []

        def add(blob, label):
            if blob and self.store.has_blob(blob):
                if len(images) < MAX_IMAGES:
                    images.append({"blob": blob, "label": label})
                else:
                    dropped.append(label)  # past the cap: the person is told what was left out (job_inputs)

        project = style = None
        if job.get("shot_id"):
            shot = self.shot(job["shot_id"])
            project = self.store.get("projects", shot["project_id"])
        ctx = strategies.of(project)   # what a character's drawing is given besides its pose guide (animator/context.py): all of it by default
        if job["type"] == "reference_view":
            asset = self.asset(job["asset_id"])
            style = self.store.get("assets", asset.get("style_id")) if asset.get("style_id") else None
            parents = [self.asset(p) for p in asset.get("parents", [])]
            hero = model.view_keys(asset["kind"])[0]
            if job["view"] != hero:
                add((asset["views"][hero].get("approved") or {}).get("blob"),
                    f"Approved {hero.replace('_', ' ')} view of {asset['name']} — the source of truth for this design")
            for other, v in asset["views"].items():
                if other not in (hero, job["view"]) and v.get("approved"):
                    add(v["approved"]["blob"], f"Approved {other.replace('_', ' ')} view of {asset['name']}")
            for p in parents:
                for pv, v in p["views"].items():
                    if v.get("approved") and (pv == job["view"] or pv == model.view_keys(p["kind"])[0]):
                        add(v["approved"]["blob"], f"{p['kind'].title()} reference “{p['name']}”, "
                                                   f"{pv.replace('_', ' ')} view")
            if style:
                add((style["views"]["sample"].get("approved") or {}).get("blob"), "Art style reference (style only)")
            prompt = prompts.reference_view(asset, job["view"], images, parents, None, style,
                                            job["request"].get("direction", ""), job["request"].get("note", ""))
            cutout = asset["kind"] in model.CUTOUT_KINDS
            frozen = {"prompt": prompt, "images": images, "size": None, "cutout": cutout,
                      "key_color": asset.get("key_color", "#00ff00"), "fit": "contain"}
        elif job["type"] == "key" and any(l["id"] == job.get("layer_id") and l.get("part") in rig.FACE_PARTS
                                          for l in shot["layers"]):
            frozen = self._freeze_face(job, shot, project, images, add)
        elif job["type"] in ("key", "inbetween"):
            from . import framing, guide, imaging  # imported lazily: rendering pulls in numpy and Pillow

            shot = self.shot(job["shot_id"])
            layer = self._layer(shot, job["layer_id"])
            member = self._cast(shot, layer["cast_id"])
            subject = self.asset(member["asset_id"])
            style = self.style_of(shot, project)
            f = job["frame"]
            W, H = shot["width"], shot["height"]
            t, onion, ends = None, [], []
            if job["type"] == "inbetween":
                lo, hi = job["request"]["start"], job["request"]["end"]
                ends = [(lo, self._drawing_at(shot["id"], layer["id"], lo), "START", "earlier"),
                        (hi, self._drawing_at(shot["id"], layer["id"], hi), "END", "later")]
                t = (f - lo) / max(1, hi - lo)
                onion = [lo, hi]
            window, size = self.cel_window(shot, member, f, onion, [d for _, d, _, _ in ends], crop=bool(layer.get("crop")), part=layer.get("part"))
            neighbours = []  # (frame, image placed on this canvas) of the drawings around this one
            for x, d, word, when in ends:
                if d and d.get("blob"):
                    src = Image.open(self.store.blob_path(d["blob"]))
                    rect = d.get("placement") or framing.cover_placement(W, H, src.width, src.height)
                    placed = framing.place_into(src, rect, window, size)
                    aligned = self.store.put_blob_image(placed)
                    add(aligned, f"{word} drawing (frame {x}) — same character, {when} in the motion, already "
                                 "positioned exactly where it belongs on this canvas")
                    neighbours.append((x, placed, word))
            anchored = False
            if ends and ctx.uses("anchors") and any(d and d.get("origin") != "key" for _x, d, _w, _wh in ends):
                # A deep in-between: its neighbours are in-betweens themselves, and any drift in them would carry on.
                # The run's original approved keys travel with it as the design's source of truth (not its pose).
                for d, when in self._anchor_keys(shot, layer, f, {x for x, *_r in ends}):
                    add(d["blob"], f"ANCHOR: the approved KEY drawing at frame {d['frame']} ({when} in this shot), the "
                        "source of truth for this character's design in this motion: copy its face, hair, costume, "
                        "folds, line weight and colors exactly (not its pose or place; the neighbours and the pose "
                        "guide give those)")
                    anchored = True
            if not ends:  # a key: the nearest approved drawings before and after it keep design, line and color
                have = [d for d in self.drawings(shot["id"], layer["id"]) if d.get("blob") and d["frame"] != f]
                prev = max((d for d in have if d["frame"] < f), key=lambda d: d["frame"], default=None)
                nxt = min((d for d in have if d["frame"] > f), key=lambda d: d["frame"], default=None)
                for d, when in ((prev, "earlier"), (nxt, "later")):
                    if d:
                        src = Image.open(self.store.blob_path(d["blob"]))
                        rect = d.get("placement") or framing.cover_placement(W, H, src.width, src.height)
                        placed = framing.place_into(src, rect, window, size)
                        neighbours.append((d["frame"], placed, when.upper()))
                        add(self.store.put_blob_image(placed),
                            f"Approved drawing of this character at frame {d['frame']} ({when} in this shot), positioned "
                            "on this canvas where it was: the same character model; this frame's pose follows the "
                            "pose guide and must flow naturally from and into the neighbouring drawings")
            used = []   # (view, blob) of the character's reference views the model is given: what the drawing is made from (made_from)
            for v in ctx.views(self._views_for_angle(subject, shot, member, f)[:3 if anchored else None]):
                add((subject["views"][v].get("approved") or {}).get("blob"),
                    f"Model sheet of {subject['name']}, {v.replace('_', ' ')} view — exact design to follow")
                used.append((v, (subject["views"][v].get("approved") or {}).get("blob")))
            own = faces.parts_of(shot, member["id"]) & set(rig.FACE_PARTS) if layer.get("part") != "body" else set()
            for v, label in (self._detail_sheets(subject, shot, member, f) if ctx.uses("detail_sheets") else []):   # only the details this frame needs
                if (v == "expressions" and "eyes" in own) or (v == "mouths" and "mouth" in own):
                    continue   # (the eyes and mouth cels carry those: this drawing keeps its face plain)
                add(subject["views"][v]["approved"]["blob"], label)
                used.append((v, subject["views"][v]["approved"]["blob"]))
            guide_img = guide.render_pose_guide(shot, f, size=size, cast_ids=[member["id"]], onion=onion, window=window,
                                                occlude=False)  # drawn whole; holdouts put set pieces in front
            gblob = self.store.put_blob_image(guide_img)
            add(gblob, "POSE GUIDE for this exact frame, camera and canvas" +
                (" (faint ghosts show the start and end poses)" if onion else ""))
            held = guide.held_by(shot, member, f) if layer.get("part") != "head" else []   # blocks in their hands now
            for o in held:   # the design of what they hold, so the model draws it in the hand
                item = self.store.get("assets", o["asset_id"]) if o.get("asset_id") and ctx.uses("held_design") else None
                if item:
                    hero = model.view_keys(item["kind"])[0]
                    add((item["views"].get(hero, {}).get("approved") or {}).get("blob"),
                        f"Design of the held {o['name']}, {hero.replace('_', ' ')} view — draw it in the hand exactly like this")
            around = [x for x in range(f - 3, f + 4) if 0 <= x < shot["duration"]] if ctx.uses("motion_strip") else []
            if len(around) > 1:  # the motion this frame is part of: where every limb comes from and where it goes
                swin, _ = self.cel_window(shot, member, f, around, crop=bool(layer.get("crop")), part=layer.get("part"))
                add(self.store.put_blob_image(guide.render_motion_strip(shot, member, f, around, swin)),
                    f"MOTION STRIP, for reading only (never copy its panels, borders or numbers): the mannequin over "
                    f"frames {around[0]}-{around[-1]} through this shot's camera, one panel per frame, left to right in "
                    "time; the outlined panel is THIS frame. See where every limb comes from and where it is going, "
                    "and draw this frame as one moment of that movement (weight, swing, follow-through)")
            for x, placed, word in (neighbours if ctx.uses("overlays") else []):  # how the mannequin maps onto her body in the drawings around this one
                add(self.store.put_blob_image(guide.render_overlay(shot, member, x, placed, size, window)),
                    f"The {word.lower()} drawing (frame {x}) with ITS mannequin drawn over it: the same mannequin parts "
                    "on the same body parts. Move every part from there exactly as the mannequin moves to this frame")
            if ctx.uses("labeled"):
                labeled = guide.render_pose_labeled(shot, f, member, size, window, [x for x, _p, _w in neighbours])
                add(self.store.put_blob_image(labeled), "LABELED copy of the pose guide, for reading only (never draw text, "
                    "arrows or the legend): which hand and foot is which, where the face points, and arrows from where each "
                    "hand and foot was in the neighbouring drawings to where it is now")
            study = guide.render_light_study(shot, f, member, size, window) if ctx.uses("light_study") else None
            if study is not None:
                add(self.store.put_blob_image(study), "LIGHT STUDY for this frame: the same mannequin lit exactly by "
                    "this shot's lights (colors, directions, hard shadow side, rim highlights). Light the character "
                    "the same way; it never changes between frames unless the lights move")
            if ctx.uses("turnaround"):
                turn = guide.render_pose_turnaround(shot, f, member)
                add(self.store.put_blob_image(turn), "The SAME POSE from three more angles, for reading only (three-quarter, "
                    "side and from above, each labeled): which arm and leg are nearer the shot camera, how far forward each "
                    "reaches and how the body twists. Draw from the pose guide's camera, not these")
            from . import compose

            backdrop = compose.render_backdrop(self.store, shot, f, window, size) if ctx.uses("backdrop") else None
            if backdrop is not None:
                behind = self.store.put_blob_image(backdrop)
                add(behind, "The background behind the character on this canvas, for scale, perspective and lighting "
                            "only — do not draw it")
            pose = rig.evaluate(member["keys"], f)
            if style and ctx.uses("style"):
                add((style["views"]["sample"].get("approved") or {}).get("blob"), "Art style reference (style only)")
            if layer.get("part"):  # split cel: the other part's drawing nearest in time, placed on this canvas
                for other in shot["layers"]:
                    if other is layer or other.get("cast_id") != layer.get("cast_id") or other.get("kind") != "cel" \
                            or other.get("part") in rig.FACE_PARTS:
                        continue
                    near = sorted((d for d in self.drawings(shot["id"], other["id"]) if d.get("blob")),
                                  key=lambda d: (abs(d["frame"] - f), d["frame"] > f))
                    if near:
                        src = Image.open(self.store.blob_path(near[0]["blob"]))
                        rect = near[0].get("placement") or framing.cover_placement(W, H, src.width, src.height)
                        add(self.store.put_blob_image(framing.place_into(src, rect, window, size)),
                            f"The character's {other.get('part') or 'whole'} drawing on its own layer (frame "
                            f"{near[0]['frame']}), already positioned on this canvas: join it exactly")
                        break
            prompt = prompts.cel_drawing(subject, shot, f, images, mode=job["type"],
                                         expression="" if "eyes" in own else pose.get("expression", ""),
                                         t=t, project=project, style=style, direction=job["request"].get("direction", ""),
                                         note=job["request"].get("note", ""), size=size, part=layer.get("part"),
                                         limbs=rig.describe_limbs(pose, member.get("body"), rig.camera_at(shot, f)),
                                         lighting=lights.describe(shot, member, f, cel=not prompts.own_style(shot, style)),
                                         mouth="" if layer.get("part") == "body" or "mouth" in own else audio.mouth_phrase(shot, member["id"], f),
                                         holding=[self._holding_words(o) for o in held],
                                         layered=sorted(own, key=rig.PART_ORDER.index))
            frozen = {"prompt": prompt, "images": images, "size": list(size), "cutout": True,
                      "key_color": subject.get("key_color", "#00ff00"), "fit": "contain", "guide": gblob,
                      "placement": window, "context": ctx.name}
            attached = {im["blob"] for im in images}   # (a view the cap left out was not given)
            frozen["made_from"] = self._made_from(shot, member, subject, f, [(x, d) for x, d, _w, _wh in ends],
                                                  [(v, b) for v, b in used if b in attached])
            if job["request"].get("mapped"):
                cam = rig.camera_at(shot, job.get("frame") or 0)
                r, u, fw = rig.camera_basis(cam)
                c = guide._Block(obj).center()
                depth = sum((c[i] - cam["pos"][i]) * fw[i] for i in range(3))
                frozen["projection"] = {"camera": cam, "depth": round(max(0.1, depth), 3)}
            if layer.get("register", True):
                frozen["register"] = {**self.register_target(shot, member, f, window, size, layer.get("part")),
                                      "k": float(layer.get("register_k", 1.0))}
        elif job["type"] == "background":
            from . import guide

            shot = self.shot(job["shot_id"])
            env_id = job["request"].get("environment_id")
            env = self.asset(env_id) if env_id else None
            style = self.style_of(shot, project)
            from . import framing

            W, H = shot["width"], shot["height"]
            f = job.get("frame") or 0
            cam = rig.camera_at(shot, f)
            req = job["request"]
            if req.get("mapped"):  # the plate keeps a level horizon; the mapping re-applies the camera's roll
                cam = dict(req.get("view") or {**cam, "roll": 0.0})
            window = framing.frame_window(W, H, size)
            ext = req.get("extend")  # [left, top, right, bottom] as fractions of the frame, for pans
            if req.get("cover"):
                window, size = self.plate_window(shot, cam, req["cover"], req.get("depth"))
            elif ext:
                box = framing.union(framing.rect_box(window),
                                    [-ext[0] * W, -ext[1] * H, W + ext[2] * W, H + ext[3] * H])
                window, size = framing.fit_window(box, margin=0.0)
            shown = req.get("blocks")
            # A block that moves or is held while the plate is on screen is not part of it (the plate is one still picture): it is
            # left out of the layout guide; it is drawn with the character that holds it, or as its own layer (draw_prop). Only
            # what moves in those frames counts (a block keyed once, or moving in another cut of the scene, stands still here),
            # and the prompt names only what this plate can see: a scene holds every set its cuts visit.
            span = req.get("cover") or [0, max(0, int(shot["duration"]) - 1)]
            stirring = self._moves_during(shot, span)
            moving = self._seen_in_plate(shot, [o for o in shot.get("objects") or [] if o["id"] in stirring], span, f, size,
                                         window, cam)
            # A still set piece drawn as its own cut-out layer (draw_prop: a layer of it, or a prop job on its way) is left out
            # too: the plate under it must not have it painted in as well, which the shot's action words would invite.
            cut = {l.get("object_id") for l in shot.get("layers") or [] if l.get("object_id")} | {
                j.get("object_id") for j in self.store.list("jobs", shot_id=shot["id"])
                if j["type"] == "prop" and j["status"] in ("waiting", "queued", "running", "review", "approved")}
            separate = [o for o in shot.get("objects") or [] if o["id"] not in stirring and o["id"] in cut]
            seen_shot = {**shot, "objects": [o for o in shot.get("objects") or []
                                             if o["id"] not in stirring and o["id"] not in cut and (shown is None or o["id"] in shown)]}
            left_out = [self._moving_words(shot, o) for o in moving]
            # Scale figures: the cast as gray mannequins where they stand during the frames this plate serves.
            figures = []
            if req.get("figures", True) and req.get("context", True):
                span = req.get("cover") or [f, f]
                pick = sorted({int(span[0]), int((span[0] + span[1]) // 2), int(span[1])})
                for m in shot.get("cast") or []:
                    for x in pick:
                        figures.append((m, x))
            layout = guide.render_layout(seen_shot, f, size=size, window=window, camera=cam, figures=figures)
            lblob = self.store.put_blob_image(layout)
            add(lblob, "LAYOUT GUIDE: the exact camera, horizon and block placement")
            if req.get("mapped"):  # neighboring mapped plates seen through this plate's camera: paint a continuation
                from . import compose

                seen = compose.render_backdrop(self.store, shot, f, window, size, cam=cam, skip=(job["layer_id"],))
                if seen is not None and seen.getbbox():
                    add(self.store.put_blob_image(seen),
                        "ALREADY PAINTED: the neighboring background plates, seen through this exact camera and canvas "
                        "(black where nothing is painted yet). Continue them seamlessly: where this picture shows "
                        "scenery, paint the same scenery in the same place (horizon, skyline, clouds, sun, light and "
                        "colors), and extend it naturally into the black areas")
            if env:
                for v, vv in env["views"].items():
                    add((vv.get("approved") or {}).get("blob"), f"Location reference “{env['name']}”, {v} view")
            # Layout blocks linked to library items (furniture, props, architecture) are painted as those designs.
            furnished = []
            for obj in seen_shot.get("objects") or []:
                item = self.store.get("assets", obj.get("asset_id")) if obj.get("asset_id") else None
                if not item:
                    continue
                hero = model.view_keys(item["kind"])[0]
                blob = (item["views"].get(hero, {}).get("approved") or {}).get("blob")
                if blob and len(images) < 9:
                    add(blob, f"Design of the {obj['shape']} block “{obj['name']}”: {item['name']} ({item['kind']}) — "
                              "paint it exactly like this, where and as large as that block stands")
                    furnished.append(obj["name"])
            if style:
                add((style["views"]["sample"].get("approved") or {}).get("blob"), "Art style reference (style only)")
            heights = sorted({round(float((m.get("body") or {}).get("height_m", 1.7)), 2) for m, _x in figures})
            prompt = prompts.background(shot if req.get("context", True) else {**shot, "action": ""}, images, env,
                                        project, style, req.get("direction", ""),
                                        req.get("note", ""), size, furnished,
                                        camera=prompts.camera_words(cam, window, (W, H)), people=heights,
                                        lighting=lights.describe_set(shot, f), moving=[o["name"] for o in moving],
                                        separate=[o["name"] for o in separate])
            frozen = {"prompt": prompt, "images": images, "size": list(size), "cutout": False,
                      "key_color": "#00ff00", "fit": "cover", "guide": lblob, "placement": window,
                      "projection": {"camera": cam, "depth": req.get("depth"), "feather": self.PLATE_FEATHER,
                                     "cover": req.get("cover")}
                      if req.get("mapped") else None}
            if left_out:
                frozen["left_out"] = left_out
        elif job["type"] == "prop":
            from . import framing, guide

            shot = self.shot(job["shot_id"])
            obj = self._find(shot["objects"], job["object_id"], "layout block")
            item = self.asset(obj["asset_id"])
            style = self.style_of(shot, project)
            W, H = shot["width"], shot["height"]
            box = guide.block_bounds(shot, obj, job.get("frame") or 0, W, H)
            if not box:
                raise StudioError(f"“{obj['name']}” is not in front of the staging camera")
            window, size = framing.fit_window(box, margin=0.12)
            alone = {**shot, "objects": [obj]}
            gblob = self.store.put_blob_image(guide.render_layout(alone, job.get("frame") or 0, size=size, window=window))
            for v in model.view_keys(item["kind"]):
                add((item["views"][v].get("approved") or {}).get("blob"),
                    f"Design of {item['name']}, {v.replace('_', ' ')} view — exact design to follow")
            add(gblob, "PLACEMENT GUIDE: the gray block shows exactly where, how large and at what angle to draw it")
            if style:
                add((style["views"]["sample"].get("approved") or {}).get("blob"), "Art style reference (style only)")
            prompt = prompts.prop_cutout(item, obj, shot, images, project, style, job["request"].get("direction", ""),
                                         job["request"].get("note", ""), size)
            frozen = {"prompt": prompt, "images": images, "size": list(size), "cutout": True,
                      "key_color": item.get("key_color", "#00ff00"), "fit": "contain", "guide": gblob,
                      "placement": window}
        else:
            raise StudioError(f"unknown job type {job['type']}")
        if dropped:
            frozen["dropped"] = dropped
        return frozen

    # What a job gives the model: the interface's "What the model sees" and the directors' view of it ----------------
    def job_inputs(self, job_id: str) -> dict:
        """The pictures and words a job gives the image model, with a plain-words account of each (sees.py).

        A job that has been queued carries them frozen: returned exactly as stored. One still waiting (or one that failed
        before it was frozen) gets a PREVIEW (`preview` true): `freeze` run now on a copy, changing nothing (no status, no
        stored frozen, no event; the blobs it renders are content-addressed). What the job is finally given may differ, so
        the answer says so. Dependencies that are not approved yet are listed in `waiting_on` rather than refused, and a
        preview that cannot be worked out says why in `error`; the answer is never an exception for those."""
        import copy

        from . import sees

        job = self._get("jobs", job_id)
        frozen, preview, error, waiting = job.get("frozen"), False, None, []
        if not frozen:
            preview, waiting = True, self._waiting_on(job)
            try:
                frozen = self.freeze(copy.deepcopy(job))
            except NotFound as e:  # "no layer with id lyr_…": say which kind of thing, in the person's words
                kind = re.match(r"no (.+?) with id", str(e))
                kind = {"asset": "library item"}.get(kind.group(1), kind.group(1)) if kind else "thing"
                error = f"This drawing is made from a {kind} that no longer exists, so there is nothing to preview."
            except StudioError as e:
                error = str(e)
            except Exception as e:  # noqa: BLE001 - a preview must never take the panel down with it
                error = f"The preview could not be worked out ({type(e).__name__}: {e})."
        frozen = frozen or {}
        images = []
        for n, im in enumerate(frozen.get("images") or [], 1):
            size = self._blob_size(im["blob"])
            images.append({"n": n, "blob": im["blob"], "url": f"/blobs/{im['blob']}.png", "label": im["label"],
                           "width": size[0] if size else None, "height": size[1] if size else None,
                           "missing": size is None, **sees.describe_image(im["label"])})
        res = job.get("result") or {}
        size = self._blob_size(res["blob"]) if res.get("blob") else None
        result = ({"blob": res["blob"], "url": f"/blobs/{res['blob']}.png", "width": size[0] if size else None,
                   "height": size[1] if size else None, "revised_prompt": res.get("revised_prompt") or ""}
                  if res.get("blob") else None)
        if error:
            note = error
        elif preview and waiting:
            note = ("This drawing is waiting for what is listed below. The pictures that come from those are not here yet, "
                    "and everything may change before it starts.")
        elif preview:
            note = ("This drawing has not started. The studio picks the final pictures and words the moment it is ready to "
                    "start, so they may differ from these.")
        elif frozen.get("note"):   # a fix the studio made itself, with no image model (studio_edit.py)
            note = frozen["note"]
        else:
            note = ("The studio fixed these pictures and words when the drawing was queued: they are exactly what the image "
                    "model gets, and nothing else.")
        left_out = frozen.get("left_out") or []   # blocks that move are not painted into a plate: said in plain words
        if left_out and not error:
            note += (" Left out of the layout guide and the words, because a background is one still picture: "
                     + "; ".join(left_out) + ". They are drawn with the character that holds them, or as their own layer (draw_prop).")
        queued = next((e["ts"] for e in reversed(job.get("events") or []) if e.get("status") == "queued"), None)
        return {
            "job": {k: job.get(k) for k in ("id", "type", "status", "title", "attempt", "review_class", "requested_by", "worker",
                                            "shot_id", "layer_id", "asset_id", "view", "frame", "created", "updated", "error")},
            "about": self._job_about(job), "preview": preview, "ready": not waiting, "waiting_on": waiting, "error": error,
            "note": note, "left_out": left_out, "frozen_at": None if preview else queued,
            "prompt": frozen.get("prompt") or "", "parts": sees.prompt_parts(frozen.get("prompt") or ""),
            "images": images, "max_images": MAX_IMAGES, "dropped": frozen.get("dropped") or [],
            "size": frozen.get("size"), "cutout": frozen.get("cutout"),
            "request": {k: (job.get("request") or {}).get(k) or "" for k in ("direction", "note")}, "result": result}

    def _blob_size(self, blob: str):
        """[width, height] of a stored picture (its header only is read), or None if the file is gone."""
        try:
            with Image.open(self.store.blob_path(blob)) as im:
                return list(im.size)
        except (OSError, ValueError):
            return None

    def _waiting_on(self, job: dict) -> list:
        """What a job that has not started is still waiting for, in plain words: [{what, status, text}]. The same test as
        `deps_state`, which decides when the engine freezes it."""
        from . import sees

        def latest(**match):
            found = sorted(self.store.list("jobs", **match), key=lambda j: j.get("created", 0))
            return found[-1] if found else None

        out = []
        if not self.previs_allows(job):
            out.append({"what": "the shot’s previs", "status": "previs", "text": self.previs_hold_text(job)})
        for dep in job.get("deps") or []:
            if "view" in dep:
                aid, view = dep["view"]
                a = self.store.get("assets", aid)
                if a and (a["views"].get(view) or {}).get("approved"):
                    continue
                j = latest(asset_id=aid, view=view) if a else None
                what, status = f"{a['name'] if a else 'a deleted item'} · {view.replace('_', ' ')} view", (j or {}).get("status")
            elif "drawing" in dep:
                d = self.store.get("drawings", dep["drawing"])
                redo = self.store.get("jobs", dep["after"]) if d and d.get("blob") and dep.get("after") else None   # a redraw it is drawn from
                if d and d.get("blob") and not (redo and redo["status"] in ACTIVE):
                    continue
                j = redo or (latest(drawing_id=dep["drawing"]) if d else None)
                what = (j or {}).get("title") or f"the drawing at frame {d['frame'] if d else '?'}"
                status = (j or d or {}).get("status")
            elif "plate" in dep:
                sid, lid = dep["plate"]
                shot = self.store.get("shots", sid)
                layer = next((l for l in (shot or {}).get("layers", []) if l["id"] == lid), None)
                if layer and layer.get("blob"):
                    continue
                painting = any(j.get("layer_id") == lid and j["status"] in ("waiting", "queued", "running", "review")
                               for j in self.store.list("jobs", shot_id=sid) if j["type"] == "background")
                if layer and not (painting or dep.get("required")):
                    continue
                j = latest(shot_id=sid, layer_id=lid)
                what, status = (f"the background “{layer['name']}”" if layer else "a deleted background"), (j or {}).get("status")
            else:
                continue
            status = status or "missing"
            out.append({"what": what, "status": status, "text": sees.waiting_text(what, status)})
        return out

    def _job_about(self, job: dict) -> dict:
        """The job in a few plain words for a heading: {"verb": "draw", "what": "frame 12 of Mara", "shot": "Leap",
        "kind": "Key drawing"}."""
        kind = {"key": "Key drawing", "inbetween": "In-between", "reference_view": "Reference view", "edit": "Edit of a drawing",
                "background": "Background", "prop": "Set piece"}.get(job["type"], job["type"])
        verb, what, shot_name = "draw", job.get("title") or job["id"], None
        try:
            if job["type"] == "reference_view":
                what = f"the {str(job['view']).replace('_', ' ')} view of {self.asset(job['asset_id'])['name']}"
            elif job.get("shot_id"):
                shot = self.shot(job["shot_id"])
                shot_name = shot["name"]
                layer = self._layer(shot, job["layer_id"]) if job.get("layer_id") else None
                if job["type"] in ("key", "inbetween", "edit"):
                    part = f" ({layer['part']} layer)" if layer.get("part") else ""
                    what = f"frame {job['frame']} of {self._cast(shot, layer['cast_id'])['name']}{part}"
                    if job["type"] == "edit":
                        verb, what = "edit", f"the marked part of {what}"
                elif job["type"] == "background":
                    verb, what = "paint", f"the background “{layer['name']}”"
                elif job["type"] == "prop":
                    what = f"“{self._find(shot['objects'], job['object_id'], 'layout block')['name']}” as its own layer"
        except (StudioError, KeyError, TypeError):
            pass  # something it names was deleted: the job's title will do
        return {"verb": verb, "what": what, "shot": shot_name, "kind": kind}

    def register_target(self, shot: dict, member: dict, f: int, window, size, part: str | None = None) -> dict:
        """What a drawing of `member` at frame f is conformed to: the mannequin's silhouette on the drawing's canvas
        (its extent, plus whether the rig touches the floor) and its alpha mask as a blob."""
        from . import guide, imaging

        rig_alpha = guide.render_mannequins(shot, f, size, [member["id"]], window=window, part=part).getchannel("A")
        target = imaging.silhouette(rig_alpha)
        if target:
            world = rig.solve(rig.evaluate(member["keys"], f), member["body"])
            low = min(min(b["a"][1], b["b"][1]) - b["radius"] if b["kind"] == "bone" else b["center"][1] - max(b["radii"])
                      for b in rig.bones(world, member["body"]))
            target["grounded"] = low <= 0.08
        out = {"target": target, "mask": self.store.put_blob_image(rig_alpha)}
        # What the pose guide shows when set pieces hide part of the figure: the model often draws only that part.
        if shot.get("objects") and target:
            seen = guide.render_mannequins(shot, f, size, [member["id"]], window=window, occlude=True,
                                           part=part).getchannel("A")
            vis = imaging.silhouette(seen)
            if vis and vis["height"] < 0.97 * target["height"]:
                vis["grounded"] = target["grounded"] and vis["bottom"] >= target["bottom"] - 0.02 * target["height"]
                out["visible"] = {"target": vis, "mask": self.store.put_blob_image(seen)}
        return out

    def _register_candidates(self, reg: dict) -> list:
        """(target, mask) pairs of a frozen registration: the whole rig and, when set pieces hide part of it, the
        visible part."""
        out = []
        for part in (reg, reg.get("visible")):
            if part and part.get("target") and part.get("mask") and self.store.has_blob(part["mask"]):
                with Image.open(self.store.blob_path(part["mask"])) as m:
                    out.append((part["target"], m.convert("L")))
        return out

    def reregister(self, shot_id: str, layer_id: str, by: str = "user", refit: bool = False) -> dict:
        """Conform every approved drawing on a cel layer to the rig again, from its raw (unregistered) image: after
        the registration method or the rig changed. refit=True also re-frames each drawing for where the rig is now
        (after moving the character or the camera): its canvas is mapped onto a fresh window around the mannequin
        and registered there, so modest re-staging needs no redraws. The previous pixels stay in the history."""
        from . import framing, imaging

        shot = self.shot(shot_id)
        layer = self._layer(shot, layer_id)
        if layer.get("part") in rig.FACE_PARTS:
            raise StudioError(f"a {layer['part']} cel is not registered to a silhouette: it is cut from the head drawing and placed "
                              "with it, so there is nothing to conform again (draw it again to change it)")
        member = self._cast(shot, layer["cast_id"])
        done = []
        for d in self.drawings(shot_id, layer_id):
            job = self.store.get("jobs", d.get("approved_job") or "") if d.get("blob") else None
            raw = ((job or {}).get("result") or {}).get("raw_blob")
            frozen = (job or {}).get("frozen") or {}
            if not raw or not self.store.has_blob(raw) or not frozen.get("placement"):
                continue
            with Image.open(self.store.blob_path(raw)) as r:
                img = r.convert("RGBA")
            fit = d.get("fit") or {}  # a window chosen by an earlier refit (the character was re-staged since)
            window, size = fit.get("window") or frozen["placement"], tuple(fit.get("size") or frozen["size"])
            if refit or fit:
                if refit:
                    window, size = self.cel_window(shot, member, d["frame"], crop=bool(layer.get("crop")),
                                                   part=layer.get("part"))
                k = min(size[0] / img.width, size[1] / img.height)  # the old canvas, uniformly into the new one
                fitted = Image.new("RGBA", tuple(size), (0, 0, 0, 0))
                piece = img.resize((max(1, round(img.width * k)), max(1, round(img.height * k))), Image.LANCZOS)
                fitted.paste(piece, ((size[0] - piece.width) // 2, (size[1] - piece.height) // 2))
                img = fitted
            reg = self.register_target(shot, member, d["frame"], window, size, layer.get("part"))
            out, info = imaging.register_best(img, self._register_candidates(reg), float(layer.get("register_k", 1.0)))
            x, y, w, h = window
            if info and info.get("pad"):
                l, t, r_, b = info["pad"]
                sx, sy = w / size[0], h / size[1]
                x, y, w, h = x - l * sx, y - t * sy, w + (l + r_) * sx, h + (t + b) * sy
            with self.lock:
                d = self._get("drawings", d["id"])
                d["history"].append({"blob": d["blob"], "job": d.get("approved_job"), "placement": d.get("placement")})
                d.update({"blob": self.store.put_blob_image(out), "placement": [x, y, w, h], "registration": info})
                if refit:
                    d["fit"] = {"window": list(window), "size": list(size)}
                self.store.put("drawings", d)
            done.append({"frame": d["frame"], "registration": info})
        self.bus.publish("drawings.registered", f"Re-registered {len(done)} drawings on “{layer['name']}” to the rig",
                         by, shot_id=shot_id, layer_id=layer_id)
        return {"drawings": done}

    def _detail_sheets(self, subject: dict, shot: dict, member: dict, f: int) -> list:
        """[(view, label)] of the subject's approved detail sheets this frame needs: the expressions sheet when the pose has
        an expression, the mouth shapes while the character speaks, the hands when the pose sets hand shapes."""
        views, out = subject.get("views") or {}, []
        pose = rig.evaluate(member.get("keys") or [], f)
        ex = (pose.get("expression") or "").strip()
        if ex and ex.lower() != "neutral" and (views.get("expressions") or {}).get("approved"):
            out.append(("expressions", f"EXPRESSION SHEET of {subject['name']}: how this face looks in each expression. This "
                                       f"frame's expression: {ex}"))
        mouth = audio.mouth_at(shot, member["id"], f)
        if mouth is not None and (views.get("mouths") or {}).get("approved"):
            out.append(("mouths", f"MOUTH SHAPES of {subject['name']} (labeled): this frame's mouth is “{mouth}”: draw "
                                  "exactly that shape"))
        def nearest(h):   # the named hand shape a hand is closest to (as rig.describe_hands)
            h = rig.hand_shape(h)
            return min(rig.HAND_SHAPES, key=lambda n: sum((a - b) ** 2 for a, b in zip(rig.HAND_SHAPES[n]["curl"], h["curl"]))
                       + 0.3 * (rig.HAND_SHAPES[n]["spread"] - h["spread"]) ** 2)

        shaped = [nearest(h) for h in (pose.get("hands") or {}).values()]
        if any(n != "relaxed" for n in shaped) and (views.get("hands") or {}).get("approved"):
            out.append(("hands", f"HANDS of {subject['name']} in common poses (labeled): the same hands, five fingers each"))
        return out

    def _anchor_keys(self, shot: dict, layer: dict, f: int, skip=()) -> list:
        """[(drawing, 'earlier'|'later')]: the nearest approved drawings made as keys (origin 'key') before and after
        frame f on the layer, other than the frames in `skip`."""
        keys = [d for d in self.drawings(shot["id"], layer["id"])
                if d.get("origin") == "key" and d.get("blob") and d["frame"] not in skip and d["frame"] != f]
        prev = max((d for d in keys if d["frame"] < f), key=lambda d: d["frame"], default=None)
        nxt = min((d for d in keys if d["frame"] > f), key=lambda d: d["frame"], default=None)
        return [(d, w) for d, w in ((prev, "earlier"), (nxt, "later")) if d]

    # The angle each model-sheet view shows the character from (degrees from facing the camera).
    VIEW_ANGLES = {"front": 0.0, "three_quarter": 45.0, "three_quarter_bust": 40.0, "side": 90.0, "back": 180.0}

    def _views_for_angle(self, subject: dict, shot: dict, member: dict, f: int) -> list:
        """The subject's model-sheet views, the ones nearest the angle the camera sees the character from at frame f
        first (a back view matters for a character walking away, the front for one facing us); the hero view always
        stays in. Callers that are short of room take the first ones."""
        views = list(model.view_keys(subject["kind"]))
        try:
            pose = rig.evaluate(member.get("keys") or [], f)
            cam = rig.camera_at(shot, f)
            yaw = math.radians(float(pose["root"].get("yaw", 0.0)))
            fwd = (math.sin(yaw), math.cos(yaw))
            look = (cam["target"][0] - cam["pos"][0], cam["target"][2] - cam["pos"][2])
            n = math.hypot(*look) or 1.0
            toward = (-look[0] / n, -look[1] / n)              # from the character to the camera
            angle = math.degrees(math.acos(max(-1.0, min(1.0, fwd[0] * toward[0] + fwd[1] * toward[1]))))
        except (KeyError, TypeError, ValueError):
            return views
        hero = views[0]
        ranked = sorted(views, key=lambda v: abs(self.VIEW_ANGLES.get(v, 0.0) - angle))
        return [hero] + [v for v in ranked if v != hero]

    def cel_window(self, shot: dict, member: dict, f: int, onion=(), ends=(), crop: bool = False,
                   part: str | None = None) -> tuple:
        """(window, canvas size) a drawing of `member` at frame f is generated on: a cut-out fitted around the
        mannequin and, for an in-between, around its end drawings too, so all of them line up inside it."""
        from . import framing, guide

        # End drawings are registered to the rig, so the mannequin's bounds at their frames already cover them;
        # their own (padded) windows would only make this canvas roomier and the character smaller on it.
        boxes = [rig.screen_bounds(shot, member, x, shot["width"], shot["height"], part) for x in [f, *onion]]
        if not any(boxes):
            raise StudioError(f"{member['name']} is not in front of the staging camera at frame {f}")
        if part != "head":   # what they hold is drawn with them: the canvas has room for it
            for x in [f, *onion]:
                boxes += [guide.block_bounds(shot, o, x, shot["width"], shot["height"]) for o in guide.held_by(shot, member, x)]
        # The whole figure is always drawn, even where the frame crops it: the drawing then lines up with the rig
        # everywhere and serves other framings of the same animation. Only a layer marked crop: true (an extreme
        # close-up that needs the canvas for the face) is limited to what the frame shows.
        W, H = shot["width"], shot["height"]
        x0, y0, x1, y1 = framing.union(*boxes)
        if crop:
            box = [max(x0, -0.12 * W), max(y0, -0.12 * H), min(x1, 1.12 * W), min(y1, 1.12 * H)]
        else:
            box = [x0, y0, x1, y1]
        if box[2] <= box[0] or box[3] <= box[1] or x1 < -0.05 * W or x0 > 1.05 * W or y1 < -0.05 * H or y0 > 1.05 * H:
            raise StudioError(f"{member['name']} is outside the frame at frame {f}")
        # A generous margin: the image model tends to draw a little large, and registration needs the whole
        # figure on the canvas to measure it.
        return framing.fit_window(box, margin=0.16)

    # Notes ----------------------------------------------------------------------------------------
    def list_notes(self, shot_id: str | None = None, status: str | None = None) -> list:
        return self.store.list("notes", shot_id=shot_id, status=status)

    def add_note(self, shot_id: str, text: str, by: str = "user", **fields) -> dict:
        self.shot(shot_id)
        fields = {k: v for k, v in fields.items() if k in ("frame", "frame_end", "layer_id", "x", "y", "verdict",
                                                             "job_id", "drawing_id", "primary", "intent")}
        if fields.get("intent") and fields["intent"] not in NOTE_INTENTS:
            raise StudioError(f"intent is one of {', '.join(NOTE_INTENTS)}")
        note = model.new_note(shot_id, text, author=by, **fields)
        self.store.put("notes", note)
        where = f" at frame {note['frame']}" if note.get("frame") is not None else ""
        self.bus.publish("note.added", f"{note['verdict'].title()} note{where}: {text}", by, note_id=note["id"],
                         shot_id=shot_id)
        return note

    def update_note(self, note_id: str, changes: dict, by: str = "user") -> dict:
        with self.lock:
            note = self._get("notes", note_id)
            for k, v in changes.items():
                if k not in ("text", "status", "verdict", "frame", "frame_end", "x", "y", "layer_id"):
                    raise StudioError(f"cannot change {k}")
                note[k] = v
            self.store.put("notes", note)
        self.bus.publish("note.updated", f"Note {'resolved' if note['status'] == 'resolved' else 'updated'}: "
                         f"{note['text'][:80]}", by, note_id=note_id, shot_id=note["shot_id"])
        return note

    def reply_note(self, note_id: str, text: str, by: str = "user", resolve: bool = False) -> dict:
        with self.lock:
            note = self._get("notes", note_id)
            note["replies"].append({"by": by, "text": text, "ts": now()})
            if resolve:
                note["status"] = "resolved"
            self.store.put("notes", note)
        self.bus.publish("note.replied", f"Reply: {text[:100]}", by, note_id=note_id, shot_id=note["shot_id"])
        return note

    # Overview ---------------------------------------------------------------------------------------
    def overview(self) -> dict:
        counts = self.store.count_by("jobs", "status")
        return {
            "settings": self.settings(),
            "audio": self.audio_status(),
            "projects": [{"id": p["id"], "name": p["name"], "shots": p["shots"], **self.script_digest(p["id"])}
                         for p in self.list_projects()],
            "library": {k: len(self.store.list("assets", kind=k)) for k in model.KINDS},
            "jobs": counts,
            "throughput": self.throughput_line(grace=120.0, background=True),   # drawings approved, first-time rate, accepted seconds (GET /api/metrics has the numbers)
            "previs": self.previs_overview(),
            "open_notes": len(self.store.list("notes", status="open")),
            "agents": self.list_agents(),
            "event_seq": self.bus.seq,
        }

    def shot_summary(self, shot_id: str) -> dict:
        """A compact description for agents: what exists, what is drawn, what is missing."""
        shot = self.shot(shot_id)
        drawings = self.drawings(shot_id)
        layers = []
        for l in shot["layers"]:
            ds = [d for d in drawings if d["layer_id"] == l["id"]]
            layers.append({"id": l["id"], "name": l["name"], "kind": l["kind"], "step": l.get("step"),
                           "cast_id": l.get("cast_id"), **({"part": l["part"]} if l.get("part") else {}),
                           "has_image": bool(l.get("blob")),
                           "keyed_props": sorted(k for k, v in l["transform"]["keys"].items() if v),
                           "drawings": {d["frame"]: d["status"] for d in ds},
                           **({"title": titles.describe(l)} if l.get("title") else {})})
        return {
            "id": shot["id"], "name": shot["name"], "action": shot["action"], "fps": shot["fps"],
            "duration": shot["duration"], "seconds": round(shot["duration"] / shot["fps"], 2),
            "environment_id": shot.get("environment_id"),
            "cast": [{"id": c["id"], "name": c["name"], "asset_id": c["asset_id"], "layer_id": c["layer_id"],
                      "pose_keys": [k["f"] for k in c["keys"]], **({"blinks": c["blinks"]} if c.get("blinks") else {})}
                     for c in shot["cast"]],
            "layers": layers,
            "camera3d_keys": [k["f"] for k in shot["camera3d"]["keys"]],
            "camera_keys": [k["f"] for k in shot["camera"]["keys"]],
            "objects": [{"id": o["id"], "name": o["name"], "shape": o["shape"],
                         **({"moves": self._moving_words(shot, o)} if rig.is_animated(o) else {})} for o in shot["objects"]],
            "audio": self.audio_summary(shot),
            "previs_state": self.previs_state(shot_id),
            "open_notes": len([n for n in self.list_notes(shot_id) if n["status"] == "open"]),
            **({"plan": shot["plan"]} if shot.get("plan") else {}),
        }
