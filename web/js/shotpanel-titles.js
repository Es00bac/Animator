// The "Titles" section of the Shot tab: words on the picture. Pick a kind of title, type the words and they show on the picture at
// the playhead before anything is saved (a preview from the studio, which builds the shapes: animator/titles.py); then add it.
// A title already in the shot is edited here too, and its timing on the timeline. Every control says what it does in one line.
// "Ask the director" sends the same request in words. The person's edits go through the studio's usual reason prompt (api.js).
import { el } from './ui.js';
import { btn, iconBtn, note, numInput, row, segmented, selectInput, textInput, fmt } from './shotpanel-ui.js';
import { ANCHORS, TEMPLATE_ICON, askSentence, fieldsToText, isTitle, secondsText, textToFields, titleLayers } from './titles.js';

const S = { template: 'opening_title', values: {}, length: null, wish: '', editWish: '', status: '', previewing: false };
let catalog = null, loading = null, loadError = '', hooked = false;

function loadCatalog(api) {
  loading ||= Promise.all([api.get('/api/title-templates'), api.get('/api/fonts')])
    .then(([templates, fonts]) => { catalog = { templates, fonts }; loadError = ''; })
    .catch((e) => { loadError = e.message || String(e); })
    .finally(() => { loading = null; });
  return loading;
}

const OUTLINES = [['none', 'None'], ['thin', 'Thin'], ['thick', 'Thick']];
const SHADOWS = [['none', 'None'], ['soft', 'Soft'], ['hard', 'Hard'], ['glow', 'Glow']];
const BOXES = [['none', 'Nothing'], ['plate', 'A plate behind the words'], ['band', 'A strip across the picture'], ['dim', 'Darken the whole picture']];
const INS = [['fade', 'Fade in'], ['slide', 'Slide in'], ['type', 'Type out'], ['none', 'Just appear']];
const OUTS = [['fade', 'Fade out'], ['slide', 'Slide out'], ['none', 'Just disappear']];
const SIDES = [['left', 'The left'], ['right', 'The right'], ['top', 'The top'], ['bottom', 'The bottom']];
const MOTIONS = [['none', 'Stays in place'], ['roll', 'Rolls up like credits'], ['crawl', 'Crawls across']];

const outlineName = (o) => (!o ? 'none' : o.width <= 0.05 ? 'thin' : 'thick');
const shadowName = (s) => (!s ? 'none' : !s.blur ? 'hard' : !s.dx && !s.dy ? 'glow' : 'soft');
const boxName = (b) => (b ? b.kind : 'none');

// A slider and a number box that stay in step; `onCommit` fires when the change is finished.
function slider({ key, value, min, max, step, onCommit, title }) {
  const range = el('input', { type: 'range', min, max, step, value, 'aria-label': title, title, dataset: { k: `${key}-r` } });
  const num = numInput({ key, value, step, min, max, onCommit: (v) => { range.value = v; onCommit(v); }, title, cls: 'sp-num-s' });
  range.addEventListener('input', () => { num.value = fmt(+range.value); });
  range.addEventListener('change', () => onCommit(+range.value));
  return [range, num];
}

export function createTitles(kit) {
  const ctx = kit.ctx, api = kit.api;
  let timer = 0, seq = 0, lastDraft = null, notesEl = null;
  const statusEls = { add: null, edit: null };
  const tpl = (id) => catalog.templates.find((t) => t.id === id) || catalog.templates[0];
  const shotUrl = () => `/api/shots/${kit.shot().id}`;

  // ---- The picture shows what is being typed -------------------------------------------------------------------------
  function setStatus(text, bad = false, which = 'add') {
    if (which === 'add') S.status = text;
    const e = statusEls[which];
    if (e) { e.textContent = text; e.className = `sp-status ${bad ? 'bad' : ''}`; }
  }
  function clearDraft() {
    seq++; clearTimeout(timer); lastDraft = null; S.previewing = false;
    if (ctx.state.draft) { ctx.state.draft = null; ctx.emit('draft'); }
  }
  // Ask the studio for the shapes of the title as it would be, then hand them to the stage (ctx.state.draft). A new title is
  // shifted so the playhead falls once it has come in; a change to a title already in the shot keeps its timing.
  function showDraft(body, layerId, onResult) {
    clearTimeout(timer);
    const shot = kit.shot();
    if (!shot) return;
    lastDraft = { body, layerId, onResult };
    if (!layerId) S.previewing = true;   // a new title is being typed: the form shows it again whenever the panel is drawn
    const which = layerId ? 'edit' : 'add', mine = ++seq;
    timer = setTimeout(async () => {
      try {
        const r = await api.post('/api/titles/preview', { shot_id: shot.id, ...(layerId ? { layer_id: layerId } : { frame: kit.frame() }), ...body });
        if (mine !== seq || kit.shot()?.id !== shot.id) return;
        ctx.state.draft = { shotId: shot.id, layerId: layerId || null, shapes: r.shapes };
        ctx.emit('draft');
        if (onResult) onResult(r);
        if (r.title?.info?.warning) setStatus(r.title.info.warning, true, which);
        else setStatus(layerId ? 'Showing your change on the picture. It is saved when you leave the box.' : 'Showing on the picture at the playhead. Add it to keep it.', false, which);
        if (notesEl) notesEl.textContent = (r.notes || []).join(' ');
      } catch (e) { if (mine === seq) setStatus(e.message, true, which); }
    }, 150);
  }
  ctx.on('frame', () => { if (lastDraft && !lastDraft.layerId && !ctx.state.playing) showDraft(lastDraft.body, null, lastDraft.onResult); });   // a new title follows the playhead
  ctx.on('tab', ({ area, tab }) => { if (area === 'left' && tab !== 'shot') clearDraft(); });
  ctx.on('shot', () => { if (ctx.state.draft && ctx.state.draft.shotId !== ctx.state.shot?.id) clearDraft(); });

  async function sendAsk(text) {
    let sent = false;
    try { sent = await (kit.sendToDirector || (async (t) => (await import('./director.js')).sendToDirector(t)))(text); } catch (e) { console.error(e); }
    if (sent) { ctx.toast('The director has your request', 'ok'); ctx.showTab('right', 'director'); }
    else ctx.toast('The director could not be asked just now. Start a conversation in the Director tab, or add the title yourself.', 'warn', 6500);
    return sent;
  }

  // ---- Adding a title --------------------------------------------------------------------------------------------------
  function newForm() {
    const t = tpl(S.template), fps = kit.shot().fps || 24;
    const vals = S.values[t.id] || (S.values[t.id] = textToFields(t, ''));
    const words = () => fieldsToText(vals);
    const body = () => ({ template: t.id, text: words(), ...(S.length ? { seconds: S.length } : {}) });
    const typed = (fill) => { if (words().trim() || t.id === 'end_credits') showDraft(body(), null, fill); else { clearDraft(); setStatus(''); } };

    const kinds = el('div', { class: 'ti-kinds', role: 'group', 'aria-label': 'Kind of title' }, catalog.templates.map((x) => el('button', {
      type: 'button', class: `ti-kind${x.id === t.id ? ' on' : ''}`, 'aria-pressed': String(x.id === t.id), title: x.hint,
      onclick: () => { S.template = x.id; clearDraft(); setStatus(''); kit.rebuild(); },
    }, el('span', { class: 'ti-ico' }, TEMPLATE_ICON[x.id] || 'T'), el('span', { class: 'ti-kname' }, x.label))));
    statusEls.add = el('div', { class: 'sp-status', role: 'status', 'aria-live': 'polite' }, S.status);
    notesEl = el('p', { class: 'sp-note' });
    let creditsBox = null;

    const inputs = t.fields.map((f, i) => {
      const multi = f.multiline || (i === t.fields.length - 1 && String(vals[i]).includes('\n'));
      const input = textInput({ key: `ti-new-${t.id}-${i}`, value: vals[i], tag: multi ? 'textarea' : 'input', rows: t.id === 'end_credits' ? 9 : 3,
        placeholder: f.placeholder, onCommit: (v) => { vals[i] = v; } });
      input.addEventListener('input', () => { vals[i] = input.value; typed(); });
      if (t.id === 'end_credits') { input.classList.add('ti-credits'); creditsBox = input; }
      return row(f.label, f.hint, input);
    });
    const secs = numInput({ key: 'ti-len', value: S.length, step: 0.5, min: 0.1, width: '70px', title: `How long it stays on screen, in seconds (usually ${t.seconds || 'as long as the text needs'})`,
      onCommit: (v) => { S.length = v; typed(); } });
    secs.placeholder = t.seconds ? String(t.seconds) : 'auto';
    secs.addEventListener('input', () => { S.length = parseFloat(secs.value) || null; });
    const startLine = el('div', { class: 'ti-when' });
    kit.live(() => { const f = kit.frame(); startLine.textContent = `It starts at the playhead: ${secondsText(f, fps)} (frame ${f})`; });
    startLine.textContent = `It starts at the playhead: ${secondsText(kit.frame(), fps)} (frame ${kit.frame()})`;
    const wish = textInput({ key: 'ti-wish', value: S.wish, placeholder: 'or say it in words: “opening titles: Blue Hour, a film by me”', title: 'Describe the title and the director will make it',
      onCommit: (v) => { S.wish = v; } });
    wish.addEventListener('input', () => { S.wish = wish.value; });

    const add = (where) => addTitle(t, words(), where);
    const actions = [btn('Add to the shot', () => add('shot'), 'primary', 'Put the title in this shot, starting at the playhead'),
      t.id === 'end_credits' ? btn('Add as a new last shot', () => add('new'), '', 'Make a shot of its own at the end of the project, as long as the roll needs') : null,
      btn('Ask the director', () => askNew(t, words()), '', 'Send this request to the director in plain words and let them make it')];
    if (t.id === 'end_credits' && !vals[0]) {   // the list made from the project appears for editing
      typed((r) => { if (!vals[0] && creditsBox && r.title) { vals[0] = r.title.text; creditsBox.value = vals[0]; } });
    } else if (S.previewing && words().trim()) typed();
    return [kinds, note(t.hint), ...inputs,
      row('Length', 'How long it stays on screen, in seconds. Empty uses the usual.', secs, 's'), startLine,
      row('Ask in words', 'The director can add it for you, or answer a question about it.', wish),
      el('div', { class: 'sp-actions' }, actions), notesEl, statusEls.add];
  }

  async function addTitle(t, text, where) {
    const shot = kit.shot();
    if (!text.trim() && t.id !== 'end_credits') { ctx.toast('Type the words first', 'warn'); return; }
    clearDraft();
    const length = S.length ? { seconds: S.length } : {};
    if (where === 'new') {
      const project = ctx.state.project;
      if (!project) { ctx.toast('Open a project first', 'warn'); return; }
      try {
        const r = await api.post(`/api/projects/${project.id}/credits`, { text, ...length });
        await ctx.refresh('project');
        await ctx.openShot(r.shot_id);
        S.values[t.id] = null; S.length = null; setStatus('');
        ctx.toast(r.notes?.length ? `Credits added as the last shot. ${r.notes.join(' ')}` : 'Credits added as the last shot', 'ok', 6500);
      } catch (e) { ctx.toast(e.message, 'error', 6500); }
      return;
    }
    const layer = await kit.run(() => api.post(`${shotUrl()}/titles`, { template: t.id, text, start: kit.frame(), ...length }), 'Title added');
    if (!layer) return;
    S.values[t.id] = null; S.wish = ''; S.length = null; setStatus('');
    ctx.select('layerId', layer.id);
    if (layer.title?.info?.warning) ctx.toast(layer.title.info.warning, 'warn', 8000);
  }

  async function askNew(t, words) {
    const fps = kit.shot().fps || 24, wish = S.wish.trim();
    if (!wish && !words.trim() && t.id !== 'end_credits') { ctx.toast('Type the words, or say what you want in the box below them', 'warn'); return; }
    const sent = await sendAsk(askSentence({ label: t.label, template: t.id, words, wish, startText: secondsText(kit.frame(), fps), lengthText: S.length ? `${S.length} s` : '' }));
    if (sent) { clearDraft(); S.wish = ''; kit.rebuild(); }
  }

  // ---- The titles in this shot, and the editor for the selected one --------------------------------------------------
  function list(titles) {
    const sel = ctx.state.selection.layerId, fps = kit.shot().fps || 24;
    return el('div', { class: 'ti-list' }, titles.map((l) => {
      const t = l.title;
      return el('div', { class: `ti-item${l.id === sel ? ' sel' : ''}`, role: 'button', tabindex: '0', title: 'Select this title to change it; drag its bar on the timeline to retime it',
        onclick: () => { ctx.select('layerId', l.id); const f = kit.frame(); if (f < t.start || f >= t.end) ctx.setFrame(Math.min(t.end - 1, t.start + (t.in_frames || 0) + 1)); },
        onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.currentTarget.click(); } } },
      el('span', { class: 'ti-ico' }, TEMPLATE_ICON[t.template] || 'T'),
      el('span', { class: 'ti-iname' }, l.name), el('small', {}, `${secondsText(t.start, fps)} – ${secondsText(t.end, fps)}`),
      iconBtn('trash', 'Remove this title', () => removeTitle(l), 'danger'));
    }));
  }

  async function removeTitle(l) {
    const ok = await ctx.modal('Remove this title?', el('p', {}, `Take “${l.name}” off the picture? You can add it again later.`), [{ label: 'Keep', value: false }, { label: 'Remove', value: true, primary: true }]);
    if (!ok) return;
    clearDraft();
    if (ctx.state.selection.layerId === l.id) ctx.select('layerId', null);
    kit.run(() => api.del(`${shotUrl()}/layers/${l.id}`), 'Title removed');
  }

  function editor(layer) {
    const t = layer.title, st = t.style, shot = kit.shot(), fps = shot.fps || 24, tp = tpl(t.template);
    const patch = (changes, msg) => { clearDraft(); return kit.run(() => api.patch(`${shotUrl()}/titles/${layer.id}`, changes), msg); };
    const style = (changes, msg) => patch({ style: changes }, msg);
    const key = (k) => `te-${k}`;
    const vals = textToFields(tp, t.text);
    const fields = tp.fields.map((f, i) => {
      const multi = f.multiline || (i === tp.fields.length - 1 && String(vals[i]).includes('\n'));
      const input = textInput({ key: key(`f${i}`), value: vals[i], tag: multi ? 'textarea' : 'input', rows: t.template === 'end_credits' ? 9 : 3, placeholder: f.placeholder,
        onCommit: (v) => { vals[i] = v; const text = fieldsToText(vals); if (text.trim()) patch({ text }); } });
      input.addEventListener('input', () => { vals[i] = input.value; showDraft({ text: fieldsToText(vals) }, layer.id); });
      if (t.template === 'end_credits') input.classList.add('ti-credits');
      return row(f.label, f.hint, input);
    });
    const pick = (opts, value, onCommit, k, title) => selectInput({ key: key(k), value, options: opts, onCommit, title });

    // the font: the looks first (each is the best installed family for it), then every installed font
    const { looks, families } = catalog.fonts;
    const fontSel = el('select', { 'aria-label': 'Font', title: 'The typeface', dataset: { k: key('font') } },
      el('optgroup', { label: 'Looks: the best one installed here' }, looks.map((l) => el('option', { value: l.family }, `${l.label} (${l.family})`))),
      el('optgroup', { label: 'Every installed font' }, [...(families.some((f) => f.family === st.font) ? [] : [{ family: st.font }]), ...families].map((f) => el('option', { value: f.family }, f.family))));
    fontSel.value = st.font;
    fontSel.addEventListener('change', () => style({ font: fontSel.value }));
    const weights = families.find((f) => f.family === st.font)?.weights || [];
    const canBold = weights.some((w) => w >= 600) && weights.some((w) => w <= 500);
    const bold = el('input', { type: 'checkbox', checked: st.weight >= 600, disabled: !canBold, 'aria-label': 'Bold', dataset: { k: key('bold') }, onchange: (e) => style({ weight: e.target.checked ? 700 : 400 }) });
    const [sizeR, sizeN] = slider({ key: key('size'), value: st.size, min: 1, max: 20, step: 0.1, title: 'Size', onCommit: (v) => style({ size: v }) });
    const color = (k, value, what) => el('input', { type: 'color', class: 'ti-color', value, 'aria-label': what, title: what, dataset: { k: key(k) }, onchange: (e) => style({ [k]: e.target.value }) });
    const anchors = el('div', { class: 'ti-anchors', role: 'group', 'aria-label': 'Where it sits' }, ANCHORS.map(([a, label]) => el('button', {
      type: 'button', class: st.anchor === a ? 'on' : '', 'aria-pressed': String(st.anchor === a), title: label, 'aria-label': label, onclick: () => style({ anchor: a, dx: 0, dy: 0 }) })));
    const motion = t.motion || 'none';
    const anim = (changes) => patch(changes);
    const startIn = numInput({ key: key('start'), value: Math.round((t.start / fps) * 100) / 100, step: 0.1, min: 0, width: '70px', title: 'When it first shows, in seconds into this shot',
      onCommit: (v) => patch({ start: Math.max(0, Math.round(v * fps)) }) });
    const lastsIn = numInput({ key: key('len'), value: Math.round(((t.end - t.start) / fps) * 100) / 100, step: 0.1, min: 0.1, width: '70px', title: 'How long it stays, in seconds',
      onCommit: (v) => patch({ seconds: v }) });
    const askBox = textInput({ key: key('ask'), value: S.editWish, placeholder: 'e.g. bigger, and slide in from the right', title: 'Tell the director what to change', onCommit: (v) => { S.editWish = v; } });
    askBox.addEventListener('input', () => { S.editWish = askBox.value; });
    statusEls.edit = el('div', { class: 'sp-status', role: 'status', 'aria-live': 'polite' });
    const warn = t.info?.warning ? el('p', { class: 'sp-note ti-warn' }, t.info.warning) : null;

    return el('div', { class: 'ti-editor' },
      el('div', { class: 'sp-subhead' }, `Change “${layer.name.length > 30 ? `${layer.name.slice(0, 29)}…` : layer.name}”`),
      warn,
      row('Kind', 'Switch it to another kind to restyle it. The words stay.', pick(catalog.templates.map((x) => [x.id, x.label]), t.template, (v) => patch({ template: v }), 'kind')),
      ...fields,
      row('Typeface', 'The letters. “Looks” choose the best one installed on this computer.', fontSel),
      row('Bold', 'Heavier letters.', el('label', { class: 'sp-check', title: canBold ? '' : 'This typeface has only one weight' }, bold, ' Bold')),
      row('Size', 'How big the letters are, as a share of the picture’s height.', sizeR, sizeN),
      row('Colors', 'The words, and an accent for small labels and bars.', color('color', st.color, 'Color of the words'), color('accent', st.accent, 'Accent color')),
      row('Outline', 'A dark edge around the letters so they stay readable over any picture.', pick(OUTLINES, outlineName(st.outline), (v) => style({ outline: v }), 'outline')),
      row('Shadow', 'A soft shadow that lifts the letters off the picture.', pick(SHADOWS, shadowName(st.shadow), (v) => style({ shadow: v }), 'shadow')),
      row('Behind it', 'Something behind the words: a plate, a strip, or a darker picture.', pick(BOXES, boxName(st.box), (v) => style({ box: v }), 'box')),
      row('Position', 'Where the words sit, inside the title-safe area (the dashed line in Safe areas).', anchors),
      row('Line up', 'How lines line up with each other.', segmented([['left', 'Left'], ['center', 'Center'], ['right', 'Right']], () => st.align, (v) => style({ align: v }), 'Line up')),
      row('Nudge', 'Move it from that spot: percent of the picture’s width, and of its height.',
        numInput({ key: key('dx'), value: st.dx, step: 0.5, width: '64px', title: 'Sideways, in percent of the picture', onCommit: (v) => style({ dx: v }) }),
        numInput({ key: key('dy'), value: st.dy, step: 0.5, width: '64px', title: 'Up or down, in percent of the picture', onCommit: (v) => style({ dy: v }) })),
      row('Comes in', 'How it appears: fade, slide in from an edge, or typed out letter by letter.', pick(INS, t.in, (v) => anim({ in: v }), 'in')),
      row('Goes out', 'How it leaves.', pick(OUTS, t.out, (v) => anim({ out: v }), 'out')),
      t.in === 'slide' || t.out === 'slide' ? row('Slides from', 'The edge it slides in from and out to.', pick(SIDES, t.side, (v) => anim({ side: v }), 'side')) : null,
      row('Movement', 'A credits roll climbs the picture at one steady speed; a crawl runs one line across a strip.', pick(MOTIONS, motion, (v) => anim({ motion: v }), 'motion')),
      row('Starts at', 'When it first shows, in seconds into this shot.', startIn, 's',
        btn('Playhead', () => patch({ start: kit.frame() }), 'sp-mini', 'Start it at the playhead and keep its length')),
      row('Stays for', 'How long it stays on the picture, in seconds.', lastsIn, 's',
        btn('To playhead', () => { const f = kit.frame() + 1; if (f > t.start) patch({ end: f }); else ctx.toast('The playhead is before the title starts', 'warn'); }, 'sp-mini', 'End it with the frame at the playhead')),
      note('You can also drag the title’s bar on the timeline: its ends change the timing, its middle moves it.'),
      row('Ask the director', 'Describe a change in words and let the director make it.', askBox,
        btn('Ask', async () => {
          const wish = S.editWish.trim();
          if (!wish) { ctx.toast('Say what should change first', 'warn'); return; }
          if (await sendAsk(askSentence({ title: layer.name, wish }))) { S.editWish = ''; kit.rebuild(); }
        }, '', 'Send it to the director')),
      statusEls.edit,
      el('div', { class: 'sp-actions' }, btn('Remove this title', () => removeTitle(layer), 'ghost danger', 'Take this title off the picture')));
  }

  // ---- The section ------------------------------------------------------------------------------------------------------
  function build() {
    const shot = kit.shot();
    statusEls.add = statusEls.edit = notesEl = null;
    if (!catalog) {
      if (!loading) loadCatalog(api).then(() => kit.rebuild());
      return [note(loadError ? `The studio could not list the title templates (${loadError}). Restart the studio and try again.` : 'Loading the title templates…')];
    }
    const titles = titleLayers(shot), sel = kit.layer();
    const hp = new URLSearchParams(location.hash.slice(1));   // dev hook for screenshots: #draft=lower_third&words=Ada%0ALovelace types a new title into the form
    if (hp.has('draft') && !hooked && tpl(hp.get('draft')).id === hp.get('draft')) {
      hooked = true;
      S.template = hp.get('draft');
      S.values[S.template] = textToFields(tpl(S.template), hp.get('words') || '');
      S.previewing = true;
    }
    return [
      note('Words on the picture: opening titles, names, subtitles, chapter headings and end credits. Choose a kind, type the words and they show on the picture at the playhead.'),
      el('div', { class: 'sp-subhead' }, 'Add a title'),
      ...newForm(),
      titles.length ? el('div', { class: 'sp-subhead' }, `Titles in this shot (${titles.length})`) : null,
      titles.length ? list(titles) : null,
      isTitle(sel) ? editor(sel) : null];
  }

  return { build, clear: clearDraft, count: (shot) => titleLayers(shot).length };
}
