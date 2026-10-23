"""ElevenLabs, reached through a small proxy on the host that holds the API key.

The key exists only on the desktop host (qinda), in an env file (`export ELEVENLABS_API_KEY=...`). The studio never
reads it. Every request is sent to the host named by the `elevenlabs_host` setting ("local" = this machine) as
`ssh <host> python3 -`: the program on stdin is PROXY_SCRIPT, a fixed text, followed by one line that calls it with the
request description (method, URL, headers, body: base64 JSON, no secret in it). The script reads the key from the
`elevenlabs_keyfile` named in the request, makes the HTTPS call with urllib (it does not follow redirects, so the key
cannot be sent anywhere else) and writes one JSON line {status, type, headers, length} and then the body bytes. Nothing
secret is in argv, in the request, in the answer, in events or in error messages (the script removes the key from any
text it returns). `elevenlabs_url` points the proxy at tests/fake_elevenlabs.py.

Endpoints (confirmed against the API reference, 2026-10): text-to-speech with timestamps
`POST /v1/text-to-speech/{voice_id}/with-timestamps` (audio_base64 + character alignment), voices `GET /v2/voices`,
voice design `POST /v1/text-to-voice/design` and `POST /v1/text-to-voice`, sound effects `POST /v1/sound-generation`,
music `POST /v1/music` and the subscription `GET /v1/user/subscription`.
"""

import base64
import json
import shlex
import socket
import subprocess
import sys
import threading
import urllib.parse
from dataclasses import dataclass, field

from .store import sniff_audio

PROXY_SCRIPT = r'''
import base64, json, os, sys, urllib.error, urllib.request

NAME = "ELEVENLABS_API_KEY"


def read_key(path):
    key = None
    with open(os.path.expanduser(path), encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line.startswith("export ") or line.startswith("export\t"):
                line = line[6:].lstrip()
            if not line.startswith(NAME + "="):  # the exact name, as a shell assignment (ELEVENLABS_API_KEY_X is another)
                continue
            value = line[len(NAME) + 1:]
            if value[:1] in ("'", '"'):
                end = value.find(value[0], 1)
                value = value[1:end] if end > 0 else value[1:]
            else:
                value = (value.split() or [""])[0]
            key = value or key  # the last assignment wins, as when the file is sourced
    return key


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def run(raw):
    out = sys.stdout.buffer
    key = None

    def reply(head, body=b""):
        head["length"] = len(body)
        out.write(json.dumps(head).encode("utf-8") + b"\n")
        out.write(body)
        out.flush()

    def scrub(text):
        return text.replace(key, "***") if key else text

    try:
        req = json.loads(base64.b64decode(raw))
        try:
            key = read_key(req["keyfile"])
        except OSError as e:
            return reply({"status": 0, "fatal": True,
                          "error": "cannot read the key file %s (%s)" % (req["keyfile"], e.strerror or type(e).__name__)})
        if not key:
            return reply({"status": 0, "fatal": True, "error": "no %s in %s" % (NAME, req["keyfile"])})
        if not req["url"].startswith(("https://", "http://")):
            return reply({"status": 0, "fatal": True, "error": "only http(s) URLs are allowed"})
        data = base64.b64decode(req["body"]) if req.get("body") else None
        headers = dict(req.get("headers") or {})
        headers["xi-api-key"] = key
        headers.setdefault("User-Agent", "animator-proxy/1")
        request = urllib.request.Request(req["url"], data=data, method=req["method"], headers=headers)
        try:
            with urllib.request.build_opener(NoRedirect).open(request, timeout=float(req.get("timeout") or 120)) as r:
                body, status, found = r.read(), r.status, r.headers
        except urllib.error.HTTPError as e:
            body, status, found = e.read(), e.code, e.headers
        reply({"status": status, "type": found.get("Content-Type", ""),
               "headers": {k.lower(): v for k, v in found.items() if k.lower() != "set-cookie"}}, body)
    except Exception as e:
        reply({"status": 0, "error": scrub("%s: %s" % (type(e).__name__, e))})
'''


class ElevenLabsError(RuntimeError):
    """A failed ElevenLabs request, in words the person can act on. `transient`: worth trying again later."""

    def __init__(self, message: str, status: int = 0, transient: bool = False, code: str = ""):
        super().__init__(message)
        self.status, self.transient, self.code = status, transient, code


@dataclass
class Response:
    status: int
    type: str = ""
    headers: dict = field(default_factory=dict)
    body: bytes = b""

    def json(self):
        try:
            return json.loads(self.body or b"null")
        except ValueError:
            raise ElevenLabsError("ElevenLabs answered with something that is not JSON", self.status) from None


def key_host(settings: dict) -> str:
    """Where the key lives: settings' `elevenlabs_host`, or "local" when that is this machine (a studio running on the key's own
    host, such as a quality reel on the desktop, reads the key there instead of asking itself over ssh)."""
    host = (settings.get("elevenlabs_host") or "local").strip()
    if host != "local" and host.split(".")[0].lower() == socket.gethostname().split(".")[0].lower():
        return "local"
    return host


def proxy_command(settings: dict) -> list:
    """The command that runs the proxy: `ssh -T -o BatchMode=yes <host> python3 -`, or this machine's python."""
    host = key_host(settings)
    if host == "local":
        return [sys.executable, "-"]
    return [*shlex.split(settings.get("ssh_command") or "ssh"), "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
            host, "python3", "-"]


def proxy_input(request: dict) -> bytes:
    """What goes on the proxy's stdin: the fixed script, then the line that calls it with this request."""
    raw = base64.b64encode(json.dumps(request).encode("utf-8")).decode("ascii")
    return (PROXY_SCRIPT + f"\nrun({raw!r})\n").encode("utf-8")


def extension_of(body: bytes) -> str:
    """The type of the audio ElevenLabs returned, mp3 or wav; anything else (raw pcm, opus) is refused."""
    ext = sniff_audio(body)
    if ext is None:
        raise ElevenLabsError("ElevenLabs returned audio in a format the studio does not store; use an mp3_* or "
                              "wav_* audio_format")
    return ext


def _detail(r: Response) -> tuple:
    """(code, message) from an ElevenLabs error body."""
    text = r.body.decode("utf-8", "replace").strip()
    try:
        detail = json.loads(text).get("detail", text)
    except (ValueError, AttributeError):
        detail = text
    if isinstance(detail, dict):
        return str(detail.get("status") or ""), str(detail.get("message") or detail)
    if isinstance(detail, list):
        return "validation", "; ".join(str(d.get("msg") or d) if isinstance(d, dict) else str(d) for d in detail)
    return "", str(detail)[:400]


class Client:
    """Calls ElevenLabs through the proxy. `settings`: the studio's settings. `cancel`: a threading.Event that kills a
    request in flight. `runner(cmd, stdin, timeout, cancel) -> (stdout, stderr, exit code)` replaces the subprocess."""

    def __init__(self, settings: dict, cancel: threading.Event | None = None, runner=None):
        self.settings = settings
        self.cancel = cancel
        self.runner = runner or self._subprocess
        self.host = key_host(settings)

    # Transport ---------------------------------------------------------------------------------------------------
    @staticmethod
    def _subprocess(cmd, stdin: bytes, timeout: float, cancel):
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as e:
            raise ElevenLabsError(f"Could not run the ElevenLabs proxy: {cmd[0]} ({e.strerror or type(e).__name__})") from None
        box = {}

        def talk():
            try:
                box["out"] = proc.communicate(stdin, timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                box["out"] = proc.communicate()
                box["timeout"] = True

        thread = threading.Thread(target=talk, daemon=True)
        thread.start()
        while thread.is_alive():
            thread.join(0.2)
            if cancel is not None and cancel.is_set():
                proc.kill()
                thread.join(5)
                raise ElevenLabsError("Cancelled")
        out, err = box["out"]
        if box.get("timeout"):
            raise ElevenLabsError("ElevenLabs did not answer in time", transient=True)
        return out, err, proc.returncode

    def call(self, method: str, path: str, query: dict | None = None, body=None, timeout: float = 120) -> Response:
        s = self.settings
        url = (s.get("elevenlabs_url") or "https://api.elevenlabs.io").rstrip("/") + path
        query = {k: v for k, v in (query or {}).items() if v is not None}
        if query:
            url += "?" + urllib.parse.urlencode(query, doseq=True)
        headers = {"Accept": "*/*"}
        data = None
        if body is not None:
            data = base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii")
            headers["Content-Type"] = "application/json"
        request = {"method": method, "url": url, "headers": headers, "body": data, "timeout": timeout,
                   "keyfile": s.get("elevenlabs_keyfile") or "~/Adulting/api-keys.env"}
        out, err, code = self.runner(proxy_command(s), proxy_input(request), timeout + 30, self.cancel)
        newline = out.find(b"\n")
        if code != 0 or newline < 0:
            where = "this machine" if self.host == "local" else self.host
            tail = err.decode("utf-8", "replace").strip().splitlines()[-1:] or ["no output"]
            raise ElevenLabsError(f"Could not run the ElevenLabs proxy on {where} (exit {code}): {tail[0][-200:]}",
                                  transient=code == 255)
        try:
            head = json.loads(out[:newline])
        except ValueError:
            raise ElevenLabsError("The ElevenLabs proxy answered with something unreadable", transient=True) from None
        payload = out[newline + 1:]
        if head.get("status") == 0:
            raise ElevenLabsError(f"ElevenLabs: {head.get('error') or 'the request failed'}",
                                  transient=not head.get("fatal"))
        if len(payload) != head.get("length"):
            raise ElevenLabsError("The ElevenLabs answer was cut short", transient=True)
        return Response(head["status"], head.get("type", ""), head.get("headers") or {}, payload)

    def ok(self, method, path, query=None, body=None, timeout=120) -> Response:
        r = self.call(method, path, query, body, timeout)
        if 200 <= r.status < 300:
            return r
        code, message = _detail(r)
        if r.status == 401 and code in ("invalid_api_key", "needs_authorization", ""):
            message = f"ElevenLabs refused the API key on {self.host} (check the key file): {message}"
        transient = r.status in (408, 429, 500, 502, 503, 504) and code != "quota_exceeded"
        raise ElevenLabsError(f"ElevenLabs said {r.status}{' ' + code if code else ''}: {message}", r.status, transient,
                              code or f"http_{r.status}")

    # Account -----------------------------------------------------------------------------------------------------
    def subscription(self) -> dict:
        return self.ok("GET", "/v1/user/subscription", timeout=30).json()

    def voices(self, search: str | None = None, category: str | None = None, page_size: int = 25,
               page_token: str | None = None, voice_ids: list | None = None, total: bool = False) -> dict:
        """One page of GET /v2/voices: {voices, has_more, next_page_token, total_count}."""
        query = {"page_size": max(1, min(100, int(page_size))), "search": search or None, "category": category or None,
                 "next_page_token": page_token or None, "include_total_count": "true" if total else "false"}
        if voice_ids:
            query["voice_ids"] = list(voice_ids)[:100]
        return self.ok("GET", "/v2/voices", query, timeout=30).json()

    # Speech ------------------------------------------------------------------------------------------------------
    def speak(self, voice_id: str, text: str, model: str, voice_settings: dict | None = None,
              fmt: str = "mp3_44100_128", timestamps: bool = True, language: str | None = None) -> dict:
        """One line of dialogue. Returns {audio, ext, alignment, normalized_alignment, cost, request_id}; alignment is
        ElevenLabs' character timing (None when the model gives none or timestamps=False)."""
        path = f"/v1/text-to-speech/{urllib.parse.quote(voice_id, safe='')}" + ("/with-timestamps" if timestamps else "")
        body = {"text": text, "model_id": model}
        if voice_settings:
            body["voice_settings"] = voice_settings
        if language:
            body["language_code"] = language
        r = self.ok("POST", path, {"output_format": fmt}, body, timeout=180)
        if timestamps:
            j = r.json()
            audio = base64.b64decode(j.get("audio_base64") or "")
            alignment, normalized = j.get("alignment"), j.get("normalized_alignment")
        else:
            audio, alignment, normalized = r.body, None, None
        if not audio:
            raise ElevenLabsError("ElevenLabs returned no audio for this line")
        return {"audio": audio, "ext": extension_of(audio), "alignment": alignment, "normalized_alignment": normalized,
                "cost": _cost(r), "request_id": r.headers.get("request-id")}

    def sound(self, text: str, seconds: float | None = None, influence: float | None = None, loop: bool = False,
              model: str | None = None, fmt: str = "mp3_44100_128") -> dict:
        """A sound effect (0.5 to 30 s). Returns {audio, ext, cost, request_id}."""
        body = {"text": text}
        if seconds:
            body["duration_seconds"] = round(float(seconds), 2)
        if influence is not None:
            body["prompt_influence"] = influence
        if loop:
            body["loop"] = True
        if model:
            body["model_id"] = model
        r = self.ok("POST", "/v1/sound-generation", {"output_format": fmt}, body, timeout=180)
        return {"audio": r.body, "ext": extension_of(r.body), "cost": _cost(r), "request_id": r.headers.get("request-id")}

    def music(self, prompt: str, length_ms: int | None = None, instrumental: bool = True, model: str | None = None,
              fmt: str = "mp3_44100_128", plan: dict | None = None) -> dict:
        """A piece of music (3 s to 10 min) from a text prompt, or a song from a composition plan (sections with styles,
        lengths and lyric lines: audio.clean_plan). Returns {audio, ext, cost, request_id}."""
        if plan:
            body = {"composition_plan": plan}
        else:
            body = {"prompt": prompt, "force_instrumental": bool(instrumental)}
            if length_ms:
                body["music_length_ms"] = int(length_ms)
        if model:
            body["model_id"] = model
        r = self.ok("POST", "/v1/music", {"output_format": fmt}, body, timeout=420)
        return {"audio": r.body, "ext": extension_of(r.body), "cost": _cost(r),
                "request_id": r.headers.get("request-id") or r.headers.get("song-id")}

    # Voice design ------------------------------------------------------------------------------------------------
    def design_voice(self, description: str, text: str | None = None, model: str | None = None,
                     loudness: float | None = None, guidance: float | None = None, quality: float | None = None,
                     seed: int | None = None) -> dict:
        """Three voice previews from a description: {previews: [{generated_voice_id, audio, ext, seconds, language}],
        text}. Audition them, then create_voice with the one that fits."""
        body = {"voice_description": description}
        if text:
            body["text"] = text
        else:
            body["auto_generate_text"] = True
        for key, value in (("model_id", model), ("loudness", loudness), ("guidance_scale", guidance),
                           ("quality", quality), ("seed", seed)):
            if value is not None:
                body[key] = value
        r = self.ok("POST", "/v1/text-to-voice/design", {"output_format": "mp3_44100_128"}, body, timeout=240)
        j = r.json()
        previews = []
        for p in j.get("previews") or []:
            audio = base64.b64decode(p.get("audio_base_64") or "")
            if audio:
                previews.append({"generated_voice_id": p["generated_voice_id"], "audio": audio, "ext": extension_of(audio),
                                 "seconds": p.get("duration_secs"), "language": p.get("language")})
        if not previews:
            raise ElevenLabsError("ElevenLabs designed no voice previews from that description")
        return {"previews": previews, "text": j.get("text") or text or ""}

    def create_voice(self, generated_voice_id: str, name: str, description: str, labels: dict | None = None) -> dict:
        """Keep a designed preview as a voice of the account: {voice_id, name, ...}."""
        body = {"voice_name": name, "voice_description": description, "generated_voice_id": generated_voice_id}
        if labels:
            body["labels"] = labels
        return self.ok("POST", "/v1/text-to-voice", body=body, timeout=60).json()


def _cost(r: Response):
    """Characters (credits) ElevenLabs billed for a request, when it says so (the character-cost header)."""
    try:
        return int(r.headers.get("character-cost"))
    except (TypeError, ValueError):
        return None
