"""Floor plans: an environment's layout drawn top-down, staged into a shot's 3D layout blocks (docs/design.md
"Floor plans").

plan = {"size": [width, depth] meters (the drawing area, centered on the origin),
        "elements": [element], "cameras": [{name, pos: [x, y, z], target: [x, y, z], fov}]}
element = {"id", "kind", "name"?, "asset_id"?, ...}; kinds and their fields (floor coordinates [x, z] in meters,
x right, z toward the default camera):
  wall      points: [[x, z], ...] (a run of wall), height (2.6), thickness (0.15)
  platform  points: polygon, height (a raised floor, stage, curb, rooftop edge)
  block     pos: [x, z] (or [x, y, z]), size: [w, h, d], rot_y, shape box|cylinder|sphere (furniture, counters, cars)
  tree      pos, height (6), crown (radius, 1.8)
  rock      pos, size: [w, h, d]
  asteroid  pos: [x, y, z], radius
  floor | road | water   points: polygon (ground surfaces: painted, not blocks)
Each staged block carries `from_plan` (the element id) so the plan can be staged again without duplicating blocks.
"""

import math

KINDS = ("wall", "platform", "block", "tree", "rock", "asteroid", "floor", "road", "water")


def check(plan: dict) -> dict:
    if not isinstance(plan, dict):
        raise ValueError("plan must be an object")
    out = {"size": [float(c) for c in (plan.get("size") or [20, 20])][:2], "elements": [], "cameras": []}
    for i, e in enumerate(plan.get("elements") or []):
        if e.get("kind") not in KINDS:
            raise ValueError(f"element {i}: kind is one of {', '.join(KINDS)}")
        e = dict(e)
        e.setdefault("id", f"pl{i}")
        out["elements"].append(e)
    for c in plan.get("cameras") or []:
        out["cameras"].append({"name": str(c.get("name") or "Camera"), "pos": [float(v) for v in c["pos"]][:3],
                               "target": [float(v) for v in c["target"]][:3], "fov": float(c.get("fov", 35))})
    return out


def _xyz(p, y=0.0):
    p = list(p)
    return [float(p[0]), float(p[1]), float(p[2])] if len(p) == 3 else [float(p[0]), y, float(p[1])]


def blocks(plan: dict) -> list:
    """Layout blocks ({name, shape, pos, size, rot_y, asset_id, from_plan}) for a plan's solid elements."""
    out = []
    for e in plan.get("elements") or []:
        k, eid, name = e["kind"], e["id"], e.get("name")
        if k == "wall":
            pts = e.get("points") or []
            h, t = float(e.get("height", 2.6)), float(e.get("thickness", 0.15))
            for i, (a, b) in enumerate(zip(pts, pts[1:])):
                dx, dz = b[0] - a[0], b[1] - a[1]
                L = math.hypot(dx, dz)
                if L < 1e-3:
                    continue
                out.append({"name": f"{name or 'Wall'} {i + 1}", "shape": "box",
                            "pos": [(a[0] + b[0]) / 2, 0.0, (a[1] + b[1]) / 2], "size": [L, h, t],
                            "rot_y": math.degrees(math.atan2(-dz, dx)), "from_plan": f"{eid}:{i}"})
        elif k == "platform":
            pts = e.get("points") or []
            if len(pts) >= 3:
                xs, zs = [p[0] for p in pts], [p[1] for p in pts]
                out.append({"name": name or "Platform", "shape": "box",
                            "pos": [(min(xs) + max(xs)) / 2, 0.0, (min(zs) + max(zs)) / 2],
                            "size": [max(xs) - min(xs), float(e.get("height", 0.3)), max(zs) - min(zs)], "rot_y": 0,
                            "from_plan": eid})
        elif k in ("block", "rock"):
            out.append({"name": name or k.title(), "shape": e.get("shape") or ("sphere" if k == "rock" else "box"),
                        "pos": _xyz(e["pos"]), "size": [float(c) for c in (e.get("size") or [1, 1, 1])],
                        "rot_y": float(e.get("rot_y", 0)), "asset_id": e.get("asset_id"), "from_plan": eid})
        elif k == "tree":
            h, r = float(e.get("height", 6.0)), float(e.get("crown", 1.8))
            p = _xyz(e["pos"])
            out.append({"name": f"{name or 'Tree'} trunk", "shape": "cylinder", "pos": p, "size": [0.35, h * 0.6, 0.35],
                        "rot_y": 0, "from_plan": f"{eid}:trunk"})
            out.append({"name": f"{name or 'Tree'} crown", "shape": "sphere", "pos": [p[0], h * 0.6 - r * 0.4, p[2]],
                        "size": [2 * r, 2 * r, 2 * r], "rot_y": 0, "from_plan": f"{eid}:crown", "asset_id": e.get("asset_id")})
        elif k == "asteroid":
            r = float(e.get("radius", 2.0))
            p = _xyz(e["pos"], 0.0)
            out.append({"name": name or "Asteroid", "shape": "sphere", "pos": [p[0], p[1] - r, p[2]],
                        "size": [2 * r, 2 * r, 2 * r], "rot_y": float(e.get("rot_y", 0)), "from_plan": eid})
    return out


def describe(plan: dict) -> str:
    """Words for the ground surfaces (floors, roads, water) a painter should know about."""
    bits = []
    for e in plan.get("elements") or []:
        if e["kind"] in ("floor", "road", "water"):
            pts = e.get("points") or []
            if pts:
                xs, zs = [p[0] for p in pts], [p[1] for p in pts]
                bits.append(f"{e.get('name') or e['kind']} ({e['kind']}) over x {min(xs):.0f}..{max(xs):.0f} m, "
                            f"z {min(zs):.0f}..{max(zs):.0f} m")
    return "; ".join(bits)
