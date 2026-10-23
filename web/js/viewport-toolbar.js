// Toolbar of the Rig & staging tab: the editor views (Orbit, Fly), looking through the shot camera, placing the camera from the
// view, onion skin and display toggles.
import { el } from './ui.js';
import { button } from './viewport-ui.js';

const ONION_MODES = [
  ['keys', 'Prev & next key'], ['1', '± 1 frame'], ['2', '± 2 frames'], ['3', '± 3 frames'], ['6', '± 6 frames'], ['12', '± 12 frames'],
];

export function buildToolbar(S, H) {
  const bOrbit = button('Orbit', { ico: 'orbit', cls: 'seg', title: 'Your own view of the scene, not the shot camera: drag to turn around it, wheel to zoom, shift-drag or right-drag to pan', onclick: () => H.setView('orbit') });
  const bFly = button('Fly', { ico: 'fly', cls: 'seg', title: 'Your own view, not the shot camera, to move freely through the scene: right-drag (or Alt-drag) to look around, W A S D to move, Q down, E up, Shift for faster, wheel to dolly', onclick: () => H.setView('fly') });
  const views = el('div', { class: 'rg-seg' }, bOrbit, bFly);
  const LOOK_TITLE = 'See exactly what the shot camera sees at this frame, masked to the shot’s frame: the picture the pose guide, and so the drawing, is made from. Click again to return to Orbit or Fly';
  const bLook = button('Look through camera', { ico: 'camera', cls: 'toggle look', title: LOOK_TITLE, onclick: () => H.toggleLook() });
  // A scene has several cameras: the picker names the one Look through, Set camera from view and the timeline's camera row act on
  // (the live one, by the cut list, is marked); "+ Camera" adds one at the view you are looking from.
  const camSel = el('select', { class: 'rg-mini rg-camsel', 'aria-label': 'Camera to work on', onchange: () => H.pickCamera(camSel.value) });
  const camPick = el('div', { class: 'rg-seg', hidden: true, title: 'The cameras of this scene. Pick the one to work on: Look through camera, Set camera from view and the timeline’s camera row then act on it. The one marked live is the camera on at this frame, by the Cuts row of the timeline' }, camSel);
  const bAdd = button('Camera', { ico: 'plus', title: 'Add another camera at the angle you are looking from now. Cameras film the same action from different places; you cut between them on the timeline. (A shot that is not part of a scene is made one first, after asking.)', onclick: () => H.addCamera() });

  const angles = [['3/4', '3/4 view', 'orbit34'], ['Front', 'From the front (the camera’s default side)', 'front'], ['Side', 'From the side, looking along the floor from screen right', 'side'], ['Top', 'Looking straight down', 'top']];
  const orbitBtns = angles.map(([l, t, k]) => button(l, { cls: 'seg', title: t, onclick: () => H.orbitPreset(k) }));
  const fit = button('Fit', { ico: 'fit', cls: 'seg', title: 'Frame the whole scene, the shot camera included (double-click empty space does the same)', onclick: () => H.fitOrbit() });
  const cam = button('Camera', { ico: 'camera', cls: 'seg', title: 'Frame the shot camera and what it looks at, so you can see its field of view', onclick: () => H.frameCamera() });
  const orbitGroup = el('div', { class: 'rg-seg' }, orbitBtns, fit, cam);
  const SET_TITLE = 'Make the shot camera look exactly as this view does, as a camera key at the current frame (the lens is kept)';
  const setCam = button('Set camera from view', { ico: 'setcam', cls: 'primary', title: SET_TITLE, onclick: () => H.setCameraFromView() });
  // Lit or Plain: the staged scene in color and light, as the Composite's animatic draws it (the shot's look, lights, block colors, the characters' palettes), or the grey drawing.
  const bLit = button('Lit', { ico: 'lit', cls: 'seg', title: 'Lit: draw the scene in color and light, as the Composite’s animatic does: the shot’s look (sky, fog, glow), its lights, the blocks’ colors and the characters’ palettes. A shot with none of them is lit by a default key, fill and rim light. The same choice applies to the Composite. Needs WebGL2', onclick: () => H.setLook(true) });
  const bPlain = button('Plain', { cls: 'seg', title: 'Plain: the grey drawing of the floor, the blocks and the mannequins, with nothing lit', onclick: () => H.setLook(false) });
  const looks = el('div', { class: 'rg-seg', title: 'How the scene is drawn here and in the Composite’s animatic' }, bLit, bPlain);
  const guides = button('Guides', { ico: 'guides', cls: 'toggle', title: 'Rule-of-thirds lines and the action-safe and title-safe areas over the shot camera’s picture', onclick: () => H.toggle('guides') });

  const motionBtn = button('Motion tools', { ico: 'footsteps', cls: 'toggle', title: 'Stage movement by clicking in the 3D view: walk or run along a path, turn, sit, jump. The tools are in the inspector; click again, or press Esc, to leave a tool', onclick: () => (H.motion.tool ? H.motion.setTool(null) : H.motion.setTool('walk')) });
  const onionBtn = button('Onion skin', { ico: 'onion', cls: 'toggle', title: 'Show faint ghosts of the poses before and after this frame, so you can judge the motion', onclick: () => H.setOnion({ on: !S.onion.on }) });
  const onionSel = el('select', { class: 'rg-mini', title: 'Which other poses to show as ghosts' }, ONION_MODES.map(([v, l]) => el('option', { value: v }, l)));
  onionSel.addEventListener('change', () => H.setOnion(onionSel.value === 'keys' ? { mode: 'keys' } : { mode: 'frames', n: +onionSel.value }));
  const onion = el('div', { class: 'rg-seg' }, onionBtn, onionSel);

  const joints = button('Joints', { ico: 'joints', cls: 'toggle', title: 'Show the clickable joint dots on the selected character', onclick: () => H.toggle('joints') });
  const paths = button('Paths', { ico: 'path', cls: 'toggle', title: 'Show the path the character walks, and the path and aim of the shot camera over the shot', onclick: () => H.toggle('paths') });
  const legend = el('span', { class: 'rg-legend', title: 'Left and right are the character’s own sides, not the screen’s' },
    el('i', { class: 'l' }), 'left', el('i', { class: 'r' }), 'right');

  const guide = button('Pose guide', { ico: 'guide', title: 'Open the picture the drawing model receives for this frame, rendered by the studio', onclick: () => H.showGuide() });
  const insp = button('Inspector', { ico: 'panel', cls: 'toggle', title: 'Show or hide the side inspector', onclick: () => H.toggleInspector() });

  const root = el('div', { class: 'rg-toolbar' }, views, camPick, bLook, bAdd, orbitGroup, setCam, looks, guides, motionBtn, onion, el('div', { class: 'rg-seg' }, joints, paths), legend, el('span', { class: 'rg-spacer' }), guide, insp);
  let camSig = '';
  return {
    el: root,
    sync() {
      const look = S.view === 'shot';
      bOrbit.classList.toggle('on', S.view === 'orbit'); bFly.classList.toggle('on', S.view === 'fly');
      bLook.classList.toggle('on', look);
      // The cameras of the scene, when the shot is in one.
      const cams = H.cameras(), picked = cams.find((c) => c.selected);
      camPick.hidden = !cams.length;
      const sig = JSON.stringify(cams.map((c) => [c.id, c.name, c.live, c.selected]));
      if (sig !== camSig) {
        camSig = sig;
        camSel.replaceChildren(...cams.map((c) => el('option', { value: c.id }, `${c.name}${c.live ? '  ● live' : ''}${c.own ? '  (this shot)' : ''}`)));
        if (picked) camSel.value = picked.id;
        camSel.style.borderLeft = picked ? `4px solid var(--cam-${picked.index % 8})` : '';
      }
      // The buttons act on the picked camera: its name is in the tooltip, and Look through lights up in its own colour.
      bLook.style.background = bLook.style.borderColor = look && picked ? `var(--cam-${picked.index % 8})` : '';
      bLook.title = picked ? `See exactly what ${picked.name} sees at this frame, masked to the shot’s frame. ${picked.live ? 'It is the live camera here.' : 'It is not the live camera at this frame, so this is a preview of it.'} Click again to return to Orbit or Fly` : LOOK_TITLE;
      setCam.title = picked ? `Make ${picked.name} look exactly as this view does, as a camera key at the current frame (its lens is kept)` : SET_TITLE;
      orbitGroup.hidden = look; setCam.hidden = look; guides.hidden = !look;
      guides.classList.toggle('on', S.guides);
      bLit.classList.toggle('on', H.lit); bPlain.classList.toggle('on', !H.lit);
      motionBtn.classList.toggle('on', !!H.motion?.tool);
      onionBtn.classList.toggle('on', S.onion.on);
      onionSel.value = S.onion.mode === 'keys' ? 'keys' : String(S.onion.n);
      onionSel.disabled = !S.onion.on;
      joints.classList.toggle('on', S.joints); paths.classList.toggle('on', S.paths);
      insp.classList.toggle('on', S.inspector);
    },
  };
}
