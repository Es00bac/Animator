// Face layers in the interface (docs/design.md "Face layers"): the eyes and the mouth of a character are small drawings on cels of their
// own over its held head. The geometry (where a part sits on the head, how a drawing is carried from one frame to another) is in
// rig3d.js (faceAt, faceSimilarity) and compositor-plate.js (faceGlue, faceStand); this file holds the words, the blinks the mannequin
// shows and which layers belong together. No DOM here. animator/faces.py is the studio's side of the same rules.

export const PART_ORDER = ['body', 'head', 'eyes', 'mouth'];
export const PART_NAME = { body: 'Body', head: 'Head', eyes: 'Eyes', mouth: 'Mouth' };
export const BLINK_FRAMES = 2;   // a blink shows the closed eyes this many frames (at least one step of the layer's cadence)
export const isFace = (layer) => layer?.part === 'eyes' || layer?.part === 'mouth';

// Whether a cast member's eyes are shut at frame f (faces.blinking): each of its `blinks` lasts BLINK_FRAMES, or one step of the cadence.
export function blinkingAt(member, f, step = 1) {
  const n = Math.max(BLINK_FRAMES, step);
  return (member?.blinks || []).some((b) => f >= b && f < b + n);
}
// {castId: 'blink'} for everyone whose eyes are shut at frame f (rig3d.drawMannequins opts.eyes); undefined when nobody blinks in this
// shot, so the mannequin draws as it always did.
export function eyesAt(shot, f) {
  if (!shot || !(shot.cast || []).some((m) => m.blinks?.length)) return undefined;
  const out = {};
  for (const m of shot.cast) if (blinkingAt(m, f)) out[m.id] = 'blink';
  return out;
}

// The layers of one cast member, bottom to top (body, head, eyes, mouth).
export function memberLayers(shot, castId) {
  return (shot?.layers || []).filter((l) => l.kind === 'cel' && l.cast_id === castId);
}
// The parts a member has split off: a Set of 'body', 'head', 'eyes', 'mouth'.
export const partsOf = (shot, castId) => new Set(memberLayers(shot, castId).map((l) => l.part).filter(Boolean));
// The layer a face part is laid on and glued to (faces.base_layer): its character's head layer, else its whole-figure layer; null when
// it has neither.
export function baseLayer(shot, layer) {
  const mine = memberLayers(shot, layer?.cast_id).filter((l) => l.id !== layer.id);
  for (const part of ['head', null]) {
    const found = mine.find((l) => (l.part || null) === part);
    if (found) return found;
  }
  return null;
}

// What the layers of a split character are, in plain words (the layers palette and the timeline's tooltips).
export const PART_HINT = {
  body: 'The body without the head. It holds while the head and the face are redrawn.',
  head: 'The head with hair and neck, over the body. It holds while only the eyes and the mouth change.',
  eyes: 'The eyes and brows, a small patch of the head drawing laid on it. One drawing serves every frame the head drawing under it holds; blinks, new expressions and a head drawing at another angle are the only others.',
  mouth: 'The mouth, a small patch of the head drawing laid on it. A mouth shape is drawn once and shown again every time the voice makes it, while the head drawing under it is the same or at the same angle.',
};
export const SPLIT_HINT = 'The body and head hold; only the mouth and eyes are redrawn.';

// What the frame-state strip says about a face layer at frame f (GET /api/shots/{id}/frames gives `want` and `shows` as
// [[frame, label]] at each change): the label in force at f, or null.
export function labelAt(list, f) {
  let out = null;
  for (const [a, label] of list || []) { if (a > f) break; out = label; }
  return out;
}
