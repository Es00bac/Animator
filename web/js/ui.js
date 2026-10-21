// Small DOM helpers shared by every module.

// el('div', {class: 'x', onclick: fn, dataset: {id: 1}}, child, 'text', [children])
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === false || v === null || v === undefined) continue;
    if (k === 'class') node.className = v;
    else if (k === 'style' && typeof v === 'object') Object.assign(node.style, v);
    else if (k === 'dataset') Object.assign(node.dataset, v);
    else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2), v);
    else if (k === 'html') node.innerHTML = v;
    else if (v === true) node.setAttribute(k, '');
    else node.setAttribute(k, v);
  }
  const add = (c) => {
    if (c === null || c === undefined || c === false) return;
    if (Array.isArray(c)) c.forEach(add);
    else node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  };
  children.forEach(add);
  return node;
}

export function toast(message, kind = 'info', ms = 3500) {
  const box = el('div', { class: `toast ${kind}` }, message);
  document.getElementById('toasts').append(box);
  setTimeout(() => box.remove(), ms);
}

// modal(title, bodyNode, buttons=[{label, value, primary}]) -> Promise<value|null>
export function modal(title, body, buttons = [{ label: 'Close', value: null }]) {
  return new Promise((resolve) => {
    const root = document.getElementById('modal-root');
    const close = (v) => { wrap.remove(); resolve(v); };
    const wrap = el('div', { class: 'modal-wrap', onclick: (e) => { if (e.target === wrap) close(null); } },
      el('div', { class: 'modal', role: 'dialog' },
        el('h2', {}, title),
        el('div', { class: 'modal-body' }, body),
        el('div', { class: 'modal-actions' }, buttons.map((b) =>
          el('button', { class: b.primary ? 'primary' : 'ghost', onclick: () => close(typeof b.value === 'function' ? b.value() : b.value) }, b.label)))));
    root.append(wrap);
    const first = wrap.querySelector('input, textarea, select');
    if (first) first.focus();
  });
}

// form(title, fields) -> Promise<object|null>. field: {name, label, type, value, options, placeholder, required}
export async function form(title, fields, submitLabel = 'Save') {
  const inputs = {};
  const body = el('div', { class: 'form' }, fields.map((f) => {
    let input;
    if (f.type === 'textarea') input = el('textarea', { rows: f.rows || 3, placeholder: f.placeholder || '' }, f.value ?? '');
    else if (f.type === 'select') input = el('select', {}, (f.options || []).map((o) => {
      const [v, l] = Array.isArray(o) ? o : [o, o];
      return el('option', { value: v, selected: String(v) === String(f.value) }, l);
    }));
    else if (f.type === 'checkbox') input = el('input', { type: 'checkbox', checked: !!f.value });
    else input = el('input', { type: f.type || 'text', value: f.value ?? '', placeholder: f.placeholder || '', step: f.step || 'any' });
    inputs[f.name] = input;
    return el('label', { class: 'field' }, el('span', {}, f.label || f.name), input, f.help ? el('small', {}, f.help) : null);
  }));
  const read = () => {
    const out = {};
    for (const f of fields) {
      const i = inputs[f.name];
      out[f.name] = f.type === 'checkbox' ? i.checked : i.value;
      if (f.required && !String(out[f.name]).trim()) { toast(`${f.label || f.name} is required`, 'warn'); return undefined; }
    }
    return out;
  };
  while (true) {
    const v = await modal(title, body, [{ label: 'Cancel', value: null }, { label: submitLabel, primary: true, value: read }]);
    if (v !== undefined) return v;
  }
}

export function timeAgo(ts) {
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return `${Math.round(s)}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return new Date(ts * 1000).toLocaleDateString();
}

// Status colors for jobs and drawings, shared by timeline, review and activity.
export const STATUS_LABEL = {
  planned: 'Planned', waiting: 'Waiting', queued: 'Queued', running: 'Drawing', review: 'Needs review',
  approved: 'Approved', rejected: 'Rejected', failed: 'Failed', cancelled: 'Cancelled',
};
