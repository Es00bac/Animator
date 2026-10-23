"""The previs approval gate in the studio service (docs/design.md "Previs"): who may approve a shot's staged, animated 3D animatic,
how an approval is stored and recognised, and which jobs it holds back.

The record is `previs = {approved_at, by, signature, parts}` on the shot, or, for a shot linked to a scene, on the scene, where
it carries one fingerprint per shot of the edit: `{approved_at, by, signature, shots: {shot_id: {signature, parts}}}`. The person's
approval of a scene covers every cut as it stands then; a later change to one camera only un-approves the cut that camera films,
and a cut added afterwards has no approval yet. A fingerprint is previs.fingerprint(shot document, scene document).

Working out a fingerprint of a heavy shot takes tens of milliseconds (an episode scene's cast: a second), and every job made, every
pass of the engine and every refresh of the interface asks where a shot stands, so the answer (`_previs_summary`) is kept per
(shot, scene) under the revisions of their documents (Store.rev): it is worked out again exactly when one of the two was written,
never from a clock. The digests all cuts of a scene share (previs.scene_parts) are kept under the scene's revision alone.
"""

import time

from . import previs, scenes
from .errors import Forbidden, NotFound, StudioError
from .store import now

CACHE_LIMIT = 2000   # answers kept; the whole cache is dropped when it grows past this (a studio has a few hundred shots)


class PrevisMixin:
    # Reading ---------------------------------------------------------------------------------------------------------
    def previs_required(self) -> bool:
        """Whether drawings wait for the person's approval of the previs (setting `require_previs`, on by default)."""
        return bool(self.settings().get("require_previs", True))

    def _previs_summary(self, shot_id: str) -> dict | None:
        """Where a shot stands against the person's approval, or None when there is no such shot:
        {status: none | approved | changed, changed: [parts], fp: {signature, parts}, approved_at, by, scene_id, scene_name, cuts,
        new_cut}. Kept under the revisions of the shot and of its scene, read BEFORE the documents (Store.rev), so a write in
        between can only make an answer newer than its key. Nothing in it is shared with a document."""
        links, kept = self.__dict__.setdefault("_previs_links", {}), self.__dict__.setdefault("_previs_kept", {})
        store, rev = self.store, self.store.rev("shots", shot_id)
        scene_id = links.get((shot_id, rev))
        if scene_id is None:   # this revision of the shot has not been seen: which scene (if any) is it linked to?
            doc = store.get("shots", shot_id)
            if doc is None:
                return None
            scene_id = (doc.get("scene") or {}).get("id") or ""
            if len(links) > CACHE_LIMIT:
                links.clear()
            links[(shot_id, rev)] = scene_id
        key = (shot_id, rev, scene_id, store.rev("scenes", scene_id) if scene_id else 0)
        got = kept.get(key)
        if got is None:
            got = self._previs_work_out(shot_id, key[3])
            if got is None:
                return None
            if len(kept) > CACHE_LIMIT:
                kept.clear()
            kept[key] = got
        return got

    def _previs_work_out(self, shot_id: str, scene_rev: int = 0) -> dict | None:
        """The answer for one shot. The digests its scene's cuts share are kept under the scene's revision (read before
        the scene, like the key of the answer): a write to one cut, or to its layers, hashes only that cut again."""
        doc = self.store.get("shots", shot_id)
        if doc is None:
            return None
        ln = scenes.link(doc)
        scene = self.store.get("scenes", ln["id"]) if ln else None
        shared = None
        if scene:
            common = self.__dict__.setdefault("_previs_scene_parts", {})
            shared = common.get((scene["id"], scene_rev))
            if shared is None:
                shared = previs.scene_parts(scene)
                if len(common) > CACHE_LIMIT:
                    common.clear()
                common[(scene["id"], scene_rev)] = shared
        fp = previs.fingerprint(doc, scene, shared)
        if scene:
            record = scene.get("previs")
            entry = ((record or {}).get("shots") or {}).get(shot_id)
        else:
            record = entry = doc.get("previs")
        if not entry:
            status, diff = "none", []
        elif entry.get("signature") == fp["signature"]:
            status, diff = "approved", []
        else:
            status, diff = "changed", previs.changed(entry.get("parts"), fp["parts"])
        return {"status": status, "changed": diff, "fp": fp,
                "approved_at": (record or {}).get("approved_at") if entry else None, "by": (record or {}).get("by") if entry else None,
                "scene_id": scene["id"] if scene else None, "scene_name": scene["name"] if scene else None,
                "cuts": len(scene.get("cuts") or []) if scene else 0, "new_cut": bool(scene and record and not entry)}

    def previs_state(self, shot_id: str, doc: dict | None = None, required: bool | None = None) -> dict:
        """What the person has decided about a shot's previs, for the interface and the director:
        required (the setting), status (none | approved | changed), ok (drawings of the shot may start), approved_at / by,
        changed (parts: poses, set, lights, cameras, frames), signature (of the staging now), scope (shot | scene, with scene_id
        and cuts), new_cut, held (drawings waiting for it) and text (the same in plain words). `doc` is accepted and not needed."""
        sm = self._previs_summary(shot_id)
        if sm is None:
            raise NotFound(f"no shot with id {shot_id}")
        required = self.previs_required() if required is None else required
        ok = (not required) or sm["status"] == "approved"
        out = {"required": required, "status": sm["status"], "ok": ok, "signature": sm["fp"]["signature"],
               "approved_at": sm["approved_at"], "by": sm["by"], "changed": list(sm["changed"]),
               "scope": "scene" if sm["scene_id"] else "shot", "scene_id": sm["scene_id"], "cuts": sm["cuts"], "new_cut": sm["new_cut"]}
        out["held"] = 0 if ok else sum(1 for j in self.store.list("jobs", shot_id=shot_id, status="waiting")
                                       if j["type"] in previs.GATED)
        out["text"] = self._previs_text(out, sm["scene_name"])
        return out

    @staticmethod
    def _previs_text(st: dict, scene_name: str | None) -> str:
        """The state in plain words (what the director relays and the interface can show as it is)."""
        what = f"the scene “{scene_name}”" if scene_name else "this shot"
        if not st["required"]:
            return "Previs approval is switched off in Settings, so drawings of this shot start as soon as they are ready."
        if st["status"] == "approved":
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(st["approved_at"])) if st["approved_at"] else "earlier"
            return f"The person approved the previs of {what} on {when}. Drawings of this shot may start."
        n = st["held"]
        hold = f" {n} drawing{'s wait' if n != 1 else ' waits'} for it." if n else ""
        if st["status"] == "changed":
            return (f"The staging changed since the person approved the previs ({previs.words(st['changed'])}). Drawings already "
                    "queued or running carry on; new ones wait until the person watches the animatic again and approves it."
                    + hold)
        if st["new_cut"]:
            return ("This cut was added after the previs of its scene was approved, so it needs the person's approval too: no "
                    "drawing of it starts until they watch it and approve it." + hold)
        return (f"The previs of {what} (its staged, animated 3D animatic) has not been approved, so no drawing of it will start; "
                "reference sheets and sound are not held. Finish staging and animating it, then ask the person to press Play and "
                "Approve on the shot's previs banner." + hold)

    # The gate ----------------------------------------------------------------------------------------------------------
    def previs_gate(self):
        """A function job -> bool for one pass over many jobs (the engine's tick, the frame states): whether the previs lets this
        job go on. Drawings of a shot (previs.GATED) need the shot's previs approved and current while the setting is on;
        everything else (reference sheets, sound) always may. Each shot is looked at once per pass."""
        required = self.previs_required()
        memo = {}

        def allows(job: dict) -> bool:
            sid = job.get("shot_id")
            if not required or not sid or job.get("type") not in previs.GATED:
                return True
            if sid not in memo:
                sm = self._previs_summary(sid)
                memo[sid] = True if sm is None else sm["status"] == "approved"   # a deleted shot fails on its own
            return memo[sid]

        return allows

    def previs_allows(self, job: dict) -> bool:
        return self.previs_gate()(job)

    def previs_hold_text(self, job: dict) -> str:
        """Why a held job waits, in one sentence that reads the same to the person (the job's history, "What the model sees") and to
        the director."""
        sm = self._previs_summary(job.get("shot_id") or "")
        if sm is None:
            return ""
        if sm["status"] == "changed":
            return (f"The staging changed since the previs was approved ({previs.words(sm['changed'])}), so nothing new is drawn "
                    "until the animatic has been watched and approved again")
        return ("The previs of this shot (its 3D animatic) has not been approved yet, so nothing is drawn for it until it has been "
                "watched and approved")

    def previs_overview(self) -> dict:
        """For the queue summary: {required, held: n, shots: {shot_id: n}}, the drawings waiting for a previs."""
        required = self.previs_required()
        held: dict = {}
        if required:
            gate = self.previs_gate()
            for j in self.store.list("jobs", status="waiting"):
                if j.get("shot_id") and j["type"] in previs.GATED and not gate(j):
                    held[j["shot_id"]] = held.get(j["shot_id"], 0) + 1
        return {"required": required, "held": sum(held.values()), "shots": held}

    # Deciding --------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _copy_fp(fp: dict) -> dict:
        """A fingerprint of its own (the kept answers are shared, and a document must not point into them)."""
        return {"signature": fp["signature"], "parts": dict(fp["parts"])}

    def _previs_cover(self, scene: dict, doc: dict) -> list:
        """The shot documents a scene's approval covers: the shots of its edit, and the one it is made from."""
        edit = scenes.match_shots(scenes.shots_of(self.store, scene["id"]), scene.get("cuts") or [])
        docs = {sh["id"]: sh for sh in edit if sh}
        docs[doc["id"]] = doc
        return list(docs.values())

    def approve_previs(self, shot_id: str, by: str = "user", signature: str | None = None) -> dict:
        """The person has watched the shot's animatic and approves its staging. Only the person may. `signature` is the staging
        the person was shown (previs_state): when the staging has changed since, nothing is approved. For a shot in a scene the
        approval covers every cut of the scene as it stands now."""
        if by != "user":
            raise Forbidden("Only the person can approve a shot's previs: it is their decision that the staged animatic is right "
                            "before anything is drawn. Finish staging and animating the shot, tell them it is ready, and ask them "
                            "to watch it (Play) and press Approve on the shot's previs banner.")
        with self.lock:
            doc = self._get("shots", shot_id)
            sm = self._previs_summary(shot_id)
            if signature and signature != sm["fp"]["signature"]:
                raise StudioError("The staging changed after you last looked at it, so nothing was approved. Watch the animatic "
                                  "again, then approve it.")
            ts = now()
            scene = self.store.get("scenes", sm["scene_id"]) if sm["scene_id"] else None
            if scene:
                covered = self._previs_cover(scene, doc)
                prints = {sh["id"]: self._copy_fp(self._previs_summary(sh["id"])["fp"]) for sh in covered}
                scene["previs"] = {"approved_at": ts, "by": by, "signature": previs.digest(sorted(f["signature"] for f in prints.values())),
                                   "shots": prints}
                self.store.put("scenes", scene)
            else:
                covered = [doc]
                doc["previs"] = {"approved_at": ts, "by": by, **self._copy_fp(sm["fp"])}
                self.store.put("shots", doc)
        self._previs_announce(doc, scene, covered, by, "approved")
        return self.previs_state(shot_id)

    def revoke_previs(self, shot_id: str, by: str = "user") -> dict:
        """Take the approval back (for a shot in a scene: of every cut). Drawings already queued or running carry on; new ones
        wait. Only the person may."""
        if by != "user":
            raise Forbidden("Only the person can take back the approval of a shot's previs. Say what looks wrong in a note and "
                            "ask them.")
        with self.lock:
            doc = self._get("shots", shot_id)
            scene = self.store.get("scenes", (scenes.link(doc) or {}).get("id") or "")
            holder = scene if scene else doc
            if "previs" not in holder:   # nothing was approved: nothing to take back, and nothing to announce
                return self.previs_state(shot_id)
            covered = self._previs_cover(scene, doc) if scene else [doc]
            holder.pop("previs")
            self.store.put("scenes" if scene else "shots", holder)
        self._previs_announce(doc, scene, covered, by, "revoked")
        return self.previs_state(shot_id)

    def _previs_announce(self, doc: dict, scene: dict | None, covered: list, by: str, what: str):
        """Tell the interface and the director (the person's own decision is read at the start of their next turn)."""
        name = f"the scene “{scene['name']}” ({len(covered)} cut{'s' if len(covered) != 1 else ''})" if scene else f"“{doc['name']}”"
        if what == "approved":
            line = f"Previs approved: {name}"
            act = (f"Approved the previs of {name}: the staged, animated 3D animatic is right, so drawings of it may start now")
        else:
            line = f"Previs approval taken back: {name}"
            act = (f"Took back the approval of the previs of {name}: new drawings wait for it again (queued and running ones carry on)")
        data = {"previs": what, "project_id": doc.get("project_id"), **self._why_data(by)}
        if scene:
            self.bus.publish("scene.updated", line, by, scene_id=scene["id"], shot_id=doc["id"], **data)
        else:
            self.bus.publish("shot.updated", line, by, shot_id=doc["id"], **data)
        self._act(by, act, shot_id=doc["id"], project_id=doc.get("project_id"))
        if self.engine:
            self.engine.wake()
