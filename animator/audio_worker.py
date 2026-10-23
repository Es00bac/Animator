"""Audio worker: one take, made by ElevenLabs through the proxy (animator/elevenlabs.py). The counterpart of the Codex
image worker for jobs of type "audio"; it holds no state, so a pool of them is just threads."""

import threading

from .elevenlabs import Client, ElevenLabsError


class AudioWorker:
    def __init__(self, settings: dict, cancel: threading.Event | None = None, client: Client | None = None):
        self.client = client or Client(settings, cancel)

    def generate(self, frozen: dict) -> dict:
        """Make the take a job froze. Returns {audio, ext, alignment, normalized_alignment, cost, request_id}. Raises
        ElevenLabsError."""
        api = frozen["api"]
        if api == "speech":
            voice, settings = frozen["voice"]["voice_id"], frozen.get("voice_settings")
            try:
                return self.client.speak(voice, frozen["text"], frozen["model"], settings, frozen["format"])
            except ElevenLabsError as e:
                # A model with no timestamps still speaks: keep the line, estimate its lip sync from the text.
                if e.status in (400, 422) and any(w in str(e).lower() for w in ("timestamp", "alignment")):
                    return self.client.speak(voice, frozen["text"], frozen["model"], settings, frozen["format"],
                                             timestamps=False)
                raise
        if api == "sound":
            return self.client.sound(frozen["text"], frozen.get("seconds"), None, bool(frozen.get("loop")),
                                     frozen.get("model") or None, frozen["format"])
        if api == "music":
            return self.client.music(frozen["text"], frozen.get("length_ms"), bool(frozen.get("instrumental", True)),
                                     frozen.get("model") or None, frozen["format"], plan=frozen.get("plan"))
        raise ElevenLabsError(f"unknown kind of take {api!r}")
