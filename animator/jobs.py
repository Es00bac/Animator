"""Generation queue: promotes jobs whose dependencies are approved (and, for a drawing of a shot, whose previs the person has
approved: Studio.previs_gate), freezes their inputs, and runs them on a small pool of Codex image workers. Jobs of type "audio" (takes of a sound cue) go to a separate pool
of audio workers that call ElevenLabs (setting audio_workers) and never wait for, or hold up, the image queue."""

import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
import time
import traceback

from . import imaging
from .audio_worker import AudioWorker
from .codex_worker import CodexError, CodexImageWorker
from .elevenlabs import ElevenLabsError

AUDIO_SLOT = "audio-"  # worker slots of the audio pool: audio-1, audio-2, ...


# Codex errors worth retrying automatically (start-up and connection hiccups, not refusals or bad requests).
TRANSIENT = ("timed out", "timeout", "connection reset", "broken pipe", "temporarily unavailable", "rate limit",
             "connection closed", "stopped responding", "ssh ")


def slot_host(slot: str):
    """The machine a worker slot runs on: None for local slots ("codex-3"), else the host ("qinda-3")."""
    host = slot.rsplit("-", 1)[0]
    return None if host == "codex" else host


def available_memory_mb():
    """MemAvailable from /proc/meminfo in MB, or None where it cannot be read (not Linux)."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except OSError:
        return None
    return None


class JobEngine:
    def __init__(self, studio, worker_factory=None, audio_worker_factory=None):
        self.studio = studio
        self.store = studio.store
        self.bus = studio.bus
        self.worker_factory = worker_factory or self._codex_worker
        # (slot, cancel event) -> an object whose generate(frozen) makes one take; tests replace it
        self.audio_worker_factory = audio_worker_factory or (lambda slot, cancel: AudioWorker(self.studio.settings(), cancel))
        self.audio_retry_delay = 6.0  # seconds a take waits before an automatic retry (times the retry number)
        self.workers = {}      # slot name -> CodexImageWorker
        self.running = {}      # job id -> (slot, cancel event)
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._memory_note = False
        self.turns = {}        # slot -> turns its current worker has run
        self._remote_mem = {}  # host -> (checked at, MB available)
        studio.engine = self

    def _codex_worker(self, slot: str):
        s = self.studio.settings()
        host = slot_host(slot)
        if host:
            r = next((r for r in s.get("remote_workers") or [] if r.get("host") == host), {})
            return CodexImageWorker(r.get("codex_command") or "codex", s["codex_model"], s["codex_effort"], name=slot,
                                    host=host, ssh_command=s.get("ssh_command") or "ssh")
        return CodexImageWorker(s["codex_command"], s["codex_model"], s["codex_effort"], name=slot)

    def start(self):
        # Jobs interrupted by a restart go back to the queue.
        for job in self.store.list("jobs", status="running"):
            self.studio.set_job(job, "waiting", "studio", "Requeued after a restart")
        threading.Thread(target=self._loop, name="job-engine", daemon=True).start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        for w in list(self.workers.values()):
            w.close()

    def wake(self):
        self._wake.set()

    def memory(self):
        """Available memory in MB (a method so tests can replace it)."""
        return available_memory_mb()

    def _image_slots(self) -> set:
        """The Codex worker slots in use (the audio pool has its own)."""
        return {v[0] for v in self.running.values() if not v[0].startswith(AUDIO_SLOT)}

    def _recycle(self, slot: str):
        """Count a finished turn on a slot's worker; after worker_recycle_after turns, close it (its app-server's memory
        grows turn by turn) so the slot's next job starts a fresh one."""
        every = int(self.studio.settings().get("worker_recycle_after") or 0)
        with self._lock:
            self.turns[slot] = self.turns.get(slot, 0) + 1
            w = self.workers.pop(slot, None) if every and self.turns[slot] >= every else None
            if w:
                self.turns[slot] = 0
        if w:
            w.close()

    def _free_slot(self, limit: int, remotes: dict, floor: int):
        """A free worker slot: a local one while there is memory for it (one may always run), else one on a remote
        host that has room and memory; None when everything is busy."""
        busy = self._image_slots()
        local_busy = [b for b in busy if not slot_host(b)]
        if len(local_busy) < limit:
            free = self.memory() if floor else None
            if free is None or free >= floor or not local_busy:
                self._memory_note = False
                return next(f"codex-{i}" for i in range(1, limit + 2) if f"codex-{i}" not in busy)
            if not self._memory_note:
                self._memory_note = True
                self.bus.publish("engine.memory", f"Waiting for memory: {free} MB available, {floor} MB needed to "
                                 "start another Codex worker", "studio", available=free)
        for host, n in remotes.items():
            mine = [b for b in busy if slot_host(b) == host]
            if len(mine) >= n:
                continue
            free = self.remote_memory(host) if floor else None
            if free is not None and free < floor and mine:
                continue
            return next(f"{host}-{i}" for i in range(1, n + 2) if f"{host}-{i}" not in busy)
        return None

    def remote_memory(self, host: str):
        """Available memory (MB) on a remote worker host, checked over ssh at most every 20 seconds; None if unknown."""
        now = time.time()
        hit = self._remote_mem.get(host)
        if hit and now - hit[0] < 20:
            return hit[1]
        free = None
        try:
            ssh = (self.studio.settings().get("ssh_command") or "ssh").split()
            out = subprocess.run([*ssh, "-T", "-o", "BatchMode=yes", host, "awk '/MemAvailable/{print $2}' /proc/meminfo"],
                                 capture_output=True, text=True, timeout=15).stdout.strip()
            free = int(out) // 1024 if out.isdigit() else None
        except (OSError, subprocess.TimeoutExpired, ValueError):
            free = None
        self._remote_mem[host] = (now, free)
        return free

    def _trim_workers(self, limit: int, remotes: dict | None = None):
        """Close idle Codex workers in slots above the limits (after the person lowers image_workers or a remote
        host's count)."""
        remotes = remotes or {}
        busy = self._image_slots()

        def allowed(slot):
            host = slot_host(slot)
            n = int(slot.rsplit("-", 1)[-1])
            return n <= max(1, limit) if not host else n <= remotes.get(host, 0)

        with self._lock:
            extra = [slot for slot in self.workers if slot not in busy and not allowed(slot)]
            closing = [self.workers.pop(slot) for slot in extra]
        for w in closing:
            w.close()

    def cancel(self, job_id: str):
        entry = self.running.get(job_id)
        if entry:
            entry[1].set()

    def codex_status(self) -> dict:
        slot = "codex-1"
        with self._lock:
            w = self.workers.get(slot) or self.worker_factory(slot)
            self.workers[slot] = w
        try:
            return w.connect()
        except Exception as e:  # noqa: BLE001 - report any startup failure to the person
            return {"connected": False, "error": str(e)}

    def _loop(self):
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:  # keep the queue alive; surface the problem
                self.bus.publish("engine.error", traceback.format_exc(limit=3), "studio")
            self._wake.wait(2.0)
            self._wake.clear()

    def _tick(self):
        st = self.studio
        s = st.settings()
        limit = max(0, int(s["image_workers"]))
        remotes = {r["host"]: max(0, int(r.get("count") or 0)) for r in s.get("remote_workers") or [] if r.get("host")}
        self._trim_workers(limit, remotes)
        floor = int(s.get("min_free_memory_mb") or 0)
        if not s["queue_paused"]:
            self._start(limit, remotes, floor)
        # Promote waiting jobs whose inputs are approved, highest priority first, in short slices (freezing renders
        # guides): workers are never kept waiting behind a long queue being prepared.
        queued = len([j for j in self.store.list("jobs", status="queued") if j["type"] != "audio"])
        capacity = limit + sum(remotes.values())
        want = capacity * 2 + 4 - queued
        if want > 0:
            waiting = sorted((j for j in self.store.list("jobs", status="waiting") if j["type"] != "audio"),
                             key=lambda j: (j.get("priority", 0), j["created"]))
            cache = {"drawings": {d["id"]: d for d in self.store.list("drawings")}}  # one read for every check
            focus = {p["id"]: p.get("focus_shot_id") for p in self.store.list("projects")}
            previs_ok = st.previs_gate()   # a drawing of a shot whose previs the person has not approved is not prepared yet
            waiting = [j for j in waiting if st.focus_allows(j, focus) and previs_ok(j)]
            ready = []
            for job in waiting:
                state = st.deps_state(job, cache)
                if state == "ready":
                    ready.append(job)
                    if len(ready) >= want:
                        break
                elif state == "blocked" and not job.get("blocked"):
                    job["blocked"] = True
                    st.set_job(job, "waiting", "studio", f"Blocked: {job['title']} needs a dependency redrawn")
            # Freezing renders guides and writes images: prepare a batch in parallel, starting workers as jobs come.
            batch = ready[:8]

            def prepare(job):
                try:
                    return job, st.freeze(job), None
                except Exception as e:  # noqa: BLE001
                    return job, None, e

            with ThreadPoolExecutor(4) as pool:
                for job, frozen, err in pool.map(prepare, batch):
                    if err is not None:
                        st.set_job(job, "failed", "studio", f"Could not prepare {job['title']}: {err}", error=str(err))
                        continue
                    job["frozen"] = frozen
                    st.set_job(job, "queued", "studio", f"Ready to draw: {job['title']}")
                    if not s["queue_paused"]:
                        self._start(limit, remotes, floor)
            if len(ready) > len(batch):
                self.wake()  # more to prepare: come straight back
        if not s["queue_paused"]:
            self._start(limit, remotes, floor)
        self._tick_audio(s)

    def _start(self, limit: int, remotes: dict, floor: int):
        """Start queued jobs on free worker slots, highest priority first."""
        st = self.studio
        focus = {p["id"]: p.get("focus_shot_id") for p in self.store.list("projects")}
        queued = sorted((j for j in self.store.list("jobs", status="queued")
                         if j["type"] != "audio" and st.focus_allows(j, focus)),
                        key=lambda j: (j.get("priority", 0), j["created"]))
        for job in queued:
            slot = self._free_slot(limit, remotes, floor)
            if not slot:
                break
            cancel = threading.Event()
            self.running[job["id"]] = (slot, cancel)
            st.set_job(job, "running", slot, f"Drawing: {job['title']}", worker=slot)
            threading.Thread(target=self._run, args=(job["id"], slot, cancel), daemon=True).start()

    # Takes (sound) ---------------------------------------------------------------------------------------------------
    def _tick_audio(self, s: dict):
        """Prepare waiting takes (freeze what they ask ElevenLabs for) and start queued ones on the audio pool. A paused
        queue or audio switched off holds them queued, like images."""
        st = self.studio
        limit = max(0, int(s.get("audio_workers") or 0))
        waiting = self.store.list("jobs", status="waiting", type="audio")
        room = max(0, limit * 2 + 2 - len(self.store.list("jobs", status="queued", type="audio")))
        for job in sorted(waiting, key=lambda j: (j.get("priority", 0), j["created"])):
            if room <= 0:
                break
            try:
                job["frozen"] = st.freeze(job)
            except Exception as e:  # noqa: BLE001 - the cue changed or lost its speaker: tell the person
                st.set_job(job, "failed", "studio", f"Could not prepare {job['title']}: {e}", error=str(e))
                continue
            st.set_job(job, "queued", "studio", f"Ready to record: {job['title']}")
            room -= 1
        if not s["queue_paused"] and s.get("audio_enabled", True):
            self._start_audio(limit)

    def _start_audio(self, limit: int):
        st = self.studio
        busy = {v[0] for v in self.running.values() if v[0].startswith(AUDIO_SLOT)}
        now = time.time()
        queued = sorted((j for j in self.store.list("jobs", status="queued", type="audio")
                         if j.get("retry_after", 0) <= now), key=lambda j: (j.get("priority", 0), j["created"]))
        for job in queued:
            slot = next((f"{AUDIO_SLOT}{i}" for i in range(1, limit + 1) if f"{AUDIO_SLOT}{i}" not in busy), None)
            if not slot:
                break
            busy.add(slot)
            cancel = threading.Event()
            self.running[job["id"]] = (slot, cancel)
            st.set_job(job, "running", slot, f"Recording: {job['title']}", worker=slot)
            threading.Thread(target=self._run_audio, args=(job["id"], slot, cancel), daemon=True).start()

    def _run_audio(self, job_id: str, slot: str, cancel: threading.Event):
        st = self.studio
        job = self.store.get("jobs", job_id)
        try:
            st.agent_status(slot, "working", f"Recording {job['title']}", kind="audio", job_id=job_id)
            self.bus.publish("job.progress", f"{slot} is asking ElevenLabs for {job['title']}", slot, job_id=job_id)
            res = self.audio_worker_factory(slot, cancel).generate(job["frozen"])
            job = self.store.get("jobs", job_id)
            if job["status"] == "cancelled":
                return
            job["result"] = st.finish_take(job, res)
            st.set_job(job, "review", slot, f"Ready for review: {job['title']}")
            if st.settings()["review_policy"].get("audio", "human") == "auto":
                st.approve(job_id, by="auto", note="auto-approved by policy")
        except ElevenLabsError as e:
            job = self.store.get("jobs", job_id)
            if job["status"] == "cancelled":
                pass
            elif e.transient and job.get("auto_retries", 0) < 2:  # a dropped connection, a busy moment
                job["auto_retries"] = job.get("auto_retries", 0) + 1
                job["retry_after"] = time.time() + self.audio_retry_delay * job["auto_retries"]
                st.set_job(job, "queued", slot, f"Retrying after a transient ElevenLabs error: {e}")
            else:
                st.set_job(job, "failed", slot, f"Failed: {job['title']} — {e}", error=str(e))
        except Exception as e:  # noqa: BLE001
            job = self.store.get("jobs", job_id)
            st.set_job(job, "failed", slot, f"Failed: {job['title']} — {e}", error=str(e))
        finally:
            self.running.pop(job_id, None)
            st.agent_status(slot, "idle", "Waiting for the next take", kind="audio")
            self.wake()

    def _run(self, job_id: str, slot: str, cancel: threading.Event):
        st = self.studio
        job = self.store.get("jobs", job_id)
        try:
            with self._lock:
                worker = self.workers.get(slot) or self.worker_factory(slot)
                self.workers[slot] = worker
            st.agent_status(slot, "working", f"Drawing {job['title']}", kind="codex", job_id=job_id)
            frozen = job["frozen"]
            paths = [str(self.store.blob_path(img["blob"])) for img in frozen["images"]]
            out_dir = self.store.work_dir(job_id)

            def progress(kind, detail):
                if kind == "started" and detail == "imageGeneration":
                    self.bus.publish("job.progress", f"{slot} is generating {job['title']}", slot, job_id=job_id)

            result = worker.generate(frozen["prompt"], paths, out_dir, on_event=progress, cancel=cancel)
            img = imaging.prepare(result["path"], cutout=frozen["cutout"], key_color=frozen["key_color"],
                                  size=frozen.get("size"), fit=frozen.get("fit", "contain"))
            extra = {}
            if frozen.get("edit"):   # one part of a drawing: scaled, aligned and pasted in under the mark (studio_edit.py; it is neither a face patch nor registered)
                img, extra = st.finish_edit(frozen, img)
            if frozen.get("face"):   # a mouth or eyes patch: its edge fades into the head drawing under it (it is not registered)
                extra = {"raw_blob": self.store.put_blob_image(img)}
                img = imaging.soften_edges(img)
            if frozen.get("register"):
                raw, reg = img, frozen["register"]
                candidates = st._register_candidates(reg)
                if candidates:
                    img, info = imaging.register_best(img, candidates, reg.get("k", 1.0))
                else:
                    img, info = imaging.register(img, reg.get("target"), reg.get("k", 1.0))
                extra = {"raw_blob": self.store.put_blob_image(raw), "registration": info}
                if info and info.get("pad") and frozen.get("placement"):  # the canvas grew: so does the window
                    l, t, r, b = info["pad"]
                    x, y, w, h = frozen["placement"]
                    sx, sy = w / raw.width, h / raw.height
                    extra["placement"] = [x - l * sx, y - t * sy, w + (l + r) * sx, h + (t + b) * sy]
            blob = self.store.put_blob_image(img)
            job = self.store.get("jobs", job_id)
            if job["status"] == "cancelled":
                return
            job["result"] = {"blob": blob, "revised_prompt": result.get("revised_prompt", ""),
                             "text": result.get("text", "")[-600:], **extra}
            st.set_job(job, "review", slot, f"Ready for review: {job['title']}")
            policy = st.settings()["review_policy"].get(job.get("review_class") or "key", "human")
            if policy == "auto":
                st.approve(job_id, by="auto", note="auto-approved by policy")
        except CodexError as e:
            job = self.store.get("jobs", job_id)
            transient = any(t in str(e).lower() for t in TRANSIENT)
            if job["status"] == "cancelled":
                pass
            elif transient and job.get("auto_retries", 0) < 2:  # e.g. the app-server timing out while starting under load
                job["auto_retries"] = job.get("auto_retries", 0) + 1
                st.set_job(job, "queued", slot, f"Retrying after a transient Codex error: {e}")
            else:
                st.set_job(job, "failed", slot, f"Failed: {job['title']} — {e}", error=str(e))
            if transient:  # a worker that failed to start or talk is replaced for the next job
                with self._lock:
                    w = self.workers.pop(slot, None)
                if w:
                    w.close()
        except Exception as e:  # noqa: BLE001
            job = self.store.get("jobs", job_id)
            st.set_job(job, "failed", slot, f"Failed: {job['title']} — {e}", error=str(e))
        finally:
            self.running.pop(job_id, None)
            self._recycle(slot)
            st.agent_status(slot, "idle", "Waiting for the next drawing", kind="codex")
            self.wake()
