// The lit look's data side (docs/design.md "Lit look"): what a shot's look, palettes, block colors and lights come to when the 3D animatic is
// drawn in color. The twin of animator/lit.py: change them together (tests/test_lit.py runs both under node and compares).
//
// Colors are `#rrggbb`; lighting is done in a "linear" space that squares the stored values (gamma 2), and a picture is square-rooted again.
import { cameraBasis, lerp } from './rig3d.js';

export const MAX_LIGHTS = 8;
export const DEFAULT_BLOCK = '#9aa0a6';
export const MODES = ['auto', 'lit', 'plain'];
export const DEFAULT_SKY = ['#46506a', '#8b93a6'];
const DEFAULT_GROUND = [0.28, 0.29, 0.36];
const GROUND_MIX = 0.5, GROUND_HORIZON = 0.65;
const DEFAULT_AMBIENT = [0.30, 0.32, 0.40];
const DEFAULT_SKIN = '#d9a984';
const BODY_CYCLE = ['#5f7fb0', '#b0675f', '#6aa07a', '#a58a55', '#8a6fb0', '#5f9ea8'];
const HAIR_CYCLE = ['#2f2a33', '#5a3a28', '#c9a86a', '#1d1d24', '#7a3a30', '#3a3f52'];
const DEFAULT_FOG = { near: 4.0, far: 60.0 };
const ROLES = ['key', 'fill', 'rim', 'practical', 'ambient'];
const HEX = /^#[0-9a-fA-F]{6}$/;

// `#rrggbb` -> [r, g, b] in 0..1 (as written); the default for anything else.
export function parse(h, dflt = [0.6, 0.6, 0.6]) {
  if (typeof h === 'string' && HEX.test(h.trim())) {
    const s = h.trim();
    return [1, 3, 5].map((i) => parseInt(s.slice(i, i + 2), 16) / 255);
  }
  return [...dflt];
}
export const lin = (c) => c.map((x) => x * x);
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const unit = (v) => { const n = Math.hypot(...v); return n < 1e-9 ? null : v.map((c) => c / n); };

// Python's round(): halves go to the even number (a light key's color is rounded the way lights.py rounds it).
const pyRound = (x) => { const r = Math.round(x); return Math.abs(x % 1) === 0.5 && r % 2 !== 0 ? r - 1 : r; };

export function effectiveLook(shot) {
  const look = shot.look || {};
  const sky = Array.isArray(look.sky) && look.sky.length === 2 ? look.sky : null;
  const top = parse((sky || DEFAULT_SKY)[0], parse(DEFAULT_SKY[0]));
  const hor = parse((sky || DEFAULT_SKY)[1], parse(DEFAULT_SKY[1]));
  const fog = look.fog && typeof look.fog === 'object' && !Array.isArray(look.fog) ? look.fog : null;
  let outFog = null;
  if (fog) {
    let near = Number(fog.near ?? DEFAULT_FOG.near), far = Number(fog.far ?? DEFAULT_FOG.far);
    if (!Number.isFinite(near) || !Number.isFinite(far)) { near = DEFAULT_FOG.near; far = DEFAULT_FOG.far; }
    if (!(far > near)) far = near + 1.0;
    outFog = { color: lin(parse(fog.color, hor)), near, far };
  }
  let bloom = Number(look.bloom || 0);
  bloom = Number.isFinite(bloom) ? clamp(bloom, 0, 1) : 0;
  const ground = DEFAULT_GROUND.map((g, i) => (1 - GROUND_MIX) * g + GROUND_MIX * GROUND_HORIZON * hor[i]);
  const mid = top.map((a, i) => (a + hor[i]) / 2);
  const ambient = DEFAULT_AMBIENT.map((a, i) => 0.55 * (0.52 * a + 0.48 * mid[i]));
  return { sky_top: lin(top), sky_hor: lin(hor), fog: outFog, bloom, ground: lin(ground), ambient: lin(ambient), has_sky: !!sky };
}

// {skin, hair, body, accent} linear rgb of a cast member (accent is null unless its palette has one).
export function paletteOf(member, index = 0) {
  const p = member.palette && typeof member.palette === 'object' ? member.palette : {};
  const dflt = { skin: DEFAULT_SKIN, hair: HAIR_CYCLE[index % HAIR_CYCLE.length], body: BODY_CYCLE[index % BODY_CYCLE.length] };
  const out = {};
  for (const k of ['skin', 'hair', 'body']) out[k] = lin(parse(p[k], parse(dflt[k])));
  out.accent = typeof p.accent === 'string' && HEX.test(p.accent.trim()) ? lin(parse(p.accent)) : null;
  return out;
}

// {color (linear), emissive, opacity} of a layout block.
export function blockLook(o) {
  const unitv = (v, d) => { const n = Number(v ?? d); return Number.isFinite(n) ? clamp(n, 0, 1) : d; };
  return { color: lin(parse(o.color, parse(DEFAULT_BLOCK))), emissive: unitv(o.emissive, 0), opacity: unitv(o.opacity, 1) };
}

// One light of the rig at frame f (lights.py _at): its keys are linear between, nothing is eased.
function lightAt(light, f) {
  const out = {};
  for (const [k, v] of Object.entries(light)) if (k !== 'keys') out[k] = v;
  const keys = [...(light.keys || [])].sort((a, b) => a.f - b.f);
  if (!keys.length) return out;
  let prev = null, next = null;
  for (const k of keys) { if (k.f <= f && (prev === null || k.f > prev.f)) prev = k; }
  for (const k of keys) { if (k.f >= f && (next === null || k.f < next.f)) next = k; }
  prev = prev || keys[0]; next = next || keys[keys.length - 1];
  const t = next.f === prev.f ? 0.0 : (f - prev.f) / (next.f - prev.f);
  for (const k of ['dir', 'pos']) {
    if (k in prev && k in next) out[k] = lerp([...prev[k]], [...next[k]], t);
    else if (k in prev) out[k] = prev[k];
  }
  if ('intensity' in prev || 'intensity' in next) {
    out.intensity = lerp(prev.intensity ?? out.intensity ?? 1.0, next.intensity ?? out.intensity ?? 1.0, t);
  }
  if ('color' in prev || 'color' in next) {
    const rgb255 = (h) => { const s = (h || '#ffffff').replace(/^#/, ''); return [0, 2, 4].map((i) => parseInt(s.slice(i, i + 2), 16)); };
    const a = rgb255(prev.color ?? out.color), b = rgb255(next.color ?? out.color);
    if ([...a, ...b].some((x) => !Number.isFinite(x))) throw new Error('bad color');
    out.color = '#' + a.map((x, i) => pyRound(x + (b[i] - x) * t).toString(16).padStart(2, '0')).join('');
  }
  return out;
}

// The rig at frame f, ready for shading: [{role, rgb (linear), intensity, dir (unit toward the light) | null, pos | null, radius}]
// (lit.py lights_at): at most MAX_LIGHTS, of the lights on at f (a light at zero adds nothing; an ambient light that is off still makes the shadows
// black when no other ambient light is on, so one is kept); a shot without lights gets the default rig from the camera's side.
export function lightsAt(shot, f, cam) {
  let out = [];
  for (const raw of shot.lights || []) {
    try {
      const L = lightAt(raw, f);
      const role = ROLES.includes(L.role) ? L.role : 'key';
      const rgb = lin(parse(L.color, [1, 1, 1]));
      const inten = clamp(Number(L.intensity ?? 1.0), 0, 4);
      if (!Number.isFinite(inten)) continue;
      const d = L.dir != null ? unit(L.dir.slice(0, 3).map(Number)) : null;
      const p = L.pos != null ? L.pos.slice(0, 3).map(Number) : null;
      const radius = L.radius ? Number(L.radius) : 3.0 * Math.sqrt(Math.max(inten, 0.05));
      if (role !== 'ambient' && d === null && (p === null || p.length !== 3 || p.some((x) => !Number.isFinite(x)))) continue;
      if (inten <= 0 && role !== 'ambient') continue;
      out.push({ role, rgb, intensity: inten, dir: d, pos: d === null ? p : null, radius: Math.max(0.05, radius) });
    } catch (e) { /* a malformed light is left out */ }
  }
  const dark = out.filter((L) => L.role === 'ambient' && L.intensity <= 0);
  if (dark.length) {
    const litAmb = out.some((L) => L.role === 'ambient' && L.intensity > 0);
    out = out.filter((L) => !(L.role === 'ambient' && L.intensity <= 0) || (!litAmb && L === dark[0]));
  }
  out = out.slice(0, MAX_LIGHTS);
  if (!(shot.lights || []).length) return defaultLights(cam || { pos: [0, 1.4, 6], target: [0, 1, 0] }, effectiveLook(shot));
  return out;
}

export function defaultLights(cam, look) {
  const { right, up, fwd } = cameraBasis(cam);
  const key = unit([0, 1, 2].map((i) => -fwd[i] + 0.6 * up[i] - 0.35 * right[i]));
  const fill = unit([0, 1, 2].map((i) => -fwd[i] + 0.1 * up[i] + 0.6 * right[i]));
  const rim = unit([0, 1, 2].map((i) => fwd[i] * 0.55 + 0.55 * up[i] + 0.35 * right[i]));
  const hor = look.sky_hor, top = look.sky_top;
  return [
    { role: 'key', rgb: [1.0, 0.86, 0.72], intensity: 0.95, dir: key, pos: null, radius: 3.0 },
    { role: 'fill', rgb: [0.5 * top[0] + 0.1, 0.5 * top[1] + 0.12, 0.5 * top[2] + 0.2], intensity: 0.42, dir: fill, pos: null, radius: 3.0 },
    { role: 'rim', rgb: hor.map((c) => Math.min(1.0, 1.4 * c + 0.2)), intensity: 0.8, dir: rim, pos: null, radius: 3.0 },
  ];
}

export const wanted = (shot) => !!(shot.look && Object.keys(shot.look).length) || !!(shot.lights && shot.lights.length);
// Whether an animatic frame of the shot is lit: the call's flag (lit | plain | auto) over the setting animatic_look, auto = the shot has a look or lights.
export function isLit(shot, flag = null, setting = null) {
  const mode = MODES.includes(flag) ? flag : MODES.includes(setting) ? setting : 'auto';
  return mode === 'lit' ? true : mode === 'plain' ? false : wanted(shot);
}
