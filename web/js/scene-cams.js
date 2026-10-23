// Scenes with several cameras, the part with no DOM and no studio state (docs/design.md "Scenes and cameras").
//
// The studio holds a scene in SCENE frames: its cast, set and lights, a list of cameras ({id, name, keys}: staging-camera keys in
// scene frames) and the edit, a list of cuts ({camera_id, start, end, shot_id}) that says which camera is live when. A shot that
// belongs to a scene ({scene: {id, camera_id, start}}) is the stretch of the scene from `start`, seen through one camera; the shot's
// own frame f is scene frame start + f, and its camera3d keys are that camera's keys shifted into shot frames.
//
// Everything here takes the shot and the scene document (GET /api/scenes/{id}) and returns plain data: which camera is live at a
// frame, the keys of any camera in shot frames, the edits a cut list can take (split, move, change camera, join) and the words that
// describe them. The viewport, the timeline, the composite and the Shot tab all read it, so they cannot disagree.

// Cameras take their colors from the palette --cam-0 ... --cam-7 (style.css); --cam-0 is the staging camera's own color.
export const CAM_FALLBACK = ['#178a99', '#d9822b', '#8a5bd5', '#4a9d3f', '#d6578f', '#3b7bd9', '#c9a227', '#a5552d'];
export const camColors = (v) => CAM_FALLBACK.map((d, i) => v(`--cam-${i}`, d));
export const camVar = (i) => `var(--cam-${((i % 8) + 8) % 8})`;

const num = (v, d = 0) => (Number.isFinite(+v) ? +v : d);

// Frames -------------------------------------------------------------------------------------------------------------------
export const sceneStart = (shot) => (shot?.scene ? num(shot.scene.start) : 0);
export const sceneFrame = (shot, f) => sceneStart(shot) + f;
// Is `scene` the document of the scene this shot belongs to?
export const inScene = (shot, scene) => !!(shot?.scene && scene && scene.id === shot.scene.id && Array.isArray(scene.cameras));

// The cut that holds scene frame sf: its index in scene.cuts, or -1 in a gap of the edit (a frame no shot shows).
export function cutIndexAt(scene, sf) {
  const cuts = scene?.cuts || [];
  for (let i = 0; i < cuts.length; i++) if (sf >= cuts[i].start && sf < cuts[i].end) return i;
  return -1;
}
export const cutAt = (scene, sf) => scene?.cuts?.[cutIndexAt(scene, sf)] || null;
// The camera that is live at scene frame sf, by the cut list (null in a gap).
export const liveCameraId = (scene, sf) => cutAt(scene, sf)?.camera_id || null;

export const cameraOf = (scene, id) => (scene?.cameras || []).find((c) => c.id === id) || null;
// "Camera A", "Camera B"... the first name no camera of the scene has (the studio picks the same one when it is not told a name).
export function nextCameraName(scene) {
  const taken = new Set((scene?.cameras || []).map((c) => c.name.trim().toLowerCase()));
  for (let n = 0; ; n++) {
    const name = `Camera ${n < 26 ? String.fromCharCode(65 + n) : n + 1}`;
    if (!taken.has(name.toLowerCase())) return name;
  }
}
// A camera's place in the palette: its position in the scene's list (cameras are only ever added, so it never changes).
export const camIndex = (scene, id) => Math.max(0, (scene?.cameras || []).findIndex((c) => c.id === id));

// Keys in shot frames ------------------------------------------------------------------------------------------------------
// The keys moved d frames (a key list is shared by every render, so the shifted copy is kept until the list itself is replaced).
const shiftMemo = new WeakMap();
export function shifted(keys, d) {
  if (!d) return keys;
  const hit = shiftMemo.get(keys);
  if (hit && hit.d === d) return hit.out;
  const out = keys.map((k) => ({ ...k, f: k.f + d }));
  shiftMemo.set(keys, { d, out });
  return out;
}

// The camera the person is working on: the one picked in the viewport (or the timeline), else the camera of the open shot.
export function activeCameraId(shot, scene, selectedId) {
  if (!inScene(shot, scene)) return null;
  return cameraOf(scene, selectedId) ? selectedId : shot.scene.camera_id;
}

// The keys of camera `id` in the frames of `shot`. The shot's own camera reads the shot (whose camera3d is always the freshest copy
// of its keys); the others read the scene.
export function cameraKeys(shot, scene, id) {
  if (!inScene(shot, scene) || id === shot.scene.camera_id) return shot?.camera3d?.keys || [];
  const cam = cameraOf(scene, id);
  return cam ? shifted(cam.keys, -sceneStart(shot)) : [];
}

// The shot as seen when working on camera `id`: its camera3d is that camera's, so everything that reads shot.camera3d (the lens
// slider, the camera readout, "Look through") works on any camera. The shot itself when it is its own camera.
const viewMemo = new WeakMap();
export function withCamera(shot, scene, id) {
  if (!inScene(shot, scene) || !id || id === shot.scene.camera_id) return shot;
  const cam = cameraOf(scene, id);
  if (!cam) return shot;
  const hit = viewMemo.get(cam.keys);
  if (hit && hit.shot === shot) return hit.view;
  const view = { ...shot, camera3d: { keys: cameraKeys(shot, scene, id) } };
  viewMemo.set(cam.keys, { shot, view });
  return view;
}

// What the editor views draw: every camera of the scene in shot frames, the live one (by the cut list, at shot frame `frame`) marked,
// and the selected one. Cameras of a plain shot: its one staging camera.
// [{id, name, index, keys, live, own, selected, scene}] (`at` and `deps` are added where the cameras are drawn, which has the rig)
export function sceneCameras(shot, scene, { frame = 0, selected = null } = {}) {
  if (!inScene(shot, scene)) return null;
  const live = liveCameraId(scene, sceneFrame(shot, frame));
  return scene.cameras.map((c, index) => ({
    id: c.id, name: c.name, index, keys: cameraKeys(shot, scene, c.id), live: c.id === live, own: c.id === shot.scene.camera_id,
    selected: c.id === selected, scene: true,
  }));
}

// Cut edits -------------------------------------------------------------------------------------------------------------------
// Each takes the scene's cuts (any extra fields such as shot_id are dropped, but a cut's own `look` and `lights`, which override its scene's
// for that cut alone, ride along: docs/design.md "Lit look") and returns {cuts} or {error} with a sentence for
// the person. They never touch the studio: the caller sends the result to PUT /api/scenes/{id}/cuts.
const own = (c) => ({ ...(c.look ? { look: c.look } : {}), ...(c.lights ? { lights: c.lights } : {}) });
export const cutsBody = (cuts) => cuts.map((c) => ({ camera_id: c.camera_id, start: c.start, end: c.end, ...own(c) }));
const plain = (cuts) => cutsBody(cuts);
const touches = (a, b) => a.end === b.start;

// Cut at scene frame `at`: the cut that holds it ends there and a new one, filmed by `cameraId`, takes over from there to the end of
// that cut. `at` must be after the cut's first frame.
export function splitCut(cuts, at, cameraId) {
  const i = cuts.findIndex((c) => at >= c.start && at < c.end);
  if (i < 0) return { error: `Frame ${at} is not in any cut: nothing is shown there to cut.` };
  if (at === cuts[i].start) return { error: `The playhead is on the first frame of cut ${i + 1}. Move it later to split the cut there.` };
  const out = plain(cuts);
  out.splice(i, 1, { camera_id: cuts[i].camera_id, start: cuts[i].start, end: at, ...own(cuts[i]) }, { camera_id: cameraId, start: at, end: cuts[i].end, ...own(cuts[i]) });
  return { cuts: out, index: i + 1 };
}

// Move the cut point between cut i and the one after it (they must touch) to scene frame `to`; each keeps at least a frame.
export function moveCutPoint(cuts, i, to) {
  const a = cuts[i], b = cuts[i + 1];
  if (!a || !b || !touches(a, b)) return { error: 'That edge does not meet another cut, so it has no cut point to move.' };
  const lo = a.start + 1, hi = b.end - 1;   // each cut keeps at least a frame (lo <= a.end = b.start <= hi always)
  const at = Math.max(lo, Math.min(hi, Math.round(to)));
  if (at === a.end) return { cuts: plain(cuts), same: true, at };
  const out = plain(cuts);
  out[i].end = at; out[i + 1].start = at;
  return { cuts: out, at };
}

// Two cuts in a row on the same camera are one cut: they join into the first one's shot.
export function joinSame(cuts) {
  const out = [];
  for (const c of plain(cuts)) {
    const last = out[out.length - 1];
    if (last && last.camera_id === c.camera_id && touches(last, c)) last.end = c.end; else out.push(c);
  }
  return out;
}

// Film cut i with another camera. Neighbours on that camera join it (so choosing the camera before a cut takes the cut away).
export function setCutCamera(cuts, i, cameraId) {
  if (!cuts[i]) return { error: 'There is no such cut.' };
  if (cuts[i].camera_id === cameraId) return { cuts: plain(cuts), same: true };
  const out = plain(cuts);
  out[i].camera_id = cameraId;
  const joined = joinSame(out);
  return { cuts: joined, joined: out.length - joined.length };
}

// Take away the cut point before cut i: the cut before it carries on to the end of cut i (its camera keeps filming).
export function removeCutPoint(cuts, i) {
  if (i < 1 || !cuts[i] || !touches(cuts[i - 1], cuts[i])) return { error: 'That cut does not follow another one directly.' };
  const out = plain(cuts);
  out.splice(i - 1, 2, { camera_id: cuts[i - 1].camera_id, start: cuts[i - 1].start, end: cuts[i].end, ...own(cuts[i - 1]) });
  return { cuts: out };
}

// Words ---------------------------------------------------------------------------------------------------------------------------
// What "Ask the director" puts in its message box (the person reads it, adds details, and sends it).
export const ASK_COVER = 'Cover this shot with several cameras: make it a scene, add two or three cameras that film the same action from different directions, and cut between them so the key moments read clearly. Tell me which cuts you chose and why before you draw anything.';
export const ASK_CUTS = 'Look at the action of this scene and suggest the cuts: which camera should be live when. Add a camera where the coverage is weak. Explain each cut in plain words, and ask me before you change cuts I made myself.';

export const secs = (frames, fps) => `${(frames / (fps || 24)).toFixed(2)} s`;
export const framesText = (a, b) => (b - a === 1 ? `frame ${a}` : `frames ${a}–${b - 1}`);
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

// Hover text of a cut on the Cuts row: {title, lines}.
export function cutTip(scene, i, fps, openShotId) {
  const c = scene.cuts[i], cam = cameraOf(scene, c.camera_id), n = scene.cuts.length;
  const shot = (scene.shots || []).find((s) => s.id === c.shot_id);
  const lines = [`Scene ${framesText(c.start, c.end)} · ${secs(c.end - c.start, fps)}`,
    `${cam?.name || 'A camera'} films this stretch of the action${shot ? `: it is the shot “${shot.name}”${shot.id === openShotId ? ' (open now)' : ''}` : ''}.`,
    'Click to film it with another camera.'];
  const left = i > 0 && touches(scene.cuts[i - 1], c), right = i + 1 < n && touches(c, scene.cuts[i + 1]);
  lines.push(left && right ? 'Drag either of its edges to move the cut.' : right ? 'Drag its right edge to move the cut.' : left ? 'Drag its left edge to move the cut.' : '“Cut here” cuts to another camera at the playhead.');
  return { title: `Cut ${i + 1} of ${n} · ${cam?.name || 'camera'}`, lines };
}

// Hover text of the cut point between cut i and the next.
export function cutPointTip(scene, i, fps) {
  const a = scene.cuts[i], b = scene.cuts[i + 1], A = cameraOf(scene, a.camera_id), B = cameraOf(scene, b.camera_id);
  return { title: `Cut point at scene frame ${b.start} · ${secs(b.start, fps)}`,
    lines: [`${A?.name || 'A camera'} until here, ${B?.name || 'another camera'} from here.`, 'Drag it to move the cut. A shot is tied to its camera and its first frame, so moving a cut makes the later shot a new one (the old one is kept aside and returns if you move the cut back).'] };
}

export function gapTip(a, b, fps) {
  return { title: `Not in the edit · ${framesText(a, b)}`, lines: [`${secs(b - a, fps)} of the action that no shot shows.`, 'Cut to a camera at the playhead to fill it.'] };
}

// The sentence after a change of the edit: what happened to the shots, and what is kept aside (with its drawings). `out` is the
// answer of PUT /api/scenes/{id}/cuts.
export function reportCuts(label, out) {
  const parts = [label];
  const made = (out.created || []).map((id) => (out.scene?.shots || []).find((s) => s.id === id)?.name).filter(Boolean);
  if (made.length) parts.push(`${made.length === 1 ? `“${made[0]}” is a new shot` : `${plural(made.length, 'new shot', 'new shots')} (${made.map((m) => `“${m}”`).join(', ')})`}: a shot is tied to its camera and first frame.`);
  const aside = out.aside || [];
  const worked = aside.filter((s) => s.drawings > 0);
  if (worked.length) parts.push(`${worked.map((s) => `“${s.name}” (${plural(s.drawings, 'drawing', 'drawings')})`).join(', ')} ${worked.length === 1 ? 'is' : 'are'} kept aside and come${worked.length === 1 ? 's' : ''} back if a cut starts at ${worked.length === 1 ? 'its' : 'their'} camera and frame again.`);
  return parts.join(' ');
}
