// The Motion tools of the Rig & staging tab, the part with no DOM and no studio state: what each tool asks the studio for, the
// plain words that describe a plan, and the sentences "Ask the director" puts in the message box (docs/design.md "Gait").
//
// A tool collects a few clicks and settings (a path on the floor, a point to face, a block to sit on, a landing point), turns them
// into the request of one studio route (POST /api/shots/{id}/cast/{cid}/walk, turn, jump, sit, stand) and asks the same route for a
// preview first ("preview": true: the plan comes back, nothing is saved). Applying sends the same numbers without `preview`.

export const deg = (r) => (r * 180) / Math.PI;
export const wrap180 = (a) => ((((a + 180) % 360) + 360) % 360) - 180;
export const r2 = (v) => Math.round(v * 100) / 100;
export const pt = (p) => [r2(p[0]), r2(p[1])];
export const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);

// The way a character at `from` faces to look at floor point `to` (the studio's yaw: 0 faces +z, toward the default camera; 90 faces +x).
export const yawToward = (from, to) => deg(Math.atan2(to[0] - from[0], to[1] - from[1]));
// How far, and to which side, a character facing yaw0 turns to face yaw1 (positive: to its own left), within half a turn.
export const turnDelta = (yaw0, yaw1) => wrap180(yaw1 - yaw0);

// Choices ----------------------------------------------------------------------------------------------------------------
// [value, label, what it does]. The values are the studio's (gait.STYLES, gait.PACES).
export const STYLES = [
  ['normal', 'Normal', 'An ordinary, easy walk.'],
  ['tired', 'Tired', 'Shorter, slower steps, drooping shoulders and head, feet barely lifted.'],
  ['sneak', 'Sneak', 'Low and careful: short steps, feet lifted high, arms tucked in.'],
  ['confident', 'Confident', 'Long strides, chest out, arms swinging wide, head up.'],
  ['happy', 'Happy', 'Springy, bouncing steps and high swinging arms.'],
  ['march', 'March', 'Stiff and upright like a soldier: knees high, arms pumping, no sway.'],
  ['waddle', 'Waddle', 'Short flat-footed steps rocking from side to side (a body with big feet waddles on its own).'],
];
export const PACES = [
  ['stroll', 'Stroll', 'Slow and easy.'],
  ['walk', 'Walk', 'An ordinary walk.'],
  ['brisk', 'Brisk walk', 'Purposeful, nearly hurrying, but still a walk.'],
  ['run', 'Run', 'Running: both feet leave the floor between steps.'],
  ['custom', 'I’ll set the time', 'Type how many seconds it takes. If that is too fast to walk, the character runs, and you are told.'],
];
export const LANDINGS = [
  ['crouch', 'Soft crouch', 'Bends the knees to take the landing and stays low.'],
  ['superhero_landing', 'Superhero landing', 'One fist and knee down, the other foot planted, head up.'],
  ['knee_slide', 'Knee slide', 'Slides on both knees, leaning back, arms flung wide.'],
  ['stand', 'Stand tall', 'Lands upright on straight legs.'],
];
export const TOOLS = [
  ['walk', 'Walk / Run', 'footsteps', 'Lay a path on the floor and the character walks or runs along it.'],
  ['turn', 'Turn', 'turn', 'Turn the character on the spot to face a point.'],
  ['sit', 'Sit', 'seat', 'Sit the character down on a block or the floor, or stand it up.'],
  ['jump', 'Jump', 'jump', 'Click where the character lands; it crouches, leaps and lands.'],
];
export const label = (list, value) => (list.find((x) => x[0] === value) || [value, value])[1];
export const hint = (list, value) => (list.find((x) => x[0] === value) || [])[2] || '';

// Words ------------------------------------------------------------------------------------------------------------------
export const secs = (frames, fps = 24) => `${(Math.max(0, frames) / fps).toFixed(1)} s`;
export const plural = (n, word, many = `${word}s`) => `${n} ${n === 1 ? word : many}`;
export const meters = (m) => `${(+m).toFixed(m < 10 ? 1 : 0)} m`;

// Which way a yaw faces, as the person sees the set from the default camera.
export function facingWords(yaw) {
  const a = wrap180(yaw), n = Math.abs(a);
  if (n <= 22.5) return 'toward the camera';
  if (n >= 157.5) return 'away from the camera';
  const side = a > 0 ? 'screen right' : 'screen left';
  if (n >= 67.5 && n <= 112.5) return `toward ${side}`;
  return `${n < 90 ? 'toward the camera and' : 'away from the camera and'} ${side}`;
}
// "90° to the left (a quarter turn)"; positive turns are to the character's own left.
export function turnWords(d) {
  const a = Math.abs(Math.round(d));
  if (a < 1) return 'no turn at all';
  const named = a === 90 ? ' (a quarter turn)' : a === 180 ? ' (a half turn, round to face the other way)' : a === 45 ? ' (an eighth of a turn)' : '';
  return `${a}° to the ${d > 0 ? 'left' : 'right'}${named}`;
}

// The studio's complaint, as a sentence for the person.
export function plainError(message) {
  let t = String(message || 'Something went wrong.').replace(/^bad request:\s*/i, '').trim();
  if (/^Not applied/i.test(t)) return 'Nothing was changed: an edit needs a reason, and none was given.';
  if (/Failed to fetch|NetworkError|Load failed/i.test(t)) return 'The studio did not answer. Is it still running?';
  if (/KeyError|TypeError|ValueError|^['"][\w ]{1,24}['"]$|is not JSON|Unexpected token/.test(t)) return 'The studio could not read that request. Try the clicks again.';
  t = t.charAt(0).toUpperCase() + t.slice(1);
  return /[.!?]$/.test(t) ? t : `${t}.`;
}

// Natural times ---------------------------------------------------------------------------------------------------------------
// How long a turn takes: a step for every ~55 degrees, about a third of a second each, plus the start and the settle.
export const turnSteps = (d) => (Math.abs(d) > 1 ? Math.max(2, Math.ceil(Math.abs(d) / 55)) : 1);
export const turnFrames = (d, fps = 24) => Math.max(12, Math.round(fps * 0.3 * (turnSteps(d) + 1.5)));
// A jump of apex `h` m hangs 2 sqrt(2h/g) seconds; the crouch and push-off before take-off are a fifth of the whole.
export const hangSeconds = (h) => 2 * Math.sqrt((2 * Math.max(0.05, h)) / 9.81);
export const jumpFrames = (h, fps = 24) => Math.max(8, Math.round(hangSeconds(h) * fps * 1.2));
export const sitFrames = (fps = 24) => Math.round(fps * 1.25);
export const standFrames = (fps = 24) => Math.round(fps * 1.1);

// What each tool asks the studio for -------------------------------------------------------------------------------------------
// Every builder returns {error} when the clicks are not enough yet (the words to tell the person), else {url, body}: the body of
// the preview (add "preview": true) and, for walks with a pace, the body the studio would take (the plan's end then replaces it).
const castUrl = (shot, castId, route) => `/api/shots/${shot.id}/cast/${castId}/${route}`;

// A path shorter than this (meters, from where the character stands) is a step, not a walk.
export const MIN_WALK = 0.25;

export function walkRequest(m, { shot, castId, start, fps = 24, from = null }) {
  const pts = m.points || [];
  if (!pts.length) return { error: 'Click the floor in the 3D view to lay a path.' };
  if (from && pathLength(from, pts) < MIN_WALK) return { error: `That is too close to walk. Click a point at least ${MIN_WALK} m from where the character stands.` };
  const body = { start, to: pt(pts[pts.length - 1]), via: pts.slice(0, -1).map(pt), style: m.style || 'normal' };
  if (m.pace === 'custom') body.end = start + Math.max(4, Math.round((m.seconds || 3) * fps));
  else body.pace = m.pace || 'walk';
  return { url: castUrl(shot, castId, 'walk'), body };
}
// The same walk with everything the preview worked out fixed (the frame it ends on), so applying it differs from the preview in nothing.
export const walkApply = (m, plan, body) => ({ start: body.start, end: plan.end, to: body.to, via: body.via, style: body.style, run: m.pace === 'run' });

export function turnRequest(m, { shot, castId, start, frames }) {
  if (!m.face) return { error: 'Click a point on the floor to face it, or turn the dial.' };
  const body = { start, end: start + frames };
  if (m.face.toward) body.toward = pt(m.face.toward); else body.yaw = Math.round(m.face.yaw * 10) / 10;
  return { url: castUrl(shot, castId, 'turn'), body };
}

export function jumpRequest(m, { shot, castId, start, frames }) {
  if (!m.land) return { error: 'Click the floor where the character lands.' };
  return { url: castUrl(shot, castId, 'jump'), body: { start, end: start + frames, to: pt(m.land), height: r2(m.height), land: m.landing || 'crouch' } };
}

// Sitting: on a block, or on the floor. A block gives the full sitting-down motion (`start`); the floor has none that keeps the feet planted,
// so a character is held as it stands at `start` (see holdFirst) and is seated at the last frame.
export function sitRequest(m, { shot, castId, start, frames }) {
  if (!m.seat) return { error: 'Click a layout block in the 3D view to sit on it, or choose the floor.' };
  const body = m.seat.kind === 'block' ? { object_id: m.seat.id } : { seat: 0 };
  if (m.sitNow) return { url: castUrl(shot, castId, 'sit'), body: { ...body, f: start } };
  const end = start + frames;
  return { url: castUrl(shot, castId, 'sit'), body: m.seat.kind === 'block' ? { ...body, start, f: end } : { ...body, f: end }, holdFirst: m.seat.kind !== 'block' ? start : null };
}
export function standRequest({ shot, castId, start, frames }) {
  return { url: castUrl(shot, castId, 'stand'), body: { start, f: start + frames } };
}

// The first frame a plan does not fit in: the shot ends at its last frame.
export function overrun(end, shot) {
  const last = (shot?.duration || 1) - 1;
  return end > last ? `This would end at frame ${end}, but the shot’s last frame is ${last}. Start earlier, give it less time, or make the shot longer.` : '';
}

// Plans, in plain words --------------------------------------------------------------------------------------------------------
// plan: the studio's preview answer. Returns {lines: [what will happen], warns: [what to know], fix}: fix, when there is one, is
// {label, frames}: a button that gives the motion the time that makes the trouble go away.
// A walk, a turn and a jump all start from standing: a character who is sitting or crouching at the first frame would pop up at once.
const lowWarn = (plan, name, what) => (plan.seated ? [`${name} is sitting or crouching at frame ${plan.start}, and ${what} starts from standing, so ${name} would pop up at the first frame. Stand ${name} up first (Sit tool, Stand up), or move the playhead to a frame where ${name} stands.`] : []);

export function walkWords(plan, name, fps = 24) {
  const lines = [], warns = lowWarn(plan, name, 'a walk');
  let fix = null;
  const run = plan.gait === 'run';
  lines.push(`${name} ${run ? 'runs' : 'walks'} ${meters(plan.length)} in ${plural(plan.steps, 'step')}, ${secs(plan.frames, fps)} (frames ${plan.start}–${plan.end})${plan.speed ? ` at about ${plan.speed.toFixed(1)} m/s` : ''}.`);
  if (plan.capped) warns.push(`${name}’s legs cannot walk as fast as a ${plan.pace === 'brisk' ? 'brisk walk' : 'walk'}, so this is the fastest walk ${name} can do. Choose Run for faster.`);
  if (plan.became_run) {
    warns.push(`That is too fast to walk, so ${name} runs. Give it ${plural(plan.walk_more_frames, 'more frame')} (${secs(plan.frames + plan.walk_more_frames, fps)} in all) to keep it a walk.`);
    fix = { label: `Take ${secs(plan.frames + plan.walk_more_frames, fps)} and keep it a walk`, frames: plan.frames + plan.walk_more_frames };
  } else if (plan.more_frames) {
    warns.push(`That is faster than ${name}’s legs can run, so the feet may skate over the floor. About ${plural(plan.more_frames, 'more frame')} would fix it.`);
    fix = { label: `Take ${secs(plan.frames + plan.more_frames, fps)} instead`, frames: plan.frames + plan.more_frames };
  }
  if (plan.style === 'waddle') lines.push(`${name}’s feet are bigger than ${name}’s legs, so ${name} waddles.`);
  if (plan.replaces) lines.push(`This replaces ${plural(plan.replaces, 'pose key')} already in these frames.`);
  return { lines, warns, fix };
}
export function turnWordsPlan(plan, name, fps = 24) {
  const lines = [`${name} turns ${turnWords(plan.turned)} in ${plural(plan.steps, 'step')}, ${secs(plan.frames, fps)} (frames ${plan.start}–${plan.end}), and ends facing ${facingWords(plan.to_yaw)}.`];
  if (Math.abs(plan.turned) < 1) lines.splice(0, 1, `${name} already faces that way, so there is nothing to turn.`);
  if (plan.replaces) lines.push(`This replaces ${plural(plan.replaces, 'pose key')} already in these frames.`);
  return { lines, warns: lowWarn(plan, name, 'a turn'), fix: null };
}
export function jumpWords(plan, name, fps = 24) {
  const lines = [`${name} jumps ${meters(Math.hypot(plan.to[0] - plan.from[0], plan.to[1] - plan.from[1]))} and rises ${plan.height.toFixed(1)} m, in the air ${plan.hang.toFixed(1)} s (frames ${plan.start}–${plan.end}).`];
  const warns = lowWarn(plan, name, 'a jump');
  if (plan.hang < plan.natural_hang * 0.7) warns.push(`That is quick for a jump this high: ${name} would hang only ${plan.hang.toFixed(1)} s where ${plan.natural_hang.toFixed(1)} s is natural. It will look snappy, like a cartoon.`);
  else if (plan.hang > plan.natural_hang * 1.4) warns.push(`That is slow for a jump this high: ${name} would hang ${plan.hang.toFixed(1)} s where ${plan.natural_hang.toFixed(1)} s is natural. It will look floaty, like the moon.`);
  if (plan.replaces) lines.push(`This replaces ${plural(plan.replaces, 'pose key')} already in these frames.`);
  return { lines, warns, fix: null };
}
export function sitWords(plan, name, fps = 24) {
  const lines = [], warns = [...(plan.warnings || [])];
  const where = plan.on === 'the floor' ? 'on the floor' : `on “${plan.on}”`;
  lines.push(plan.frames > 0 ? `${name} sits down ${where} over ${secs(plan.frames, fps)} (frames ${plan.start}–${plan.end}).` : `${name} is seated ${where} at frame ${plan.end}.`);
  if (plan.replaces) lines.push(`This replaces ${plural(plan.replaces, 'pose key')} already in these frames.`);
  return { lines, warns, fix: null };
}
export function standWords(plan, name, fps = 24) {
  const lines = [`${name} stands up over ${secs(plan.frames, fps)} (frames ${plan.start}–${plan.end}).`];
  if (plan.replaces) lines.push(`This replaces ${plural(plan.replaces, 'pose key')} already in these frames.`);
  return { lines, warns: plan.warnings || [], fix: null };
}

// "Ask the director" -----------------------------------------------------------------------------------------------------------
// The request in words, with what the person has set so far; the director's message box gets it and the person adds to it.
const at = (p) => `(${p[0].toFixed(1)}, ${p[1].toFixed(1)})`;
const when = (start, frames, fps) => `starting at frame ${start}${frames ? ` and taking about ${secs(frames, fps)}` : ''}`;
export function askWalk(name, m, { start, frames, fps = 24, from = null }) {
  const pts = m.points || [];
  const verb = { stroll: 'stroll', brisk: 'walk briskly', run: 'run' }[m.pace] || 'walk';
  const mood = m.style && m.style !== 'normal' ? `, ${label(STYLES, m.style).toLowerCase()},` : '';
  const goal = pts.length ? pts[pts.length - 1] : null, via = pts.slice(0, -1);
  const route = goal
    ? `from where ${name} stands${from ? ` ${at(from)}` : ''}${via.length ? ` through ${via.map(at).join(', ')}` : ''} to ${at(goal)}`
    : `from where ${name} stands to … (tell me where)`;
  return `Have ${name} ${verb}${mood} ${route}, ${when(start, m.pace === 'custom' ? frames : 0, fps)}. (Floor points are in meters: x across the screen to the right, z toward the camera.) Check that the footsteps look natural.`;
}
export function askTurn(name, m, { start, frames, fps = 24 }) {
  const to = m.face?.toward ? `to face the point ${at(m.face.toward)} on the floor` : m.face ? `to face ${facingWords(m.face.yaw)}` : 'to face … (tell me what)';
  return `Have ${name} turn on the spot ${to}, ${when(start, frames, fps)}, stepping around rather than spinning.`;
}
export function askSit(name, m, { start, frames, fps = 24, blockName }) {
  const where = m.seat?.kind === 'block' ? `on “${blockName || 'the block'}”` : m.seat ? 'on the floor' : 'on … (tell me where)';
  return `Have ${name} sit down ${where}, ${m.sitNow ? `seated at frame ${start}` : when(start, frames, fps)}. If ${name} is not next to the seat, walk and turn first.`;
}
export function askStand(name, { start, frames, fps = 24 }) {
  return `Have ${name} stand up from sitting, ${when(start, frames, fps)}.`;
}
export function askJump(name, m, { start, frames, fps = 24 }) {
  const to = m.land ? `to ${at(m.land)} on the floor` : 'to … (tell me where)';
  return `Have ${name} jump ${to}, rising about ${(+m.height).toFixed(1)} m, ${when(start, frames, fps)}, landing ${label(LANDINGS, m.landing || 'crouch').toLowerCase()}.`;
}

// Lining up to sit ------------------------------------------------------------------------------------------------------------------
// Is the floor point p = [x, z] over the block's footprint? (The block as the studio keeps it: `pos` its base center, `rot_y` turning it
// about the vertical, a box, or a cylinder or sphere whose footprint is the ellipse inside its width and depth.)
export function overBlock(block, p) {
  const a = ((block.rot_y || 0) * Math.PI) / 180, dx = p[0] - block.pos[0], dz = p[1] - block.pos[2];
  const lx = Math.cos(a) * dx - Math.sin(a) * dz, lz = Math.sin(a) * dx + Math.cos(a) * dz, hw = block.size[0] / 2, hd = block.size[2] / 2;
  if (hw <= 0 || hd <= 0) return false;
  return block.shape && block.shape !== 'box' ? (lx / hw) ** 2 + (lz / hd) ** 2 <= 1 : Math.abs(lx) <= hw && Math.abs(lz) <= hd;
}

// A character sits down on the spot, its hips ending where the studio's plan says (`hips`: [dx, dz], the way from where it stands to
// where the hips land: a little behind the feet), so the seat has to be right there. Where it stands to do that for a block: the hips
// landing `inset` m in from the edge of the side of the block nearest to it, its back to the block (it keeps the way it faces when
// that has its back to the block within 45 degrees). block: {pos, size, rot_y, shape} as the studio keeps it; from: [x, z]; yaw: the
// way it faces now. Returns {pos: [x, z], yaw}.
export function lineUpWith(block, from, yaw, hips, inset = 0.1) {
  if (overBlock(block, [from[0] + hips[0], from[1] + hips[1]])) return { pos: [r2(from[0]), r2(from[1])], yaw: Math.round(yaw * 10) / 10 };   // already there
  const a = ((block.rot_y || 0) * Math.PI) / 180, c = Math.cos(a), s = Math.sin(a);
  const hw = block.size[0] / 2, hd = block.size[2] / 2;
  const dx = from[0] - block.pos[0], dz = from[1] - block.pos[2];
  const L = [c * dx - s * dz, s * dx + c * dz];                          // the character in the block's own frame
  const clamp = (v, lim) => Math.max(-lim, Math.min(lim, v));
  let tgt, out;
  if (block.shape && block.shape !== 'box') {                            // a round block: from the middle toward the character
    const n = Math.hypot(L[0], L[1]), r = Math.max(0.05, Math.min(hw, hd) - inset);
    out = n > 1e-6 ? [L[0] / n, L[1] / n] : [0, 1];
    tgt = [out[0] * r, out[1] * r];
  } else {
    tgt = [clamp(L[0], Math.max(0, hw - inset)), clamp(L[1], Math.max(0, hd - inset))];
    const ox = L[0] - clamp(L[0], hw), oz = L[1] - clamp(L[1], hd), n = Math.hypot(ox, oz);
    out = n > 1e-6 ? [ox / n, oz / n] : Math.abs(L[0] / hw) > Math.abs(L[1] / hd) ? [Math.sign(L[0]) || 1, 0] : [0, Math.sign(L[1]) || 1];
  }
  const world = (v) => [c * v[0] + s * v[1], -s * v[0] + c * v[1]];     // the block's frame back to the floor
  const T = world(tgt), U = world(out);
  const away = deg(Math.atan2(U[0], U[1]));                              // facing away from the block
  const face = Math.abs(wrap180(yaw - away)) <= 45 ? yaw : away;
  // the hips' place in the character's own frame (left, forward), then in the way it will face
  const frame = (y) => { const r = (y * Math.PI) / 180; return { f: [Math.sin(r), Math.cos(r)], l: [Math.cos(r), -Math.sin(r)] }; };
  const now = frame(yaw), then = frame(face);
  const lat = hips[0] * now.l[0] + hips[1] * now.l[1], fwd = hips[0] * now.f[0] + hips[1] * now.f[1];
  const to = [lat * then.l[0] + fwd * then.f[0], lat * then.l[1] + fwd * then.f[1]];
  return { pos: [r2(block.pos[0] + T[0] - to[0]), r2(block.pos[2] + T[1] - to[1])], yaw: Math.round(face * 10) / 10 };
}

// Floor picking ----------------------------------------------------------------------------------------------------------------
// Where a ray cut by the pixel (vx, vy) of a W x H view meets the floor, as [x, z]; null above the horizon or absurdly far away.
export function floorPoint(floorHit, V, vx, vy, reach = 60) {
  const p = floorHit(V.cam, V.basis, vx, vy, V.W, V.H, 0);
  if (!p || Math.hypot(p[0] - V.cam.pos[0], p[2] - V.cam.pos[2]) > reach) return null;
  return [r2(p[0]), r2(p[2])];
}
// A path point is dropped when it lands on the one before (a double-click delivers two clicks).
export function addPoint(points, p, min = 0.15) {
  if (points.length && dist(points[points.length - 1], p) < min) return points;
  return [...points, p];
}
// The path's length as the person sees it: straight between the start and the points.
export function pathLength(start, points) {
  let n = 0, prev = start;
  for (const p of points) { n += dist(prev, p); prev = p; }
  return n;
}
