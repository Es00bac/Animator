// Mannequin stand-ins that hold things (docs/design.md "Props that move"): a cast member's mannequin drawn through the staging camera
// together with the layout blocks it holds at frame f, the way animator/guide.py render_mannequins draws them: the held block under
// the mannequin, the parts of the mannequin in front of it over it, the parts behind it hidden. The viewport's block painter is
// used, so a held cup looks here as it does in Rig & staging.
import { cameraAt, cameraBasis, drawMannequins, objectsAt } from './rig3d.js';
import { blockOccluders, drawBlock, drawBlocks, sortBlocks } from './viewport-scene.js';

const STYLE = { px: 1, accent: '#4f5bd5', selectedId: null };

// Same arguments and answer as rig3d.drawMannequins (the parts for picking and bounds).
export function drawWithHeld(g, rig, shot, f, castIds, W, H, opts = {}) {
  const held = objectsAt(shot, f).filter((o) => o.held && (!castIds || castIds.includes(o.held.cast_id)));
  if (!held.length) return drawMannequins(g, rig, shot, f, castIds, W, H, opts);
  const cam = opts.camera || cameraAt(shot, f), V = { cam, basis: cameraBasis(cam), W, H };
  const ordered = sortBlocks(V, held);
  drawBlocks(g, V, ordered, STYLE);
  const occlude = blockOccluders(V, ordered, (gg, ob) => drawBlock(gg, V, ob, STYLE), 3);
  return drawMannequins(g, rig, shot, f, castIds, W, H, { ...opts, camera: cam, interleave: occlude });
}
