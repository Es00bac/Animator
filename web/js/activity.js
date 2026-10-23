// Activity (right "Activity" tab): what every agent is doing right now, and a live feed of everything that happened.
// Also exports the agent avatar helpers the Notes, Agents and Director panels reuse.
import { api } from './api.js';
import { el, timeAgo } from './ui.js';
import { debounced, elapsed, gotoShot, img, zoom } from './review.js';

const INITIALS = { claude: 'Cl', codex: 'Cx', user: 'Y', studio: 'St', auto: 'Au' };
const PALETTE = { claude: '#c2613f', codex: '#0e8a6a', user: '#4f5bd5', studio: '#6b6a66', auto: '#8a5bd5' };
export const KIND_NAME = { codex: 'Codex · draws the pictures', claude: 'Claude · director', user: 'You', studio: 'The studio', auto: 'Automatic approval' };
export const STATE_WORD = { working: 'Working', thinking: 'Thinking', idle: 'Idle', waiting: 'Waiting', error: 'Problem', stopped: 'Stopped' };
export const who = (name) => (name === 'user' ? 'You' : name);
export function agentKind(ctx, name) {
  const a = (ctx.state.agents || []).find((x) => x.id === name || x.name === name);
  return a?.kind || String(name).split(/[-_ ]/)[0];
}
// Round avatar with initials, colored by what kind of agent it is.
export function avatar(ctx, name, cls = '') {
  name = String(name || '?');
  let hue = 0;
  for (const ch of name) hue = (hue * 31 + ch.charCodeAt(0)) % 360;
  const parts = name.split(/[-_ ]+/).filter(Boolean);
  const kind = agentKind(ctx, name);
  const ini = INITIALS[kind] || (parts.length > 1 ? (parts[0][0] + parts[1][0]).toUpperCase() : name[0].toUpperCase() + (name[1] || '').toLowerCase());
  return el('span', { class: `p-avatar ${cls}`, style: { background: PALETTE[kind] || `hsl(${hue} 45% 42%)` }, title: who(name) }, ini);
}

const CATS = [['all', 'Everything'], ['gen', 'Drawing'], ['rig', 'Poses & staging'], ['notes', 'Notes'], ['lib', 'Library'], ['talk', 'Agents & chat']];
function category(ev) {
  const t = ev.type;
  if (/^(job|plan|export|engine)\./.test(t) || t === 'asset.view_approved') return 'gen';
  if (/^(shot|project)\./.test(t)) return 'rig';
  if (t.startsWith('note.')) return 'notes';
  if (t.startsWith('asset.')) return 'lib';
  if (/^(agent|director)\./.test(t)) return 'talk';
  return 'other';
}
function eventText(ev) {
  const d = ev.data || {};
  if (ev.type === 'director.message') {
    const head = { user: 'You said', assistant: 'Said', tool: `Used ${String(d.tool || 'a tool').split('__').pop()}`, system: 'Note' }[d.role] || 'Message';
    return `${head}: ${String(d.text || ev.message || '').replace(/\s+/g, ' ').slice(0, 180)}`;
  }
  if (ev.type === 'director.state') return `Director is now ${d.state || 'updated'}`;
  return ev.message || ev.type;
}
// Where an event happened: shot, frame, note, job or library item (frame is looked up from the job/note when the event lacks it).
function target(ctx, ev) {
  const d = ev.data || {};
  const job = d.job_id && ctx.state.jobs.find((j) => j.id === d.job_id);
  const note = d.note_id && ctx.state.notes.find((n) => n.id === d.note_id);
  const frame = d.frame ?? job?.frame ?? note?.frame ?? null;
  return { shot: d.shot_id || job?.shot_id || null, frame, note: d.note_id || null, job: job || null, asset: d.asset_id || job?.asset_id || null };
}
const forText = (since) => (since ? `for ${elapsed(since)}` : '');
const dotClass = (ev) => (ev.type.startsWith('job.') ? `st-${ev.type.slice(4)}` : ev.type === 'agent.updated' ? `state-${ev.data?.state || 'idle'}` : `cat-${category(ev)}`);

export async function mount(container, ctx) {
  container.classList.add('act');
  const events = [];
  const seen = new Set();
  const S = { agent: 'all', cat: 'all', limit: 120 };
  const nowBox = el('div', { class: 'act-now' });
  const bar = el('div', { class: 'act-bar' });
  const feed = el('div', { class: 'act-feed p-scroll' });
  container.replaceChildren(nowBox, bar, feed);

  const rows = new Map(); // event seq -> {key, node}: redraws reuse the same nodes, so pictures do not flicker
  const add = (ev) => {
    if (ev && ev.seq != null && !seen.has(ev.seq)) { seen.add(ev.seq); events.push(ev); if (events.length > 800) rows.delete(events.shift().seq); }
  };
  const visible = (ev) => {
    if (ev.type === 'agent.updated' && ev.data?.kind === 'codex') return false; // job events already say this
    if (ev.data?.quiet) return false; // housekeeping the person need not read (a draft of the script was saved)
    return (S.agent === 'all' || ev.agent === S.agent) && (S.cat === 'all' || category(ev) === S.cat);
  };

  // --- "Right now" strip ---------------------------------------------------------------------------------
  function drawNow() {
    const o = ctx.state.overview, j = o?.jobs || {};
    const link = (n, one, many, tab) => (n ? el('button', { class: 'p-link', onclick: () => ctx.showTab('right', tab) }, `${n} ${n === 1 ? one : many}`) : null);
    const wait = [link(j.review, 'drawing to review', 'drawings to review', 'review'), link(o?.open_notes, 'open note', 'open notes', 'notes')].filter(Boolean);
    const agents = (ctx.state.agents || []).filter((a) => a.state !== 'stopped')
      .sort((a, b) => (b.state === 'working') - (a.state === 'working') || a.id.localeCompare(b.id));
    nowBox.replaceChildren(
      el('div', { class: 'section-title' }, 'Right now'),
      el('div', { class: `act-wait${wait.length ? ' you' : ''}` }, el('b', {}, 'Waiting on you: '),
        wait.length ? wait.flatMap((w, i) => (i ? [' · ', w] : [w])) : 'nothing. You are all caught up.'),
      ...(agents.length ? agents.map((a) => el('div', { class: `act-agent state-${a.state}` }, avatar(ctx, a.id),
        el('div', { class: 'act-agent-main' }, el('div', {}, el('b', {}, who(a.name || a.id)), ' ', el('span', { class: `p-state state-${a.state}` }, STATE_WORD[a.state] || a.state)),
          el('div', { class: 'p-hint', title: KIND_NAME[a.kind] || a.kind }, a.task || KIND_NAME[a.kind] || a.kind)),
        el('span', { class: 'act-el', dataset: { since: a.since || a.last || 0 } }, forText(a.since || a.last))))
        : [el('div', { class: 'p-hint act-none' }, 'No agents are connected yet. When Claude or Codex start working you will see them here.')]));
  }

  // --- filters ------------------------------------------------------------------------------------------------
  function drawBar() {
    const names = [...new Set([...events.map((e) => e.agent), ...(ctx.state.agents || []).map((a) => a.id)])].filter(Boolean).sort();
    const sig = `${S.cat}|${S.agent}|${names.join(',')}`;
    if (sig === S.barSig) return; // do not close an open dropdown for nothing
    S.barSig = sig;
    bar.replaceChildren(el('div', { class: 'p-chips' },
      ...CATS.map(([k, label]) => el('button', { class: `p-chip${S.cat === k ? ' on' : ''}`, onclick: () => { S.cat = k; drawBar(); drawFeed(); } }, label)),
      el('label', { class: 'row act-agentpick', title: 'Show only one agent' }, el('span', { class: 'p-hint' }, 'Who'),
        el('select', { 'aria-label': 'Show events from', onchange: (e) => { S.agent = e.target.value; drawFeed(); } }, [el('option', { value: 'all' }, 'Everyone'), ...names.map((n) => el('option', { value: n, selected: n === S.agent }, who(n)))]))));
  }

  // --- the feed ------------------------------------------------------------------------------------------------
  async function open(ev) {
    const t = target(ctx, ev);
    if (t.shot) await gotoShot(ctx, t.shot, t.frame);
    if (t.note) { ctx.select('noteId', t.note); ctx.showTab('right', 'notes'); }
    else if (t.job?.status === 'review') { ctx.select('jobId', t.job.id); ctx.showTab('right', 'review'); }
    if (t.asset) { ctx.select('assetId', t.asset); if (!t.shot) ctx.showTab('center', 'sheet'); }
  }
  function row(ev) {
    const t = target(ctx, ev);
    const key = [t.frame, t.shot, t.note, t.asset, t.job?.status].join('|');
    const hit = rows.get(ev.seq);
    if (hit && hit.key === key) return hit.node;
    const node = buildRow(ev, t);
    rows.set(ev.seq, { key, node });
    return node;
  }
  function buildRow(ev, t) {
    const go = t.shot || t.note || t.asset || t.job;
    const d = ev.data || {};
    return el('div', { class: `act-row${go ? ' go' : ''}${ev.type === 'agent.updated' || ev.type === 'director.state' ? ' faint' : ''}`, title: go ? 'Click to jump there' : '', onclick: go ? () => open(ev) : null,
      tabindex: go ? 0 : null, onkeydown: go ? (e) => { if ((e.key === 'Enter' || e.key === ' ') && e.target === e.currentTarget) { e.preventDefault(); open(ev); } } : null },
      el('i', { class: `act-dot ${dotClass(ev)}` }),
      el('div', { class: 'act-body' }, el('span', { class: 'act-msg' }, eventText(ev)),
        t.frame != null && t.shot ? el('span', { class: 'p-pill act-f' }, `f${t.frame}`) : null,
        d.blob ? el('button', { class: 'act-thumb checker', title: 'Enlarge', onclick: (e) => { e.stopPropagation(); zoom(ctx, [{ blob: d.blob }], eventText(ev).slice(0, 60)); } }, img(d.blob)) : null),
      el('time', { class: 'p-hint', title: new Date(ev.ts * 1000).toLocaleString(), dataset: { ts: ev.ts } }, timeAgo(ev.ts)));
  }
  function drawFeed() {
    const prevH = feed.scrollHeight, prevTop = feed.scrollTop;
    const all = events.filter(visible);
    const list = all.slice(-S.limit).reverse(); // newest first
    const groups = [];
    for (const ev of list) {
      const g = groups[groups.length - 1];
      if (g && g.agent === ev.agent && g.tail.ts - ev.ts < 180) { g.items.push(ev); g.tail = ev; } else groups.push({ agent: ev.agent, items: [ev], tail: ev });
    }
    const kids = groups.map((g) => el('section', { class: 'act-group' },
      el('header', {}, avatar(ctx, g.agent), el('b', {}, who(g.agent)), el('span', { class: 'p-hint' }, KIND_NAME[agentKind(ctx, g.agent)] || ''), el('span', { class: 'spacer' }),
        el('time', { class: 'p-hint', dataset: { ts: g.items[0].ts } }, timeAgo(g.items[0].ts))),
      g.items.map(row)));
    if (!kids.length) kids.push(el('div', { class: 'empty' }, events.length ? 'Nothing matches these filters.' : 'Nothing has happened yet. When you or an agent do something (add a character, pose a shot, approve a drawing) it shows up here live.'));
    if (all.length > S.limit) kids.push(el('button', { class: 'ghost act-more', onclick: () => { S.limit += 150; drawFeed(); } }, `Show ${Math.min(150, all.length - S.limit)} older events`));
    feed.replaceChildren(...kids);
    if (prevTop > 0) feed.scrollTop = prevTop + (feed.scrollHeight - prevH); // keep what you are reading in place
  }

  const refreshNow = debounced(drawNow, 60);
  const refreshFeed = debounced(() => { drawFeed(); }, 80);
  ctx.on('event', (ev) => { add(ev); refreshFeed(); if (/^(agent|director)\./.test(ev.type)) refreshNow(); });
  ['agents', 'overview'].forEach((n) => ctx.on(n, () => { refreshNow(); drawBar(); }));
  ['jobs', 'notes'].forEach((n) => ctx.on(n, refreshFeed)); // frames of new events can only be looked up once these arrive
  ctx.on('tab', ({ tab }) => { if (tab === 'activity') { drawNow(); drawFeed(); } });
  // Elapsed counters and "x ago" labels tick without rebuilding anything.
  setInterval(() => {
    if (!container.offsetParent) return;
    container.querySelectorAll('.act-el').forEach((n) => { n.textContent = forText(+n.dataset.since); });
    container.querySelectorAll('time[data-ts]').forEach((n) => { n.textContent = timeAgo(+n.dataset.ts); });
  }, 1000);

  drawNow(); drawBar(); drawFeed();
  try { (await api.get('/api/events/recent?since=0&limit=300')).forEach(add); } catch (e) { console.error('activity history', e); }
  drawBar(); drawFeed();
  if (location.hash === '#activity') ctx.showTab('right', 'activity');
}
