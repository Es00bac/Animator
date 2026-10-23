"""3D models for the guides: load a GLB (binary glTF), simplify it, and fit it to a layout block.

Models are references only (the image model draws the finished piece), so they are simplified by vertex clustering
to a few thousand triangles and shaded as flat "cel" facets: triangles are grouped by the direction they face, each
group gets one tone and the guide's facet edges outline the groups, which reads like clean contour lines.
"""

import functools
import json
import os
import struct

import numpy as np

COMPONENT = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
COUNT = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


def _accessor(gltf, binary, i):
    a = gltf["accessors"][i]
    view = gltf["bufferViews"][a["bufferView"]]
    dt = np.dtype(COMPONENT[a["componentType"]])
    n, k = a["count"], COUNT[a["type"]]
    start = view.get("byteOffset", 0) + a.get("byteOffset", 0)
    stride = view.get("byteStride") or dt.itemsize * k
    if stride == dt.itemsize * k:
        return np.frombuffer(binary, dt, n * k, start).reshape(n, k) if k > 1 else np.frombuffer(binary, dt, n, start)
    rows = [np.frombuffer(binary, dt, k, start + r * stride) for r in range(n)]
    return np.array(rows)


def _node_matrix(node):
    if "matrix" in node:
        return np.array(node["matrix"], float).reshape(4, 4).T
    m = np.eye(4)
    if "scale" in node:
        m = np.diag(list(node["scale"]) + [1.0]) @ m
    if "rotation" in node:
        x, y, z, w = node["rotation"]
        r = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                      [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                      [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
        rm = np.eye(4); rm[:3, :3] = r
        m = rm @ m
    if "translation" in node:
        t = np.eye(4); t[:3, 3] = node["translation"]
        m = t @ m
    return m


def load_glb(data: bytes):
    """(vertices (N, 3), faces (M, 3)) of every mesh in the default scene, node transforms applied."""
    magic, _version, _length = struct.unpack_from("<4sII", data, 0)
    if magic != b"glTF":
        raise ValueError("not a GLB file")
    off, gltf, binary = 12, None, b""
    while off < len(data):
        n, kind = struct.unpack_from("<I4s", data, off)
        chunk = data[off + 8:off + 8 + n]
        if kind == b"JSON":
            gltf = json.loads(chunk)
        elif kind[:3] == b"BIN":
            binary = chunk
        off += 8 + n
    verts, faces, base = [], [], 0

    def visit(i, parent):
        nonlocal base
        node = gltf["nodes"][i]
        m = parent @ _node_matrix(node)
        if "mesh" in node:
            for prim in gltf["meshes"][node["mesh"]]["primitives"]:
                if prim.get("mode", 4) != 4:
                    continue
                pos = _accessor(gltf, binary, prim["attributes"]["POSITION"]).astype(float)
                pos = (np.c_[pos, np.ones(len(pos))] @ m.T)[:, :3]
                idx = (_accessor(gltf, binary, prim["indices"]).astype(np.int64) if "indices" in prim
                       else np.arange(len(pos)))
                verts.append(pos)
                faces.append(idx.reshape(-1, 3) + base)
                base += len(pos)
        for c in node.get("children", []):
            visit(c, m)

    scene = gltf.get("scenes", [{"nodes": list(range(len(gltf.get("nodes", []))))}])[gltf.get("scene", 0)]
    for i in scene["nodes"]:
        visit(i, np.eye(4))
    if not verts:
        raise ValueError("the model has no triangles")
    return np.concatenate(verts), np.concatenate(faces)


def simplify(v, f, target=6000):
    """Vertex clustering on a grid sized so about `target` triangles remain; degenerate triangles dropped."""
    lo, hi = v.min(0), v.max(0)
    ext = float((hi - lo).max()) or 1.0
    for cells in (96, 80, 64, 48, 40, 32, 24, 16):
        q = np.floor((v - lo) / ext * cells).astype(np.int64)
        key = q[:, 0] * cells * cells * 4 + q[:, 1] * cells * 2 + q[:, 2]
        uniq, inv = np.unique(key, return_inverse=True)
        nv = np.zeros((len(uniq), 3))
        np.add.at(nv, inv, v)
        nv /= np.bincount(inv)[:, None]
        nf = inv[f]
        nf = nf[(nf[:, 0] != nf[:, 1]) & (nf[:, 1] != nf[:, 2]) & (nf[:, 0] != nf[:, 2])]
        if len(nf):  # drop duplicate triangles, keeping each one's original winding (outward normals)
            _u, first = np.unique(np.sort(nf, axis=1), axis=0, return_index=True)
            nf = nf[np.sort(first)]
        if len(nf) <= target:
            return nv, nf
    return nv, nf


@functools.lru_cache(maxsize=32)
def load(path: str, target: int = 6000):
    """Simplified model from a GLB file, normalized: base on y = 0, centered on x and z, height 1."""
    with open(path, "rb") as fh:
        v, f = load_glb(fh.read())
    v, f = simplify(v, f, target)
    lo, hi = v.min(0), v.max(0)
    v = (v - [(lo[0] + hi[0]) / 2, lo[1], (lo[2] + hi[2]) / 2]) / max(1e-9, hi[1] - lo[1])
    return v, f, (hi - lo) / max(1e-9, hi[1] - lo[1])


def fit(model, block: dict, yaw: float = 0.0, stretch: bool = False):
    """World-space triangles (M, 3, 3) of a normalized model placed in a layout block: scaled to the block's height
    (and no wider or deeper than the block), turned by the block's rot_y plus the model's own `yaw`, standing on the
    block's base center."""
    import math
    v, f, ext = model
    w, h, d = (float(c) for c in block["size"])
    # The model's long side goes along the block's long side (a counter modeled front-on still fills a long block).
    if yaw:  # the model's own turn (its front toward the block's front)
        ca, sa = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
        v = v @ np.array([[ca, 0, sa], [0, 1, 0], [-sa, 0, ca]]).T
        lo, hi = v.min(0), v.max(0)
        ext = (hi - lo) / max(1e-9, hi[1] - lo[1])
    if (ext[0] - ext[2]) * (w - d) < 0 and abs(ext[0] - ext[2]) > 0.15 * max(ext[0], ext[2]):
        ext = (ext[2], ext[1], ext[0])
        v = v[:, [2, 1, 0]] * [1, 1, -1]
    if stretch:  # furniture: fill the block exactly (the block is the set piece's true size)
        k = np.array([w / max(1e-6, ext[0]), h, d / max(1e-6, ext[2])])
    else:
        k = min(h, w / max(1e-6, ext[0]), d / max(1e-6, ext[2]))
    if block.get("rot") is not None:   # a block that moves can be tilted (rig.object_at)
        from . import rig
        rot = np.array(rig.euler_matrix(block["rot"]))
    else:
        a = math.radians(float(block.get("rot_y") or 0))
        c, s = math.cos(a), math.sin(a)
        rot = np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])
    pts = (v * k) @ rot.T + np.asarray(block["pos"], float)
    return pts[f], _smooth_normals(pts, f)


def _smooth_normals(v, f):
    """Per-triangle shading normals from area-weighted vertex normals (smooth across the simplified surface)."""
    fn = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
    vn = np.zeros_like(v)
    for i in range(3):
        np.add.at(vn, f[:, i], fn)
    vn /= np.maximum(np.linalg.norm(vn, axis=1, keepdims=True), 1e-12)
    tn = vn[f].mean(axis=1)
    return tn / np.maximum(np.linalg.norm(tn, axis=1, keepdims=True), 1e-12)


ROOT = None  # the studio's data directory (set by Studio): models are <ROOT>/models/<sha256>.glb


def for_object(obj: dict):
    """The world triangles of a layout block's 3D model, or None (no model, or the file is missing)."""
    m = obj.get("model") or {}
    if not m.get("id") or not ROOT:
        return None
    path = os.path.join(str(ROOT), "models", f"{m['id']}.glb")
    if not os.path.exists(path):
        return None
    return fit(load(path), obj, float(m.get("yaw", 0)), stretch=m.get("kind") == "furniture")
