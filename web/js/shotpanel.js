// "Shot" tab: inspector for the current shot — settings, cast, layers (with a full inspector for the
// selected one) and the 2D camera move. Every edit goes through the API; the studio's events refresh ctx.
import { el } from './ui.js';
import { cameraValues } from './compositor.js';
import { section, row, note, btn, iconBtn, numInput, textInput, selectInput, fmt, EASE_OPTIONS, timeLabel } from './shotpanel-ui.js';
import { layerInspector } from './shotpanel-layer.js';
import { createExports } from './shotpanel-export.js';
import { sceneSection } from './shotpanel-scene.js';
import { createTitles } from './shotpanel-titles.js';
import { createPlan } from './shotpanel-plan.js';
import { hasPlan } from './plan-model.js';
import { voiceOfAsset } from './sound-math.js';
import { heldNote, previsBanner } from './previs.js';
import { PART_NAME, PART_HINT, SPLIT_HINT, isFace } from './faces.js';

const KIND_TAG = { background: 'BG', cel: 'CEL', vector: 'VEC', image: 'IMG', guide: 'GUIDE', title: 'TITLE' };
const kindOf = (l) => (l.title ? 'title' : l.kind);   // a title is a vector layer made from words
const PART_TAG = { body: 'BODY', head: 'HEAD', eyes: 'EYES', mouth: 'MOUTH' };   // a character split into cels (docs/design.md "Face layers")
const CAM_FIELDS = [
  ['pan_x', 'Pan X', 'slide sideways', 'Slide the view sideways, in pixels — positive moves the view right', 1],
  ['pan_y', 'Pan Y', 'slide up or down', 'Slide the view up or down, in pixels — positive moves the view down', 1],
  ['zoom', 'Zoom', '1 = normal, 2 = twice as close', 'How close the camera is: 1 = normal, 2 = twice as close', 0.01],
  ['rotation', 'Roll', 'tilt, in degrees', 'Tilt the camera, in degrees', 0.5],
];

export function mount(container, ctx) {
  const api = ctx.api;
  const root = el('div', { class: 'sp-root' });
  container.replaceChildren(root);
  let live = [];
  let lastSig = '';
  let pointerDown = false, deferred = false;
  let ease = 'ease_in_out';
  try { ease = localStorage.getItem('animator.ease') || ease; } catch { /* default */ }

  const kit = {
    ctx, api,
    shot: () => ctx.state.shot,
    frame: () => ctx.state.frame,
    layer: () => ctx.state.shot?.layers.find((l) => l.id === ctx.state.selection.layerId) || null,
    live: (fn) => live.push(fn),
    get ease() { return ease; },
    set ease(v) { ease = v; try { localStorage.setItem('animator.ease', v); } catch { /* storage unavailable */ } },
    // Run an API call, show errors as toasts, and refresh the shot right away (events refresh it again, harmlessly).
    async run(fn, okMsg) {
      try {
        const r = await fn();
        await ctx.refresh('shot');
        if (okMsg) ctx.toast(okMsg, 'ok');
        return r;
      } catch (e) {
        ctx.toast(e.message || String(e), 'error');
        lastSig = '';
        await ctx.refresh('shot');
        render();
        return undefined;
      }
    },
    patchLayer(layer, changes, msg) { return kit.run(() => api.patch(`/api/shots/${kit.shot().id}/layers/${layer.id}`, changes), msg); },
    rebuild() { lastSig = ''; render(); },   // draw the panel again even though the shot did not change
  };
  const exportsKit = createExports(kit);
  const titlesKit = createTitles(kit);
  const planKit = createPlan(kit);

  // ---- Shot ------------------------------------------------------------------------------------------------
  function shotSection() {
    const shot = ctx.state.shot, fps = shot.fps || 24;
    const patch = (changes, msg) => kit.run(() => api.patch(`/api/shots/${shot.id}`, changes), msg);
    const envs = (ctx.state.assets || []).filter((a) => a.kind === 'environment');
    const secs = numInput({ key: 'shot-secs', value: shot.duration / fps, step: 0.1, min: 0.1, title: 'Length in seconds', width: '58px', onCommit: (v) => patch({ duration: Math.max(1, Math.round(v * fps)) }) });
    const frames = numInput({ key: 'shot-frames', value: shot.duration, step: 1, min: 1, title: 'Length in frames', width: '58px', onCommit: (v) => patch({ duration: Math.max(1, Math.round(v)) }) });
    secs.addEventListener('input', () => { frames.value = Math.max(1, Math.round((parseFloat(secs.value) || 0) * fps)); });
    frames.addEventListener('input', () => { secs.value = fmt((parseFloat(frames.value) || 0) / fps); });
    // A cut of a scene is as long as its cut: the length is changed by moving the cut point (the studio would refuse it here).
    const cut = !!shot.scene;
    if (cut) { secs.disabled = frames.disabled = true; secs.title = frames.title = 'This shot is a cut of a scene, so its length is the length of its cut. Move the cut point on the timeline’s Cuts row to change it'; }
    const trans = (which) => {
      const t = shot[which] || { type: 'cut', frames: 0 };
      const n = numInput({ key: `${which}-f`, value: t.frames, step: 1, min: 0, width: '56px', title: 'Frames the fade lasts', onCommit: (v) => patch({ [which]: { type: t.type, frames: Math.max(0, Math.round(v)) } }) });
      n.disabled = t.type !== 'fade';
      return [selectInput({ key: `${which}-t`, value: t.type, options: [['cut', 'Cut'], ['fade', 'Fade (to/from black)']], onCommit: (v) => patch({ [which]: { type: v, frames: v === 'fade' ? (t.frames || 12) : 0 } }) }), n, 'frames'];
    };
    const body = [
      row('Name', '', textInput({ key: 'shot-name', value: shot.name, onCommit: (v) => { if (v.trim()) patch({ name: v.trim() }); } })),
      el('label', { class: 'sp-block' }, el('span', { class: 'sp-bl' }, 'What happens', el('small', {}, 'in plain words — used when drawing frames')),
        textInput({ tag: 'textarea', key: 'shot-action', value: shot.action, rows: 3, placeholder: 'e.g. Bob walks in from the left, spots the door and stops.', onCommit: (v) => patch({ action: v }) })),
      row('Length', cut ? 'The length of its cut: move the cut point on the timeline' : 'How long the shot runs', secs, 's =', frames, 'frames'),
      row('Frame rate', 'Frames per second. Changing it keeps the frame count, so keys and drawings stay put.',
        numInput({ key: 'shot-fps', value: fps, step: 1, min: 1, max: 120, width: '64px', onCommit: (v) => patch({ fps: Math.max(1, Math.round(v)) }) }), `fps · ${timeLabel(shot.duration, fps)}`),
      row('Environment', 'The place this shot happens (from the library) — guides the painted background',
        selectInput({ key: 'shot-env', value: shot.environment_id || '', options: [['', '— none —'], ...envs.map((a) => [a.id, a.name]),
          ...(shot.environment_id && !envs.some((a) => a.id === shot.environment_id) ? [[shot.environment_id, '(missing)']] : [])], onCommit: (v) => patch({ environment_id: v || null }) })),
      row('Transition in', 'How the shot begins', ...trans('transition_in')),
      row('Transition out', 'How the shot ends', ...trans('transition_out')),
      el('div', { class: 'sp-actions' }, btn('Paint background', paintBackground, 'primary', 'Ask for a painted background that matches the layout and environment')),
      el('div', { class: 'sp-subhead' }, 'Export'),
      exportsKit.build(),
    ];
    return section('shot', 'Shot', `${shot.duration} frames · ${fps} fps`, body);
  }

  async function paintBackground() {
    const shot = ctx.state.shot;
    const bgs = shot.layers.filter((l) => l.kind === 'background');
    const sel = kit.layer();
    const v = await ctx.form('Paint background', [
      { name: 'direction', label: 'Direction (optional)', type: 'textarea', placeholder: 'e.g. golden-hour light, wet street, no people', help: 'Used together with the shot’s environment and layout.' },
      ...(bgs.length > 1 ? [{ name: 'layer_id', label: 'Which background', type: 'select', value: sel?.kind === 'background' ? sel.id : bgs[0].id, options: bgs.map((l) => [l.id, l.name]) }] : []),
    ], 'Queue background');
    if (!v) return;
    try {
      await api.post(`/api/shots/${shot.id}/background`, { layer_id: v.layer_id || (sel?.kind === 'background' ? sel.id : undefined), environment_id: shot.environment_id || undefined, direction: v.direction || '' });
      const held = heldNote(shot);
      ctx.toast((ctx.state.overview?.settings?.queue_paused ? 'Background queued — the queue is paused, resume it from the top bar to start drawing' : 'Background queued — approve it in Review when it arrives') + held, held ? 'warn' : 'ok', held ? 9000 : 3500);
      ctx.refresh('jobs');
    } catch (e) { ctx.toast(e.message, 'error'); }
  }

  // ---- Plan ------------------------------------------------------------------------------------------------
  function planSection() {
    const shot = ctx.state.shot;
    const sec = section('plan', 'Plan', 'what this shot is for', planKit.build(), { open: hasPlan(shot) });
    planKit.attach(sec);
    return sec;
  }

  // ---- Cast ------------------------------------------------------------------------------------------------
  function castSection() {
    const shot = ctx.state.shot, sel = ctx.state.selection;
    const assets = (ctx.state.assets || []).filter((a) => a.kind === 'character' || a.kind === 'composite');
    const rows = shot.cast.map((c) => {
      const asset = (ctx.state.assets || []).find((a) => a.id === c.asset_id), voice = voiceOfAsset(asset, ctx.state.assets);
      const open = () => { ctx.select('castId', c.id); if (c.layer_id) ctx.select('layerId', c.layer_id); };
      return el('div', { class: `sp-cast${sel.castId === c.id ? ' sel' : ''}`, onclick: open },
        el('div', { class: 'sp-cast-main' }, el('b', {}, c.name), el('small', {}, `${asset ? `${asset.name} · ${asset.kind}` : 'library item missing'} · ${c.keys.length} pose key${c.keys.length === 1 ? '' : 's'}`),
          el('small', { class: voice ? '' : 'sp-novoice', title: voice ? 'The voice that speaks their lines (Characters, Voice)' : 'Without a voice their lines cannot be recorded: give them one in Characters, Voice' }, voice ? `voice: ${voice.voice.name}` : 'no voice yet')),
        btn('Layer', (e) => { e.stopPropagation(); open(); }, 'sp-mini', 'Select this character’s drawing layer'),
        iconBtn('trash', 'Remove from this shot', async () => {
          const ok = await ctx.modal('Remove from shot?', el('p', {}, `Take “${c.name}” out of this shot? Its drawing layer and drawings in this shot go with it.`), [{ label: 'Keep', value: false }, { label: 'Remove', value: true, primary: true }]);
          if (!ok) return;
          if (sel.castId === c.id) ctx.select('castId', null);
          if (sel.layerId === c.layer_id) ctx.select('layerId', null);
          kit.run(() => api.del(`/api/shots/${shot.id}/cast/${c.id}`), 'Removed from the shot');
        }, 'danger'));
    });
    const pick = selectInput({ key: 'cast-pick', value: '', options: [['', assets.length ? 'Choose a character…' : 'No characters in the library yet'],
      ...assets.map((a) => [a.id, `${a.name}${Object.values(a.views || {}).every((v) => v.approved) ? '' : ' (sheet unfinished)'}`])], onCommit: () => {} });
    const add = async () => {
      if (!pick.value) { ctx.toast('Choose a character from the library first', 'warn'); return; }
      const m = await kit.run(() => api.post(`/api/shots/${shot.id}/cast`, { asset_id: pick.value }), 'Added to the shot');
      if (m) { ctx.select('castId', m.id); if (m.layer_id) ctx.select('layerId', m.layer_id); }
    };
    return section('cast', 'Cast', `${shot.cast.length} in shot`, [
      shot.cast.length ? el('div', { class: 'sp-list' }, rows) : note('Nobody is in this shot yet. Add a character from the library to get a drawing layer and a mannequin to pose.'),
      row('Add', 'Characters and outfitted characters from the library', pick), el('div', { class: 'sp-actions' }, btn('Add to shot', add, 'primary'))]);
  }

  // ---- Layers ----------------------------------------------------------------------------------------------
  function layersSection() {
    const shot = ctx.state.shot, selId = ctx.state.selection.layerId;
    const layers = shot.layers;
    const move = (layer, to) => kit.patchLayer(layer, { index: to });
    const rows = [...layers].reverse().map((l) => {
      const i = layers.indexOf(l);
      const nDraw = l.kind === 'cel' ? (ctx.state.drawings || []).filter((d) => d.layer_id === l.id && d.blob).length : 0;
      return el('div', {
        class: `sp-layer${l.id === selId ? ' sel' : ''}${l.visible === false ? ' off' : ''}`, role: 'button', tabindex: '0', dataset: { id: l.id },
        title: `${l.name} — click to edit`, onclick: () => ctx.select('layerId', l.id),
        onkeydown: (e) => { if ((e.key === 'Enter' || e.key === ' ') && e.target === e.currentTarget) { e.preventDefault(); ctx.select('layerId', l.id); } },
      },
      iconBtn(l.visible === false ? 'eyeOff' : 'eye', l.visible === false ? 'Show this layer' : 'Hide this layer', () => kit.patchLayer(l, { visible: l.visible === false }), 'sp-eye'),
      el('span', { class: `sp-kind k-${kindOf(l)}${l.part ? ` p-${l.part}` : ''}`, title: l.part ? PART_HINT[l.part] : '' }, (l.part && PART_TAG[l.part]) || KIND_TAG[kindOf(l)] || l.kind),
      el('span', { class: 'sp-lname' }, l.name),
      l.kind === 'cel' ? el('small', { class: 'sp-lmeta', title: `${nDraw} approved drawings` }, `${nDraw} dr`) : null,
      Object.assign(iconBtn('up', 'Move up (in front of the others)', () => move(l, i + 1)), { disabled: i === layers.length - 1 }),
      Object.assign(iconBtn('down', 'Move down (behind)', () => move(l, i - 1)), { disabled: i === 0 }),
      l.cast_id && !isFace(l) ? null : iconBtn('trash', isFace(l) ? 'Delete this face layer and its drawings' : 'Delete this layer', async () => {
        const ok = await ctx.modal('Delete layer?', el('p', {}, `Delete “${l.name}”? Its keys and effects go with it.`), [{ label: 'Keep', value: false }, { label: 'Delete', value: true, primary: true }]);
        if (!ok) return;
        if (ctx.state.selection.layerId === l.id) ctx.select('layerId', null);
        kit.run(() => api.del(`/api/shots/${shot.id}/layers/${l.id}`), 'Layer deleted');
      }, 'danger'));
    });
    const addLayer = async (kind) => {
      const n = layers.filter((l) => l.kind === kind).length + 1;
      const body = { kind, name: `${{ background: 'Background', image: 'Image', vector: 'Effects' }[kind]} ${n}` };
      if (kind === 'background') body.index = layers.reduce((m, l, i) => (l.kind === 'background' ? i + 1 : m), 0);
      const layer = await kit.run(() => api.post(`/api/shots/${shot.id}/layers`, body), 'Layer added');
      if (layer) ctx.select('layerId', layer.id);
    };
    const split = layers.some((l) => l.part);
    return section('layers', 'Layers', 'top of the list is in front', [
      el('div', { class: 'sp-list' }, rows),
      split ? el('p', { class: 'sp-note sp-split', title: `${PART_NAME.body}: ${PART_HINT.body}\n${PART_NAME.head}: ${PART_HINT.head}\n${PART_NAME.eyes}: ${PART_HINT.eyes}\n${PART_NAME.mouth}: ${PART_HINT.mouth}` }, SPLIT_HINT) : null,
      el('div', { class: 'sp-actions sp-add' }, btn('+ Background', () => addLayer('background'), '', 'A painted backdrop (add several for depth)'),
        btn('+ Image', () => addLayer('image'), '', 'A still picture, like a prop or sign'), btn('+ Vector', () => addLayer('vector'), '', 'Shapes and effects: speed lines, flashes. For words use Titles below.'))]);
  }

  // ---- Titles ----------------------------------------------------------------------------------------------
  function titlesSection() {
    const n = titlesKit.count(ctx.state.shot);
    return section('titles', 'Titles', n ? `${n} in this shot` : 'words on the picture', titlesKit.build());
  }

  // ---- Camera move (2D) ----------------------------------------------------------------------------------
  function cameraSection() {
    const shot = ctx.state.shot, keys = shot.camera?.keys || [];
    const url = `/api/shots/${shot.id}/camera/keys`;
    const inputs = {};
    const put = (values) => kit.run(() => api.put(url, { f: kit.frame(), ease: kit.ease, ...values }));
    const rows = CAM_FIELDS.map(([prop, label, short, hint, step]) => {
      inputs[prop] = numInput({ key: `cam-${prop}`, value: cameraValues(shot, kit.frame())[prop], step, title: hint, onCommit: (v) => put({ [prop]: v }) });
      return el('label', { class: 'sp-gf', title: hint }, el('span', {}, label), el('small', {}, short), inputs[prop]);
    });
    const kbtn = el('button', {
      type: 'button', class: 'sp-key wide',
      onclick: () => put(Object.fromEntries(CAM_FIELDS.map(([p]) => [p, parseFloat(inputs[p].value)]).filter(([, v]) => Number.isFinite(v)))),
    });
    const chips = keys.map((k) => el('span', { class: 'sp-chip cam', dataset: { f: k.f } },
      el('button', { type: 'button', class: 'sp-chip-go', title: `Go to frame ${k.f} (${k.ease || 'ease_in_out'})`, onclick: () => ctx.setFrame(k.f) },
        `f${k.f}: pan ${fmt(k.pan_x)}, ${fmt(k.pan_y)} · zoom ${fmt(k.zoom)} · roll ${fmt(k.rotation)}`),
      keys.length > 1 ? el('button', { type: 'button', class: 'sp-chip-x', title: `Delete the camera key at frame ${k.f}`, 'aria-label': `Delete camera key at frame ${k.f}`, onclick: () => kit.run(() => api.del(`${url}/${k.f}`)) }, '×') : null));
    const paint = () => {
      if (!ctx.state.shot) return;
      const f = kit.frame(), cam = cameraValues(ctx.state.shot, f), k = keys.some((x) => x.f === f);
      kbtn.classList.toggle('on', k);
      kbtn.textContent = k ? `◆ Camera keyed at frame ${f}` : `◆ Key camera at frame ${f}`;
      for (const [prop] of CAM_FIELDS) {
        const i = inputs[prop];
        if (!i.dataset.dirty) { const s = fmt(cam[prop]); if (i.value !== s) i.value = s; } // a field being typed in is left alone
      }
      chips.forEach((c) => c.classList.toggle('now', +c.dataset.f === f));
    };
    kit.live(paint);
    paint();
    return section('camera', 'Camera move (2D)', `${keys.length} key${keys.length === 1 ? '' : 's'}`, [
      note('Pans, zooms and rolls the whole picture. Layers with Parallax below 1 move less, which gives depth. Change a value to key it at the playhead.'),
      row('Motion feel', 'How the camera eases between keys', selectInput({ key: 'cam-ease', value: kit.ease, options: EASE_OPTIONS, onCommit: (v) => { kit.ease = v; } })),
      el('div', { class: 'sp-grid2' }, rows), kbtn, el('div', { class: 'sp-chips cam' }, chips)]);
  }

  // ---- Rendering -----------------------------------------------------------------------------------------------
  function build() {
    live = [];
    const shot = ctx.state.shot;
    if (!shot) {
      root.replaceChildren(el('div', { class: 'empty' }, ctx.state.project ? 'This project has no shots yet. Use + Shot above, or ask the director to stage one.' : 'No shot to inspect yet. Ask the director to start a project, or use + Project above.'));
      return;
    }
    root.replaceChildren(previsBanner(ctx, 'panel'), shotSection(), planSection(), sceneSection(kit), castSection(), layersSection(), titlesSection(), layerInspector(kit), cameraSection());
  }

  // Rebuild only when the data behind the panel changed, keep the scroll position and the field being edited.
  function render() {
    if (pointerDown) { deferred = true; return; }
    const s = ctx.state, sel = s.selection;
    const sig = JSON.stringify([s.shot, sel.layerId, sel.castId, (s.assets || []).map((a) => [a.id, a.name, a.kind, a.views && Object.values(a.views).every((v) => v.approved)]),
      (s.drawings || []).map((d) => [d.layer_id, d.frame, !!d.blob, d.status]), !!s.project,
      s.scene && [s.scene.id, s.scene.name, s.scene.cuts, s.scene.cameras.map((c) => c.name), s.scene.aside]]);
    if (sig === lastSig) { liveUpdate(); return; }
    lastSig = sig;
    const a = document.activeElement;
    const k = a && root.contains(a) ? a.dataset?.k : null;
    const snap = k ? { k, v: a.value, dirty: a.dataset.dirty === '1', s: a.selectionStart, e: a.selectionEnd } : null;
    const top = container.scrollTop;
    build();
    container.scrollTop = top;
    if (snap) {
      const n = root.querySelector(`[data-k="${CSS.escape(snap.k)}"]`);
      if (n) {
        if (snap.dirty) { n.value = snap.v; n.dataset.dirty = '1'; }
        n.focus({ preventScroll: true });
        try { n.setSelectionRange(snap.s, snap.e); } catch { /* not a text field */ }
      }
    }
  }
  function liveUpdate() { for (const fn of live) fn(); }

  // A rebuild between mouse-down and mouse-up would swallow the click, so hold rebuilds while a button or slider is pressed.
  let pdTimer = 0;
  const release = () => { clearTimeout(pdTimer); pointerDown = false; if (deferred) { deferred = false; render(); } };
  root.addEventListener('pointerdown', (e) => {
    if (!e.target.closest('button, input[type=range], summary, [role=button]')) return;
    pointerDown = true;
    clearTimeout(pdTimer);
    pdTimer = setTimeout(release, 4000);
  }, true);
  window.addEventListener('pointerup', release, true);
  window.addEventListener('pointercancel', release, true);
  window.addEventListener('blur', release);

  ctx.on('shot', render);
  ctx.on('scene', render);
  ctx.on('assets', render);
  ctx.on('drawings', render);
  ctx.on('project', render);
  ctx.on('select', ({ kind }) => { if (kind === 'layerId' || kind === 'castId') render(); });
  ctx.on('frame', liveUpdate);
  ctx.on('event', (ev) => exportsKit.onEvent(ev));
  render();

  // Dev hook for screenshots: #shot opens this tab; &layer=N selects the Nth layer from the top; &section=titles shows only that section;
  // &block=acceptance scrolls that part of the Plan to the top.
  const hp = new URLSearchParams(location.hash.slice(1));
  if (hp.has('shot')) ctx.showTab('left', 'shot');
  if (hp.has('section')) {
    let shown = false;
    ctx.on('shot', () => setTimeout(() => {
      const want = hp.get('section');
      root.querySelectorAll(':scope > details.sp-sec').forEach((d) => { d.open = d.dataset.id === want; });
      if (!shown) { shown = true; (hp.has('editor') ? root.querySelector('.ti-editor') : root.querySelector(`:scope > details[data-id="${want}"]`))?.scrollIntoView(); }
    }, 400));
  }
  if (hp.has('block')) {   // &block=acceptance scrolls that part of the Plan section into view
    let again = 0;
    ctx.on('shot', () => { if (!again++) setTimeout(() => root.querySelector(`[data-block="${hp.get('block')}"]`)?.scrollIntoView(), 700); });
  }
  if (hp.has('layer')) {
    let done = false;
    ctx.on('shot', () => {
      const shot = ctx.state.shot;
      if (done || !shot) return;
      done = true;
      const l = [...shot.layers].reverse()[Number(hp.get('layer')) || 0];
      if (l) setTimeout(() => ctx.select('layerId', l.id), 200);
    });
  }
}
