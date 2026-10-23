'use strict';
// Where the main window was and how big: remembered in <userData>/window.json, restored only if it is still on a screen.
// Plain Node, no Electron: the caller passes the screens' work areas.
const fs = require('node:fs');
const path = require('node:path');

const MIN = { width: 960, height: 600 };
const FIRST = { width: 1600, height: 1000 };
const ZOOM = [-3, 5];

function load(file) {
  try {
    const raw = JSON.parse(fs.readFileSync(file, 'utf8'));
    const out = {};
    for (const k of ['x', 'y', 'width', 'height']) if (Number.isFinite(raw[k])) out[k] = Math.round(raw[k]);
    if (typeof raw.maximized === 'boolean') out.maximized = raw.maximized;
    if (Number.isFinite(raw.zoom)) out.zoom = Math.min(ZOOM[1], Math.max(ZOOM[0], raw.zoom));
    return out;
  } catch { return {}; }
}

function save(file, state) {
  try {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    const tmp = `${file}.${process.pid}.tmp`;
    fs.writeFileSync(tmp, `${JSON.stringify(state, null, 2)}\n`);
    fs.renameSync(tmp, file);
  } catch (e) { console.error(`window state not saved: ${e.message}`); }
}

const overlap = (a, b) => ({
  w: Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x),
  h: Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y),
});

// The window's opening bounds: what was saved when a good part of it is still on a screen, else a size that fits the
// primary screen, left for the window manager to place. workAreas: [{x, y, width, height}], primary among them.
function fit(saved, workAreas, primary = workAreas[0]) {
  const wa = primary || { x: 0, y: 0, ...FIRST };
  const widest = Math.max(MIN.width, ...workAreas.map((a) => a.width));
  const tallest = Math.max(MIN.height, ...workAreas.map((a) => a.height));
  const size = {
    width: Math.min(widest, Math.max(MIN.width, saved.width ?? Math.min(FIRST.width, wa.width))),
    height: Math.min(tallest, Math.max(MIN.height, saved.height ?? Math.min(FIRST.height, wa.height))),
  };
  const out = { ...size, maximized: !!saved.maximized, zoom: saved.zoom || 0 };
  if (Number.isFinite(saved.x) && Number.isFinite(saved.y)) {
    const rect = { x: saved.x, y: saved.y, ...size };
    const visible = workAreas.some((a) => { const o = overlap(rect, a); return o.w >= Math.min(200, size.width) && o.h >= Math.min(120, size.height); });
    if (visible) { out.x = saved.x; out.y = saved.y; }
  }
  return out;
}

module.exports = { MIN, load, save, fit };
