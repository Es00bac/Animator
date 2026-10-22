"""The watch feed and shot previews: what the director is working on, as it works, and a looping low-resolution
preview of every shot that refreshes whenever the shot changes.

Watch items are posted by the director (title, a line of text, optionally the image it is looking at and the shot it
is about) and kept in `<data>/watch.json`; each new one is published as a `watch.item` event. Previews are sprite
sheets of every other frame (12 fps) rendered in the animatic mode (stand-ins where drawings are still missing), cached
under `<data>/previews/` by a signature of the shot and its drawings, and rebuilt in a background thread; a finished
one is published as `preview.ready`.
"""

import hashlib
import io
import json
import threading
import time
import uuid

from PIL import Image

from . import compose

W, H, STEP, COLS = 384, 216, 2, 10
KEEP = 80


class Previews:
    def __init__(self, studio):
        self.studio, self.store, self.bus = studio, studio.store, studio.bus
        self.dir = self.store.root / "previews"
        self.dir.mkdir(exist_ok=True)
        self.watch_file = self.store.root / "watch.json"
        try:
            self.items = json.loads(self.watch_file.read_text())
        except (OSError, ValueError):
            self.items = []
        self.meta = {}      # shot id -> the newest finished sheet
        self.wanted = []    # shot ids waiting to render, first come first served
        self.lock = threading.Lock()
        self.wake = threading.Event()
        threading.Thread(target=self._loop, daemon=True).start()

    # Watch feed ---------------------------------------------------------------------------------------
    def post(self, title: str, text: str = "", png: bytes | None = None, shot_id: str | None = None,
             frame: int | None = None, by: str = "director") -> dict:
        item = {"id": f"w_{uuid.uuid4().hex[:8]}", "ts": time.time(), "title": str(title)[:200],
                "text": str(text)[:2000], "shot_id": shot_id, "frame": frame, "by": by}
        if png:
            img = Image.open(io.BytesIO(png))
            img.load()
            item["blob"] = self.store.put_blob_image(img)
            item["size"] = list(img.size)
        with self.lock:
            self.items = (self.items + [item])[-KEEP:]
            self.watch_file.write_text(json.dumps(self.items))
        self.bus.publish("watch.item", item["title"], by, item=item)
        if shot_id:
            self.want(shot_id)
        return item

    def feed(self) -> list:
        with self.lock:
            return list(self.items)

    # Previews -----------------------------------------------------------------------------------------
    def signature(self, shot: dict) -> str:
        drawings = sorted(f"{d['id']}:{d.get('blob')}:{d.get('placement')}"
                          for d in self.store.list("drawings", shot_id=shot["id"]))
        raw = json.dumps(shot, sort_keys=True, default=str) + "|".join(drawings)
        return hashlib.sha1(raw.encode()).hexdigest()[:16]

    def get(self, shot_id: str) -> dict:
        """The newest sheet of a shot ({file, frames, step, w, h, cols, sig}); a stale or missing one is queued for
        rendering and returned with stale=True (or pending=True when there is none yet)."""
        shot = self.studio.shot(shot_id)
        sig = self.signature(shot)
        have = self.meta.get(shot_id) or self._on_disk(shot_id)
        if have and have["sig"] == sig:
            return have
        self.want(shot_id)
        return {**have, "stale": True} if have else {"pending": True, "shot_id": shot_id}

    def want(self, shot_id: str, first: bool = False):
        with self.lock:
            if shot_id in self.wanted:
                if not first:
                    return
                self.wanted.remove(shot_id)
            self.wanted.insert(0, shot_id) if first else self.wanted.append(shot_id)
        self.wake.set()

    def _on_disk(self, shot_id: str):
        metas = sorted(self.dir.glob(f"{shot_id}-*.json"), key=lambda p: p.stat().st_mtime)
        if not metas:
            return None
        try:
            m = json.loads(metas[-1].read_text())
        except (OSError, ValueError):
            return None
        self.meta[shot_id] = m
        return m

    def _loop(self):
        while True:
            self.wake.wait(5)
            self.wake.clear()
            while True:
                with self.lock:
                    if not self.wanted:
                        break
                    sid = self.wanted.pop(0)
                try:
                    self._render(sid)
                except Exception as e:  # noqa: BLE001 - a broken shot must not stop the others
                    print(f"preview of {sid} failed: {e}", flush=True)

    def _render(self, shot_id: str):
        shot = self.store.get("shots", shot_id)
        if not shot:
            return
        sig = self.signature(shot)
        if (self.meta.get(shot_id) or {}).get("sig") == sig:
            return
        frames = list(range(0, int(shot["duration"]), STEP))
        rows = (len(frames) + COLS - 1) // COLS
        sheet = Image.new("RGB", (COLS * W, rows * H))
        cache = {}
        for i, f in enumerate(frames):
            sheet.paste(compose.render_frame(self.store, shot, f, "animatic", (W, H), cache), ((i % COLS) * W, (i // COLS) * H))
        name = f"{shot_id}-{sig}"
        sheet.save(self.dir / f"{name}.jpg", "JPEG", quality=78)
        meta = {"shot_id": shot_id, "sig": sig, "file": f"/previews/{name}.jpg", "frames": len(frames), "step": STEP,
                "w": W, "h": H, "cols": COLS, "fps": 24 / STEP, "rendered": time.time()}
        (self.dir / f"{name}.json").write_text(json.dumps(meta))
        for old in self.dir.glob(f"{shot_id}-*"):
            if not old.name.startswith(name):
                old.unlink(missing_ok=True)
        self.meta[shot_id] = meta
        self.bus.publish("preview.ready", f"Preview of “{shot['name']}” updated", "studio", shot_id=shot_id)
