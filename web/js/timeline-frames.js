// The frame-state strip: under the drawing cells of every cel layer, one small cell per frame, colored by what that frame
// shows right now (GET /api/shots/{id}/frames). This file holds the data side and the words for the states (the legend and
// the hover tooltip); timeline-strip.js paints them. No drawing and no DOM here.

import { labelAt } from './faces.js';

// [state, label, what it means]
export const FRAME_STATES = [
  ['drawn', 'Drawn', 'an approved drawing was made for this frame'],
  ['outdated', 'Out of date', 'the drawing for this frame was made from something that has since changed (its pose, the camera, a neighbouring key or the character’s model sheet)'],
  ['held', 'Held', 'an earlier approved drawing stays on screen, and it still fits the rig'],
  ['stale', 'Stale', 'an earlier drawing is held here, but the rig has moved away from it'],
  ['review', 'In review', 'a drawing for this frame waits for your approval'],
  ['running', 'Drawing now', 'the image worker is drawing this frame'],
  ['queued', 'Queued', 'a drawing for this frame is ready and waits its turn'],
  ['waiting', 'Waiting', 'a drawing for this frame waits for a reference or a neighbouring drawing'],
  ['previs', 'Waiting for previs', 'a drawing for this frame is on hold until you have watched the shot’s 3D animatic and approved it'],
  ['failed', 'Failed', 'the drawing for this frame failed; it can be retried'],
  ['empty', 'Empty', 'nothing is drawn or held here yet'],
];
const INFO = new Map(FRAME_STATES.map(([k, label, hint]) => [k, { label, hint }]));

export const stateAt = (row, f) => row.fs?.states?.[f] || 'empty';
// The job behind a frame: the one drawing it now (review, running, queued, waiting, failed) or the one that made its drawing.
export const jobAt = (row, f) => row.fs?.jobs?.[f] || row.byFrame?.get(f)?.job_id || null;

// Hover text for one cell of the strip.
export function stripTip(row, frame, M, fps, hold) {
  const st = stateAt(row, frame), { label, hint } = INFO.get(st) || INFO.get('empty');
  const jobId = jobAt(row, frame), job = jobId ? M.jobs.get(jobId) : null;
  const lines = [`State: ${label}`, `${hint[0].toUpperCase()}${hint.slice(1)}.`];
  if (row.face && row.fs?.want) {   // a mouth or eyes cel: what the frame wants and which drawing answers it
    const want = labelAt(row.fs.want, frame), shows = labelAt(row.fs.shows, frame), src = hold?.src ?? (row.byFrame.get(frame) ? frame : null);
    const kind = row.layer.part === 'mouth' ? 'Mouth' : 'Eyes';
    lines.push(want == null ? `${kind}: not seen here (the face is turned away)` : `${kind} wanted: ${want}`);
    if (shows != null) lines.push(`${kind} shown: ${shows}${src != null && src !== frame ? ` (the drawing from frame ${src})` : ''}${shows !== want && want != null ? ' — not the one wanted' : ''}`);
  }
  if (hold && (st === 'held' || st === 'stale')) lines.push(`Shows the drawing from frame ${hold.src}`);
  if (st === 'stale') lines.push(row.face ? `Plan the ${row.layer.part} again (the timeline's button) to bring it back in line.` : 'Redraw a key here, or fill in-betweens, to bring it back in line.');
  const odd = row.fs?.outdated?.[frame];   // the drawing for this frame is out of date, whatever the frame shows now (a redraw may be on its way)
  if (odd) lines.push(`${st === 'outdated' ? 'Why' : 'The drawing this replaces is out of date'}: ${odd.text}`, odd.redrawing ? 'A new attempt is on its way.' : 'Nothing is redrawn until you ask: “Redraw outdated drawings” above the timeline.');
  if (st === 'previs') lines.push('Waiting for previs approval: press Approve in the previs banner above the timeline, after watching the animatic.');
  if (job) lines.push(`Job: ${job.title || job.type}${job.status === 'failed' && job.error ? ` — ${String(job.error).slice(0, 120)}` : ''}`);
  lines.push(jobId ? 'Click to select it · double-click to open it in Review · right-click for what the model sees' : 'Click to go to this frame');
  return { title: `${row.cast?.name || row.layer.name} · frame ${frame} · ${(frame / fps).toFixed(2)} s`, lines };
}
