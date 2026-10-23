'use strict';
// The application menu, as a template for Electron's Menu.buildFromTemplate. No Electron in here, so the tests can walk it.
//
//   send(name, args)  runs a command in the studio page; web/js/desktop.js must handle every name in PAGE_COMMANDS
//   act               what the window system does (main.cjs): see ACTIONS
//
// Items use explicit handlers on the window the person is working in, never Electron's roles: a role acts on "the focused
// window", and a global menu bar may have taken the focus when it is clicked.
// Accelerators the page or Chromium already answers themselves (Space and the arrow keys of the timeline, the text editing
// keys) are only displayed (registerAccelerator: false): registering them would also fire them when a dialog has the focus.

const PAGE_COMMANDS = ['newProject', 'newShot', 'openProject', 'exportShot', 'exportProject', 'settings', 'workspace',
  'undo', 'redo', 'play', 'prevFrame', 'nextFrame', 'firstFrame', 'lastFrame'];
const ACTIONS = ['openDataFolder', 'watch', 'help', 'about', 'close', 'quit', 'minimize', 'reload', 'zoomReset', 'zoomIn',
  'zoomOut', 'fullScreen', 'devTools', 'cut', 'copy', 'paste', 'selectAll'];
// Workspace id (the `ws` of the page's URL hash, #ws=<id>&asset=<id>) and its menu label.
const WORKSPACES = [['studio', 'Studio'], ['script', 'Script'], ['character', 'Characters'], ['outfit', 'Outfits'], ['accessory', 'Accessories'],
  ['prop', 'Props'], ['environment', 'Environments']];
const MAX_PROJECTS = 50;

// A project's name as a menu label: one short line, with & kept from being read as a mnemonic.
function projectLabel(name) {
  let s = String(name ?? '').replace(/\s+/g, ' ').trim() || 'Untitled';
  if (s.length > 48) s = `${s.slice(0, 47)}…`;
  return s.replace(/&/g, '&&');
}

// projects: [{id, name}] most recent first; currentProject: the open project's id; workspace: one of WORKSPACES
function build({ projects = [], currentProject = null, workspace = 'studio', send, act }) {
  const page = (name, args) => () => send(name, args);
  const shown = (accelerator) => ({ accelerator, registerAccelerator: false });
  const separator = () => ({ type: 'separator' });
  const openProject = projects.length
    ? projects.slice(0, MAX_PROJECTS).map((p) => ({ type: 'radio', label: projectLabel(p.name), checked: p.id === currentProject, click: page('openProject', { id: p.id }) }))
    : [{ label: 'No projects yet', enabled: false }];
  if (projects.length > MAX_PROJECTS) openProject.push(separator(), { label: `${projects.length - MAX_PROJECTS} more in the project list`, enabled: false });

  return [
    { label: 'File', submenu: [
      { label: 'New Project…', accelerator: 'CmdOrCtrl+N', click: page('newProject') },
      { label: 'New Shot…', accelerator: 'CmdOrCtrl+Shift+N', click: page('newShot') },
      { label: 'Open Project', submenu: openProject },
      separator(),
      { label: 'Export Shot…', accelerator: 'CmdOrCtrl+E', click: page('exportShot') },
      { label: 'Export Project…', accelerator: 'CmdOrCtrl+Shift+E', click: page('exportProject') },
      separator(),
      { label: 'Open Data Folder', click: () => act.openDataFolder() },
      { label: 'Settings…', accelerator: 'CmdOrCtrl+,', click: page('settings') },
      separator(),
      { label: 'Close Window', accelerator: 'CmdOrCtrl+W', click: () => act.close() },
      { label: 'Quit', accelerator: 'CmdOrCtrl+Q', click: () => act.quit() },
    ] },
    { label: 'Edit', submenu: [
      { label: 'Undo', ...shown('CmdOrCtrl+Z'), click: page('undo') },
      { label: 'Redo', ...shown('CmdOrCtrl+Shift+Z'), click: page('redo') },
      separator(),
      { label: 'Cut', ...shown('CmdOrCtrl+X'), click: () => act.cut() },
      { label: 'Copy', ...shown('CmdOrCtrl+C'), click: () => act.copy() },
      { label: 'Paste', ...shown('CmdOrCtrl+V'), click: () => act.paste() },
      { label: 'Select All', ...shown('CmdOrCtrl+A'), click: () => act.selectAll() },
    ] },
    { label: 'View', submenu: [
      ...WORKSPACES.map(([ws, label], i) => ({ type: 'radio', label, accelerator: `CmdOrCtrl+${i + 1}`, checked: ws === workspace, click: page('workspace', { ws }) })),
      separator(),
      { label: 'Watch Window', accelerator: 'CmdOrCtrl+Shift+M', click: () => act.watch() },
      separator(),
      { label: 'Reload', accelerator: 'CmdOrCtrl+R', click: () => act.reload() },
      separator(),
      { label: 'Actual Size', accelerator: 'CmdOrCtrl+0', click: () => act.zoomReset() },
      { label: 'Zoom In', accelerator: 'CmdOrCtrl+Plus', click: () => act.zoomIn() },
      { label: 'Zoom Out', accelerator: 'CmdOrCtrl+-', click: () => act.zoomOut() },
      separator(),
      { label: 'Toggle Full Screen', accelerator: 'F11', click: () => act.fullScreen() },
      { label: 'Developer Tools', accelerator: 'CmdOrCtrl+Shift+I', click: () => act.devTools() },
    ] },
    { label: 'Playback', submenu: [
      { label: 'Play/Pause', ...shown('Space'), click: page('play') },
      { label: 'Previous Frame', ...shown('Left'), click: page('prevFrame') },
      { label: 'Next Frame', ...shown('Right'), click: page('nextFrame') },
      { label: 'First Frame', ...shown('Home'), click: page('firstFrame') },
      { label: 'Last Frame', ...shown('End'), click: page('lastFrame') },
    ] },
    { label: 'Window', submenu: [
      { label: 'Minimize', accelerator: 'CmdOrCtrl+M', click: () => act.minimize() },
      { label: 'Close', click: () => act.close() },
    ] },
    { label: 'Help', submenu: [
      { label: 'How Animator Works', accelerator: 'F1', click: () => act.help('how') },
      { label: 'Keyboard Shortcuts', accelerator: 'CmdOrCtrl+/', click: () => act.help('keys') },
      separator(),
      { label: 'About Animator', click: () => act.about() },
    ] },
  ];
}

module.exports = { PAGE_COMMANDS, ACTIONS, WORKSPACES, MAX_PROJECTS, projectLabel, build };
