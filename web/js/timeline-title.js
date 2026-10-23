// A title's bar on the timeline: when its words are on the picture. Its ends and its middle can be dragged (timeline.js); the lighter
// ends show how long it takes to come in and to go out. The bar follows the pointer while it is dragged (S.titleDrag) and is saved on release.
import { rr } from './timeline-shapes.js';
import { TEMPLATE_ICON } from './titles.js';

// The frames a title row shows right now: the dragged ones while its bar is being dragged, else the saved ones.
export function titleSpan(S, row) {
  const t = row.layer.title, d = S.titleDrag;
  return d && d.id === row.id ? d.span : { start: t.start, end: t.end };
}

export function drawTitleBar(g, S, T, row, y) {
  const { geo } = S, t = row.layer.title, span = titleSpan(S, row);
  const x0 = geo.x(span.start), x1 = geo.x(span.end), by = y + 4, bh = row.h - 8, w = Math.max(4, x1 - x0);
  const dragging = S.titleDrag?.id === row.id, sel = S.isSelected(row);
  g.save();
  g.globalAlpha = dragging ? 1 : 0.92;
  g.fillStyle = T.title; rr(g, x0, by, w, bh, 5); g.fill();
  // how long it takes to come in and to go out
  const inW = Math.min(w / 2, (t.in === 'none' ? 0 : t.in_frames || 0) * geo.ppf), outW = Math.min(w / 2, (t.out === 'none' ? 0 : t.out_frames || 0) * geo.ppf);
  g.save(); rr(g, x0, by, w, bh, 5); g.clip();
  for (const [a, b, rtl] of [[x0, inW, false], [x1, outW, true]]) {
    if (b < 1) continue;
    const grad = g.createLinearGradient(a, 0, rtl ? a - b : a + b, 0);
    grad.addColorStop(0, 'rgba(255,255,255,.5)'); grad.addColorStop(1, 'rgba(255,255,255,0)');
    g.fillStyle = grad; g.fillRect(rtl ? a - b : a, by, b, bh);
  }
  g.restore();
  g.globalAlpha = 1;
  if (sel || dragging) { g.strokeStyle = T.text; g.lineWidth = 1.6; rr(g, x0 + 0.5, by + 0.5, w - 1, bh - 1, 5); g.stroke(); }
  if (w > 18) {   // grips at both ends
    g.strokeStyle = 'rgba(255,255,255,.85)'; g.lineWidth = 1.5; g.beginPath();
    for (const gx of [x0 + 4, x1 - 4]) { g.moveTo(gx, by + 6); g.lineTo(gx, by + bh - 6); }
    g.stroke();
  }
  if (w > 40) {   // what it says
    g.save(); g.beginPath(); g.rect(x0 + 8, by, w - 16, bh); g.clip();
    const first = String(t.text || '').split('\n').find((l) => l.trim()) || '';
    g.font = `600 11px ${T.font}`; g.fillStyle = '#fff'; g.textBaseline = 'middle'; g.textAlign = 'left';
    g.fillText(`${TEMPLATE_ICON[t.template] || 'T'}  ${first.replace(/^#+\s*/, '')}`, x0 + 10, by + bh / 2 + 0.5);
    g.restore();
  }
  g.restore();
}
