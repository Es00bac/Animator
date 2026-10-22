// The editable body and markers of a character (design workspace): pure functions, no DOM, so node can check them against
// animator/rig.py (tests/test_workspaces.py).
//
// A body is {height_m, head_scale, build, preset?, proportions?, girth?, ears?, ...} (docs/design.md "Character proportions").
// `preset` expands first and the explicit proportions / girth keys override it. The sliders show the resolved value of every
// key and store only what differs from the preset (from the human when there is none), so a saved body stays short and a
// slider moved back to where it started leaves no trace. `rig` is GET /api/rig (only body_presets is used).

export const LENGTH_KEYS = ['torso', 'neck', 'upper_arm', 'forearm', 'hand', 'thigh', 'shin', 'foot', 'shoulder_width', 'hip_width'];
export const GIRTH_KEYS = ['arm', 'leg', 'foot', 'depth'];
const EPS = 1e-9;

export const round = (v, n = 3) => Math.round(v * 10 ** n) / 10 ** n;
export const clone = (v) => (v === undefined ? v : JSON.parse(JSON.stringify(v)));
// Same JSON whatever the key order, to compare a draft with what is saved.
export const canon = (v) => JSON.stringify(v, (k, x) => (x && typeof x === 'object' && !Array.isArray(x) ? Object.fromEntries(Object.keys(x).sort().map((key) => [key, x[key]])) : x));
const num = (v, d) => (v !== null && v !== undefined && v !== '' && Number.isFinite(+v) ? +v : d);
const presetOf = (rig, body) => (rig?.body_presets || {})[body?.preset] || {};
const first = (v) => (Array.isArray(v) ? num(v[0], 1) : num(v, 1));
const same = (a, b) => (Array.isArray(a) ? Array.isArray(b) && a.length === b.length && a.every((x, i) => Math.abs(x - b[i]) < EPS) : Math.abs(a - b) < EPS);

export function normBody(body) {
  const b = clone(body) || {};
  b.height_m = num(b.height_m, 1.7) || 1.7;
  b.head_scale = num(b.head_scale, 1) || 1;
  b.build = num(b.build, 1) || 1;
  return b;
}

// Four torso levels (pelvis, waist, chest, neck) from a number or a list, as rig._girth_value reads them.
export const levels = (v) => (Array.isArray(v) && v.length ? [...v, ...Array(4).fill(v[v.length - 1])].slice(0, 4).map(Number) : Array(4).fill(num(v, 1)));

// --- what a slider shows ----------------------------------------------------------------------------------------
export const lengthOf = (rig, body, key) => num(body.proportions?.[key], num(presetOf(rig, body).proportions?.[key], 1));
export function girthOf(rig, body, key) {
  const own = body.girth?.[key], pre = presetOf(rig, body).girth?.[key];
  if (own !== undefined && own !== null) return first(own);
  if (pre !== undefined && pre !== null) return first(pre);
  return key === 'foot' ? girthOf(rig, body, 'leg') : 1; // feet follow the legs until set
}
export const levelsOf = (rig, body) => levels(body.girth?.torso ?? presetOf(rig, body).girth?.torso ?? 1);
export const headOf = (rig, body) => [...(body.girth?.head_radii ?? presetOf(rig, body).girth?.head_radii ?? [1, 1, 1]), 1, 1, 1].slice(0, 3).map(Number);
export const earsOf = (rig, body) => (body.ears !== undefined && body.ears !== null ? !!body.ears : presetOf(rig, body).ears !== undefined ? !!presetOf(rig, body).ears : true);

// --- changing it --------------------------------------------------------------------------------------------------
function setOverride(body, group, key, value, base) {
  const g = (body[group] ||= {});
  if (base !== undefined && same(value, base)) delete g[key]; else g[key] = value;
  if (!Object.keys(g).length) delete body[group];
}
export const setLength = (rig, body, key, v) => setOverride(body, 'proportions', key, round(v), presetOf(rig, body).proportions?.[key] ?? 1);
export function setGirth(rig, body, key, v) {
  const pre = presetOf(rig, body).girth?.[key];
  setOverride(body, 'girth', key, round(v), key === 'foot' ? pre : pre !== undefined ? first(pre) : 1); // a foot is never "unset" again by dragging
}
export function setLevel(rig, body, i, v) {
  const next = levelsOf(rig, body);
  next[i] = round(v);
  setOverride(body, 'girth', 'torso', next.every((x) => x === next[0]) ? next[0] : next, levels(presetOf(rig, body).girth?.torso ?? 1));
}
export function setHead(rig, body, i, v) {
  const next = headOf(rig, body);
  next[i] = round(v);
  setOverride(body, 'girth', 'head_radii', next, headBase(rig, body));
}
const headBase = (rig, body) => [...(presetOf(rig, body).girth?.head_radii ?? [1, 1, 1]), 1, 1, 1].slice(0, 3).map(Number);
export function setEars(rig, body, on) {
  const base = presetOf(rig, body).ears !== undefined ? !!presetOf(rig, body).ears : true;
  if (on === base) delete body.ears; else body.ears = on;
}
// A new shape starts from its own values: the tweaks made on the old one are dropped.
export function setPreset(body, name) {
  if (name) body.preset = name; else delete body.preset;
  resetShape(body);
}
export function resetShape(body) { delete body.proportions; delete body.girth; delete body.ears; }
export const tweaks = (body) => ({ lengths: Object.keys(body.proportions || {}).length, thickness: Object.keys(body.girth || {}).length + (body.ears !== undefined ? 1 : 0) });

// --- sending it ---------------------------------------------------------------------------------------------------
// What PATCH /api/assets/{id} stores: the whole body, with nothing in it that is only the default.
export function toSaved(body) {
  const out = clone(body);
  out.height_m = round(num(out.height_m, 1.7) || 1.7);
  out.head_scale = round(num(out.head_scale, 1) || 1);
  out.build = round(num(out.build, 1) || 1);
  if (!out.preset) delete out.preset;
  for (const k of ['proportions', 'girth']) if (!out[k] || !Object.keys(out[k]).length) delete out[k];
  if (out.ears === undefined || out.ears === null) delete out.ears;
  return out;
}
// What GET .../mannequin.png?body= is sent. The server merges it into the saved body, so a key that was removed from the draft
// must be sent empty, not left out.
export const toPreview = (rig, body) => ({ ...toSaved(body), preset: body.preset || '', proportions: clone(body.proportions) || {}, girth: clone(body.girth) || {}, ears: earsOf(rig, body) });

// --- markers ----------------------------------------------------------------------------------------------------
// A new marker sits on the front of the face, where a mark or implant shows from the front.
export const MARKER_DEFAULT = { joint: 'head', at: [0, 0.12, 0.13], size: 0.02, color: '#ff00ff' };
export function newMarker(markers) {
  const names = new Set(markers.map((m) => m.name));
  let n = markers.length + 1;
  while (names.has(`Marker ${n}`)) n += 1;
  return { name: `Marker ${n}`, ...clone(MARKER_DEFAULT) };
}
// The markers the server accepts: a name, a known joint, three offsets, a size and a #rrggbb color (others are left out).
export function usableMarkers(markers, joints) {
  return (markers || []).filter((m) => String(m.name || '').trim() && joints.includes(m.joint)).map((m) => ({
    ...m, name: String(m.name).trim().slice(0, 60), at: [0, 1, 2].map((i) => round(num(m.at?.[i], 0), 4)), size: Math.max(0.002, round(num(m.size, 0.02), 4)),
    color: /^#[0-9a-f]{6}$/i.test(m.color || '') ? m.color : '#ff00ff' }));
}
