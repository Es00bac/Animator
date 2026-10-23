// Floating bits of the timeline: hover tooltip, context menu and the legend popover.
// They live on <body> so the timeline's own clipping never cuts them off.
import { el } from './ui.js';

let tip = null;
export function showTip(info, x, y) {
  if (!info) { hideTip(); return; }
  if (!tip) { tip = el('div', { class: 'tl-tip', role: 'tooltip' }); document.body.append(tip); }
  tip.replaceChildren(el('b', {}, info.title), ...info.lines.map((l) => el('div', {}, l)));
  tip.style.display = 'block';
  const w = tip.offsetWidth, h = tip.offsetHeight;
  tip.style.left = `${Math.max(6, Math.min(innerWidth - w - 6, x + 14))}px`;
  tip.style.top = `${y - h - 12 < 6 ? y + 18 : y - h - 12}px`;
}
export function hideTip() { if (tip) tip.style.display = 'none'; }

let menu = null, menuOff = null;
export function closeMenu() {
  if (menu) { menu.remove(); menu = null; }
  if (menuOff) { menuOff(); menuOff = null; }
}

// items: [{label, hint, run, disabled, color}], {sep: true} or {note: 'text'} (a paragraph that explains the choices below it). color puts
// a dot of that colour before the label (the cameras of a scene).
export function showMenu(items, x, y, title) {
  closeMenu(); hideTip();
  menu = el('div', { class: 'tl-menu', role: 'menu' },
    title ? el('div', { class: 'tl-menu-title' }, title) : null,
    items.map((it) => (it.sep ? el('div', { class: 'tl-menu-sep' }) : it.note ? el('div', { class: 'tl-menu-note' }, it.note)
      : el('button', { type: 'button', class: `tl-menu-item${it.color ? ' dot' : ''}`, role: 'menuitem', disabled: !!it.disabled, onclick: () => { closeMenu(); it.run?.(); } },
        it.color ? el('i', { class: 'tl-menu-dot', style: { background: it.color } }) : null, el('span', {}, it.label), it.hint ? el('em', {}, it.hint) : null))));
  document.body.append(menu);
  const w = menu.offsetWidth, h = menu.offsetHeight;
  menu.style.left = `${Math.max(6, Math.min(innerWidth - w - 6, x))}px`;
  menu.style.top = `${Math.max(6, y + h > innerHeight - 6 ? y - h : y)}px`;
  const away = (e) => { if (!menu?.contains(e.target)) closeMenu(); };
  const esc = (e) => { if (e.key === 'Escape') closeMenu(); };
  setTimeout(() => { document.addEventListener('pointerdown', away, true); document.addEventListener('keydown', esc, true); window.addEventListener('blur', closeMenu); }, 0);
  menuOff = () => { document.removeEventListener('pointerdown', away, true); document.removeEventListener('keydown', esc, true); window.removeEventListener('blur', closeMenu); };
}

// A small panel anchored above a button; closes on any outside click. cls: extra class names, e.g. 'wide'.
let pop = null;
export function togglePopover(node, anchor, cls = '') {
  if (pop) { const same = pop.node === node; pop.close(); if (same) return; }
  const box = el('div', { class: `tl-pop ${cls}`.trim() }, node);
  document.body.append(box);
  const r = anchor.getBoundingClientRect();
  const w = box.offsetWidth, h = box.offsetHeight;
  box.style.left = `${Math.max(6, Math.min(innerWidth - w - 6, r.right - w))}px`;
  box.style.top = `${Math.max(6, r.top - h - 8)}px`;
  const away = (e) => { if (!box.contains(e.target) && !anchor.contains(e.target)) close(); };
  const esc = (e) => { if (e.key === 'Escape') close(); };
  const close = () => { box.remove(); document.removeEventListener('pointerdown', away, true); document.removeEventListener('keydown', esc, true); pop = null; };
  setTimeout(() => { document.addEventListener('pointerdown', away, true); document.addEventListener('keydown', esc, true); }, 0);
  pop = { node, close };
}
