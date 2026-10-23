"""Lip sync: a mouth shape for every frame of a spoken line, from ElevenLabs' character alignment and the audio itself.

Shapes (what the mannequin's mouth and the drawing prompts say): rest, closed (M B P), small (a small open mouth,
most consonants), wide (open A), round (O U W), teeth (F V) and ee (wide E I).

ElevenLabs times every character, but the times are loose: a pause is booked to the characters that follow it
(measured on eleven_v3, 2026-10: "Nice" owned 0.78-1.36 s though the silence lasted until 1.12 s and the word sounded
for the last 0.2 s). So the alignment decides which word is said when it is *roughly* and the audio's loudness decides
when sound really is: the voiced stretches of the take are found from its energy, each word is moved onto the stretch it
falls in, and its letters share that stretch by weight (vowels longest). A frame that is silent is `rest`, a voiced
frame is never closed by a misplaced pause. Without the audio (no ffmpeg) the alignment's own times are used; without
alignment the text is spread over the audio's voiced time (or the take's length).
"""

import subprocess
import unicodedata

import numpy as np

SHAPES = ("rest", "closed", "small", "wide", "round", "teeth", "ee")
PHRASES = {
    "rest": "relaxed and closed, lips together",
    "closed": "lips pressed together (the M, B or P of a word)",
    "small": "slightly open, jaw barely lowered (a consonant or a small vowel)",
    "wide": "wide open, jaw dropped (an open “ah” vowel)",
    "round": "lips pushed into a small round “O” (an O, U or W sound)",
    "teeth": "upper teeth resting on the lower lip (an F or V sound)",
    "ee": "lips stretched wide and flat, a little teeth showing (an “ee” or “eh” sound)",
}
STEP = 0.01          # seconds per envelope sample
_VOWEL_WEIGHT = 2.0  # letters share a spoken stretch by weight: a vowel lasts about twice a consonant
_LABIAL_WEIGHT = 1.2
_GAP_WEIGHT = 0.4    # the small give between two words in one breath
_TAG_OPEN, _TAG_CLOSE = "[", "]"


def phrase(shape: str) -> str:
    return PHRASES.get(shape, PHRASES["rest"])


def classify(ch: str, nxt: str = "") -> str | None:
    """The mouth shape of one spoken letter, None for anything that is not sound (spaces, punctuation)."""
    base = unicodedata.normalize("NFD", ch.lower())[:1]
    if base == "a":
        return "wide"
    if base in ("e", "i", "y"):
        return "ee"
    if base in ("o", "u", "w"):
        return "round"
    if base in ("m", "b"):
        return "closed"
    if base == "p":
        return "teeth" if nxt.lower() == "h" else "closed"
    if base in ("f", "v"):
        return "teeth"
    if base and (base.isascii() and base.isalpha() or base.isdigit()):
        return "small"
    if ch.isalpha():
        return "wide"  # a syllable of another script: the mouth opens for each
    return None


def _weight(shape: str) -> float:
    return _VOWEL_WEIGHT if shape in ("wide", "ee", "round") else _LABIAL_WEIGHT if shape in ("closed", "teeth") else 1.0


# Alignment ---------------------------------------------------------------------------------------------------------
def compact(alignment: dict | None) -> dict | None:
    """ElevenLabs' {characters, character_start_times_seconds, character_end_times_seconds} as {text, starts, ends}
    (times rounded to milliseconds), which is a third of the size when stored on a cue."""
    if not alignment or not alignment.get("characters"):
        return None
    text = "".join(alignment["characters"])
    starts = alignment.get("character_start_times_seconds") or []
    ends = alignment.get("character_end_times_seconds") or []
    if not (len(text) == len(starts) == len(ends)):
        return None
    return {"text": text, "starts": [round(float(t), 3) for t in starts], "ends": [round(float(t), 3) for t in ends]}


def pick(alignment: dict | None, normalized: dict | None) -> dict | None:
    """The alignment to keep: the normalized one (numbers spelled out as they are said) when the text has digits."""
    a, n = compact(alignment), compact(normalized)
    if a and n and any(c.isdigit() for c in a["text"]) and n["text"] != a["text"]:
        return n
    return a or n


def words(alignment: dict) -> list:
    """[{"letters": [(shape, weight)], "start", "end"}] of the spoken words: letters outside [audio tags], timed by the
    alignment."""
    text, starts, ends = alignment["text"], alignment["starts"], alignment["ends"]
    out, cur, depth = [], None, 0
    for i, ch in enumerate(text):
        if ch == _TAG_OPEN:
            depth += 1
        elif ch == _TAG_CLOSE and depth:
            depth -= 1
        shape = None if depth or ch in (_TAG_OPEN, _TAG_CLOSE) else classify(ch, text[i + 1:i + 2])
        if shape is None:
            cur = None
            continue
        if cur is None:
            cur = {"letters": [], "start": starts[i], "end": ends[i]}
            out.append(cur)
        cur["letters"].append((shape, _weight(shape)))
        cur["end"] = ends[i]
    return out


def words_from_text(text: str, seconds: float) -> list:
    """Words of a line with no alignment, spread evenly (by letter weight) over `seconds`."""
    fake = {"text": text, "starts": [0.0] * len(text), "ends": [0.0] * len(text)}
    ws = words(fake)
    total = sum(w for word in ws for _s, w in word["letters"]) + _GAP_WEIGHT * max(0, len(ws) - 1)
    at = 0.0
    for word in ws:
        word["start"] = at / max(total, 1e-9) * seconds
        at += sum(w for _s, w in word["letters"])
        word["end"] = at / max(total, 1e-9) * seconds
        at += _GAP_WEIGHT
    return ws


# Audio -------------------------------------------------------------------------------------------------------------
def envelope(path, step: float = STEP) -> np.ndarray | None:
    """Loudness (RMS) of an audio file every `step` seconds, decoded by ffmpeg; None where that is not possible."""
    rate = 8000
    try:
        out = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "s16le", "-ac", "1", "-ar", str(rate), "-"],
                             capture_output=True, timeout=120).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    n = int(rate * step)
    samples = np.frombuffer(out[: len(out) // 2 * 2], dtype="<i2").astype(np.float32)
    if len(samples) < n:
        return None
    frames = samples[: len(samples) // n * n].reshape(-1, n)
    return np.sqrt((frames ** 2).mean(axis=1))


def voiced_runs(env, step: float = STEP, min_gap: float = 0.09, min_run: float = 0.06) -> list:
    """[(start, end)] seconds where the take is loud enough to be speech: above 7 % of its loud level (90th percentile,
    never below an absolute floor), gaps shorter than `min_gap` closed, specks shorter than `min_run` dropped."""
    if env is None or not len(env):
        return []
    level = float(np.percentile(env, 90))
    if level < 30:
        return []
    on = env >= max(0.07 * level, 25.0)
    runs, i, n = [], 0, len(on)
    while i < n:
        if not on[i]:
            i += 1
            continue
        j = i
        while j < n and on[j]:
            j += 1
        if runs and (i - runs[-1][1]) * step < min_gap:
            runs[-1][1] = j
        else:
            runs.append([i, j])
        i = j
    return [(a * step, b * step) for a, b in runs if (b - a) * step >= min_run]


# The timeline of shapes ----------------------------------------------------------------------------------------------
def _spread(items: list, t0: float, t1: float) -> list:
    """[(start, end, shape)] for (shape, weight) items sharing the stretch t0..t1 by weight."""
    total = sum(w for _s, w in items) or 1.0
    out, at = [], 0.0
    for shape, w in items:
        out.append((t0 + (t1 - t0) * at / total, t0 + (t1 - t0) * (at + w) / total, shape))
        at += w
    return out


def _on_runs(ws: list, runs: list) -> list:
    """Words laid out on the voiced runs: each word goes to the run nearest its alignment time (never to an earlier run
    than the word before), and a run's words share it by letter weight with a small rest between words."""
    share = {i: [] for i in range(len(runs))}
    last = 0
    for word in ws:
        mid = (word["start"] + word["end"]) / 2
        near = min(range(len(runs)), key=lambda i: 0.0 if runs[i][0] <= mid <= runs[i][1]
                   else min(abs(mid - runs[i][0]), abs(mid - runs[i][1])))
        last = max(last, near)
        share[last].append(word)
    spans = []
    for i, (t0, t1) in enumerate(runs):
        items = []
        for k, word in enumerate(share[i]):
            if k:
                items.append(("rest", _GAP_WEIGHT))
            items += word["letters"]
        spans += _spread(items, t0, t1) if items else []
    return spans


def timeline(ws: list, runs: list | None) -> list:
    """[(start, end, shape)] of every spoken letter: moved onto the voiced runs when the audio was heard, else where the
    alignment put them."""
    if runs:
        return _on_runs(ws, runs)
    spans = []
    for word in ws:
        spans += _spread(word["letters"], word["start"], max(word["end"], word["start"] + 0.001))
    return spans


def frames(spans: list, count: int, fps: float, runs: list | None = None) -> list:
    """One shape per frame. A frame takes the letter that fills most of it, except that a lip closure (M B P) or teeth
    on the lip (F V) that fills a third of it wins, because they are what the eye catches. With the audio heard, a frame
    that is mostly silent is `rest`, and a voiced frame no letter reaches opens a little (`small`)."""
    spans = sorted(spans)
    out, lo = [], 0
    for f in range(count):
        a, b = f / fps, (f + 1) / fps
        while lo < len(spans) and spans[lo][1] <= a:  # spans that ended before this frame never matter again
            lo += 1
        weight = {}
        for s, e, shape in spans[lo:]:
            if s >= b:
                break
            if shape != "rest" and e > a:
                weight[shape] = weight.get(shape, 0.0) + min(e, b) - max(s, a)
        voice = None
        if runs is not None:
            voice = sum(max(0.0, min(e, b) - max(s, a)) for s, e in runs) / (b - a)
        shape = "rest"
        if weight:
            for labial in ("closed", "teeth"):
                if weight.get(labial, 0) >= (b - a) / 3:
                    shape = labial
                    break
            else:
                shape = max(weight, key=weight.get)
        elif voice is not None and voice >= 0.5:
            shape = "small"
        if voice is not None and voice < 0.3:
            shape = "rest"
        out.append(shape)
    return out


def build(alignment: dict | None, seconds: float, fps: float, text: str = "", env=None) -> dict:
    """The lip sync of one take: {"fps", "frames": [shape per frame from the cue's first frame], "estimated"}.
    alignment: compact (see `compact`); text: the line, used when there is no alignment; env: the audio's loudness."""
    count = max(1, int(np.ceil(seconds * fps - 1e-9)))
    runs = voiced_runs(env) if env is not None else None
    ws = words(alignment) if alignment else words_from_text(text, seconds) if text else []
    if runs:
        spans = timeline(ws, runs)
    else:
        spans = timeline(ws, None)
        runs = None
    return {"fps": fps, "frames": frames(spans, count, fps, runs), "estimated": alignment is None}


def shape_at(lip: dict, seconds: float) -> str:
    """The mouth shape `seconds` into a take (rest outside it)."""
    if not lip or not lip.get("frames") or seconds < 0:
        return "rest"
    i = int(seconds * lip["fps"] + 1e-9)
    return lip["frames"][i] if i < len(lip["frames"]) else "rest"
