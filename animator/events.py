"""Activity bus. Every action by a person or agent becomes an event the interface shows live."""

import json
import threading
import time
from collections import deque
from pathlib import Path


class EventBus:
    def __init__(self, log_path: Path | None = None, keep: int = 4000):
        self._events = deque(maxlen=keep)
        self._seq = 0
        self._cond = threading.Condition()
        self._log = open(log_path, "a", encoding="utf-8") if log_path else None
        if log_path and log_path.exists():
            self._replay(log_path, keep)

    def _replay(self, path: Path, keep: int):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()[-keep:]
        except OSError:
            return
        for line in lines:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            self._events.append(ev)
            self._seq = max(self._seq, ev.get("seq", 0))

    def publish(self, type: str, message: str = "", agent: str = "studio", **data) -> dict:
        with self._cond:
            self._seq += 1
            ev = {"seq": self._seq, "ts": round(time.time(), 3), "type": type, "agent": agent,
                  "message": message, "data": data}
            self._events.append(ev)
            if self._log:
                self._log.write(json.dumps(ev, separators=(",", ":")) + "\n")
                self._log.flush()
            self._cond.notify_all()
        return ev

    def since(self, seq: int, limit: int = 500) -> list:
        with self._cond:
            return [e for e in self._events if e["seq"] > seq][-limit:]

    def wait(self, seq: int, timeout: float = 15.0) -> list:
        with self._cond:
            if self._seq <= seq:
                self._cond.wait(timeout)
            return [e for e in self._events if e["seq"] > seq]

    @property
    def seq(self) -> int:
        return self._seq
