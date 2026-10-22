// Toolbar of the Rig & staging tab: view mode, orbit presets, onion skin and display toggles.
import { el } from './ui.js';
import { button } from './viewport-ui.js';

const ONION_MODES = [
  ['keys', 'Prev & next key'], ['1', '± 1 frame'], ['2', '± 2 frames'], ['3', '± 3 frames'], ['6', '± 6 frames'], ['12', '± 12 frames'],
];

export function buildToolbar(S, H) {
  const bShot = button('Shot camera', { ico: 'camera', cls: 'seg', title: 'Look through the staging camera: exactly the frame the pose guide, and so the drawing, is made from', onclick: () => H.setView('shot') });
  const bOrbit = button('Orbit', { ico: 'orbit', cls: 'seg', title: 'A free view: drag to turn around the scene, wheel to zoom, shift-drag to pan', onclick: () => H.setView('orbit') });
  const views = el('div', { class: 'rg-seg' }, bShot, bOrbit);

  const angles = [['3/4', '3/4 view', 'orbit34'], ['Front', 'From the front (the camera’s default side)', 'front'], ['Side', 'From the side, looking along the floor from screen right', 'side'], ['Top', 'Looking straight down', 'top']];
  const orbitBtns = angles.map(([l, t, k]) => button(l, { cls: 'seg', title: t, onclick: () => H.orbitPreset(k) }));
  const fit = button('Fit', { ico: 'fit', cls: 'seg', title: 'Frame the whole scene (double-click empty space does the same)', onclick: () => H.fitOrbit() });
  const cam = button('Camera', { ico: 'camera', cls: 'seg', title: 'Frame the staging camera and what it looks at, so you can see its field of view', onclick: () => H.frameCamera() });
  const orbitGroup = el('div', { class: 'rg-seg rg-orbit-only' }, orbitBtns, fit, cam);

  const onionBtn = button('Onion skin', { ico: 'onion', cls: 'toggle', title: 'Show faint ghosts of the poses before and after this frame, so you can judge the motion', onclick: () => H.setOnion({ on: !S.onion.on }) });
  const onionSel = el('select', { class: 'rg-mini', title: 'Which other poses to show as ghosts' }, ONION_MODES.map(([v, l]) => el('option', { value: v }, l)));
  onionSel.addEventListener('change', () => H.setOnion(onionSel.value === 'keys' ? { mode: 'keys' } : { mode: 'frames', n: +onionSel.value }));
  const onion = el('div', { class: 'rg-seg' }, onionBtn, onionSel);

  const joints = button('Joints', { ico: 'joints', cls: 'toggle', title: 'Show the clickable joint dots on the selected character', onclick: () => H.toggle('joints') });
  const paths = button('Paths', { ico: 'path', cls: 'toggle', title: 'Show the path the character walks, and where the staging camera travels', onclick: () => H.toggle('paths') });
  const legend = el('span', { class: 'rg-legend', title: 'Left and right are the character’s own sides, not the screen’s' },
    el('i', { class: 'l' }), 'left', el('i', { class: 'r' }), 'right');

  const guide = button('Pose guide', { ico: 'guide', title: 'Open the picture the drawing model receives for this frame, rendered by the studio', onclick: () => H.showGuide() });
  const insp = button('Inspector', { ico: 'panel', cls: 'toggle', title: 'Show or hide the side inspector', onclick: () => H.toggleInspector() });

  const root = el('div', { class: 'rg-toolbar' }, views, orbitGroup, onion, el('div', { class: 'rg-seg' }, joints, paths), legend, el('span', { class: 'rg-spacer' }), guide, insp);
  return {
    el: root,
    sync() {
      bShot.classList.toggle('on', S.view === 'shot'); bOrbit.classList.toggle('on', S.view === 'orbit');
      orbitGroup.hidden = S.view !== 'orbit';
      onionBtn.classList.toggle('on', S.onion.on);
      onionSel.value = S.onion.mode === 'keys' ? 'keys' : String(S.onion.n);
      onionSel.disabled = !S.onion.on;
      joints.classList.toggle('on', S.joints); paths.classList.toggle('on', S.paths);
      insp.classList.toggle('on', S.inspector);
    },
  };
}

