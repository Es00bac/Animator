'use strict';
// A stand-in for the `electron` module, just enough for electron/main.cjs to run under plain Node: windows, menus and dialogs
// are recorded, not drawn, and a window "loads" a page by emitting ready-to-show and did-finish-load on the next tick.
// main.cjs reads `electron` through Module._load, so install() makes require('electron') answer with this.
const { EventEmitter } = require('node:events');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');

function create({ userData, localProject = null, answers = [] }) {
  const windows = [];
  const ready = {};
  ready.promise = new Promise((resolve) => { ready.resolve = resolve; });
  const record = { external: [], dialogs: [], openedPaths: [], clipboard: [], popups: [] };
  let focused = null;

  const app = Object.assign(new EventEmitter(), {
    name: 'Animator', locked: true, lockCalls: 0, switches: [], relaunched: null, exited: null, quits: 0, quitDone: false,
    commandLine: { appendSwitch: (k, v) => app.switches.push([k, v]) },
    setName(n) { app.name = n; },
    getVersion: () => '0.1.0-test',
    getPath: (n) => (n === 'userData' ? userData : path.join(userData, n)),
    requestSingleInstanceLock: () => { app.lockCalls += 1; return app.locked; },
    relaunch: (o) => { app.relaunched = o; },
    exit: (code) => { app.exited = code; },
    whenReady: () => ready.promise,
    quit() {
      app.quits += 1;
      const event = { prevented: false, preventDefault() { this.prevented = true; } };
      app.emit('before-quit', event);
      if (event.prevented) return;
      app.quitDone = true;
      for (const w of [...windows]) if (!w.destroyed) w.destroy();
    },
  });

  class WebContents extends EventEmitter {
    constructor(win) {
      super();
      Object.assign(this, { win, url: '', sent: [], zoom: 0, loading: false, reloads: 0, edits: [], devtools: 0, openHandler: null });
    }
    send(channel, payload) { this.sent.push([channel, payload]); }
    getURL() { return this.url; }
    isLoading() { return this.loading; }
    setWindowOpenHandler(fn) { this.openHandler = fn; }
    executeJavaScript() { return Promise.resolve(localProject); }
    setZoomLevel(v) { this.zoom = v; }
    getZoomLevel() { return this.zoom; }
    reload() { this.reloads += 1; }
    toggleDevTools() { this.devtools += 1; }
    cut() { this.edits.push('cut'); }
    copy() { this.edits.push('copy'); }
    paste() { this.edits.push('paste'); }
    selectAll() { this.edits.push('selectAll'); }
  }

  class BrowserWindow extends EventEmitter {
    constructor(options) {
      super();
      Object.assign(this, { options, destroyed: false, visible: false, menu: undefined, minimized: false, maximized: false, fullScreen: false, loaded: [] });
      this.webContents = new WebContents(this);
      this.bounds = { x: options.x ?? 100, y: options.y ?? 100, width: options.width, height: options.height };
      windows.push(this);
    }
    static getAllWindows() { return windows.filter((w) => !w.destroyed); }
    static getFocusedWindow() { return focused && !focused.destroyed ? focused : null; }
    loadURL(url) { this.loaded.push(url); this.webContents.url = url; this.#loaded(); }
    loadFile(file, o = {}) {
      const q = o.query ? `?${new URLSearchParams(o.query)}` : '';
      this.loaded.push(file);
      this.webContents.url = `file://${file}${q}${o.hash ? `#${o.hash}` : ''}`;
      this.#loaded();
    }
    #loaded() {
      setImmediate(() => {
        if (this.destroyed) return;
        this.emit('ready-to-show');
        this.webContents.emit('did-finish-load');
      });
    }
    show() { this.visible = true; }
    hide() { this.visible = false; }
    focus() { focused = this; app.emit('browser-window-focus', {}, this); this.emit('focus'); }
    isFocused() { return focused === this; }
    isDestroyed() { return this.destroyed; }
    isMinimized() { return this.minimized; }
    restore() { this.minimized = false; }
    minimize() { this.minimized = true; }
    maximize() { this.maximized = true; }
    isMaximized() { return this.maximized; }
    setFullScreen(v) { this.fullScreen = v; }
    isFullScreen() { return this.fullScreen; }
    getNormalBounds() { return this.bounds; }
    setMenu(m) { this.menu = m; }
    removeMenu() { this.menu = null; }
    close() { this.emit('close', { preventDefault() {} }); this.destroy(); }
    destroy() {
      if (this.destroyed) return;
      this.destroyed = true;
      if (focused === this) focused = null;
      this.emit('closed');
      if (!windows.some((w) => !w.destroyed)) app.emit('window-all-closed');
    }
  }

  class Menu {
    constructor(template) { this.template = template; }
    static buildFromTemplate(template) { return new Menu(template); }
    static setApplicationMenu(m) { Menu.applicationMenu = m; for (const w of windows) if (!w.destroyed && w.menu !== null) w.menu = m; }
    static getApplicationMenu() { return Menu.applicationMenu || null; }
    popup(o) { record.popups.push([this.template, o]); }
  }

  const electron = {
    app, BrowserWindow, Menu,
    dialog: {
      showMessageBox: async (...args) => {
        const options = args[args.length - 1];
        record.dialogs.push({ parent: args.length > 1 ? args[0] : null, options });
        return { response: answers.length ? answers.shift() : 0 };
      },
    },
    shell: {
      openExternal: async (url) => { record.external.push(url); },
      openPath: async (p) => { record.openedPaths.push(p); return ''; },
    },
    session: { defaultSession: { setPermissionRequestHandler(fn) { this.request = fn; }, setPermissionCheckHandler(fn) { this.check = fn; } } },
    nativeImage: { createFromPath: (p) => ({ isEmpty: () => !fs.existsSync(p), resize() { return this; } }) },
    nativeTheme: { shouldUseDarkColors: false },
    clipboard: { writeText: (t) => record.clipboard.push(t) },
    screen: {
      getAllDisplays: () => [{ workArea: { x: 0, y: 0, width: 1920, height: 1080 } }],
      getPrimaryDisplay: () => ({ workArea: { x: 0, y: 0, width: 1920, height: 1080 } }),
    },
  };
  return { electron, app, windows, ready, record, mainWindow: () => windows.find((w) => w.options.preload || w.options.webPreferences?.preload) };
}

// Make require('electron') answer with `electron` until the returned function is called.
function install(electron) {
  const load = Module._load;
  Module._load = function patched(request, ...rest) { return request === 'electron' ? electron : load.call(this, request, ...rest); };
  return () => { Module._load = load; };
}

// Resolve when check() returns something truthy; it is polled, because main.cjs does its work in promises and timers.
async function until(check, what, ms = 20000) {
  const end = Date.now() + ms;
  for (;;) {
    const v = check();
    if (v) return v;
    if (Date.now() > end) throw new Error(`timed out waiting for ${what}`);
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
}

// The leaf menu item with these labels (path through the submenus), from the application menu.
function item(menu, ...labels) {
  let items = menu.template;
  let found = null;
  for (const label of labels) {
    found = items.find((i) => i.label === label);
    if (!found) throw new Error(`no menu item ${labels.join(' > ')} (at ${label})`);
    items = found.submenu || [];
  }
  return found;
}

module.exports = { create, install, until, item };
