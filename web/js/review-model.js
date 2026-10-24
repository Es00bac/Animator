// Reviewing a drawing in the shot (docs/design.md "Reviewing in the shot"): what needs no DOM.
// A candidate is a drawing waiting for review (GET /api/shots/{id}/candidates): {job_id, type, mode, drawing_id, layer_id, frame, blob,
// placement, who, base, ...}. The compositor draws it where it will sit once approved by being handed it as a drawing of its layer
// (`withCandidates`): placement, registration, exposure holds and carry are then exactly those of an approved drawing.
import { exposure } from './rig3d.js';
import { applyM, invert } from './compositor-hit.js';

const memo = new WeakMap();

// The drawings the compositor is given: the approved ones with the candidates standing in their frames.
//   show    false: the approved drawings only (the same array, so the compositor's index stays cached).
//   before  the job_id of a candidate shown "as before" (the A of A/B): the picture it would replace, or nothing where there is none.
//   moved   {job_id | drawing_id, placement}: a window being dragged, shown at once.
// A drawing the compositor is given may carry `candidate` (the job's id): its report entry then says so.
export function withCandidates(drawings, cands, { show = true, before = null, moved = null } = {}) {
  const list = drawings || [];
  if (!moved && (!show || !cands || !cands.length)) return list;
  const sig = `${show}|${before}|${moved ? `${moved.job_id || ''}/${moved.drawing_id || ''}/${(moved.placement || []).join(',')}` : ''}`;
  let byList = memo.get(list);
  if (!byList) memo.set(list, (byList = new WeakMap()));
  const hit = byList.get(cands || list);
  if (hit && hit.sig === sig) return hit.out;
  const key = (layer, frame) => `${layer}/${frame}`;
  const over = new Map();   // (layer, frame) -> the drawing standing there instead (or null: nothing)
  if (show) {
    for (const c of cands || []) {   // (frame order, so the newest of two for one frame comes last and wins)
      if (isPlate(c)) continue;   // (a plate stands on its layer: withPlates)
      if (before === c.job_id) { over.set(key(c.layer_id, c.frame), c.base?.blob ? { ...c, blob: c.base.blob, placement: c.base.placement, candidate: null, id: c.drawing_id } : null); continue; }
      over.set(key(c.layer_id, c.frame), { id: c.drawing_id, layer_id: c.layer_id, frame: c.frame, blob: c.blob, placement: c.placement, candidate: c.job_id, origin: c.origin, status: 'review',
        ...(c.face ? { face: c.face, made_for: c.made_for ?? c.frame } : {}) });   // (a mouth or eyes drawing is glued to its head drawing by what it was made for)
    }
  }
  if (moved) {   // the window being dragged: a candidate's, else an approved drawing's
    const c = moved.job_id && (cands || []).find((x) => x.job_id === moved.job_id);
    if (c) { const cur = over.get(key(c.layer_id, c.frame)); if (cur && cur.candidate === c.job_id) over.set(key(c.layer_id, c.frame), { ...cur, placement: moved.placement }); }
    else if (moved.drawing_id) {
      const d = list.find((x) => x.id === moved.drawing_id);
      if (d) over.set(key(d.layer_id, d.frame), { ...d, placement: moved.placement });
    }
  }
  const out = [];
  for (const d of list) { if (!over.has(key(d.layer_id, d.frame))) out.push(d); }
  for (const d of over.values()) if (d) out.push(d);
  byList.set(cands || list, { sig, out });
  return out;
}

// The candidates the picture shows at frame f: for each drawing layer the drawing exposed there, if it is a candidate; then each background plate
// waiting for review (its layer shows it at every frame). [{cand, layer, held}]; held: it is shown for a later frame than its own (an exposure
// hold or a cycle).
export function shownAt(shot, drawings, cands, f, show = true) {
  if (!show || !shot || !cands?.length) return [];
  const out = [], plates = [];
  for (const layer of shot.layers || []) {
    if (layer.visible === false) continue;
    const mine = cands.filter((c) => c.layer_id === layer.id);
    if (!mine.length) continue;
    if (layer.kind === 'background') { const c = mine.filter(isPlate).pop(); if (c) plates.push({ cand: c, layer, held: false }); continue; }
    if (layer.kind !== 'cel') continue;
    const frames = [...new Set([...(drawings || []).filter((d) => d.layer_id === layer.id && d.blob).map((d) => d.frame), ...mine.map((c) => c.frame)])].sort((a, b) => a - b);
    const ef = exposure(frames, f, layer.cycle);
    if (ef == null) continue;
    const c = [...mine].reverse().find((x) => x.frame === ef);   // (the newest for that frame)
    if (c) out.push({ cand: c, layer, held: ef !== f });
  }
  return [...out, ...plates];
}

// ---- Background plates waiting for review (compose.with_plates) --------------------------------------------------------------------------------
export const isPlate = (c) => c?.type === 'background';
const plateMemo = new WeakMap();
// The shot the compositor draws: each background layer with a plate waiting for review shows it (its picture, window and projection, as approving
// it would put them) and says which job it is (`candidate`). show false: the shot itself; before: the job of a plate shown "as before" (the A of
// A/B): its layer shows what it shows now. Memoized, so playback pays nothing.
export function withPlates(shot, cands, { show = true, before = null } = {}) {
  const plates = show && shot ? (cands || []).filter((c) => isPlate(c) && c.job_id !== before) : [];
  if (!plates.length) return shot;
  let byCands = plateMemo.get(shot);
  if (!byCands) plateMemo.set(shot, (byCands = new WeakMap()));
  const sig = plates.map((c) => c.job_id).join(',');
  const hit = byCands.get(cands);
  if (hit && hit.sig === sig) return hit.out;
  const on = new Map();
  for (const c of plates) on.set(c.layer_id, c);   // (in frame order: of two for a layer the newest is last and wins)
  const out = { ...shot, layers: (shot.layers || []).map((l) => { const c = on.get(l.id); return c ? { ...l, blob: c.blob, placement: c.placement ?? null, projection: c.projection ?? null, candidate: c.job_id } : l; }) };
  byCands.set(cands, { sig, out });
  return out;
}

// The candidates the picture can show: of two for one frame of a layer (an edit made from a candidate, a redraw beside one) only the newest
// stands in the picture, and only it is stepped to. (The list is in frame order, the newest of a frame last.)
export function latest(cands) {
  const out = [];
  for (const c of cands || []) {   // (a layer shows one plate, whatever frame it was painted at)
    const i = out.findIndex((x) => x.layer_id === c.layer_id && (x.frame === c.frame || (isPlate(c) && isPlate(x))));
    if (i >= 0) out.splice(i, 1);
    out.push(c);
  }
  return out.sort((a, b) => a.frame - b.frame);
}

// Previous / next candidate in frame order (dir -1 or 1) from a frame, whichever candidate is current. null when there is none.
export function around(cands, dir, frame, currentId = null) {
  if (!cands?.length) return null;
  const list = [...cands];
  const i = list.findIndex((c) => c.job_id === currentId);
  if (i >= 0) return list[i + dir] || null;
  return (dir > 0 ? list.find((c) => c.frame > frame) : [...list].reverse().find((c) => c.frame < frame)) || null;
}

// ---- Words --------------------------------------------------------------------------------------------------------------------------
export const KIND = { key: 'Key drawing', inbetween: 'In-between', background: 'Background plate' };
export function kindWord(c) {
  if (c.type === 'edit') return { model: 'Edit of a part', colors: 'Colours matched to the sheet', take: `Part taken from frame ${c.from_frame ?? '…'}` }[c.mode] || 'Edit of a part';
  return KIND[c.type] || 'Drawing';
}
export const headline = (c) => `${c.who || 'A character'} · ${kindWord(c)} · frame ${c.frame}`;
export const countWords = (n, one, many) => `${n} ${n === 1 ? one : many}`;
export const NEEDS = [   // what the person can ask for when a drawing is not right: [key, label, what it does]
  ['edit', 'Edit only a part', 'Mark the part that is wrong; only that part is redrawn and everything else stays exactly as it is.'],
  ['redraw', 'Redraw it', 'Reject this drawing and ask for a new attempt, with your words as the correction.'],
  ['place', 'Move or resize it', 'The drawing is fine but sits in the wrong place or at the wrong size in the shot: drag it where it belongs.'],
  ['director', 'Ask the director', 'Leave a note on this frame and ask the director to decide what to do about it.'],
];

// ---- Where a drawing is on the picture ------------------------------------------------------------------------------------------
// M: the matrix the compositor drew the layer's picture with (picture pixels -> composition pixels, the hold's carry included);
// box [x, y, w, h]: the picture's box in picture pixels (a drawing's window in frame pixels); nat [w, h]: the image's own pixels.
export function toImage(M, box, nat, p) {
  const inv = invert(M);
  if (!inv) return null;
  const [u, v] = applyM(inv, p[0], p[1]);
  return [((u - box[0]) / box[2]) * nat[0], ((v - box[1]) / box[3]) * nat[1]];
}
export function toComposition(M, box, nat, ip) {
  return applyM(M, box[0] + (ip[0] / nat[0]) * box[2], box[1] + (ip[1] / nat[1]) * box[3]);
}
// Composition pixels one image pixel is wide (for a brush that is a size on the screen).
export function imageScale(M, box, nat) {
  const a = toComposition(M, box, nat, [0, 0]), b = toComposition(M, box, nat, [1, 0]), c = toComposition(M, box, nat, [0, 1]);
  return Math.sqrt(Math.abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])));
}
// Moving and resizing a drawing's window [x, y, w, h] (frame pixels, the picture's own space). The handles sit on the corners of what
// is drawn in it, `cf` = [x0, y0, x1, y1] as fractions of the window.
export const CORNERS = ['nw', 'ne', 'se', 'sw'];
const OPP = { nw: 'se', ne: 'sw', se: 'nw', sw: 'ne' };
export function contentCorner(r, cf, handle) {
  const [x0, y0, x1, y1] = cf || [0, 0, 1, 1];
  return [r[0] + (handle.includes('w') ? x0 : x1) * r[2], r[1] + (handle.includes('n') ? y0 : y1) * r[3]];
}
export const contentCorners = (r, cf) => CORNERS.map((h) => contentCorner(r, cf, h));
export function movedRect(r, dx, dy) { return [r[0] + dx, r[1] + dy, r[2], r[3]]; }
// The window after dragging the content corner `handle` to the picture point q: the opposite corner stays (center: the middle of the
// content does) and the window grows about it; uniform keeps its shape (the larger stretch wins). Never smaller than 5 % of itself.
export function scaledRect(r, cf, handle, q, { uniform = true, center = false } = {}) {
  const held = contentCorner(r, cf, handle);
  const pivot = center ? contentCorner(r, cf, 'nw').map((v, i) => (v + contentCorner(r, cf, 'se')[i]) / 2) : contentCorner(r, cf, OPP[handle]);
  const kx = Math.max(0.05, (q[0] - pivot[0]) / (held[0] - pivot[0] || 1)), ky = Math.max(0.05, (q[1] - pivot[1]) / (held[1] - pivot[1] || 1));
  const sx = uniform ? Math.max(kx, ky) : kx, sy = uniform ? Math.max(kx, ky) : ky;
  return [pivot[0] + (r[0] - pivot[0]) * sx, pivot[1] + (r[1] - pivot[1]) * sy, r[2] * sx, r[3] * sy];
}
export const rounded = (r) => r.map((v) => Math.round(v * 100) / 100);
