"""Codex image worker: one `codex app-server` process over stdio, one image turn at a time.

Uses the user's own ChatGPT sign-in. API-key variables are removed from the child
environment so no API billing can occur, credentials are never read, and the child
gets no shell, no sub-agents and no approvals: it may only call image generation.
The user's Codex plugins, apps, browser and computer use, hooks, web search and every
MCP server named in their config.toml are switched off for workers (LOCKDOWN).
"""

import base64
import io
import json
import os
import queue
import re
import shlex
import subprocess
import tarfile
import threading
import time
import uuid
from pathlib import Path

INSTRUCTIONS = (
    "You are the image generator for an animation studio. Create only the single requested image with the image "
    "generation tool, using the attached images exactly as the prompt describes. Never spawn agents, run shell "
    "commands, read credentials, edit files or start other work. If the image tool is unavailable, say so."
)


# Everything a worker could use besides image generation (and looking at images) is switched off. `codex app-server`
# cannot ignore the user's config.toml, so each MCP server configured there is disabled by name (MCP_NAMES prints only
# the names; nothing else is read from the file).
LOCKDOWN = ("features.multi_agent=false", "features.shell_tool=false", "features.unified_exec=false",
            "features.plugins=false", "features.apps=false", "features.computer_use=false",
            "features.browser_use=false", "features.browser_use_external=false", "features.in_app_browser=false",
            "features.hooks=false", "features.tool_suggest=false", "features.skill_search=false",
            "features.skill_mcp_dependency_install=false", "features.sleep_tool=false", "features.goals=false",
            "features.shell_snapshot=false", 'web_search="disabled"')
MCP_NAMES = ("import os, tomllib\n"
             "p = os.path.join(os.environ.get('CODEX_HOME') or os.path.expanduser('~/.codex'), 'config.toml')\n"
             "try:\n    c = tomllib.load(open(p, 'rb'))\nexcept Exception:\n    c = {}\n"
             "print('\\n'.join(c.get('mcp_servers') or {}))")
NAME = re.compile(r"^[A-Za-z0-9_-]+$")


class CodexError(RuntimeError):
    pass


def lockdown_args(mcp_names) -> list:
    """`-c` overrides for a worker: LOCKDOWN plus `mcp_servers.<name>.enabled=false` for each configured server."""
    out = []
    for c in LOCKDOWN:
        out += ["-c", c]
    for n in mcp_names:
        if not NAME.match(n):
            raise CodexError(f"The Codex MCP server {n!r} cannot be switched off for image workers; rename it")
        out += ["-c", f"mcp_servers.{n}.enabled=false"]
    return out


class CodexImageWorker:
    """host: run the app-server on another machine over ssh (`ssh_command host ...`, key auth, no prompts). Each
    turn's input images are sent there in one tar stream, the result is fetched back, and the remote files are removed.
    The remote environment drops the API-key variables too."""

    def __init__(self, command: str = "codex", model: str = "", effort: str = "", name: str = "codex-1",
                 extra_args: list | None = None, host: str | None = None, ssh_command: str = "ssh"):
        self.command = command
        self.model = model
        self.effort = effort
        self.name = name
        self.extra_args = extra_args or []
        self.host = host
        self.ssh = shlex.split(ssh_command)
        self.proc = None
        self.lines: queue.Queue = queue.Queue()
        self.next_id = 100
        self.account_type = None
        self.image_available = None
        self.models = []
        self._lock = threading.Lock()
        self.current = None  # (thread_id, turn_id) while generating

    # Process -----------------------------------------------------------------------
    def _mcp_names(self) -> list:
        """Names of the MCP servers in the worker host's Codex config (local or over ssh)."""
        if self.host:
            out = self._remote("python3 -c " + shlex.quote(MCP_NAMES), timeout=60).decode("utf-8", "replace")
        else:
            r = subprocess.run(["python3", "-c", MCP_NAMES], capture_output=True, text=True, timeout=60)
            out = r.stdout
        return [n.strip() for n in out.splitlines() if n.strip()]

    def _spawn(self):
        env = {k: v for k, v in os.environ.items() if k not in ("OPENAI_API_KEY", "CODEX_API_KEY")}
        args = [self.command, "app-server", "--listen", "stdio://", *lockdown_args(self._mcp_names()),
                *self.extra_args]
        if self.host:
            remote = ["env", "-u", "OPENAI_API_KEY", "-u", "CODEX_API_KEY", *args]
            args = self._ssh_args(" ".join(shlex.quote(a) for a in remote))
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, env=env, text=True, bufsize=1)
        self.lines = queue.Queue()
        threading.Thread(target=self._read, args=(self.proc, self.lines), daemon=True).start()

    def _ssh_args(self, remote_command: str) -> list:
        return [*self.ssh, "-T", "-o", "BatchMode=yes", "-o", "ServerAliveInterval=30", self.host, remote_command]

    def _remote(self, remote_command: str, data: bytes | None = None, timeout: float = 120) -> bytes:
        r = subprocess.run(self._ssh_args(remote_command), input=data, capture_output=True, timeout=timeout)
        if r.returncode != 0:
            raise CodexError(f"ssh {self.host} failed (exit {r.returncode}): "
                             + r.stderr.decode("utf-8", "replace").strip()[-300:])
        return r.stdout

    def _upload(self, images: list) -> tuple:
        """Send the input images to a fresh directory on the host; returns (remote dir, remote image paths)."""
        rdir = f"/tmp/animator-{self.name}-{uuid.uuid4().hex[:10]}"
        buf = io.BytesIO()
        names = []
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for i, p in enumerate(images):
                name = f"img{i}{Path(p).suffix or '.png'}"
                tar.add(str(p), arcname=name)
                names.append(f"{rdir}/{name}")
        self._remote(f"mkdir -p {shlex.quote(rdir)} && tar xf - -C {shlex.quote(rdir)}", buf.getvalue())
        return rdir, names

    @staticmethod
    def _read(proc, lines):
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict):
                lines.put(msg)
        lines.put(None)

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def close(self):
        proc = self.proc  # another thread may close the worker at the same time
        if proc:
            try:
                proc.terminate()
                proc.wait(2)
            except Exception:
                proc.kill()
            for stream in (proc.stdin, proc.stdout):
                try:
                    stream.close()
                except Exception:
                    pass
        self.proc = None
        self.account_type = None

    def _send(self, method: str, params: dict | None = None, id: int | None = None):
        msg = {"method": method}
        if id is not None:
            msg["id"] = id
        if params is not None:
            msg["params"] = params
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def _request(self, method: str, params: dict, timeout: float = 60, on_note=None):
        self.next_id += 1
        rid = self.next_id
        self._send(method, params, rid)
        deadline = time.time() + timeout
        while True:
            msg = self._get(deadline)
            if msg.get("id") == rid and ("result" in msg or "error" in msg):
                if "error" in msg:
                    raise CodexError(msg["error"].get("message", f"{method} failed"))
                return msg["result"]
            self._answer_server_request(msg)
            if on_note:
                on_note(msg)

    def _get(self, deadline: float):
        remaining = deadline - time.time()
        if remaining <= 0:
            raise CodexError("Codex stopped responding")
        try:
            msg = self.lines.get(timeout=remaining)
        except queue.Empty:
            raise CodexError("Codex stopped responding") from None
        if msg is None:
            raise CodexError("The Codex connection closed")
        return msg

    def _answer_server_request(self, msg):
        # Refuse every approval or tool callback: the worker only generates images.
        if "id" in msg and "method" in msg:
            self.proc.stdin.write(json.dumps({"id": msg["id"], "error": {
                "code": -32601, "message": "This studio worker only generates images."}}) + "\n")
            self.proc.stdin.flush()

    def connect(self) -> dict:
        with self._lock:
            if self.alive() and self.account_type is not None:
                return self.status()
            self.close()
            self._spawn()
            self._request("initialize", {"clientInfo": {"name": "animator", "title": "Animator", "version": "0.1.0"},
                                         "capabilities": {"experimentalApi": True}}, timeout=30)
            self._send("initialized")
            account = self._request("account/read", {"refreshToken": False}, timeout=30).get("account") or {}
            self.account_type = account.get("type")
            try:
                caps = self._request("modelProvider/capabilities/read", {}, timeout=30)
                self.image_available = bool(caps.get("imageGeneration"))
            except CodexError:
                self.image_available = False
            try:
                self.models = [m.get("id") for m in self._request("model/list", {}, timeout=30).get("data", [])]
            except CodexError:
                self.models = []
            return self.status()

    def status(self) -> dict:
        return {"connected": self.alive(), "account": self.account_type, "image_generation": self.image_available,
                "subscription": self.account_type == "chatgpt", "models": self.models, "model": self.model,
                "effort": self.effort}

    # Generation ----------------------------------------------------------------------
    def generate(self, prompt: str, images: list, out_dir: Path, on_event=None, cancel: threading.Event | None = None,
                 timeout: float = 15 * 60) -> dict:
        """Run one image turn. Returns {"path", "revised_prompt", "text"}. Raises CodexError."""
        st = self.connect()
        if not st["subscription"]:
            raise CodexError("Codex is not signed in with a ChatGPT account. Sign in with `codex login`; "
                             "API billing is never used.")
        if not st["image_generation"]:
            raise CodexError("This Codex provider does not offer image generation.")
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        rdir = None
        if self.host:
            rdir, images = self._upload(images)
        try:
            return self._turn(prompt, images, out_dir, rdir, on_event, cancel, timeout)
        finally:
            if rdir:
                try:
                    self._remote(f"rm -rf {shlex.quote(rdir)}", timeout=60)
                except (CodexError, subprocess.TimeoutExpired):
                    pass

    def _turn(self, prompt, images, out_dir: Path, rdir, on_event, cancel, timeout) -> dict:
        with self._lock:
            params = {"cwd": rdir or str(out_dir), "ephemeral": True, "approvalPolicy": "never",
                      "sandbox": "workspace-write", "developerInstructions": INSTRUCTIONS}
            if self.model:
                params["model"] = self.model
            thread = self._request("thread/start", params, timeout=60)["thread"]["id"]
            inputs = [{"type": "text", "text": prompt}]
            inputs += [{"type": "localImage", "path": str(p)} for p in images]
            turn_params = {"threadId": thread, "input": inputs}
            if self.effort:
                turn_params["effort"] = self.effort
            turn = self._request("turn/start", turn_params, timeout=60)["turn"]["id"]
            self.current = (thread, turn)
            image, revised, text = None, "", ""
            t0 = time.time()
            deadline = t0 + timeout
            trace = []  # (seconds into the turn, what Codex started or reported)
            try:
                while True:
                    if cancel is not None and cancel.is_set():
                        self._send("turn/interrupt", {"threadId": thread, "turnId": turn}, 9)
                        raise CodexError("Cancelled")
                    try:
                        msg = self._get(min(deadline, time.time() + 1.0))
                    except CodexError as e:
                        if time.time() < deadline and self.alive():
                            continue
                        if "stopped responding" in str(e):
                            steps = ", ".join(f"{what} at {int(t) // 60}:{int(t) % 60:02d}" for t, what in trace[-6:])
                            raise CodexError(f"Codex stopped responding: no image after {timeout / 60:.0f} min"
                                             + (f" (it started: {steps})" if steps else " (nothing started)")) from None
                        raise
                    self._answer_server_request(msg)
                    method, p = msg.get("method"), msg.get("params") or {}
                    if method == "item/agentMessage/delta":
                        text = (text + p.get("delta", ""))[-8000:]
                    elif method == "item/started":
                        item = p.get("item") or {}
                        kind = item.get("type", "")
                        if kind not in ("userMessage", "agentMessage"):
                            name = item.get("tool") or item.get("server") or ""
                            trace.append((time.time() - t0, f"{kind} {name}".strip()))
                        if on_event:
                            on_event("started", kind)
                    elif method == "error":
                        err = (p.get("error") or {}).get("message") or ""
                        trace.append((time.time() - t0, "error: " + err[:80] + (" (retrying)" if p.get("willRetry") else "")))
                    elif method == "item/completed":
                        item = p.get("item") or {}
                        if item.get("type") == "imageGeneration":
                            if item.get("failure"):
                                raise CodexError("Image generation failed or reached the plan's usage limit.")
                            revised = item.get("revisedPrompt") or ""
                            image = self._save(item, out_dir)
                            if on_event:
                                on_event("image", str(image))
                    elif method == "turn/completed":
                        t = p.get("turn") or {}
                        if t.get("status") != "completed" or not image:
                            err = (t.get("error") or {}).get("message")
                            raise CodexError(err or "Codex finished without an image. " + text[-300:])
                        return {"path": str(image), "revised_prompt": revised, "text": text}
            finally:
                self.current = None

    def _save(self, item: dict, out_dir: Path):
        saved = item.get("savedPath")
        if saved and not self.host and Path(saved).exists():
            return Path(saved)
        if saved and self.host and not item.get("result"):  # the picture is on the other machine: fetch it
            path = out_dir / ("generated" + (Path(saved).suffix or ".png"))
            path.write_bytes(self._remote(f"cat {shlex.quote(saved)}", timeout=300))
            return path
        result = item.get("result") or ""
        if result.startswith("data:"):
            result = result.split(",", 1)[1]
        if not result:
            return None
        path = out_dir / "generated.png"
        path.write_bytes(base64.b64decode(result))
        return path
