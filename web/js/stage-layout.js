// Animatic stand-in for a background with no painted image yet: the server's layout guide
// (/api/shots/{id}/layout.png, same camera as the pose guides) or, if that route is unavailable,
// a floor grid projected here with the same staging camera.
import { cameraAt, cameraBasis, isAnimated, objectsAt } from './rig3d.js';

// Short hash of whatever changes the layout picture (staging camera and layout blocks; a block held in a hand also follows the
// holder's pose keys).
export function layoutHash(shot) {
  const held = (shot.objects || []).some((o) => (o.holds || []).length);
  const s = JSON.stringify([shot.camera3d || null, shot.objects || null, held ? (shot.cast || []).map((c) => [c.id, c.keys]) : null]);
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); }
  return (h >>> 0).toString(36);
}

// A still staging camera and still blocks need one picture (f=0); a moving camera or a block that moves needs one per frame.
export function layoutUrl(shot, f, size = [shot.width || 1920, shot.height || 1080]) {
  const moving = (shot.camera3d?.keys || []).length > 1 || (shot.objects || []).some(isAnimated);
  const fr = moving ? Math.round(f) : 0;
  return `/api/shots/${shot.id}/layout.png?f=${fr}&size=${size[0]}x${size[1]}&v=${layoutHash(shot)}`;
}

const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];

// Light paper-colored guide with a projected floor grid (1 m squares to +-12 m) and layout blocks as boxes.
export function drawGridFallback(g, shot, f, w, h) {
  g.save();
  g.fillStyle = '#f2f1ee';
  g.fillRect(0, 0, w, h);
  const cam = cameraAt(shot, f);
  const B = cameraBasis(cam);
  const focal = (h / 2) / Math.tan(((cam.fov ?? 35) * Math.PI) / 360);
  const NEAR = 0.1;
  const toCam = (p) => { const d = [p[0] - cam.pos[0], p[1] - cam.pos[1], p[2] - cam.pos[2]]; return [dot(d, B.right), dot(d, B.up), dot(d, B.fwd)]; };
  const clipNear = (a, b) => { const t = (NEAR - a[2]) / (b[2] - a[2]); return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, NEAR]; };
  const seg = (p, q) => {
    let a = toCam(p), b = toCam(q);
    if (a[2] < NEAR && b[2] < NEAR) return;
    if (a[2] < NEAR) a = clipNear(a, b); else if (b[2] < NEAR) b = clipNear(b, a);
    g.moveTo(w / 2 + (a[0] / a[2]) * focal, h / 2 - (a[1] / a[2]) * focal);
    g.lineTo(w / 2 + (b[0] / b[2]) * focal, h / 2 - (b[1] / b[2]) * focal);
  };
  g.strokeStyle = 'rgba(110,116,128,0.38)';
  g.lineWidth = 1.5;
  g.beginPath();
  for (let i = -12; i <= 12; i++) { seg([i, 0, -12], [i, 0, 12]); seg([-12, 0, i], [12, 0, i]); }
  g.stroke();
  g.strokeStyle = 'rgba(110,116,128,0.7)';
  g.beginPath();
  for (const o of objectsAt(shot, f)) {   // (a block that moves, where it is at f)
    const [px, py, pz] = o.pos || [0, 0, 0];
    const [sx, sy, sz] = o.size || [1, 1, 1];
    const c = [[-1, -1, -1], [1, -1, -1], [1, 1, -1], [-1, 1, -1], [-1, -1, 1], [1, -1, 1], [1, 1, 1], [-1, 1, 1]]
      .map(([a, b, d]) => [px + (a * sx) / 2, py + (b * sy) / 2 + sy / 2, pz + (d * sz) / 2]);
    for (const [i, j] of [[0, 1], [1, 2], [2, 3], [3, 0], [4, 5], [5, 6], [6, 7], [7, 4], [0, 4], [1, 5], [2, 6], [3, 7]]) seg(c[i], c[j]);
  }
  g.stroke();
  g.restore();
}
