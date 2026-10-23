// The Cuts row of a scene's timeline: the edit, one coloured stretch per cut (the colour and name of the camera that is live there),
// the cut points between them, and the menus that change them. The row draws on the same canvas and the same frame axis as every other
// row (timeline-draw.js calls drawCutsRow); timeline.js takes the pointer. The decisions about cuts themselves are in scene-cams.js.
import * as SC from './scene-cams.js';
import { showMenu } from './timeline-pop.js';
import { rr } from './timeline-shapes.js';

// Text on a camera's colour: dark on light colours, white on dark ones.
function ink(hex) {
  const n = parseInt(hex.slice(1), 16), r = n >> 16, g = (n >> 8) & 255, b = n & 255;
  return 0.299 * r + 0.587 * g + 0.114 * b > 160 ? '#1d1d1f' : '#ffffff';
}

// The cuts as drawn right now: while a cut point is being dragged, with it where the pointer is.
export function shownCuts(row, drag) {
  if (!drag) return row.cuts;
  const r = SC.moveCutPoint(row.cuts, drag.index, drag.to);
  return r.cuts ? r.cuts.map((c, i) => ({ ...row.cuts[i], ...c })) : row.cuts;
}

// y: the row's top in the canvas. S.hover: {row, cut, edge, gap} of the pointer; S.cutDrag: {index, to} of a cut point in motion.
export function drawCutsRow(g, S, T, row, y) {
  const { geo } = S, sc = row.scene;
  const cuts = shownCuts(row, S.cutDrag), by = y + 4, bh = row.h - 8;
  const hov = S.hover?.row?.id === 'cuts' ? S.hover : null;
  const playhead = geo.origin + S.frame;
  g.save();
  g.beginPath(); g.rect(0, y, geo.viewW, row.h); g.clip();
  // The stretches no cut covers: an empty slot, so a hole in the edit is seen as one.
  let at = 0;
  const hole = (a, b) => {
    const x0 = geo.xs(a) + 1, x1 = geo.xs(b) - 1;
    if (x1 < 0 || x0 > geo.viewW || x1 - x0 < 3) return;
    g.setLineDash([4, 3]); g.strokeStyle = T.faint; g.lineWidth = 1; rr(g, x0 + 0.5, by + 0.5, x1 - x0 - 1, bh - 1, 4); g.stroke(); g.setLineDash([]);
    if (x1 - x0 > 96) { g.font = `10.5px ${T.font}`; g.fillStyle = T.faint; g.textBaseline = 'middle'; g.fillText('not in the edit', x0 + 8, y + row.h / 2 + 0.5); }
  };
  for (const c of cuts) { if (c.start > at) hole(at, c.start); at = Math.max(at, c.end); }
  if (at < geo.span) hole(at, geo.span);
  cuts.forEach((c, i) => {
    const x0 = geo.xs(c.start) + 1, x1 = geo.xs(c.end) - 1, w = x1 - x0;
    if (x1 < 0 || x0 > geo.viewW) return;
    const idx = SC.camIndex(sc, c.camera_id), col = T.cams[idx % 8], cam = SC.cameraOf(sc, c.camera_id);
    const live = playhead >= c.start && playhead < c.end;
    const here = c.shot_id && c.shot_id === row.openShotId;
    // The live cut (the one under the playhead) is solid in its camera's colour; the others are a tint of it, outlined, so the edit
    // reads at a glance and the live camera stands out.
    if (live || here) {
      g.globalAlpha = live ? 1 : 0.75;
      g.fillStyle = col; rr(g, x0, by, w, bh, 5); g.fill();
    } else {
      g.globalAlpha = 0.2; g.fillStyle = col; rr(g, x0, by, w, bh, 5); g.fill();
      g.globalAlpha = 0.9; g.strokeStyle = col; g.lineWidth = 1.5; rr(g, x0 + 0.75, by + 0.75, w - 1.5, bh - 1.5, 4.5); g.stroke();
    }
    g.globalAlpha = 1;
    if (hov?.cut?.index === i || (S.cutDrag && (S.cutDrag.index === i || S.cutDrag.index + 1 === i))) { g.strokeStyle = T.text; g.lineWidth = 1.5; rr(g, x0 + 0.75, by + 0.75, w - 1.5, bh - 1.5, 4.5); g.stroke(); }
    // The name, clipped to its stretch; the number says which cut it is, and the time how long it lasts when there is room.
    if (w > 22) {
      g.save(); g.beginPath(); g.rect(x0 + 3, by, Math.max(0, w - 6), bh); g.clip();
      g.font = `700 11px ${T.font}`; g.textBaseline = 'middle'; g.fillStyle = live || here ? ink(col) : T.text;
      const name = `${i + 1}  ${cam?.name || 'camera'}`, secs = ` · ${SC.secs(c.end - c.start, S.fps)}`;
      g.fillText(name, x0 + 8, y + row.h / 2 + 0.5);
      if (w > g.measureText(name).width + g.measureText(secs).width + 24) { g.globalAlpha = 0.78; g.font = `10.5px ${T.font}`; g.fillText(secs, x0 + 8 + g.measureText(name).width + 4, y + row.h / 2 + 0.5); g.globalAlpha = 1; }
      // One camera, one cut: say how to get more (the row explains itself where it has room).
      if (cuts.length === 1 && sc.cameras.length < 2) {
        const hint = '  ·  add a camera in Rig & staging (+ Camera), then cut to it here', at = x0 + 8 + g.measureText(name).width + g.measureText(secs).width + 6;
        g.font = `10.5px ${T.font}`;
        if (x1 - at > g.measureText(hint).width + 8) { g.globalAlpha = 0.85; g.fillText(hint, at, y + row.h / 2 + 0.5); g.globalAlpha = 1; }
      }
      g.restore();
    }
  });
  // The cut points: a grip where two cuts meet (bright under the pointer or while it is dragged).
  for (let i = 0; i + 1 < cuts.length; i++) {
    if (cuts[i].end !== cuts[i + 1].start) continue;
    const x = geo.xs(cuts[i].end);
    if (x < -4 || x > geo.viewW + 4) continue;
    const on = hov?.edge?.index === i || S.cutDrag?.index === i;
    g.fillStyle = on ? T.text : 'rgba(255,255,255,.9)'; g.strokeStyle = on ? T.panel : 'rgba(0,0,0,.35)'; g.lineWidth = 1;
    rr(g, x - 2.5, by + 5, 5, bh - 10, 2.5); g.fill(); g.stroke();
  }
  g.restore();
  // While a cut point moves: where it is, as a tag over the row.
  if (S.cutDrag) {
    const c = cuts[S.cutDrag.index + 1];
    if (c) {
      const x = geo.xs(c.start), text = `Cut at scene frame ${c.start} · ${SC.secs(c.start, S.fps)}`;
      g.font = `600 11px ${T.font}`;
      const w = g.measureText(text).width + 14, tx = Math.max(4, Math.min(geo.viewW - w - 4, x - w / 2));
      g.fillStyle = 'rgba(24,25,30,.92)'; rr(g, tx, y + row.h + 2, w, 18, 9); g.fill();
      g.fillStyle = '#fff'; g.textAlign = 'left'; g.textBaseline = 'middle'; g.fillText(text, tx + 7, y + row.h + 11.5);
    }
  }
}

// The cameras as menu items (each with its colour and how many keys it has): `pick(cameraId)` runs for the one chosen. `current`: the
// camera that already films the cut (marked), `same`: its label when choosing it changes nothing.
export function cameraItems(scene, { current, pick, T }) {
  return scene.cameras.map((c, i) => ({
    label: `${c.name}${c.id === current ? '  ✓' : ''}`, hint: `${c.keys.length} key${c.keys.length === 1 ? '' : 's'}`,
    color: (T?.cams || SC.CAM_FALLBACK)[i % 8], run: () => pick(c.id),
  }));
}

// The menu for a click on a cut: which camera films it, and taking away the cut point before it.
export function cutMenu(ctx, T, index, x, y) {
  const sc = ctx.sceneDoc();
  if (!sc || !sc.cuts[index]) return;
  const c = sc.cuts[index], ops = ctx.sceneOps;
  const items = [{ note: `Scene ${SC.framesText(c.start, c.end)}. Which camera should film this stretch of the action? ${sc.cameras.length < 2 ? 'There is only one camera so far: add another in Rig & staging (+ Camera), then choose it here.' : ''}`.trim() },
    ...cameraItems(sc, { current: c.camera_id, T, pick: (id) => ops.setCutCamera(index, id) })];
  const prev = sc.cuts[index - 1];
  if (prev && prev.end === c.start) items.push({ sep: true }, { label: 'Take away the cut before this one', hint: `${SC.cameraOf(sc, prev.camera_id)?.name || 'The camera before'} carries on through it`, run: () => ops.removeCutPoint(index) });
  items.push({ sep: true }, { label: 'Ask the director to suggest the cuts', hint: 'puts a request in its message box', run: () => ctx.askDirector(SC.ASK_CUTS) });
  showMenu(items, x, y, `Cut ${index + 1} of ${sc.cuts.length}`);
}

// "Cut here": the scene goes to another camera from the playhead on. Says why when it cannot.
export function cutHereMenu(ctx, T, x, y) {
  const sc = ctx.sceneDoc();
  if (!sc) return;
  const at = ctx.sceneNow(), r = SC.splitCut(sc.cuts, at, sc.cameras[0].id);
  if (r.error) { ctx.toast(r.error, 'warn', 6000); return; }
  const here = SC.cutAt(sc, at), now = SC.cameraOf(sc, here.camera_id)?.name || 'The current camera';
  const items = cameraItems(sc, { current: null, T, pick: (id) => ctx.sceneOps.cutHere(id) })
    .map((it, i) => ({ ...it, label: `Cut to ${sc.cameras[i].name}`, hint: sc.cameras[i].id === here.camera_id ? 'the same camera again: a new shot with the same view' : it.hint }));
  showMenu([{ note: `Cut at scene frame ${at} (${SC.secs(at, ctx.state.shot?.fps)}). ${now} films the scene up to here; choose the camera that takes over from this frame to the end of the cut.${sc.cameras.length < 2 ? ' There is only one camera so far: add another in Rig & staging (+ Camera).' : ''}` }, ...items], x, y, 'Cut here');
}
