// The layers palette of the Composite tab: the shot's layers, top (in front) first, each with a thumbnail, a visibility toggle and
// a lock. Click a row to select that layer everywhere (the same selection the timeline and the Shot tab use), drag a row to change
// the stacking order. It docks beside the picture or floats over it; where it sits is remembered in this browser.
// A lock is only a convenience of this browser (layer-lock.js): a locked layer cannot be picked or moved on the picture.
import { el } from './ui.js';
import { icon } from './stage-icons.js';
import { createTimelineActions } from './timeline-actions.js';
import { drawingIndex } from './compositor.js';
import { exposure } from './rig3d.js';
import { isLocked, setLocked, onLockChange } from './layer-lock.js';

const KIND = { background: 'Background', cel: 'Drawings', vector: 'Shapes', image: 'Image', guide: 'Guide' };
const DRAG_AT = 5;   // pointer travel (px) before a press on a row becomes a reorder
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const store = {
  get(k, d) { try { const v = localStorage.getItem(`animator.stage.lp.${k}`); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(`animator.stage.lp.${k}`, JSON.stringify(v)); } catch { /* storage unavailable */ } },
};

export function createPalette(ctx) {
  const act = createTimelineActions(ctx);
  const subs = new Set();
  let shown = store.get('shown', true) !== false, floating = store.get('float', false) === true;
  let pos = store.get('pos', { x: 12, y: 12 });
  if (!pos || !Number.isFinite(pos.x) || !Number.isFinite(pos.y)) pos = { x: 12, y: 12 };
  let sig = '', dragging = false, pending = false, swallow = false;

  // ---- DOM ------------------------------------------------------------------------------------------------
  const count = el('em', { class: 'lp-count' });
  const hb = (name, title, onclick) => el('button', { type: 'button', class: 'lp-hb', title, 'aria-label': title, onclick }, icon(name, 14));
  const modeBtn = hb('float', '', () => setFloating(!floating));
  const head = el('header', { class: 'lp-head' }, el('span', { class: 'lp-title' }, icon('layers', 14), 'Layers', count), modeBtn,
    hb('x', 'Hide the layers palette (the Layers button in the toolbar brings it back)', () => setShown(false)));
  const drop = el('div', { class: 'lp-drop', hidden: true });
  const list = el('div', { class: 'lp-list', role: 'listbox', 'aria-label': 'Layers, front to back' }, drop);
  const foot = el('div', { class: 'lp-foot' }, 'The top of the list is in front. Click a layer on the picture to select it; drag a row to reorder.');
  const root = el('aside', { class: 'stg-lp', 'aria-label': 'Layers palette' }, head, list, foot);

  // ---- Where it sits ------------------------------------------------------------------------------------------
  function applyPos() {
    if (!floating) { root.style.left = root.style.top = ''; return; }
    const par = root.parentElement;
    if (!par || !par.clientWidth) return;   // the Composite tab is not showing: keep where it was
    const maxX = par.clientWidth - root.offsetWidth - 4, maxY = par.clientHeight - root.offsetHeight - 4;
    root.style.left = `${clamp(pos.x, 4, Math.max(4, maxX))}px`;
    root.style.top = `${clamp(pos.y, 4, Math.max(4, maxY))}px`;
  }
  function paintMode() {
    root.classList.toggle('float', floating);
    modeBtn.replaceChildren(icon(floating ? 'dock' : 'float', 14));
    const t = floating ? 'Dock the palette beside the picture' : 'Float the palette over the picture (drag its title to move it)';
    modeBtn.title = t; modeBtn.setAttribute('aria-label', t);
    root.hidden = !shown;
    applyPos();
  }
  function setFloating(on) { floating = !!on; store.set('float', floating); paintMode(); subs.forEach((fn) => fn()); }
  function setShown(on) { shown = !!on; store.set('shown', shown); paintMode(); subs.forEach((fn) => fn()); if (shown) sync(); }

  head.addEventListener('pointerdown', (e) => {
    if (!floating || e.button !== 0 || e.target.closest('button')) return;
    const from = { x: e.clientX, y: e.clientY, px: pos.x, py: pos.y };
    head.setPointerCapture(e.pointerId);
    head.classList.add('moving');
    const move = (ev) => { pos = { x: from.px + ev.clientX - from.x, y: from.py + ev.clientY - from.y }; applyPos(); };
    const up = () => {
      head.classList.remove('moving');
      head.removeEventListener('pointermove', move); head.removeEventListener('pointerup', up); head.removeEventListener('pointercancel', up);
      pos = { x: parseFloat(root.style.left) || pos.x, y: parseFloat(root.style.top) || pos.y };
      store.set('pos', pos);
    };
    head.addEventListener('pointermove', move); head.addEventListener('pointerup', up); head.addEventListener('pointercancel', up);
  });
  window.addEventListener('resize', applyPos);

  // ---- Rows -------------------------------------------------------------------------------------------------------
  const approved = (id) => (ctx.state.drawings || []).filter((d) => d.layer_id === id && d.blob).length;
  // The picture on a row: a still layer's image, a drawing layer's drawing at the playhead, else nothing (the kind icon shows).
  function thumbOf(l) {
    if (l.kind === 'cel') {
      const idx = drawingIndex(ctx.state.drawings).get(l.id);
      const ef = idx ? exposure(idx.frames, ctx.state.frame, l.cycle) : null;
      return ef == null ? null : idx.byFrame.get(ef)?.blob || null;
    }
    return l.matte ? null : l.blob || null;
  }
  function subOf(l) {
    if (l.kind === 'cel') { const n = approved(l.id); return `${l.part ? `${l.part} · ` : ''}${n} drawing${n === 1 ? '' : 's'}`; }   // (a character split into cels: body, head, eyes, mouth)
    if (l.title) return `Title · ${l.title.template.replace(/_/g, ' ')}`;
    if (l.kind === 'vector') { const n = (l.shapes || []).length; return `${n} shape${n === 1 ? '' : 's'}`; }
    if (l.matte) return 'Holdout';
    if (l.projection) return `${KIND[l.kind] || l.kind} · mapped`;
    return KIND[l.kind] || l.kind;
  }
  const thumbBox = (l, blob) => el('span', { class: `lp-thumb checker k-${l.kind}`, dataset: { blob: blob || '' } },
    blob ? el('img', { src: `/blobs/${blob}.png`, alt: '', draggable: 'false', decoding: 'async' }) : icon(l.title ? 'title' : l.kind === 'cel' ? 'cel' : (l.kind in KIND ? l.kind : 'image'), 16));

  const select = (l) => {
    if (ctx.state.selection.layerId !== l.id) ctx.select('layerId', l.id);
    if (l.cast_id && ctx.state.selection.castId !== l.cast_id) ctx.select('castId', l.cast_id);
  };

  function rowEl(l, shot) {
    const hidden = l.visible === false, locked = isLocked(shot.id, l.id), sel = ctx.state.selection.layerId === l.id;
    const toggle = (name, on, title, onclick, cls) => el('button', {
      type: 'button', class: `lp-btn ${cls}${on ? ' on' : ''}`, title, 'aria-label': title, 'aria-pressed': String(on),
      onpointerdown: (e) => e.stopPropagation(), onclick: (e) => { e.stopPropagation(); onclick(); },
    }, icon(name, 14));
    const row = el('div', {
      class: `lp-row${sel ? ' sel' : ''}${hidden ? ' off' : ''}${locked ? ' locked' : ''}`, role: 'option', tabindex: '0', 'aria-selected': String(sel),
      dataset: { id: l.id }, title: `${l.name} — click to select, drag to reorder`,
      onclick: () => { if (!swallow) select(l); },
      onpointerdown: (e) => startReorder(e, row, l),
      onkeydown: (e) => {
        if (e.target !== row) return;
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); select(l); }
        else if (e.altKey && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) { e.preventDefault(); nudge(l.id, e.key === 'ArrowUp' ? -1 : 1); }
      },
    }, thumbBox(l, thumbOf(l)),
    el('span', { class: 'lp-text' }, el('span', { class: 'lp-name' }, l.name), el('em', { class: 'lp-sub' }, subOf(l))),
    toggle(locked ? 'lock' : 'unlock', locked, locked ? 'Locked: it cannot be picked or moved on the picture. Click to unlock.' : 'Lock this layer so it cannot be picked or moved on the picture (this browser only)',
      () => setLocked(shot.id, l.id, !locked), 'lp-lock'),
    toggle(hidden ? 'eyeoff' : 'eye', hidden, hidden ? 'Show this layer' : 'Hide this layer', () => act.setVisible(l, hidden), 'lp-eye'));
    return row;
  }

  function rebuild(shot) {
    const focus = list.contains(document.activeElement) ? document.activeElement.dataset?.id : null;
    const rows = [...shot.layers].reverse().map((l) => rowEl(l, shot));
    list.replaceChildren(drop, ...(rows.length ? rows : [el('div', { class: 'lp-empty' }, 'No layers yet.')]));
    if (focus) list.querySelector(`[data-id="${CSS.escape(focus)}"]`)?.focus({ preventScroll: true });
    const sel = list.querySelector('.lp-row.sel');
    if (sel && list.scrollHeight > list.clientHeight) sel.scrollIntoView({ block: 'nearest' });
  }

  // Refresh: rebuild the rows when the layers, the selection or a lock changed; otherwise only swap thumbnails (they follow the playhead).
  function sync() {
    if (!shown) return;
    const shot = ctx.state.shot;
    if (!shot) {
      sig = '';
      count.textContent = '';
      list.replaceChildren(drop, el('div', { class: 'lp-empty' }, 'Open a shot to see its layers.'));
      return;
    }
    if (dragging) { pending = true; return; }
    const s = JSON.stringify([shot.id, ctx.state.selection.layerId, shot.layers.map((l) => [l.id, l.name, l.kind, l.visible !== false, l.cast_id || 0, l.part || 0, isLocked(shot.id, l.id),
      l.kind === 'cel' ? approved(l.id) : (l.shapes || []).length, !!l.matte, !!l.projection])]);
    count.textContent = String(shot.layers.length);
    if (s !== sig) { sig = s; rebuild(shot); applyPos(); return; }
    for (const row of list.querySelectorAll('.lp-row')) {
      const l = shot.layers.find((x) => x.id === row.dataset.id);
      const box = row.querySelector('.lp-thumb');
      if (!l || !box) continue;
      const blob = thumbOf(l) || '';
      if (box.dataset.blob !== blob) box.replaceWith(thumbBox(l, blob));
    }
  }

  // ---- Reorder ----------------------------------------------------------------------------------------------------
  // The studio keeps layers back to front; the list shows them front to back. `slot` is where the dragged row lands among the
  // other rows, counted from the top; the studio wants the index in the list without the layer, counted from the back.
  async function reorder(id, slot) {
    const shot = ctx.state.shot;
    if (!shot) return;
    const arr = shot.layers, cur = arr.findIndex((l) => l.id === id);
    const target = clamp(arr.length - 1 - slot, 0, arr.length - 1);
    if (cur < 0 || target === cur) return;
    const [m] = arr.splice(cur, 1);
    arr.splice(target, 0, m);
    ctx.emit('shot', shot);   // the new order shows at once; the studio's answer follows
    try {
      await ctx.api.patch(`/api/shots/${shot.id}/layers/${id}`, { index: target });
      await ctx.refresh('shot');
    } catch (e) {
      ctx.toast(e.message || String(e), 'error');
      await ctx.refresh('shot');
    }
  }
  const nudge = (id, dir) => {   // dir -1 = toward the front
    const shot = ctx.state.shot;
    const i = shot ? [...shot.layers].reverse().findIndex((l) => l.id === id) : -1;
    if (i >= 0 && i + dir >= 0 && i + dir < shot.layers.length) reorder(id, i + dir);
  };

  function startReorder(e, row, layer) {
    if (e.button !== 0 || e.target.closest('button')) return;
    const y0 = e.clientY, pid = e.pointerId;
    let on = false, slot = 0;
    const others = () => [...list.querySelectorAll('.lp-row')].filter((r) => r !== row);
    const aim = (clientY) => {
      const rest = others();
      slot = rest.filter((r) => { const b = r.getBoundingClientRect(); return clientY > b.top + b.height / 2; }).length;
      const lr = list.getBoundingClientRect();
      let y = 0;
      if (rest.length) y = slot === 0 ? rest[0].getBoundingClientRect().top - lr.top + list.scrollTop - 1 : rest[slot - 1].getBoundingClientRect().bottom - lr.top + list.scrollTop + 1;
      drop.style.top = `${y}px`;
    };
    const move = (ev) => {
      if (ev.pointerId !== pid) return;
      if (!on) {
        if (Math.abs(ev.clientY - y0) < DRAG_AT) return;
        on = true; dragging = true;
        row.classList.add('dragging'); list.classList.add('reordering'); drop.hidden = false;
      }
      const lr = list.getBoundingClientRect();
      if (ev.clientY < lr.top + 14) list.scrollTop -= 10; else if (ev.clientY > lr.bottom - 14) list.scrollTop += 10;
      aim(ev.clientY);
    };
    const end = (ev) => {
      if (ev.pointerId !== pid) return;
      window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', end); window.removeEventListener('pointercancel', end);
      if (!on) return;
      row.classList.remove('dragging'); list.classList.remove('reordering'); drop.hidden = true;
      dragging = false;
      swallow = true; setTimeout(() => { swallow = false; }, 0);   // the click that ends a drag is not a selection
      if (ev.type === 'pointerup') reorder(layer.id, slot);
      if (pending) { pending = false; sync(); }
    };
    window.addEventListener('pointermove', move); window.addEventListener('pointerup', end); window.addEventListener('pointercancel', end);
  }

  onLockChange(() => sync());
  paintMode();
  return {
    root, sync, setShown, toggle: () => setShown(!shown), setFloating, place: applyPos, get shown() { return shown; }, get floating() { return floating; },
    onChange(fn) { subs.add(fn); },
  };
}
