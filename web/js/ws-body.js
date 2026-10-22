// Body & rig and Markers of a character (design workspace, center). The guide mannequin the image model copies is shaped here
// and previewed live from the front, three-quarter and side, drawn by GET /api/assets/{id}/mannequin.png with the unsaved body
// and markers in the query. Saving is PATCH /api/assets/{id} {body} or {markers} (api.js asks for a reason on HTTP 428).
// Unsaved edits are kept per item while the page stays open, so switching items never loses them.
import { api } from './api.js';
import { el } from './ui.js';
import { debounced, zoom } from './review.js';
import * as M from './ws-bodymodel.js';

let RIG = null; // GET /api/rig, fetched once
const loadRig = () => (RIG ||= api.get('/api/rig').catch((e) => { RIG = null; throw e; }));
const DRAFT = new Map(); // asset id -> { body, markers, baseBody, baseMarkers }
const OPEN = { size: true, lengths: true, thick: true }; // which groups are expanded
const VIEWS = [['front', 'Front'], ['three_quarter', '3/4'], ['side', 'Side']];
let POSE = 'stand';

const LENGTHS = [['torso', 'Torso', 'Spine, chest and shoulder height'], ['neck', 'Neck', 'How far the head sits above the shoulders'],
  ['upper_arm', 'Upper arm'], ['forearm', 'Forearm'], ['hand', 'Hand'], ['thigh', 'Thigh'], ['shin', 'Shin'], ['foot', 'Foot', 'The whole foot, toes included'],
  ['shoulder_width', 'Shoulder width'], ['hip_width', 'Hip width']];
const LEVELS = [['Hips', 'Round the pelvis'], ['Waist', ''], ['Chest', ''], ['Neck base', 'Thickness where the neck meets the chest']];
const jointLabel = (n) => n.replace(/^l_/, 'left ').replace(/^r_/, 'right ').replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase());
const fmt = (v, d = 2) => (+v).toFixed(d);

// Reloading or leaving the page would lose edits that were never saved.
window.addEventListener('beforeunload', (e) => { if (DRAFT.size) { e.preventDefault(); e.returnValue = ''; } });

export function mountRig(host, ctx) {
  const P = { rig: null, asset: null, saved: null, work: null, mkSaved: [], mkWork: [], staleBody: false, staleMk: false, pending: false, refBlob: null, token: 0 };
  const paints = []; // repaint callbacks of the body controls

  // ---- state helpers -----------------------------------------------------------------------------------------
  const bodyDirty = () => M.canon(M.toSaved(P.work)) !== M.canon(M.toSaved(P.saved));
  const mkDirty = () => M.canon(P.mkWork) !== M.canon(P.mkSaved);
  const joints = () => (P.rig?.joints || []).map((j) => j.name);
  const poseNames = () => Object.keys(P.rig?.presets || { stand: '' });
  function keepDraft() {
    if (!P.asset) return;
    if (bodyDirty() || mkDirty()) DRAFT.set(P.asset.id, { body: M.clone(P.work), markers: M.clone(P.mkWork), baseBody: M.clone(P.saved), baseMarkers: M.clone(P.mkSaved) });
    else DRAFT.delete(P.asset.id);
  }

  // ---- skeleton -----------------------------------------------------------------------------------------------
  const bodyDirtyTag = el('span', { class: 'ws-dirty', hidden: true }, 'Unsaved changes');
  const bodyRevert = el('button', { class: 'sm ghost', onclick: () => revertBody() }, 'Revert');
  const bodySave = el('button', { class: 'sm primary', onclick: () => saveBody() }, 'Save body');
  const bodyBox = el('div', { class: 'ws-card-body' });
  const bodyNote = el('div', { class: 'ws-warn', hidden: true });
  const mkDirtyTag = el('span', { class: 'ws-dirty', hidden: true }, 'Unsaved changes');
  const mkRevert = el('button', { class: 'sm ghost', onclick: () => revertMarkers() }, 'Revert');
  const mkSave = el('button', { class: 'sm primary', onclick: () => saveMarkers() }, 'Save markers');
  const mkList = el('div', { class: 'ws-mk-list' });
  const mkNote = el('div', { class: 'ws-warn', hidden: true });
  const bodyCard = el('section', { class: 'ws-card' },
    el('header', {}, el('h3', {}, 'Body & rig'), el('span', { class: 'spacer' }), bodyDirtyTag, bodyRevert, bodySave), bodyNote, bodyBox);
  const mkCard = el('section', { class: 'ws-card' },
    el('header', {}, el('h3', {}, 'Markers'), el('span', { class: 'spacer' }), mkDirtyTag, mkRevert, mkSave),
    mkNote, el('div', { class: 'ws-card-body' },
      el('p', { class: 'p-hint' }, 'Implants, jewelry, scars: small colored pucks fixed to a joint. They show on the mannequin, so every drawing puts them in the right place.'),
      mkList, el('div', { class: 'p-btns' }, el('button', { class: 'sm', onclick: () => addMarker() }, '+ Add a marker'),
        el('span', { class: 'p-hint' }, 'Offsets are meters from the joint, for a 1.7 m body (they scale with height): x toward the character’s left, y up, z forward, as at rest.'))));

  // The previews: three mannequin views and the approved front drawing to hold them against.
  const slots = VIEWS.map(([view, name]) => {
    const image = el('img', { alt: `${name} view of the mannequin`, draggable: 'false' });
    const err = el('span', { class: 'ws-mq-err' });
    const open = el('button', { type: 'button', class: 'ws-mq-img checker', title: 'Click to enlarge', 'aria-label': `Enlarge the ${name} view`, onclick: () => enlarge(view, name) }, image, err);
    return { view, image, err, ctrl: null, fig: el('figure', { class: 'ws-mq' }, open, el('figcaption', {}, name)) };
  });
  const refFig = el('figure', { class: 'ws-mq ws-mq-ref' });
  const poseSel = el('select', { 'aria-label': 'Pose of the mannequin preview', onchange: (e) => { POSE = e.target.value; loadPreviews(); } });
  const prev = el('aside', { class: 'ws-prev' },
    el('div', { class: 'ws-prev-h' }, el('b', {}, 'Mannequin preview'), el('span', { class: 'spacer' }), el('label', { class: 'ws-pose' }, el('span', {}, 'Pose'), poseSel)),
    el('p', { class: 'p-hint' }, 'What the image model is given as the pose guide, with your unsaved changes.'),
    el('div', { class: 'ws-mq-grid' }, ...slots.map((s) => s.fig), refFig));
  const root = el('div', { class: 'ws-rig' }, el('div', { class: 'ws-rig-main' }, bodyCard, mkCard), prev);
  host.replaceChildren(root);
  root.hidden = true;

  // ---- previews ----------------------------------------------------------------------------------------------
  let seq = 0;
  function query() {
    const q = new URLSearchParams({ preset: POSE, w: '360', t: String(P.asset?.updated || 0) });
    if (bodyDirty()) q.set('body', JSON.stringify(M.toPreview(P.rig, P.work)));
    if (mkDirty()) q.set('markers', JSON.stringify(M.usableMarkers(P.mkWork, joints())));
    return q;
  }
  function loadPreviews() {
    if (!P.asset || !P.rig) return;
    if (!host.offsetParent) { P.pending = true; return; } // not on screen: draw when it is
    P.pending = false;
    const mine = ++seq, q = query();
    for (const s of slots) {
      s.ctrl?.abort();
      s.ctrl = new AbortController();
      s.fig.classList.add('busy');
      fetch(`/api/assets/${P.asset.id}/mannequin.png?view=${s.view}&${q}`, { signal: s.ctrl.signal })
        .then(async (r) => { if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `The studio answered ${r.status}`); return r.blob(); })
        .then((blob) => {
          if (mine !== seq) return;
          const old = s.image.src, url = URL.createObjectURL(blob);
          s.image.onload = () => { if (old.startsWith('blob:')) URL.revokeObjectURL(old); };
          s.image.src = url;
          s.err.textContent = '';
        })
        .catch((e) => { if (e.name !== 'AbortError' && mine === seq) s.err.textContent = e.message; })
        .finally(() => { if (mine === seq) s.fig.classList.remove('busy'); });
    }
    drawRef();
  }
  const schedulePreviews = debounced(loadPreviews, 220);
  function drawRef() {
    const ap = P.asset?.views?.front?.approved;
    P.refBlob = ap?.blob || null;
    refFig.replaceChildren(ap ? el('button', { type: 'button', class: 'ws-mq-img checker', title: 'Click to enlarge', 'aria-label': 'Enlarge the approved front drawing',
      onclick: () => zoom(ctx, [{ blob: ap.blob }], `${P.asset.name} · Front (v${ap.version})`) }, el('img', { src: api.blobUrl(ap.blob), alt: 'The approved front drawing', draggable: 'false' }))
      : el('div', { class: 'ws-mq-img ws-mq-none' }, 'No approved front view yet'), el('figcaption', {}, ap ? `Approved front (v${ap.version})` : 'Approved front'));
  }
  // A bigger render of one view, with the same unsaved body and markers.
  function enlarge(view, name) {
    const q = query(), img = el('img', { class: 'ws-big', alt: `${name} view of the mannequin`, draggable: 'false' }), box = el('div', { class: 'ws-bigbox' }, el('span', { class: 'p-hint' }, 'Drawing…'));
    q.set('w', '900');
    let url = null;
    ctx.modal(`${P.asset.name} · ${name} view of the mannequin`, box, [{ label: 'Close', value: null }]).then(() => { if (url) URL.revokeObjectURL(url); });
    document.querySelector('#modal-root .modal-wrap:last-child .modal')?.classList.add('p-mid');
    fetch(`/api/assets/${P.asset.id}/mannequin.png?view=${view}&${q}`)
      .then(async (r) => { if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `The studio answered ${r.status}`); return r.blob(); })
      .then((blob) => { url = URL.createObjectURL(blob); img.src = url; box.replaceChildren(img); })
      .catch((e) => box.replaceChildren(el('span', { class: 'ws-warn' }, e.message)));
  }

  // ---- body controls ------------------------------------------------------------------------------------------
  function changed() {
    for (const f of paintBadges) f();
    keepDraft();
    drawState();
    schedulePreviews();
  }
  const paintBadges = [];
  function slider(label, hint, { min, max, step, get, set, unit = '' }) {
    const range = el('input', { type: 'range', min, max, step, 'aria-label': label });
    const box = el('input', { type: 'number', step, class: 'ws-num', 'aria-label': `${label}, exact value` });
    const paint = () => { const v = get(); range.value = v; box.value = fmt(v); };
    range.addEventListener('input', () => { const v = +range.value; set(v); box.value = fmt(v); changed(); });
    box.addEventListener('change', () => { const v = parseFloat(box.value); if (Number.isFinite(v) && v > 0) set(v); paint(); changed(); });
    paints.push(paint);
    return el('div', { class: 'ws-row' }, el('label', { class: 'ws-rl' }, el('span', {}, label), hint ? el('small', {}, hint) : null), range, el('span', { class: 'ws-val' }, box, unit ? el('em', {}, unit) : null));
  }
  function group(key, title, hint, rows, badge) {
    const tag = el('span', { class: 'ws-badge' });
    const d = el('details', { class: 'ws-group', open: OPEN[key] },
      el('summary', {}, el('b', {}, title), tag, hint ? el('span', { class: 'p-hint' }, hint) : null), el('div', { class: 'ws-rows' }, rows));
    d.addEventListener('toggle', () => { OPEN[key] = d.open; });
    if (badge) paintBadges.push(() => { const n = badge(); tag.textContent = n ? `${n} changed` : ''; tag.hidden = !n; });
    return d;
  }
  function buildBody() {
    paints.length = 0; paintBadges.length = 0;
    const W = () => P.work, R = () => P.rig;
    const presets = P.rig.body_presets || {};
    const shape = el('select', { 'aria-label': 'Body shape', onchange: (e) => { M.setPreset(W(), e.target.value); paintAll(); changed(); } },
      el('option', { value: '' }, 'Human'), Object.keys(presets).map((k) => el('option', { value: k }, k[0].toUpperCase() + k.slice(1))));
    const shapeNote = el('span', { class: 'p-hint' });
    const paintShape = () => { shape.value = W().preset || ''; shapeNote.textContent = presets[W().preset]?.note || 'Natural adult proportions. Move any slider to depart from them, or pick a ready-made shape.'; };
    paints.push(paintShape);
    const ears = el('input', { type: 'checkbox', 'aria-label': 'Ears on the mannequin', onchange: (e) => { M.setEars(R(), W(), e.target.checked); changed(); } });
    paints.push(() => { ears.checked = M.earsOf(R(), W()); });
    const tweaks = () => M.tweaks(W());
    bodyBox.replaceChildren(
      el('p', { class: 'p-hint' }, 'This is the guide mannequin the image model copies in every drawing of this character. Shape it here; the previews update as you go and nothing is kept until you save.'),
      el('div', { class: 'ws-shape' }, el('label', { class: 'ws-rl' }, el('span', {}, 'Shape'), el('small', {}, 'A ready-made set of proportions')), shape, shapeNote),
      group('size', 'Size', '', [
        slider('Height', 'Standing height, head top to floor', { min: 0.3, max: 2.6, step: 0.01, unit: 'm', get: () => W().height_m, set: (v) => { W().height_m = M.round(v); } }),
        slider('Head size', '1 is natural; 1.3 and up reads as cute', { min: 0.5, max: 3, step: 0.05, get: () => W().head_scale, set: (v) => { W().head_scale = M.round(v); } }),
        slider('Build', 'Width of the body: under 1 slim, over 1 broad', { min: 0.5, max: 2, step: 0.05, get: () => W().build, set: (v) => { W().build = M.round(v); } })]),
      group('lengths', 'Lengths', '1 is natural, under 1 shorter, over 1 longer', LENGTHS.map(([k, label, hint]) => slider(label, hint, { min: 0.1, max: 3, step: 0.05,
        get: () => M.lengthOf(R(), W(), k), set: (v) => M.setLength(R(), W(), k, v) })), () => tweaks().lengths),
      group('thick', 'Thickness', '1 is natural', [
        ...LEVELS.map(([label, hint], i) => slider(`Torso: ${label.toLowerCase()}`, hint, { min: 0.2, max: 3, step: 0.05, get: () => M.levelsOf(R(), W())[i], set: (v) => M.setLevel(R(), W(), i, v) })),
        slider('Chest front to back', 'Depth of the torso', { min: 0.2, max: 3, step: 0.05, get: () => M.girthOf(R(), W(), 'depth'), set: (v) => M.setGirth(R(), W(), 'depth', v) }),
        slider('Arms', '', { min: 0.2, max: 3, step: 0.05, get: () => M.girthOf(R(), W(), 'arm'), set: (v) => M.setGirth(R(), W(), 'arm', v) }),
        slider('Legs', '', { min: 0.2, max: 3, step: 0.05, get: () => M.girthOf(R(), W(), 'leg'), set: (v) => M.setGirth(R(), W(), 'leg', v) }),
        slider('Feet', 'Follows the legs until you move it', { min: 0.2, max: 3, step: 0.05, get: () => M.girthOf(R(), W(), 'foot'), set: (v) => M.setGirth(R(), W(), 'foot', v) }),
        ...['width', 'height', 'depth'].map((n, i) => slider(`Head ${n}`, i ? '' : 'Shape of the head ball', { min: 0.3, max: 3, step: 0.05, get: () => M.headOf(R(), W())[i], set: (v) => M.setHead(R(), W(), i, v) })),
        el('label', { class: 'ws-check' }, ears, el('span', {}, 'Ears on the mannequin'), el('small', {}, 'Off for the penguin and duck shapes'))], () => tweaks().thickness),
      el('div', { class: 'p-btns' }, el('button', { class: 'sm', title: 'Put every length and thickness back to the chosen shape', onclick: () => { M.resetShape(W()); paintAll(); changed(); } }, 'Reset the sliders to the shape'),
        el('span', { class: 'p-hint' }, 'Saving changes this character’s body: new reference sheets and newly cast characters follow it. Shots that already cast it keep their own copy.')));
  }
  const paintAll = () => { for (const f of paints) f(); for (const f of paintBadges) f(); };

  // ---- markers ------------------------------------------------------------------------------------------------
  function field(label, input, cls = '') { return el('label', { class: `ws-mf ${cls}` }, el('span', {}, label), input); }
  function drawMarkers() {
    mkList.replaceChildren(...(P.mkWork.length ? P.mkWork.map((m, i) => {
      const touch = () => { markersChanged(); };
      const name = el('input', { type: 'text', value: m.name, placeholder: 'e.g. neural implant', 'aria-label': 'Marker name', oninput: (e) => { m.name = e.target.value; touch(); } });
      const joint = el('select', { 'aria-label': 'Joint', onchange: (e) => { m.joint = e.target.value; touch(); } },
        joints().map((j) => el('option', { value: j, selected: j === m.joint }, jointLabel(j))));
      const at = ['Left (x)', 'Up (y)', 'Front (z)'].map((l, k) => field(l, el('input', { type: 'number', step: '0.005', value: m.at?.[k] ?? 0, class: 'ws-num', 'aria-label': `${l} offset in meters`,
        oninput: (e) => { m.at = [...(m.at || [0, 0, 0])]; m.at[k] = parseFloat(e.target.value) || 0; touch(); } }), 'ws-mf-n'));
      const size = el('input', { type: 'number', step: '0.005', min: '0.002', value: m.size, class: 'ws-num', 'aria-label': 'Size in meters', oninput: (e) => { m.size = parseFloat(e.target.value) || 0.02; touch(); } });
      const color = el('input', { type: 'color', value: /^#[0-9a-f]{6}$/i.test(m.color || '') ? m.color : '#ff00ff', 'aria-label': 'Color', oninput: (e) => { m.color = e.target.value; touch(); } });
      const remove = el('button', { class: 'sm ghost danger ws-mk-x', title: 'Remove this marker', 'aria-label': `Remove ${m.name || 'this marker'}`, onclick: () => { P.mkWork.splice(i, 1); drawMarkers(); markersChanged(); } }, '✕');
      return el('div', { class: 'ws-mk' }, el('div', { class: 'ws-mk-a' }, field('Name', name, 'ws-mf-name'), field('Joint', joint, 'ws-mf-joint'), field('Color', color, 'ws-mf-c'), remove),
        el('div', { class: 'ws-mk-b' }, ...at, field('Size (m)', size, 'ws-mf-n')));
    }) : [el('div', { class: 'ws-none' }, 'No markers yet. Add one to see it on the mannequin.')]));
  }
  function addMarker() { P.mkWork.push(M.newMarker(P.mkWork)); drawMarkers(); markersChanged(); mkList.lastElementChild?.querySelector('input')?.select(); }
  function markersChanged() { keepDraft(); drawState(); schedulePreviews(); }

  // ---- saving ---------------------------------------------------------------------------------------------------
  function drawState() {
    const b = bodyDirty(), m = mkDirty();
    bodyDirtyTag.hidden = bodyRevert.hidden = !b; bodySave.disabled = !b;
    mkDirtyTag.hidden = mkRevert.hidden = !m; mkSave.disabled = !m;
    bodyNote.hidden = !(P.staleBody && b); mkNote.hidden = !(P.staleMk && m);
  }
  function staleNote(box, what, take) {
    box.replaceChildren(`${what} was changed somewhere else (the director, perhaps) while you were editing. Saving now would replace that. `, el('button', { class: 'p-link', onclick: take }, 'Use the newer version and drop my changes'));
  }
  async function saveBody() {
    const a = P.asset;
    try {
      const out = await api.patch(`/api/assets/${a.id}`, { body: M.toSaved(P.work) });
      if (P.asset?.id === a.id) { P.saved = M.normBody(out.body); P.work = M.clone(P.saved); P.staleBody = false; paintAll(); keepDraft(); drawState(); schedulePreviews(); }
      ctx.toast(`Saved the body of “${a.name}”`, 'ok');
      ctx.refresh('assets');
    } catch (e) { ctx.toast(e.message, 'error'); }
  }
  function revertBody() { P.work = M.clone(P.saved); P.staleBody = false; paintAll(); keepDraft(); drawState(); schedulePreviews(); }
  async function saveMarkers() {
    const a = P.asset, out = M.usableMarkers(P.mkWork, joints());
    if (out.length !== P.mkWork.length) { ctx.toast('Every marker needs a name and a joint.', 'warn'); return; }
    try {
      const saved = await api.patch(`/api/assets/${a.id}`, { markers: out });
      if (P.asset?.id === a.id) { P.mkSaved = M.clone(saved.markers || []); P.mkWork = M.clone(P.mkSaved); P.staleMk = false; drawMarkers(); keepDraft(); drawState(); schedulePreviews(); }
      ctx.toast(`Saved the markers of “${a.name}”`, 'ok');
      ctx.refresh('assets');
    } catch (e) { ctx.toast(e.message, 'error'); }
  }
  function revertMarkers() { P.mkWork = M.clone(P.mkSaved); P.staleMk = false; drawMarkers(); keepDraft(); drawState(); schedulePreviews(); }

  // ---- the host's calls -----------------------------------------------------------------------------------------
  function build() {
    poseSel.replaceChildren(...poseNames().map((n) => el('option', { value: n, selected: n === POSE, title: P.rig.presets?.[n] || '' }, n.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase()))));
    if (!poseNames().includes(POSE)) POSE = 'stand';
    buildBody(); paintAll(); drawMarkers(); drawState();
    staleNote(bodyNote, 'This body', () => { revertBody(); });
    staleNote(mkNote, 'These markers', () => { revertMarkers(); });
  }
  // The item to show (a character or composite), or null to hide the panel. Called again whenever the library refreshes.
  async function set(asset) {
    if (!asset) { P.asset = null; root.hidden = true; return; }
    root.hidden = false;
    const mine = ++P.token;
    if (!P.rig) {
      try { P.rig = await loadRig(); } catch (e) { bodyBox.replaceChildren(el('div', { class: 'empty error' }, `The rig table could not be loaded: ${e.message}`)); return; }
      if (mine !== P.token) return; // another item was chosen while the table loaded
    }
    const body = M.normBody(asset.body), markers = M.clone(asset.markers || []);
    if (P.asset?.id !== asset.id) {
      const d = DRAFT.get(asset.id);
      P.asset = asset; P.saved = body; P.mkSaved = markers;
      P.work = d ? M.clone(d.body) : M.clone(body);
      P.mkWork = d ? M.clone(d.markers) : M.clone(markers);
      P.staleBody = !!d && M.canon(M.toSaved(d.baseBody)) !== M.canon(M.toSaved(body));
      P.staleMk = !!d && M.canon(d.baseMarkers) !== M.canon(markers);
      build();
      loadPreviews();
      return;
    }
    // The same item again: somebody else may have changed it.
    const bodyMoved = M.canon(M.toSaved(body)) !== M.canon(M.toSaved(P.saved)), mkMoved = M.canon(markers) !== M.canon(P.mkSaved);
    const bodyWas = bodyDirty(), mkWas = mkDirty();
    P.asset = asset;
    if (bodyMoved) { P.saved = body; if (!bodyWas) P.work = M.clone(body); else P.staleBody = true; }
    if (mkMoved) { P.mkSaved = markers; if (!mkWas) { P.mkWork = M.clone(markers); drawMarkers(); } else P.staleMk = true; }
    if (bodyMoved || mkMoved) { paintAll(); drawState(); keepDraft(); loadPreviews(); } else if (asset.views?.front?.approved?.blob !== P.refBlob) drawRef();
  }
  // The panel came on screen (a workspace was opened): draw the previews that waited.
  function activate() { if (P.pending) loadPreviews(); }
  return { set, activate };
}
