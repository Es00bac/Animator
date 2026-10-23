// The Shot tab's "Scene" section. A shot that is not in a scene gets the way in ("Make this a scene" and what that changes, in one
// plain sentence); a shot that is says which cut of the scene it is, through which camera, and lists the scene's shots to go between.
import { el } from './ui.js';
import * as SC from './scene-cams.js';
import { btn, note, section } from './shotpanel-ui.js';

const { ASK_COVER, ASK_CUTS } = SC;

export function sceneSection(kit) {
  const { ctx } = kit, shot = ctx.state.shot, scene = ctx.sceneDoc();
  const ask = (text) => btn('Ask the director', () => ctx.askDirector(text), '', 'Puts a request in the director’s message box; you can change it before you send it');
  if (!scene && shot.scene) return section('scene', 'Scene', 'loading…', [note('This shot is part of a scene. Loading its cameras and cuts…')]);   // the scene's document is on its way
  if (!scene) {
    return section('scene', 'Scene', 'one camera', [
      note('One action, several cameras: stage it once, then film it from different directions and cut between them. Each shot becomes a stretch of the action seen through one camera; nothing is redrawn or lost.'),
      el('div', { class: 'sp-actions' },
        btn('Make this a scene…', () => ctx.sceneOps.makeScene(), 'primary', 'Turn this shot into a scene, the first cut of it, seen through the camera it has now. You are asked to confirm first'),
        ask(ASK_COVER))]);
  }
  const cuts = scene.cuts, i = cuts.findIndex((c) => c.shot_id === shot.id), cut = cuts[i];
  const cam = SC.cameraOf(scene, shot.scene.camera_id), fps = shot.fps || 24;
  const list = cuts.map((c, k) => {
    const sh = scene.shots.find((s) => s.id === c.shot_id), c2 = SC.cameraOf(scene, c.camera_id);
    return el('button', { type: 'button', class: `sp-scut${c.shot_id === shot.id ? ' on' : ''}`, disabled: !c.shot_id,
      title: `Cut ${k + 1}: ${c2?.name || 'a camera'}, scene ${SC.framesText(c.start, c.end)} (${SC.secs(c.end - c.start, fps)}). ${c.shot_id === shot.id ? 'This is the open shot.' : 'Click to open it.'}`,
      onclick: () => ctx.sceneOps.gotoSceneFrame(c.start) },
    el('i', { style: { background: SC.camVar(SC.camIndex(scene, c.camera_id)) } }), el('b', {}, String(k + 1)), el('span', {}, sh?.name || c2?.name || 'cut'), el('em', {}, c2?.name || ''));
  });
  const aside = (scene.aside || []).filter((s) => s.drawings > 0);
  return section('scene', 'Scene', `${cuts.length} cut${cuts.length === 1 ? '' : 's'} · ${scene.cameras.length} camera${scene.cameras.length === 1 ? '' : 's'}`, [
    note(`“${scene.name}” is one action filmed by ${plural(scene.cameras.length, 'camera')} and cut into ${plural(cuts.length, 'shot')}. This is ${cut ? `cut ${i + 1}` : 'a shot that is not in the edit now'}, seen through ${cam?.name || 'its camera'}${cut ? `: scene ${SC.framesText(cut.start, cut.end)}` : ''}.`),
    note('The cast, the set and the lights belong to the scene, so changing them here changes every shot of it. The layers and drawings below belong to this shot alone, because they depend on its camera.'),
    el('div', { class: 'sp-scuts' }, list),
    aside.length ? note(`Kept aside, with their drawings: ${aside.map((s) => `“${s.name}” (${s.drawings})`).join(', ')}. A cut that starts at their camera and frame brings them back.`) : null,
    el('div', { class: 'sp-actions' },
      btn('Cameras in Rig & staging', () => ctx.showTab('center', 'rig'), '', 'Place, pick and rename the scene’s cameras. The edit itself is the Cuts row of the timeline'),
      ask(ASK_CUTS))]);
}

const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
