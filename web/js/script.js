// The Script workspace: the person writes or dictates the screenplay, the director turns it into the production and keeps
// everything linked to the lines it came from (docs/design.md "Script").
//   left    the scenes with their breakdown status (not started / partly made / made / needs update), the speaking roles and the
//           places, with what the library already has for them
//   centre  the screenplay. It is read as a page: each line carries small tags for what it made (character, voice, place, scene,
//           shot, movement, spoken take, effect, music) and a mark when the line changed after they were made; a tag opens that
//           thing. Clicking the text (or "Edit the script") switches to the plain Fountain text, which saves by itself.
//   right   a director conversation scoped to the Script workspace (the breakdown desk), with three shortcuts
//
// Saving. The text saves a moment after you stop typing. Nothing asks for a reason while the lines you change have made
// nothing; once they have, the studio answers 428 and a one-line box above the text asks why (the director reads the reason with
// your change); the change is saved when you give it. If the director saved a newer version meanwhile, you choose which to keep.
//
// hooks (workspaces.js): openAsset(link), openShot(shotId, frame, castId), onScene(number)
import { api, setReason } from './api.js';
import { el } from './ui.js';
import { createChat } from './director.js';
import { debounced } from './review.js';
import { STATUS, badgesOf, elementAtLine, firstScene, lineAtOffset, offsetOfLine, saveNote, sceneOf, staleCounts, summaryLine } from './script-model.js';

const SAVE_MS = 900;
const SCENE_KEY = 'animator.script.scene.'; // + project id: the scene last open there
const remember = (pid, n) => { try { if (pid && n) localStorage.setItem(SCENE_KEY + pid, n); } catch { /* private mode */ } };
const recall = (pid) => { try { return localStorage.getItem(SCENE_KEY + pid); } catch { return null; } };

const TIPS = [
  ['INT. KITCHEN - NIGHT', 'A line that starts with INT. or EXT. begins a scene (where, and when).'],
  ['Mara sits at the table.', 'Any other line is action: what we see and hear.'],
  ['MARA', 'A name in capitals, then the words on the next line, is dialogue.'],
  ['(whispering)', 'In brackets, under the name, is how the words are said.'],
  ['CUT TO:', 'Capitals ending in TO: is a transition. [[Notes in double brackets]] are for the director.'],
];
const EXAMPLE = 'INT. KITCHEN - NIGHT\n\nMara sits at the table, a cold coffee in front of her. Rain on the window.\n\nMARA\n(whispering)\nI never wanted this.\n';

export async function mountScript(host, ctx, hooks = {}) {
  const S = { pid: null, view: null, raw: '', scene: null, wanted: null, mode: 'page', save: 'saved', detail: '', needWhy: '', remote: null, dirty: false, busy: false, again: false, sent: '', timer: 0, quiet: 0, tips: false };
  const projectName = () => ctx.state.overview?.projects?.find((p) => p.id === S.pid)?.name || ctx.state.project?.name || '';
  const scene = () => sceneOf(S.view, S.scene);
  const hasText = () => !!S.view && S.view.text.trim().length > 0;

  // ---- the three columns --------------------------------------------------------------------------------------------------
  const left = el('aside', { class: 'panel ws-left scr-left' });
  const center = el('section', { class: 'ws-center scr-center' });
  const right = el('aside', { class: 'panel ws-right' });
  const dir = el('div', { class: 'ws-dir' });
  right.append(dir);
  host.replaceChildren(left, center, right);

  // left
  const picker = el('select', { 'aria-label': 'Project', title: 'The project whose script this is. Each project has one script.', onchange: (e) => e.target.value && ctx.openProject(e.target.value) });
  const newProject = el('button', { class: 'sm ghost', title: 'Start a new project', onclick: () => document.getElementById('new-project')?.click() }, '+ Project');
  const summary = el('p', { class: 'p-hint scr-sum' });
  const scenesBox = el('div', { class: 'scr-scenes p-scroll', role: 'list' });
  const rolesBox = el('div', { class: 'scr-extra' });
  left.append(el('div', { class: 'ws-lh scr-lh' }, el('h2', {}, 'Script'), picker, newProject), summary, scenesBox, rolesBox);

  // centre
  const title = el('h2', { class: 'scr-title' });
  const ver = el('span', { class: 'p-hint scr-ver' });
  const saveState = el('span', { class: 'scr-save', role: 'status' });
  const editBtn = el('button', { class: 'primary', onclick: () => startEdit(), title: 'Type or dictate the script as plain text. It saves by itself.' }, 'Edit the script');
  const doneBtn = el('button', { onclick: () => stopEdit(), title: 'Save and go back to the page with its tags' }, 'Done');
  const tipsBtn = el('button', { class: 'ghost', onclick: () => { S.tips = !S.tips; drawBar(); }, title: 'A 30-second guide to writing a screenplay as plain text' }, 'How to write it');
  const hint = el('p', { class: 'p-hint scr-hint' });
  const bar = el('div', { class: 'scr-bar' }, el('div', { class: 'scr-bar-l' }, title, ver, saveState), el('div', { class: 'scr-bar-r' }, tipsBtn, editBtn, doneBtn));
  const tips = el('div', { class: 'scr-tips', hidden: true });
  const banner = el('div', { class: 'scr-banner', hidden: true });
  const whyMsg = el('span', { class: 'scr-why-msg' });
  const whyIn = el('input', { class: 'scr-why-in', placeholder: 'e.g. she is angrier now', 'aria-label': 'Why are you changing these lines?', onkeydown: (e) => { if (e.key === 'Enter') giveWhy(); } });
  const why = el('div', { class: 'scr-why', hidden: true }, el('b', {}, 'Why this change?'), whyMsg, whyIn,
    el('button', { class: 'primary sm', onclick: () => giveWhy(), title: 'Save the change and tell the director why' }, 'Save this change'),
    el('button', { class: 'sm ghost', onclick: () => discard(), title: 'Throw away what you typed and go back to the saved script' }, 'Discard my changes'));
  const conflict = el('div', { class: 'scr-conflict', hidden: true }, el('b', {}, 'The script was changed while you were editing it.'),
    el('span', { class: 'p-hint' }, ' Nothing is lost: earlier versions are kept.'),
    el('button', { class: 'sm', onclick: () => keepMine(), title: 'Save what you typed over the new version' }, 'Keep what I typed'),
    el('button', { class: 'sm', onclick: () => takeTheirs(), title: 'Replace what you typed with the new version' }, 'Use the new version'));
  const page = el('div', { class: 'scr-page', hidden: false });
  const ta = el('textarea', { class: 'scr-text', hidden: true, spellcheck: 'true', 'aria-label': 'The screenplay, as plain Fountain text', placeholder: 'Start writing…' });
  const body = el('div', { class: 'scr-body' }, page, ta);
  center.append(bar, hint, tips, banner, why, conflict, body);

  // ---- loading ----------------------------------------------------------------------------------------------------------------
  async function load() {
    const pid = S.pid;
    if (!pid) { S.view = null; drawAll(); return; }
    try {
      const v = await api.get(`/api/script?project_id=${pid}`);
      if (S.pid !== pid) return;
      const raw = JSON.stringify(v); // the studio republishes often while the director works: redraw only when something changed
      if (raw !== S.raw) { S.raw = raw; adopt(v); }
    } catch (e) { ctx.toast(e.message, 'error'); }
  }
  const reload = debounced(load, 350);

  function adopt(v) {
    const mine = S.view;
    if (S.mode === 'edit' && mine) {
      if (v.version > mine.version && v.text !== ta.value && v.text !== S.sent) {
        if (S.dirty) { S.remote = v; S.save = 'conflict'; } // someone else saved while we have unsaved typing
        else { const at = ta.selectionStart; ta.value = v.text; ta.setSelectionRange(at, at); S.view = v; }
      } else if (v.version >= mine.version) S.view = v;
    } else S.view = v;
    if (!scene()) S.scene = (firstScene(S.view) || {}).number || null;
    drawAll();
  }

  async function setProject(id) {
    if (id === S.pid) return;
    if (S.mode === 'edit') await stopEdit(true);
    S.pid = id || null;
    S.view = null; S.raw = ''; S.remote = null; S.needWhy = ''; S.dirty = false; S.save = 'saved';
    S.scene = id ? recall(id) : null;
    drawAll();
    await load();
    wantedScene();
    chat?.sync();
  }
  // A link names a scene (#ws=script&scene=2) before the project may have arrived: go there once the script is here.
  function wantedScene() {
    if (!S.wanted || !S.view) return;
    const n = S.wanted;
    S.wanted = null;
    if (sceneOf(S.view, n)) pickScene(n);
  }

  // ---- drawing: the left column -----------------------------------------------------------------------------------------
  function drawPicker() {
    const projects = ctx.state.overview?.projects || [];
    picker.replaceChildren(...(projects.length ? [...(S.pid ? [] : [el('option', { value: '', selected: true, disabled: true }, 'Choose a project…')]),
      ...projects.map((p) => el('option', { value: p.id, selected: p.id === S.pid }, p.name))] : [el('option', {}, 'No projects yet')]));
    picker.disabled = !projects.length;
  }
  function drawLeft() {
    drawPicker();
    summary.textContent = !S.pid ? 'Open or start a project: each project has one script.' : S.view ? summaryLine(S.view) : 'Loading…';
    const v = S.view, list = (v?.scenes || []).filter((s) => !s.preamble);
    scenesBox.replaceChildren(...(list.length ? list.map(sceneRow) : [el('p', { class: 'p-hint scr-none' }, S.pid && v ? 'Scenes appear here as you write them. A scene starts with a line like INT. KITCHEN - NIGHT.' : '')]));
    const roles = v?.summary?.characters || [], places = v?.summary?.locations || [];
    rolesBox.replaceChildren(
      ...(roles.length ? [el('h3', {}, 'Speaking roles'), el('p', { class: 'p-hint' }, 'Each needs a character and a voice before its lines can be recorded.'),
        ...roles.map((r) => el('button', { class: 'scr-role', title: r.asset_id ? `Open ${r.name} in the library` : `${r.name} is not in the library yet. The director makes the character when it breaks a scene down; click to ask it to make ${r.name} now.`,
          onclick: () => (r.asset_id ? hooks.openAsset?.({ kind: 'character', asset_id: r.asset_id })
            : (chat?.fill(`Make a character for ${r.name} from the script: describe them from what the scenes say about them, and give them a voice that fits.`), chat?.focus())) },
        el('b', {}, r.name), el('span', { class: 'p-hint' }, `${r.lines} line${r.lines === 1 ? '' : 's'}`),
        el('span', { class: `scr-pill ${r.asset_id ? 'ok' : ''}` }, r.asset_id ? 'in library' : 'no character'), el('span', { class: `scr-pill ${r.voice ? 'ok' : ''}` }, r.voice ? 'voice' : 'no voice')))] : []),
      ...(places.length ? [el('h3', {}, 'Places'), ...places.map((p) => el('div', { class: 'scr-role static', title: p.asset_id ? `${p.name} has an environment in the library.` : `${p.name} has no environment yet: the director makes one, with a floor plan, when it breaks a scene there down.` }, el('b', {}, p.name), el('span', { class: 'p-hint' }, `scene${p.scenes.length === 1 ? '' : 's'} ${p.scenes.join(', ')}`),
        el('span', { class: `scr-pill ${p.asset_id ? 'ok' : ''}` }, p.asset_id ? 'in library' : 'no environment')))] : []));
  }
  function sceneRow(s) {
    const [label, means] = STATUS[s.status] || STATUS.none;
    return el('button', { class: `scr-scene${s.number === S.scene ? ' on' : ''}`, role: 'listitem', dataset: { scene: s.number }, title: `Scene ${s.number}: ${means}`, onclick: () => pickScene(s.number) },
      el('span', { class: 'scr-n' }, s.number), el('span', { class: 'scr-h' }, s.heading || 'Untitled scene'),
      el('span', { class: `scr-st st-${s.status}` }, label),
      el('span', { class: 'p-hint scr-meta' }, `${s.lines} spoken line${s.lines === 1 ? '' : 's'}${s.characters.length ? ` · ${s.characters.join(', ')}` : ''}`));
  }
  function markScene() { for (const b of scenesBox.querySelectorAll('.scr-scene')) b.classList.toggle('on', b.dataset.scene === S.scene); }

  // ---- drawing: the bar, the banner, the page -------------------------------------------------------------------------------
  function drawBar() {
    const v = S.view, editing = S.mode === 'edit';
    title.textContent = v?.meta?.title || projectName() || 'Script';
    ver.textContent = v?.version ? `version ${v.version}` : '';
    const [text, kind] = saveNote(S.save, S.detail);
    saveState.textContent = editing || S.save === 'error' ? text : '';
    saveState.className = `scr-save ${kind}`;
    editBtn.hidden = editing || !S.pid;
    editBtn.textContent = hasText() ? 'Edit the script' : 'Start writing';
    doneBtn.hidden = !editing;
    tipsBtn.hidden = !S.pid;
    hint.textContent = !S.pid ? '' : editing
      ? 'Type, paste or dictate. It saves by itself. A line that starts with INT. or EXT. begins a scene; “How to write it” shows the rest.'
      : hasText() ? 'Read your script here. The tags on a line show what the director made from it; click a tag to open it, or click the text to edit.'
        : 'Write or dictate your screenplay here, or tell the director your idea on the right and it will write the first scene.';
    tips.hidden = !S.tips || !S.pid;
    if (!tips.hidden) tips.replaceChildren(el('b', {}, 'Writing a screenplay as plain text'), ...TIPS.map(([a, b]) => el('div', { class: 'scr-tip' }, el('code', {}, a), el('span', {}, b))),
      el('button', { class: 'sm', hidden: hasText(), title: 'Puts a small two-line scene in the script so you can see how it is read and edit it', onclick: () => insertExample() }, 'Start from an example'));
    why.hidden = !(editing && S.needWhy);
    whyMsg.textContent = S.needWhy;
    conflict.hidden = !(editing && S.remote);
  }
  function drawBanner() {
    const n = staleCounts(S.view), show = S.mode === 'page' && n.lines > 0;
    banner.hidden = !show;
    if (!show) return;
    const gone = (S.view.stale || []).filter((s) => !s.now);
    banner.replaceChildren(el('div', { class: 'scr-banner-t' }, el('b', {}, `${n.lines} line${n.lines === 1 ? '' : 's'} changed after the director used ${n.lines === 1 ? 'it' : 'them'}`),
      el('span', {}, ` — ${n.items} thing${n.items === 1 ? ' is' : 's are'} out of date.`),
      el('button', { class: 'sm primary', title: 'Fills the message box on the right so the director brings the changed things in line', onclick: () => { chat?.fill('Update what changed in the script: bring everything made from the changed lines in line with them.'); chat?.focus(); } }, 'Ask the director to update')),
    ...(gone.length ? [el('div', { class: 'scr-gone' }, el('b', {}, 'Lines that were removed: '), ...gone.map((g) => el('span', { class: 'scr-was', title: `${g.items.length} thing(s) were made from it` }, g.was)))] : []));
  }
  function tag(b) {
    return el('button', { class: `scr-badge b-${b.cls}${b.state ? ` s-${b.state}` : ''}${b.stale ? ' stale' : ''}`, title: b.title, onclick: (e) => { e.stopPropagation(); open(b.link); } }, b.label);
  }
  const lineText = (e) => (e.kind === 'note' ? `Note: ${e.text}` : e.text);
  // In a scene the director has started, say what is still missing: a spoken line with no sound cue, a heading with no scene.
  function missing(e) {
    const st = sceneOf(S.view, e.scene)?.status, links = e.links || [];
    if (st !== 'partly' && st !== 'stale') return null;
    if (e.kind === 'dialogue' && !links.some((l) => l.type === 'cue') && !(e.stale || []).length) return ['no sound yet', 'This spoken line has no sound cue yet: ask the director to break the scene down, or to make this line.'];
    if (e.kind === 'heading' && !links.some((l) => l.type === 'scene' || l.type === 'shot')) return ['no scene yet', 'The scene is not set up yet: ask the director to break it down.'];
    return null;
  }
  function row(e) {
    const stale = e.stale || [], made = badgesOf(e.links), old = badgesOf(stale.flatMap((s) => s.items)), gap = missing(e);
    return el('div', { class: `scr-row k-${e.kind}${stale.length ? ' is-stale' : ''}${made.length ? ' has-made' : ''}`, dataset: { eid: e.id, line: e.line },
      onclick: () => { if (!String(getSelection()).trim()) startEdit(e.line); }, title: 'Click to edit the text' },
    el('div', { class: 'scr-gut' }, e.kind === 'heading' ? el('span', { class: 'scr-num' }, e.scene) : null),
    el('div', { class: 'scr-line' }, el('div', { class: 'scr-t' }, lineText(e)),
      ...(e.notes || []).map((n) => el('div', { class: 'scr-note' }, `Note: ${n}`)),
      ...stale.map((s) => el('div', { class: 'scr-was-line', title: 'What this line said when the director made things from it' }, 'was: ', el('s', {}, s.was)))),
    el('div', { class: 'scr-badges' }, ...made.map(tag), ...old.map((b) => tag({ ...b, stale: true })), gap ? el('span', { class: 'scr-badge ghost', title: gap[1] }, gap[0]) : null));
  }
  function drawPage() {
    const v = S.view, keep = body.scrollTop;
    page.replaceChildren();
    if (!S.pid) { page.append(emptyCard('No project is open', 'Each project has one script. Choose a project on the left, or start one.', el('button', { class: 'primary', title: 'Opens the form for a new project', onclick: () => document.getElementById('new-project')?.click() }, 'Start a project'))); return; }
    if (!v) { page.append(el('p', { class: 'p-hint scr-none' }, 'Loading the script…')); return; }
    if (!hasText()) {
      page.append(emptyCard('Your script starts here', 'Type it, paste it or dictate it. Write scenes the way screenplays are written; the director reads the same text and builds the production from it.',
        el('div', { class: 'p-btns' }, el('button', { class: 'primary', title: 'Opens the plain text box: type, paste or dictate your screenplay', onclick: () => startEdit() }, 'Start writing'),
          el('button', { class: 'ghost', title: 'A 30-second guide to writing a screenplay as plain text', onclick: () => { S.tips = true; drawBar(); } }, 'How to write it')),
        el('p', { class: 'p-hint' }, 'No script yet? Tell the director your idea in the box on the right: “Write the opening scene from my idea”.')));
      return;
    }
    if (v.meta?.title) page.append(el('header', { class: 'scr-titlepage' }, el('h1', {}, v.meta.title), v.meta.author || v.meta.authors ? el('p', {}, `by ${v.meta.author || v.meta.authors}`) : null));
    let sec = null, current = null;
    for (const e of v.elements) {
      if (e.scene !== current) { current = e.scene; sec = el('section', { class: 'scr-section', dataset: { scene: e.scene } }); page.append(sec); }
      sec.append(row(e));
    }
    body.scrollTop = keep;
  }
  function emptyCard(h, p, ...more) { return el('div', { class: 'scr-empty' }, el('h2', {}, h), el('p', {}, p), ...more); }
  function drawAll() { drawLeft(); drawBar(); drawBanner(); if (S.mode === 'page') drawPage(); chat?.setQuick(quick()); markScene(); }

  // ---- opening what a tag points at ------------------------------------------------------------------------------------------
  function open(link) {
    if (link.type === 'asset') { if (hooks.openAsset) hooks.openAsset(link); return; }
    if (!link.shot_id) { ctx.toast('That has no shot to show yet', 'warn'); return; }
    Promise.resolve(hooks.openShot?.(link.shot_id, link.frame ?? 0, link.cast_id || (link.type === 'cast' ? link.id : null))).catch((e) => ctx.toast(e.message, 'error'));
  }

  // ---- scenes ---------------------------------------------------------------------------------------------------------------------
  function pickScene(n) {
    setScene(n);
    S.quiet = Date.now() + 700;
    if (S.mode === 'edit') { const s = scene(); if (s) place(offsetOfLine(ta.value, s.line)); return; }
    page.querySelector(`.scr-section[data-scene="${CSS.escape(n)}"]`)?.scrollIntoView({ block: 'start', behavior: 'smooth' });
  }
  function setScene(n) {
    if (!n || n === '0' || n === S.scene) return; // '0' is the opening before the first heading: not a scene to break down
    S.scene = n;
    remember(S.pid, n);
    markScene();
    chat?.setQuick(quick());
    chat?.sync(); // "the director also sees" names the open scene
    hooks.onScene?.(n);
  }
  let raf = 0;
  body.addEventListener('scroll', () => {
    if (raf || S.mode !== 'page' || Date.now() < S.quiet) return;
    raf = requestAnimationFrame(() => {
      raf = 0;
      const edge = body.getBoundingClientRect().top + 80;
      let cur = null;
      for (const sec of page.querySelectorAll('.scr-section')) { if (sec.getBoundingClientRect().top <= edge) cur = sec.dataset.scene; else break; }
      if (cur && cur !== '0') setScene(cur);
    });
  });

  // ---- editing the text -----------------------------------------------------------------------------------------------------------
  function caretTop(offset) { // the pixel height of a position in the text, measured on a hidden copy of the box
    const cs = getComputedStyle(ta), m = el('div', {});
    for (const p of ['fontFamily', 'fontSize', 'fontWeight', 'lineHeight', 'letterSpacing', 'whiteSpace', 'overflowWrap', 'tabSize', 'paddingTop', 'paddingRight', 'paddingBottom', 'paddingLeft', 'borderTopWidth', 'borderRightWidth', 'borderBottomWidth', 'borderLeftWidth', 'boxSizing', 'width']) m.style[p] = cs[p];
    Object.assign(m.style, { position: 'absolute', visibility: 'hidden', left: '-9999px', top: '0', height: 'auto' });
    const mark = el('span', {}, '\u200b');
    m.append(document.createTextNode(ta.value.slice(0, offset)), mark);
    document.body.append(m);
    const top = mark.offsetTop;
    m.remove();
    return top;
  }
  function place(offset) { ta.focus(); ta.setSelectionRange(offset, offset); ta.scrollTop = Math.max(0, caretTop(offset) - 60); }
  function startEdit(line) {
    if (!S.view || S.mode === 'edit') return;
    S.mode = 'edit';
    ta.value = S.view.text;
    S.sent = S.view.text; S.dirty = false; S.save = 'saved'; S.needWhy = ''; S.remote = null;
    page.hidden = true; ta.hidden = false; body.classList.add('editing');
    banner.hidden = true;
    drawBar();
    const at = line ? offsetOfLine(ta.value, line) : (scene() && hasText() ? offsetOfLine(ta.value, scene().line) : ta.value.length);
    place(at);
    const here = line && elementAtLine(S.view.elements, line);
    if (here && here.scene !== '0') setScene(here.scene);
  }
  const idle = async () => { for (let i = 0; i < 100 && S.busy; i++) await new Promise((r) => setTimeout(r, 50)); };
  async function stopEdit(silent) {
    if (S.mode !== 'edit') return;
    clearTimeout(S.timer);
    await idle();
    if (S.dirty && !S.remote && !S.needWhy) { await save(); await idle(); } // a save already on its way is waited for, not repeated
    if (S.dirty && silent) ctx.toast('Your last change to the script was not saved (it needs a reason, or the script changed). Open the project again to check.', 'warn');
    if (S.dirty && !silent) { ctx.toast(S.needWhy ? 'Say why you changed those lines first, or discard your changes.' : 'Not saved yet: try again in a moment.', 'warn'); drawBar(); return; }
    const line = lineAtOffset(ta.value, ta.selectionStart), at = elementAtLine(S.view?.elements, line);
    S.mode = 'page'; ta.hidden = true; page.hidden = false; body.classList.remove('editing');
    S.needWhy = ''; S.remote = null; S.dirty = false;
    drawAll();
    if (!silent && at) {
      S.quiet = Date.now() + 700;
      body.querySelector(`.scr-row[data-eid="${CSS.escape(at.id)}"]`)?.scrollIntoView({ block: 'center' });
      setScene(at.scene);
    }
  }
  function insertExample() { if (S.mode !== 'edit') startEdit(); ta.value = EXAMPLE; ta.dispatchEvent(new Event('input')); S.tips = false; drawBar(); place(ta.value.length); }

  function setSave(state, detail = '') { S.save = state; S.detail = detail; drawBar(); }
  function scheduleSave() { clearTimeout(S.timer); S.timer = setTimeout(save, SAVE_MS); }
  async function save() {
    clearTimeout(S.timer);
    if (S.mode !== 'edit' || !S.view) return;
    if (S.busy) { S.again = true; return; }
    const text = ta.value;
    if (text === S.view.text) { S.dirty = false; setSave('saved'); return; }
    if (S.remote) return;
    S.busy = true; S.sent = text;
    setSave('saving');
    try {
      const v = await api.put('/api/script', { project_id: S.pid, text, base_version: S.view.version }, { inline: true });
      S.view = v; S.needWhy = ''; S.dirty = ta.value !== v.text;
      setSave(S.dirty ? 'dirty' : 'saved');
      drawLeft(); chat?.setQuick(quick());
    } catch (e) {
      if (e.status === 428) { S.needWhy = e.message; setSave('reason'); } // the box appears above the text; focus stays where the person is typing
      else if (e.status === 409) { try { S.remote = await api.get(`/api/script?project_id=${S.pid}`); setSave('conflict'); } catch (x) { setSave('error', x.message); } }
      else setSave('error', e.message);
    } finally {
      S.busy = false;
      if (S.again) { S.again = false; if (S.dirty && !S.needWhy && !S.remote && S.save !== 'error') scheduleSave(); }
    }
  }
  function giveWhy() {
    const t = whyIn.value.trim();
    if (!t) { whyIn.focus(); return; }
    setReason(t); // the studio also keeps it for your next edits, as it does for every other change
    whyIn.value = ''; S.needWhy = '';
    drawBar();
    save();
  }
  function discard() { ta.value = S.view.text; S.dirty = false; S.needWhy = ''; setSave('saved'); }
  function keepMine() { S.view = { ...S.view, version: S.remote.version }; S.remote = null; save(); }
  function takeTheirs() { ta.value = S.remote.text; S.view = S.remote; S.sent = S.remote.text; S.remote = null; S.dirty = false; setSave('saved'); drawLeft(); }

  ta.addEventListener('input', () => {
    S.dirty = ta.value !== S.view.text;
    if (!S.dirty) { S.needWhy = ''; setSave('saved'); return; }
    if (S.remote) return setSave('conflict');
    if (S.needWhy) return setSave('reason'); // asked once: it is not asked again for every key, only when it is given
    setSave('dirty');
    scheduleSave();
  });
  ta.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !e.isComposing) { e.preventDefault(); stopEdit(); }
    else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') { e.preventDefault(); save(); }
  });
  const follow = debounced(() => { const at = elementAtLine(S.view?.elements, lineAtOffset(ta.value, ta.selectionStart)); if (at) setScene(at.scene); }, 150);
  ta.addEventListener('keyup', follow);
  ta.addEventListener('click', follow);
  document.addEventListener('visibilitychange', () => { if (document.hidden && S.dirty && !S.needWhy && !S.remote) save(); });

  // ---- the director's conversation --------------------------------------------------------------------------------------------------
  const needs = (n) => {
    if (!S.pid) return 'Open a project first';
    if (n === 'scene') return !hasText() ? 'Write or dictate the script first' : scene() ? '' : 'Open a scene in the list first';
    if (n === 'stale') return staleCounts(S.view).lines ? '' : 'Nothing has changed since the director worked from the script';
    return '';
  };
  function quick() {
    const sc = scene();
    return [
      ['Write the opening scene from my idea', 'Write the opening scene of my script, in Fountain, into the script. Here is my idea: ', null,
        'Fills the message box: add your idea and press Enter. The director writes the scene into your script (and you can edit it).'],
      ['Break down this scene', sc ? `Break down scene ${sc.number} (${sc.heading}) of the script into the production.` : '', 'scene',
        'Asks the director to make the characters and their voices, the place, the scene with its cameras, the staging, the dialogue and the sound for the open scene, and to link each thing to its line.'],
      ['Update what changed', 'Update what changed in the script: bring everything made from the changed lines in line with them.', 'stale',
        'After you edit lines the director had used, asks it to bring the things made from those lines up to date, and nothing else.'],
    ];
  }
  const chat = await createChat(dir, ctx, {
    key: 'animator.director.script', follow: false, wait: false, need: needs, quick: quick(),
    visible: (d) => d.workspace === 'script' && (!d.project_id || d.project_id === S.pid),
    scope: () => ({ workspace: 'script', project_id: S.pid }),
    newHint: () => `A separate conversation about the script of “${projectName()}”, with its own memory. The director here breaks the script down: it may create every kind of library item.`,
    payload: () => ({ project_id: S.pid, script_scene: S.scene, selection: {} }),
    pills: () => [['Workspace', 'Script'], ...(S.pid ? [['Project', projectName()]] : []), ...(scene() ? [['Scene', `${scene().number} ${scene().heading}`.slice(0, 40)]] : [])],
    placeholder: 'Tell the director about your script…  (Enter sends, Shift+Enter adds a line)',
    empty: () => [el('h3', {}, 'Talk to the director about your script'),
      el('p', {}, 'Tell it your idea and it writes the scene into the script. Pick a scene on the left and ask it to break the scene down: it makes the characters and their voices, the place, the scene with its cameras, the staging, the dialogue and the sound, and links each to the line it came from.'),
      el('p', { class: 'p-hint' }, 'When you change a line the director had used, the things made from it are marked “needs update”, and “Update what changed” brings them in line.')],
  });

  // ---- the studio ---------------------------------------------------------------------------------------------------------------------
  ctx.on('project', (p) => { setProject(p?.id || null).catch((e) => console.error(e)); });
  ctx.on('overview', () => { drawPicker(); drawBar(); });
  // What can change a tag or a status: the script, the library, scenes, a shot made or a cast member or cue put in one, a take of a
  // sound cue. A pose or a drawing does not, and a busy director publishes those all the time.
  const relevant = (ev) => {
    const t = ev.type, d = ev.data || {};
    if (/^(script|scene|voice|asset)\./.test(t) || t === 'shot.created' || t === 'shot.deleted') return true;
    if (t === 'shot.updated') return !!(d.cue_id || d.cast_id);
    return t.startsWith('job.') && d.job_type === 'audio';
  };
  ctx.on('event', (ev) => {
    if (!S.pid || host.hidden || !relevant(ev)) return;
    if (ev.type === 'script.updated' && ev.data?.project_id && ev.data.project_id !== S.pid) return;
    if (ev.type === 'script.updated' && ev.agent !== 'user') ctx.toast(`The director changed the script (version ${ev.data?.version}). Earlier versions are kept.`, 'info', 5000);
    if (S.mode === 'edit' && ev.agent === 'user') return; // our own saves
    reload();
  });
  window.addEventListener('beforeunload', (e) => { if (S.dirty) { e.preventDefault(); e.returnValue = ''; } });

  drawAll();
  if (ctx.state.project) await setProject(ctx.state.project.id);
  return {
    // The workspace was opened (or its link changed): `scene` is the scene the link names.
    async show({ scene: wanted } = {}) {
      if (wanted) S.wanted = wanted;
      if (ctx.state.project && ctx.state.project.id !== S.pid) await setProject(ctx.state.project.id);
      else await load();
      if (S.mode === 'page') drawAll();
      wantedScene();
      chat?.sync();
      chat?.refresh();
    },
  };
}
