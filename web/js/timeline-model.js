// Timeline data model: rows (cuts, camera moves, layers), per-frame exposure of drawings, geometry of the
// frame axis, hit testing and tooltip text. No drawing and no DOM here.
import { exposure } from './rig3d.js';
import { STATUS_LABEL } from './ui.js';
import { intentPhrase } from './intents.js';
import * as SC from './scene-cams.js';
import { jobAt, stateAt, stripTip } from './timeline-frames.js';
import { barPart, secondsText } from './titles.js';
import { describeSound, soundHit, soundRows } from './timeline-sound.js';
import { holdWords, isAnimated, keyWords } from './props.js';
import { PART_NAME, PART_HINT, isFace } from './faces.js';
import { beatHit, beatTip } from './timeline-beats.js';

export const HEAD_W = 220;
export const RULER_H = 46;
export const NOTE_Y = 38;
export const PAD = 14;
export const ROW_H = { cuts: 34, cam: 26, obj: 26, cel: 60, layer: 30 };
export const STRIP_H = 8;   // the frame-state strip under a drawing layer's cells
export const KIND_LABEL = { background: 'Background', cel: 'Drawing layer', vector: 'Vector layer', image: 'Image layer', guide: 'Guide layer', title: 'Title' };
export const kindOf = (layer) => (layer.title ? 'title' : layer.kind);   // a title is a vector layer made from words
export const cadenceName = (n) => ({ 1: 'ones', 2: 'twos', 3: 'threes' }[n] || (n > 3 ? `${n}s` : ''));
export const cadenceHint = (n) => (n === 1 ? 'a new drawing on every frame (on ones)' : `a new drawing every ${n === 2 ? '2nd' : n === 3 ? '3rd' : `${n}th`} frame (on ${cadenceName(n)})`);
export const SLOT_STATUS = ['planned', 'waiting', 'queued', 'running', 'review', 'approved', 'rejected', 'failed', 'cancelled'];

// Where things sit inside a row (px from the row's top): drawing cells, the frame-state strip, pose keys, layer-move keys.
export const lanes = (row) => (row.type === 'cel' ? { cells: 14, strip: 31, pose: 44, xform: 54 } : { cells: row.h / 2, pose: row.h / 2, xform: row.h / 2 });

export function buildModel(state) {
  const shot = state.shot;
  if (!shot) return { rows: [], total: 0, jobs: new Map(), duration: 0, origin: 0, span: 0, scene: null, beats: [] };
  const duration = shot.duration;
  const jobs = new Map((state.jobs || []).map((j) => [j.id, j]));
  const byLayer = new Map();
  for (const d of state.drawings || []) {
    if (!byLayer.has(d.layer_id)) byLayer.set(d.layer_id, []);
    byLayer.get(d.layer_id).push(d);
  }
  for (const list of byLayer.values()) list.sort((a, b) => a.frame - b.frame);
  // A shot in a scene: the axis is the scene's (this shot is a stretch of it, from `origin`), a Cuts row shows the edit, and the
  // staging-camera row shows the camera being worked on (the one picked in the viewport, else the shot's own).
  const scene = SC.inScene(shot, state.scene) ? state.scene : null;
  const origin = scene ? SC.sceneStart(shot) : 0;
  const span = scene ? Math.max(scene.duration, origin + duration) : duration;
  const camId = scene ? SC.activeCameraId(shot, scene, state.selection?.cameraId) : null, cam = scene ? SC.cameraOf(scene, camId) : null;
  const rows = [
    ...(scene ? [{ id: 'cuts', type: 'cuts', h: ROW_H.cuts, scene, cuts: scene.cuts || [], openShotId: shot.id }] : []),
    { id: 'cam2d', type: 'cam2d', h: ROW_H.cam, keys: shot.camera?.keys || [] },
    { id: 'cam3d', type: 'cam3d', h: ROW_H.cam, keys: scene ? SC.cameraKeys(shot, scene, camId) : shot.camera3d?.keys || [],
      camera: cam ? { id: cam.id, name: cam.name, index: SC.camIndex(scene, cam.id), own: cam.id === shot.scene.camera_id } : null },
  ];
  for (const ob of shot.objects || []) {   // a layout block that moves (keys, or held in a hand) has a row of its own
    if (isAnimated(ob)) rows.push({ id: `obj:${ob.id}`, type: 'object', h: ROW_H.obj, object: ob, keys: ob.keys || [], holds: ob.holds || [] });
  }
  for (const layer of [...shot.layers].reverse()) {   // top-most layer first
    const cast = layer.cast_id ? shot.cast.find((c) => c.id === layer.cast_id) || null : null;
    const row = { id: layer.id, type: layer.kind === 'cel' ? 'cel' : 'layer', layer, cast, h: layer.kind === 'cel' ? ROW_H.cel : ROW_H.layer };
    row.xform = new Map();
    for (const [prop, keys] of Object.entries(layer.transform?.keys || {})) {
      for (const k of keys || []) {
        if (!row.xform.has(k.f)) row.xform.set(k.f, []);
        row.xform.get(k.f).push({ prop, v: k.v, ease: k.ease });
      }
    }
    if (row.type === 'cel') {
      row.face = isFace(layer);   // a mouth or eyes cel (docs/design.md "Face layers"): its cells carry what they show
      const list = byLayer.get(layer.id) || [];
      row.drawings = list;
      row.byFrame = new Map(list.map((d) => [d.frame, d]));
      row.poseKeys = cast?.keys || [];
      const approved = list.filter((d) => d.blob).map((d) => d.frame);
      row.counts = { approved: approved.length, total: list.length };
      row.fs = state.frames?.[layer.id] || null;   // {name, states: [per frame], jobs: {frame: job id}} from /frames
      Object.assign(row, exposureRuns(approved, layer.cycle, duration), { slots: emptySlots(list, layer.step || 2) });
    } else {
      row.job = layer.kind === 'background' ? latestJob(state.jobs, (j) => j.type === 'background' && j.layer_id === layer.id) : null;
    }
    rows.push(row);
  }
  rows.push(...soundRows(state));   // dialogue, effects, music and ambience under the layers
  let y = 0;
  for (const r of rows) { r.y = y; y += r.h; }
  return { rows, total: y, jobs, duration, origin, span, scene, beats: shot.plan?.beats || [] };   // (the plan's story moments: drawn on the ruler, timeline-beats.js)
}

function latestJob(jobs, pred) {
  let best = null;
  for (const j of jobs || []) if (pred(j) && (!best || (j.created || 0) >= (best.created || 0))) best = j;
  return best;
}

// Which approved drawing is on screen at each frame (hold bars), including repeats from a cycle.
function exposureRuns(approved, cycle, duration) {
  const runs = [];
  let cur = null;
  for (let f = 0; f < duration; f++) {
    const e = exposure(approved, f, cycle);
    const cycled = !!cycle && cycle.end > cycle.start && f >= cycle.end && f < (cycle.until || Infinity);
    if (e === null || (e === f && !cycled)) { cur = null; continue; }
    if (cur && cur.src === e && cur.cycled === cycled && cur.b === f - 1) cur.b = f;
    else runs.push((cur = { a: f, b: f, src: e, cycled }));
  }
  return { runs };
}

// Frames on the layer's cadence between two drawings that have no drawing yet.
function emptySlots(list, step) {
  const out = [];
  for (let i = 0; i + 1 < list.length; i++) {
    for (let f = list[i].frame + step; f < list[i + 1].frame; f += step) out.push(f);
  }
  return out;
}

// Frame axis ---------------------------------------------------------------------------------------
// Frames are the open shot's own (0 .. duration - 1) everywhere. For a shot in a scene the axis is the scene's: it starts `origin`
// frames before the shot does and is `total` frames long, so the other shots' stretches show beside this one; a scene frame is
// `origin` more than a shot frame. Without a scene origin is 0 and the axis is the shot.
export class Geo {
  constructor() { Object.assign(this, { ppf: 10, scrollX: 0, scrollY: 0, duration: 72, origin: 0, total: 0, viewW: 800, viewH: 200 }); }
  get span() { return this.total > 0 ? this.total : this.duration; }
  xs(sf) { return PAD + sf * this.ppf - this.scrollX; }   // a scene frame (the axis) to a pixel
  x(f) { return this.xs(f + this.origin); }
  cx(f) { return this.x(f) + this.ppf / 2; }
  axisAt(px) { return Math.floor((px + this.scrollX - PAD) / this.ppf); }   // the scene frame under a pixel, not limited to the scene
  frameAt(px) { return this.axisAt(px) - this.origin; }
  clampFrame(f) { return Math.max(0, Math.min(this.duration - 1, f)); }
  get totalW() { return PAD * 2 + this.span * this.ppf; }
  get fitPpf() { return Math.max(1.5, (this.viewW - PAD * 2) / Math.max(1, this.span)); }
  visible() { return [Math.max(0, this.frameAt(0) - 1), Math.min(this.duration - 1, this.frameAt(this.viewW) + 1)]; }
  // The scene frames in view (the whole axis, not just this shot's stretch), for the ruler and the grid.
  visibleAxis() { return [Math.max(0, this.axisAt(0) - 1), Math.min(this.span - 1, this.axisAt(this.viewW) + 1)]; }
}

// Every key diamond on a row, with the lane (y inside the row) it sits in.
function diamondsOf(row) {
  const L = lanes(row);
  if (row.type === 'cam2d' || row.type === 'cam3d') return row.keys.map((k) => ({ kind: row.type, f: k.f, key: k, y: L.pose }));
  if (row.type === 'sound') return [];
  if (row.type === 'object') return row.keys.map((k) => ({ kind: 'objkey', f: k.f, key: k, y: row.h / 2 }));
  const out = [];
  for (const [f, props] of row.xform) out.push({ kind: 'xform', f, props, y: L.xform });
  for (const k of row.poseKeys || []) out.push({ kind: 'pose', f: k.f, key: k, y: L.pose });
  return out;
}

export function hitTest(M, geo, x, y, noteHits = []) {
  if (y < RULER_H) {   // a note is its pin or, on a range, its whole band; the pin nearest the pointer wins
    const near = noteHits.filter((n) => Math.abs(y - n.y) <= 7 && x >= n.x0 - 2 && x <= n.x1 + 2).sort((a, b) => Math.abs(x - a.x) - Math.abs(x - b.x));
    return { area: 'ruler', frame: geo.clampFrame(geo.frameAt(x)), axis: Math.max(0, Math.min(geo.span - 1, geo.axisAt(x))), note: near[0]?.id || null, notePin: !!near[0] && Math.abs(x - near[0].x) <= 7, beat: beatHit(M.beats, geo, x, y) };
  }
  const yy = y - RULER_H + geo.scrollY;
  const row = M.rows.find((r) => yy >= r.y && yy < r.y + r.h);
  const frame = geo.clampFrame(geo.frameAt(x));
  if (!row) return { area: 'empty', frame };
  const out = { area: 'row', row, frame, axis: geo.axisAt(x), outside: geo.frameAt(x) < 0 || geo.frameAt(x) >= geo.duration };
  if (row.type === 'cuts') return { ...out, ...cutHit(row, geo, x) };
  const ry = yy - row.y;
  if (row.type === 'sound') {   // a block of the sound lanes: the cue under the pointer, and whether it is the body or the right end
    const hit = soundHit(row, geo, x, ry);
    if (hit) Object.assign(out, hit);
    return out;
  }
  const dist = (d) => Math.hypot(x - geo.cx(d.f), ry - d.y);
  const near = diamondsOf(row).filter((d) => Math.abs(x - geo.cx(d.f)) <= 7 && Math.abs(ry - d.y) <= (d.kind === 'xform' ? 6 : 8)).sort((a, b) => dist(a) - dist(b));
  if (near.length) out.diamond = near[0];
  if (row.type === 'object' && !out.diamond) {   // the bar of a hold: from the frame it is picked up to the frame it is let go (the shot's end if it never is)
    const h = row.holds.find((x) => frame >= x.from && frame <= (x.to ?? geo.duration - 1));
    if (h && !out.outside) out.holdBar = h;
  }
  if (row.layer?.title && !out.diamond) {   // its bar: the two ends retime it, the middle moves it
    const t = row.layer.title, part = barPart(x, geo.x(t.start), geo.x(t.end));
    if (part) out.titlePart = part;
  }
  if (row.type === 'cel' && !out.diamond) {
    out.drawing = row.byFrame.get(frame) || null;
    const run = row.runs.find((r) => frame >= r.a && frame <= r.b);
    if (run) out.hold = run;
    if (!out.drawing && row.slots.includes(frame)) out.slot = true;
    if (!out.outside && Math.abs(ry - lanes(row).strip) <= STRIP_H / 2 + 3) out.strip = { state: stateAt(row, frame), job_id: jobAt(row, frame) };
  }
  return out;
}

// What is under the pointer on the Cuts row: the cut point between two cuts that touch ({edge: {index, at}}: index is the cut before
// it, at the scene frame where the next begins), else a cut ({cut: {index, cut}}), else a gap of the edit ({gap: [a, b]}). The nearest
// cut point within a few pixels wins, so a cut can always be told from its edge.
export const EDGE_PX = 5;
export function cutHit(row, geo, x) {
  const cuts = row.cuts;
  let best = null;
  for (let i = 0; i + 1 < cuts.length; i++) {
    if (cuts[i].end !== cuts[i + 1].start) continue;
    const d = Math.abs(x - geo.xs(cuts[i].end));
    if (d <= EDGE_PX && (!best || d < best.d)) best = { d, index: i, at: cuts[i].end };
  }
  if (best) return { edge: { index: best.index, at: best.at } };
  const at = geo.axisAt(x), i = cuts.findIndex((c) => at >= c.start && at < c.end);
  if (i >= 0) return { cut: { index: i, cut: cuts[i] } };
  if (at < 0 || at >= geo.span) return {};
  const before = [...cuts].reverse().find((c) => c.end <= at), after = cuts.find((c) => c.start > at);
  return { gap: [before ? before.end : 0, after ? after.start : geo.span] };
}

// Tooltips -----------------------------------------------------------------------------------------------
const fnum = (v) => (typeof v === 'number' ? +v.toFixed(2) : v);

export function describe(hit, M, state) {
  const shot = state.shot;
  if (!hit || !shot) return null;
  const fps = shot.fps || 24, origin = M.origin || 0;
  const at = (f) => `frame ${f} · ${(f / fps).toFixed(2)} s${M.scene ? ` · scene frame ${f + origin}` : ''}`;
  if (hit.area === 'ruler') {
    if (hit.note) {
      const n = (state.notes || []).find((x) => x.id === hit.note);
      if (n) {
        const span = n.frame_end != null && n.frame_end > n.frame;
        const where = span ? `frames ${n.frame}–${n.frame_end}${n.primary != null ? ` · primary ${n.primary}` : ''}` : at(n.frame);
        return { title: `${n.verdict[0].toUpperCase()}${n.verdict.slice(1)} note · ${where}`, lines: [n.text, ...(n.intent ? [`Asks the director to ${intentPhrase(n.intent)}`] : []), n.status === 'resolved' ? 'Resolved' : 'Click to open the note'] };
      }
    }
    if (hit.beat != null && M.beats[hit.beat]) return beatTip(M.beats, hit.beat, fps);
    if (M.scene) {
      const sf = hit.axis, i = SC.cutIndexAt(M.scene, sf), shotName = (M.scene.shots || []).find((s) => s.id === M.scene.cuts[i]?.shot_id)?.name;
      const elsewhere = sf - origin < 0 || sf - origin >= M.duration;
      return { title: `Scene frame ${sf} · ${SC.secs(sf, fps)}`, lines: [i >= 0 ? `${SC.cameraOf(M.scene, M.scene.cuts[i].camera_id)?.name || 'A camera'} is live here (cut ${i + 1} of ${M.scene.cuts.length})` : 'Not in the edit: no shot shows this frame',
        elsewhere && shotName ? `Click to go to the shot “${shotName}”` : 'Click or drag to move the playhead; it follows the scene into the other shots', 'Shift-drag to select a range of frames']};
    }
    return { title: at(hit.frame), lines: ['Click or drag to move the playhead', 'Shift-drag to select a range of frames'] };
  }
  if (hit.area !== 'row') return null;
  const { row, frame } = hit;
  if (row.type === 'cuts') return describeCuts(hit, M, fps, state);
  if (row.type === 'sound') return describeSound(hit, fps);
  if (hit.diamond) return describeKey(hit.diamond, row, fps, origin);
  if (row.type === 'object') return describeObject(hit, row, state, at(frame));
  if (hit.strip) return stripTip(row, frame, M, fps, hit.hold);
  if (hit.outside && M.scene) {   // the stretch of another shot of the scene: this shot's rows are empty there
    const i = SC.cutIndexAt(M.scene, hit.axis), name = (M.scene.shots || []).find((s) => s.id === M.scene.cuts[i]?.shot_id)?.name;
    return { title: `Scene frame ${hit.axis}`, lines: [name ? `This stretch belongs to the shot “${name}”.` : 'No shot shows this stretch of the scene.', 'This row only holds the open shot’s layers; click to go there.'] };
  }
  if (row.type === 'cel') {
    const name = row.cast?.name || row.layer.name;
    if (hit.drawing) {
      const d = hit.drawing;
      const job = d.job_id ? M.jobs.get(d.job_id) : null;
      const what = row.face ? `${PART_NAME[row.layer.part]} “${d.face?.label || ''}”` : '';
      const lines = [d.origin === 'reuse' ? `${what} — the picture drawn for frame ${d.made_for ?? '?'}, shown again here` : d.origin === 'key' ? `${what ? `${what} · ` : ''}Key drawing` : `In-between · drawn ${ordinal((d.level ?? 0) + 1)} (middle first)`, `Status: ${STATUS_LABEL[d.status] || d.status}${d.blob && d.status !== 'approved' ? ' — an approved picture is still shown meanwhile' : ''}`];
      if (job) lines.push(`Job: ${job.title || job.type}`, ...(job.error ? [`Problem: ${String(job.error).slice(0, 140)}`] : []));
      const odd = row.fs?.outdated?.[d.frame];   // made from something that has since changed
      if (odd) lines.push(`Out of date: ${odd.text}`, odd.redrawing ? 'A new attempt is on its way.' : 'Nothing is redrawn until you ask: “Redraw outdated drawings” above the timeline.');
      lines.push('Double-click to open it in Review · right-click for what the model sees');
      return { title: `${name} · ${at(frame)}`, lines };
    }
    if (hit.hold) {
      const run = hit.hold, shows = row.face ? row.byFrame.get(run.src)?.face?.label : null;
      return { title: `${name} · ${at(frame)}`, lines: [run.cycled ? `Cycle repeat: shows the drawing from frame ${run.src}` : `Hold: the approved ${shows ? `${PART_NAME[row.layer.part].toLowerCase()} “${shows}”, the drawing` : 'drawing'} from frame ${run.src} stays on screen`, `until frame ${run.b + 1} (the next approved drawing)`] };
    }
    if (hit.slot) return { title: `${name} · ${at(frame)}`, lines: [`Empty slot on ${cadenceName(row.layer.step) || 'this cadence'}`, 'No drawing is planned here yet. Use “Fill in-betweens”.'] };
    return { title: `${name} · ${at(frame)}`, lines: [row.drawings.length ? 'No drawing here' : 'No drawings yet. Right-click for “Draw key at this frame”.', ...(row.face ? [PART_HINT[row.layer.part]] : [])] };
  }
  if (row.type === 'layer' && row.layer.title) {
    const l = row.layer, t = l.title;
    return { title: `${l.name} · ${at(frame)}`, lines: [`On the picture ${secondsText(t.start, fps)} to ${secondsText(t.end, fps)} (frames ${t.start}–${t.end})`,
      'Drag its ends to change when it starts and stops; drag the middle to move it'] };
  }
  if (row.type === 'layer') {
    const l = row.layer;
    const extra = l.kind === 'background' ? (row.job ? `Background picture: ${STATUS_LABEL[row.job.status] || row.job.status}` : l.blob ? 'Background picture approved' : 'No background picture yet') : l.kind === 'vector' ? `${(l.shapes || []).length} shape(s)` : l.matte ? 'Holdout of another layer' : l.blob ? 'Still image' : 'No image yet';
    return { title: `${l.name} · ${at(frame)}`, lines: [`${KIND_LABEL[l.kind] || l.kind} · ${extra}`] };
  }
  return { title: `${row.type === 'cam2d' ? 'Camera move' : row.camera ? row.camera.name : 'Staging camera'} · ${at(frame)}`, lines: [] };
}

// The Cuts row: a cut (which camera films this stretch, which shot it is, what a click does), a cut point (what drags it), a gap.
function describeCuts(hit, M, fps, state) {
  const sc = M.scene;
  if (hit.edge) return SC.cutPointTip(sc, hit.edge.index, fps);
  if (hit.cut) return SC.cutTip(sc, hit.cut.index, fps, state.shot?.id);
  if (hit.gap) return SC.gapTip(hit.gap[0], hit.gap[1], fps);
  return { title: 'Cuts', lines: ['Which camera is live when. Each stretch of colour is one cut, a shot filmed by one camera.'] };
}

function ordinal(n) { const s = ['th', 'st', 'nd', 'rd'], v = n % 100; return n + (s[(v - 20) % 10] || s[v] || s[0]); }

// A block that moves: its hold under the pointer (who holds it, with which hand, from when to when), else what its row shows.
function describeObject(hit, row, state, when) {
  const ob = row.object;
  if (hit.holdBar) {
    const h = hit.holdBar;
    return { title: `${ob.name} · ${when}`, lines: [holdWords(state.shot, h)[0].toUpperCase() + holdWords(state.shot, h).slice(1), 'The block goes where that hand goes, so it rides along when they walk.', 'Select the block in Rig & staging to let go of it'] };
  }
  const parts = [];
  if (row.keys.length) parts.push(`${row.keys.length} key${row.keys.length === 1 ? '' : 's'} (◆): where it is at those frames; it moves from one to the next`);
  if (row.holds.length) parts.push(`${row.holds.length} hold${row.holds.length === 1 ? '' : 's'} (the bars): the frames a character has it in their hand`);
  return { title: `${ob.name} · ${when}`, lines: [...parts, 'A block that moves is left out of background pictures; click to select it'] };
}

function describeKey(d, row, fps, origin = 0) {
  if (d.kind === 'objkey') return { title: `Key of ${row.object.name} · frame ${d.f} · ${(d.f / fps).toFixed(2)} s`, lines: [keyWords(d.key)[0].toUpperCase() + keyWords(d.key).slice(1) + (d.key.ease === 'hold' ? ' · holds until the next key' : ''), 'Click to jump here · Alt-click to delete']};
  const when = `frame ${d.f} · ${(d.f / fps).toFixed(2)} s${row.camera ? ` · scene frame ${d.f + origin}` : ''}`;
  if (d.kind === 'pose') return { title: `Pose key · ${when}`, lines: [`${row.cast?.name || 'Character'}: a pose you set on purpose`, `Easing to the next key: ${d.key.ease || 'linear'}`, 'Click to jump here · Alt-click to delete'] };
  if (d.kind === 'xform') return { title: `Layer move key · ${when}`, lines: d.props.map((p) => `${p.prop} = ${fnum(p.v)} (${p.ease || 'linear'})`).concat(['Click to jump here · Alt-click to delete']) };
  if (d.kind === 'cam2d') return { title: `Camera move key · ${when}`, lines: [['zoom', 'pan_x', 'pan_y', 'rotation'].map((k) => `${k} ${fnum(d.key[k] ?? 0)}`).join(' · '), 'Click to jump here · Alt-click to delete'] };
  return { title: `${row.camera ? `${row.camera.name} key` : 'Staging camera key'} · ${when}`, lines: [`lens ${fnum(d.key.fov)}° · at ${d.key.pos.map(fnum).join(', ')}`, 'Click to jump here · Alt-click to delete'] };
}
