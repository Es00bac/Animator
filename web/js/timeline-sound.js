// The sound lanes of the timeline: dialogue, effects, and music with ambience. Each cue is a block at its start frame as long as
// its sound (or its length, or a guess until it has a take); the approved take's waveform is drawn in it, and its state (no take
// yet, being recorded, ready to review, approved, out of date) shows in its outline and a dot. The model, the painting, the hit
// test and the words live here; timeline.js wires the pointer (drag to move, drag the right end of an effect or a piece of music
// to change its length, double-click to edit).
import { icon } from './timeline-icons.js';
import { el } from './ui.js';
import { decodedNow } from './sound.js';
import { KIND_NAME, LANES, STATE_NAME, cueState, endFrame, pack, peakBetween, secondsText, statusWords } from './sound-math.js';
import { rr } from './timeline-shapes.js';

export const BLOCK_H = 22, SUB_H = 28, ROW_PAD = 5, EMPTY_H = 28, GRAB = 7;
export const resizable = (cue) => cue.kind !== 'dialog';   // a spoken line is as long as it is said; the others are asked for a length
const rowHeight = (subs) => (subs ? ROW_PAD * 2 + BLOCK_H + (subs - 1) * SUB_H : EMPTY_H);

// Three rows, one per lane, whatever the shot holds: [{id, type: 'sound', lane, cues: [{cue, a, b, sub, st}], h}].
export function soundRows(state) {
  const shot = state.shot, fps = shot.fps || 24;
  const view = state.audio && state.audio.shot_id === shot.id ? state.audio : null;
  return LANES.map((lane) => {
    const cues = (view?.cues || []).filter((c) => lane.kinds.includes(c.kind)).map((cue) => ({ cue, a: cue.start, b: endFrame(cue, fps), sub: 0, st: cueState(cue) }));
    const subs = cues.length ? pack(cues) : 0;
    return { id: `snd-${lane.id}`, type: 'sound', lane, cues, subs, h: rowHeight(subs) };
  });
}

// The placed block under the pointer: {cue, placed, zone: 'body' | 'end'} or null. x, ry: the pointer in the canvas and in the row.
export function soundHit(row, geo, x, ry) {
  for (let i = row.cues.length - 1; i >= 0; i--) {
    const c = row.cues[i], x0 = geo.x(c.a), x1 = geo.x(c.b), top = ROW_PAD + c.sub * SUB_H;
    if (x < x0 - 1 || x > Math.max(x1, x0 + 6) + 1 || ry < top - 2 || ry > top + BLOCK_H + 2) continue;
    return { cue: c.cue, placed: c, zone: resizable(c.cue) && x >= Math.max(x1, x0 + 6) - GRAB ? 'end' : 'body' };
  }
  return null;
}

// ---- painting ---------------------------------------------------------------------------------------------------------------------
const pulse = (t) => 0.5 + 0.5 * Math.sin(t / 220);

export function drawSoundRow(g, S, T, row, y, t) {
  const { geo } = S;
  if (!row.cues.length) {
    g.font = `11px ${T.font}`; g.fillStyle = T.faint; g.textBaseline = 'middle'; g.textAlign = 'left';
    g.fillText(row.lane.empty, Math.max(8, geo.x(0) + 8), y + row.h / 2 + 0.5);
    return;
  }
  for (const c of row.cues) drawCue(g, S, T, c, y, t);
}

function drawCue(g, S, T, c, y, t) {
  const { geo } = S, cue = c.cue, st = c.st;
  const d = S.drag && S.drag.id === cue.id ? S.drag : null;
  const x0 = geo.x(d ? d.start : c.a), x1 = geo.x(d ? d.end : c.b), w = Math.max(x1 - x0, 6);
  if (x0 > geo.viewW || x0 + w < 0) return;
  const by = y + ROW_PAD + c.sub * SUB_H, col = T.snd[cue.kind] || T.accent;
  const selected = S.selectedCue === cue.id, hovered = S.hover?.cue === cue.id;
  const ghost = st.busy ? 0.6 + 0.4 * pulse(t) : 1;
  // The body and the outline say where the cue stands.
  g.globalAlpha = (st.state === 'none' ? 0.1 : st.state === 'approved' ? 0.24 : 0.17) * ghost + (hovered ? 0.07 : 0);
  g.fillStyle = col; rr(g, x0, by, w, BLOCK_H, 4); g.fill();
  g.globalAlpha = 1;
  const edge = { none: T.faint, queued: T.st.queued, review: T.st.review, approved: col, stale: T.st.stale }[st.state];
  g.strokeStyle = edge; g.lineWidth = st.state === 'review' || st.state === 'stale' ? 1.8 : 1.2;
  g.globalAlpha = st.state === 'none' || st.state === 'queued' ? 0.9 * ghost : 0.95;
  if (st.state === 'none' || st.state === 'queued') g.setLineDash([4, 3]);
  rr(g, x0 + 0.5, by + 0.5, w - 1, BLOCK_H - 1, 4); g.stroke(); g.setLineDash([]); g.globalAlpha = 1;
  g.save();
  rr(g, x0, by, w, BLOCK_H, 4); g.clip();
  if (st.state === 'stale') { g.globalAlpha = 0.5; g.fillStyle = stripes(g, T); g.fillRect(x0, by, w, BLOCK_H); g.globalAlpha = 1; }
  if ((st.state === 'approved' || st.state === 'stale') && w > 14) wave(g, S, cue, col, x0, w, by);
  // The name of the sound, with a halo so it reads over the waveform.
  if (w > 46) {
    const label = cue.label || KIND_NAME[cue.kind], tx = x0 + 17, ty = by + BLOCK_H / 2 + 0.5;
    g.font = `600 11px ${T.font}`; g.textBaseline = 'middle'; g.textAlign = 'left'; g.lineJoin = 'round';
    g.lineWidth = 3.5; g.strokeStyle = T.row; g.globalAlpha = 0.85; g.strokeText(label, tx, ty);
    g.globalAlpha = 1; g.fillStyle = T.text; g.fillText(label, tx, ty);
  }
  g.restore();
  // The state dot (a red ring when the line cannot be recorded or the last take failed), and a mark for a newer take waiting.
  const dot = { none: T.faint, queued: st.busy ? T.st.running : T.st.queued, review: T.st.review, approved: T.st.approved, stale: T.st.stale }[st.state];
  g.beginPath(); g.arc(x0 + 8, by + BLOCK_H / 2, 3.6, 0, 6.2832);
  if (st.novoice || st.problem) { g.strokeStyle = T.st.failed; g.lineWidth = 1.8; g.stroke(); } else if (st.state === 'none') { g.strokeStyle = T.faint; g.lineWidth = 1.4; g.stroke(); } else { g.fillStyle = dot; g.fill(); }
  if (st.pending) { g.beginPath(); g.arc(x0 + w - 6, by + 5, 3, 0, 6.2832); g.fillStyle = T.st.review; g.fill(); g.strokeStyle = T.panel; g.lineWidth = 1; g.stroke(); }
  if (resizable(cue) && w > 20) {   // the grip at the right end: drag it to change how long the sound is asked to be
    g.globalAlpha = selected || hovered ? 0.95 : 0.5; g.fillStyle = col; rr(g, x0 + w - 5, by + 5, 3, BLOCK_H - 10, 1.5); g.fill(); g.globalAlpha = 1;
  }
  if (selected) { g.strokeStyle = T.accent; g.lineWidth = 2; rr(g, x0 - 1, by - 1, w + 2, BLOCK_H + 2, 5); g.stroke(); }
}

// The approved take's waveform inside its block: the loudest sample of every two pixels (a looped sound repeats its take).
function wave(g, S, cue, col, x0, w, by) {
  const wf = decodedNow(cue.take.blob, cue.take.ext);
  if (!wf) return;
  const { geo } = S, pps = geo.ppf * S.fps, mid = by + BLOCK_H / 2;
  g.fillStyle = col; g.globalAlpha = 0.75;
  const a = Math.max(0, Math.floor(x0)), b = Math.min(geo.viewW, Math.ceil(x0 + w));
  for (let px = a - (a % 2); px < b; px += 2) {
    let t0 = (px - x0) / pps;
    const span = 2 / pps;
    if (cue.loop) t0 %= wf.seconds; else if (t0 >= wf.seconds) break;
    const p = peakBetween(wf, Math.max(0, t0), Math.min(wf.seconds, t0 + span));
    const h = Math.max(1.2, p * (BLOCK_H - 6));
    g.fillRect(px, mid - h / 2, 1.4, h);
  }
  g.globalAlpha = 1;
}

// Diagonal stripes for an out-of-date cue (one tile per theme color).
function stripes(g, T) {
  if (T.snd.hatch?.color === T.st.stale) return T.snd.hatch.pattern;
  const n = 6, tile = document.createElement('canvas');
  tile.width = tile.height = n;
  const k = tile.getContext('2d');
  k.strokeStyle = T.st.stale; k.lineWidth = 1.5;
  k.beginPath();
  for (const o of [-n, 0, n]) { k.moveTo(o, n); k.lineTo(o + n, 0); }
  k.stroke();
  T.snd.hatch = { color: T.st.stale, pattern: g.createPattern(tile, 'repeat') };
  return T.snd.hatch.pattern;
}

// ---- words --------------------------------------------------------------------------------------------------------------------------
const NOUN = { dialog: 'a line of dialogue', sfx: 'an effect', music: 'a piece of music', ambience: 'an ambience' };

export function describeSound(hit, fps) {
  const { row, frame } = hit;
  const at = (f) => `frame ${f} · ${(f / fps).toFixed(2)} s`;
  if (!hit.cue) return { title: `${row.lane.title} · ${at(frame)}`, lines: [`Double-click to add ${NOUN[row.lane.add]} here`, 'Or use + Sound above the timeline'] };
  const cue = hit.cue, c = hit.placed, st = c.st;
  const lines = [];
  if (cue.kind === 'dialog') lines.push(`${cue.speaker ? `${cue.speaker} says it` : 'No speaker chosen'}${cue.voice ? ` · voice: ${cue.voice.name}` : ''}${cue.direction ? ` · ${cue.direction}` : ''}`);
  else lines.push(`${cue.text.length > 90 ? `${cue.text.slice(0, 89)}…` : cue.text}${cue.loop ? ' · repeats' : ''}`);
  lines.push(`Frames ${c.a}–${c.b} (${secondsText(c.b - c.a, fps)}) · starts at ${(c.a / fps).toFixed(2)} s`);
  lines.push(...statusWords(cue, fps));
  lines.push(`Double-click to edit · drag to move${resizable(cue) ? ' · drag its right end to change the length' : ''}`);
  return { title: `${KIND_NAME[cue.kind]} · ${STATE_NAME[st.state]}`, lines };
}

// ---- the row headers and the legend ---------------------------------------------------------------------------------------------------
// onAdd(kind): opens the editor for a new cue of that kind.
export function soundHeader(row, onAdd) {
  const n = row.cues.length, heard = row.cues.filter((c) => c.st.state === 'approved' || c.st.state === 'stale').length;
  const sub = `${n} ${n === 1 ? 'sound' : 'sounds'} · ${heard} recorded`;
  return el('div', { class: `tl-head snd${n ? '' : ' none'}`, style: { height: `${row.h}px` }, title: `${row.lane.title}: ${row.lane.empty.replace(/^No [^.]*\. /, '')}` },
    el('span', { class: 'tl-kind', style: { color: `var(--snd-${row.lane.add})` } }, icon(row.lane.add === 'dialog' ? 'sound' : 'wave', 15)),
    el('span', { class: 'tl-text' }, el('span', { class: 'tl-name' }, row.lane.title), n ? el('em', { class: 'tl-sub' }, sub) : null),
    el('button', { type: 'button', class: 'tl-cad snd-add', title: `Add ${NOUN[row.lane.add]} at the playhead`, 'aria-label': `Add ${NOUN[row.lane.add]}`, onclick: (e) => { e.stopPropagation(); onAdd(row.lane.add); } }, '+'));
}

export function soundLegend() {
  const chip = (cls, label, hint) => el('div', { class: 'tl-leg-row', title: hint }, el('i', { class: `tl-snd ${cls}` }), el('span', {}, label));
  return el('div', {},
    el('h4', {}, 'Sound'),
    el('p', { class: 'tl-leg-note' }, 'Dialogue, effects, and music with ambience sit in their own rows at the bottom. A block starts where the sound starts and is as long as it plays; once a take is approved its waveform is drawn in it.'),
    el('div', { class: 'tl-leg-grid' },
      chip('none', 'No take yet', 'Written down but not recorded: open it and make a take'), chip('queued', 'Being recorded', 'A take is waiting its turn or being made'),
      chip('review', 'Ready to review', 'A take is waiting for your approval'), chip('approved', 'Approved', 'This take plays and is mixed into exports'),
      chip('stale', 'Out of date', 'The words or the length changed after the take was made')),
    el('p', { class: 'tl-leg-note' }, 'Drag a block to move it. Drag the right end of an effect or a piece of music to change its length. Double-click to edit, or to add a sound where nothing is.'));
}
