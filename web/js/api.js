// HTTP + live events client. Every module talks to the studio through this file.
const AGENT = 'user';

// The reason for the person's edits (X-Animator-Why). Edits of a shot's content are refused without one (428): the first
// such edit asks for it, and it is kept for the next edits until it is changed or ten quiet minutes pass, so a slider drag
// is never interrupted. The director reads every change together with its reason.
const REASON_TTL = 10 * 60 * 1000;
const reason = { text: '', at: 0 };
const reasonListeners = new Set();
let asking = null;
export function currentReason() { return reason.text && Date.now() - reason.at < REASON_TTL ? reason.text : ''; }
export function setReason(text) {
  reason.text = (text || '').trim(); reason.at = Date.now();
  for (const fn of reasonListeners) { try { fn(reason.text); } catch (e) { console.error(e); } }
}
export function onReason(fn) { reasonListeners.add(fn); return () => reasonListeners.delete(fn); }
export async function askReason(message) {
  if (asking) return asking;
  asking = (async () => {
    const { modal, el } = await import('./ui.js');
    const box = el('textarea', { rows: 3, placeholder: 'e.g. her arm should arc higher on the swing' }, reason.text || '');
    const body = el('div', { class: 'form' },
      el('p', { class: 'p-hint' }, message || 'Why this change? The director reads every change you make; your reason tells it what you are after. It is kept for your next edits until you change it.'),
      box);
    const v = await modal('Why this change?', body, [{ label: 'Cancel', value: null }, { label: 'Apply', primary: true, value: () => box.value }]);
    if (v && v.trim()) setReason(v);
    return v && v.trim() ? v.trim() : null;
  })();
  try { return await asking; } finally { asking = null; }
}

// extra: { why } sends that reason for this request only; { inline: true } leaves a 428 (a reason is needed) to the caller, which
// reads err.status instead of the studio popping up its question, for editors that ask in their own place (the script's).
async function request(method, path, body, retried = false, extra = {}) {
  const opts = { method, headers: { 'X-Animator-Agent': AGENT } };
  const why = extra.why || currentReason();
  if (why && method !== 'GET') { opts.headers['X-Animator-Why'] = encodeURIComponent(why); if (!extra.why) reason.at = Date.now(); }
  if (body !== undefined) {
    if (body instanceof Blob || body instanceof ArrayBuffer) {
      opts.body = body;
      opts.headers['Content-Type'] = 'image/png';
    } else {
      opts.body = JSON.stringify(body);
      opts.headers['Content-Type'] = 'application/json';
    }
  }
  const res = await fetch(path, opts);
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (res.status === 428 && !retried && !extra.inline) {
    const given = await askReason((data && data.error) || '');
    if (!given) throw new Error('Not applied: a change needs a reason.');
    return request(method, path, body, true, extra);
  }
  if (!res.ok) {
    const err = new Error((data && data.error) || `${method} ${path} failed (${res.status})`);
    err.status = res.status;
    throw err;
  }
  return data;
}

export const api = {
  get: (p) => request('GET', p),
  post: (p, b = {}, extra) => request('POST', p, b, false, extra),
  put: (p, b = {}, extra) => request('PUT', p, b, false, extra),
  patch: (p, b = {}, extra) => request('PATCH', p, b, false, extra),
  del: (p) => request('DELETE', p),
  blobUrl: (hash) => (hash ? `/blobs/${hash}.png` : ''),
  audioUrl: (hash, ext = 'mp3') => (hash ? `/blobs/${hash}.${ext}` : ''),   // takes keep their real extension (mp3 or wav)
};

// Subscribe to the studio event stream. fn(event) for each event; reconnects automatically.
export function listen(fn) {
  let since = 0;
  let es;
  const open = () => {
    es = new EventSource(`/api/events?since=${since}`);
    es.onmessage = (m) => {
      try {
        const ev = JSON.parse(m.data);
        since = Math.max(since, ev.seq);
        fn(ev);
      } catch (e) { console.error(e); }
    };
    es.onerror = () => { es.close(); setTimeout(open, 1500); };
  };
  api.get('/api/state').then((s) => { since = s.event_seq; open(); }).catch(() => setTimeout(open, 1500));
  return () => es && es.close();
}
