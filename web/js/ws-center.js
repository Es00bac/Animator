// The centre of a design workspace: the open item's name and description (editable), then tabs for what it has: its reference
// sheet (every item), body, rig and markers and the voice (characters), the floor plan (environments). With nothing open it explains the
// workspace and offers to describe a new item to the director.
//
// Floor-plan hook: when an environment is open, `./plan-editor.js` is imported if it exists and its
//   mount(host, { asset, api, ctx })  is called with the empty #plan-editor-host element. It may return { update(asset), destroy() };
// update is called whenever the library refreshes the asset and destroy before another environment is mounted. A missing
// module (or one that throws) leaves the placeholder, which also summarizes the saved plan.
import { api } from './api.js';
import { el } from './ui.js';
import { KIND_HINT, KIND_LABEL } from './review.js';
import { BODY_KINDS, PLAN_KINDS, WORKSPACES } from './wsdata.js';
import { mountRig } from './ws-body.js';
import { mountVoice } from './voices.js';

const field = (label, input, help) => el('label', { class: 'field' }, el('span', {}, label), input, help ? el('small', {}, help) : null);
const planSummary = (plan) => {
  if (!plan) return 'No floor plan is saved for this place yet.';
  const by = {};
  for (const e of plan.elements || []) by[e.kind] = (by[e.kind] || 0) + 1;
  const parts = Object.entries(by).map(([k, n]) => `${n} ${k}${n > 1 ? 's' : ''}`);
  const cams = (plan.cameras || []).length;
  return `Saved plan: ${(plan.size || []).join(' × ')} m${parts.length ? `, ${parts.join(', ')}` : ', empty'}${cams ? `, ${cams} camera${cams > 1 ? 's' : ''}` : ''}.`;
};

// hooks: { startNew(), byHand(), fill(text), ask(text), onTab(tab) }   (ask sends to the workspace's director at once, fill only types it)
export async function mountCenter(host, ctx, hooks) {
  const S = { ws: null, asset: null, isNew: false, tab: 'sheet', editing: null, sheetReady: false };
  const intro = el('div', { class: 'ws-intro' });
  const head = el('header', { class: 'ws-head' });
  const tabs = el('nav', { class: 'tabs ws-tabs', 'aria-label': 'Parts of this item' });
  const sheetHost = el('div', { class: 'ws-sheet' });
  const rigHost = el('div', { class: 'ws-rig-host' });
  const voiceHost = el('div', { class: 'ws-voice-host' });
  const planHost = el('div', { id: 'plan-editor-host', class: 'ws-plan-host' });
  const planCard = el('div', { class: 'ws-plan' },
    el('div', { class: 'ws-plan-head' }, el('h3', {}, 'Floor plan'), el('span', { class: 'p-hint' }, 'A top-down plan of the place: walls, rooms, streets, trees. It builds the 3D layout blocks a shot is staged in.')), planHost);
  const panes = { sheet: sheetHost, body: rigHost, voice: voiceHost, plan: planCard };
  const item = el('div', { class: 'ws-item' }, head, tabs, sheetHost, rigHost, voiceHost, planCard);
  host.replaceChildren(intro, item);
  const rig = mountRig(rigHost, ctx);
  const voice = mountVoice(voiceHost, ctx, { ask: (t) => hooks.ask?.(t) });

  // ---- the reference sheet (the same component as the Studio's Reference sheet tab) -------------------------------------------------
  async function ensureSheet() {
    if (S.sheetReady) return;
    S.sheetReady = true;
    try { await (await import('./sheet.js')).mount(sheetHost, ctx, { embedded: true }); }
    catch (e) { S.sheetReady = false; sheetHost.replaceChildren(el('div', { class: 'empty error' }, `sheet.js: ${e.message}`)); }
  }

  // ---- header ---------------------------------------------------------------------------------------------------------------------
  function drawHead(a) {
    if (S.editing === a.id) return; // never clobber an open editor
    head.replaceChildren(
      el('div', { class: 'row ws-title' }, el('h2', {}, a.name), el('span', { class: 'p-pill', title: KIND_HINT[a.kind] }, KIND_LABEL[a.kind] || a.kind), el('span', { class: 'spacer' }),
        el('button', { class: 'sm', title: 'Change the name or the description by hand', onclick: () => edit(a) }, 'Edit name and description')),
      a.description ? el('p', { class: 'ws-desc' }, a.description) : el('p', { class: 'p-hint' }, 'No description yet. Ask the director to write one, or edit it by hand.'));
  }
  function edit(a) {
    S.editing = a.id;
    const name = el('input', { value: a.name, 'aria-label': 'Name' });
    const desc = el('textarea', { rows: 6, 'aria-label': 'Description' }, a.description || '');
    const done = () => { S.editing = null; const cur = ctx.state.assets.find((x) => x.id === a.id); if (cur) drawHead(cur); };
    const save = el('button', { class: 'primary', onclick: async () => {
      if (!name.value.trim()) { ctx.toast('A name is needed', 'warn'); return; }
      try { await api.patch(`/api/assets/${a.id}`, { name: name.value.trim(), description: desc.value.trim() }); ctx.toast('Saved', 'ok'); S.editing = null; await ctx.refresh('assets'); }
      catch (e) { ctx.toast(e.message, 'error'); }
    } }, 'Save');
    head.replaceChildren(el('div', { class: 'form ws-edit' }, field('Name', name), field('Description', desc, 'The director and Codex both read this. Saving does not redraw anything: redraw a view afterwards.'),
      el('div', { class: 'p-btns' }, save, el('button', { class: 'ghost', onclick: done }, 'Cancel'))));
    name.focus();
  }

  // ---- tabs -----------------------------------------------------------------------------------------------------------------------
  const tabsFor = (a) => [['sheet', 'Reference sheet'], ...(BODY_KINDS.includes(a.kind) ? [['body', 'Body & rig'], ['voice', 'Voice']] : []), ...(PLAN_KINDS.includes(a.kind) ? [['plan', 'Floor plan']] : [])];
  function drawTabs(a) {
    const list = tabsFor(a);
    if (!list.some(([k]) => k === S.tab)) S.tab = 'sheet';
    tabs.hidden = list.length < 2;
    tabs.replaceChildren(...list.map(([k, label]) => el('button', { class: k === S.tab ? 'active' : '', 'aria-current': k === S.tab ? 'page' : null, onclick: () => pick(k) }, label)));
    for (const [k, node] of Object.entries(panes)) node.hidden = k !== S.tab || !list.some(([x]) => x === k);
  }
  function pick(tab) {
    if (tab === S.tab) return;
    S.tab = tab;
    hooks.onTab?.(tab);
    paint();
  }

  // ---- the floor-plan area ------------------------------------------------------------------------------------------------------
  let planMod; // undefined: not tried yet; null: there is no editor; else the module
  let plan = { id: null, state: 'none', handle: null };
  function placeholder(a, problem) {
    planHost.replaceChildren(el('div', { class: 'ws-plan-ph' },
      el('b', {}, 'The floor-plan editor is not installed yet'),
      el('p', {}, 'When it is, you will draw the plan here and the director will stage shots from it. Until then the director can sketch a plan for you from the conversation on the right.'),
      problem ? el('p', { class: 'ws-warn' }, `The editor could not start: ${problem}`) : null,
      el('p', { class: 'p-hint' }, planSummary(a.plan)),
      el('button', { class: 'sm', onclick: () => hooks.fill?.(`Sketch a floor plan for ${a.name}: walls, rooms, props and a few named camera positions. `) }, 'Ask the director to sketch it')));
  }
  async function mountPlan(a) {
    if (plan.id === a.id) { // this environment is already mounted, loading or showing the placeholder
      if (plan.state === 'ready') plan.handle.update?.(a);
      else if (plan.state === 'none') placeholder(a);
      else if (plan.state === 'failed') placeholder(a, plan.problem);
      return;
    }
    plan.handle?.destroy?.();
    plan = { id: a.id, state: 'loading', handle: null };
    if (planMod === undefined) planMod = await import('./plan-editor.js').catch(() => null);
    if (plan.id !== a.id) return; // another item was chosen while the module loaded
    if (!planMod || typeof planMod.mount !== 'function') { plan.state = 'none'; placeholder(a); return; }
    planHost.replaceChildren();
    try { plan.handle = (await planMod.mount(planHost, { asset: a, api, ctx })) || {}; plan.state = 'ready'; }
    catch (e) { console.error('plan-editor.js', e); plan.state = 'failed'; plan.problem = e.message; placeholder(a, e.message); }
  }

  // ---- what to show -------------------------------------------------------------------------------------------------------------
  function drawIntro() {
    const W = WORKSPACES[S.ws];
    if (!W) { intro.replaceChildren(); return; }
    if (S.loading) { intro.replaceChildren(el('div', { class: 'ws-intro-box' }, el('p', { class: 'p-hint' }, 'Loading the library…'))); return; }
    const any = ctx.state.assets.some((a) => W.kinds.includes(a.kind));
    intro.replaceChildren(el('div', { class: 'ws-intro-box' },
      el('h2', {}, S.isNew ? `New ${W.one}` : W.label),
      el('p', {}, S.isNew ? `Tell the director about it in the conversation on the right, in your own words. When it creates the ${W.one}, it opens here.` : any ? `Choose a ${W.one} in the list, or describe a new one to the director.` : `There is no ${W.one} yet. Describe one to the director and it will make it.`),
      el('p', { class: 'p-hint' }, W.intro),
      el('p', { class: 'p-hint ws-example' }, W.example),
      el('div', { class: 'p-btns' }, S.isNew ? null : el('button', { class: 'primary', onclick: () => hooks.startNew() }, `New ${W.one}`),
        el('button', { class: 'ghost', title: 'A form instead of a conversation', onclick: () => hooks.byHand() }, 'Add it by hand…'))));
  }
  function paint() {
    const a = S.asset;
    intro.hidden = !!a;
    item.hidden = !a;
    if (!a) { drawIntro(); rig.set(null); return; }
    drawHead(a);
    drawTabs(a);
    if (S.tab === 'sheet') ensureSheet();
    rig.set(BODY_KINDS.includes(a.kind) ? a : null);
    if (S.tab === 'body') rig.activate();
    if (S.tab === 'voice') voice.show(a);
    if (PLAN_KINDS.includes(a.kind) && S.tab === 'plan') mountPlan(a);
  }
  return {
    // state: { ws, asset (the document or null), isNew, tab, loading }
    show(state) {
      if (S.asset?.id !== state.asset?.id) { S.editing = null; host.scrollTop = 0; } // a different item starts at its top
      Object.assign(S, state);
      paint();
    },
  };
}
