"""Throughput in the studio service (docs/design.md "Throughput"): how fast requests for drawings turn into accepted animation, worked out
from the jobs' own histories and from what the shots show now.

  drawings   asked for (jobs made), approved, rejected in the window; how many of those asked were a second try (`redraws`) and how many
             were made again because what they were made from changed (`redone_for_changes`, outdated drawings: not a failure); the share of
             drawings approved the first time they were looked at; redraws for each drawing approved
  time       the middle (median) of the machine time of a drawing (the image worker running it until it is ready for review) and of its
             wait for review (ready until someone decided; automatic approvals wait for nobody and are left out)
  screen     accepted screen-seconds: the frames of every cel layer of every shot that are covered by approved drawings now (drawn, or held
             by a drawing the rig still fits; not the stale ones), over the shot's frame rate. A frame counts once for each character on it.
             `per_hour` is what the drawings approved in the window cover, over the hours of the window.

Only the drawings of characters (key and in-between jobs) are counted; reference sheets, backgrounds, set pieces and sound have their own
cost and their own review. The window starts at `since` (a time; None is the whole history) and ends now. A job is "in the window" by when
things happened to it: asked when it was made, decided when it was approved or rejected.
"""

import statistics
import threading
import time

from .errors import NotFound

DRAWING_TYPES = ("key", "inbetween")
FIELDS = ["id", "type", "status", "previous", "created", "shot_id", "drawing_id", "request.flag", "review.ts", "review.by", "events"]
DAY = 86400.0


def _stamps(events) -> tuple:
    """(when the image worker started the drawing that was handed in, when it was ready for review) from a job's events: the last start before
    the first "ready for review"; either may be None."""
    run = None
    for e in events or []:
        if e.get("status") == "running":
            run = e.get("ts")
        elif e.get("status") == "review":
            return run, e.get("ts")
    return run, None


def _decided(row) -> float | None:
    """When a job was approved or rejected: the review's time, else the last such event."""
    if row.get("review.ts"):
        return float(row["review.ts"])
    for e in reversed(row.get("events") or []):
        if e.get("status") in ("approved", "rejected"):
            return float(e["ts"])
    return None


def _median(values):
    return round(statistics.median(values), 1) if values else None


def _seconds_text(s) -> str:
    if s is None:
        return ""
    if s < 90:
        return f"{round(s)} s"
    if s < 5400:
        return f"{s / 60:.1f} min".replace(".0 min", " min")
    return f"{s / 3600:.1f} h".replace(".0 h", " h")


def _window_label(seconds: float) -> str:
    h = seconds / 3600.0
    return f"Last {round(h * 60)} minutes" if h < 1.5 else f"Last {round(h)} hours" if h < 48 else f"Last {round(h / 24)} days"


def line_of(m: dict, label: str) -> str:
    """The numbers in one sentence for the studio overview: "Last 24 hours: 12 of 18 drawings approved (83% right the first time) ..."."""
    d, t, s = m["drawings"], m["time"], m["screen"]
    parts = []
    if d["asked"] or d["approved"] or d["rejected"]:
        approved = f"{d['approved']} drawing{'s' if d['approved'] != 1 else ''} approved"
        parts.append(f"{approved} of {d['asked']} asked for" if d["asked"] else approved)
        rate = d["first_pass"]["rate"]
        if rate is not None:
            parts.append(f"{round(rate * 100)}% right the first time")
        if d["rejected"]:
            parts.append(f"{d['rejected']} rejected")
    else:
        parts.append("no drawings were asked for")
    body = ", ".join(parts)
    out = f"{label}: {body}."
    if s["accepted_seconds"]:
        out += f" {s['accepted_seconds']:.1f} s of animation accepted in all"
        out += f", {s['per_hour']:.1f} s for each hour of the window." if s["per_hour"] else "."
    if t["machine_s"]["median"] is not None or t["review_wait_s"]["median"] is not None:
        bits = []
        if t["machine_s"]["median"] is not None:
            bits.append(f"a drawing takes {_seconds_text(t['machine_s']['median'])} to draw")
        if t["review_wait_s"]["median"] is not None:
            bits.append(f"waits {_seconds_text(t['review_wait_s']['median'])} for review")
        out += " Typically " + " and ".join(bits) + "."
    return out


class MetricsMixin:
    def _scope(self, project_id: str | None):
        """The shot ids of a project (None: no limit), or NotFound."""
        if project_id is None:
            return None
        return set(self.project(project_id).get("shots") or [])

    def metrics(self, project_id: str | None = None, since: float | None = None, now: float | None = None) -> dict:
        """Throughput of the studio (or of one project) since a time (None: its whole history): see the module's description.
        {project_id, since, until, hours, drawings: {asked, approved, rejected, redraws, redone_for_changes, redraws_per_approved, first_pass:
        {decided, approved, rate}, by_class: {key|inbetween: {asked, approved, rejected}}}, time: {machine_s: {median, n}, review_wait_s:
        {median, n}}, screen: {accepted_seconds, accepted_frames, in_window_seconds, per_hour}, waiting: {review, longest_s}, line}. Rates and
        medians are None where there is nothing to work them out from. Kept under the number of changes to jobs, drawings and shots (a
        pass over a long history costs a moment); asked for with an explicit `now` (tests) it is worked out afresh."""
        store = self.store
        explicit = now is not None
        now = float(now) if explicit else time.time()
        key = (project_id, since, int(now // 30), store.coll_rev("jobs"), store.coll_rev("drawings"), store.coll_rev("shots"), store.coll_rev("scenes"))
        kept = self.__dict__.setdefault("_metrics_kept", {})
        if not explicit and key in kept:
            return kept[key]
        shots = self._scope(project_id)
        rows = [r for r in store.rows("jobs", FIELDS, since=since, type=DRAWING_TYPES) if shots is None or r["shot_id"] in shots]
        floor = since if since is not None else 0.0
        first_seen = min((r["created"] for r in rows if r.get("created")), default=now - 3600)
        start = since if since is not None else first_seen
        hours = max(60.0, now - start) / 3600.0

        by_class = {t: {"asked": 0, "approved": 0, "rejected": 0} for t in DRAWING_TYPES}
        redraws = changed = first_decided = first_approved = 0
        machine, wait = [], []
        approved_in = {}      # approved job id -> when, for the drawings the window approved
        for r in rows:
            cls = by_class[r["type"]]
            if (r.get("created") or 0) >= floor:
                cls["asked"] += 1
                if r.get("previous"):
                    if r.get("request.flag") == "outdated":
                        changed += 1
                    else:
                        redraws += 1
            run, ready = _stamps(r.get("events"))
            if ready is not None and ready >= floor and run is not None:
                machine.append(ready - run)
            decided = _decided(r) if r["status"] in ("approved", "rejected") else None
            if decided is None or decided < floor:
                continue
            cls[r["status"]] += 1
            if r["status"] == "approved":
                approved_in[r["id"]] = decided
            if not r.get("previous"):
                first_decided += 1
                first_approved += r["status"] == "approved"
            if ready is not None and r.get("review.by") != "auto":
                wait.append(max(0.0, decided - ready))
        asked = sum(c["asked"] for c in by_class.values())
        approved = sum(c["approved"] for c in by_class.values())
        rejected = sum(c["rejected"] for c in by_class.values())
        screen = self._screen_seconds(shots, approved_in, since is None)

        waiting = store.rows("jobs", ["id", "shot_id", "updated", "events"], status="review", type=DRAWING_TYPES)
        ages = [now - (_stamps(r.get("events"))[1] or r["updated"]) for r in waiting if shots is None or r["shot_id"] in shots]
        out = {
            "project_id": project_id, "since": since, "until": now, "hours": round(hours, 2),
            "drawings": {"asked": asked, "approved": approved, "rejected": rejected, "redraws": redraws, "redone_for_changes": changed,
                         "redraws_per_approved": round(redraws / approved, 2) if approved else None,
                         "first_pass": {"decided": first_decided, "approved": first_approved,
                                        "rate": round(first_approved / first_decided, 3) if first_decided else None},
                         "by_class": by_class},
            "time": {"machine_s": {"median": _median(machine), "n": len(machine)}, "review_wait_s": {"median": _median(wait), "n": len(wait)}},
            "screen": {**screen, "per_hour": round(screen["in_window_seconds"] / hours, 2)},
            "waiting": {"review": len(ages), "longest_s": round(max(ages), 1) if ages else None},
        }
        out["line"] = line_of(out, "All time" if since is None else _window_label(now - since))
        if not explicit:
            if len(kept) > 64:
                kept.clear()
            kept[key] = out
        return out

    def _screen_seconds(self, shots, approved_in: dict, everything: bool) -> dict:
        """{accepted_seconds, accepted_frames, in_window_seconds}: the frames of the cel layers covered by approved drawings now, over
        each shot's frame rate, and those of them covered by a drawing that was approved in the window (`approved_in`: its jobs;
        `everything`: no window, so all of them)."""
        by_shot = {}
        for d in self.store.rows("drawings", ["id", "shot_id", "layer_id", "frame", "blob", "approved_job"]):
            if d.get("blob") and (shots is None or d["shot_id"] in shots) and self.store.has_blob(d["blob"]):
                by_shot.setdefault(d["shot_id"], {}).setdefault(d["layer_id"], {})[int(d["frame"])] = d.get("approved_job")
        total = in_window = 0.0
        frames_total = 0
        for shot_id, layers in by_shot.items():
            try:
                key = self._shot_key(shot_id)
            except NotFound:
                continue   # (drawings of a deleted shot)
            kept = self._kept(key)
            lay = self._layout(key, kept)
            for lid, made in layers.items():
                if (lay["layers"].get(lid) or {}).get("kind") != "cel":
                    continue
                frames = sorted(made)
                kinds, shown = self._frame_kinds(key, kept, lid, frames)
                for kind, s in zip(kinds, shown):
                    if kind in ("drawn", "held"):
                        frames_total += 1
                        total += 1.0 / lay["fps"]
                        if everything or made.get(s) in approved_in:
                            in_window += 1.0 / lay["fps"]
        return {"accepted_seconds": round(total, 2), "accepted_frames": frames_total, "in_window_seconds": round(in_window, 2)}

    def throughput_line(self, hours: float = 24.0, grace: float = 5.0, background: bool = False) -> str:
        """One sentence of throughput over the last `hours` for the studio overview (`metrics` of the studio, kept for `grace` seconds so
        that the overview, which the interface asks for after nearly every event, does not work it out each time). background: once
        there is a line, an old one is answered at once and the new one worked out on a thread of its own (a big studio's numbers take
        seconds, and every agent and the interface ask for the overview all the time)."""
        kept = self.__dict__.setdefault("_throughput_line", [0.0, "", False])   # [when, line, being worked out]
        now = time.time()
        if now - kept[0] < grace or kept[2]:
            return kept[1]

        def work():
            try:
                line = self.metrics(since=now // 60 * 60 - hours * 3600)["line"]   # (a window that starts on the minute can be kept)
            except Exception as e:  # noqa: BLE001 - a line of numbers must never take the studio's overview down with it
                self.bus.publish("engine.error", f"The throughput numbers could not be worked out: {e}", "studio")
                line = ""
            kept[:] = [now, line, False]

        if background and kept[0]:
            kept[2] = True
            threading.Thread(target=work, name="throughput", daemon=True).start()
        else:
            work()
        return kept[1]
