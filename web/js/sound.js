// Sound plumbing shared by the timeline, the cue editor, Review and the voices: the browser's audio context, takes decoded once
// with their waveforms, the one thing that plays at a time (play buttons, the A/B player) and the audio view of a shot.
// Takes are decoded with an OfflineAudioContext, which needs no sound card, so waveforms draw anywhere; only playing needs the
// real context, and only a click (or the Space key) starts it, as browsers require.
import { api } from './api.js';
import { el, toast } from './ui.js';
import { icon } from './timeline-icons.js';
import { peakBetween, peaksOf } from './sound-math.js';

export const audioUrl = (blob, ext = 'mp3') => api.audioUrl(blob, ext);
export const clock = (s) => { s = Math.max(0, s || 0); return `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}.${Math.floor((s % 1) * 10)}`; };

// ---- the browser's audio -----------------------------------------------------------------------------------------------------
let ac = null;
export function audioContext() {
  if (ac) return ac;
  const Ctor = window.AudioContext || window.webkitAudioContext;
  if (!Ctor) return null;
  try { ac = new Ctor({ latencyHint: 'interactive' }); } catch (e) { console.warn('audio context', e); }
  return ac;
}
export async function resumeAudio() {
  const a = audioContext();
  if (a && a.state !== 'running') { try { await a.resume(); } catch (e) { console.warn('audio resume', e); } }
  return a;
}

// ---- takes, decoded once ---------------------------------------------------------------------------------------------------------
// decode() -> {buffer, seconds, peaks, perSecond}. A take that cannot be loaded is not asked for again for ten seconds.
const cache = new Map();   // 'hash.ext' -> {promise, value, failed, bytes}, oldest first
const heard = new Set();
const BUDGET = 320 * 1024 * 1024;   // bytes of decoded sound kept: ten minutes of stereo music alone is about 200 MB
const keyOf = (blob, ext) => `${blob}.${ext || 'mp3'}`;
// Let go of the oldest decoded takes while there is too much of them (what is still loading, or still playing, is not lost: a
// source keeps its own buffer, and a take asked for again is decoded again).
function trim() {
  let total = 0;
  for (const e of cache.values()) total += e.bytes || 0;
  for (const [key, e] of cache) {
    if ((total <= BUDGET && cache.size <= 200) || cache.size <= 1) break;
    if (!e.value && !e.failed) continue;
    total -= e.bytes || 0;
    cache.delete(key);
  }
}
export function decode(blob, ext = 'mp3') {
  const key = keyOf(blob, ext), old = cache.get(key);
  if (old && (!old.failed || Date.now() - old.failed < 10000)) return old.promise;
  const entry = { value: null, failed: 0 };
  entry.promise = (async () => {
    const res = await fetch(audioUrl(blob, ext));
    if (!res.ok) throw new Error(`The sound could not be loaded (${res.status}).`);
    const Offline = window.OfflineAudioContext || window.webkitOfflineAudioContext;
    if (!Offline) throw new Error('This browser cannot decode sound.');
    const buffer = await new Offline(1, 1, 44100).decodeAudioData(await res.arrayBuffer());
    const channels = Array.from({ length: buffer.numberOfChannels }, (_, i) => buffer.getChannelData(i));
    entry.value = { buffer, seconds: buffer.duration, ...peaksOf(channels, buffer.sampleRate) };
    entry.bytes = buffer.length * buffer.numberOfChannels * 4;
    trim();
    for (const fn of heard) { try { fn(blob); } catch (e) { console.error(e); } }
    return entry.value;
  })();
  entry.promise.catch(() => { entry.failed = Date.now(); });
  cache.set(key, entry);
  trim();
  return entry.promise;
}
// The decoded take if it is ready; otherwise null, and it starts loading (onDecoded says when).
export function decodedNow(blob, ext = 'mp3') {
  const e = cache.get(keyOf(blob, ext));
  if (e?.value) return e.value;
  if (!e || (e.failed && Date.now() - e.failed >= 10000)) decode(blob, ext).catch(() => {});
  return null;
}
export const onDecoded = (fn) => { heard.add(fn); return () => heard.delete(fn); };

// ---- one thing plays at a time ---------------------------------------------------------------------------------------------------
let current = null;   // {id, stop}
const buttons = new Set();   // weak references to play buttons, repainted when what plays changes
function notify() {
  for (const ref of buttons) {
    const b = ref.deref();
    if (!b) buttons.delete(ref); else b._paint(current?.id === b._id);
  }
}
export function stopPreview() {
  const c = current;
  current = null;
  if (c) { try { c.stop(); } catch (e) { console.warn(e); } }
  notify();
}
function claim(id, stop) { stopPreview(); current = { id, stop }; notify(); }
function release(id) { if (current?.id === id) { current = null; notify(); } }
export const playingId = () => current?.id || null;

// Play a take from `from` seconds. Resolves with {id, duration, time(), stop()} once it sounds.
export async function playTake(spec, { from = 0, id = spec.blob, onEnd } = {}) {
  const a = await resumeAudio();
  if (!a) throw new Error('This browser cannot play sound.');
  const res = await decode(spec.blob, spec.ext);
  const src = a.createBufferSource();
  src.buffer = res.buffer;
  src.connect(a.destination);
  const t0 = a.currentTime + 0.01;
  let over = false;
  const ctl = { id, duration: res.seconds, time: () => (over ? res.seconds : Math.min(res.seconds, from + Math.max(0, a.currentTime - t0))),
    stop: () => { if (!over) { over = true; try { src.stop(); } catch { /* already over */ } } } };
  src.onended = () => { over = true; release(id); onEnd?.(); };
  claim(id, ctl.stop);
  src.start(t0, Math.min(from, Math.max(0, res.seconds - 0.001)));
  return ctl;
}
// Play a sample that lives elsewhere (a voice's preview_url): the page's audio element streams it.
export function playUrl(url, { id = url, onEnd } = {}) {
  const audio = new Audio();
  audio.src = url;
  const ctl = { id, get duration() { return audio.duration || 0; }, time: () => audio.currentTime, stop: () => { audio.pause(); audio.removeAttribute('src'); release(id); } };
  claim(id, ctl.stop);
  return new Promise((resolve, reject) => {
    audio.onerror = () => { release(id); reject(new Error('That sample could not be played.')); };
    audio.onended = () => { release(id); onEnd?.(); };
    audio.play().then(() => resolve(ctl), (e) => { release(id); reject(e); });
  });
}

// A round play/stop button for a take {blob, ext} or a sample {url}.
export function playButton(spec, { label = 'Play', size = 14, cls = '' } = {}) {
  const id = spec.id || spec.blob || spec.url;
  const btn = el('button', { type: 'button', class: `snd-play ${cls}`.trim(), 'aria-label': label });
  btn._id = id;
  btn._paint = (on) => { btn.replaceChildren(icon(on ? 'stop' : 'play', size)); btn.classList.toggle('on', on); btn.title = on ? 'Stop' : label; btn.setAttribute('aria-pressed', String(on)); };
  btn._paint(current?.id === id);
  buttons.add(new WeakRef(btn));
  btn.addEventListener('click', async (e) => {
    e.stopPropagation();
    if (current?.id === id) { stopPreview(); return; }
    btn.disabled = true;
    try { await (spec.url ? playUrl(spec.url, { id }) : playTake(spec, { id })); } catch (err) { toast(err.message || String(err), 'error'); } finally { btn.disabled = false; }
  });
  return btn;
}

// ---- waveforms ----------------------------------------------------------------------------------------------------------------------
// A canvas that draws a take's waveform in its text color when it has loaded (or a note when it cannot); setProgress(0..1) lights
// the part already played.
export function waveCanvas(spec, { height = 44 } = {}) {
  const canvas = el('canvas', { class: 'snd-wave', 'aria-hidden': 'true' });
  canvas.style.height = `${height}px`;
  let res = null, progress = -1, failed = '';
  function paint() {
    const w = canvas.clientWidth, dpr = window.devicePixelRatio || 1;
    if (!w) return;
    if (canvas.width !== Math.round(w * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(height * dpr); }
    const g = canvas.getContext('2d');
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, w, height);
    const color = getComputedStyle(canvas).color;
    if (!res) { g.fillStyle = color; g.globalAlpha = 0.6; g.font = '11px system-ui, sans-serif'; g.textBaseline = 'middle'; g.fillText(failed || 'Loading the waveform…', 4, height / 2); return; }
    const mid = height / 2, cols = Math.floor(w / 2);
    for (let i = 0; i < cols; i++) {
      const p = peakBetween(res, (i / cols) * res.seconds, ((i + 1) / cols) * res.seconds), h = Math.max(1.5, p * (height - 4));
      g.globalAlpha = progress >= 0 && i / cols <= progress ? 1 : 0.5;
      g.fillStyle = color;
      g.fillRect(i * 2, mid - h / 2, 1.4, h);
    }
    g.globalAlpha = 1;
  }
  decode(spec.blob, spec.ext).then((r) => { res = r; paint(); }, (e) => { failed = e.message; paint(); });
  new ResizeObserver(() => paint()).observe(canvas);
  return { node: canvas, setProgress(f) { progress = f; paint(); }, get seconds() { return res?.seconds || 0; } };
}

// ---- A/B: two takes in step, switched while they play -----------------------------------------------------------------------------
// a, b: {blob, ext, label}. Both run together from the same place; A / B chooses which one is heard, so the same moment of two
// takes can be compared. Dragging the bar moves both.
export function abPlayer({ a, b, first = 'b' }) {
  const id = `ab:${a.blob}:${b.blob}`;
  const S = { which: first, playing: false, pos: 0, t0: 0, srcs: {}, raf: 0, res: null, busy: false };
  const play = el('button', { type: 'button', class: 'snd-play', 'aria-label': 'Play both takes' });
  const seek = el('input', { type: 'range', min: 0, max: 1000, value: 0, class: 'snd-seek', 'aria-label': 'Position in the takes' });
  const time = el('span', { class: 'snd-time muted' }, '0:00.0');
  const pick = { a: el('button', { type: 'button', class: 'sm', title: `Hear ${a.label}`, onclick: () => choose('a') }, `A · ${a.label}`),
    b: el('button', { type: 'button', class: 'sm', title: `Hear ${b.label}`, onclick: () => choose('b') }, `B · ${b.label}`) };
  const node = el('div', { class: 'snd-ab' }, play, el('div', { class: 'p-segbtn', role: 'group', 'aria-label': 'Which take you hear' }, pick.a, pick.b), seek, time);
  const duration = () => Math.max(S.res?.a.seconds || 0, S.res?.b.seconds || 0);
  const position = () => (S.playing ? Math.min(duration(), S.pos + Math.max(0, audioContext().currentTime - S.t0)) : S.pos);
  function paint() {
    play.replaceChildren(icon(S.playing ? 'stop' : 'play', 14));
    play.classList.toggle('on', S.playing);
    for (const k of ['a', 'b']) { pick[k].classList.toggle('on', S.which === k); pick[k].setAttribute('aria-pressed', String(S.which === k)); }
    const d = duration(), p = position();
    if (document.activeElement !== seek) seek.value = d ? Math.round((p / d) * 1000) : 0;
    time.textContent = `${clock(p)} / ${clock(d)}`;
  }
  function tick() { paint(); S.raf = S.playing ? requestAnimationFrame(tick) : 0; }
  function levels() {
    const t = audioContext().currentTime;
    for (const k of ['a', 'b']) if (S.srcs[k]) { S.srcs[k].gain.gain.cancelScheduledValues(t); S.srcs[k].gain.gain.setTargetAtTime(S.which === k ? 1 : 0, t, 0.01); }
  }
  function halt() {
    for (const k of Object.keys(S.srcs)) { S.srcs[k].src.onended = null; try { S.srcs[k].src.stop(); } catch { /* over */ } }
    S.srcs = {};
    if (S.playing) S.pos = position();
    S.playing = false;
  }
  async function start(from) {
    const ctxA = await resumeAudio();
    if (!ctxA) throw new Error('This browser cannot play sound.');
    S.res ||= { a: await decode(a.blob, a.ext), b: await decode(b.blob, b.ext) };
    claim(id, () => { halt(); paint(); });
    S.pos = Math.min(from, Math.max(0, duration() - 0.01));
    S.t0 = ctxA.currentTime + 0.02;
    for (const k of ['a', 'b']) {
      const src = ctxA.createBufferSource(), gain = ctxA.createGain();
      src.buffer = S.res[k].buffer;
      gain.gain.value = S.which === k ? 1 : 0;
      src.connect(gain).connect(ctxA.destination);
      if (S.pos < S.res[k].seconds) src.start(S.t0, S.pos);
      src.onended = () => { if (S.playing && position() >= duration() - 0.05) { halt(); S.pos = 0; release(id); paint(); } };
      S.srcs[k] = { src, gain };
    }
    S.playing = true;
    tick();
  }
  async function toggle() {
    if (S.busy) return;
    if (S.playing) { stopPreview(); return; }
    S.busy = true;
    try { await start(S.pos >= duration() - 0.05 ? 0 : S.pos); } catch (e) { toast(e.message || String(e), 'error'); } finally { S.busy = false; paint(); }
  }
  function choose(k) { S.which = k; if (S.playing) levels(); paint(); }
  play.addEventListener('click', toggle);
  seek.addEventListener('input', async () => {
    const d = duration() || (S.res ? 0 : Math.max(a.seconds || 0, b.seconds || 0));
    const to = (seek.value / 1000) * d;
    if (S.playing) { halt(); try { await start(to); } catch (e) { toast(e.message, 'error'); } } else S.pos = to;
    paint();
  });
  // Load both takes now so the first press starts at once.
  Promise.all([decode(a.blob, a.ext), decode(b.blob, b.ext)]).then(([x, y]) => { S.res ||= { a: x, b: y }; paint(); }, () => {});
  paint();
  return { node, choose, toggle, flip: () => choose(S.which === 'a' ? 'b' : 'a'), get which() { return S.which; }, destroy: () => { if (S.playing) stopPreview(); } };
}

// ---- the audio view of a shot -----------------------------------------------------------------------------------------------------
// The open shot's view is kept up to date by app.js (ctx.state.audio); another shot's (a take in Review) is fetched and kept for a moment.
const views = new Map();
export async function audioViewOf(ctx, shotId, { fresh = false } = {}) {
  if (shotId === ctx.state.shot?.id && ctx.state.audio?.shot_id === shotId && !fresh) return ctx.state.audio;
  const hit = views.get(shotId);
  if (hit && !fresh && Date.now() - hit.at < 5000) return hit.view;
  const view = await api.get(`/api/shots/${shotId}/audio`);
  views.set(shotId, { at: Date.now(), view });
  return view;
}
export const forgetViews = () => views.clear();
