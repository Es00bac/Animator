"""Outdated drawings in the studio service (docs/design.md "Outdated drawings"): which approved drawings were made from something that
has since changed, what each frame of a cel layer shows, and the redraw of what is out of date.

A drawing's `made_from` (animator/outdated.py; recorded by `Studio.freeze`, copied to the drawing when it is approved) is compared with
the shot, the drawings and the library as they are now, every time it is asked: nothing is stored about the answer and nothing is
redrawn until the person asks (`redraw_outdated`). What takes time is kept under the revisions of the documents it was worked out
from (Store.rev), read BEFORE the documents, so that a write in between can only make a kept answer newer than its key: the signatures
of a shot's poses and cameras and what each frame of a layer shows (the stale check projects the rig twice per frame, about three
milliseconds) under the shot and its scene, and a library item's approved views under the item.
"""

import threading
from collections import OrderedDict

from . import compose, outdated as od, timing
from .errors import NotFound

CACHE_LIMIT = 2000   # kept answers; all are dropped when there are more (a studio has a few hundred shots)
ACTIVE = ("waiting", "queued", "running", "review")   # a job in one of these is not finished
_recent_lock = threading.Lock()


class OutdatedMixin:
    # Kept answers -----------------------------------------------------------------------------------------------------------
    def _shot_key(self, shot_id: str) -> tuple:
        """(shot, its revision, its scene, the scene's revision): what a kept answer about a shot is stored under. The revisions are read
        before anything is read from the documents."""
        store = self.store
        rev = store.rev("shots", shot_id)
        link = store.peek("shots", shot_id, "scene")
        if link is None:
            raise NotFound(f"no shot with id {shot_id}")
        sid = (link[0] or {}).get("id") or ""
        return shot_id, rev, sid, store.rev("scenes", sid) if sid else 0

    def _kept(self, key: tuple) -> dict:
        """The answers kept for a shot as it is now: signatures of poses and cameras, the layers and cast, what each frame shows. One set
        for each shot, the one for the revisions in `key`: another revision (the shot was written) starts a new one."""
        kept = self.__dict__.setdefault("_staging_kept", {})
        hit = kept.get(key[0])
        if hit is None or hit[0] != key:
            if len(kept) > CACHE_LIMIT:
                kept.clear()
            hit = kept[key[0]] = (key, {"pose": {}, "body": {}, "camera": {}, "kinds": {}, "map": None})
        return hit[1]

    def _staged(self, key: tuple) -> dict:
        """The shot as the studio works on it (a linked shot with its scene's action in shot frames), for a key. A few are kept, because
        a linked shot is resolved by copying and the answers for one key are worked out one after the other."""
        with _recent_lock:
            recent = self.__dict__.setdefault("_staged_recent", OrderedDict())
            shot = recent.get(key)
            if shot is not None:
                recent.move_to_end(key)
                return shot
        shot = self.shot(key[0])
        with _recent_lock:
            recent[key] = shot
            while len(recent) > 4:
                recent.popitem(last=False)
        return shot

    def _layout(self, key: tuple, kept: dict) -> dict:
        """{cast: {id: {name, asset_id}}, layers: {id: {name, cast_id, kind}}, duration, fps}: the small facts about a shot that the
        answers need, so that they do not need the shot."""
        if kept["map"] is None:
            shot = self._staged(key)
            kept["map"] = {
                "cast": {c["id"]: {"name": c.get("name") or "the character", "asset_id": c.get("asset_id")} for c in shot.get("cast") or []},
                "layers": {l["id"]: {"name": l.get("name"), "cast_id": l.get("cast_id"), "kind": l.get("kind"), "part": l.get("part")}
                           for l in shot.get("layers") or []},
                "duration": int(shot.get("duration") or 0), "fps": float(shot.get("fps") or 24)}
        return kept["map"]

    def _signature(self, key: tuple, kept: dict, what: str, member_id: str | None, f=None) -> str:
        """The signature (animator/outdated.py) of a cast member's pose at frame f, of its body, or of the camera at frame f."""
        slot = (member_id, f) if what == "pose" else f if what == "camera" else member_id
        cache = kept[what]
        got = cache.get(slot)
        if got is None:
            shot = self._staged(key)
            if what == "camera":
                got = od.camera_signature(shot, f)
            else:
                member = next((c for c in shot.get("cast") or [] if c["id"] == member_id), None)
                got = "" if member is None else od.pose_signature(member, f) if what == "pose" else od.body_signature(member)
            cache[slot] = got
        return got

    def _frame_kinds(self, key: tuple, kept: dict, layer_id: str, frames: list) -> tuple:
        """(kinds, shown): what a cel layer shows at each frame of the shot, from its approved drawings alone (pending jobs are not
        looked at), and the frame of the drawing it shows (None for nothing). kinds: "drawn" (a drawing made for this frame), "held"
        (an earlier drawing still fits the rig), "stale" (one is held but the rig has moved away from it) or "empty". Kept under the
        shot's revisions and the frames that have drawings (the last set of frames asked for, for each layer: every approval is another)."""
        frames = tuple(frames)
        hit = kept["kinds"].get(layer_id)
        got = hit[1] if hit and hit[0] == frames else None
        if got is None:
            shot = self._staged(key)
            layer = next(l for l in shot["layers"] if l["id"] == layer_id)
            have, cache, kinds, shown = set(frames), {}, [], []
            for f in range(int(shot.get("duration") or 0)):
                s = f if f in have else timing.exposure(frames, f, layer.get("cycle"))
                shown.append(s)
                if f in have:
                    kinds.append("drawn")
                elif s is None:
                    kinds.append("empty")
                elif layer.get("cast_id") and compose._stale(shot, layer, s, f, cache):
                    kinds.append("stale")
                else:
                    kinds.append("held")
            got = (kinds, shown)
            kept["kinds"][layer_id] = (frames, got)
        return got

    def _asset_views(self, asset_id: str):
        """{name, views: {view: approved blob or None}} of a library item, or None when it is gone. Kept under the item's revision."""
        kept = self.__dict__.setdefault("_asset_views_kept", {})
        rev = self.store.rev("assets", asset_id)
        hit = kept.get(asset_id)
        if hit and hit[0] == rev:
            return hit[1]
        doc = self.store.get("assets", asset_id)
        info = None if doc is None else {"name": doc.get("name") or "the character",
                                         "views": {v: ((x or {}).get("approved") or {}).get("blob") for v, x in (doc.get("views") or {}).items()}}
        if len(kept) > CACHE_LIMIT:
            kept.clear()
        kept[asset_id] = (rev, info)
        return info

    # What a drawing is made from (written at freeze) ---------------------------------------------------------------------------
    def _made_from(self, shot: dict, member: dict, subject: dict, f, ends, used) -> dict:
        """The record `Studio.freeze` puts in `frozen.made_from` for a key or an in-between. ends: [(frame, drawing)] it is drawn between;
        used: [(view, blob)] of the subject's reference views, of which only those the model is really given are kept."""
        return od.made_from(shot, member, f, [(x, d) for x, d in ends if d and d.get("blob")],
                            [(subject["id"], v, b) for v, b in used if b])

    # Reading ----------------------------------------------------------------------------------------------------------------
    def outdated(self, shot_id: str, docs: list | None = None) -> dict:
        """The approved drawings of a shot that were made from something that has since changed: {layer_id: {frame: {drawing, job, origin,
        level, why: [kinds], reasons: [{kind, text}], text}}}. A drawing is out of date when the pose, body or camera at its frame is no
        longer the one it was drawn for, when a drawing it was drawn between has been redrawn or replaced, or when a reference view of
        the character it was given has been replaced (or the character recast). Drawings approved before this was recorded have no
        `made_from` and are never in it; neither is a drawing nothing has changed under. Worked out each time it is asked, from kept
        signatures; nothing is redrawn. docs: the shot's drawings, when the caller has read them already."""
        docs = self.store.list("drawings", shot_id=shot_id) if docs is None else docs
        candidates = [d for d in docs if d.get("blob") and d.get("made_from")]
        if not candidates:
            return {}
        key = self._shot_key(shot_id)
        kept = self._kept(key)
        lay = self._layout(key, kept)
        by_id = {d["id"]: d for d in docs}
        out = {}
        for d in candidates:
            mf = d["made_from"]
            layer = lay["layers"].get(d["layer_id"])
            member = lay["cast"].get((layer or {}).get("cast_id"))
            if not layer or not member:
                continue
            cid, name, f = layer["cast_id"], member["name"], int(d["frame"])
            reasons = []
            # (a record that does not say something is not compared on it)
            if mf.get("pose") not in (None, self._signature(key, kept, "pose", cid, f)):
                reasons.append(("pose", od.pose_text(f)))
            if mf.get("body") not in (None, self._signature(key, kept, "body", cid)):
                reasons.append(("body", od.body_text(name)))
            if mf.get("camera") not in (None, self._signature(key, kept, "camera", None, f)):
                reasons.append(("camera", od.camera_text(f)))
            for e in mf.get("ends") or []:
                cur = by_id.get(e.get("drawing"))
                if cur is None or not cur.get("blob"):
                    how = "replaced"   # cleared or drawn again from nothing: it is not the drawing this was drawn between
                elif (e.get("job") and cur.get("approved_job") != e["job"]) or (not e.get("job") and cur.get("blob") != e.get("blob")):
                    how = "redrawn"    # (a drawing registered to the rig again keeps its job: it is the same drawing)
                else:
                    continue
                reasons.append(("endpoint", od.endpoint_text(name, e.get("frame"), (cur or e).get("origin") == "key", how)))
            for v in mf.get("views") or []:
                info = self._asset_views(v.get("asset") or "")
                now = (info or {}).get("views", {}).get(v.get("view"))
                if now and now != v.get("blob"):
                    reasons.append(("design", od.design_text(info["name"], v.get("view"))))
            if mf.get("asset") and member.get("asset_id") and mf["asset"] != member["asset_id"]:
                was, now = self._asset_views(mf["asset"]), self._asset_views(member["asset_id"])
                reasons.append(("design", od.recast_text(name, (now or {}).get("name") or "another item", (was or {}).get("name") or "another item")))
            if reasons:
                kinds = list(dict.fromkeys(k for k, _t in reasons))
                out.setdefault(d["layer_id"], {})[f] = {
                    "drawing": d["id"], "job": self.drawn_by(d.get("approved_job")), "origin": d.get("origin"), "level": d.get("level") or 0,
                    "why": kinds, "reasons": [{"kind": k, "text": t} for k, t in reasons], "text": " ".join(t for _k, t in reasons)}
        return out

    @staticmethod
    def _outdated_groups(entries: dict) -> list:
        """The drawings of one layer that are out of date, grouped by reason: [{why, text, frames, job_ids}] (job_ids line up with frames:
        the job that made the drawing, which `job_redraw` takes)."""
        groups = {}
        for f in sorted(entries):
            for r in entries[f]["reasons"]:
                text = od.GROUP_TEXT.get(r["kind"]) or r["text"]
                g = groups.setdefault((r["kind"], text), {"why": r["kind"], "text": text, "frames": [], "job_ids": []})
                g["frames"].append(f)
                g["job_ids"].append(entries[f]["job"])
        return list(groups.values())

    def outdated_view(self, shot_id: str) -> dict:
        """The answer for the interface (GET /api/shots/{id}/outdated): {shot_id, count, layers: [{layer_id, name, count, frames, reasons,
        drawings: {frame: entry}}]}."""
        key = self._shot_key(shot_id)   # (a shot that is not there is an error, not an empty answer)
        names = self._layout(key, self._kept(key))["layers"]
        layers = [{"layer_id": lid, "name": (names.get(lid) or {}).get("name") or lid, "count": len(entries), "frames": sorted(entries),
                   "reasons": self._outdated_groups(entries), "drawings": {str(f): e for f, e in sorted(entries.items())}}
                  for lid, entries in self.outdated(shot_id).items()]
        return {"shot_id": shot_id, "count": sum(l["count"] for l in layers), "layers": layers}

    def qa_report(self, shot_id: str, pose_bound: float = 0.06, jump_bound: float = 0.05) -> dict:
        """Shot QA (animator/qa.py) with, for every cast layer, `outdated`: how many of its drawings were made from something that has
        since changed, their frames, and the reasons with the frames each applies to and the jobs that made them (for job_redraw)."""
        from . import qa

        shot = self.shot(shot_id)
        report = qa.report(self.store, shot, pose_bound, jump_bound)
        found = self.outdated(shot_id)
        for layer in shot.get("layers") or []:
            if layer.get("name") in report and layer.get("cast_id"):
                entries = found.get(layer["id"]) or {}
                report[layer["name"]]["outdated"] = ({"count": len(entries), "frames": sorted(entries), "reasons": self._outdated_groups(entries)}
                                                    if entries else {"count": 0})
        return report

    # Redrawing ---------------------------------------------------------------------------------------------------------------
    def _follow_redraw(self, old_id: str, new_id: str):
        """Another attempt of a job was asked for (the person rejected a redraw and asked again): what waits for the old attempt (an
        in-between drawn from a key being redrawn, `deps` with `after`) waits for the new one."""
        for j in self.store.list("jobs", status="waiting"):
            mine = [d for d in j.get("deps") or [] if d.get("after") == old_id]
            if mine:
                for d in mine:
                    d["after"] = new_id
                self.store.put("jobs", j)

    def redraw_outdated(self, shot_id: str, layer_id: str | None = None, frames=None, by: str = "user") -> dict:
        """Queue a new attempt of every drawing of a shot (of one layer, at `frames`) that is out of date, through `redraw`: the reason is
        the note, review applies, and the previs gate holds them like any other drawing. An in-between waits for the redraw of a drawing
        it is drawn between, so it is drawn from the new one. A drawing already being redrawn is left alone.
        Returns {queued: [{frame, layer_id, job_id, why}], skipped: [{frame, layer_id, text}], held, text}."""
        shot = self.shot(shot_id)
        if layer_id:
            self._layer(shot, layer_id)
        wanted = None if frames is None else {int(x) for x in frames}
        todo = [(lid, f, e) for lid, entries in self.outdated(shot_id).items() if not layer_id or lid == layer_id
                for f, e in entries.items() if wanted is None or f in wanted]
        jobs = self.store.list("jobs", shot_id=shot_id)
        by_job = {j["id"]: j for j in jobs}
        busy = {j["drawing_id"]: j for j in jobs if j.get("drawing_id") and j["type"] in ("key", "inbetween") and j["status"] in ACTIVE}
        queued, skipped = [], []
        # The drawings an in-between is drawn between now (the frames its job was asked for), by the drawing that is asked for again.
        ends = {}
        for lid, f, e in todo:
            old, req = by_job.get(e["job"]), (by_job.get(e["job"]) or {}).get("request") or {}
            if old and old["type"] == "inbetween" and "start" in req and "end" in req:
                ends[e["drawing"]] = [(int(req[k]), self._drawing_at(shot_id, lid, int(req[k]))) for k in ("start", "end")]
        # A drawing is asked after the drawings it is drawn between that are asked for too, so it can wait for their new versions.
        asked = {e["drawing"] for _l, _f, e in todo}
        order, left = [], list(todo)
        while left:
            ready = [t for t in left if not any(d and d["id"] in asked for _x, d in ends.get(t[2]["drawing"], []))] or left[:1]
            for t in sorted(ready, key=lambda t: (t[0], 0 if t[2]["origin"] == "key" else 1, t[2]["level"], t[1])):
                order.append(t)
                asked.discard(t[2]["drawing"])
            left = [t for t in left if t not in ready]
        for lid, f, e in order:
            old = by_job.get(e["job"])
            if e["drawing"] in busy:
                skipped.append({"frame": f, "layer_id": lid, "text": "already being redrawn"})
                continue
            if not old or old["type"] not in ("key", "inbetween"):
                skipped.append({"frame": f, "layer_id": lid, "text": "the job that drew it is gone"})
                continue
            deps = None
            if e["drawing"] in ends:
                gone = [x for x, d in ends[e["drawing"]] if not d or not d.get("blob")]
                if gone:
                    skipped.append({"frame": f, "layer_id": lid, "text": f"the drawing at frame {gone[0]} it is drawn from is gone: draw that one first"})
                    continue
                deps = [{"drawing": d["id"], **({"after": busy[d["id"]]["id"]} if d["id"] in busy else {})} for _x, d in ends[e["drawing"]]]
            job = self.redraw(old["id"], od.redraw_note([r["text"] for r in e["reasons"]]), by, deps=deps, flag=od.REDRAW_FLAG)
            busy[e["drawing"]] = job
            queued.append({"frame": f, "layer_id": lid, "job_id": job["id"], "why": e["why"]})
        gate = self.previs_gate()
        held = sum(1 for q in queued if not gate(self.store.get("jobs", q["job_id"])))
        if queued:
            self.bus.publish("drawings.outdated", f"Redrawing {len(queued)} outdated drawing{'s' if len(queued) != 1 else ''} of “{shot['name']}”", by,
                             shot_id=shot_id, frames=sorted(q["frame"] for q in queued))
            self._act(by, f"Asked for {len(queued)} outdated drawing{'s' if len(queued) != 1 else ''} of “{shot['name']}” to be redrawn, because "
                          "what they were made from changed", shot_id=shot_id, project_id=shot.get("project_id"))
        text = (f"Queued {len(queued)} redraw{'s' if len(queued) != 1 else ''} of outdated drawings" if queued else "Nothing outdated to redraw") + \
               (f"; {len(skipped)} left alone" if skipped else "") + (f"; {held} wait for the previs to be approved" if held else "") + "."
        return {"queued": queued, "skipped": skipped, "held": held, "text": text}
