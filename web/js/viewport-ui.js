// Small DOM building blocks for the rig viewport: icons, collapsible sections, slider + number fields.
import { el } from './ui.js';

const NS = 'http://www.w3.org/2000/svg';
const ICONS = {
  camera: '<rect x="1.8" y="4.5" width="9" height="7" rx="1.6"/><path d="M11 7.4l3.2-1.9v5L11 8.6z"/>',
  orbit: '<ellipse cx="8" cy="8" rx="6.3" ry="2.7" transform="rotate(-28 8 8)"/><circle cx="8" cy="8" r="1.7" fill="currentColor" stroke="none"/>',
  fly: '<path d="M2.4 7.6L13.6 2.4 8.4 13.6 7.2 8.8z"/>',
  setcam: '<path d="M2.5 5.5v-3h3M10.5 2.5h3v3M13.5 10.5v3h-3M5.5 13.5h-3v-3"/><path d="M8 5.6l2.4 2.4L8 10.4 5.6 8z" fill="currentColor"/>',
  guides: '<rect x="2" y="3" width="12" height="10" rx="1.2"/><path d="M6 3v10M10 3v10M2 6.3h12M2 9.7h12" stroke-width="1"/>',
  onion: '<circle cx="6" cy="8" r="3.8"/><circle cx="10.2" cy="8" r="3.8" stroke-dasharray="2 1.8"/>',
  guide: '<rect x="2" y="3" width="12" height="10" rx="1.6"/><circle cx="5.7" cy="6.4" r="1"/><path d="M2.6 12l3.6-3.4 2.4 2.2 2-1.8 3.2 3"/>',
  panel: '<rect x="2" y="3" width="12" height="10" rx="1.6"/><path d="M10 3v10"/>',
  right: '<path d="M6 3.5L10.5 8 6 12.5"/>',
  down: '<path d="M3.5 6L8 10.5 12.5 6"/>',
  plus: '<path d="M8 3v10M3 8h10"/>',
  trash: '<path d="M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.6 8.5h5.8l.6-8.5"/>',
  joints: '<circle cx="4" cy="12" r="1.6"/><circle cx="8" cy="4" r="1.6"/><circle cx="12.2" cy="11" r="1.6"/><path d="M4.8 10.7l2.5-5.1M8.7 5.3l2.8 4.5"/>',
  path: '<path d="M2.5 12c3-1 2-6 5-6s2 5 6 3" stroke-dasharray="1.6 2"/><circle cx="13" cy="9" r="1.2" fill="currentColor" stroke="none"/>',
  lit: '<circle cx="8" cy="8" r="2.6"/><path d="M8 1.6v2M8 12.4v2M1.6 8h2M12.4 8h2M3.5 3.5l1.4 1.4M11.1 11.1l1.4 1.4M12.5 3.5l-1.4 1.4M4.9 11.1l-1.4 1.4"/>',
  fit: '<path d="M3 6V3h3M10 3h3v3M13 10v3h-3M6 13H3v-3"/>',
  key: '<path d="M8 2.5l4.5 5.5L8 13.5 3.5 8z" fill="currentColor"/>',
  reset: '<path d="M3 8a5 5 0 1 0 1.6-3.6M3 2.6v2.7h2.7"/>',
  footsteps: '<ellipse cx="5" cy="4.6" rx="1.8" ry="2.6"/><circle cx="5" cy="9.2" r="1.1"/><ellipse cx="11" cy="8.6" rx="1.8" ry="2.6"/><circle cx="11" cy="13.2" r="1.1"/>',
  turn: '<path d="M13 8a5 5 0 1 1-1.6-3.7"/><path d="M13 2.6v3h-3"/>',
  seat: '<path d="M4.5 2.5v6.5h7.5M3.5 9h9M5 9v4.5M11.5 9v4.5"/>',
  jump: '<path d="M2.5 12.5c1.5-7 9.5-7 11 0"/><path d="M10.6 9.8l2.9 2.7-3.7.4"/>',
};

export function icon(name, size = 15) {
  const s = document.createElementNS(NS, 'svg');
  s.setAttribute('viewBox', '0 0 16 16');
  s.setAttribute('width', size); s.setAttribute('height', size);
  s.setAttribute('fill', 'none'); s.setAttribute('stroke', 'currentColor');
  s.setAttribute('stroke-width', '1.5'); s.setAttribute('stroke-linecap', 'round'); s.setAttribute('stroke-linejoin', 'round');
  s.setAttribute('aria-hidden', 'true'); s.classList.add('rg-ico');
  s.innerHTML = ICONS[name] || '';
  return s;
}

export const store = {
  get(k, d) { try { const v = localStorage.getItem(`animator.rig.${k}`); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(`animator.rig.${k}`, JSON.stringify(v)); } catch { /* private mode */ } },
};

export function fmt(v, d = 2) { return Number.isFinite(+v) ? String(+(+v).toFixed(d)) : ''; }

// Update an input from the model unless the person is typing in it right now.
export function setValue(input, v, d = 2) {
  if (!input || document.activeElement === input) return;
  const s = fmt(v, d);
  if (input.value !== s) input.value = s;
}

export function button(label, { onclick, title, cls = '', ico, disabled } = {}) {
  const b = el('button', { type: 'button', class: `rg-btn ${cls}`.trim(), title, onclick, disabled: !!disabled }, ico ? icon(ico) : null, label ? el('span', {}, label) : null);
  return b;
}

// Collapsible inspector section; the open state is remembered.
export function section(key, title, body, { open = true, hint, right, needs } = {}) {
  const d = el('details', { class: 'rg-sec' },
    el('summary', {}, icon('right', 12), el('span', { class: 'rg-sec-title' }, title), right || null),
    el('div', { class: 'rg-sec-body' }, body));
  if (store.get(`sec.${key}`, open)) d.open = true;
  d.addEventListener('toggle', () => store.set(`sec.${key}`, d.open));
  if (hint) d.querySelector('summary').title = hint;
  if (needs) d.dataset.needs = needs;
  return d;
}

// A labelled slider with a number box. onInput fires while dragging, onChange when released/committed.
export function sliderField({ label, min, max, step = 1, digits = 0, unit = '', onInput, onChange, title, sub }) {
  const range = el('input', { type: 'range', min, max, step });
  const num = el('input', { type: 'number', class: 'rg-num', min, max, step, title });
  const apply = (v) => Math.min(max, Math.max(min, v));
  range.addEventListener('input', () => { const v = +range.value; num.value = fmt(v, digits); onInput?.(v); });
  range.addEventListener('change', () => { onChange?.(+range.value); range.blur(); });
  num.addEventListener('change', () => {
    const v = apply(parseFloat(num.value));
    if (!Number.isFinite(v)) return;
    range.value = v; num.value = fmt(v, digits); onChange?.(v); num.blur();
  });
  const root = el('div', { class: 'rg-slider' },
    el('label', { title }, label, unit ? el('em', {}, unit) : null),
    range, num, sub ? el('div', { class: 'rg-sub' }, sub) : null);
  return {
    el: root, range, num,
    set(v) { if (document.activeElement !== range) range.value = v; setValue(num, v, digits); },
    setSub(t) { const s = root.querySelector('.rg-sub'); if (s) s.textContent = t; },
  };
}

export function numField(label, { step = 0.1, digits = 2, min, max, onChange, title, width } = {}) {
  const input = el('input', { type: 'number', class: 'rg-num', step, min, max, title, style: width ? { width } : null });
  input.addEventListener('change', () => { const v = parseFloat(input.value); if (Number.isFinite(v)) onChange?.(v); input.blur(); });
  return { el: el('label', { class: 'rg-nf', title }, el('span', {}, label), input), input, set: (v) => setValue(input, v, digits) };
}

export function confirmBox(ctx, title, message, okLabel = 'Delete') {
  return ctx.modal(title, el('p', { class: 'rg-confirm' }, message), [{ label: 'Cancel', value: false }, { label: okLabel, primary: true, value: true }]);
}
