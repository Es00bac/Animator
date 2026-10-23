'use strict';
// electron/studio.cjs: telling whether a studio answers, starting one (a real, paused one) and stopping it again.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const net = require('node:net');
const path = require('node:path');
const { Studio, StudioError, childEnv, localPort, probe, studioUrl } = require('../../electron/studio.cjs');
const tmpdir = require('./tmpdir.cjs');

const ROOT = path.resolve(__dirname, '..', '..');
const PYTHON = process.env.ANIMATOR_PYTHON || 'python3';
const tmp = () => tmpdir('studio');

function serve(handler) {
  return new Promise((resolve) => {
    const server = http.createServer(handler);
    server.listen(0, '127.0.0.1', () => resolve({ server, url: `http://127.0.0.1:${server.address().port}` }));
  });
}

function freePort() {
  return new Promise((resolve) => { const s = net.createServer().listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => resolve(p)); }); });
}

test('the studio address', () => {
  assert.equal(studioUrl({}), 'http://127.0.0.1:8765');
  assert.equal(studioUrl({ ANIMATOR_URL: ' http://127.0.0.1:9000/ ' }), 'http://127.0.0.1:9000');
  assert.equal(localPort('http://127.0.0.1:9000'), 9000);
  assert.equal(localPort('http://localhost:8765'), 8765);
  assert.equal(localPort('http://localhost'), 80);
  assert.equal(localPort('http://studio.example:8765'), null, 'a studio on another machine can be used but not started');
  assert.equal(localPort('https://127.0.0.1:8765'), null);
  assert.equal(localPort('not a url'), null);
});

test('the studio gets no API keys, and finds its Python package', () => {
  const env = childEnv({ PATH: '/bin', OPENAI_API_KEY: 'a', CODEX_API_KEY: 'b', ANTHROPIC_API_KEY: 'c', ANTHROPIC_AUTH_TOKEN: 'd', ANIMATOR_HOME: '/data', PYTHONPATH: '/x' }, '/opt/animator');
  assert.deepEqual(env, { PATH: '/bin', ANIMATOR_HOME: '/data', PYTHONPATH: `/opt/animator${path.delimiter}/x` });
  assert.equal(childEnv({}, '/opt/animator').PYTHONPATH, '/opt/animator');
});

test('probe tells a studio from anything else', async (t) => {
  const studio = await serve((req, res) => { res.setHeader('Content-Type', 'application/json'); res.end(JSON.stringify({ queue_paused: false, review_policy: {} })); });
  const stranger = await serve((req, res) => { res.setHeader('Content-Type', 'application/json'); res.end('{"hello":"world"}'); });
  const page = await serve((req, res) => { res.end('<html>hi</html>'); });
  const missing = await serve((req, res) => { res.statusCode = 404; res.end('{"queue_paused":true}'); });
  t.after(() => [studio, stranger, page, missing].forEach((s) => s.server.close()));
  assert.equal(await probe(studio.url), 'studio');
  assert.equal(await probe(stranger.url), 'other');
  assert.equal(await probe(page.url), 'other');
  assert.equal(await probe(missing.url), 'other');
  assert.equal(await probe(`http://127.0.0.1:${await freePort()}`), 'down');
});

test('a studio that is already running is attached to, and left alone', async (t) => {
  const running = await serve((req, res) => { res.end(JSON.stringify({ queue_paused: false })); });
  t.after(() => running.server.close());
  const log = path.join(tmp(), 'server.log');
  const studio = new Studio({ url: running.url, root: ROOT, python: '/nonexistent/python', logFile: log });
  assert.deepEqual(await studio.ensure(), { attached: true });
  assert.equal(studio.owned, false);
  await studio.stop();   // nothing to stop
  assert.equal(await probe(running.url), 'studio');
  assert.equal(fs.existsSync(log), false, 'no log is made for a studio that was not started');
});

test('starts a studio, hands it a clean environment, and stops it', async (t) => {
  const port = await freePort();
  const dir = tmp();
  // A wrapper that records the environment it was started with, then becomes the real Python.
  const wrapper = path.join(dir, 'python-wrapper.sh');
  fs.writeFileSync(wrapper, `#!/bin/sh\nenv > "${dir}/env.txt"\npwd > "${dir}/cwd.txt"\nexec "${PYTHON}" "$@"\n`, { mode: 0o755 });
  const env = { ...process.env, ANIMATOR_HOME: path.join(dir, 'data'), ANIMATOR_PAUSED: '1', OPENAI_API_KEY: 'sk-test', CODEX_API_KEY: 'x',
    ANTHROPIC_API_KEY: 'sk-ant-test', ANTHROPIC_AUTH_TOKEN: 'tok' };
  const url = `http://127.0.0.1:${port}`;
  const studio = new Studio({ url, root: ROOT, python: wrapper, logFile: path.join(dir, 'logs', 'server.log'), env });
  const starting = [];
  t.after(() => studio.stop());

  assert.deepEqual(await studio.ensure({ onStarting: (info) => starting.push(info) }), { attached: false });
  assert.deepEqual(starting, [{ port }]);
  assert.equal(studio.owned, true);
  assert.equal(await probe(url), 'studio');
  assert.deepEqual(await studio.getJson('/api/projects'), []);

  const seen = Object.fromEntries(fs.readFileSync(path.join(dir, 'env.txt'), 'utf8').split('\n').filter(Boolean).map((l) => [l.slice(0, l.indexOf('=')), l.slice(l.indexOf('=') + 1)]));
  for (const key of ['OPENAI_API_KEY', 'CODEX_API_KEY', 'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN']) assert.equal(seen[key], undefined, `${key} is dropped`);
  assert.equal(seen.ANIMATOR_HOME, path.join(dir, 'data'));
  assert.ok(seen.PYTHONPATH.split(path.delimiter).includes(ROOT));
  assert.equal(fs.readFileSync(path.join(dir, 'cwd.txt'), 'utf8').trim(), ROOT);
  const log = fs.readFileSync(path.join(dir, 'logs', 'server.log'), 'utf8');
  assert.match(log, /-m animator serve --port \d+/);
  assert.match(log, /Animator studio: http:\/\/127\.0\.0\.1:\d+/);
  assert.match(studio.logTail(), /Animator studio:/);

  // A second app on the same address finds that studio and does not own it.
  const other = new Studio({ url, root: ROOT, python: '/nonexistent/python', logFile: path.join(dir, 'other.log') });
  assert.deepEqual(await other.ensure(), { attached: true });
  await other.stop();
  assert.equal(await probe(url), 'studio');

  const t0 = Date.now();
  await studio.stop();
  assert.ok(Date.now() - t0 < 5000, 'a studio stops on SIGTERM without waiting for the kill');
  assert.equal(studio.owned, false);
  assert.equal(await probe(url), 'down');
  assert.ok(!fs.existsSync(path.join(dir, 'data', 'server.pid')), 'it cleaned up after itself');
});

test('a studio that stops by itself is reported', async () => {
  const dir = tmp();
  const studio = new Studio({ url: `http://127.0.0.1:${await freePort()}`, root: ROOT, python: 'false', logFile: path.join(dir, 'server.log') });
  await assert.rejects(studio.ensure(), (e) => e instanceof StudioError && /stopped while starting \(exit code 1\)/.test(e.message));
  assert.equal(studio.owned, false);
});

test('a missing Python is reported', async () => {
  const dir = tmp();
  const studio = new Studio({ url: `http://127.0.0.1:${await freePort()}`, root: ROOT, python: path.join(dir, 'no-such-python'), logFile: path.join(dir, 'server.log') });
  await assert.rejects(studio.ensure(), /Could not run .*no-such-python/);
});

test('a studio that never answers is given up on, and stopped', async () => {
  const dir = tmp();
  const script = path.join(dir, 'sleepy.sh');
  fs.writeFileSync(script, '#!/bin/sh\nexec sleep 60\n', { mode: 0o755 });
  const studio = new Studio({ url: `http://127.0.0.1:${await freePort()}`, root: ROOT, python: script, logFile: path.join(dir, 'server.log') });
  const t0 = Date.now();
  await assert.rejects(studio.ensure({ timeoutMs: 700 }), /did not answer at http:\/\/127\.0\.0\.1:\d+ within 1 s/);
  assert.ok(Date.now() - t0 < 5000);
  assert.equal(studio.owned, false, 'the half-started studio was stopped');
});

test('a studio that ignores SIGTERM is killed after the grace period', async () => {
  const dir = tmp();
  const script = path.join(dir, 'stubborn.sh');
  const marker = path.join(dir, 'ready');
  fs.writeFileSync(script, `#!/bin/sh\ntrap "" TERM\ntouch "${marker}"\nwhile true; do sleep 0.1; done\n`, { mode: 0o755 });
  const studio = new Studio({ url: `http://127.0.0.1:${await freePort()}`, root: ROOT, python: script, logFile: path.join(dir, 'server.log') });
  studio.start(1);
  while (!fs.existsSync(marker)) await new Promise((resolve) => setTimeout(resolve, 10));   // SIGTERM is ignored from here on
  const t0 = Date.now();
  await studio.stop(400);
  assert.ok(Date.now() - t0 >= 350 && Date.now() - t0 < 4000);
  assert.deepEqual(studio.exit, { code: null, signal: 'SIGKILL' });
});

test('a studio that stops after the app is up is announced', async () => {
  const dir = tmp();
  const script = path.join(dir, 'brief.sh');
  fs.writeFileSync(script, '#!/bin/sh\nsleep 0.2\nexit 3\n', { mode: 0o755 });
  const studio = new Studio({ url: `http://127.0.0.1:${await freePort()}`, root: ROOT, python: script, logFile: path.join(dir, 'server.log') });
  const exited = new Promise((resolve) => studio.once('exit', resolve));
  studio.start(1);
  assert.deepEqual(await exited, { code: 3, signal: null });
});
