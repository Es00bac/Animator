"""Director sessions: the person's conversation with a Claude Code or Codex agent that runs the studio through MCP.

Every message runs one headless CLI turn (`claude -p ...` or `codex exec ...`) on the person's own subscription: API-key
variables are removed from the child's environment, the agent can only use the studio's MCP tools, and the CLI's own
session is resumed on the next message. Sessions live in the "directors" collection ({id, backend, title, project_id,
shot_id, session_ref, state, messages, created, updated}); each message and state change is also published as a
`director.message` / `director.state` event, and the agent's chip is kept current with `studio.agent_status`.
"""

import json
import os
import re
import shlex
import signal
import socket
import subprocess
import threading
import time
import uuid
from collections import deque
from pathlib import Path

from . import model, config
from .mcp import server_spec
from .store import new_id, now
from .studio import StudioError

PROMPT_FILE = Path(__file__).with_name("director_prompt.md")
BACKENDS = ("claude", "codex")
MAX_MESSAGES = 1500
# Variables a director must not inherit: API billing, and another Claude Code session's identity.
API_KEYS = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY"}
DROP = {
    "claude": API_KEYS | {"CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDECODE",
                          "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_EXECPATH",
                          "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_SESSION_ATTENDED",
                          "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_SSE_PORT", "CLAUDE_PID"},
    "codex": API_KEYS,
}
# A director works only through the studio's tools: no shell, files, web or sub-agents.
CLAUDE_DENY = "Bash,Edit,MultiEdit,Write,NotebookEdit,Read,Glob,Grep,WebFetch,WebSearch,Task,Agent"
CODEX_OFF = ("multi_agent", "shell_tool", "unified_exec", "apps", "plugins", "browser_use", "computer_use",
             "image_generation", "view_image", "in_app_browser")


def argv_of(cmd) -> list:
    """A command setting may be a string (split like a shell would) or a list."""
    return list(cmd) if isinstance(cmd, (list, tuple)) else shlex.split(str(cmd))


def toml(v) -> str:
    """A TOML value for `codex -c key=value`."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (list, tuple)):
        return "[" + ",".join(toml(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ",".join(f"{k}={toml(x)}" for k, x in v.items()) + "}"
    return json.dumps(str(v), ensure_ascii=False)


def compact(v, depth=0):
    """Shrink a tool input for storage: long strings and lists are cut."""
    if isinstance(v, str):
        return v if len(v) <= 240 else v[:239] + "…"
    if isinstance(v, (list, tuple)):
        return [compact(x, depth + 1) for x in v[:12]] + ([f"…(+{len(v) - 12} more)"] if len(v) > 12 else [])
    if isinstance(v, dict):
        return {k: compact(x, depth + 1) for k, x in list(v.items())[:24]} if depth < 4 else "{…}"
    return v


def is_blob(v) -> bool:
    return isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) is not None


def brief(inp: dict) -> str:
    s = ", ".join(f"{k}={v[:8] + '…' if is_blob(v) else v}" for k, v in inp.items() if isinstance(v, (str, int, float, bool)))
    return s if len(s) <= 140 else s[:139] + "…"


def hint(backend: str, text: str) -> str:
    low = text.lower()
    if any(w in low for w in ("login", "log in", "logged in", "authenticat", "unauthorized")):
        return f" Run `{'claude' if backend == 'claude' else 'codex login'}` in a terminal and sign in with your subscription."
    if "usage limit" in low or "rate limit" in low or "limit reached" in low:
        return " The subscription's usage limit was reached: wait for it to reset, or ask for fewer images and turns."
    return ""


def text_of(content) -> str:
    if isinstance(content, str):
        return content
    return " ".join(b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")


# What a conversation in the Script workspace (the breakdown desk) is told, after the director's guide. The how-to is here, not
# in director_prompt.md, because only this conversation is asked to do it end to end.
SCRIPT_DESK = (
    "This conversation is in the person's **Script workspace**, the breakdown desk. The project's screenplay (`script_get`; "
    "Fountain text) is the source of the production: you turn it into characters, places, scenes, cameras, staging and sound, "
    "and keep everything linked to the lines it came from. Here you may create every kind of library item. Never rewrite the "
    "person's words unless they ask (`script_update`), and say what you are going to make before you start.\n"
    "To break a scene down, read it with `script_get` (scene = its number) and work in this order:\n"
    "1. **Characters and voices first.** For each speaking role with no library character yet (the summary says which have one, "
    "and a voice), `library_create` a character from what the action lines say about them (age, build, face, hair, clothes), "
    "then give it a voice that fits that description: `voices_list` with library=true (the public Voice Library, filtered by the "
    "role's age, gender, accent and use case; the guide says how) and one pick with a reason, or `voice_design` and ask which "
    "preview the person likes, then `voice_save`. Reuse what exists.\n"
    "2. **The location.** An environment (`library_create`, kind environment) from the heading and the action lines, with a "
    "floor plan (`library_update` plan) and the props and furniture the action uses.\n"
    "3. **The scene and its cameras.** `scene_create`, then cameras and cuts for coverage: an establishing shot, singles or "
    "over-the-shoulders for dialogue, a closer shot where a line lands (`camera_add`, `scene_camera_key`, `scene_cuts`); "
    "`stage_plan` the floor plan.\n"
    "4. **Staging from the action lines.** `cast_add`, then walks, turns, sits, reaches and looks (`pose_walk`, `pose_turn`, "
    "`pose_sit`, `pose_reach`, `pose_look`) at frames that fit the pace of the words.\n"
    "5. **Dialogue.** One `audio_cue_add` (kind dialog) per spoken line: the words as written (leave out *emphasis* marks), the "
    "delivery from the parenthetical in direction, started where the mouth opens; then `audio_take`.\n"
    "6. **Sound around it.** Effects (sfx) for audible actions, an ambience for the place, music for the mood, kept under the voices.\n"
    "**Always record the source.** Pass `source` (the line's id from `script_get`) when you create something, or link it afterwards "
    "with `script_link` (a motion is linked through its cast member and its start and end frames); one line may make several "
    "things. When you finish, say what was made, scene by scene, and what waits for the person (sheets to approve, takes to hear).\n"
    "**Update what changed.** `script_get` lists the stale lines (what they were, what they are now) and the things made from "
    "them. Bring those things in line with the new words (cue text, staging, cameras), queue new takes only where the words "
    "changed, link them to the new line with `script_link`, and leave everything else alone. If a line was removed, ask before "
    "dropping what was made from it; the person's own edits come to you with their reasons.")


class Run:
    def __init__(self):
        self.proc = None
        self.thread = None
        self.stopping = False


class Stream:
    """Turns one backend's JSONL events into director messages."""

    def __init__(self, mgr, did):
        self.mgr, self.did = mgr, did
        self.finished = False  # the backend reported a normal end of turn
        self.error = self.last_error = None
        self.lost = False   # the CLI did not know the conversation (Claude Code): the turn is tried again on a fresh one
        self.tools = {}        # tool_use id -> tool name

    def say(self, text):
        if text.strip():
            self.mgr._add(self.did, "assistant", text.strip())

    def tool(self, name, inp, uid=None):
        name = str(name or "tool").removeprefix("mcp__animator__")
        if name == "ToolSearch":  # Claude Code loading tool schemas: not studio work
            return
        if uid:
            self.tools[uid] = name
        inp = inp if isinstance(inp, dict) else {"value": inp}
        # an image the director looks at is attached as `blob`, so the interface can show it
        self.mgr._add(self.did, "tool", brief(inp), tool=name, input=compact(inp), blob=inp.get("blob") if is_blob(inp.get("blob")) else None)

    def failed(self, name, text):
        self.mgr._add(self.did, "tool", f"failed: {' '.join(str(text).split())[:240]}", tool=name)


class ClaudeStream(Stream):
    """`claude -p --output-format stream-json --verbose`: system init, assistant/user messages, a final result."""

    def feed(self, ev):
        t = ev.get("type")
        if t == "system" and ev.get("subtype") == "init":
            fields = {"session_started": True}
            if ev.get("session_id"):
                fields["session_ref"] = ev["session_id"]
            self.mgr._patch(self.did, **fields)
            bad = [s.get("name") for s in ev.get("mcp_servers") or [] if s.get("status") in ("failed", "error", "needs-auth")]
            if bad:
                self.mgr._add(self.did, "system", f"The studio tools did not connect ({', '.join(map(str, bad))}), so "
                              "the director cannot work. Check the studio log in the data folder.")
        elif t == "assistant" and not ev.get("parent_tool_use_id"):
            for b in (ev.get("message") or {}).get("content") or []:
                if b.get("type") == "text":
                    self.say(b.get("text", ""))
                elif b.get("type") == "tool_use":
                    self.tool(b.get("name"), b.get("input"), b.get("id"))
        elif t == "user" and isinstance((ev.get("message") or {}).get("content"), list):
            for b in ev["message"]["content"]:
                if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error"):
                    self.failed(self.tools.get(b.get("tool_use_id"), "tool"), text_of(b.get("content")))
        elif t == "result":
            self.finished = True
            if ev.get("is_error") or str(ev.get("subtype", "")).startswith("error"):
                self.error = str(ev.get("result") or "; ".join(map(str, ev.get("errors") or [])) or
                                 ev.get("subtype") or "Claude Code reported an error.")
                if "No conversation found" in self.error:
                    # The CLI does not know this conversation (another machine began it, or its history was cleared):
                    # the turn is run again at once on a fresh session (DirectorManager._turn), so no message is lost.
                    self.mgr._patch(self.did, session_ref=str(uuid.uuid4()), session_started=False)
                    self.lost = True
                elif "already in use" in self.error:
                    self.mgr._patch(self.did, session_started=True)
                    self.error += " Send your message again."


class CodexStream(Stream):
    """`codex exec --json`: thread.started, item.started/completed (agent_message, mcp_tool_call), turn.completed."""

    def __init__(self, mgr, did):
        super().__init__(mgr, did)
        self.seen = set()

    def feed(self, ev):
        t, item = ev.get("type"), ev.get("item") or {}
        if t == "thread.started" and ev.get("thread_id"):
            self.mgr._patch(self.did, session_ref=ev["thread_id"], session_started=True)
        elif t == "item.completed" and item.get("type") == "agent_message":
            self.say(item.get("text", ""))
        elif t in ("item.started", "item.completed") and item.get("type") in ("mcp_tool_call", "command_execution"):
            mcp = item.get("type") == "mcp_tool_call"
            name = item.get("tool") if mcp else "shell"
            if item.get("id") not in self.seen:
                self.seen.add(item.get("id"))
                self.tool(name, (item.get("arguments") or {}) if mcp else {"command": item.get("command")})
            err = (item.get("error") or {}).get("message") if isinstance(item.get("error"), dict) else item.get("error")
            if t == "item.completed" and (err or item.get("status") == "failed"):
                self.failed(name, err or "the call failed")
        elif t == "turn.completed":
            self.finished = True
        elif t == "turn.failed":
            self.finished, self.error = True, str((ev.get("error") or {}).get("message") or "The turn failed.")
        elif t == "error" and not str(ev.get("message", "")).startswith("Reconnecting"):
            self.last_error = str(ev.get("message"))


def director_host(settings: dict) -> str:
    """Where director turns run: "local", or an ssh host. A host that names this machine is local."""
    host = (settings.get("director_host") or "local").strip()
    if host != "local" and host.split(".")[0].lower() == socket.gethostname().split(".")[0].lower():
        return "local"
    return host


REMOTE_SET = {"claude": {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}, "codex": {}}


def remote_argv(settings: dict, host: str, did: str, backend: str, argv: list) -> list:
    """The ssh command that runs one director turn on `host`: in a working folder of its own there, with the API keys
    that would bill the person's account removed (the host's subscription login is what is used) and the same
    environment a local turn gets. stdin and stdout pass through ssh, so the turn streams as a local one does."""
    unset = " ".join(f"-u {k}" for k in sorted(DROP[backend]))
    sets = " ".join(f"{k}={shlex.quote(v)}" for k, v in REMOTE_SET[backend].items())
    folder = f"$HOME/.cache/animator-director/{did}"
    remote = (f'mkdir -p "{folder}" && cd "{folder}" && exec env {unset} {sets} ' + shlex.join(argv)).replace("  ", " ")
    return [*shlex.split(settings.get("ssh_command") or "ssh"), "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4", host, remote]


class DirectorManager:
    def __init__(self, studio, url: str | None = None):
        self.studio, self.store, self.bus = studio, studio.store, studio.bus
        self.url = url  # how the agents' MCP servers reach this studio; default config.server_url() at launch
        self.runs: dict = {}
        studio.directors = self
        for d in self.store.list("directors"):  # runs cut off by a restart
            if d.get("state") == "working":
                d["state"] = "idle"
                d["messages"].append({"role": "system", "ts": now(), "text": "The studio restarted while this director "
                                      "was working, so the run was interrupted. Send a message to continue."})
                self.store.put("directors", d)

    # Sessions ------------------------------------------------------------------------------------
    @staticmethod
    def agent_id(d: dict) -> str:
        return f"{d['backend']}-{d['id'][-4:]}"

    def get(self, did: str) -> dict:
        d = self.studio._get("directors", did)
        d["agent"] = self.agent_id(d)
        return d

    def list(self):
        out = []
        for d in sorted(self.store.list("directors"), key=lambda x: x["updated"], reverse=True):
            last = d["messages"][-1] if d["messages"] else {}
            out.append({**{k: d[k] for k in ("id", "backend", "title", "project_id", "shot_id", "state", "created", "updated")},
                        "workspace": d.get("workspace"), "asset_id": d.get("asset_id"),
                        "agent": self.agent_id(d), "message_count": len(d["messages"]),
                        "preview": " ".join(str(last.get("text", "")).split())[:120]})
        return out

    def create(self, backend=None, title="", project_id=None, shot_id=None, workspace=None, asset_id=None) -> dict:
        backend = backend or self.studio.settings().get("director_backend") or "claude"
        if backend not in BACKENDS:
            raise StudioError(f"backend must be one of: {', '.join(BACKENDS)}")
        if workspace and workspace not in model.WORKSPACES:
            raise StudioError(f"workspace is one of {', '.join(model.WORKSPACES)}")
        d = {"id": new_id("dir"), "backend": backend, "title": (title or "").strip() or "New conversation",
             "project_id": project_id, "shot_id": shot_id, "workspace": workspace, "asset_id": asset_id,
             "session_ref": str(uuid.uuid4()) if backend == "claude" else None,
             "session_started": False, "state": "idle", "messages": []}
        self.store.put("directors", d)
        self._state(d["id"], "idle")
        return self.get(d["id"])

    def _patch(self, did: str, **fields) -> dict:
        with self.studio.lock:
            d = self.studio._get("directors", did)
            d.update(fields)
            return self.store.put("directors", d)

    def _state(self, did: str, state: str, task: str = "") -> dict:
        d = self._patch(did, state=state)
        agent = self.agent_id(d)
        self.studio.agent_status(agent, state, task or {"idle": "Waiting for you", "stopped": "Stopped"}.get(state, state),
                                 kind=d["backend"])
        self.bus.publish("director.state", f"{d['title']}: {state}", agent, director_id=did, state=state,
                         backend=d["backend"], title=d["title"])
        return d

    def _add(self, did: str, role: str, text: str, **extra):
        msg = {"role": role, "text": text, "ts": now(), **{k: v for k, v in extra.items() if v is not None}}
        with self.studio.lock:
            d = self.studio._get("directors", did)
            d["messages"].append(msg)
            del d["messages"][:-MAX_MESSAGES]
            self.store.put("directors", d)
        self.bus.publish("director.message", " ".join(text.split())[:160], "user" if role == "user" else self.agent_id(d),
                         director_id=did, **{k: v for k, v in msg.items() if k != "ts"})

    # Talking ---------------------------------------------------------------------------------------
    def context_line(self, d: dict, ctx: dict | None) -> str:
        ctx = ctx or {}
        sel, bits = ctx.get("selection") or {}, []
        for label, coll, key in (("project", "projects", "project_id"), ("shot", "shots", "shot_id"), ("scene", "scenes", "scene_id")):
            ident = ctx.get(key) or d.get(key)
            if ident:
                doc = self.store.get(coll, ident)
                bits.append(f'{label} "{doc["name"]}" ({ident})' if doc else f"{label} {ident}")
        if ctx.get("frame") is not None:
            bits.append(f"frame {ctx['frame']}")
        if ctx.get("script_scene"):
            bits.append(f"script scene {ctx['script_scene']}")
        picked = [f"{label} {sel.get(camel) or sel.get(snake)}" for label, camel, snake in
                  (("asset", "assetId", "asset_id"), ("cast member", "castId", "cast_id"), ("layer", "layerId", "layer_id"),
                   ("job", "jobId", "job_id"), ("note", "noteId", "note_id"),
                   ("scene camera", "cameraId", "camera_id")) if sel.get(camel) or sel.get(snake)]
        if picked:
            bits.append("selected " + ", ".join(picked))
        return "[Studio context: " + ("; ".join(bits) or "nothing open") + "]"

    def awareness(self, d: dict, ctx: dict | None) -> str:
        """What the person did since this conversation's last turn (each change with their reason) and the open notes on
        the shot in view: the director builds on these and never silently undoes them."""
        ctx = ctx or {}
        project = ctx.get("project_id") or d.get("project_id")
        # A new conversation starts with the person's last half hour of changes; later turns with what came since.
        since = float(d.get("actions_seen") or 0) or time.time() - 1800
        lines = []
        for a in self.studio.recent_actions(since, project, limit=40):
            shot = self.store.get("shots", a.get("shot_id") or "")
            scene = self.store.get("scenes", a.get("scene_id") or "")
            where = f'"{shot["name"]}"' if shot else f'scene "{scene["name"]}"' if scene else (a.get("where") or a.get("shot_id") or "")
            lines.append(f"- {where}: {a['message']}" + (f" — why: {a['why']}" if a.get("why") else ""))
        out = []
        if lines:
            out.append("[The person's own changes since your last message (build on them; never undo them without "
                       "asking):\n" + "\n".join(lines) + "]")
        shot_id = ctx.get("shot_id") or d.get("shot_id")
        if shot_id and self.store.get("shots", shot_id):
            pv = self.studio.previs_state(shot_id)
            if not pv["ok"]:   # the shot in view cannot be drawn yet: say so before the director queues anything
                out.append(f"[Previs: {pv['text']}]")
        if shot_id:
            notes = [n for n in self.store.list("notes", shot_id=shot_id) if n.get("status") == "open"]
            if notes:
                def rng(n):
                    if n.get("frame") is None:
                        return "whole shot"
                    r = f"frames {n['frame']}-{n['frame_end']}" if n.get("frame_end") not in (None, n["frame"]) else f"frame {n['frame']}"
                    return r + (f" (primary {n['primary']})" if n.get("primary") is not None else "")
                out.append("[Open notes on this shot:\n" + "\n".join(
                    f"- {n['id']} {rng(n)}" + (f" [{n['intent']}]" if n.get("intent") else "") + f": {n['text']}"
                    for n in notes[-20:]) + "]")
        return "\n".join(out)

    def send(self, did: str, text: str, context: dict | None = None) -> dict:
        text = (text or "").strip()
        if not text:
            raise StudioError("Say something to the director first.")
        with self.studio.lock:
            d = self.get(did)
            limit = max(1, int(self.studio.settings().get("max_directors", 2)))
            if d["state"] == "working":
                raise StudioError("This director is still working. Wait for it, or stop it first.")
            if sum(1 for x in self.store.list("directors") if x["state"] == "working") >= limit:
                raise StudioError(f"{limit} director(s) are already working, which is the limit set in Settings. "
                                  "Wait for one to finish or stop it.")
            ctx = context if isinstance(context, dict) else {}
            fields = {k: ctx[k] for k in ("project_id", "shot_id") if ctx.get(k)}
            if d["title"] == "New conversation":
                fields["title"] = " ".join(text.split())[:48]
            self._patch(did, **fields)
            prompt = f"{self.context_line(d, ctx)}\n{self.awareness(d, ctx)}\n\n{text}"
            self._patch(did, actions_seen=time.time())
            self._add(did, "user", text)
            self._state(did, "working", "Working on: " + " ".join(text.split())[:60])
            snapshot = self.get(did)
            run = self.runs[did] = Run()
        run.thread = threading.Thread(target=self._run, args=(did, prompt, run), name=f"director-{did}", daemon=True)
        run.thread.start()
        return snapshot

    def stop(self, did: str) -> dict:
        run = self.runs.get(did)
        if run:
            run.stopping = True
            self._kill(run.proc)
            if run.thread:
                run.thread.join(6)
        return self.get(did)

    def shutdown(self):
        runs = list(self.runs.values())
        for run in runs:
            run.stopping = True
            self._kill(run.proc)
        for run in runs:
            if run.thread:
                run.thread.join(3)

    @staticmethod
    def _kill(proc):
        if proc is None or proc.poll() is not None:
            return
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sig)
                proc.wait(3)
                return
            except subprocess.TimeoutExpired:
                continue
            except (ProcessLookupError, PermissionError):
                return

    # Running a turn ---------------------------------------------------------------------------------
    def system_prompt(self, agent: str, d: dict | None = None) -> str:
        text = PROMPT_FILE.read_text("utf-8").strip() + f"\n\nYour agent id in the studio is {agent}."
        ws = (d or {}).get("workspace")
        if ws == "script":
            text += "\n\n" + SCRIPT_DESK
        elif ws:
            kinds = ", ".join(model.WORKSPACES[ws])
            text += (f"\n\nThis conversation is in the person's **{ws.title()} workspace**. Here you design {kinds} items "
                     f"only: create and refine them (description, reference sheet{', body and rig' if ws == 'character' else ''}"
                     f"{', floor plan' if ws == 'environment' else ''}), nothing else. If the person asks for another kind "
                     "of thing, say which workspace makes it. The studio refuses library_create for other kinds here.")
            if (d or {}).get("asset_id"):
                text += f" The item open in this workspace is {d['asset_id']}."
        return text

    def scope_of(self, agent: str):
        """The kinds a director agent may create, or None when its conversation has no workspace."""
        for d in self.store.list("directors"):
            if self.agent_id(d) == agent and d.get("workspace"):
                return model.WORKSPACES.get(d["workspace"])
        return None

    def project_of(self, agent: str):
        """The project a director agent's conversation is about (what its script calls mean without a project_id)."""
        for d in self.store.list("directors"):
            if self.agent_id(d) == agent:
                return d.get("project_id")
        return None

    def command(self, d: dict) -> tuple:
        """(argv, env, cwd) for one turn of this session. With `director_host` set to another machine the turn runs there
        over ssh (its Claude Code or Codex login is the one used), and its MCP server reaches this studio by URL."""
        s = self.studio.settings()
        agent = self.agent_id(d)
        work = self.store.work_dir(f"director-{d['id']}")
        host = director_host(s)
        url = self.url or config.server_url()
        if host == "local":
            spec = server_spec(agent, url, home=self.store.root, instructions=False)
        else:   # the Animator code on that host, talking to this studio over the network (no data of ours is there)
            spec = {"command": "python3", "args": ["-m", "animator", "mcp"],
                    "env": {"PYTHONPATH": s.get("director_root") or "/usr/share/animator", "ANIMATOR_AGENT": agent,
                            "ANIMATOR_URL": url, "ANIMATOR_INSTRUCTIONS": "0"}}
        prompt, ref, mdl = self.system_prompt(agent, d), d.get("session_ref"), s.get("director_model")
        env = {k: v for k, v in os.environ.items() if k not in DROP[d["backend"]]}
        if d["backend"] == "claude":
            mcp = {"mcpServers": {"animator": {"type": "stdio", **spec}}}
            if host == "local":
                cfg = work / "mcp.json"
                cfg.write_text(json.dumps(mcp))
                cfg = str(cfg)
            else:
                cfg = json.dumps(mcp, separators=(",", ":"))   # --mcp-config takes a JSON string as well as a file
            argv = argv_of(s["claude_command"]) + [
                "-p", "--output-format", "stream-json", "--verbose",
                "--mcp-config", cfg, "--strict-mcp-config",
                "--allowedTools", "mcp__animator", "--disallowedTools", CLAUDE_DENY,
                "--permission-mode", "dontAsk", "--disable-slash-commands",
                "--append-system-prompt", prompt,
                "--resume" if d.get("session_started") else "--session-id", ref]
            if mdl:
                argv += ["--model", mdl]
            env.update(CLAUDE_CODE_DISABLE_CLAUDE_MDS="1", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1")
        else:
            resume = bool(d.get("session_started") and ref)
            argv = argv_of(s["codex_command"]) + ["exec"] + (["resume"] if resume else []) + [
                "--json", "--skip-git-repo-check", "--ignore-user-config"]
            for key, val in [("sandbox_mode", "read-only"), ("approval_policy", "never"), ("web_search", "disabled"),
                             *((f"features.{f}", False) for f in CODEX_OFF), ("developer_instructions", prompt),
                             ("mcp_servers.animator.command", spec["command"]), ("mcp_servers.animator.args", spec["args"]),
                             ("mcp_servers.animator.env", spec["env"]),
                             ("mcp_servers.animator.default_tools_approval_mode", "approve"),
                             ("mcp_servers.animator.startup_timeout_sec", 30), ("mcp_servers.animator.tool_timeout_sec", 180)]:
                argv += ["-c", f"{key}={toml(val)}"]
            if mdl:
                argv += ["-m", mdl]
            argv += ([ref] if resume else []) + ["-"]
        if host != "local":
            argv = remote_argv(s, host, d["id"], d["backend"], argv)
        return argv, env, str(work)

    def _run(self, did: str, prompt: str, run: Run):
        try:
            self._turn(did, prompt, run)
        except Exception as e:  # noqa: BLE001 - never leave a session stuck in "working"
            self._end(did, run, "error", f"The director run failed: {type(e).__name__}: {e}")

    def _turn(self, did: str, prompt: str, run: Run, retried: bool = False):
        d = self.get(did)
        stream = (ClaudeStream if d["backend"] == "claude" else CodexStream)(self, did)
        tail = deque(maxlen=25)
        try:
            argv, env, cwd = self.command(d)
            proc = run.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                               cwd=cwd, env=env, text=True, encoding="utf-8", errors="replace",
                                               start_new_session=True)
        except (OSError, ValueError) as e:
            return self._end(did, run, "error", f"Could not start {d['backend']}: {e}. Check its command in Settings.")
        def collect():
            try:
                tail.extend(x.rstrip() for x in proc.stderr)
            except (OSError, ValueError):
                pass

        drain = threading.Thread(target=collect, daemon=True)
        drain.start()
        if run.stopping:
            self._kill(proc)
        try:
            proc.stdin.write(prompt)
            proc.stdin.close()
        except OSError:
            pass
        noted = False
        for line in proc.stdout:
            try:
                ev = json.loads(line)
                if isinstance(ev, dict):
                    stream.feed(ev)
            except ValueError:
                continue
            except Exception as e:  # noqa: BLE001 - one odd event must not end the turn
                if not noted:
                    noted = True
                    self._add(did, "system", f"Could not read part of the agent's output ({type(e).__name__}: {e}).")
        code = proc.wait()
        drain.join(2)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            pipe.close()
        stderr = " ".join(list(tail)[-6:])[-500:]
        if run.stopping:
            self._end(did, run, "stopped", "Stopped.")
        elif getattr(stream, "lost", False) and not retried:
            self._add(did, "system", "The director's machine did not know this conversation, so it starts a fresh one and "
                                     "answers your message there.")
            return self._turn(did, prompt, run, retried=True)
        elif stream.error or (code != 0 and not stream.finished):
            detail = stream.error or f"{d['backend']} exited with code {code}. {stream.last_error or stderr}".strip()
            self._end(did, run, "error", detail + hint(d["backend"], detail + stderr))
        else:
            self._end(did, run, "idle")

    def _end(self, did: str, run: Run, state: str, note: str | None = None):
        """Finish a turn. The run is forgotten before the session goes idle, so a quick next message is not confused."""
        with self.studio.lock:
            if self.runs.get(did) is run:
                del self.runs[did]
        if note:
            self._add(did, "system", note)
        self._state(did, state, (note or "")[:120] if state == "error" else "")
