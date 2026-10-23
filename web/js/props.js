// Props that move (docs/design.md "Props that move"): what a layout block's keys and holds mean, in plain words, and what a
// character holds at a frame. No DOM here; the inspector (viewport-props.js) and the timeline (timeline-model.js) share it.
import { isAnimated } from './rig3d.js';

export { isAnimated };

// "l_hand" -> "left hand", "chest" -> "chest".
export const limbWords = (joint) => String(joint || '').replace(/^l_/, 'left ').replace(/^r_/, 'right ').replace(/_/g, ' ');
export const holderName = (shot, castId) => (shot?.cast || []).find((c) => c.id === castId)?.name || 'someone';

// "held by Mara (left hand) from 12 to 40", or "from 12 until it is put down" while it is still in the hand.
export function holdWords(shot, h) {
  return `held by ${holderName(shot, h.cast_id)} (${limbWords(h.joint)}) from ${h.from} ${h.to == null ? 'until it is put down' : `to ${h.to}`}`;
}

// The hold of a block that covers frame f (the latest one), or null.
export function holdAt(ob, f) {
  return [...(ob.holds || [])].filter((h) => h.from <= f && (h.to == null || f <= h.to)).sort((a, b) => b.from - a.from)[0] || null;
}

// The blocks a character holds at frame f: [{ob, hold}], in the order of the shot's blocks.
export function heldBy(shot, castId, f) {
  const out = [];
  for (const ob of shot?.objects || []) {
    const hold = holdAt(ob, f);
    if (hold && hold.cast_id === castId) out.push({ ob, hold });
  }
  return out;
}

// One key of a block, in words: "frame 12: at 1.2, 0.9, 0.4 m".
export function keyWords(k) {
  const p = (k.pos || []).map((v) => +(+v).toFixed(2)).join(', ');
  const turn = k.rot ? +(+k.rot[1]).toFixed(0) : null;
  return `frame ${k.f}${p ? `: at ${p} m` : ''}${turn ? `, turned ${turn}°` : ''}`;
}

// What a block does, as one sentence for a heading: "Stands still", "Moves by keys from frame 12 to 80", "Held by Mara ...".
export function movesWords(shot, ob, f) {
  const now = holdAt(ob, f);
  if (now) return `${holdWords(shot, now).replace(/^held/, 'Held')}`;
  const keys = ob.keys || [];
  if (keys.length > 1) return `Moves between frame ${keys[0].f} and frame ${keys[keys.length - 1].f} (${keys.length} keys)`;
  if (keys.length === 1) return `Placed by a key at frame ${keys[0].f}`;
  if ((ob.holds || []).length) return `Picked up at frame ${ob.holds[0].from}, and ${ob.holds[0].to == null ? 'stays in the hand' : 'let go at frame ' + ob.holds[0].to}`;
  return 'Stands still';
}

// The frames that matter on a block's timeline row: [{kind: 'key'|'hold', f, to?, hold?}] in order.
export function rowItems(ob) {
  return [...(ob.keys || []).map((k) => ({ kind: 'key', f: k.f, key: k })), ...(ob.holds || []).map((h) => ({ kind: 'hold', f: h.from, to: h.to, hold: h }))]
    .sort((a, b) => a.f - b.f);
}
