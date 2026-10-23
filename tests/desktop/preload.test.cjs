'use strict';
// electron/preload.cjs: what the page gets (window.animatorDesktop) and how commands reach it, against a fake `electron`.
const test = require('node:test');
const assert = require('node:assert/strict');
const F = require('./fake_electron.cjs');

const PRELOAD = require.resolve('../../electron/preload.cjs');

// Run the preload as a page would get it: returns what it exposed to the page and a way to deliver a command from the app.
function load({ argv = ['electron', '--animator-version=1.2.3'], electron = '44.2.0' } = {}) {
  const exposed = {};
  const handlers = {};
  const fake = {
    contextBridge: { exposeInMainWorld: (name, api) => { exposed[name] = api; } },
    ipcRenderer: { on: (channel, fn) => { handlers[channel] = fn; } },
  };
  const uninstall = F.install(fake);
  const saved = [process.argv, Object.getOwnPropertyDescriptor(process.versions, 'electron')];
  process.argv = argv;
  Object.defineProperty(process.versions, 'electron', { value: electron, configurable: true });
  delete require.cache[PRELOAD];
  try { require(PRELOAD); } finally {
    uninstall();
    process.argv = saved[0];
    if (saved[1]) Object.defineProperty(process.versions, 'electron', saved[1]); else delete process.versions.electron;
  }
  return { api: exposed.animatorDesktop, deliver: (command) => handlers['animator:command']({}, command), channels: Object.keys(handlers) };
}

test('the page gets the versions and a way to listen, nothing else', () => {
  const { api, channels } = load();
  assert.deepEqual(Object.keys(api).sort(), ['electron', 'onCommand', 'version']);
  assert.equal(api.version, '1.2.3');
  assert.equal(api.electron, '44.2.0');
  assert.deepEqual(channels, ['animator:command']);
});

test('commands reach every listener until it stops', () => {
  const { api, deliver } = load();
  const a = [];
  const b = [];
  const stopA = api.onCommand((c) => a.push(c));
  api.onCommand((c) => b.push(c));
  deliver({ name: 'newShot', args: { x: 1 } });
  stopA();
  deliver({ name: 'play' });
  assert.deepEqual(a, [{ name: 'newShot', args: { x: 1 } }]);
  assert.deepEqual(b, [{ name: 'newShot', args: { x: 1 } }, { name: 'play', args: {} }]);
});

test('commands that come before the page is listening are kept for it', () => {
  const { api, deliver } = load();
  deliver({ name: 'newProject' });
  deliver({ name: 'newShot' });
  const seen = [];
  api.onCommand((c) => seen.push(c.name));
  deliver({ name: 'play' });
  assert.deepEqual(seen, ['newProject', 'newShot', 'play']);

  const late = [];
  api.onCommand((c) => late.push(c.name));
  assert.deepEqual(late, [], 'they are given once');
});

test('the backlog is bounded', () => {
  const { api, deliver } = load();
  for (let i = 0; i < 80; i += 1) deliver({ name: `c${i}` });
  const seen = [];
  api.onCommand((c) => seen.push(c.name));
  assert.equal(seen.length, 50);
  assert.equal(seen[0], 'c0');
});

test('anything that is not a command is ignored, and a failing listener does not stop the others', () => {
  const { api, deliver } = load();
  const seen = [];
  const error = console.error;
  console.error = () => {};
  try {
    api.onCommand(() => { throw new Error('page bug'); });
    api.onCommand((c) => seen.push(c));
    for (const junk of [null, undefined, 'play', 42, {}, { name: 7 }]) deliver(junk);
    deliver({ name: 'ok', args: 'not an object' });
  } finally { console.error = error; }
  assert.deepEqual(seen, [{ name: 'ok', args: {} }]);
  assert.throws(() => api.onCommand('not a function'), TypeError);
});

test('it still works when the process has no arguments or versions to read', () => {
  const { api } = load({ argv: null, electron: '' });
  assert.equal(api.version, '');
  assert.equal(api.electron, '');
  assert.equal(typeof api.onCommand, 'function');
});
