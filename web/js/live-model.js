// "What's happening" in the shot, in plain words (stage-live.js shows it; nothing here touches the DOM).
// happening() turns the studio's state into the line over the Composite view:
//   Drawing Hana f34 and f36 (2 of 5 painters busy) · 3 more in line · 1 drawing waits for you at f30 · Claude: posing Bob's reach
// each part with where clicking it goes ({frame}, or {tab: [area, tab]}).
const DRAWS = new Set(['key', 'inbetween', 'edit']);
const isDrawing = (j) => DRAWS.has(j.type);
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const lower = (s) => (s ? s[0].toLowerCase() + s.slice(1) : s);

export const clock = (seconds) => { const s = Math.max(0, Math.round(seconds)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`; };
export const when = (job, status) => { const ev = [...(job.events || [])].reverse().find((e) => e.status === status); return ev ? ev.ts : job.updated || job.created || 0; };

// How long drawings of this kind usually take to draw, from the recent ones that finished (the median, seconds), or null with fewer than two.
export function typicalSeconds(jobs, type = null) {
  const took = [];
  for (const j of jobs || []) {
    if (!isDrawing(j) || (type && j.type !== type) || !['review', 'approved'].includes(j.status)) continue;
    const a = (j.events || []).find((e) => e.status === 'running'), b = (j.events || []).find((e) => e.status === 'review');
    if (a && b && b.ts > a.ts) took.push(b.ts - a.ts);
  }
  if (took.length < 2) return null;
  const recent = took.slice(-12).sort((x, y) => x - y);
  return recent[Math.floor(recent.length / 2)];
}

// The painters (image workers) the studio may use at once, and how many are busy with a picture.
export function painters(overview, jobs) {
  const s = overview?.settings || {};
  const cap = Math.max(0, Number(s.image_workers) || 0) + (s.remote_workers || []).reduce((n, r) => n + Math.max(0, Number(r.count) || 0), 0);
  const busy = (jobs || []).filter((j) => j.status === 'running' && j.type !== 'audio').length;
  return { cap, busy };
}

// "f34 and f36", "f30, f31 and f33", "f30 … f40 (5 frames)"
export function framesText(frames) {
  const f = [...new Set(frames)].sort((a, b) => a - b).map((n) => `f${n}`);
  if (f.length <= 1) return f.join('');
  if (f.length <= 4) return `${f.slice(0, -1).join(', ')} and ${f[f.length - 1]}`;
  return `${f[0]} … ${f[f.length - 1]} (${f.length} frames)`;
}
const nameOf = (shot, j) => (shot.cast || []).find((c) => c.layer_id === j.layer_id)?.name || (shot.layers || []).find((l) => l.id === j.layer_id)?.name || 'a layer';

// The director's own agents: not an image worker (named codex-1, qinda-2…) and not a sound worker.
export const isDirector = (a) => a && a.kind !== 'audio' && !/^[\w.]+-\d{1,3}$/.test(a.id || '') && ['claude', 'codex'].includes(a.kind);

export function happening({ shot, jobs = [], cands = [], overview = null, said = null, now = Date.now() / 1000 }) {
  if (!shot) return { parts: [], text: '' };
  const mine = jobs.filter((j) => j.shot_id === shot.id && isDrawing(j));
  const parts = [];
  const running = mine.filter((j) => j.status === 'running').sort((a, b) => a.frame - b.frame);
  const { cap, busy } = painters(overview, jobs);
  if (running.length) {
    const by = new Map();
    for (const j of running) { const k = `${nameOf(shot, j)}|${j.type === 'edit' ? 'edit' : 'draw'}`; by.set(k, [...(by.get(k) || []), j]); }
    const said_ = [...by.entries()].map(([k, list]) => { const [name, kind] = k.split('|'); return `${kind === 'edit' ? 'Redrawing part of' : 'Drawing'} ${name} ${framesText(list.map((j) => j.frame))}`; });
    parts.push({ id: 'running', text: `${said_.join(' and ')}${cap ? ` (${busy} of ${cap} painters busy)` : ''}`, go: { frame: running[0].frame } });
  }
  const line = mine.filter((j) => j.status === 'queued' || j.status === 'waiting');
  const held = overview?.previs?.shots?.[shot.id] || 0;
  const queued = line.filter((j) => j.status === 'queued').length, waiting = Math.max(0, line.length - queued - held);
  if (overview?.settings?.queue_paused && line.length) parts.push({ id: 'paused', text: `The queue is paused (${plural(line.length, 'drawing waits', 'drawings wait')})`, go: { tab: ['right', 'agents'] } });
  else {
    if (queued) parts.push({ id: 'queued', text: `${running.length ? `${queued} more` : plural(queued, 'drawing', 'drawings')} in line`, go: { frame: line.find((j) => j.status === 'queued').frame } });
    if (waiting) parts.push({ id: 'waiting', text: `${plural(waiting, 'drawing waits', 'drawings wait')} for earlier ones`, go: { frame: line.find((j) => j.status === 'waiting').frame } });
  }
  if (held) parts.push({ id: 'previs', text: `${plural(held, 'drawing waits', 'drawings wait')} for you to approve the animatic`, go: { tab: ['left', 'shot'] } });
  if (cands.length) {
    const f = cands.map((c) => c.frame), plates = cands.filter((c) => c.type === 'background').length;
    const human = cands.every((c) => (overview?.settings?.review_policy?.[c.review_class || 'key'] || 'human') === 'human');
    const what = !plates ? plural(cands.length, 'drawing waits', 'drawings wait') : plates === cands.length ? plural(plates, 'background plate waits', 'background plates wait')
      : plural(cands.length, 'picture waits', 'pictures wait');
    parts.push({ id: 'review', text: `${what} ${human ? 'for you' : 'for approval'} at ${framesText(f)}`, go: { frame: cands[0].frame } });
  }
  const failed = mine.filter((j) => j.status === 'failed' && now - (j.updated || 0) < 900);
  if (failed.length) parts.push({ id: 'failed', text: `${plural(failed.length, 'drawing', 'drawings')} failed at ${framesText(failed.map((j) => j.frame))}`, go: { frame: failed[0].frame } });
  const directors = (overview?.agents || []).filter((a) => isDirector(a) && ['working', 'thinking'].includes(a.state));
  if (said && now - said.ts < 120 && (!said.shot_id || said.shot_id === shot.id)) parts.push({ id: 'director', text: `${said.agent === 'user' ? 'You' : said.agent}: ${lower(said.text).replace(/[.\s]+$/, '')}`, go: { tab: ['right', 'activity'] } });
  else if (directors.length) parts.push({ id: 'director', text: directors.length === 1 ? `The director is ${directors[0].state === 'thinking' ? 'thinking' : 'working'}` : `${directors.length} directors are working`, go: { tab: ['right', 'activity'] } });
  return { parts, text: parts.map((p) => p.text).join(' · ') || 'Nothing is happening in this shot right now.' };
}

// The drawings in the making, for the markers on the picture where each will go: being drawn now (with how long, and how long it
// usually takes), in line (its place in the line) or waiting (for what). [{job, kind, name, frame, layer_id, since, seconds, text}]
export function pendingMarks({ shot, jobs = [], overview = null, now = Date.now() / 1000 }) {
  if (!shot) return [];
  const line = jobs.filter((j) => j.type !== 'audio' && j.status === 'queued').sort((a, b) => (a.priority || 0) - (b.priority || 0) || (a.created || 0) - (b.created || 0));
  const held = overview?.previs?.shots?.[shot.id] || 0;
  return jobs.filter((j) => j.shot_id === shot.id && isDrawing(j) && ['running', 'queued', 'waiting'].includes(j.status) && j.layer_id).map((j) => {
    const base = { job: j, kind: j.status, name: nameOf(shot, j), frame: j.frame, layer_id: j.layer_id, since: when(j, j.status), seconds: 0 };
    if (j.status === 'running') {
      const seconds = Math.max(0, now - when(j, 'running')), usual = typicalSeconds(jobs, j.type);
      return { ...base, seconds, text: `${j.type === 'edit' ? 'Redrawing the part…' : 'Drawing…'} ${clock(seconds)}${usual ? ` · usually about ${clock(usual)}` : ''}` };
    }
    if (j.status === 'queued') {
      const ahead = Math.max(0, line.findIndex((x) => x.id === j.id));
      return { ...base, text: ahead ? `In line · ${plural(ahead, 'drawing', 'drawings')} ahead` : 'Next in line' };
    }
    return { ...base, text: held ? 'Waiting for you to approve the animatic' : 'Waiting for earlier drawings' };
  });
}
export const runningMarks = (state) => pendingMarks(state).filter((m) => m.kind === 'running');

// What a director's edit of the shot says, in a few words, for the chip that fades (null: nothing worth saying).
export function directorChip(ev, shot) {
  if (!ev || ev.type !== 'shot.updated' || !shot || ev.data?.shot_id !== shot.id) return null;
  if (!ev.agent || ev.agent === 'user' || ev.agent === 'studio' || ev.data?.plan || ev.data?.cue_id) return null;
  const text = String(ev.message || '').replace(/\s+/g, ' ').trim();
  if (!text) return null;
  const f = Number.isFinite(ev.data?.f) ? ev.data.f : Number.isFinite(ev.data?.frame) ? ev.data.frame : null;
  return { agent: ev.agent, text: text.length > 90 ? `${text.slice(0, 89)}…` : text, frame: f, ts: ev.ts };
}
