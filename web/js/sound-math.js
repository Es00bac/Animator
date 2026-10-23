// Sound arithmetic for the interface: how a cue sits on the timeline, what plays when, what a take costs, and the plain words
// for each state. No DOM and no network, so it also runs under node: tests/test_sound_ui.py checks it against animator/audio.py
// (delivery tags, the estimate, the mix plan) and animator/lipsync.py (the mouth at a frame).
// docs/design.md "Audio" is the model: a cue is {id, kind, start, text, cast_id, direction, length, volume_db, fade_in, fade_out,
// loop, take, takes, lipsync}; the studio's audio view adds {end, stale, label, speaker, voice, takes_info}.

export const KIND_NAME = { dialog: 'Dialogue', sfx: 'Effect', music: 'Music', ambience: 'Ambience' };
export const KINDS = ['dialog', 'sfx', 'music', 'ambience'];
// The three lanes of the timeline: what each holds, and the kind a double-click in it adds.
export const LANES = [
  { id: 'dialog', title: 'Dialogue', kinds: ['dialog'], add: 'dialog', empty: 'No dialogue yet. Double-click to add a line someone says.' },
  { id: 'sfx', title: 'Effects', kinds: ['sfx'], add: 'sfx', empty: 'No effects yet. Double-click to add a door, a footstep, a crash.' },
  { id: 'music', title: 'Music & ambience', kinds: ['music', 'ambience'], add: 'music', empty: 'No music yet. Double-click to add a tune or the sound of a place.' },
];
export const laneOf = (kind) => (kind === 'dialog' ? 'dialog' : kind === 'sfx' ? 'sfx' : 'music');
// The mix levels a new cue of each kind starts with (animator/audio.py DEFAULTS).
export const DEFAULTS = { dialog: { volume_db: 0, loop: false }, sfx: { volume_db: -3, loop: false }, music: { volume_db: -14, loop: false }, ambience: { volume_db: -16, loop: true } };
// What ElevenLabs makes: effects 0.5-30 s, music 3-600 s.
export const SECONDS = { sfx: [0.5, 30], music: [3, 600], ambience: [0.5, 30] };

export const secondsText = (frames, fps) => `${(frames / fps).toFixed(2)} s`;
export const clamp = (v, a, b) => Math.min(b, Math.max(a, v));

// ---- how a cue is drawn -------------------------------------------------------------------------------------------------
// Frames a cue is drawn with before it has a take: its length if it has one, else a guess (a spoken line takes about 0.06 s a
// letter, an effect about a second).
export function guessFrames(cue, fps) {
  if (cue.length) return cue.length;
  if (cue.kind === 'dialog') {
    const letters = Array.from(String(cue.text || '').replace(/\[[^\]]*\]/g, '')).length;
    return Math.max(Math.round(fps / 2), Math.ceil((0.35 + 0.06 * letters) * fps));
  }
  return Math.max(1, Math.round(fps));
}
// The frame the block ends at: the studio's own end (length, else the take's), else the guess.
export const endFrame = (cue, fps) => (cue.end > cue.start ? cue.end : cue.start + guessFrames(cue, fps));
// Greedy rows for blocks that overlap: sets .sub (0, 1, ...) on each {a, b}; returns how many rows are needed.
export function pack(items) {
  const ends = [];
  for (const it of [...items].sort((p, q) => p.a - q.a || p.b - q.b)) {
    let k = ends.findIndex((e) => e <= it.a);
    if (k < 0) { k = ends.length; ends.push(0); }
    ends[k] = it.b;
    it.sub = k;
  }
  return Math.max(1, ends.length);
}

// Why an approved take no longer matches its cue (animator/audio.py is_stale): 'words', 'delivery', 'length' or null.
export function staleWhy(cue) {
  const t = cue.take;
  if (!t) return null;
  if (t.text !== cue.text) return 'words';
  if (cue.kind === 'dialog') return (t.direction || '') !== (cue.direction || '') ? 'delivery' : null;
  return cue.length && t.length !== cue.length ? 'length' : null;
}

// ---- status in plain words -----------------------------------------------------------------------------------------------
const ACTIVE = new Set(['waiting', 'queued', 'running']);
// state: none | queued | review | approved | stale. busy: a take is being recorded right now. pending: what waits besides an
// approved take (a newer take in line or in review). problem: why the last take failed, when that is all there is.
export function cueState(cue) {
  const infos = cue.takes_info || [];
  const running = infos.some((t) => t.status === 'running'), active = infos.some((t) => ACTIVE.has(t.status)), review = infos.some((t) => t.status === 'review');
  const last = infos[infos.length - 1];
  const pending = active ? 'queued' : review ? 'review' : null;
  let state = 'none';
  if (cue.take) state = (cue.stale ?? !!staleWhy(cue)) ? 'stale' : 'approved';
  else if (active) state = 'queued';
  else if (review) state = 'review';
  return { state, busy: running, pending: cue.take ? pending : null, problem: state === 'none' && last?.status === 'failed' ? last.error || 'it failed' : null,
    novoice: cue.kind === 'dialog' && !cue.voice, takes: infos.length };
}
export const STATE_NAME = { none: 'No take yet', queued: 'Being recorded', review: 'Ready to review', approved: 'Approved', stale: 'Out of date' };

// One or two plain sentences about where a cue stands.
export function statusWords(cue, fps) {
  const s = cueState(cue), who = cue.speaker || 'This character';
  const out = [];
  if (s.state === 'approved') out.push(`Approved take, ${secondsText(Math.round(cue.take.seconds * fps), fps)}. This is what plays and what an export mixes.`);
  else if (s.state === 'stale') {
    const why = staleWhy(cue);
    out.push(`${why === 'length' ? 'The length changed' : why === 'delivery' ? 'The delivery notes changed' : 'The words changed'} after this was recorded, so what you hear is out of date.`);
    out.push('Make a new take, or keep this one if it is still right.');
  } else if (s.state === 'queued') out.push(s.busy ? 'A take is being recorded now.' : 'A take is waiting its turn to be recorded.');
  else if (s.state === 'review') out.push('A take is ready. Listen to it and approve it (in Review, or open this sound).');
  else if (s.novoice) out.push(`${who} has no voice yet, so this line cannot be recorded. Give them one in Characters, Voice.`);
  else out.push('Nothing recorded yet. Open it and choose “Make a take” to hear it.');
  if (s.problem) out.push(`The last take failed: ${String(s.problem).slice(0, 140)}`);
  if (s.pending === 'review') out.push('A newer take is waiting for your approval.');
  else if (s.pending === 'queued') out.push('A newer take is being made.');
  if (s.novoice && s.state !== 'none') out.push(`${who} has no voice now; new takes cannot be made.`);
  return out;
}

// ---- delivery tags and the cost of a take (animator/audio.py) ----------------------------------------------------------------
// Eleven v3 and later read [audio tags] such as [whispers]; older models would say them aloud.
export const supportsTags = (model) => { const m = /^eleven_v(\d+)/.exec(String(model || '')); return !!m && parseInt(m[1], 10) >= 3; };
// 'whispering, urgent' -> '[whispering] [urgent]': delivery notes as v3 audio tags (short phrases only).
export function deliveryTags(...directions) {
  const tags = [];
  for (const text of directions) {
    for (let part of String(text || '').replaceAll(';', ',').replaceAll('\n', ',').split(',')) {
      part = part.replaceAll('[', '').replaceAll(']', '').split(/\s+/).filter(Boolean).join(' ');
      if (part && part.split(' ').length <= 4 && !tags.includes(`[${part}]`)) tags.push(`[${part}]`);
    }
  }
  return tags.join(' ');
}
// What a dialogue take sends the voice: the tags (for a v3 model), then the line.
export const spokenText = (cue, model, note = '') => { const tags = supportsTags(model) ? deliveryTags(cue.direction, note) : ''; return (tags ? `${tags} ` : '') + String(cue.text || ''); };
// Characters (ElevenLabs credits) one take will cost, estimated high (audio.estimate_chars): a line one per letter (half for flash
// models), an effect 20 a second (100 when it chooses its length), music 40 a second.
export function estimateChars(cue, fps, model = '') {
  const secs = cue.length ? cue.length / fps : null;
  if (cue.kind === 'dialog') return Math.ceil(spokenText(cue, model).length * (/flash|turbo/.test(model) ? 0.5 : 1));
  if (cue.kind === 'music') return Math.ceil(clamp(secs || 30, 3, 600) * 40);
  return secs ? Math.ceil(clamp(secs, 0.5, 30) * 20) : 100;
}

// The voice a library item speaks with: its own, else the one of the character it is made from (a composite, a variant), as
// Studio.voice_of finds it. -> {voice, from: the asset that has it} or null.
export function voiceOfAsset(asset, assets, seen = new Set()) {
  if (!asset || seen.has(asset.id)) return null;
  seen.add(asset.id);
  if (asset.voice) return { voice: asset.voice, from: asset };
  for (const pid of asset.parents || []) { const v = voiceOfAsset((assets || []).find((a) => a.id === pid), assets, seen); if (v) return v; }
  return null;
}

// ---- lip sync (animator/audio.py mouth_at, lipsync.py shape_at) ---------------------------------------------------------------
export function shapeAt(lip, seconds) {
  if (!lip || !lip.frames || !lip.frames.length || seconds < 0) return 'rest';
  const i = Math.floor(seconds * lip.fps + 1e-9);
  return i < lip.frames.length ? lip.frames[i] : 'rest';
}
// The mouth shape of a cast member at frame f of the shot, from the approved takes of the lines they speak; null when none sounds.
export function mouthAt(shot, castId, f) {
  const fps = Number(shot.fps) || 24;
  for (const cue of shot.audio || []) {
    const take = cue.take, lip = cue.lipsync;
    if (cue.kind !== 'dialog' || cue.cast_id !== castId || !take || !lip) continue;
    const t = (f - cue.start) / fps;
    if (t >= 0 && t < Number(take.seconds || 0)) return shapeAt(lip, t);
  }
  return null;
}
// {castId: shape} for everyone who is speaking at frame f (undefined when the shot has no spoken line: nothing to look up).
export function mouthsAt(shot, f) {
  if (!shot || !(shot.audio || []).some((c) => c.kind === 'dialog' && c.take && c.lipsync)) return undefined;
  const out = {};
  for (const m of shot.cast || []) { const s = mouthAt(shot, m.id, f); if (s) out[m.id] = s; }
  return out;
}
export const MOUTH_NAME = { rest: 'resting', closed: 'lips together (M, B, P)', small: 'a little open', wide: 'wide open (ah)', round: 'rounded (O, U, W)', teeth: 'teeth on the lip (F, V)', ee: 'stretched (ee, eh)' };

// ---- playing a shot's sound (animator/audio.py mix_tracks, the same slices and fades) ----------------------------------------
export const dbToGain = (db) => 10 ** ((Number(db) || 0) / 20);

// Where a cue's sound sits when playback starts at frame `from` of a shot of `duration` frames: null when it has no take or is
// already over. delay: seconds until it starts; offset: seconds into the take to start at; play: seconds of sound still to come;
// loop: repeats the take; points: [[seconds after it starts sounding, gain]] the gain follows linearly (level and fades).
export function playPlan(cue, from, fps, duration) {
  const take = cue.take;
  const seconds = Number(take?.seconds || 0);
  if (!take || !take.blob || !(seconds > 0)) return null;
  const t0 = cue.start / fps, now = from / fps, end = duration / fps;
  const lenS = cue.length ? cue.length / fps : null;
  const span = cue.loop ? (lenS ?? Math.max(0, end - t0)) : lenS != null ? Math.min(seconds, lenS) : seconds;
  if (!(span > 0.004) || now >= t0 + span - 0.004) return null;
  const into = Math.max(0, now - t0), delay = Math.max(0, t0 - now), play = span - into;
  const base = dbToGain(cue.volume_db);
  const fi = Math.min((cue.fade_in || 0) / fps, span);
  const fo = t0 + span <= end + 0.004 ? Math.min((cue.fade_out || 0) / fps, span) : 0;   // a cue that runs on past the shot is not faded out
  const gain = (u) => base * (fi > 0 ? Math.min(1, u / fi) : 1) * (fo > 0 ? Math.min(1, (span - u) / fo) : 1);
  const points = [[0, gain(into)]];
  for (const u of [fi, span - fo]) if (u > into + 1e-6 && u < span - 1e-6) points.push([u - into, gain(u)]);
  points.push([play, gain(span)]);
  points.sort((p, q) => p[0] - q[0]);
  return { delay, offset: cue.loop ? into % seconds : into, play, loop: !!cue.loop, points, gain };
}

// ---- waveforms -------------------------------------------------------------------------------------------------------------
// The loudest sample of every 1/perSecond second of the channels, 0..1: what the timeline and the review cards draw.
export function peaksOf(channels, sampleRate, perSecond = 50) {
  const n = channels.length ? channels[0].length : 0, per = Math.max(1, Math.floor(sampleRate / perSecond));
  const count = Math.max(1, Math.ceil(n / per)), peaks = new Float32Array(count);
  for (let i = 0; i < count; i++) {
    let m = 0;
    const hi = Math.min(n, (i + 1) * per);
    for (const ch of channels) for (let j = i * per; j < hi; j++) { const v = ch[j] < 0 ? -ch[j] : ch[j]; if (v > m) m = v; }
    peaks[i] = m;
  }
  let top = 0;
  for (const v of peaks) if (v > top) top = v;
  if (top > 0.02) for (let i = 0; i < count; i++) peaks[i] /= top;   // shown at its own full height: a quiet take still has a shape
  return { peaks, perSecond: sampleRate / per };
}
// The peak between two times (seconds into the take) for a column of pixels.
export function peakBetween(w, t0, t1) {
  const a = Math.max(0, Math.floor(t0 * w.perSecond)), b = Math.min(w.peaks.length - 1, Math.max(a, Math.floor(t1 * w.perSecond)));
  let m = 0;
  for (let i = a; i <= b; i++) if (w.peaks[i] > m) m = w.peaks[i];
  return m;
}
