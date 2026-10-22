// Scene drawing for the rig viewport: floor, layout blocks (and how they hide a figure), shadows, motion
// paths, the staging-camera gizmo and the joint handles. Mannequins come from rig3d.drawMannequins.
// Every function draws in "view space": a W x H pixel space shared with rig3d.project. Look and shading
// follow animator/guide.py so the viewport and the pose guide agree.
import { COLORS, apply, bones, cameraAt, cameraBasis, diamond, evaluatePose, focalPx, project, rotY, sideOf, solve } from './rig3d.js';
import { clamp, depthOf, hull, projPoly, projSeg, rad, v3 } from './viewport-math.js';

const LIGHT = v3.norm([-0.406, 0.767, 0.496]);   // same light as the pose guide: upper left, in front

export function hexRgb(hex) {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex || '');
  const n = m ? parseInt(m[1], 16) : 0x9aa0a6;
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}
const rgba = (c, a = 1, k = 1) => `rgba(${Math.min(255, c[0] * k) | 0},${Math.min(255, c[1] * k) | 0},${Math.min(255, c[2] * k) | 0},${a})`;

// Floor ---------------------------------------------------------------------------------------------
// The floor is a little darker toward the horizon, like the guide: a vertical gradient below the
// horizon line whose tone follows the ground distance seen at each screen row.
export function drawFloorTone(g, V, o) {
  const cam = V.cam, b = V.basis, camH = cam.pos[1];
  if (camH <= 0.02) return;
  const focal = focalPx(cam, V.H);
  const tone = (sy) => {
    const dy = -(sy - V.H / 2) / focal;
    const d = [0, 1, 2].map((i) => b.fwd[i] + b.up[i] * dy);
    if (d[1] >= -1e-6) return 1;
    return clamp((camH * Math.hypot(d[0], d[2]) / -d[1] - 4) / 56, 0, 1) ** 0.8;
  };
  const mix = (t) => rgba(o.near.map((c, i) => c + (o.far[i] - c) * t));
  if (Math.abs(b.up[1]) < 0.03) {   // looking straight down: the floor fills the view
    g.fillStyle = mix(0.2); g.fillRect(o.x0, o.y0, o.x1 - o.x0, o.y1 - o.y0);
    return;
  }
  const yh = V.H / 2 + (focal * b.fwd[1]) / b.up[1];
  const top = Math.max(yh, o.y0);
  if (o.y1 <= top) return;
  const end = Math.max(o.y1, yh + 1), span = end - yh;
  const grad = g.createLinearGradient(0, yh, 0, end);
  for (let i = 0; i <= 32; i++) {
    const u = (i / 32) ** 2;
    grad.addColorStop(u, mix(tone(yh + span * Math.max(u, 1e-4))));
  }
  g.fillStyle = grad; g.fillRect(o.x0, top, o.x1 - o.x0, o.y1 - top);
}

// Grid lines every 0.5 m (a stronger line each meter), each fading with distance.
export function drawFloor(g, V, o) {
  const n = Math.round(o.extent / 0.5);
  const fade = (z) => Math.min(1, Math.max(0.08, 1.25 - z / o.fade));
  const [r, gg, b] = o.rgb;
  const line = (a, c, alpha, width) => {
    const s = projSeg(V.cam, V.basis, a, c, V.W, V.H);
    if (!s) return;
    const grad = g.createLinearGradient(s[0][0], s[0][1], s[1][0], s[1][1]);
    grad.addColorStop(0, `rgba(${r},${gg},${b},${alpha * fade(s[0][2])})`);
    grad.addColorStop(1, `rgba(${r},${gg},${b},${alpha * fade(s[1][2])})`);
    g.strokeStyle = grad; g.lineWidth = width;
    g.beginPath(); g.moveTo(s[0][0], s[0][1]); g.lineTo(s[1][0], s[1][1]); g.stroke();
  };
  g.save();
  for (let i = -n; i <= n; i++) {
    const c = i * 0.5, major = i % 2 === 0;
    const alpha = major ? o.aMajor : o.aMinor;
    line([c, 0, -o.extent], [c, 0, o.extent], alpha, o.px);
    line([-o.extent, 0, c], [o.extent, 0, c], alpha, o.px);
  }
  if (o.axes) {
    const axis = (a, c, col) => { const s = projSeg(V.cam, V.basis, a, c, V.W, V.H); if (s) { g.beginPath(); g.moveTo(s[0][0], s[0][1]); g.lineTo(s[1][0], s[1][1]); g.strokeStyle = col; g.lineWidth = 1.5 * o.px; g.stroke(); } };
    axis([-o.extent, 0.001, 0], [o.extent, 0.001, 0], o.axisX); axis([0, 0.001, -o.extent], [0, 0.001, o.extent], o.axisZ);
  }
  g.restore();
}

// Layout blocks -------------------------------------------------------------------------------------
function boxFaces(ob) {
  const [w, h, d] = ob.size;
  const x = w / 2, z = d / 2;
  const P = (sx, sy, sz) => [sx * x, sy * h, sz * z];
  return [
    { n: [1, 0, 0], pts: [P(1, 0, -1), P(1, 0, 1), P(1, 1, 1), P(1, 1, -1)] },
    { n: [-1, 0, 0], pts: [P(-1, 0, 1), P(-1, 0, -1), P(-1, 1, -1), P(-1, 1, 1)] },
    { n: [0, 1, 0], pts: [P(-1, 1, -1), P(1, 1, -1), P(1, 1, 1), P(-1, 1, 1)] },
    { n: [0, -1, 0], pts: [P(-1, 0, 1), P(1, 0, 1), P(1, 0, -1), P(-1, 0, -1)] },
    { n: [0, 0, 1], pts: [P(-1, 0, 1), P(1, 0, 1), P(1, 1, 1), P(-1, 1, 1)] },
    { n: [0, 0, -1], pts: [P(1, 0, -1), P(-1, 0, -1), P(-1, 1, -1), P(1, 1, -1)] },
  ];
}

function cylinderFaces(ob, seg = 32) {
  const [w, h, d] = ob.size;
  const rx = w / 2, rz = d / 2;
  const ring = (y) => Array.from({ length: seg }, (_, i) => [rx * Math.cos((i / seg) * Math.PI * 2), y, rz * Math.sin((i / seg) * Math.PI * 2)]);
  const lo = ring(0), hi = ring(h);
  const faces = lo.map((_, i) => {
    const j = (i + 1) % seg, am = ((i + 0.5) / seg) * Math.PI * 2;
    return { n: v3.norm([Math.cos(am) / rx, 0, Math.sin(am) / rz]), pts: [lo[i], lo[j], hi[j], hi[i]], side: true };
  });
  faces.push({ n: [0, 1, 0], pts: hi.slice().reverse(), cap: true }, { n: [0, -1, 0], pts: lo, cap: true });
  return faces;
}

export const sortBlocks = (V, objects) => objects
  .map((ob) => ({ ob, z: depthOf(V.cam, V.basis, [ob.pos[0], ob.pos[1] + ob.size[1] / 2, ob.pos[2]]) }))
  .sort((a, b) => b.z - a.z).map((x) => x.ob);

// Paint one block. Returns its screen outline (view space) for picking, or null when it is not visible.
export function drawBlock(g, V, ob, o) {
  const base = hexRgb(ob.color);
  const edge = rgba(base, 1, 0.45);
  const R = rotY(ob.rot_y || 0);
  const toWorld = (l) => { const r = apply(R, l); return [ob.pos[0] + r[0], ob.pos[1] + r[1], ob.pos[2] + r[2]]; };
  let outline = [];
  if (ob.shape === 'sphere') {
    const c = [ob.pos[0], ob.pos[1] + ob.size[1] / 2, ob.pos[2]];
    const pc = project(V.cam, c, V.W, V.H, V.basis);
    if (!pc) return null;
    const r = (((ob.size[0] + ob.size[1] + ob.size[2]) / 6) * focalPx(V.cam, V.H)) / pc[2];
    const grad = g.createRadialGradient(pc[0] - r * 0.35, pc[1] - r * 0.4, r * 0.1, pc[0], pc[1], r);
    grad.addColorStop(0, rgba(base, 1, 1.18)); grad.addColorStop(0.7, rgba(base, 1, 0.9)); grad.addColorStop(1, rgba(base, 1, 0.66));
    g.beginPath(); g.arc(pc[0], pc[1], r, 0, Math.PI * 2); g.fillStyle = grad; g.fill();
    g.strokeStyle = edge; g.lineWidth = 1.5 * o.px; g.stroke();
    outline = Array.from({ length: 16 }, (_, i) => [pc[0] + r * Math.cos((i / 16) * 6.2832), pc[1] + r * Math.sin((i / 16) * 6.2832)]);
  } else {
    const faces = ob.shape === 'cylinder' ? cylinderFaces(ob) : boxFaces(ob);
    const visible = faces.map((f) => {
      const wp = f.pts.map(toWorld);
      const n = apply(R, f.n);
      return v3.dot(n, v3.sub(V.cam.pos, v3.avg(wp))) > 0 ? { f, wp, n } : null;
    });
    for (const item of visible) {
      if (!item) continue;
      const sp = projPoly(V.cam, V.basis, item.wp, V.W, V.H);
      if (!sp) continue;
      const col = rgba(base, 1, 0.62 + 0.38 * Math.max(0, v3.dot(item.n, LIGHT)));
      g.beginPath(); sp.forEach((p, i) => (i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1]))); g.closePath();
      g.fillStyle = col; g.fill();
      g.strokeStyle = item.f.side ? col : edge; g.lineWidth = (item.f.side ? 0.8 : 1.2) * o.px; g.lineJoin = 'round'; g.stroke();
    }
    if (ob.shape === 'cylinder') {
      // Rims of the visible sides plus the silhouette lines.
      const sides = visible.slice(0, visible.length - 2);
      g.strokeStyle = edge; g.lineWidth = 1.2 * o.px; g.beginPath();
      sides.forEach((it, i) => {
        if (!it) return;
        const prev = sides[(i + sides.length - 1) % sides.length], next = sides[(i + 1) % sides.length];
        const seg = (a, b) => { const s = projSeg(V.cam, V.basis, it.wp[a], it.wp[b], V.W, V.H); if (s) { g.moveTo(s[0][0], s[0][1]); g.lineTo(s[1][0], s[1][1]); } };
        seg(0, 1); seg(3, 2);
        if (!prev) seg(0, 3);
        if (!next) seg(1, 2);
      });
      g.stroke();
    }
    const corners = faces.flatMap((f) => f.pts.map(toWorld)).map((p) => project(V.cam, p, V.W, V.H, V.basis)).filter(Boolean);
    outline = hull(corners.map((p) => [p[0], p[1]]));
  }
  if (o.selectedId === ob.id && outline.length > 2) {
    g.beginPath(); outline.forEach((p, i) => (i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1]))); g.closePath();
    g.strokeStyle = o.accent; g.lineWidth = 2.2 * o.px; g.lineJoin = 'round'; g.setLineDash([6 * o.px, 3 * o.px]); g.stroke(); g.setLineDash([]);
  }
  return outline.length > 2 ? outline : null;
}

// All blocks, far to near. Returns the hit outlines for picking.
export function drawBlocks(g, V, ordered, o) {
  const hits = [];
  for (const ob of ordered) {
    const poly = drawBlock(g, V, ob, o);
    if (poly) hits.push({ id: ob.id, poly });
  }
  return hits;
}

// Distance along the unit ray (o, d) to where it enters the block; Infinity when it misses (as guide.py does).
function quad(A, B, C, t0, t1) {
  const disc = B * B - 4 * A * C;
  if (!(A > 1e-12) || !(disc > 0)) return Infinity;
  const s = Math.sqrt(disc);
  const lo = Math.max(t0, (-B - s) / (2 * A)), hi = Math.min(t1, (-B + s) / (2 * A));
  return lo > 0 && lo < hi ? lo : Infinity;
}
export function blockEntry(ob, o, d) {
  const [w, h, dp] = ob.size.map((v) => Math.max(Math.abs(v), 1e-3));
  const Rinv = rotY(-(ob.rot_y || 0));
  const lo = apply(Rinv, [o[0] - ob.pos[0], o[1] - ob.pos[1], o[2] - ob.pos[2]]), ld = apply(Rinv, d);
  const hx = w / 2, hy = h / 2, hz = dp / 2;
  if (ob.shape === 'sphere') {
    const oo = [lo[0] / hx, lo[1] / hy - 1, lo[2] / hz], dd = [ld[0] / hx, ld[1] / hy, ld[2] / hz];
    return quad(v3.dot(dd, dd), 2 * v3.dot(dd, oo), v3.dot(oo, oo) - 1, -Infinity, Infinity);
  }
  let t0 = -Infinity, t1 = Infinity;
  const slab = (k, mn, mx) => {
    const dk = Math.abs(ld[k]) < 1e-12 ? 1e-12 : ld[k];
    const ta = (mn - lo[k]) / dk, tb = (mx - lo[k]) / dk;
    t0 = Math.max(t0, Math.min(ta, tb)); t1 = Math.min(t1, Math.max(ta, tb));
  };
  slab(1, 0, 2 * hy);
  if (ob.shape === 'cylinder') {
    const oo = [lo[0] / hx, lo[2] / hz], dd = [ld[0] / hx, ld[2] / hz];
    return quad(dd[0] * dd[0] + dd[1] * dd[1], 2 * (dd[0] * oo[0] + dd[1] * oo[1]), oo[0] * oo[0] + oo[1] * oo[1] - 1, t0, t1);
  }
  slab(0, -hx, hx); slab(2, -hz, hz);
  return t0 > 0 && t0 < t1 ? t0 : Infinity;
}

// How a block hides a figure. Blocks are painted first; then, while a figure is painted far to near,
// every block that hides some of its parts is painted again at the right moment (clipped to those parts)
// so it covers them but not the parts in front of it. A part is hidden by a block when a camera ray
// through it enters the block first (the same test guide.py uses, sampled at a few points per part).
// Returns an `interleave` callback for rig3d.drawMannequins.
export function blockOccluders(V, ordered, paint, margin) {
  const eye = V.cam.pos;
  return (drawn) => {
    const samples = drawn.map((d) => (d.b.kind === 'bone'
      ? { pts: [0.2, 0.5, 0.8].map((t) => v3.lerp(d.b.a, d.b.b, t)), r: d.b.radius }
      : { pts: [d.b.center], r: Math.max(...d.b.radii) }));
    const out = [];
    let prev = 0;
    for (const ob of ordered) {
      const rel = samples.map((s) => {
        let over = 0, under = 0;
        for (const p of s.pts) {
          const ray = v3.sub(p, eye), dist = v3.len(ray);
          const t = blockEntry(ob, eye, v3.mul(ray, 1 / (dist || 1)));
          if (t === Infinity) continue;
          if (t < dist - 0.6 * s.r) over++; else under++;
        }
        return over > under ? 1 : under > 0 ? -1 : 0;     // 1: the block hides this part, -1: the part is in front
      });
      const covered = rel.flatMap((r, i) => (r === 1 ? [i] : []));
      if (!covered.length) continue;
      // Best moment to repaint: fewest parts painted on the wrong side of the block.
      let cost = covered.length, best = cost, at = 0;
      for (let k = 1; k <= drawn.length; k++) {
        cost += (rel[k - 1] === -1 ? 1 : 0) - (rel[k - 1] === 1 ? 1 : 0);
        if (cost < best) { best = cost; at = k; }
      }
      at = Math.max(at, prev); prev = at;
      out.push({ at, draw: (g) => {
        g.save(); g.beginPath();
        for (const i of covered) {
          const d = drawn[i];
          const m = margin + (d.b.kind === 'bone' ? d.r : Math.max(d.r, d.ry));
          const pts = d.b.kind === 'bone' ? [d.pa, d.pb] : [d.pc];
          const x0 = Math.min(...pts.map((p) => p[0])) - m, x1 = Math.max(...pts.map((p) => p[0])) + m;
          const y0 = Math.min(...pts.map((p) => p[1])) - m, y1 = Math.max(...pts.map((p) => p[1])) + m;
          g.rect(x0, y0, x1 - x0, y1 - y0);
        }
        g.clip(); paint(g, ob); g.restore();
      } });
    }
    return out;
  };
}

// Characters ------------------------------------------------------------------------------------------
export function drawShadow(g, V, rig, member, pose, o) {
  const world = solve(rig, pose, member.body);
  const h = member.body?.height_m ?? 1.7;
  const c = world.pelvis.pos, r = 0.22 * h;
  const pts = Array.from({ length: 24 }, (_, i) => [c[0] + r * 1.25 * Math.cos((i / 24) * 6.2832), 0.002, c[2] + r * 1.25 * Math.sin((i / 24) * 6.2832)]);
  const sp = projPoly(V.cam, V.basis, pts, V.W, V.H);
  if (!sp) return;
  g.beginPath(); sp.forEach((p, i) => (i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1]))); g.closePath();
  g.fillStyle = o.shadow; g.fill();
}

// Soft halo behind the selected character so it stands out among several.
// The glow hugs each bone's diamond: one stroked outline of the projected hexagon (the union of all outlines in a
// single stroke, so overlaps do not stack up) and a ring around the head. It sits behind the figure, which hides the
// inner half of the stroke.
export function drawHalo(g, V, rig, member, pose, o) {
  const world = solve(rig, pose, member.body);
  const focal = focalPx(V.cam, V.H);
  g.save(); g.lineJoin = 'round'; g.strokeStyle = o.color; g.lineWidth = o.grow * 1.8;
  g.beginPath();
  for (const b of bones(rig, world, member.body)) {
    if (b.kind === 'bone') {
      const D = diamond(b.a, b.b, b.radius, b.rot, b.girth);
      const pts = D && [D.P, D.C, ...D.Q].map((p) => project(V.cam, p, V.W, V.H, V.basis));
      if (!pts || !pts.every(Boolean)) continue;
      hull(pts.map((p) => [p[0], p[1]])).forEach((p, i) => (i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1])));
      g.closePath();
    } else {
      const pc = project(V.cam, b.center, V.W, V.H, V.basis);
      if (!pc) continue;
      g.moveTo(pc[0] + (b.radii[0] * focal) / pc[2], pc[1]);
      g.ellipse(pc[0], pc[1], (b.radii[0] * focal) / pc[2], (b.radii[1] * focal) / pc[2], 0, 0, 6.2832);
    }
  }
  g.stroke();
  g.restore();
}

// Joint handle positions and name-tag anchors in view space.
export function jointPoints(V, rig, member, pose) {
  const world = solve(rig, pose, member.body);
  const out = [];
  for (const name of rig.posable) {
    const p = project(V.cam, world[name].pos, V.W, V.H, V.basis);
    if (p) out.push({ name, x: p[0], y: p[1], z: p[2], side: sideOf(name) });
  }
  const h = member.body?.height_m ?? 1.7;
  const tag = project(V.cam, [world.head.pos[0], world.head.pos[1] + 0.2 * h, world.head.pos[2]], V.W, V.H, V.basis);
  return { joints: out, tag, world };
}

export function dotColor(side) {
  const c = COLORS[side];
  return `rgb(${c[0]},${c[1]},${c[2]})`;
}

// Where a character goes over time: the floor path with a dot on every pose key.
export function drawMotionPath(g, V, member, shot, o) {
  const keys = member.keys || [];
  if (keys.length < 2) return;
  const last = shot.duration - 1;
  const pts = [];
  for (let f = 0; f <= last; f += 2) pts.push(evaluatePose(keys, f).root.pos);
  pts.push(evaluatePose(keys, last).root.pos);
  g.save(); g.strokeStyle = o.color; g.lineWidth = 1.6 * o.px; g.setLineDash([5 * o.px, 4 * o.px]); g.lineCap = 'round';
  g.beginPath();
  let pen = false;
  for (let i = 1; i < pts.length; i++) {
    const s = projSeg(V.cam, V.basis, [pts[i - 1][0], 0.004, pts[i - 1][2]], [pts[i][0], 0.004, pts[i][2]], V.W, V.H);
    if (s) { if (!pen) g.moveTo(s[0][0], s[0][1]); g.lineTo(s[1][0], s[1][1]); pen = true; } else pen = false;
  }
  g.stroke(); g.setLineDash([]); g.fillStyle = o.color;
  for (const k of keys) {
    const p = project(V.cam, [k.root.pos[0], 0.004, k.root.pos[2]], V.W, V.H, V.basis);
    if (p) { g.beginPath(); g.arc(p[0], p[1], 2.6 * o.px, 0, 6.2832); g.fill(); }
  }
  g.restore();
}

// Staging camera ---------------------------------------------------------------------------------------
export function drawFrustum(g, V, stag, aspect, o) {
  const sb = cameraBasis(stag);
  const d = o.depth;
  const hh = d * Math.tan(rad(stag.fov) / 2), hw = hh * aspect;
  const c = v3.add(stag.pos, v3.mul(sb.fwd, d));
  const at = (sx, sy) => v3.add(c, v3.add(v3.mul(sb.right, sx * hw), v3.mul(sb.up, sy * hh)));
  const P = [at(-1, 1), at(1, 1), at(1, -1), at(-1, -1)];
  const quadPts = projPoly(V.cam, V.basis, P, V.W, V.H);
  g.save(); g.lineJoin = 'round'; g.lineCap = 'round';
  if (quadPts) {
    g.beginPath(); quadPts.forEach((p, i) => (i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1]))); g.closePath();
    g.fillStyle = o.fill; g.fill();
  }
  g.strokeStyle = o.color; g.lineWidth = 1.5 * o.px; g.beginPath();
  const line = (a, b) => { const s = projSeg(V.cam, V.basis, a, b, V.W, V.H); if (s) { g.moveTo(s[0][0], s[0][1]); g.lineTo(s[1][0], s[1][1]); } };
  P.forEach((p, i) => { line(stag.pos, p); line(p, P[(i + 1) % 4]); });
  line(at(-0.3, 1.02), at(0, 1.4)); line(at(0.3, 1.02), at(0, 1.4));
  g.stroke();
  g.setLineDash([3 * o.px, 4 * o.px]); g.globalAlpha = 0.6; g.beginPath(); line(stag.pos, stag.target); g.stroke();
  g.restore();
  const pp = project(V.cam, stag.pos, V.W, V.H, V.basis);
  const pt = project(V.cam, stag.target, V.W, V.H, V.basis);
  if (pt) { g.save(); g.strokeStyle = o.color; g.lineWidth = 1.4 * o.px; const r = 4 * o.px; g.beginPath(); g.moveTo(pt[0] - r, pt[1]); g.lineTo(pt[0] + r, pt[1]); g.moveTo(pt[0], pt[1] - r); g.lineTo(pt[0], pt[1] + r); g.stroke(); g.restore(); }
  return pp;
}

export function drawCameraPath(g, V, shot, o) {
  const keys = shot.camera3d?.keys || [];
  if (keys.length < 2) return;
  const last = shot.duration - 1;
  g.save(); g.strokeStyle = o.color; g.lineWidth = 1.2 * o.px; g.setLineDash([2 * o.px, 4 * o.px]); g.beginPath();
  let prev = cameraAt(shot, 0).pos, pen = false;
  for (let f = 2; f <= last + 1; f += 2) {
    const cur = cameraAt(shot, Math.min(f, last)).pos;
    const s = projSeg(V.cam, V.basis, prev, cur, V.W, V.H);
    if (s) { if (!pen) g.moveTo(s[0][0], s[0][1]); g.lineTo(s[1][0], s[1][1]); pen = true; } else pen = false;
    prev = cur;
  }
  g.stroke(); g.setLineDash([]); g.fillStyle = o.color;
  for (const k of keys) {
    const p = project(V.cam, k.pos, V.W, V.H, V.basis);
    if (p) g.fillRect(p[0] - 2.5 * o.px, p[1] - 2.5 * o.px, 5 * o.px, 5 * o.px);
  }
  g.restore();
}

// Orientation widget (orbit view): world axes as seen from the orbit camera.
export function drawAxes(g, x, y, basis, T) {
  const L = 26;
  g.save(); g.font = '600 10px system-ui, sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle'; g.lineCap = 'round';
  const axes = [['X', [1, 0, 0], T.axisX], ['Y', [0, 1, 0], '#2f9e62'], ['Z', [0, 0, 1], T.axisZ]]
    .map(([n, v, c]) => ({ n, c, sx: v3.dot(v, basis.right), sy: -v3.dot(v, basis.up), depth: v3.dot(v, basis.fwd) }))
    .sort((a, b) => b.depth - a.depth);
  for (const a of axes) {
    g.strokeStyle = a.c; g.lineWidth = 2; g.beginPath(); g.moveTo(x, y); g.lineTo(x + a.sx * L, y + a.sy * L); g.stroke();
    g.fillStyle = a.c; g.beginPath(); g.arc(x + a.sx * (L + 7), y + a.sy * (L + 7), 7, 0, 6.2832); g.fill();
    g.fillStyle = '#fff'; g.fillText(a.n, x + a.sx * (L + 7), y + a.sy * (L + 7) + 0.5);
  }
  g.restore();
}
