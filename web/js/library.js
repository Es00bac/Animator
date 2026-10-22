// Library (left tab): every character, outfit, prop and place the studio can draw from.
// Pick one to see its reference sheet; the card shows how far the sheet is and what is still being drawn.
// A design workspace mounts the same list for its own kinds: mount(container, ctx, { kinds, embedded, newLabel, onNew, search, empty }).
import { api } from './api.js';
import { el } from './ui.js';
import { KIND_HINT, KIND_LABEL, PENDING, afterChange, ask, debounced, img, policyOf, viewLabel } from './review.js';
import { importPicture, missingViews, requestViews } from './sheet.js';

const KINDS = ['character', 'outfit', 'accessory', 'prop', 'furniture', 'architecture', 'environment', 'style', 'composite'];
const PLURAL = { character: 'Characters', outfit: 'Outfits', accessory: 'Accessories', prop: 'Props', furniture: 'Furniture', architecture: 'Architecture',
  environment: 'Environments', style: 'Styles', composite: 'Composites' };
const EXAMPLE = {
  character: 'e.g. Bob, late 30s, tall and lanky, messy brown hair, kind tired eyes',
  outfit: 'e.g. navy school uniform: blazer, pleated skirt, red ribbon', accessory: 'e.g. round gold glasses with thin frames',
  prop: 'e.g. a chipped white coffee mug', furniture: 'e.g. a worn leather armchair', architecture: 'e.g. 1960s concrete apartment block with balconies',
  environment: 'e.g. a city rooftop at dusk with water tanks and warm window lights', style: 'e.g. late-90s TV anime: soft pastel shading, thin outlines',
};
const isPerson = (a) => a.kind === 'character' || a.kind === 'composite';
const field = (label, input, help) => el('label', { class: 'field' }, el('span', {}, label), input, help ? el('small', {}, help) : null);
const num = (value, step = 0.05) => el('input', { type: 'number', step, min: 0.1, value });

// opts: kinds (the kinds listed, default all), embedded (outside the Studio tabs: no tab switching, no remembered item),
// newLabel and onNew (the "+ New" button; the default opens the form), search (placeholder), empty() (node shown when none exist).
export async function mount(container, ctx, opts = {}) {
  container.classList.add('lib');
  const kinds = opts.kinds || KINDS;
  const S = { kind: 'all', q: '', restored: !!opts.embedded, sig: '' };
  const search = el('input', { type: 'search', placeholder: opts.search || 'Search the library…', 'aria-label': opts.search || 'Search the library', oninput: (e) => { S.q = e.target.value.trim().toLowerCase(); drawList(); } });
  const chips = el('div', { class: 'p-chips' });
  const list = el('div', { class: 'lib-list p-scroll' });
  container.replaceChildren(
    el('div', { class: 'lib-head' }, search, el('button', { class: 'primary', onclick: () => (opts.onNew ? opts.onNew() : createAsset()), title: opts.onNew ? 'Describe it to the director' : 'Add something new to the library' }, opts.newLabel || '+ New…')), chips, list);

  const assets = () => ctx.state.assets.filter((a) => kinds.includes(a.kind));
  const byId = (id) => ctx.state.assets.find((a) => a.id === id);
  const choose = (id, openSheet = true) => {
    if (!opts.embedded) { try { localStorage.setItem('animator.asset', id || ''); } catch { /* private mode */ } }
    ctx.select('assetId', id);
    if (openSheet && id && !opts.embedded) ctx.showTab('center', 'sheet');
  };

  // --- cards --------------------------------------------------------------------------------------------------
  function hero(a) {
    const keys = Object.keys(a.views);
    const ap = a.views[keys[0]]?.approved || keys.map((k) => a.views[k].approved).find(Boolean);
    if (ap) return { blob: ap.blob };
    const j = ctx.state.jobs.find((x) => x.asset_id === a.id && x.status === 'review' && x.result?.blob);
    return j ? { blob: j.result.blob, draft: true } : null;
  }
  function pendingLines(a) {
    const js = ctx.state.jobs.filter((j) => j.asset_id === a.id && PENDING.includes(j.status));
    const names = (s) => { const l = js.filter((j) => j.status === s).map((j) => viewLabel(j.view)); return l.length > 2 ? `${l.slice(0, 2).join(', ')} +${l.length - 2}` : l.join(', '); };
    const sent = js.filter((j) => j.status === 'review');
    return [sent.length && ['review', `${names('review')}: ready for ${policyOf(ctx, 'reference') === 'human' ? 'your' : 'a'} review`, true],
      names('running') && ['running', `Drawing ${names('running')}`], names('queued') && ['queued', `In line: ${names('queued')}`],
      names('waiting') && ['waiting', `Waiting on earlier views: ${names('waiting')}`]].filter(Boolean);
  }
  function card(a) {
    const keys = Object.keys(a.views), done = keys.filter((k) => a.views[k].approved).length, h = hero(a);
    const parents = (a.parents || []).map(byId).filter(Boolean);
    const sel = ctx.state.selection.assetId === a.id;
    const j = (k) => ctx.state.jobs.find((x) => x.asset_id === a.id && x.view === k && PENDING.includes(x.status));
    return el('article', { class: `lib-card${sel ? ' sel' : ''}`, 'data-id': a.id, tabindex: 0, 'aria-current': sel ? 'true' : null, onclick: () => choose(a.id),
      onkeydown: (e) => { if ((e.key === 'Enter' || e.key === ' ') && e.target === e.currentTarget) { e.preventDefault(); choose(a.id); } } },
      el('div', { class: `lib-thumb checker${h?.draft ? ' draft' : ''}`, title: h?.draft ? 'Not approved yet' : '' }, h ? img(h.blob) : el('span', {}, (a.name[0] || '?').toUpperCase())),
      el('div', { class: 'lib-main' },
        el('div', { class: 'lib-title' }, el('b', {}, a.name), el('span', { class: 'p-pill', title: KIND_HINT[a.kind] }, KIND_LABEL[a.kind] || a.kind)),
        el('div', { class: 'lib-prog' }, el('div', { class: 'p-seg' }, keys.map((k) => el('i', { class: a.views[k].approved ? 'st-approved' : j(k) ? `st-${j(k).status}` : '', title: `${viewLabel(k)}: ${a.views[k].approved ? `approved v${a.views[k].approved.version}` : j(k) ? j(k).status : 'not drawn yet'}` }))),
          el('span', { class: 'p-hint' }, `${done}/${keys.length} views`)),
        ...pendingLines(a).map(([st, text, review]) => el('div', { class: 'lib-st' }, el('i', { class: `status-dot st-${st}` }),
          review ? el('button', { class: 'p-link', onclick: (e) => { e.stopPropagation(); if (opts.embedded) choose(a.id, false); else ctx.showTab('right', 'review'); } }, text) : text)),
        parents.length ? el('div', { class: 'lib-par' }, el('span', { class: 'p-hint' }, 'from'), parents.map((p) => el('button', { class: 'p-chip', title: `${KIND_LABEL[p.kind]}: open its sheet`, onclick: (e) => { e.stopPropagation(); choose(p.id); } }, p.name))) : null,
        sel ? actions(a) : null));
  }
  function actions(a) {
    const miss = missingViews(ctx, a);
    const b = (label, fn, cls = '', title = '', off = false) => el('button', { class: `sm ${cls}`, title, disabled: off, onclick: (e) => { e.stopPropagation(); fn(); } }, label);
    return el('div', { class: 'lib-actions' },
      a.description ? el('p', { class: 'lib-desc' }, a.description) : null,
      isPerson(a) && a.body ? el('p', { class: 'p-hint' }, `${a.body.height_m} m tall · head size ×${a.body.head_scale}`) : null,
      el('div', { class: 'p-btns' },
        b(miss.length ? 'Draw sheet' : Object.values(a.views).every((v) => v.approved) ? 'Sheet complete' : 'Drawing in progress', () => requestViews(ctx, a, miss), miss.length ? 'primary' : '',
          miss.length ? `Draw ${miss.map(viewLabel).join(', ')}` : 'Every view is approved or already on its way', !miss.length),
        b('Redo a view…', () => redo(a), '', 'Draw one view again with new direction'),
        isPerson(a) ? b('Dress…', () => dress(a), '', 'Put outfits and accessories on this character') : null,
        a.kind === 'outfit' || a.kind === 'accessory' ? b('Put on a character…', () => dress(null, a), '', 'Make a character wearing this') : null,
        b('Make variant…', () => variant(a), '', 'A new version of this to change (older, other hair, damaged…)'),
        b('Import picture…', () => importPicture(ctx, a), '', 'Use a picture you already have as a view'),
        b('Edit', () => edit(a), 'ghost'), b('Delete', () => remove(a), 'ghost danger')));
  }

  function drawChips() {
    const count = (k) => assets().filter((a) => k === 'all' || a.kind === k).length;
    const few = kinds.length < 2 || (opts.embedded && kinds.filter((k) => count(k)).length < 2); // one kind to tell apart: no chips
    chips.hidden = few;
    chips.replaceChildren(...(few ? [] : ['all', ...kinds]).filter((k) => k === 'all' || count(k) || S.kind === k).map((k) =>
      el('button', { class: `p-chip${S.kind === k ? ' on' : ''}`, title: k === 'all' ? 'Everything' : KIND_HINT[k], onclick: () => { S.kind = k; drawChips(); drawList(); } },
        k === 'all' ? 'All' : PLURAL[k], ' ', el('span', { class: 'n' }, count(k)))));
  }
  function drawList(force) {
    const sig = JSON.stringify([S.kind, S.q, ctx.state.selection.assetId, assets().map((a) => [a.id, a.updated]), ctx.state.jobs.filter((j) => j.asset_id).map((j) => [j.id, j.status, j.updated]),
      ctx.state.overview?.settings?.review_policy?.reference, !!ctx.state.overview]);
    if (!force && sig === S.sig) return;
    S.sig = sig;
    const top = list.scrollTop;
    const found = assets().filter((a) => (S.kind === 'all' || a.kind === S.kind)
      && (!S.q || `${a.name} ${a.description} ${(a.tags || []).join(' ')} ${a.kind}`.toLowerCase().includes(S.q)));
    const kids = [];
    if (!found.length) {
      kids.push(assets().length ? el('div', { class: 'empty' }, 'Nothing matches. Try another word or a different kind.')
        : ctx.state.overview && opts.empty ? opts.empty()
        : ctx.state.overview ? el('div', { class: 'empty' }, el('p', {}, 'The library is empty.'),
          el('p', { class: 'p-hint' }, 'Start by describing a character. Codex draws its reference sheet (front, side, back, head), and every later drawing is copied from it.'),
          el('button', { class: 'primary', onclick: () => createAsset('character') }, '+ New character')) : el('div', { class: 'empty' }, 'Loading…'));
    } else {
      for (const k of kinds) {
        const group = found.filter((a) => a.kind === k).sort((x, y) => x.name.localeCompare(y.name));
        if (!group.length) continue;
        if (S.kind === 'all' && kinds.length > 1) kids.push(el('div', { class: 'section-title', title: KIND_HINT[k] }, PLURAL[k]));
        kids.push(...group.map(card));
      }
    }
    list.replaceChildren(...kids);
    list.scrollTop = top;
  }
  const redraw = debounced(() => { drawChips(); drawList(); }, 40);
  ctx.on('assets', () => {
    if (!S.restored && assets().length) { // reopen the item you were looking at last time
      S.restored = true;
      let id = null; try { id = localStorage.getItem('animator.asset'); } catch { /* ignore */ }
      if (id && byId(id) && !ctx.state.selection.assetId) ctx.select('assetId', id);
    }
    redraw();
  });
  ['jobs', 'overview'].forEach((n) => ctx.on(n, redraw));
  ctx.on('select', ({ kind, id }) => {
    if (kind !== 'assetId') return;
    redraw();
    setTimeout(() => list.querySelector(`.lib-card[data-id="${id}"]`)?.scrollIntoView({ block: 'nearest' }), 80);
  });

  // --- dialogs --------------------------------------------------------------------------------------------------
  function assetFields(a) {
    const kind = el('select', {}, kinds.filter((k) => k !== 'composite').map((k) => el('option', { value: k, selected: k === (a?.kind || (kinds.includes(S.kind) && S.kind !== 'composite' ? S.kind : kinds[0])) }, `${KIND_LABEL[k]}: ${KIND_HINT[k].split(':')[0].split('.')[0]}`)),
      a || !kinds.includes('composite') ? null : el('option', { value: 'composite' }, 'Dressed character: a character wearing outfits'));
    const name = el('input', { value: a?.name || '', placeholder: 'A short name' });
    const desc = el('textarea', { rows: 4, placeholder: EXAMPLE.character }, a?.description || '');
    const height = num(a?.body?.height_m ?? 1.7, 0.05), head = num(a?.body?.head_scale ?? 1, 0.05);
    const body = el('div', { class: 'lib-form-sub' }, field('Height (meters)', height, 'About 1.7 for an adult. Used to scale the 3D mannequin and the drawings.'),
      field('Head size', head, '1 is realistic. Bigger heads (1.3 and up) read as cute or "chibi".'));
    const tags = el('input', { value: (a?.tags || []).join(', '), placeholder: 'optional, separated by commas' });
    const sync = () => { desc.placeholder = EXAMPLE[kind.value] || ''; body.style.display = kind.value === 'character' || a?.kind === 'composite' ? '' : 'none'; };
    if (!a) kind.addEventListener('change', () => { const c = kind.value === 'composite'; name.disabled = desc.disabled = c; });
    kind.onchange = sync; sync();
    return { kind, name, desc, height, head, body, tags };
  }

  async function createAsset(preKind) {
    const f = assetFields(null);
    if (preKind) f.kind.value = preKind;
    f.kind.onchange();
    f.kind.addEventListener('change', () => { const b = document.querySelector('#modal-root .modal-actions .primary'); if (b) b.textContent = f.kind.value === 'composite' ? 'Choose outfits…' : 'Add to library'; });
    const now = el('input', { type: 'checkbox', checked: true });
    const body = el('div', { class: 'form' }, field('What is it?', f.kind), field('Name', f.name), field('Describe the design', f.desc, 'The director and Codex both read this, so be specific: shape, colors, age, mood.'),
      f.body, el('label', { class: 'row' }, now, ' Draw the reference sheet now', el('small', { class: 'p-hint' }, ' (uses Codex images; the first view needs your approval)')));
    const v = await ask(ctx, 'New library item', body, () => {
      if (f.kind.value === 'composite') return { composite: true };
      if (!f.name.value.trim()) { ctx.toast('Give it a name', 'warn'); return undefined; }
      const out = { kind: f.kind.value, name: f.name.value.trim(), description: f.desc.value.trim(), request_sheet: now.checked };
      if (out.kind === 'character') out.body = { height_m: +f.height.value || 1.7, head_scale: +f.head.value || 1, build: 1 };
      return out;
    }, 'Add to library');
    if (!v) return;
    if (v.composite) return dress(null); // dressing a character has its own dialog
    try {
      const a = await api.post('/api/assets', v);
      ctx.toast(`Added “${a.name}”${v.request_sheet ? ' and queued its sheet' : ''}`, 'ok');
      await afterChange(ctx); S.kind = 'all'; choose(a.id);
    } catch (e) { ctx.toast(e.message, 'error'); }
  }

  async function edit(a) {
    const f = assetFields(a);
    const styles = ctx.state.assets.filter((s) => s.kind === 'style' && s.id !== a.id);
    const style = el('select', {}, el('option', { value: '' }, 'None'), styles.map((s) => el('option', { value: s.id, selected: s.id === a.style_id }, s.name)));
    const body = el('div', { class: 'form' }, field('Name', f.name), field('Description', f.desc, 'Changing this does not redraw anything. Use "Redo a view" afterwards.'), a.kind === 'style' ? null : field('Art style to follow', style), f.body, field('Tags', f.tags));
    const v = await ask(ctx, `Edit “${a.name}”`, body, () => {
      if (!f.name.value.trim()) { ctx.toast('A name is needed', 'warn'); return undefined; }
      const out = { name: f.name.value.trim(), description: f.desc.value.trim(), tags: f.tags.value.split(',').map((t) => t.trim()).filter(Boolean) };
      if (a.kind !== 'style') out.style_id = style.value || null;
      if (isPerson(a)) out.body = { ...(a.body || {}), height_m: +f.height.value || 1.7, head_scale: +f.head.value || 1 };
      return out;
    });
    if (v) try { await api.patch(`/api/assets/${a.id}`, v); ctx.toast('Saved', 'ok'); await afterChange(ctx); } catch (e) { ctx.toast(e.message, 'error'); }
  }

  async function remove(a) {
    const ok = await ctx.modal(`Delete “${a.name}”?`, el('p', {}, 'This removes it and all of its pictures from the library. It cannot be undone. Anything that still uses it (outfits worn, cast in a shot) will stop the deletion.'),
      [{ label: 'Keep it', value: null }, { label: 'Delete', primary: true, value: true }]);
    if (!ok) return;
    try {
      await api.del(`/api/assets/${a.id}`);
      if (ctx.state.selection.assetId === a.id) choose(null, false);
      ctx.toast(`Deleted “${a.name}”`, 'ok'); await afterChange(ctx);
    } catch (e) { ctx.toast(e.message, 'error'); }
  }

  async function redo(a) {
    const keys = Object.keys(a.views);
    const sel = el('select', {}, keys.map((k) => el('option', { value: k }, `${viewLabel(k)}${a.views[k].approved ? ` (now v${a.views[k].approved.version})` : ' (not drawn)'}`)));
    const note = el('textarea', { rows: 3, placeholder: 'Optional: what should be different this time?' });
    const v = await ask(ctx, `Redo a view of “${a.name}”`, el('div', { class: 'form' }, field('Which view', sel), field('Direction', note, 'The current picture stays until you approve the new one.')), () => ({ view: sel.value, note: note.value.trim() }), 'Redraw');
    if (v) requestViews(ctx, a, [v.view], v.note);
  }

  async function variant(a) {
    const name = el('input', { value: `${a.name} (variant)` });
    const desc = el('textarea', { rows: 4 }, a.description || '');
    const now = el('input', { type: 'checkbox', checked: true });
    const v = await ask(ctx, `Make a variant of “${a.name}”`, el('div', { class: 'form' },
      el('p', { class: 'p-hint' }, 'A variant starts from this design and is drawn using its approved pictures as references, so it stays recognizable.'),
      field('Name', name), field('Describe the new version', desc, 'Starts from the original description: change what is different (older, other hair, damaged, new colors).'),
      el('label', { class: 'row' }, now, ' Draw its reference sheet now')),
    () => (name.value.trim() ? { name: name.value.trim(), description: desc.value.trim(), request_sheet: now.checked } : (ctx.toast('Give it a name', 'warn'), undefined)), 'Make variant');
    if (!v) return;
    try { const n = await api.post(`/api/assets/${a.id}/variant`, v); ctx.toast(`Created “${n.name}”`, 'ok'); await afterChange(ctx); choose(n.id); } catch (e) { ctx.toast(e.message, 'error'); }
  }

  async function dress(base, wearing) {
    const people = ctx.state.assets.filter(isPerson), wear = ctx.state.assets.filter((a) => a.kind === 'outfit' || a.kind === 'accessory');
    if (!people.length) return ctx.toast('Add a character first.', 'warn');
    if (!wear.length) return ctx.toast('Add an outfit or accessory to the library first, then dress a character in it.', 'warn');
    const who = el('select', {}, people.map((p) => el('option', { value: p.id, selected: p.id === (base || people[0]).id }, p.name)));
    const rows = wear.map((w) => {
      const cb = el('input', { type: 'checkbox', checked: w.id === wearing?.id, onchange: hint });
      const ready = Object.values(w.views).filter((x) => x.approved).length;
      return { w, cb, row: el('label', { class: 'lib-wearrow' }, cb, el('span', {}, w.name), el('small', { class: 'p-hint' }, `${KIND_LABEL[w.kind]} · ${ready}/${Object.keys(w.views).length} views${ready < Object.keys(w.views).length ? ' (will wait)' : ''}`)) };
    });
    const name = el('input'), extra = el('textarea', { rows: 2, placeholder: 'Optional: anything special about how it is worn' });
    const now = el('input', { type: 'checkbox', checked: true });
    function hint() { name.placeholder = `${people.find((p) => p.id === who.value)?.name} in ${rows.filter((r) => r.cb.checked).map((r) => r.w.name).join(' + ') || '…'}`; }
    who.onchange = hint; hint();
    const body = el('div', { class: 'form' }, el('p', { class: 'p-hint' }, 'A composite is a character wearing chosen outfits and accessories. It is drawn from their approved sheets, then becomes a reference itself.'),
      field('Character', who), el('div', { class: 'field' }, el('span', {}, 'Wearing'), el('div', { class: 'lib-wear' }, rows.map((r) => r.row))),
      field('Name', name, 'Leave empty to use the suggestion.'), field('Direction', extra), el('label', { class: 'row' }, now, ' Draw the reference sheet now'));
    const v = await ask(ctx, 'Dress a character', body, () => {
      const ids = rows.filter((r) => r.cb.checked).map((r) => r.w.id);
      if (!ids.length) { ctx.toast('Tick at least one outfit or accessory', 'warn'); return undefined; }
      return { name: name.value.trim() || name.placeholder, character_id: who.value, wear_ids: ids, description: extra.value.trim(), request_sheet: now.checked };
    }, 'Create', true);
    if (!v) return;
    try { const c = await api.post('/api/composites', v); ctx.toast(`Created “${c.name}”`, 'ok'); await afterChange(ctx); choose(c.id); } catch (e) { ctx.toast(e.message, 'error'); }
  }

  drawChips(); drawList();
  return { create: createAsset };
}
