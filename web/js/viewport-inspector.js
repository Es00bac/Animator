// Inspector (side panel of the Rig & staging tab): character, pose presets, joint sliders, position.
// Sections build their DOM once and refresh values in place, so dragging a slider is never interrupted
// by playback or a redraw. `H` is the host interface provided by viewport.js.
import { el } from './ui.js';
import { evaluatePose, rigDef } from './rig3d.js';
import { EASE_LABEL, JOINT_GROUPS, JOINT_LABEL, PRESET_GROUPS, axisInfo, keyState, nice } from './viewport-data.js';
import { button, confirmBox, icon, numField, section, sliderField } from './viewport-ui.js';
import { blocksSection, cameraSection, camerasSection } from './viewport-stage.js';
import { motionSection } from './motion-panel.js';
import { carrySection } from './viewport-props.js';

function characterSection(H) {
  const pick = el('select', { class: 'rg-full', title: 'The character you are posing' });
  pick.addEventListener('change', () => H.ctx.select('castId', pick.value));
  const status = el('div', { class: 'rg-status' });
  const keyBtn = button('Key this frame', { ico: 'key', title: 'Turn this frame into a pose key (a pose you set on purpose), starting from the pose you see now', onclick: () => H.member && H.act.setPose(H.member.id, H.frame, {}) });
  const delBtn = button('Delete key here', { ico: 'trash', cls: 'danger', title: 'Remove this pose key; the frames around it are re-filled in between the neighbouring keys', onclick: async () => {
    const m = H.member, f = H.frame;
    if (!m) return;
    const last = m.keys.length <= 1;
    const ok = await confirmBox(H.ctx, 'Delete pose key?', `Remove ${m.name}’s pose key at frame ${f}?` + (last ? ' It is the last one, so the character returns to a plain default pose.' : ' The frames around it will be filled in between the neighbouring keys.'));
    if (ok) H.act.deletePoseKey(m.id, f);
  } });
  const expr = el('input', { type: 'text', class: 'rg-full', placeholder: 'smiling…' });
  expr.addEventListener('change', () => { if (H.member) H.act.setPose(H.member.id, H.frame, { expression: expr.value }); expr.blur(); });
  const ease = el('select', { class: 'rg-full' },
    Object.entries(EASE_LABEL).map(([v, l]) => el('option', { value: v }, l)));
  ease.addEventListener('change', () => {
    const ks = keyState(H.member, H.frame);
    if (ks.segStart) H.act.setPose(H.member.id, ks.segStart.f, { ease: ease.value });
  });
  const body = el('div', { class: 'rg-stack' }, pick, status,
    el('div', { class: 'rg-row' }, keyBtn, delBtn),
    el('div', { class: 'rg-grid2' },
      el('label', { class: 'rg-field', title: 'A note for whoever draws this frame: smiling, worried, mouth open…' }, el('span', {}, 'Expression'), expr),
      el('label', { class: 'rg-field', title: 'How the motion travels from this key to the next one' }, el('span', {}, 'Easing to next key'), ease)));
  let sig = '', shownStatus = '';
  function renderStatus(ks) {
    if (ks.key) status.replaceChildren(icon('key', 12), el('b', {}, ` Pose key at frame ${H.frame}`), el('span', { class: 'rg-muted' }, ' · set on purpose'));
    else {
      const where = ks.prev && ks.next ? `between keys at frames ${ks.prev.f} → ${ks.next.f}` : ks.prev ? `after the last key (frame ${ks.prev.f}); holds that pose` : ks.next ? `before the first key (frame ${ks.next.f}); holds that pose` : 'no keys yet';
      status.replaceChildren(el('span', { class: 'rg-hollow' }, '◇'), el('b', {}, ' In between'), el('span', { class: 'rg-muted' }, ` · filled in automatically, ${where}. Changing anything makes a key here.`));
    }
  }
  return {
    el: section('character', 'Character & key', body, { hint: 'Who you are posing, and whether this frame is a key', needs: 'cast' }),
    update() {
      const cast = H.shot?.cast || [];
      const s = JSON.stringify(cast.map((c) => [c.id, c.name]));
      if (s !== sig) { sig = s; pick.replaceChildren(...cast.map((c) => el('option', { value: c.id }, c.name))); }
      const m = H.member;
      body.classList.toggle('rg-off', !m);
      if (!m) {
        shownStatus = 'none';
        status.replaceChildren(el('span', { class: 'rg-muted' }, cast.length ? 'Pick a character.' : 'No characters in this shot yet. Cast one from the Library.'));
        return;
      }
      pick.value = m.id;
      const ks = keyState(m, H.frame);
      const statusKey = JSON.stringify([m.id, !!ks.key, ks.key ? H.frame : [ks.prev?.f, ks.next?.f]]);
      if (statusKey !== shownStatus) { shownStatus = statusKey; renderStatus(ks); }
      keyBtn.hidden = !!ks.key; delBtn.hidden = !ks.key;
      if (document.activeElement !== expr) expr.value = evaluatePose(m.keys, H.frame).expression || '';
      ease.value = ks.ease; ease.disabled = !ks.segStart;
    },
  };
}

function presetSection(H) {
  const rig = rigDef();
  const grouped = new Set(PRESET_GROUPS.flatMap(([, ks]) => ks));
  const groups = PRESET_GROUPS.map(([label, keys]) => [label, keys.filter((k) => k in rig.presets)]);
  const other = Object.keys(rig.presets).filter((k) => !grouped.has(k));
  if (other.length) groups.push(['Other', other]);
  const sel = el('select', { class: 'rg-full', 'aria-label': 'Pose preset' }, el('option', { value: '' }, 'Choose a ready-made pose…'),
    groups.filter(([, ks]) => ks.length).map(([label, ks]) => el('optgroup', { label }, ks.map((k) => el('option', { value: k }, nice(k))))));
  const note = el('div', { class: 'rg-sub' }, 'Pick a ready-made pose, then fine-tune the joints below.');
  const mirror = el('input', { type: 'checkbox' });
  const apply = button('Apply', { cls: 'primary', title: 'Replace the pose at this frame with the chosen preset (makes a key)', onclick: () => {
    if (!sel.value || !H.member) return;
    H.stopPlayback();
    H.act.applyPreset(H.member.id, H.frame, sel.value, mirror.checked);
  } });
  sel.addEventListener('change', () => { note.textContent = sel.value ? `${rig.presets[sel.value] || ''} — replaces every joint at frame ${H.frame}.` : 'Pick a ready-made pose, then fine-tune the joints below.'; apply.disabled = !sel.value; });
  apply.disabled = true;
  const body = el('div', { class: 'rg-stack' }, el('div', { class: 'rg-row' }, sel, apply), note,
    el('label', { class: 'rg-check', title: 'Swap the character’s left and right sides, e.g. wave with the other hand' }, mirror, el('span', {}, 'Mirror left ⇄ right')));
  return {
    el: section('presets', 'Pose presets', body, { hint: 'Ready-made poses to start from', needs: 'cast' }),
    update() { body.classList.toggle('rg-off', !H.member); apply.title = `Replace the pose at frame ${H.frame} with the chosen preset (makes a key)`; },
  };
}

function jointSection(H) {
  const rig = rigDef();
  const sel = el('select', { class: 'rg-full', title: 'Joints can also be picked by clicking the dots on the mannequin' },
    el('option', { value: '' }, 'Choose a joint…'),
    JOINT_GROUPS.map(([label, names]) => el('optgroup', { label }, names.filter((n) => rig.posable.includes(n)).map((n) => el('option', { value: n }, JOINT_LABEL[n])))));
  sel.addEventListener('change', () => H.selectJoint(sel.value || null));
  const title = el('div', { class: 'rg-joint-title' });
  const note = el('div', { class: 'rg-sub' });
  const triple = () => sliders.map((s) => +s.range.value);
  const jointPatch = () => ({ joints: { [H.joint]: triple() } });
  const sliders = ['x', 'y', 'z'].map((k, i) => sliderField({
    label: k.toUpperCase(), min: -180, max: 180, step: 1, unit: '°',
    onInput: () => { if (H.member && H.joint) { H.stopPlayback(); H.preview(H.member.id, jointPatch()); } },
    onChange: () => { if (H.member && H.joint) { const p = jointPatch(); H.act.setPose(H.member.id, H.frame, p); H.endPreview(); } },
    sub: ' ',
  }));
  const reset = button('Reset this joint to 0°', { ico: 'reset', title: 'Straighten this joint (x, y and z back to 0)', onclick: () => {
    if (H.member && H.joint) { H.stopPlayback(); H.act.setPose(H.member.id, H.frame, { joints: { [H.joint]: [0, 0, 0] } }); }
  } });
  const hint = el('div', { class: 'rg-sub' }, 'Click a dot on the mannequin, or choose a joint above. Left and right are the character’s own (blue = left, red = right).');
  const fields = el('div', { class: 'rg-stack' }, title, note, ...sliders.map((s) => s.el), reset);
  const body = el('div', { class: 'rg-stack' }, sel, hint, fields);
  let shown = null;
  return {
    el: section('joint', 'Joint rotation', body, { hint: 'Rotate one joint; everything below it follows', needs: 'cast' }),
    update() {
      const m = H.member, j = H.joint;
      body.classList.toggle('rg-off', !m);
      sel.value = j || '';
      fields.hidden = !j || !m; hint.hidden = !!j;
      if (!j || !m) return;
      if (shown !== j) {
        shown = j;
        // The sliders span the joint's human range (no broken necks or backward knees) unless limits are off.
        const part = j.replace(/^[lr]_/, ''), lim = m.body?.limits !== false && rig.limits?.[part];
        sliders.forEach((sl, i) => { sl.range.min = lim ? lim[i][0] : -180; sl.range.max = lim ? lim[i][1] : 180; });
        const info = axisInfo(j);
        title.textContent = JOINT_LABEL[j] || j;
        note.textContent = info.note;
        note.hidden = !info.note;
        info.axes.forEach((a, i) => {
          const lab = sliders[i].el.querySelector('label');
          lab.firstChild.textContent = `${a.k.toUpperCase()} · ${a.name}`;
          lab.title = `${a.term}: + ${a.plus}; − ${a.minus}`;
          sliders[i].setSub(`+ ${a.plus} · − ${a.minus}`);
        });
      }
      const v = evaluatePose(m.keys, H.frame).joints[j] || [0, 0, 0];
      sliders.forEach((s, i) => s.set(Math.round(v[i] * 10) / 10));
    },
  };
}

function positionSection(H) {
  const field = (label, k, title) => numField(label, { step: 0.05, title, onChange: (v) => commit({ axis: k, v }) });
  const fx = field('X', 0, 'Left (−) and right (+) on the floor, in meters'), fz = field('Z', 2, 'Away from the camera (−) or toward it (+), in meters');
  const fy = field('Height', 1, 'Lift off the floor, in meters (for jumps)');
  const yaw = sliderField({ label: 'Facing', min: -180, max: 180, step: 1, unit: '°',
    onInput: (v) => { if (H.member) { H.stopPlayback(); H.preview(H.member.id, { root: { pos: rootNow().pos, yaw: v } }); } },
    onChange: (v) => commit({ yaw: v }), title: '0 faces the camera · 90 faces screen right · −90 faces screen left · 180 faces away',
    sub: '0° faces the camera · 90° screen right · −90° screen left · 180° away' });
  const rootNow = () => evaluatePose(H.member.keys, H.frame).root;
  function commit(c) {
    if (!H.member) return;
    H.stopPlayback();
    const r = rootNow();
    const pos = [...r.pos];
    if (c.axis !== undefined) pos[c.axis] = c.v;
    H.act.setPose(H.member.id, H.frame, { root: { pos, yaw: c.yaw ?? r.yaw } });
    H.endPreview();
  }
  const quick = [['Toward camera', 0], ['Screen right', 90], ['Screen left', -90], ['Away', 180]].map(([l, v]) => button(l, { cls: 'small', onclick: () => commit({ yaw: v }) }));
  const body = el('div', { class: 'rg-stack' }, el('div', { class: 'rg-grid3' }, fx.el, fy.el, fz.el), yaw.el, el('div', { class: 'rg-row wrap' }, quick),
    el('div', { class: 'rg-sub' }, 'You can also drag the ring under the character’s feet in the viewport.'));
  return {
    el: section('position', 'Position & facing', body, { hint: 'Where the character stands and which way it faces', needs: 'cast' }),
    update() {
      body.classList.toggle('rg-off', !H.member);
      if (!H.member) return;
      const r = evaluatePose(H.member.keys, H.frame).root;
      fx.set(r.pos[0]); fy.set(r.pos[1]); fz.set(r.pos[2]); yaw.set(Math.round(r.yaw * 10) / 10);
    },
  };
}

export function mountInspector(root, H) {
  const motion = motionSection(H);
  const sections = [motion, characterSection(H), presetSection(H), jointSection(H), positionSection(H), carrySection(H), camerasSection(H), cameraSection(H), blocksSection(H)];
  const title = el('b', {}), line1 = el('p', {}), line2 = el('p', {});
  const none = el('div', { class: 'rg-nocast' }, title, line1, line2);
  let mode = '';
  const setMode = (m) => {
    if (m === mode) return;
    mode = m;
    if (m === 'noshot') {
      title.textContent = 'No shot open';
      line1.textContent = 'Create a project and a shot from the top bar. Then you can stage characters, the camera and layout blocks here.';
      line2.textContent = '';
    } else {
      title.textContent = 'No character to pose yet';
      line1.textContent = 'Cast a character from the Library (or ask the director to). Then you can pose it here: pick a preset, rotate joints, move it around the set.';
      line2.textContent = 'The camera and layout blocks below work without a character.';
    }
  };
  root.replaceChildren(none, ...sections.map((s) => s.el));
  return { update() {
    const noShot = !H.shot, noCast = !noShot && !H.shot.cast.length;
    root.classList.toggle('rg-empty', noShot || noCast);
    root.classList.toggle('rg-noshot', noShot);
    setMode(noShot ? 'noshot' : 'nocast');
    if (!noShot) for (const s of sections) s.update();
  }, openMotion: () => motion.open() };
}

