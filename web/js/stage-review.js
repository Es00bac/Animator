// Reviewing a drawing where it sits (docs/design.md "Reviewing in the shot"): the Composite view shows the drawings waiting for review
// in place, exactly where they will be once approved (review-model.js withCandidates hands them to the compositor as drawings of their
// layers, so placement, registration, holds and carry are the approved ones'), each with a thin outline and an "In review" chip; the
// review bar above the picture speaks for the one on screen; "Needs changes" says what is wrong and what to do about it. The region
// tool (stage-region.js) marks a part to redraw, and stage-place.js moves or resizes a drawing. Nothing here decides anything: every
// button is a studio route, so the review policy and the person's role are the studio's, as for the Review tab.
// Dev hooks for screenshots: #region (open the region tool on what is shown, with a mark painted), #place (open the placement tool).
import { el } from './ui.js';
import { api } from './api.js';
import { applyM } from './compositor-hit.js';
import { blobUrl } from './compositor.js';
import * as RM from './review-model.js';
import { createRegion } from './stage-region.js';
import { createPlace } from './stage-place.js';
import { showMenu } from './timeline-pop.js';
import { afterChange, ask, gotoShot, policyOf, seesButton, POLICY } from './review.js';

const NS = 'http://www.w3.org/2000/svg';
const sv = (tag, attrs = {}) => { const n = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v); return n; };
const f1 = (v) => Math.round(v * 10) / 10;
const store = {
  get(k, d) { try { const v = localStorage.getItem(`animator.stage.${k}`); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(`animator.stage.${k}`, JSON.stringify(v)); } catch { /* storage unavailable */ } },
};
const typing = (e) => {
  const t = e.target, tag = t?.tagName;
  if (!tag) return false;
  if (tag === 'TEXTAREA' || tag === 'SELECT' || t.isContentEditable) return true;
  return tag === 'INPUT' && !['range', 'checkbox', 'radio', 'button'].includes(t.type);
};
const modalOpen = () => (document.getElementById('modal-root')?.children.length || 0) > 0;

// host: {view() -> the stage viewport, geo() -> {x, y, s}, comp, redraw(), selectedCel(shot)}
export function createReview(ctx, host) {
  const R = { cands: [], show: store.get('candidates', true) !== false, before: null, cur: null, shown: [], pick: null, want: null, flashUntil: 0, rep: null, moved: null,
    sig: '', sigTool: '', sigQuad: '', busy: false, again: false };
  const frac = new Map();   // blob -> [x0, y0, x1, y1]: what a drawing draws, as fractions of its window

  // ---- The overlay on the picture: outlines, chips, and the tools' own layers ------------------------------------------------------
  const svg = sv('svg', { class: 'stg-rv', 'aria-hidden': 'true' });
  const chips = el('div', { class: 'stg-rv-chips' });
  const env = { R, entryFor: (t) => entryFor(t), sizeOf: (blob) => sizeOf(blob), contentOf: (blob) => contentOf(blob), done: () => settle(), closed: () => { R.restore?.(); R.restore = null; } };
  const region = createRegion(ctx, host, env);
  const place = createPlace(ctx, host, { ...env, moved: (m) => { R.moved = m; host.redraw(); } });
  const layer = el('div', { class: 'stg-rv-layer' }, svg, chips, region.canvas, place.svg, region.panel, place.panel);

  // ---- The toolbar buttons and the review bar --------------------------------------------------------------------------------------
  const bar = el('div', { class: 'stg-rvbar', role: 'region', 'aria-label': 'Review' });
  const candBtn = el('button', { type: 'button', class: 'stg-btn tog', title: 'Show the drawings waiting for review in place, where they will sit once approved, with an outline and an “In review” chip, in the picture and in playback. Off: the picture shows approved drawings only.', onclick: () => { R.show = !R.show; store.set('candidates', R.show); R.before = null; R.sig = ''; changed(); } });
  const fixBtn = el('button', { type: 'button', class: 'stg-btn', title: 'Fix the drawing of the selected character (or the one waiting for review): mark a part to redraw, or move or resize it in the shot.', onclick: () => {
    const r = fixBtn.getBoundingClientRect(), t = targetOf();
    showMenu([{ label: 'Edit only a part…', hint: 'mark it, say what changes; the rest stays exactly as it is', disabled: !t, run: () => editPart() },
      { label: 'Move or resize the drawing…', hint: 'it is right but sits in the wrong place in the shot', disabled: !t, run: () => movePart() },
      { note: t ? `${t.who || 'The drawing'} at frame ${t.frame}${t.kind === 'candidate' ? ' (waiting for review)' : ''}. Marking a part also offers matching its colours to the character sheet and taking it from another frame.` : 'Select a character whose drawing is on the picture first.' }],
    r.left, r.bottom + 4, 'Fix a drawing');
  } }, 'Fix a drawing ▾');

  const sig = () => JSON.stringify([R.show, R.cands.length, !!targetOf(), region.active(), place.active()]);
  function paintToolbar() {
    const s = sig();
    if (s === R.sigTool) return;
    R.sigTool = s;
    candBtn.classList.toggle('on', R.show); candBtn.setAttribute('aria-pressed', String(R.show));
    candBtn.textContent = R.cands.length ? `In review (${R.cands.length})` : 'In review';
    fixBtn.disabled = region.active() || place.active();
  }

  // ---- What a drawing draws (to outline it where its pixels are, not its whole window) ----------------------------------------------
  const sizeOf = (blob) => { const e = host.comp.load(blobUrl(blob)); return e.state === 'ready' ? [e.img.naturalWidth, e.img.naturalHeight] : null; };
  function contentOf(blob) {
    if (frac.has(blob)) return frac.get(blob);
    const e = host.comp.load(blobUrl(blob));
    if (e.state !== 'ready' || !e.img.naturalWidth) return null;
    const k = Math.min(1, 192 / Math.max(e.img.naturalWidth, e.img.naturalHeight)), w = Math.max(1, Math.round(e.img.naturalWidth * k)), h = Math.max(1, Math.round(e.img.naturalHeight * k));
    const c = document.createElement('canvas'); c.width = w; c.height = h;
    const g = c.getContext('2d', { willReadFrequently: true });
    g.drawImage(e.img, 0, 0, w, h);
    let x0 = w, y0 = h, x1 = -1, y1 = -1;
    try {
      const d = g.getImageData(0, 0, w, h).data;
      for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) if (d[(y * w + x) * 4 + 3] > 20) { if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y; }
    } catch { /* a picture the browser will not read: the whole window */ }
    const out = x1 < 0 ? [0, 0, 1, 1] : [x0 / w, y0 / h, (x1 + 1) / w, (y1 + 1) / h];
    frac.set(blob, out);
    return out;
  }

  // ---- Candidates: fetched, and handed to the compositor ----------------------------------------------------------------------------
  async function refresh() {
    if (R.busy) { R.again = true; return; }
    R.busy = true;
    try {
      do {
        R.again = false;
        const id = ctx.state.shot?.id;
        let list = [];
        if (id) { try { list = await api.get(`/api/shots/${id}/candidates`); } catch (e) { console.error(e); list = null; } }
        if (list && ctx.state.shot?.id === id) { R.cands = list; ctx.state.candidates = list; ctx.emit('candidates', list); changed(); }
        else if (!id) { R.cands = []; ctx.state.candidates = []; ctx.emit('candidates', []); changed(); }
      } while (R.again);
    } finally { R.busy = false; }
  }
  let timer = 0;
  const refreshSoon = () => { clearTimeout(timer); timer = setTimeout(refresh, 40); };

  function changed() {
    if (R.before && !R.cands.some((c) => c.job_id === R.before)) R.before = null;
    if (R.want) { const c = R.cands.find((x) => x.job_id === R.want); if (c) { R.pick = c.job_id; R.want = null; R.flashUntil = Date.now() + 1800; } }
    if (R.show && R.cands.length) host.comp.preload(ctx.state.shot, R.cands.flatMap((c) => [{ blob: c.blob }, ...(c.base?.blob ? [{ blob: c.base.blob }] : [])]));   // (and what Compare would show, so it does not flash)
    R.sig = ''; R.sigTool = '';
    paintToolbar();
    host.redraw();
  }
  // The drawings the compositor draws: the approved ones, with the candidates standing in their frames; and the shot, with the background plates
  // waiting for review on their layers.
  const drawings = (list) => RM.withCandidates(list, R.cands, { show: R.show, before: R.before, moved: R.moved });
  const plates = (shot) => RM.withPlates(shot, R.cands, { show: R.show, before: R.before });

  // ---- After each render: which candidate the picture shows, its outline and chip, the bar -----------------------------------------
  function update(rep, shot, f) {
    R.rep = rep;
    const shown = RM.shownAt(shot, ctx.state.drawings, R.cands, f, R.show);
    R.shown = shown;
    if (R.pick && !shown.some((s) => s.cand.job_id === R.pick)) R.pick = null;
    const sel = ctx.state.selection;
    R.cur = shown.find((s) => s.cand.job_id === R.pick) || shown.find((s) => s.layer.id === sel.layerId || (sel.castId && s.layer.cast_id === sel.castId)) || shown[0] || null;
    if (region.active() && !stillThere(region.target())) region.close('The picture moved on, so the marked part was put away.');
    if (place.active() && !stillThere(place.target())) place.close(false);
    outline(rep, f);
    region.paint(rep);
    place.paint(rep);
    paintBar();
    paintToolbar();
    if (R.dev) R.dev();
  }
  const stillThere = (t) => !!t && (t.kind === 'candidate' ? R.shown.some((s) => s.cand.job_id === t.job_id) : !!R.rep?.layers.find((l) => l.id === t.layer_id && l.frame === t.frame));

  // The report entry of the layer showing a target, with its matrix: where the drawing is on the picture now.
  function entryFor(t) {
    const rep = R.rep;
    if (!rep || !t) return null;
    return rep.layers.find((l) => l.id === t.layer_id && l.frame === t.frame && l.place && (t.kind !== 'candidate' || l.candidate === t.job_id || R.before === t.job_id)) || null;
  }

  function outline(rep, f) {
    const g = host.geo(), kids = [], chipEls = [];
    const flash = Date.now() < R.flashUntil;
    for (const { cand: c, held } of R.show ? R.shown : []) {
      const before = R.before === c.job_id, plate = RM.isPlate(c);
      let e = rep.layers.find((l) => l.id === c.layer_id && l.place && !l.blank && (plate || l.candidate === c.job_id || (before && l.frame === c.frame)));
      // "Before" a drawing that replaces nothing: where it would be, dashed (the layer's own matrix puts a window of the frame on the picture)
      const ghost = !e && before && !c.base && !plate && rep.layers.find((l) => l.id === c.layer_id && l.place && l.place.fit === 1 && !l.blank);
      if (!e && !ghost) continue;
      e = e || ghost;
      const blob = before ? (c.base?.blob || c.blob) : c.blob;   // (a plate fills its box; a camera-mapped one, the frame it is seen in)
      const cf = (!plate && blob && contentOf(blob)) || [0, 0, 1, 1], box = ghost ? c.placement : e.place.box;
      const pts = [[cf[0], cf[1]], [cf[2], cf[1]], [cf[2], cf[3]], [cf[0], cf[3]]].map(([u, v]) => applyM(e.M, box[0] + u * box[2], box[1] + v * box[3])).map(([x, y]) => [g.x + x * g.s, g.y + y * g.s]);
      const p = pts.map((q) => `${f1(q[0])},${f1(q[1])}`).join(' ');
      const cur = R.cur?.cand.job_id === c.job_id;
      kids.push(sv('polygon', { class: `rv-quad under${cur ? ' cur' : ''}`, points: p }), sv('polygon', { class: `rv-quad${cur ? ' cur' : ''}${before ? ' before' : ''}${flash && cur ? ' flash' : ''}`, points: p }));
      const x = Math.min(...pts.map((q) => q[0])), y = Math.min(...pts.map((q) => q[1]));
      chipEls.push(el('button', { type: 'button', class: `stg-rv-chip${cur ? ' cur' : ''}${before ? ' before' : ''}`, style: { left: `${f1(x)}px`, top: `${f1(Math.max(2, y - 24 < g.y + 30 ? y + 4 : y - 24))}px` },
        title: before ? (ghost ? 'Nothing was drawn here before: the dashed box is where the drawing waiting for review goes. Press Compare to see it.' : 'This is the picture as it was, before the one waiting for review. Press Compare to see the new one.') : `Waiting for review: ${RM.headline(c)}${held ? ` (held from frame ${c.frame})` : ''}. Click to review this one.`,
        onpointerdown: (ev) => ev.stopPropagation(), onclick: (ev) => { ev.stopPropagation(); R.pick = c.job_id; R.sig = ''; host.redraw(); } },
      el('i', {}), before ? (ghost ? 'Before · nothing here' : 'Before') : 'In review', held ? el('small', {}, `from f${c.frame}`) : null));
    }
    const s = kids.map((k) => k.getAttribute('points') + k.getAttribute('class')).join('|') + chipEls.map((c) => c.className + c.style.left + c.style.top + c.textContent).join('|');
    if (s === R.sigQuad) return;
    R.sigQuad = s;
    svg.replaceChildren(...kids);
    chips.replaceChildren(...chipEls);
  }

  // ---- The bar: what is on the picture, and what can be done about it ----------------------------------------------------------------
  function paintBar() {
    const c = R.cur?.cand || null, n = R.cands.length;
    const steps = RM.latest(R.cands), next = RM.around(steps, 1, ctx.state.frame, c?.job_id), prev = RM.around(steps, -1, ctx.state.frame, c?.job_id);
    const tool = region.active() ? 'region' : place.active() ? 'place' : '';
    const s = JSON.stringify([c && [c.job_id, c.blob, c.placement, c.feedback?.length, R.cur?.held], R.before, n, next?.job_id, prev?.job_id, tool, R.show, ctx.state.overview?.settings?.review_policy]);
    if (s === R.sig) return;
    R.sig = s;
    const stepper = n ? el('div', { class: 'stg-rv-nav', title: 'The drawings waiting for review in this shot, in frame order' },
      el('button', { type: 'button', class: 'stg-btn sm', disabled: !prev, title: 'Previous drawing waiting for review ( [ )', onclick: () => jump(prev) }, '◀'),
      el('span', {}, c ? `${steps.findIndex((x) => x.job_id === c.job_id) + 1} of ${steps.length}` : `${steps.length} waiting`),
      el('button', { type: 'button', class: 'stg-btn sm', disabled: !next, title: 'Next drawing waiting for review ( ] )', onclick: () => jump(next) }, '▶')) : null;
    if (!c) {
      bar.className = 'stg-rvbar idle';
      bar.replaceChildren(el('span', { class: 'stg-rv-idle' }, n ? (R.show ? `${n === 1 ? 'A drawing waits' : `${n} drawings wait`} for review in this shot: step to ${n === 1 ? 'it' : 'one'} to see it in place.` : `${n} drawing${n === 1 ? '' : 's'} waiting for review ${n === 1 ? 'is' : 'are'} hidden: turn on “In review” to see ${n === 1 ? 'it' : 'them'} in place.`) : 'Nothing is waiting for review in this shot. A new drawing shows here, in place, the moment it is ready.'), el('span', { class: 'spacer' }), ...(stepper ? [stepper] : []));   // (replaceChildren would print a null as the text "null")
      return;
    }
    bar.className = `stg-rvbar${tool ? ' busy' : ''}`;
    const pol = policyOf(ctx, c.review_class), plate = RM.isPlate(c), it = plate ? 'plate' : 'drawing';
    const said = c.type === 'edit' && c.note ? c.note : (c.feedback || []).slice(-1)[0]?.text;
    const bt = (label, title, fn, cls = '') => el('button', { type: 'button', class: `stg-btn ${cls}`, title, disabled: !!tool, onclick: fn }, label);
    bar.replaceChildren(
      el('div', { class: 'stg-rv-top' },
        el('span', { class: 'p-pill stg-rv-pill', title: plate ? 'This background plate is not approved yet. It is shown on its layer as it will be once you approve it.' : 'This drawing is not approved yet. It is shown here where it will sit once you approve it.' }, el('i', { class: 'status-dot st-review' }), 'In review'),
        el('span', { class: 'stg-rv-what' }, el('b', {}, RM.headline(c)), el('span', { class: 'muted' }, ` · ${R.cur.held ? `held from frame ${c.frame} · ` : ''}${c.type === 'edit' ? 'only the marked part changed · ' : ''}${plate && c.projection ? 'pinned in 3D, seen through the camera · ' : ''}attempt ${c.attempt || 1} · asked by ${c.by || 'someone'} · ${POLICY[pol] || pol}`),
          said ? el('span', { class: 'stg-rv-said', title: c.type === 'edit' ? 'What you asked for' : 'What you said was wrong' }, `${c.type === 'edit' ? 'You asked' : 'You said'}: “${said}”`) : null),
        el('span', { class: 'spacer' }), stepper),
      el('div', { class: 'stg-rv-acts' },
        bt('Approve (A)', `Use this ${it} as the approved one. The review policy decides who may approve it, as in the Review tab.`, () => approve(c), 'primary'),
        bt('Needs changes… (N)', plate ? 'Say what is wrong, then choose: paint it again, or ask the director.' : 'Say what is wrong, then choose: edit only a part, redraw it, move or resize it, or ask the director.', () => needsChanges(c)),
        bt('Redraw', `Reject this ${it} and ask for a new attempt; you say what to change.`, () => needsChanges(c, 'redraw')),
        bt('Reject', `Throw this ${it} away without asking for another. Whatever was approved here before stays exactly as it is.`, () => reject(c), 'danger'),
        plate ? null : bt('Edit a part (E)', 'Mark the part that is wrong; only that part is redrawn, everything else stays exactly as it is.', () => editPart(c)),
        plate ? null : bt('Move or resize', 'The drawing is right but sits in the wrong place or at the wrong size in the shot: drag it where it belongs.', () => movePart(c)),
        bt(R.before === c.job_id ? 'Showing: before' : 'Compare (C)', `Flip ${plate ? 'the layer' : 'this spot'} between the new ${it} and ${c.base ? (c.type === 'edit' ? 'the picture it was made from' : plate ? 'the current background' : 'the current drawing') : 'what the layer showed here before'}, in place.`, () => compare(c), R.before === c.job_id ? 'on' : ''),
        seesButton(ctx, { id: c.job_id }, { label: 'What the model sees', cls: 'stg-btn' })));
  }
  function jump(c) {
    if (!c) return;
    R.pick = c.job_id; R.before = null; R.flashUntil = Date.now() + 1500; R.sig = '';
    if (ctx.state.playing) { ctx.state.playing = false; ctx.emit('playing', false); }
    ctx.showTab('center', 'stage');
    if (ctx.state.frame !== c.frame) ctx.setFrame(c.frame); else host.redraw();
  }

  // ---- Doing things ------------------------------------------------------------------------------------------------------------------
  const fail = (e) => ctx.toast(e.message || String(e), 'error', 6000);
  async function approve(c) {
    try { await api.post(`/api/jobs/${c.job_id}/approve`, { note: '' }); ctx.toast(`Approved: ${c.title}`, 'ok'); R.before = null; await afterChange(ctx); await Promise.all([ctx.refresh('drawings'), ctx.refresh('frames')]); await refresh(); } catch (e) { fail(e); }
  }
  async function reject(c) {
    try { await api.post(`/api/jobs/${c.job_id}/reject`, { note: '' }); ctx.toast(`Rejected: ${c.title}`, 'ok'); R.before = null; await afterChange(ctx); await refresh(); } catch (e) { fail(e); }
  }
  function compare(c) { R.before = R.before === c.job_id ? null : c.job_id; R.sig = ''; host.redraw(); }

  // "Needs changes": the person's words, then what should happen. The words are kept on the job whatever is chosen.
  async function needsChanges(c, preset = 'edit') {
    const plate = RM.isPlate(c), it = plate ? 'plate' : 'drawing';   // (a plate is painted again whole: no part edits, no moving)
    if (plate && (preset === 'edit' || preset === 'place')) preset = 'redraw';
    const words = el('textarea', { rows: 3, 'data-fk': 'needs-words', placeholder: plate ? 'What is wrong? e.g. “the street should run downhill, and the shop signs are too bright”' : 'What is wrong? e.g. “her hand is too big and the sleeve lost its cuff”' }, '');
    let choice = preset;
    const radios = RM.NEEDS.filter(([k]) => !plate || k === 'redraw' || k === 'director').map(([k, label, hint]) => el('label', { class: 'stg-need' }, el('input', { type: 'radio', name: 'need', value: k, checked: k === preset, onchange: () => { choice = k; } }), el('span', {}, el('b', {}, plate && k === 'redraw' ? 'Paint it again' : label), el('small', {}, plate && k === 'redraw' ? 'Reject this plate and ask for a new one, with your words as the correction.' : hint))));
    const body = el('div', { class: 'form' }, el('p', { class: 'p-hint' }, `${RM.headline(c)}. Say what is wrong in your own words, then choose what should happen. Your words stay with this ${it}.`), words, el('div', { class: 'stg-needs' }, radios));
    const v = await ask(ctx, `This ${it} needs changes`, body, () => { if (!words.value.trim()) { ctx.toast('Say what is wrong first.', 'warn'); words.focus(); return undefined; } return { text: words.value.trim(), action: choice }; }, 'Go on', true);
    if (!v) return;
    try {
      await api.post(`/api/jobs/${c.job_id}/feedback`, { text: v.text, action: v.action });   // kept on the job, whatever is chosen
      if (v.action === 'edit') { R.pick = c.job_id; editPart(c, v.text); return; }
      if (v.action === 'place') { movePart(c); return; }
      if (v.action === 'redraw') {
        await api.post(`/api/jobs/${c.job_id}/reject`, { note: v.text, regenerate: true });
        ctx.toast(`Rejected, and a new attempt is queued: ${c.title}`, 'ok'); await afterChange(ctx); await refresh(); return;
      }
      await askDirector(c, v.text);
    } catch (e) { fail(e); }
  }
  // A note on that frame through the usual notes, and the director asked to decide what to do about it.
  async function askDirector(c, text) {
    const note = await api.post('/api/notes', { shot_id: ctx.state.shot.id, frame: c.frame, layer_id: c.layer_id, drawing_id: c.drawing_id, job_id: c.job_id, verdict: 'fix', text });
    await ctx.refresh('notes');
    ctx.select('noteId', note.id);
    let sent = false;
    try { sent = await (await import('./director.js')).sendToDirector(`Please look at my note ${note.id} on frame ${c.frame} of this shot: the drawing of ${c.who || 'the character'} that is waiting for review (job ${c.job_id}) needs changes: ${text}. Decide what to do (redraw only the part with job_redraw and a region, redraw it all, or something else) and tell me.`); } catch (e) { console.error(e); }
    ctx.toast(sent ? 'Note added, and the director has it' : 'Note added. The director could not be asked just now; it will see the note on its next turn.', sent ? 'ok' : 'warn', 5000);
    if (sent) ctx.showTab('right', 'director');
  }

  // The drawing a tool works on: a candidate (the one given, else the one on screen), or the approved drawing of the selected character.
  // {kind: 'candidate' | 'drawing', job_id (the job to ask the studio about), drawing_id, layer_id, frame, blob, placement, who, shot_id}
  function targetOf(c = null) {
    const x = c || (RM.isPlate(R.cur?.cand) ? null : R.cur?.cand);   // (a plate is not a drawing to mark a part of or move)
    if (RM.isPlate(x)) return null;
    if (x) return { kind: 'candidate', job_id: x.job_id, drawing_id: x.drawing_id, layer_id: x.layer_id, frame: x.frame, blob: x.blob, placement: x.placement, who: x.who, shot_id: ctx.state.shot?.id };
    const shot = ctx.state.shot, rep = R.rep;
    if (!shot || !rep) return null;
    const cel = host.selectedCel(shot);
    const e = cel && rep.layers.find((l) => l.id === cel.id && l.source === 'drawing' && l.place && !l.candidate);
    const d = e && (ctx.state.drawings || []).find((y) => y.layer_id === cel.id && y.frame === e.frame && y.blob);
    if (!d) return null;
    return { kind: 'drawing', job_id: d.approved_job || d.job_id, drawing_id: d.id, layer_id: d.layer_id, frame: d.frame, blob: d.blob, placement: d.placement, who: shot.cast.find((m) => m.layer_id === cel.id)?.name || cel.name, shot_id: shot.id };
  }
  function editPart(c = null, text = '') {
    const t = targetOf(c);
    if (!t) { ctx.toast('Select a character (or open a drawing waiting for review) first: the part to change is marked on its drawing.', 'warn', 5000); return; }
    if (ctx.state.playing) { ctx.state.playing = false; ctx.emit('playing', false); }
    place.close(false); region.open(t, { text }); R.sig = ''; paintBar(); paintToolbar();
    R.restore = focusOn(t);   // the drawing fills the picture, so the part can be marked with care; closing the tool puts the view back
  }
  function focusOn(t) {
    const e = entryFor(t);
    if (!e || !host.focusBox) return null;
    const cf = contentOf(t.blob) || [0, 0, 1, 1], box = e.place.box;
    const pts = [[cf[0], cf[1]], [cf[2], cf[1]], [cf[2], cf[3]], [cf[0], cf[3]]].map(([u, v]) => applyM(e.M, box[0] + u * box[2], box[1] + v * box[3]));
    return host.focusBox([Math.min(...pts.map((p) => p[0])), Math.min(...pts.map((p) => p[1])), Math.max(...pts.map((p) => p[0])), Math.max(...pts.map((p) => p[1]))], 310);
  }
  function movePart(c = null) {
    const t = targetOf(c);
    if (!t) { ctx.toast('Select a character (or open a drawing waiting for review) first.', 'warn', 5000); return; }
    if (ctx.state.playing) { ctx.state.playing = false; ctx.emit('playing', false); }
    region.close(); place.open(t); R.sig = ''; paintBar(); paintToolbar();
  }
  // A tool made its change (or none): let the studio's answer replace what was shown while it was being made.
  async function settle() {
    R.sig = ''; R.sigTool = '';
    await Promise.all([refresh(), ctx.refresh('drawings'), ctx.refresh('jobs'), ctx.refresh('frames')]);
    R.moved = null; host.redraw(); paintBar(); paintToolbar();
  }

  // "See it in the shot" (the Review tab's button): the shot at that frame, the Composite tab, the drawing in place.
  async function see(job) {
    if (!job?.shot_id) return;
    R.want = job.id; R.before = null; R.show = true; store.set('candidates', true);
    await gotoShot(ctx, job.shot_id, job.frame ?? null);
    ctx.showTab('center', 'stage');
    if (job.frame != null && ctx.state.frame !== job.frame) ctx.setFrame(job.frame);
    await refresh();
  }

  // ---- Keys: A approve, E edit a part, N needs changes, C compare, [ and ] the previous and next drawing waiting ----------------------
  document.addEventListener('keydown', (e) => {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || typing(e) || modalOpen() || !ctx.state.shot) return;
    if (!host.view().offsetParent || region.active() || place.active()) return;
    const k = e.key.toLowerCase(), c = R.cur?.cand;
    const step = (dir) => { const x = RM.around(RM.latest(R.cands), dir, ctx.state.frame, c?.job_id); if (x) jump(x); else ctx.toast(dir > 0 ? 'That was the last drawing waiting for review.' : 'That was the first drawing waiting for review.', 'info', 1800); };
    if (k === '[' || k === ']') { if (!R.cands.length) return; step(k === ']' ? 1 : -1); }
    else if (!c) return;
    else if (k === 'a') approve(c);
    else if (k === 'e') { if (RM.isPlate(c)) ctx.toast('A background plate is painted again whole: press N to say what is wrong with it.', 'info', 3500); else editPart(c); }
    else if (k === 'n') needsChanges(c);
    else if (k === 'c') compare(c);
    else return;
    e.preventDefault(); e.stopImmediatePropagation();   // (the Review tab's own A would approve another drawing)
  }, true);

  // ---- Live: the studio's events and the timeline ---------------------------------------------------------------------------------------------
  ctx.on('event', async (ev) => {
    const t = ev.type || '', id = ctx.state.shot?.id;
    if (!id || ev.data?.shot_id !== id) return;
    // An approval turns a candidate into the drawing: fetch the drawings before the list shrinks, or the frame flickers back for a moment.
    if (t === 'job.approved' || t.startsWith('drawings.')) { try { await ctx.refresh('drawings'); } catch (e) { console.error(e); } }
    if (t.startsWith('job.') || t.startsWith('drawings.')) refreshSoon();
  });
  ctx.on('shot', () => { R.before = null; R.pick = null; R.moved = null; R.sig = ''; refreshSoon(); });
  ctx.on('drawings', () => { R.sig = ''; });
  ctx.on('frame', () => { R.before = null; });
  ctx.on('overview', () => { R.sig = ''; });
  ctx.on('review-cell', ({ job_id: id }) => { ctx.showTab('center', 'stage'); R.pick = id; R.before = null; R.flashUntil = Date.now() + 1500; R.sig = ''; host.redraw(); });   // an "In review" frame was clicked on the timeline
  ctx.seeInShot = see;

  const hp = new URLSearchParams(location.hash.slice(1));
  if (hp.has('region') || hp.has('place')) {   // screenshots: open a tool on the first drawing there is to work on, with a mark painted
    let done = false;
    R.dev = () => {
      const t = !done && targetOf();
      if (!t || !sizeOf(t.blob)) return;
      done = true;
      setTimeout(() => { if (hp.has('place')) movePart(); else { editPart(null, 'Open the hand and turn the palm toward us'); region.demo?.(); } }, 200);
    };
  }
  paintToolbar();
  paintBar();

  return { layer, bar, buttons: [candBtn, fixBtn], drawings, plates, update, see, refresh, state: R, active: () => region.active() || place.active(), region, place, targetOf };
}
