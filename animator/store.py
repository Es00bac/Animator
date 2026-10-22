"""Document store (SQLite) plus immutable content-addressed image blobs."""

import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(4)}"


def now() -> float:
    return round(time.time(), 3)


class Store:
    """One writer process (the server) owns this. Every document is JSON in a collection."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "blobs").mkdir(exist_ok=True)
        (self.root / "work").mkdir(exist_ok=True)
        (self.root / "exports").mkdir(exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.root / "studio.db", check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS docs (coll TEXT, id TEXT, body TEXT, updated REAL,"
            " PRIMARY KEY (coll, id))"
        )

    # Documents -----------------------------------------------------------------
    def get(self, coll: str, id: str):
        with self._lock:
            row = self._db.execute("SELECT body FROM docs WHERE coll=? AND id=?", (coll, id)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, coll: str, doc: dict) -> dict:
        doc["updated"] = now()
        doc.setdefault("created", doc["updated"])
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO docs (coll, id, body, updated) VALUES (?,?,?,?)",
                (coll, doc["id"], json.dumps(doc, separators=(",", ":")), doc["updated"]),
            )
        return doc

    def delete(self, coll: str, id: str) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM docs WHERE coll=? AND id=?", (coll, id))
        return cur.rowcount > 0

    def list(self, coll: str, **match) -> list:
        with self._lock:
            rows = self._db.execute("SELECT body FROM docs WHERE coll=? ORDER BY updated", (coll,)).fetchall()
        docs = [json.loads(r[0]) for r in rows]
        if match:
            docs = [d for d in docs if all(v is None or d.get(k) == v for k, v in match.items())]
        return docs

    def transaction(self):
        """Use as `with store.transaction():` to group read-modify-write sequences."""
        return self._lock

    # Blobs ---------------------------------------------------------------------
    def blob_path(self, digest: str) -> Path:
        if not digest or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("bad blob id")
        return self.root / "blobs" / digest[:2] / f"{digest}.png"

    def has_blob(self, digest: str) -> bool:
        try:
            return self.blob_path(digest).exists()
        except ValueError:
            return False

    def put_blob(self, data: bytes) -> str:
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("blobs must be PNG images")
        digest = hashlib.sha256(data).hexdigest()
        path = self.blob_path(digest)
        if not path.exists():
            path.parent.mkdir(exist_ok=True)
            tmp = path.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, path)
        return digest

    def model_path(self, digest: str) -> Path:
        if not digest or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("bad model id")
        return self.root / "models" / f"{digest}.glb"

    def put_model(self, data: bytes) -> str:
        """Store a GLB 3D model (glTF binary) by content hash."""
        if data[:4] != b"glTF":
            raise ValueError("models must be GLB (binary glTF)")
        digest = hashlib.sha256(data).hexdigest()
        path = self.model_path(digest)
        if not path.exists():
            path.parent.mkdir(exist_ok=True)
            tmp = path.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, path)
        return digest

    def put_blob_image(self, image) -> str:
        """Store a Pillow image as PNG."""
        import io

        buf = io.BytesIO()
        image.save(buf, "PNG", compress_level=1)  # fast: blobs are written often (guides, plates, every drawing)
        return self.put_blob(buf.getvalue())

    def work_dir(self, name: str) -> Path:
        path = self.root / "work" / name
        path.mkdir(parents=True, exist_ok=True)
        return path
