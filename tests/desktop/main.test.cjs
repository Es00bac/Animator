'use strict';
// electron/main.cjs run under plain Node against a fake `electron` (fake_electron.cjs), with a real studio where one is needed.
// Each scenario loads main.cjs afresh, as a new launch of the app would.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const net = require('node:net');
const path = require('node:path');
const F = require('./fake_electron.cjs');
const tmpdir = require('./tmpdir.cjs');
const { probe } = require('../../electron/studio.cjs');

process.setMaxListeners(50);   // every launch of main.cjs adds its signal handlers

const MAIN = require.resolve('../../electron/main.cjs');
const ROOT = path.resolve(__dirname, '..', '..');
const PYTHON = process.env.ANIMATOR_PYTHON || 'python3';

function listen(handler) {
  return new Promise((resolve) => {
    const server = http.createServer(handler);
    server.listen(0, '127.0.0.1', () => resolve({ server, url: `http://127.0.0.1:${server.address().port}` }));
  });
}

const json = (res, body, code = 200) => { res.writeHead(code, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(body)); };

// A stand-in studio that answers what the app asks of it: the settings (to be recognised) and the project list.
const fakeStudio = (projects) => listen((req, res) => {
  if (req.url === '/api/settings') json(res, { queue_paused: false, review_policy: {} });
  else if (req.url === '/api/projects') json(res, projects);
  else json(res, { error: 'no route' }, 404);
});

function freePort() {
  return new Promise((resolve) => { const s = net.createServer().listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => resolve(p)); }); });
}

// Launch main.cjs: set the environment, load it, let Electron "become ready". restore() undoes all of it.
async function launch({ env = {}, argv = null, userData = null, localProject = null, answers = [], locked = true, ready = true } = {}) {
  const dir = userData || tmpdir('app');
  const fake = F.create({ userData: dir, localProject, answers });
  fake.app.locked = locked;
  const uninstall = F.install(fake.electron);
  const savedEnv = {};
  for (const [k, v] of Object.entries(env)) { savedEnv[k] = process.env[k]; if (v === undefined) delete process.env[k]; else process.env[k] = v; }
  const savedArgv = process.argv;
  if (argv) process.argv = argv;
  delete require.cache[MAIN];
  require(MAIN);
  if (ready && !fake.app.exited) fake.ready.resolve();
  const restore = () => {
    uninstall();
    process.argv = savedArgv;
    for (const [k, v] of Object.entries(savedEnv)) { if (v === undefined) delete process.env[k]; else process.env[k] = v; }
    delete require.cache[MAIN];
  };
  return { fake, dir, restore };
}

// A plain X11 session, whatever the machine running the tests is: Electron's own choice of backend is then X11 too.
const quietEnv = { ANIMATOR_OZONE: undefined, ANIMATOR_RELAUNCHED: undefined, DISPLAY: ':0', XDG_SESSION_TYPE: 'x11',
  WAYLAND_DISPLAY: undefined, WAYLAND_SOCKET: undefined };
const waylandSession = { XDG_SESSION_TYPE: 'wayland', WAYLAND_DISPLAY: 'wayland-0' };   // with XWayland: DISPLAY stays

test('attaches to a running studio, shows the menu and the window, and leaves the studio running when it quits', async (t) => {
  const studio = await fakeStudio([{ id: 'prj_1', name: 'Old one' }, { id: 'prj_2', name: 'Tom & Jerry' }]);
  const home = tmpdir('home');
  const { fake, dir, restore } = await launch({ env: { ...quietEnv, ANIMATOR_URL: studio.url, ANIMATOR_HOME: home }, localProject: 'prj_1' });
  t.after(() => { restore(); studio.server.close(); });

  const win = await F.until(() => fake.mainWindow(), 'the main window');
  await F.until(() => win.visible, 'the main window to be shown');
  assert.deepEqual(fake.app.switches, [['ozone-platform', 'x11']]);
  assert.equal(fake.app.name, 'animator');
  assert.equal(fake.windows.filter((w) => w.options.width === 460).length, 0, 'no loading window when a studio already answers');
  assert.equal(win.loaded[0], studio.url);
  assert.equal(win.options.title, 'Animator');
  assert.equal(win.options.autoHideMenuBar, false);
  const prefs = win.options.webPreferences;
  assert.deepEqual([prefs.contextIsolation, prefs.nodeIntegration, prefs.sandbox], [true, false, true]);
  assert.equal(prefs.preload, path.join(ROOT, 'electron', 'preload.cjs'));
  assert.deepEqual(prefs.additionalArguments, ['--animator-version=0.1.0-test']);
  assert.ok(win.options.icon, 'the window has an icon');
  assert.ok(win.menu, 'the main window has the application menu');
  assert.equal(await fake.electron.session.defaultSession.check(), false);

  // The menu follows the studio: projects most recent first (the API lists the oldest change first), the open one marked.
  await F.until(() => {
    const open = fake.electron.Menu.getApplicationMenu().template[0].submenu[2].submenu;
    return open[0].label === 'Tom && Jerry' && open[1].checked;
  }, 'the project list in the menu');

  // Choosing an item sends a command to the page, after bringing the window forward.
  const bar = fake.electron.Menu.getApplicationMenu();
  win.minimized = true;
  F.item(bar, 'File', 'New Shot…').click();
  assert.equal(win.minimized, false);
  assert.deepEqual(win.webContents.sent.at(-1), ['animator:command', { name: 'newShot', args: {} }]);
  F.item(bar, 'File', 'Open Project', 'Tom && Jerry').click();
  assert.deepEqual(win.webContents.sent.at(-1), ['animator:command', { name: 'openProject', args: { id: 'prj_2' } }]);
  win.webContents.loading = true;
  F.item(bar, 'Playback', 'Play/Pause').click();
  assert.notEqual(win.webContents.sent.at(-1)[1].name, 'play', 'a command waits for the page to finish loading');
  win.webContents.loading = false;
  win.webContents.emit('did-finish-load');
  assert.equal(win.webContents.sent.at(-1)[1].name, 'play');

  // The workspace radio follows #ws= in the page's URL.
  win.webContents.url = `${studio.url}/#ws=environment&asset=ast_1`;
  win.webContents.emit('did-navigate-in-page');
  const view = fake.electron.Menu.getApplicationMenu().template[2].submenu;
  assert.deepEqual(view.filter((i) => i.type === 'radio').map((i) => [i.label, i.checked]),
    [['Studio', false], ['Script', false], ['Characters', false], ['Outfits', false], ['Accessories', false], ['Props', false], ['Environments', true]]);

  // Window actions act on the focused window.
  win.focus();
  F.item(bar, 'View', 'Zoom In').click();
  F.item(bar, 'View', 'Zoom In').click();
  F.item(bar, 'View', 'Zoom Out').click();
  assert.equal(win.webContents.zoom, 0.5);
  F.item(bar, 'View', 'Actual Size').click();
  assert.equal(win.webContents.zoom, 0);
  F.item(bar, 'View', 'Reload').click();
  F.item(bar, 'View', 'Developer Tools').click();
  F.item(bar, 'View', 'Toggle Full Screen').click();
  F.item(bar, 'Edit', 'Paste').click();
  assert.deepEqual([win.webContents.reloads, win.webContents.devtools, win.fullScreen, win.webContents.edits], [1, 1, true, ['paste']]);

  // Links that leave the studio open in the person's browser; the /watch page opens as a second window.
  const open = win.webContents.openHandler;
  assert.deepEqual(open({ url: 'https://example.com/docs' }), { action: 'deny' });
  assert.deepEqual(open({ url: 'file:///etc/passwd' }), { action: 'deny' });
  assert.deepEqual(open({ url: 'javascript:alert(1)' }), { action: 'deny' });
  assert.deepEqual(fake.record.external, ['https://example.com/docs']);
  assert.deepEqual(open({ url: `${studio.url}/watch` }), { action: 'deny' });
  const watch = fake.windows.find((w) => w.loaded[0] === `${studio.url}/watch`);
  assert.ok(watch, 'the watch window opened');
  F.item(bar, 'View', 'Watch Window').click();
  assert.equal(fake.windows.filter((w) => w.loaded[0] === `${studio.url}/watch`).length, 1, 'one watch window');
  const prevented = [];
  win.webContents.emit('will-navigate', { url: 'https://example.org/', preventDefault: () => prevented.push('other') });
  win.webContents.emit('will-navigate', { url: `${studio.url}/#shot=sht_1`, preventDefault: () => prevented.push('same') });
  win.webContents.emit('will-navigate', { url: `${studio.url}/watch`, preventDefault: () => prevented.push('watch') });
  watch.webContents.emit('will-navigate', { url: `${studio.url}/watch`, preventDefault: () => prevented.push('watch window') });
  assert.deepEqual(prevented, ['other', 'watch'], 'the studio window keeps the studio, the watch window keeps the watch page');
  assert.equal(fake.record.external.at(-1), 'https://example.org/');

  // Help and About.
  F.item(bar, 'Help', 'Keyboard Shortcuts').click();
  const help = fake.windows.find((w) => String(w.webContents.url).includes('help.html'));
  assert.ok(help && help.webContents.url.endsWith('#keys'));
  F.item(bar, 'Help', 'How Animator Works').click();
  assert.ok(help.webContents.url.endsWith('#how'));
  F.item(bar, 'Help', 'About Animator').click();
  const about = fake.record.dialogs.at(-1).options;
  assert.match(about.detail, /Version 0\.1\.0-test/);
  assert.match(about.detail, /Electron .*\nChromium .*/);
  assert.match(about.detail, new RegExp(studio.url.replace(/[.]/g, '\\.')));
  F.item(bar, 'File', 'Open Data Folder').click();
  await F.until(() => fake.record.openedPaths.length, 'the data folder to be opened');
  assert.deepEqual(fake.record.openedPaths, [home]);

  // Quitting saves the window, and leaves a studio it did not start alone.
  win.maximized = true;
  fake.app.quit();
  assert.equal(fake.app.quitDone, true);
  const state = JSON.parse(fs.readFileSync(path.join(dir, 'window.json'), 'utf8'));
  assert.deepEqual([state.maximized, typeof state.width, state.zoom], [true, 'number', 0]);
  assert.equal(await probe(studio.url), 'studio');
});

test('starts its own studio behind a loading window, and stops it when the app quits', async (t) => {
  const port = await freePort();
  const home = tmpdir('home');
  const env = { ...quietEnv, ANIMATOR_URL: `http://127.0.0.1:${port}`, ANIMATOR_HOME: home, ANIMATOR_PAUSED: '1', ANIMATOR_PYTHON: PYTHON,
    OPENAI_API_KEY: 'sk-test', ANTHROPIC_API_KEY: 'sk-ant-test' };
  const { fake, dir, restore } = await launch({ env });
  t.after(restore);

  const loading = await F.until(() => fake.windows.find((w) => w.options.width === 460), 'the loading window');
  assert.equal(loading.menu, null, 'the loading window has no menu');
  assert.match(loading.webContents.url, /loading\.html\?url=http%3A%2F%2F127\.0\.0\.1%3A\d+/);
  const win = await F.until(() => fake.mainWindow(), 'the main window', 60000);
  await F.until(() => win.visible && loading.destroyed, 'the loading window to give way to the main window');
  assert.equal(await probe(`http://127.0.0.1:${port}`), 'studio');
  assert.match(fs.readFileSync(path.join(dir, 'server.log'), 'utf8'), /Animator studio: http:\/\/127\.0\.0\.1:\d+/);

  fake.app.quit();
  assert.equal(fake.app.quitDone, false, 'the quit waits for the studio to stop');
  assert.equal(win.visible, false, 'the windows are hidden at once');
  await F.until(() => fake.app.quitDone, 'the app to quit after the studio stopped', 15000);
  assert.equal(await probe(`http://127.0.0.1:${port}`), 'down');
});

// Start the app on a studio of its own and get as far as the main window being shown.
async function ownStudio(t, answers) {
  const port = await freePort();
  const home = tmpdir('home');
  const url = `http://127.0.0.1:${port}`;
  const env = { ...quietEnv, ANIMATOR_URL: url, ANIMATOR_HOME: home, ANIMATOR_PAUSED: '1', ANIMATOR_PYTHON: PYTHON };
  const launched = await launch({ env, answers });
  t.after(launched.restore);
  const win = await F.until(() => launched.fake.mainWindow(), 'the main window', 60000);
  await F.until(() => win.visible, 'the main window to be shown');
  return { ...launched, win, url, studioPid: () => Number(fs.readFileSync(path.join(home, 'server.pid'), 'utf8')) };
}

test('offers to restart a studio it started that stops by itself', async (t) => {
  const { fake, win, url, studioPid } = await ownStudio(t, [0]);   // the person answers: Restart Studio
  process.kill(studioPid(), 'SIGKILL');
  await F.until(() => fake.record.dialogs.length, 'the dialog about the stopped studio');
  const box = fake.record.dialogs[0];
  assert.equal(box.parent, win, 'it is over the main window');
  assert.equal(box.options.message, 'The studio stopped.');
  assert.deepEqual(box.options.buttons, ['Restart Studio', 'Quit']);
  assert.match(box.options.detail, /killed by SIGKILL/);
  await F.until(() => win.webContents.reloads === 1, 'the page to be reloaded on the restarted studio', 60000);
  assert.equal(await probe(url), 'studio');
  assert.equal(fake.windows.filter((w) => w.options.width === 460 && !w.destroyed).length, 0, 'the loading window is gone again');
  fake.app.quit();
  await F.until(() => fake.app.quitDone, 'the app to quit', 15000);
  assert.equal(await probe(url), 'down');
});

test('quits when the person will not restart a studio that stopped', async (t) => {
  const { fake, url, studioPid } = await ownStudio(t, [1]);   // Quit
  process.kill(studioPid(), 'SIGKILL');
  await F.until(() => fake.app.quitDone, 'the app to quit', 15000);
  assert.equal(await probe(url), 'down');
});

test('says so when something else is on the studio port', async (t) => {
  const other = await listen((req, res) => json(res, { hello: 'not a studio' }));
  const { fake, restore } = await launch({ env: { ...quietEnv, ANIMATOR_URL: other.url }, answers: [1] });
  t.after(() => { restore(); other.server.close(); });
  await F.until(() => fake.app.exited !== null, 'the app to give up');
  assert.equal(fake.app.exited, 1);
  assert.equal(fake.mainWindow(), undefined);
  const box = fake.record.dialogs[0].options;
  assert.equal(box.message, 'Animator could not start.');
  assert.match(box.detail, /not an Animator studio/);
  assert.deepEqual(fake.record.openedPaths.length, 1, 'Show Log opened the log');
});

test('a second launch only asks the first to show itself', async (t) => {
  const { fake, restore } = await launch({ locked: false, env: quietEnv });
  t.after(restore);
  assert.equal(fake.app.quits, 1);
  assert.equal(fake.app.listenerCount('before-quit'), 0);
});

test('keeps Chromium on X11 unless told otherwise', async () => {
  // Electron 38 and later choose the backend themselves before main.cjs runs, and take Wayland when a Wayland session is
  // around. Only a --ozone-platform flag on the command line is read in time, so without one main.cjs starts itself over.
  // Load main.cjs once, look at what it did to the app and the environment, put everything back.
  const bare = ['/usr/bin/electron', '/opt/animator/electron'];
  const run = async (opts) => {
    const l = await launch({ ready: false, argv: bare, ...opts });
    const seen = { relaunched: process.env.ANIMATOR_RELAUNCHED };
    l.restore();
    return { app: l.fake.app, seen };
  };
  const flag = (value, ...before) => ({ args: ['/opt/animator/electron', ...before, `--ozone-platform=${value}`] });

  // A session with no Wayland in it: Electron's own choice is X11 already.
  let r = await run({ env: quietEnv });
  assert.deepEqual([r.app.switches, r.app.relaunched, r.app.exited], [[['ozone-platform', 'x11']], null, null]);

  // A Wayland session (this desktop, with XWayland): start over once with the flag.
  r = await run({ env: { ...quietEnv, ...waylandSession } });
  assert.deepEqual(r.app.relaunched, flag('x11'));
  assert.equal(r.app.exited, 0);
  assert.equal(r.app.lockCalls, 0, 'the relaunching process does not take the single-instance lock');
  assert.equal(r.seen.relaunched, '1', 'the relaunch is marked, so it happens once');
  for (const wayland of [{ WAYLAND_SOCKET: '3' }, { XDG_SESSION_TYPE: 'wayland' }, { WAYLAND_DISPLAY: 'wayland-1' }]) {
    r = await run({ env: { ...quietEnv, ...wayland } });
    assert.deepEqual(r.app.relaunched, flag('x11'), JSON.stringify(wayland));
  }
  r = await run({ env: { ...quietEnv, ...waylandSession }, argv: [...bare, '--password-store=basic', '--some-arg'] });
  assert.deepEqual(r.app.relaunched, flag('x11', '--password-store=basic', '--some-arg'), 'the other arguments are kept');

  // Not when the command line already names the backend (the launcher did it), nor the second time round.
  r = await run({ env: { ...quietEnv, ...waylandSession }, argv: [...bare, '--ozone-platform=x11'] });
  assert.deepEqual([r.app.switches, r.app.relaunched], [[], null], 'the command line decides');
  r = await run({ env: { ...quietEnv, ...waylandSession, ANIMATOR_RELAUNCHED: '1' } });
  assert.deepEqual([r.app.switches, r.app.relaunched], [[['ozone-platform', 'x11']], null]);

  // The person's own choice: Wayland is another backend than a session without Wayland would give; auto is Electron's.
  r = await run({ env: { ...quietEnv, ANIMATOR_OZONE: 'wayland' } });
  assert.deepEqual([r.app.switches, r.app.relaunched], [[['ozone-platform', 'wayland']], flag('wayland')]);
  for (const ozone of ['auto', 'banana']) {
    r = await run({ env: { ...quietEnv, ...waylandSession, ANIMATOR_OZONE: ozone } });
    assert.deepEqual([r.app.switches, r.app.relaunched], [[], null], `${ozone} leaves the choice to Electron`);
  }

  // No X server (no DISPLAY): X11 cannot be asked for, so nothing is pinned.
  r = await run({ env: { ...quietEnv, ...waylandSession, DISPLAY: undefined } });
  assert.deepEqual([r.app.switches, r.app.relaunched], [[], null]);
});
