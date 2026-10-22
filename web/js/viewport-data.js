// Plain-language names and axis meanings for the rig (from the conventions in animator/rig.py),
// pose-key helpers that mirror Studio.set_pose_key, and quick camera framings.
import { bones, cameraAt, evaluatePose, segment, solve } from './rig3d.js';
import { clamp, deg, rad, v3 } from './viewport-math.js';

export const JOINT_LABEL = {
  pelvis: 'Pelvis (hips)', spine: 'Lower spine', chest: 'Chest', neck: 'Neck', head: 'Head',
  l_shoulder: 'Left shoulder', l_elbow: 'Left elbow', l_wrist: 'Left wrist',
  r_shoulder: 'Right shoulder', r_elbow: 'Right elbow', r_wrist: 'Right wrist',
  l_hip: 'Left hip', l_knee: 'Left knee', l_ankle: 'Left ankle',
  r_hip: 'Right hip', r_knee: 'Right knee', r_ankle: 'Right ankle',
};

export const JOINT_GROUPS = [
  ['Body', ['pelvis', 'spine', 'chest', 'neck', 'head']],
  ['Left arm', ['l_shoulder', 'l_elbow', 'l_wrist']],
  ['Right arm', ['r_shoulder', 'r_elbow', 'r_wrist']],
  ['Left leg', ['l_hip', 'l_knee', 'l_ankle']],
  ['Right leg', ['r_hip', 'r_knee', 'r_ankle']],
];

const LEFT = 'toward the character’s own left';
// Meaning of x (flex), y (twist) and z (spread) per kind of joint: [plain name, what + does, what - does].
const AXES = {
  pelvis: { note: 'Turns the whole body around the hips, legs included. Use spine and chest for upper-body bends.',
    x: ['Tip forward / back', 'tips the body forward', 'tips it back'],
    y: ['Turn hips', `turns ${LEFT}`, 'turns to their right'],
    z: ['Tilt sideways', `tilts ${LEFT}`, 'tilts to their right'] },
  spine: { x: ['Bend forward / back', 'bends forward', 'arches back'],
    y: ['Twist', `twists ${LEFT}`, 'twists to their right'],
    z: ['Lean sideways', `leans ${LEFT}`, 'leans to their right'] },
  neck: { x: ['Nod', 'nods forward (chin down)', 'looks up'],
    y: ['Turn', `turns ${LEFT}`, 'turns to their right'],
    z: ['Tilt', 'tilts the ear toward their left shoulder', 'tilts toward the right shoulder'] },
  shoulder: { x: ['Swing forward / back', 'swings the arm forward', 'swings it back'],
    y: ['Twist arm', 'rotates the arm outward', 'rotates it inward'],
    z: ['Raise sideways', 'swings the arm away from the body (90 = straight out)', 'swings it across the body'] },
  elbow: { x: ['Bend', 'bends the elbow (hand toward shoulder)', 'straightens past straight'],
    y: ['Twist forearm', 'rotates the forearm outward', 'rotates it inward'],
    z: ['Swing sideways', 'swings the forearm away from the body', 'swings it toward the body'] },
  wrist: { x: ['Flex', 'folds the hand toward the palm side', 'bends the hand back'],
    y: ['Twist', 'rotates the hand outward', 'rotates it inward'],
    z: ['Tilt sideways', 'tilts the hand away from the body', 'tilts it toward the body'] },
  hip: { x: ['Swing leg forward / back', 'swings the thigh forward (90 = sitting)', 'swings it back'],
    y: ['Turn leg', 'turns the leg outward', 'turns it inward'],
    z: ['Spread leg', 'swings the leg away from the midline', 'swings it toward the midline'] },
  knee: { x: ['Bend', 'bends the knee (shin swings back)', 'straightens past straight'],
    y: ['Twist shin', 'turns the shin outward', 'turns it inward'],
    z: ['Swing sideways', 'swings the shin away from the midline', 'swings it toward the midline'] },
  ankle: { x: ['Point toes', 'points the toes down', 'lifts the toes'],
    y: ['Turn foot', 'turns the foot outward', 'turns it inward'],
    z: ['Tilt foot', 'tilts the sole away from the midline', 'tilts it toward the midline'] },
};
AXES.chest = AXES.spine;
AXES.head = { ...AXES.neck, x: ['Nod', 'nods forward (chin down)', 'looks up'] };

export function axisInfo(joint) {
  const part = joint.replace(/^[lr]_/, '');
  const a = AXES[part] || AXES.spine;
  const term = { x: 'flex', y: 'twist', z: 'spread' };
  const own = /^[lr]_/.test(joint) ? { z: 'spread' } : { z: 'lean' };
  return { note: a.note || '', axes: ['x', 'y', 'z'].map((k) => ({ k, term: own[k] || term[k], name: a[k][0], plus: a[k][1], minus: a[k][2] })) };
}

export const EASE_LABEL = {
  linear: 'Steady (linear)', ease_in: 'Start slow (ease in)', ease_out: 'End slow (ease out)',
  ease_in_out: 'Smooth (ease in and out)', hold: 'Hold, then jump (hold)',
};

export const PRESET_GROUPS = [
  ['Standing', ['stand', 't_pose', 'a_pose', 'contrapposto']],
  ['Moving', ['walk_contact', 'walk_passing', 'run_stride', 'jump_up']],
  ['Low and seated', ['sit_chair', 'crouch', 'kneel']],
  ['Gestures', ['wave_right', 'point_right', 'hands_on_hips', 'arms_crossed', 'think', 'bow']],
  ['Feelings and looks', ['surprised', 'dejected', 'look_left', 'look_right']],
];
export const nice = (key) => key.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase());

export const SHAPE_LABEL = { box: 'Box', cylinder: 'Cylinder', sphere: 'Sphere' };
export const SHAPE_DEFAULT = { box: [1, 1, 1], cylinder: [0.6, 1, 0.6], sphere: [0.6, 0.6, 0.6] };

// Pose keys -------------------------------------------------------------------------------------
export const upsertKey = (keys, key) => [...keys.filter((k) => k.f !== key.f), key].sort((a, b) => a.f - b.f);

// Same rules as Studio.set_pose_key: a key starts from the pose you see now, then patches apply.
export function makeKey(member, f, patch = {}) {
  const existing = member.keys.find((k) => k.f === f);
  const base = existing || evaluatePose(member.keys, f);
  const key = {
    f,
    root: { ...(base.root || {}), pos: [...(base.root?.pos || [0, 0, 0])], yaw: base.root?.yaw ?? 0 },   // keeps pitch and roll
    joints: patch.replace ? {} : Object.fromEntries(Object.entries(base.joints || {}).map(([k, v]) => [k, [...v]])),
    expression: base.expression || '',
    ease: existing?.ease || 'ease_in_out',
  };
  if (patch.root?.pos) key.root.pos = patch.root.pos.slice(0, 3).map(Number);
  for (const axis of ['yaw', 'pitch', 'roll']) if (patch.root && axis in patch.root) key.root[axis] = Number(patch.root[axis]);
  for (const [n, v] of Object.entries(patch.joints || {})) key.joints[n] = [...v, 0, 0, 0].slice(0, 3).map(Number);
  if (patch.expression != null) key.expression = patch.expression;
  if (patch.ease) key.ease = patch.ease;
  return key;
}

// Is frame f a pose key, or interpolated? {key, prev, next, ease}
export function keyState(member, f) {
  const keys = member?.keys || [];
  const key = keys.find((k) => k.f === f) || null;
  const [k0, k1] = segment(keys, f);
  const prev = [...keys].reverse().find((k) => k.f < f) || null;
  const next = keys.find((k) => k.f > f) || null;
  return { key, prev, next, segStart: key || prev || k0, ease: (key || k0)?.ease || 'linear', k1 };
}

// Onion-skin frames for a cast member: previous/next pose keys or +-N frames.
export function onionFrames(member, f, mode, n, duration) {
  if (!member) return [];
  if (mode === 'keys') {
    const { prev, next } = keyState(member, f);
    return [prev && { f: prev.f, dir: -1 }, next && { f: next.f, dir: 1 }].filter(Boolean);
  }
  return [{ f: f - n, dir: -1 }, { f: f + n, dir: 1 }].filter((o) => o.f >= 0 && o.f < duration);
}

// Quick framings of one character (wide / medium / close-up), keeping the camera's current side.
export const FRAMINGS = {
  wide: { label: 'Wide', hint: 'Whole body with room around it' },
  medium: { label: 'Medium', hint: 'Waist up' },
  close: { label: 'Close-up', hint: 'Head and shoulders' },
};
export function framing(rig, shot, member, f, kind) {
  const cam = cameraAt(shot, f);
  const pose = evaluatePose(member.keys, f);
  const world = solve(rig, pose, member.body);
  const h = member.body?.height_m ?? 1.7;
  const head = world.head.pos, pelvis = world.pelvis.pos;
  // The head as drawn (a reshaped body's head can be far bigger than the human's: docs/design.md "Character proportions").
  const hd = bones(rig, world, member.body).find((b) => b.kind === 'head');
  const headTop = hd.center[1] + hd.radii[1];
  const floorY = Math.min(pose.root.pos[1], ...['l_toe', 'r_toe', 'l_ankle', 'r_ankle'].map((n) => world[n].pos[1] - 0.02));
  let target, cover;
  if (kind === 'close') {
    target = [head[0], Math.max(head[1] + 0.05 * h, hd.center[1]), head[2]];
    cover = Math.max(0.36 * h, 4.8 * hd.radii[1]);
  } else if (kind === 'medium') {
    target = v3.lerp(pelvis, head, 0.75);
    cover = 0.8 * h;
  } else {
    target = [pelvis[0], (floorY + headTop) / 2, pelvis[2]];
    cover = (headTop - floorY) * 1.55;
  }
  const dist = cover / 2 / Math.tan(rad(cam.fov) / 2);
  const off = v3.sub(cam.pos, cam.target);
  const az = Math.atan2(off[0], off[2]);
  const pitch = clamp(Math.asin(off[1] / (v3.len(off) || 1)), rad(-12), rad(15));
  const dir = [Math.cos(pitch) * Math.sin(az), Math.sin(pitch), Math.cos(pitch) * Math.cos(az)];
  return { pos: v3.add(target, v3.mul(dir, dist)).map((c) => +c.toFixed(3)), target: target.map((c) => +c.toFixed(3)), fov: cam.fov, az: deg(az) };
}
