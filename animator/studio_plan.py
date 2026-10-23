"""Shot plans in the studio service (animator/shotplan.py, docs/design.md "Shot plans"): the acceptance criteria of a shot, measured.
`Studio` inherits this; writing a plan is `Studio.update_shot` with `plan`.

Measuring takes no pixels and starts no model turn, but it is not free: a direction or framing check solves the rig at up to 240
frames, and the interface asks again after every change to the shot. So the answers of the checks that only read the shot
(shotplan.READS_THE_SHOT) are kept under the revisions of the shot and of its scene (`Store.rev`, read BEFORE the documents, so a
write in between can only make an answer newer than its key), and worked out again exactly when one of the two was written. The
coverage check reads what every frame shows (`Studio.frame_states`, seconds on a long shot, which the timeline's strip asks for after
every change as well): `frame_states` keeps its answer under the revisions of the shot, its scene and the settings and the counters of
the drawings, the jobs and the assets (`Store.coll_rev`), and the checklist reuses it while nothing it is made from has been written.
"""

from . import scenes, shotplan

CACHE_LIMIT = 400   # shots whose answers are kept; the whole cache is dropped when it grows past this


class PlanMixin:
    # What the frames show, kept for the checklist ---------------------------------------------------------------------
    def _frames_signature(self, shot_id: str) -> tuple:
        """What `Studio.frame_states` is made from, as revisions (`Store.rev`): the shot and its scene, the settings (the previs gate) and
        the collections of drawings, jobs and assets (a replaced view makes drawings outdated; any write to them counts: reading which of them are the shot's would cost what the answer
        costs). Taken BEFORE the documents are read, so an answer kept under it is never newer than its key."""
        store = self.store
        rev = store.rev("shots", shot_id)
        row = store.peek("shots", shot_id, "scene")
        scene_id = ((row[0] if row else None) or {}).get("id") or ""
        return (rev, store.rev("scenes", scene_id) if scene_id else 0, store.rev("settings", "studio"),
                store.coll_rev("drawings"), store.coll_rev("jobs"), store.coll_rev("assets"))   # (assets: a replaced view outdates drawings)

    def _keep_frames(self, shot_id: str, sig: tuple, states: dict):
        kept = self.__dict__.setdefault("_frames_kept", {})
        if len(kept) > CACHE_LIMIT:
            kept.clear()
        kept[shot_id] = (sig, states)

    def _frame_states_now(self, shot_id: str) -> dict:
        """`frame_states`, from the answer the timeline's strip just asked for when nothing it is made from has changed since (on a long
        shot it takes seconds, and the interface asks for both after every change)."""
        got = self.__dict__.get("_frames_kept", {}).get(shot_id)
        return got[1] if got and got[0] == self._frames_signature(shot_id) else self.frame_states(shot_id)

    def acceptance(self, shot_id: str) -> dict:
        """The shot's acceptance criteria as they stand now: {done, summary, counts, criteria: [{id, text, kind, status (pass | fail |
        unknown | open), why, at?, note?, by?, ts?}]}. A measured criterion is worked out from the rig and the shot; a judged one is
        what the person ticked."""
        rev = self.store.rev("shots", shot_id)
        doc = self._get("shots", shot_id)
        scene_id = (scenes.link(doc) or {}).get("id") or ""
        key = (shot_id, rev, scene_id, self.store.rev("scenes", scene_id) if scene_id else 0)
        shot = scenes.resolve(self.store, doc)
        kept = self.__dict__.setdefault("_plan_kept", {})
        if key not in kept:
            if len(kept) > CACHE_LIMIT:
                kept.clear()
            kept[key] = {}
        ctx = shotplan.Ctx(shot, self.store, self, states=lambda: self._frame_states_now(shot_id))
        ctx.memo = kept[key]
        return shotplan.evaluate(shot, ctx)
