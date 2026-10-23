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
voice design `POST /v1/text-to-voice/design` and `POST /v1/text-to-voice`, the public Voice Library
`GET /v1/shared-voices` and `POST /v1/voices/add/{public_owner_id}/{voice_id}`, sound effects `POST /v1/sound-generation`,
music `POST /v1/music` and the subscription `GET /v1/user/subscription`.
"""

import base64
import json
import re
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


# The Voice Library: the words its filters use ------------------------------------------------------------------------------
# The library tags every voice with these (read 2026-10-23 from its 20,189 professional voices). A word it does not know is no
# error there, it just matches nothing, so the studio checks the words first and says which ones there are.
LIBRARY_GENDERS = ("male", "female", "neutral")
LIBRARY_AGES = ("young", "middle_aged", "old")
LIBRARY_USES = ("characters_animation", "narrative_story", "conversational", "advertisement", "entertainment_tv",
                "informative_educational", "social_media")
LIBRARY_CATEGORIES = ("professional", "high_quality", "famous")
_SAID = {   # what people say, for the library's own word (after folding: "Middle-aged" is middle_aged already)
    "gender": {"man": "male", "men": "male", "boy": "male", "woman": "female", "women": "female", "girl": "female",
               "nonbinary": "neutral", "non_binary": "neutral"},
    "age": {"older": "old", "elderly": "old", "senior": "old", "middleaged": "middle_aged", "middle": "middle_aged"},
    "use_case": {"character": "characters_animation", "characters": "characters_animation", "animation": "characters_animation",
                 "narrative": "narrative_story", "narration": "narrative_story", "story": "narrative_story",
                 "audiobook": "narrative_story", "ads": "advertisement", "advertising": "advertisement",
                 "tv": "entertainment_tv", "entertainment": "entertainment_tv", "educational": "informative_educational",
                 "informative": "informative_educational", "social": "social_media", "chat": "conversational"},
    "category": {"pro": "professional", "highquality": "high_quality"},
}
LANGUAGE_CODES = {"english": "en", "spanish": "es", "french": "fr", "german": "de", "italian": "it", "portuguese": "pt",
                  "dutch": "nl", "polish": "pl", "russian": "ru", "ukrainian": "uk", "turkish": "tr", "arabic": "ar",
                  "hindi": "hi", "japanese": "ja", "korean": "ko", "chinese": "zh", "mandarin": "zh", "swedish": "sv",
                  "norwegian": "no", "danish": "da", "finnish": "fi", "greek": "el", "hebrew": "he", "czech": "cs",
                  "romanian": "ro", "indonesian": "id", "vietnamese": "vi", "thai": "th", "filipino": "fil"}


def _fold(value) -> str:
    """Words as the library spells them: lower case, one underscore between words ("Characters & Animation" ->
    characters_animation)."""
    return re.sub(r"[^a-z0-9]+", "_", str(value).lower()).strip("_")


def library_query(search=None, gender=None, age=None, accent=None, language=None, use_case=None, category=None,
                  limit=25, page_token=None) -> dict:
    """The arguments of `Client.shared_voices` from what a person or an agent asked for: the words folded to the library's
    own (woman -> female, Middle-aged -> middle_aged, English -> en, a limit kept to 1-100), and a ValueError, in plain words
    saying what the choices are, for a word the library does not have."""
    out = {}
    for key, value, allowed in (("gender", gender, LIBRARY_GENDERS), ("age", age, LIBRARY_AGES),
                                ("use_case", use_case, LIBRARY_USES), ("category", category, LIBRARY_CATEGORIES)):
        word = _fold(value) if value not in (None, "") else ""
        word = _SAID.get(key, {}).get(word, word)
        if word and word not in allowed:
            raise ValueError(f"{key} is {', '.join(allowed[:-1])} or {allowed[-1]} (not {str(value).strip()[:40]!r})")
        out[key] = word or None
    lang = _fold(language) if language not in (None, "") else ""
    lang = LANGUAGE_CODES.get(lang.split("_")[0], lang.split("_")[0])   # (en_us and English are both en)
    if lang and not re.fullmatch(r"[a-z]{2,3}", lang):
        raise ValueError(f"language is a code such as en, es, fr, de or ja, or a language's name such as English "
                         f"(not {str(language).strip()[:40]!r})")
    out["language"] = lang or None
    out["accent"] = " ".join(re.sub(r"[^a-z]+", " ", str(accent or "").lower()).split())[:40] or None
    out["search"] = " ".join(str(search or "").split())[:100] or None
    try:
        out["page_size"] = max(1, min(100, int(float(limit)) if limit not in (None, "") else 25))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("limit is a number of voices, 1 to 100") from None
    token = str(page_token).strip() if page_token not in (None, "") else "0"
    if not re.fullmatch(r"[0-9]{1,5}", token):
        raise ValueError("page_token is the next_page_token of an earlier library search")
    out["page"] = int(token)
    return out


def _library_voice(v: dict) -> dict:
    """What the studio keeps of a Voice Library entry (which has some forty fields, among them a list of the languages it is
    verified in): what to pick it by, how to hear it, and the two ids that add it to the account."""
    desc = " ".join(str(v.get("description") or "").split())
    return {"voice_id": v.get("voice_id"), "public_owner_id": v.get("public_owner_id"), "name": v.get("name"),
            "description": desc if len(desc) < 200 else desc[:199] + "…", "gender": v.get("gender"), "age": v.get("age"),
            "accent": v.get("accent"), "language": v.get("language"), "use_case": v.get("use_case"),
            "category": v.get("category"), "preview_url": v.get("preview_url"), "cloned_by_count": v.get("cloned_by_count") or 0,
            "descriptive": v.get("descriptive"), "in_account": bool(v.get("is_added_by_user"))}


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

    # Voice Library -----------------------------------------------------------------------------------------------
    def shared_voices(self, search: str | None = None, gender: str | None = None, age: str | None = None,
                      accent: str | None = None, language: str | None = None, use_case: str | None = None,
                      category: str | None = None, page_size: int = 25, page: int = 0) -> dict:
        """One page of ElevenLabs' public Voice Library, thousands of voices made by real voice actors (GET
        /v1/shared-voices): {voices, has_more, total}; a voice is {voice_id, public_owner_id, name, description, gender, age,
        accent, language, use_case, category, preview_url, cloned_by_count, descriptive, in_account}. The filters are the
        library's own words (`library_query` folds what people say into them; a word it does not know matches nothing). The
        use case goes out as `use_cases`: the library ignores a `use_case` without a word (measured 2026-10-23 on young
        female professional voices: 3,344 with `use_case`, as with no use case, and 200 with `use_cases`)."""
        query = {"page_size": max(1, min(100, int(page_size))), "page": max(0, int(page)), "search": search or None,
                 "gender": gender or None, "age": age or None, "accent": accent or None, "language": language or None,
                 "use_cases": use_case or None, "category": category or None}
        j = self.ok("GET", "/v1/shared-voices", query, timeout=60).json() or {}
        voices = [_library_voice(v) for v in j.get("voices") or [] if v.get("voice_id") and v.get("public_owner_id")]
        return {"voices": voices, "has_more": bool(j.get("has_more")), "total": j.get("total_count")}

    def add_shared_voice(self, public_owner_id: str, voice_id: str, name: str) -> str:
        """Add a Voice Library voice to the account under `name` (POST /v1/voices/add/{public_owner_id}/{voice_id}) and
        return the account's voice_id for it (the library's own id: the account's copies of library voices all have the id
        of the voice they were copied from)."""
        path = f"/v1/voices/add/{urllib.parse.quote(public_owner_id, safe='')}/{urllib.parse.quote(voice_id, safe='')}"
        made = self.ok("POST", path, body={"new_name": name}, timeout=60).json() or {}
        if not made.get("voice_id"):
            raise ElevenLabsError("ElevenLabs added the voice but did not say which voice it is")
        return str(made["voice_id"])


def _cost(r: Response):
    """Characters (credits) ElevenLabs billed for a request, when it says so (the character-cost header)."""
    try:
        return int(r.headers.get("character-cost"))
    except (TypeError, ValueError):
        return None
