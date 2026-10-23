// Agents (right tab): who is working, the image queue with the reason every drawing is waiting,
// director conversations, and who approves what.
import { api } from './api.js';
import { el, timeAgo } from './ui.js';
import { KIND_NAME, STATE_WORD, avatar, who } from './activity.js';
import { CLASS_HINT, CLASS_LABEL, debounced, elapsed, jobSince, jobWait, afterChange, queueSpot } from './review.js';

const POLICY_SHORT = { human: 'You approve', agent: 'Director may approve', auto: 'Automatic' };
const POLICY_HELP = { human: 'Nothing becomes official until you approve it.', agent: 'The director agent may approve; you still can.', auto: 'Approved the moment it arrives. Fast, but mistakes spread.' };
const ACCOUNT = { chatgpt: 'ChatGPT sign-in (your plan, no API billing)', apiKey: 'An API key (not used: the studio only draws on your plan)' };
const forText = (since) => (since ? `for ${elapsed(since)}` : '');

export async function mount(container, ctx) {
  container.classList.add('ag', 'p-scroll');
  const S = { directors: [], dirError: null, codex: null, more: {}, sig: '' };
  const settings = () => ctx.state.overview?.settings || {};
  const jobs = (st) => ctx.state.jobs.filter((j) => j.status === st && j.type !== 'audio');   // pictures: Codex draws them
  const takes = (...st) => ctx.state.jobs.filter((j) => j.type === 'audio' && st.includes(j.status));   // sound: ElevenLabs records them

  async function loadDirectors() {
    try { S.directors = await api.get('/api/directors'); S.dirError = null; } catch (e) { S.directors = []; S.dirError = e.message; }
    draw();
  }
  async function change(changes, ok) {
    try { await api.patch('/api/settings', changes); if (ok) ctx.toast(ok, 'ok'); await ctx.refresh('overview'); } catch (e) { ctx.toast(e.message, 'error'); }
  }
  async function toggleQueue(paused) {
    try { await api.post(`/api/queue/${paused ? 'resume' : 'pause'}`); await ctx.refresh('overview'); } catch (e) { ctx.toast(e.message, 'error'); }
  }
  async function cancel(job) { try { await api.post(`/api/jobs/${job.id}/cancel`); ctx.toast(`Cancelled: ${job.title}`, 'ok'); await afterChange(ctx); } catch (e) { ctx.toast(e.message, 'error'); } }
  async function checkCodex() {
    S.codex = { loading: true }; draw();
    try { S.codex = await api.get('/api/codex'); ctx.state.codex = S.codex; } catch (e) { S.codex = { connected: false, error: e.message }; }
    draw();
  }

  const section = (title, hint, ...kids) => el('section', { class: 'ag-sec' }, el('div', { class: 'section-title' }, title), hint ? el('p', { class: 'p-hint ag-hint' }, hint) : null, ...kids);
  const more = (key, items, render, n = 6) => {
    const shown = S.more[key] ? items : items.slice(0, n);
    return [...shown.map(render), items.length > n ? el('button', { class: 'p-link', onclick: () => { S.more[key] = !S.more[key]; S.sig = ''; draw(); } }, S.more[key] ? 'Show fewer' : `Show all ${items.length}`) : null];
  };

  function summary() {
    const o = ctx.state.overview, j = o?.jobs || {};
    const dirWorking = S.directors.filter((d) => d.state === 'working').length;
    // The overview counts every job; a take of sound is recorded by ElevenLabs on its own workers, so the two are told apart.
    const count = (st, audio) => ctx.state.jobs.filter((x) => (x.type === 'audio') === audio && x.status === st).length;
    const sndR = count('running', true), sndQ = count('queued', true) + count('waiting', true);
    const picR = Math.max(0, (j.running || 0) - sndR), picQ = Math.max(0, (j.queued || 0) - count('queued', true)), picW = Math.max(0, (j.waiting || 0) - count('waiting', true));
    const on = settings().audio_enabled !== false, paused = !!settings().queue_paused;
    const line = (who_, text, tab) => el('div', { class: 'ag-wait' }, el('b', {}, `${who_}: `), tab ? el('button', { class: 'p-link', onclick: () => ctx.showTab('right', tab) }, text) : text);
    return el('div', { class: 'ag-summary' },
      line('Waiting on you', j.review || o?.open_notes ? [j.review ? `${j.review} to review` : '', o?.open_notes ? `${o.open_notes} open note${o.open_notes === 1 ? '' : 's'}` : ''].filter(Boolean).join(' · ') : 'nothing. You are caught up.', j.review ? 'review' : o?.open_notes ? 'notes' : null),
      line('Waiting on Codex', settings().queue_paused ? `paused (${picQ + picR} drawings held)` : (picR || picQ) ? `${picR} drawing now · ${picQ} in line` : 'idle'),
      line('Waiting on ElevenLabs', !on ? 'sound is switched off' : paused ? `paused (${sndQ + sndR} takes held)` : (sndR || sndQ) ? `${sndR} recording now · ${sndQ} in line` : 'idle'),
      line('Waiting on earlier drawings', picW ? `${picW}` : 'none'),
      line('Waiting on the director', dirWorking ? `${dirWorking} conversation${dirWorking === 1 ? ' is' : 's are'} working` : 'nobody is working right now', 'director'));
  }

  function agentsSection() {
    const list = [...(ctx.state.agents || [])].sort((a, b) => (a.state === 'stopped') - (b.state === 'stopped') || (b.state === 'working') - (a.state === 'working') || a.id.localeCompare(b.id));
    return section('Who is working', 'Agents appear here when they connect. Claude directs; Codex draws; you review.',
      ...(list.length ? list.map((a) => el('div', { class: `ag-agent state-${a.state}` }, avatar(ctx, a.id),
        el('div', { class: 'ag-main' }, el('div', {}, el('b', {}, who(a.name || a.id)), ' ', el('span', { class: `p-state state-${a.state}` }, STATE_WORD[a.state] || a.state),
          ' ', el('span', { class: 'p-hint ag-el', dataset: { since: a.since || 0 } }, forText(a.since))),
        el('div', { class: 'p-hint' }, a.task || KIND_NAME[a.kind] || a.kind), el('div', { class: 'p-hint' }, `${KIND_NAME[a.kind] || a.kind}${a.last ? ` · last active ${timeAgo(a.last)}` : ''}`))))
        : [el('div', { class: 'empty ag-empty' }, 'No agents have connected yet. Start a conversation in the Director tab; image workers show up when the first drawing starts.')]));
  }

  function codexBlock() {
    const c = S.codex;
    if (!c) return null;
    if (c.loading) return el('div', { class: 'ag-codex p-hint' }, 'Checking the Codex connection…');
    return el('div', { class: `ag-codex${c.connected ? ' ok' : ' bad'}` },
      el('div', {}, el('b', {}, c.connected ? 'Codex is connected' : 'Codex is not connected'), c.error ? el('div', { class: 'ag-err' }, c.error) : null),
      c.connected ? el('div', { class: 'p-hint' }, `Account: ${ACCOUNT[c.account] || c.account || 'unknown'}`) : null,
      c.connected ? el('div', { class: 'p-hint' }, `Image drawing: ${c.image_generation ? 'available' : 'NOT available on this account'}`) : null,
      c.models?.length ? el('div', { class: 'p-chips' }, el('span', { class: 'p-hint' }, 'Models:'), c.models.map((m) => el('span', { class: `p-pill${m === c.model ? ' sel' : ''}`, title: m === c.model ? 'In use' : '' }, m))) : null);
  }

  function queueSection() {
    const s = settings(), paused = !!s.queue_paused, w = Math.max(1, +s.image_workers || 1);
    const running = jobs('running'), queued = jobs('queued').sort((a, b) => (a.priority || 0) - (b.priority || 0) || a.created - b.created);
    const waiting = jobs('waiting');
    const jobRow = (j, detail) => el('div', { class: 'ag-job' }, el('div', { class: 'ag-jobmain' }, el('b', {}, j.title || j.type), detail),
      el('button', { class: 'sm ghost danger', title: 'Stop this drawing and remove it from the queue', onclick: () => cancel(j) }, 'Cancel'));
    return section('Image queue (Codex draws every picture)', 'Each drawing is one Codex image request on your ChatGPT plan. More workers draw several pictures at once.',
      el('div', { class: 'ag-ctl' },
        el('button', { class: paused ? 'warn' : '', onclick: () => toggleQueue(paused) }, paused ? 'Resume queue' : 'Pause queue'),
        el('span', { class: 'ag-workers' }, 'Workers',
          el('button', { class: 'sm', disabled: w <= 1, 'aria-label': 'Fewer workers', onclick: () => change({ image_workers: w - 1 }) }, '−'), el('b', {}, w),
          el('button', { class: 'sm', disabled: w >= 4, 'aria-label': 'More workers', onclick: () => change({ image_workers: w + 1 }) }, '+')),
        el('button', { class: 'sm', title: 'Ask Codex who is signed in and whether it can draw images', onclick: checkCodex }, 'Check Codex')),
      el('p', { class: 'p-hint' }, paused ? 'Paused: drawings already in progress finish; nothing new starts.' : 'Running: a new drawing starts as soon as a worker is free.'),
      codexBlock(),
      el('div', { class: 'ag-sub' }, `Drawing now (${running.length})`),
      ...(running.length ? running.map((j) => jobRow(j, el('div', { class: 'p-hint' }, `${j.worker || 'Codex'} · `, el('span', { class: 'ag-el', dataset: { since: jobSince(j) } }, elapsed(jobSince(j)))))) : [el('div', { class: 'p-hint' }, 'Nothing is being drawn.')]),
      el('div', { class: 'ag-sub' }, `In line (${queued.length})`, el('span', { class: 'p-hint' }, ' ready to draw; waiting for a free worker')),
      ...(queued.length ? more('queued', queued, (j) => jobRow(j, el('div', { class: 'p-hint' }, paused ? 'Held: the queue is paused' : `#${queueSpot(j, ctx)} in line · ${CLASS_LABEL[j.review_class] || j.type}`))) : [el('div', { class: 'p-hint' }, 'Nothing is in line.')]),
      el('div', { class: 'ag-sub' }, `Waiting on earlier work (${waiting.length})`, el('span', { class: 'p-hint' }, ' not started: needs something approved first')),
      ...(waiting.length ? more('waiting', waiting, (j) => {
        const w2 = jobWait(j, ctx);
        return jobRow(j, el('div', { class: 'ag-why' }, j.blocked ? el('div', { class: 'ag-err' }, 'Blocked: an earlier drawing was rejected or failed and must be redrawn.') : null,
          w2.length ? w2.map((x) => el('div', { class: 'p-hint ag-dep' }, el('i', { class: `status-dot st-${x.status === 'missing' ? 'planned' : x.status}` }), ` ${x.text} ${x.phrase}`)) : el('div', { class: 'p-hint' }, 'About to start.')));
      }) : [el('div', { class: 'p-hint' }, 'Nothing is waiting.')]));
  }

  // The sound queue: takes are jobs too, but ElevenLabs records them on workers of their own (audio_workers), and the drawings never wait for them.
  function soundSection() {
    const s = settings(), on = s.audio_enabled !== false, w = Math.max(0, +s.audio_workers || 0), paused = !!s.queue_paused;
    const running = takes('running'), line = takes('queued', 'waiting').sort((a, b) => (a.priority || 0) - (b.priority || 0) || a.created - b.created);
    const row = (j, detail) => el('div', { class: 'ag-job' }, el('div', { class: 'ag-jobmain' }, el('b', {}, j.title || 'A take'), el('div', { class: 'p-hint' }, detail)),
      el('button', { class: 'sm ghost danger', title: 'Stop this take and remove it from the queue', onclick: () => cancel(j) }, 'Cancel'));
    return section('Sound queue (ElevenLabs records every take)', 'Each take is one request to ElevenLabs, made next to the drawings: neither waits for the other. The Pause queue button holds both.',
      el('p', { class: 'p-hint' }, !on ? 'Sound is switched off in Settings: nothing is recorded.' : paused ? 'Paused: takes in progress finish; nothing new starts.' : `Up to ${w} take${w === 1 ? '' : 's'} are recorded at once${w ? '' : ' (0 holds them all: change it in Settings)'}.`),
      el('div', { class: 'ag-sub' }, `Recording now (${running.length})`),
      ...(running.length ? running.map((j) => row(j, [`${j.worker || 'ElevenLabs'} · `, el('span', { class: 'ag-el', dataset: { since: jobSince(j) } }, elapsed(jobSince(j)))])) : [el('div', { class: 'p-hint' }, 'Nothing is being recorded.')]),
      el('div', { class: 'ag-sub' }, `In line (${line.length})`),
      ...(line.length ? more('takes', line, (j) => row(j, !on ? 'Held: sound is off' : paused ? 'Held: the queue is paused' : j.status === 'waiting' ? 'Being prepared' : 'Waiting for a free worker')) : [el('div', { class: 'p-hint' }, 'Nothing is in line.')]));
  }

  function directorsSection() {
    const stop = async (d) => { try { await api.post(`/api/directors/${d.id}/stop`); ctx.toast('Stopped', 'ok'); loadDirectors(); ctx.refresh('overview'); } catch (e) { ctx.toast(e.message, 'error'); } };
    return section('Director conversations', 'A director is a Claude (or Codex) session that operates the studio for you.',
      S.dirError ? el('div', { class: 'p-hint' }, `Conversations are not available yet (${S.dirError}).`) : null,
      ...(S.directors.length ? S.directors.map((d) => el('div', { class: 'ag-job' },
        avatar(ctx, d.backend || 'claude'),
        el('div', { class: 'ag-jobmain' }, el('b', {}, d.title || d.id), el('div', { class: 'p-hint' }, `${d.backend || 'claude'} · `, el('span', { class: `p-state state-${d.state}` }, STATE_WORD[d.state] || d.state), ` · ${d.message_count ?? (d.messages || []).length} messages`)),
        el('button', { class: 'sm', onclick: () => { ctx.emit('director-open', d.id); ctx.showTab('right', 'director'); } }, 'Open'),
        d.state === 'working' ? el('button', { class: 'sm ghost danger', title: 'Stop what this director is doing now', onclick: () => stop(d) }, 'Stop') : null))
        : S.dirError ? [] : [el('div', { class: 'p-hint' }, 'No conversations yet. Start one in the Director tab.')]));
  }

  function policySection() {
    const cur = settings().review_policy || {};
    return section('Who approves what', 'Nothing drawn becomes a reference until it is approved. Choose who decides for each kind of picture.',
      ...Object.keys(CLASS_LABEL).map((k) => {
        const sel = el('select', { 'aria-label': `Who approves ${CLASS_LABEL[k]}`, onchange: (e) => change({ review_policy: { ...cur, [k]: e.target.value } }, 'Review policy saved') },
          Object.entries(POLICY_SHORT).map(([v, l]) => el('option', { value: v, selected: (cur[k] || 'human') === v }, l)));
        return el('div', { class: 'ag-pol' }, el('div', {}, el('b', {}, CLASS_LABEL[k]), el('div', { class: 'p-hint' }, CLASS_HINT[k]), el('div', { class: 'p-hint' }, POLICY_HELP[cur[k] || 'human'])), sel);
      }));
  }

  function draw() {
    const s = settings();
    const sig = JSON.stringify([ctx.state.agents?.map((a) => [a.id, a.state, a.task, a.kind]), ['running', 'queued', 'waiting'].map((st) => jobs(st).map((j) => [j.id, j.updated])), takes('running', 'queued', 'waiting').map((j) => [j.id, j.status, j.updated]), s.audio_enabled, s.audio_workers,
      s.queue_paused, s.image_workers, s.review_policy, S.directors.map((d) => [d.id, d.state, d.title, d.message_count ?? (d.messages || []).length]), S.dirError, S.codex, S.more, ctx.state.overview?.jobs, ctx.state.overview?.open_notes]);
    if (sig === S.sig) return;
    S.sig = sig;
    const top = container.scrollTop;
    container.replaceChildren(summary(), agentsSection(), queueSection(), soundSection(), directorsSection(), policySection());
    container.scrollTop = top;
  }
  const later = debounced(draw, 50);
  ['agents', 'jobs', 'overview'].forEach((n) => ctx.on(n, later));
  ctx.on('tab', ({ tab }) => { if (tab === 'agents') loadDirectors(); });
  const reload = debounced(loadDirectors, 400);
  ctx.on('event', (ev) => { if (ev.type.startsWith('director.')) reload(); });
  setInterval(() => container.querySelectorAll('.ag-el').forEach((n) => { n.textContent = n.closest('.ag-agent') ? forText(+n.dataset.since) : elapsed(+n.dataset.since); }), 1000);
  draw(); loadDirectors();
  if (location.hash === '#agents') ctx.showTab('right', 'agents');
}
