// Small building blocks for the shot panel: icons, collapsible sections, labelled rows and inputs.
import { el } from './ui.js';

const svg = (d) => `<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
export const ICONS = {
  eye: svg('<path d="M1.5 8s2.3-4.5 6.5-4.5S14.5 8 14.5 8 12.2 12.5 8 12.5 1.5 8 1.5 8z"/><circle cx="8" cy="8" r="2"/>'),
  eyeOff: svg('<path d="M2 2l12 12M6.3 4c.5-.1 1.1-.2 1.7-.2 4.2 0 6.5 4.2 6.5 4.2s-.7 1.3-2 2.4M4 5.6C2.6 6.8 1.5 8 1.5 8s2.3 4.5 6.5 4.5c.9 0 1.7-.2 2.4-.5"/>'),
  up: svg('<path d="M4 10l4-4 4 4"/>'),
  down: svg('<path d="M4 6l4 4 4-4"/>'),
  trash: svg('<path d="M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.6 8.5h5.8l.6-8.5"/>'),
  plus: svg('<path d="M8 3v10M3 8h10"/>'),
  x: svg('<path d="M4 4l8 8M12 4l-8 8"/>'),
};

export function icon(name) {
  return el('span', { class: 'sp-ico', html: ICONS[name] || '' });
}

export function iconBtn(name, title, onclick, cls = '') {
  return el('button', {
    type: 'button', class: `sp-ib ${cls}`, title, 'aria-label': title,
    onclick: (e) => { e.stopPropagation(); onclick(e); },
  }, icon(name));
}

export const fmt = (v) => (v === null || v === undefined || Number.isNaN(v) ? '' : String(Math.round(v * 1000) / 1000));

export const EASE_OPTIONS = [
  ['ease_in_out', 'Smooth (ease in & out)'], ['linear', 'Even (linear)'], ['ease_in', 'Start slow (ease in)'],
  ['ease_out', 'End slow (ease out)'], ['hold', 'Jump (hold, then change)'],
];

// Collapsible section; which ones are open is remembered across re-renders and reloads.
const openState = (() => { try { return JSON.parse(localStorage.getItem('animator.shotpanel.open') || '{}'); } catch { return {}; } })();
export function section(id, title, hint, body, { open = true, actions = null, cls = 'sp-sec' } = {}) {
  const d = el('details', { class: cls, dataset: { id } });
  d.open = id in openState ? !!openState[id] : open;
  d.addEventListener('toggle', () => {
    openState[id] = d.open;
    try { localStorage.setItem('animator.shotpanel.open', JSON.stringify(openState)); } catch { /* storage unavailable */ }
  });
  d.append(el('summary', {}, el('span', { class: 'sp-sec-t' }, title), hint ? el('span', { class: 'sp-sec-h' }, hint) : null, actions),
    el('div', { class: 'sp-body' }, body));
  return d;
}

// A labelled row: the term in bold, a short plain-language hint under it (also as a tooltip).
export function row(label, hint, ...controls) {
  return el('div', { class: 'sp-row' },
    el('label', { class: 'sp-l', title: hint || '' }, el('span', {}, label), hint ? el('small', {}, hint) : null),
    el('div', { class: 'sp-c' }, controls));
}

export const note = (text) => el('p', { class: 'sp-note' }, text);

// Number input that commits on change (blur or Enter). `key` lets the panel keep focus across re-renders.
export function numInput({ key, value, step = 'any', min, max, onCommit, title, cls = '', width }) {
  const i = el('input', { type: 'number', step, min, max, value: fmt(value), class: `sp-num ${cls}`, title, dataset: { k: key }, style: width ? { width } : null });
  i.addEventListener('input', () => { i.dataset.dirty = '1'; });
  i.addEventListener('change', () => {
    const v = parseFloat(i.value);
    delete i.dataset.dirty;
    if (Number.isFinite(v)) onCommit(v, i);
  });
  return i;
}

export function textInput({ key, value, onCommit, title, placeholder, tag = 'input', rows = 3 }) {
  const i = tag === 'textarea'
    ? el('textarea', { rows, title, placeholder, dataset: { k: key } }, value ?? '')
    : el('input', { type: 'text', value: value ?? '', title, placeholder, dataset: { k: key } });
  i.addEventListener('input', () => { i.dataset.dirty = '1'; });
  i.addEventListener('change', () => { delete i.dataset.dirty; onCommit(i.value, i); });
  return i;
}

export function selectInput({ key, value, options, onCommit, title }) {
  const s = el('select', { title, dataset: { k: key } }, options.map(([v, l]) =>
    el('option', { value: v, selected: String(v) === String(value) }, l)));
  s.addEventListener('change', () => onCommit(s.value, s));
  return s;
}

export function btn(label, onclick, cls = '', title = '') {
  return el('button', { type: 'button', class: cls, title, onclick }, label);
}

// Two-state segmented control: options [[value, label]], get() -> current, set(value).
export function segmented(options, get, set, label) {
  const wrap = el('div', { class: 'sp-seg', role: 'group', 'aria-label': label });
  const paint = () => wrap.querySelectorAll('button').forEach((b) => {
    const on = b.dataset.v === String(get());
    b.classList.toggle('on', on);
    b.setAttribute('aria-pressed', String(on));
  });
  options.forEach(([v, l, t]) => wrap.append(el('button', { type: 'button', dataset: { v }, title: t || '', onclick: () => { set(v); paint(); } }, l)));
  paint();
  return wrap;
}

export function timeLabel(frames, fps) {
  const s = frames / fps;
  return `${Math.round(s * 100) / 100} s`;
}

export async function pngBlob(file) {
  if (file.type === 'image/png') return file;
  const bmp = await createImageBitmap(file);
  const c = document.createElement('canvas');
  c.width = bmp.width; c.height = bmp.height;
  c.getContext('2d').drawImage(bmp, 0, 0);
  return new Promise((res, rej) => c.toBlob((b) => (b ? res(b) : rej(new Error('Could not convert that image to PNG'))), 'image/png'));
}
