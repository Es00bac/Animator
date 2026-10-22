// Canvas path helpers shared by the timeline's drawing modules.

// A rounded rectangle path (a plain one when it is too narrow to round).
export function rr(g, x, y, w, h, r) {
  g.beginPath();
  if (g.roundRect && w > 2 * r) g.roundRect(x, y, w, h, r); else g.rect(x, y, w, h);
}

export function diamond(g, x, y, r) {
  g.beginPath(); g.moveTo(x, y - r); g.lineTo(x + r, y); g.lineTo(x, y + r); g.lineTo(x - r, y); g.closePath();
}

// A five-pointed star path centred on (x, y), r to the tips.
export function star(g, x, y, r) {
  g.beginPath();
  for (let i = 0; i < 10; i++) {
    const a = -Math.PI / 2 + (i * Math.PI) / 5, d = i % 2 ? r * 0.46 : r;
    if (i) g.lineTo(x + Math.cos(a) * d, y + Math.sin(a) * d); else g.moveTo(x + Math.cos(a) * d, y + Math.sin(a) * d);
  }
  g.closePath();
}
