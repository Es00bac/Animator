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
  const bLook = button('Look through camera', { ico: 'camera', cls: 'toggle look', title: 'See exactly what the shot camera sees at this frame, masked to the shot’s frame: the picture the pose guide, and so the drawing, is made from. Click again to return to Orbit or Fly', onclick: () => H.toggleLook() });

  const angles = [['3/4', '3/4 view', 'orbit34'], ['Front', 'From the front (the camera’s default side)', 'front'], ['Side', 'From the side, looking along the floor from screen right', 'side'], ['Top', 'Looking straight down', 'top']];
  const orbitBtns = angles.map(([l, t, k]) => button(l, { cls: 'seg', title: t, onclick: () => H.orbitPreset(k) }));
  const fit = button('Fit', { ico: 'fit', cls: 'seg', title: 'Frame the whole scene, the shot camera included (double-click empty space does the same)', onclick: () => H.fitOrbit() });
  const cam = button('Camera', { ico: 'camera', cls: 'seg', title: 'Frame the shot camera and what it looks at, so you can see its field of view', onclick: () => H.frameCamera() });
  const orbitGroup = el('div', { class: 'rg-seg' }, orbitBtns, fit, cam);
  const setCam = button('Set camera from view', { ico: 'setcam', cls: 'primary', title: 'Make the shot camera look exactly as this view does, as a camera key at the current frame (the lens is kept)', onclick: () => H.setCameraFromView() });
  const guides = button('Guides', { ico: 'guides', cls: 'toggle', title: 'Rule-of-thirds lines and the action-safe and title-safe areas over the shot camera’s picture', onclick: () => H.toggle('guides') });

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

  const root = el('div', { class: 'rg-toolbar' }, views, bLook, orbitGroup, setCam, guides, onion, el('div', { class: 'rg-seg' }, joints, paths), legend, el('span', { class: 'rg-spacer' }), guide, insp);
  return {
    el: root,
    sync() {
      const look = S.view === 'shot';
      bOrbit.classList.toggle('on', S.view === 'orbit'); bFly.classList.toggle('on', S.view === 'fly');
      bLook.classList.toggle('on', look);
      orbitGroup.hidden = look; setCam.hidden = look; guides.hidden = !look;
      guides.classList.toggle('on', S.guides);
      onionBtn.classList.toggle('on', S.onion.on);
      onionSel.value = S.onion.mode === 'keys' ? 'keys' : String(S.onion.n);
      onionSel.disabled = !S.onion.on;
      joints.classList.toggle('on', S.joints); paths.classList.toggle('on', S.paths);
      insp.classList.toggle('on', S.inspector);
    },
  };
}
