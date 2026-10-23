"""Shot plans and acceptance criteria (docs/design.md "Shot plans").

A shot's intent has to survive from one director session to the next, and "done" has to be something that can be checked. The
plan is a small document on the shot (`shot["plan"]`), all of it optional and in plain words:

  purpose, composition, screen_direction, timing, layer_strategy   text
  beats       [{start, end, text}]            the story moments, by frame (the drawings are told the one that covers them)
  contacts    [{who, part, start, end, note}]  what must stay planted or touching (a foot, a hand)
  key_poses   [{frame, text}]                  the poses the acting turns on
  acceptance  [{id, text, kind, check, status, note, by, ts}]

An acceptance criterion is either `measured`, which the studio evaluates itself from the rig and the shot (no pixels: coverage,
direction, contacts, framing, duration), or `judged`, which only the person ticks (pass or fail, with a note): they own what
counts as done, so an agent can write the criterion and add a note and never tick it. `evaluate` answers every criterion with
pass / fail / unknown (a measured one) or pass / fail / open (a judged one) and one plain sentence why.

Another module can add a kind of check with `register_check` (the pixel review of a sequence of drawings registers "sequence"):
its function takes (ctx, check) and answers {"status": "pass" | "fail" | "unknown", "why": sentence, "at"?: frame}; `ctx` is a
`Ctx` (the shot, the store, the studio, `ctx.find(who)`, `ctx.span(check)`, `ctx.sample(a, b)`, `ctx.states()`). Until something
registers it, a "sequence" criterion reads unknown.
"""

import copy
import json
import math
import re
import secrets

from . import rig
from .errors import Forbidden, StudioError
from .store import now

FIELDS = ("purpose", "beats", "composition", "screen_direction", "contacts", "key_poses", "timing", "layer_strategy", "acceptance")
TEXT_FIELDS = ("purpose", "composition", "screen_direction", "timing", "layer_strategy")
TEXT_LIMIT = {"purpose": 600, "composition": 400, "screen_direction": 300, "timing": 400, "layer_strategy": 500}
ITEM_LIMIT = {"beats": 60, "contacts": 40, "key_poses": 80, "acceptance": 40}
LINE = 300          # a beat, a key pose, a criterion, a contact's note
NOTE = 500          # the note on a criterion
KINDS = ("measured", "judged")
STATUS = ("open", "pass", "fail")
PARTS = ("left foot", "right foot", "both feet", "left hand", "right hand", "both hands")
AREAS = {"frame": 0.0, "action_safe": 0.05, "title_safe": 0.10}   # inset of the area on each side (the Safe areas overlay; titles.TITLE_SAFE)
DIRECTIONS = {"right": "left to right", "left": "right to left", "toward": "toward the camera", "away": "away from the camera"}
SAMPLES = 240       # frames looked at in one check at most (a longer range is sampled evenly)

# What each kind of check measures and takes, in the words an error message teaches them with.
CHECK_HELP = {
    "coverage": "coverage: every frame shows an approved drawing (optional who, start, end)",
    "direction": "direction: who travels the way dir says as the camera sees it, dir = left, right, toward or away (optional start, end)",
    "contacts": "contacts: the plan's contacts hold, a foot or hand stays where it planted (or give who, part, start, end here)",
    "framing": "framing: who stays inside the area = frame, title_safe or action_safe (optional start, end)",
    "duration": "duration: the shot runs between min and max seconds",
    "sequence": "sequence: the drawn frames read well in a row (pixel review, optional question)",
}
ALIASES = {"screen_direction": "direction", "travel": "direction", "contact": "contacts", "planted": "contacts", "frame": "framing",
           "inside": "framing", "safe": "framing", "length": "duration", "runtime": "duration", "time": "duration",
           "drawn": "coverage", "drawings": "coverage", "complete": "coverage"}

CHECKS: dict = {}   # kind -> function(ctx, check) -> {"status", "why", "at"?}; filled in at the end of the module and by register_check
READS_THE_SHOT = ("direction", "contacts", "framing", "duration")   # answers that depend on the shot and its scene alone, so they can be kept


def register_check(kind: str, fn):
    """Teach the studio a kind of measured criterion (see the module docstring). Replaces the one with that name."""
    CHECKS[str(kind)] = fn
    CHECK_HELP.setdefault(str(kind), f"{kind}: a check of its own")


def check_types() -> list:
    return list(CHECK_HELP)


# --------------------------------------------------------------------------------------------------------------------
# Reading what was written
# --------------------------------------------------------------------------------------------------------------------
def _line(value, where: str, limit: int = LINE, required: bool = False, what: str = "") -> str:
    if value is None:
        value = ""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise StudioError(f"{where} is text")
    text = " ".join(str(value).split())
    if required and not text:
        raise StudioError(f"{where} needs words" + (f" ({what})" if what else ""))
    if len(text) > limit:
        raise StudioError(f"{where} is too long ({len(text)} characters; at most {limit}): say it shorter")
    return text


def _prose(value, where: str, limit: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise StudioError(f"{where} is text")
    text = "\n".join(" ".join(row.split()) for row in str(value).replace("\r", "").split("\n")).strip()
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    if len(text) > limit:
        raise StudioError(f"{where} is too long ({len(text)} characters; at most {limit}): say it shorter")
    return text


def _frame(value, where: str, required: bool = True):
    if value is None or value == "":
        if required:
            raise StudioError(f"{where} needs a frame number (0 is the first frame)")
        return None
    if isinstance(value, bool):
        raise StudioError(f"{where} must be a frame number")
    try:
        f = float(value)
    except (TypeError, ValueError):
        raise StudioError(f"{where} must be a frame number, not {value!r}") from None
    if not math.isfinite(f) or f < 0 or f > 1_000_000:
        raise StudioError(f"{where} must be a frame number from 0 up (0 is the first frame)")
    return int(round(f))


def _number(value, where: str, low: float = 0.0, high: float = 1e6):
    if isinstance(value, bool):
        raise StudioError(f"{where} must be a number")
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise StudioError(f"{where} must be a number, not {value!r}") from None
    if not math.isfinite(n) or n < low or n > high:
        raise StudioError(f"{where} must be a number from {low:g} to {high:g}")
    return n


def _list(value, key: str, example: str) -> list:
    if not isinstance(value, list):
        raise StudioError(f"{key} is a list like {example}")
    if len(value) > ITEM_LIMIT[key]:
        raise StudioError(f"{key} can hold {ITEM_LIMIT[key]} entries at most")
    return value


def _item(value, where: str, example: str) -> dict:
    if not isinstance(value, dict):
        raise StudioError(f"{where} is an object like {example}")
    return value


def part_name(value) -> str:
    """The canonical contact part for what was written: "left foot", "right hand", "both feet"..."""
    t = re.sub(r"[_\-]+", " ", str(value or "").lower()).strip()
    kind = "foot" if re.search(r"\b(foot|feet|ankle|sole|toes?|heel)\b", t) else "hand" if re.search(r"\b(hands?|wrist|fist|palm)\b", t) else None
    side = "left" if re.search(r"\b(left|l)\b", t) else "right" if re.search(r"\b(right|r)\b", t) else "both" if (
        re.search(r"\b(both|feet|hands)\b", t) or kind) else None
    if kind and side:
        return "both feet" if (side, kind) == ("both", "foot") else "both hands" if (side, kind) == ("both", "hand") else f"{side} {kind}"
    raise StudioError(f"part is one of {', '.join(PARTS)}")


def direction_word(value) -> str:
    """"left to right" / "right" -> "right"; "right to left" -> "left"; "toward the camera" -> "toward"; "away" -> "away"."""
    t = re.sub(r"[_\-]+", " ", str(value or "").lower())
    if re.search(r"\b(toward|towards|closer|approach\w*|into the camera|to camera)\b", t):
        return "toward"
    if re.search(r"\b(away|recede\w*|further|farther|into the distance)\b", t):
        return "away"
    if re.search(r"\bleft\b.*\bright\b|\bl2r\b|\bltr\b", t):
        return "right"
    if re.search(r"\bright\b.*\bleft\b|\br2l\b|\brtl\b", t):
        return "left"
    if re.search(r"\bright(ward)?s?\b", t):
        return "right"
    if re.search(r"\bleft(ward)?s?\b", t):
        return "left"
    raise StudioError("dir is left, right, toward or away: the way the character travels across the frame as the camera sees it")


def _check_help() -> str:
    return "; ".join(CHECK_HELP.values())


def normalize_check(raw, where: str = "check") -> dict:
    """A measured criterion's check as stored: {type, ...its parameters}. A bare word is the type."""
    if isinstance(raw, str):
        raw = {"type": raw}
    if not isinstance(raw, dict):
        raise StudioError(f"{where} is an object like {{\"type\": \"coverage\"}}. {_check_help()}")
    kind = re.sub(r"[\s\-]+", "_", str(raw.get("type") or raw.get("kind") or "").strip().lower())
    kind = ALIASES.get(kind, kind)
    if kind not in CHECK_HELP:
        raise StudioError(f"{where}.type is {kind!r}, which the studio cannot measure. {_check_help()}")
    out = {"type": kind}
    if raw.get("who") not in (None, ""):
        out["who"] = _line(raw["who"], f"{where}.who", 80)
    for edge in ("start", "end"):
        f = _frame(raw.get(edge), f"{where}.{edge}", required=False)
        if f is not None:
            out[edge] = f
    if "start" in out and "end" in out and out["end"] < out["start"]:
        raise StudioError(f"{where} ends before it starts")
    if kind == "direction":
        out["dir"] = direction_word(raw.get("dir") if raw.get("dir") is not None else raw.get("direction", raw.get("way")))
    elif kind == "contacts":
        if raw.get("part") not in (None, ""):
            out["part"] = part_name(raw["part"])
        if "part" in out and "who" not in out:
            raise StudioError(f"{where} names a part but not who (a contact is one character's foot or hand)")
        if raw.get("tolerance") not in (None, ""):
            out["tolerance"] = _number(raw["tolerance"], f"{where}.tolerance", 0.001, 2.0)
    elif kind == "framing":
        area = re.sub(r"[\s\-]+", "_", str(raw.get("area") or "frame").strip().lower())
        if area not in AREAS:
            raise StudioError(f"{where}.area is one of {', '.join(AREAS)}")
        out["area"] = area
    elif kind == "duration":
        for edge in ("min", "max"):
            if raw.get(edge) not in (None, ""):
                out[edge] = round(_number(raw[edge], f"{where}.{edge}", 0.0, 36000.0), 3)
        if "min" not in out and "max" not in out:
            raise StudioError(f"{where} needs min or max, in seconds: how long the shot should run")
        if "min" in out and "max" in out and out["max"] < out["min"]:
            raise StudioError(f"{where}.max is shorter than its min")
    elif kind not in ("coverage",):   # a check registered by another module may carry parameters of its own
        for k, v in raw.items():
            if k not in ("type", "kind", "who", "start", "end") and isinstance(v, (str, int, float, bool)):
                out[k] = _line(v, f"{where}.{k}", 200) if isinstance(v, str) else v
    return out


def _norm(text: str) -> str:
    return re.sub(r"[^\w]+", " ", str(text).lower()).strip()


def _new_id(taken) -> str:
    while True:
        i = f"acc_{secrets.token_hex(2)}"
        if i not in taken:
            return i


def _quote(text: str) -> str:
    return f"“{text if len(text) <= 60 else text[:59] + '…'}”"


# --------------------------------------------------------------------------------------------------------------------
# Changing a plan
# --------------------------------------------------------------------------------------------------------------------
def _beats(value) -> list:
    out = []
    for i, raw in enumerate(_list(value, "beats", '[{"start": 0, "end": 24, "text": "Hana notices the letter"}]')):
        b = _item(raw, f"beats[{i}]", '{"start": 0, "end": 24, "text": "..."}')
        start = _frame(b.get("start", b.get("frame")), f"beats[{i}].start")
        end = _frame(b.get("end"), f"beats[{i}].end", required=False)
        end = start if end is None else end
        if end < start:
            raise StudioError(f"beats[{i}] ends (frame {end}) before it starts (frame {start})")
        out.append({"start": start, "end": end, "text": _line(b.get("text"), f"beats[{i}].text", required=True, what="what happens in those frames")})
    return sorted(out, key=lambda b: (b["start"], b["end"]))


def _contacts(value) -> list:
    out = []
    for i, raw in enumerate(_list(value, "contacts", '[{"who": "Hana", "part": "left foot", "start": 0, "end": 40, "note": "pivots"}]')):
        c = _item(raw, f"contacts[{i}]", '{"who": "Hana", "part": "left foot", "start": 0, "end": 40}')
        entry = {"who": _line(c.get("who"), f"contacts[{i}].who", 80, required=True, what="the character")}
        try:
            entry["part"] = part_name(c.get("part"))
        except StudioError as e:
            raise StudioError(f"contacts[{i}].{e}") from None
        start = _frame(c.get("start"), f"contacts[{i}].start", required=False)
        end = _frame(c.get("end"), f"contacts[{i}].end", required=False)
        entry["start"] = 0 if start is None else start
        if end is not None:
            entry["end"] = end
            if end < entry["start"]:
                raise StudioError(f"contacts[{i}] ends (frame {end}) before it starts (frame {entry['start']})")
        if c.get("note"):
            entry["note"] = _line(c["note"], f"contacts[{i}].note")
        if c.get("tolerance") not in (None, ""):
            entry["tolerance"] = _number(c["tolerance"], f"contacts[{i}].tolerance", 0.001, 2.0)
        out.append(entry)
    return sorted(out, key=lambda c: (c["start"], c["who"].lower(), c["part"]))


def _key_poses(value) -> list:
    out = []
    for i, raw in enumerate(_list(value, "key_poses", '[{"frame": 24, "text": "Hana flinches back"}]')):
        k = _item(raw, f"key_poses[{i}]", '{"frame": 24, "text": "..."}')
        out.append({"frame": _frame(k.get("frame", k.get("f")), f"key_poses[{i}].frame"),
                    "text": _line(k.get("text"), f"key_poses[{i}].text", required=True, what="the pose")})
    return sorted(out, key=lambda k: k["frame"])


def _tick_word(status: str) -> str:
    return "passing" if status == "pass" else "not there yet" if status == "fail" else "open"


def _status(raw) -> str:
    st = str(raw).strip().lower()
    st = {"passed": "pass", "passes": "pass", "done": "pass", "ok": "pass", "yes": "pass", "failed": "fail", "fails": "fail", "no": "fail",
          "": "open", "none": "open", "unticked": "open", "null": "open", "pending": "open"}.get(st, st)
    if st not in STATUS:
        raise StudioError('status is "pass", "fail" or "open"')
    return st


def _criteria(old: list, value, by: str, changes: list) -> list:
    """The acceptance list after `value` is merged into it by id. An entry with an `id` changes that criterion (only the fields
    it names); one without adds a criterion (or finds the one with the same words); {id, remove: true} takes one away; criteria
    it does not mention stay. Only the person ticks a judged criterion, and removes or rewords one they ticked."""
    person = by == "user"
    items = copy.deepcopy(old or [])
    if value is None:
        if not person and any(x.get("status") in ("pass", "fail") for x in items):
            raise Forbidden("The person has ticked some criteria and owns them: you cannot clear the acceptance list. Remove the ones "
                            "that are yours one by one, with {id, remove: true}.")
        if items:
            changes.append("cleared the acceptance criteria")
        return []
    value = _list(value, "acceptance", '[{"text": "Hana reads as surprised", "kind": "judged"}]')
    for i, raw in enumerate(value):
        where = f"acceptance[{i}]"
        if isinstance(raw, str):
            raw = {"text": raw}   # a bare sentence is a judged criterion
        e = _item(raw, where, '{"text": "...", "kind": "measured" or "judged", "check": {"type": "coverage"}}')
        rid = str(e.get("id") or "").strip()
        item = next((x for x in items if x["id"] == rid), None) if rid else None
        if rid and item is None:
            raise StudioError(f"{where} has id {rid}, which this plan has no criterion with (leave id out to add a new one)")
        if e.get("remove"):
            if item is None:
                raise StudioError(f"{where}: to remove a criterion give its id")
            if not person and item.get("status") in ("pass", "fail"):
                raise Forbidden(f"The person ticked {_quote(item['text'])} and owns it: only they can remove it.")
            items.remove(item)
            changes.append(f"removed the criterion {_quote(item['text'])}")
            continue
        text = _line(e["text"], f"{where}.text", required=True, what="the criterion") if e.get("text") is not None else None
        if item is None:
            if text is None:
                raise StudioError(f"{where} needs text: what must be true for the shot to be done")
            item = next((x for x in items if _norm(x["text"]) == _norm(text)), None)   # the same words again: the same criterion
        if item is None:
            kind = str(e.get("kind") or ("measured" if e.get("check") else "judged")).strip().lower()
            if kind not in KINDS:
                raise StudioError(f"{where}.kind is measured (the studio checks it itself) or judged (the person ticks it)")
            item = {"id": _new_id({x["id"] for x in items}), "text": text, "kind": kind, "status": "open"}
            if kind == "measured":
                if not e.get("check"):
                    raise StudioError(f"{where} is measured, so it needs a check, e.g. {{\"type\": \"coverage\"}}. {_check_help()}")
                item["check"] = normalize_check(e["check"], f"{where}.check")
            elif e.get("check"):
                raise StudioError(f"{where} is judged: the person ticks it, so it has no check (drop the check or make it measured)")
            items.append(item)
            changes.append(f"added the {kind} criterion {_quote(text)}")
        else:
            before = (item["text"], item["kind"], item.get("check"))
            if text is not None:
                item["text"] = text
            if e.get("kind") is not None:
                kind = str(e["kind"]).strip().lower()
                if kind not in KINDS:
                    raise StudioError(f"{where}.kind is measured (the studio checks it itself) or judged (the person ticks it)")
                item["kind"] = kind
            if item["kind"] == "judged":
                if e.get("check"):
                    raise StudioError(f"{where} is judged: the person ticks it, so it has no check")
                item.pop("check", None)
            elif e.get("check") is not None:
                item["check"] = normalize_check(e["check"], f"{where}.check")
            elif "check" not in item:
                raise StudioError(f"{where} is measured, so it needs a check. {_check_help()}")
            if (item["text"], item["kind"], item.get("check")) != before:
                if item.get("status") in ("pass", "fail"):   # the tick was for the old words
                    item["status"] = "open"
                    item.pop("by", None)
                    item.pop("ts", None)
                    changes.append(f"changed {_quote(item['text'])}, which clears the tick it had")
                else:
                    changes.append(f"changed the criterion {_quote(item['text'])}")
        if "note" in e:
            note = _line(e["note"], f"{where}.note", NOTE)
            if note != item.get("note", ""):
                if note:
                    item["note"], item["note_by"] = note, by
                    changes.append(f"noted {_quote(item['text'])}")
                else:
                    item.pop("note", None)
                    item.pop("note_by", None)
        if e.get("status") is not None:
            st = _status(e["status"])
            if item["kind"] != "judged":
                if st != "open":
                    raise StudioError(f"{_quote(item['text'])} is measured: the studio decides whether it passes, there is nothing to tick")
            elif st != item.get("status", "open"):
                if not person:
                    raise Forbidden("Only the person can tick a judged criterion: they own what counts as done. Add a note to it saying "
                                    "what you saw (note), tell them what to look at, and leave the tick to them.")
                item["status"] = st
                if st == "open":
                    item.pop("by", None)
                    item.pop("ts", None)
                    changes.append(f"cleared the tick of {_quote(item['text'])}")
                else:
                    item["by"], item["ts"] = by, now()
                    changes.append(f"ticked {_quote(item['text'])} as {_tick_word(st)}")
    return items


def clear(old: dict | None, by: str) -> tuple:
    if old and not by == "user" and any(x.get("status") in ("pass", "fail") for x in old.get("acceptance") or []):
        raise Forbidden("The person has ticked some of this plan's criteria and owns them: you cannot clear the plan. Change its other "
                        "fields one by one.")
    return None, (["cleared the plan"] if old else [])


def merge(old: dict | None, incoming, by: str = "user") -> tuple:
    """(the plan after `incoming` is merged into `old` by field, [what changed, in plain words]). A field given replaces that
    field (an empty one takes it away); the others stay; `acceptance` is merged by criterion id. None clears the whole plan."""
    if incoming is None:
        return clear(old, by)
    if not isinstance(incoming, dict):
        raise StudioError(f"plan is an object whose fields are {', '.join(FIELDS)}")
    unknown = [k for k in incoming if k not in FIELDS]
    if unknown:
        raise StudioError(f"the plan has no {', '.join(repr(k) for k in unknown)}; its fields are {', '.join(FIELDS)}")
    plan = copy.deepcopy(old or {})
    changes = []
    for key, value in incoming.items():
        had = plan.get(key)
        if key == "acceptance":
            items = _criteria(plan.get("acceptance"), value, by, changes)
            if items:
                plan["acceptance"] = items
            else:
                plan.pop("acceptance", None)
            continue
        if key in TEXT_FIELDS:
            new = _prose(value, key, TEXT_LIMIT[key])
        elif value is None or value == []:
            new = []
        else:
            new = {"beats": _beats, "contacts": _contacts, "key_poses": _key_poses}[key](value)
        if new:
            plan[key] = new
        else:
            plan.pop(key, None)
        if new != (had or ("" if key in TEXT_FIELDS else [])):
            label = key.replace("_", " ")
            changes.append(f"{label} ({len(new)})" if new and key not in TEXT_FIELDS else label if new else f"{label} cleared")
    return (plan or None), changes


# --------------------------------------------------------------------------------------------------------------------
# What the drawings are told
# --------------------------------------------------------------------------------------------------------------------
def moment_at(shot: dict, frame: int) -> str:
    """The words of the story moment a frame belongs to: the beat that covers it (the narrowest, then the latest), else ''."""
    beats = [b for b in (shot.get("plan") or {}).get("beats") or [] if b["start"] <= frame <= b["end"]]
    if not beats:
        return ""
    best = min(beats, key=lambda b: (b["end"] - b["start"], -b["start"]))
    text = " ".join(str(best["text"]).split())
    return text if len(text) <= 240 else text[:239] + "…"


# --------------------------------------------------------------------------------------------------------------------
# Measuring
# --------------------------------------------------------------------------------------------------------------------
def _runs(frames, limit: int = 3, gap: int = 1) -> str:
    """"frames 40–51, 60" for a set of frames (at most `limit` runs, then …); frames `gap` apart (a long stretch is sampled) run on."""
    runs = []
    for f in sorted(set(frames)):
        if runs and f - runs[-1][1] <= gap:
            runs[-1][1] = f
        else:
            runs.append([f, f])
    shown = [str(a) if a == b else f"{a}–{b}" for a, b in runs[:limit]]
    return ("frame " if len(runs) == 1 and runs[0][0] == runs[0][1] else "frames ") + ", ".join(shown) + ("…" if len(runs) > limit else "")


def _cm(m: float) -> str:
    return f"{m * 100:.1f} cm" if m < 0.1 else f"{m * 100:.0f} cm" if m < 1 else f"{m:.1f} m"


def _moved(m: float) -> str:
    """How far something moved, for a contact that held: 'less than 1 mm', '4 mm', '1.2 cm'."""
    return "less than 1 mm" if m < 0.001 else f"{m * 1000:.0f} mm" if m < 0.01 else _cm(m)


def _names(members) -> str:
    names = [m["name"] for m in members]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


class Ctx:
    """What a check may look at: the shot as the studio works on it (a shot of a scene is resolved), the store and the studio
    it came from (the pixel checks need them), the frame states of the cel layers (`states()`, worked out once and on demand)
    and the rig's poses and cameras by frame (kept, since several checks look at the same frames)."""

    def __init__(self, shot: dict, store=None, studio=None, states=None):
        self.shot, self.store, self.studio, self._states_fn, self._states = shot, store, studio, states, None
        self.memo = None   # a dict that keeps the answers of the checks that only read the shot (the studio keeps it per revision)
        self.W, self.H = int(shot.get("width", 1920)), int(shot.get("height", 1080))
        self.duration, self.fps = int(shot.get("duration", 0)), shot.get("fps", 24)
        self._world, self._cam, self._sole = {}, {}, {}

    def states(self) -> dict:
        if self._states is None:
            self._states = self._states_fn() if self._states_fn else {}
        return self._states

    def find(self, who):
        """(cast member, '') for a name or id; (None, a sentence) when there is none (or, without a name, not just one)."""
        cast = self.shot.get("cast") or []
        if who:
            w = str(who).strip().lower()
            hit = (next((m for m in cast if m["id"].lower() == w), None) or next((m for m in cast if m["name"].strip().lower() == w), None)
                   or next((m for m in cast if w in m["name"].strip().lower().split()), None))
            if hit:
                return hit, ""
            return None, f"Nobody called “{who}” is cast in this shot yet" + (f" (cast: {_names(cast)})." if cast else ".")
        if len(cast) == 1:
            return cast[0], ""
        if not cast:
            return None, "Nobody is cast in this shot yet."
        return None, f"Say who: this shot has {_names(cast)} (the criterion's who)."

    def span(self, check: dict):
        """(first, last) frame a check looks at, inside the shot; (None, None) when that is nothing."""
        a = max(0, int(check.get("start", 0)))
        b = min(self.duration - 1, int(check.get("end", self.duration - 1)))
        return (a, b) if a <= b else (None, None)

    def sample(self, a: int, b: int, limit: int = SAMPLES) -> list:
        step = max(1, math.ceil((b - a + 1) / limit))
        frames = list(range(a, b + 1, step))
        if frames[-1] != b:
            frames.append(b)
        return frames

    def world(self, member: dict, f: int) -> dict:
        key = (member["id"], f)
        if key not in self._world:
            self._world[key] = rig.solve(rig.evaluate(member.get("keys") or [], f), member.get("body"))
        return self._world[key]

    def camera(self, f: int) -> dict:
        if f not in self._cam:
            self._cam[f] = rig.camera_at(self.shot, f)
        return self._cam[f]

    def sole(self, member: dict) -> dict:
        if member["id"] not in self._sole:
            self._sole[member["id"]] = rig.foot_sole(member.get("body"))
        return self._sole[member["id"]]

    @staticmethod
    def scale(member: dict) -> float:
        """How big the character is next to a 1.7 m person: tolerances grow and shrink with it."""
        return rig.body_shape(member.get("body"))["h"] / 1.7


def _result(status: str, why: str, at: int | None = None) -> dict:
    return {"status": status, "why": why, **({"at": at} if at is not None else {})}


def check_coverage(ctx: Ctx, check: dict) -> dict:
    """Every frame of the cast's drawing layers shows an approved drawing that still fits the pose (drawn, or held where the rig
    has not moved on); a frame with nothing, with a drawing still on its way, or with one the rig has left behind, is a gap."""
    shot = ctx.shot
    who = None
    if check.get("who"):
        who, why = ctx.find(check["who"])
        if who is None:
            return _result("unknown", why)
    a, b = ctx.span(check)
    if a is None:
        return _result("unknown", "The frames asked for are outside the shot.")
    layers = [l for l in shot.get("layers") or [] if l.get("kind") == "cel" and l.get("visible", True) and l.get("cast_id")
              and (who is None or l["cast_id"] == who["id"])]
    if not layers:
        return _result("unknown", "There is no drawing layer to cover yet" + (f" for {who['name']}." if who else ": nobody is cast in this shot."))
    states = ctx.states()
    gaps, bad, total = [], [], 0
    for layer in layers:
        row = (states.get(layer["id"]) or {}).get("states")
        if row is None:
            continue
        member = next((m for m in shot.get("cast") or [] if m["id"] == layer.get("cast_id")), None)
        name = (member or {}).get("name") or layer["name"]
        if layer.get("part"):
            name += f" ({layer['part']})"
        total += 1
        empty = [f for f in range(a, b + 1) if f < len(row) and row[f] == "empty"]
        stale = [f for f in range(a, b + 1) if f < len(row) and row[f] == "stale"]
        waiting = [f for f in range(a, b + 1) if f < len(row) and row[f] in ("review", "running", "queued", "waiting", "previs", "failed")]
        outdated = [f for f in range(a, b + 1) if f < len(row) and row[f] == "outdated"]
        if empty or stale or waiting or outdated:
            bits = []
            for frames, what in ((empty, "with no drawing"), (waiting, "waiting for a drawing or its approval"),
                                 (stale, "showing a drawing the pose has left behind"),
                                 (outdated, "with a drawing made before its pose, key or design changed")):
                if frames:
                    bits.append(f"{len(frames)} frame{'s' if len(frames) != 1 else ''} {what} ({_runs(frames)})")
            gaps.append(f"{name}: " + ", ".join(bits))
            bad += empty + waiting + stale + outdated
    if not total:
        return _result("unknown", "The studio has no frame states for the drawing layers yet.")
    if not gaps:
        names = _names([m for m in shot.get("cast") or [] if any(l["cast_id"] == m["id"] for l in layers)])
        return _result("pass", f"Every frame from {a} to {b} of {names} shows an approved drawing.")
    return _result("fail", "; ".join(gaps[:3]) + (f"; and {len(gaps) - 3} more layers" if len(gaps) > 3 else "") + ".", min(bad))


def check_direction(ctx: Ctx, check: dict) -> dict:
    """The character's travel across the shot, in the camera's own terms: the pelvis' movement along the camera's right (summed
    frame by frame, so a turning or moving camera is followed) and along its forward axis. A dolly past someone who stands still
    is no travel."""
    member, why = ctx.find(check.get("who"))
    if member is None:
        return _result("unknown", why)
    a, b = ctx.span(check)
    if a is None or b <= a:
        return _result("unknown", "The check needs a stretch of at least two frames inside the shot.")
    frames = ctx.sample(a, b)
    pts = {f: ctx.world(member, f)["pelvis"]["pos"] for f in frames}
    right_m = fwd_m = 0.0
    for f0, f1 in zip(frames, frames[1:]):
        r, _u, fw = rig.camera_basis(ctx.camera(f0))
        d = [pts[f1][i] - pts[f0][i] for i in range(3)]
        right_m += sum(d[i] * r[i] for i in range(3))
        fwd_m += sum(d[i] * fw[i] for i in range(3))
    want = check.get("dir") or "right"
    travel = {"right": right_m, "left": -right_m, "toward": -fwd_m, "away": fwd_m}[want]
    other_key = ("toward" if fwd_m < 0 else "away") if want in ("right", "left") else ("right" if right_m > 0 else "left")
    other = abs(fwd_m) if want in ("right", "left") else abs(right_m)
    need = max(0.2, 0.15 * rig.body_shape(member.get("body"))["h"])
    name, goes = member["name"], DIRECTIONS[want]
    if travel >= need:
        extra = f" (and {other:.1f} m {DIRECTIONS[other_key]})" if other >= need else ""
        return _result("pass", f"{name} travels {travel:.1f} m {goes} between frames {a} and {b}{extra}.")
    if travel <= -need:
        opposite = {"right": "left", "left": "right", "toward": "away", "away": "toward"}[want]
        return _result("fail", f"{name} travels {-travel:.1f} m {DIRECTIONS[opposite]}, the other way from {goes}, between frames {a} and {b}.")
    if other >= need:
        return _result("fail", f"{name} moves mostly {DIRECTIONS[other_key]} ({other:.1f} m) between frames {a} and {b}; "
                               f"{goes} only {abs(travel):.1f} m, less than the {need:.1f} m it takes to read as travel.")
    return _result("fail", f"{name} hardly travels between frames {a} and {b} ({max(abs(travel), other):.1f} m), so there is no screen direction to read.")


def _foot(ctx: Ctx, member: dict, side: str, a: int, b: int, tol: float) -> dict:
    """How a foot that is planted at frame a behaves to frame b. The floor under it is its lowest sole corner at a. A corner within
    12 mm of that height is touching; the planted spot drifts by how the touching corners shared by two frames in a row move
    (a foot rolling heel to toe, lifting its heel or pivoting does not slide; a foot that glides does). A frame where no corner
    touches is a lift."""
    sole, s = ctx.sole(member), ctx.scale(member)
    eps, step = 0.012 * s, 1 if b - a <= SAMPLES else 2

    def corners(f):
        return rig.sole_corners(ctx.world(member, f), side, sole)

    prev = corners(a)
    floor = min(c[1] for c in prev)
    prev_touch = [c[1] - floor <= eps for c in prev]
    drift, worst, worst_at, lift, lift_at = [0.0, 0.0], 0.0, a, 0.0, a
    for f in sorted(set(list(range(a + 1, b + 1, step)) + [b])):
        cur = corners(f)
        touch = [c[1] - floor <= eps for c in cur]
        if not any(touch):
            up = min(c[1] for c in cur) - floor
            if up > lift:
                lift, lift_at = up, f
        else:
            same = [i for i in range(4) if touch[i] and prev_touch[i]]
            if same:
                for k, axis in enumerate((0, 2)):
                    drift[k] += sum(cur[i][axis] for i in same) / len(same) - sum(prev[i][axis] for i in same) / len(same)
                slid = math.hypot(*drift)
                if slid > worst:
                    worst, worst_at = slid, f
        prev, prev_touch = cur, touch
    return {"slide": worst, "slide_at": worst_at, "lift": lift, "lift_at": lift_at, "tol": tol}


def _hand(ctx: Ctx, member: dict, side: str, a: int, b: int, tol: float) -> dict:
    """How a hand that is on something at frame a behaves to frame b: the wrist stays where it was."""
    p0 = ctx.world(member, a)[f"{side}_wrist"]["pos"]
    worst, at = 0.0, a
    for f in ctx.sample(a, b):
        p = ctx.world(member, f)[f"{side}_wrist"]["pos"]
        d = math.dist(p, p0)
        if d > worst:
            worst, at = d, f
    return {"slide": worst, "slide_at": at, "lift": 0.0, "lift_at": a, "tol": tol}


def measure_contact(ctx: Ctx, contact: dict) -> dict:
    """One contact of the plan: {status, why, at?}. 'both feet' is two contacts; every one must hold."""
    member, why = ctx.find(contact.get("who"))
    if member is None:
        return _result("unknown", why)
    a = max(0, int(contact.get("start", 0)))
    b = min(ctx.duration - 1, int(contact.get("end", ctx.duration - 1)))
    if b <= a:
        return _result("unknown", f"{member['name']}'s {contact['part']} contact needs a stretch of at least two frames inside the shot.")
    s = ctx.scale(member)
    parts = [("left", "foot"), ("right", "foot")] if contact["part"] == "both feet" else [("left", "hand"), ("right", "hand")] \
        if contact["part"] == "both hands" else [tuple(contact["part"].split())]
    fails, drift = [], 0.0
    for side, kind in parts:
        letter = side[0]
        tol = float(contact.get("tolerance") or (0.03 if kind == "foot" else 0.04) * s)
        got = (_foot if kind == "foot" else _hand)(ctx, member, letter, a, b, tol)
        what = f"{member['name']}'s {side} {kind}"
        if got["lift"] > tol:
            fails.append(_result("fail", f"{what} leaves the floor by {_cm(got['lift'])} at frame {got['lift_at']}, though it should stay down from "
                                         f"{a} to {b}.", got["lift_at"]))
        elif got["slide"] > tol:
            verb = "slides" if kind == "foot" else "moves"
            fails.append(_result("fail", f"{what} {verb} {_cm(got['slide'])} by frame {got['slide_at']}, though it should stay put from {a} to "
                                         f"{b} (allowed {_cm(tol)}).", got["slide_at"]))
        else:
            drift = max(drift, got["slide"])
    if fails:
        return _result("fail", " ".join(r["why"] for r in fails), fails[0]["at"])
    kind = parts[0][1]
    who = f"{member['name']}'s {'feet' if kind == 'foot' else 'hands'} stay" if len(parts) == 2 else f"{member['name']}'s {contact['part']} stays"
    return _result("pass", f"{who} put from frame {a} to {b} (moved {'less than 1 mm' if drift < 0.001 else 'at most ' + _moved(drift)}).")


def check_contacts(ctx: Ctx, check: dict) -> dict:
    """The plan's contacts (all of them, or one character's with `who`), or the single contact the check names itself."""
    if check.get("who") and check.get("part"):
        contacts = [{k: check[k] for k in ("who", "part", "start", "end", "tolerance") if k in check}]
    else:
        contacts = list((ctx.shot.get("plan") or {}).get("contacts") or [])
        if check.get("who"):
            member, why = ctx.find(check["who"])
            if member is None:
                return _result("unknown", why)
            contacts = [c for c in contacts if ctx.find(c.get("who"))[0] is member]
    if not contacts:
        return _result("unknown", "The plan lists no contact to measure. Add one to the plan's contacts: who, which foot or hand "
                                  "(part), and the frames it must stay put (start, end).")
    results = [measure_contact(ctx, c) for c in contacts]
    failed = [r for r in results if r["status"] == "fail"]
    if failed:
        return _result("fail", " ".join(r["why"] for r in failed[:3]) + (f" And {len(failed) - 3} more." if len(failed) > 3 else ""), failed[0].get("at"))
    unknown = [r for r in results if r["status"] == "unknown"]
    if unknown:
        return _result("unknown", " ".join(r["why"] for r in unknown[:2]))
    return _result("pass", " ".join(r["why"] for r in results[:3]) + (f" And {len(results) - 3} more hold." if len(results) > 3 else ""))


def check_framing(ctx: Ctx, check: dict) -> dict:
    cast = ctx.shot.get("cast") or []
    if check.get("who"):
        member, why = ctx.find(check["who"])
        if member is None:
            return _result("unknown", why)
        members = [member]
    else:
        members = cast
        if not members:
            return _result("unknown", "Nobody is cast in this shot yet.")
    a, b = ctx.span(check)
    if a is None:
        return _result("unknown", "The frames asked for are outside the shot.")
    area = check.get("area") or "frame"
    inset = AREAS[area]
    x0, y0, x1, y1 = ctx.W * inset, ctx.H * inset, ctx.W * (1 - inset), ctx.H * (1 - inset)
    tol = 0.004 * ctx.W
    area_words = {"frame": "the frame", "action_safe": "the action-safe area", "title_safe": "the title-safe area"}[area]
    problems = []
    for m in members:
        bad, worst, side = [], 0.0, ""
        for f in ctx.sample(a, b):
            box = rig.screen_bounds(ctx.shot, m, f, ctx.W, ctx.H)
            if box is None:
                bad.append(f)
                if worst < 1e9:
                    worst, side = 1e9, "out of sight"
                continue
            over = {"on the left": x0 - box[0], "on the right": box[2] - x1, "at the top": y0 - box[1], "at the bottom": box[3] - y1}
            edge, amount = max(over.items(), key=lambda kv: kv[1])
            if amount > tol:
                bad.append(f)
                if amount > worst:
                    worst, side = amount, edge
        if bad:
            if side == "out of sight":
                how = "is out of sight (behind the camera)"
            else:
                tall = side in ("at the top", "at the bottom")
                how = f"leaves {area_words} {side} (by {worst / (ctx.H if tall else ctx.W) * 100:.0f}% of the frame {'height' if tall else 'width'})"
            problems.append((bad[0], f"{m['name']} {how} at {_runs(bad, gap=max(1, math.ceil((b - a + 1) / SAMPLES)))}."))
    if problems:
        return _result("fail", " ".join(p[1] for p in problems[:3]), min(p[0] for p in problems))
    who = members[0]["name"] if len(members) == 1 else _names(members)
    return _result("pass", f"{who} {'stays' if len(members) == 1 else 'stay'} inside {area_words} from frame {a} to {b}.")


def check_duration(ctx: Ctx, check: dict) -> dict:
    secs = ctx.duration / ctx.fps
    lo, hi = check.get("min"), check.get("max")
    if lo is None and hi is None:
        return _result("unknown", "The check needs min or max, in seconds.")
    want = f"between {lo:g} and {hi:g} s" if lo is not None and hi is not None else f"at least {lo:g} s" if lo is not None else f"at most {hi:g} s"
    if (lo is not None and secs < lo - 0.5 / ctx.fps) or (hi is not None and secs > hi + 0.5 / ctx.fps):
        return _result("fail", f"The shot runs {secs:.2f} s ({ctx.duration} frames), but the criterion asks for {want}.")
    return _result("pass", f"The shot runs {secs:.2f} s ({ctx.duration} frames), {want}.")


def check_sequence(ctx: Ctx, check: dict) -> dict:
    return _result("unknown", "Reviewing the drawn frames as a sequence is not available in this studio yet.")


CHECKS.update({"coverage": check_coverage, "direction": check_direction, "contacts": check_contacts, "framing": check_framing,
               "duration": check_duration, "sequence": check_sequence})


# --------------------------------------------------------------------------------------------------------------------
# The answer
# --------------------------------------------------------------------------------------------------------------------
def evaluate_item(item: dict, ctx: Ctx) -> dict:
    """One criterion as answered: {id, text, kind, status: pass | fail | unknown | open, why, at?, note?, by?, ts?}."""
    base = {"id": item["id"], "text": item["text"], "kind": item["kind"]}
    if item.get("note"):
        base["note"] = item["note"]
    if item["kind"] == "judged":
        st = item.get("status") or "open"
        note = f": {item['note']}" if item.get("note") else "."
        why = {"open": "Waiting for the person to judge it." + (f" The note so far: {item['note']}" if item.get("note") else ""),
               "pass": "The person judged this passing" + note, "fail": "The person judged this not there yet" + note}[st]
        return {**base, "status": st, "why": why, **({"by": item["by"], "ts": item["ts"]} if st != "open" and item.get("by") else {})}
    check = item.get("check") or {}
    fn = CHECKS.get(check.get("type"))
    if fn is None:
        return {**base, "status": "unknown", "why": f"The studio cannot measure a {check.get('type')!r} check."}
    key = json.dumps(check, sort_keys=True) if ctx.memo is not None and check.get("type") in READS_THE_SHOT else None
    if key is not None and key in ctx.memo:
        return {**base, **ctx.memo[key]}
    try:
        got = fn(ctx, check)
        if not isinstance(got, dict) or got.get("status") not in ("pass", "fail", "unknown"):   # (a check registered by another module)
            got = _result("unknown", f"The {check.get('type')} check did not answer pass, fail or unknown.")
    except Exception as e:  # noqa: BLE001 - one broken check must not take the others down
        return {**base, **_result("unknown", f"The studio could not measure this ({type(e).__name__}: {e}).")}
    got = {**got, "why": str(got.get("why") or "")}
    if key is not None:
        ctx.memo[key] = got
    return {**base, **got}


def evaluate(shot: dict, ctx: Ctx) -> dict:
    """The acceptance criteria of a shot's plan, measured: {done, summary, counts, criteria: [...]}. `done` is every criterion
    passing (and at least one). Nothing here starts a model turn or reads a picture."""
    plan = shot.get("plan") or {}
    criteria = [evaluate_item(x, ctx) for x in plan.get("acceptance") or []]
    counts = {k: sum(1 for c in criteria if c["status"] == k) for k in ("pass", "fail", "unknown", "open")}
    return {"done": bool(criteria) and counts["pass"] == len(criteria), "summary": summary(criteria, counts, bool(plan)),
            "counts": counts, "criteria": criteria}


def summary(criteria: list, counts: dict, has_plan: bool = True) -> str:
    n = len(criteria)
    if not n:
        return ("The plan has no acceptance criteria yet, so nothing says when this shot is done: add some (shot_update, plan.acceptance)."
                if has_plan else "This shot has no plan yet: write its purpose, beats, contacts and acceptance criteria (shot_update, plan).")
    bits = [f"{counts['pass']} of {n} pass"]
    if counts["fail"]:
        bits.append(f"{counts['fail']} fail{'s' if counts['fail'] == 1 else ''}")
    if counts["unknown"]:
        bits.append(f"{counts['unknown']} cannot be measured yet")
    if counts["open"]:
        bits.append(f"{counts['open']} wait{'s' if counts['open'] == 1 else ''} for the person to judge")
    return ("Done: " if counts["pass"] == n else "") + ", ".join(bits) + "."
