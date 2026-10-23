'use strict';
// web/js/desktop.js, the page's side of the menu, run against a fake page and a fake studio context. The module is an ES
// module in a .js file, so each test imports a copy of it named .mjs (a fresh copy each time, so its state starts clean).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const menu = require('../../electron/menu.cjs');
const tmpdir = require('./tmpdir.cjs');

const SOURCE = path.join(__dirname, '..', '..', 'web', 'js', 'desktop.js');
const dir = tmpdir('desktop-js');
let copies = 0;

async function load() {
  const file = path.join(dir, `desktop-${copies += 1}.mjs`);
  fs.copyFileSync(SOURCE, file);
  return import(pathToFileURL(file).href);
}

// What the page offers: buttons found by selector (each records its clicks), a key listener, text editing, the URL hash.
// The Shot panel's Export box as web/js/shotpanel-export.js builds it: two segmented controls, a checkbox and two buttons.
// `without` leaves one of them out (Format, Quality, rig, Export, Whole project): a box that is not the one desktop.js knows.
function fakeExportBox(log, without = null) {
  const segment = (group, values) => Object.fromEntries(values.map((v) => [`${group}:${v}`, { click: () => log.clicks.push(`${group}:${v}`) }]));
  const parts = { ...segment('Format', ['mp4', 'png']), ...segment('Quality', ['animatic', 'final']) };
  const buttons = [{ textContent: 'Export', click: () => log.clicks.push('panel Export') },
    { textContent: ' Whole project ', click: () => log.clicks.push('panel Whole project') }].filter((b) => b.textContent.trim() !== without);
  const rig = { checked: false, dispatchEvent: (e) => log.clicks.push(`rig ${rig.checked} ${e.type} ${e.bubbles}`) };
  return {
    querySelectorAll: (sel) => (sel === '.sp-actions button' ? buttons : []),
    querySelector: (sel) => {
      const m = sel.match(/^\.sp-seg\[aria-label="(\w+)"\] button\[data-v="(\w+)"\]$/);
      if (m) return m[1] === without ? null : parts[`${m[1]}:${m[2]}`] || null;
      return sel === '.sp-check input' && without !== 'rig' ? rig : null;
    },
  };
}

function fakePage({ buttons = [], bridge = true, modal = false, exportBox = false, without = null } = {}) {
  const log = { clicks: [], keys: [], execs: [], warnings: [] };
  const els = new Map(buttons.map((sel) => [sel, { click: () => log.clicks.push(sel) }]));
  if (modal) els.set('#modal-root', { children: [{}] });
  else els.set('#modal-root', { children: [] });
  if (exportBox) els.set('.sp-exportbox', fakeExportBox(log, without));
  const store = new Map();
  let hash = '';
  let handler = null;
  const active = { dispatchEvent: (ev) => { log.keys.push(ev); if (page.onKey) page.onKey(ev); return !ev.defaultPrevented; } };
  const page = {
    log, onKey: null, send: (name, args = {}) => handler({ name, args }), hasHandler: () => !!handler,
    get hash() { return hash; }, set hash(h) { hash = h; }, store, active,
  };
  const globals = {
    window: globalThis,
    animatorDesktop: bridge ? { onCommand: (fn) => { assert.equal(handler, null, 'listens once'); handler = fn; return () => {}; } } : undefined,
    document: { querySelector: (sel) => els.get(sel) || null, activeElement: active, body: active, execCommand: (c) => { log.execs.push(c); return true; } },
    location: { get hash() { return hash ? `#${hash}` : ''; }, set hash(h) { hash = String(h).replace(/^#/, ''); } },
    localStorage: { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)) },
    KeyboardEvent: class { constructor(type, init) { Object.assign(this, init, { type, defaultPrevented: false }); } preventDefault() { this.defaultPrevented = true; } },
  };
  for (const [name, value] of Object.entries(globals)) Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });   // Node has its own localStorage and the like
  console.warn = (...a) => log.warnings.push(a.join(' '));
  return page;
}

function fakeContext({ shot = { id: 'sht_1', name: 'Walk' }, project = { id: 'prj_1', name: 'Film' }, answer = null } = {}) {
  const log = { posts: [], forms: [], toasts: [], tabs: [], opened: [], frames: [], emitted: [] };
  const ctx = {
    log,
    state: { overview: { projects: [] }, shot, project, frame: 3, playing: false },
    api: { post: async (route, body) => { log.posts.push([route, body]); return { id: 'exp_1' }; } },
    form: async (title, fields, label) => { log.forms.push({ title, fields, label }); return answer; },
    toast: (message, kind) => log.toasts.push([message, kind]),
    showTab: (area, tab) => log.tabs.push([area, tab]),
    openProject: async (id) => { log.opened.push(id); },
    setFrame: (f) => { log.frames.push(f); ctx.state.frame = f; },
    emit: (name, value) => log.emitted.push([name, value]),
  };
  return ctx;
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 10));

test('does nothing outside the desktop app', async () => {
  const page = fakePage({ bridge: false });
  const mod = await load();
  mod.mount(fakeContext());
  assert.equal(page.hasHandler(), false);
});

test('every command the menu can send has a handler', async () => {
  const page = fakePage({ buttons: ['#new-project', '#new-shot', '#settings-open'] });
  const mod = await load();
  const ctx = fakeContext({ answer: { format: 'mp4', mode: 'final', rig: false } });
  mod.mount(ctx);
  for (const name of menu.PAGE_COMMANDS) page.send(name, name === 'workspace' ? { ws: 'prop' } : name === 'openProject' ? { id: 'prj_2' } : {});
  await settle();
  assert.deepEqual(page.log.warnings, []);
  assert.deepEqual(ctx.log.toasts.filter((t) => t[1] === 'error'), []);
});

test('an unknown command is noted, not run', async () => {
  const page = fakePage();
  const ctx = fakeContext();
  (await load()).mount(ctx);
  for (const name of ['formatDisk', 'toString', 'constructor', '__proto__']) page.send(name);
  await settle();
  assert.deepEqual(page.log.warnings.map((w) => w.replace('desktop: no such command ', '')), ['formatDisk', 'toString', 'constructor', '__proto__']);
  assert.deepEqual(ctx.log.toasts, []);
});

test('the top bar commands press the top bar buttons', async () => {
  const page = fakePage({ buttons: ['#new-project', '#new-shot', '#settings-open'] });
  (await load()).mount(fakeContext());
  page.send('newProject');
  page.send('newShot');
  page.send('settings');
  await settle();
  assert.deepEqual(page.log.clicks, ['#new-project', '#new-shot', '#settings-open']);
});

test('a dialog that is already open is not stacked on', async () => {
  const page = fakePage({ buttons: ['#new-project', '#new-shot', '#settings-open'], modal: true });
  const ctx = fakeContext({ answer: { format: 'mp4', mode: 'final', rig: false } });
  (await load()).mount(ctx);
  for (const name of ['newProject', 'newShot', 'settings', 'exportShot', 'exportProject']) page.send(name);
  await settle();
  assert.deepEqual([page.log.clicks, ctx.log.forms], [[], []]);
});

test('a control that is missing is reported, not ignored', async () => {
  const page = fakePage();
  const ctx = fakeContext();
  (await load()).mount(ctx);
  page.send('newProject');
  await settle();
  assert.deepEqual(ctx.log.toasts, [['That control is not on the page', 'error']]);
});

test('Open Project opens that project', async () => {
  const page = fakePage();
  const ctx = fakeContext();
  (await load()).mount(ctx);
  page.send('openProject', { id: 'prj_7' });
  page.send('openProject', {});
  await settle();
  assert.deepEqual(ctx.log.opened, ['prj_7']);
});

test('a command that comes before the studio has loaded waits for it', async () => {
  const page = fakePage({ buttons: ['#new-project'] });
  const ctx = fakeContext();
  ctx.state.overview = null;
  (await load()).mount(ctx);
  page.send('newProject');
  await new Promise((resolve) => setTimeout(resolve, 250));
  assert.deepEqual(page.log.clicks, []);
  ctx.state.overview = {};
  await new Promise((resolve) => setTimeout(resolve, 250));
  assert.deepEqual(page.log.clicks, ['#new-project']);
});

test('workspaces are chosen through the URL hash', async () => {
  const page = fakePage();
  const ctx = fakeContext();
  (await load()).mount(ctx);
  page.hash = 'shot=sht_1&f=4&ws=character&asset=ast_9';
  page.send('workspace', { ws: 'prop' });
  await settle();
  assert.deepEqual(new URLSearchParams(page.hash).toString(), 'shot=sht_1&f=4&ws=prop', 'the open asset belongs to the old workspace; the rest stays');

  page.hash = '';
  page.send('workspace', { ws: 'studio' });
  await settle();
  assert.equal(page.hash, '', 'no workspace in the hash means the studio already');

  page.hash = 'ws=outfit&asset=ast_2';
  page.send('workspace', { ws: 'outfit' });
  await settle();
  assert.equal(page.hash, 'ws=outfit&asset=ast_2', 'choosing the workspace you are in changes nothing');

  for (const ws of ['studio', 'script', 'character', 'outfit', 'accessory', 'prop', 'environment']) {
    page.hash = '';
    page.send('workspace', { ws });
    await settle();
    if (ws !== 'studio') assert.equal(page.hash, `ws=${ws}`);
  }
  page.send('workspace', { ws: 'attic' });
  await settle();
  assert.deepEqual(ctx.log.toasts, [['There is no workspace called attic', 'error']]);
  assert.deepEqual(menu.WORKSPACES.map(([id]) => id), ['studio', 'script', 'character', 'outfit', 'accessory', 'prop', 'environment'], 'the menu offers the same workspaces');
});

test('playback uses the timeline buttons, and the context when they are not there', async () => {
  const buttons = ['.tl-transport .tl-btn.play', '.tl-transport button[aria-label^="Back one frame"]', '.tl-transport button[aria-label^="Forward one frame"]'];
  let page = fakePage({ buttons });
  let ctx = fakeContext();
  (await load()).mount(ctx);
  for (const name of ['play', 'prevFrame', 'nextFrame', 'firstFrame', 'lastFrame']) page.send(name);
  await settle();
  assert.deepEqual(page.log.clicks, buttons);
  assert.deepEqual(ctx.log.frames, [0, 1e9]);

  page = fakePage();
  ctx = fakeContext();
  (await load()).mount(ctx);
  page.send('play');
  page.send('nextFrame');
  page.send('prevFrame');
  await settle();
  assert.deepEqual(ctx.log.frames, [4, 3]);
  assert.deepEqual(ctx.log.emitted, [['playing', true]]);
  assert.equal(ctx.state.playing, false, 'stepping stops playback');

  ctx = fakeContext({ shot: null });
  page = fakePage();
  (await load()).mount(ctx);
  page.send('play');
  await settle();
  assert.deepEqual(ctx.log.emitted, [], 'nothing to play without a shot');
});

test('Undo and Redo go to whatever keeps history, then to the text box', async () => {
  const page = fakePage();
  (await load()).mount(fakeContext());
  page.send('undo');
  page.send('redo');
  await settle();
  assert.deepEqual(page.log.keys.map((k) => [k.type, k.key, k.ctrlKey, k.shiftKey, k.bubbles]), [['keydown', 'z', true, false, true], ['keydown', 'z', true, true, true]]);
  assert.deepEqual(page.log.execs, ['undo', 'redo']);

  page.onKey = (ev) => ev.preventDefault();   // an editor with its own history takes the key
  page.send('undo');
  await settle();
  assert.deepEqual(page.log.execs, ['undo', 'redo']);
});

test('Export Shot asks, remembers, and starts the export the Shot panel would', async () => {
  const page = fakePage();
  page.store.set('animator.export', JSON.stringify({ format: 'png', mode: 'animatic', rig: true }));
  const ctx = fakeContext({ answer: { format: 'mp4', mode: 'final', rig: false } });
  (await load()).mount(ctx);
  page.send('exportShot');
  await settle();
  const form = ctx.log.forms[0];
  assert.equal(form.title, 'Export “Walk”');
  assert.deepEqual(form.fields.map((f) => [f.name, f.type, f.value]), [['format', 'select', 'png'], ['mode', 'select', 'animatic'], ['rig', 'checkbox', true]]);
  assert.deepEqual(ctx.log.posts, [['/api/shots/sht_1/export', { format: 'mp4', mode: 'final', rig: 0 }]]);
  assert.deepEqual(JSON.parse(page.store.get('animator.export')), { format: 'mp4', mode: 'final', rig: false });
  assert.deepEqual(ctx.log.tabs, [['left', 'shot']]);
  assert.equal(ctx.log.toasts[0][1], 'ok');

  ctx.log.posts.length = 0;
  ctx.form = async () => ({ format: 'png', mode: 'animatic', rig: true });
  page.send('exportShot');
  await settle();
  assert.deepEqual(ctx.log.posts, [['/api/shots/sht_1/export', { format: 'png', mode: 'animatic', rig: 0.65 }]]);
});

test('with the Shot panel on the page, an export is started through its own controls', async () => {
  const page = fakePage({ exportBox: true });
  const ctx = fakeContext({ answer: { format: 'png', mode: 'animatic', rig: true } });
  (await load()).mount(ctx);
  page.send('exportShot');
  await settle();
  assert.deepEqual(page.log.clicks, ['Format:png', 'Quality:animatic', 'rig true change true', 'panel Export']);
  assert.deepEqual([ctx.log.posts, ctx.log.toasts, ctx.log.tabs], [[], [], [['left', 'shot']]], 'the panel does the rest: the request, the toast, the progress list');

  page.log.clicks.length = 0;
  ctx.form = async () => ({ format: 'mp4', mode: 'final', rig: false });
  page.send('exportShot');
  await settle();
  assert.deepEqual(page.log.clicks, ['Format:mp4', 'Quality:final', 'rig false change true', 'panel Export'], 'the rig box is unchecked');
  page.log.clicks.length = 0;
  page.send('exportShot');
  await settle();
  assert.deepEqual(page.log.clicks, ['Format:mp4', 'Quality:final', 'panel Export'], 'a box that already says it is left as it is');

  page.log.clicks.length = 0;
  ctx.form = async () => ({ mode: 'animatic' });
  page.send('exportProject');
  await settle();
  assert.deepEqual(page.log.clicks, ['Quality:animatic', 'panel Whole project']);
  assert.deepEqual(ctx.log.posts, []);
});

test('a Shot panel that is not the one desktop.js knows is left alone, and the API is used', async () => {
  for (const without of ['Format', 'Quality', 'rig', 'Export']) {
    const page = fakePage({ exportBox: true, without });
    const ctx = fakeContext({ answer: { format: 'png', mode: 'animatic', rig: true } });
    (await load()).mount(ctx);
    page.send('exportShot');
    await settle();
    assert.deepEqual(page.log.clicks, [], `${without} is missing: nothing was touched`);
    assert.deepEqual(ctx.log.posts, [['/api/shots/sht_1/export', { format: 'png', mode: 'animatic', rig: 0.65 }]], without);
  }
  const page = fakePage({ exportBox: true, without: 'Whole project' });
  const ctx = fakeContext({ answer: { mode: 'animatic' } });
  (await load()).mount(ctx);
  page.send('exportProject');
  await settle();
  assert.deepEqual([page.log.clicks, ctx.log.posts], [[], [['/api/projects/prj_1/export', { mode: 'animatic' }]]]);
});

test('Export Shot does nothing when cancelled, and says what is missing', async () => {
  let page = fakePage();
  let ctx = fakeContext({ answer: null });
  (await load()).mount(ctx);
  page.send('exportShot');
  await settle();
  assert.deepEqual([ctx.log.posts, ctx.log.tabs, ctx.log.toasts], [[], [], []]);

  page = fakePage();
  ctx = fakeContext({ shot: null });
  (await load()).mount(ctx);
  page.send('exportShot');
  await settle();
  assert.deepEqual(ctx.log.toasts, [['Open a shot first', 'warn']]);
});

test('Export Project asks for the quality and exports every shot', async () => {
  const page = fakePage();
  const ctx = fakeContext({ answer: { mode: 'animatic' } });
  (await load()).mount(ctx);
  page.send('exportProject');
  await settle();
  assert.equal(ctx.log.forms[0].title, 'Export “Film”');
  assert.deepEqual(ctx.log.forms[0].fields.map((f) => f.name), ['mode']);
  assert.deepEqual(ctx.log.posts, [['/api/projects/prj_1/export', { mode: 'animatic' }]]);
  assert.equal(JSON.parse(page.store.get('animator.export')).mode, 'animatic');
  assert.deepEqual(ctx.log.tabs, [['left', 'shot']]);

  const none = fakeContext({ project: null });
  const empty = fakePage();
  (await load()).mount(none);
  empty.send('exportProject');
  await settle();
  assert.deepEqual(none.log.toasts, [['Open a project first', 'warn']]);
});
