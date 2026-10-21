// HTTP + live events client. Every module talks to the studio through this file.
const AGENT = 'user';

async function request(method, path, body) {
  const opts = { method, headers: { 'X-Animator-Agent': AGENT } };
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
  if (!res.ok) throw new Error((data && data.error) || `${method} ${path} failed (${res.status})`);
  return data;
}

export const api = {
  get: (p) => request('GET', p),
  post: (p, b = {}) => request('POST', p, b),
  put: (p, b = {}) => request('PUT', p, b),
  patch: (p, b = {}) => request('PATCH', p, b),
  del: (p) => request('DELETE', p),
  blobUrl: (hash) => (hash ? `/blobs/${hash}.png` : ''),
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
