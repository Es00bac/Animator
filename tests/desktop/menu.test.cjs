'use strict';
// electron/menu.cjs: the menu's shape, its accelerators, and what each item asks for.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const menu = require('../../electron/menu.cjs');

const HELP = fs.readFileSync(path.join(__dirname, '..', '..', 'electron', 'help.html'), 'utf8');

function make(options = {}) {
  const calls = [];
  const act = Object.fromEntries(menu.ACTIONS.map((name) => [name, (...args) => calls.push(['act', name, ...args])]));
  const send = (name, args) => calls.push(['send', name, args]);
  return { template: menu.build({ send, act, ...options }), calls };
}

const find = (items, ...labels) => labels.reduce((level, label) => {
  const found = level.submenu.find((i) => i.label === label);
  assert.ok(found, `menu item ${label}`);
  return found;
}, { submenu: items });

function leaves(items, out = []) {
  for (const i of items) { if (i.submenu) leaves(i.submenu, out); else if (i.type !== 'separator') out.push(i); }
  return out;
}

test('the menus, in order', () => {
  const { template } = make({ projects: [{ id: 'a', name: 'A' }] });
  const names = (items) => items.filter((i) => i.type !== 'separator').map((i) => i.label);
  assert.deepEqual(names(template), ['File', 'Edit', 'View', 'Playback', 'Window', 'Help']);
  assert.deepEqual(names(find(template, 'File').submenu), ['New Project…', 'New Shot…', 'Open Project', 'Export Shot…', 'Export Project…',
    'Open Data Folder', 'Settings…', 'Close Window', 'Quit']);
  assert.deepEqual(names(find(template, 'Edit').submenu), ['Undo', 'Redo', 'Cut', 'Copy', 'Paste', 'Select All']);
  assert.deepEqual(names(find(template, 'View').submenu), ['Studio', 'Script', 'Characters', 'Outfits', 'Accessories', 'Props', 'Environments',
    'Watch Window', 'Reload', 'Actual Size', 'Zoom In', 'Zoom Out', 'Toggle Full Screen', 'Developer Tools']);
  assert.deepEqual(names(find(template, 'Playback').submenu), ['Play/Pause', 'Previous Frame', 'Next Frame', 'First Frame', 'Last Frame']);
  assert.deepEqual(names(find(template, 'Window').submenu), ['Minimize', 'Close']);
  assert.deepEqual(names(find(template, 'Help').submenu), ['How Animator Works', 'Keyboard Shortcuts', 'About Animator']);
});

test('every item acts, and what it sends is something the page handles', () => {
  const { template, calls } = make({ projects: [{ id: 'prj_1', name: 'One' }] });
  const items = leaves(template).filter((i) => i.enabled !== false);
  for (const i of items) assert.equal(typeof i.click, 'function', i.label);
  for (const i of items) i.click();
  const sent = calls.filter((c) => c[0] === 'send').map((c) => c[1]);
  for (const name of sent) assert.ok(menu.PAGE_COMMANDS.includes(name), `${name} is a page command`);
  assert.deepEqual([...new Set(sent)].sort(), [...menu.PAGE_COMMANDS].sort(), 'every page command can be reached from the menu');
  const acts = calls.filter((c) => c[0] === 'act').map((c) => c[1]);
  assert.deepEqual([...new Set(acts)].sort(), [...menu.ACTIONS].sort(), 'every window action can be reached from the menu');
  assert.deepEqual(calls.filter((c) => c[1] === 'help').map((c) => c[2]), ['how', 'keys']);
});

test('what the commands carry', () => {
  const { template, calls } = make({ projects: [{ id: 'prj_9', name: 'Nine' }] });
  find(template, 'File', 'Open Project', 'Nine').click();
  find(template, 'View', 'Props').click();
  find(template, 'View', 'Environments').click();
  assert.deepEqual(calls, [['send', 'openProject', { id: 'prj_9' }], ['send', 'workspace', { ws: 'prop' }], ['send', 'workspace', { ws: 'environment' }]]);
});

test('the workspace radio items show the current workspace', () => {
  for (const [ws, label] of menu.WORKSPACES) {
    const { template } = make({ workspace: ws });
    const radios = find(template, 'View').submenu.filter((i) => i.type === 'radio');
    assert.deepEqual(radios.filter((i) => i.checked).map((i) => i.label), [label]);
    assert.equal(radios.length, 7);
  }
});

test('the Open Project submenu', () => {
  let { template } = make();
  assert.deepEqual(find(template, 'File', 'Open Project').submenu, [{ label: 'No projects yet', enabled: false }]);

  ({ template } = make({ projects: [{ id: 'a', name: 'Tom & Jerry' }, { id: 'b', name: '  Two\nlines  ' }, { id: 'c', name: '' }, { id: 'd', name: 'x'.repeat(80) }], currentProject: 'b' }));
  const items = find(template, 'File', 'Open Project').submenu;
  assert.deepEqual(items.map((i) => [i.type, i.label, i.checked]),
    [['radio', 'Tom && Jerry', false], ['radio', 'Two lines', true], ['radio', 'Untitled', false], ['radio', `${'x'.repeat(47)}…`, false]]);

  const many = Array.from({ length: menu.MAX_PROJECTS + 3 }, (_, i) => ({ id: `p${i}`, name: `Project ${i}` }));
  ({ template } = make({ projects: many }));
  const shown = find(template, 'File', 'Open Project').submenu;
  assert.equal(shown.filter((i) => i.type === 'radio').length, menu.MAX_PROJECTS);
  assert.equal(shown.at(-1).label, '3 more in the project list');
  assert.equal(shown.at(-1).enabled, false);
});

test('accelerators are valid, unique and shown in the help', () => {
  const { template } = make({ projects: [{ id: 'a', name: 'A' }] });
  const key = '(?:[A-Z0-9,/-]|F\\d{1,2}|Plus|Space|Left|Right|Home|End)';
  const valid = new RegExp(`^(?:CmdOrCtrl\\+)?(?:Shift\\+)?${key}$`);
  const accelerated = leaves(template).filter((i) => i.accelerator);
  const seen = new Set();
  for (const i of accelerated) {
    assert.match(i.accelerator, valid, i.label);
    assert.ok(!seen.has(i.accelerator), `${i.accelerator} is used twice`);
    seen.add(i.accelerator);
  }
  // Keys the page or Chromium answers themselves are shown, not registered; everything else is registered.
  const shownOnly = new Set(['Undo', 'Redo', 'Cut', 'Copy', 'Paste', 'Select All', 'Play/Pause', 'Previous Frame', 'Next Frame', 'First Frame', 'Last Frame']);
  for (const i of accelerated) assert.equal(i.registerAccelerator === false, shownOnly.has(i.label), i.label);
  assert.equal(accelerated.length, 35, '7 in File, 6 in Edit, 14 in View, 5 in Playback, 1 in Window, 2 in Help');

  // help.html lists every one of them (the numbered workspaces as a range).
  const shown = new Set([...HELP.matchAll(/<kbd>([^<]+)<\/kbd>/g)].map((m) => m[1]));
  const display = (a) => a.replace('CmdOrCtrl', 'Ctrl').replace('Left', '←').replace('Right', '→');
  for (const i of accelerated) {
    const d = display(i.accelerator);
    const inRange = /^Ctrl\+[2-6]$/.test(d) && shown.has('Ctrl+1') && shown.has('Ctrl+7');
    assert.ok(shown.has(d) || inRange, `help.html shows ${d} (${i.label})`);
  }
});
