// What the Motion tools draw in the viewport: the path laid on the floor, the planned footsteps (left foot blue, right foot red, the
// same colors as the joint dots), the way a character will face, the block or floor to sit on, and the arc of a jump. Everything draws
// in "view space" like viewport-scene.js: a W x H pixel space shared with rig3d.project; `px` is the size of one screen pixel there.
// The floor parts lie under the figures and blocks (drawFloor); the parts that stand in the air or over a block (drawOver) go on top.
import { COLORS, project } from './rig3d.js';
import { projPoly, projSeg, rad } from './viewport-math.js';

const rgba = (c, a = 1) => `rgba(${c[0]},${c[1]},${c[2]},${a})`;
const FLOOR = 0.006;                     // just above the floor, so nothing fights with the grid
const at = (p, y = FLOOR) => [p[0], y, p[1]];
const fwdOf = (yaw) => [Math.sin(rad(yaw)), Math.cos(rad(yaw))];
const leftOf = (yaw) => [Math.cos(rad(yaw)), -Math.sin(rad(yaw))];

// A polyline on the floor, near-plane clipped, as one path.
function trace(g, V, pts3, close = false) {
  let pen = false;
  const n = pts3.length - (close ? 0 : 1);
  for (let i = 0; i < n; i++) {
    const s = projSeg(V.cam, V.basis, pts3[i], pts3[(i + 1) % pts3.length], V.W, V.H);
    if (s) { if (!pen) g.moveTo(s[0][0], s[0][1]); g.lineTo(s[1][0], s[1][1]); pen = true; } else pen = false;
  }
}
function stroke(g, V, pts3, width, color, { dash, close, cap = 'round' } = {}) {
  g.save(); g.lineCap = cap; g.lineJoin = 'round'; g.lineWidth = width; g.strokeStyle = color;
  g.setLineDash(dash || []);
  g.beginPath(); trace(g, V, pts3, close); g.stroke(); g.restore();
}
function fill(g, V, pts3, color, edge, width = 1, dash) {
  const sp = projPoly(V.cam, V.basis, pts3, V.W, V.H);
  if (!sp) return null;
  g.save(); g.beginPath(); sp.forEach((p, i) => (i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1]))); g.closePath();
  if (color) { g.fillStyle = color; g.fill(); }
  if (edge) { g.strokeStyle = edge; g.lineWidth = width; g.lineJoin = 'round'; g.setLineDash(dash || []); g.stroke(); }
  g.restore();
  return sp;
}

// Points every `gap` meters along a polyline (the first half a gap in), each with the direction of the route there.
function along(route, gap) {
  const out = [];
  let next = gap * 0.5, walked = 0;
  for (let i = 1; i < route.length && out.length < 400; i++) {
    const a = route[i - 1], b = route[i], len = Math.hypot(b[0] - a[0], b[1] - a[1]);
    if (len < 1e-9) continue;
    const dir = [(b[0] - a[0]) / len, (b[1] - a[1]) / len];
    for (; next <= walked + len; next += gap) out.push({ p: [a[0] + dir[0] * (next - walked), a[1] + dir[1] * (next - walked)], dir });
    walked += len;
  }
  return out;
}

// A foot on the floor: the sole outline from heel to toes, a little wider than the mannequin's slim foot so it reads from afar.
function footShape(foot) {
  const w = Math.max(foot.width, 0.042), h = foot.heel, t = foot.tip;
  const half = [[-h, 0], [-h * 0.85, 0.55 * w], [-h * 0.3, 0.7 * w], [0.2 * t, 0.72 * w], [0.5 * t, 0.85 * w], [0.78 * t, 1.0 * w], [0.95 * t, 0.65 * w], [t, 0]];
  return [...half, ...half.slice(1, -1).reverse().map(([u, v]) => [u, -v])];
}
export function footprint(step, foot) {
  const f = fwdOf(step.yaw), l = leftOf(step.yaw);
  return footShape(foot).map(([u, v]) => at([step.x + f[0] * u + l[0] * v, step.z + f[1] * u + l[1] * v]));
}

// Arrowhead lying on the floor at p, pointing along dir [x, z].
function arrow(p, dir, size) {
  const l = [dir[1], -dir[0]];
  return [at([p[0] + dir[0] * size, p[1] + dir[1] * size]), at([p[0] - dir[0] * size * 0.55 + l[0] * size * 0.7, p[1] - dir[1] * size * 0.55 + l[1] * size * 0.7]),
    at([p[0] - dir[0] * size * 0.55 - l[0] * size * 0.7, p[1] - dir[1] * size * 0.55 - l[1] * size * 0.7])];
}

// Under the figures ------------------------------------------------------------------------------------------------------------
// o: {px, accent: [r, g, b], halo (color behind lines), tool, m (the tool's state), plan (the studio's preview, or null), from [x, z]
// (where the character stands), yaw (the way it faces), hover [x, z] or null}
export function drawFloor(g, V, o) {
  const { px, accent, halo, m, plan, from } = o;
  if (!o.tool || !from) return;
  const line = rgba(accent, 0.95);
  if (o.tool === 'walk') {
    const route = plan?.path?.length > 1 ? plan.path : [from, ...(m.points || [])];
    if (route.length > 1) {
      stroke(g, V, route.map((p) => at(p)), 7.5 * px, halo);
      stroke(g, V, route.map((p) => at(p)), 3.6 * px, line);
      for (const a of along(route, 0.9)) {
        fill(g, V, arrow(a.p, a.dir, 0.11), halo, null);
        fill(g, V, arrow(a.p, a.dir, 0.085), rgba(accent, 1), null);
      }
    }
    if (!m.closed && o.hover && (m.points || []).length < 40) {   // the next stretch, to where the pointer is
      const last = (m.points || []).length ? m.points[m.points.length - 1] : from;
      stroke(g, V, [at(last), at(o.hover)], 2.4 * px, rgba(accent, 0.8), { dash: [6 * px, 5 * px] });
    }
  }
  if (plan?.footsteps && (o.tool === 'walk' || o.tool === 'turn')) {
    const foot = plan.foot || { heel: 0.077, tip: 0.187, width: 0.02 };
    for (const s of plan.footsteps) {
      const c = s.side === 'l' ? COLORS.left : COLORS.right;
      fill(g, V, footprint(s, foot), rgba(c, 0.62), rgba(c, 0.95), 1.4 * px);
    }
  }
  if (o.tool === 'turn') drawFacing(g, V, o);
  if (o.tool === 'sit' && m.seat?.kind === 'floor') {
    const c = plan?.hips ? [plan.hips[0], plan.hips[2]] : from;
    const ring = Array.from({ length: 28 }, (_, i) => at([c[0] + 0.32 * Math.cos((i / 28) * 6.2832), c[1] + 0.32 * Math.sin((i / 28) * 6.2832)]));
    fill(g, V, ring, rgba(accent, 0.2), line, 2 * px, [6 * px, 4 * px]);
  }
  if (o.tool === 'jump' && m.land) {
    stroke(g, V, [at(from), at(m.land)], 2.2 * px, rgba(accent, 0.75), { dash: [5 * px, 5 * px] });
    const ring = Array.from({ length: 28 }, (_, i) => at([m.land[0] + 0.3 * Math.cos((i / 28) * 6.2832), m.land[1] + 0.3 * Math.sin((i / 28) * 6.2832)]));
    fill(g, V, ring, rgba(accent, 0.2), line, 2 * px);
  }
  if ((o.tool === 'turn' || o.tool === 'jump') && o.hover) {   // where a click would land
    const ring = Array.from({ length: 20 }, (_, i) => at([o.hover[0] + 0.14 * Math.cos((i / 20) * 6.2832), o.hover[1] + 0.14 * Math.sin((i / 20) * 6.2832)]));
    fill(g, V, ring, null, rgba(accent, 0.8), 1.6 * px);
  }
}

// The way the character faces now (grey), and the way it will face (accent), joined by an arc on the floor.
function drawFacing(g, V, o) {
  const { px, accent, halo, from, yaw, m } = o;
  const to = m.face ? (m.face.toward ? Math.atan2(m.face.toward[0] - from[0], m.face.toward[1] - from[1]) * 180 / Math.PI : m.face.yaw) : null;
  const R = 0.7;
  const ray = (a, color, len) => {
    const d = fwdOf(a), tip = [from[0] + d[0] * len, from[1] + d[1] * len];
    stroke(g, V, [at(from), at(tip)], 6 * px, halo); stroke(g, V, [at(from), at(tip)], 3 * px, color);
    fill(g, V, arrow(tip, d, 0.13), color, halo, 1 * px);
  };
  ray(yaw, 'rgba(120,124,134,.95)', R);
  if (to == null) return;
  const d = ((to - yaw + 540) % 360) - 180;
  const arcPts = Array.from({ length: 25 }, (_, i) => { const a = rad(yaw + (d * i) / 24), r = R * 0.62; return at([from[0] + Math.sin(a) * r, from[1] + Math.cos(a) * r]); });
  stroke(g, V, arcPts, 5.5 * px, halo); stroke(g, V, arcPts, 2.6 * px, rgba(accent, 0.95));
  ray(to, rgba(accent, 1), R * 1.25);
  if (m.face.toward) stroke(g, V, [at(from), at(m.face.toward)], 1.6 * px, rgba(accent, 0.55), { dash: [4 * px, 5 * px] });
}

// On top of the figures ----------------------------------------------------------------------------------------------------------
// kit: {pill(text, x, y, opts), toCanvas(V, p), hover (what the pointer is over), width (of the picture)} from viewport.js; the numbers
// and labels are drawn in canvas pixels.
export function drawOver(g, V, o, kit) {
  const { accent, m, plan, from, blocks } = o;
  if (!o.tool || !from) return;
  const line = rgba(accent, 1);
  const spot = (p3) => { const s = project(V.cam, p3, V.W, V.H, V.basis); return s && kit.toCanvas(V, s); };
  g.save();
  if (o.tool === 'walk') {
    const pts = m.points || [];
    const s0 = spot(at(from));
    if (s0) { g.beginPath(); g.arc(s0[0], s0[1], 7, 0, 6.2832); g.fillStyle = '#fff'; g.fill(); g.lineWidth = 2.4; g.strokeStyle = line; g.stroke(); }
    pts.forEach((p, i) => {
      const s = spot(at(p));
      if (!s) return;
      const end = i === pts.length - 1;
      g.beginPath(); g.arc(s[0], s[1], end ? 10.5 : 9, 0, 6.2832); g.fillStyle = end ? line : '#fff'; g.fill(); g.lineWidth = 2.4; g.strokeStyle = line; g.stroke();
      g.fillStyle = end ? '#fff' : line; g.font = '700 11px system-ui, sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle'; g.fillText(String(i + 1), s[0], s[1] + 0.5);
    });
    const last = pts.length ? pts[pts.length - 1] : null, sl = last && spot(at(last));
    if (sl && plan) {   // the length, beside the last point: on the right when there is room for it there, else on the left
      const text = `${plan.length.toFixed(1)} m · ${plan.steps} steps`, room = sl[0] + 24 + text.length * 6.6 + 16 < (kit.width || 1e9) - 6;
      kit.pill(text, room ? sl[0] + 24 : sl[0] - 24, sl[1] - 3, { bg: 'rgba(24,25,30,.88)', fg: '#fff', font: 11, align: room ? 'left' : 'right', keep: true });
    }
  }
  if (o.tool === 'turn' && m.face?.toward) {
    const s = spot(at(m.face.toward));
    if (s) { g.beginPath(); g.arc(s[0], s[1], 6, 0, 6.2832); g.fillStyle = line; g.fill(); g.lineWidth = 2; g.strokeStyle = '#fff'; g.stroke(); }
  }
  // The block under the pointer is what a click would choose: lit up, with what the click does.
  const point = o.pointed;
  if (point?.type === 'block' && (o.tool === 'sit' || o.tool === 'turn') && !(o.tool === 'sit' && m.seat?.kind === 'block' && m.seat.id === point.id)) {
    const b = (blocks || []).find((x) => x.id === point.id), sp = b && projPoly(V.cam, V.basis, blockTop(b), V.W, V.H);
    if (sp) {
      const cp = sp.map((p) => kit.toCanvas(V, p));
      g.beginPath(); cp.forEach((p, i) => (i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1]))); g.closePath();
      g.fillStyle = rgba(accent, 0.14); g.fill(); g.setLineDash([5, 4]); g.lineWidth = 2; g.strokeStyle = rgba(accent, 0.8); g.stroke(); g.setLineDash([]);
      const cx = cp.reduce((a, p) => a + p[0], 0) / cp.length, cy = cp.reduce((a, p) => a + p[1], 0) / cp.length;
      kit.pill(`${o.tool === 'sit' ? 'Sit on' : 'Face'} “${b.name}”`, cx, cy, { bg: 'rgba(24,25,30,.88)', fg: '#fff', font: 11, keep: true });
    }
  }
  if (o.tool === 'sit' && m.seat?.kind === 'block') {
    const b = (blocks || []).find((x) => x.id === m.seat.id);
    if (b) {
      const top = blockTop(b);
      const sp = projPoly(V.cam, V.basis, top, V.W, V.H);
      if (sp) {
        const cp = sp.map((p) => kit.toCanvas(V, p));
        g.beginPath(); cp.forEach((p, i) => (i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1]))); g.closePath();
        g.fillStyle = rgba(accent, 0.28); g.fill(); g.setLineDash([7, 4]); g.lineWidth = 2.6; g.strokeStyle = line; g.stroke(); g.setLineDash([]);
      }
      if (plan?.hips) {
        const s = spot([plan.hips[0], b.pos[1] + b.size[1] + 0.004, plan.hips[2]]);
        if (s) { g.beginPath(); g.arc(s[0], s[1], 7, 0, 6.2832); g.fillStyle = plan.over_block === false ? '#d1453b' : line; g.fill(); g.lineWidth = 2; g.strokeStyle = '#fff'; g.stroke(); kit.pill(plan.over_block === false ? 'The hips would land here' : 'Hips land here', s[0], s[1] - 17, { bg: 'rgba(24,25,30,.88)', fg: '#fff', font: 11, keep: true }); }
      }
    }
  }
  if (o.tool === 'jump' && m.land) {
    const arc = plan?.arc || jumpArc(from, m.land, m.height);
    const pts = arc.map((p) => spot(p)).filter(Boolean);
    if (pts.length > 1) {
      g.lineCap = 'round'; g.lineJoin = 'round';
      g.beginPath(); pts.forEach((p, i) => (i ? g.lineTo(p[0], p[1]) : g.moveTo(p[0], p[1]))); g.lineWidth = 6; g.strokeStyle = o.halo; g.stroke();
      g.lineWidth = 3; g.strokeStyle = line; g.stroke();
      const top = arc.reduce((a, p) => (p[1] > a[1] ? p : a), arc[0]), st = spot(top), base = spot(at([top[0], top[2]]));
      if (st && base) {
        g.setLineDash([3, 4]); g.lineWidth = 1.6; g.strokeStyle = rgba(accent, 0.75); g.beginPath(); g.moveTo(base[0], base[1]); g.lineTo(st[0], st[1]); g.stroke(); g.setLineDash([]);
        g.beginPath(); g.arc(st[0], st[1], 5, 0, 6.2832); g.fillStyle = line; g.fill();
        kit.pill(`${m.height.toFixed(1)} m high`, st[0], st[1] - 16, { bg: 'rgba(24,25,30,.88)', fg: '#fff', font: 11, keep: true });
      }
    }
    const sl = spot(at(m.land));
    if (sl) kit.pill('Lands here', sl[0], sl[1] + 20, { bg: 'rgba(24,25,30,.88)', fg: '#fff', font: 11, keep: true });
  }
  g.restore();
}

// The arc of a jump before the studio has answered (the same parabola as animator/rig.py jump_arc): [x, lift, z] points.
export function jumpArc(a, b, height, n = 24) {
  return Array.from({ length: n + 1 }, (_, i) => { const u = i / n, s = 0.04 + 0.96 * u; return [a[0] + (b[0] - a[0]) * s, 4 * height * u * (1 - u), a[1] + (b[1] - a[1]) * s]; });
}

// The top face of a layout block as a polygon in the world (turned by rot_y about the vertical, like viewport-scene.js).
export function blockTop(b, seg = 28) {
  const [w, h, d] = b.size, y = b.pos[1] + h + 0.004, c = Math.cos(rad(b.rot_y || 0)), s = Math.sin(rad(b.rot_y || 0));
  const local = b.shape === 'box' || !b.shape
    ? [[-w / 2, -d / 2], [w / 2, -d / 2], [w / 2, d / 2], [-w / 2, d / 2]]
    : Array.from({ length: seg }, (_, i) => [(w / 2) * Math.cos((i / seg) * 6.2832), (d / 2) * Math.sin((i / seg) * 6.2832)]);
  return local.map(([lx, lz]) => [b.pos[0] + c * lx + s * lz, y, b.pos[2] - s * lx + c * lz]);
}
