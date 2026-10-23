// Sequence review: what decides things, with no DOM (docs/design.md "Sequence review"). The studio does the measuring
// (GET /api/shots/{id}/sequence: the drawings a cel layer shows over a run of frames, judged from their pixels against the rig,
// with flags in plain words); this file picks the run to look at, says where each flag is, builds the picture addresses (one
// frame, with the guide over it, or with a candidate drawing in place of the one shown), and turns a flag into the two things the
// person can do with it: a note on those frames, or a redraw with its note. sequence.js draws it; tests/test_sequence_ui.py runs
// this file under node.

export const SEVERITY_ORDER = ['high', 'medium', 'low'];
export const SEVERITY_WORD = { high: 'Needs a look', medium: 'Worth a look', low: 'Small' };
export const KIND_LABEL = { silhouette: 'Pop', palette: 'Colour flicker', contact: 'Foot slip', scale: 'Size drift', design: 'Off-model colours', pose: 'Pose off the guide', hold: 'Held while the pose moves on', missing: 'No drawing' };
export const KIND_HINT = {
  silhouette: 'The figure jumps, or changes size or shape, between two drawings by more than its guide (the mannequin) does.',
  palette: 'The colours of the figure change from one drawing to the next: a jacket that turns blue and back.',
  contact: 'A foot the guide keeps planted on the floor slides in the drawings.',
  scale: 'The figure is drawn bigger or smaller than its guide, or grows or shrinks over the run.',
  design: 'A colour the approved front sheet does not have, or a main colour of the sheet that is gone.',
  pose: 'The drawing’s outline follows its guide (the mannequin) much less than the drawings around it follow theirs: a limb where the guide does not have it.',
  hold: 'A drawing is held over frames while the guide (the mannequin) moves on from the pose it was made for: the figure slides, then jumps to the next drawing.',
  missing: 'The layer shows no drawing at these frames.',
};
export const SPEEDS = [[0.25, '¼×'], [0.5, '½×'], [1, '1×']];
export const MAX_VIEW_FRAMES = 96;   // frames the view reviews at once (the studio takes 240, the person's eye far fewer)
export const NEAR = 8;               // frames either side of the playhead when nothing is selected

const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
export const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
export const framesWord = (a, b) => (a === b ? `frame ${a}` : `frames ${a}–${b}`);

// The run to open on. A selected range of two or more frames is it (cut to MAX_VIEW_FRAMES around its primary frame, with a
// notice); otherwise the frames around `frame`. Always inside the shot.
export function openingRange({ range, frame = 0, duration, near = NEAR }) {
  const last = Math.max(0, duration - 1);
  let start, end, notice = '';
  if (range && range.end > range.start) {
    start = clamp(range.start, 0, last); end = clamp(range.end, 0, last);
    if (end - start + 1 > MAX_VIEW_FRAMES) {
      const p = clamp(range.primary ?? Math.round((start + end) / 2), start, end);
      start = clamp(p - Math.floor(MAX_VIEW_FRAMES / 2), start, end - MAX_VIEW_FRAMES + 1); end = start + MAX_VIEW_FRAMES - 1;
      notice = `The selection is longer than ${MAX_VIEW_FRAMES} frames: this is ${framesWord(start, end)}, around its primary frame.`;
    }
  } else {
    const f = clamp(range ? range.start : frame, 0, last);
    start = Math.max(0, f - near); end = Math.min(last, f + near);
  }
  return { start, end, notice };
}

// A run asked for by hand (the two number boxes): inside the shot, in order, no longer than the view takes.
export function clampRange(start, end, duration) {
  const last = Math.max(0, duration - 1);
  let a = clamp(Math.round(Number(start) || 0), 0, last), b = clamp(Math.round(Number(end) || 0), 0, last);
  if (b < a) [a, b] = [b, a];
  if (b - a + 1 > MAX_VIEW_FRAMES) b = a + MAX_VIEW_FRAMES - 1;
  return { start: a, end: b };
}

// Playback ----------------------------------------------------------------------------------------------------------------
export const frameDelay = (fps, speed) => 1000 / ((fps || 24) * (speed || 1));
// The frame after `cur` in a run: the next, the first again when looping, or stay (stop) at the last.
export function nextFrame(cur, start, end, loop) {
  if (cur < start || cur >= end) return loop || cur < start ? { f: start, stop: false } : { f: end, stop: true };
  return { f: cur + 1, stop: false };
}
export function stepFrame(cur, start, end, dir) { return clamp(cur + dir, start, end); }

// Flags --------------------------------------------------------------------------------------------------------------------
export const severityRank = (s) => SEVERITY_ORDER.indexOf(s);
export function worstSeverity(flags) {
  let best = null;
  for (const f of flags || []) if (best === null || severityRank(f.severity) < severityRank(best)) best = f.severity;
  return best;
}
export const sortFlags = (flags) => [...(flags || [])].sort((a, b) => a.frame - b.frame || severityRank(a.severity) - severityRank(b.severity));
// {frame: [flags]} for every frame a flag's [first, last] covers.
export function flagsByFrame(flags) {
  const out = new Map();
  for (const fl of flags || []) for (let f = fl.frames[0]; f <= fl.frames[1]; f++) { if (!out.has(f)) out.set(f, []); out.get(f).push(fl); }
  return out;
}
// The first flag (worst first) that covers a frame, or null.
export function flagAt(flags, f) {
  const here = (flags || []).filter((x) => f >= x.frames[0] && f <= x.frames[1]);
  return here.sort((a, b) => severityRank(a.severity) - severityRank(b.severity))[0] || null;
}
// One line for the head of the view.
export function headline(result) {
  if (!result) return '';
  const c = result.counts || {};
  const n = (result.flags || []).length;
  const under = (result.candidates || []).length ? `${plural(result.candidates.length, 'drawing')} waiting for review shown in place, as if approved. ` : '';
  const skipped = notChecked(result.unchecked);
  if (!n) {
    return skipped ? `${under}Nothing flagged in ${framesWord(result.start, result.end)}, though not everything could be checked: ${skipped}. Look at it anyway.`
      : `${under}Nothing flagged in ${framesWord(result.start, result.end)}. The numbers found nothing wrong: look at it anyway.`;
  }
  return `${under}${plural(n, 'flag')} in ${framesWord(result.start, result.end)}: ${SEVERITY_ORDER.filter((s) => c[s]).map((s) => `${c[s]} ${s}`).join(', ')}.${skipped ? ` Not checked, and why: ${skipped}.` : ''}`;
}
// What the studio could not check, in a sentence ('' when it checked everything): each check once, with the first reason it was not.
export function notChecked(unchecked) {
  const seen = new Map();
  for (const u of unchecked || []) if (!seen.has(u.check)) seen.set(u.check, u.reason);
  const names = { pop: 'pops', size: 'size', pose: 'pose', feet: 'feet' };
  return [...seen].map(([c, why]) => `${names[c] || c}: ${why}`).join('; ');
}

// Pictures -----------------------------------------------------------------------------------------------------------------
const qs = (o) => Object.entries(o).filter(([, v]) => v !== undefined && v !== null && v !== '').map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join('&');
// One frame of the review, as the contact sheet draws it. window: [x, y, w, h] frame pixels (the review's `window`). use + at: the
// picture of a candidate to show in place of the drawing at frame `at`. candidates: the job ids of drawings waiting for review that
// stand in their frames as if approved (the same word on all three addresses, so they agree).
export function frameUrl(shotId, layerId, f, { width = 560, window, overlay = false, plain = false, use, at, candidates } = {}) {
  return `/api/shots/${shotId}/sequence/frame.png?${qs({ layer: layerId, f, w: width, win: window ? window.join(',') : '', overlay: overlay ? 1 : '', backdrop: plain ? 'plain' : '', use, at, candidates })}`;
}
export function sheetUrl(shotId, layerId, start, end, { overlay = false, plain = false, width = 1280, candidates } = {}) {
  return `/api/shots/${shotId}/sequence.png?${qs({ layer: layerId, start, end, w: width, overlay: overlay ? 1 : '', backdrop: plain ? 'plain' : '', candidates })}`;
}
export function reviewUrl(shotId, layerId, start, end, candidates) { return `/api/shots/${shotId}/sequence?${qs({ layer: layerId, start, end, candidates })}`; }

// Drawings and their candidates -------------------------------------------------------------------------------------------
export function layerOf(result, layerId) { return (result?.layers || []).find((l) => l.id === layerId) || null; }
// The drawing a frame shows: {d: its own frame, info: {id, blob, job_id, placement, candidates}} or null.
export function drawingAt(result, layerId, f) {
  const layer = layerOf(result, layerId);
  const row = layer?.rows.find((r) => r.f === f);
  if (!row || row.shown == null) return null;
  return { d: row.shown, held: row.held, cycle: row.cycle, info: layer.drawings[row.shown] || null };
}
// What a drawing can be compared with: itself first, then what the studio found (earlier approved versions, redraws waiting).
export function candidatesOf(result, layerId, d) {
  const info = layerOf(result, layerId)?.drawings[d];
  if (!info) return [];
  return [{ key: 'current', kind: 'current', label: info.candidate ? 'Waiting for review' : 'Approved now', blob: info.blob, job_id: info.job_id },
    ...info.candidates.map((c, i) => ({ key: `c${i}`, ...c }))];
}
// The picture address parts for a frame while some drawings are being compared: choice {drawing frame: candidate blob}.
export function swapFor(result, layerId, f, choice) {
  const d = drawingAt(result, layerId, f);
  if (!d || !choice || !choice[d.d] || choice[d.d] === d.info?.blob) return {};
  return { use: choice[d.d], at: d.d };
}

// What the person can do with a flag -------------------------------------------------------------------------------------
// The words on the button: redraw the drawing, or draw a new one there.
export function redrawLabel(flag) {
  const a = flag.action;
  if (a.do === 'inbetween' && a.between) return `Plan in-betweens between ${a.between[0]} and ${a.between[1]}`;
  if (a.do === 'redraw' && a.under_review && a.job_id) return `Reject it, redraw frame ${a.frame} with this note`;
  return a.do === 'draw' ? `Draw a key at frame ${a.frame} with this note` : `Redraw frame ${a.frame} with this note`;
}
// The request that carries it out: a redraw goes through the job that made the drawing (so the studio keeps its place and its
// attachments), a drawing made without a job (an import) or a new one asks for a key drawing with the note as direction.
export function redrawRequest(shotId, flag, note) {
  const a = flag.action;
  if (a.do === 'inbetween' && a.between) return { path: `/api/shots/${shotId}/layers/${a.layer_id || flag.layer_id}/inbetweens`, body: { start: a.between[0], end: a.between[1], direction: note } };
  if (a.do === 'redraw' && a.under_review && a.job_id) return { path: `/api/jobs/${a.job_id}/reject`, body: { note, regenerate: true } };   // it is still in review: reject it
  if (a.do === 'redraw' && a.job_id) return { path: `/api/jobs/${a.job_id}/redraw`, body: { note } };
  return { path: `/api/shots/${shotId}/layers/${a.layer_id || flag.layer_id}/key-drawing`, body: { f: a.frame, direction: note } };
}
// The note on a flag's frames, for the existing range-note dialog (timeline-note.js): the range with its primary frame, the
// words the flag says, and what the director is asked to do about it (a pop is conformed to its neighbours, a missing drawing is
// added, the rest are replaced).
export function noteOf(flag, duration) {
  const last = Math.max(0, duration - 1);
  const start = clamp(flag.frames[0], 0, last), end = clamp(flag.frames[1], 0, last);
  const intent = flag.action.do === 'draw' || flag.action.do === 'inbetween' ? 'add' : flag.kind === 'silhouette' ? 'conform' : 'replace';
  return { range: { start, end, primary: clamp(flag.frame, start, end), layerId: flag.layer_id }, text: flag.text, intent };
}
