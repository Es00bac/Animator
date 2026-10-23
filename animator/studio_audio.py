"""Studio operations for sound: voices, cues, takes and the allowance (the model is in animator/audio.py, the design in
docs/design.md "Audio"). `Studio` inherits these."""

import calendar
import re
import time

from . import audio, elevenlabs, lipsync, scenes
from .errors import Forbidden, StudioError, Upstream
from .store import new_id, now

DEFAULT_VOICE_SETTINGS = {"stability": 0.5, "similarity_boost": 0.75, "style": 0.0, "speed": 1.0}
HISTORY = 12      # earlier approved takes kept on a cue
MAX_TAKES = 4     # alternatives asked for at once


def _month(ts: float) -> str:
    return time.strftime("%Y-%m", time.gmtime(ts))


class AudioMixin:
    # Guards ----------------------------------------------------------------------------------------------------------
    def _audio_on(self):
        if not self.settings().get("audio_enabled", True):
            raise StudioError("Sound is switched off in Settings (audio_enabled): the person can turn it on.")

    def _eleven(self, cancel=None) -> elevenlabs.Client:
        return elevenlabs.Client(self.settings(), cancel)

    @staticmethod
    def _check_audio_settings(changes: dict):
        for key in ("audio_workers", "elevenlabs_month_chars"):
            if key in changes:
                try:
                    n = int(changes[key])
                except (TypeError, ValueError):
                    raise StudioError(f"{key} is a whole number") from None
                if n < 0 or (key == "audio_workers" and n > 8):
                    raise StudioError("audio_workers is 0 to 8; elevenlabs_month_chars is 0 (no cap) or more")
        if "audio_format" in changes and not str(changes["audio_format"]).startswith(("mp3_", "wav_")):
            raise StudioError("audio_format is an ElevenLabs mp3_* or wav_* output format, e.g. mp3_44100_128")
        if "elevenlabs_url" in changes and not str(changes["elevenlabs_url"]).startswith(("http://", "https://")):
            raise StudioError("elevenlabs_url is an http(s) address")
        host = str(changes.get("elevenlabs_host", "local"))  # it becomes an ssh argument: never an option
        if "elevenlabs_host" in changes and (not host or host.startswith("-") or not host.replace("@", "").replace(
                ".", "").replace("-", "").replace("_", "").replace(":", "").isalnum()):
            raise StudioError("elevenlabs_host is a host name for ssh, or local for this machine")

    @staticmethod
    def _upstream(error: elevenlabs.ElevenLabsError) -> Upstream:
        return Upstream(str(error))

    def audio_usage(self, month: str | None = None) -> dict:
        """What the studio has spent of its monthly allowance (setting elevenlabs_month_chars; 0 = no cap): the characters
        (ElevenLabs credits) of this month's takes and voice designs, as billed when ElevenLabs said so, else estimated."""
        month = month or _month(time.time())
        year, mon = int(month[:4]), int(month[5:7])
        since, until = calendar.timegm((year, mon, 1, 0, 0, 0)), calendar.timegm((year + mon // 12, mon % 12 + 1, 1, 0, 0, 0))
        spent, takes = self.store.total("jobs", "cost.chars", since, until, ("cancelled", "failed"), type="audio")
        designed, designs = self.store.total("voice_designs", "cost.chars", since, until)
        cap = int(self.settings().get("elevenlabs_month_chars") or 0)
        return {"month": month, "chars": spent + designed, "takes": takes, "designs": designs, "cap": cap,
                "remaining": max(0, cap - spent - designed) if cap else None}

    def _check_cap(self, chars: int, what: str = "take"):
        use = self.audio_usage()
        if use["cap"] and use["chars"] + chars > use["cap"]:
            raise StudioError(f"This month's sound allowance is used up: {use['chars']:,} of {use['cap']:,} characters are "
                              f"spent and this {what} needs about {chars:,}. The person can raise it in Settings "
                              "(elevenlabs_month_chars).")

    def audio_quota(self, live: bool = True) -> dict:
        """The studio's own allowance and, asking ElevenLabs, the account's: {enabled, host, usage, elevenlabs}."""
        s = self.settings()
        out = {"enabled": bool(s.get("audio_enabled", True)), "host": s.get("elevenlabs_host"), "usage": self.audio_usage()}
        if live:
            try:
                sub = self._eleven().subscription()
                used, limit = int(sub.get("character_count") or 0), int(sub.get("character_limit") or 0)
                out["elevenlabs"] = {"tier": sub.get("tier"), "used": used, "limit": limit, "remaining": max(0, limit - used),
                                     "resets": sub.get("next_character_count_reset_unix"), "status": sub.get("status"),
                                     "voice_slots_used": sub.get("voice_slots_used"), "voice_limit": sub.get("voice_limit")}
            except elevenlabs.ElevenLabsError as e:
                out["elevenlabs"] = {"error": str(e)}
        return out

    def audio_status(self) -> dict:
        """What the overview shows (no network): {enabled, workers, host, usage}."""
        s = self.settings()
        return {"enabled": bool(s.get("audio_enabled", True)), "workers": int(s.get("audio_workers") or 0),
                "host": s.get("elevenlabs_host"), "usage": self.audio_usage()}

    # Voices ----------------------------------------------------------------------------------------------------------
    @staticmethod
    def _check_voice(voice) -> dict:
        """A character's voice {voice_id, name, model, settings, description} checked and normalized."""
        if not isinstance(voice, dict):
            raise StudioError("voice is {voice_id, name, model, settings: {stability, similarity_boost, style, speed}, "
                              "description}")
        vid = str(voice.get("voice_id") or "").strip()
        if not (8 <= len(vid) <= 64 and vid.replace("_", "").replace("-", "").isalnum()):
            raise StudioError("voice_id is an ElevenLabs voice id (voices_list)")
        model = str(voice.get("model") or "").strip()
        if model and not model.startswith("eleven_"):
            raise StudioError("a voice's model is an ElevenLabs model id such as eleven_v3 (or empty: the studio's tts_model)")
        given = voice.get("settings") or {}
        if not isinstance(given, dict):
            raise StudioError("settings is {stability, similarity_boost, style, speed}")
        settings = dict(DEFAULT_VOICE_SETTINGS)
        for key, (low, high) in (("stability", (0, 1)), ("similarity_boost", (0, 1)), ("style", (0, 1)), ("speed", (0.7, 1.2))):
            if given.get(key) is not None:
                try:
                    settings[key] = float(given[key])
                except (TypeError, ValueError):
                    raise StudioError(f"voice setting {key} is a number") from None
                if not low <= settings[key] <= high:
                    raise StudioError(f"voice setting {key} is between {low} and {high}")
        if "use_speaker_boost" in given:
            settings["use_speaker_boost"] = bool(given["use_speaker_boost"])
        out = {"voice_id": vid, "name": str(voice.get("name") or "Voice").strip()[:80], "model": model, "settings": settings,
               "description": " ".join(str(voice.get("description") or "").split())[:1000]}
        if voice.get("preview_url"):
            out["preview_url"] = str(voice["preview_url"])
        return out

    def voice_of(self, asset_id: str) -> tuple:
        """(voice, asset it belongs to) for a library item: its own, else its parents' (a composite or variant speaks with
        the voice of the character it is made from); (None, None) when nobody has one."""
        seen, queue = set(), [asset_id]
        while queue:
            aid = queue.pop(0)
            if aid in seen:
                continue
            seen.add(aid)
            asset = self.store.get("assets", aid)
            if not asset:
                continue
            if asset.get("voice"):
                return asset["voice"], asset
            queue += asset.get("parents") or []
        return None, None

    @staticmethod
    def _voice_digest(v: dict) -> dict:
        desc = " ".join(str(v.get("description") or "").split())
        return {"voice_id": v.get("voice_id"), "name": v.get("name"), "category": v.get("category"),
                "description": desc if len(desc) < 200 else desc[:199] + "…", "labels": v.get("labels") or {},
                "preview_url": v.get("preview_url")}

    def list_voices(self, search: str | None = None, category: str | None = None, limit: int = 25,
                    page_token: str | None = None) -> dict:
        """The account's voices (ElevenLabs v2 list), one page: {voices, has_more, next_page_token}."""
        self._audio_on()
        try:
            page = self._eleven().voices(search=search, category=category, page_size=limit, page_token=page_token)
        except elevenlabs.ElevenLabsError as e:
            raise self._upstream(e) from None
        return {"voices": [self._voice_digest(v) for v in page.get("voices") or []], "has_more": bool(page.get("has_more")),
                "next_page_token": page.get("next_page_token")}

    def voice_library(self, search: str | None = None, gender: str | None = None, age: str | None = None,
                      accent: str | None = None, language: str | None = None, use_case: str | None = None,
                      category: str | None = None, limit: int = 25, page_token: str | None = None) -> dict:
        """One page of ElevenLabs' public Voice Library (thousands of professional voices made by real voice actors) to cast
        from: {voices, has_more, next_page_token, total}. A voice is given to a character with assign_voice(voice_id,
        public_owner_id), which adds it to the account first. The words of the filters are the library's own
        (elevenlabs.library_query); a choice it does not have is explained."""
        self._audio_on()
        try:
            query = elevenlabs.library_query(search, gender, age, accent, language, use_case, category, limit, page_token)
        except ValueError as e:
            raise StudioError(str(e)) from None
        try:
            page = self._eleven().shared_voices(**query)
        except elevenlabs.ElevenLabsError as e:
            raise self._upstream(e) from None
        return {"voices": page["voices"], "has_more": page["has_more"], "total": page["total"],
                "next_page_token": str(query["page"] + 1) if page["has_more"] else None}

    def design_voice(self, description: str, text: str | None = None, asset_id: str | None = None, by: str = "user") -> dict:
        """Three voice previews from a description (ElevenLabs voice design), stored as audio takes to audition. Nothing is
        kept in the account until one is chosen (assign_voice)."""
        self._audio_on()
        description = " ".join(str(description or "").split())
        if not 20 <= len(description) <= 1000:
            raise StudioError("describe the voice in 20 to 1000 characters: age, gender, accent, tone, pace, character")
        text = " ".join(str(text or "").split()) or None
        if text and not 100 <= len(text) <= 1000:
            raise StudioError("the sample text is 100 to 1000 characters (leave it out: ElevenLabs writes one)")
        if asset_id:
            self.asset(asset_id)
        chars = max(len(text or ""), 100)
        self._check_cap(chars, "voice design")
        try:
            res = self._eleven().design_voice(description, text)
        except elevenlabs.ElevenLabsError as e:
            raise self._upstream(e) from None
        previews = []
        for i, p in enumerate(res["previews"]):
            digest, ext = self.store.put_audio(p["audio"])
            seconds = p.get("seconds") or audio.file_seconds(self.store.blob_path(digest, ext), ext)
            previews.append({"index": i, "generated_voice_id": p["generated_voice_id"], "blob": digest, "ext": ext,
                             "seconds": round(float(seconds), 2), "language": p.get("language")})
        doc = {"id": new_id("vdz"), "description": description, "text": res["text"], "asset_id": asset_id,
               "previews": previews, "saved": {}, "by": by, "cost": {"chars": chars, "estimate": True}}
        self.store.put("voice_designs", doc)
        self.bus.publish("voice.designed", f"Designed {len(previews)} voices to audition: {description[:90]}", by,
                         design_id=doc["id"], asset_id=asset_id)
        return doc

    def voice_designs(self, asset_id: str | None = None) -> list:
        return self.store.list("voice_designs", asset_id=asset_id)[::-1]

    def voice_design(self, design_id: str) -> dict:
        return self._get("voice_designs", design_id)

    def _keep_library_voice(self, client, public_owner_id: str, voice_id: str, name: str) -> tuple:
        """The account's copy of a Voice Library voice, added first when the account does not hold it yet: (voice id, the
        voice as the account lists it, whether it was added now). ElevenLabs gives the copy the library's own voice id (read on
        96 copies in the person's account), so a voice added before, here or on elevenlabs.io, is found by that id and not
        added a second time."""
        for what, value in (("public_owner_id", public_owner_id), ("voice_id", voice_id)):
            if not re.fullmatch(r"[A-Za-z0-9]{8,128}", str(value)):
                raise StudioError(f"{what} of a Voice Library voice is the one voices_list gives with library=true")
        have = next(iter(client.voices(voice_ids=[voice_id], page_size=1).get("voices") or []), None)
        if have:
            return voice_id, have, False
        try:
            new_id = client.add_shared_voice(public_owner_id, voice_id, name[:80])
        except elevenlabs.ElevenLabsError as e:
            raise Upstream(f"That voice could not be added to the ElevenLabs account from the Voice Library. {e}") from None
        made = next(iter(client.voices(voice_ids=[new_id], page_size=1).get("voices") or []), None)
        return new_id, made or {"voice_id": new_id, "name": name}, True

    def assign_voice(self, asset_id: str, voice_id: str | None = None, design_id: str | None = None, index: int = 0,
                     name: str | None = None, description: str | None = None, settings: dict | None = None,
                     model: str | None = None, by: str = "user", public_owner_id: str | None = None) -> dict:
        """Give a character a voice: an existing voice of the account (voice_id), a voice of the public Voice Library
        (voice_id + public_owner_id, from voice_library), which is first added to the account under `name` (the character's
        name when none is given), or one of the previews of a voice design (design_id + index), which is first kept as a new
        voice of the account (it takes a voice slot). `added` in the answer: the account gained a voice."""
        self._audio_on()
        asset = self.asset(asset_id)
        if asset["kind"] not in ("character", "composite"):
            raise StudioError("only characters speak")
        was = (asset.get("voice") or {}).get("voice_id")
        client = self._eleven()
        added = False
        try:
            if design_id:
                doc = self._get("voice_designs", design_id)
                if not 0 <= int(index) < len(doc["previews"]):
                    raise StudioError(f"that design has previews 0 to {len(doc['previews']) - 1}")
                sub = client.subscription()
                if sub.get("voice_limit") and int(sub.get("voice_slots_used") or 0) >= int(sub["voice_limit"]):
                    raise StudioError("The ElevenLabs account has no free voice slot to keep this voice in")
                made = client.create_voice(doc["previews"][int(index)]["generated_voice_id"], (name or asset["name"])[:80],
                                           description or doc["description"])
                voice_id, name = made["voice_id"], made.get("name") or name or asset["name"]
                description = made.get("description") or description or doc["description"]
                doc["saved"][str(int(index))] = voice_id
                self.store.put("voice_designs", doc)
                found = {}
            elif voice_id and public_owner_id:
                name = (name or "").strip() or None
                voice_id, found, added = self._keep_library_voice(client, public_owner_id, voice_id, name or asset["name"])
                name = name or found.get("name")
                description = description or found.get("description") or ""
            elif voice_id:
                page = client.voices(voice_ids=[voice_id], page_size=1)
                found = next(iter(page.get("voices") or []), None)
                if not found:
                    raise StudioError("ElevenLabs has no voice with that id (voices_list shows the account's voices; a Voice "
                                      "Library voice also needs its public_owner_id)")
                name = name or found.get("name")
                description = description or found.get("description") or ""
            elif public_owner_id:
                raise StudioError("a Voice Library voice needs its voice_id too (voices_list with library=true gives both)")
            else:
                raise StudioError("give a voice_id (voices_list) or a design_id and index (voice_design)")
        except elevenlabs.ElevenLabsError as e:
            raise self._upstream(e) from None
        have = (found or {}).get("settings") or {}
        merged = {**{k: have[k] for k in DEFAULT_VOICE_SETTINGS if have.get(k) is not None}, **(settings or {})}
        voice = self._check_voice({"voice_id": voice_id, "name": name, "model": model or "", "settings": merged,
                                   "description": description, "preview_url": (found or {}).get("preview_url")})
        self.update_asset(asset_id, {"voice": voice}, by)
        retired = self._retire_takes(was, by) if was != voice["voice_id"] else 0
        self.bus.publish("voice.assigned", f"“{voice['name']}” {'was added to the ElevenLabs account and ' if added else ''}"
                                           f"is now the voice of {asset['name']}"
                                           + (f"; {retired} take{'s' if retired != 1 else ''} in the old voice withdrawn" if retired else ""),
                         by, asset_id=asset_id, voice_id=voice["voice_id"], added=added, retired=retired)
        return {"voice": voice, "asset": self.asset(asset_id), "added": added, "retired": retired}

    def clear_voice(self, asset_id: str, by: str = "user") -> dict:
        was = (self.asset(asset_id).get("voice") or {}).get("voice_id")
        out = self.update_asset(asset_id, {"voice": None}, by)
        self._retire_takes(was, by)
        return out

    def _retire_takes(self, voice_id: str | None, by: str) -> int:
        """Withdraw (cancel) the takes still to be made or judged in a voice that no character speaks with any longer, after a
        recast or a voice taken away: the person is never asked to judge a performance in a voice the film no longer has.
        Approved takes stay in their cues, and a voice another character still has keeps its takes. Returns how many."""
        if not voice_id or any((a.get("voice") or {}).get("voice_id") == voice_id for a in self.store.list("assets")):
            return 0
        old = [j for j in self.store.list("jobs", type="audio") if j["status"] in ("queued", "running", "review")
               and ((j.get("frozen") or {}).get("voice") or {}).get("voice_id") == voice_id]
        for job in old:
            self.cancel(job["id"], by)
        return len(old)

    # Cues ------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _cue(shot: dict, cue_id: str) -> dict:
        for cue in shot.get("audio") or []:
            if cue["id"] == cue_id:
                return cue
        from .errors import NotFound
        raise NotFound(f"no audio cue with id {cue_id}")

    def _scene_of(self, shot: dict):
        ln = scenes.link(shot)
        return self.store.get("scenes", ln["id"]) if ln else None

    def _cue_bounds(self, shot: dict) -> tuple:
        """The first and last frame (in this shot's frames) a cue may start at: within the scene, or the shot."""
        sc = self._scene_of(shot)
        offset = int((scenes.link(shot) or {}).get("start") or 0) if sc else 0
        total = int(sc["duration"]) if sc else int(shot["duration"])
        return -offset, total - offset

    def _check_cue(self, shot: dict, cue: dict):
        low, high = self._cue_bounds(shot)
        if not low <= cue["start"] <= high:
            raise StudioError(f"a cue starts between frame {low} and frame {high} of this shot's sound "
                              f"(it has {high - low} frames)")
        if cue["kind"] == "dialog":
            if not cue.get("cast_id"):
                cast = shot.get("cast") or []
                if len(cast) != 1:
                    raise StudioError("say who speaks this line (cast_id, see shot_get)")
                cue["cast_id"] = cast[0]["id"]
            self._cast(shot, cue["cast_id"])
        if cue.get("loop") and not cue.get("length"):  # a loop needs to know where to stop
            cue["length"] = max(1, high - cue["start"])
        if cue["kind"] in ("music", "ambience") and not cue.get("length"):
            cue["length"] = max(1, high - cue["start"])

    def _speaker(self, shot: dict, cue: dict) -> str | None:
        member = next((c for c in shot.get("cast") or [] if c["id"] == cue.get("cast_id")), None)
        return member["name"] if member else None

    def add_cue(self, shot_id: str, kind: str, text: str, start: int = 0, cast_id: str | None = None,
                direction: str = "", length: int | None = None, volume_db: float | None = None, fade_in: int = 0,
                fade_out: int = 0, loop: bool | None = None, by: str = "user", source=None, plan: dict | None = None) -> dict:
        """Put a sound on the shot's timeline (a scene's shots share the scene's sound). Frames are the shot's; it makes no
        sound until a take is made and approved (queue_take). source: the script line it is made from (script_get)."""
        source = self.script_source(source, self._get("shots", shot_id)["project_id"], by) if source else None
        with self.lock:
            shot = self.shot(shot_id)
            try:
                cue = audio.new_cue(kind, text, start, cast_id=cast_id, direction=direction, length=length,
                                    volume_db=volume_db, fade_in=fade_in, fade_out=fade_out, loop=loop, plan=plan)
            except ValueError as e:
                raise StudioError(str(e)) from None
            if source:
                cue["source"] = source
            self._check_cue(shot, cue)
            shot.setdefault("audio", []).append(cue)
            name = audio.label(cue, self._speaker(shot, cue))
            self._save_shot(shot, by, f"Added to the sound: {name} at frame {cue['start']}", cue_id=cue["id"])
        return cue

    def update_cue(self, shot_id: str, cue_id: str, changes: dict, by: str = "user") -> dict:
        """Change a cue: start, text, cast_id, direction, length, volume_db, fade_in, fade_out, loop. The approved take
        stays (marked stale when the words no longer match) until a new take is approved."""
        with self.lock:
            shot = self.shot(shot_id)
            cue = self._cue(shot, cue_id)
            for field, value in changes.items():
                if field not in audio.CUE_FIELDS:
                    raise StudioError(f"cannot change {field}; a cue has {', '.join(audio.CUE_FIELDS)}")
                try:
                    cue[field] = audio.clean(cue["kind"], field, value)
                except ValueError as e:
                    raise StudioError(str(e)) from None
            self._check_cue(shot, cue)
            self._save_shot(shot, by, f"Changed the sound: {audio.label(cue, self._speaker(shot, cue))}",
                            cue_id=cue_id)
        return cue

    def delete_cue(self, shot_id: str, cue_id: str, by: str = "user") -> dict:
        with self.lock:
            shot = self.shot(shot_id)
            cue = self._cue(shot, cue_id)
            shot["audio"] = [c for c in shot["audio"] if c["id"] != cue_id]
            for job_id in cue.get("takes") or []:
                job = self.store.get("jobs", job_id)
                if job and job["status"] in ("waiting", "queued", "running", "review"):
                    self.cancel(job_id, by)
            self._save_shot(shot, by, f"Removed from the sound: {audio.label(cue, self._speaker(shot, cue))}",
                            cue_id=cue_id)
        return {"removed": cue_id}

    # Takes -----------------------------------------------------------------------------------------------------------
    def _audio_request(self, shot: dict, cue: dict, note: str = "") -> dict:
        """Exactly what a take asks ElevenLabs for, from the cue as it is now (frozen on the job when it is prepared)."""
        s = self.settings()
        fps = float(shot.get("fps") or 24)
        kind = cue["kind"]
        fmt = s.get("audio_format") or "mp3_44100_128"
        if not str(fmt).startswith(("mp3_", "wav_")):
            raise StudioError("audio_format must be an mp3_* or wav_* ElevenLabs format")
        seconds = cue["length"] / fps if cue.get("length") else None
        snapshot = {"text": cue["text"], "direction": cue.get("direction") or "", "length": cue.get("length")}
        if kind == "dialog":
            member = next((c for c in shot.get("cast") or [] if c["id"] == cue.get("cast_id")), None)
            if not member:
                raise StudioError("this line has no speaker in the cast any more: set cast_id")
            voice, _owner = self.voice_of(member["asset_id"])
            if not voice:
                raise StudioError(f"{member['name']} has no voice yet: give the character one (voices_list, voice_design, "
                                  "voice_save) before recording their lines")
            model = voice.get("model") or s.get("tts_model") or "eleven_v3"
            tags = audio.delivery_tags(cue.get("direction"), note) if audio.supports_tags(model) else ""
            text = (tags + " " if tags else "") + cue["text"]
            if len(text) > 5000:
                raise StudioError("a line is at most 5000 characters")
            return {"kind": kind, "api": "speech", "text": text, "voice": {"voice_id": voice["voice_id"], "name": voice["name"]},
                    "model": model, "voice_settings": audio.voice_settings(voice.get("settings"), model),
                    "format": fmt, "fps": fps, "cue": snapshot, "chars": audio.estimate_chars(kind, text, model=model)}
        extra = f" {cue['direction']}." if cue.get("direction") else ""
        fix = f" Correct these problems from the previous attempt: {note}" if note else ""
        if kind == "music":
            plan = cue.get("plan")
            asked = audio.plan_ms(plan) / 1000 if plan else audio.clamp_seconds(kind, seconds if seconds else 30.0)
            text = cue["text"].rstrip(". ") + "." + extra + fix
            vocal = any(w in text.lower() for w in ("vocal", "sing", "lyric", "choir")) or any(
                sec["lines"] for sec in (plan or {}).get("sections") or [])
            return {"kind": kind, "api": "music", "text": text, "length_ms": int(round(asked * 1000)),
                    "instrumental": not vocal, "model": s.get("music_model") or "",
                    **({"plan": plan} if plan else {}),   # (a song with sections and lyrics: the plan is what is sent)
                    "format": "mp3_44100_128" if str(fmt).startswith("wav_") else fmt, "fps": fps, "cue": snapshot,
                    "chars": audio.estimate_chars(kind, seconds=asked)}
        asked = audio.clamp_seconds(kind, seconds)
        return {"kind": kind, "api": "sound", "text": cue["text"].rstrip(". ") + "." + extra + fix, "seconds": asked,
                "loop": bool(cue.get("loop")), "model": s.get("sfx_model") or "", "format": fmt, "fps": fps,
                "cue": snapshot, "chars": audio.estimate_chars(kind, seconds=asked)}

    def freeze_audio(self, job: dict) -> dict:
        shot = self.shot(job["shot_id"])
        return self._audio_request(shot, self._cue(shot, job["cue_id"]), (job.get("request") or {}).get("note", ""))

    def queue_take(self, shot_id: str, cue_id: str, count: int = 1, note: str = "", by: str = "user",
                   attempt: int = 1, previous: str | None = None, priority: int = 0) -> list:
        """Ask ElevenLabs for take(s) of a cue: audio jobs that wait in the queue, then wait for review like drawings
        (several at once give alternatives to choose between). Refused past the monthly allowance."""
        self._audio_on()
        count = max(1, min(MAX_TAKES, int(count or 1)))
        with self.lock:
            shot = self.shot(shot_id)
            cue = self._cue(shot, cue_id)
            plan = self._audio_request(shot, cue, note)  # refuses what cannot be made (no voice, no speaker)
            self._check_cap(plan["chars"] * count)
            sc = scenes.link(shot)
            title = audio.label(cue, self._speaker(shot, cue))
            jobs = []
            for _ in range(count):
                job = self._new_job("audio", by, request={"note": note, "kind": cue["kind"]}, review_class="audio",
                                    title=title, priority=priority, shot_id=shot_id, cue_id=cue_id, audio_kind=cue["kind"],
                                    scene_id=sc["id"] if sc else None, cost={"chars": plan["chars"], "estimate": True},
                                    attempt=attempt, **({"previous": previous} if previous else {}))
                cue.setdefault("takes", []).append(job["id"])
                jobs.append(job)
            self._save_shot(shot, by, f"Queued {count} take{'s' if count > 1 else ''}: {title}", _record=False, cue_id=cue_id)
        return jobs

    def _redo_take(self, old: dict, note: str, by: str) -> dict:
        """A new take of the same cue (job_redraw / job_reject regenerate): the note guides the next attempt."""
        return self.queue_take(old["shot_id"], old["cue_id"], 1, note, by, attempt=old.get("attempt", 1) + 1,
                               previous=old["id"], priority=old.get("priority", 0))[0]

    def finish_take(self, job: dict, res: dict) -> dict:
        """Store what ElevenLabs returned for a take and describe it: the audio blob, its length and, for a line, the
        character alignment and the lip sync. Returns the job's `result`."""
        frozen = job["frozen"]
        digest, ext = self.store.put_audio(res["audio"])
        path = self.store.blob_path(digest, ext)
        seconds, channels = audio.file_info(path, ext)
        seconds = round(seconds, 3)
        out = {"blob": digest, "ext": ext, "seconds": seconds, "channels": channels, "bytes": len(res["audio"]),
               "format": frozen["format"], "kind": frozen["kind"]}
        if frozen["kind"] == "dialog":
            alignment = lipsync.pick(res.get("alignment"), res.get("normalized_alignment"))
            out["alignment"] = alignment
            out["lipsync"] = lipsync.build(alignment, seconds, frozen["fps"], frozen["cue"]["text"], lipsync.envelope(path))
        billed = res.get("cost")
        job["cost"] = {"chars": int(billed) if billed else int(frozen["chars"]), "estimate": not billed}
        return {"audio": out, "request_id": res.get("request_id")}

    def _make_current(self, job: dict, by: str):
        """The cue's approved take becomes the audio of `job` (kept: the one it replaces, in the cue's history)."""
        res = (job.get("result") or {}).get("audio")
        if not res:
            raise StudioError("this take has no audio")
        shot = self.shot(job["shot_id"])
        cue = self._cue(shot, job["cue_id"])
        fps = float(shot.get("fps") or 24)
        frozen = job.get("frozen") or {}
        old = cue.get("take")
        if old and old.get("job") != job["id"]:
            cue.setdefault("history", []).append({k: old.get(k) for k in ("job", "blob", "ext", "seconds", "ts")})
            cue["history"] = cue["history"][-HISTORY:]
        snap = frozen.get("cue") or {"text": cue["text"], "direction": cue.get("direction") or "", "length": cue.get("length")}
        cue["take"] = {"job": job["id"], "blob": res["blob"], "ext": res["ext"], "seconds": res["seconds"],
                       "channels": res.get("channels"), "alignment": res.get("alignment"), "text": snap["text"], "direction": snap.get("direction") or "",
                       "length": snap.get("length"), "voice_id": (frozen.get("voice") or {}).get("voice_id"),
                       "model": frozen.get("model"), "by": by, "ts": now()}
        lip = res.get("lipsync")
        if cue["kind"] == "dialog" and lip and abs(float(lip.get("fps") or fps) - fps) > 1e-6:  # the shot's rate changed
            lip = lipsync.build(res.get("alignment"), res["seconds"], fps, cue["text"],
                                lipsync.envelope(self.store.blob_path(res["blob"], res["ext"])))
        cue["lipsync"] = lip if cue["kind"] == "dialog" else None
        self._save_shot(shot, by, f"Took the new recording for {audio.label(cue, self._speaker(shot, cue))}",
                        _record=False, cue_id=cue["id"])

    def _approve_take(self, job: dict, by: str):
        self._make_current(job, by)

    def use_take(self, shot_id: str, cue_id: str, job_id: str, by: str = "user") -> dict:
        """Make one of a cue's takes the one that is heard: a take in review is approved; an earlier approved one comes
        back (the one it replaces goes into the cue's history). Rejected takes never can."""
        with self.lock:
            shot = self.shot(shot_id)
            cue = self._cue(shot, cue_id)
            job = self._get("jobs", job_id)
            if job["type"] != "audio" or job["id"] not in (cue.get("takes") or []):
                raise StudioError("that is not a take of this cue")
            if job["status"] == "review":
                return self.approve(job_id, by)
            if job["status"] != "approved":
                raise StudioError(f"only a take in review or an approved one can be used (this one is {job['status']})")
            if not self.can_review(job, by):
                raise Forbidden("The studio's review policy reserves this decision for the person.")
            self._make_current(job, by)
        return job

    # Views -----------------------------------------------------------------------------------------------------------
    def _take_info(self, job: dict, cue: dict) -> dict:
        res = (job.get("result") or {}).get("audio") or {}
        return {"job_id": job["id"], "status": job["status"], "attempt": job.get("attempt", 1),
                "current": (cue.get("take") or {}).get("job") == job["id"], "blob": res.get("blob"), "ext": res.get("ext"),
                "seconds": res.get("seconds"), "lipsync": res.get("lipsync"), "note": (job.get("request") or {}).get("note", ""),
                "error": job.get("error"), "cost": job.get("cost"), "created": job.get("created"), "review": job.get("review")}

    def audio_view(self, shot_id: str) -> dict:
        """A shot's sound for the interface and the director: every cue (in this shot's frames) with its takes, who speaks
        and with which voice, and whether each approved take still matches the words."""
        shot = self.shot(shot_id)
        fps = float(shot.get("fps") or 24)
        cues = []
        for cue in sorted(shot.get("audio") or [], key=lambda c: (c["start"], c["id"])):
            jobs = [j for j in (self.store.get("jobs", i) for i in cue.get("takes") or []) if j]
            speaker = next((c for c in shot.get("cast") or [] if c["id"] == cue.get("cast_id")), None)
            voice = self.voice_of(speaker["asset_id"])[0] if speaker else None
            cues.append({**cue, "end": audio.end_frame(cue, fps), "stale": audio.is_stale(cue),
                         "label": audio.label(cue, speaker["name"] if speaker else None),
                         "speaker": speaker["name"] if speaker else None,
                         "voice": {"voice_id": voice["voice_id"], "name": voice["name"]} if voice else None,
                         "takes_info": [self._take_info(j, cue) for j in jobs]})
        sc = scenes.link(shot)
        voices = []
        for member in shot.get("cast") or []:
            voice, owner = self.voice_of(member["asset_id"])
            voices.append({"cast_id": member["id"], "name": member["name"], "asset_id": member["asset_id"],
                           "voice": voice, "from_asset": owner["id"] if owner else None})
        return {"shot_id": shot_id, "scene_id": sc["id"] if sc else None, "fps": fps, "duration": shot["duration"],
                "cues": cues, "voices": voices, "usage": self.audio_usage()}

    def audio_summary(self, shot: dict) -> list:
        """A compact line per cue for shot_get."""
        fps = float(shot.get("fps") or 24)
        return [{"id": c["id"], "kind": c["kind"], "start": c["start"], "end": audio.end_frame(c, fps),
                 "text": c["text"][:60], "cast_id": c.get("cast_id"), "take": bool(c.get("take")),
                 "stale": audio.is_stale(c), "takes": len(c.get("takes") or [])} for c in shot.get("audio") or []]
