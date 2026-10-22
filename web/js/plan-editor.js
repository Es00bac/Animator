// Floor-plan editor for the Environment workspace: an environment's `plan` (animator/plans.py) drawn top-down, in meters.
// Vanilla ES module, no build step; its styles are the "floor-plan editor" part of style.css.
//
//   mount(host, { asset, api, onSaved, aspect?, onDirty? }) -> controller
//     host     the element to fill (its contents are replaced; mounting again into it replaces the editor)
//     asset    the environment library item; its `plan` is edited, Save PATCHes /api/assets/{id} with {plan} and calls onSaved(updated)
//     api      web/js/api.js's `api` (get, patch, blobUrl)
//     aspect   width / height of the shots' frame, for the cameras' view cones (default 16/9)
//     onDirty  called with true or false when there are, or are no longer, unsaved edits
//   controller: { el, destroy(), save(), update(asset), isDirty(), getPlan(), undo(), redo(), select(ids), setTool(id), fit(), state }
//     update(asset) is for the host to hand over a newer copy of the asset (the director changed the plan): a clean editor shows it,
//     one with unsaved edits offers to load it; a save that would overwrite a plan changed elsewhere asks first.
//
// Plan coordinates: x to the right, z down the screen (toward the default camera), meters; y is height. A block's rot_y
// turns it counter-clockwise on screen (plans.py gives a wall rot_y = atan2(-dz, dx)), so a block [w, h, d] covers the
// rectangle w x d centered on its pos, with footprint axes (cos t, -sin t) for its width and (sin t, cos t) for its depth.
// What is drawn is what plans.blocks() stages: wall segments and blocks as those rectangles, a platform as its bounding box.
import { el, toast, modal } from './ui.js';

// ===== vocabulary ====================================================================================================
const LABEL = { wall: 'Wall', platform: 'Platform', block: 'Block', tree: 'Tree', rock: 'Rock', asteroid: 'Asteroid',
  floor: 'Floor', road: 'Road', water: 'Water', camera: 'Camera' };
const POLYGON = new Set(['platform', 'floor', 'road', 'water']);   // closed shapes of three points or more
const GROUND = new Set(['floor', 'road', 'water']);                // painted ground: never staged as blocks
const LINKABLE = new Set(['block', 'rock', 'tree']);               // plans.blocks() carries asset_id for these
const LIBRARY = [['prop', 'Props'], ['furniture', 'Furniture'], ['architecture', 'Architecture']];   // what a block can stand for (studio.draw_prop)
const SHAPES = [['box', 'Box'], ['cylinder', 'Cylinder'], ['sphere', 'Sphere']];
const SNAPS = [[0, 'Off'], [0.1, '0.1 m'], [0.25, '0.25 m'], [0.5, '0.5 m'], [1, '1 m']];
const SCALE = [0.25, 600];     // pixels per meter, smallest and largest
const MIN_SIDE = 0.05;         // smallest block side, meters
const PERSON_R = 0.25;         // a person seen from above is about 0.5 m across
const DEFAULTS = {
  wall: { height: 2.6, thickness: 0.15 }, platform: { height: 0.3 }, block: { w: 1, d: 1, h: 1, shape: 'box' },
  tree: { height: 6, crown: 1.8 }, rock: { w: 1.4, d: 1.2, h: 0.9 }, asteroid: { radius: 2, y: 2 }, camera: { fov: 35 },
};
const TOOLS = [
  { id: 'select', label: 'Select', key: 'V', icon: 'select', group: 'Edit',
    hint: 'Click to select, drag to move, drag a handle to reshape. Shift-click adds to the selection; drag empty space (or bare ground) to box-select.' },
  { id: 'wall', label: 'Wall', key: 'W', icon: 'wall', group: 'Build',
    hint: 'Click points along the wall. Double-click or Enter finishes; click the first point to close a room. Shift locks the angle, Esc cancels.' },
  { id: 'platform', label: 'Platform', key: 'P', icon: 'platform', group: 'Build',
    hint: 'Click the corners of a raised floor, stage or curb, or drag a rectangle. Enter or the first point closes it. Staged as its bounding box.' },
  { id: 'block', label: 'Block', key: 'B', icon: 'block', group: 'Build',
    hint: 'Drag a rectangle for a counter, table or car (a click makes a default block), then set height, rotation and library item.' },
  { id: 'tree', label: 'Tree', key: 'T', icon: 'tree', group: 'Scenery', hint: 'Click to plant a tree; drag outward to set the crown size.' },
  { id: 'rock', label: 'Rock', key: 'R', icon: 'rock', group: 'Scenery', hint: 'Click to place a rock, or drag its footprint.' },
  { id: 'asteroid', label: 'Asteroid', key: 'A', icon: 'asteroid', group: 'Scenery',
    hint: 'Click to place an asteroid in open space; drag outward to set its radius. Its height (y) is in the panel.' },
  { id: 'floor', label: 'Floor', key: 'F', icon: 'floor', group: 'Ground',
    hint: 'Click corners, or drag a rectangle, to tint a floor area. Ground is painted, not staged as blocks.' },
  { id: 'road', label: 'Road', key: 'S', icon: 'road', group: 'Ground',
    hint: 'Click corners, or drag a rectangle, to lay a road (S for street). Ground is painted, not staged as blocks.' },
  { id: 'water', label: 'Water', key: 'L', icon: 'water', group: 'Ground',
    hint: 'Click corners, or drag a rectangle, to mark water (L for lake). Ground is painted, not staged as blocks.' },
  { id: 'camera', label: 'Camera', key: 'C', icon: 'camera', group: 'Camera',
    hint: 'Click where the camera stands, drag toward what it looks at. The cone is its field of view.' },
];
const ICONS = {
  select: '<path d="M3.5 2.5l9 4.3-4 1.5-1.5 4z"/>',
  wall: '<path d="M2.5 13.5v-10h11"/><path d="M5.5 13.5v-7h8"/>',
  platform: '<path d="M2 9.5l6-3 6 3-6 3z"/><path d="M2 9.5v2l6 3 6-3v-2"/>',
  block: '<rect x="2.5" y="4.5" width="11" height="7" rx="1"/><path d="M2.5 14h11"/>',
  tree: '<circle cx="8" cy="6.2" r="4.2"/><path d="M8 10.4v3.6M6.2 14h3.6"/>',
  rock: '<path d="M2.5 11.5l1.6-5 3-2.8 4 1.3 2.4 3.6-1.4 3.4z"/>',
  asteroid: '<circle cx="8" cy="8" r="5.6"/><circle cx="6.1" cy="6.5" r="1.1"/><circle cx="9.8" cy="9.7" r="1.5"/>',
  floor: '<rect x="2.5" y="2.5" width="11" height="11" rx="1"/><path d="M8 2.5v11M2.5 8h11"/>',
  road: '<path d="M5.2 14L6.6 2M10.8 14L9.4 2"/><path d="M8 3.2v1.8M8 7.1v1.8M8 11v1.8"/>',
  water: '<path d="M2 5.5c1.5-1.3 2.5-1.3 4 0s2.5 1.3 4 0 2.5-1.3 4 0M2 10c1.5-1.3 2.5-1.3 4 0s2.5 1.3 4 0 2.5-1.3 4 0"/>',
  camera: '<rect x="1.8" y="4.5" width="9" height="7" rx="1.6"/><path d="M11 7.4l3.2-1.9v5L11 8.6z"/>',
  undo: '<path d="M3.5 6.5h6a3.4 3.4 0 0 1 0 6.8H6"/><path d="M6 3.6L3.2 6.5 6 9.4"/>',
  redo: '<path d="M12.5 6.5h-6a3.4 3.4 0 0 0 0 6.8H10"/><path d="M10 3.6l2.8 2.9L10 9.4"/>',
  fit: '<path d="M3 6V3h3M10 3h3v3M13 10v3h-3M6 13H3v-3"/>',
  plus: '<path d="M8 3v10M3 8h10"/>',
  minus: '<path d="M3 8h10"/>',
  trash: '<path d="M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.6 8.5h5.8l.6-8.5"/>',
  copy: '<rect x="5.5" y="5.5" width="8" height="8" rx="1.3"/><path d="M3 10.5V4.3A1.3 1.3 0 0 1 4.3 3H10.5"/>',
  save: '<path d="M3 3h8l2 2v8H3z"/><path d="M5.5 3v3.5H10V3M5.5 13V9.5h5V13"/>',
  person: '<circle cx="8" cy="5" r="2.2"/><path d="M3.5 14c.4-3 2.2-4.5 4.5-4.5s4.1 1.5 4.5 4.5"/>',
  x: '<path d="M4 4l8 8M12 4l-8 8"/>',
};
const NS = 'http://www.w3.org/2000/svg';
function icon(name, size = 16) {
  const s = document.createElementNS(NS, 'svg');
  s.setAttribute('viewBox', '0 0 16 16'); s.setAttribute('width', size); s.setAttribute('height', size);
  s.setAttribute('fill', 'none'); s.setAttribute('stroke', 'currentColor'); s.setAttribute('stroke-width', '1.5');
  s.setAttribute('stroke-linecap', 'round'); s.setAttribute('stroke-linejoin', 'round'); s.setAttribute('aria-hidden', 'true');
  s.classList.add('pe-ico');
  s.innerHTML = ICONS[name] || '';
  return s;
}
const prefs = {
  get(k, d) { try { const v = localStorage.getItem(`animator.plan.${k}`); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(`animator.plan.${k}`, JSON.stringify(v)); } catch { /* private mode */ } },
};

// ===== small math ====================================================================================================
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const r3 = (v) => Math.round(v * 1000) / 1000;
const num = (v, d = 0) => (v !== null && v !== '' && v !== undefined && Number.isFinite(+v) ? +v : d);
const fmt = (v, d = 2) => (Number.isFinite(+v) ? String(+(+v).toFixed(d)) : '');
const rad = (d) => (d * Math.PI) / 180;
const deg = (r) => (r * 180) / Math.PI;
const wrap180 = (a) => { const w = ((((a + 180) % 360) + 360) % 360) - 180; return w === -180 ? 180 : w; };
const wrapPi = (a) => Math.atan2(Math.sin(a), Math.cos(a));
const clone = (o) => JSON.parse(JSON.stringify(o));
const sortKeys = (v) => (Array.isArray(v) ? v.map(sortKeys)
  : v && typeof v === 'object' ? Object.fromEntries(Object.keys(v).sort().map((k) => [k, sortKeys(v[k])])) : v);
const stable = (v) => JSON.stringify(sortKeys(v ?? null));
const dist2 = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);

function segDist(x, z, a, b) {
  const dx = b[0] - a[0], dz = b[1] - a[1], l2 = dx * dx + dz * dz;
  const t = l2 ? clamp(((x - a[0]) * dx + (z - a[1]) * dz) / l2, 0, 1) : 0;
  return Math.hypot(x - (a[0] + t * dx), z - (a[1] + t * dz));
}
function inPoly(x, z, pts) {
  let inside = false;
  for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) {
    const [xi, zi] = pts[i], [xj, zj] = pts[j];
    if ((zi > z) !== (zj > z) && x < ((xj - xi) * (z - zi)) / (zj - zi) + xi) inside = !inside;
  }
  return inside;
}
function polyArea(pts) {
  let a = 0;
  for (let i = 0; i < pts.length; i++) { const p = pts[i], q = pts[(i + 1) % pts.length]; a += p[0] * q[1] - q[0] * p[1]; }
  return Math.abs(a) / 2;
}
function polyCenter(pts) {
  let a = 0, cx = 0, cz = 0;
  for (let i = 0; i < pts.length; i++) {
    const p = pts[i], q = pts[(i + 1) % pts.length], f = p[0] * q[1] - q[0] * p[1];
    a += f; cx += (p[0] + q[0]) * f; cz += (p[1] + q[1]) * f;
  }
  if (Math.abs(a) < 1e-9) { const b = pointBounds(pts); return [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2]; }
  return [cx / (3 * a), cz / (3 * a)];
}
function pointBounds(pts) {
  const xs = pts.map((p) => p[0]), zs = pts.map((p) => p[1]);
  return [Math.min(...xs), Math.min(...zs), Math.max(...xs), Math.max(...zs)];
}
const pathLength = (pts) => pts.slice(1).reduce((s, p, i) => s + dist2(pts[i], p), 0);

// ===== the plan: elements, cameras, and how each sits on the floor ==================================================
const isCam = (o) => !!o && o._id !== undefined;
const kindOf = (o) => (isCam(o) ? 'camera' : o.kind);
const idOf = (o) => (isCam(o) ? o._id : o.id);
// pos is [x, z] or [x, y, z]; a block's y is its base height.
const posOf = (o) => { const p = o.pos || [0, 0]; return p.length >= 3 ? [num(p[0]), num(p[2])] : [num(p[0]), num(p[1])]; };
const setPos = (o, x, z) => { const p = o.pos || [0, 0]; o.pos = p.length >= 3 ? [r3(x), p[1], r3(z)] : [r3(x), r3(z)]; };
const baseY = (o) => (o.pos && o.pos.length >= 3 ? num(o.pos[1]) : 0);
const sizeOf = (o) => { const s = o.size || []; return [num(s[0], 1), num(s[1], 1), num(s[2], 1)]; };
const shapeOf = (o) => o.shape || (o.kind === 'rock' ? 'sphere' : 'box');
function frameOf(o) {
  const [x, z] = posOf(o), s = sizeOf(o), t = rad(num(o.rot_y));
  return { x, z, w: s[0], d: s[2], c: Math.cos(t), s: Math.sin(t) };
}
const toFrame = (f, x, z) => [(x - f.x) * f.c - (z - f.z) * f.s, (x - f.x) * f.s + (z - f.z) * f.c];
const frameToWorld = (f, lx, lz) => [f.x + lx * f.c + lz * f.s, f.z - lx * f.s + lz * f.c];
const CORNERS = [[-1, -1], [1, -1], [1, 1], [-1, 1]];
const cornersOf = (f) => CORNERS.map(([kx, kz]) => frameToWorld(f, (kx * f.w) / 2, (kz * f.d) / 2));
const isClosedWall = (o) => { const p = o.points || []; return o.kind === 'wall' && p.length >= 4 && dist2(p[0], p[p.length - 1]) < 1e-6; };
const wallThickness = (o) => num(o.thickness, DEFAULTS.wall.thickness);
function stagedBlocks(elements) {   // how many layout blocks plans.blocks() makes of these elements
  let n = 0;
  for (const e of elements) {
    if (e.kind === 'wall') { const p = e.points || []; for (let i = 0; i + 1 < p.length; i++) if (dist2(p[i], p[i + 1]) >= 1e-3) n++; }
    else if (e.kind === 'platform') n += (e.points || []).length >= 3 ? 1 : 0;
    else if (e.kind === 'tree') n += 2;   // trunk and crown
    else if (!GROUND.has(e.kind)) n++;
  }
  return n;
}
function wallQuad(a, b, t) {
  const dx = b[0] - a[0], dz = b[1] - a[1], l = Math.hypot(dx, dz) || 1, nx = (-dz / l) * (t / 2), nz = (dx / l) * (t / 2);
  return [[a[0] + nx, a[1] + nz], [b[0] + nx, b[1] + nz], [b[0] - nx, b[1] - nz], [a[0] - nx, a[1] - nz]];
}
function camGeom(c, aspect) {
  const px = c.pos[0], pz = c.pos[2], tx = c.target[0], tz = c.target[2], d = Math.hypot(tx - px, tz - pz);
  const half = Math.min(Math.atan(Math.tan(rad(c.fov) / 2) * aspect), rad(85));   // fov is vertical; the plan shows the width
  return { px, pz, tx, tz, d, a: d > 1e-6 ? Math.atan2(tz - pz, tx - px) : -Math.PI / 2, half, len: clamp(d, 1, 60) };
}
function boundsOf(o) {   // [x0, z0, x1, z1] in meters
  const k = kindOf(o);
  if (k === 'wall' || POLYGON.has(k)) {
    const pts = o.points && o.points.length ? o.points : [[0, 0]], b = pointBounds(pts), t = k === 'wall' ? wallThickness(o) / 2 : 0;
    return [b[0] - t, b[1] - t, b[2] + t, b[3] + t];
  }
  if (k === 'block' || k === 'rock') return pointBounds(cornersOf(frameOf(o)));
  if (k === 'camera') return [Math.min(o.pos[0], o.target[0]), Math.min(o.pos[2], o.target[2]), Math.max(o.pos[0], o.target[0]), Math.max(o.pos[2], o.target[2])];
  const [x, z] = posOf(o), r = k === 'tree' ? num(o.crown, DEFAULTS.tree.crown) : num(o.radius, DEFAULTS.asteroid.radius);
  return [x - r, z - r, x + r, z + r];
}
function hitShape(o, x, z, tol, loose = false) {   // is the point on this item? (tol in meters)
  const k = kindOf(o);
  if (k === 'wall') {
    const pts = o.points || [], t = Math.max(wallThickness(o) / 2, tol);
    for (let i = 0; i + 1 < pts.length; i++) if (segDist(x, z, pts[i], pts[i + 1]) <= t) return true;
    return false;
  }
  if (POLYGON.has(k)) {
    const pts = o.points || [];
    if (pts.length >= 3 && inPoly(x, z, pts)) return true;
    for (let i = 0; i < pts.length; i++) if (segDist(x, z, pts[i], pts[(i + 1) % pts.length]) <= tol) return true;
    return false;
  }
  if (k === 'block' || k === 'rock') {
    const f = frameOf(o), [lx, lz] = toFrame(f, x, z), hw = f.w / 2 + tol, hd = f.d / 2 + tol;
    return shapeOf(o) === 'box' ? Math.abs(lx) <= hw && Math.abs(lz) <= hd : (lx / hw) ** 2 + (lz / hd) ** 2 <= 1;
  }
  if (k === 'tree') {   // the trunk and the middle of the crown; the whole crown only when asked, so what lies under it stays reachable
    const c = num(o.crown, DEFAULTS.tree.crown), [px, pz] = posOf(o);
    return Math.hypot(x - px, z - pz) <= Math.max(loose ? c : Math.min(c, Math.max(0.4 * c, 0.4)), tol);
  }
  if (k === 'asteroid') { const [px, pz] = posOf(o); return Math.hypot(x - px, z - pz) <= Math.max(num(o.radius, DEFAULTS.asteroid.radius), tol); }
  return Math.hypot(x - o.pos[0], z - o.pos[2]) <= tol;   // camera: its glyph
}
const inRect = (p, r) => p[0] >= r[0] && p[0] <= r[2] && p[1] >= r[1] && p[1] <= r[3];
function segHitsRect(a, b, r) {   // Liang-Barsky: does the segment ab reach the rectangle [x0, z0, x1, z1]?
  if (inRect(a, r) || inRect(b, r)) return true;
  const dx = b[0] - a[0], dz = b[1] - a[1];
  let t0 = 0, t1 = 1;
  for (const [p, q] of [[-dx, a[0] - r[0]], [dx, r[2] - a[0]], [-dz, a[1] - r[1]], [dz, r[3] - a[1]]]) {
    if (p === 0) { if (q < 0) return false; continue; }
    const t = q / p;
    if (p < 0) { if (t > t1) return false; t0 = Math.max(t0, t); } else { if (t < t0) return false; t1 = Math.min(t1, t); }
  }
  return true;
}
function convexOverlap(A, B) {   // separating-axis test of two convex polygons
  for (const P of [A, B]) {
    for (let i = 0; i < P.length; i++) {
      const p = P[i], q = P[(i + 1) % P.length], nx = p[1] - q[1], nz = q[0] - p[0];
      const proj = (S) => S.map((v) => v[0] * nx + v[1] * nz);
      const a = proj(A), b = proj(B);
      if (Math.max(...a) < Math.min(...b) || Math.max(...b) < Math.min(...a)) return false;
    }
  }
  return true;
}
function touches(o, r) {   // does the item reach the rectangle [x0, z0, x1, z1]? (a box-select)
  const k = kindOf(o), box = [[r[0], r[1]], [r[2], r[1]], [r[2], r[3]], [r[0], r[3]]];
  if (k === 'wall') {
    const t = wallThickness(o) / 2, g = [r[0] - t, r[1] - t, r[2] + t, r[3] + t], pts = o.points || [];
    return pts.length === 1 ? inRect(pts[0], g) : pts.some((p, i) => i + 1 < pts.length && segHitsRect(p, pts[i + 1], g));
  }
  if (POLYGON.has(k)) {   // a box wholly inside a big floor does not take the floor with it
    const pts = o.points || [];
    return pts.some((p) => inRect(p, r)) || pts.some((p, i) => segHitsRect(p, pts[(i + 1) % pts.length], r));
  }
  if (k === 'block' || k === 'rock') return convexOverlap(cornersOf(frameOf(o)), box);
  if (k === 'camera') return inRect([o.pos[0], o.pos[2]], r);
  const [x, z] = posOf(o), rad2 = k === 'tree' ? num(o.crown, DEFAULTS.tree.crown) : num(o.radius, DEFAULTS.asteroid.radius);
  return Math.hypot(Math.max(r[0] - x, 0, x - r[2]), Math.max(r[1] - z, 0, z - r[3])) <= rad2;
}
// Moving: the item's own anchor (what snapping aligns) and a translate that works from a copy taken when the drag began.
const anchorOf = (o) => (isCam(o) ? [o.pos[0], o.pos[2]] : o.points ? [...(o.points[0] || [0, 0])].slice(0, 2) : posOf(o));
function translate(o, start, dx, dz) {
  if (isCam(o)) {
    o.pos = [r3(start.pos[0] + dx), start.pos[1], r3(start.pos[2] + dz)];
    o.target = [r3(start.target[0] + dx), start.target[1], r3(start.target[2] + dz)];
  } else if (o.points) o.points = start.points.map(([x, z, ...rest]) => [r3(x + dx), r3(z + dz), ...rest]);
  else if (o.pos) { const [x, z] = posOf(start); setPos(o, x + dx, z + dz); }
}
function cameraFrom(c, i) {
  const v3 = (a, y) => { const v = Array.isArray(a) ? a.map((x) => num(x)) : []; return v.length >= 3 ? [v[0], v[1], v[2]] : [v[0] || 0, y, v[1] || 0]; };
  return { _id: `~c${i + 1}`, name: String(c.name || 'Camera'), pos: v3(c.pos, 1.6), target: v3(c.target, 1.2), fov: clamp(num(c.fov, 35), 5, 150) };
}
function normalPlan(raw) {
  const p = raw && typeof raw === 'object' ? raw : {};
  const size = Array.isArray(p.size) && p.size.length >= 2 ? [clamp(num(p.size[0], 20), 1, 5000), clamp(num(p.size[1], 20), 1, 5000)] : [20, 20];
  const taken = new Set(), elements = [];
  for (const raw1 of Array.isArray(p.elements) ? p.elements : []) {
    if (!raw1 || typeof raw1 !== 'object') continue;
    const e = clone(raw1);
    let id = typeof e.id === 'string' && e.id ? e.id : `pl${elements.length}`;
    while (taken.has(id)) id += '_';
    taken.add(id); e.id = id;
    elements.push(e);
  }
  return { size, elements, cameras: (Array.isArray(p.cameras) ? p.cameras : []).filter(Boolean).map(cameraFrom) };
}

// ===== the editor ====================================================================================================
const MOUNTED = new WeakMap();   // host element -> its running editor

export function mount(host, opts = {}) {
  const { api, onSaved } = opts;
  if (!host || !opts.asset || !opts.asset.id || !api) throw new Error('plan-editor: mount(host, { asset, api, onSaved }) needs a host element, an environment asset and the api object');
  const asset = { ...opts.asset };
  const aspect = Number(opts.aspect) > 0 ? Number(opts.aspect) : 16 / 9;   // the shot frame, for the cameras' cones
  const DEF = clone(DEFAULTS);
  const snapPref = prefs.get('snap', 0.5);
  const S = {
    plan: normalPlan(asset.plan), tool: 'select', sel: [], hover: null, hoverHandle: null,
    snap: { step: SNAPS.some(([v]) => v === snapPref) ? snapPref : 0.5, points: prefs.get('snapPoints', true) !== false },
    person: { x: 0, z: 0, show: prefs.get('person', true) !== false },
    draft: null, drag: null, cursor: null, coords: null, mods: { shift: false, free: false }, space: false, inside: false,
    needsFit: true, library: [], libraryNote: 'Loading the library…', saving: false, savedAt: 0, dirty: false, saved: '', remote: undefined,
    lastClick: null, ready: false,
  };
  const V = { cx: 0, cz: 0, s: 30 };
  let base = stable(asset.plan);   // the server's version of the plan when we last looked (for the save-time conflict check)
  let vw = 0, vh = 0, dpr = 1, raf = 0, g = null, T = null, themeAt = 0, destroyed = false;
  const timers = new Set();

  const cleanPlan = () => ({
    size: S.plan.size.map(r3), elements: S.plan.elements,
    cameras: S.plan.cameras.map((c) => ({ name: c.name, pos: c.pos.map(r3), target: c.target.map(r3), fov: r3(c.fov) })),
  });
  const cleanJson = () => JSON.stringify(cleanPlan());
  S.saved = cleanJson();

  // ---- DOM ----------------------------------------------------------------------------------------------------------
  const root = el('div', { class: 'pe-root', tabindex: '-1' });
  const canvas = el('canvas', { class: 'pe-canvas', role: 'application', 'aria-label': 'Floor plan, seen from above' });
  const banner = el('div', { class: 'pe-banner', hidden: true });
  const view = el('div', { class: 'pe-view' }, canvas, banner);
  const hintEl = el('span', { class: 'pe-hint' });
  const coordEl = el('span', { class: 'pe-coords' });
  const status = el('div', { class: 'pe-status' }, hintEl, coordEl);
  const stage = el('div', { class: 'pe-stage' }, view, status);
  const focusRoot = () => root.focus({ preventScroll: true });
  const later = (fn, ms) => { const t = setTimeout(() => { timers.delete(t); fn(); }, ms); timers.add(t); return t; };

  const tbtn = (ico, label, title, fn, cls = '') => el('button', { type: 'button', class: `pe-btn ${cls}`.trim(), title, 'aria-label': title,
    onclick: () => { fn(); focusRoot(); } }, icon(ico), label ? el('span', {}, label) : null);
  const bUndo = tbtn('undo', '', 'Undo (Ctrl+Z)', () => undo());
  const bRedo = tbtn('redo', '', 'Redo (Ctrl+Shift+Z or Ctrl+Y)', () => redo());
  const snapSel = el('select', { 'aria-label': 'Grid snap', title: 'Snap what you place and drag to this step of the grid. Hold Ctrl to place freely.',
    onchange: () => { S.snap.step = +snapSel.value; prefs.set('snap', S.snap.step); } },
  SNAPS.map(([v, l]) => el('option', { value: v, selected: v === S.snap.step }, l)));
  const snapPts = el('input', { type: 'checkbox', checked: S.snap.points,
    onchange: () => { S.snap.points = snapPts.checked; prefs.set('snapPoints', S.snap.points); } });
  const bZoomOut = tbtn('minus', '', 'Zoom out (-, or the wheel)', () => zoomBy(1 / 1.25));
  const zoomLabel = el('span', { class: 'pe-zoom', title: 'Screen pixels per meter' });
  const bZoomIn = tbtn('plus', '', 'Zoom in (+, or the wheel)', () => zoomBy(1.25));
  const bFit = tbtn('fit', 'Fit', 'Fit the whole plan in view (0)', () => { fitView(); invalidate(); });
  const personChk = el('input', { type: 'checkbox', checked: S.person.show,
    onchange: () => { S.person.show = personChk.checked; prefs.set('person', S.person.show); invalidate(); } });
  const saveNote = el('span', { class: 'pe-savenote', role: 'status' });
  const bSave = tbtn('save', 'Save', 'Save the floor plan (Ctrl+S)', () => save(), 'primary');
  const top = el('div', { class: 'pe-top' },
    el('div', { class: 'pe-title' }, el('b', {}, asset.name || 'Environment'), el('span', { class: 'p-hint' }, 'floor plan')),
    el('div', { class: 'pe-grp' }, bUndo, bRedo),
    el('label', { class: 'pe-opt', title: 'Snap what you place and drag to this step of the grid. Hold Ctrl to place freely.' }, el('span', {}, 'Snap'), snapSel),
    el('label', { class: 'pe-opt pe-chk', title: 'Snap to the corners and ends of what is already drawn' }, snapPts, el('span', {}, 'Points')),
    el('div', { class: 'pe-grp' }, bZoomOut, zoomLabel, bZoomIn, bFit),
    el('label', { class: 'pe-opt pe-chk', title: 'A 0.5 m circle to judge sizes by. Drag it with the Select tool.' }, personChk, icon('person', 14), el('span', {}, 'Person')),
    el('span', { class: 'pe-spacer' }), saveNote, bSave);

  const toolBtns = {};
  const tools = el('div', { class: 'pe-tools', role: 'toolbar', 'aria-label': 'Plan tools' });
  let group = '';
  for (const t of TOOLS) {
    if (t.group !== group) { group = t.group; tools.append(el('div', { class: 'pe-group' }, group)); }
    toolBtns[t.id] = el('button', { type: 'button', class: 'pe-tool', 'aria-pressed': 'false', title: `${t.label} (${t.key}): ${t.hint}`,
      onclick: () => { setTool(t.id); focusRoot(); } }, icon(t.icon), el('span', { class: 'pe-tool-l' }, t.label), el('kbd', {}, t.key));
    tools.append(toolBtns[t.id]);
  }
  const cardTool = el('section', { class: 'pe-card pe-toolcard' });
  const cardSel = el('section', { class: 'pe-card pe-selcard' });
  const cardList = el('section', { class: 'pe-card pe-listcard' });
  const cardKeys = el('details', { class: 'pe-card pe-keys' }, el('summary', {}, 'Mouse and keyboard'), el('div', { class: 'pe-keylist' },
    ...[['Pan', 'middle or right drag, or Space + drag'], ['Zoom', 'wheel, around the cursor; 0 fits the plan'], ['Finish a wall or shape', 'double-click or Enter'],
      ['Cancel / deselect', 'Esc'], ['Undo / redo', 'Ctrl+Z / Ctrl+Shift+Z'], ['Delete', 'Delete or Backspace'], ['Duplicate', 'Ctrl+D'],
      ['Nudge', 'arrow keys (Shift = 1 m)'], ['Place freely', 'hold Ctrl'], ['Lock the angle', 'hold Shift while drawing'], ['Save', 'Ctrl+S']]
      .map(([a, b]) => el('div', {}, el('b', {}, a), el('span', {}, b)))));
  const side = el('aside', { class: 'pe-side' }, cardTool, cardSel, cardList, cardKeys);
  const app = el('div', { class: 'pe-app' }, top, tools, stage, side);
  root.append(app);
  MOUNTED.get(host)?.destroy();   // mounting again into the same host replaces the editor that was there
  host.replaceChildren(root);

  // ---- theme, view -------------------------------------------------------------------------------------------------
  function theme() {
    const now = performance.now();
    if (T && now - themeAt < 400) return T;
    const cs = getComputedStyle(root), v = (n, d) => cs.getPropertyValue(n).trim() || d;
    T = { font: cs.fontFamily || 'system-ui, sans-serif', text: v('--text', '#1d1d1f'), muted: v('--muted', '#6b6a66'), panel: v('--panel', '#fff'),
      outside: v('--pe-outside', '#e4e2dc'), paper: v('--pe-paper', '#fbfaf7'), grid: v('--pe-grid', 'rgba(60,50,30,.075)'),
      gridMajor: v('--pe-grid-major', 'rgba(60,50,30,.17)'), axis: v('--pe-axis', 'rgba(79,91,213,.35)'), edge: v('--pe-edge', 'rgba(60,50,30,.45)'),
      halo: v('--pe-halo', 'rgba(251,250,247,.92)'), floorFill: v('--pe-floor-fill', 'rgba(214,178,112,.36)'), floorLine: v('--pe-floor-line', '#b08a43'),
      roadFill: v('--pe-road-fill', 'rgba(92,98,110,.52)'), roadLine: v('--pe-road-line', '#4d535f'), waterFill: v('--pe-water-fill', 'rgba(70,150,218,.4)'),
      waterLine: v('--pe-water-line', '#2f7fc1'), platFill: v('--pe-plat-fill', 'rgba(122,132,160,.34)'), platLine: v('--pe-plat-line', '#5b6788'),
      wall: v('--pe-wall', '#3a3d46'), blockFill: v('--pe-block-fill', 'rgba(232,150,60,.5)'), blockLine: v('--pe-block-line', '#b4661a'),
      treeFill: v('--pe-tree-fill', 'rgba(76,168,98,.4)'), treeLine: v('--pe-tree-line', '#2c8a47'), trunk: v('--pe-trunk', '#7a5230'),
      rockFill: v('--pe-rock-fill', 'rgba(140,140,146,.62)'), rockLine: v('--pe-rock-line', '#66666d'), astFill: v('--pe-ast-fill', 'rgba(150,110,210,.42)'),
      astLine: v('--pe-ast-line', '#7048ad'), cam: v('--pe-cam', '#178a99'), camFill: v('--pe-cam-fill', 'rgba(23,138,153,.16)'),
      person: v('--pe-person', '#c2388f'), sel: v('--pe-sel', '#4f5bd5'), selFill: v('--pe-sel-fill', 'rgba(79,91,213,.16)'),
      chip: v('--pe-chip', 'rgba(255,255,255,.92)'), chipText: v('--pe-chip-text', '#1d1d1f') };
    themeAt = now;
    return T;
  }
  const sx = (x) => (x - V.cx) * V.s + vw / 2;
  const sy = (z) => (z - V.cz) * V.s + vh / 2;
  const wx = (px) => (px - vw / 2) / V.s + V.cx;
  const wz = (py) => (py - vh / 2) / V.s + V.cz;
  const measure = () => { vw = view.clientWidth; vh = view.clientHeight; };
  const ptr = (e) => { const r = canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  const world = (p) => [wx(p[0]), wz(p[1])];
  function invalidate() { if (!raf && !destroyed) raf = requestAnimationFrame(render); }
  function contentBounds() {
    const [w, d] = S.plan.size;
    const b = [-w / 2, -d / 2, w / 2, d / 2];
    for (const o of [...S.plan.elements, ...S.plan.cameras]) { const q = boundsOf(o); b[0] = Math.min(b[0], q[0]); b[1] = Math.min(b[1], q[1]); b[2] = Math.max(b[2], q[2]); b[3] = Math.max(b[3], q[3]); }
    return b;
  }
  function frameBounds(b, minSpan = 1) {   // zoom and center the view on [x0, z0, x1, z1]
    measure();
    if (!vw || !vh) return;
    const pad = 36;
    V.s = clamp(Math.min((vw - 2 * pad) / Math.max(b[2] - b[0], minSpan), (vh - 2 * pad) / Math.max(b[3] - b[1], minSpan)), SCALE[0], SCALE[1]);
    V.cx = (b[0] + b[2]) / 2; V.cz = (b[1] + b[3]) / 2;
  }
  function fitView() {
    frameBounds(contentBounds());
    if (vw && vh && !S.ready) {   // the person starts in the lower-left corner of the drawing area, where the default camera looks from
      S.person.x = -S.plan.size[0] / 2 + Math.min(1.5, S.plan.size[0] / 4); S.person.z = S.plan.size[1] / 2 - Math.min(1.5, S.plan.size[1] / 4);
      S.ready = true;
    }
  }
  function zoomAt(px, py, k) {
    const x = wx(px), z = wz(py);
    V.s = clamp(V.s * k, SCALE[0], SCALE[1]);
    V.cx = x - (px - vw / 2) / V.s; V.cz = z - (py - vh / 2) / V.s;
    invalidate();
  }
  function zoomBy(k) { measure(); zoomAt(vw / 2, vh / 2, k); }

  // ---- history: every change is bracketed by beginTx/endTx; a bracket that changed something is one undo step ----------
  const hist = { undo: [], redo: [], base: null, timer: 0 };
  const snapshot = () => JSON.stringify(S.plan);
  function beginTx() { if (hist.base === null) hist.base = snapshot(); }
  function endTx() {
    clearTimeout(hist.timer);
    if (hist.base === null) return;
    const was = hist.base; hist.base = null;
    if (snapshot() !== was) { hist.undo.push(was); if (hist.undo.length > 300) hist.undo.shift(); hist.redo.length = 0; }
    syncButtons();
  }
  function cancelTx() {
    if (hist.base === null) return;
    S.plan = JSON.parse(hist.base); hist.base = null;
    S.sel = S.sel.filter((id) => byId(id));
    changed();
  }
  function restore(json) { S.plan = JSON.parse(json); S.sel = S.sel.filter((id) => byId(id)); S.draft = null; S.hover = null; changed(); }
  function undo() {
    if (S.drag) return;
    if (S.draft && S.draft.points.length) { S.draft.points.pop(); if (!S.draft.points.length) S.draft = null; invalidate(); renderStatus(); return; }   // mid-drawing, undo takes back the last point
    endTx();
    if (!hist.undo.length) return;
    hist.redo.push(snapshot()); restore(hist.undo.pop());
  }
  function redo() { if (S.drag) return; endTx(); if (!hist.redo.length) return; hist.undo.push(snapshot()); restore(hist.redo.pop()); }
  function coalesce() { clearTimeout(hist.timer); hist.timer = later(endTx, 700); }   // arrow-key nudges become one step
  function syncButtons() {
    bUndo.disabled = !(hist.undo.length || hist.base !== null);
    bRedo.disabled = !hist.redo.length;
  }

  // ---- items and selection ------------------------------------------------------------------------------------------
  const byId = (id) => S.plan.elements.find((e) => e.id === id) || S.plan.cameras.find((c) => c._id === id) || null;
  const selItems = () => S.sel.map(byId).filter(Boolean);
  const drawOrder = () => {   // bottom to top; hit-testing walks it backwards
    const E = S.plan.elements, of = (f) => E.filter(f);
    return [...of((e) => GROUND.has(e.kind)), ...of((e) => e.kind === 'platform'), ...of((e) => e.kind === 'wall'),
      ...of((e) => e.kind === 'block' || e.kind === 'rock'), ...of((e) => e.kind === 'tree'), ...of((e) => e.kind === 'asteroid'), ...S.plan.cameras];
  };
  function labelOf(o) {
    if (o.name) return o.name;
    const k = kindOf(o), same = isCam(o) ? S.plan.cameras : S.plan.elements.filter((e) => e.kind === k);
    return `${LABEL[k]} ${same.indexOf(o) + 1}`;
  }
  function newElementId() {
    let n = 0;
    for (const e of S.plan.elements) { const m = /^pl(\d+)$/.exec(e.id); if (m) n = Math.max(n, +m[1] + 1); }
    while (S.plan.elements.some((e) => e.id === `pl${n}`)) n++;
    return `pl${n}`;
  }
  function newCameraId() { let n = 1; while (S.plan.cameras.some((c) => c._id === `~c${n}`)) n++; return `~c${n}`; }
  function newCameraName() { let n = S.plan.cameras.length + 1; while (S.plan.cameras.some((c) => c.name === `Camera ${n}`)) n++; return `Camera ${n}`; }
  function select(ids) {
    endTx();
    S.sel = [...new Set(ids)].filter((id) => byId(id));
    changed();
  }
  function hitItem(x, z) {
    const tol = 6 / V.s, order = drawOrder().reverse();
    const trees = () => { for (const t of order) if (t.kind === 'tree' && hitShape(t, x, z, tol, true)) return t.id; return null; };
    let treesDone = false;
    for (const o of order) {
      if (!treesDone && (o.kind === 'platform' || GROUND.has(o.kind))) { treesDone = true; const t = trees(); if (t) return t; }
      if (hitShape(o, x, z, isCam(o) ? 12 / V.s : tol)) return idOf(o);
    }
    return treesDone ? null : trees();
  }
  const hitPerson = (x, z) => S.person.show && Math.hypot(x - S.person.x, z - S.person.z) <= Math.max(PERSON_R, 9 / V.s);

  // ---- snapping ----------------------------------------------------------------------------------------------------
  function snapPt(w, o = {}) {
    const free = o.free ?? S.mods.free, shift = o.shift ?? S.mods.shift;
    if (free) return { p: [r3(w[0]), r3(w[1])], kind: 'free' };
    const step = S.snap.step;
    if (shift && o.from) {   // lock to 15 degree steps around the previous point
      const dx = w[0] - o.from[0], dz = w[1] - o.from[1];
      const a = Math.round(Math.atan2(dz, dx) / rad(15)) * rad(15);
      let l = Math.hypot(dx, dz);
      if (step) l = Math.max(step, Math.round(l / step) * step);
      return { p: [r3(o.from[0] + Math.cos(a) * l), r3(o.from[1] + Math.sin(a) * l)], kind: 'angle' };
    }
    if (S.snap.points) {
      let best = null, bd = 10 / V.s;
      const consider = (x, z) => { const d = Math.hypot(x - w[0], z - w[1]); if (d < bd) { bd = d; best = [x, z]; } };
      for (const e of S.plan.elements) {
        if (o.exclude && o.exclude.has(e.id)) continue;
        if (e.points) e.points.forEach((p) => consider(p[0], p[1]));
        else if (e.kind === 'block' || e.kind === 'rock') cornersOf(frameOf(e)).forEach((p) => consider(p[0], p[1]));
        else if (e.pos) consider(...posOf(e));
      }
      for (const p of o.extra || []) consider(p[0], p[1]);
      if (best) return { p: [r3(best[0]), r3(best[1])], kind: 'point' };
    }
    if (step) return { p: [r3(Math.round(w[0] / step) * step), r3(Math.round(w[1] / step) * step)], kind: 'grid' };
    return { p: [r3(w[0]), r3(w[1])], kind: 'none' };
  }

  // ---- handles on the selected item ---------------------------------------------------------------------------------
  function handlesOf(o) {
    const k = kindOf(o), out = [];
    if (k === 'wall' || POLYGON.has(k)) {
      const pts = o.points || [];
      pts.forEach((p, i) => out.push({ key: `v${i}`, type: 'vertex', x: p[0], z: p[1], index: i }));
      const edges = POLYGON.has(k) ? pts.length : pts.length - 1;
      for (let i = 0; i < edges; i++) {
        const a = pts[i], b = pts[(i + 1) % pts.length];
        if (dist2(a, b) * V.s >= 26) out.push({ key: `m${i}`, type: 'mid', x: (a[0] + b[0]) / 2, z: (a[1] + b[1]) / 2, index: i });
      }
    } else if (k === 'block' || k === 'rock') {
      const f = frameOf(o);
      CORNERS.forEach(([kx, kz], i) => { const [x, z] = frameToWorld(f, (kx * f.w) / 2, (kz * f.d) / 2); out.push({ key: `c${i}`, type: 'corner', x, z, kx, kz }); });
      const [x, z] = frameToWorld(f, 0, -f.d / 2 - 24 / V.s);
      out.push({ key: 'rot', type: 'rotate', x, z });
    } else if (k === 'tree') { const [x, z] = posOf(o); out.push({ key: 'rad', type: 'radius', x: x + num(o.crown, DEFAULTS.tree.crown), z });
    } else if (k === 'asteroid') { const [x, z] = posOf(o); out.push({ key: 'rad', type: 'radius', x: x + num(o.radius, DEFAULTS.asteroid.radius), z });
    } else if (k === 'camera') {
      const c = camGeom(o, aspect);
      out.push({ key: 'aim', type: 'aim', x: c.tx, z: c.tz });
      out.push({ key: 'fov', type: 'fov', x: c.px + Math.cos(c.a + c.half) * c.len, z: c.pz + Math.sin(c.a + c.half) * c.len });
    }
    return out;
  }
  function handleAt(p) {
    const items = selItems();
    if (items.length !== 1) return null;
    let best = null, bd = 9;
    for (const h of handlesOf(items[0])) { const d = Math.hypot(sx(h.x) - p[0], sy(h.z) - p[1]); if (d <= bd) { bd = d; best = h; } }
    return best;
  }
  function startHandle(h, e) {
    const o = selItems()[0];
    beginTx();
    const d = { type: 'handle', id: e.pointerId, objId: idOf(o), h, moved: false };
    if (h.type === 'mid') {   // grabbing the middle of an edge adds a corner there
      o.points.splice(h.index + 1, 0, [r3(h.x), r3(h.z)]);
      d.h = { key: `v${h.index + 1}`, type: 'vertex', index: h.index + 1 };
      changed();
    }
    if (d.h.type === 'vertex') d.closed = isClosedWall(o);
    if (h.type === 'corner') {
      d.f0 = frameOf(o);
      d.anchor = frameToWorld(d.f0, (-h.kx * d.f0.w) / 2, (-h.kz * d.f0.d) / 2);
    }
    S.drag = d;
    capture(e);
  }
  function dragHandle(d, w) {
    const o = byId(d.objId);
    if (!o) return;
    const sp = snapPt(w, { exclude: new Set([d.objId]), shift: false }), [x, z] = sp.p;
    S.cursor = sp;
    switch (d.h.type) {
      case 'vertex': {
        const pts = o.points, n = pts.length, i = d.h.index;
        pts[i] = [x, z];
        if (d.closed && (i === 0 || i === n - 1)) pts[i === 0 ? n - 1 : 0] = [x, z];
        break;
      }
      case 'corner': {
        const f = d.f0, dx = x - d.anchor[0], dz = z - d.anchor[1];
        const wd = Math.max(MIN_SIDE, d.h.kx * (dx * f.c - dz * f.s)), dp = Math.max(MIN_SIDE, d.h.kz * (dx * f.s + dz * f.c));
        const [cx, cz] = frameToWorld({ ...f, x: d.anchor[0], z: d.anchor[1] }, (d.h.kx * wd) / 2, (d.h.kz * dp) / 2);
        const s = sizeOf(o);
        o.size = [r3(wd), s[1], r3(dp)]; setPos(o, cx, cz);
        break;
      }
      case 'rotate': {
        const f = frameOf(o);
        let r = wrap180(deg(Math.atan2(-(w[1] - f.z), w[0] - f.x)) - 90);
        const step = S.mods.shift ? 15 : S.mods.free || !S.snap.step ? 0 : 5;
        if (step) r = Math.round(r / step) * step;
        o.rot_y = r3(wrap180(r));
        break;
      }
      case 'radius': {
        const [cx, cz] = posOf(o);
        let r = Math.hypot(w[0] - cx, w[1] - cz);
        if (S.snap.step && !S.mods.free) r = Math.round(r / 0.1) * 0.1;
        if (o.kind === 'tree') o.crown = r3(Math.max(0.2, r)); else o.radius = r3(Math.max(0.1, r));
        break;
      }
      case 'aim': o.target = [x, o.target[1], z]; break;
      case 'fov': {
        const c = camGeom(o, aspect), half = clamp(Math.abs(wrapPi(Math.atan2(w[1] - c.pz, w[0] - c.px) - c.a)), rad(2), rad(85));
        o.fov = clamp(Math.round(deg(2 * Math.atan(Math.tan(half) / aspect))), 5, 150);
        break;
      }
      default:
    }
    d.moved = true;
    changed();
  }

  // ---- editing operations -------------------------------------------------------------------------------------------
  function addElement(e) {
    beginTx();
    const item = { id: newElementId(), ...e };
    S.plan.elements.push(item);
    S.sel = [item.id];
    endTx();
    changed();
    return item;
  }
  function addCamera(pos, target, fov) {
    beginTx();
    const c = { _id: newCameraId(), name: newCameraName(), pos, target, fov };
    S.plan.cameras.push(c);
    S.sel = [c._id];
    endTx();
    changed();
  }
  function deleteSelection() {
    const ids = new Set(S.sel);
    if (!ids.size) return;
    beginTx();
    S.plan.elements = S.plan.elements.filter((e) => !ids.has(e.id));
    S.plan.cameras = S.plan.cameras.filter((c) => !ids.has(c._id));
    S.sel = []; S.hover = null;
    endTx();
    changed();
  }
  function duplicateSelection() {
    const items = selItems();
    if (!items.length) return;
    beginTx();
    const ids = [];
    for (const o of items) {
      const c = clone(o);
      if (isCam(o)) { c._id = newCameraId(); c.name = newCameraName(); translate(c, o, 1, 1); S.plan.cameras.push(c); ids.push(c._id); }
      else { c.id = newElementId(); translate(c, o, 1, 1); S.plan.elements.push(c); ids.push(c.id); }
    }
    S.sel = ids;
    endTx();
    changed();
  }
  function nudge(dx, dz) {
    const items = selItems();
    if (!items.length) return;
    beginTx();
    for (const o of items) translate(o, clone(o), dx, dz);
    changed();
    coalesce();
  }
  function fitAreaToContent() {
    const els = [...S.plan.elements, ...S.plan.cameras];
    if (!els.length) return;
    beginTx();
    let hx = 1, hz = 1;
    for (const o of els) { const b = boundsOf(o); hx = Math.max(hx, Math.abs(b[0]), Math.abs(b[2])); hz = Math.max(hz, Math.abs(b[1]), Math.abs(b[3])); }
    S.plan.size = [Math.ceil(hx * 2 + 2), Math.ceil(hz * 2 + 2)];
    endTx();
    changed();
  }

  // ---- drawing in progress -----------------------------------------------------------------------------------------
  const need = (tool) => (POLYGON.has(tool) ? 3 : 2);
  const draftPoints = () => (S.draft ? S.draft.points : []);
  function fromPoint(d) {   // what Shift measures its angle from: the last point of a shape in progress, or where a wall or camera drag began
    const pts = draftPoints();
    if (pts.length) return pts[pts.length - 1];
    return d && (S.tool === 'wall' || S.tool === 'camera') ? d.w0 : undefined;
  }
  function setTool(id) {
    if (!TOOLS.some((t) => t.id === id) || id === S.tool) return;
    if (S.drag) return;
    if (S.draft) finishDraft({ quiet: true });
    S.tool = id; S.draft = null; S.cursor = null;
    for (const t of TOOLS) { toolBtns[t.id].classList.toggle('on', t.id === id); toolBtns[t.id].setAttribute('aria-pressed', String(t.id === id)); }
    canvas.style.cursor = id === 'select' ? '' : 'crosshair';
    changed();
  }
  function addDraftPoint(pt, p) {
    const tool = S.tool;
    if (!S.draft) S.draft = { tool, points: [] };
    const pts = S.draft.points, now = performance.now();
    const lc = S.lastClick;
    if (pts.length && lc && now - lc.t < 350 && Math.hypot(p[0] - lc.p[0], p[1] - lc.p[1]) < 6) {   // the second click of a double-click
      S.lastClick = null;
      finishDraft({ quiet: true });
      return;
    }
    S.lastClick = { t: now, p };
    if (pts.length >= 3 && Math.hypot(sx(pts[0][0]) - p[0], sy(pts[0][1]) - p[1]) < 10) {   // back on the first point: close it
      if (tool === 'wall') pts.push([pts[0][0], pts[0][1]]);
      finishDraft({ quiet: true });
      return;
    }
    if (pts.length && dist2(pts[pts.length - 1], pt) < 1e-6) return;
    pts.push(pt);
    invalidate(); renderStatus();
  }
  function finishDraft({ quiet = false } = {}) {
    const d = S.draft;
    if (!d) return false;
    const pts = d.points.filter((p, i) => !i || dist2(d.points[i - 1], p) > 1e-6);
    if (pts.length < need(d.tool)) {
      if (!quiet) { say(`${LABEL[d.tool]} needs at least ${need(d.tool)} points`, 'warn'); return false; }
      S.draft = null; invalidate(); renderStatus();
      return false;
    }
    S.draft = null;
    const e = { kind: d.tool, points: pts.map((p) => [r3(p[0]), r3(p[1])]) };
    if (d.tool === 'wall') { e.height = DEF.wall.height; e.thickness = DEF.wall.thickness; }
    if (d.tool === 'platform') e.height = DEF.platform.height;
    addElement(e);
    return true;
  }
  function cancelDraft() { if (S.draft) { S.draft = null; invalidate(); renderStatus(); } }

  // What a press-and-release creates with the current tool. a: where it was pressed, b: where it is now/was released.
  function gestureElement(tool, a, b, dragged) {
    const dx = b[0] - a[0], dz = b[1] - a[1], r = Math.hypot(dx, dz);
    const rect = dragged && Math.abs(dx) >= 0.1 && Math.abs(dz) >= 0.1;
    const mid = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
    if (tool === 'block' || tool === 'rock') {
      const D = DEF[tool];
      return { kind: tool, pos: rect ? mid : a, size: rect ? [r3(Math.abs(dx)), D.h, r3(Math.abs(dz))] : [D.w, D.h, D.d], rot_y: 0, ...(D.shape && D.shape !== 'box' ? { shape: D.shape } : {}) };
    }
    if (tool === 'tree') return { kind: 'tree', pos: a, height: DEF.tree.height, crown: dragged && r >= 0.3 ? r3(r) : DEF.tree.crown };
    if (tool === 'asteroid') return { kind: 'asteroid', pos: [a[0], DEF.asteroid.y, a[1]], radius: dragged && r >= 0.2 ? r3(r) : DEF.asteroid.radius };
    if (POLYGON.has(tool) && rect) return { kind: tool, points: [[a[0], a[1]], [b[0], a[1]], [b[0], b[1]], [a[0], b[1]]], ...(tool === 'platform' ? { height: DEF.platform.height } : {}) };
    return null;
  }
  function cameraFromGesture(a, b, dragged) {
    let t = dragged && dist2(a, b) > 0.05 ? b : null;
    if (!t) t = Math.hypot(a[0], a[1]) > 1 ? [0, 0] : [a[0], a[1] - 3];   // aim at the middle of the plan, or up the screen
    return { name: newCameraName(), pos: [a[0], 1.6, a[1]], target: [r3(t[0]), 1.2, r3(t[1])], fov: DEF.camera.fov };
  }

  // ---- rendering ---------------------------------------------------------------------------------------------------
  const hair = (v) => Math.round(v * dpr - 0.5) / dpr + 0.5 / dpr;   // a 1px line that lands on whole device pixels
  function render() {
    raf = 0;
    if (destroyed) return;
    measure();
    if (!vw || !vh) return;
    dpr = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(vw * dpr) || canvas.height !== Math.round(vh * dpr)) { canvas.width = Math.round(vw * dpr); canvas.height = Math.round(vh * dpr); }
    if (S.needsFit) { S.needsFit = false; fitView(); }
    g = canvas.getContext('2d');
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.setLineDash([]); g.globalAlpha = 1; g.lineJoin = 'round'; g.lineCap = 'round';
    T = theme();
    drawBackground();
    const order = drawOrder();
    for (const o of order) if (GROUND.has(o.kind)) drawGround(o);
    drawGrid();
    drawAreaEdge();
    for (const o of order) { if (o.kind === 'platform') drawPlatform(o); }
    for (const o of order) {
      if (o.kind === 'wall') drawWall(o);
      else if (o.kind === 'block' || o.kind === 'rock') drawBox(o);
      else if (o.kind === 'tree') drawTree(o);
      else if (o.kind === 'asteroid') drawAsteroid(o);
    }
    for (const o of S.plan.cameras) drawCamera(o);
    drawHover();
    drawSelection();
    drawGesture();
    drawPerson();
    drawSnapRing();
    drawDragInfo();
    drawScaleBar();
    drawAxes();
    drawMarquee();
    zoomLabel.textContent = `${fmt(V.s, V.s < 10 ? 1 : 0)} px/m`;
    renderStatus();
  }
  function drawBackground() {
    g.fillStyle = T.outside; g.fillRect(0, 0, vw, vh);
    const [w, d] = S.plan.size;
    g.fillStyle = T.paper; g.fillRect(sx(-w / 2), sy(-d / 2), w * V.s, d * V.s);
  }
  function drawGrid() {
    const s = V.s;
    const [minor, major] = s >= 6 ? [1, 5] : s * 5 >= 6 ? [5, 25] : s * 25 >= 6 ? [25, 100] : [100, 500];
    const x0 = wx(0), x1 = wx(vw), z0 = wz(0), z1 = wz(vh);
    g.lineWidth = 1;
    const line = (x, z, vertical) => {
      const major1 = Math.round(vertical ? x : z) % major === 0, zero = (vertical ? x : z) === 0;
      g.strokeStyle = zero ? T.axis : major1 ? T.gridMajor : T.grid;
      g.beginPath();
      if (vertical) { const px = hair(sx(x)); g.moveTo(px, 0); g.lineTo(px, vh); } else { const py = hair(sy(z)); g.moveTo(0, py); g.lineTo(vw, py); }
      g.stroke();
    };
    if (s >= 90) {   // zoomed in far enough to place things by the decimeter: a faint 0.1 m grid between the meters
      g.save(); g.globalAlpha = 0.45; g.strokeStyle = T.grid;
      const fine = (v, vertical) => {
        if (Math.abs(v - Math.round(v)) < 1e-6) return;
        g.beginPath();
        if (vertical) { const px = hair(sx(v)); g.moveTo(px, 0); g.lineTo(px, vh); } else { const py = hair(sy(v)); g.moveTo(0, py); g.lineTo(vw, py); }
        g.stroke();
      };
      for (let i = Math.ceil(x0 * 10); i <= Math.floor(x1 * 10); i++) fine(i / 10, true);
      for (let i = Math.ceil(z0 * 10); i <= Math.floor(z1 * 10); i++) fine(i / 10, false);
      g.restore();
    }
    for (let i = Math.ceil(x0 / minor); i <= Math.floor(x1 / minor); i++) line(i * minor, 0, true);
    for (let i = Math.ceil(z0 / minor); i <= Math.floor(z1 / minor); i++) line(0, i * minor, false);
    // Ruler labels along the top and left edges, on the major lines once there is room for them.
    const steps = [0.1, 0.2, 0.5, 1, 5, 10, 25, 50, 100, 250, 500, 1000, 2500], step = steps.find((v) => v * s >= 54) || 5000;
    g.font = `10.5px ${T.font}`; g.fillStyle = T.muted; g.textBaseline = 'top'; g.textAlign = 'left';
    const tag = (text, x, y) => { g.lineWidth = 3; g.strokeStyle = T.halo; g.lineJoin = 'round'; g.strokeText(text, x, y); g.fillText(text, x, y); };
    for (let i = Math.ceil(x0 / step); i <= Math.floor(x1 / step); i++) tag(fmt(i * step, 2), sx(i * step) + 3, 3);
    g.textBaseline = 'middle';
    for (let i = Math.ceil(z0 / step); i <= Math.floor(z1 / step); i++) { const y = sy(i * step); if (y > 18) tag(fmt(i * step, 2), 4, y - 7); }
  }
  function drawAreaEdge() {
    const [w, d] = S.plan.size, ax = sx(-w / 2), ay = sy(-d / 2);
    g.fillStyle = T.outside; g.globalAlpha = 0.55;   // a veil outside the drawing area: what lies out there is not part of the plan
    g.fillRect(0, 0, vw, Math.max(0, ay)); g.fillRect(0, sy(d / 2), vw, vh);
    g.fillRect(0, ay, Math.max(0, ax), d * V.s); g.fillRect(sx(w / 2), ay, vw, d * V.s);
    g.globalAlpha = 1;
    g.lineWidth = 1.5; g.strokeStyle = T.edge; g.setLineDash([6, 4]); g.strokeRect(ax, ay, w * V.s, d * V.s); g.setLineDash([]);
    g.font = `600 11px ${T.font}`; g.fillStyle = T.muted; g.textAlign = 'left'; g.textBaseline = 'bottom';
    const label = `${fmt(w, 1)} × ${fmt(d, 1)} m drawing area`;
    if (ay > 22) { g.fillText(label, ax, ay - 5); g.textAlign = 'center'; if (d * V.s > 60) g.fillText('front: toward the default camera', sx(0), sy(d / 2) - 5); }
    else { g.textBaseline = 'top'; g.fillText(label, ax + 6, ay + 5); }
  }
  function quad(q) { g.moveTo(sx(q[0][0]), sy(q[0][1])); for (let i = 1; i < 4; i++) g.lineTo(sx(q[i][0]), sy(q[i][1])); g.closePath(); }
  function tracePath(o) {   // the outline of an item as the current path, in screen space
    const k = kindOf(o);
    g.beginPath();
    if (k === 'wall') {
      const pts = o.points || [], t = Math.max(wallThickness(o), 3 / V.s);
      for (let i = 0; i + 1 < pts.length; i++) if (dist2(pts[i], pts[i + 1]) > 1e-3) quad(wallQuad(pts[i], pts[i + 1], t));
    } else if (POLYGON.has(k)) {
      (o.points || []).forEach((p, i) => (i ? g.lineTo(sx(p[0]), sy(p[1])) : g.moveTo(sx(p[0]), sy(p[1]))));
      g.closePath();
    } else if (k === 'block' || k === 'rock') {
      const f = frameOf(o), hw = Math.max((f.w * V.s) / 2, 1.5), hd = Math.max((f.d * V.s) / 2, 1.5);
      g.save(); g.translate(sx(f.x), sy(f.z)); g.rotate(-rad(num(o.rot_y)));   // the path keeps its turned shape after restore()
      if (shapeOf(o) === 'box') g.rect(-hw, -hd, hw * 2, hd * 2); else g.ellipse(0, 0, hw, hd, 0, 0, Math.PI * 2);
      g.restore();
    } else if (k === 'tree' || k === 'asteroid') {
      const [x, z] = posOf(o), r = k === 'tree' ? num(o.crown, DEFAULTS.tree.crown) : num(o.radius, DEFAULTS.asteroid.radius);
      g.arc(sx(x), sy(z), Math.max(r * V.s, 4), 0, Math.PI * 2);
    } else g.arc(sx(o.pos[0]), sy(o.pos[2]), 12, 0, Math.PI * 2);
  }
  function chip(text, x, y, o = {}) {   // a small label with a background; x, y is its center
    g.save();
    g.font = `600 ${o.size || 11}px ${T.font}`; g.textAlign = 'center'; g.textBaseline = 'middle';
    const w = g.measureText(text).width + 10, h = (o.size || 11) + 6;
    const rx = clamp(x - w / 2, 2, Math.max(2, vw - w - 2)), ry = clamp(y - h / 2, 2, Math.max(2, vh - h - 2));
    g.fillStyle = o.bg || T.chip; g.beginPath(); g.roundRect(rx, ry, w, h, 5); g.fill();
    g.fillStyle = o.color || T.chipText; g.fillText(text, rx + w / 2, ry + h / 2 + 0.5);
    g.restore();
  }
  function label(text, x, y, color, size = 11) {   // text with a halo, for names on top of drawings
    g.save();
    g.font = `600 ${size}px ${T.font}`; g.textAlign = 'center'; g.textBaseline = 'middle';
    g.lineWidth = 3; g.strokeStyle = T.halo; g.lineJoin = 'round'; g.strokeText(text, x, y);
    g.fillStyle = color || T.text; g.fillText(text, x, y);
    g.restore();
  }
  const fits = (o, text, pad = 10) => { g.font = `600 11px ${T.font}`; const b = boundsOf(o); return g.measureText(text).width + pad <= (b[2] - b[0]) * V.s && 18 <= (b[3] - b[1]) * V.s; };
  function drawGround(o) {
    const k = o.kind;
    if ((o.points || []).length < 2) return;
    tracePath(o);
    g.fillStyle = T[`${k}Fill`]; g.fill();
    if (k === 'water') {   // hatching, so water reads without its color
      g.save(); g.clip(); g.strokeStyle = T.waterLine; g.globalAlpha = 0.28; g.lineWidth = 1; g.beginPath();
      const b = boundsOf(o), x0 = sx(b[0]), x1 = sx(b[2]), y0 = sy(b[1]), y1 = sy(b[3]);
      for (let x = x0 - (y1 - y0); x < x1; x += 9) { g.moveTo(x, y1); g.lineTo(x + (y1 - y0), y0); }
      g.stroke(); g.restore();
    }
    tracePath(o);
    g.lineWidth = 1.5; g.strokeStyle = T[`${k}Line`]; g.stroke();
    const text = o.name || LABEL[k].toUpperCase();
    if (fits(o, text, 24)) { const [cx, cz] = polyCenter(o.points); label(text, sx(cx), sy(cz), T[`${k}Line`], 10.5); }
  }
  function drawPlatform(o) {
    if ((o.points || []).length < 2) return;
    const off = clamp(num(o.height, DEFAULTS.platform.height) * V.s * 0.4, 2, 8);
    g.save(); g.translate(off, off); tracePath(o); g.fillStyle = 'rgba(0,0,0,.16)'; g.fill(); g.restore();
    tracePath(o); g.fillStyle = T.platFill; g.fill(); g.lineWidth = 1.5; g.strokeStyle = T.platLine; g.stroke();
    if (o.points.length >= 3) {   // plans.blocks() stages a platform as the bounding box of its points
      const b = boundsOf(o); g.save(); g.setLineDash([3, 4]); g.lineWidth = 1; g.globalAlpha = 0.6; g.strokeRect(sx(b[0]), sy(b[1]), (b[2] - b[0]) * V.s, (b[3] - b[1]) * V.s); g.restore();
    }
    const text = `${o.name ? `${o.name} · ` : ''}+${fmt(num(o.height, DEFAULTS.platform.height))} m`;
    if (o.points.length >= 3 && fits(o, text, 24)) { const [cx, cz] = polyCenter(o.points); label(text, sx(cx), sy(cz), T.platLine, 10.5); }
  }
  function drawWall(o) {
    tracePath(o); g.fillStyle = T.wall; g.fill();
    if (o.name) { const pts = o.points || []; if (pts.length > 1) { const i = pts.slice(1).reduce((b, p, j) => (dist2(pts[j], p) > dist2(pts[b], pts[b + 1]) ? j : b), 0); label(o.name, sx((pts[i][0] + pts[i + 1][0]) / 2), sy((pts[i][1] + pts[i + 1][1]) / 2) - 9, T.text, 10.5); } }
  }
  function drawBox(o) {
    const rock = o.kind === 'rock';
    tracePath(o); g.fillStyle = rock ? T.rockFill : T.blockFill; g.fill(); g.lineWidth = 1.5; g.strokeStyle = rock ? T.rockLine : T.blockLine; g.stroke();
    const f = frameOf(o), s = sizeOf(o), text = o.name || '';
    if (text && fits(o, text, 8)) label(text, sx(f.x), sy(f.z) - (rock ? 0 : 6), T.text, 11);
    if (!rock && (f.w * V.s) > 52 && (f.d * V.s) > 30) label(`${fmt(s[1], 2)} m high`, sx(f.x), sy(f.z) + (text ? 8 : 0), T.muted, 10);
    if (o.asset_id) { const [x, z] = frameToWorld(f, f.w / 2, -f.d / 2); g.beginPath(); g.arc(sx(x), sy(z), 4.5, 0, Math.PI * 2); g.fillStyle = T.sel; g.fill(); g.lineWidth = 1.5; g.strokeStyle = T.panel; g.stroke(); }
  }
  function drawTree(o) {
    const [x, z] = posOf(o), r = Math.max(num(o.crown, DEFAULTS.tree.crown) * V.s, 4), cx = sx(x), cy = sy(z);
    tracePath(o); g.fillStyle = T.treeFill; g.fill(); g.lineWidth = 1.5; g.strokeStyle = T.treeLine; g.stroke();
    if (r > 16) { g.save(); g.setLineDash([3, 3]); g.lineWidth = 1; g.globalAlpha = 0.55; g.beginPath(); g.arc(cx, cy, r * 0.62, 0, Math.PI * 2); g.stroke(); g.restore(); }
    g.beginPath(); g.arc(cx, cy, Math.max(0.2 * V.s, 2), 0, Math.PI * 2); g.fillStyle = T.trunk; g.fill();
    if (o.name && r > 14) label(o.name, cx, cy + r + 8, T.text, 10.5);
    if (o.asset_id) { g.beginPath(); g.arc(cx + r * 0.7, cy - r * 0.7, 4.5, 0, Math.PI * 2); g.fillStyle = T.sel; g.fill(); g.lineWidth = 1.5; g.strokeStyle = T.panel; g.stroke(); }
  }
  function drawAsteroid(o) {
    const [x, z] = posOf(o), r = Math.max(num(o.radius, DEFAULTS.asteroid.radius) * V.s, 4), cx = sx(x), cy = sy(z);
    tracePath(o); g.fillStyle = T.astFill; g.fill(); g.lineWidth = 1.5; g.strokeStyle = T.astLine; g.stroke();
    if (r > 10) {
      g.save(); g.lineWidth = 1; g.globalAlpha = 0.7;
      for (const [dx, dz, k] of [[-0.35, -0.3, 0.22], [0.3, 0.22, 0.3], [-0.05, 0.5, 0.15]]) { g.beginPath(); g.arc(cx + dx * r, cy + dz * r, k * r, 0, Math.PI * 2); g.stroke(); }
      g.restore();
    }
    const y = o.pos && o.pos.length >= 3 ? num(o.pos[1]) : 0;
    if (r > 15) label(`${o.name ? `${o.name} · ` : ''}y ${fmt(y, 1)}`, cx, cy, T.text, 10.5);
  }
  function drawCamera(o, ghost = false) {
    const c = camGeom(o, aspect), px = sx(c.px), py = sy(c.pz), len = Math.max(c.len * V.s, 36);
    g.save();
    g.beginPath(); g.moveTo(px, py); g.arc(px, py, len, c.a - c.half, c.a + c.half); g.closePath();
    g.fillStyle = T.camFill; g.fill(); g.lineWidth = 1; g.strokeStyle = T.cam; g.globalAlpha = 0.7; g.stroke(); g.globalAlpha = 1;
    g.setLineDash([4, 4]); g.beginPath(); g.moveTo(px, py); g.lineTo(sx(c.tx), sy(c.tz)); g.stroke(); g.setLineDash([]);
    const tx = sx(c.tx), ty = sy(c.tz);   // where it looks
    g.beginPath(); g.arc(tx, ty, 4, 0, Math.PI * 2); g.moveTo(tx - 7, ty); g.lineTo(tx + 7, ty); g.moveTo(tx, ty - 7); g.lineTo(tx, ty + 7); g.lineWidth = 1.5; g.stroke();
    g.translate(px, py); g.rotate(c.a); g.scale(1.3, 1.3);   // the camera itself, pointing where it looks
    g.beginPath(); g.roundRect(-9, -5.5, 12, 11, 2.5); g.moveTo(3, -3); g.lineTo(10, -7); g.lineTo(10, 7); g.lineTo(3, 3); g.closePath();
    g.fillStyle = T.cam; g.fill(); g.lineWidth = 1.2; g.strokeStyle = T.panel; g.stroke();
    g.restore();
    if (!ghost) label(o.name, px - Math.cos(c.a) * 28, py - Math.sin(c.a) * 28 - 2, T.cam, 11);
  }
  function drawHover() {
    const o = S.hover && !S.sel.includes(S.hover) ? byId(S.hover) : null;
    if (!o || S.drag) return;
    tracePath(o); g.lineWidth = 2; g.strokeStyle = T.sel; g.globalAlpha = 0.55; g.stroke(); g.globalAlpha = 1;
  }
  function drawSelection() {
    const items = selItems();
    for (const o of items) {
      tracePath(o); g.fillStyle = T.selFill; g.fill();
      g.lineWidth = 2; g.strokeStyle = T.sel; g.stroke();
      if (o.points) {   // each side's length
        const pts = o.points, n = POLYGON.has(o.kind) ? pts.length : pts.length - 1;
        for (let i = 0; i < n; i++) {
          const a = pts[i], b = pts[(i + 1) % pts.length], len = dist2(a, b);
          if (len * V.s >= 44) chip(`${fmt(len, 2)} m`, sx((a[0] + b[0]) / 2), sy((a[1] + b[1]) / 2) - 13, { size: 10 });
        }
      } else if (o.kind === 'block' || o.kind === 'rock') {
        const f = frameOf(o);
        if (f.w * V.s >= 44) { const [x, z] = frameToWorld(f, 0, f.d / 2); chip(`${fmt(f.w, 2)} m`, sx(x) + f.s * 14, sy(z) + f.c * 14, { size: 10 }); }
        if (f.d * V.s >= 30) { const [x, z] = frameToWorld(f, f.w / 2, 0); chip(`${fmt(f.d, 2)} m`, sx(x) + f.c * 22, sy(z) - f.s * 22, { size: 10 }); }
      }
    }
    if (items.length === 1 && S.tool === 'select') drawHandles(items[0]);
  }
  function drawHandles(o) {
    const k = kindOf(o);
    g.save(); g.lineWidth = 1.5;
    if (k === 'block' || k === 'rock') {   // the stem from the top edge to the rotation knob
      const f = frameOf(o), [ax, az] = frameToWorld(f, 0, -f.d / 2), [bx, bz] = frameToWorld(f, 0, -f.d / 2 - 24 / V.s);
      g.strokeStyle = T.sel; g.beginPath(); g.moveTo(sx(ax), sy(az)); g.lineTo(sx(bx), sy(bz)); g.stroke();
    }
    for (const h of handlesOf(o)) {
      const x = sx(h.x), y = sy(h.z), hot = S.hoverHandle === h.key || (S.drag && S.drag.h && S.drag.h.key === h.key);
      g.fillStyle = hot ? T.sel : T.panel; g.strokeStyle = T.sel;
      g.beginPath();
      if (h.type === 'vertex' || h.type === 'corner') g.rect(x - 4.5, y - 4.5, 9, 9);
      else if (h.type === 'mid') { g.arc(x, y, 3.5, 0, Math.PI * 2); g.globalAlpha = hot ? 1 : 0.75; }
      else if (h.type === 'fov') { g.moveTo(x, y - 6); g.lineTo(x + 6, y); g.lineTo(x, y + 6); g.lineTo(x - 6, y); g.closePath(); }
      else g.arc(x, y, 6, 0, Math.PI * 2);
      g.fill(); g.stroke(); g.globalAlpha = 1;
      if (h.type === 'rotate') { g.beginPath(); g.arc(x, y, 2.2, 0, Math.PI * 2); g.fillStyle = hot ? T.panel : T.sel; g.fill(); }
    }
    g.restore();
  }
  function drawGesture() {   // ghost of what the next click makes, and the shape being dragged out
    const tool = S.tool, d = S.drag, cur = S.cursor;
    if (tool === 'select' || !cur) return;
    g.save(); g.globalAlpha = 0.6;
    const draft = S.draft;
    if (draft && draft.points.length) {
      const pts = [...draft.points, cur.p];
      const live = { kind: tool, points: pts, thickness: DEF.wall.thickness };
      if (tool === 'wall') drawWall(live); else { tracePath(live); g.fillStyle = tool === 'platform' ? T.platFill : T[`${tool}Fill`]; g.fill(); g.lineWidth = 1.5; g.strokeStyle = tool === 'platform' ? T.platLine : T[`${tool}Line`]; g.stroke(); }
      g.globalAlpha = 1;
      const first = draft.points[0];
      if (draft.points.length >= 3) { g.beginPath(); g.arc(sx(first[0]), sy(first[1]), 8, 0, Math.PI * 2); g.lineWidth = 1.5; g.strokeStyle = T.sel; g.stroke(); }
      draft.points.forEach((p) => { g.beginPath(); g.arc(sx(p[0]), sy(p[1]), 3.5, 0, Math.PI * 2); g.fillStyle = T.sel; g.fill(); });
      const last = draft.points[draft.points.length - 1];
      chip(`${fmt(dist2(last, cur.p), 2)} m · ${fmt(wrap180(deg(Math.atan2(-(cur.p[1] - last[1]), cur.p[0] - last[0]))), 0)}°`, (sx(last[0]) + sx(cur.p[0])) / 2, (sy(last[1]) + sy(cur.p[1])) / 2 - 14, { size: 10 });
    } else {
      const a = d && d.type === 'draw' ? d.w0 : cur.p, dragged = !!(d && d.type === 'draw' && d.moved);
      if (tool === 'camera') {
        drawCamera({ _id: '~ghost', ...cameraFromGesture(a, cur.p, dragged) }, true);
      } else if (tool === 'wall' || POLYGON.has(tool) && !(dragged && gestureElement(tool, a, cur.p, true))) {
        if (dragged && tool === 'wall') { drawWall({ kind: 'wall', points: [a, cur.p], thickness: DEF.wall.thickness }); g.globalAlpha = 1; chip(`${fmt(dist2(a, cur.p), 2)} m`, (sx(a[0]) + sx(cur.p[0])) / 2, (sy(a[1]) + sy(cur.p[1])) / 2 - 14, { size: 10 }); }
        else { g.globalAlpha = 1; g.beginPath(); g.arc(sx(cur.p[0]), sy(cur.p[1]), 3.5, 0, Math.PI * 2); g.fillStyle = T.sel; g.fill(); }
      } else {
        const e = gestureElement(tool, a, cur.p, dragged);
        if (e) {
          const draw = { block: drawBox, rock: drawBox, tree: drawTree, asteroid: drawAsteroid, platform: drawPlatform, floor: drawGround, road: drawGround, water: drawGround }[e.kind];
          if (draw) draw(e);
          g.globalAlpha = 1;
          if (dragged) {
            const b = boundsOf(e), size = e.points || e.size ? `${fmt(b[2] - b[0], 2)} × ${fmt(b[3] - b[1], 2)} m` : `r ${fmt(e.crown ?? e.radius, 2)} m`;
            chip(e.kind === 'tree' || e.kind === 'asteroid' ? `r ${fmt(e.crown ?? e.radius, 2)} m` : size, sx((b[0] + b[2]) / 2), sy(b[3]) + 16, { size: 10 });
          }
        }
      }
    }
    g.restore();
  }
  function drawPerson() {
    if (!S.person.show) return;
    const x = sx(S.person.x), y = sy(S.person.z), r = Math.max(PERSON_R * V.s, 5);
    g.save();
    g.beginPath(); g.arc(x, y, r, 0, Math.PI * 2); g.fillStyle = T.person; g.globalAlpha = 0.22; g.fill(); g.globalAlpha = 1;
    g.lineWidth = 1.5; g.strokeStyle = T.person; g.stroke();
    g.beginPath(); g.arc(x, y, Math.max(r * 0.38, 1.8), 0, Math.PI * 2); g.fillStyle = T.person; g.fill();   // the head, seen from above
    g.restore();
    label('person', x + r + 6, y, T.person, 11);
    if (S.drag && S.drag.type === 'person') chip(`${fmt(S.person.x, 2)}, ${fmt(S.person.z, 2)}`, x, y - r - 12, { size: 10 });
  }
  function drawSnapRing() {
    const c = S.cursor;
    if (!c || c.kind !== 'point' || S.tool === 'select' && !S.drag) return;
    g.beginPath(); g.arc(sx(c.p[0]), sy(c.p[1]), 7, 0, Math.PI * 2); g.lineWidth = 2; g.strokeStyle = T.sel; g.stroke();
  }
  function drawDragInfo() {   // a number next to what is being moved, turned or stretched
    const d = S.drag, c = S.cursor;
    if (!d || !c || !d.moved) return;
    const at = (p, text) => chip(text, sx(p[0]), sy(p[1]) - 22, { size: 10 });
    if (d.type === 'move') at(c.p, `${fmt(c.p[0], 2)}, ${fmt(c.p[1], 2)} m`);
    else if (d.type === 'handle') {
      const o = byId(d.objId);
      if (!o) return;
      if (d.h.type === 'rotate') at(posOf(o), `${fmt(wrap180(num(o.rot_y)), 0)}°`);
      else if (d.h.type === 'radius') at(posOf(o), `radius ${fmt(num(o.crown ?? o.radius), 2)} m`);
      else if (d.h.type === 'fov') at([o.pos[0], o.pos[2]], `field of view ${fmt(o.fov, 0)}°`);
      else at(c.p, `${fmt(c.p[0], 2)}, ${fmt(c.p[1], 2)} m`);
    }
  }
  function drawScaleBar() {
    const nice = [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000];
    const len = nice.find((v) => v * V.s >= 70) || 5000, px = len * V.s, x = 18, y = vh - 18;
    g.save(); g.lineWidth = 3; g.strokeStyle = T.halo; g.lineCap = 'butt';
    const bar = () => { g.beginPath(); g.moveTo(x, y); g.lineTo(x + px, y); g.moveTo(x, y - 5); g.lineTo(x, y + 5); g.moveTo(x + px, y - 5); g.lineTo(x + px, y + 5); g.moveTo(x + px / 2, y - 3); g.lineTo(x + px / 2, y + 3); };
    bar(); g.lineWidth = 5; g.stroke(); bar(); g.lineWidth = 1.5; g.strokeStyle = T.text; g.stroke();
    g.restore();
    label(len >= 1 ? `${len} m` : `${fmt(len * 100, 0)} cm`, x + px / 2, y - 13, T.text, 11);
  }
  function drawAxes() {   // x to the right, z down the screen
    const x = vw - 74, y = 22;
    g.save(); g.lineWidth = 1.5; g.strokeStyle = T.muted; g.fillStyle = T.muted; g.lineCap = 'round';
    g.beginPath(); g.moveTo(x, y); g.lineTo(x + 24, y); g.moveTo(x + 20, y - 3); g.lineTo(x + 24, y); g.lineTo(x + 20, y + 3);
    g.moveTo(x, y); g.lineTo(x, y + 24); g.moveTo(x - 3, y + 20); g.lineTo(x, y + 24); g.lineTo(x + 3, y + 20); g.stroke();
    g.restore();
    label('x', x + 33, y, T.muted, 11); label('z', x, y + 34, T.muted, 11);
  }
  function drawMarquee() {
    const d = S.drag;
    if (!d || d.type !== 'marquee') return;
    const x = Math.min(d.p0[0], d.p1[0]), y = Math.min(d.p0[1], d.p1[1]), w = Math.abs(d.p1[0] - d.p0[0]), h = Math.abs(d.p1[1] - d.p0[1]);
    g.save(); g.fillStyle = T.selFill; g.fillRect(x, y, w, h); g.setLineDash([5, 3]); g.lineWidth = 1; g.strokeStyle = T.sel; g.strokeRect(x + 0.5, y + 0.5, w, h); g.restore();
  }
  function liveInfo() {
    const d = S.drag, dr = S.draft;
    if (d && d.type === 'marquee') return `${selectionInRect(d).length} inside the box`;
    if (dr && dr.points.length) return `${LABEL[dr.tool]}: ${dr.points.length} point${dr.points.length > 1 ? 's' : ''} · ${fmt(pathLength(dr.points), 2)} m so far. ${dr.points.length >= need(dr.tool) ? 'Enter or double-click finishes. ' : ''}Backspace removes the last point, Esc cancels.`;
    return '';
  }
  function describe(o) {   // what the status line says about the item under the pointer
    const k = kindOf(o), q = o.name ? ` “${o.name}”` : '', s = sizeOf(o), lib = o.asset_id && S.library.find((a) => a.id === o.asset_id);
    const link = lib ? `, linked to ${lib.name}` : o.asset_id ? ', linked to a library item' : '';
    if (k === 'wall') return `Wall${q}: ${fmt(pathLength(o.points || []), 2)} m long, ${fmt(num(o.height, DEFAULTS.wall.height), 2)} m high, ${fmt(wallThickness(o), 2)} m thick`;
    if (k === 'platform') return `Platform${q}: ${fmt(polyArea(o.points || []), 1)} m², raised ${fmt(num(o.height, DEFAULTS.platform.height), 2)} m`;
    if (GROUND.has(k)) return `${LABEL[k]}${q}: ${fmt(polyArea(o.points || []), 1)} m² of painted ground`;
    if (k === 'block' || k === 'rock') return `${LABEL[k]}${q}: ${fmt(s[0], 2)} × ${fmt(s[2], 2)} m, ${fmt(s[1], 2)} m high, turned ${fmt(wrap180(num(o.rot_y)), 0)}°${link}`;
    if (k === 'tree') return `Tree${q}: ${fmt(num(o.height, DEFAULTS.tree.height), 1)} m high, crown radius ${fmt(num(o.crown, DEFAULTS.tree.crown), 2)} m${link}`;
    if (k === 'asteroid') return `Asteroid${q}: radius ${fmt(num(o.radius, DEFAULTS.asteroid.radius), 2)} m, ${fmt(baseY(o), 1)} m up`;
    return `Camera${q}: field of view ${fmt(o.fov, 0)}°, stands at ${o.pos.map((v) => fmt(v, 1)).join(', ')}, looks at ${o.target.map((v) => fmt(v, 1)).join(', ')}`;
  }
  let lastHint = '', lastCoord = '';
  function renderStatus() {
    const t = TOOLS.find((x) => x.id === S.tool), hov = S.tool === 'select' && !S.drag && S.hover ? byId(S.hover) : null;
    const h = liveInfo() || S.note || (hov && describe(hov)) || t.hint, c = S.coords ? `x ${fmt(S.coords[0], 2)}   z ${fmt(S.coords[1], 2)} m` : '';
    if (h !== lastHint) { lastHint = h; hintEl.textContent = h; hintEl.title = h; }
    if (c !== lastCoord) { lastCoord = c; coordEl.textContent = c; }
  }
  function say(msg, kind = 'info') {
    try { toast(msg, kind); } catch { /* the page has no toast area */ }
    S.note = msg; renderStatus();
    later(() => { if (S.note === msg) { S.note = ''; renderStatus(); } }, 6000);
  }

  // ---- pointer ------------------------------------------------------------------------------------------------------
  const modsOf = (e) => ({ shift: e.shiftKey, free: e.ctrlKey || e.metaKey });
  const capture = (e) => { try { canvas.setPointerCapture(e.pointerId); } catch { /* a synthetic pointer: no capture, the drag still works inside the canvas */ } };
  function selectionInRect(d) {
    const a = world(d.p0), b = world(d.p1), x0 = Math.min(a[0], b[0]), x1 = Math.max(a[0], b[0]), z0 = Math.min(a[1], b[1]), z1 = Math.max(a[1], b[1]);
    const hit = [...S.plan.elements, ...S.plan.cameras].filter((o) => touches(o, [x0, z0, x1, z1])).map(idOf);
    return [...new Set([...(d.additive ? d.base : []), ...hit])];
  }
  function onDown(e) {
    measure(); S.mods = modsOf(e); focusRoot();
    const p = ptr(e);
    if (e.button === 1 || e.button === 2 || (e.button === 0 && S.space)) {
      S.drag = { type: 'pan', id: e.pointerId, p0: p, cx: V.cx, cz: V.cz };
      capture(e); canvas.classList.add('panning');
      e.preventDefault();
      return;
    }
    if (e.button !== 0) return;
    endTx();
    capture(e);
    const w = world(p);
    if (S.tool === 'select') return downSelect(e, p, w);
    const sp = snapPt(w, { from: draftPoints().slice(-1)[0], extra: draftPoints() });
    S.cursor = sp;
    S.drag = { type: 'draw', id: e.pointerId, p0: p, w0: sp.p, moved: false };
    invalidate();
  }
  function downSelect(e, p, w) {
    if (hitPerson(w[0], w[1])) { S.drag = { type: 'person', id: e.pointerId, off: [S.person.x - w[0], S.person.z - w[1]] }; invalidate(); return; }
    const h = !e.shiftKey ? handleAt(p) : null;
    if (h) { startHandle(h, e); return; }
    const hit = hitItem(w[0], w[1]);
    if (e.shiftKey) {   // a click toggles the item; a drag becomes a box that adds to the selection
      S.drag = { type: 'marquee', id: e.pointerId, p0: p, p1: p, additive: true, base: [...S.sel], toggle: hit, moved: false };
      return;
    }
    if (hit && GROUND.has(byId(hit).kind) && !S.sel.includes(hit)) {
      // Painted ground is big and sits under everything: a click selects it, but a drag from it box-selects, so a floor is never
      // moved by accident. Once it is selected, dragging it moves it.
      S.sel = [hit]; changed();
      S.drag = { type: 'marquee', id: e.pointerId, p0: p, p1: p, additive: false, base: [], moved: false };
      return;
    }
    if (hit) {
      if (!S.sel.includes(hit)) { S.sel = [hit]; changed(); }
      const starts = new Map(selItems().map((o) => [idOf(o), clone(o)]));
      S.drag = { type: 'move', id: e.pointerId, ids: [...S.sel], primary: hit, down: w, starts, moved: false, clickedHit: hit };
    } else {
      if (S.sel.length) { S.sel = []; changed(); }
      S.drag = { type: 'marquee', id: e.pointerId, p0: p, p1: p, additive: false, base: [], moved: false };
    }
  }
  function onMove(e) {
    measure(); S.mods = modsOf(e); S.inside = true;
    const p = ptr(e), d = S.drag;
    if (d && d.id !== e.pointerId) return;
    const w = world(p);
    S.coords = w;
    if (d) { dragMove(d, e, p, w); return; }
    if (S.tool === 'select') {
      const h = handleAt(p), id = h ? null : hitPerson(w[0], w[1]) ? '~person' : hitItem(w[0], w[1]);
      const hk = h ? h.key : null;
      if (hk !== S.hoverHandle || id !== S.hover) { S.hoverHandle = hk; S.hover = id; }
      canvas.style.cursor = h ? 'pointer' : id === '~person' ? 'grab' : id ? 'move' : '';
      S.cursor = null;
    } else S.cursor = snapPt(w, { from: draftPoints().slice(-1)[0], extra: draftPoints() });
    invalidate();
  }
  function dragMove(d, e, p, w) {
    if (d.type === 'pan') { V.cx = d.cx - (p[0] - d.p0[0]) / V.s; V.cz = d.cz - (p[1] - d.p0[1]) / V.s; }
    else if (d.type === 'person') { S.person.x = r3(w[0] + d.off[0]); S.person.z = r3(w[1] + d.off[1]); }
    else if (d.type === 'handle') { dragHandle(d, w); return; }
    else if (d.type === 'move') {
      if (!d.moved && Math.hypot(p[0] - ptrAt(d.down)[0], p[1] - ptrAt(d.down)[1]) < 3) return;
      if (!d.moved) { d.moved = true; beginTx(); }
      const prim = d.starts.get(d.primary), a0 = anchorOf(prim);
      const raw = [a0[0] + (w[0] - d.down[0]), a0[1] + (w[1] - d.down[1])];
      const sp = snapPt(raw, { exclude: new Set(d.ids), shift: false });
      S.cursor = sp;
      const dx = sp.p[0] - a0[0], dz = sp.p[1] - a0[1];
      for (const id of d.ids) { const o = byId(id); if (o) translate(o, d.starts.get(id), dx, dz); }
      changed();
      return;
    } else if (d.type === 'marquee') {
      d.p1 = p;
      if (!d.moved && Math.hypot(p[0] - d.p0[0], p[1] - d.p0[1]) < 4) return;
      d.moved = true;
    } else if (d.type === 'draw') {
      const sp = snapPt(w, { from: fromPoint(d), extra: draftPoints() });
      S.cursor = sp;
      if (Math.hypot(p[0] - d.p0[0], p[1] - d.p0[1]) > 5) d.moved = true;
    }
    invalidate();
  }
  const ptrAt = (w) => [sx(w[0]), sy(w[1])];
  function onUp(e) {
    const d = S.drag;
    if (!d || d.id !== e.pointerId) return;
    S.mods = modsOf(e);
    const p = ptr(e), w = world(p);
    S.drag = null;
    canvas.classList.remove('panning');
    try { canvas.releasePointerCapture(e.pointerId); } catch { /* already released */ }
    if (d.type === 'handle' || d.type === 'move') endTx();
    if (d.type === 'move' && !d.moved) {
      // a click on something inside a larger selection narrows the selection to it
      if (S.sel.length > 1 && !e.shiftKey) { S.sel = [d.clickedHit]; changed(); }
    }
    if (d.type === 'marquee') {
      if (!d.moved) { if (d.toggle) select(S.sel.includes(d.toggle) ? S.sel.filter((id) => id !== d.toggle) : [...S.sel, d.toggle]); }   // a click: the press did the rest
      else select(selectionInRect(d));
    }
    if (d.type === 'draw') upDraw(d, p, w);
    if (d.type === 'person' || d.type === 'pan') canvas.style.cursor = S.tool === 'select' ? '' : 'crosshair';
    S.cursor = S.tool === 'select' ? null : snapPt(w, { from: draftPoints().slice(-1)[0], extra: draftPoints() });
    changed();
  }
  function upDraw(d, p, w) {
    const tool = S.tool, sp = snapPt(w, { from: fromPoint(d), extra: draftPoints() });
    const a = d.w0, b = sp.p, dragged = d.moved && dist2(a, b) > 1e-6;
    if (tool === 'camera') { const c = cameraFromGesture(a, b, dragged); addCamera(c.pos, c.target, c.fov); return; }
    if (tool === 'wall' || POLYGON.has(tool)) {
      if (dragged && !S.draft) {   // a fresh drag: a rectangle for a polygon, a first segment for a wall
        if (tool === 'wall') { S.draft = { tool, points: [a, b] }; S.lastClick = null; return; }
        const e = gestureElement(tool, a, b, true);
        if (e) { addElement(e); return; }
      }
      if (dragged && S.draft) addDraftPoint(b, ptrAt(b)); else addDraftPoint(a, d.p0);   // a click, or a click that slid a little
      return;
    }
    const e = gestureElement(tool, a, b, dragged);
    if (e) addElement(e);
  }
  function onLeave() { S.coords = null; S.hover = null; S.hoverHandle = null; if (!S.drag) S.cursor = null; invalidate(); }   // the pointer may still be over the editor's panels
  function onCancel(e) {
    const d = S.drag;
    if (!d || d.id !== e.pointerId) return;
    S.drag = null; canvas.classList.remove('panning');
    if (d.type === 'handle' || d.type === 'move') { cancelTx(); }
    changed();
  }
  function onWheel(e) {
    e.preventDefault();
    measure();
    const p = ptr(e);
    zoomAt(p[0], p[1], Math.exp(-e.deltaY * (e.deltaMode === 1 ? 0.05 : e.deltaMode === 2 ? 0.5 : e.ctrlKey ? 0.01 : 0.0016)));   // ctrl: a trackpad pinch
  }
  function onDbl(e) {
    if (S.tool !== 'select') return;
    const h = handleAt(ptr(e)), o = selItems()[0];
    if (h && h.type === 'vertex' && selItems().length === 1 && o.points) {   // double-click a corner to remove it
      const min = POLYGON.has(o.kind) ? 3 : 2;
      if (o.points.length > min) { beginTx(); o.points.splice(h.index, 1); endTx(); S.hoverHandle = null; changed(); }
    }
  }

  // ---- keyboard ------------------------------------------------------------------------------------------------------
  const isField = (t) => !!t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable);
  function inScope() {
    if (destroyed || !root.isConnected || document.querySelector('#modal-root .modal-wrap')) return false;
    const a = document.activeElement;
    return root.contains(a) || (S.inside && (!a || a === document.body || a === document.documentElement));
  }
  const stop = (e) => { e.preventDefault(); e.stopPropagation(); };
  function onKeyDown(e) {
    if (!inScope()) return;
    S.mods = modsOf(e);
    const k = e.key, lk = k.length === 1 ? k.toLowerCase() : k, mod = e.ctrlKey || e.metaKey, typing = isField(e.target);
    if (mod && !e.altKey) {
      if (lk === 's') { stop(e); save(); return; }
      if (typing) return;   // inside a field Ctrl+Z, Ctrl+A and the like keep editing the text
      if (lk === 'z') { stop(e); if (e.shiftKey) redo(); else undo(); } else if (lk === 'y') { stop(e); redo(); }
      else if (lk === 'd') { stop(e); duplicateSelection(); } else if (lk === 'a') { stop(e); if (S.tool !== 'select') setTool('select'); select([...S.plan.elements.map((x) => x.id), ...S.plan.cameras.map((c) => c._id)]); }
      return;
    }
    if (e.altKey || e.metaKey) return;
    if (typing) { if (k === 'Escape' || (k === 'Enter' && e.target.tagName !== 'TEXTAREA')) { stop(e); e.target.blur(); focusRoot(); } return; }
    if (S.drag) { if (k === 'Escape') { stop(e); const d = S.drag; S.drag = null; canvas.classList.remove('panning'); if (d.type === 'handle' || d.type === 'move') cancelTx(); changed(); } return; }
    if (k === ' ') {   // Space + drag pans; on a focused button or summary it still presses it
      if (e.target.closest && e.target.closest('button, summary, a')) return;
      stop(e); if (!S.space) { S.space = true; canvas.classList.add('pan-ready'); } return;
    }
    const tool = TOOLS.find((t) => t.key.toLowerCase() === lk);
    if (tool && !e.repeat) { stop(e); setTool(tool.id); return; }
    if (k === 'Escape') { stop(e); if (S.draft) cancelDraft(); else if (S.sel.length) select([]); else setTool('select'); return; }
    if (k === 'Enter') { if (S.draft) { stop(e); finishDraft(); } return; }
    if (k === 'Delete' || k === 'Backspace') {
      stop(e);
      if (S.draft && S.draft.points.length) { S.draft.points.pop(); if (!S.draft.points.length) S.draft = null; invalidate(); renderStatus(); } else deleteSelection();
      return;
    }
    if (k.startsWith('Arrow')) {
      const st = e.shiftKey ? 1 : 0.1, dx = k === 'ArrowLeft' ? -1 : k === 'ArrowRight' ? 1 : 0, dz = k === 'ArrowUp' ? -1 : k === 'ArrowDown' ? 1 : 0;
      stop(e);
      if (S.sel.length) nudge(dx * st, dz * st);
      else { V.cx += (dx * (e.shiftKey ? 160 : 40)) / V.s; V.cz += (dz * (e.shiftKey ? 160 : 40)) / V.s; invalidate(); }   // nothing selected: the arrows pan
      return;
    }
    if (k === '0' || k === 'Home') { stop(e); fitView(); invalidate(); return; }
    if (k === '+' || k === '=') { stop(e); zoomBy(1.25); } else if (k === '-' || k === '_') { stop(e); zoomBy(1 / 1.25); }
  }
  function onKeyUp(e) {
    S.mods = modsOf(e);
    if (e.key === ' ' && S.space) { S.space = false; canvas.classList.remove('pan-ready'); if (inScope()) e.preventDefault(); }
    if (e.key === 'Shift' || e.key === 'Control' || e.key === 'Meta') invalidate();
  }

  // ---- the side panel ------------------------------------------------------------------------------------------------
  let toolFields = [], selFields = [];
  const sigs = { tool: null, sel: null, list: null };   // what each card was last built for; null = never built
  const fill = (node, ...kids) => node.replaceChildren(...kids.flat().filter(Boolean));
  const edit = (fn) => { beginTx(); fn(); changed(); };
  function nField(label, o) {   // a number field. o: { get, set, min, max, step, digits, plain, compact, wide, title }
    const input = el('input', { type: 'number', step: o.step ?? 0.1, min: o.min, max: o.max, 'aria-label': label, title: o.title });
    const clampv = (v) => clamp(v, o.min ?? -Infinity, o.max ?? Infinity);
    const f = {
      el: el('label', { class: `pe-f${o.wide ? ' wide' : ''}${o.compact ? ' compact' : ''}`, title: o.title || label }, o.compact ? null : el('span', {}, label), input),
      sync(force) { if (!force && document.activeElement === input) return; const v = o.get(); input.value = v === null || v === undefined || Number.isNaN(v) ? '' : fmt(v, o.digits ?? 2); },
    };
    input.addEventListener('input', () => {
      const v = parseFloat(input.value);
      if (!Number.isFinite(v)) return;
      if (o.plain) { o.set(clampv(v)); invalidate(); } else edit(() => o.set(clampv(v)));
    });
    input.addEventListener('change', () => {
      const v = parseFloat(input.value);
      if (Number.isFinite(v)) { if (o.plain) o.set(clampv(v)); else { beginTx(); o.set(clampv(v)); } }
      if (!o.plain) { endTx(); changed(); } else invalidate();
      f.sync(true);
    });
    return f;
  }
  function tField(label, o) {   // a text field. o: { get, set, placeholder, commit, wide }
    const input = el('input', { type: 'text', placeholder: o.placeholder || '', 'aria-label': label, autocomplete: 'off' });
    const f = {
      el: el('label', { class: `pe-f${o.wide ? ' wide' : ''}` }, el('span', {}, label), input),
      sync(force) { if (!force && document.activeElement === input) return; input.value = o.get() ?? ''; if (o.getPlaceholder) input.placeholder = o.getPlaceholder(); },
    };
    input.addEventListener('input', () => edit(() => o.set(input.value.trim())));
    input.addEventListener('change', () => { if (o.commit) { beginTx(); o.commit(input.value.trim()); } endTx(); changed(); f.sync(true); });
    return f;
  }
  function sField(label, o) {   // a select. o: { get, set, options: [[value, label]], wide }
    const input = el('select', { 'aria-label': label }, o.options.map(([v, l]) => el('option', { value: v }, l)));
    const f = { el: el('label', { class: `pe-f${o.wide ? ' wide' : ''}` }, el('span', {}, label), input), sync() { input.value = o.get(); } };
    input.addEventListener('change', () => { if (o.plain) { o.set(input.value); invalidate(); return; } beginTx(); o.set(input.value); endTx(); changed(); });
    return f;
  }
  const textLine = (fn, cls = '') => { const n = el('div', { class: `pe-info ${cls}`.trim() }); return { el: n, sync() { n.textContent = fn(); } }; };
  const btnRow = (...btns) => ({ el: el('div', { class: 'pe-actions' }, ...btns), sync() {} });
  const actionBtn = (ico, label, title, fn, cls = '') => el('button', { type: 'button', class: `pe-btn ${cls}`.trim(), title, onclick: () => { fn(); focusRoot(); } }, icon(ico, 14), el('span', {}, label));

  function buildToolCard() {
    const t = TOOLS.find((x) => x.id === S.tool);
    toolFields = [];
    const add = (f) => { toolFields.push(f); return f.el; };
    const plain = (o) => ({ plain: true, ...o });
    const D = DEF[S.tool];
    const fields = {
      wall: () => [add(nField('Height (m)', plain({ get: () => D.height, set: (v) => { D.height = v; }, min: 0.1, max: 100 }))),
        add(nField('Thickness (m)', plain({ get: () => D.thickness, set: (v) => { D.thickness = v; }, min: 0.02, max: 5, step: 0.05 })))],
      platform: () => [add(nField('Height (m)', plain({ get: () => D.height, set: (v) => { D.height = v; }, min: 0.02, max: 100, step: 0.05 })))],
      block: () => [add(sField('Shape', plain({ options: SHAPES, get: () => D.shape, set: (v) => { D.shape = v; }, wide: true }))),
        add(nField('Width (m)', plain({ get: () => D.w, set: (v) => { D.w = v; }, min: MIN_SIDE, max: 500 }))),
        add(nField('Depth (m)', plain({ get: () => D.d, set: (v) => { D.d = v; }, min: MIN_SIDE, max: 500 }))),
        add(nField('Height (m)', plain({ get: () => D.h, set: (v) => { D.h = v; }, min: 0.02, max: 100, wide: true })))],
      rock: () => [add(nField('Width (m)', plain({ get: () => D.w, set: (v) => { D.w = v; }, min: MIN_SIDE, max: 500 }))),
        add(nField('Depth (m)', plain({ get: () => D.d, set: (v) => { D.d = v; }, min: MIN_SIDE, max: 500 }))),
        add(nField('Height (m)', plain({ get: () => D.h, set: (v) => { D.h = v; }, min: 0.02, max: 100, wide: true })))],
      tree: () => [add(nField('Height (m)', plain({ get: () => D.height, set: (v) => { D.height = v; }, min: 0.2, max: 200 }))),
        add(nField('Crown radius (m)', plain({ get: () => D.crown, set: (v) => { D.crown = v; }, min: 0.2, max: 50 })))],
      asteroid: () => [add(nField('Radius (m)', plain({ get: () => D.radius, set: (v) => { D.radius = v; }, min: 0.1, max: 500 }))),
        add(nField('Height y (m)', plain({ get: () => D.y, set: (v) => { D.y = v; }, step: 0.5 })))],
      camera: () => [add(nField('Field of view (°)', plain({ get: () => D.fov, set: (v) => { D.fov = v; }, min: 5, max: 150, step: 1, digits: 0, wide: true })))],
    }[S.tool];
    fill(cardTool,
      el('div', { class: 'pe-toolhead' }, icon(t.icon), el('b', {}, t.label), el('kbd', {}, t.key)),
      el('p', { class: 'pe-note' }, t.hint),
      fields ? el('div', { class: 'pe-sub' }, `New ${t.label.toLowerCase()}s start with`) : null,
      fields ? el('div', { class: 'pe-fields' }, fields()) : null);
    for (const f of toolFields) f.sync(true);
  }
  function pointsEditor(id) {
    const o0 = byId(id), min = POLYGON.has(o0.kind) ? 3 : 2;
    const rows = el('div', { class: 'pe-pts' });
    const det = el('details', { class: 'pe-points' }, el('summary', {}, `Points (${o0.points.length})`), rows);
    o0.points.forEach((_, i) => {
      const fx = nField(`Point ${i + 1} x`, { get: () => byId(id)?.points[i]?.[0], set: (v) => { const o = byId(id); o.points[i] = [r3(v), o.points[i][1]]; }, step: 0.1, compact: true });
      const fz = nField(`Point ${i + 1} z`, { get: () => byId(id)?.points[i]?.[1], set: (v) => { const o = byId(id); o.points[i] = [o.points[i][0], r3(v)]; }, step: 0.1, compact: true });
      selFields.push(fx, fz);
      const del = el('button', { type: 'button', class: 'pe-ib', title: 'Remove this point', 'aria-label': `Remove point ${i + 1}`, disabled: o0.points.length <= min,
        onclick: () => { const o = byId(id); if (o && o.points.length > min) { edit(() => { o.points.splice(i, 1); }); endTx(); } } }, icon('x', 12));
      rows.append(el('div', { class: 'pe-pt' }, el('span', { class: 'pe-pt-i' }, i + 1), fx.el, fz.el, del));
    });
    det.open = o0.points.length <= 6;
    return det;
  }
  function libraryField(id) {
    const select = el('select', { 'aria-label': 'Library item' });
    const thumb = el('span', { class: 'pe-thumb', 'aria-hidden': 'true' });
    const note = el('small', { class: 'pe-info' });
    const f = {
      el: el('div', { class: 'pe-f wide' }, el('span', {}, 'Library item'), el('div', { class: 'pe-link' }, thumb, select), note),
      sync() {
        const o = byId(id), cur = o?.asset_id || '', item = S.library.find((a) => a.id === cur);
        select.value = cur;
        const blob = item && Object.values(item.views || {}).map((v) => v.approved?.blob).find(Boolean);
        thumb.replaceChildren(blob ? el('img', { src: api.blobUrl(blob), alt: '' }) : item ? (item.name[0] || '?').toUpperCase() : icon('block', 16));
        note.textContent = !S.library.length ? S.libraryNote : cur && !item ? `Item ${cur} is not in the library (any more).` : cur ? 'Staged with this item’s drawing and 3D model.' : 'A plain shape unless linked.';
      },
    };
    select.append(el('option', { value: '' }, 'None (plain shape)'));
    const cur = byId(id)?.asset_id;
    if (cur && !S.library.some((a) => a.id === cur)) select.append(el('option', { value: cur }, `(unknown item ${cur})`));
    for (const [kind, title] of LIBRARY) {
      const items = S.library.filter((a) => a.kind === kind);
      if (items.length) select.append(el('optgroup', { label: title }, items.map((a) => el('option', { value: a.id }, a.name))));
    }
    select.addEventListener('change', () => {
      beginTx();
      const o = byId(id), v = select.value, item = S.library.find((a) => a.id === v);
      if (v) { o.asset_id = v; if (!o.name && item) o.name = item.name; } else delete o.asset_id;
      endTx(); changed();
    });
    return f;
  }
  function buildSelCard() {
    selFields = [];
    const add = (f) => { selFields.push(f); return f.el; };
    const items = selItems();
    if (!items.length) return planCard(add);
    if (items.length > 1) return multiCard(items, add);
    const o = items[0], id = idOf(o), k = kindOf(o), get = () => byId(id);
    // Small field makers, each reading and writing the item by id (undo swaps the plan's objects, so never hold one).
    const prop = (key, label, dflt, more = {}) => add(nField(label, { get: () => num(get()[key], dflt), set: (v) => { get()[key] = r3(v); }, ...more }));
    const side = (i, label, more = {}) => add(nField(label, { get: () => sizeOf(get())[i], set: (v) => { const s = sizeOf(get()); s[i] = r3(v); get().size = s; }, ...more }));
    const at = () => [add(nField('Position x (m)', { get: () => posOf(get())[0], set: (v) => setPos(get(), v, posOf(get())[1]) })),
      add(nField('Position z (m)', { get: () => posOf(get())[1], set: (v) => setPos(get(), posOf(get())[0], v) }))];
    const xyz = (key, verb) => ['x', 'y', 'z'].map((a, i) => add(nField(`${verb} ${a} (m)`, { get: () => get()[key][i], set: (v) => { get()[key][i] = r3(v); } })));
    const name = () => add(tField('Name', { wide: true, get: () => get()?.name ?? '', getPlaceholder: () => (get() ? labelOf(get()) : ''),
      set: (v) => { const t = get(); if (v) t.name = v; else delete t.name; } }));
    const info = (fn, cls) => add(textLine(fn, cls));
    const fieldsOf = {
      wall: () => [name(), prop('height', 'Height (m)', DEFAULTS.wall.height, { min: 0.1, max: 100 }),
        prop('thickness', 'Thickness (m)', DEFAULTS.wall.thickness, { min: 0.02, max: 5, step: 0.05 }),
        info(() => { const p = get().points || []; return `${Math.max(0, p.length - 1)} segment${p.length === 2 ? '' : 's'} · ${fmt(pathLength(p), 2)} m of wall${isClosedWall(get()) ? ' (closed)' : ''}`; })],
      platform: () => [name(), prop('height', 'Height (m)', DEFAULTS.platform.height, { min: 0.02, max: 100, step: 0.05, wide: true }),
        info(() => `${fmt(polyArea(get().points || []), 2)} m² · staged as a box over the bounding box of its points`)],
      block: () => [name(),
        add(sField('Shape', { options: SHAPES, get: () => shapeOf(get()), wide: true,   // a block is a box and a rock an ellipsoid unless said otherwise
          set: (v) => { const t = get(); if (v === (t.kind === 'rock' ? 'sphere' : 'box')) delete t.shape; else t.shape = v; } })),
        side(0, 'Width (m)', { min: MIN_SIDE, max: 500 }), side(2, 'Depth (m)', { min: MIN_SIDE, max: 500 }), side(1, 'Height (m)', { min: 0.02, max: 100 }),
        add(nField('Rotation (°)', { get: () => wrap180(num(get().rot_y)), set: (v) => { get().rot_y = r3(wrap180(v)); }, step: 5, digits: 1, title: 'Counter-clockwise on the plan' })),
        ...at(),
        add(nField('Raised by (m)', { get: () => baseY(get()), set: (v) => { const t = get(), [x, z] = posOf(t); t.pos = v ? [r3(x), r3(v), r3(z)] : [r3(x), r3(z)]; }, title: 'Height of its base above the floor' }))],
      tree: () => [name(), ...at(), prop('height', 'Height (m)', DEFAULTS.tree.height, { min: 0.2, max: 200 }), prop('crown', 'Crown radius (m)', DEFAULTS.tree.crown, { min: 0.2, max: 50 })],
      asteroid: () => [name(), ...at(), prop('radius', 'Radius (m)', DEFAULTS.asteroid.radius, { min: 0.1, max: 500 }),
        add(nField('Height y (m)', { get: () => baseY(get()), set: (v) => { const t = get(), [x, z] = posOf(t); t.pos = [r3(x), r3(v), r3(z)]; }, step: 0.5, title: 'Height of its center above the floor' }))],
      camera: () => [add(tField('Name', { wide: true, get: () => get()?.name ?? '', getPlaceholder: () => 'Camera', set: (v) => { if (v) get().name = v; },
        commit: (v) => { get().name = v || newCameraName(); } })),
      add(nField('Field of view (°)', { get: () => get().fov, set: (v) => { get().fov = clamp(r3(v), 5, 150); }, min: 5, max: 150, step: 1, digits: 1, wide: true, title: 'Vertical field of view, as the shot camera uses it' })),
      info(() => (S.plan.cameras.some((c) => c !== get() && c.name === get().name) ? 'Another camera has this name; shots find a plan camera by its name.' : ''), 'warn'),
      ...xyz('pos', 'Stands at'), ...xyz('target', 'Looks at')],
    };
    fieldsOf.rock = fieldsOf.block;
    fieldsOf.floor = fieldsOf.road = fieldsOf.water = () => [name(), info(() => `${fmt(polyArea(get().points || []), 2)} m² of painted ground`)];
    const list = fieldsOf[k]();
    if (LINKABLE.has(k)) list.push(add(libraryField(id)));
    fill(cardSel,
      el('h3', {}, el('span', {}, LABEL[k]), el('small', {}, isCam(o) ? 'plan camera' : o.id)),
      el('div', { class: k === 'camera' ? 'pe-fields c3' : 'pe-fields' }, list),
      o.points ? pointsEditor(id) : null,
      btnRow(actionBtn('copy', 'Duplicate', 'Duplicate (Ctrl+D)', duplicateSelection), actionBtn('trash', 'Delete', 'Delete (Delete or Backspace)', deleteSelection, 'danger')).el);
    for (const f of selFields) f.sync(true);
  }
  function planCard(add) {
    const els = S.plan.elements.length, cams = S.plan.cameras.length;
    fill(cardSel,
      el('h3', {}, el('span', {}, 'Plan area'), el('small', {}, 'centered on 0, 0')),
      el('div', { class: 'pe-fields' },
        add(nField('Width, x (m)', { get: () => S.plan.size[0], set: (v) => { S.plan.size = [r3(v), S.plan.size[1]]; }, min: 2, max: 5000, step: 1 })),
        add(nField('Depth, z (m)', { get: () => S.plan.size[1], set: (v) => { S.plan.size = [S.plan.size[0], r3(v)]; }, min: 2, max: 5000, step: 1 }))),
      add(textLine(() => {
        const n = S.plan.elements.length, c = S.plan.cameras.length, b = stagedBlocks(S.plan.elements), g = S.plan.elements.filter((e) => GROUND.has(e.kind)).length;
        return `${n} element${n === 1 ? '' : 's'} · ${c} camera${c === 1 ? '' : 's'}. Staging it makes ${b} layout block${b === 1 ? '' : 's'}${g ? `; ${g} ground area${g === 1 ? ' is' : 's are'} painted instead` : ''}.`;
      })),
      btnRow(actionBtn('fit', 'Fit area to content', 'Resize the drawing area to enclose everything drawn', fitAreaToContent)).el,
      !els && !cams ? el('p', { class: 'pe-note' }, 'The plan is empty. Pick a tool on the left and draw; the person circle shows the size of a human.') : null);
    for (const f of selFields) f.sync(true);
  }
  function multiCard(items, add) {
    const counts = {};
    items.forEach((o) => { counts[kindOf(o)] = (counts[kindOf(o)] || 0) + 1; });
    fill(cardSel,
      el('h3', {}, el('span', {}, `${items.length} selected`), el('small', {}, Object.entries(counts).map(([k, n]) => `${n} ${LABEL[k].toLowerCase()}${n > 1 ? 's' : ''}`).join(', '))),
      el('p', { class: 'pe-note' }, 'Drag any of them to move them together, or use the arrow keys. Click one to work on it alone.'),
      btnRow(actionBtn('copy', 'Duplicate', 'Duplicate (Ctrl+D)', duplicateSelection), actionBtn('trash', 'Delete', 'Delete (Delete or Backspace)', deleteSelection, 'danger')).el);
  }
  function buildListCard() {
    const all = [...S.plan.elements, ...S.plan.cameras];
    const meta = (o) => {
      const k = kindOf(o);
      if (k === 'wall') return `${fmt(pathLength(o.points || []), 1)} m`;
      if (POLYGON.has(k)) return `${fmt(polyArea(o.points || []), 1)} m²`;
      if (k === 'block' || k === 'rock') { const s = sizeOf(o); return `${fmt(s[0], 1)} × ${fmt(s[2], 1)}`; }
      if (k === 'tree') return `h ${fmt(num(o.height, 6), 1)}`;
      if (k === 'asteroid') return `r ${fmt(num(o.radius, 2), 1)}`;
      return `${fmt(o.fov, 0)}°`;
    };
    fill(cardList,
      el('h3', {}, el('span', {}, 'In this plan'), el('small', {}, `${all.length}`)),
      all.length ? el('div', { class: 'pe-list' }, all.map((o) => el('button', { type: 'button', class: 'pe-li', 'data-id': idOf(o), title: `${labelOf(o)}: click to select, double-click to bring it into view`,
        onclick: (e) => { if (e.shiftKey) select(S.sel.includes(idOf(o)) ? S.sel.filter((x) => x !== idOf(o)) : [...S.sel, idOf(o)]); else select([idOf(o)]); focusRoot(); },
        ondblclick: () => { frameBounds(boundsOf(o), 6); invalidate(); },   // double-click: bring it into view
        onpointerenter: () => { S.hover = idOf(o); invalidate(); }, onpointerleave: () => { S.hover = null; invalidate(); } },
      icon(isCam(o) ? 'camera' : TOOLS.find((t) => t.id === o.kind)?.icon || 'block', 14), el('span', { class: 'pe-li-n' }, labelOf(o)), el('small', {}, meta(o)))))
        : el('p', { class: 'pe-note' }, 'Nothing yet.'));
    paintListSel();
  }
  function paintListSel() { cardList.querySelectorAll('.pe-li').forEach((b) => b.classList.toggle('sel', S.sel.includes(b.dataset.id))); }
  function selSig() {
    const items = selItems();
    if (items.length !== 1) return items.map(idOf).join(',');
    const o = items[0];
    return [idOf(o), kindOf(o), (o.points || []).length, S.library.length, o.asset_id || ''].join('|');
  }
  const listSig = () => JSON.stringify([S.plan.elements.map((e) => [e.id, e.kind, e.name, e.height, e.crown, e.radius, e.size, (e.points || []).length, e.points && pathLength(e.points)]), S.plan.cameras.map((c) => [c._id, c.name, c.fov])]);
  function syncInspector() {
    if (sigs.tool !== S.tool) { sigs.tool = S.tool; buildToolCard(); }
    const ss = selSig();
    if (sigs.sel !== ss) { sigs.sel = ss; buildSelCard(); } else for (const f of selFields) f.sync();
    const ls = listSig();
    if (sigs.list !== ls) { sigs.list = ls; buildListCard(); } else paintListSel();
  }

  // ---- state shown in the bar, library, save -------------------------------------------------------------------------
  function syncDirty() {
    const d = cleanJson() !== S.saved;
    if (d !== S.dirty) { S.dirty = d; try { opts.onDirty?.(d); } catch (e) { console.error(e); } }
    paintSave();
  }
  function paintSave() {
    bSave.disabled = S.saving || !S.dirty;
    const t = S.saving ? 'Saving…' : S.dirty ? 'Unsaved changes' : S.savedAt ? `Saved ${new Date(S.savedAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}` : 'No changes';
    saveNote.textContent = t; saveNote.className = `pe-savenote ${S.saving ? 'busy' : S.dirty ? 'dirty' : 'clean'}`;
  }
  function changed() { invalidate(); syncDirty(); syncInspector(); syncButtons(); }
  async function loadLibrary() {
    try {
      const lists = await Promise.all(LIBRARY.map(([kind]) => api.get(`/api/assets?kind=${kind}`)));
      if (destroyed) return;
      S.library = lists.filter(Array.isArray).flat().sort((a, b) => String(a.name).localeCompare(String(b.name)));
      S.libraryNote = S.library.length ? '' : 'The library has no props, furniture or architecture yet.';
    } catch (e) {
      S.libraryNote = `The library could not be loaded: ${e.message}`;
    }
    sigs.sel = null; syncInspector();
  }
  function showBanner(html, ...btns) {
    banner.hidden = !html;
    banner.replaceChildren(...(html ? [el('span', {}, html), ...btns] : []));
  }
  async function askConflict() {
    const body = el('div', { class: 'form' }, el('p', {}, 'Someone else, probably the director, saved a different floor plan after you opened it. Saving now would replace their version with yours.'),
      el('p', { class: 'p-hint' }, 'Overwrite keeps your edits. Load theirs drops your unsaved edits and shows their plan.'));
    try {
      return await modal('The floor plan changed', body, [{ label: 'Cancel', value: null }, { label: 'Load theirs', value: 'theirs' }, { label: 'Overwrite with mine', primary: true, value: 'mine' }]);
    } catch { return window.confirm('The floor plan was changed elsewhere since you opened it. Overwrite it with your version?') ? 'mine' : null; }
  }
  function adopt(plan) {   // take a plan from the server as the new starting point
    S.plan = normalPlan(plan); base = stable(plan); S.saved = cleanJson();
    hist.undo = []; hist.redo = []; hist.base = null;
    S.sel = S.sel.filter((id) => byId(id)); S.draft = null; S.remote = undefined;
    showBanner('');
    changed();
  }
  async function save() {
    if (S.saving || destroyed) return false;
    endTx(); cancelDraftQuiet();
    if (!S.dirty) { say('No changes to save'); return true; }
    S.saving = true; paintSave();
    try {
      const current = await api.get(`/api/assets/${asset.id}`);
      if (stable(current.plan) !== base) {
        const choice = await askConflict();
        if (choice === 'theirs') { adopt(current.plan); Object.assign(asset, current); say('Loaded the latest floor plan', 'info'); return false; }
        if (choice !== 'mine') { say('Not saved'); return false; }
      }
      const plan = clone(cleanPlan());
      const updated = await api.patch(`/api/assets/${asset.id}`, { plan });
      Object.assign(asset, updated);
      base = stable(updated.plan); S.saved = JSON.stringify(plan); S.savedAt = Date.now(); S.remote = undefined; showBanner('');
      say('Saved the floor plan', 'ok');
      try { onSaved?.(updated); } catch (e) { console.error(e); }
      return true;
    } catch (e) {
      say(`Not saved: ${e.message}`, 'error');
      return false;
    } finally { S.saving = false; syncDirty(); }
  }
  function cancelDraftQuiet() { if (S.draft) finishDraft({ quiet: true }); }
  function update(next) {   // the host hands over a newer version of the asset (the director changed the plan, say)
    if (!next || next.id !== asset.id || destroyed) return;
    const incoming = stable(next.plan);
    if (incoming === base) return;
    if (!S.dirty) { Object.assign(asset, next); adopt(next.plan); say('The floor plan was updated elsewhere; showing the latest', 'info'); return; }
    S.remote = next.plan;
    showBanner('The floor plan was changed elsewhere (probably by the director) while you have unsaved edits.',
      el('button', { type: 'button', class: 'pe-btn', onclick: () => { const p = S.remote; Object.assign(asset, next); adopt(p); focusRoot(); } }, 'Load theirs'),
      el('button', { type: 'button', class: 'pe-btn ghost', onclick: () => { showBanner(''); focusRoot(); } }, 'Keep mine'));
  }

  // ---- wiring ------------------------------------------------------------------------------------------------------
  canvas.addEventListener('pointerdown', onDown);
  canvas.addEventListener('pointermove', onMove);
  canvas.addEventListener('pointerup', onUp);
  canvas.addEventListener('pointercancel', onCancel);
  canvas.addEventListener('pointerleave', onLeave);
  canvas.addEventListener('wheel', onWheel, { passive: false });
  canvas.addEventListener('dblclick', onDbl);
  canvas.addEventListener('contextmenu', (e) => e.preventDefault());
  root.addEventListener('pointerenter', () => { S.inside = true; });
  root.addEventListener('pointerleave', () => { S.inside = false; });
  window.addEventListener('keydown', onKeyDown, true);
  window.addEventListener('keyup', onKeyUp, true);
  const onBlur = () => { S.space = false; canvas.classList.remove('pan-ready'); };
  window.addEventListener('blur', onBlur);
  const ro = new ResizeObserver(() => invalidate());
  ro.observe(view);
  const retheme = () => { themeAt = 0; invalidate(); };
  const mo = new MutationObserver(retheme);
  mo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  const mq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  mq?.addEventListener?.('change', retheme);

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    window.removeEventListener('keydown', onKeyDown, true); window.removeEventListener('keyup', onKeyUp, true); window.removeEventListener('blur', onBlur);
    ro.disconnect(); mo.disconnect(); mq?.removeEventListener?.('change', retheme);
    cancelAnimationFrame(raf); timers.forEach(clearTimeout); clearTimeout(hist.timer);
    root.remove();
    if (MOUNTED.get(host) === controller) MOUNTED.delete(host);
  }

  for (const t of TOOLS) toolBtns[t.id].classList.toggle('on', t.id === S.tool);
  toolBtns[S.tool].setAttribute('aria-pressed', 'true');
  changed();
  loadLibrary();

  const controller = {
    el: root, destroy, save, update, undo, redo, select, setTool,
    fit() { fitView(); invalidate(); },
    isDirty: () => S.dirty,
    getPlan: () => clone(cleanPlan()),
    get state() {   // a read-only look for tests and screenshots
      return { tool: S.tool, selection: [...S.sel], dirty: S.dirty, saving: S.saving, view: { ...V }, person: { ...S.person }, history: [hist.undo.length, hist.redo.length],
        draft: S.draft ? clone(S.draft) : null, snap: { ...S.snap }, library: S.library.length };
    },
  };
  MOUNTED.set(host, controller);
  return controller;
}
