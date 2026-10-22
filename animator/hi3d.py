"""Hi3D image-to-3D: turn an approved library design (its reference views) into a 3D model the guides can render.

The person's Hi3D client id and secret are read from the environment (HI3D_ACCESS_KEY, HI3D_SECRET_KEY) or from
~/.config/hi3d/credentials (KEY=value lines); they are never logged, stored in the studio or passed to other processes.
Each model costs Hi3D credits, so models are made only when asked for (library_model) and kept in the blob store.
"""

import base64
import io
import json
import os
import time
import urllib.request
import uuid
from pathlib import Path

API = "https://api.hitem3d.ai/open-api/v1"


class Hi3DError(RuntimeError):
    pass


def _credentials():
    env = {k: os.environ.get(k) for k in ("HI3D_ACCESS_KEY", "HI3D_SECRET_KEY")}
    if not all(env.values()):
        path = Path.home() / ".config" / "hi3d" / "credentials"
        if path.exists():
            for line in path.read_text().splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    env.setdefault(k.strip(), None)
                    if not env.get(k.strip()):
                        env[k.strip()] = v.strip()
    if not env.get("HI3D_ACCESS_KEY") or not env.get("HI3D_SECRET_KEY"):
        raise Hi3DError("no Hi3D credentials (HI3D_ACCESS_KEY / HI3D_SECRET_KEY or ~/.config/hi3d/credentials)")
    return env["HI3D_ACCESS_KEY"], env["HI3D_SECRET_KEY"]


def _json(req, timeout=60, tries=4):
    for attempt in range(tries):  # their CDN occasionally answers with the wrong certificate or drops a connection
        try:
            out = json.loads(urllib.request.urlopen(req, timeout=timeout).read())
            break
        except OSError as e:
            if attempt == tries - 1:
                raise Hi3DError(f"Hi3D request failed: {e}") from None
            time.sleep(3 * (attempt + 1))
    if out.get("code") not in (200, "200"):
        raise Hi3DError(f"Hi3D: {out.get('msg') or out.get('message') or out.get('code')}")
    return out.get("data") or {}


def token() -> str:
    a, s = _credentials()
    auth = base64.b64encode(f"{a}:{s}".encode()).decode()
    req = urllib.request.Request(f"{API}/auth/token", data=b"{}", method="POST",
                                 headers={"Authorization": "Basic " + auth, "Content-Type": "application/json"})
    return _json(req)["accessToken"]


def balance() -> float:
    req = urllib.request.Request(f"{API}/balance", headers={"Authorization": "Bearer " + token()})
    return float(_json(req).get("totalBalance", 0))


def _multipart(fields: dict, files: list) -> tuple:
    boundary = uuid.uuid4().hex
    buf = io.BytesIO()
    for k, v in fields.items():
        buf.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
    for name, filename, data in files:
        buf.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{filename}\"\r\n"
                  "Content-Type: image/png\r\n\r\n".encode())
        buf.write(data)
        buf.write(b"\r\n")
    buf.write(f"--{boundary}--\r\n".encode())
    return buf.getvalue(), f"multipart/form-data; boundary={boundary}"


def image_to_model(views: dict, geometry_only: bool = True, model: str = "hitem3dv1.5",
                   resolution: str = "512", faces: int = 100000, timeout: float = 1800) -> bytes:
    """A GLB model from up to four views {"front"|"back"|"left"|"right": png bytes} (at least "front"). Waits for the
    task and returns the GLB bytes. geometry_only: shape without texture (the guides shade it themselves). The defaults
    are Hi3D's cheapest settings: the models are only references for the guides."""
    order = ("front", "back", "left", "right")
    files, bits = [], ""
    for v in order:
        if views.get(v):
            files.append(("multi_images", f"{v}.png", views[v]))
            bits += "1"
        else:
            bits += "0"
    if not files:
        raise Hi3DError("a model needs at least the front view")
    fields = {"request_type": 1 if geometry_only else 3, "model": model, "resolution": resolution, "face": faces,
              "format": 2, "multi_images_bit": bits}
    if len(files) == 1:
        files = [("images", files[0][1], files[0][2])]
        fields.pop("multi_images_bit")
    body, ctype = _multipart(fields, files)
    tok = token()
    req = urllib.request.Request(f"{API}/submit-task", data=body, method="POST",
                                 headers={"Authorization": "Bearer " + tok, "Content-Type": ctype})
    task = _json(req, timeout=120)["task_id"]
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(8)
        req = urllib.request.Request(f"{API}/query-task?task_id={task}", headers={"Authorization": "Bearer " + tok})
        try:
            d = _json(req)
        except Hi3DError as e:
            if "Unauthorized" in str(e):
                tok = token()
                continue
            raise
        if d.get("state") == "success":
            return urllib.request.urlopen(d["url"], timeout=300).read()
        if d.get("state") == "failed":
            raise Hi3DError("Hi3D could not build a model from these views")
    raise Hi3DError("Hi3D took too long")
