'use strict';
// The only door between the studio page and the desktop app: the page may listen for menu commands. It sends nothing
// back and cannot reach Node or the main process. Runs sandboxed, so it uses nothing but `electron` and process.
const { contextBridge, ipcRenderer } = require('electron');

const CHANNEL = 'animator:command';
const MAX_WAITING = 50;

// main.cjs hands the app's version down as --animator-version=<x> (webPreferences.additionalArguments).
function argument(name) {
  const prefix = `--${name}=`;
  const found = (Array.isArray(process.argv) ? process.argv : []).find((a) => typeof a === 'string' && a.startsWith(prefix));
  return found ? found.slice(prefix.length) : '';
}

const listeners = new Set();
const waiting = [];   // commands that arrived before the page began listening (a menu click while it loads)

ipcRenderer.on(CHANNEL, (_event, command) => {
  if (!command || typeof command.name !== 'string') return;
  const cmd = { name: command.name, args: command.args && typeof command.args === 'object' ? command.args : {} };
  if (!listeners.size) { if (waiting.length < MAX_WAITING) waiting.push(cmd); return; }
  for (const fn of [...listeners]) { try { fn(cmd); } catch (e) { console.error(e); } }
});

contextBridge.exposeInMainWorld('animatorDesktop', {
  version: argument('animator-version'),
  electron: (process.versions && process.versions.electron) || '',
  // onCommand(fn): fn({name, args}) for each menu command, now and later; returns a function that stops listening.
  onCommand(fn) {
    if (typeof fn !== 'function') throw new TypeError('onCommand needs a function');
    listeners.add(fn);
    for (const cmd of waiting.splice(0)) { try { fn(cmd); } catch (e) { console.error(e); } }
    return () => { listeners.delete(fn); };
  },
});
