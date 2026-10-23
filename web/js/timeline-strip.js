// Paints the frame-state strip (see timeline-frames.js): one small cell per frame under a drawing layer's drawings.
import { rr } from './timeline-shapes.js';

// Diagonal stripes for stale cells, one tile reused for every cell (and rebuilt when the theme or the pixel ratio changes).
function hatchPattern(g, T, dpr) {
  const key = `${T.st.stale}|${dpr}`;
  if (T.hatch?.key === key) return T.hatch.pattern;
  const n = Math.max(6, Math.round(6 * dpr)), tile = document.createElement('canvas');
  tile.width = tile.height = n;
  const k = tile.getContext('2d');
  k.strokeStyle = T.st.stale; k.lineWidth = 1.5 * dpr;
  k.beginPath();
  for (const o of [-n, 0, n]) { k.moveTo(o, n); k.lineTo(o + n, 0); }
  k.stroke();
  T.hatch = { key, pattern: g.createPattern(tile, 'repeat') };
  return T.hatch.pattern;
}

// top: y of the strip's upper edge in the canvas, h: its height, t: the clock for the pulse.
export function drawStrip(g, S, T, row, top, h, t) {
  const { geo } = S, states = row.fs?.states;
  const [f0, f1] = geo.visible();
  // The track the cells sit in, so a layer with nothing drawn yet still shows its lane.
  g.globalAlpha = 0.07; g.fillStyle = T.text; rr(g, geo.x(0), top, geo.duration * geo.ppf - 0.5, h, 2); g.fill(); g.globalAlpha = 1;
  const cw = Math.max(1.5, geo.ppf - (geo.ppf > 5 ? 1.5 : 0.5)), inset = (geo.ppf - cw) / 2, r = cw > 5 ? 2 : 0.6;
  if (!states) return;
  const dpr = g.getTransform ? g.getTransform().a || 1 : 1;
  const pulse = 0.5 + 0.5 * Math.sin(t / 200);
  let hatch = null;
  for (let f = f0; f <= f1; f++) {
    const st = states[f];
    if (!st || st === 'empty') continue;
    const x = geo.x(f) + inset;
    if (st === 'drawn') { g.fillStyle = T.st.approved; rr(g, x, top, cw, h, r); g.fill(); }
    else if (st === 'outdated') {   // approved, but made from something that has since changed: a violet cell with the green of an approved drawing along its foot
      g.fillStyle = T.st.outdated; rr(g, x, top, cw, h, r); g.fill();
      g.fillStyle = T.st.approved; g.fillRect(x, top + h * 0.62, cw, h * 0.38);
    } else if (st === 'held') {
      g.globalAlpha = 0.3; g.fillStyle = T.st.approved; rr(g, x, top, cw, h, r); g.fill();
      g.globalAlpha = 0.55; g.strokeStyle = T.st.approved; g.lineWidth = 1; rr(g, x + 0.5, top + 0.5, cw - 1, h - 1, r); g.stroke(); g.globalAlpha = 1;
    } else if (st === 'stale') {
      g.globalAlpha = 0.3; g.fillStyle = T.st.stale; rr(g, x, top, cw, h, r); g.fill(); g.globalAlpha = 1;
      if (!hatch) { hatch = hatchPattern(g, T, dpr); hatch.setTransform?.(new DOMMatrix().translate(-geo.scrollX, top).scale(1 / dpr)); }
      g.fillStyle = hatch; rr(g, x, top, cw, h, r); g.fill();
      g.strokeStyle = T.st.stale; g.lineWidth = 1; rr(g, x + 0.5, top + 0.5, cw - 1, h - 1, r); g.stroke();
    } else if (st === 'previs') {   // held until the person approves the previs: a dashed outline in the colour of "needs your approval"
      g.globalAlpha = 0.16; g.fillStyle = T.st.previs; rr(g, x, top, cw, h, r); g.fill();
      g.globalAlpha = 0.95; g.strokeStyle = T.st.previs; g.lineWidth = 1.2; if (cw > 4) g.setLineDash([2.5, 2]); rr(g, x + 0.6, top + 0.6, cw - 1.2, h - 1.2, r); g.stroke(); g.setLineDash([]); g.globalAlpha = 1;
    } else if (st === 'waiting') {
      g.globalAlpha = 0.14; g.fillStyle = T.faint; rr(g, x, top, cw, h, r); g.fill(); g.globalAlpha = 1;
      g.strokeStyle = T.faint; g.lineWidth = 1.2; rr(g, x + 0.6, top + 0.6, cw - 1.2, h - 1.2, r); g.stroke();
    } else {
      g.globalAlpha = st === 'running' ? 0.5 + 0.5 * pulse : 1;
      g.fillStyle = T.st[st] || T.faint; rr(g, x, top, cw, h, r); g.fill(); g.globalAlpha = 1;
    }
  }
  if (S.hover?.strip && S.hover.row?.id === row.id) {   // the hovered cell, even an empty one
    g.strokeStyle = T.text; g.lineWidth = 1.5; rr(g, geo.x(S.hover.frame) + inset - 0.75, top - 0.75, cw + 1.5, h + 1.5, r + 1); g.stroke();
  }
}
