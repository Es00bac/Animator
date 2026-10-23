// What is happening in the shot, live, in plain words: the line over the Composite view (live-model.js `happening`: who is drawing which
// frame, how many painters are busy, what waits for the person, what the director is doing), a soft pulse on the layer where a frame is
// being drawn right now ("Drawing… 1:12 · usually about 2:30"), a chip that fades when the director changes the shot, and "Follow along":
// the playhead jumps to each new drawing as it lands. Everything comes from the studio's events and the state the app already keeps;
// nothing is asked of the studio here, and nothing moves unless the person turned Follow along on.
import { el } from './ui.js';
import { api } from './api.js';
import { applyM } from './compositor-hit.js';
import { directorChip, happening, pendingMarks } from './live-model.js';

const NS = 'http://www.w3.org/2000/svg';
const sv = (tag, attrs = {}) => { const n = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v); return n; };
const f1 = (v) => Math.round(v * 10) / 10;
const chipTop = (y, top) => Math.max(2, y - 24 < top + 30 ? y + 4 : y - 24);   // above the box, or just inside it where the picture's own chips are (`top`: the picture's top edge)
const store = {
  get(k, d) { try { const v = localStorage.getItem(`animator.stage.${k}`); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(`animator.stage.${k}`, JSON.stringify(v)); } catch { /* storage unavailable */ } },
};

// host: {view(), geo() -> {x, y, s}, redraw()}
export function createLive(ctx, host) {
  const L = { said: null, follow: store.get('follow', false) === true, seen: new Set(), sig: '', rep: null, chipTimer: 0 };
  const dot = el('i', { class: 'stg-live-dot' });
  const parts = el('span', { class: 'stg-live-parts' });
  const chip = el('button', { type: 'button', class: 'stg-live-chip', hidden: true });
  const followBtn = el('button', { type: 'button', class: 'stg-btn tog sm', onclick: () => { L.follow = !L.follow; store.set('follow', L.follow); syncFollow(); },
    title: 'When on, the playhead jumps to each new drawing as it lands, so you can watch the animation fill in. Off by default: nothing moves unless you ask. (Not while the shot is playing.)' }, 'Follow along');
  const row = el('div', { class: 'stg-live', role: 'status', 'aria-live': 'polite' }, dot, parts, el('span', { class: 'spacer' }), chip, followBtn);
  const svg = sv('svg', { class: 'stg-rv stg-run-svg', 'aria-hidden': 'true' });
  const tags = el('div', { class: 'stg-rv-chips' });
  const layer = el('div', { class: 'stg-rv-layer' }, svg, tags);
  const syncFollow = () => { followBtn.classList.toggle('on', L.follow); followBtn.setAttribute('aria-pressed', String(L.follow)); };

  const state = () => ({ shot: ctx.state.shot, jobs: ctx.state.jobs || [], cands: ctx.state.candidates || [], overview: ctx.state.overview, said: L.said, now: Date.now() / 1000 });

  function go(g) {
    if (!g) return;
    if (g.frame != null) { if (ctx.state.playing) { ctx.state.playing = false; ctx.emit('playing', false); } ctx.showTab('center', 'stage'); ctx.setFrame(g.frame); }
    if (g.tab) ctx.showTab(...g.tab);
  }
  function paint() {
    const h = happening(state());
    const sig = JSON.stringify(h.parts.map((p) => [p.id, p.text]));
    dot.classList.toggle('busy', h.parts.some((p) => p.id === 'running'));
    if (sig === L.sig) return;
    L.sig = sig;
    row.title = h.text;
    parts.replaceChildren(...(h.parts.length ? h.parts : [{ text: h.text }]).flatMap((p, i) => [i ? el('span', { class: 'sep' }, '·') : null,
      p.go ? el('button', { type: 'button', class: 'p-link stg-live-part', title: p.go.frame != null ? `Go to frame ${p.go.frame}` : 'Show me', onclick: () => go(p.go) }, p.text) : el('span', { class: 'stg-live-part' }, p.text)].filter(Boolean)));
  }
  let raf = 0;
  const later = () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; paint(); markers(); }); };

  // ---- Where a frame is being drawn, in line or waiting: a marker on its layer (the pulse is the one being drawn) -----------------------
  function markers() {
    const rep = L.rep, shot = ctx.state.shot;
    if (!rep || !shot) { svg.replaceChildren(); tags.replaceChildren(); return; }
    const g = host.geo(), f = ctx.state.frame, kids = [], chipEls = [];
    for (const m of pendingMarks(state())) {
      if (m.frame !== f) continue;
      const e = rep.layers.find((l) => l.id === m.layer_id && l.place && l.place.fit === 1);
      const win = m.job.frozen?.placement || m.job.frozen?.edit?.placement || (e && !e.blank ? e.place.box : null);   // where the drawing will go, else where the layer is now
      if (!e || !win) continue;
      const [x, y, w, hh] = win;
      const pts = [[x, y], [x + w, y], [x + w, y + hh], [x, y + hh]].map(([a, b]) => applyM(e.M, a, b)).map(([a, b]) => [g.x + a * g.s, g.y + b * g.s]);
      const p = pts.map((q) => `${f1(q[0])},${f1(q[1])}`).join(' ');
      kids.push(sv('polygon', { class: `run-quad ${m.kind}`, points: p }));
      chipEls.push(el('span', { class: `stg-rv-chip run ${m.kind}`, style: { left: `${f1(Math.min(...pts.map((q) => q[0])))}px`, top: `${f1(chipTop(Math.min(...pts.map((q) => q[1])), g.y))}px` }, title: `${m.name}: ${m.text}` }, el('i', {}), `${m.name} · ${m.text}`));
    }
    svg.replaceChildren(...kids);
    tags.replaceChildren(...chipEls);
  }
  setInterval(() => { if (!document.hidden && (ctx.state.jobs || []).some((j) => j.status === 'running')) { markers(); paint(); } }, 1000);

  // ---- The director's changes -----------------------------------------------------------------------------------------------------------------
  function showChip(c) {
    chip.hidden = false; chip.classList.remove('fade');
    chip.textContent = `${/^(claude|codex)(-[0-9a-f]{4})?$/.test(c.agent) ? 'The director' : c.agent} · ${c.text}`;
    chip.title = c.frame != null ? `Go to frame ${c.frame}` : c.text;
    chip.onclick = () => go(c.frame != null ? { frame: c.frame } : null);
    clearTimeout(L.chipTimer);
    L.chipTimer = setTimeout(() => { chip.classList.add('fade'); L.chipTimer = setTimeout(() => { chip.hidden = true; }, 1200); }, 6500);
  }

  // ---- Follow along: the playhead goes to each new drawing as it lands ---------------------------------------------------------------------------
  async function follow(ev) {
    const id = ev.data?.job_id;
    if (!L.follow || !id || L.seen.has(id) || ctx.state.playing || ctx.state.scenePlay || !ctx.state.shot) return;
    L.seen.add(id);
    if (L.seen.size > 400) L.seen.delete(L.seen.values().next().value);
    let j = (ctx.state.jobs || []).find((x) => x.id === id);
    if (!j || j.frame == null) { try { j = await api.get(`/api/jobs/${id}`); } catch { j = null; } }
    if (!j || j.shot_id !== ctx.state.shot?.id || j.frame == null || !['key', 'inbetween', 'edit'].includes(j.type)) return;
    if (!L.follow || ctx.state.playing) return;
    ctx.setFrame(j.frame);
  }

  ctx.on('event', (ev) => {
    const t = ev.type || '';
    if (t === 'agent.said' && ev.message) L.said = { text: ev.message, agent: ev.agent, ts: ev.ts, shot_id: ev.data?.shot_id || null, frame: ev.data?.frame ?? null };
    else if (t === 'shot.updated') { const c = directorChip(ev, ctx.state.shot); if (c) showChip(c); }
    else if (t === 'job.review' || (t === 'job.approved' && ev.agent !== 'user')) follow(ev);   // (a drawing you approve yourself did not just land)
    later();
  });
  for (const n of ['jobs', 'candidates', 'overview', 'shot', 'agents', 'frame']) ctx.on(n, later);
  syncFollow();
  paint();
  return { row, layer, update(rep) { L.rep = rep; markers(); }, paint, state: L };
}
