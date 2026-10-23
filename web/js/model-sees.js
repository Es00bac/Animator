// "What the model sees": a panel that shows, in plain words, everything the image model is given to draw one job: the numbered
// pictures (each with why it is given), the words, and the picture it made. Opened with ctx.showModelSees(jobId) from the
// timeline's selected frame, a Review item or a reference-sheet view, or by #job=<id> in the address.
// The studio answers GET /api/jobs/{id}/inputs (animator/studio.py job_inputs): the pictures and words as stored for a job that
// was queued, a PREVIEW for one that has not started (the final choice is made when it is ready to start, so it may differ).
import { api } from './api.js';
import { el, timeAgo } from './ui.js';
import { img, pill, widen, wireKeys, zoom } from './review.js';

// The prompt numbers its pictures with lines like "Image 3: <label>" (animator/prompts.py image_list).
export const IMAGE_LINE = /^Image (\d+): ?(.*)$/;

// The lines of one paragraph of the words: {n, text}, n being the picture an "Image N:" line points at (or null).
export function linesOf(text, count) {
  return String(text || '').split('\n').map((line) => {
    const m = IMAGE_LINE.exec(line);
    return m && +m[1] >= 1 && +m[1] <= count ? { n: +m[1], text: m[2] } : { n: null, text: line };
  });
}

// "Everything the image model would be given to draw frame 12 of Mara"
export function headline(d) {
  const tense = d.preview ? 'would be given' : d.job.status === 'queued' ? 'will be given' : 'was given';
  return `Everything the image model ${tense} to ${d.about.verb} ${d.about.what}`;
}

const DOT = { missing: 'planned', planned: 'planned' };
const NONE = {
  waiting: 'Not drawn yet. The picture appears here once the image model has drawn it.', queued: 'Fixed and waiting for a free image worker.',
  running: 'The image model is drawing it now.', cancelled: 'Cancelled before it was drawn.',
};
const FAIR = 'References and guides help the model keep a design consistent from picture to picture; they do not guarantee it.';

let open = null;      // the panel on screen: {jobId, version, reload}
let wired = false;

// Open the panel for a job. Resolves when it is closed.
export function openModelSees(ctx, jobId) {
  if (!wired) {   // a job that moves on (waiting, then queued, then drawn) refreshes the panel that is showing it
    wired = true;
    ctx.on('jobs', () => {
      const j = open && ctx.state.jobs.find((x) => x.id === open.jobId);
      if (j && `${j.status}|${j.updated}` !== open.version) open.reload();
    });
  }
  const root = el('div', { class: 'ms' }, el('p', { class: 'ms-loading' }, 'Working out what the image model is given…'));
  const me = { jobId, version: '', seq: 0, data: null };
  me.reload = async () => {
    const seq = ++me.seq;
    try {
      const d = await api.get(`/api/jobs/${encodeURIComponent(jobId)}/inputs`);
      if (seq !== me.seq) return;   // a newer answer is on its way
      me.data = d; me.version = `${d.job.status}|${d.job.updated}`;
      const scroller = root.closest('.modal-body'), top = scroller ? scroller.scrollTop : 0;
      root.replaceChildren(...view(ctx, d));
      if (scroller) scroller.scrollTop = top;
    } catch (e) {
      if (!me.data) root.replaceChildren(el('p', { class: 'ms-banner bad' }, e.message));
    }
  };
  open = me;
  const done = ctx.modal('What the model sees', root, [{ label: 'Close', value: null }]);
  widen('ms-modal');
  me.reload();
  return wireKeys(done).finally(() => {
    if (open === me) open = null;
    me.seq++;
    // Opened from a #job=… address: closing it takes the job out of the address, so reloading the page does not open it again.
    const h = new URLSearchParams(location.hash.slice(1));
    if (h.get('job') === jobId) { h.delete('job'); history.replaceState(null, '', `${location.pathname}${location.search}${h.size ? `#${h}` : ''}`); }
  });
}

// A thumbnail of one numbered picture (the studio's own blob URL; the browser loads it lazily).
function pic(im, cls = '') {
  const i = img(im.blob, cls);
  i.alt = `Image ${im.n}: ${im.label}`;
  return i;
}

function view(ctx, d) {
  const N = d.images.length, cards = new Map(), rows = new Map();
  const spot = (n, on) => { cards.get(n)?.classList.toggle('hl', on); (rows.get(n) || []).forEach((r) => r.classList.toggle('hl', on)); };
  const flash = (node) => {
    if (!node) return;
    node.scrollIntoView({ block: 'center', behavior: 'smooth' });
    node.classList.remove('flash'); void node.offsetWidth; node.classList.add('flash');
  };
  async function enlarge(n) {   // one picture large, with Previous and Next to walk through them in order
    for (;;) {
      const im = d.images[n - 1];
      const v = await zoom(ctx, [{ blob: im.blob, label: `Image ${im.n}: ${im.label}` }], `Image ${im.n} of ${N}: ${im.name}`,
        N > 1 ? [{ label: '‹ Previous', value: 'prev' }, { label: 'Next ›', value: 'next' }] : []);
      if (v === 'next') n = (n % N) + 1; else if (v === 'prev') n = ((n + N - 2) % N) + 1; else return;
    }
  }

  const card = (im) => {
    const thumb = im.missing ? el('div', { class: 'ms-thumb ms-gone' }, 'The picture file is missing')
      : el('button', { type: 'button', class: 'ms-thumb checker', title: 'Click to enlarge', onclick: () => enlarge(im.n) }, pic(im), el('span', { class: 'ms-badge' }, `Image ${im.n}`));
    const wide = im.width && im.height && im.width / im.height > 2.1;   // a strip of panels needs two columns to be readable
    const c = el('figure', { class: `ms-card${wide ? ' wide' : ''}`, onmouseenter: () => spot(im.n, true), onmouseleave: () => spot(im.n, false) }, thumb,
      el('figcaption', {},
        im.missing ? el('span', { class: 'ms-badge inline' }, `Image ${im.n}`) : null,
        el('b', { class: 'ms-name' }, im.name),
        el('span', { class: 'ms-why' }, im.why),
        im.reading_only ? el('span', { class: 'ms-flag', title: 'The words tell the model not to copy or draw this picture; it only helps it understand' }, 'for reading only: not to be drawn') : null,
        el('div', { class: 'ms-label', role: 'button', tabindex: '0', title: `${im.label}\n(click to find this line in the words)`, onclick: () => flash(rows.get(im.n)?.[0]),
          onkeydown: (e) => { if (e.key === 'Enter') flash(rows.get(im.n)?.[0]); } }, im.label),
        im.width ? el('span', { class: 'ms-size' }, `${im.width}×${im.height} px`) : null));
    cards.set(im.n, c);
    return c;
  };

  const imageLine = (l) => {
    const im = d.images[l.n - 1];
    const row = el('div', { class: 'ms-imgline', onmouseenter: () => spot(l.n, true), onmouseleave: () => spot(l.n, false) },
      im.missing ? el('span', { class: 'ms-mini' }) : el('button', { type: 'button', class: 'ms-mini checker', title: `Show Image ${l.n} above`, onclick: () => flash(cards.get(l.n)) }, pic(im)),
      el('span', {}, el('b', {}, `Image ${l.n}:`), ' ', l.text));
    if (!rows.has(l.n)) rows.set(l.n, []);
    rows.get(l.n).push(row);
    return row;
  };
  const paragraph = (p) => {
    const lines = linesOf(p.text, N);
    return el('div', { class: 'ms-part' }, el('div', { class: 'ms-part-title' }, p.title || ''),
      el('div', { class: 'ms-text' }, lines.some((l) => l.n) ? lines.map((l) => (l.n ? imageLine(l) : el('div', {}, l.text))) : p.text));
  };
  const copy = async () => {
    try { await navigator.clipboard.writeText(d.prompt); ctx.toast('Copied the words', 'ok'); }
    catch { ctx.toast('The browser would not let the page copy. Select the words and copy them by hand.', 'warn'); }
  };

  // Header and the one sentence that says whether this is final.
  const j = d.job;
  const head = el('header', { class: 'ms-head' },
    el('h3', {}, headline(d)),
    el('div', { class: 'ms-meta' }, pill(j.status), el('span', { class: 'p-pill', title: 'What kind of drawing this is' }, d.about.kind),
      el('span', { class: 'p-hint' }, [d.about.shot ? `shot “${d.about.shot}”` : null, `attempt ${j.attempt || 1}`, `asked by ${j.requested_by || 'someone'}`].filter(Boolean).join(' · '))),
    el('p', { class: 'p-hint' }, `The image model sees only the pictures and the words below, nothing else. ${FAIR}`));
  const banner = d.error ? el('div', { class: 'ms-banner bad' }, el('b', {}, 'No preview yet'), el('p', {}, d.error))
    : d.preview ? el('div', { class: 'ms-banner warn' }, el('b', {}, 'Preview: this may still change'), el('p', {}, d.note),
      d.waiting_on.length ? el('ul', { class: 'ms-waits' }, d.waiting_on.map((w) => el('li', {}, el('i', { class: `status-dot st-${DOT[w.status] || w.status}` }), w.text))) : null)
      : el('div', { class: 'ms-banner ok' }, el('b', {}, j.status === 'queued' ? 'Fixed: this is what will be sent' : 'Fixed: this is what was sent'),
        el('p', {}, d.note, d.frozen_at ? ` (${timeAgo(d.frozen_at)})` : ''));

  if (d.error) return [head, banner];   // nothing could be worked out: only why

  // Pictures, words, and what the model made of them.
  const pictures = el('section', { class: 'ms-sec' },
    el('h4', {}, `Pictures (${N})`, el('span', { class: 'p-hint' }, N ? ' in the order the words call them · click one to enlarge it' : '')),
    N ? el('div', { class: 'ms-grid' }, d.images.map(card))
      : el('p', { class: 'p-hint' }, d.preview && d.waiting_on.length ? 'None yet: the pictures this drawing is made from are added once they are approved.' : 'No pictures are attached to this drawing.'),
    d.dropped.length ? el('div', { class: 'ms-banner warn small' }, el('b', {}, `${d.dropped.length} more ${d.dropped.length === 1 ? 'picture was' : 'pictures were'} left out`),
      el('p', {}, `The image model takes at most ${d.max_images} pictures, so these did not fit:`), el('ul', {}, d.dropped.map((t) => el('li', {}, t.length > 140 ? `${t.slice(0, 139)}…` : t)))) : null);
  const words = d.prompt ? el('section', { class: 'ms-sec' },
    el('h4', {}, 'The words', el('span', { class: 'p-hint' }, ' exactly what the model is told · the “Image N” lines point at the pictures'), el('span', { class: 'spacer' }),
      el('button', { type: 'button', class: 'sm ghost', onclick: copy }, 'Copy the words')),
    el('div', { class: 'ms-words' }, d.parts.map(paragraph)),
    d.result?.revised_prompt ? el('details', { class: 'ms-rewrite' }, el('summary', {}, 'The image model’s own rewrite of the words'), el('pre', { class: 'p-prompt' }, d.result.revised_prompt)) : null) : null;

  const r = d.result;
  const made = r ? el('button', { type: 'button', class: 'ms-result checker', title: 'Click to enlarge', onclick: () => zoom(ctx, [{ blob: r.blob, label: 'What the image model drew' }], 'What it drew') }, img(r.blob))
    : el('div', { class: 'ms-result ms-none' }, j.status === 'failed' ? `It failed: ${j.error || 'no reason was recorded'}` : d.preview ? NONE.waiting : NONE[j.status] || NONE.waiting);
  const fact = (k, v) => (v ? [el('dt', {}, k), el('dd', {}, v)] : []);
  const side = el('aside', { class: `ms-side${r ? ' has-result' : ''}` },
    el('h4', {}, 'What it drew'), made,
    el('dl', { class: 'ms-facts' },
      ...fact('Canvas', d.size ? `${d.size[0]}×${d.size[1]} px${d.cutout ? ', a cut-out on a transparent background' : ', a full picture'}` : null),
      ...fact('Pictures', `${N} of up to ${d.max_images}`),
      ...fact('Drawn by', j.worker),
      ...fact('Direction given', d.request.direction), ...fact('Correction asked for', d.request.note)));

  return [head, banner, el('div', { class: 'ms-cols' }, el('div', { class: 'ms-main' }, pictures, words), side)];
}
