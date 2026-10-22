"""Keyframe interpolation, easing and exposure (x-sheet) logic.

A key list is sorted by frame "f". The ease stored on a key shapes the segment that
starts at that key. Before the first key the first value holds; after the last key
the last value holds. "hold" keeps a key's value until the next key (a cut in timing).
"""

import bisect
import math


def ease(name: str, t: float) -> float:
    t = min(1.0, max(0.0, t))
    if name == "hold":
        return 0.0
    if name == "ease_in":
        return t * t
    if name == "ease_out":
        return 1 - (1 - t) * (1 - t)
    if name in ("ease_in_out", "smooth"):
        return t * t * (3 - 2 * t)
    return t


def lerp(a, b, t):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a + (b - a) * t
    if isinstance(a, list) and isinstance(b, list):
        return [lerp(x, y, t) for x, y in zip(a, b)]
    if isinstance(a, dict) and isinstance(b, dict):
        out = {}
        for k in set(a) | set(b):
            if k in a and k in b:
                out[k] = lerp(a[k], b[k], t)
            else:
                out[k] = a.get(k, b.get(k))
        return out
    return a if t < 1 else b


def segment(keys: list, f: float):
    """Return (k0, k1, eased t) bracketing frame f. k1 is None outside the keyed range."""
    if not keys:
        return None, None, 0.0
    frames = [k["f"] for k in keys]
    i = bisect.bisect_right(frames, f) - 1
    if i < 0:
        return keys[0], None, 0.0
    if i >= len(keys) - 1:
        return keys[-1], None, 0.0
    k0, k1 = keys[i], keys[i + 1]
    span = k1["f"] - k0["f"]
    t = (f - k0["f"]) / span if span else 1.0
    return k0, k1, ease(k0.get("ease", "linear"), t)


def track(keys: list, f: float, default=None, field: str = "v"):
    """Value of a simple track whose keys look like {f, v, ease}."""
    k0, k1, t = segment(keys, f)
    if k0 is None:
        return default
    if k1 is None:
        return k0[field]
    return lerp(k0[field], k1[field], t)


def keyed(keys: list, f: float, fields: list, defaults: dict):
    """Interpolate several fields of keys like camera keys {f, pos, target, fov, ease}."""
    k0, k1, t = segment(keys, f)
    out = dict(defaults)
    if k0 is None:
        return out
    for name in fields:
        a = k0.get(name, defaults.get(name))
        b = k1.get(name, a) if k1 else a
        out[name] = lerp(a, b, t) if k1 else a
    return out


def upsert_key(keys: list, key: dict) -> list:
    """Insert or replace the key at key['f'], keeping frame order."""
    keys = [k for k in keys if k["f"] != key["f"]]
    keys.append(key)
    keys.sort(key=lambda k: k["f"])
    return keys


def exposure(drawing_frames: list, f: int, cycle: dict | None = None):
    """Frame of the drawing exposed at frame f (x-sheet hold), or None.

    drawing_frames: sorted frames that have an approved drawing on the layer.
    cycle: {start, end, until, from}: after `end`, frames repeat the [start, end) range until `until`; with `from`,
    frames from `from` up to `start` repeat it too (a cycle drawn up close can run back through a whole approach).
    `after` delays the repetition: it covers [after, until) instead of [end, until). A list of such cycles applies the
    first one whose ranges contain f (e.g. a walk cycle interrupted by specially drawn frames).
    """
    for c in (cycle if isinstance(cycle, list) else [cycle] if cycle else []):  # a list: the first that applies
        if c.get("end", 0) > c.get("start", 0):
            start, end = c["start"], c["end"]
            until = c.get("until") or math.inf
            first, after = c.get("from"), c.get("after", end)
            if max(end, after) <= f < until or (first is not None and first <= f < start):
                f = start + (f - start) % (end - start)
                break
    i = bisect.bisect_right(drawing_frames, f) - 1
    return drawing_frames[i] if i >= 0 else None


def slots(start: int, end: int, step: int) -> list:
    """Drawing frames strictly between start and end on a cadence of `step` (ones, twos, threes)."""
    step = max(1, int(step))
    return list(range(start + step, end, step))
