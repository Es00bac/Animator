// Reference sheet (center tab): the selected library item's approved views, the drawings still on their way,
// and, for each, a button for exactly what the image model is given (What the model sees). Also exports the sheet actions the Library panel reuses.
// A design workspace mounts it under its own item header: mount(container, ctx, { embedded: true }) leaves out the name,
// description and body line, and the link to the Studio's Review tab (the tiles below carry the approve buttons).
import { api } from './api.js';
import { el, timeAgo } from './ui.js';
import { KIND_HINT, KIND_LABEL, PENDING, afterChange, ask, debounced, elapsed, img, jobSince, jobWait, pill, seesButton, statusLine,
  viewHint, viewLabel, zoom } from './review.js';

// Views of this item that have no approved picture and no drawing already on the way.
// A character's detail sheets (model.DETAIL_SPECS): asked for on their own, shown to the image model only when a frame needs one.
const DETAIL_SHEETS = ['expressions', 'mouths', 'hands'];

export const missingViews = (ctx, asset) => Object.keys(asset.views).filter((v) => !asset.views[v].approved
  && !ctx.state.jobs.some((j) => j.asset_id === asset.id && j.view === v && PENDING.includes(j.status)));

export async function requestViews(ctx, asset, views, direction = '') {
  try {
    await api.post(`/api/assets/${asset.id}/sheet`, { views, direction });
    ctx.toast(`Queued ${views.length === 1 ? `the ${viewLabel(views[0])} view` : `${views.length} views`} of “${asset.name}”`, 'ok');
    await afterChange(ctx);
  } catch (e) { ctx.toast(e.message, 'error'); }
}

// A picture of any format becomes PNG bytes (PNG files pass through untouched, keeping transparency).
async function asPng(file) {
  const h = new Uint8Array(await file.slice(0, 4).arrayBuffer());
  if (h[0] === 0x89 && h[1] === 0x50 && h[2] === 0x4e && h[3] === 0x47) return file;
  const bmp = await createImageBitmap(file);
  const c = document.createElement('canvas');
  c.width = bmp.width; c.height = bmp.height;
  c.getContext('2d').drawImage(bmp, 0, 0);
  return new Promise((ok, no) => c.toBlob((b) => (b ? ok(b) : no(new Error('That picture could not be converted to PNG'))), 'image/png'));
}

export async function importPicture(ctx, asset, preset) {
  const sel = el('select', {}, Object.keys(asset.views).map((v) => el('option', { value: v, selected: v === preset },
    `${viewLabel(v)}${asset.views[v].approved ? ` (replaces v${asset.views[v].approved.version})` : ' (empty)'}`)));
  const file = el('input', { type: 'file', accept: 'image/*' });
  const prev = el('div', { class: 'sh-prev checker' }, 'No picture chosen yet');
  file.onchange = () => { const f = file.files[0]; prev.replaceChildren(f ? el('img', { src: URL.createObjectURL(f), alt: '' }) : 'No picture chosen yet'); };
  const body = el('div', { class: 'form' }, el('p', { class: 'p-hint' }, 'Use a picture you already have as an approved view. PNG keeps its transparency; other formats are converted.'),
    el('label', { class: 'field' }, el('span', {}, 'Which view is it?'), sel), el('label', { class: 'field' }, el('span', {}, 'Picture'), file), prev);
  const v = await ask(ctx, `Import a picture into “${asset.name}”`, body, () => (file.files[0] ? { view: sel.value, file: file.files[0] } : (ctx.toast('Choose a picture first', 'warn'), undefined)), 'Import and approve');
  if (!v) return;
  try {
    await api.put(`/api/assets/${asset.id}/views/${v.view}`, await asPng(v.file));
    ctx.toast(`The ${viewLabel(v.view)} view was imported and approved`, 'ok');
    await afterChange(ctx);
  } catch (e) { ctx.toast(e.message, 'error'); }
}

async function redoDialog(ctx, asset, view) {
  const t = el('textarea', { rows: 3, placeholder: 'Optional: what should be different this time? e.g. "longer hair, calmer expression"' });
  const v = await ask(ctx, `Redraw the ${viewLabel(view)} view`, el('div', { class: 'form' },
    el('p', { class: 'p-hint' }, 'The approved picture stays in place until you approve the new one. Earlier versions are always kept.'), t), () => ({ note: t.value.trim() }), 'Redraw');
  if (v) await requestViews(ctx, asset, [view], v.note);
}

export async function mount(container, ctx, opts = {}) {
  container.classList.add('sh-pane');
  const root = el('div', { class: 'sh' });
  container.replaceChildren(root);
  const S = { sig: '' };
  const asset = () => ctx.state.assets.find((a) => a.id === ctx.state.selection.assetId) || null;
  const act = async (fn, ok) => { try { await fn(); if (ok) ctx.toast(ok, 'ok'); await afterChange(ctx); } catch (e) { ctx.toast(e.message, 'error'); } };

  function candidate(a, view, job, bigShown) {
    const sl = statusLine(job, ctx), ap = a.views[view].approved;
    const waits = job.status === 'waiting' ? jobWait(job, ctx) : [];
    const note = async () => {
      const t = el('textarea', { rows: 3, placeholder: 'What should change? e.g. "arms are too long, keep the jacket shorter"' });
      const v = await ask(ctx, `Redraw: ${job.title}`, el('div', { class: 'form' }, el('p', { class: 'p-hint' }, 'This attempt is rejected and a new one is drawn with your note.'), t),
        () => (t.value.trim() ? { note: t.value.trim() } : (ctx.toast('Say what should change', 'warn'), undefined)), 'Reject & redraw');
      if (v) act(() => api.post(`/api/jobs/${job.id}/reject`, { note: v.note, regenerate: true }), 'Rejected; a new attempt is queued');
    };
    const btns = {
      review: [['Approve', 'primary', () => act(() => api.post(`/api/jobs/${job.id}/approve`), `Approved the ${viewLabel(view)} view`)],
        ['Reject', 'danger', () => act(() => api.post(`/api/jobs/${job.id}/reject`, {}), 'Rejected')], ['Redo with note…', '', note],
        ...(ap ? [['Compare', 'ghost', () => zoom(ctx, [{ blob: ap.blob, label: `Approved v${ap.version}` }, { blob: job.result.blob, label: 'New attempt' }], `${viewLabel(view)}: old and new`)]] : [])],
      failed: [['Try again', '', () => act(() => api.post(`/api/jobs/${job.id}/retry`))], ['Dismiss', 'ghost', () => act(() => api.post(`/api/jobs/${job.id}/cancel`))]],
    }[job.status] || [['Cancel', 'ghost danger', () => act(() => api.post(`/api/jobs/${job.id}/cancel`), 'Cancelled')]];
    btns.push(['What the model sees', 'ghost', () => ctx.showModelSees(job.id)]);
    return el('div', { class: `sh-cand c-${job.status}` },
      el('div', { class: 'sh-crow' },
        job.status === 'review' && job.result?.blob && !bigShown ? el('button', { class: 'sh-cimg checker', title: 'Enlarge', onclick: () => zoom(ctx, [{ blob: job.result.blob }], job.title) }, img(job.result.blob)) : null,
        el('div', { class: 'sh-cmain' },
          el('div', { class: 'row' }, pill(job.status), el('span', { class: 'p-hint' }, `attempt ${job.attempt || 1} · asked by ${job.requested_by}`,
            job.status === 'running' ? [' · ', el('span', { class: 'sh-el', dataset: { since: jobSince(job) } }, elapsed(jobSince(job)))] : '')),
          waits.length ? el('div', { class: 'sh-waits' }, el('div', { class: 'sh-who who-earlier' }, 'Not started. Waiting for:'),
            waits.map((w) => el('div', { class: 'sh-wait' }, el('i', { class: `status-dot st-${w.status === 'missing' ? 'planned' : w.status}` }), `${w.text} ${w.phrase}`)))
            : el('div', { class: `sh-who who-${sl.who}` }, sl.text),
          job.request?.note ? el('div', { class: 'p-hint' }, `Correction asked for: ${job.request.note}`) : null,
          el('div', { class: 'p-btns' }, btns.map(([label, cls, fn]) => el('button', { class: `sm ${cls}`, title: label === 'What the model sees' ? 'Everything the image model is given for this view: the pictures and the words' : '', onclick: fn }, label))))));
  }
  const PLACEHOLDER = { review: 'A new picture is ready. Approve it below to make it the reference.', running: 'Codex is drawing this view…', queued: 'In line to be drawn.',
    waiting: 'Not started: it needs earlier pictures first.', failed: 'The last attempt failed.' };

  function tile(a, view) {
    const v = a.views[view], ap = v.approved;
    const jobs = ctx.state.jobs.filter((j) => j.asset_id === a.id && j.view === view).sort((x, y) => y.created - x.created);
    const pending = jobs.filter((j) => PENDING.includes(j.status));
    const failed = pending.length ? [] : jobs.filter((j) => j.status === 'failed' && (!ap || j.updated > ap.ts)).slice(0, 1);
    const madeBy = ap?.job && ctx.state.jobs.find((j) => j.id === ap.job);
    const busy = pending.length > 0;
    const cand = !ap ? pending.find((j) => j.status === 'review' && j.result?.blob) : null; // no approved picture yet: show the attempt itself large
    const who = (b) => (b === 'user' ? 'you' : b === 'auto' ? 'automatically' : b);
    const hist = [...(v.history || [])].reverse();
    return el('article', { class: `sh-tile${ap ? '' : ' bare'}`, 'data-view': view },
      el('header', {}, el('b', { title: viewHint(view) }, viewLabel(view)), el('span', { class: 'p-hint' }, viewHint(view)), el('span', { class: 'spacer' }),
        ap ? el('span', { class: 'p-pill ver' }, `v${ap.version}`) : pill(busy ? pending[0].status : 'planned', busy ? undefined : 'Not drawn yet')),
      ap ? el('button', { class: 'sh-img checker', title: 'Enlarge', onclick: () => zoom(ctx, [{ blob: ap.blob }], `${a.name} · ${viewLabel(view)} (v${ap.version})`) }, img(ap.blob))
        : cand ? el('button', { class: 'sh-img sh-draft checker', title: 'Enlarge', onclick: () => zoom(ctx, [{ blob: cand.result.blob }], `${a.name} · ${viewLabel(view)} (new attempt)`) }, img(cand.result.blob), el('span', { class: 'rv-tag' }, 'New attempt: not approved yet'))
        : el('div', { class: 'sh-img sh-ph' }, busy ? PLACEHOLDER[pending[0].status] : failed.length ? PLACEHOLDER.failed : view === Object.keys(a.views)[0] ? 'Not drawn yet. This is the first view: the others are drawn from it.' : 'Not drawn yet.'),
      ap ? el('div', { class: 'p-hint' }, `Approved by ${who(ap.by)} ${timeAgo(ap.ts)}${ap.job ? '' : ' (imported picture)'}`) : null,
      ...pending.map((j) => candidate(a, view, j, j === cand)), ...failed.map((j) => candidate(a, view, j)),
      hist.length ? el('div', { class: 'sh-hist' }, el('span', { class: 'p-hint' }, 'Earlier versions'), hist.slice(0, 8).map((h) => el('button', { class: 'checker', title: `v${h.version}, ${timeAgo(h.ts)}`,
        onclick: async () => {
          const again = await zoom(ctx, [{ blob: h.blob, label: `v${h.version} (earlier version)` }], `${a.name} · ${viewLabel(view)}`, [{ label: 'Use this version again', primary: true, value: true }]);
          if (again) act(async () => api.put(`/api/assets/${a.id}/views/${view}`, await (await fetch(api.blobUrl(h.blob))).blob()), `v${h.version} is the approved ${viewLabel(view)} view again`);
        } }, img(h.blob), el('small', {}, `v${h.version}`)))) : null,
      el('div', { class: 'p-btns' },
        !ap && !busy ? el('button', { class: 'sm primary', onclick: () => requestViews(ctx, a, [view]) }, 'Draw this view') : null,
        ap || failed.length ? el('button', { class: 'sm', disabled: busy, title: busy ? 'A new attempt is already on its way' : '', onclick: () => redoDialog(ctx, a, view) }, 'Redraw…') : null,
        el('button', { class: 'sm ghost', onclick: () => importPicture(ctx, a, view) }, 'Import picture…'),
        madeBy ? seesButton(ctx, madeBy) : null));
  }

  function draw() {
    const a = asset();
    const jobs = a ? ctx.state.jobs.filter((j) => j.asset_id === a.id) : [];
    const sig = JSON.stringify([a, jobs.map((j) => [j.id, j.status, j.updated, statusLine(j, ctx).text]), a?.parents?.map((p) => ctx.state.assets.find((x) => x.id === p)?.name)]);
    if (sig === S.sig) return;
    S.sig = sig;
    if (!a) {
      root.replaceChildren(el('div', { class: 'empty sh-intro' }, el('h3', {}, 'Reference sheet'),
        ctx.state.assets.length ? 'Choose a character, outfit, prop or place in the Library to see its sheet.'
          : ctx.state.overview ? 'The library is empty. Add a character with “+ New…” in the Library and its sheet will appear here.' : 'Loading…',
        el('p', { class: 'p-hint' }, 'A reference sheet (also called a model sheet) is the set of approved views of one design, such as front, side and back. Every later drawing is copied from it, which is how a character stays on model.')));
      return;
    }
    const keys = Object.keys(a.views), done = keys.filter((k) => a.views[k].approved).length;
    const parents = (a.parents || []).map((id) => ctx.state.assets.find((x) => x.id === id)).filter(Boolean);
    const miss = missingViews(ctx, a);
    const waitingReview = jobs.filter((j) => j.status === 'review').length;
    root.replaceChildren(
      el('header', { class: 'sh-head' },
        opts.embedded ? null : el('div', { class: 'row' }, el('h2', {}, a.name), el('span', { class: 'p-pill', title: KIND_HINT[a.kind] }, KIND_LABEL[a.kind] || a.kind)),
        !opts.embedded && a.description ? el('p', { class: 'sh-desc' }, a.description) : null,
        !opts.embedded && a.body && (a.kind === 'character' || a.kind === 'composite') ? el('p', { class: 'p-hint' }, `${a.body.height_m} m tall · head size ×${a.body.head_scale}`) : null,
        parents.length ? el('div', { class: 'row sh-parents' }, el('span', { class: 'p-hint' }, 'Made from'), parents.map((p) => el('button', { class: 'p-chip', title: KIND_LABEL[p.kind], onclick: () => ctx.select('assetId', p.id) }, p.name))) : null,
        el('div', { class: 'row' }, el('div', { class: 'p-seg', title: `${done} of ${keys.length} views approved` }, keys.map((k) => {
          const j = jobs.filter((x) => x.view === k && PENDING.includes(x.status))[0];
          return el('i', { class: a.views[k].approved ? 'st-approved' : j ? `st-${j.status}` : '', title: `${viewLabel(k)}: ${a.views[k].approved ? 'approved' : j ? j.status : 'not drawn'}` });
        })), el('b', {}, `${done} of ${keys.length} views approved`),
        waitingReview && !opts.embedded ? el('button', { class: 'p-link', onclick: () => ctx.showTab('right', 'review') }, `${waitingReview} waiting for your review →`) : null),
        el('div', { class: 'p-btns' },
          miss.length ? el('button', { class: 'primary', onclick: () => requestViews(ctx, a, miss) },
            `Draw ${miss.length === keys.length ? 'the sheet' : `${miss.length} missing view${miss.length === 1 ? '' : 's'}`}`) : null,
          (a.kind === 'character' || a.kind === 'composite') && DETAIL_SHEETS.some((d) => !a.views[d])
            ? el('button', { title: 'Extra pages the image model sees only when a frame needs one: the face in each expression, the mouth shapes for lip sync and the hands in common poses. Drawn from the approved front view.',
              onclick: () => requestViews(ctx, a, DETAIL_SHEETS.filter((d) => !a.views[d])) }, 'Draw expression, mouth and hand sheets')
            : null,
          el('button', { onclick: () => importPicture(ctx, a) }, 'Import a picture…'),
          !miss.length ? el('span', { class: 'p-hint' }, done === keys.length ? 'Every view is approved.' : 'The other views are already on their way.') : null),
        el('p', { class: 'p-hint' }, 'Approve the first view before the others: they are drawn from it, so it sets the design for the whole sheet.')),
      el('div', { class: 'sh-grid' }, keys.map((k) => tile(a, k))));
  }

  const later = debounced(draw, 40);
  ['assets', 'jobs', 'overview', 'drawings'].forEach((n) => ctx.on(n, later));
  ctx.on('select', (e) => { if (e.kind === 'assetId') later(); });
  setInterval(() => root.querySelectorAll('.sh-el').forEach((n) => { n.textContent = elapsed(+n.dataset.since); }), 1000);
  draw();
  if (location.hash === '#sheet') ctx.showTab('center', 'sheet');
}
