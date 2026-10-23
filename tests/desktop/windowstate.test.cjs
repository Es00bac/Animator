'use strict';
// electron/windowstate.cjs: remembering the window, and not opening it where nobody can see it.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ws = require('../../electron/windowstate.cjs');
const tmpdir = require('./tmpdir.cjs');

const screen = { x: 0, y: 0, width: 1920, height: 1080 };
const tmp = () => path.join(tmpdir('window'), 'sub', 'window.json');

test('what is saved comes back', () => {
  const file = tmp();
  const state = { x: 40, y: 30, width: 1400, height: 900, maximized: true, zoom: 1.5 };
  ws.save(file, state);
  assert.deepEqual(ws.load(file), state);
  assert.deepEqual(fs.readdirSync(path.dirname(file)), ['window.json'], 'no temporary file is left behind');
});

test('a missing, damaged or odd file gives nothing, never an error', () => {
  const file = tmp();
  assert.deepEqual(ws.load(file), {});
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, '{not json');
  assert.deepEqual(ws.load(file), {});
  fs.writeFileSync(file, JSON.stringify({ x: 'left', y: null, width: 800.6, height: [1], maximized: 'yes', zoom: 99, extra: true }));
  assert.deepEqual(ws.load(file), { width: 801, zoom: 5 });
});

test('the first launch gets a size that fits the screen, and the window manager places it', () => {
  assert.deepEqual(ws.fit({}, [screen]), { width: 1600, height: 1000, maximized: false, zoom: 0 });
  const small = { x: 0, y: 0, width: 1366, height: 768 };
  assert.deepEqual(ws.fit({}, [small]), { width: 1366, height: 768, maximized: false, zoom: 0 });
});

test('a saved window stays where it was when it is still on a screen', () => {
  const saved = { x: 100, y: 50, width: 1200, height: 800, maximized: true, zoom: -1 };
  assert.deepEqual(ws.fit(saved, [screen]), saved);
  const second = { x: 1920, y: 0, width: 1920, height: 1080 };
  assert.deepEqual(ws.fit({ ...saved, x: 2100 }, [screen, second]), { ...saved, x: 2100 }, 'on the second screen');
  assert.deepEqual(ws.fit({ ...saved, x: 1800 }, [screen]), { width: 1200, height: 800, maximized: true, zoom: -1 }, 'only a sliver on screen: placed afresh');
});

test('a screen that is gone does not strand the window', () => {
  const saved = { x: 2100, y: 100, width: 1200, height: 800 };
  const fitted = ws.fit(saved, [screen]);
  assert.equal(fitted.x, undefined);
  assert.equal(fitted.y, undefined);
  assert.deepEqual([fitted.width, fitted.height], [1200, 800]);
});

test('the size stays within what a screen can show, and within what the studio can use', () => {
  assert.deepEqual([ws.fit({ width: 300, height: 200 }, [screen]).width, ws.fit({ width: 300, height: 200 }, [screen]).height], [ws.MIN.width, ws.MIN.height]);
  const big = ws.fit({ width: 9000, height: 7000 }, [screen]);
  assert.deepEqual([big.width, big.height], [1920, 1080]);
});
