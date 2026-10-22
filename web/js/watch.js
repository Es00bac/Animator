// Watch: a non-interactive live view of the studio. What the director is doing right now (the watch feed), the shot
// in focus playing, what every Codex worker is drawing, drawings as they arrive, and every shot of the film playing
// as it currently stands (previews re-rendered by the studio whenever a shot changes).
const $ = (id) => document.getElementById(id);
const get = async (path) => { const r = await fetch(path); if (!r.ok) throw new Error(`${path}: ${r.status}`); return r.json(); };
const clock = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
const ago = (ts) => { const s = Math.max(0, Date.now() / 1000 - ts); return s < 60 ? `${Math.round(s)}s` : `${Math.floor(s / 60)}m${String(Math.round(s % 60)).padStart(2, '0')}`; };

const S = { items: [], project: null, shots: [], previews: {}, sprites: {}, dirty: new Set(), focus: null, jobs: [], drawn: [], counts: {} };

// Sprite players: every canvas showing a shot draws the shot's current frame each tick (12 fps).
const players = new Map();  // canvas -> shot id, or "shotid~breakdown" for the composition breakdown
let tick = 0;
function sprite(shotId) {
  const meta = S.previews[shotId];  // keyed "id" (final) or "id~breakdown"
  if (!meta || !meta.file) return null;
  let s = S.sprites[shotId];
  if (!s || s.file !== meta.file) {
    const img = new Image();
    img.src = meta.file;
    s = S.sprites[shotId] = { file: meta.file, img, meta };
  }
  return s.img.complete && s.img.naturalWidth ? s : null;
}
function paint() {
  tick += 1;
  for (const [canvas, shotId] of players) {
    const s = sprite(shotId);
    const ctx = canvas.getContext('2d');
    if (!s) { ctx.fillStyle = '#000'; ctx.fillRect(0, 0, canvas.width, canvas.height); ctx.fillStyle = '#5d6672'; ctx.font = '13px system-ui'; ctx.fillText('rendering preview…', 12, 24); continue; }
    const m = s.meta, i = tick % m.frames;
    ctx.drawImage(s.img, (i % m.cols) * m.w, Math.floor(i / m.cols) * m.h, m.w, m.h, 0, 0, canvas.width, canvas.height);
  }
}
setInterval(paint, 1000 / 12);

async function preview(shotId, first = false, kind = 'final') {
  try {
    const m = await get(`/api/shots/${shotId}/preview?kind=${kind}${first ? '&first=1' : ''}`);
    const key = kind === 'final' ? shotId : `${shotId}~${kind}`;
    if (m.file) S.previews[key] = m;
    if (kind === 'final') tileBadge(shotId, m.stale || m.pending ? 'updating' : '');
  } catch { /* the shot may be gone */ }
}

// Header -----------------------------------------------------------------------------------------------
function header() {
  const last = S.items[S.items.length - 1];
  $('doing').innerHTML = '';
  $('doing').append(last ? `Claude: ${last.title}` : 'Claude is getting started…');
  if (last) { const sm = document.createElement('small'); sm.textContent = `${ago(last.ts)} ago`; $('doing').append(sm); }
  const c = S.counts;
  $('counts').innerHTML = `<span><b>${c.running || 0}</b> drawing</span><span><b>${c.queued || 0}</b> ready</span>` +
    `<span><b>${c.waiting || 0}</b> waiting</span><span><b>${c.review || 0}</b> to review</span><span><b>${c.approved || 0}</b> approved</span>`;
}
setInterval(() => { $('clock').textContent = new Date().toLocaleTimeString(); header(); }, 1000);

// Now panel and log -------------------------------------------------------------------------------------
function now() {
  const withImage = [...S.items].reverse().find((i) => i.blob);
  const last = S.items[S.items.length - 1];
  const box = $('now-img');
  for (const c of box.querySelectorAll('canvas')) players.delete(c);
  box.innerHTML = '';
  if (last && !last.blob && last.shot_id) {  // talking about a shot: play how it is built, big
    const c = document.createElement('canvas');
    c.width = 1280; c.height = 690;
    box.append(c);
    players.set(c, `${last.shot_id}~breakdown`);
    preview(last.shot_id, true, 'breakdown');
    $('now-title').textContent = last.title;
    $('now-text').textContent = last.text || '';
  } else if (withImage) {
    const img = new Image();
    img.src = `/blobs/${withImage.blob}.png`;
    box.append(img);
    $('now-title').textContent = withImage.title;
    $('now-text').textContent = withImage.text || '';
  } else if (last) {
    $('now-title').textContent = last.title;
    $('now-text').textContent = last.text || '';
  }
  if (last && last !== withImage && last.ts > (withImage?.ts || 0)) {
    $('now-text').textContent = `${last.title}${last.text ? ` — ${last.text}` : ''}`;
  }
  $('log').innerHTML = '';
  for (const it of S.items.slice(-7).reverse()) {
    const d = document.createElement('div');
    d.innerHTML = `<time>${clock(it.ts)}</time>`;
    d.append(it.title + (it.text ? ` — ${it.text}` : ''));
    $('log').append(d);
  }
  const f = [...S.items].reverse().find((i) => i.shot_id)?.shot_id;
  if (f && f !== S.focus) { S.focus = f; focus(); }
}

function focus() {
  const shot = S.shots.find((s) => s.id === S.focus);
  $('focus-name').textContent = shot ? shot.name : '—';
  players.set($('focus').querySelector('canvas'), S.focus);
  preview(S.focus, true);
  for (const t of document.querySelectorAll('.tile')) t.classList.toggle('focus', t.dataset.shot === S.focus);
  focusInfo();
}
function focusInfo() {
  const mine = S.jobs.filter((j) => j.shot_id === S.focus);
  const by = (st) => mine.filter((j) => j.status === st).length;
  $('focus-info').textContent = S.focus ? `This shot: ${by('running')} drawing now · ${by('queued')} ready · ${by('waiting')} waiting · ${by('review')} to review` : '';
}

// Workers and arrivals ----------------------------------------------------------------------------------
function workers() {
  const run = S.jobs.filter((j) => j.status === 'running').sort((a, b) => (a.worker || '').localeCompare(b.worker || '', undefined, { numeric: true }));
  $('worker-count').textContent = `${run.length} at work`;
  $('workers').innerHTML = '';
  for (const j of run) {
    const started = [...(j.events || [])].reverse().find((e) => e.status === 'running')?.ts || j.updated;
    const shot = S.shots.find((s) => s.id === j.shot_id);
    const el = document.createElement('div');
    el.className = 'w';
    const pct = Math.min(100, ((Date.now() / 1000 - started) / 360) * 100);
    el.innerHTML = `<span class="slot"></span><span class="t"></span><span class="el"></span><div class="bar"><i style="width:${pct}%"></i></div>`;
    el.querySelector('.slot').textContent = j.worker || '';
    el.querySelector('.t').textContent = `${shot ? shot.name + ' · ' : ''}${j.title}`;
    el.querySelector('.el').textContent = ago(started);
    $('workers').append(el);
  }
}
function drawn() {
  const box = $('drawn');
  const have = new Set([...box.children].map((c) => c.dataset.id));
  for (const j of S.drawn) {
    if (have.has(j.id)) { box.querySelector(`[data-id="${j.id}"]`)?.classList.toggle('ok', j.status === 'approved'); continue; }
    const d = document.createElement('div');
    d.className = `d${j.status === 'approved' ? ' ok' : ''}`;
    d.dataset.id = j.id;
    d.style.backgroundImage = `url(/blobs/${j.result.blob}.png)`;
    const shot = S.shots.find((s) => s.id === j.shot_id);
    d.innerHTML = '<span></span>';
    d.firstChild.textContent = `${shot ? shot.name.split(' ')[0] + ' ' : ''}${j.title.replace(/^.*· /, '')}`;
    box.prepend(d);
  }
  while (box.children.length > 40) box.lastChild.remove();
}

// Screening room ----------------------------------------------------------------------------------------
function screening() {
  const box = $('screening');
  box.innerHTML = '';
  for (const s of S.shots) {
    const t = document.createElement('div');
    t.className = `tile${s.id === S.focus ? ' focus' : ''}`;
    t.dataset.shot = s.id;
    t.innerHTML = '<canvas width="192" height="108"></canvas><div class="n"></div><div class="badge"></div>';
    t.querySelector('.n').textContent = s.name;
    box.append(t);
    players.set(t.querySelector('canvas'), s.id);
  }
}
function tileBadge(shotId, text) {
  const b = document.querySelector(`.tile[data-shot="${shotId}"] .badge`);
  if (b) { b.textContent = text; b.classList.toggle('busy', !!text); b.style.display = text ? '' : 'none'; }
}

// Data ----------------------------------------------------------------------------------------------------
async function loadJobs() {
  try {
    const [state, active, recent] = await Promise.all([get('/api/state'), get('/api/jobs?status=running,queued,review&limit=400'),
      get('/api/jobs?status=review,approved&limit=60')]);
    S.counts = { ...state.jobs, queued: active.filter((j) => j.status === 'queued').length };
    S.jobs = active.concat((await get('/api/jobs?status=waiting&limit=2000')).map((j) => ({ id: j.id, status: j.status, shot_id: j.shot_id })));
    S.drawn = recent.filter((j) => j.result?.blob && ['key', 'inbetween', 'prop'].includes(j.type)).sort((a, b) => a.updated - b.updated).slice(-24);
    workers(); drawn(); focusInfo(); header();
  } catch { /* the studio may be restarting */ }
}
async function loadProject() {
  const projects = await get('/api/projects');
  const focusShot = [...S.items].reverse().find((i) => i.shot_id)?.shot_id;
  let p = projects.find((x) => (x.shots || []).includes(focusShot)) || projects.sort((a, b) => (b.shots || []).length - (a.shots || []).length)[0];
  if (!p) return;
  p = await get(`/api/projects/${p.id}`);
  S.project = p;
  S.shots = p.shot_docs.filter(Boolean);
  screening();
  for (const s of S.shots) await preview(s.id);
}

function listen() {
  const es = new EventSource('/api/events');
  es.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    const sid = ev.data?.shot_id;
    if (ev.type === 'watch.item') { S.items = [...S.items, ev.data.item].slice(-80); now(); header(); }
    else if (ev.type === 'preview.ready' && sid) { preview(sid, false, ev.data.kind || 'final'); }
    else if (ev.type.startsWith('job.')) { jobsSoon(); if (sid && (ev.type === 'job.approved')) S.dirty.add(sid); }
    else if ((ev.type.startsWith('shot.') || ev.type.startsWith('drawings.')) && sid) S.dirty.add(sid);
    else if (ev.type === 'project.updated') loadProject();
  };
  es.onerror = () => { es.close(); setTimeout(() => location.reload(), 4000); };  // a restarted studio may serve newer code
}
let jobTimer = null;
function jobsSoon() { if (!jobTimer) jobTimer = setTimeout(() => { jobTimer = null; loadJobs(); }, 1500); }
// Changed shots get a fresh preview a few seconds after the changes settle.
setInterval(() => {
  for (const sid of S.dirty) { preview(sid, sid === S.focus); if (sid === S.focus) preview(sid, true, 'breakdown'); }
  S.dirty.clear();
}, 8000);
setInterval(loadJobs, 10000);
setInterval(workers, 1000);

async function boot() {
  try { S.items = (await get('/api/watch')).items; } catch { S.items = []; }
  now(); header();
  await loadProject();
  if (S.focus) focus();
  await loadJobs();
}
boot();
listen();
