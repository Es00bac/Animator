"""Sound: cues, takes, lip sync lookups and the mix (docs/design.md "Audio").

A **cue** is one sound written as text: a line of dialogue, an effect, a bed of music or an ambience. It sits on the shot's
(or, for a shot cut from a scene, the scene's) timeline at a start frame and becomes audio through **takes**: jobs that
ElevenLabs answers, reviewed like drawings. The approved take is stored on the cue and is what the export mixes.

    cue = {id, kind: dialog | sfx | music | ambience, start (frame), text (the line, the effect, the music prompt),
           cast_id (the speaker), direction (delivery: emotion, pace, volume), length (frames; for sfx and music the length
           asked for), volume_db, fade_in, fade_out (frames), loop,
           take: {job, blob, ext, seconds, alignment, text, direction, voice_id, model, by, ts} | None,
           takes: [job ids], lipsync: {fps, frames: [shape per frame from `start`], estimated} | None, history: [...]}

Pure helpers only: nothing here touches the store or the network, except `file_seconds` (ffprobe) and `mix_tracks`,
which read the take files.
"""

import io
import json
import math
import re
import shutil
import subprocess
import wave

from . import lipsync
from .store import new_id

KINDS = ("dialog", "sfx", "music", "ambience")
TITLES = {"dialog": "Dialogue", "sfx": "Effect", "music": "Music", "ambience": "Ambience"}
# Mix defaults per kind: dialogue at full level, effects a little under it, beds well under the voices.
DEFAULTS = {"dialog": {"volume_db": 0.0, "loop": False}, "sfx": {"volume_db": -3.0, "loop": False},
            "music": {"volume_db": -14.0, "loop": False}, "ambience": {"volume_db": -16.0, "loop": True}}
MAX_TEXT = {"dialog": 5000, "sfx": 1000, "music": 2000, "ambience": 1000}
SFX_SECONDS, MUSIC_SECONDS = (0.5, 30.0), (3.0, 600.0)  # what ElevenLabs makes
# Characters (credits) a request costs, to hold a monthly allowance before asking. Measured on 2026-10-22: dialogue is one
# credit per character (the character-cost header said 39 for 39 characters), a 2 s effect said 20, and 10 s of music says
# nothing in its headers but moved the account's counter by 382 (twice): estimated a little high so the allowance holds.
SFX_CREDITS_PER_SECOND, SFX_CREDITS_AUTO, MUSIC_CREDITS_PER_SECOND = 20, 100, 40
MIX_RATE = 48000

CUE_FIELDS = ("start", "text", "cast_id", "direction", "length", "volume_db", "fade_in", "fade_out", "loop", "plan")
# A song's composition plan (music cues only; ElevenLabs Music `composition_plan`): styles for the whole piece and its
# sections in order, each with its own styles, length and lyric lines. Without one, music is made from the cue's prompt.
PLAN_SECTION_MS = (3_000, 120_000)
PLAN_TOTAL_MS = (10_000, 300_000)


# Cues ---------------------------------------------------------------------------------------------------------------
def _int(value, name, low=None, high=None):
    try:
        n = int(round(float(value)))
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a whole number of frames") from None
    if (low is not None and n < low) or (high is not None and n > high):
        raise ValueError(f"{name} must be between {low} and {high}")
    return n


def clean(kind: str, field: str, value):
    """One cue field checked and put into its stored form."""
    if field == "text":
        text = str(value or "").strip()
        if not text:
            raise ValueError({"dialog": "a line of dialogue needs the words to say", "sfx": "an effect needs a description",
                              "music": "music needs a prompt", "ambience": "an ambience needs a description"}[kind])
        if len(text) > MAX_TEXT[kind]:
            raise ValueError(f"{TITLES[kind].lower()} text is at most {MAX_TEXT[kind]} characters")
        return text
    if field == "start":
        return _int(value, "start", -10_000_000, 10_000_000)
    if field == "length":
        return None if value in (None, "", 0) else _int(value, "length", 1, 10_000_000)
    if field in ("fade_in", "fade_out"):
        return _int(value or 0, field, 0, 1_000_000)
    if field == "volume_db":
        try:
            db = float(value)
        except (TypeError, ValueError):
            raise ValueError("volume_db is a number of decibels, 0 = as recorded") from None
        if not -60 <= db <= 12:
            raise ValueError("volume_db must be between -60 and 12")
        return round(db, 2)
    if field == "loop":
        return bool(value)
    if field == "direction":
        return " ".join(str(value or "").split())[:300]
    if field == "cast_id":
        return str(value) if value else None
    if field == "plan":
        return clean_plan(kind, value)
    raise ValueError(f"cannot set {field}")


def _styles(value, name) -> list:
    if value in (None, ""):
        return []
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{name} is a list of short style phrases")
    return [" ".join(v.split())[:120] for v in value if v.strip()][:20]


def clean_plan(kind: str, value):
    """A composition plan checked and put into ElevenLabs' shape, or None to make the music from the prompt alone:
    {positive_global_styles, negative_global_styles, sections: [{section_name, positive_local_styles,
    negative_local_styles, duration_ms, lines}]}; each section 3-120 s, the whole 10 s - 5 min."""
    if value in (None, "", {}):
        return None
    if kind != "music":
        raise ValueError("only music has a composition plan")
    if not isinstance(value, dict) or not isinstance(value.get("sections"), list) or not value["sections"]:
        raise ValueError("a plan is {positive_global_styles, negative_global_styles, sections: [...]} with at least one section")
    sections, total = [], 0
    for i, sec in enumerate(value["sections"]):
        if not isinstance(sec, dict):
            raise ValueError(f"section {i + 1} is not an object")
        try:
            ms = int(sec.get("duration_ms"))
        except (TypeError, ValueError):
            raise ValueError(f"section {i + 1} needs duration_ms") from None
        lo, hi = PLAN_SECTION_MS
        if not lo <= ms <= hi:
            raise ValueError(f"section {i + 1} lasts {ms} ms; a section is {lo}-{hi} ms")
        lines = sec.get("lines") or []
        if not isinstance(lines, list) or not all(isinstance(x, str) for x in lines):
            raise ValueError(f"section {i + 1}: lines is a list of lyric lines")
        sections.append({"section_name": " ".join(str(sec.get("section_name") or f"Section {i + 1}").split())[:60],
                         "positive_local_styles": _styles(sec.get("positive_local_styles"), "positive_local_styles"),
                         "negative_local_styles": _styles(sec.get("negative_local_styles"), "negative_local_styles"),
                         "duration_ms": ms, "lines": [x.strip()[:200] for x in lines if x.strip()]})
        total += ms
    lo, hi = PLAN_TOTAL_MS
    if not lo <= total <= hi:
        raise ValueError(f"the plan lasts {total} ms; a song is {lo}-{hi} ms")
    return {"positive_global_styles": _styles(value.get("positive_global_styles"), "positive_global_styles"),
            "negative_global_styles": _styles(value.get("negative_global_styles"), "negative_global_styles"),
            "sections": sections}


def plan_ms(plan: dict | None) -> int:
    return sum(s["duration_ms"] for s in (plan or {}).get("sections") or [])


def new_cue(kind: str, text: str, start: int = 0, **fields) -> dict:
    if kind not in KINDS:
        raise ValueError(f"a cue is one of {', '.join(KINDS)}")
    cue = {"id": new_id("cue"), "kind": kind, "start": clean(kind, "start", start), "text": clean(kind, "text", text),
           "cast_id": None, "direction": "", "length": None, **DEFAULTS[kind], "fade_in": 0, "fade_out": 0,
           "take": None, "takes": [], "lipsync": None, "history": []}
    for field, value in fields.items():
        if field not in CUE_FIELDS:
            raise ValueError(f"cannot set {field}")
        if value is not None:
            cue[field] = clean(kind, field, value)
    return cue


def label(cue: dict, speaker: str | None = None) -> str:
    """A short name for a cue: 'Bob: “Hello there…”', 'Effect: a door slams'."""
    text = " ".join(str(cue.get("text") or "").split())
    text = text if len(text) <= 48 else text[:47] + "…"
    if cue["kind"] == "dialog":
        return f"{speaker or 'Line'}: “{text}”"
    return f"{TITLES[cue['kind']]}: {text}"


def end_frame(cue: dict, fps: float) -> int:
    """The frame a cue stops sounding: its length if it has one, else its take's."""
    if cue.get("length"):
        return cue["start"] + int(cue["length"])
    seconds = (cue.get("take") or {}).get("seconds")
    return cue["start"] + (math.ceil(seconds * fps - 1e-9) if seconds else 0)


def is_stale(cue: dict) -> bool:
    """The approved take was made from other words than the cue has now."""
    take = cue.get("take")
    if not take:
        return False
    if take.get("text") != cue.get("text"):
        return True
    if cue["kind"] == "dialog":
        return (take.get("direction") or "") != (cue.get("direction") or "")
    return bool(cue.get("length")) and take.get("length") != cue.get("length")


# What a take asks ElevenLabs for -----------------------------------------------------------------------------------
def supports_tags(model: str) -> bool:
    """Eleven v3 and later read [audio tags] such as [whispers]; older models would say them aloud."""
    m = re.match(r"eleven_v(\d+)", str(model))
    return bool(m) and int(m.group(1)) >= 3


def delivery_tags(*directions: str) -> str:
    """'whispering, urgent' -> '[whispering] [urgent]': a cue's delivery notes as v3 audio tags (short phrases only)."""
    tags = []
    for text in directions:
        for part in str(text or "").replace(";", ",").replace("\n", ",").split(","):
            part = " ".join(part.replace("[", "").replace("]", "").split())
            if part and len(part.split()) <= 4 and f"[{part}]" not in tags:
                tags.append(f"[{part}]")
    return " ".join(tags)


def voice_settings(settings: dict | None, model: str) -> dict:
    """The voice settings sent with a line: stability and similarity always, style, speed and speaker boost when they
    are set. Eleven v3 takes stability as one of three presets (0 creative, 0.5 natural, 1 robust)."""
    s = {"stability": 0.5, "similarity_boost": 0.75, **(settings or {})}
    out = {"stability": float(s["stability"]), "similarity_boost": float(s["similarity_boost"])}
    if str(model).startswith("eleven_v3"):
        out["stability"] = min((0.0, 0.5, 1.0), key=lambda p: abs(p - out["stability"]))
    if float(s.get("style") or 0):
        out["style"] = float(s["style"])
    if float(s.get("speed") or 1.0) != 1.0:
        out["speed"] = float(s["speed"])
    if "use_speaker_boost" in s:
        out["use_speaker_boost"] = bool(s["use_speaker_boost"])
    return out


def estimate_chars(kind: str, text: str = "", seconds: float | None = None, model: str = "") -> int:
    """Characters (ElevenLabs credits) one take will cost, estimated high."""
    if kind == "dialog":
        flash = "flash" in str(model) or "turbo" in str(model)
        return math.ceil(len(text) * (0.5 if flash else 1.0))
    if kind == "music":
        return math.ceil((seconds or 30.0) * MUSIC_CREDITS_PER_SECOND)
    return math.ceil(seconds * SFX_CREDITS_PER_SECOND) if seconds else SFX_CREDITS_AUTO


def clamp_seconds(kind: str, seconds: float | None):
    """The length asked of ElevenLabs: sound effects 0.5-30 s, music 3-600 s (None: let it choose, effects only)."""
    if seconds is None:
        return None
    low, high = MUSIC_SECONDS if kind == "music" else SFX_SECONDS
    return min(high, max(low, float(seconds)))


# Files ---------------------------------------------------------------------------------------------------------------
def _mp3_info(data: bytes) -> tuple | None:
    """(seconds, channels) of an mp3 by walking its frames (no decoder needed); None when it does not parse."""
    bitrates = {(1, 1): (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
                (1, 2): (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
                (1, 3): (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
                (2, 1): (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
                (2, 2): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)}
    bitrates[(2, 3)] = bitrates[(2, 2)]
    rates = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}
    pos = 0
    if data[:3] == b"ID3" and len(data) > 10:
        pos = 10 + ((data[6] & 0x7F) << 21 | (data[7] & 0x7F) << 14 | (data[8] & 0x7F) << 7 | (data[9] & 0x7F))
    seconds, frames, channels = 0.0, 0, 2
    while pos + 4 <= len(data):
        h = int.from_bytes(data[pos:pos + 4], "big")
        version, layer, bitrate_i, rate_i = (h >> 19) & 3, (h >> 17) & 3, (h >> 12) & 15, (h >> 10) & 3
        if (h >> 21) != 0x7FF or version == 1 or layer == 0 or bitrate_i in (0, 15) or rate_i == 3:
            pos = data.find(b"\xff", pos + 1)
            if pos < 0:
                break
            continue
        mpeg, lay = (1 if version == 3 else 2), 4 - layer
        kbps, rate, pad = bitrates[(mpeg, lay)][bitrate_i], rates[version][rate_i], (h >> 9) & 1
        if lay == 1:
            size, samples = (12 * kbps * 1000 // rate + pad) * 4, 384
        else:
            samples = 1152 if (mpeg == 1 or lay == 2) else 576
            size = (144 if samples == 1152 else 72) * kbps * 1000 // rate + pad
        seconds += samples / rate
        channels = 1 if (h >> 6) & 3 == 3 else 2
        frames += 1
        pos += max(size, 4)
    return (seconds, channels) if frames else None


def file_info(path, ext: str | None = None) -> tuple:
    """(seconds, channels) of an audio file: ffprobe when there is one (it knows the encoder's padding), else the wav
    header or the mp3's frames."""
    path = str(path)
    ext = (ext or path.rsplit(".", 1)[-1]).lower()
    if shutil.which("ffprobe"):
        try:
            out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=channels", "-of", "json",
                                  path], capture_output=True, text=True, timeout=30).stdout
            found = json.loads(out or "{}")
            seconds = (found.get("format") or {}).get("duration")
            if seconds not in (None, "N/A"):
                return float(seconds), int((found.get("streams") or [{}])[0].get("channels") or 2)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    with open(path, "rb") as fh:
        data = fh.read()
    if ext == "wav":
        try:
            with wave.open(io.BytesIO(data)) as w:
                return w.getnframes() / w.getframerate(), w.getnchannels()
        except (wave.Error, EOFError):
            pass
    else:
        info = _mp3_info(data)
        if info:
            return info
    raise ValueError("cannot read the length of this audio file")


def file_seconds(path, ext: str | None = None) -> float:
    return file_info(path, ext)[0]


# Lip sync lookups --------------------------------------------------------------------------------------------------
def mouth_at(shot: dict, cast_id: str, f: float) -> str | None:
    """The mouth shape of a cast member at frame f of the shot, from the lip sync of the approved takes of the lines they
    speak; None when no line of theirs is sounding."""
    fps = float(shot.get("fps") or 24)
    for cue in shot.get("audio") or []:
        take, lip = cue.get("take"), cue.get("lipsync")
        if cue.get("kind") != "dialog" or cue.get("cast_id") != cast_id or not take or not lip:
            continue
        t = (float(f) - cue["start"]) / fps
        if 0 <= t < float(take.get("seconds") or 0):
            return lipsync.shape_at(lip, t)
    return None


def mouth_phrase(shot: dict, cast_id: str, f: float) -> str:
    """The sentence a drawing prompt gets for the mouth at frame f ("" when the character is not speaking)."""
    shape = mouth_at(shot, cast_id, f)
    if shape is None:
        return ""
    return lipsync.phrase(shape) + (" (a pause in the speech)" if shape == "rest" else "")


def picture_signature(shot: dict) -> dict:
    """The part of a shot's sound that changes pictures (the mouths of the mannequins that stand in for drawings): what a
    preview's signature needs instead of the whole cue list."""
    return {"audio": [[c["id"], c["start"], c.get("cast_id"), (c.get("lipsync") or {}).get("frames")]
                      for c in shot.get("audio") or [] if c.get("kind") == "dialog" and c.get("take")]}


# The mix -------------------------------------------------------------------------------------------------------------
def mix_tracks(store, shots: list, total: float) -> tuple:
    """(tracks, skipped) for the approved takes of `shots` = [(resolved shot, offset seconds on the output timeline)].
    Each track is one cue's slice inside its shot: {cue_id, shot_id, path, loop, delay, skip, dur, db, fade_in, fade_out,
    fade_out_at}, with delay on the output timeline (seconds), skip the seconds of the cue before the slice starts, and the
    fades measured on the slice. A cue that spans a cut is two slices that join exactly."""
    tracks, skipped = [], []
    for shot, offset in shots:
        fps = float(shot.get("fps") or 24)
        end = min(total, offset + int(shot.get("duration") or 0) / fps)
        for cue in shot.get("audio") or []:
            take = cue.get("take")
            if not take:
                skipped.append({"cue_id": cue["id"], "shot_id": shot["id"], "why": "no approved take"})
                continue
            if not (take.get("blob") and take.get("ext") and store.has_blob(take["blob"], take["ext"])):
                skipped.append({"cue_id": cue["id"], "shot_id": shot["id"], "why": "the take's audio file is missing"})
                continue
            t0 = offset + cue["start"] / fps
            length = cue["length"] / fps if cue.get("length") else None
            if cue.get("loop"):
                span = length if length else max(0.0, end - t0)
            else:
                span = min(float(take.get("seconds") or 0), length) if length else float(take.get("seconds") or 0)
            lo, hi = max(t0, offset), min(t0 + span, end)
            if hi - lo <= 0.004:
                continue
            skip = lo - t0
            fade_in = min(float(cue.get("fade_in") or 0) / fps, span)
            fade_out = min(float(cue.get("fade_out") or 0) / fps, span)
            ends_here = t0 + span <= end + 0.004
            tracks.append({"cue_id": cue["id"], "shot_id": shot["id"], "path": str(store.blob_path(take["blob"], take["ext"])),
                           "loop": bool(cue.get("loop")), "channels": take.get("channels"), "delay": lo, "skip": skip,
                           "dur": hi - lo,
                           "db": float(cue.get("volume_db") or 0.0), "fade_in": max(0.0, fade_in - skip),
                           "fade_out": min(fade_out, span - skip) if ends_here and fade_out else 0.0,
                           "fade_out_at": max(0.0, span - fade_out - skip)})
    return tracks, skipped


def export_report(store, shots: list, total: float) -> dict | None:
    """For an export's status: {cues, mixed, silent: [{cue_id, shot_id, why}]}, or None when there is no sound at all."""
    cues = sum(len(shot.get("audio") or []) for shot, _offset in shots)
    if not cues:
        return None
    tracks, skipped = mix_tracks(store, shots, total)
    return {"cues": cues, "mixed": len({t["cue_id"] for t in tracks}), "silent": skipped}


def mix_graph(tracks: list, total: float, first_input: int = 1) -> tuple:
    """(input arguments, filter_complex) that turn the tracks into one stereo stream `[aout]` of exactly `total` seconds:
    each track looped if asked, cut to its slice, faded, set to its level and delayed to its place (adelay, in samples);
    amix with normalize=0 keeps every level as set; a limiter at -0.45 dBFS stops overlapping cues from clipping."""
    inputs, chains = [], []
    for k, t in enumerate(tracks):
        if t["loop"]:
            inputs += ["-stream_loop", "-1"]
        inputs += ["-i", t["path"]]
        # A mono take (a voice) goes to both sides at its own level; ffmpeg's own mono-to-stereo upmix would take 3 dB off.
        chain = [f"[{first_input + k}:a]aformat=sample_fmts=fltp:sample_rates={MIX_RATE}",
                 "pan=stereo|c0=c0|c1=c0" if t.get("channels") == 1 else "aformat=channel_layouts=stereo",
                 f"atrim=start={t['skip']:.4f}:end={t['skip'] + t['dur']:.4f}", "asetpts=PTS-STARTPTS"]
        if t["fade_in"] > 0.001:
            chain.append(f"afade=t=in:st=0:d={t['fade_in']:.4f}")
        if t["fade_out"] > 0.001:
            chain.append(f"afade=t=out:st={t['fade_out_at']:.4f}:d={t['fade_out']:.4f}")
        chain += [f"volume={t['db']:.2f}dB", f"adelay={round(t['delay'] * MIX_RATE)}S:all=1"]
        chains.append(",".join(chain) + f"[a{k}]")
    heads = "".join(f"[a{k}]" for k in range(len(tracks)))
    joined = (f"{heads}amix=inputs={len(tracks)}:duration=longest:normalize=0:dropout_transition=0" if len(tracks) > 1
              else f"{heads}anull")
    chains.append(f"{joined},apad=whole_dur={total:.4f},atrim=end={total:.4f},alimiter=limit=0.95:level=0[aout]")
    return inputs, ";".join(chains)


def mux(ffmpeg: str, video, tracks: list, total: float, out) -> list:
    """The ffmpeg command that adds the mix of `tracks` to the finished video file (its picture is copied, not encoded
    again) and writes `out` as mp4 with AAC audio."""
    inputs, graph = mix_graph(tracks, total)
    return [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(video), *inputs, "-filter_complex", graph,
            "-map", "0:v", "-map", "[aout]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", str(MIX_RATE),
            "-movflags", "+faststart", "-f", "mp4", str(out)]
