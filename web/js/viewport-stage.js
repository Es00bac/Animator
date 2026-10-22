// Inspector sections for staging: the 3D staging camera and the layout blocks.
import { el } from './ui.js';
import { rigDef } from './rig3d.js';
import { FRAMINGS, SHAPE_DEFAULT, SHAPE_LABEL, framing } from './viewport-data.js';
import { button, confirmBox, fmt, numField, section, sliderField } from './viewport-ui.js';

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
  const setFromOrbit = button('Set camera key from this orbit view', { cls: 'primary', ico: 'camera',
    title: 'Make the staging camera look exactly as the Orbit view does now, at this frame (keeps the current lens)',
    onclick: () => {
      if (H.view !== 'orbit') { H.setView('orbit'); H.ctx.toast('Find the angle you want in the Orbit view, then press this button again.', 'info', 5000); return; }
      const cam = H.orbitCam();
      H.act.setCamera(H.frame, { pos: cam.pos.map((c) => +c.toFixed(3)), target: cam.target.map((c) => +c.toFixed(3)) });
      H.ctx.toast(`Camera key set at frame ${H.frame}`, 'ok');
    } });
  const frameBtns = Object.keys(FRAMINGS).map((kind) => button(FRAMINGS[kind].label, { cls: 'small', title: `${FRAMINGS[kind].hint} — keys the camera at this frame, on the selected character`, onclick: () => {
    if (!H.member) return;
    const fr = framing(rigDef(), H.shot, H.member, H.frame, kind);
    H.act.setCamera(H.frame, { pos: fr.pos, target: fr.target, fov: fr.fov });
    H.setView('shot');
  } }));
  const del = button('Delete camera key here', { ico: 'trash', cls: 'danger', onclick: async () => {
    const f = H.frame;
    if (await confirmBox(H.ctx, 'Delete camera key?', `Remove the staging camera key at frame ${f}? The camera will move smoothly between its other keys instead.`)) H.act.deleteCameraKey(f);
  } });
  const body = el('div', { class: 'rg-stack' }, status, readout, fov.el, roll.el, followRow,
    setFromOrbit,
    el('div', { class: 'rg-field' }, el('span', {}, 'Quick framing of the selected character'), el('div', { class: 'rg-row' }, frameBtns)),
    del);
  return {
    el: section('camera', 'Staging camera', body, { hint: 'The 3D camera the pose guides (and so the drawings) are drawn from' }),
    update() {
      const s = H.shot;
      if (!s) return;
      const keys = s.camera3d?.keys || [];
      const key = keys.find((k) => k.f === H.frame);
      const prev = [...keys].reverse().find((k) => k.f < H.frame), next = keys.find((k) => k.f > H.frame);
      const sk = JSON.stringify([!!key, keys.length, prev?.f, next?.f, key ? H.frame : null]);
      if (sk !== shown) {
        shown = sk;
        status.replaceChildren(el('b', {}, key ? `◆ Camera key at frame ${H.frame}` : '◇ In between camera keys'),
          el('span', { class: 'rg-muted' }, key ? ` · ${keys.length} key${keys.length === 1 ? '' : 's'} in this shot` : prev && next ? ` · frames ${prev.f} → ${next.f}` : ' · holds its nearest key'));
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

  const num = (key, label, idx, step = 0.1) => {
    const f = numField(label, { step, onChange: (v) => {
      const o = sel(); if (!o) return;
      const arr = [...o[key]]; arr[idx] = v;
      H.act.patchObject(o.id, { [key]: arr });
    } });
    fields[`${key}${idx}`] = f;
    return f.el;
  };
  const name = el('input', { type: 'text', class: 'rg-full' });
  name.addEventListener('change', () => { const o = sel(); if (o && name.value.trim()) H.act.patchObject(o.id, { name: name.value.trim() }); name.blur(); });
  const rot = numField('Turn °', { step: 5, digits: 1, title: 'Rotate around the vertical axis, in degrees', onChange: (v) => { const o = sel(); if (o) H.act.patchObject(o.id, { rot_y: v }); } });
  const color = el('input', { type: 'color', class: 'rg-color', title: 'Block color (only for your own reference)' });
  color.addEventListener('change', () => { const o = sel(); if (o) H.act.patchObject(o.id, { color: color.value }); });
  const del = button('Delete block', { ico: 'trash', cls: 'danger', onclick: async () => {
    const o = sel();
    if (o && await confirmBox(H.ctx, 'Delete layout block?', `Remove “${o.name}” from the set?`)) { H.selectObject(null); H.act.deleteObject(o.id); }
  } });
  form.append(
    el('label', { class: 'rg-field' }, el('span', {}, 'Name'), name),
    el('div', { class: 'rg-field' }, el('span', {}, 'Position (base center, meters)'), el('div', { class: 'rg-grid3' }, num('pos', 'X', 0), num('pos', 'Y', 1), num('pos', 'Z', 2))),
    el('div', { class: 'rg-field' }, el('span', {}, 'Size (width, height, depth)'), el('div', { class: 'rg-grid3' }, num('size', 'W', 0), num('size', 'H', 1), num('size', 'D', 2))),
    el('div', { class: 'rg-row' }, rot.el, el('label', { class: 'rg-nf' }, el('span', {}, 'Color'), color), del));

  const body = el('div', { class: 'rg-stack' }, addRow, list, form);
  return {
    el: section('blocks', 'Layout blocks', body, { open: false, hint: 'Simple boxes, cylinders and spheres that block out the set. They appear in the pose guide.' }),
    update() {
      const objs = H.shot?.objects || [];
      const s = JSON.stringify([objs.map((o) => [o.id, o.name, o.shape, o.color]), H.object]);
      if (s !== sig) {
        sig = s;
        list.replaceChildren(...(objs.length ? objs.map((o) => el('button', { type: 'button', class: `rg-block${o.id === H.object ? ' on' : ''}`, onclick: () => H.selectObject(o.id === H.object ? null : o.id) },
          el('i', { style: { background: o.color || '#9aa0a6' } }), el('span', {}, o.name), el('em', {}, SHAPE_LABEL[o.shape] || o.shape))) : [el('div', { class: 'rg-sub' }, 'No blocks yet. Add one to mark a table, wall or doorway.')]));
      }
      const o = sel();
      form.hidden = !o;
      if (!o) return;
      if (formFor !== o.id) { formFor = o.id; if (document.activeElement !== name) name.value = o.name; }
      if (document.activeElement !== name) name.value = o.name;
      for (const key of ['pos', 'size']) [0, 1, 2].forEach((i) => fields[`${key}${i}`].set(o[key][i]));
      rot.set(o.rot_y || 0);
      if (color.value !== (o.color || '#9aa0a6')) color.value = /^#[0-9a-f]{6}$/i.test(o.color) ? o.color : '#9aa0a6';
    },
  };
}

