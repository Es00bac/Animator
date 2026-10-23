'use strict';
// Animator desktop app: an Electron window around the localhost studio, with the studio's menus in the desktop's global
// menu bar. Pieces: studio.cjs finds or starts the studio, menu.cjs is the menu, windowstate.cjs remembers the window,
// preload.cjs and web/js/desktop.js carry menu commands into the page. See README.md, "Desktop app".

const { app } = require('electron');

// Chromium on X11, not Wayland: only the X11 build of Chromium exports the application menu to the global menu bar
// (com.canonical.AppMenu.Registrar / dbusmenu); under XWayland the desktop matches the window by its XID. This comes
// before anything else. ANIMATOR_OZONE=wayland runs on Wayland (the menu is then in the window); =auto leaves the choice
// to Electron's own. A command line that already names the backend (--ozone-platform=..., what the launchers pass) is left
// as it is.
const relaunching = pinDisplayBackend();

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { BrowserWindow, Menu, clipboard, dialog, nativeImage, nativeTheme, screen, session, shell } = require('electron');
const menu = require('./menu.cjs');
const { Studio, studioUrl, describeExit } = require('./studio.cjs');
const windowstate = require('./windowstate.cjs');

// The X11 window class (WM_CLASS) and the Wayland app id are one value: desktopName without its suffix ("animator.desktop"
// in package.json, app.setDesktopName), else the normalized app name (older Electron: the app name). Naming the app
// "animator" makes every one of those give the StartupWMClass that animator.desktop declares.
app.setName('animator');

const CHANNEL = 'animator:command';
let BASE = studioUrl();  // replaced by the address the studio was found or started at
const ROOT = path.resolve(process.env.ANIMATOR_ROOT || path.join(__dirname, '..'));
const BACKGROUND = { dark: '#17181b', light: '#f4f3f0' };   // the studio's own, so no white flash while it loads

let studio = null;
let mainWindow = null;
let loadingWindow = null;
let helpWindow = null;
let watchWindow = null;
let lastFocused = null;
let quitting = false;
let projects = [];          // [{id, name}], most recently changed first: the Open Project menu
let currentProject = null;  // the id the page has open
let workspace = 'studio';   // from #ws= in the page's URL
let menuSignature = '';
let stateTimer = null;
let projectTimer = null;
let booting = true;         // until the main window exists, closing the loading window must not end the app

// ---------------------------------------------------------------------------------------------- display backend
// Returns true when it has started the app over (see below) and this process must do nothing more.
function pinDisplayBackend() {
  if (process.argv.some((a) => a.startsWith('--ozone-platform='))) return false;   // the command line decides
  const want = (process.env.ANIMATOR_OZONE || 'x11').trim().toLowerCase();
  if (!['x11', 'wayland'].includes(want) || (want === 'x11' && !process.env.DISPLAY)) return false;   // auto, or no X server to pin
  app.commandLine.appendSwitch('ozone-platform', want);
  // Since Electron 38 Chromium chooses its backend itself, before this script runs: Wayland whenever a Wayland session is
  // around (XDG_SESSION_TYPE=wayland, with both servers reachable). A switch set now reaches only the processes started
  // later, which would leave the window and its GPU process on different backends; only a command line that names the
  // backend is read in time. So when Electron's own choice may differ from the one wanted (anything but X11 in a session
  // that has no Wayland), start over once with that switch on the command line.
  const env = process.env;
  const waylandAround = !!(env.WAYLAND_SOCKET || env.WAYLAND_DISPLAY) || env.XDG_SESSION_TYPE === 'wayland';
  if ((want === 'x11' && !waylandAround) || env.ANIMATOR_RELAUNCHED) return false;
  env.ANIMATOR_RELAUNCHED = '1';   // and never twice, whatever the command line turns out to carry
  app.relaunch({ args: [...process.argv.slice(1), `--ozone-platform=${want}`] });
  app.exit(0);
  return true;
}

// ----------------------------------------------------------------------------------------------------- lifecycle
function run() {
  app.on('second-instance', () => {
    const win = mainWindow || loadingWindow;
    if (!win || win.isDestroyed()) return;
    if (win.isMinimized()) win.restore();
    win.show();
    win.focus();
  });
  app.on('browser-window-focus', (_event, win) => { lastFocused = win; });
  app.on('window-all-closed', () => { if (!booting) app.quit(); });
  app.on('before-quit', onBeforeQuit);
  for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) process.on(signal, () => app.quit());
  app.whenReady().then(start).catch(fatal);
}

async function start() {
  const userData = app.getPath('userData');
  fs.mkdirSync(userData, { recursive: true });
  session.defaultSession.setPermissionRequestHandler((_wc, _permission, done) => done(false));   // the studio asks for none
  session.defaultSession.setPermissionCheckHandler(() => false);
  studio = new Studio({ url: BASE, root: ROOT, python: process.env.ANIMATOR_PYTHON || 'python3', logFile: path.join(userData, 'server.log') });
  studio.on('exit', onStudioExit);
  installMenu();
  try {
    await studio.ensure({ onStarting: showLoading });
    BASE = studio.base;
  } catch (e) {
    if (!quitting) await fatal(e);   // quitting: the person closed the loading window, and the studio was stopped under it
    return;
  }
  createMainWindow();
}

// A message box over `parent` (a window, or null for none).
const messageBox = (parent, options) => (parent ? dialog.showMessageBox(parent, options) : dialog.showMessageBox(options));

// A failure that ends the app: say what went wrong, with the end of the studio's log, then quit.
async function fatal(error) {
  console.error('animator:', error);
  booting = true;
  quitting = true;
  closeLoading();
  const tail = studio ? studio.logTail() : '';
  const logFile = studio ? studio.logFile : '';
  const { response } = await dialog.showMessageBox({
    type: 'error', title: 'Animator', message: 'Animator could not start.',
    detail: `${error && error.message ? error.message : error}${tail ? `\n\nThe end of ${logFile}:\n${tail}` : ''}`,
    buttons: logFile ? ['Quit', 'Show Log'] : ['Quit'], defaultId: 0, cancelId: 0, noLink: true,
  });
  if (response === 1) await shell.openPath(logFile);
  if (studio) await studio.stop();
  app.exit(1);
}

function onBeforeQuit(event) {
  if (quitting) return;
  quitting = true;
  saveWindowState();
  clearInterval(projectTimer);
  if (studio && studio.owned) {   // a studio this app started goes down with it; one it found running is left alone
    event.preventDefault();
    for (const win of BrowserWindow.getAllWindows()) win.hide();
    studio.stop().catch((e) => console.error('animator:', e)).finally(() => app.quit());
  }
}

// The studio this app started has stopped by itself.
async function onStudioExit(exit) {
  if (quitting) return;
  const { response } = await messageBox(mainWindow && !mainWindow.isDestroyed() ? mainWindow : null, {
    type: 'error', title: 'Animator', message: 'The studio stopped.', buttons: ['Restart Studio', 'Quit'], defaultId: 0, cancelId: 1, noLink: true,
    detail: `${describeExit(exit)}.\n\nThe end of ${studio.logFile}:\n${studio.logTail()}`,
  });
  if (response !== 0) { app.quit(); return; }
  try {
    await studio.ensure({ onStarting: showLoading });
    BASE = studio.base;
    closeLoading();
    if (mainWindow && !mainWindow.isDestroyed()) mainWindow.webContents.reload();
  } catch (e) {
    if (!quitting) await fatal(e);
  }
}

// -------------------------------------------------------------------------------------------------------- windows
function appIcon() {
  const image = nativeImage.createFromPath(path.join(__dirname, 'icons', 'animator-256.png'));
  return image.isEmpty() ? undefined : image;
}

function backgroundColor() { return nativeTheme.shouldUseDarkColors ? BACKGROUND.dark : BACKGROUND.light; }

function windowOptions(extra) {
  const options = {
    title: 'Animator', backgroundColor: backgroundColor(), autoHideMenuBar: false, show: false,
    ...extra,
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true, spellcheck: false, ...extra.webPreferences },
  };
  const icon = appIcon();
  if (icon) options.icon = icon;
  return options;
}

function showLoading() {
  if (loadingWindow && !loadingWindow.isDestroyed()) return;
  loadingWindow = new BrowserWindow(windowOptions({
    width: 460, height: 210, center: true, resizable: false, minimizable: false, maximizable: false, fullscreenable: false,
    webPreferences: {},
  }));
  loadingWindow.removeMenu();
  loadingWindow.once('ready-to-show', () => loadingWindow && !loadingWindow.isDestroyed() && loadingWindow.show());
  loadingWindow.on('closed', () => {   // closed by the person before the studio was up (closeLoading() does not come here)
    loadingWindow = null;
    if (!mainWindow && !quitting) app.quit();
  });
  loadingWindow.loadFile(path.join(__dirname, 'loading.html'), { query: { url: BASE } });
}

function closeLoading() {
  const win = loadingWindow;
  loadingWindow = null;
  if (!win || win.isDestroyed()) return;
  win.removeAllListeners('closed');
  win.destroy();
}

function createMainWindow() {
  const userData = app.getPath('userData');
  const stateFile = path.join(userData, 'window.json');
  const displays = screen.getAllDisplays().map((d) => d.workArea);
  const state = windowstate.fit(windowstate.load(stateFile), displays, screen.getPrimaryDisplay().workArea);
  const extra = {
    width: state.width, height: state.height, minWidth: windowstate.MIN.width, minHeight: windowstate.MIN.height,
    webPreferences: { preload: path.join(__dirname, 'preload.cjs'), additionalArguments: [`--animator-version=${app.getVersion()}`] },
  };
  if (state.x !== undefined) { extra.x = state.x; extra.y = state.y; }
  const win = new BrowserWindow(windowOptions(extra));
  mainWindow = win;
  booting = false;
  const wc = win.webContents;
  win.setMenu(Menu.getApplicationMenu());   // new windows take the application menu; this makes sure the global menu bar gets it

  win.once('ready-to-show', () => { if (state.maximized) win.maximize(); win.show(); closeLoading(); });
  win.on('page-title-updated', (event) => event.preventDefault());   // the title stays "Animator"
  win.on('focus', refreshProjects);
  for (const event of ['resize', 'move']) win.on(event, () => { clearTimeout(stateTimer); stateTimer = setTimeout(saveWindowState, 500); });
  win.on('close', saveWindowState);
  win.on('closed', () => {
    mainWindow = null;
    clearInterval(projectTimer);
    if (!quitting) app.quit();
  });

  keepInside(wc);
  wc.on('did-navigate-in-page', () => trackWorkspace(wc));
  wc.on('did-finish-load', () => { trackWorkspace(wc); refreshProjects(); });
  wc.once('did-finish-load', () => { if (state.zoom) wc.setZoomLevel(state.zoom); });
  wc.on('render-process-gone', (_event, details) => {
    console.error('animator: the page process ended:', details.reason);
    if (details.reason !== 'clean-exit' && !win.isDestroyed()) wc.reload();
  });
  wc.on('context-menu', (_event, params) => contextMenu(win, params));
  wc.on('before-input-event', (event, input) => {   // Ctrl+= zooms in, as Ctrl+Plus does
    if (input.type === 'keyDown' && input.control && !input.alt && !input.meta && !input.shift && input.key === '=') { event.preventDefault(); act.zoomIn(); }
  });

  projectTimer = setInterval(() => { if (win.isFocused()) refreshProjects(); }, 20000);
  win.loadURL(BASE);
}

// Links and navigations that leave the studio go to the person's own browser, never into this window. The studio's
// /watch page may open as a second window.
function keepInside(wc) {
  const here = new URL(BASE).origin;
  const sameOrigin = (url) => { try { return new URL(url).origin === here; } catch { return false; } };
  wc.setWindowOpenHandler(({ url }) => {
    if (sameOrigin(url) && new URL(url).pathname === '/watch') act.watch();
    else openExternal(url);
    return { action: 'deny' };
  });
  wc.on('will-navigate', (event, url) => {
    const target = event.url || url;
    if (sameOrigin(target)) {
      if (new URL(target).pathname !== '/watch' || (watchWindow && wc === watchWindow.webContents)) return;
      event.preventDefault();   // the studio window stays the studio; /watch has a window of its own
      act.watch();
      return;
    }
    event.preventDefault();
    openExternal(target);
  });
}

function openExternal(url) {
  let u;
  try { u = new URL(url); } catch { return; }
  if (['http:', 'https:', 'mailto:'].includes(u.protocol)) shell.openExternal(u.href).catch((e) => console.error('animator:', e));
}

function contextMenu(win, params) {
  const wc = win.webContents, items = [];
  if (params.isEditable) {
    const f = params.editFlags;
    items.push({ label: 'Cut', enabled: f.canCut, click: () => wc.cut() }, { label: 'Copy', enabled: f.canCopy, click: () => wc.copy() },
      { label: 'Paste', enabled: f.canPaste, click: () => wc.paste() }, { type: 'separator' }, { label: 'Select All', click: () => wc.selectAll() });
  } else if (params.selectionText) items.push({ label: 'Copy', click: () => wc.copy() });
  if (params.linkURL) {
    if (items.length) items.push({ type: 'separator' });
    items.push({ label: 'Open Link in Browser', click: () => openExternal(params.linkURL) }, { label: 'Copy Link Address', click: () => clipboard.writeText(params.linkURL) });
  }
  if (items.length) Menu.buildFromTemplate(items).popup({ window: win });
}

function saveWindowState() {
  clearTimeout(stateTimer);
  if (!mainWindow || mainWindow.isDestroyed()) return;
  const b = mainWindow.getNormalBounds();
  windowstate.save(path.join(app.getPath('userData'), 'window.json'),
    { x: b.x, y: b.y, width: b.width, height: b.height, maximized: mainWindow.isMaximized(), zoom: mainWindow.webContents.getZoomLevel() });
}

// ---------------------------------------------------------------------------------------------------------- menu
// Send a command to the studio page (web/js/desktop.js). It comes to the front first: the command may have been chosen
// while the watch window had the focus.
function send(name, args = {}) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
  const wc = mainWindow.webContents;
  const deliver = () => wc.send(CHANNEL, { name, args });
  if (wc.isLoading()) wc.once('did-finish-load', deliver); else deliver();
}

// The window a menu command is for: the one with the focus, else the last that had it.
function target() {
  const win = BrowserWindow.getFocusedWindow() || lastFocused;
  return win && !win.isDestroyed() && win !== loadingWindow ? win : mainWindow && !mainWindow.isDestroyed() ? mainWindow : null;
}

const onTarget = (fn) => () => { const win = target(); if (win) fn(win, win.webContents); };
const zoomBy = (delta) => onTarget((_win, wc) => wc.setZoomLevel(Math.min(5, Math.max(-3, wc.getZoomLevel() + delta))));

const act = {
  openDataFolder: async () => {
    const dir = dataDir();
    const problem = fs.existsSync(dir) ? await shell.openPath(dir) : 'It does not exist on this machine yet.';
    if (problem) messageBox(target(), { type: 'info', title: 'Animator', message: 'The data folder could not be opened.', detail: `${dir}\n\n${problem}`, noLink: true });
  },
  watch: openWatch,
  help: openHelp,
  about: showAbout,
  close: onTarget((win) => win.close()),
  quit: () => app.quit(),
  minimize: onTarget((win) => win.minimize()),
  reload: onTarget((_win, wc) => wc.reload()),
  zoomReset: onTarget((_win, wc) => wc.setZoomLevel(0)),
  zoomIn: zoomBy(0.5),
  zoomOut: zoomBy(-0.5),
  fullScreen: onTarget((win) => win.setFullScreen(!win.isFullScreen())),
  devTools: onTarget((_win, wc) => wc.toggleDevTools()),
  cut: onTarget((_win, wc) => wc.cut()),
  copy: onTarget((_win, wc) => wc.copy()),
  paste: onTarget((_win, wc) => wc.paste()),
  selectAll: onTarget((_win, wc) => wc.selectAll()),
};

// Where the studio keeps its work (animator/config.py data_dir): $ANIMATOR_HOME, else $XDG_DATA_HOME/animator.
function dataDir() {
  const expand = (p) => (p === '~' || p.startsWith('~/') ? path.join(os.homedir(), p.slice(1)) : p);
  if (process.env.ANIMATOR_HOME) return path.resolve(ROOT, expand(process.env.ANIMATOR_HOME));
  return path.join(process.env.XDG_DATA_HOME || path.join(os.homedir(), '.local', 'share'), 'animator');
}

function installMenu() {
  menuSignature = JSON.stringify([projects, currentProject, workspace]);
  Menu.setApplicationMenu(Menu.buildFromTemplate(menu.build({ projects, currentProject, workspace, send, act })));
}

// The Open Project menu follows the studio's projects (rebuilt only when they change); the radio group follows the URL.
async function refreshProjects() {
  if (!mainWindow || mainWindow.isDestroyed() || quitting) return;
  try {
    const list = await studio.getJson('/api/projects');
    projects = (Array.isArray(list) ? list : []).slice().reverse().map((p) => ({ id: String(p.id), name: String(p.name || p.id) }));   // the API lists oldest change first
    currentProject = await mainWindow.webContents.executeJavaScript("(() => { try { return localStorage.getItem('animator.project'); } catch { return null; } })()");
  } catch { return; }   // the studio is busy or the page is loading: keep what the menu has
  rebuildMenuIfChanged();
}

function trackWorkspace(wc) {
  let ws = 'studio';
  try { ws = new URLSearchParams(new URL(wc.getURL()).hash.slice(1)).get('ws') || 'studio'; } catch { /* keep studio */ }
  workspace = menu.WORKSPACES.some(([id]) => id === ws) ? ws : 'studio';
  rebuildMenuIfChanged();
}

function rebuildMenuIfChanged() {
  if (JSON.stringify([projects, currentProject, workspace]) !== menuSignature) installMenu();
}

// -------------------------------------------------------------------------------------- watch, help and about windows
function openWatch() {
  if (watchWindow && !watchWindow.isDestroyed()) { watchWindow.show(); watchWindow.focus(); return; }
  watchWindow = new BrowserWindow(windowOptions({ width: 1280, height: 800, backgroundColor: '#0b0d10', webPreferences: {} }));
  watchWindow.once('ready-to-show', () => watchWindow.show());
  watchWindow.on('closed', () => { watchWindow = null; });
  keepInside(watchWindow.webContents);
  watchWindow.loadURL(`${BASE}/watch`);
}

function openHelp(section) {
  if (!helpWindow || helpWindow.isDestroyed()) {
    helpWindow = new BrowserWindow(windowOptions({ width: 880, height: 780, webPreferences: {} }));
    helpWindow.once('ready-to-show', () => helpWindow.show());
    helpWindow.on('closed', () => { helpWindow = null; });
    helpWindow.webContents.setWindowOpenHandler(({ url }) => { openExternal(url); return { action: 'deny' }; });
    helpWindow.webContents.on('will-navigate', (event) => event.preventDefault());   // only this page, scrolled to a section
  }
  helpWindow.loadFile(path.join(__dirname, 'help.html'), { hash: section });
  helpWindow.show();
  helpWindow.focus();
}

function showAbout() {
  const icon = appIcon();
  messageBox(target(), {
    type: 'info', title: 'About Animator', message: 'Animator', noLink: true, buttons: ['OK'],
    ...(icon ? { icon: icon.resize({ width: 64, height: 64 }) } : {}),
    detail: [`Version ${app.getVersion()}`, 'An agent-operated animation studio.', '',
      `Electron ${process.versions.electron}`, `Chromium ${process.versions.chrome}`, `Node.js ${process.versions.node}`, '',
      `Studio: ${BASE}`, `Data: ${dataDir()}`].join('\n'),
  });
}

if (!relaunching) {
  if (app.requestSingleInstanceLock()) run(); else app.quit();
}
