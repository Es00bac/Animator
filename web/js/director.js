// Director (right tab, default): the conversation with the agent that operates the studio for you.
// Contract: GET/POST /api/directors, GET /api/directors/{id}, POST .../message and .../stop; live updates arrive as the studio
// events "director.message" {director_id, role, text, tool?, input?, blob?} and "director.state" {director_id, state}.
//
// `mount` is the Studio's Director tab. `createChat` is the same conversation view for any other host: the design workspaces
// (workspaces.js) mount it scoped to one item by choosing which conversations it lists and how a new one is made.
import { api } from './api.js';
import { el, timeAgo } from './ui.js';
import { STATE_WORD, avatar } from './activity.js';
import { ask, debounced, elapsed, img, zoom } from './review.js';
import { WORKSPACES } from './wsdata.js';

// [button label, text it fills in, what must be open for it to make sense]
const QUICK = [
  ['Describe a new character', 'I want to create a new character. Here is who they are: ', null],
  ['Block out this shot', 'Block out this shot: place the characters and set pieces, set the staging camera, and pose the main key frames. Ask me if anything is unclear.', 'shot'],
  ['Plan in-betweens for the selected layer', 'Plan the in-betweens for the selected layer. Tell me which key drawings are needed first and how many drawings it will take on twos.', 'layer'],
  ['Review open notes', 'Go through the open notes on this shot, fix what you can, and reply to each one.', 'shot'],
];
// Why a Studio shortcut cannot be used right now ('' when it can).
function studioNeed(ctx, need) {
  const sel = ctx.state.selection, layer = sel.layerId || ctx.state.shot?.cast.find((c) => c.id === sel.castId)?.layer_id;
  return need === 'shot' && !ctx.state.shot ? 'Open a shot first' : need === 'layer' && !layer ? 'Select a layer in the timeline first' : '';
}
// What the Studio director is told is open: [[label, value]].
function studioPills(ctx) {
  const st = ctx.state, sel = st.selection, bits = [];
  if (st.project) bits.push(['Project', st.project.name]);
  if (st.shot) bits.push(['Shot', st.shot.name], ['Frame', st.frame]);
  if (st.shot?.scene && st.scene) bits.push(['Scene', st.scene.name]);
  const camera = st.scene?.cameras.find((c) => c.id === sel.cameraId);
  if (camera) bits.push(['Camera', camera.name]);
  const cast = st.shot?.cast.find((c) => c.id === sel.castId), layer = st.shot?.layers.find((l) => l.id === sel.layerId), asset = st.assets.find((a) => a.id === sel.assetId);
  if (cast) bits.push(['Character', cast.name]);
  if (layer) bits.push(['Layer', layer.name]);
  if (asset) bits.push(['Library', asset.name]);
  return bits;
}
const ICONS = [[/pose|rig|joint|walk|preset|expression/, '🦴'], [/camera|stage|shot|object|layout|layer|cast|transition/, '🎬'], [/note|reply/, '📝'],
  [/approve|reject|review|cancel|retry/, '✅'], [/key|draw|inbetween|sheet|background|redraw|variant|composite|generate|image/, '✏️'],
  [/asset|library|style|import/, '📚'], [/guide|frame|render|export|summary|get|list|read|state/, '🔎']];
const toolName = (m) => String(m.tool || 'tool').split('__').pop();
const toolIcon = (name) => (ICONS.find(([re]) => re.test(name)) || [0, '🔧'])[1];
const friendly = (m = '') => (/no route|404|NoneType|has no attribute|not found/i.test(m) ? 'The studio’s director service is not available yet.' : m);
// A tool call's input may arrive as an object or as a JSON string.
const inputOf = (m) => {
  if (m.input && typeof m.input === 'object') return m.input;
  if (typeof m.input === 'string') { try { const v = JSON.parse(m.input); return v && typeof v === 'object' ? v : null; } catch { return null; } }
  return null;
};
const blobsOf = (m) => [...new Set([...(m.blobs || []), m.blob, m.data?.blob].filter(Boolean))];

// ---- minimal markdown: paragraphs, **bold**, *italic*, `code`, links, lists, headings, quotes, code fences -------------------
function inline(text) {
  const out = [], re = /(`[^`\n]+`|\*\*[^*\n]+\*\*|\*[^*\s][^*\n]*\*|\[[^\]\n]+\]\(https?:\/\/[^)\s]+\))/g;
  let last = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const t = m[0];
    if (t[0] === '`') out.push(el('code', {}, t.slice(1, -1)));
    else if (t.startsWith('**')) out.push(el('b', {}, t.slice(2, -2)));
    else if (t[0] === '*') out.push(el('i', {}, t.slice(1, -1)));
    else { const [, label, url] = t.match(/\[([^\]]+)\]\(([^)]+)\)/); out.push(el('a', { href: url, target: '_blank', rel: 'noopener noreferrer' }, label)); }
    last = m.index + t.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}
export function md(text) {
  const lines = String(text ?? '').replace(/\r/g, '').split('\n'), out = [];
  const BUL = /^\s*[-*•]\s+/, NUM = /^\s*\d+[.)]\s+/;
  for (let i = 0; i < lines.length;) {
    const line = lines[i];
    if (/^```/.test(line)) { const buf = []; i++; while (i < lines.length && !/^```/.test(lines[i])) buf.push(lines[i++]); i++; out.push(el('pre', {}, buf.join('\n'))); }
    else if (BUL.test(line) || NUM.test(line)) {
      const re = BUL.test(line) ? BUL : NUM, items = [];
      while (i < lines.length && re.test(lines[i])) items.push(el('li', {}, inline(lines[i++].replace(re, ''))));
      out.push(el(re === BUL ? 'ul' : 'ol', {}, items));
    } else if (/^#{1,4}\s+/.test(line)) { out.push(el('p', { class: 'md-h' }, el('b', {}, inline(line.replace(/^#+\s+/, ''))))); i++; }
    else if (/^>\s?/.test(line)) { const buf = []; while (i < lines.length && /^>\s?/.test(lines[i])) buf.push(lines[i++].replace(/^>\s?/, '')); out.push(el('blockquote', {}, inline(buf.join(' ')))); }
    else if (!line.trim()) i++;
    else {
      const buf = [];
      while (i < lines.length && lines[i].trim() && !/^(```|#{1,4}\s|>)/.test(lines[i]) && !BUL.test(lines[i]) && !NUM.test(lines[i])) buf.push(lines[i++]);
      out.push(el('p', {}, buf.flatMap((l, k) => (k ? [el('br'), ...inline(l)] : inline(l)))));
    }
  }
  return out;
}

// Other modules (the timeline's notes on frame ranges) can ask the open conversation to do something. Resolves true once the
// studio has taken the message, false when there is no director service or it refused (the reason is shown as a toast).
let sender = null, filler = null;
export const sendToDirector = (text) => (sender ? sender(text) : Promise.resolve(false));
// Put words in the message box of that same conversation for the person to finish and send; false when there is none.
export const fillDirector = (text) => { if (!filler) return false; filler(text); return true; };

// The Studio's Director tab: every conversation, the open project and shot as context.
export async function mount(container, ctx) {
  const chat = await createChat(container, ctx, {
    key: 'animator.director',
    // Conversations made in a design workspace carry its name and are never opened here on their own: their director may
    // only design its kind of item, so it could not do the Studio's work. They stay in the picker for anyone who wants one.
    label: (d, title) => (d.workspace ? `${WORKSPACES[d.workspace]?.label || d.workspace} · ${title}` : title),
    auto: (list) => list.filter((d) => !d.workspace),
  });
  ctx.directorChat = chat;   // so the tools' "Ask the director" buttons can put a request in its message box (ctx.askDirector)
  return chat;
}

// opts (all optional; the defaults are the Studio tab):
//   key           localStorage key that remembers the open conversation (none: do not remember)
//   visible(d)    is this conversation listed here (default: all of them)
//   auto(list)    the conversations that may be opened without being asked, newest first wins (default: all of them)
//   label(d, t)   picker text for conversation d whose own title is t
//   scope()       extra fields of POST /api/directors (default: the open project and shot)
//   newHint       help text of the "New conversation" dialog (a string, or a function that returns it)
//   payload()     the context object sent with every message
//   pills()       [[label, value]] shown after "The director also sees:"
//   quick         [[label, text, need, hint]] shortcut buttons; need(key) says why one cannot be used ('' when it can); hint is
//                 the button's tooltip (default: it fills the message box)
//   empty({start})  nodes shown while no conversation is open
//   placeholder   hint in the message box
//   wait          show the "Waiting on you" strip (default true)
//   follow        react to the Director tab and to "director-open" (default true)
// Returns { open(id), sync(), refresh(), reload(), current(), list(), create(auto), setQuick(defs), fill(text), send(text), focus() }.
export async function createChat(container, ctx, opts = {}) {
  const cfg = { key: null, visible: () => true, wait: true, follow: true, need: (n) => studioNeed(ctx, n), pills: () => studioPills(ctx), quick: QUICK, ...opts };
  container.classList.add('dir');
  const S = { list: [], id: null, error: null, loaded: false, drafts: {}, sending: false, newBelow: false };
  const settings = () => ctx.state.overview?.settings || {};
  const cur = () => S.list.find((d) => d.id === S.id) || null;
  const shown = () => S.list.filter((d) => cfg.visible(d));
  const label = (d) => { const t = d.title || `Conversation ${S.list.indexOf(d) + 1}`; return cfg.label ? cfg.label(d, t) : t; };

  const picker = el('select', { 'aria-label': 'Conversation', onchange: (e) => open(e.target.value) });
  const dot = el('i', { class: 'p-state-dot' });
  const top = el('div', { class: 'dir-top' }, dot, picker, el('button', { class: 'sm', title: 'Start a fresh conversation', onclick: () => newSession(false) }, 'New conversation'));
  const wait = el('div', { class: 'dir-wait', hidden: true });
  const log = el('div', { class: 'dir-log' });
  const working = el('div', { class: 'dir-working' });
  const scroll = el('div', { class: 'dir-scroll p-scroll', onscroll: () => { if (near()) { S.newBelow = false; jump.hidden = true; } } }, log, working);
  const jump = el('button', { class: 'dir-jump primary sm', hidden: true, onclick: () => stick(true) }, 'New messages ↓');
  const ctxBox = el('div', { class: 'dir-ctx' });
  let quickBtns = [];
  const quick = el('div', { class: 'dir-quick' });
  function setQuick(defs) {
    quickBtns = (defs || []).map(([l, t, need, hint]) => ({ need, hint, btn: el('button', { class: 'sm ghost', onclick: () => fill(t) }, l) }));
    quick.replaceChildren(...quickBtns.map((q) => q.btn));
    quick.hidden = !quickBtns.length;
    syncQuick();
  }
  function syncQuick() {
    for (const { need, hint, btn } of quickBtns) {
      const why = need ? cfg.need(need) : '';
      btn.disabled = !!why;
      btn.title = why || hint || 'Fills the message box so you can add details; press Enter to send';
    }
  }
  setQuick(cfg.quick);
  const input = el('textarea', { rows: 2, class: 'dir-input', 'aria-label': 'Message to the director', 'data-fk': 'dir-input', placeholder: cfg.placeholder || 'Tell the director what you want…  (Enter sends, Shift+Enter adds a line)' });
  const sendBtn = el('button', { class: 'primary', onclick: () => send() }, 'Send');
  const body = el('div', { class: 'dir-body' }, scroll, jump);
  container.replaceChildren(top, wait, body, el('div', { class: 'dir-foot' }, quick, ctxBox, el('div', { class: 'dir-compose' }, input, sendBtn)));

  input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); } });
  input.addEventListener('input', () => { grow(); if (S.id) S.drafts[S.id] = input.value; });
  const grow = () => { input.style.height = 'auto'; input.style.height = `${Math.min(150, input.scrollHeight + 2)}px`; };
  const near = () => scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 90;
  const stick = (force) => requestAnimationFrame(() => { scroll.scrollTop = scroll.scrollHeight; if (force) { S.newBelow = false; jump.hidden = true; } });
  function fill(t) { input.value = input.value.trim() ? `${input.value.trim()}\n${t}` : t; if (S.id) S.drafts[S.id] = input.value; grow(); input.focus(); input.setSelectionRange(input.value.length, input.value.length); }

  // ---- data ----------------------------------------------------------------------------------------------------
  function pickDefault() {
    const list = shown();
    if (list.some((d) => d.id === S.id)) return;
    let saved = null; try { if (cfg.key) saved = localStorage.getItem(cfg.key); } catch { /* private mode */ }
    const pool = cfg.auto ? cfg.auto(list) : list;
    S.id = list.find((d) => d.id === saved)?.id
      || pool.reduce((best, d) => ((d.updated || d.created || 0) >= (best?.updated || best?.created || 0) ? d : best), null)?.id || null;
  }
  async function loadList() {
    const prev = S.list;
    try { S.list = await api.get('/api/directors'); S.error = null; } catch (e) { S.list = []; S.error = friendly(e.message); }
    if (!Array.isArray(S.list)) { S.list = []; S.error = 'The studio sent an unexpected reply for the conversation list.'; }
    // The list holds summaries only. Keep transcripts we already have; fetch the open one in full when it is missing or out of date.
    const old = new Map(prev.map((d) => [d.id, d]));
    S.list.forEach((d) => {
      const had = old.get(d.id);
      if (Array.isArray(d.messages)) return;
      if (had && !had.stub) {
        d.messages = had.messages;
        if (d.message_count != null && d.message_count !== had.messages.filter((m) => !m._local).length) d.stale = true;
      } else { d.messages = []; d.stub = true; }
    });
    S.loaded = true;
    const before = S.id; pickDefault();
    drawAll(before !== S.id);
    if (cur()?.stub || cur()?.stale) loadOne(S.id);
  }
  async function loadOne(id) {
    try {
      const d = await api.get(`/api/directors/${id}`);
      d.messages = Array.isArray(d.messages) ? d.messages : [];
      d.fetchMax = d.messages.reduce((t, m) => Math.max(t, m.ts || 0), 0);
      const i = S.list.findIndex((x) => x.id === id);
      // A reply can overtake this fetch, and a message just typed may not be stored yet: keep what we heard or typed after the
      // transcript was written instead of letting the fetched copy wipe it out.
      const same = (a, b) => a.role === b.role && a.text === b.text && (a.tool || '') === (b.tool || '') && Math.abs((a.ts || 0) - (b.ts || 0)) < 2;
      if (i >= 0 && !S.list[i].stub) d.messages.push(...S.list[i].messages.filter((m) => (m._local || (m.ts || 0) > d.fetchMax) && !d.messages.some((h) => same(h, m))));
      if (i >= 0) S.list[i] = d; else S.list.push(d);
      if (id === S.id) { drawTop(); drawLog(); drawWorking(); }
    } catch (e) { console.warn('director', e.message); }
  }
  function open(id) {
    if (S.id) S.drafts[S.id] = input.value;
    S.id = id;
    try { if (cfg.key) localStorage.setItem(cfg.key, id); } catch { /* ignore */ }
    drawAll(true);
    loadOne(id);
  }
  async function newSession(auto) {
    let v = { backend: settings().director_backend || 'claude', title: '' };
    if (!auto) {
      const title = el('input', { placeholder: 'e.g. Rooftop scene, first pass (optional)' });
      const backend = el('select', {}, [['claude', 'Claude Code'], ['codex', 'Codex']].map(([k, l]) => el('option', { value: k, selected: k === v.backend }, l)));
      const hint = el('p', { class: 'p-hint' }, (typeof cfg.newHint === 'function' ? cfg.newHint() : cfg.newHint) || 'The new conversation starts on the project and shot you have open. Each conversation is a separate agent with its own memory.');
      v = await ask(ctx, 'New conversation', el('div', { class: 'form' }, hint, el('label', { class: 'field' }, el('span', {}, 'Name'), title), el('label', { class: 'field' }, el('span', {}, 'Which agent'), backend)),
        () => ({ title: title.value.trim(), backend: backend.value }), 'Start');
      if (!v) return null;
    }
    try {
      const d = await api.post('/api/directors', { ...v, ...(cfg.scope ? cfg.scope() : { project_id: ctx.state.project?.id || null, shot_id: ctx.state.shot?.id || null }) });
      d.messages ||= [];
      const at = S.list.findIndex((x) => x.id === d.id); // the live "state" event may already have listed it
      if (at >= 0) S.list[at] = d; else S.list.push(d);
      S.error = null;
      open(d.id);
      return d;
    } catch (e) { S.error = friendly(e.message); ctx.toast(S.error, 'error'); drawAll(); return null; }
  }
  const payload = () => {
    if (cfg.payload) return cfg.payload();
    const st = ctx.state;
    return { project_id: st.project?.id || null, shot_id: st.shot?.id || null, scene_id: st.shot?.scene?.id || null, frame: st.frame, selection: { ...st.selection } };
  };
  // external: the text did not come from the message box (another module asks), so a draft being typed there is left alone.
  async function send(text = input.value, { external = false } = {}) {
    text = text.trim();
    if (!text) return false;
    let s = cur() || await newSession(true);
    if (!s) return false;
    const m = { role: 'user', text, ts: Date.now() / 1000, _local: true };
    s.messages.push(m); appendMessage(m);
    if (!external) { input.value = ''; delete S.drafts[s.id]; grow(); }
    let sent = true;
    try {
      await api.post(`/api/directors/${s.id}/message`, { text, context: payload() });
      if (s.state !== 'error') s.state = 'working';
      s.sentAt = Date.now() / 1000;
    } catch (e) {
      sent = false;
      s.messages.splice(s.messages.indexOf(m), 1);
      if (!external) { input.value = text; grow(); }
      drawLog();
      ctx.toast(`Not sent: ${friendly(e.message)}`, 'error');
    }
    drawTop(); drawWorking();
    return sent;
  }
  // Other modules reach the Studio's own conversation (the one that follows the Director tab); a design workspace's chat, which is
  // scoped to one item, is reached through the `send` and `fill` it returns, so opening a workspace never takes the Studio's place.
  if (cfg.follow) { sender = (text) => send(text, { external: true }); filler = (text) => fill(text); }
  async function stop(s) { try { await api.post(`/api/directors/${s.id}/stop`); ctx.toast('Stopped', 'ok'); loadOne(s.id); ctx.refresh('overview'); } catch (e) { ctx.toast(friendly(e.message), 'error'); } }

  // ---- live events -------------------------------------------------------------------------------------------------
  function onMessage(ev) {
    const d = ev.data || {}, s = S.list.find((x) => x.id === d.director_id);
    if (!s) { reload(); return; }
    const m = { role: d.role || 'assistant', text: d.text ?? ev.message ?? '', tool: d.tool, input: d.input, blob: d.blob, blobs: d.blobs, ts: ev.ts, seq: ev.seq };
    if (m.role === 'user') { // the message we already show locally
      const mine = s.messages.find((x) => x._local && x.text === m.text) || s.messages.find((x) => x._local);
      if (mine) { mine._local = false; mine.ts = ev.ts; if (s.id === S.id) drawLog(); return; }
    }
    if (s.messages.some((x) => x.seq != null && x.seq === ev.seq)) return;
    if (s.fetchMax && m.ts <= s.fetchMax + 0.05 && s.messages.some((x) => x.role === m.role && x.text === m.text && (x.tool || '') === (m.tool || '') && Math.abs((x.ts || 0) - m.ts) < 1.5)) return; // already in the fetched transcript
    s.messages.push(m);
    if (s.id === S.id) { appendMessage(m); drawWorking(); }
  }
  function onState(ev) {
    const d = ev.data || {}, s = S.list.find((x) => x.id === d.director_id);
    if (!s) { reload(); return; }
    const prev = s.state;
    if (d.title) { s.title = d.title; drawTop(); }
    s.state = d.state; s.detail = d.detail ?? d.task ?? (d.state === 'working' ? s.detail : '');
    if (d.error) s.messages.push({ role: 'system', text: `The director hit a problem: ${d.error}`, ts: ev.ts });
    if (prev === 'working' && d.state !== 'working') loadOne(s.id); // settle on the stored transcript
    if (s.id === S.id) { drawTop(); drawWorking(); if (d.error) drawLog(); }
  }
  const reload = debounced(loadList, 300);
  ctx.on('event', (ev) => { if (ev.type === 'director.message') onMessage(ev); else if (ev.type === 'director.state') onState(ev); });
  if (cfg.follow) {
    ctx.on('director-open', (id) => { if (S.list.some((d) => d.id === id)) open(id); else loadList().then(() => open(id)); });
    ctx.on('tab', ({ tab }) => { if (tab === 'director') { if (S.id) loadOne(S.id); stick(); } });
  }

  // ---- drawing ---------------------------------------------------------------------------------------------------
  function summarize(m) {
    const inp = inputOf(m), st = ctx.state, shot = st.shot;
    if (!inp || typeof inp !== 'object') return String(m.text || '').split('\n')[0].slice(0, 48);
    const name = (k, v) => ({ cast_id: shot?.cast.find((c) => c.id === v)?.name, layer_id: shot?.layers.find((l) => l.id === v)?.name,
      asset_id: st.assets.find((a) => a.id === v)?.name, character_id: st.assets.find((a) => a.id === v)?.name, environment_id: st.assets.find((a) => a.id === v)?.name })[k];
    const bits = [];
    for (const [k, v] of Object.entries(inp)) {
      if (v == null || typeof v === 'object' || typeof v === 'boolean' || k === 'shot_id' || k === 'project_id') continue;
      if (/_id$/.test(k)) { const n = name(k, v); if (n) bits.push(n); }
      else if (k === 'f' || k === 'frame') bits.push(`f${v}`);
      else if (k === 'start' || k === 'end') continue;
      else bits.push(typeof v === 'string' ? (v.length > 26 ? `${v.slice(0, 25)}…` : v) : `${k} ${v}`);
    }
    if (inp.start != null && inp.end != null) bits.push(`f${inp.start}→f${inp.end}`);
    return bits.slice(0, 3).join(' ');
  }
  const relabels = []; // each tool chip can rewrite its own summary when names become known
  function toolChip(m) {
    const name = toolName(m), detail = summarize(m);
    const box = el('div', { class: 'dir-tool' });
    const det = el('span', { class: 'dir-detail' });
    const relabel = () => { const d = summarize(m); det.textContent = d ? ` · ${d}` : ''; };
    relabel(); relabels.push(relabel);
    const failed = /^failed:/i.test(m.text || '');
    const btn = el('button', { class: `dir-chip${failed ? ' fail' : ''}`, 'aria-expanded': 'false', title: 'Show what the director sent', onclick: () => btn.setAttribute('aria-expanded', box.classList.toggle('open')) },
      el('span', {}, toolIcon(name)), el('b', {}, name), det, el('span', { class: 'car' }, '▸'));
    const imgs = blobsOf(m).map((h) => el('button', { class: 'dir-img checker', title: 'Enlarge', onclick: () => zoom(ctx, [{ blob: h }], name) }, img(h)));
    const plain = m.text && m.text !== detail && !(m.input && /^\w+=/.test(m.text)); // the studio's own one-line recap of the input adds nothing
    if (imgs.length) box.classList.add('has-img');
    box.append(...[btn, imgs.length ? el('div', { class: 'dir-imgs' }, imgs) : null,
      el('div', { class: 'dir-toolmore' }, m.input ? el('pre', {}, JSON.stringify(inputOf(m) ?? m.input, null, 2)) : null, plain ? el('pre', {}, m.text) : null)].filter(Boolean));
    return box;
  }
  function bubble(m, s) {
    if (m.role === 'system') return el('div', { class: 'dir-sys' }, inline(String(m.text ?? '')));
    const mine = m.role === 'user', imgs = blobsOf(m).map((h) => el('button', { class: 'dir-img checker', title: 'Enlarge', onclick: () => zoom(ctx, [{ blob: h }], 'From the director') }, img(h)));
    return el('div', { class: `dir-msg ${mine ? 'user' : 'assistant'}${m._local ? ' sending' : ''}` }, mine ? null : avatar(ctx, s.backend || 'claude'),
      el('div', { class: 'dir-bub' }, el('div', { class: 'dir-md' }, mine ? m.text : md(m.text)), imgs.length ? el('div', { class: 'dir-imgs' }, imgs) : null,
        el('time', { class: 'p-hint', dataset: { ts: m.ts || 0 }, title: m.ts ? new Date(m.ts * 1000).toLocaleString() : '' }, m._local ? 'sending…' : m.ts ? timeAgo(m.ts) : '')));
  }
  function addTo(parent, m, s) {
    if (m.role === 'tool') {
      let g = parent.lastElementChild;
      if (!g || !g.classList.contains('dir-tools')) { g = el('div', { class: 'dir-tools' }); parent.append(g); }
      g.append(toolChip(m));
    } else parent.append(bubble(m, s));
  }
  function appendMessage(m) {
    const s = cur(); if (!s) return;
    const was = near();
    if (log.querySelector('.dir-empty')) drawLog();
    else addTo(log, m, s);
    if (was || m.role === 'user') stick(); else { S.newBelow = true; jump.hidden = false; }
  }
  function drawLog(keep) {
    const s = cur(), top = scroll.scrollTop, wasNear = near();
    if (!s) {
      log.replaceChildren(el('div', { class: 'dir-empty' }, S.error ? [el('h3', {}, 'The director is not available'), el('p', {}, S.error),
        el('p', { class: 'p-hint' }, 'The library, shots, review and notes still work. Conversations will appear here once the studio’s director service is running.'), el('button', { onclick: loadList }, 'Try again')]
        : !S.loaded ? 'Loading…' : cfg.empty ? cfg.empty({ start: () => newSession(false) }) : [el('h3', {}, 'Talk to your director'),
          el('p', {}, 'Say what you want in plain words, like “create a tired detective called Mara” or “push the camera slowly in on her face”.'),
          el('p', { class: 'p-hint' }, 'The director builds the library, stages shots, poses the mannequin and asks Codex to draw. Everything it does shows in the Activity tab, and every drawing waits for your approval.'),
          el('button', { class: 'primary', onclick: () => newSession(false) }, 'Start a conversation')]));
      return;
    }
    log.replaceChildren(); relabels.length = 0;
    if (s.stub) log.append(el('div', { class: 'dir-empty' }, 'Loading the conversation…'));
    else if (!s.messages?.length) log.append(el('div', { class: 'dir-empty' }, el('p', {}, 'This conversation is empty. Tell the director what to do, or use one of the shortcuts below.')));
    else s.messages.forEach((m) => addTo(log, m, s));
    if (keep && !wasNear) scroll.scrollTop = top; else stick();
  }
  function drawTop() {
    const s = cur();
    const listed = shown();
    if (s && !listed.includes(s)) listed.push(s); // the open one is always in the picker
    picker.replaceChildren(...(listed.length ? [...(s ? [] : [el('option', { value: '', selected: true, disabled: true }, 'Choose a conversation…')]),
      ...listed.map((d) => el('option', { value: d.id, selected: d.id === S.id }, `${label(d)} · ${d.backend || 'claude'}${d.state === 'working' ? ' (working)' : ''}`))] : [el('option', {}, 'No conversations yet')]));
    picker.disabled = !listed.length;
    dot.className = `p-state-dot state-${s?.state || 'idle'}`;
    dot.title = s ? STATE_WORD[s.state] || s.state : '';
  }
  function drawWorking() {
    const s = cur();
    working.replaceChildren(); working.hidden = true; working.className = 'dir-working';
    if (!s) return;
    if (s.state === 'working') {
      const last = s.messages.map((m) => m.role).lastIndexOf('user');
      const tool = s.messages.slice(last + 1).reverse().find((m) => m.role === 'tool');
      const t0 = s.messages[last]?.ts || s.sentAt || Date.now() / 1000;
      const what = s.detail || (tool ? `using ${toolName(tool)}${summarize(tool) ? ` · ${summarize(tool)}` : ''}` : 'thinking');
      working.hidden = false;
      working.append(avatar(ctx, s.backend || 'claude'), el('span', { class: 'dir-dots' }, el('i'), el('i'), el('i')),
        el('span', { class: 'dir-doing' }, el('b', {}, `${s.backend === 'codex' ? 'Codex' : 'Claude'} is working`), ` · ${what} · `, el('span', { class: 'dir-el', dataset: { since: t0 } }, elapsed(t0))),
        el('button', { class: 'sm danger', onclick: () => stop(s) }, 'Stop'));
    } else if (s.state === 'error' || s.state === 'stopped') {
      working.hidden = false;
      if (s.state === 'error') working.classList.add('bad');
      working.append(el('span', { class: 'dir-doing' }, s.state === 'error' ? 'The director hit a problem. You can send another message to try again.' : 'This conversation was stopped. Sending a message may start it again.'));
    }
    if (near()) stick();
  }
  // Whatever is waiting on the person, so a long chat never hides an approval that is holding the director up.
  function drawWait() {
    const o = ctx.state.overview, r = o?.jobs?.review || 0, n = o?.open_notes || 0;
    wait.hidden = !cfg.wait || !(r || n);
    if (wait.hidden) return;
    const link = (count, one, many, tab) => (count ? el('button', { class: 'p-link', onclick: () => ctx.showTab('right', tab) }, `${count} ${count === 1 ? one : many}`) : null);
    wait.replaceChildren(el('b', {}, 'Waiting on you: '), ...[link(r, 'drawing to review', 'drawings to review', 'review'), link(n, 'open note', 'open notes', 'notes')].filter(Boolean)
      .flatMap((l, i) => (i ? [' · ', l] : [l])));
  }
  ctx.on('overview', drawWait);

  function drawCtx() {
    syncQuick();
    const bits = cfg.pills();
    ctxBox.replaceChildren(el('span', { class: 'p-hint' }, 'The director also sees:'), ...(bits.length ? bits.map(([k, v]) => el('span', { class: 'p-pill', title: k }, el('span', { class: 'p-hint' }, `${k} `), String(v))) : [el('span', { class: 'p-hint' }, 'nothing open yet')]));
  }
  function drawAll(switched) {
    drawTop(); drawLog(); drawWorking(); drawCtx(); drawWait();
    if (switched) { input.value = S.drafts[S.id] || ''; grow(); }
  }
  let ft = 0;
  const softCtx = () => { if (!ft) ft = setTimeout(() => { ft = 0; drawCtx(); }, 150); };
  ['frame', 'shot', 'project', 'select', 'assets'].forEach((n) => ctx.on(n, softCtx));
  // Tool chips name characters and layers; rewrite their summaries once the library and shot have loaded.
  ['assets', 'shot'].forEach((n) => ctx.on(n, debounced(() => relabels.forEach((f) => f()), 200)));
  setInterval(() => {
    container.querySelectorAll('.dir-el').forEach((n) => { n.textContent = elapsed(+n.dataset.since); });
    if (container.offsetParent) container.querySelectorAll('time[data-ts]').forEach((n) => { if (+n.dataset.ts && n.textContent !== 'sending…') n.textContent = timeAgo(+n.dataset.ts); });
  }, 1000);

  drawAll(true);
  await loadList();
  input.value = S.drafts[S.id] || ''; grow();

  return {
    open, reload: loadList, current: cur, list: () => S.list, create: newSession, setQuick, fill,
    send: (text) => send(text, { external: true }),   // sends at once (resolves true when the studio took it)
    focus: () => input.focus(),
    // The host changed what it lists (another item, another workspace): keep the open conversation when it still belongs,
    // otherwise open the preferred one (or none), and redraw what depends on the host (shortcuts, "also sees").
    sync() {
      if (S.id) S.drafts[S.id] = input.value;
      const before = S.id;
      pickDefault();
      if (before === S.id) { drawTop(); drawCtx(); if (!S.id) drawLog(); return; } // with none open, the empty state depends on the host
      drawAll(true);
      if (S.id && (cur()?.stub || cur()?.stale)) loadOne(S.id);
    },
    // The host became visible again: fetch the open transcript and show its end.
    refresh() { if (S.id) loadOne(S.id); stick(); },
  };
}
