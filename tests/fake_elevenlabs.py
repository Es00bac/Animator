#!/usr/bin/env python3
"""Offline stand-in for the parts of the ElevenLabs API Animator uses, so no test ever spends credits or touches the
network. In tests: `fake = FakeElevenLabs(); fake.start()`, point the studio's `elevenlabs_url` at `fake.url` and
`elevenlabs_host` at "local" with a key file holding the fake key; every request is kept in `fake.requests`.
As a script: `python3 tests/fake_elevenlabs.py [--port N] [--key KEY]` serves it until interrupted.

It speaks the same JSON and returns real audio (a sine tone as mp3 through ffmpeg, or as wav): dialogue lasts
0.25 s + 0.05 s per spoken character with character timing, sound effects and music the length asked for.

fake.mode: ok | no_timestamps (with-timestamps answers 400) | rate_limit_once (the next call gets 429 once) |
quota (every paid call answers 401 quota_exceeded) | bad_key (everything answers 401 invalid_api_key) |
redirect (everything answers 302 to fake.redirect_to).
"""
import base64
import io
import json
import math
import shutil
import struct
import subprocess
import sys
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

RATE = 44100
VOICES = [
    {"voice_id": "voiceBella0000000001", "name": "Bella - Professional, Bright, Warm", "category": "premade",
     "description": "A bright, warm young woman.", "labels": {"gender": "female", "age": "young", "accent": "american"},
     "preview_url": "https://example.invalid/bella.mp3", "settings": None},
    {"voice_id": "voiceRoger0000000002", "name": "Roger - Laid-Back, Casual, Resonant", "category": "premade",
     "description": "A laid-back man with a resonant voice.", "labels": {"gender": "male", "age": "middle_aged"},
     "preview_url": "https://example.invalid/roger.mp3", "settings": {"stability": 0.5, "similarity_boost": 0.75,
                                                                      "style": 0.0, "speed": 1.0}},
    {"voice_id": "voiceSarah0000000003", "name": "Sarah - Mature, Reassuring, Confident", "category": "premade",
     "description": "A mature, reassuring woman.", "labels": {"gender": "female", "age": "middle_aged"},
     "preview_url": "https://example.invalid/sarah.mp3", "settings": None},
    {"voice_id": "voiceHarry0000000004", "name": "Harry - Fierce Warrior", "category": "premade",
     "description": "A fierce, rough man.", "labels": {"gender": "male", "age": "young", "descriptive": "rough"},
     "preview_url": "https://example.invalid/harry.mp3", "settings": None},
]


def _silent_mp3(seconds: float) -> bytes:
    """Valid mp3 frames of silence (MPEG1 layer III, 128 kbps, 44.1 kHz, mono), for machines without ffmpeg."""
    frame = bytes([0xFF, 0xFB, 0x90, 0xC4]) + bytes(413)  # 417 bytes = 1152 samples = 26.12 ms
    return frame * max(1, round(seconds / 0.026122))


_CACHE = {}


def tone(seconds: float, freq: float = 440.0, fmt: str = "mp3_44100_128", level: float = 0.5) -> bytes:
    """A sine tone of `seconds` as the file ElevenLabs would return for output_format `fmt` (mp3_* or wav_*)."""
    key = (round(seconds, 3), freq, fmt.split("_")[0], level)
    if key in _CACHE:
        return _CACHE[key]
    n = int(RATE * seconds)
    if fmt.startswith("wav"):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(b"".join(struct.pack("<h", int(32767 * level * math.sin(2 * math.pi * freq * i / RATE)))
                                   for i in range(n)))
        data = buf.getvalue()
    elif shutil.which("ffmpeg"):
        data = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                               f"sine=frequency={freq}:duration={seconds}:sample_rate={RATE},volume={level * 2}", "-ac", "1",
                               "-c:a", "libmp3lame", "-b:a", "128k", "-f", "mp3", "pipe:1"],
                              capture_output=True, check=True).stdout
    else:
        data = _silent_mp3(seconds)
    _CACHE[key] = data
    return data


def spoken(text: str) -> int:
    """Characters that are sound: letters and digits outside [audio tags]."""
    count, depth = 0, 0
    for ch in text:
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth = max(0, depth - 1)
        elif not depth and ch.isalnum():
            count += 1
    return count


class FakeElevenLabs:
    def __init__(self, key: str = "fake-key-0123456789", mode: str = "ok", port: int = 0):
        self.key, self.mode = key, mode
        self.requests = []      # {method, path, query, body, key_ok}
        self.used = 1000        # the account's character_count
        self.voice_slots = 5
        self.voices = [dict(v) for v in VOICES]
        self.designs = 0
        self.redirect_to = ""   # where mode "redirect" sends the caller
        self._limited = False
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _do(self, method):
                url = urlparse(self.path)
                query = {k: v if len(v) > 1 else v[0] for k, v in parse_qs(url.query).items()}
                size = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(size) if size else b""
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = None
                with fake._lock:
                    fake.requests.append({"method": method, "path": url.path, "query": query, "body": body,
                                          "key_ok": self.headers.get("xi-api-key") == fake.key})
                code, ctype, payload, headers = fake.handle(method, url.path, query, body, self.headers)
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(payload)))
                for k, v in headers.items():
                    self.send_header(k, str(v))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                self._do("GET")

            def do_POST(self):
                self._do("POST")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def start(self):
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def paths(self, method: str | None = None) -> list:
        return [r["path"] for r in self.requests if method in (None, r["method"])]

    # The API ---------------------------------------------------------------------------------------------------------
    @staticmethod
    def _json(code, obj, headers=None):
        return code, "application/json", json.dumps(obj).encode(), headers or {}

    def _error(self, code, status, message):
        return self._json(code, {"detail": {"status": status, "message": message}})

    def handle(self, method, path, query, body, headers):
        if self.mode == "redirect":  # the proxy must not follow it with the key
            return 302, "text/plain", b"moved", {"Location": self.redirect_to}
        if self.mode == "bad_key" or headers.get("xi-api-key") != self.key:
            return self._error(401, "invalid_api_key", "Invalid API key")
        paid = path.startswith(("/v1/text-to-speech", "/v1/sound-generation", "/v1/music", "/v1/text-to-voice/design"))
        if self.mode == "quota" and paid:
            return self._error(401, "quota_exceeded", "You have 5 credits remaining, while 120 credits are required for "
                                                      "this request.")
        if self.mode == "rate_limit_once" and paid and not self._limited:
            self._limited = True
            return self._error(429, "too_many_concurrent_requests", "Too many concurrent requests")
        fmt = query.get("output_format", "mp3_44100_128")
        if method == "GET" and path == "/v1/user/subscription":
            return self._json(200, {"tier": "creator", "character_count": self.used, "character_limit": 100000,
                                    "voice_limit": 30, "voice_slots_used": self.voice_slots, "status": "active",
                                    "next_character_count_reset_unix": 1_900_000_000})
        if method == "GET" and path == "/v2/voices":
            return self._voices(query)
        m = path.startswith("/v1/text-to-speech/") and path[len("/v1/text-to-speech/"):].split("/")
        if method == "POST" and m:
            voice, stamped = unquote(m[0]), m[1:] == ["with-timestamps"]
            return self._speech(voice, stamped, body or {}, fmt)
        if method == "POST" and path == "/v1/sound-generation":
            seconds = float((body or {}).get("duration_seconds") or 2.0)
            cost = math.ceil(seconds) * 10
            self.used += cost
            return 200, "audio/mpeg", tone(seconds, 220.0, fmt), {"character-cost": cost, "request-id": "req-sfx"}
        if method == "POST" and path == "/v1/music":
            plan = (body or {}).get("composition_plan")
            if plan is not None and (body or {}).get("prompt") is not None:
                return self._error(422, "invalid_request", "send a prompt or a composition plan, not both")
            if plan is None and (body or {}).get("prompt") is None:
                return self._error(422, "invalid_request", "music needs a prompt")
            self.last_music = body
            seconds = (sum(s["duration_ms"] for s in plan["sections"]) if plan else
                       ((body or {}).get("music_length_ms") or 10000)) / 1000
            return 200, "audio/mpeg", tone(seconds, 330.0, fmt, 0.3), {"song-id": "song-1"}
        if method == "POST" and path == "/v1/text-to-voice/design":
            return self._design(body or {})
        if method == "POST" and path == "/v1/text-to-voice":
            return self._create_voice(body or {})
        return self._error(404, "not_found", f"no such endpoint {method} {path}")

    def _voices(self, query):
        voices = self.voices
        if query.get("search"):
            s = query["search"].lower()
            voices = [v for v in voices if s in (v["name"] + " " + v["description"]).lower()]
        if query.get("category"):
            voices = [v for v in voices if v["category"] == query["category"]]
        if query.get("voice_ids"):
            want = query["voice_ids"] if isinstance(query["voice_ids"], list) else [query["voice_ids"]]
            voices = [v for v in voices if v["voice_id"] in want]
        size = int(query.get("page_size") or 10)
        start = int(query.get("next_page_token") or 0)
        page = voices[start:start + size]
        more = start + size < len(voices)
        return self._json(200, {"voices": page, "has_more": more, "total_count": len(voices),
                                "next_page_token": str(start + size) if more else None})

    def _speech(self, voice, stamped, body, fmt):
        if voice not in {v["voice_id"] for v in self.voices}:
            return self._error(404, "voice_not_found", f"A voice with the voice_id {voice} was not found.")
        if stamped and self.mode == "no_timestamps":
            return self._error(400, "unsupported_model", "This model does not support timestamps")
        text = body.get("text") or ""
        if not text:
            return self._error(422, "invalid_request", "text is required")
        seconds = max(0.4, 0.25 + 0.05 * spoken(text))
        audio = tone(seconds, 440.0 + 40 * [v["voice_id"] for v in self.voices].index(voice), fmt)
        self.used += len(text)
        headers = {"character-cost": len(text), "request-id": "req-tts"}
        if not stamped:
            return 200, "audio/mpeg", audio, headers
        n = len(text)
        starts = [round(seconds * i / n, 3) for i in range(n)]
        ends = [round(seconds * (i + 1) / n, 3) for i in range(n)]
        alignment = {"characters": list(text), "character_start_times_seconds": starts, "character_end_times_seconds": ends}
        return self._json(200, {"audio_base64": base64.b64encode(audio).decode(), "alignment": alignment,
                                "normalized_alignment": alignment}, headers)

    def _design(self, body):
        description = body.get("voice_description") or ""
        if len(description) < 20:
            return self._error(422, "invalid_request", "voice_description must be at least 20 characters")
        text = body.get("text")
        if not text and not body.get("auto_generate_text"):
            return self._error(422, "invalid_request", "text or auto_generate_text is required")
        self.designs += 1
        previews = []
        for i in range(3):
            audio = tone(1.0, 300.0 + 80 * i, "mp3_44100_128")
            previews.append({"generated_voice_id": f"gen{self.designs:03d}x{i}", "audio_base_64": base64.b64encode(audio).decode(),
                             "media_type": "audio/mpeg", "duration_secs": 1.0, "language": "en"})
        self.used += 100
        return self._json(200, {"previews": previews, "text": text or "A sample line spoken by the designed voice. " * 3})

    def _create_voice(self, body):
        gid = body.get("generated_voice_id") or ""
        if not gid.startswith("gen"):
            return self._error(404, "voice_not_found", "That generated voice is unknown or expired")
        voice = {"voice_id": f"created{len(self.voices):013d}", "name": body.get("voice_name") or "Voice",
                 "category": "generated", "description": body.get("voice_description"), "labels": body.get("labels") or {},
                 "preview_url": None, "settings": {"stability": 0.5, "similarity_boost": 0.75, "style": 0.0, "speed": 1.0}}
        self.voices.append(voice)
        self.voice_slots += 1
        return self._json(200, voice)


if __name__ == "__main__":
    args = sys.argv[1:]
    fake = FakeElevenLabs(key=args[args.index("--key") + 1] if "--key" in args else "fake-key-0123456789",
                          port=int(args[args.index("--port") + 1]) if "--port" in args else 0)
    print(f"fake ElevenLabs at {fake.url}", flush=True)
    try:
        fake.httpd.serve_forever()
    except KeyboardInterrupt:
        pass
