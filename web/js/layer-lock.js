// Layer locks: a convenience of this browser only (nothing is sent to the studio). A locked layer is skipped when you click on
// the composite and shows no transform handles; the layers palette has the toggle. Remembered per shot and layer in
// localStorage; where storage is unavailable the lock lasts until the page closes.
const KEY = 'animator.layerlocks';
const subs = new Set();
let memo = null;

function read() {
  if (memo) return memo;
  try { memo = JSON.parse(localStorage.getItem(KEY) || '{}'); } catch { memo = {}; }
  if (!memo || typeof memo !== 'object' || Array.isArray(memo)) memo = {};
  return memo;
}
const keyOf = (shotId, layerId) => `${shotId}/${layerId}`;
const notify = (shotId, layerId, on) => subs.forEach((fn) => { try { fn(shotId, layerId, on); } catch (e) { console.error(e); } });

export const isLocked = (shotId, layerId) => !!shotId && !!layerId && read()[keyOf(shotId, layerId)] === 1;

export function setLocked(shotId, layerId, on) {
  const m = read(), k = keyOf(shotId, layerId);
  if (on) m[k] = 1; else delete m[k];
  try { localStorage.setItem(KEY, JSON.stringify(m)); } catch { /* storage unavailable: kept in memory */ }
  notify(shotId, layerId, !!on);
}

export function onLockChange(fn) { subs.add(fn); return () => subs.delete(fn); }

// Another window changed a lock.
try {
  window.addEventListener('storage', (e) => { if (e.key === KEY || e.key === null) { memo = null; notify(null, null, false); } });
} catch { /* not in a browser */ }
