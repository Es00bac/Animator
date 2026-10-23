// Inspector sections for staging: the cameras of a scene, the 3D staging camera and the layout blocks.
import { el } from './ui.js';
import { rigDef } from './rig3d.js';
import { FRAMINGS, SHAPE_DEFAULT, SHAPE_LABEL, framing } from './viewport-data.js';
import { button, confirmBox, fmt, numField, section, sliderField } from './viewport-ui.js';
import * as SC from './scene-cams.js';
import { blockNow, movementBox } from './viewport-props.js';
import { holdAt, holderName, isAnimated, limbWords } from './props.js';

// The scene's cameras as a list: which one is live at the playhead (by the cut list), which one is picked, and the way into scenes for
// a shot that is not in one yet. Click a camera to work on it (Look through, Set camera from view and the timeline's camera row follow).
export function camerasSection(H) {
  const note = el('div', { class: 'rg-sub' });
  const list = el('div', { class: 'rg-cams' });
  const make = button('Make this a scene…', { ico: 'camera', cls: 'primary', title: 'Turn this shot into a scene so that several cameras can film its action. Nothing is redrawn or lost: this shot becomes the first cut of the scene.', onclick: () => H.ctx.sceneOps.makeScene() });
  const add = button('Camera from this view', { ico: 'plus', title: 'Add a camera at the angle you are looking from now (in Look through, where that camera is)', onclick: () => H.addCamera() });
  const body = el('div', { class: 'rg-stack' }, note, list, el('div', { class: 'rg-row wrap' }, make, add));
  let sig = '';
  const d = section('cameras', 'Cameras', body, { hint: 'The cameras that film this shot’s action, and which one is live' });
  const count = el('span', { class: 'rg-sec-count' });
  d.querySelector('summary').append(count);
  return {
    el: d,
    update() {
      const cams = H.cameras(), scene = H.scene, n = cams.length;
      make.hidden = !!scene || !!H.shot?.scene;   // (a shot in a scene whose document is still loading is not offered to be made one)
      count.textContent = scene ? String(n) : '';
      note.textContent = scene
        ? 'Every camera films the same action. The one marked live is on at the playhead, by the Cuts row of the timeline. Click a camera to work on it; click it again, or double-click it here, to look through it.'
        : 'This shot has one camera. In a scene, several cameras film the same action from different directions and you cut between them: the action is staged once, each shot is a stretch of it through one camera.';
      const s = JSON.stringify(cams.map((c) => [c.id, c.name, c.live, c.selected, c.own, c.keys.length]));   // (the list is rebuilt only when this changes, not at every frame)
      if (s === sig) return;
      sig = s;
      list.replaceChildren(...cams.map((c) => el('div', { class: `rg-cam${c.selected ? ' on' : ''}`, role: 'button', tabindex: '0', title: `${c.name}: click to work on it, double-click to look through it`,
        onclick: () => H.pickCamera(c.id), ondblclick: () => H.lookThrough(c.id), onkeydown: (e) => { if (e.key === 'Enter') { e.preventDefault(); H.pickCamera(c.id); } } },
      el('i', { style: { background: `var(--cam-${c.index % 8})` } }),
      el('span', { class: 'rg-cam-name' }, c.name),
      c.live ? el('b', { class: 'rg-cam-live', title: 'On at the playhead, by the cut list' }, 'live') : null,
      c.own ? el('em', { title: 'The camera this shot’s drawings are made from' }, 'this shot') : null,
      el('em', {}, `${c.keys.length} key${c.keys.length === 1 ? '' : 's'}`),
      el('button', { type: 'button', class: 'rg-cam-x', title: 'Rename this camera', 'aria-label': `Rename ${c.name}`, onclick: (e) => { e.stopPropagation(); H.ctx.sceneOps.renameCamera(c.id); } }, 'Rename'))));
    },
  };
}

export function cameraSection(H) {
  const status = el('div', { class: 'rg-status' });
  const readout = el('div', { class: 'rg-readout' });
  let shown = '';
  const fov = sliderField({ label: 'Lens (field of view)', min: 10, max: 90, step: 1, unit: '°',
    title: 'A small angle is zoomed in (telephoto); a large angle shows more of the scene (wide)',
    onInput: (v) => { H.stopPlayback(); H.previewCamera({ fov: v }); },
    onChange: (v) => { H.act.setCamera(H.frame, { fov: v }); H.endPreview(); } });
  const roll = sliderField({ label: 'Dutch angle (roll)', min: -45, max: 45, step: 1, unit: '°',
    title: 'Tilt the picture: positive turns it clockwise. Swing it during action for energy',
    onInput: (v) => { H.stopPlayback(); H.previewCamera({ roll: v }); },
    onChange: (v) => { H.act.setCamera(H.frame, { roll: v }); H.endPreview(); } });
  // Track (aim at the character's chest every frame) and Chase (ride along at the current distance).
  const keyAt = () => (H.shot?.camera3d?.keys || []).find((k) => k.f === H.frame);
  const track = el('input', { type: 'checkbox', onchange: (e) => {
    if (!H.member && e.target.checked) { e.target.checked = false; return H.ctx.toast('Select a character first', 'warn'); }
    H.act.setCamera(H.frame, { look_at: e.target.checked ? { cast_id: H.member.id, joint: 'chest' } : false });
  } });
  const chase = el('input', { type: 'checkbox', onchange: (e) => {
    if (!H.member && e.target.checked) { e.target.checked = false; return H.ctx.toast('Select a character first', 'warn'); }
    if (!e.target.checked) return H.act.setCamera(H.frame, { follow: false });
    const cam = H.effectiveCamera();
    const pelvis = H.jointWorld(H.member, 'pelvis');
    const offset = cam.pos.map((c, i) => +(c - pelvis[i]).toFixed(3));
    H.act.setCamera(H.frame, { follow: { cast_id: H.member.id, joint: 'pelvis', offset } });
  } });
  const followRow = el('div', { class: 'rg-row' },
    el('label', { class: 'rg-check', title: 'From this key on, the camera keeps aiming at the selected character' }, track, el('span', {}, 'Track the character')),
    el('label', { class: 'rg-check', title: 'From this key on, the camera rides along with the selected character at its current distance (a chase camera)' }, chase, el('span', {}, 'Chase the character')));
  const setFromView = button('Set camera from view', { cls: 'primary', ico: 'setcam',
    title: 'Make the staging camera look exactly as the editor view (Orbit or Fly) does now, as a key at this frame. Keeps the current lens; if you are looking through the camera it takes you to the editor view first',
    onclick: () => H.setCameraFromView() });
  const frameBtns = Object.keys(FRAMINGS).map((kind) => button(FRAMINGS[kind].label, { cls: 'small', title: `${FRAMINGS[kind].hint} — keys the camera at this frame, on the selected character`, onclick: () => {
    if (!H.member) return;
    const fr = framing(rigDef(), H.shot, H.member, H.frame, kind);
    H.act.setCamera(H.frame, { pos: fr.pos, target: fr.target, fov: fr.fov });
    H.setView('shot');
  } }));
  const del = button('Delete camera key here', { ico: 'trash', cls: 'danger', onclick: async () => {
    const f = H.frame;
    const scene = H.scene, cam = scene ? SC.cameraOf(scene, H.ctx.activeCameraId()) : null;
    if (await confirmBox(H.ctx, 'Delete camera key?', `Remove ${cam ? `${cam.name}’s` : 'the staging camera'} key at ${cam ? `scene frame ${f + SC.sceneStart(H.shot)}` : `frame ${f}`}? The camera will move smoothly between its other keys instead.`)) H.act.deleteCameraKey(f);
  } });
  const body = el('div', { class: 'rg-stack' }, status, readout, fov.el, roll.el, followRow,
    setFromView,
    el('div', { class: 'rg-field' }, el('span', {}, 'Quick framing of the selected character'), el('div', { class: 'rg-row' }, frameBtns)),
    del);
  const sec = section('camera', 'Staging camera', body, { hint: 'The 3D camera the pose guides (and so the drawings) are drawn from' });
  const titleEl = sec.querySelector('.rg-sec-title');
  return {
    el: sec,
    update() {
      const s = H.shot;
      if (!s) return;
      // In a scene this section works on the picked camera (the shot's own until another is picked); its keys are shown by scene frame.
      const scene = H.scene, named = scene ? SC.cameraOf(scene, H.ctx.activeCameraId()) : null, start = scene ? SC.sceneStart(s) : 0;
      const title = named ? `Camera: ${named.name}` : 'Staging camera';
      if (titleEl.textContent !== title) titleEl.textContent = title;
      const keys = s.camera3d?.keys || [];
      const key = keys.find((k) => k.f === H.frame);
      const prev = [...keys].reverse().find((k) => k.f < H.frame), next = keys.find((k) => k.f > H.frame);
      const sk = JSON.stringify([!!key, keys.length, prev?.f, next?.f, key ? H.frame : null, named?.name, start]);
      if (sk !== shown) {
        shown = sk;
        const at = (f) => (named ? `scene frame ${f + start}` : `frame ${f}`);
        status.replaceChildren(el('b', {}, key ? `◆ ${named ? `${named.name} key` : 'Camera key'} at ${at(H.frame)}` : `◇ In between ${named ? `${named.name}’s ` : 'camera '}keys`),
          el('span', { class: 'rg-muted' }, key ? ` · ${keys.length} key${keys.length === 1 ? '' : 's'} in this ${named ? 'scene' : 'shot'}` : prev && next ? ` · ${named ? 'scene ' : ''}frames ${prev.f + start} → ${next.f + start}` : ' · holds its nearest key'));
      }
      const cam = H.effectiveCamera();
      const p = (v) => v.map((c) => fmt(c, 2)).join(', ');
      const text = `At ${p(cam.pos)}  ·  looking at ${p(cam.target)}`;
      if (readout.textContent !== text) readout.textContent = text;
      fov.set(cam.fov);
      roll.set(cam.roll || 0);
      const k = keyAt();
      track.checked = !!k?.look_at; chase.checked = !!k?.follow;
      track.disabled = chase.disabled = !k;
      followRow.title = k ? '' : 'Key the camera at this frame first (any change above makes a key)';
      del.hidden = !key; del.disabled = keys.length <= 1;
      frameBtns.forEach((b) => { b.disabled = !H.member; });
    },
  };
}

export function blocksSection(H) {
  const list = el('div', { class: 'rg-blocks' });
  const form = el('div', { class: 'rg-block-form' });
  let sig = '', formFor = null;
  const fields = {};
  const sel = () => (H.shot?.objects || []).find((o) => o.id === H.object);

  const add = async (shape) => {
    const s = H.shot;
    const m = H.member;
    const at = m ? m.keys.length ? [m.keys[0].root.pos[0] + 1, 0, m.keys[0].root.pos[2]] : [1, 0, 0] : [0, 0, 0];
    const n = s.objects.filter((o) => o.shape === shape).length + 1;
    const obj = await H.act.addObject({ name: `${SHAPE_LABEL[shape]} ${n}`, shape, pos: at.map((c) => +c.toFixed(2)), size: SHAPE_DEFAULT[shape], rot_y: 0, color: '#9aa0a6' });
    if (obj) H.selectObject(obj.id);
  };
  const addRow = el('div', { class: 'rg-row' }, ['box', 'cylinder', 'sphere'].map((shape) => button(SHAPE_LABEL[shape], { ico: 'plus', cls: 'small', title: `Add a ${shape} to block out the set`, onclick: () => add(shape) })));

  // A block that moves is placed by a key at this frame (what a position or a turn means for it); one that stands still, by its own fields.
  const num = (key, label, idx, step = 0.1) => {
    const f = numField(label, { step, onChange: (v) => {
      const o = sel(); if (!o) return;
      if (key === 'pos' && isAnimated(o)) {
        const arr = [...blockNow(H, o).pos]; arr[idx] = v;
        H.stopPlayback(); H.act.keyObject(o.id, H.frame, { pos: arr });
        return;
      }
      const arr = [...o[key]]; arr[idx] = v;
      H.act.patchObject(o.id, { [key]: arr });
    } });
    fields[`${key}${idx}`] = f;
    return f.el;
  };
  const name = el('input', { type: 'text', class: 'rg-full' });
  name.addEventListener('change', () => { const o = sel(); if (o && name.value.trim()) H.act.patchObject(o.id, { name: name.value.trim() }); name.blur(); });
  const rot = numField('Turn °', { step: 5, digits: 1, title: 'Rotate around the vertical axis, in degrees', onChange: (v) => {
    const o = sel(); if (!o) return;
    if (isAnimated(o)) { H.stopPlayback(); H.act.keyObject(o.id, H.frame, { rot_y: v }); } else H.act.patchObject(o.id, { rot_y: v });
  } });
  const move = movementBox(H);
  const held = el('div', { class: 'rg-sub' });
  const color = el('input', { type: 'color', class: 'rg-color', title: 'Block color (only for your own reference)' });
  color.addEventListener('change', () => { const o = sel(); if (o) H.act.patchObject(o.id, { color: color.value }); });
  const del = button('Delete block', { ico: 'trash', cls: 'danger', onclick: async () => {
    const o = sel();
    if (o && await confirmBox(H.ctx, 'Delete layout block?', `Remove “${o.name}” from the set?`)) { H.selectObject(null); H.act.deleteObject(o.id); }
  } });
  form.append(
    el('label', { class: 'rg-field' }, el('span', {}, 'Name'), name),
    el('div', { class: 'rg-field' }, el('span', {}, 'Position (base center, meters)'), el('div', { class: 'rg-grid3' }, num('pos', 'X', 0), num('pos', 'Y', 1), num('pos', 'Z', 2)), held),
    el('div', { class: 'rg-field' }, el('span', {}, 'Size (width, height, depth)'), el('div', { class: 'rg-grid3' }, num('size', 'W', 0), num('size', 'H', 1), num('size', 'D', 2))),
    el('div', { class: 'rg-row' }, rot.el, el('label', { class: 'rg-nf' }, el('span', {}, 'Color'), color), del),
    move.el);

  const body = el('div', { class: 'rg-stack' }, addRow, list, form);
  const sec = section('blocks', 'Layout blocks', body, { open: false, hint: 'Simple boxes, cylinders and spheres that block out the set. They appear in the pose guide.' });
  return {
    el: sec,
    update() {
      const objs = H.shot?.objects || [];
      const s = JSON.stringify([objs.map((o) => [o.id, o.name, o.shape, o.color, isAnimated(o)]), H.object]);
      if (s !== sig) {
        sig = s;
        list.replaceChildren(...(objs.length ? objs.map((o) => el('button', { type: 'button', class: `rg-block${o.id === H.object ? ' on' : ''}`, onclick: () => H.selectObject(o.id === H.object ? null : o.id) },
          el('i', { style: { background: o.color || '#9aa0a6' } }), el('span', {}, o.name), el('em', {}, isAnimated(o) ? `${SHAPE_LABEL[o.shape] || o.shape} · moves` : SHAPE_LABEL[o.shape] || o.shape))) : [el('div', { class: 'rg-sub' }, 'No blocks yet. Add one to mark a table, wall or doorway.')]));
      }
      const o = sel();
      form.hidden = !o;
      if (!o) return;
      if (formFor !== o.id) { formFor = o.id; sec.open = true; if (document.activeElement !== name) name.value = o.name; }   // (a block picked on the picture or the timeline opens its form)
      if (document.activeElement !== name) name.value = o.name;
      // Where a block that moves is at the playhead (a block in a hand goes where the hand goes: its place is not typed).
      const now = blockNow(H, o), hold = holdAt(o, H.frame);
      for (const key of ['pos', 'size']) [0, 1, 2].forEach((i) => { fields[`${key}${i}`].set((key === 'pos' ? now : o)[key][i]); if (key === 'pos') fields[`${key}${i}`].input.disabled = !!hold; });
      held.hidden = !hold;
      held.textContent = hold ? `In ${holderName(H.shot, hold.cast_id)}’s ${limbWords(hold.joint)} at this frame, so it goes where the hand goes. Let go of it to place it.` : '';
      rot.set(now.rot_y || 0);
      rot.input.disabled = !!hold;
      move.update(o);
      if (color.value !== (o.color || '#9aa0a6')) color.value = /^#[0-9a-f]{6}$/i.test(o.color) ? o.color : '#9aa0a6';
    },
  };
}

