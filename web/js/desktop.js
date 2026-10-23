// Desktop app bridge. app.js loads this module only when the page runs inside the Animator desktop app (electron/), where
// window.animatorDesktop exists, so a normal browser never fetches it. The app's menus send {name, args} (electron/menu.cjs
// lists the names); each command here does what the matching button, control or URL hash does, so the menu and the
// interface cannot disagree. Dialogs are the interface's own (ctx.form), and every change still goes through the API.

const WORKSPACES = ['studio', 'script', 'character', 'outfit', 'accessory', 'prop', 'environment'];
const MODES = [['final', 'Final: only approved art'], ['animatic', 'Animatic: stand-ins for unfinished pieces']];
const READY_MS = 15000;
let mounted = false;

export function mount(ctx) {
  const bridge = window.animatorDesktop;
  if (!bridge || mounted) return;
  mounted = true;
  bridge.onCommand((command) => run(ctx, command));
}

async function run(ctx, command) {
  const fn = Object.hasOwn(COMMANDS, command?.name) ? COMMANDS[command.name] : null;
  if (!fn) { console.warn('desktop: no such command', command?.name); return; }
  try {
    await ready(ctx);
    await fn(ctx, command.args || {});
  } catch (e) {
    ctx.toast(e?.message || String(e), 'error');
  }
}

// A menu click can arrive while the interface is still loading: wait until its first data is in (app.js boot() wires the
// top bar before it loads that).
function ready(ctx) {
  return new Promise((resolve, reject) => {
    const t0 = Date.now();
    const check = () => {
      if (ctx.state.overview) resolve();
      else if (Date.now() - t0 > READY_MS) reject(new Error('The studio is still loading'));
      else setTimeout(check, 100);
    };
    check();
  });
}

const dialogOpen = () => (document.querySelector('#modal-root')?.children.length || 0) > 0;

function press(selector) {
  const button = document.querySelector(selector);
  if (!button) throw new Error('That control is not on the page');
  button.click();
}

const COMMANDS = {
  // The top bar's own buttons.
  newProject: () => { if (!dialogOpen()) press('#new-project'); },
  newShot: () => { if (!dialogOpen()) press('#new-shot'); },
  settings: () => { if (!dialogOpen()) press('#settings-open'); },
  openProject: (ctx, { id }) => (id ? ctx.openProject(id) : undefined),
  exportShot,
  exportProject,
  workspace: (_ctx, { ws }) => setWorkspace(ws),
  undo: () => undo(false),
  redo: () => undo(true),
  play: playPause,
  prevFrame: (ctx) => step(ctx, -1),
  nextFrame: (ctx) => step(ctx, 1),
  firstFrame: (ctx) => ctx.setFrame(0),
  lastFrame: (ctx) => ctx.setFrame(1e9),   // setFrame clamps it to the shot's last frame
};

// The workspace switcher follows the URL hash: #ws=<studio|script|character|outfit|accessory|prop|environment>&asset=<id>.
// A different workspace has no use for the asset the last one had open.
function setWorkspace(ws) {
  if (!WORKSPACES.includes(ws)) throw new Error(`There is no workspace called ${ws}`);
  const hash = new URLSearchParams(location.hash.replace(/^#/, ''));
  if ((hash.get('ws') || 'studio') === ws) return;
  hash.set('ws', ws);
  hash.delete('asset');
  location.hash = hash.toString();
}

// The timeline's transport buttons carry the real logic (stopping playback, rewinding at the end): click them, and only if
// the timeline is not there do what they do.
const transport = (label) => document.querySelector(`.tl-transport button[aria-label^="${label}"]`);

function playPause(ctx) {
  const button = document.querySelector('.tl-transport .tl-btn.play');
  if (button) { button.click(); return; }
  if (!ctx.state.shot) return;
  ctx.state.playing = !ctx.state.playing;
  ctx.emit('playing', ctx.state.playing);
}

function step(ctx, n) {
  const button = transport(n < 0 ? 'Back one frame' : 'Forward one frame');
  if (button) { button.click(); return; }
  ctx.state.playing = false;
  ctx.setFrame(ctx.state.frame + n);
}

// Undo and redo belong to whoever has the focus. A page editor that keeps its own history (the floor-plan editor) answers
// the same Ctrl+Z it would get from the keyboard; failing that, the text box that has the focus undoes its own typing.
function undo(redo) {
  const target = document.activeElement || document.body;
  const key = new KeyboardEvent('keydown', { key: 'z', code: 'KeyZ', ctrlKey: true, shiftKey: redo, bubbles: true, cancelable: true, composed: true });
  target.dispatchEvent(key);
  if (!key.defaultPrevented) document.execCommand(redo ? 'redo' : 'undo');
}

// Export dialogs. They ask what the Shot panel's Export box asks, starting from the choices that box keeps (localStorage
// animator.export). The box also lists what is exporting and offers the download, so when it is on the page the choices are
// set on its own controls and its own button is pressed; if it is not (or not as this code knows it) the export starts
// through the same API route the button uses.
function exportOptions() {
  const options = { format: 'mp4', mode: 'final', rig: false };
  try { Object.assign(options, JSON.parse(localStorage.getItem('animator.export') || '{}')); } catch { /* the defaults */ }
  return options;
}

function keepExportOptions(options) {
  try { localStorage.setItem('animator.export', JSON.stringify(options)); } catch { /* storage unavailable */ }
}

// Set the box to `choices` ({format, mode, rig}, any may be missing) and press its button called `label`. False if the box
// is not there, or lacks a control it needs: nothing has been touched then.
function viaExportBox(label, choices) {
  const box = document.querySelector('.sp-exportbox');
  if (!box) return false;
  const go = [...box.querySelectorAll('.sp-actions button')].find((b) => b.textContent.trim() === label);
  const segments = Object.entries({ Format: choices.format, Quality: choices.mode }).filter(([, value]) => value !== undefined)
    .map(([group, value]) => box.querySelector(`.sp-seg[aria-label="${group}"] button[data-v="${value}"]`));
  const rig = box.querySelector('.sp-check input');
  if (!go || segments.some((b) => !b) || (choices.rig !== undefined && !rig)) return false;
  segments.forEach((b) => b.click());
  if (choices.rig !== undefined && rig.checked !== choices.rig) { rig.checked = choices.rig; rig.dispatchEvent(new Event('change', { bubbles: true })); }
  go.click();
  return true;
}

async function exportShot(ctx) {
  if (dialogOpen()) return;
  const shot = ctx.state.shot;
  if (!shot) { ctx.toast('Open a shot first', 'warn'); return; }
  const was = exportOptions();
  const v = await ctx.form(`Export “${shot.name}”`, [
    { name: 'format', label: 'Format', type: 'select', value: was.format, options: [['mp4', 'MP4 video'], ['png', 'PNG frames (a zip of numbered pictures)']] },
    { name: 'mode', label: 'Quality', type: 'select', value: was.mode, options: MODES },
    { name: 'rig', label: 'Show the rig', type: 'checkbox', value: !!was.rig, help: 'Draw the animated rig over the characters on every frame, even where a drawing is held.' },
  ], 'Export');
  if (!v) return;
  const choices = { format: v.format, mode: v.mode, rig: v.rig };
  ctx.showTab('left', 'shot');   // where the export's progress and download link appear
  if (viaExportBox('Export', choices)) return;
  keepExportOptions({ ...was, ...choices });
  await ctx.api.post(`/api/shots/${shot.id}/export`, { format: v.format, mode: v.mode, rig: v.rig ? 0.65 : 0 });
  ctx.toast('Export started — it keeps running while you work', 'ok');
}

async function exportProject(ctx) {
  if (dialogOpen()) return;
  const project = ctx.state.project;
  if (!project) { ctx.toast('Open a project first', 'warn'); return; }
  const was = exportOptions();
  const v = await ctx.form(`Export “${project.name}”`, [
    { name: 'mode', label: 'Quality', type: 'select', value: was.mode, options: MODES, help: 'Every shot of the project, joined into one MP4.' },
  ], 'Export');
  if (!v) return;
  ctx.showTab('left', 'shot');
  if (viaExportBox('Whole project', { mode: v.mode })) return;
  keepExportOptions({ ...was, mode: v.mode });
  await ctx.api.post(`/api/projects/${project.id}/export`, { mode: v.mode });
  ctx.toast('Exporting every shot as one video — it keeps running while you work', 'ok');
}
