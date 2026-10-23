"""The screenplay of a project (docs/design.md "Script"): Fountain text turned into elements with stable ids, scenes and a
summary, and the rule that says whether something made from a line is still current. Pure functions: nothing here touches the
store.

Fountain (fountain.io) is plain-text screenplay markup, so a script can be typed, pasted or dictated anywhere:

    INT. KITCHEN - NIGHT                  a line starting INT. / EXT. / EST. / I/E begins a scene (".SNOW" forces one;
                                          "#12A#" at the end numbers it)
    Mara sits at the table.               anything else is action
                                          (blank lines separate the elements)
    MARA                                  a line in capitals with words under it is a character cue ("@Mara" forces one,
    (whispering)                          "MARA (V.O.)" adds an extension)
    I never wanted this.                  a (parenthetical) says how the next words are said; the rest is dialogue
    CUT TO:                               capitals ending in TO: (or "> text") is a transition
    [[a note for the director]]           notes stay out of the elements' text

An **element** is {id, kind, text, scene, line, end_line} (+ character, delivery, ext, dual, notes, depth). Its id is
`s<scene>.<k>.<hash>` (`.<n>` when the same words stand twice in one scene): the scene's number, a letter for the kind
(h heading, a action, c character, p parenthetical, d dialogue, t transition, e centered, l lyrics, s section, y synopsis,
n note) and a hash of the words. Editing a line therefore gives that line a new id and leaves every other line's alone, and
inserting lines changes nothing else either. A scene's number is the ordinal of its heading, or the number the writer typed.

Things made from a line carry `source = {project_id, element_id, text}`. `resolve` says whether such a source still stands:
`ok` (the line is there), `moved` (the same words stand in another scene: scenes were renumbered), `changed` (the line is
gone and a similar one stands where it was: `now`) or `removed`.
"""

import difflib
import hashlib
import re

KIND_LETTER = {"heading": "h", "action": "a", "character": "c", "parenthetical": "p", "dialogue": "d", "transition": "t",
               "centered": "e", "lyrics": "l", "section": "s", "synopsis": "y", "note": "n"}
MAX_CHARS = 1_000_000          # one script, one megabyte of text
SOURCE_TEXT = 1200             # how much of a line a source remembers
TITLE_KEYS = {"title", "credit", "author", "authors", "source", "draft date", "date", "contact", "copyright", "notes",
              "revision", "watermark", "font", "tl", "tc", "tr", "bl", "bc", "br", "format"}
ID_RE = re.compile(r"^s([A-Za-z0-9-]+)\.([a-z])\.([0-9a-f]{8})(?:\.(\d+))?$")

_HEADING = re.compile(r"^(?:int\.?/ext|int/ext|i/e|interior|exterior|int|ext|est)(?:\.|\s)", re.I)   # INTERIOR. and EXTERIOR. too: easier to dictate
_HEADING_PREFIX = re.compile(r"^(int\.?/ext|i/e|interior|exterior|int|ext|est)\b[.\s]*", re.I)
_NUMBER = re.compile(r"\s*#([A-Za-z0-9.\-]+)#\s*$")
_TIME = re.compile(r"\b(day|night|morning|afternoon|evening|dawn|dusk|sunrise|sunset|noon|midnight|later|continuous|same|"
                   r"twilight|moments|next)\b", re.I)
_TRANSITION = re.compile(r"^(?:[A-Z0-9 .'\-/,&]+ TO:|FADE IN:?|FADE OUT\.?|FADE TO (?:BLACK|WHITE)\.?|CUT TO BLACK\.?)$")
_PAREN = re.compile(r"^\(.*\)$")
_NOTE = re.compile(r"\[\[(.*?)\]\]", re.S)
_DASH = re.compile(r"\s+[-–—]\s+")


# Text ---------------------------------------------------------------------------------------------------------------------
def norm(text) -> str:
    """Words as compared: whitespace collapsed (re-wrapping a line changes nothing)."""
    return " ".join(str(text or "").split())


def clean(text) -> str:
    """Script text as stored: one kind of line end, no byte-order mark, no NUL."""
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n").replace("﻿", "").replace("\x00", "")
    return text


def digest(kind: str, text: str) -> str:
    return hashlib.sha1(f"{KIND_LETTER[kind]}\x1f{norm(text)}".encode("utf-8")).hexdigest()[:8]


def source_text(text) -> str:
    return norm(text)[:SOURCE_TEXT]


def token(number: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", str(number)).strip("-") or "0"


# Parsing ------------------------------------------------------------------------------------------------------------------
def _unboneyard(text: str) -> str:
    """/* comments */ removed, their line breaks kept so line numbers stay true."""
    return re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)


def _title_page(lines: list) -> tuple:
    """({key: value}, index of the first line after the title page). The title page is the block at the very top whose first
    line is a known `Key: value`."""
    m = re.match(r"^([A-Za-z][A-Za-z ]*?)\s*:\s*(.*)$", lines[0]) if lines else None
    if not m or m.group(1).lower() not in TITLE_KEYS:
        return {}, 0
    meta, key, i = {}, None, 0
    while i < len(lines) and lines[i].strip():
        m = re.match(r"^([A-Za-z][A-Za-z ]*?)\s*:\s*(.*)$", lines[i])
        if m and not lines[i][:1].isspace():
            key = m.group(1).lower()
            meta[key] = m.group(2).strip()
        elif key:
            meta[key] = (meta[key] + "\n" + lines[i].strip()).strip()
        i += 1
    return meta, i


def _is_cue(line: str) -> bool:
    """A natural character cue: capitals (extensions in brackets may be lower case), at least one letter."""
    s = line.strip().rstrip("^").strip()
    base = re.sub(r"\s*\(.*?\)", "", s).strip()
    return bool(base) and any(c.isalpha() for c in base) and base == base.upper() and not _TRANSITION.match(base) \
        and not base.endswith(":") and not _HEADING.match(s)


def _cue(line: str) -> tuple:
    """(as shown, name, extension, dual) of a cue line."""
    s = line.strip()
    if s.startswith("@"):
        s = s[1:].strip()
    dual = s.endswith("^")
    s = s.rstrip("^").strip()
    ext = " ".join(re.findall(r"\((.*?)\)", s)).strip()
    name = re.sub(r"\s*\(.*?\)", "", s).strip()
    return s, name, ext, dual


def _heading(raw: str) -> tuple:
    """(text, explicit number or None) of a scene heading line."""
    s = raw.strip()
    if s.startswith(".") and not s.startswith(".."):
        s = s[1:].strip()
    number = None
    m = _NUMBER.search(s)
    if m:
        number, s = m.group(1), s[:m.start()].rstrip()
    return s, number


def split_heading(heading: str) -> dict:
    """INT. KITCHEN - UPSTAIRS - NIGHT -> {int_ext: INT, location: KITCHEN - UPSTAIRS, time: NIGHT}."""
    s = heading.strip()
    if s.startswith(".") and not s.startswith(".."):
        s = s[1:].strip()
    m = _HEADING_PREFIX.match(s) if _HEADING.match(s) else None
    int_ext = {"INTERIOR": "INT", "EXTERIOR": "EXT"}.get(m.group(1).upper(), m.group(1).upper().replace(".", "")) if m else ""
    rest = s[m.end():] if m else s
    parts = [p.strip() for p in _DASH.split(rest) if p.strip()]
    time = ""
    if len(parts) > 1 and _TIME.search(parts[-1]):
        time = parts.pop()
    return {"int_ext": int_ext, "location": " - ".join(parts) if parts else rest.strip(), "time": time}


def _text_and_notes(lines: list) -> tuple:
    """Lines joined, with [[notes]] taken out: (text, [notes])."""
    joined = "\n".join(x.strip() for x in lines)
    notes = [norm(n) for n in _NOTE.findall(joined) if norm(n)]
    text = _NOTE.sub("", joined)
    text = "\n".join(x.strip() for x in text.split("\n")).strip("\n")
    return text, notes


def parse(text: str) -> dict:
    """{meta, elements, scenes, summary} of Fountain text (see the module docstring)."""
    text = _unboneyard(clean(text))
    lines = text.split("\n")
    meta, i = _title_page(lines)
    raw = []                     # elements in order: dicts without ids

    def add(kind, first, last, body, **extra):
        raw.append({"kind": kind, "text": body, "line": first + 1, "end_line": last + 1, **extra})

    def attach_note(notes):
        if raw and notes:
            raw[-1].setdefault("notes", []).extend(notes)

    def dialogue(a, b):
        shown, name, ext, dual = _cue(lines[a])
        body, notes = _text_and_notes([shown])
        add("character", a, a, body or shown, character=name, **({"ext": ext} if ext else {}), **({"dual": True} if dual else {}),
            **({"notes": notes} if notes else {}))
        held, current = [], None

        def flush():
            nonlocal current
            if current:
                body, notes = _text_and_notes(current["lines"])
                if body:
                    add("dialogue", current["start"], current["end"], body, character=name, **({"ext": ext} if ext else {}),
                        **({"delivery": current["delivery"]} if current["delivery"] else {}), **({"notes": notes} if notes else {}))
                else:
                    attach_note(notes)
            current = None

        for k in range(a + 1, b):
            s = lines[k].strip()
            if _PAREN.match(s):
                flush()
                body, notes = _text_and_notes([s])
                add("parenthetical", k, k, s, character=name, **({"ext": ext} if ext else {}), **({"notes": notes} if notes else {}))
                held.append(s[1:-1].strip())
            else:
                if current is None:
                    current = {"start": k, "end": k, "lines": [], "delivery": ", ".join(h for h in held if h)}
                    held = []
                current["lines"].append(s)
                current["end"] = k
        flush()

    n = len(lines)
    while i < n:
        if not lines[i].strip():
            i += 1
            continue
        j = i
        while j < n and lines[j].strip():
            j += 1
        # lines[i:j] is one block: it may hold several elements (a heading and the action under it, a cue and its words)
        while i < j:
            first = lines[i].strip()
            block = [x.strip() for x in lines[i:j]]
            whole = "\n".join(block)
            if re.fullmatch(r"\[\[.*\]\]", whole, re.S) and whole.count("[[") == 1:
                add("note", i, j - 1, norm(whole[2:-2]))
                i = j
            elif re.fullmatch(r"={3,}", first):
                i += 1
            elif first.startswith("#") and (m := re.match(r"^(#+)\s*(.*)$", first)):
                body, notes = _text_and_notes([m.group(2)])
                add("section", i, i, body, depth=len(m.group(1)), **({"notes": notes} if notes else {}))
                i += 1
            elif first.startswith("=") and not first.startswith("=="):
                body, notes = _text_and_notes([first[1:]])
                add("synopsis", i, i, body, **({"notes": notes} if notes else {}))
                i += 1
            elif first.startswith("!"):
                body, notes = _text_and_notes([block[0][1:]] + block[1:])
                if body:
                    add("action", i, j - 1, body, **({"notes": notes} if notes else {}))
                else:
                    attach_note(notes)
                i = j
            elif (i == 0 or not lines[i - 1].strip()) and (_HEADING.match(first) or (
                    first.startswith(".") and not first.startswith("..") and len(first) > 1)):
                heading, number = _heading(first)
                body, notes = _text_and_notes([heading])
                add("heading", i, i, body, **({"number": number} if number else {}), **({"notes": notes} if notes else {}))
                i += 1
            elif first.startswith(">"):
                centered = re.match(r"^>\s*(.*?)\s*<$", first)
                if centered:
                    add("centered", i, i, centered.group(1))
                else:
                    add("transition", i, i, first[1:].strip())
                i += 1
            elif first.startswith("@") or (j - i >= 2 and _is_cue(first)):
                dialogue(i, j)
                i = j
            elif j - i == 1 and first == first.upper() and _TRANSITION.match(first):
                add("transition", i, i, first)
                i += 1
            elif first.startswith("~"):
                body, notes = _text_and_notes([x.lstrip("~").strip() for x in block])
                add("lyrics", i, j - 1, body, **({"notes": notes} if notes else {}))
                i = j
            else:
                body, notes = _text_and_notes(block)
                if body:
                    add("action", i, j - 1, body, **({"notes": notes} if notes else {}))
                else:
                    attach_note(notes)
                i = j
    return _assemble(meta, raw, n)


def _assemble(meta: dict, raw: list, total_lines: int) -> dict:
    """Scene numbers, ids, the scenes and the summary."""
    used, count, scene = set(), 0, "0"
    for e in raw:
        if e["kind"] == "heading":
            count += 1
            scene = base = str(e.pop("number", None) or count)
            k = 2
            while scene in used or scene == "0":     # a number typed twice stays unique: 3, 3-2, 3-3
                scene, k = f"{base}-{k}", k + 1
            used.add(scene)
        e["scene"] = scene
    seen, elements = {}, []
    for e in raw:
        key = (e["scene"], KIND_LETTER[e["kind"]], digest(e["kind"], e["text"]))
        seen[key] = seen.get(key, 0) + 1
        e["id"] = f"s{token(key[0])}.{key[1]}.{key[2]}" + (f".{seen[key]}" if seen[key] > 1 else "")
        elements.append({"id": e["id"], "kind": e["kind"], "text": e["text"], "scene": e["scene"], "line": e["line"],
                         "end_line": e["end_line"], **{k: v for k, v in e.items() if k not in
                                                      ("id", "kind", "text", "scene", "line", "end_line", "number")}})
    scenes = _scenes(elements)
    return {"meta": meta, "elements": elements, "scenes": scenes, "summary": _summary(meta, elements, scenes)}


def _scenes(elements: list) -> list:
    out, cur = [], None
    for e in elements:
        if e["kind"] == "heading" or (cur is None):
            parts = split_heading(e["text"]) if e["kind"] == "heading" else {"int_ext": "", "location": "", "time": ""}
            cur = {"number": e["scene"], "heading": e["text"] if e["kind"] == "heading" else "", "id": e["id"] if e["kind"] == "heading" else None,
                   "line": e["line"], "end_line": e["end_line"], **parts, "elements": [], "lines": 0, "characters": [],
                   "preamble": e["kind"] != "heading"}
            out.append(cur)
        cur["elements"].append(e["id"])
        cur["end_line"] = e["end_line"]
        if e["kind"] == "dialogue":
            cur["lines"] += 1
            if e["character"] not in cur["characters"]:
                cur["characters"].append(e["character"])
    return out


def _summary(meta: dict, elements: list, scenes: list) -> dict:
    roles, places, words = {}, {}, 0
    for e in elements:
        if e["kind"] in ("action", "dialogue"):
            words += len(e["text"].split())
        if e["kind"] == "dialogue":
            r = roles.setdefault(e["character"].upper(), {"name": e["character"], "lines": 0, "scenes": [], "first": e["id"]})
            r["lines"] += 1
            if e["scene"] not in r["scenes"]:
                r["scenes"].append(e["scene"])
    real = [s for s in scenes if not s["preamble"]]
    for s in real:
        p = places.setdefault(s["location"].upper(), {"name": s["location"], "int_ext": [], "times": [], "scenes": []})
        p["scenes"].append(s["number"])
        for key, val in (("int_ext", s["int_ext"]), ("times", s["time"])):
            if val and val not in p[key]:
                p[key].append(val)
    return {"title": meta.get("title") or "", "scenes": len(real), "dialogue_lines": sum(s["lines"] for s in scenes),
            "characters": sorted(roles.values(), key=lambda r: (-r["lines"], r["name"])),
            "locations": list(places.values()), "words": words}


# Sources: what a line made, and whether it is still current -----------------------------------------------------------------
def make_source(project_id: str, element: dict) -> dict:
    """The record things made from a line carry. The key order is fixed: the store finds them by their first characters."""
    return {"project_id": project_id, "element_id": element["id"], "text": source_text(element["text"])}


def source_needle(project_id: str) -> str:
    """The text every stored `source` of a project starts with (Store.containing finds the documents that hold one)."""
    return f'"source":{{"project_id":"{project_id}"'


class Index:
    """The elements of a parsed script, looked up by id, by content and by scene."""

    def __init__(self, elements: list):
        self.elements = elements
        self.by_id = {e["id"]: e for e in elements}
        self.by_key = {}
        self.by_scene = {}
        for e in elements:
            self.by_scene.setdefault(token(e["scene"]), []).append(e)
            m = ID_RE.match(e["id"])
            if m:
                self.by_key.setdefault((m.group(2), m.group(3), m.group(4) or "1"), []).append(e)


def _scene_distance(a: str, b: str) -> float:
    try:
        return abs(float(re.sub(r"\D.*$", "", a) or 0) - float(re.sub(r"\D.*$", "", b) or 0))
    except ValueError:
        return 0.0


def locate(index: Index, source: dict):
    """(state, element) when a source's line is still in the script, state ok (the same line) or moved (the same kind and words
    stand in another scene: scenes were renumbered); None when it is not."""
    want = source_text(source.get("text"))
    e = index.by_id.get(source.get("element_id"))
    if e and source_text(e["text"]) == want:
        return "ok", e
    m = ID_RE.match(str(source.get("element_id") or ""))
    if m:
        same = [c for c in index.by_key.get((m.group(2), m.group(3), m.group(4) or "1"), []) if source_text(c["text"]) == want]
        if same:
            return "moved", min(same, key=lambda c: _scene_distance(c["scene"], m.group(1)))
    return None


def resolve(index: Index, source: dict, budget: list | None = None) -> tuple:
    """(state, element, now) of a source against the current script: state ok | moved | changed | removed. `element` is the
    line it stands on (ok, moved); `now` the similar line that replaced it (changed). `budget` ([n]) limits how many sources may
    be searched for a similar line in the whole script rather than in their own scene (a long script with many lines rewritten)."""
    found = locate(index, source)
    if found:
        return found[0], found[1], None
    m = ID_RE.match(str(source.get("element_id") or ""))
    now = _similar(index, m, source_text(source.get("text")), budget)
    return ("changed", None, now) if now else ("removed", None, None)


def _like(elements: list, letter, want: str, floor: float):
    """The element of the given kind most like `want`, if it is at least `floor` like it."""
    best, best_score = None, 0.0
    a = want[:400]
    for e in elements:
        if letter and KIND_LETTER[e["kind"]] != letter:
            continue
        b = norm(e["text"])[:400]
        if not b or abs(len(a) - len(b)) > max(len(a), len(b)) * 0.7:
            continue
        sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
        if sm.real_quick_ratio() < floor or sm.quick_ratio() < floor:
            continue
        score = sm.ratio()
        if score > best_score:
            best, best_score = e, score
    return best if best_score >= floor else None


def _similar(index: Index, m, want: str, budget: list | None = None):
    """The line most like `want` in the current script: of the same kind, in the scene it was in (where an edit is nearly always
    made), else, a few times per call of the studio, anywhere in the script, where it must be a closer match."""
    if len(want) < 3:
        return None
    letter, scene = (m.group(2), m.group(1)) if m else (None, None)
    near = _like(index.by_scene.get(scene, []), letter, want, 0.45)
    if near or (budget is not None and budget[0] <= 0):
        return near
    if budget is not None:
        budget[0] -= 1
    return _like(index.elements, letter, want, 0.6)


def changes(old: list, new: list) -> dict:
    """How a script changed, by element ids in order: {changed, added, removed} counts of lines."""
    ids_old, ids_new = [e["id"] for e in old], [e["id"] for e in new]
    out = {"changed": 0, "added": 0, "removed": 0}
    for tag, a0, a1, b0, b1 in difflib.SequenceMatcher(None, ids_old, ids_new, autojunk=False).get_opcodes():
        if tag == "replace":
            k = min(a1 - a0, b1 - b0)
            out["changed"] += k
            out["removed"] += (a1 - a0) - k
            out["added"] += (b1 - b0) - k
        elif tag == "delete":
            out["removed"] += a1 - a0
        elif tag == "insert":
            out["added"] += b1 - b0
    return out
