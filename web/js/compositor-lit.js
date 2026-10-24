// Which picture holds what in a lit animatic frame (docs/design.md "Lit look"): the same decision as animator/compose.py lit_plan. Change both together.
//
// A character whose cel layer shows its mannequin ("standing": no drawing is exposed for it, or the drawing that holds is too far from the pose) is
// drawn lit. When every cast member in view is standing, none of their layers is moved, faded, blended or given effects, and a background without a
// picture carries them (and no layer has a painted one), the layout stand-in is one lit picture of the whole 3D scene with the characters in it
// ("unified": fog, bloom, shadows and glass then work across them); otherwise the layout is lit without them and each character is a lit layer of its own.
import { exposure, isFacePart, track } from './rig3d.js';

const DEFAULTS = { x: 0, y: 0, scale_x: 1, scale_y: 1, rotation: 0, skew_x: 0, skew_y: 0, opacity: 1 };

// A layer's transform values at frame f (compose._props).
export function layerProps(layer, f) {
  const t = layer.transform || {}, base = t.base || {}, keys = t.keys || {};
  const out = {};
  for (const k of Object.keys(DEFAULTS)) out[k] = Number(track(keys[k], f, base[k] ?? DEFAULTS[k]));
  return out;
}

// shot, f; frames(layer): the frames with a drawing (approved, or waiting for review when those are shown) of a cel layer, sorted; stale(layer, shown): whether
// the drawing exposed at `shown` is too far from the rig's pose at f to stand for it. Returns {standing: Set of cast ids, unified}.
export function litPlan(shot, f, { frames, stale }) {
  const layers = (shot.layers || []).filter((l) => l.visible !== false);
  const cels = layers.filter((l) => l.kind === 'cel' && l.cast_id && !isFacePart(l.part));
  const standing = cels.filter((l) => {
    const shown = exposure(frames(l), f, l.cycle);
    return shown == null || (shown !== f && stale(l, shown));
  });
  const painted = layers.some((l) => l.kind === 'background' && l.blob);
  const carriers = layers.filter((l) => l.kind === 'background' && !l.blob);
  // a layer the lit picture can stand in for: where it is, as strong as it is, like the layer that carries it (and nothing done to its pixels
  // alone: no shake, flash, blur, glow or smear)
  const plain = (l, parallax) => {
    const p = layerProps(l, f);
    return Object.keys(DEFAULTS).every((k) => Math.abs(p[k] - DEFAULTS[k]) < 1e-9) && !(l.effects || []).length
      && !(l.blur || l.glow || l.motion_blur)
      && (l.blend || 'normal') === 'normal' && Number(l.opacity ?? 1) === 1 && (l.parallax ?? 1) === parallax;
  };
  const unified = carriers.length > 0 && !painted && standing.length === cels.length && standing.every((l) => plain(l, carriers[0].parallax ?? 1));
  return { standing: new Set(standing.map((l) => l.cast_id)), unified };
}
