"""Animator MCP server: the director agent's hands. Newline-delimited JSON-RPC 2.0 over stdio.

A thin client of the running studio (`config.server_url()`). Every request carries
`X-Animator-Agent: $ANIMATOR_AGENT` (default "claude") so the interface shows who did what.
When the studio is not running it is started in the background (`python3 -m animator serve`).
Tool descriptions are the agent's manual; the standing instructions are in director_prompt.md.
"""

import base64
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import __version__, audio, config, model, rig

PROTOCOL = "2025-06-18"
GUIDE = Path(__file__).with_name("director_prompt.md")
MAX_TEXT = 30_000
INSTRUCTIONS = (
    "Animator is an agent-run animation studio and you are its director. Start with studio_overview, and read "
    "studio_guide once if you have not been briefed. Narrate with `say` before each step. Images are included in the "
    "person's plan, but drawings take time, need review and can drift: prefer layer transforms, camera moves, holds and "
    "cycles where they serve the shot, check poses with render_guide before draw_key, and say how many drawings you "
    "will queue. Approved references are the source of truth. If the project has a script (script_get), build from it and "
    "record each line's id as `source` of what you make. "
    "If job_approve is refused, the review policy reserves approval for the person: leave a note instead. "
    "Nothing is drawn for a shot until the person approves its previs (the 3D animatic): stage, then ask them. "
    "Write each shot's plan (shot_update) first; it is done when shot_qa's acceptance passes. "
    "Ids (sht_, cst_, lyr_, ast_, job_) come from shot_get, library_list and jobs_list; frames count from 0.")


class ToolError(Exception):
    """A failure the agent should read and react to; returned as an isError result."""


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


class Pic:
    """A PNG tool result with a caption; downscaled to `width` when sent. `lead` is text that comes before the picture."""

    def __init__(self, png: bytes, caption: str, width: int = 1024, lead: str = ""):
        self.png, self.caption, self.width, self.lead = png, caption, width, lead


# HTTP client --------------------------------------------------------------------------------------------------------
def _http_error(e: urllib.error.HTTPError) -> str:
    raw = e.read().decode("utf-8", "replace")
    try:
        return json.loads(raw).get("error") or raw
    except (ValueError, AttributeError):
        return raw or f"HTTP {e.code}"


def _alive(base: str) -> bool:
    try:
        with urllib.request.urlopen(base + "/api/state", timeout=2):
            return True
    except (OSError, ValueError):
        return False


def ensure_server(base: str, timeout: float = 10.0):
    """Start the studio in the background (detached, logging to the data dir) and wait for it."""
    u = urllib.parse.urlparse(base)
    if (u.hostname or "") not in ("127.0.0.1", "localhost", "::1"):
        raise ToolError(f"The studio at {base} is on another machine and cannot be started from here.")
    if _alive(base):
        return
    data = config.data_dir()
    data.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, [str(config.ROOT), os.environ.get("PYTHONPATH")])))
    with open(data / "server.log", "ab") as log:
        subprocess.Popen([sys.executable, "-m", "animator", "serve", "--port", str(u.port or 80)], cwd=str(config.ROOT),
                         env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    end = time.time() + timeout
    while time.time() < end and not _alive(base):
        time.sleep(0.25)
    if not _alive(base):
        raise ToolError(f"The studio did not start within {timeout:.0f}s; see {data / 'server.log'}.")


class Api:
    def __init__(self, base: str | None = None, agent: str | None = None, autostart: bool = True):
        self.base = (base or config.server_url()).rstrip("/")
        self.agent = agent or os.environ.get("ANIMATOR_AGENT") or "claude"
        self.autostart = autostart

    def request(self, method, path, body=None, query=None, raw=False, timeout=60):
        query = {k: v for k, v in (query or {}).items() if v is not None}
        url = self.base + path + ("?" + urllib.parse.urlencode(query) if query else "")
        data = None if body is None else json.dumps(body).encode()
        headers = {"X-Animator-Agent": self.agent, "Content-Type": "application/json"}
        for attempt in (0, 1):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, data, headers, method=method), timeout=timeout) as r:
                    payload, ctype = r.read(), r.headers.get("Content-Type", "")
                break
            except urllib.error.HTTPError as e:
                raise ToolError(_http_error(e)) from None
            except TimeoutError:
                raise ToolError(f"The studio did not answer within {timeout}s.") from None
            except (urllib.error.URLError, ConnectionError) as e:
                if attempt or not self.autostart:
                    raise ToolError(f"The studio at {self.base} is not reachable ({getattr(e, 'reason', e)}). "
                                    "Start it with `python3 -m animator serve`.") from None
                ensure_server(self.base)
        if raw:
            return payload, ctype
        return json.loads(payload) if payload else None

    def get(self, path, **query):
        return self.request("GET", path, query=query)

    def post(self, path, body=None):
        return self.request("POST", path, body=body or {})


# Schema helpers -----------------------------------------------------------------------------------------------------
def _t(kind, desc="", **kw):
    return {"type": kind, **({"description": desc} if desc else {}), **kw}


def STR(desc="", **kw): return _t("string", desc, **kw)
def INT(desc="", **kw): return _t("integer", desc, **kw)
def NUM(desc="", **kw): return _t("number", desc, **kw)
def BOOL(desc="", **kw): return _t("boolean", desc, **kw)
def OBJ(desc="", **kw): return _t("object", desc, **kw)
def ARR(desc="", items=None, **kw): return _t("array", desc, **({"items": items} if items else {}), **kw)
def VEC(desc="", n=3): return ARR(desc, NUM())   # [x, y, z] or [x, y]: the studio checks the length


# Every tool takes these, so their prose is kept out of the manual (the argument names say it); the *_DOC forms carry it once.
SHOT, CAST, LAYER, ASSET, JOBID = STR(), STR(), STR(), STR(), {"job_id": STR()}
SHOT_DOC, CAST_DOC = STR("Shot id (sht_...)"), STR("Cast member id (cst_...), see shot_get")
LAYER_DOC, ASSET_DOC = STR("Layer id (lyr_...), see shot_get"), STR("Asset id (ast_...)")
FRAME = INT()
FRAME_DOC = INT("Frame number; 0 is the first frame", minimum=0)
EASE = STR(enum=model.EASES)
EASE_DOC = STR("Easing of the segment that STARTS at this key", enum=model.EASES)
DIRECTION = STR()
DIRECTION_DOC = STR("Extra art direction: 'low angle, rim light from the left'")
NOTE = STR()
NOTE_DOC = STR("Corrections in plain words; shown to the person and fed to any redraw")
WIDTH = INT(minimum=128, maximum=1536)
WIDTH_DOC = INT("Max pixel width of the picture (default 1024; smaller saves tokens)", minimum=128, maximum=1536)
SRC, SRC_DOC = STR(), STR("Script line id")
VIEWS = "; ".join(f"{k}: {', '.join(model.view_keys(k))}" for k in model.KINDS)
PRESETS = "; ".join(f"{k} ({v.get('note', '')})" for k, v in rig.PRESETS.items())
RIG = ("Angles: degrees [x, y, z], mirrored for the right side. x flex: shoulder/hip + swings the limb FORWARD, "
       "elbow/knee + bends, spine/neck/head + bends forward, ankle + points the toes down. z: limbs + away from the "
       "midline (shoulder z 90 = arm out sideways); spine/neck/head + tilts to the character's own LEFT. y twist: "
       "spine/neck/head + turns left, limbs + rotate outward. A joint moves everything below it. root {pos [x,y,z]: "
       "floor point under the pelvis, m; yaw: 0 faces the camera (+Z), 90 screen right (+X), 180 away; pitch: + "
       "forward, 360 = a front flip; roll: + tips to its own left}. Never wrap angles back past 360.")
LAYER_FIELDS = {
    "name": STR(), "visible": BOOL(), "opacity": NUM("0..1", minimum=0, maximum=1), "blend": STR(enum=model.BLENDS),
    "parallax": NUM("2D camera follow: 1 = with the stage, <1 far away, 0 = fixed to the screen"),
    "step": INT("Cel cadence: 1 ones, 2 twos, 3 threes", minimum=1, maximum=4),
    "fit": STR(enum=["cover", "contain", "none"]), "anchor": VEC("Pivot as fractions of the image [ax, ay]", 2),
    "transform": OBJ("{base: {x, y, scale_x, scale_y, rotation, skew_x, skew_y, opacity}, keys: {prop: [{f, v, ease}]}}, "
                     "x/y px from the frame center; keys replace whole tracks (layer_key edits one)"),
    "effects": ARR("{type:'shake', amplitude, frequency, start, end} (px, Hz, frames) or {type:'flash', f, frames, color}",
                   OBJ()),
    "cycle": OBJ("{start, end, until, from}: repeat the drawings in [start, end) until `until` (and from `from`)"),
    "shapes": ARR("Vector shapes {type, fill, stroke, stroke_width, opacity, from, to, keys {field:[{f,v,ease}]}} in "
                  "frame px: rect{x,y,w,h,radius} ellipse{cx,cy,rx,ry} line|polyline|polygon{points} path{commands: "
                  "M L Q C Z} speedlines{cx,cy,count,inner,outer,width} rain{count,angle,length,width,speed,x,y,w,h} "
                  "glow{cx,cy,r,color,falloff}", OBJ()),
    "blob": STR("Still/background layers: blob id of a stored image"),
    "matte": OBJ("Image layers: {layer_id, objects, grow, invert}: that background only where those blocks are "
                 "(a counter before the cast); invert: elsewhere."),
    "crop": BOOL("Cel: draw only what the frame shows (extreme close-ups)"),
    "carry": BOOL("Cel: a held drawing follows the rig until the next drawing"),
    "motion_blur": NUM("Shutter, frames (0.5 filmic): smears fast moves", minimum=0, maximum=2),
    "blur": NUM("Depth of field, px (keys: layer_key)"),
    "glow": OBJ("Bloom {threshold 0..1, radius px, strength, tint}; null: none"),
}
LAYER_BARE = {k: {a: b for a, b in v.items() if a != "description"} for k, v in LAYER_FIELDS.items()}  # no repeated prose
KEYED = [*model.LAYER_PROPS, "blur"]   # what layer_key keys (Studio.set_layer_key)
OBJ_FIELDS = {"name": STR(), "shape": STR(enum=["box", "cylinder", "sphere"]), "pos": VEC("Base center, meters"),
              "size": VEC("[width, height, depth], meters"), "rot_y": NUM("Degrees about the vertical axis"),
              "color": STR("#rrggbb"), "emissive": NUM("0..1: glows unlit", minimum=0, maximum=1),
              "opacity": NUM("0..1: glass", minimum=0, maximum=1), "asset_id": STR("Asset this block stands for")}
OBJ_BARE = {k: {a: b for a, b in v.items() if a != "description"} for k, v in OBJ_FIELDS.items()}

TOOLS: dict = {}


def tool(name, desc, props=None, req=(), http=None, ren=None, post=None, fn=None, ro=None):
    """Register a tool. `http` = (method, path with {arg} placeholders): the other args become the JSON body (query for
    GET/DELETE), renamed through `ren`. `fn(api, args)` replaces the HTTP call; `post(result, args)` slims results."""
    if http:
        req = list(dict.fromkeys([*req, *re.findall(r"\{(\w+)\}", http[1])]))
    schema = {"type": "object", "properties": props or {}}
    if req:   # (an empty list says nothing: left out, the manual is shorter)
        schema["required"] = list(req)
    d = {"name": name, "description": desc, "inputSchema": schema}
    if ro or (ro is None and http and http[0] == "GET"):
        d["annotations"] = {"readOnlyHint": True}
    TOOLS[name] = {"def": d, "http": http, "ren": ren or {}, "post": post, "fn": fn}


# Digests keep list results small ------------------------------------------------------------------------------------
def _asset(a):
    views = {k: (v.get("approved") or {}).get("version") for k, v in a.get("views", {}).items()}
    desc = " ".join((a.get("description") or "").split())
    return {"id": a["id"], "kind": a["kind"], "name": a["name"], "description": desc if len(desc) < 160 else desc[:159] + "…",
            "tags": a.get("tags") or [], "parents": a.get("parents") or [], "views": views,
            "ready": all(v is not None for v in views.values()),
            **({"voice": a["voice"]["name"]} if a.get("voice") else {})}


def _job(j):
    d = {k: j[k] for k in ("id", "type", "status", "title", "shot_id", "layer_id", "frame", "asset_id", "view",
                           "review_class", "attempt", "requested_by", "error", "cue_id") if j.get(k) is not None}
    if (j.get("result") or {}).get("blob"):
        d["blob"] = j["result"]["blob"]
    if (j.get("result") or {}).get("audio"):  # a take: heard by the person, not seen (no blob for view_image)
        d["audio"] = {k: j["result"]["audio"][k] for k in ("seconds", "ext") if k in j["result"]["audio"]}
    if (j.get("review") or {}).get("note"):
        d["review_note"] = j["review"]["note"]
    return d


def _shot(s):
    return {"id": s["id"], "name": s["name"], "action": s.get("action"), "fps": s["fps"], "duration": s["duration"],
            "environment_id": s.get("environment_id"),
            "layers": [{"id": x["id"], "name": x["name"], "kind": x["kind"]} for x in s["layers"]],
            "cast": [{"id": c["id"], "name": c["name"], "layer_id": c["layer_id"]} for c in s["cast"]],
            **({"plan": s["plan"]} if s.get("plan") else {})}


def _title_call(api, method, path, a):
    """title_add / title_update: the `anim` object is flattened into the title's settings; the answer is a short digest."""
    body = {k: v for k, v in a.items() if k not in ("shot_id", "layer_id", "anim")}
    anim = a.get("anim") or {}
    if not isinstance(anim, dict):
        raise ToolError('anim is an object like {"in": "fade", "out": "fade"}')
    r = api.request(method, path, body={**body, **anim})
    t = r["title"]
    out = {"layer_id": r["id"], "name": r["name"], "template": t["template"], "start": t["start"], "end": t["end"],
           "seconds": t["info"]["seconds"], "font": t["style"]["font"]}
    return {**out, **({"warning": t["info"]["warning"]} if t["info"].get("warning") else {})}


def _layer_keys(r, a):
    return {"layer_id": r["id"], "prop": a["prop"], "keys": r.get("blur") if a["prop"] == "blur" else r["transform"]["keys"].get(a["prop"])}


# AGENT-CONTRACT: the body schema animator/rig.py body_shape and studio._check_body accept (docs/design.md "Character
# proportions"); keep this text in step with them.
BODY_DOC = ("Mannequin for stylized or non-human characters {height_m (standing, 1.7), head_scale, build, ears, preset chibi|"
            "penguin|duck, proportions {torso, neck, upper_arm, forearm, hand, thigh, shin, foot, shoulder_width, hip_width}, "
            "girth {torso, depth, arm, leg, foot, head_radii}}: multipliers of the human (1) that override the preset.")


# Tools that need more than one HTTP call ----------------------------------------------------------------------------
def _rig_info(api, a):
    r = api.get("/api/rig")
    return {"conventions": r["conventions"], "posable": r["posable"], "presets": r["presets"],
            "joint_parents": {j["name"]: j["parent"] for j in r["joints"]}, "pelvis_height": r["pelvis_height"],
            "body": BODY_DOC, "body_keys": r.get("body_keys"),
            "body_presets": r.get("body_presets")}


def _review_queue(api, a):
    policy = api.get("/api/settings")["review_policy"]
    return {"policy": policy, "items": [
        {**_job(j), "you_may_approve": policy.get(j.get("review_class") or "key") in ("agent", "auto")}
        for j in api.get("/api/review", shot=a.get("shot_id"))]}


def _png(api, path, query, caption, width):
    png, ctype = api.request("GET", path, query=query, raw=True)
    if "image" not in ctype:
        raise ToolError("the studio did not return an image")
    return Pic(png, caption, width or 1024)


def _render_guide(api, a):
    f, sid = a.get("frame", 0), a["shot_id"]
    if a.get("layout"):
        return _png(api, f"/api/shots/{sid}/layout.png", {"f": f}, f"Layout guide (floor and blocks only), frame {f}.",
                    a.get("width"))
    onion = ",".join(str(int(x)) for x in a.get("onion") or [])
    if a.get("cutout") and a.get("cast_id"):
        return _png(api, f"/api/shots/{sid}/guide.png", {"f": f, "cast": a["cast_id"], "onion": onion or None,
                                                           "cutout": "1"},
                    f"Pose guide for the cut-out canvas a drawing of this character at frame {f} is generated on "
                    "(exactly what the image model receives).", a.get("width"))
    return _png(api, f"/api/shots/{sid}/guide.png", {"f": f, "cast": a.get("cast_id"), "onion": onion or None,
                                                       "frame_lines": "1"},
                f"Pose guide, frame {f}. Blue = character-left limbs, red = character-right, gray = torso/head, nose "
                f"cone = facing" + (f"; faint ghosts = frames {onion}" if onion else "") + ". The dashed orange box "
                "(added for you, not sent to the image model) is the finished frame: anything outside it is trimmed, so "
                "keep heads, hands and feet that matter inside it.", a.get("width"))


def _render_frame(api, a):
    mode, w = a.get("mode", "animatic"), min(int(a.get("width") or 1024), 1536)
    return _png(api, f"/api/shots/{a['shot_id']}/frame.png", {"f": a.get("frame", 0), "mode": mode, "w": w, "candidates": "1" if a.get("candidates") else None},
                f"Composite of the shot at frame {a.get('frame', 0)} ({mode}).", w)


def _view_image(api, a):
    blob = a["blob"].removesuffix(".png")
    if not re.fullmatch(r"[0-9a-f]{64}", blob):
        raise ToolError("blob must be a 64-character hex id, e.g. an approved view's `blob` or a job's `blob`")
    return _png(api, f"/blobs/{blob}.png", None, f"Image {blob[:10]}…", a.get("width"))


def _redo(act, layer) -> str:
    """The call that fixes what a flag found: redraw through the job that made the drawing, reject one still in review, plan the
    in-betweens of a hold, or draw."""
    note = act["note"].rstrip(".")
    if act["do"] == "inbetween" and act.get("between"):
        return f"plan_inbetweens {layer} start {act['between'][0]} end {act['between'][1]}, direction: {note}"
    if act["do"] == "redraw" and act["job_id"] and act.get("under_review"):
        return f"job_reject {act['job_id']} regenerate=true (it is waiting for review), note: {note}"
    if act["do"] == "redraw" and act["job_id"]:
        return f"job_redraw {act['job_id']} (frame {act['frame']}), note: {note}"
    return f"draw_key {layer} frame {act['frame']}, direction: {note}"


def _sequence_words(r) -> str:
    """What review_sequence says next to the picture: the flags in plain words, each with the redraw it suggests."""
    flags = sorted(r["flags"], key=lambda f: (-f["score"], f["frame"]))
    lines = [f"Contact sheet of {r['shot']}, frames {r['start']}-{r['end']}, in order: f12 is frame 12 (d9: it shows the drawing of "
             f"frame 9, held); an outlined frame is flagged. {r['summary']}"]
    for i, f in enumerate(flags[:12], 1):
        act = f["action"]
        do = _redo(act, f"{f['layer']} (layer {f['layer_id']})")
        more = f" The same fault is in the drawings of frames {', '.join(str(x) for x in act['also'])}." if act["also"] else ""
        wait = (f" A new attempt at this drawing is already {act['pending']['status']} ({act['pending']['job_id']}): wait for it."
                if act.get("pending") else "")
        lines.append(f"{i}. [{f['severity']}] {f['label']}, frames {f['frames'][0]}-{f['frames'][1]}: {f['text']}\n   Do: {do}.{more}{wait}")
    if len(flags) > 12:
        lines.append(f"... and {len(flags) - 12} lower flags: ask for a shorter range to see them.")
    lines.append(r["limits"])
    return "\n".join(lines)


def _context_words(c) -> str:
    """What job_get says next to the strip of a drawing in review: where it stands among its neighbours and what the checks found."""
    nb = "".join([f", after the drawing of frame {c['before']}" if c["before"] is not None else "",
                  f", before the drawing of frame {c['after']}" if c["after"] is not None else ""])
    waiting = "; grey 'waiting' = a drawing next to it also waiting for review (judged as if approved)" if c.get("waiting") else ""
    lines = [f"In its shot: {'the edit of ' if c['type'] == 'edit' else ''}the drawing of frame {c['frame']} of {c['cast']} (layer {c['layer_id']}), placed as if approved, shown at "
             f"frames {c['shown'][0]}-{c['shown'][1]}{nb}. Strip of frames {c['frames'][0]}-{c['frames'][-1]}: top row as drawn, bottom row "
             f"with the pose guide over it; blue outline = this drawing{waiting}; dN = the drawing of frame N, held. {c['summary']}"]
    for k in c["checks"]:
        mark = {"flag": f"[{k.get('severity')}] ", "note": "[note] ", "ok": "ok, ", "unchecked": "not checked, "}[k["status"]]
        lines.append(f"- {k['label']}: {mark}{k['text']}")
    for f in c["flags"][:3]:
        lines.append(f"Do: {_redo(f['action'], c['layer'] + ' (layer ' + c['layer_id'] + ')')}.")
    if c["flags"]:
        lines.append(f"Approve ({c['job_id']}) only when it fits in sequence; else ask for the fix above, saying what is wrong at which frame.")
    lines.append("Numbers cannot judge acting, appeal or timing: trust your eyes over a flag.")
    return "\n".join(lines)


def _job_get(api, a):
    jid = urllib.parse.quote(str(a["job_id"]), safe="")
    job = api.get(f"/api/jobs/{jid}")
    if job.get("type") not in ("key", "inbetween", "edit") or job.get("status") != "review" or not (job.get("result") or {}).get("blob"):
        return job
    try:   # a drawing waiting for review is judged as a frame of its shot, never alone
        ctx = api.get(f"/api/jobs/{jid}/context")
        png, ctype = api.request("GET", f"/api/jobs/{jid}/context.png", query={"w": 1600}, raw=True)
        if "image" not in ctype:
            raise ToolError("the studio did not return an image")
    except ToolError as e:
        return {**job, "in_shot": f"not available: {e}"}
    return Pic(png, _context_words(ctx), 1600, json.dumps(job, ensure_ascii=False, separators=(",", ":")))


def _review_sequence(api, a):
    sid, q = a["shot_id"], {"layer": a.get("layer_id"), "start": a["start"], "end": a["end"]}
    if a["end"] - a["start"] + 1 > 48:
        raise ToolError(f"{a['end'] - a['start'] + 1} frames is too many for one sheet: review at most 48 at a time (start "
                        f"{a['start']}, end {a['start'] + 47}, then the next 48)")
    data = api.get(f"/api/shots/{sid}/sequence", **q)
    png, ctype = api.request("GET", f"/api/shots/{sid}/sequence.png", query={**q, "overlay": "1" if a.get("overlay") else None},
                             raw=True)
    if "image" not in ctype:
        raise ToolError("the studio did not return an image")
    return Pic(png, _sequence_words(data), 1280)


def _export(api, a):
    if a.get("export_id"):
        st = api.get(f"/api/exports/{a['export_id']}")
    elif a.get("shot_id"):
        st = api.post(f"/api/shots/{a['shot_id']}/export", {"format": a.get("format", "mp4"), "mode": a.get("mode", "final"),
                                                             "rig": a.get("rig", 0)})
    elif a.get("project_id"):
        st = api.post(f"/api/projects/{a['project_id']}/export", {"mode": a.get("mode", "final")})
    else:
        raise ToolError("give shot_id (one shot) or project_id (every shot joined) to start an export, or export_id to "
                        "check on one")
    end = time.time() + min(float(a.get("wait_s", 20)), 90)
    while st.get("status") == "running" and time.time() < end:
        time.sleep(1.0)
        st = api.get(f"/api/exports/{st['id']}")
    if st.get("url"):
        path = config.data_dir() / "exports" / st.get("file", "")
        st = {**st, "url": api.base + st["url"], **({"path": str(path)} if path.is_file() else {})}
    return st


# Tools: studio ------------------------------------------------------------------------------------------------------
tool("studio_overview", "Start here (and when lost): settings, projects (shot ids, script version), library and "
     "job counts, open notes, agents, `throughput` (drawings approved, first-try rate, accepted seconds).",
     fn=lambda api, a: {**api.get("/api/state"), "you": api.agent}, ro=True)
tool("studio_guide", "The director's guide: workflow, cheap-motion rules, consistency, resources, review manners. "
     "Read it once if not briefed.", fn=lambda api, a: GUIDE.read_text("utf-8"), ro=True)
tool("say", "Tell the person in a sentence what you are doing or did ('Posing Bob's reach at frame "
     "12'): they watch the activity feed, not your terminal. Narrate each step, before queueing drawings and "
     "when you need a decision.", {"message": STR(), "shot_id": SHOT, "frame": FRAME}, ["message"],
     http=("POST", "/api/agents/say"), post=lambda r, a: "ok")
tool("set_status", "Show your state on your chip: working, thinking, waiting (for the person) or idle, plus a short task. "
     "Set working when you start, waiting/idle when you stop.",
     {"state": STR(enum=["working", "thinking", "waiting", "idle"]), "task": STR("'Posing the walk cycle'")},
     ["state"], http=("POST", "/api/agents/status"), post=lambda r, a: "ok")
tool("settings_get", "Studio settings: review_policy (human | agent | auto per class: reference, key, inbetween, background, "
     "audio), image_workers, queue_paused, gen_size. Only the person changes them.",
     http=("GET", "/api/settings"))

# Tools: library -----------------------------------------------------------------------------------------------------
tool("library_list", "Library assets: kind, name, description, tags, parents, each view's approved version "
     "(null = none); ready=true when all are. Look here before creating anything.", {"kind": STR(enum=model.KINDS), "q": STR("Search name/description/tags")},
     http=("GET", "/api/assets"), post=lambda r, a: [_asset(x) for x in r])
tool("library_get", "One asset in full: description, body, parents, every view with its approved image (blob: "
     "view_image it) and history.", {"asset_id": ASSET_DOC}, http=("GET", "/api/assets/{asset_id}"))
tool("library_create", "Add a library item. character = the BASE body in plain gray underwear unless base='dressed'; outfit = "
     "garments on a ghost mannequin; accessory/prop/furniture = the object alone; architecture/environment = places, empty; "
     "style = an art sample. `description` is the brief in every prompt. 'Bob in uniform A' is create_composite. "
     "request_sheet=true queues views.",
     {"kind": STR(enum=[k for k in model.KINDS if k != "composite"]), "name": STR(), "description": STR(),
      "body": OBJ("Stylized or non-human mannequin {height_m, head_scale, build, ears, preset chibi|penguin|duck, proportions, "
                  "girth}: multipliers of the human (1); rig_info lists the keys"), "tags": ARR(items=STR()),
      "style_id": STR("Style asset whose sample is a style reference"), "request_sheet": BOOL(),
      "base": STR("Characters: 'skivvies' (default) or 'dressed'", enum=["skivvies", "dressed"]), "source": SRC_DOC}, ["kind", "name"],
     http=("POST", "/api/assets"))
tool("library_model", "Build a cheap 3D reference model of an item from its approved views (Hi3D); linked layout "
     "blocks then show its shape in the guides.", {"asset_id": ASSET, "yaw": NUM("Degrees")}, ["asset_id"],
     http=("POST", "/api/assets/{asset_id}/model"))
tool("library_update", "Change name, description, tags, style_id, key_color (chroma key, default #00ff00), body or markers. Approved "
     "images do not change; request_sheet again if the design changed.",
     {"asset_id": ASSET, "name": STR(), "description": STR(), "tags": ARR(items=STR()), "style_id": STR(),
      "key_color": STR(), "body": OBJ("Replaces the whole body (schema: library_create body)"),
      "markers": ARR("Guide markers {name, joint, at [x,y,z] m in the joint frame, size, color}", OBJ()),
      "plan": OBJ("Environments: floor plan {size, elements [{kind wall|platform|block|tree|rock|asteroid|floor|road|"
                  "water, ...}], cameras}")}, http=("PATCH", "/api/assets/{asset_id}"))
tool("request_sheet", "Queue reference-sheet views for an asset (all by default). The hero (first) view is drawn first; the "
     "others wait for its approval and are drawn FROM it. Parents of composites/variants must be approved first.",
     {"asset_id": ASSET, "views": ARR("Subset of views (default all); characters also: expressions, mouths, hands", STR()),
      "direction": DIRECTION},
     http=("POST", "/api/assets/{asset_id}/sheet"), post=lambda r, a: [_job(j) for j in r])
tool("create_composite", "'Bob wearing uniform A': a character plus outfits/accessories (wear_ids), drawn from the parts' "
     "approved views (approve them first), then itself a reference. Cast it instead of redrawing clothes.",
     {"name": STR(), "character_id": STR("Base character or composite id"), "wear_ids": ARR("Outfit/accessory ids", STR()),
      "description": STR(), "request_sheet": BOOL("Default true")}, ["name", "character_id", "wear_ids"],
     http=("POST", "/api/composites"))
tool("create_variant", "Derive a new asset from an existing one ('Bob, hair down', 'Uniform A, torn'); the source becomes its "
     "parent and its approved views are references.",
     {"source_id": ASSET, "name": STR(), "description": STR("What changes"), "request_sheet": BOOL("Default true")}, ["name"],
     http=("POST", "/api/assets/{source_id}/variant"))

# Tools: projects and shots ------------------------------------------------------------------------------------------
PROJECT = {"name": STR(), "description": STR("The global look: era, palette, mood"), "fps": INT(), "width": INT(),
           "height": INT(), "style_id": STR("Style asset used as style reference")}
tool("project_list", "Projects with their ordered shot ids.", http=("GET", "/api/projects"))
tool("project_create", "Start a film/episode (fps default 24, size 1920x1080).", PROJECT, ["name"],
     http=("POST", "/api/projects"))
tool("project_update", "Change a project's settings or reorder `shots` (same ids).",
     {"project_id": STR(), **{k: {a: b for a, b in v.items() if a != "description"} for k, v in PROJECT.items()},
      "shots": ARR(items=STR())},
     http=("PATCH", "/api/projects/{project_id}"))
tool("shot_create", "One continuous setup: `duration` frames or `seconds`; starts with a background layer, the "
     "default staging camera, no cast. `action` (what happens, in words) feeds the drawing prompts.",
     {"project_id": STR(), "name": STR(), "action": STR(), "duration": INT("Frames"), "seconds": NUM(),
      "environment_id": STR("Environment asset"), "source": SRC}, ["name"],
     http=("POST", "/api/projects/{project_id}/shots"), post=lambda r, a: _shot(r))
tool("shot_get", "Shot summary: cast with pose-key frames, layers with drawing status per frame, camera keys, layout "
     "blocks, open notes, previs_state, plan. full=true: whole document (large).",
     {"shot_id": SHOT_DOC, "full": BOOL()}, ["shot_id"],
     fn=lambda api, a: api.get(f"/api/shots/{a['shot_id']}" + ("" if a.get("full") else "/summary")), ro=True)
tool("shot_update", "Change name, action, duration (frames), fps, environment_id, transition_in/out ({type, frames}), "
     "plan, style_id (over the project's style).",
     {"shot_id": SHOT, "name": STR(), "action": STR(), "duration": INT(), "fps": INT(), "environment_id": STR(), "style_id": STR(),
      "transition_in": OBJ(), "transition_out": OBJ(),
      "lights": ARR("Light rig: {name, role key|fill|rim|practical|ambient, color, intensity, dir|pos, keys}", OBJ()),
      "look": OBJ("Lit look {sky [top, horizon], fog {color, near, far}, bloom 0..1}: merged by key, null removes"),
      "depth_sort": BOOL("Re-stack by camera depth per frame"),
      "plan": OBJ("Shot plan, merged by field (see studio_guide). Only the person ticks judged criteria.")},
     http=("PATCH", "/api/shots/{shot_id}"), post=lambda r, a: _shot(r))

# Tools: cast and rig ------------------------------------------------------------------------------------------------
tool("cast_add", "Put a character or composite in a shot; creates its mannequin pose track and cel layer. pos = [x, y, z] "
     "floor point in meters (+X screen right, +Z toward the default camera), preset = starting pose (see pose_preset).",
     {"shot_id": SHOT, "asset_id": ASSET, "name": STR(), "pos": VEC(), "yaw": NUM(), "preset": STR(default="stand"),
      "source": SRC}, ["asset_id"], http=("POST", "/api/shots/{shot_id}/cast"))
tool("cast_update", "Recast or rename a cast member, keeping its animation, cel layer and drawings (stage with the base "
     "character, swap in the composite before drawing). `body` adjusts its mannequin.",
     {"shot_id": SHOT, "cast_id": CAST, "asset_id": ASSET, "name": STR(),
      "body": OBJ("Merged into the member's body; null removes a key (schema: library_create body)"),
      "palette": OBJ("{skin, hair, body, accent} #rrggbb: merged, null resets"),
      "blinks": ARR("Frames the eyes shut; [] clears", INT()), "auto_blinks": BOOL("Natural blinks: every 2-5 s and on head turns")},
     http=("PATCH", "/api/shots/{shot_id}/cast/{cast_id}"))
tool("cast_remove", "Remove a cast member and its cel layer from a shot.", {"shot_id": SHOT, "cast_id": CAST},
     http=("DELETE", "/api/shots/{shot_id}/cast/{cast_id}"))
tool("pose_set", "Create or edit the pose key at `frame`. Angles interpolate per component between keys, shaped by the "
     "EARLIER key's ease; expression switches at the midpoint. Omitted joints keep their evaluated value (unless "
     "replace=true). Start from pose_preset; check with render_guide. " + RIG,
     {"shot_id": SHOT, "cast_id": CAST_DOC, "frame": FRAME_DOC,
      "joints": OBJ("{joint: [x, y, z]} degrees (the joints: rig_info posable)"),
      "root": OBJ("{pos: [x, y, z], yaw, pitch, roll}"), "expression": STR("Face for the drawing prompt: 'smiling'"),
      "ease": EASE_DOC, "replace": BOOL("Drop the evaluated pose; keep only the joints you give"),
      "hands": OBJ("{l|r: shape or {shape, curl[5] 0..1, spread}}; shapes: " + ", ".join(rig.HAND_SHAPES))},
     ["frame"], http=("PUT", "/api/shots/{shot_id}/cast/{cast_id}/keys"), ren={"frame": "f"})
JUMP_PRESETS = ("takeoff_crouch", "takeoff_extend", "tuck", "superhero_landing", "knee_slide")   # (pose_jump sets these)
tool("pose_preset", "Set the pose key at `frame` from a preset (replaces that key's joints, keeps root x/z, adjusts height). "
     "mirror swaps left/right. Presets (notes in rig_info): " + ", ".join(k for k in rig.PRESETS if k not in JUMP_PRESETS),
     {"shot_id": SHOT, "cast_id": CAST, "frame": FRAME, "preset": STR(), "mirror": BOOL(), "expression": STR()},
     ["frame", "preset"], http=("POST", "/api/shots/{shot_id}/cast/{cast_id}/preset"), ren={"frame": "f"})
tool("pose_delete", "Delete the pose key at a frame.", {"shot_id": SHOT, "cast_id": CAST, "frame": FRAME},
     http=("DELETE", "/api/shots/{shot_id}/cast/{cast_id}/keys/{frame}"))
tool("pose_walk", "Walk (or run) from where they stand (or `from`) through `via` to `to` ([x, z] m) over start..end, "
     "standing at both ends unless moving_in / moving_out (going at start / end); too fast to walk becomes a run (`note`). "
     "Replaces keys there.",
     {"shot_id": SHOT, "cast_id": CAST, "start": FRAME, "end": FRAME, "to": VEC("", 2), "from": VEC("", 2),
      "via": ARR("Points to pass on the way, [x, z] m", VEC("", 2)), "run": BOOL(), "moving_in": BOOL(), "moving_out": BOOL(),
      "style": STR("normal, tired, sneak, confident, happy, march, waddle (big-footed bodies waddle anyway)"),
      "stride": NUM("Meters per step (default from speed and leg length)")},
     ["start", "end", "to"], http=("POST", "/api/shots/{shot_id}/cast/{cast_id}/walk"))
tool("pose_turn", "Turn on the spot to face `yaw` (degrees: 0 toward +z, 90 toward +x) or the point `toward` [x, z], "
     "stepping around with the head leading, over frames start..end. Replaces keys there.",
     {"shot_id": SHOT, "cast_id": CAST, "start": FRAME, "end": FRAME, "yaw": NUM("Direction to face"),
      "toward": VEC("[x, z] to face", 2)}, ["start", "end"], http=("POST", "/api/shots/{shot_id}/cast/{cast_id}/turn"))
tool("pose_jump", "Jump from where they stand (or `from`) to `to` ([x, z] m) over start..end: crouch, push-off, an arc "
     "`height` m high, a landing pose (default superhero_landing). flips (negative back) and twist (degrees).",
     {"shot_id": SHOT, "cast_id": CAST, "start": FRAME, "end": FRAME, "to": VEC("", 2), "from": VEC("", 2),
      "height": NUM("Apex of the pelvis arc above the floor, meters (default 1)"), "flips": NUM(), "twist": NUM(),
      "land": STR("Landing preset (default superhero_landing)")},
     ["start", "end", "to"], http=("POST", "/api/shots/{shot_id}/cast/{cast_id}/jump"))
tool("pose_get", "The evaluated pose at a frame with joint world positions (m) and screen positions (0..1, [0,0] "
     "top-left): where hands and feet land relative to props and each other.",
     {"shot_id": SHOT, "cast_id": CAST, "frame": FRAME}, http=("GET", "/api/shots/{shot_id}/cast/{cast_id}/pose"),
     ren={"frame": "f"})
tool("rig_info", "Rig reference: conventions, posable joints, the joint tree, pose presets with notes, the body schema and "
     "its mannequin presets.",
     fn=_rig_info, ro=True)

# Tools: cameras and layout blocks -----------------------------------------------------------------------------------
REL = OBJ("{cast_id, joint (default chest for look_at, pelvis for follow), offset [x,y,z] meters}; false clears it")
tool("camera3d_key", "Key the STAGING camera (3D): pos/target m, fov vertical degrees (50-70 action, 20-30 tele), roll dutch "
     "(+ clockwise); look_at tracks a joint, follow carries the camera with one. Omitted values keep current ones.",
     {"shot_id": SHOT, "frame": FRAME, "pos": VEC(), "target": VEC(), "fov": NUM(), "roll": NUM(), "look_at": REL,
      "follow": OBJ("as look_at"), "ease": EASE}, ["frame"],
     http=("PUT", "/api/shots/{shot_id}/camera3d/keys"), ren={"frame": "f"})
tool("camera_key", "Key the 2D compositing camera: pan_x/pan_y in pixels (+pan_x moves the view right, content left), zoom "
     "(1 = none), rotation in degrees. Layers with parallax < 1 move less. Pans, push-ins and shakes cost no "
     "images: prefer them to redrawing.",
     {"shot_id": SHOT, "frame": FRAME, "pan_x": NUM(), "pan_y": NUM(), "zoom": NUM(), "rotation": NUM(), "ease": EASE},
     ["frame"], http=("PUT", "/api/shots/{shot_id}/camera/keys"), ren={"frame": "f"})
tool("camera_key_delete", "Delete a camera key (a camera keeps at least one). which: '2d' (default) or '3d' (staging).",
     {"shot_id": SHOT, "frame": FRAME, "which": STR(enum=["2d", "3d"])}, ["shot_id", "frame"],
     fn=lambda api, a: api.request("DELETE", f"/api/shots/{a['shot_id']}/{'camera3d' if a.get('which') == '3d' else 'camera'}"
                                   f"/keys/{a['frame']}"))
tool("object_add", "Place a layout block (box, cylinder, sphere) for floors, walls, furniture, landmarks (+Y up).",
     {"shot_id": SHOT, **OBJ_FIELDS}, ["name"], http=("POST", "/api/shots/{shot_id}/objects"))
tool("object_update", "Move, resize or recolor (color, emissive, opacity) a layout block (moving ones: object_key).",
     {"shot_id": SHOT, "object_id": STR(), **OBJ_BARE},
     http=("PATCH", "/api/shots/{shot_id}/objects/{object_id}"))
tool("object_fit", "Match a layout block to where the approved plate painted it: from render_frame give base = [[x, y], [x, y]] "
     "frame px of its front-bottom ends on the floor and top = [x, y] above them.",
     {"shot_id": SHOT, "object_id": STR("Object id (obj_...)"), "frame": FRAME,
      "base": ARR("", ARR(items=NUM())), "top": VEC("", 2),
      "depth": NUM("Meters"), "floor": NUM("Meters")}, ["shot_id", "object_id", "base"],
     http=("POST", "/api/shots/{shot_id}/objects/{object_id}/fit"))
tool("object_delete", "Remove a layout block.", {"shot_id": SHOT, "object_id": STR("obj_...")},
     http=("DELETE", "/api/shots/{shot_id}/objects/{object_id}"))

# Tools: layers ------------------------------------------------------------------------------------------------------
tool("layer_add", "Add a layer (bottom to top; `index` inserts): background (a plate: paint_background), "
     "vector (speed lines, flashes, bars), image (a blob still), guide; cel layers come from cast_add. Cheap motion: "
     "layer_key, parallax, `cycle`, `effects` shake/flash.",
     {"shot_id": SHOT, "kind": STR(enum=model.LAYER_KINDS), "index": INT(), **LAYER_FIELDS}, ["kind"],
     http=("POST", "/api/shots/{shot_id}/layers"))
tool("layer_update", "Change layer fields (same as layer_add) or reorder with `index`.",
     {"shot_id": SHOT, "layer_id": LAYER, "index": INT(), **LAYER_BARE},
     http=("PATCH", "/api/shots/{shot_id}/layers/{layer_id}"))
tool("layer_reregister", "Conform every approved drawing on a cast member's cel layer to the rig again, from its raw image. "
     "After moving the character or camera, refit=true re-frames each drawing around the mannequin: modest re-staging "
     "needs no redraws.",
     {"shot_id": SHOT, "layer_id": LAYER, "refit": BOOL()}, ["shot_id", "layer_id"],
     http=("POST", "/api/shots/{shot_id}/layers/{layer_id}/reregister"))
tool("layer_delete", "Delete a non-cel layer (remove the cast member to drop a cel layer).", {"shot_id": SHOT, "layer_id": LAYER},
     http=("DELETE", "/api/shots/{shot_id}/layers/{layer_id}"))
tool("layer_key", "Key a layer transform property at a frame (x/y pixels, scale factor, rotation/skew degrees, opacity "
     "0..1, blur px). Slides, zooms, squash-and-stretch, fades, rack focus need no new drawings; ease 'hold' keeps the value until the next key.",
     {"shot_id": SHOT, "layer_id": LAYER_DOC, "prop": STR(enum=KEYED), "frame": FRAME, "value": NUM(), "ease": EASE},
     ["prop", "frame", "value"],
     http=("PUT", "/api/shots/{shot_id}/layers/{layer_id}/keys"), ren={"frame": "f", "value": "v"}, post=_layer_keys)
tool("layer_key_delete", "Delete a layer property key.",
     {"shot_id": SHOT, "layer_id": LAYER, "prop": STR(enum=KEYED), "frame": FRAME},
     http=("DELETE", "/api/shots/{shot_id}/layers/{layer_id}/keys/{prop}/{frame}"), post=_layer_keys)

# Tools: titles and credits ------------------------------------------------------------------------------------------
TITLE_TIME = {"start": INT("First frame it shows", minimum=0), "end": INT("Frame it ends before"), "seconds": NUM("Length, instead of end")}
TITLE_LOOK = {
    "style": OBJ("font (sans|display|serif|elegant|comic|mono or a family), weight, size (% height), color, accent, "
                 "outline, shadow, box, line_spacing, align, anchor (tl..br), dx, dy, width, caps"),
    "anim": OBJ("in (fade|slide|type), out (fade|slide), side, in_frames, out_frames, motion (roll|crawl)")}

tool("title_add", "Text on the picture from a template (a layer every export includes). lower_third takes name and role, "
     "end_credits no text (made from the project). Each `text` line fills the next slot.",
     {"shot_id": SHOT, "template": STR(enum=["opening_title", "title_card", "lower_third", "caption", "chapter_card", "end_credits"]),
      "text": STR(), **TITLE_TIME, **TITLE_LOOK}, ["shot_id", "template"],
     fn=lambda api, a: _title_call(api, "POST", f"/api/shots/{a['shot_id']}/titles", a))
tool("title_update", "Change a title's words, template, style, timing or animation; only what you give changes (layer_delete removes one).",
     {"shot_id": SHOT, "layer_id": LAYER, "template": STR(), "text": STR(), **TITLE_TIME, "style": OBJ("As title_add"),
      "anim": OBJ("As title_add")}, ["shot_id", "layer_id"],
     fn=lambda api, a: _title_call(api, "PATCH", f"/api/shots/{a['shot_id']}/titles/{a['layer_id']}", a))
tool("credits_generate", "End credits made from the project (name and roles, characters and voices, music, "
     "tools) in a new final shot as long as the roll needs, or in `shot_id`; replace=true remakes over edits.",
     {"project_id": STR(), "shot_id": SHOT, "seconds": NUM("Roll length"), "replace": BOOL()}, ["project_id"],
     http=("POST", "/api/projects/{project_id}/credits"))

# Tools: drawing -----------------------------------------------------------------------------------------------------
tool("draw_key", "Queue ONE key drawing on a cast member's cel layer at `frame`. The worker gets the sheet, pose guide, "
     "extra views, neighbouring drawings and the plate. `after`: the previous key's frame, so keys are drawn in order "
     "from each other. render_guide first.",
     {"shot_id": SHOT, "layer_id": LAYER, "frame": FRAME, "direction": DIRECTION_DOC,
      "after": ARR("Frames of drawings on this layer to wait for and draw from", INT())}, ["frame"],
     http=("POST", "/api/shots/{shot_id}/layers/{layer_id}/key-drawing"), ren={"frame": "f"}, post=lambda r, a: _job(r))
tool("plan_inbetweens", "In-betweens between two requested key drawings (`start`, `end`), midpoint first on the layer's cadence "
     "(step 1 ones, 2 twos, 3 threes), each drawn from both neighbours once approved. One image per slot: prefer twos, "
     "holds and cycles.",
     {"shot_id": SHOT, "layer_id": LAYER, "start": FRAME, "end": FRAME, "step": INT(minimum=1, maximum=4),
      "direction": DIRECTION, "frames": ARR("Explicit frames to draw instead of a cadence", INT())}, ["start", "end"],
     http=("POST", "/api/shots/{shot_id}/layers/{layer_id}/inbetweens"))
tool("fill_motion", "Time a cel layer from its rig: plan drawings where the shown one strays more than `bound` (0.03 of "
     "figure height) from the rig, in-betweens midpoint first. Then shot_qa, review_sequence once drawn. Mouth and eyes "
     "layers get a drawing where the shape, blink, expression or head drawing changes; the same shape on the same head "
     "drawing is reused (`reused`, no job).",
     {"shot_id": SHOT, "layer_id": LAYER, "bound": NUM(), "direction": DIRECTION,
      "every": INT("Longest hold while the rig moves (default 2: at least twos)"), "key_every": INT("Extra keys this often in a run (default 0: only at its end)")},
     ["shot_id", "layer_id"], http=("POST", "/api/shots/{shot_id}/layers/{layer_id}/fill"))
WHERE = {"target": ARR("World point [x, y, z]", NUM()), "object_id": STR("Layout block"), "other": STR("Cast member"),
         "joint": STR("Their joint, or lips/eyes/chin/nose"), "at": STR("Block point: center or top")}
tool("pose_reach", "Solve a hand or foot onto a point (or block, or another member's joint) at frame f.",
     {"shot_id": SHOT, "cast_id": CAST, "f": FRAME, "side": STR(enum=["l", "r"]), "limb": STR(enum=["hand", "foot"]),
      **WHERE}, ["shot_id", "cast_id", "f", "side"], http=("POST", "/api/shots/{shot_id}/cast/{cast_id}/reach"))
tool("pose_look", "Turn the head toward a point, block or another member at frame f.",
     {"shot_id": SHOT, "cast_id": CAST, "f": FRAME, **{k: {a: b for a, b in v.items() if a != "description"} for k, v in WHERE.items()}},
     ["shot_id", "cast_id", "f"], http=("POST", "/api/shots/{shot_id}/cast/{cast_id}/look"))
tool("pose_sit", "Seat a member at frame f on the floor, a height or a block's top, feet flat; with `start` they sit "
     "down over start..f from standing (the seat behind them).",
     {"shot_id": SHOT, "cast_id": CAST, "f": FRAME, "seat": NUM("Seat height m"), "object_id": STR("Block to sit on"),
      "start": FRAME}, ["shot_id", "cast_id", "f"], http=("POST", "/api/shots/{shot_id}/cast/{cast_id}/sit"))
tool("pose_stand", "Stand up from sitting at `start` to standing over the feet at f.",
     {"shot_id": SHOT, "cast_id": CAST, "start": FRAME, "f": FRAME}, ["shot_id", "cast_id", "start", "f"],
     http=("POST", "/api/shots/{shot_id}/cast/{cast_id}/stand"))
tool("pose_plant", "Ground a member's keys: soles flat, lowest point on the floor.",
     {"shot_id": SHOT, "cast_id": CAST, "frames": ARR("Key frames (default all)", INT())}, ["shot_id", "cast_id"],
     http=("POST", "/api/shots/{shot_id}/cast/{cast_id}/plant"))
tool("object_key", "Key a layout block's place at a frame (pos m; rot_y degrees, or rot [x, y, z] to tilt): it moves between "
     "keys and stays out of background plates (draw_prop gives it a layer). Not while held.",
     {"shot_id": SHOT, "object_id": STR("Block id"), "frame": FRAME, "pos": VEC("Base center, meters"), "rot_y": NUM(),
      "rot": VEC(), "ease": EASE}, ["shot_id", "object_id", "frame"],
     http=("PUT", "/api/shots/{shot_id}/objects/{object_id}/keys"), ren={"frame": "f"})
tool("pick_up", "A character picks a layout block up with a hand at `frame`: the arm reaches for it over the frames before "
     "(bending when it is low), then it follows the hand; pose_walk and pose_turn keep the arm steady. Walk them within "
     "arm's reach first.",
     {"shot_id": SHOT, "cast_id": CAST, "object_id": STR("Block id"), "frame": FRAME, "side": STR(enum=["l", "r"])},
     ["shot_id", "cast_id", "object_id", "frame"], http=("POST", "/api/shots/{shot_id}/cast/{cast_id}/pick-up"),
     ren={"frame": "f"})
tool("put_down", "The character sets what they hold down at `frame`, upright: on the floor in front of them (or `at` [x, z]) "
     "or on block `onto`.",
     {"shot_id": SHOT, "cast_id": CAST, "frame": FRAME, "object_id": STR("Block id, if they hold several"),
      "onto": STR("Block to set it on"), "at": ARR(items=NUM())},
     ["shot_id", "cast_id", "frame"], http=("POST", "/api/shots/{shot_id}/cast/{cast_id}/put-down"), ren={"frame": "f"})
tool("stage_plan", "Stage the shot's environment floor plan as layout blocks (replaces blocks staged from it before).",
     {"shot_id": SHOT, "environment_id": STR("Defaults to the shot's")}, ["shot_id"],
     http=("POST", "/api/shots/{shot_id}/stage-plan"))
tool("scene_create", "Create a scene: one continuous action filmed by several cameras (starts with Camera A, one cut).",
     {"project_id": STR("Project id"), "name": STR(), "duration": INT("Frames"), "source": SRC}, ["project_id", "name"],
     http=("POST", "/api/projects/{project_id}/scenes"))
tool("scene_from_shot", "Turn a shot into a scene (its action and camera become the scene's; the shot is cut 1).",
     {"shot_id": SHOT}, ["shot_id"], http=("POST", "/api/shots/{shot_id}/to-scene"))
tool("scene_get", "A scene: action, cameras, cuts, shots.", {"scene_id": STR()},
     ["scene_id"], http=("GET", "/api/scenes/{scene_id}"))
tool("camera_add", "Add a scene camera at pos/target (one key, all scene long) or copying another's keys.",
     {"scene_id": STR(), "name": STR(), "copy_from": STR("Camera id to copy"), "pos": VEC(), "target": VEC()},
     ["scene_id"], http=("POST", "/api/scenes/{scene_id}/cameras"))
tool("scene_camera_key", "Key a scene camera at a scene frame.",
     {"scene_id": STR(), "camera_id": STR(), "f": INT("Scene frame"),
      "pos": VEC(), "target": VEC(), "fov": NUM(), "roll": NUM(), "ease": EASE,
      "look_at": OBJ("as camera3d_key"), "follow": OBJ("as camera3d_key")},
     ["scene_id", "camera_id", "f"], http=("PUT", "/api/scenes/{scene_id}/cameras/{camera_id}/keys"))
tool("scene_cuts", "Set a scene's edit: [{camera_id, start, end, look?, lights?}] scene frames in order; each cut is a shot. A cut's look (over "
     "the scene's) and lights (instead) are its own; omitted they stay, null clears.",
     {"scene_id": STR(), "cuts": ARR("Cuts", OBJ())}, ["scene_id", "cuts"],
     http=("PUT", "/api/scenes/{scene_id}/cuts"))
tool("depth_order", "Stack cast and set-piece layers by camera depth at `frame` (farthest first).",
     {"shot_id": SHOT, "frame": FRAME}, ["shot_id"], http=("POST", "/api/shots/{shot_id}/depth-order"))
tool("part_layer", "Split a cast member into cels: a head over the body, then eyes (with brows) and a mouth: edits of the head "
     "drawing laid on it, the only ones redrawn to talk, blink and emote. Draw the head first; fill_motion plans each layer.",
     {"shot_id": SHOT, "cast_id": CAST, "part": STR("Default head", enum=["head", "eyes", "mouth"])}, ["shot_id", "cast_id"],
     http=("POST", "/api/shots/{shot_id}/cast/{cast_id}/part-layer"))
tool("clear_drawings", "Remove drawings from a cel layer (all, `frames`, except `keep`) after re-animating it.",
     {"shot_id": SHOT, "layer_id": LAYER, "frames": ARR("Frames to remove (default all)", INT()),
      "keep": ARR("Frames to keep", INT())}, ["shot_id", "layer_id"],
     http=("POST", "/api/shots/{shot_id}/layers/{layer_id}/clear"))
tool("shot_qa", "Per cast layer: pose error vs the rig, under-drawn frames (over pose_bound), scale spread, pops (smooth = "
     "near zero); face layers: wrong-shape frames. outdated: drawings whose pose, camera, end key or design "
     "changed since (frames, why, job_ids for job_redraw). acceptance: the plan's criteria, pass/fail/unknown; "
     "done when all pass.",
     {"shot_id": SHOT, "pose_bound": NUM(), "jump_bound": NUM()}, ["shot_id"],
     http=("GET", "/api/shots/{shot_id}/qa"), ro=True)
tool("review_sequence", "SEE and judge a run of drawn frames together, from their pixels: a contact sheet (flagged frames "
     "outlined) and flags for pops, colour flicker, foot slips, size drift, off-model colours and pose, each with severity, a "
     "sentence and a redraw note for job_redraw or draw_key. At most 48 frames. Numbers cannot judge acting.",
     {"shot_id": SHOT, "layer_id": STR("A cel layer (default every character layer)"), "start": FRAME, "end": FRAME,
      "overlay": BOOL("Mannequins over the drawings")}, ["shot_id", "start", "end"], fn=_review_sequence, ro=True)
tool("paint_background", "Queue a background plate from the layout guide (staging camera at `frame`, blocks, scale figures) and "
     "the environment. A turning camera: mapped=true (pinned in 3D) with cover, several layers (`name`) for big turns.",
     {"shot_id": SHOT, "layer_id": STR("Background layer; default the first"), "environment_id": STR("Default: the shot's"),
      "direction": DIRECTION, "extend": ARR("[left, top, right, bottom] fractions of the frame to paint beyond it (2D pans)", NUM()),
      "frame": FRAME, "mapped": BOOL(),
      "cover": VEC("[first, last] frames a mapped plate must cover", 2),
      "depth": NUM("Mapped plates: meters to the card (parallax); default infinitely far"),
      "name": STR("Paint onto a new background layer with this name"),
      "blocks": ARR("Block ids the guide shows (default all that stand still; [] none)", STR()),
      "context": BOOL("Give the shot's action text (default true)"),
      "view": OBJ("Mapped plates: {pos, target, fov} instead of the staging camera (a sky: target above pos)")},
     http=("POST", "/api/shots/{shot_id}/background"), post=lambda r, a: _job(r))

tool("paint_plates", "Cover a camera move with the fewest camera-mapped plates for frames first..last (min_res, 0.4; 0.25 for "
     "whips), a chain from `start` (first/last/middle), each on its own background layer; plan_only=true plans.",
     {"shot_id": SHOT, "first": FRAME, "last": FRAME, "name": STR("Layer name prefix"), "direction": DIRECTION,
      "min_res": NUM(), "depth": NUM("Meters (for a travelling camera)"), "start": STR(enum=["first", "last", "middle"]),
      "plan_only": BOOL(), "after": STR("Background layer whose approved plate the first one continues"),
      "blocks": ARR("Block ids the guides show (default all; leave out set pieces drawn as cut-outs)",
                    STR())},
     ["shot_id", "first", "last"], http=("POST", "/api/shots/{shot_id}/plates"))
tool("draw_prop", "Queue a layout block's linked library item as its own cut-out layer, drawn where the block stands "
     "(animate a moving one with layer_key): set pieces a character passes behind or in front of (front=true, the default, "
     "stacks it above them). The rest of the set belongs in the background plate.",
     {"shot_id": SHOT, "object_id": STR("Layout block id"), "direction": DIRECTION, "front": BOOL(),
      "frame": FRAME, "mapped": BOOL("Pin the cut-out in the 3D world (a card at the block's depth) for a moving camera")},
     ["shot_id", "object_id"], http=("POST", "/api/shots/{shot_id}/objects/{object_id}/draw"), post=lambda r, a: _job(r))

# Tools: jobs and review ---------------------------------------------------------------------------------------------
tool("jobs_list", "Recent jobs (digest, newest last). status: waiting, queued, running, review, approved, rejected, failed or "
     "cancelled (comma-separate several). `blob` is the result: view_image it.",
     {"status": STR(), "shot_id": SHOT, "limit": INT("Default 40")}, http=("GET", "/api/jobs"), ren={"shot_id": "shot"},
     post=lambda r, a: [_job(j) for j in r[-int(a.get("limit") or 40):]])
tool("job_get", "One job in full: request, exact prompt and images sent, result, review history, error. A drawing in review "
     "adds its strip among its neighbours in the shot, guide over it, and checks.",
     JOBID, ["job_id"], fn=_job_get, ro=True)
tool("review_queue", "Images waiting for review, with the review policy and whether YOU may approve each (you_may_approve). "
     "Check each with view_image against its references and the pose guide.",
     {"shot_id": SHOT}, fn=_review_queue, ro=True)
tool("job_approve", "Approve an image in review so it becomes a source of truth, if the review policy lets agents approve "
     "that class (else refused: leave a note_add). Approve only what matches the references and pose guide.", {**JOBID, "note": NOTE},
     ["job_id"], http=("POST", "/api/jobs/{job_id}/approve"), post=lambda r, a: _job(r))
tool("job_reject", "Reject an image in review (it never becomes a reference or endpoint). regenerate=true queues "
     "a fresh attempt with your note as corrections: say what to fix and which reference to follow.", {**JOBID, "note": NOTE_DOC, "regenerate": BOOL()},
     http=("POST", "/api/jobs/{job_id}/reject"))
tool("job_redraw", "Queue another attempt with correction notes (the earlier result stays in review until rejected). "
     "region: redraw only that part, the rest kept exactly.",
     {**JOBID, "note": NOTE, "region": OBJ("{x, y, w, h} or [[x, y], ...], frame px")}, ["note"],
     http=("POST", "/api/jobs/{job_id}/redraw"), post=lambda r, a: _job(r))
tool("job_cancel", "Cancel a job that has not finished (stops it if running).", JOBID, http=("POST", "/api/jobs/{job_id}/cancel"),
     post=lambda r, a: _job(r))
tool("job_retry", "Retry a failed or cancelled job.", JOBID, http=("POST", "/api/jobs/{job_id}/retry"), post=lambda r, a: _job(r))
tool("job_bump", "Move a waiting or queued job to the front of the queue (a plate others depend on).", JOBID, http=("POST", "/api/jobs/{job_id}/bump"), post=lambda r, a: _job(r))

# Tools: sound -------------------------------------------------------------------------------------------------------
CUE = STR()  # cue_…, from audio_list or audio_cue_add


def _cue_view(c):
    d = {k: c[k] for k in ("id", "kind", "start", "end", "text", "direction", "speaker", "volume_db", "length", "loop",
                           "stale") if c.get(k) not in (None, "", False)}
    d["take"] = {"seconds": c["take"]["seconds"], "job": c["take"]["job"]} if c.get("take") else None
    d["takes"] = [{k: t[k] for k in ("job_id", "status", "seconds", "error", "current") if t.get(k) not in (None, False)}
                  for t in c.get("takes_info") or []]
    if c.get("voice"):
        d["voice"] = c["voice"]["name"]
    return d


def _audio_list(api, a):
    r = api.get(f"/api/shots/{a['shot_id']}/audio")
    return {"fps": r["fps"], "duration": r["duration"], "cues": [_cue_view(c) for c in r["cues"]],
            "cast_voices": {v["name"]: (v["voice"] or {}).get("name") for v in r["voices"]}, "usage": r["usage"]}


CUE_FIELDS = {"start": INT("Frame (negative: before this shot, in a scene)"),
              "text": STR(), "cast_id": CAST, "direction": STR("Dialogue delivery: short phrases, 'whispering, urgent'"),
              "length": INT("Frames; sfx/music: the length asked for; a loop's end"), "volume_db": NUM("-60..12"),
              "fade_in": INT("Frames"), "fade_out": INT("Frames"), "loop": BOOL("Repeat to fill `length`")}
CUE_BARE = {k: {a: b for a, b in v.items() if a != "description"} for k, v in CUE_FIELDS.items()}
LIBRARY_ONLY = ("gender", "age", "accent", "language", "use_case")


def _voices_list(api, a):
    """The account's voices, or with library=true ElevenLabs' public Voice Library (GET /api/voices/library)."""
    library = a.pop("library", False)
    wrong = [k for k in LIBRARY_ONLY if a.get(k)]
    if wrong and not library:
        raise ToolError(f"{', '.join(wrong)}: these filters are for the Voice Library, set library=true to use them")
    return api.get("/api/voices/library" if library else "/api/voices", **a)


tool("voices_list", "Voices to cast: the account's, or (library=true) ElevenLabs' public Voice Library of actors, "
     "filtered by gender, age (young|middle_aged|old), accent, language (en), use_case (characters_animation, "
     "narrative_story...), category; a library voice has the public_owner_id voice_save needs.",
     {"library": BOOL(), "search": STR(), "gender": STR(), "age": STR(), "accent": STR(), "language": STR(), "use_case": STR(),
      "category": STR(enum=["premade", "cloned", "generated", "professional", "high_quality", "famous"]),
      "limit": INT("Default 25"), "page_token": STR()}, fn=_voices_list, ro=True)
tool("voice_design", "Design a voice from a description (20-1000 characters: age, gender, accent, tone, pace, character): "
     "three paid previews the PERSON auditions (you cannot hear); ask which they like, then voice_save with design_id + index.",
     {"description": STR(), "text": STR("Sample line, 100-1000 characters (default: ElevenLabs writes one)"),
      "asset_id": ASSET}, ["description"], http=("POST", "/api/voices/design"),
     post=lambda r, a: {"design_id": r["id"], "previews": [{"index": p["index"], "seconds": p["seconds"]} for p in r["previews"]],
                        "text": r["text"]})
tool("voice_save", "Give a character its voice: voice_id (voices_list), with public_owner_id and the voice's name for a Voice "
     "Library voice (it is added to the account), or design_id + index (a voice_design preview). settings: stability "
     "(eleven_v3: 0 creative, 0.5 natural, 1 robust), similarity_boost, style, speed 0.7-1.2.",
     {"asset_id": ASSET, "voice_id": STR(), "public_owner_id": STR(), "design_id": STR(), "index": INT(), "name": STR(),
      "description": STR(), "settings": OBJ(), "model": STR("Overrides the studio's tts_model for this voice")}, ["asset_id"],
     http=("POST", "/api/assets/{asset_id}/voice"), post=lambda r, a: r["voice"])
tool("audio_cue_add", "A sound on the shot's timeline (a scene's shots share it). dialog: text = the words ([laughs] "
     "works), cast_id = speaker; sfx: text = the effect, length frames; music: text = prompt; ambience: a "
     "looped bed. Silent until an audio_take is approved.",
     {"shot_id": SHOT, "kind": STR(enum=list(audio.KINDS)), **CUE_FIELDS, "source": SRC}, ["kind", "text"],
     http=("POST", "/api/shots/{shot_id}/audio"))
tool("audio_cue_update", "Change a cue. An approved take stays (stale=true when the words changed): queue a new take.",
     {"shot_id": SHOT, "cue_id": CUE, **CUE_BARE}, ["shot_id", "cue_id"],
     http=("PATCH", "/api/shots/{shot_id}/audio/{cue_id}"))
tool("audio_cue_delete", "Remove a cue and cancel its takes in flight.", {"shot_id": SHOT, "cue_id": CUE},
     http=("DELETE", "/api/shots/{shot_id}/audio/{cue_id}"))
tool("audio_take", "Queue take(s) of a cue with ElevenLabs (count 1-4 alternatives); they wait for review like drawings. You "
     "cannot hear them: tell the person to listen unless policy lets you approve. A line "
     "needs its speaker's voice; refused past the monthly allowance.",
     {"shot_id": SHOT, "cue_id": CUE, "count": INT(), "note": NOTE}, ["shot_id", "cue_id"],
     http=("POST", "/api/shots/{shot_id}/audio/{cue_id}/take"), post=lambda r, a: [_job(j) for j in r])
tool("audio_list", "A shot's sound: cues (start, end, text, speaker, voice, approved take, stale, each take's status) and "
     "which cast members have a voice. Look here before queueing.", {"shot_id": SHOT}, ["shot_id"], fn=_audio_list, ro=True)
tool("audio_quota", "This month's sound spending against the studio's allowance (characters = ElevenLabs credits; cap 0 = "
     "none) and the account's credits. Check before long music or many takes.", http=("GET", "/api/audio/quota"))

# Tools: script ------------------------------------------------------------------------------------------------------
def _made(item):
    """One short string for a thing made from a script line: 'cue cue_ab12 dialog take=approved STALE'."""
    bits = [item["type"], item["id"], item.get("kind"), item.get("name") if item["type"] in ("scene", "shot", "motion") else None]
    if item.get("take"):
        bits.append(f"take={item['take']}")
    return " ".join(str(b) for b in bits if b) + (" STALE" if item.get("state") == "stale" else "")


def _script_get(api, a):
    r = api.get("/api/script", project_id=a.get("project_id"), version=a.get("version"))
    if a.get("version") is not None:
        return r
    out = {"project_id": r["project_id"], "version": r["version"], "summary": r["summary"],
           "scenes": [{k: s[k] for k in ("number", "heading", "status", "lines", "characters")} for s in r["scenes"] if not s["preamble"]],
           "stale": [{"was": s["was"], "now": s["now"], "items": [_made(i) for i in s["items"]]} for s in r["stale"]]}
    if a.get("scene") is not None:
        scene = str(a["scene"])
        if scene not in {s["number"] for s in r["scenes"]}:
            raise ToolError(f"no scene {scene} (scenes: {', '.join(s['number'] for s in r['scenes'] if not s['preamble'])})")
        out["lines"] = [{"id": e["id"], "kind": e["kind"], "text": e["text"], **({"who": e["character"]} if e["kind"] in ("dialogue", "parenthetical") else {}),
                         **({"how": e["delivery"]} if e.get("delivery") else {}), **({"ext": e["ext"]} if e.get("ext") and e["kind"] == "dialogue" else {}),
                         **({"note": e["notes"]} if e.get("notes") else {}),
                         **({"made": [_made(i) for i in e["links"]]} if e.get("links") else {})} for e in r["elements"] if e["scene"] == scene]
    if a.get("text"):
        out["text"] = r["text"]
    return out


tool("script_get", "The screenplay (Fountain): summary (speaking roles with library character and voice, places), scenes with "
     "breakdown status, stale lines (was, now, what they made). scene=N lists its lines with ids, delivery and what each made; "
     "text=true adds the Fountain text; version=N an earlier one.",
     {"project_id": STR("Default: this conversation's"), "scene": STR("Scene number as listed: 2 or 7A"), "text": BOOL(),
      "version": INT()}, fn=_script_get, ro=True)
tool("script_update", "Write the screenplay in plain Fountain. text replaces all, append adds at the end, find+replace changes "
     "one passage (must stand once). Keep the person's words unless asked: things made from changed lines go stale.",
     {"project_id": STR(), "text": STR(), "append": STR(), "find": STR(), "replace": STR()}, http=("PUT", "/api/script"),
     post=lambda r, a: {"version": r["version"], "scenes": r["summary"]["scenes"], "stale_lines": len(r["stale"]), "changes": r.get("changes")})
tool("script_link", "Record what a script line made, so it goes stale when the line changes. items: {asset_id} | {scene_id} | "
     "{shot_id} | {cast_id, shot_id|scene_id} | {cue_id, shot_id|scene_id} | motion {cast_id, shot_id|scene_id, start, end, what}. "
     "Linking again moves it to the new line; remove=true unlinks.",
     {"project_id": STR(), "element_id": STR("Line id from script_get"), "items": ARR("Things made from the line", OBJ()),
      "remove": BOOL()}, ["element_id", "items"], http=("POST", "/api/script/link"))

# Tools: notes -------------------------------------------------------------------------------------------------------
NOTE_ID = {"note_id": STR("note_...")}
tool("notes_list", "Review notes, optionally for one shot and/or status.",
     {"shot_id": SHOT, "status": STR(enum=["open", "resolved"])},
     http=("GET", "/api/notes"), ren={"shot_id": "shot"})
tool("note_add", "Pin a review note to a shot (optionally a frame or range, layer, point x/y in 0..1, job or drawing). "
     "verdict: good, fix, idea, question. Be specific: name what is off against the references and pose guide. Hands "
     "the person a decision when approval is theirs.",
     {"shot_id": SHOT, "text": STR(), "frame": FRAME, "frame_end": FRAME, "layer_id": STR(), "x": NUM(), "y": NUM(),
      "verdict": STR(enum=["good", "fix", "idea", "question"]), "job_id": STR(), "drawing_id": STR()}, ["shot_id", "text"],
     http=("POST", "/api/notes"))
tool("note_reply", "Reply on a note thread; resolve=true also marks it resolved.", {**NOTE_ID, "text": STR(), "resolve": BOOL()},
     ["text"], http=("POST", "/api/notes/{note_id}/replies"))
tool("note_resolve", "Mark a note resolved once the issue is handled.", NOTE_ID, ["note_id"],
     fn=lambda api, a: api.request("PATCH", f"/api/notes/{a['note_id']}", {"status": "resolved"}))

# Tools: seeing and exporting ----------------------------------------------------------------------------------------
tool("render_guide", "SEE the pose guide for a frame (mannequin with a color per limb, onion ghosts). cutout=true (with "
     "cast_id) shows the drawing canvas exactly as the image worker gets it; layout=true only floor and blocks. Check "
     "before drawing.",
     {"shot_id": SHOT, "frame": FRAME, "cast_id": STR("Show only this cast member"),
      "onion": ARR("Frames to ghost (neighboring keys)", INT()), "layout": BOOL(), "cutout": BOOL(), "width": WIDTH_DOC},
     ["shot_id"],
     fn=_render_guide, ro=True)
tool("render_frame", "SEE the composite at a frame (animatic = fast preview, final = approved pixels only): judge timing, "
     "layering, parallax, camera moves. candidates=true shows drawings and plates awaiting review in place.",
     {"shot_id": SHOT, "frame": FRAME, "mode": STR(enum=["animatic", "final"]), "width": WIDTH, "candidates": BOOL()}, ["shot_id"],
     fn=_render_frame, ro=True)
tool("view_image", "SEE any stored image by blob id (library_get views, jobs_list and review_queue results, drawings, "
     "layers). Transparent areas show on light gray.",
     {"blob": STR("64-hex blob id"), "width": WIDTH}, ["blob"], fn=_view_image, ro=True)
tool("export_shot", "Render a shot to mp4 or a PNG zip (project_id: every shot joined in one mp4), approved sound "
     "mixed in. mode final = approved pixels, animatic = mannequin stand-ins. Waits up to wait_s (20, max 90); "
     "call again with export_id if it still runs.",
     {"shot_id": SHOT, "project_id": STR(),
      "format": STR(enum=["mp4", "png"]), "mode": STR(enum=["final", "animatic"]), "wait_s": NUM(),
      "rig": NUM("Mannequin opacity 0..1 over the characters"),
      "export_id": STR("Check an earlier export")}, fn=_export)


# Execution ----------------------------------------------------------------------------------------------------------
def _coerce(v, schema):
    """Models sometimes send numbers or JSON as strings; accept the obvious ones."""
    kind = schema.get("type")
    if isinstance(v, str) and kind in ("array", "object"):
        try:
            return json.loads(v)
        except ValueError:
            return v
    if isinstance(v, str) and kind in ("integer", "number") and re.fullmatch(r"-?\d+(\.\d+)?", v.strip()):
        return int(float(v)) if kind == "integer" else float(v)
    if isinstance(v, float) and kind == "integer" and v == int(v):
        return int(v)
    if isinstance(v, str) and kind == "boolean":
        return v.strip().lower() in ("true", "1", "yes")
    return v


def check_args(t, args):
    schema = t["def"]["inputSchema"]
    if not isinstance(args, dict):
        raise ToolError("arguments must be an object")
    props = schema["properties"]
    for a, b in (("text", "message"), ("message", "text"), ("frame", "f"), ("f", "frame")):  # common slips
        if a in args and a not in props and b in props and b not in args:
            args = {**{k: v for k, v in args.items() if k != a}, b: args[a]}
    unknown = [k for k in args if k not in schema["properties"]]
    if unknown:
        raise ToolError(f"unknown argument(s): {', '.join(unknown)}. This tool takes: "
                        f"{', '.join(schema['properties']) or 'no arguments'}")
    out = {k: _coerce(v, schema["properties"][k]) for k, v in args.items() if v is not None}
    missing = [k for k in schema.get("required", ()) if out.get(k) in (None, "")]
    if missing:
        raise ToolError(f"missing required argument(s): {', '.join(missing)}")
    return out


def run_http(api, t, a):
    method, path = t["http"]
    used = set()

    def fill(m):
        used.add(m.group(1))
        return urllib.parse.quote(str(a[m.group(1)]), safe="")

    path = re.sub(r"\{(\w+)\}", fill, path)
    rest = {t["ren"].get(k, k): v for k, v in a.items() if k not in used}
    return api.request(method, path, query=rest) if method in ("GET", "DELETE") else api.request(method, path, body=rest)


def _image_block(png: bytes, width: int):
    """(MCP image content, caption suffix). Downscales to `width`; transparency is shown on light gray."""
    note = ""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(png))
        im.load()
        if im.mode in ("RGBA", "LA", "P", "PA"):
            im = im.convert("RGBA")
            if im.getchannel("A").getextrema()[0] < 255:
                bg = Image.new("RGBA", im.size, (221, 221, 221, 255))
                bg.alpha_composite(im)
                im, note = bg, " Transparent areas are shown on light gray."
            im = im.convert("RGB")
        if im.width > width:
            im = im.resize((width, max(1, round(im.height * width / im.width))), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "PNG", optimize=True)
        png, note = buf.getvalue(), note + f" Shown at {im.width}x{im.height}."
    except (ImportError, OSError, ValueError):
        pass
    return {"type": "image", "data": base64.b64encode(png).decode("ascii"), "mimeType": "image/png"}, note


def render_result(r) -> dict:
    if isinstance(r, Pic):
        block, note = _image_block(r.png, r.width)
        lead = [{"type": "text", "text": r.lead[:MAX_TEXT]}] if r.lead else []
        return {"content": [*lead, block, {"type": "text", "text": r.caption + note}]}
    text = r if isinstance(r, str) else "ok" if r is None else json.dumps(r, ensure_ascii=False, separators=(",", ":"))
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + f"\n…[truncated {len(text) - MAX_TEXT} characters; ask for less: summary, filters, limit]"
    return {"content": [{"type": "text", "text": text}]}


def call_tool(api, name, args) -> dict:
    t = TOOLS.get(name)
    if not t:
        raise RpcError(-32602, f"Unknown tool: {name}")
    try:
        a = check_args(t, args or {})
        if t["fn"]:
            return render_result(t["fn"](api, a))
        result = run_http(api, t, a)
        return render_result(t["post"](result, a) if t["post"] else result)
    except ToolError as e:
        return {"isError": True, "content": [{"type": "text", "text": str(e)}]}
    except Exception as e:  # noqa: BLE001 - tell the agent what broke instead of dropping the connection
        return {"isError": True, "content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}]}


# Protocol -----------------------------------------------------------------------------------------------------------
def _rpc_error(mid, code, message):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def handle(api, msg):
    """One JSON-RPC message -> response dict (None for notifications and stray responses)."""
    if not isinstance(msg, dict) or ("method" not in msg and not ("result" in msg or "error" in msg)):
        return _rpc_error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid request")
    if "method" not in msg:
        return None
    mid, method, params, notify = msg.get("id"), msg["method"], msg.get("params") or {}, "id" not in msg
    try:
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion") or PROTOCOL, "capabilities": {"tools": {}},
                      "serverInfo": {"name": "animator", "version": __version__}}
            if os.environ.get("ANIMATOR_INSTRUCTIONS", "1") != "0":
                result["instructions"] = INSTRUCTIONS
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": [t["def"] for t in TOOLS.values()]}
        elif method == "tools/call":
            result = call_tool(api, params.get("name"), params.get("arguments"))
        elif notify:
            return None
        else:
            raise RpcError(-32601, f"Method not found: {method}")
    except RpcError as e:
        return None if notify else _rpc_error(mid, e.code, str(e))
    return None if notify else {"jsonrpc": "2.0", "id": mid, "result": result}


def serve_stdio(api=None, stdin=None, stdout=None):
    api = api or Api()
    stdin = stdin or io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", newline="\n")
    stdout = stdout or io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", newline="\n", write_through=True)

    def send(obj):
        stdout.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
        stdout.flush()

    try:
        for line in stdin:
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                send(_rpc_error(None, -32700, "Parse error"))
                continue
            if (reply := handle(api, msg)) is not None:
                send(reply)
    except (BrokenPipeError, KeyboardInterrupt):
        pass


def server_spec(agent: str = "claude", url: str | None = None, home=None, instructions: bool = True) -> dict:
    """How to launch this server: {command, args, env}. Used for the director's MCP config and `mcp-config`."""
    env = {"PYTHONPATH": str(config.ROOT), "ANIMATOR_AGENT": agent, "ANIMATOR_URL": url or config.server_url()}
    if home or os.environ.get("ANIMATOR_HOME"):
        env["ANIMATOR_HOME"] = str(home or os.environ["ANIMATOR_HOME"])
    if not instructions:
        env["ANIMATOR_INSTRUCTIONS"] = "0"
    return {"command": sys.executable, "args": ["-m", "animator", "mcp"], "env": env}


def main():
    serve_stdio()
