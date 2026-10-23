"""Document store (SQLite) plus immutable content-addressed blobs: PNG images and mp3/wav audio takes."""

import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path


# Blob types: images are PNG; audio keeps its real extension (the studio stores what ElevenLabs returns).
AUDIO_EXTS = ("mp3", "wav")
BLOB_EXTS = ("png", *AUDIO_EXTS)
CONTENT_TYPES = {"png": "image/png", "mp3": "audio/mpeg", "wav": "audio/wav"}


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(4)}"


def sniff_audio(data: bytes) -> str | None:
    """The type of an audio file from its first bytes: "wav", "mp3" or None."""
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    if data[:3] == b"ID3" or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
        return "mp3"
    return None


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
        self._rev = {}   # (collection, id) -> how many times this process has written or deleted the document (see rev)
        self._crev = {}  # collection -> how many times this process has written or deleted a document of it (see coll_rev)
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
            self._rev[(coll, doc["id"])] = self._rev.get((coll, doc["id"]), 0) + 1
            self._crev[coll] = self._crev.get(coll, 0) + 1
        return doc

    def delete(self, coll: str, id: str) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM docs WHERE coll=? AND id=?", (coll, id))
            self._rev[(coll, id)] = self._rev.get((coll, id), 0) + 1
            self._crev[coll] = self._crev.get(coll, 0) + 1
        return cur.rowcount > 0

    def rev(self, coll: str, id: str) -> int:
        """How many times this process has written or deleted a document: a number that changes whenever the document does
        (every write goes through put or delete, and the timestamps in `updated` are too coarse to tell two quick writes apart).
        What is worked out from a document can be kept under (id, rev): read the rev BEFORE the document, so that a write
        in between can only make the kept answer newer than its key, never older. 0 until the process writes it."""
        return self._rev.get((coll, id), 0)

    def coll_rev(self, coll: str) -> int:
        """The same for a whole collection: a number that changes whenever a document of it is written or deleted (by this process).
        Cheap to read, so an answer made from many documents (what every frame of a shot shows, the throughput numbers) can be kept
        under it; any write to the collection, whichever document, makes the kept answer out of date, which is never wrong, only
        sometimes early."""
        return self._crev.get(coll, 0)


    def list(self, coll: str, **match) -> list:
        """Documents of a collection in update order; match filters on top-level fields (None matches anything),
        evaluated by SQLite on the stored JSON so only matching documents are parsed."""
        where, args = ["coll=?"], [coll]
        for k, v in match.items():
            if v is None:
                continue
            if not k.replace("_", "").isalnum():
                raise ValueError("bad field name")
            if isinstance(v, bool) or not isinstance(v, (str, int, float)):
                where.append(f"json_extract(body, '$.{k}') IS ?")
                args.append(json.dumps(v) if not isinstance(v, bool) else int(v))
            else:
                where.append(f"json_extract(body, '$.{k}') = ?")
                args.append(v)
        with self._lock:
            rows = self._db.execute(f"SELECT body FROM docs WHERE {' AND '.join(where)} ORDER BY updated",
                                    args).fetchall()
        docs = [json.loads(r[0]) for r in rows]
        if match:  # exact semantics for anything SQLite compared loosely
            docs = [d for d in docs if all(v is None or d.get(k) == v for k, v in match.items())]
        return docs

    def rows(self, coll: str, names, since: float | None = None, **match) -> list:
        """The named fields of every document of a collection as dicts, in update order, without parsing the rest of each
        document (jobs carry prompts and image lists that a count has no use for). A name may be dotted ("review.ts"); an array
        or object value is parsed. since: only documents written at or after that time (their `updated`, read from its own column).
        match: top-level fields that must equal a value, or be one of a list of values."""
        names = list(names)
        for n in [*names, *match]:
            if not n.replace("_", "").replace(".", "").isalnum():
                raise ValueError("bad field name")
        cols = ", ".join(f"json_extract(body, '$.{n}'), json_type(body, '$.{n}')" for n in names)
        where, args = ["coll=?"], [coll]
        if since is not None:
            where.append("updated >= ?")
            args.append(since)
        for k, v in match.items():
            if isinstance(v, (list, tuple, set)):
                where.append(f"json_extract(body, '$.{k}') IN ({','.join('?' * len(v))})")
                args += list(v)
            else:
                where.append(f"json_extract(body, '$.{k}') = ?")
                args.append(v)
        with self._lock:
            found = self._db.execute(f"SELECT {cols} FROM docs WHERE {' AND '.join(where)} ORDER BY updated", args).fetchall()
        return [{n: json.loads(r[2 * i]) if r[2 * i + 1] in ("object", "array") else r[2 * i] for i, n in enumerate(names)}
                for r in found]

    def peek(self, coll: str, id: str, *fields: str) -> tuple | None:
        """The named top-level fields of one document (JSON values parsed), without parsing the rest of it: None when there is
        no such document. For a small answer from a large document (a script's version, whatever the length of its text)."""
        for name in fields:
            if not name.replace("_", "").isalnum():
                raise ValueError("bad field name")
        cols = ", ".join(f"json_extract(body, '$.{n}'), json_type(body, '$.{n}')" for n in fields)
        with self._lock:
            row = self._db.execute(f"SELECT {cols} FROM docs WHERE coll=? AND id=?", (coll, id)).fetchone()
        if row is None:
            return None
        return tuple(json.loads(row[i]) if row[i + 1] in ("object", "array") else row[i] for i in range(0, len(row), 2))

    def containing(self, coll: str, needle: str) -> list:
        """Documents of a collection whose stored JSON holds `needle` (a plain substring), in update order. SQLite finds them
        with instr(), so only the matching documents are parsed: a project with hundreds of shots costs nothing to search
        for the few documents that carry a script `source`."""
        with self._lock:
            rows = self._db.execute("SELECT body FROM docs WHERE coll=? AND instr(body, ?) > 0 ORDER BY updated",
                                    (coll, needle)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def total(self, coll: str, field: str, since: float = 0.0, until: float | None = None, skip_status=(), **match) -> tuple:
        """(sum of a numeric field, how many documents) over the documents of a collection created in [since, until) that
        match the given top-level fields and whose status is not in skip_status; `field` may be dotted ("cost.chars").
        Counted by SQLite, so a long history costs nothing to add up."""
        for name in [*field.split("."), *match]:
            if not name.replace("_", "").isalnum():
                raise ValueError("bad field name")
        where, args = ["coll=?", "json_extract(body, '$.created') >= ?"], [coll, since]
        if until is not None:
            where.append("json_extract(body, '$.created') < ?")
            args.append(until)
        for k, v in match.items():
            where.append(f"json_extract(body, '$.{k}') = ?")
            args.append(v)
        if skip_status:
            where.append(f"COALESCE(json_extract(body, '$.status'), '') NOT IN ({','.join('?' * len(skip_status))})")
            args += list(skip_status)
        with self._lock:
            row = self._db.execute(f"SELECT COALESCE(SUM(json_extract(body, '$.{field}')), 0), COUNT(*) FROM docs "
                                   f"WHERE {' AND '.join(where)}", args).fetchone()
        return int(row[0]), int(row[1])

    def count_by(self, coll: str, field: str) -> dict:
        """{value: count} of a top-level field over a collection, counted by SQLite."""
        if not field.replace("_", "").isalnum():
            raise ValueError("bad field name")
        with self._lock:
            rows = self._db.execute(f"SELECT json_extract(body, '$.{field}'), COUNT(*) FROM docs WHERE coll=? "
                                    "GROUP BY 1", (coll,)).fetchall()
        return {r[0]: r[1] for r in rows}

    def transaction(self):
        """Use as `with store.transaction():` to group read-modify-write sequences."""
        return self._lock

    # Blobs ---------------------------------------------------------------------
    def blob_path(self, digest: str, ext: str = "png") -> Path:
        """Where a blob lives: images are `<hash>.png`, audio takes `<hash>.mp3` or `<hash>.wav`."""
        if not digest or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("bad blob id")
        if ext not in BLOB_EXTS:
            raise ValueError("bad blob type")
        return self.root / "blobs" / digest[:2] / f"{digest}.{ext}"

    def has_blob(self, digest: str, ext: str = "png") -> bool:
        try:
            return self.blob_path(digest, ext).exists()
        except ValueError:
            return False

    def _write_blob(self, path: Path, data: bytes):
        if not path.exists():
            path.parent.mkdir(exist_ok=True)
            tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_bytes(data)
            os.replace(tmp, path)

    def put_blob(self, data: bytes) -> str:
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("blobs must be PNG images")
        digest = hashlib.sha256(data).hexdigest()
        self._write_blob(self.blob_path(digest), data)
        return digest

    def put_audio(self, data: bytes) -> tuple:
        """Store an audio take by content hash with its real extension: (digest, "mp3" | "wav")."""
        ext = sniff_audio(data)
        if ext is None:
            raise ValueError("audio blobs must be mp3 or wav")
        digest = hashlib.sha256(data).hexdigest()
        self._write_blob(self.blob_path(digest, ext), data)
        return digest, ext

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
