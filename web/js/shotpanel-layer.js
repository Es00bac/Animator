// Inspector for the selected layer: look, keyframed motion, effects, drawing cycle, image and shapes.
import { el } from './ui.js';
import { track } from './rig3d.js';
import { numInput, selectInput, textInput, row, note, btn, fmt, EASE_OPTIONS, pngBlob, section } from './shotpanel-ui.js';
import { shapesEditor } from './shotpanel-shapes.js';
import { PART_HINT, PART_NAME, SPLIT_HINT, isFace, partsOf } from './faces.js';

const KIND_NAME = { background: 'Background', cel: 'Character drawings', vector: 'Vector effects', image: 'Still image', guide: 'Guide' };
const DEFAULTS = { x: 0, y: 0, scale_x: 1, scale_y: 1, rotation: 0, skew_x: 0, skew_y: 0, opacity: 1 };
const GROUPS = [
  ['Position', [
    { prop: 'x', label: 'Position X', hint: 'Slide left or right, in pixels from the frame center', step: 1 },
    { prop: 'y', label: 'Position Y', hint: 'Slide up or down, in pixels from the frame center (positive = down)', step: 1 }]],
  ['Size', [
    { prop: 'scale_x', label: 'Scale X', hint: 'Width multiplier — 1 is original size', step: 0.01 },
    { prop: 'scale_y', label: 'Scale Y', hint: 'Height multiplier — 1 is original size (squash and stretch)', step: 0.01 }]],
  ['Turn and lean', [
    { prop: 'rotation', label: 'Rotation', hint: 'Turn in degrees — positive is clockwise', step: 0.5 },
    { prop: 'skew_x', label: 'Skew X', hint: 'Slant sideways in degrees — a lean or a smear', step: 0.5 },
    { prop: 'skew_y', label: 'Skew Y', hint: 'Slant up or down in degrees', step: 0.5 }]],
  ['Fade', [
    { prop: 'opacity', label: 'Fade', hint: 'Animated see-through level, 0 to 1. Multiplies the layer Opacity above.', step: 0.05 }]],
];
const BLENDS = [['normal', 'Normal'], ['multiply', 'Multiply — darkens (shadows)'], ['screen', 'Screen — lightens (glows)'], ['add', 'Add — bright light (fire, sparks)']];
const FITS = [['cover', 'Cover — fill the frame'], ['contain', 'Contain — fit inside'], ['none', 'Actual size — image pixels']];
const CADENCE = [[1, 'Ones — a new drawing every frame'], [2, 'Twos — a new drawing every 2 frames'], [3, 'Threes — a new drawing every 3 frames']];

// Slider and number box that stay in step; `onCommit` fires when the change is finished.
function sliderNum({ key, value, min, max, step, onCommit, title }) {
  const range = el('input', { type: 'range', min, max, step, value, 'aria-label': title, title, dataset: { k: `${key}-r` } });
  const num = numInput({ key, value, step, min: 0, onCommit: (v) => { range.value = v; onCommit(v); }, title, cls: 'sp-num-s' });
  range.addEventListener('input', () => { num.value = fmt(+range.value); });
  range.addEventListener('change', () => onCommit(+range.value));
  return [range, num];
}

function motion(kit, layer) {
  const ctx = kit.ctx, shotId = kit.shot().id, tf = layer.transform || {};
  const keyUrl = `/api/shots/${shotId}/layers/${layer.id}/keys`;
  const setKey = (prop, f, v, ease) => kit.api.put(keyUrl, { prop, f, v, ease: ease || kit.ease });
  const out = [
    row('Motion feel', 'How a change eases in and out between keys. Applies to the keys you add next.',
      selectInput({ key: 'ease', value: kit.ease, options: EASE_OPTIONS, onCommit: (v) => { kit.ease = v; } })),
    note('Keys land on the playhead frame. Editing a value on an already-animated property keys it right there.'),
  ];
  for (const [title, props] of GROUPS) {
    out.push(el('div', { class: 'sp-subhead' }, title));
    for (const p of props) {
      const keys = (tf.keys && tf.keys[p.prop]) || [];
      const baseVal = (tf.base && tf.base[p.prop]) ?? DEFAULTS[p.prop];
      const valueAt = (f) => track(keys, f, baseVal);
      const keyAt = (f) => keys.find((k) => k.f === f);
      const input = numInput({
        key: `prop-${p.prop}`, value: valueAt(kit.frame()), step: p.step, title: p.hint,
        onCommit: (v) => {
          if (keys.length) kit.run(() => setKey(p.prop, kit.frame(), v, keyAt(kit.frame())?.ease));
          else kit.patchLayer(layer, { transform: { base: { [p.prop]: v } } });
        },
      });
      const kbtn = el('button', {
        type: 'button', class: 'sp-key',
        onclick: () => {
          const v = parseFloat(input.value), f = kit.frame();
          if (!Number.isFinite(v)) return;
          kit.run(async () => {
            if (!keys.length && f > 0) await setKey(p.prop, 0, baseVal);
            await setKey(p.prop, f, v);
          }, !keys.length && f > 0 ? `Keyed ${p.label}: frame 0 holds the starting value` : null);
        },
      });
      const chips = keys.map((k) => {
        const go = el('button', { type: 'button', class: 'sp-chip-go', title: `Go to frame ${k.f} (${k.ease || 'ease_in_out'})`, onclick: () => ctx.setFrame(k.f) }, `f${k.f}: ${fmt(k.v)}`);
        const del = el('button', {
          type: 'button', class: 'sp-chip-x', title: `Delete the ${p.label} key at frame ${k.f}`, 'aria-label': `Delete key at frame ${k.f}`,
          onclick: () => kit.run(() => kit.api.del(`${keyUrl}/${p.prop}/${k.f}`)),
        }, '×');
        return el('span', { class: 'sp-chip', dataset: { f: k.f } }, go, del);
      });
      const paint = () => {
        const f = kit.frame(), k = keyAt(f);
        kbtn.classList.toggle('on', !!k);
        kbtn.textContent = k ? `◆ Keyed at frame ${f}` : `◆ Key at frame ${f}`;
        kbtn.title = k ? `There is a key on frame ${f}; click to update it with the value shown` : `Set a key for ${p.label} at frame ${f}`;
        if (!input.dataset.dirty) { const s = fmt(valueAt(f)); if (input.value !== s) input.value = s; } // a field being typed in is left alone
        chips.forEach((c) => c.classList.toggle('now', +c.dataset.f === f));
      };
      kit.live(paint);
      paint();
      out.push(el('div', { class: 'sp-prop' },
        el('div', { class: 'sp-prow' }, el('label', { class: 'sp-pl', title: p.hint }, p.label), input, kbtn),
        keys.length ? el('div', { class: 'sp-chips' }, chips) : null));
    }
  }
  return out;
}

// A holdout layer (layer.matte) shows another layer's picture only where some layout blocks are; set by the director, read-only here.
function holdoutNote(shot, matte) {
  const from = (shot.layers || []).find((l) => l.id === matte.layer_id);
  const ids = Array.isArray(matte.objects) ? matte.objects : [];
  const names = ids.map((id) => (shot.objects || []).find((o) => o.id === id)?.name).filter(Boolean);
  const gone = ids.length - names.length;
  const n = names.length;
  const p = note(`Holdout of ${from ? `“${from.name}”` : 'a missing layer'}: ${n} block${n === 1 ? '' : 's'}${gone ? ` (${gone} gone)` : ''}${Number(matte.grow) ? `, grown ${fmt(Number(matte.grow))} m` : ''}${matte.invert ? ', inverted' : ''}`);
  p.title = `${matte.invert ? 'Shows that layer everywhere except where' : 'Shows only the part of that layer where'} the layout block${n === 1 ? ' is' : 's are'} seen from the staging camera${n ? `: ${names.join(', ')}` : ''}. `
    + `Put it above the characters so set pieces painted in the picture stand in front of them. Set by the director; this layer's own picture is not used.`;
  return p;
}

function look(kit, layer) {
  const patch = (c) => kit.patchLayer(layer, c);
  const shot = kit.shot();
  const fps = shot.fps || 24;
  const out = [row('Name', '', textInput({ key: 'l-name', value: layer.name, onCommit: (v) => { if (v.trim()) patch({ name: v.trim() }); } }))];
  if (layer.projection) {
    const depth = Number(layer.projection.depth);
    out.push(note(`Camera-mapped plate: pinned in the 3D world and re-projected through the staging camera on every frame. ${depth > 0 ? `It hangs on a card ${fmt(depth)} m in front of the camera it was painted from.` : 'It is far away, so it turns with the camera but does not shift when the camera moves.'}`));
  }
  if (layer.matte) out.push(holdoutNote(shot, layer.matte));
  if (layer.kind === 'cel') {
    const ds = (kit.ctx.state.drawings || []).filter((d) => d.layer_id === layer.id);
    const ok = ds.filter((d) => d.blob).map((d) => d.frame).sort((a, b) => a - b);
    const cast = shot.cast.find((c) => c.id === layer.cast_id);
    out.push(note(`${cast ? `${cast.name}'s drawings` : 'Drawings'}: ${ok.length ? `${ok.length} approved (frame${ok.length > 1 ? 's' : ''} ${ok.slice(0, 12).join(', ')}${ok.length > 12 ? '…' : ''})` : 'none approved yet — the Animatic shows a mannequin stand-in'}${ds.length > ok.length ? ` · ${ds.length - ok.length} planned or in progress` : ''}.`));
  }
  const [op, opn] = sliderNum({ key: 'l-opacity', value: layer.opacity ?? 1, min: 0, max: 1, step: 0.01, onCommit: (v) => patch({ opacity: v }), title: 'Opacity' });
  out.push(row('Opacity', 'How see-through the whole layer is', op, opn));
  out.push(row('Blend', 'How the layer mixes with what is under it',
    selectInput({ key: 'l-blend', value: layer.blend || 'normal', options: BLENDS, onCommit: (v) => patch({ blend: v }) })));
  const [pr, prn] = sliderNum({ key: 'l-parallax', value: layer.parallax ?? 1, min: 0, max: 2, step: 0.05, onCommit: (v) => patch({ parallax: v }), title: 'Parallax' });
  out.push(row('Parallax', 'How much camera moves affect this layer: 0 = pinned to the screen, 1 = moves with the stage, less than 1 = far away', pr, prn));
  if (isFace(layer)) out.push(note('Motion blur: a mouth or eyes layer is smeared as the head it is on is (set it on that layer).'));
  else {
    const [mb, mbn] = sliderNum({ key: 'l-blur', value: layer.motion_blur ?? 0, min: 0, max: 1, step: 0.05, onCommit: (v) => patch({ motion_blur: Math.max(0, Math.min(1, v)) }), title: 'Motion blur' });
    out.push(row('Motion blur', `Smears the layer along its own motion while the shutter is open: its keys, the camera move${layer.kind === 'cel' && layer.cast_id ? ', the character moving through the staging camera' : ''}${layer.projection ? ', the camera turning across the plate' : ''}. The shutter as a fraction of a frame (0 = none, 0.5 = a film camera, 1 = a whole frame)`, mb, mbn));
  }
  out.push(...softness(kit, layer));
  if (layer.kind === 'cel' || layer.kind === 'vector') {
    const step = layer.step || 2;
    out.push(row('Cadence', 'How often drawings change. “On twos” = a new drawing every 2 frames.',
      selectInput({ key: 'l-step', value: step, options: CADENCE, onCommit: (v) => patch({ step: Number(v) }) })));
    out.push(note(`On ${['', 'ones', 'twos', 'threes'][step] || `${step}s`} = a new drawing every ${step} frame${step > 1 ? 's' : ''} — ${Math.round((fps / step) * 10) / 10} drawings a second at ${fps} fps.`));
  }
  if (layer.kind === 'cel') {
    const carry = el('input', { type: 'checkbox', checked: !!layer.carry, disabled: !layer.cast_id, 'aria-label': 'Carry with the rig', dataset: { k: 'l-carry' }, onchange: (e) => patch({ carry: e.target.checked }) });
    out.push(row('Carry with the rig', 'A held (twos, threes) or looped drawing travels with the character’s torso, grows and shrinks with distance and turns with the spine until the next drawing shows',
      el('label', { class: 'sp-check', title: layer.cast_id ? '' : 'Only a character’s own drawing layer can follow its rig' }, carry, ' Held drawings follow the rig')));
  }
  if (layer.kind !== 'vector') {
    out.push(row('Fit', 'How the picture is sized to the frame',
      selectInput({ key: 'l-fit', value: layer.fit || 'cover', options: FITS, onCommit: (v) => patch({ fit: v }) })));
  }
  const [ax, ay] = layer.anchor || [0.5, 0.5];
  const setAnchor = (a) => patch({ anchor: a });
  out.push(row('Anchor', 'The pivot the layer turns and scales around, 0 to 1 across the picture (0.5, 0.5 = center; 0.5, 1 = feet)',
    numInput({ key: 'l-ax', value: ax, step: 0.05, min: 0, max: 1, onCommit: (v) => setAnchor([v, layer.anchor?.[1] ?? 0.5]), title: 'Anchor X' }),
    numInput({ key: 'l-ay', value: ay, step: 0.05, min: 0, max: 1, onCommit: (v) => setAnchor([layer.anchor?.[0] ?? 0.5, v]), title: 'Anchor Y' }),
    btn('Center', () => setAnchor([0.5, 0.5]), 'sp-mini'), btn('Feet', () => setAnchor([0.5, 1]), 'sp-mini')));
  return out;
}

// Blur (depth of field) and glow (docs/design.md "Effects"). A blur keyed over time (a rack focus) is changed at the playhead, as a key.
const GLOW = { threshold: 0.6, radius: 24, strength: 1 };
function softness(kit, layer) {
  const patch = (c, msg) => kit.patchLayer(layer, c, msg);
  const f = kit.frame(), out = [];
  if (isFace(layer)) return [note('Blur: a mouth or eyes layer is as soft as the head it is on (set it on that layer).')];
  const keyed = Array.isArray(layer.blur);
  const at = keyed ? track(layer.blur, f, 0) : Number(layer.blur) || 0;
  const keyUrl = `/api/shots/${kit.shot().id}/layers/${layer.id}/keys`;
  const setBlur = (v) => {
    v = Math.max(0, Math.min(200, v));
    if (keyed) kit.run(() => kit.api.put(keyUrl, { prop: 'blur', f, v, ease: layer.blur.find((k) => k.f === f)?.ease || kit.ease }), `Blur keyed at frame ${f}`);
    else patch({ blur: v || null }, v ? `Blur ${fmt(v)} px` : 'No blur');
  };
  const [br, brn] = sliderNum({ key: 'l-soft', value: at, min: 0, max: 40, step: 0.5, onCommit: setBlur, title: 'Blur' });
  out.push(row('Blur', 'Soft focus, in frame pixels: depth of field for a far plate or a near layer (0 = sharp)', br, brn,
    btn(keyed ? `Keyed (${layer.blur.length})` : 'Key', () => kit.run(() => kit.api.put(keyUrl, { prop: 'blur', f, v: at, ease: kit.ease }), `Blur keyed at frame ${f}`), 'sp-mini',
      keyed ? 'The blur changes over time: a change here keys it at the playhead' : 'Key the blur at the playhead, to change it over time (a rack focus)')));
  const g = layer.glow;
  const on = el('input', { type: 'checkbox', checked: !!g, 'aria-label': 'Glow', dataset: { k: 'l-glow' }, onchange: (e) => patch({ glow: e.target.checked ? {} : null }, e.target.checked ? 'Glow on' : 'Glow off') });
  out.push(row('Glow', 'Soft light around the bright parts of this layer, added over it: lamps, moons, rims, magic', el('label', { class: 'sp-check' }, on, ' Bright parts glow')));
  if (!g) return out;
  const val = (k) => (Array.isArray(g[k]) ? track(g[k], f, GLOW[k]) : g[k] ?? GLOW[k]);
  const knob = (k, label, hint, min, max, step) => {
    const [r, n] = sliderNum({ key: `l-glow-${k}`, value: val(k), min, max, step, onCommit: (v) => patch({ glow: { [k]: v } }, `Glow ${label.toLowerCase()} ${fmt(v)}`), title: label });
    return row(label, hint + (Array.isArray(g[k]) ? ' (keyed: a change here replaces the keys)' : ''), r, n);
  };
  out.push(knob('strength', 'Glow strength', 'How much light it adds (1 = as bright as what glows)', 0, 4, 0.05),
    knob('radius', 'Glow size', 'How far the light spreads, in frame pixels', 1, 120, 1),
    knob('threshold', 'Glow from', 'How bright a part must be to glow: 0 = everything, 0.9 = only near-white', 0, 0.99, 0.01));
  const tint = el('input', { type: 'color', value: g.tint || '#ffffff', title: 'Glow colour', 'aria-label': 'Glow colour', dataset: { k: 'l-glow-tint' }, onchange: (e) => patch({ glow: { tint: e.target.value } }, 'Glow colour set') });
  out.push(row('Glow colour', 'The light’s own colour; or the colours of what glows', tint, g.tint ? btn('Own colours', () => patch({ glow: { tint: null } }, 'Glow in its own colours'), 'sp-mini', 'The light takes the colours of what glows') : el('small', {}, 'its own colours')));
  return out;
}

function effects(kit, layer) {
  const list = layer.effects || [];
  const shot = kit.shot();
  const f = kit.frame();
  const save = (next, msg) => kit.patchLayer(layer, { effects: next }, msg);
  const rows = list.map((e, i) => el('div', { class: 'sp-effect' },
    e.type === 'shake'
      ? el('span', {}, el('b', {}, 'Shake'), ` ±${fmt(e.amplitude)} px · ${fmt(e.frequency)} per second · frames ${e.start ?? 0}–${e.end ?? shot.duration}`)
      : el('span', {}, el('b', {}, 'Flash'), ` at frame ${e.f} for ${e.frames} frames `, el('i', { class: 'sp-swatch', style: { background: e.color || '#fff' } })),
    el('button', { type: 'button', class: 'sp-ib', title: 'Remove this effect', 'aria-label': 'Remove effect', onclick: () => save(list.filter((_, j) => j !== i)) }, '×')));
  let type = 'shake';
  const sel = selectInput({ key: 'fx-type', value: type, options: [['shake', 'Shake — rumble the layer'], ['flash', 'Flash — a burst of color over the layer']], onCommit: (v) => { type = v; shakeBox.hidden = v !== 'shake'; flashBox.hidden = v !== 'flash'; } });
  const num = (key, value, extra = {}) => numInput({ key, value, step: 'any', ...extra, onCommit: () => {}, title: extra.title });
  const amp = num('fx-amp', 8, { title: 'Amplitude: how far it moves, in pixels' }), frq = num('fx-frq', 6, { title: 'Frequency: wobbles per second' });
  const st = num('fx-start', f, { title: 'First frame' }), en = num('fx-end', Math.min(shot.duration, f + 12), { title: 'Last frame (not included)' });
  const ff = num('fx-f', f, { title: 'Frame the flash starts on' }), fl = num('fx-frames', 6, { title: 'How many frames the flash fades over' });
  const color = el('input', { type: 'color', value: '#ffffff', title: 'Flash color', 'aria-label': 'Flash color' });
  const shakeBox = el('div', { class: 'sp-fx' }, row('Strength', 'Amplitude in pixels, and wobbles per second', amp, frq), row('Frames', 'From this frame up to (not including) this one', st, en));
  const flashBox = el('div', { class: 'sp-fx', hidden: true }, row('Starts at', 'Frame number and how many frames it fades over', ff, fl), row('Color', '', color));
  const add = () => {
    const n = (i) => parseFloat(i.value);
    const e = type === 'shake'
      ? { type: 'shake', amplitude: n(amp), frequency: n(frq), start: Math.round(n(st)), end: Math.round(n(en)) }
      : { type: 'flash', f: Math.round(n(ff)), frames: Math.max(1, Math.round(n(fl))), color: color.value };
    if (Object.values(e).some((v) => typeof v === 'number' && !Number.isFinite(v))) { kit.ctx.toast('Fill in every number first', 'warn'); return; }
    save([...list, e], `${type === 'shake' ? 'Shake' : 'Flash'} added`);
  };
  return [list.length ? el('div', { class: 'sp-effects' }, rows) : note('No effects yet. Shake rumbles a layer (impacts, engines); flash lights it up for a few frames.'),
    row('Add', '', sel), shakeBox, flashBox, el('div', { class: 'sp-actions' }, btn('Add effect', add, 'primary'))];
}

function cycle(kit, layer) {
  const shot = kit.shot(), c = layer.cycle;
  const s = numInput({ key: 'cy-start', value: c?.start ?? 0, step: 1, min: 0, onCommit: () => {}, title: 'First frame of the loop' });
  const e = numInput({ key: 'cy-end', value: c?.end ?? 8, step: 1, min: 1, onCommit: () => {}, title: 'The loop stops before this frame' });
  const u = numInput({ key: 'cy-until', value: c?.until ?? shot.duration, step: 1, min: 1, onCommit: () => {}, title: 'Keep repeating until this frame' });
  const apply = () => {
    const v = { start: Math.round(+s.value), end: Math.round(+e.value), until: Math.round(+u.value) };
    if (!(v.end > v.start)) { kit.ctx.toast('The loop needs to end after it starts', 'warn'); return; }
    kit.patchLayer(layer, { cycle: v }, 'Drawing loop set');
  };
  return [
    note('Repeat a few drawings over and over — a blink or a walk loop. Frames from the loop’s end up to “until” replay the drawings from start to end.'),
    row('Loop frames', 'First frame, and the frame it stops before', s, e),
    row('Repeat until', 'The last frame the loop keeps playing to', u),
    el('div', { class: 'sp-actions' }, c ? btn('Clear loop', () => kit.patchLayer(layer, { cycle: null }, 'Loop cleared'), 'ghost') : null, btn(c ? 'Update loop' : 'Set loop', apply, 'primary'))];
}

function image(kit, layer) {
  const file = el('input', { type: 'file', accept: 'image/*', hidden: true, 'aria-label': 'Choose an image' });
  file.addEventListener('change', async () => {
    const f = file.files[0];
    file.value = '';
    if (!f) return;
    try {
      const r = await kit.api.post('/api/blobs', await pngBlob(f));
      await kit.patchLayer(layer, { blob: r.blob }, 'Image set');
    } catch (e) { kit.ctx.toast(e.message, 'error'); }
  });
  const hist = (layer.history || []).slice(-6).reverse();
  return [
    layer.blob ? el('img', { class: 'sp-thumb', src: `/blobs/${layer.blob}.png`, alt: `${layer.name} image` }) : note(layer.kind === 'background' ? 'No painted background yet. Use “Paint background” under Shot, or upload a picture.' : 'No picture yet.'),
    el('div', { class: 'sp-actions' }, btn(layer.blob ? 'Replace image…' : 'Upload image…', () => file.click(), 'primary'),
      layer.blob ? btn('Remove', () => kit.patchLayer(layer, { blob: null }, 'Image removed'), 'ghost danger') : null, file),
    hist.length ? el('div', { class: 'sp-hist' }, el('small', {}, 'Earlier versions — click to bring one back'),
      el('div', { class: 'sp-hist-row' }, hist.map((h) => el('button', { type: 'button', class: 'sp-hist-b', title: 'Use this earlier version', onclick: () => kit.patchLayer(layer, { blob: h }, 'Earlier version restored') },
        el('img', { src: `/blobs/${h}.png`, alt: 'Earlier version' }))))) : null,
  ];
}

// A character drawn as cels (docs/design.md "Face layers"): the head over the body, and over the head the eyes and the mouth, small
// drawings that are the only ones redrawn while someone talks, blinks or emotes. Split a character here; the blinks of its eyes too.
function faceLayers(kit, layer) {
  const shot = kit.shot(), cast = shot.cast.find((c) => c.id === layer.cast_id);
  if (!cast) return [note('Only a character’s own drawing layers can be split into body, head, eyes and mouth.')];
  const have = partsOf(shot, cast.id), url = `/api/shots/${shot.id}/cast/${cast.id}`;
  const add = async (part) => {
    const made = await kit.run(() => kit.api.post(`${url}/part-layer`, { part }), `${PART_NAME[part]} layer added`);
    if (made?.id) kit.ctx.select('layerId', made.id);
  };
  const where = { head: 'a head over the body', eyes: 'the eyes and brows over the head', mouth: 'the mouth over the head' };
  const buttons = ['head', 'eyes', 'mouth'].map((part) => {
    const b = btn(have.has(part) ? `${PART_NAME[part]} ✓` : `+ ${PART_NAME[part]}`, () => add(part), 'sp-mini', have.has(part) ? `${PART_NAME[part]} cel exists: ${PART_HINT[part]}` : `Add ${where[part]}: ${PART_HINT[part]}`);
    b.disabled = have.has(part);
    return b;
  });
  const blinks = [...(cast.blinks || [])].filter((b) => b >= 0 && b < shot.duration).sort((a, b) => a - b);
  const setBlinks = (list, msg) => kit.run(() => kit.api.patch(url, { blinks: list }), msg);
  const chips = blinks.slice(0, 24).map((b) => el('span', { class: `sp-chip${b === kit.frame() ? ' now' : ''}`, dataset: { f: b } },
    el('button', { type: 'button', class: 'sp-chip-go', title: `Go to frame ${b}`, onclick: () => kit.ctx.setFrame(b) }, `f${b}`),
    el('button', { type: 'button', class: 'sp-chip-x', title: `Take the blink at frame ${b} away`, 'aria-label': `Remove blink at frame ${b}`, onclick: () => setBlinks(blinks.filter((x) => x !== b)) }, '×')));
  return [
    note(SPLIT_HINT + ' Each cel is drawn on the one under it, so draw the body and the head first; the studio then plans the few mouth and eye drawings a line of speech and its blinks need, and draws each shape once.'),
    row('Cels', 'Split this character the way animators do: a body, a head over it, and over the head the eyes and the mouth', ...buttons),
    row('Blinks', 'When the eyes shut. The eyes layer gets a drawing of them shut for the first blink and shows it again for the rest.',
      btn('Natural blinks', () => kit.run(() => kit.api.patch(url, { auto_blinks: true }), 'Natural blinks scheduled'), 'sp-mini', 'Blink every 2 to 5 seconds, and when the head turns'),
      btn('Blink here', () => setBlinks([...blinks, kit.frame()], `Blink at frame ${kit.frame()}`), 'sp-mini', 'Blink at the playhead frame'),
      blinks.length ? btn('Clear', () => setBlinks([], 'Blinks cleared'), 'sp-mini', 'Take every blink away') : null),
    blinks.length ? el('div', { class: 'sp-chips' }, chips, blinks.length > 24 ? el('small', {}, `+${blinks.length - 24} more`) : null) : note('No blinks yet.'),
    isFace(layer) ? note(PART_HINT[layer.part]) : null,
  ].filter(Boolean);
}

export function layerInspector(kit) {
  const layer = kit.layer();
  if (!layer) return section('layer', 'Selected layer', '', note('Pick a layer in the list above to change how it looks and moves.'));
  const sub = (id, title, body, open = false) => section(`layer-${id}`, title, '', body, { open, cls: 'sp-sub' });
  const kids = [sub('look', 'Look', look(kit, layer), true), sub('motion', 'Motion (keyframes)', motion(kit, layer), true)];
  if (layer.kind === 'vector' && !layer.title) kids.push(sub('shapes', `Shapes (${(layer.shapes || []).length})`, shapesEditor(kit, layer), true));
  if (['background', 'image', 'guide'].includes(layer.kind)) kids.push(sub('image', 'Picture', image(kit, layer), true));
  kids.push(sub('effects', `Effects (${(layer.effects || []).length})`, effects(kit, layer)));
  if (layer.kind === 'cel' && layer.cast_id) kids.push(sub('face', `Body, head, eyes and mouth${layer.part ? ` (${PART_NAME[layer.part].toLowerCase()})` : ''}`, faceLayers(kit, layer), !!layer.part));
  if (layer.kind === 'cel') kids.push(sub('cycle', `Drawing loop${layer.cycle ? ' (on)' : ''}`, cycle(kit, layer)));
  if (layer.title) kids.unshift(note('This layer is a title. Change its words, look and timing in Titles above; here you can fade it, key it to slide or zoom, or shake it like any layer.'));
  return section('layer', `Layer · ${layer.name}`, layer.title ? 'Title' : KIND_NAME[layer.kind] || layer.kind, el('div', { class: 'sp-groups' }, kids));
}
