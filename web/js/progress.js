// Progress (right "Progress" tab): how fast the studio turns requests for drawings into accepted animation (docs/design.md
// "Throughput"; GET /api/metrics). Seven numbers in plain words, each with a line on what it means and what to do when it is poor,
// for the last day, the last week or all of the project's history. The words and the thresholds are pure (`cards`, `duration`,
// `windowOf`), so they can be checked without a page; `mount` only fetches and draws them.
import { api } from './api.js';
import { el } from './ui.js';
import { debounced } from './review.js';

export const WINDOWS = [['day', 'Last 24 hours', 24], ['week', 'Last 7 days', 168], ['all', 'All time', null]];
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const num = (v, digits = 1) => (+v).toFixed(digits).replace(/\.0+$/, '');

// 45 seconds -> "45 s", 80 -> "1.3 min", 9000 -> "2.5 h"; "—" where there is nothing to say.
export function duration(s) {
  if (s == null || !Number.isFinite(+s)) return '—';
  if (s < 90) return `${Math.round(s)} s`;
  if (s < 5400) return `${num(s / 60)} min`;
  return `${num(s / 3600)} h`;
}
export const percent = (r) => (r == null ? '—' : `${Math.round(r * 100)}%`);
// "23.3 min" -> ["23.3", "min"], "12" -> ["12", ""]: the unit is written smaller beside the number.
export const splitUnit = (value) => { const m = /^(.+?)\s+(s|min|h)$/.exec(String(value)); return m ? [m[1], m[2]] : [String(value), '']; };
// The request for a window: ?hours=N (the studio starts it on the minute, so the answer can be kept), or none for everything.
export const windowOf = (key) => WINDOWS.find((w) => w[0] === key) || WINDOWS[0];
export const metricsPath = (windowKey, projectId) => {
  const q = new URLSearchParams();
  const hours = windowOf(windowKey)[2];
  if (hours) q.set('hours', String(hours));
  if (projectId) q.set('project', projectId);
  const query = q.toString();
  return `/api/metrics${query ? `?${query}` : ''}`;
};

// Thresholds beyond which a number is "poor" enough to say what to do. Few samples say nothing: a card needs enough to go on.
export const POOR = { asked: 6, decided: 5, firstTime: 0.6, redraws: 1, drawSeconds: 240, waitSeconds: 900, perHour: 0.5 };

// The cards for one answer of the studio: [{key, label, value, sub, hint, advice, poor}]. `hint` says what the number means and `advice` what
// to do when it is poor (shown as the hint's second sentence, and the card is marked, only when it is).
export function cards(m) {
  if (!m) return [];
  const d = m.drawings, t = m.time, s = m.screen, fp = d.first_pass;
  const list = [
    { key: 'approved', label: 'Drawings accepted', value: String(d.approved), sub: d.asked ? `of ${d.asked} asked for` : 'none asked for yet',
      hint: 'Drawings you or a director accepted, out of the ones asked for.',
      advice: 'Many are still waiting or were turned down: open Review and decide, and look at the queue in Agents.',
      poor: d.asked >= POOR.asked && d.approved < d.asked / 2 },
    { key: 'first', label: 'Right the first time', value: percent(fp.rate), sub: fp.decided ? `${fp.approved} of ${fp.decided} accepted at first sight` : 'nothing decided yet',
      hint: 'The share of drawings accepted the first time they were looked at.',
      advice: 'See what the turned-down ones had in common: improve the character’s model sheet, check the pose in Rig & staging before drawing, or give clearer directions.',
      poor: fp.rate != null && fp.decided >= POOR.decided && fp.rate < POOR.firstTime },
    { key: 'redraws', label: 'Extra tries per drawing', value: d.redraws_per_approved == null ? '—' : num(d.redraws_per_approved, 2), sub: plural(d.redraws, 'redraw', 'redraws'),
      hint: 'Redraws for each drawing accepted. Redraws made because something changed (outdated drawings) are not counted.',
      advice: 'Each redraw costs a minute or more and another review: fix the cause (model sheet, pose guide, directions) before asking again.',
      poor: d.redraws_per_approved != null && d.redraws_per_approved > POOR.redraws },
    { key: 'draw', label: 'Time to draw one', value: duration(t.machine_s.median), sub: t.machine_s.n ? `typical of ${t.machine_s.n}` : 'none finished yet',
      hint: 'How long the image worker takes on one drawing, from starting it until it is ready for review.',
      advice: 'Slow: more image workers draw several at once (Agents, Image queue), if the computer has the memory.',
      poor: t.machine_s.median != null && t.machine_s.median > POOR.drawSeconds },
    { key: 'wait', label: 'Wait for a decision', value: duration(t.review_wait_s.median), sub: t.review_wait_s.n ? `typical of ${t.review_wait_s.n}` : 'none decided yet',
      hint: 'How long a finished drawing waits before someone accepts or turns it down (automatic approvals do not wait).',
      advice: 'Drawings are sitting: open Review, or let a director approve the in-betweens (Agents, Who approves what).',
      poor: t.review_wait_s.median != null && t.review_wait_s.median > POOR.waitSeconds },
    { key: 'seconds', label: 'Animation accepted', value: `${num(s.accepted_seconds)} s`, sub: plural(s.accepted_frames, 'frame', 'frames'),
      hint: 'Seconds of the film that accepted drawings cover now, counted for each character: two characters on screen for a second count as two.',
      advice: '', poor: false },
    { key: 'hour', label: 'Accepted per hour', value: `${num(s.per_hour)} s`, sub: 'of animation for each hour',
      hint: 'Seconds of animation accepted for each hour of the time shown.',
      advice: 'Slow going: motion that needs fewer drawings goes faster (holds, cycles, camera moves, drawing on twos or threes).',
      poor: d.approved >= POOR.decided && s.per_hour < POOR.perHour },
  ];
  return list.map((c) => ({ ...c, advice: c.poor ? c.advice : '' }));
}

// What is waiting for a decision right now ("3 drawings are waiting for review, the oldest for 2.1 h"); '' when nothing is.
export function waitingLine(m) {
  const w = m?.waiting;
  if (!w || !w.review) return '';
  return `${plural(w.review, 'drawing is', 'drawings are')} waiting for review${w.longest_s != null ? `, the oldest for ${duration(w.longest_s)}` : ''}.`;
}

export async function mount(container, ctx) {
  container.classList.add('pg', 'p-scroll');
  const S = { win: 'day', all: false, m: null, error: '', busy: false, seq: 0 };
  const head = el('div', { class: 'pg-head' });
  const body = el('div', { class: 'pg-body' });
  container.replaceChildren(head, body);

  const projectId = () => (S.all ? null : ctx.state.project?.id || null);
  async function load() {
    const seq = ++S.seq;
    S.busy = true;
    try {
      const m = await api.get(metricsPath(S.win, projectId()));
      if (seq !== S.seq) return;
      S.m = m; S.error = '';
    } catch (e) { if (seq === S.seq) S.error = e.message; } finally { if (seq === S.seq) { S.busy = false; draw(); } }
  }
  const later = debounced(load, 1200);

  function drawHead() {
    const chip = (label, on, fn, title) => el('button', { type: 'button', class: `p-chip${on ? ' on' : ''}`, title, onclick: fn }, label);
    head.replaceChildren(
      el('div', { class: 'pg-line' }, el('b', {}, 'Progress'), el('span', { class: 'p-hint' }, ' how fast drawings become finished animation')),
      el('div', { class: 'p-chips' }, WINDOWS.map(([k, label]) => chip(label, S.win === k, () => { S.win = k; S.m = null; draw(); load(); }, 'The time these numbers cover'))),
      el('div', { class: 'p-chips' },
        chip(ctx.state.project ? `This project: ${ctx.state.project.name}` : 'This project', !S.all, () => { S.all = false; S.m = null; draw(); load(); }, 'Only the open project'),
        chip('Every project', S.all, () => { S.all = true; S.m = null; draw(); load(); }, 'All the work in the studio')));
  }

  function card(c) {
    const [big, unit] = splitUnit(c.value);
    return el('article', { class: `pg-card${c.poor ? ' poor' : ''}`, 'data-key': c.key },
      el('div', { class: 'pg-num' }, el('b', {}, big, unit ? el('small', {}, ` ${unit}`) : null), el('span', {}, c.sub)),
      el('div', { class: 'pg-txt' }, el('div', { class: 'pg-label' }, c.label, c.poor ? el('span', { class: 'pg-flag' }, 'could be better') : null),
        el('div', { class: 'p-hint' }, c.hint, c.advice ? [' ', el('span', { class: 'pg-advice' }, c.advice)] : null)));
  }

  function draw() {
    drawHead();
    const m = S.m, wait = waitingLine(m);
    body.replaceChildren(el('div', { class: 'pg-in' },
      S.error ? el('div', { class: 'empty error' }, S.error) : null,
      !m && !S.error ? el('div', { class: 'empty' }, 'Working it out…') : null,
      m && wait ? el('div', { class: 'pg-wait' }, el('span', {}, wait), ' ', el('button', { type: 'button', class: 'p-link', onclick: () => ctx.showTab('right', 'review') }, 'Open Review')) : null,
      m ? el('div', { class: 'pg-cards' }, cards(m).map(card)) : null,
      m ? el('p', { class: 'p-hint pg-foot' }, `${m.drawings.asked ? `${plural(m.drawings.asked, 'drawing', 'drawings')} asked for` : 'No drawings asked for'}${m.drawings.rejected ? `, ${m.drawings.rejected} turned down` : ''}`
        + `${m.drawings.redone_for_changes ? `, ${m.drawings.redone_for_changes} redrawn because something changed` : ''}. `
        + `Only drawings of characters are counted; sheets, backgrounds and sound have their own review. The window is ${m.since == null ? 'the whole history' : `${num(m.hours)} hours`}.`) : null));
  }

  ['jobs', 'overview'].forEach((n) => ctx.on(n, () => { if (container.offsetParent) later(); }));
  ctx.on('project', () => { if (!S.all) { S.m = null; draw(); if (container.offsetParent) load(); } });
  ctx.on('tab', ({ area, tab }) => { if (area === 'right' && tab === 'progress') load(); });
  setInterval(() => { if (container.offsetParent && !document.hidden) load(); }, 60000);   // (the hours of a window run on)
  draw();
  if (location.hash === '#progress') ctx.showTab('right', 'progress');
}
