// The "Plan" section of the Shot tab: what this shot is for and when it is done, written once so that it survives from one director
// session to the next. Purpose, beats (story moments by frame; each one a chip that jumps the playhead, and each drawing is told the
// one its frame falls in), contacts, key poses, notes on composition, timing and layers, and a checklist: some of it the studio
// measures by itself (live, from the rig), the rest you judge and tick. The director may write all of it too, and may add notes to
// what you judge but never tick it. Every field says in one line what it is for. Edits go straight to the plan (no reason needed:
// the plan is your own words). "Draft the plan" asks the director in words, from the script when the shot came from it.
import { el } from './ui.js';
import { btn, iconBtn, note, row, selectInput, textInput } from './shotpanel-ui.js';
import * as PM from './plan-model.js';

// What was typed into the forms for adding things survives the panel being drawn again.
const S = { add: { kind: 'measured', type: 'coverage', who: '', dir: 'right', area: 'frame', min: '', max: '', text: '' }, addOpen: false,
  beat: { from: '', to: '', text: '' }, pose: { text: '' }, contact: { who: '', part: 'left foot' } };
try { if (new URLSearchParams(location.hash.slice(1)).has('addform')) S.addOpen = true; } catch { /* dev hook for screenshots: #addform opens the form for a new point of the checklist */ }

export function createPlan(kit) {
  const ctx = kit.ctx, api = kit.api;
  const R = { shotId: null, data: null, seq: 0, timer: 0 };   // the latest live results of the checklist, and the shot they were asked for
  let rows = [], chips = [], labels = [], hintEl = null, done = null;
  const shot = () => kit.shot();
  const plan = () => shot().plan || {};
  const url = () => `/api/shots/${shot().id}`;
  const patchPlan = (changes, msg) => kit.run(() => api.patch(url(), { plan: changes }), msg);
  const last = () => Math.max(0, shot().duration - 1);
  const names = () => (shot().cast || []).map((c) => c.name);
  const block = (key, ...body) => el('div', { class: 'sp-block pl-block', dataset: { block: key } }, el('span', { class: 'sp-bl' }, PM.HINTS[key][0], el('small', {}, PM.HINTS[key][1])), ...body);

  // ---- the live results of the checklist -------------------------------------------------------------------------------------------------
  async function fetchResults() {
    const s = shot();
    if (!s || !(plan().acceptance || []).length) { R.data = null; paint(); return; }
    // Which frames show a drawing is what the timeline's strip is being asked for just now (seconds, on a long shot): the studio keeps
    // that answer for this one, so wait for it, and the 'frames' event brings us back.
    if (ctx._frames?.busy && plan().acceptance.some((c) => c.check?.type === 'coverage')) return;
    const mine = ++R.seq, id = s.id;
    try {
      const d = await api.get(`/api/shots/${id}/acceptance`);
      if (mine === R.seq && shot()?.id === id) { R.shotId = id; R.data = d; paint(); }
    } catch (e) { console.warn('acceptance', e.message); }
  }
  const soon = () => { clearTimeout(R.timer); R.timer = setTimeout(fetchResults, 250); };
  ctx.on('frames', soon);   // a drawing was approved or went stale: coverage may have changed
  ctx.on('shot', soon);
  // Words that depend on the playhead and on the frames selected on the timeline (the "Add ..." buttons, the beat form's defaults).
  const syncLabels = () => { if (shot()) for (const fn of labels) fn(); };
  ctx.on('range', syncLabels);
  const here = () => {   // the frames a new beat or contact starts with: the selected frames, else the playhead (half a second on)
    const f = kit.frame(), rng = ctx.state.range;
    return rng ? { from: rng.start, to: rng.end, range: rng } : { from: f, to: Math.min(Math.max(0, shot().duration - 1), f + 11), range: null };
  };

  const current = () => (R.shotId === shot()?.id ? R.data : null);
  const resultOf = (id) => (current()?.criteria || []).find((c) => c.id === id) || null;
  function paint() {
    for (const r of rows) {
      const v = PM.view(r.item, resultOf(r.item.id));
      r.node.className = `pl-crit st-${v.status}`;
      r.mark.className = `pl-mark st-${v.status}`;
      r.mark.textContent = { pass: '✓', fail: '✕', unknown: '?', open: '' }[v.status];
      r.mark.title = v.word;
      r.word.textContent = v.word;
      r.how.textContent = v.how;
      r.why.textContent = v.why;
      r.why.hidden = !v.why;
      r.at = v.at;
      if (r.go) { r.go.hidden = v.at == null; r.go.textContent = v.at == null ? '' : `Go to frame ${v.at}`; }
      if (r.ticks) for (const [st, b] of r.ticks) { b.classList.toggle('on', v.status === st); b.setAttribute('aria-pressed', String(v.status === st)); }
    }
    const d = current();
    if (hintEl && shot()) {
      const beats = PM.beatsOf(shot()).length, n = d ? d.criteria.length : 0;
      hintEl.textContent = [beats ? PM.plural(beats, 'beat') : '', n ? `${d.counts.pass} of ${n} pass` : ''].filter(Boolean).join(' · ') || 'what this shot is for';
    }
    if (done) {
      done.hidden = !(d && d.criteria.length);
      done.className = `pl-done${d?.done ? ' ok' : ''}`;
      done.textContent = d ? (d.done ? 'Done: every point on the checklist passes.' : PM.countsWords(d.counts)) : '';
    }
  }

  // ---- fields ---------------------------------------------------------------------------------------------------------------------------
  function textField(key, multi = false) {
    const [label, hint] = PM.HINTS[key];
    return row(label, hint, textInput({ key: `pl-${key}`, value: plan()[key] || '', tag: 'textarea', rows: multi ? 3 : 1, onCommit: (v) => patchPlan({ [key]: v.trim() }) }));
  }

  // A chip for a stretch of frames: it shows them and jumps the playhead to the first (it lights up while the playhead is inside).
  function chip(a, b, what) {
    const c = el('span', { class: 'sp-chip pl-chip', dataset: { a, b } },
      el('button', { type: 'button', class: 'sp-chip-go', title: `Go to ${PM.rangeText(a, b)} (${PM.secondsText(a, shot().fps)}): ${what}`, onclick: () => ctx.setFrame(a) }, PM.chipText(a, b)));
    chips.push(c);
    return c;
  }
  const retime = (what, onclick) => btn('Set frames', onclick, 'sp-mini pl-move', `Set ${what} to the frames selected on the timeline (shift-drag), or, with none selected, move it to the playhead keeping its length`);

  function beatsBlock() {
    const beats = plan().beats || [];
    const list = beats.map((b, i) => {
      const move = retime('this beat’s frames', () => patchPlan({ beats: PM.setItem(beats, i, PM.retimed(b, ctx.state.range, kit.frame())).sort((x, y) => x.start - y.start || x.end - y.end) }));
      return el('div', { class: 'pl-entry' },
        el('div', { class: 'pl-item pl-top' }, chip(b.start, b.end, 'where this beat starts'), move, iconBtn('trash', 'Remove this beat', () => patchPlan({ beats: PM.dropItem(beats, i) }), 'danger')),
        textInput({ key: `pl-beat-${i}`, value: b.text, tag: 'textarea', rows: 1, title: 'What happens in these frames', onCommit: (v) => { if (v.trim()) patchPlan({ beats: PM.setItem(beats, i, { text: v.trim() }) }); } }));
    });
    const mk = (k, title) => {
      const i = el('input', { type: 'number', min: 0, max: last(), class: 'sp-num', value: S.beat[k], title, dataset: { k: `pl-beat-${k}` } });
      i.addEventListener('input', () => { S.beat[k] = i.value; });
      labels.push(() => { i.placeholder = String(here()[k]); });
      return i;
    };
    const from = mk('from', 'The first frame of the beat (empty: the selected frames, or the playhead)'), to = mk('to', 'The last frame of the beat (empty: the selected frames, or half a second on)');
    const text = el('input', { type: 'text', value: S.beat.text, placeholder: 'e.g. Hana notices the letter and freezes', title: 'What happens in these frames', dataset: { k: 'pl-beat-text' } });
    text.addEventListener('input', () => { S.beat.text = text.value; });
    const add = async () => {
      const said = S.beat.text.trim();
      if (!said) { ctx.toast('Say what happens in these frames first', 'warn'); text.focus(); return; }
      const d = here(), a = PM.asFrame(S.beat.from === '' ? d.from : S.beat.from, last()), b = PM.asFrame(S.beat.to === '' ? d.to : S.beat.to, last());
      if (a == null || b == null) { ctx.toast('Give the first and last frame as numbers', 'warn'); return; }
      const typed = S.beat;
      S.beat = { from: '', to: '', text: '' };
      if (await patchPlan({ beats: PM.addBeat(beats, { start: Math.min(a, b), end: Math.max(a, b), text: said }) }) === undefined) { S.beat = typed; kit.rebuild(); }
    };
    return block('beats', beats.length ? el('div', { class: 'pl-list' }, list) : null,
      el('div', { class: 'pl-add' }, el('span', {}, 'frames'), from, el('span', {}, 'to'), to, text,
        btn('Add beat', add, 'primary sp-mini', 'Add this story moment to the plan')));
  }

  function posesBlock() {
    const poses = plan().key_poses || [];
    const list = poses.map((p, i) => el('div', { class: 'pl-entry' },
      el('div', { class: 'pl-item pl-top' }, chip(p.frame, p.frame, 'this key pose'), iconBtn('trash', 'Remove this key pose', () => patchPlan({ key_poses: PM.dropItem(poses, i) }), 'danger')),
      textInput({ key: `pl-pose-${i}`, value: p.text, tag: 'textarea', rows: 1, title: 'The pose', onCommit: (v) => { if (v.trim()) patchPlan({ key_poses: PM.setItem(poses, i, { text: v.trim() }) }); } })));
    const text = el('input', { type: 'text', value: S.pose.text, placeholder: 'e.g. Hana flinches back, hand to her chest', title: 'The pose at the playhead', dataset: { k: 'pl-pose-text' } });
    text.addEventListener('input', () => { S.pose.text = text.value; });
    const add = async () => {
      const said = S.pose.text.trim();
      if (!said) { ctx.toast('Describe the pose first', 'warn'); text.focus(); return; }
      S.pose.text = '';
      if (await patchPlan({ key_poses: [...poses, { frame: kit.frame(), text: said }].sort((a, b) => a.frame - b.frame) }) === undefined) { S.pose.text = said; kit.rebuild(); }
    };
    const addBtn = btn('', add, 'primary sp-mini', 'Add a key pose at the playhead');
    labels.push(() => { addBtn.textContent = `Add at frame ${kit.frame()}`; });
    return block('key_poses', poses.length ? el('div', { class: 'pl-list' }, list) : null, el('div', { class: 'pl-add' }, text, addBtn));
  }

  function contactsBlock() {
    const contacts = plan().contacts || [], cast = names();
    const list = contacts.map((c, i) => {
      const move = retime('this contact’s frames', () => patchPlan({ contacts: PM.setItem(contacts, i, PM.retimed({ start: c.start, end: c.end ?? last() }, ctx.state.range, kit.frame())) }));
      return el('div', { class: 'pl-entry' },
        el('div', { class: 'pl-item' },
          selectInput({ key: `pl-contact-who-${i}`, value: c.who, title: 'Whose foot or hand',
            options: [...cast.map((n) => [n, n]), ...(cast.includes(c.who) ? [] : [[c.who, `${c.who} (not in this shot)`]])], onCommit: (v) => patchPlan({ contacts: PM.setItem(contacts, i, { who: v }) }) }),
          selectInput({ key: `pl-contact-part-${i}`, value: c.part, title: 'Which foot or hand', options: PM.PARTS, onCommit: (v) => patchPlan({ contacts: PM.setItem(contacts, i, { part: v }) }) }),
          iconBtn('trash', 'Remove this contact', () => patchPlan({ contacts: PM.dropItem(contacts, i) }), 'danger')),
        el('div', { class: 'pl-item pl-top' }, chip(c.start, c.end ?? last(), 'where this contact starts'), move),
        textInput({ key: `pl-contact-note-${i}`, value: c.note || '', tag: 'textarea', rows: 1, placeholder: 'why, e.g. she pivots on this foot', title: 'Why it must stay put (optional)', onCommit: (v) => patchPlan({ contacts: PM.setItem(contacts, i, { note: v.trim() }) }) }));
    });
    const who = selectInput({ key: 'pl-contact-new-who', value: S.contact.who || cast[0] || '', title: 'Whose foot or hand', options: cast.length ? cast.map((n) => [n, n]) : [['', 'Nobody is cast yet']], onCommit: (v) => { S.contact.who = v; } });
    const part = selectInput({ key: 'pl-contact-new-part', value: S.contact.part, title: 'Which foot or hand', options: PM.PARTS, onCommit: (v) => { S.contact.part = v; } });
    const add = () => {
      const name = S.contact.who || cast[0];
      if (!name) { ctx.toast('Cast a character in this shot first', 'warn'); return; }
      const d = here();
      patchPlan({ contacts: [...contacts, { who: name, part: S.contact.part, start: d.range ? d.from : kit.frame(), end: d.range ? d.to : last() }] });
    };
    const addBtn = btn('', add, 'primary sp-mini', 'Add a contact over the selected frames (shift-drag on the timeline), or from the playhead to the end of the shot');
    labels.push(() => { const d = here(); addBtn.textContent = d.range ? `Add for ${PM.rangeText(d.from, d.to)}` : `Add from frame ${kit.frame()}`; });
    return block('contacts', contacts.length ? el('div', { class: 'pl-list' }, list) : null, el('div', { class: 'pl-add' }, who, part, addBtn));
  }

  // ---- the checklist ----------------------------------------------------------------------------------------------------------------------
  function criterion(item) {
    const v = PM.view(item, resultOf(item.id));
    const r = { item };
    r.mark = el('span', { class: `pl-mark st-${v.status}`, role: 'img', 'aria-label': v.word });
    r.word = el('span', { class: 'pl-word' });
    r.how = el('small', { class: 'pl-how' });
    r.why = el('p', { class: 'pl-why', hidden: true });
    r.go = item.kind === 'judged' ? null : el('button', { type: 'button', class: 'sp-mini pl-go', hidden: true, onclick: () => { if (r.at != null) ctx.setFrame(r.at); } });
    const text = textInput({ key: `pl-acc-${item.id}`, value: item.text, tag: 'textarea', rows: 1, title: 'What must be true for the shot to be done', onCommit: (t) => { if (t.trim() && t.trim() !== item.text) patchPlan({ acceptance: [{ id: item.id, text: t.trim() }] }); } });
    const body = [el('div', { class: 'pl-crit-h' }, r.mark, text, iconBtn('trash', 'Remove this point from the checklist', () => patchPlan({ acceptance: [{ id: item.id, remove: true }] }), 'danger')),
      el('div', { class: 'pl-meta' }, r.how, r.word), r.why, r.go];
    if (item.kind === 'judged') {
      const tick = (st) => patchPlan({ acceptance: [{ id: item.id, status: PM.view(item, resultOf(item.id)).status === st ? 'open' : st }] });
      r.ticks = [['pass', btn('Passes', () => tick('pass'), 'sp-mini', 'Tick it: this is what you wanted. Press again to take the tick back')],
        ['fail', btn('Not yet', () => tick('fail'), 'sp-mini', 'Mark it as not there yet. Press again to take the mark back')]];
      const noteIn = textInput({ key: `pl-note-${item.id}`, value: item.note_by && item.note_by !== 'user' ? '' : item.note || '', placeholder: 'Your note: what you see', title: 'A note about what you see, for you and the director',
        onCommit: (t) => patchPlan({ acceptance: [{ id: item.id, note: t.trim() }] }) });
      body.push(el('div', { class: 'pl-ticks' }, r.ticks.map(([, b]) => b), noteIn));
      if (item.note_by && item.note_by !== 'user' && item.note) body.push(el('p', { class: 'pl-agent-note' }, `${item.note_by} wrote: ${item.note}`));
    }
    r.node = el('div', { class: `pl-crit st-${v.status}`, dataset: { id: item.id } }, body);
    rows.push(r);
    return r.node;
  }

  function addForm() {
    const a = S.add, cast = names();
    if (a.type === 'direction' && !a.who && cast.length) a.who = cast[0];   // a way of travelling is somebody's: the studio needs to know whose
    const kinds = el('div', { class: 'sp-seg', role: 'group', 'aria-label': 'Who decides' }, [
      ['measured', 'The studio measures it', 'Pick something the studio can check from the rig: it is ticked for you, live'],
      ['judged', 'I judge it', 'A sentence only you can judge (“Hana reads as surprised”): you tick it']].map(([k, label, title]) => el('button', {
      type: 'button', class: a.kind === k ? 'on' : '', title, 'aria-pressed': String(a.kind === k), onclick: () => { a.kind = k; kit.rebuild(); } }, label)));
    const now = PM.checkWords({ type: a.type, who: a.who, dir: a.dir, area: a.area, min: parseFloat(a.min) >= 0 ? parseFloat(a.min) : null, max: parseFloat(a.max) >= 0 ? parseFloat(a.max) : null });
    const text = el('input', { type: 'text', value: a.text, placeholder: a.kind === 'judged' ? 'e.g. Hana reads as surprised' : `or say it your way (now: “${now}”)`,
      title: 'The point on the checklist, in your words', dataset: { k: 'pl-new-text' } });
    text.addEventListener('input', () => { a.text = text.value; });
    const parts = [kinds];
    if (a.kind === 'measured') {
      const k = PM.checkKind(a.type);
      parts.push(row('Measure', k.hint, selectInput({ key: 'pl-new-type', value: a.type, options: PM.CHECK_KINDS.map((x) => [x.type, x.label]), title: 'What the studio checks', onCommit: (v) => { a.type = v; kit.rebuild(); } })));
      if (k.fields.includes('who')) {
        const one = a.type === 'direction';   // (every other kind may mean everyone in the shot)
        parts.push(row('Who', one ? 'Whose travel across the frame it is about.' : 'Whose movement it is about. Empty: everyone in the shot.',
          selectInput({ key: 'pl-new-who', value: a.who, title: 'Who', options: [...(one ? [] : [['', 'Everyone']]), ...cast.map((n) => [n, n])], onCommit: (v) => { a.who = v; kit.rebuild(); } })));
      }
      if (k.fields.includes('dir')) parts.push(row('Direction', 'The way they travel across the shot, as the camera sees it.', selectInput({ key: 'pl-new-dir', value: a.dir, title: 'Direction', options: PM.DIRS, onCommit: (v) => { a.dir = v; kit.rebuild(); } })));
      if (k.fields.includes('area')) parts.push(row('Inside', 'How much of the picture they must stay in.', selectInput({ key: 'pl-new-area', value: a.area, title: 'Inside', options: PM.AREAS, onCommit: (v) => { a.area = v; kit.rebuild(); } })));
      if (k.fields.includes('min')) {
        const num = (key, title) => { const i = el('input', { type: 'number', min: 0, step: 0.1, class: 'sp-num', value: a[key], placeholder: 'any', title, dataset: { k: `pl-new-${key}` } }); i.addEventListener('input', () => { a[key] = i.value; }); return i; };
        parts.push(row('Seconds', 'Between this shortest and this longest. Either can stay empty.', num('min', 'Shortest, in seconds'), 'to', num('max', 'Longest, in seconds')));
      }
    }
    parts.push(text, el('div', { class: 'sp-actions' }, btn('Add to the checklist', async () => {
      const r = PM.newCriterion(a);
      if (r.error) { ctx.toast(r.error, 'warn'); return; }
      const typed = a.text;
      a.text = '';
      if (await patchPlan({ acceptance: [r.item] }) === undefined) { a.text = typed; kit.rebuild(); }
    }, 'primary', 'Put this point on the checklist')));
    return el('details', { class: 'sp-sub pl-addbox', open: S.addOpen, ontoggle: (e) => { S.addOpen = e.currentTarget.open; } }, el('summary', {}, 'Add a point to the checklist'), el('div', { class: 'sp-body' }, parts));
  }

  function checklistBlock() {
    const items = plan().acceptance || [];
    done = el('p', { class: 'pl-done', hidden: true });
    return block('acceptance', done, items.length ? el('div', { class: 'pl-list' }, items.map(criterion)) : note('Nothing yet. Add what must be true for this shot to be finished, or ask the director to draft the plan.'), addForm());
  }

  // ---- asking the director ---------------------------------------------------------------------------------------------------------------
  async function askDraft(sources) {
    const text = PM.askText(shot(), sources);
    let sent = false;
    try { sent = await (kit.sendToDirector || (async (t) => (await import('./director.js')).sendToDirector(t)))(text); } catch (e) { console.error(e); }
    if (sent) { ctx.toast('The director has your request', 'ok'); ctx.showTab('right', 'director'); }
    else ctx.toast('The director could not be asked just now. Start a conversation in the Director tab, or write the plan yourself.', 'warn', 6500);
  }

  // ---- the section ------------------------------------------------------------------------------------------------------------------------
  function build() {
    rows = []; chips = []; labels = []; done = null;
    const s = shot(), sources = PM.planSources(s, ctx.sceneDoc ? ctx.sceneDoc() : null);
    const ask = sources.length
      ? btn('Draft the plan from the script', () => askDraft(sources), 'primary', `Ask the director to write this plan from the ${PM.plural(sources.length, 'script line')} the shot was made from. Nothing is drawn; you read and change what it writes`)
      : btn('Ask the director to draft it', () => askDraft(sources), '', 'Ask the director to write this plan from what happens in the shot. Nothing is drawn; you read and change what it writes');
    kit.live(() => {
      const f = kit.frame();
      for (const c of chips) c.classList.toggle('now', f >= +c.dataset.a && f <= +c.dataset.b);
      syncLabels();
    });
    const body = [
      note('What this shot is for and when it is done. The director reads it before it stages or draws, each drawing is told its story moment, and the studio checks the list at the end. Everything is optional: write what helps.'),
      el('div', { class: 'sp-actions' }, ask),
      textField('purpose', true),
      beatsBlock(),
      textField('composition'),
      textField('screen_direction'),
      contactsBlock(),
      posesBlock(),
      textField('timing'),
      textField('layer_strategy'),
      checklistBlock(),
    ];
    syncLabels();
    soon();
    return body;
  }

  // The small text boxes of the plan grow with what is written in them, so a beat or a point of the checklist reads in full.
  const grow = (t) => { if (!t.scrollHeight) return; t.style.height = 'auto'; t.style.height = `${Math.min(220, t.scrollHeight + 2)}px`; };   // (nothing to measure while the section is closed)
  const growAll = (section) => { for (const t of section.querySelectorAll('textarea')) { t.classList.add('pl-grow'); grow(t); } };

  return {
    build,
    attach(section) {
      hintEl = section.querySelector('.sp-sec-h');
      paint();
      for (const t of section.querySelectorAll('textarea')) t.classList.add('pl-grow');
      section.addEventListener('input', (e) => { if (e.target.tagName === 'TEXTAREA') grow(e.target); });
      section.addEventListener('toggle', () => { if (section.open) growAll(section); });
      setTimeout(() => growAll(section), 0);   // once it is in the page
    },
    count: (s) => PM.beatsOf(s).length,
  };
}
