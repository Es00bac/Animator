// A range of frames on the timeline, with a primary frame. Shift-drag across the ruler or a layer row selects it (a shift-click
// moves the nearer end of the range that is already there, or reaches from the playhead). The playhead inside the range is its
// primary frame: the one the range is mainly about. It is drawn as a band, and a floating action turns it into a note for the
// director. Notes on ranges are drawn as bands on the ruler too, with a pin on their primary frame.
import { NOTE_Y, RULER_H } from './timeline-model.js';
import { icon } from './timeline-icons.js';
import { list as outdatedList } from './outdated.js';
import { el } from './ui.js';
import { rr, star } from './timeline-shapes.js';

const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
export const rangeText = (a, b) => (a === b ? `frame ${a}` : `frames ${a}–${b}`);

// The selection itself: S.range = {start, end, primary, layerId} (also ctx.state.range, with a 'range' event on every change).
// The primary frame is the playhead while it is inside the range; a range made away from the playhead starts with its middle
// frame as the primary (the usual case: one bad frame between two good ones) and the playhead moves there.
export function createRange(ctx, S, redraw) {
  const geo = S.geo;
  let drag = null;
  const publish = () => { ctx.state.range = S.range; ctx.emit('range', S.range); redraw(); };

  // keep: a primary frame to hold on to when it still lies inside the new range (extending a range keeps the one chosen).
  function set(a, b, layerId, keep) {
    const start = clamp(Math.min(a, b), 0, geo.duration - 1), end = clamp(Math.max(a, b), 0, geo.duration - 1);
    const f = ctx.state.frame;
    const primary = f >= start && f <= end ? f : keep != null && keep >= start && keep <= end ? keep : Math.round((start + end) / 2);
    S.range = { start, end, primary, layerId: layerId ?? null };
    publish();
  }

  return {
    dragging: () => !!drag,
    clear() { if (S.range) { S.range = null; publish(); } },
    // Shift + pointer down on frame f of a layer row (layerId) or of the ruler (null).
    down(f, layerId) { drag = { f0: f, layerId, old: S.range, moved: false }; },
    move(f) {
      if (!drag || (!drag.moved && f === drag.f0)) return;
      drag.moved = true;
      set(drag.f0, f, drag.layerId);
    },
    up() {
      if (!drag) return;
      const { f0, old, moved, layerId } = drag;
      drag = null;
      if (!moved) {   // a shift-click: move the nearer end of the range to this frame, or reach from the playhead
        if (old) {
          let a = old.start, b = old.end;
          if (f0 < a) a = f0; else if (f0 > b) b = f0; else if (f0 - a <= b - f0) a = f0; else b = f0;
          set(a, b, old.layerId, old.primary);
        } else set(ctx.state.frame, f0, layerId);
      }
      const r = S.range;   // the stage shows the primary frame
      if (r && (ctx.state.frame < r.start || ctx.state.frame > r.end)) ctx.setFrame(r.primary);
    },
    // The playhead moved: inside the range it is the primary frame; outside, the primary stays.
    follow(f) {
      const r = S.range;
      if (r && f >= r.start && f <= r.end && f !== r.primary) { r.primary = f; publish(); }
    },
    // The shot changed under it: keep what still fits.
    fit() {
      const r = S.range;
      if (!r) return;
      if (r.start >= geo.duration) { S.range = null; publish(); return; }
      if (r.end >= geo.duration) { r.end = geo.duration - 1; r.primary = clamp(r.primary, r.start, r.end); publish(); }
    },
  };
}

// The floating action over the timeline: "Note on frames A–B" and a way to let go of the selection.
export function createRangeAction(ctx, S, side, onNote, onClear, onRedraw, onReview) {
  const label = el('span', {});
  const primary = el('span', { class: 'tl-range-p' });
  const note = el('button', { type: 'button', class: 'primary sm tl-range-note', title: 'Write a note about these frames for the director', onclick: () => onNote(), onmousedown: (e) => e.preventDefault() }, icon('note', 14), label);
  const review = el('button', { type: 'button', class: 'sm tl-range-review', title: 'Play these frames together and see what the numbers find in the drawings: pops, colour changes, sliding feet, size drift', onclick: () => onReview?.(), onmousedown: (e) => e.preventDefault() }, icon('eye', 14), el('span', {}, 'Review'));
  const redoLabel = el('span', {});
  const redo = el('button', { type: 'button', class: 'sm tl-range-redo', hidden: true, onclick: () => onRedraw?.(), onmousedown: (e) => e.preventDefault() }, icon('redo', 14), redoLabel);
  const clear = el('button', { type: 'button', class: 'ghost sm tl-range-x', title: 'Clear the selected frames (Esc)', 'aria-label': 'Clear the selected frames', onclick: () => onClear(), onmousedown: (e) => e.preventDefault() }, '×');
  const box = el('div', { class: 'tl-range', role: 'group', 'aria-label': 'Selected frames', hidden: true }, note, review, redo, primary, clear);
  return {
    node: box,
    update() {
      const r = S.range;
      box.hidden = !r || !ctx.state.shot;
      if (box.hidden) return;
      label.textContent = `Note on ${rangeText(r.start, r.end)}`;
      primary.textContent = r.end > r.start ? `primary f${r.primary}` : '';
      primary.title = 'The frame the note is mainly about: the playhead while it is inside the selection (move the playhead to change it)';
      // The drawings in the selection that are out of date (the layer the range was made on, or every layer when it was made on the ruler).
      const n = onRedraw ? outdatedList(ctx.state.frames, { layerId: r.layerId, start: r.start, end: r.end }).filter((d) => !d.redrawing).length : 0;
      redo.hidden = !n;
      redoLabel.textContent = `Redraw outdated (${n})`;
      redo.title = `Ask for a new attempt of the ${n} outdated drawing${n === 1 ? '' : 's'} among the selected frames: made from something (the pose, the camera, a neighbouring key, the model sheet) that has changed since`;
      const x = clamp(S.geo.x(r.start), 6, Math.max(6, S.geo.viewW - box.offsetWidth - 6));
      box.style.left = `${side.offsetWidth + x}px`;
    },
  };
}

// Drawing ----------------------------------------------------------------------------------------------------------------
// The selected range through every row: a band, its two edges, a stronger column on the primary frame.
export function drawRangeRows(g, S, T) {
  const r = S.range;
  if (!r) return;
  const { geo, M } = S;
  const x0 = geo.x(r.start), x1 = geo.x(r.end + 1), H = geo.viewH;
  g.fillStyle = T.range;
  g.globalAlpha = 0.1; g.fillRect(x0, RULER_H, x1 - x0, H);
  const row = r.layerId && M.rows.find((w) => w.id === r.layerId);   // the row the range was made on is marked more strongly
  if (row) {
    const y = RULER_H + row.y - geo.scrollY;
    g.globalAlpha = 0.12; g.fillRect(x0, y, x1 - x0, row.h);
    g.globalAlpha = 0.9; g.strokeStyle = T.range; g.lineWidth = 1.2; g.strokeRect(x0 + 0.6, y + 0.6, x1 - x0 - 1.2, row.h - 1.2);
  }
  g.globalAlpha = 0.9; g.fillRect(x0 - 0.75, RULER_H, 1.5, H); g.fillRect(x1 - 0.75, RULER_H, 1.5, H);
  const px = geo.x(r.primary);
  g.globalAlpha = 0.24; g.fillRect(px, RULER_H, geo.ppf, H);
  g.globalAlpha = 0.95; g.fillRect(px - 0.5, RULER_H, 1.5, H); g.fillRect(px + geo.ppf - 1, RULER_H, 1.5, H);
  g.globalAlpha = 1;
}

// On the ruler: the band, with caps at both ends and a tab with a star on the primary frame (a note's pin on the same frame
// is drawn over the tab, so both stay visible).
export function drawRangeRuler(g, S, T) {
  const r = S.range;
  if (!r) return;
  const { geo } = S;
  const x0 = geo.x(r.start), x1 = geo.x(r.end + 1);
  g.fillStyle = T.range;
  g.globalAlpha = 0.16; g.fillRect(x0, 0, x1 - x0, RULER_H - 1);
  g.globalAlpha = 0.95; g.fillRect(x0 - 1, 20, 2.5, RULER_H - 21); g.fillRect(x1 - 1.5, 20, 2.5, RULER_H - 21); g.fillRect(x0, RULER_H - 4, x1 - x0, 3);
  g.globalAlpha = 1;
  const px = geo.cx(r.primary), w = Math.min(15, Math.max(8, geo.ppf));
  rr(g, px - w / 2, 31, w, RULER_H - 33, 3); g.fillStyle = T.range; g.fill();
  star(g, px, NOTE_Y - 0.5, Math.min(5.2, w / 2 - 1)); g.fillStyle = '#fff'; g.fill();
}

const noteSpan = (n, geo) => {
  const a = n.frame, b = Math.min(geo.duration - 1, n.frame_end ?? a);
  return { a, b, p: clamp(n.primary ?? a, a, Math.max(a, b)), span: b > a };
};

// The selected note's frames through every row, so a click in the Notes tab shows what it is about.
export function drawNoteSpan(g, S, T) {
  const { geo } = S;
  const n = S.selectedNote && S.notes.find((x) => x.id === S.selectedNote);
  if (!n || n.frame == null || n.frame >= geo.duration) return;
  const { a, b, p, span } = noteSpan(n, geo);
  g.fillStyle = T.note[n.verdict] || T.muted;
  if (span) { g.globalAlpha = 0.09; g.fillRect(geo.x(a), RULER_H, (b - a + 1) * geo.ppf, geo.viewH); }
  g.globalAlpha = 0.16; g.fillRect(geo.x(p), RULER_H, geo.ppf, geo.viewH);
  g.globalAlpha = 1;
}

// Notes on the ruler: a pin on the frame of a single-frame note; for a note on a range, a band over its frames with the pin on
// its primary frame. Resolved notes are hollow and fainter.
export function drawNotes(g, S, T) {
  const { geo } = S;
  S.noteHits = [];
  const list = S.notes.filter((n) => n.frame != null && n.frame >= 0 && n.frame < geo.duration);
  const color = (n) => T.note[n.verdict] || T.muted;
  for (const n of list) {   // bands first, so no band covers a pin
    const { a, b, span } = noteSpan(n, geo);
    if (!span) continue;
    const done = n.status === 'resolved', x0 = geo.x(a) + 1, w = geo.x(b + 1) - 1 - x0;
    g.globalAlpha = done ? 0.12 : 0.26; g.fillStyle = color(n); rr(g, x0, NOTE_Y - 5.5, w, 11, 4); g.fill();
    g.globalAlpha = done ? 0.45 : 0.85; g.strokeStyle = color(n); g.lineWidth = 1; rr(g, x0 + 0.5, NOTE_Y - 5, w - 1, 10, 4); g.stroke();
    g.globalAlpha = 1;
  }
  const stack = new Map();
  for (const n of list) {
    const { a, b, p, span } = noteSpan(n, geo);
    const k = stack.get(p) || 0;
    stack.set(p, k + 1);
    const x = geo.cx(p) + k * 6;
    g.beginPath(); g.arc(x, NOTE_Y, 5, 0, 6.2832);
    if (n.status === 'resolved') { g.fillStyle = T.panel2; g.fill(); g.strokeStyle = color(n); g.lineWidth = 1.5; g.stroke(); }
    else { g.fillStyle = color(n); g.fill(); g.strokeStyle = T.panel; g.lineWidth = 1.5; g.stroke(); }
    if (S.selectedNote === n.id) { g.beginPath(); g.arc(x, NOTE_Y, 8, 0, 6.2832); g.strokeStyle = T.text; g.lineWidth = 1.5; g.stroke(); }
    S.noteHits.push({ id: n.id, x, y: NOTE_Y, x0: span ? geo.x(a) : x - 5, x1: span ? geo.x(b + 1) : x + 5 });
  }
}
