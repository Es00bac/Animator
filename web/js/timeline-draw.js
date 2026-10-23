// Canvas painting of the timeline: ruler, rows, drawing cells, holds, key diamonds, notes, playhead.
// Everything is drawn from the model each time, only for the visible frames, so long shots stay fast.
import { camColors } from './scene-cams.js';
import { RULER_H, SLOT_STATUS, STRIP_H, lanes } from './timeline-model.js';
import { drawCutsRow } from './timeline-cuts.js';
import { drawStrip } from './timeline-strip.js';
import { drawSoundRow } from './timeline-sound.js';
import { drawNoteSpan, drawNotes, drawRangeRows, drawRangeRuler } from './timeline-range.js';
import { diamond, rr } from './timeline-shapes.js';
import { drawTitleBar } from './timeline-title.js';
import { drawBeats } from './timeline-beats.js';

export function readTheme(el) {
  const cs = getComputedStyle(el);
  const v = (n, d) => cs.getPropertyValue(n).trim() || d;
  const st = {};
  for (const s of SLOT_STATUS) st[s] = v(`--st-${s}`, '#999');
  st.stale = v('--st-stale', '#e8702a');   // a held drawing the rig has moved away from
  st.previs = v('--st-previs', '#c98a12');   // a drawing on hold until the person approves the shot's previs
  st.outdated = v('--st-outdated', '#a448c8');   // an approved drawing made from something that has since changed
  return {
    cams: camColors(v),   // a scene's cameras, one colour each (the same as in the viewport)
    beats: [v('--tl-beat-a', '#4f7fe0'), v('--tl-beat-b', '#2f9f8a')],   // the plan's beats on the ruler, two colours in turn
    st, text: v('--text', '#1d1d1f'), muted: v('--muted', '#6b6a66'), faint: v('--faint', '#9a9892'), line: v('--line', '#e2e0da'),
    line2: v('--line-2', '#d0cdc5'), panel: v('--panel', '#fff'), panel2: v('--panel-2', '#f8f7f4'), accent: v('--accent', '#4f5bd5'),
    range: v('--tl-range', '#7a4fd0'), title: v('--tl-title', '#2f8f83'), prop: v('--tl-prop', '#b5651d'), pose: v('--tl-pose', '#c2388f'), cam: v('--tl-cam', '#178a99'), xform: v('--tl-xform', '#8a6d3b'),
    row: v('--tl-row', '#fbfaf8'), rowAlt: v('--tl-row-alt', '#f6f5f1'), sel: v('--tl-sel', 'rgba(79,91,213,.1)'), grid: v('--tl-grid', 'rgba(0,0,0,.055)'),
    note: { good: v('--note-good', '#2f9e62'), fix: v('--note-fix', '#d1453b'), idea: v('--note-idea', '#2f7fc1'), question: v('--note-question', '#c98a12') },
    snd: { dialog: v('--snd-dialog', '#2f7fc1'), sfx: v('--snd-sfx', '#c2388f'), music: v('--snd-music', '#7a4fd0'), ambience: v('--snd-ambience', '#178a99') },
    font: cs.fontFamily || 'system-ui, sans-serif',
  };
}

const DARK_TEXT = new Set(['planned', 'waiting', 'queued', 'review']);

export function drawTimeline(g, S, T, t) {
  const { geo, M } = S;
  const W = geo.viewW, H = geo.viewH;
  g.clearRect(0, 0, W, H);
  g.fillStyle = T.row; g.fillRect(0, 0, W, H);
  g.save();
  g.beginPath(); g.rect(0, RULER_H, W, H - RULER_H); g.clip();
  rowBackgrounds(g, S, T);
  verticalGrid(g, S, T);
  for (const row of M.rows) {
    const y = RULER_H + row.y - geo.scrollY;
    if (y > H || y + row.h < RULER_H) continue;
    g.save();
    if (row.layer && row.layer.visible === false) g.globalAlpha = 0.42;
    if (row.type === 'cuts') drawCutsRow(g, S, T, row, y);
    else if (row.type === 'cel') drawCel(g, S, T, row, y, t);
    else if (row.type === 'layer') drawLayer(g, S, T, row, y, t);
    else if (row.type === 'sound') drawSoundRow(g, S, T, row, y, t);
    else if (row.type === 'object') drawObjectRow(g, S, T, row, y);
    else drawCameraRow(g, S, T, row, y);
    g.restore();
  }
  // Outside the shot's frames (in a scene: the stretches of the other shots, which this shot's rows do not hold). The Cuts row shows the
  // whole edit, so it is not dimmed.
  const cutsH = M.rows[0]?.type === 'cuts' ? Math.max(0, M.rows[0].h - geo.scrollY) : 0;
  g.fillStyle = M.scene ? 'rgba(0,0,0,.09)' : 'rgba(0,0,0,.06)';
  g.fillRect(0, RULER_H + cutsH, Math.max(0, geo.x(0)), H);
  g.fillRect(geo.x(geo.duration), RULER_H + cutsH, W, H);
  drawNoteSpan(g, S, T);
  drawRangeRows(g, S, T);
  // Playhead: a column on the current frame and a line through every row.
  const px = geo.cx(S.frame);
  g.globalAlpha = 0.09; g.fillStyle = T.accent; g.fillRect(geo.x(S.frame), RULER_H, geo.ppf, H); g.globalAlpha = 1;
  g.fillStyle = T.text; g.fillRect(px - 0.75, RULER_H - 6, 1.5, H);
  g.restore();
  drawRuler(g, S, T);
}

function rowBackgrounds(g, S, T) {
  const { geo, M } = S;
  M.rows.forEach((r, i) => {
    const y = RULER_H + r.y - geo.scrollY;
    if (y > geo.viewH || y + r.h < RULER_H) return;
    g.fillStyle = i % 2 ? T.rowAlt : T.row; g.fillRect(0, y, geo.viewW, r.h);
    if (S.isSelected(r)) { g.fillStyle = T.sel; g.fillRect(0, y, geo.viewW, r.h); }
    g.fillStyle = T.line; g.fillRect(0, y + r.h - 1, geo.viewW, 1);
  });
}

function verticalGrid(g, S, T) {
  const { geo } = S;
  const [f0, f1] = geo.visibleAxis();   // scene frames (the shot's own without a scene): a second is a second of the scene
  const fps = S.fps;
  g.strokeStyle = T.grid; g.lineWidth = 1;
  for (const secs of [false, true]) {
    if (!secs && geo.ppf < 7) continue;
    g.globalAlpha = secs ? 1.4 : 0.6;
    g.beginPath();
    for (let f = f0; f <= f1 + 1; f++) {
      if ((f % fps === 0) !== secs) continue;
      const x = Math.round(geo.xs(f)) + 0.5;
      g.moveTo(x, RULER_H); g.lineTo(x, geo.viewH);
    }
    g.stroke();
  }
  g.globalAlpha = 1;
}

// Diamonds along one row ---------------------------------------------------------------------------------
function keyDiamond(g, S, T, row, x, y, f, color, r, hollow) {
  const kind = hollow ? 'xform' : row.type.startsWith('cam') ? row.type : row.type === 'object' ? 'objkey' : 'pose';
  const hov = S.hover?.row?.id === row.id && S.hover.diamond?.kind === kind && S.hover.diamond.f === f;
  diamond(g, x, y, r + (hov ? 1.5 : 0));
  if (hollow) { g.fillStyle = T.panel; g.fill(); g.strokeStyle = color; g.lineWidth = 1.6; g.stroke(); }
  else {
    g.fillStyle = color; g.fill();
    g.strokeStyle = f === S.frame ? T.text : T.panel; g.lineWidth = f === S.frame ? 1.8 : 1.2; g.stroke();
  }
}

function drawCameraRow(g, S, T, row, y) {
  const { geo } = S;
  const cy = y + row.h / 2;
  // In a scene the staging-camera row is the camera being worked on, in that camera's colour.
  const color = row.type === 'cam3d' ? (row.camera ? T.cams[row.camera.index % 8] : T.cam) : T.xform;
  const keys = row.keys;
  g.strokeStyle = color; g.lineWidth = 2; g.globalAlpha = 0.4; g.beginPath();
  for (let i = 0; i + 1 < keys.length; i++) {
    if (keys[i].ease === 'hold') continue;
    g.moveTo(geo.cx(keys[i].f), cy); g.lineTo(geo.cx(keys[i + 1].f), cy);
  }
  g.stroke(); g.globalAlpha = 1;
  const [a0, a1] = geo.visibleAxis();   // a scene camera is keyed over the whole scene, so its keys outside this shot show too
  for (const k of keys) if (k.f + geo.origin >= a0 - 1 && k.f + geo.origin <= a1 + 1) keyDiamond(g, S, T, row, geo.cx(k.f), cy, k.f, color, 5.5);
}

// A layout block that moves: a bar for each hold (the frames a character has it in their hand; to the shot's end while it never is
// let go), with who holds it written in when there is room, and a diamond at each key, joined by a line while it travels.
function drawObjectRow(g, S, T, row, y) {
  const { geo } = S;
  const cy = y + row.h / 2, color = T.prop, keys = row.keys;
  g.strokeStyle = color; g.lineWidth = 2; g.globalAlpha = 0.4; g.beginPath();
  for (let i = 0; i + 1 < keys.length; i++) {
    if (keys[i].ease === 'hold') continue;
    g.moveTo(geo.cx(keys[i].f), cy); g.lineTo(geo.cx(keys[i + 1].f), cy);
  }
  g.stroke(); g.globalAlpha = 1;
  const [f0, f1] = geo.visible();
  for (const h of row.holds) {
    const end = h.to ?? geo.duration - 1;
    if (end < f0 - 1 || h.from > f1 + 1) continue;
    const x0 = geo.x(h.from), x1 = geo.x(end + 1), by = y + 5, bh = row.h - 10;
    g.globalAlpha = 0.28; g.fillStyle = color; rr(g, x0, by, Math.max(2, x1 - x0), bh, 4); g.fill();
    g.globalAlpha = 0.85; g.strokeStyle = color; g.lineWidth = 1.2;
    if (h.to == null) g.setLineDash([4, 3]);
    rr(g, x0 + 0.5, by + 0.5, Math.max(1, x1 - x0 - 1), bh - 1, 4); g.stroke(); g.setLineDash([]); g.globalAlpha = 1;
    const who = (S.holder && S.holder(h.cast_id)) || 'held';
    if (x1 - x0 > 54) {
      g.save(); g.beginPath(); g.rect(x0 + 2, by, x1 - x0 - 4, bh); g.clip();
      g.font = `10px ${T.font}`; g.fillStyle = T.text; g.textBaseline = 'middle'; g.fillText(`held by ${who}`, Math.max(x0, 0) + 6, cy + 0.5); g.restore();
    }
  }
  for (const k of keys) if (k.f >= f0 - 1 && k.f <= f1 + 1) keyDiamond(g, S, T, row, geo.cx(k.f), cy, k.f, color, 5, false);
}

function drawLayer(g, S, T, row, y, t) {
  const { geo } = S;
  const l = row.layer;
  if (l.title) {   // words on the picture: one bar from when they show to when they go
    drawTitleBar(g, S, T, row, y);
    const [t0, t1] = geo.visible();
    for (const [f] of row.xform) if (f >= t0 - 1 && f <= t1 + 1) keyDiamond(g, S, T, row, geo.cx(f), y + row.h / 2, f, T.xform, 4, true);
    return;
  }
  const bx = geo.x(0), bw = geo.duration * geo.ppf, by = y + 6, bh = row.h - 12;
  const job = row.job;
  const pending = job && ['waiting', 'queued', 'running', 'review', 'failed', 'rejected'].includes(job.status);
  const shows = l.blob || l.matte;   // a holdout shows another layer's picture
  const color = pending ? T.st[job.status] : shows ? T.st.approved : T.faint;
  let alpha = 0.2;
  if (pending && job.status === 'running') alpha = 0.18 + 0.2 * (0.5 + 0.5 * Math.sin(t / 220));
  g.globalAlpha = alpha; g.fillStyle = color; rr(g, bx, by, bw, bh, 4); g.fill();
  g.globalAlpha = shows || pending ? 0.7 : 0.55; g.strokeStyle = color; g.lineWidth = 1;
  if (!shows && !pending) g.setLineDash([4, 3]);
  rr(g, bx + 0.5, by + 0.5, bw - 1, bh - 1, 4); g.stroke(); g.setLineDash([]); g.globalAlpha = 1;
  const text = l.kind === 'background'
    ? (job && pending ? `Background picture: ${job.status === 'running' ? 'being drawn' : job.status}` : l.blob ? 'Background picture' : 'No background picture yet')
    : l.kind === 'vector' ? `${(l.shapes || []).length} shape${(l.shapes || []).length === 1 ? '' : 's'}`
      : l.matte ? 'Holdout: another layer\'s picture where layout blocks are' : l.blob ? 'Still image' : l.kind === 'image' ? 'No image yet' : '';
  if (text) {
    g.save(); g.beginPath(); g.rect(Math.max(bx, 0), by, Math.min(bw, geo.viewW), bh); g.clip();
    g.font = `11px ${T.font}`; g.fillStyle = T.muted; g.textBaseline = 'middle';
    g.fillText(text, Math.max(bx, 0) + 8, y + row.h / 2 + 0.5); g.restore();
  }
  const [f0, f1] = geo.visible();
  for (const [f] of row.xform) if (f >= f0 - 1 && f <= f1 + 1) keyDiamond(g, S, T, row, geo.cx(f), y + row.h / 2, f, T.xform, 4, true);
}

function drawCel(g, S, T, row, y, t) {
  const { geo } = S;
  const [f0, f1] = geo.visible();
  const L = lanes(row);
  const cy = y + L.cells, ky = y + L.pose, xy = y + L.xform;
  const cw = Math.max(1.5, geo.ppf - (geo.ppf > 5 ? 1.5 : 0.5));
  const inset = (geo.ppf - cw) / 2;
  const cyc = row.layer.cycle;
  // Cycle: frames [start,end) repeat from `end` until `until`.
  if (cyc && cyc.end > cyc.start) {
    const x0 = geo.x(cyc.start), x1 = geo.x(cyc.end), x2 = geo.x(cyc.until || geo.duration);
    g.strokeStyle = T.accent; g.fillStyle = T.accent; g.lineWidth = 1.5;
    g.globalAlpha = 0.9; g.beginPath(); g.moveTo(x0, y + 4); g.lineTo(x0, y + 2); g.lineTo(x1, y + 2); g.lineTo(x1, y + 4); g.stroke();
    g.globalAlpha = 0.09; g.fillRect(x1, y + 3, Math.max(0, x2 - x1), 24); g.globalAlpha = 1;
    if (x1 - x0 > 46) { g.font = `10px ${T.font}`; g.textBaseline = 'top'; g.fillStyle = T.accent; g.fillText('cycle ↻', x0 + 4, y + 4); }
  }
  // Hold bars: an approved drawing stays on screen until the next approved drawing.
  for (const run of row.runs) {
    if (run.b < f0 || run.a > f1) continue;
    g.globalAlpha = run.cycled ? 0.5 : 1; g.fillStyle = run.cycled ? T.accent : T.st.approved;
    g.globalAlpha = run.cycled ? 0.28 : 0.3;
    rr(g, geo.x(run.a), cy - 3, (run.b - run.a + 1) * geo.ppf - 0.5, 6, 2); g.fill();
  }
  g.globalAlpha = 1;
  if (row.face) drawFaceRuns(g, T, row, geo, cy, f0, f1);
  // Slots on the layer's cadence that have no drawing yet.
  g.strokeStyle = T.line2; g.lineWidth = 1;
  const stepPx = geo.ppf * (row.layer.step || 2);
  for (const f of row.slots) {
    if (stepPx < 7 || f < f0 || f > f1) continue;
    rr(g, geo.x(f) + inset + 0.5, cy - 3.5, cw - 1, 7, 2); g.stroke();
  }
  // Drawings.
  for (const d of row.drawings) {
    if (d.frame < f0 - 1 || d.frame > f1 + 1) continue;
    const key = d.origin === 'key', h = key ? 20 : 14;
    const x = geo.x(d.frame) + inset;
    const col = T.st[d.status] || T.faint;
    if (d.status === 'planned') {
      g.globalAlpha = 0.22; g.fillStyle = col; rr(g, x, cy - h / 2, cw, h, 2.5); g.fill();
      g.globalAlpha = 1; g.setLineDash([3, 2]); g.strokeStyle = T.faint; g.lineWidth = 1; rr(g, x + 0.5, cy - h / 2 + 0.5, cw - 1, h - 1, 2.5); g.stroke(); g.setLineDash([]);
    } else {
      g.globalAlpha = d.status === 'running' ? 0.55 + 0.45 * (0.5 + 0.5 * Math.sin(t / 200)) : d.status === 'cancelled' ? 0.55 : 1;
      g.fillStyle = col; rr(g, x, cy - h / 2, cw, h, 2.5); g.fill(); g.globalAlpha = 1;
      if (key) { g.strokeStyle = 'rgba(0,0,0,.35)'; g.lineWidth = 1; rr(g, x + 0.5, cy - h / 2 + 0.5, cw - 1, h - 1, 2.5); g.stroke(); }
    }
    if (d.blob && d.status !== 'approved') { g.fillStyle = T.st.approved; g.fillRect(x + 1, cy + h / 2 - 3, Math.max(1, cw - 2), 3); }
    if (row.fs?.outdated?.[d.frame]) {   // made from something that has since changed: a violet dot on the cell, as in the strip below
      g.beginPath(); g.arc(x + cw / 2, cy - h / 2 - 1, 3.4, 0, 6.2832);
      g.fillStyle = T.st.outdated; g.fill(); g.strokeStyle = T.panel; g.lineWidth = 1.2; g.stroke();
    }
    if (S.hover?.row?.id === row.id && S.hover.frame === d.frame && !S.hover.diamond) {
      g.strokeStyle = T.text; g.lineWidth = 1.5; rr(g, x - 0.5, cy - h / 2 - 0.5, cw + 1, h + 1, 3); g.stroke();
    }
    if (geo.ppf >= 13) {
      g.font = `700 10px ${T.font}`; g.textAlign = 'center'; g.textBaseline = 'middle';
      g.fillStyle = d.status === 'planned' ? T.muted : DARK_TEXT.has(d.status) ? '#26262a' : '#fff';
      g.fillText(key ? 'K' : d.origin === 'reuse' ? '↺' : String((d.level ?? 0) + 1), x + cw / 2, cy + 0.5); g.textAlign = 'left';
    }
  }
  drawStrip(g, S, T, row, y + L.strip - STRIP_H / 2, STRIP_H, t);
  // Key lane: pose keys of this layer's character, and the layer's own move keys.
  const pose = row.poseKeys;
  g.strokeStyle = T.pose; g.lineWidth = 2; g.globalAlpha = 0.4; g.beginPath();
  for (let i = 0; i + 1 < pose.length; i++) {
    if (pose[i].ease === 'hold') continue;
    g.moveTo(geo.cx(pose[i].f), ky); g.lineTo(geo.cx(pose[i + 1].f), ky);
  }
  g.stroke(); g.globalAlpha = 1;
  for (const [f] of row.xform) if (f >= f0 - 1 && f <= f1 + 1) keyDiamond(g, S, T, row, geo.cx(f), xy, f, T.xform, 3.6, true);
  for (const k of pose) if (k.f >= f0 - 1 && k.f <= f1 + 1) keyDiamond(g, S, T, row, geo.cx(k.f), ky, k.f, T.pose, 5.5);
}

// A mouth or eyes cel: each hold is a bar that names what it shows (the mouth shape or the eyes, with the expression), and a
// drawing shown again says so with a loop mark, so a glance down the row reads as the line being spoken.
function drawFaceRuns(g, T, row, geo, cy, f0, f1) {
  g.save();
  g.font = `600 10px ${T.font}`; g.textBaseline = 'middle'; g.textAlign = 'left';
  for (const run of row.runs) {
    if (run.b < f0 - 1 || run.a > f1 + 1) continue;
    const d = row.byFrame.get(run.src), label = d?.face?.label;
    if (!label) continue;
    const x0 = geo.x(run.a), w = (run.b - run.a + 1) * geo.ppf - 0.5, x = x0 + geo.ppf;   // (the text starts after the cell)
    g.globalAlpha = 0.34; g.fillStyle = T.st.approved; rr(g, x0, cy - 6, w, 12, 3); g.fill();
    const room = x0 + w - x - 3, text = d.origin === 'reuse' ? `↺ ${label}` : label;
    const fit = g.measureText(text).width <= room ? text : g.measureText(label[0]).width <= room ? label[0] : '';
    if (fit) { g.globalAlpha = 1; g.fillStyle = T.text; g.save(); g.beginPath(); g.rect(x, cy - 6, room + 3, 12); g.clip(); g.fillText(fit, x + 1, cy + 0.5); g.restore(); }
  }
  g.restore();
}

// Ruler ------------------------------------------------------------------------------------------------------
function drawRuler(g, S, T) {
  const { geo } = S;
  const W = geo.viewW, fps = S.fps;
  const [f0, f1] = geo.visibleAxis();   // numbered in scene frames when the shot is in a scene (its own frames otherwise)
  g.fillStyle = T.panel2; g.fillRect(0, 0, W, RULER_H);
  g.fillStyle = T.line; g.fillRect(0, RULER_H - 1, W, 1); g.fillRect(0, 30, W, 1);
  drawBeats(g, S, T);   // the plan's story moments, behind the ticks
  g.textBaseline = 'middle';
  // Seconds.
  const secStep = [1, 2, 5, 10, 30, 60, 120].find((s) => s * fps * geo.ppf >= 46) || 300;
  g.font = `600 11px ${T.font}`; g.textAlign = 'left';
  for (let s = 0; s * fps < geo.span + 1; s += secStep) {
    const x = geo.xs(s * fps) + geo.ppf / 2;
    if (x < -50 || x > W + 10) continue;
    g.fillStyle = T.muted; g.globalAlpha = 0.6; g.fillRect(Math.round(x), 2, 1, 12); g.globalAlpha = 1;
    g.fillStyle = T.text; g.fillText(`${s}s`, x + 4, 8);
  }
  // Frame ticks and numbers.
  const labelStep = [1, 2, 5, 10, 20, 50, 100, 200, 500].find((s) => s * geo.ppf >= 30) || 1000;
  g.font = `10px ${T.font}`; g.textAlign = 'center';
  for (let f = f0; f <= f1; f++) {
    const major = f % labelStep === 0;
    if (!major && geo.ppf < 4) continue;
    const x = Math.round(geo.xs(f) + geo.ppf / 2) + 0.5;
    g.globalAlpha = major ? 0.7 : 0.35; g.fillStyle = T.muted;
    g.fillRect(x - 0.5, major ? 22 : 26, 1, major ? 8 : 4);
    g.globalAlpha = 1;
    if (major) { g.fillStyle = T.muted; g.fillText(String(f), x, 18); }
  }
  drawRangeRuler(g, S, T);
  drawNotes(g, S, T);
  // Playhead flag.
  const px = geo.cx(S.frame);
  const label = `f${S.frame + geo.origin}`;
  g.font = `700 10px ${T.font}`;
  const tw = g.measureText(label).width + 12;
  g.fillStyle = T.accent;
  rr(g, px - tw / 2, 11, tw, 15, 4); g.fill();
  g.beginPath(); g.moveTo(px - 4, 26); g.lineTo(px + 4, 26); g.lineTo(px, 31); g.closePath(); g.fill();
  g.fillStyle = '#fff'; g.textAlign = 'center'; g.fillText(label, px, 19);
  g.textAlign = 'left';
}

