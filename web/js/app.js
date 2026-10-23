// Studio shell: shared state (ctx), selection, live events, tabs and module mounting.
import { api, listen, onReason, askReason, currentReason } from './api.js';
import { el, toast, modal, form } from './ui.js';

const ctx = {
  api,
  state: {
    overview: null,     // /api/state
    assets: [],         // library
    project: null,      // current project (with shot_docs)
    shot: null,         // current shot document
    drawings: [],       // drawings of the current shot
    frames: {},         // per cel layer of the current shot: {name, states: [state per frame], jobs: {frame: job id}}
    range: null,        // the frame range selected on the timeline: {start, end, primary, layerId}
    jobs: [],           // recent jobs (all statuses)
    notes: [],          // notes of the current shot
    audio: null,        // the current shot's sound: GET /api/shots/{id}/audio (cues with their takes, voices, usage)
    muted: false,       // the sound is off during playback (kept in the browser)
    agents: [],
    frame: 0,           // playhead
    playing: false,
    selection: { assetId: null, castId: null, layerId: null, jobId: null, noteId: null },
  },
  _handlers: {},
  // Local pub/sub between modules. Events: 'frame', 'select', 'shot', 'assets', 'drawings', 'frames', 'jobs',
  // 'notes', 'audio', 'mute', 'agents', 'overview', 'range', 'event' (raw studio event), 'tab' ({area, tab}).
  on(name, fn) {
    (this._handlers[name] ||= []).push(fn);
    return () => { this._handlers[name] = (this._handlers[name] || []).filter((h) => h !== fn); };   // for a dialog that listens while it is open
  },
  emit(name, data) { (this._handlers[name] || []).forEach((fn) => { try { fn(data); } catch (e) { console.error(e); } }); },
  setFrame(f) {
    const shot = this.state.shot;
    const max = shot ? shot.duration - 1 : 0;
    const v = Math.max(0, Math.min(max, Math.round(f)));
    if (v === this.state.frame) return;
    this.state.frame = v;
    this.emit('frame', v);
  },
  select(kind, id) {
    this.state.selection[kind] = id;
    this.emit('select', { kind, id });
  },
  showTab(area, tab) {
    document.querySelectorAll(`[data-tabs="${area}"] button`).forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
    const parent = document.querySelector(`[data-tabs="${area}"]`).parentElement;
    parent.querySelectorAll(':scope > [data-pane]').forEach((p) => p.classList.toggle('active', p.dataset.pane === tab));
    this.emit('tab', { area, tab });
  },
  setMuted(on) {
    this.state.muted = !!on;
    try { localStorage.setItem('animator.muted', on ? '1' : ''); } catch { /* storage unavailable */ }
    this.emit('mute', this.state.muted);
  },
  toast, modal, form, el,
  async refresh(what) {
    const s = this.state;
    try {
      if (what === 'overview' || what === 'all') { s.overview = await api.get('/api/state'); s.agents = s.overview.agents; this.emit('overview', s.overview); this.emit('agents', s.agents); }
      if (what === 'assets' || what === 'all') { s.assets = await api.get('/api/assets'); this.emit('assets', s.assets); }
      if (what === 'jobs' || what === 'all') { s.jobs = await api.get('/api/jobs?limit=400'); this.emit('jobs', s.jobs); }
      if ((what === 'project' || what === 'all') && s.project) { s.project = await api.get(`/api/projects/${s.project.id}`); this.emit('project', s.project); }
      if ((what === 'shot' || what === 'all') && s.shot) { s.shot = await api.get(`/api/shots/${s.shot.id}`); this.emit('shot', s.shot); }
      if ((what === 'drawings' || what === 'all') && s.shot) { s.drawings = await api.get(`/api/shots/${s.shot.id}/drawings`); this.emit('drawings', s.drawings); }
      if ((what === 'notes' || what === 'all') && s.shot) { s.notes = await api.get(`/api/notes?shot=${s.shot.id}`); this.emit('notes', s.notes); }
    } catch (e) { console.error(e); }
    if ((what === 'audio' || what === 'all') && s.shot) await this.refreshAudio();
    if ((what === 'frames' || what === 'all') && s.shot) await this.refreshFrames();
  },
  // The shot's sound (cues, their takes, who speaks with which voice). An answer for a shot we have left is dropped.
  async refreshAudio() {
    const id = this.state.shot?.id;
    if (!id) return;
    try {
      const audio = await api.get(`/api/shots/${id}/audio`);
      if (this.state.shot?.id === id) { this.state.audio = audio; this.emit('audio', audio); }
    } catch (e) { console.error(e); }
  },
  // What each frame of each drawing layer shows. The studio works the answer out from the rig for every held frame, so on a long
  // shot it is not cheap: one request at a time, and a request that arrives meanwhile is answered by one more run afterwards.
  async refreshFrames() {
    const s = this.state, f = (this._frames ||= { busy: false, again: false });
    if (f.busy) { f.again = true; return; }
    f.busy = true;
    try {
      do {
        f.again = false;
        const id = s.shot?.id;
        if (!id) break;
        try {
          const frames = await api.get(`/api/shots/${id}/frames`);
          if (s.shot?.id === id) { s.frames = frames || {}; this.emit('frames', s.frames); }   // the answer for a shot we have left is dropped
          else f.again = true;
        } catch (e) { console.error(e); }
      } while (f.again);
    } finally { f.busy = false; }
  },
  async openProject(id) {
    if (!id) { this.state.project = null; this.emit('project', null); return this.openShot(null); }
    this.state.project = await api.get(`/api/projects/${id}`);
    localStorage.setItem('animator.project', id);
    this.emit('project', this.state.project);
    const last = localStorage.getItem('animator.shot');
    const shots = this.state.project.shots;
    await this.openShot(shots.includes(last) ? last : shots[0] || null);
  },
  async openShot(id) {
    const s = this.state;
    s.shot = id ? await api.get(`/api/shots/${id}`) : null;
    if (id) localStorage.setItem('animator.shot', id);
    s.frame = 0;
    s.frames = {};
    s.audio = null;
    if (!id) this.emit('audio', null);
    s.selection.castId = s.shot?.cast[0]?.id || null;
    s.selection.layerId = null;
    this.refresh('frames');   // started now, not waited for: on a long shot it takes a moment, and the timeline fills its strips in when it arrives
    await Promise.all([this.refresh('drawings'), this.refresh('notes'), this.refresh('audio')]);
    this.emit('shot', s.shot);
    this.emit('frame', 0);
  },
};
try { ctx.state.muted = !!localStorage.getItem('animator.muted'); } catch { /* storage unavailable */ }
window.animator = ctx; // handy for debugging in the console
import('./sound-player.js').then((m) => m.mount(ctx)).catch((e) => console.error('sound-player.js', e));   // plays the shot's sound with the picture (no pane of its own)
if (window.animatorDesktop) import('./desktop.js').then((m) => m.mount(ctx)).catch((e) => console.error('desktop.js', e));   // inside the desktop app (electron/): its menus drive the page

// Debounced refreshes driven by studio events.
const pending = new Set();
let timer = null;
function schedule(what) {
  pending.add(what);
  clearTimeout(timer);
  timer = setTimeout(() => { const list = [...pending]; pending.clear(); list.forEach((w) => ctx.refresh(w)); }, 120);
}

function onEvent(ev) {
  ctx.emit('event', ev);
  const t = ev.type;
  const shotId = ctx.state.shot?.id;
  if (t.startsWith('asset.')) schedule('assets');
  if (t.startsWith('job.') || t === 'plan.inbetweens') {
    schedule('jobs'); schedule('overview');
    // A take (job_type audio) changes the sound only: no drawing or frame state moves, and the frame states are the costly refresh.
    if (ev.data.job_type === 'audio') { if (!ev.data.shot_id || ev.data.shot_id === shotId) schedule('audio'); }
    else if (ev.data.shot_id === shotId) { schedule('drawings'); schedule('frames'); }
  }
  if (t.startsWith('job.approved') || t === 'asset.view_approved') schedule('assets');
  if (t === 'voice.designed' || t === 'voice.assigned') { schedule('assets'); schedule('audio'); }
  if (t === 'shot.updated' && ev.data.shot_id === shotId) {   // a pose or camera edit can make a held drawing stale; a sound cue edit cannot
    schedule('shot');
    if (ev.data.cue_id) schedule('audio'); else schedule('frames');
  }
  if (t.startsWith('drawings.') && ev.data.shot_id === shotId) { schedule('drawings'); schedule('frames'); }
  if (t.startsWith('shot.') || t.startsWith('project.')) schedule('project');
  if (t.startsWith('project.') || t.startsWith('shot.created') || t.startsWith('shot.deleted')) { schedule('overview'); renderProjects(); }
  if (t.startsWith('note.')) { schedule('notes'); schedule('overview'); }
  if (t.startsWith('agent.') || t.startsWith('director.') || t === 'settings.updated') schedule('overview');
}

// Top bar ---------------------------------------------------------------------------------------
const $ = (s) => document.querySelector(s);

async function renderProjects() {
  const projects = await api.get('/api/projects');
  const sel = $('#project-select');
  const current = ctx.state.project?.id;
  sel.replaceChildren(el('option', { value: '' }, projects.length ? '— project —' : 'No projects yet'),
    ...projects.map((p) => el('option', { value: p.id, selected: p.id === current }, p.name)));
}

function renderShots() {
  const sel = $('#shot-select');
  const p = ctx.state.project;
  const shots = p?.shot_docs || [];
  sel.replaceChildren(...(shots.length ? shots.map((s, i) => el('option', { value: s.id, selected: s.id === ctx.state.shot?.id }, `${i + 1}. ${s.name}`)) : [el('option', { value: '' }, 'No shots')]));
}

function renderQueue() {
  const o = ctx.state.overview;
  if (!o) return;
  const j = o.jobs || {};
  // Takes of sound are jobs too and the counts include them: say "recording" for those and keep "drawing" for pictures.
  const recording = (ctx.state.jobs || []).filter((x) => x.type === 'audio' && x.status === 'running').length;
  const drawing = Math.max(0, (j.running || 0) - recording);
  const parts = [];
  if (drawing) parts.push(`${drawing} drawing`);
  if (recording) parts.push(`${recording} recording`);
  if (j.queued) parts.push(`${j.queued} queued`);
  if (j.waiting) parts.push(`${j.waiting} waiting`);
  if (j.review) parts.push(`${j.review} to review`);
  if (j.failed) parts.push(`${j.failed} failed`);
  $('#queue-status').textContent = parts.join(' · ') || 'Queue idle';
  $('#queue-toggle').textContent = o.settings.queue_paused ? 'Resume queue' : 'Pause queue';
  $('#queue-toggle').classList.toggle('warn', !!o.settings.queue_paused);
  $('#review-count').textContent = j.review || '';
  $('#notes-count').textContent = o.open_notes || '';
  const chips = $('#agent-chips');
  // Busy agents always show; idle ones only while there is room for three chips (every conversation is an agent, and the
  // design workspaces open one per item), the rest as one "+N idle" chip.
  const live = (o.agents || []).filter((a) => a.state !== 'stopped');
  const busy = live.filter((a) => a.state !== 'idle'), idle = live.filter((a) => a.state === 'idle');
  const room = idle.slice(0, Math.max(0, 3 - busy.length)), hidden = idle.slice(room.length);
  chips.replaceChildren(...[...busy, ...room].map((a) =>
    el('span', { class: `chip state-${a.state}`, title: a.task || a.state }, el('i'), a.name)),
  ...(hidden.length ? [el('span', { class: 'chip state-idle', title: `Idle: ${hidden.map((a) => a.name).join(', ')}` }, el('i'), `+${hidden.length} idle`)] : []));
}

function wireTopbar() {
  $('#project-select').addEventListener('change', (e) => ctx.openProject(e.target.value));
  $('#shot-select').addEventListener('change', (e) => ctx.openShot(e.target.value));
  $('#new-project').addEventListener('click', async () => {
    const v = await form('New project', [
      { name: 'name', label: 'Name', required: true },
      { name: 'description', label: 'Look and feel', type: 'textarea', placeholder: 'e.g. late-90s TV anime, warm dusk palette' },
      { name: 'fps', label: 'Frame rate', type: 'number', value: 24 },
    ]);
    if (!v) return;
    const p = await api.post('/api/projects', { ...v, fps: Number(v.fps) || 24 });
    await renderProjects();
    await ctx.openProject(p.id);
  });
  $('#new-shot').addEventListener('click', async () => {
    if (!ctx.state.project) return toast('Create or choose a project first', 'warn');
    const v = await form('New shot', [
      { name: 'name', label: 'Name', required: true },
      { name: 'action', label: 'What happens', type: 'textarea' },
      { name: 'seconds', label: 'Length (seconds)', type: 'number', value: 3 },
    ]);
    if (!v) return;
    const s = await api.post(`/api/projects/${ctx.state.project.id}/shots`, { ...v, seconds: Number(v.seconds) || 3 });
    await ctx.refresh('project');
    await ctx.openShot(s.id);
  });
  $('#queue-toggle').addEventListener('click', async () => {
    const paused = ctx.state.overview?.settings.queue_paused;
    await api.post(`/api/queue/${paused ? 'resume' : 'pause'}`);
    ctx.refresh('overview');
  });
  $('#settings-open').addEventListener('click', () => import('./settings.js').then((m) => m.open(ctx)).catch((e) => toast(e.message, 'error')));
  document.querySelectorAll('nav.tabs').forEach((nav) => nav.addEventListener('click', (e) => {
    const b = e.target.closest('button[data-tab]');
    if (b) ctx.showTab(nav.dataset.tabs, b.dataset.tab);
  }));
}

ctx.on('project', (p) => {
  renderShots();
  const sel = $('#project-select');
  if (p && ![...sel.options].some((o) => o.value === p.id)) renderProjects();
  else sel.value = p?.id || '';
});
ctx.on('shot', renderShots);
ctx.on('overview', renderQueue);
ctx.on('jobs', renderQueue);

// Modules ---------------------------------------------------------------------------------------
// Each module exports mount(container, ctx). A module that fails to load shows its error in place.
const MODULES = [
  ['library.js', '#library-pane'],
  ['shotpanel.js', '#shot-pane'],
  ['stage.js', '#stage-pane'],
  ['viewport.js', '#rig-pane'],
  ['sheet.js', '#sheet-pane'],
  ['director.js', '#director-pane'],
  ['activity.js', '#activity-pane'],
  ['review.js', '#review-pane'],
  ['notes.js', '#notes-pane'],
  ['agents.js', '#agents-pane'],
  ['timeline.js', '#timeline'],
  ['workspaces.js', '#design'], // the design workspaces (hidden until the top bar's switcher or a #ws= link opens one)
];

async function boot() {
  wireTopbar();
  await Promise.all(MODULES.map(async ([file, sel]) => {
    const host = document.querySelector(sel);
    try {
      const mod = await import(`./${file}`);
      await mod.mount(host, ctx);
    } catch (e) {
      console.error(file, e);
      host.replaceChildren(el('div', { class: 'empty error' }, `${file}: ${e.message}`));
    }
  }));
  await ctx.refresh('all');
  await renderProjects();
  // A link like /#shot=sht_123 opens that shot (and its project); /#shot=sht_123&f=36 opens it at frame 36.
  const hash = new URLSearchParams(location.hash.slice(1));
  const linked = hash.get('shot');
  const projects = ctx.state.overview?.projects || [];
  const owner = linked && projects.find((p) => p.shots.includes(linked));
  if (owner) localStorage.setItem('animator.shot', linked);
  const last = owner?.id || localStorage.getItem('animator.project');
  const pick = projects.find((p) => p.id === last) || projects[0];
  if (pick) await ctx.openProject(pick.id);
  const at = parseInt(hash.get('f'), 10);
  if (owner && Number.isFinite(at) && ctx.state.shot?.id === linked) ctx.setFrame(at);
  if (hash.has('settings')) setTimeout(() => $('#settings-open').click(), 500);   // dev hook for screenshots: #settings opens the dialog
  listen(onEvent);
  // Playback clock shared by all modules.
  // Frames fall on a fixed beat (lastT advances by one frame length), not on the display's refresh ticks: restarting the
  // timer at every tick would round 24 fps up to 20 fps on a 60 Hz screen. A stall longer than a few frames restarts the beat.
  let lastT = 0;
  const tick = (t) => {
    if (ctx.state.playing && ctx.state.shot) {
      const dt = 1000 / (ctx.state.shot.fps || 24);
      if (!lastT || t - lastT > 4 * dt) lastT = t - dt;
      if (t - lastT >= dt - 2) {   // 2 ms of slack for timestamp jitter
        lastT += dt;
        const next = ctx.state.frame + 1 >= ctx.state.shot.duration ? 0 : ctx.state.frame + 1;
        ctx.state.frame = next;
        ctx.emit('frame', next);
      }
    } else lastT = 0;
    requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}

boot();

// The reason chip: shows the reason sent with the person's edits; click to change it.
{
  const chip = document.getElementById('why-chip');
  if (chip) {
    const show = (t) => { chip.hidden = !t; chip.textContent = t ? `Why: ${t}` : ''; };
    onReason(show);
    chip.addEventListener('click', () => askReason('Change the reason sent with your next edits.'));
    setInterval(() => show(currentReason()), 30000);
  }
}
