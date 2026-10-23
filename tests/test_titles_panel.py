"""The Titles section of the Shot tab (web/js/shotpanel-titles.js) driven under node on a small stand-in for the DOM, against a real
studio over HTTP: kinds, typing words (a preview on the picture before anything is saved), adding, every control of the editor,
the credits, "Ask the director", and the stage's draft. The panel's own code runs; only the browser around it is faked.
No model turn."""

import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from animator import fonts, server

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")

SCRIPT = r"""
import { pathToFileURL } from 'node:url';
const dir = process.env.WEB_JS, base = process.env.STUDIO;
const spec = JSON.parse(process.env.SPEC);

// ---- a small stand-in for the DOM: just what ui.js el(), shotpanel-ui.js and the panel use ------------------------------------
class Node {}
class Text extends Node { constructor(t) { super(); this.data = String(t); this.parentNode = null; } get textContent() { return this.data; } }
class Elem extends Node {
  constructor(tag) {
    super(); this.tag = tag; this.tagName = tag.toUpperCase(); this.children = []; this.attrs = {}; this.style = {}; this.dataset = {};
    this.handlers = {}; this.parentNode = null; this._cls = new Set(); this._value = null; this.checked = false; this.disabled = false; this.hidden = false;
    this.open = false; this.placeholder = ''; this.innerHTML = ''; this.title = '';
  }
  get className() { return [...this._cls].join(' '); }
  set className(v) { this._cls = new Set(String(v).split(/\s+/).filter(Boolean)); }
  get classList() { const s = this._cls; return { add: (...c) => c.forEach((x) => s.add(x)), remove: (...c) => c.forEach((x) => s.delete(x)), contains: (c) => s.has(c),
    toggle: (c, on) => { const want = on === undefined ? !s.has(c) : !!on; if (want) s.add(c); else s.delete(c); return want; } }; }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k === 'value') this._value = String(v);
    if (k === 'checked') this.checked = true;
    if (k === 'disabled') this.disabled = true;
    if (k === 'placeholder') this.placeholder = String(v);
    if (k === 'title') this.title = String(v);
    if (k === 'selected') this.selected = true;
  }
  getAttribute(k) { return this.attrs[k] ?? null; }
  append(...nodes) { for (const n of nodes) { const c = n instanceof Node ? n : new Text(n); c.parentNode = this; this.children.push(c); } }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  get textContent() { return this.children.map((c) => c.textContent).join(''); }
  set textContent(v) { this.children = []; this.append(String(v)); }
  get options() { return this.find((n) => n.tag === 'option'); }
  find(pred, out = []) { for (const c of this.children) { if (c instanceof Elem) { if (pred(c)) out.push(c); c.find(pred, out); } } return out; }
  get value() {
    if (this.tag === 'select') { const o = this.options; const s = o.find((x) => x.selected) || o[0]; return s ? s._value ?? s.textContent : ''; }
    if (this.tag === 'textarea') return this._value ?? this.textContent;
    return this._value ?? '';
  }
  set value(v) {
    if (this.tag === 'select') { let hit = false; for (const o of this.options) { o.selected = !hit && String(o._value) === String(v); hit = hit || o.selected; } return; }
    this._value = String(v);
  }
  addEventListener(t, fn) { (this.handlers[t] ||= []).push(fn); }
  dispatch(t, extra = {}) { const ev = { type: t, target: this, currentTarget: this, key: '', preventDefault() {}, stopPropagation() {}, ...extra }; for (const fn of this.handlers[t] || []) fn(ev); }
  click() { this.dispatch('click'); }
  querySelectorAll(sel) { return this.find((n) => (sel[0] === '.' ? n._cls.has(sel.slice(1)) : n.tag === sel)); }
  focus() {}
}
globalThis.Node = Node;
globalThis.document = { createElement: (t) => new Elem(t), createTextNode: (t) => new Text(t) };
globalThis.location = { hash: '' };
const realFetch = globalThis.fetch;
globalThis.fetch = (path, opts) => realFetch(base + path, opts);

const { createTitles } = await import(pathToFileURL(`${dir}/shotpanel-titles.js`).href);
const { applyDraft } = await import(pathToFileURL(`${dir}/titles.js`).href);
const { api, setReason } = await import(pathToFileURL(`${dir}/api.js`).href);
setReason('the test says so');

// ---- the shell around the panel -------------------------------------------------------------------------------------------------
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(cond, ms = 4000) { const end = Date.now() + ms; while (Date.now() < end) { if (await cond()) return true; await sleep(25); } return false; }
const handlers = {}, toasts = [], asked = [], tabs = [], modals = [];
let modalAnswer = true;
const state = { shot: null, project: null, frame: 0, selection: { layerId: null, castId: null }, playing: false, draft: null, assets: [], drafts: 0 };
const ctx = {
  api, state,
  on(n, fn) { (handlers[n] ||= []).push(fn); },
  emit(n, d) { if (n === 'draft') state.drafts++; (handlers[n] || []).forEach((fn) => fn(d)); },
  toast(m, k) { toasts.push([m, k]); },
  async modal(title) { modals.push(title); return modalAnswer; },
  select(kind, id) { state.selection[kind] = id; this.emit('select', { kind, id }); draw(); },
  setFrame(f) { state.frame = f; this.emit('frame', f); },
  showTab(a, t) { tabs.push([a, t]); },
  async refresh(what) {
    if (what === 'shot' && state.shot) { state.shot = await api.get(`/api/shots/${state.shot.id}`); this.emit('shot', state.shot); draw(); }
    if (what === 'project') state.project = await api.get(`/api/projects/${state.project.id}`);
  },
  async openShot(id) { state.shot = await api.get(`/api/shots/${id}`); state.selection.layerId = null; draw(); },
};
let lives = [], rebuilt = 0;
const root = new Elem('div');
const kit = {
  ctx, api, shot: () => state.shot, frame: () => state.frame,
  layer: () => (state.shot?.layers || []).find((l) => l.id === state.selection.layerId) || null,
  live: (fn) => lives.push(fn), ease: 'ease_in_out',
  async run(fn, ok) { try { const r = await fn(); await ctx.refresh('shot'); if (ok) ctx.toast(ok, 'ok'); return r; } catch (e) { ctx.toast(e.message, 'error'); await ctx.refresh('shot'); return undefined; } },
  rebuild() { rebuilt++; draw(); },
  sendToDirector: async (t) => { asked.push(t); return true; },
};
const panel = createTitles(kit);
function draw() { lives = []; root.replaceChildren(...panel.build().filter(Boolean)); }

// ---- finding things ------------------------------------------------------------------------------------------------------------
const key = (k) => root.find((n) => n.dataset.k === k)[0];
const button = (text) => root.find((n) => n.tag === 'button' && n.textContent.trim() === text)[0] || root.find((n) => n.tag === 'button' && n.textContent.trim().endsWith(text))[0];
const buttonWith = (title) => root.find((n) => n.tag === 'button' && n.title === title)[0];
const type = async (el, v, ev = 'input') => { el.value = v; el.dispatch(ev); };
const commit = async (el, v) => { el.value = v; el.dispatch('change'); };
const layerNow = async (id) => (await api.get(`/api/shots/${state.shot.id}`)).layers.find((l) => l.id === id);
const out = {};

// ---- the steps -------------------------------------------------------------------------------------------------------------------
state.project = await api.get(`/api/projects/${spec.project}`);
state.shot = await api.get(`/api/shots/${spec.shot}`);
draw();
out.loading = root.textContent;
await until(() => key('ti-new-opening_title-0'));
out.kinds = root.find((n) => n.tag === 'button' && n.className.includes('ti-kind')).map((b) => [b.textContent, b.classList.contains('on'), b.title.length > 20]);
out.fieldHints = root.find((n) => n.tag === 'label' && n.className.includes('sp-l')).map((l) => l.textContent);

// typing shows the title on the picture, saves nothing
out.layersBefore = state.shot.layers.length;
state.frame = 40; ctx.emit('frame', 40);
await type(key('ti-new-opening_title-0'), 'Blue Hour');
await type(key('ti-new-opening_title-1'), 'A film by you');
out.draftArrived = await until(() => state.draft && state.draft.shapes.length);
out.draftFrom = state.draft && state.draft.shapes[0].from;
out.draft = state.draft && { texts: state.draft.shapes.filter((s) => s.type === 'text').map((s) => s.text), layerId: state.draft.layerId, shot: state.draft.shotId };
out.draftDrawn = applyDraft(state.shot, state.draft).layers.slice(-1)[0];
out.draftKeptApart = { layers: applyDraft(state.shot, null) === state.shot, other: applyDraft(state.shot, { ...state.draft, shotId: 'sht_other' }) === state.shot };
out.savedBefore = (await api.get(`/api/shots/${state.shot.id}`)).layers.length - out.layersBefore;
out.status = root.find((n) => n.className.includes('sp-status')).map((n) => n.textContent).join('|');

// a new playhead moves the preview with it
const drafts0 = state.drafts;
state.frame = 90; ctx.emit('frame', 90);
await until(() => state.drafts > drafts0);
out.followsPlayhead = state.draft.shapes[0].from;

// switching kind clears the preview; words are kept per kind
button('Lower third').click();
out.afterSwitch = { draft: state.draft, on: root.find((n) => n.className.includes('ti-kind') && n.classList.contains('on')).map((b) => b.textContent), rebuilt };
await type(key('ti-new-lower_third-0'), 'Ada Lovelace');
await type(key('ti-new-lower_third-1'), 'Mathematician');
await until(() => state.draft);
button('Opening title').click();
out.keptWords = key('ti-new-opening_title-0').value;
button('Lower third').click();
out.keptWords2 = key('ti-new-lower_third-0').value;

// an empty form says so instead of adding
await type(key('ti-new-lower_third-0'), '');
await type(key('ti-new-lower_third-1'), '');
await sleep(50);
out.emptyDraft = state.draft;
button('Add to the shot').click();
await sleep(120);
out.emptyToast = toasts.slice(-1)[0];

// adding: the title lands at the playhead, is selected, the preview is gone and the editor opens
await type(key('ti-new-lower_third-0'), 'Ada Lovelace');
await type(key('ti-new-lower_third-1'), 'Mathematician');
await type(key('ti-len'), '2', 'input');
state.frame = 24;
button('Add to the shot').click();
out.added = await until(() => state.selection.layerId);
await until(() => key('te-f0'));
const mine = await layerNow(state.selection.layerId);
out.layer = { name: mine.name, start: mine.title.start, end: mine.title.end, template: mine.title.template, parallax: mine.parallax, kind: mine.kind };
out.afterAdd = { draft: state.draft, selected: state.selection.layerId === mine.id, editor: !!key('te-font'), listed: root.find((n) => n.className.includes('ti-item')).length, form: key('ti-new-lower_third-0').value };
const id = mine.id, title = async () => (await layerNow(id)).title;

// the editor: every control saves what it says
const step = async (name, act, check) => { act(); const ok = await until(async () => check(await title())); out[name] = ok; if (!ok) out[`${name}_got`] = await title(); };
await step('kind', () => commit(key('te-kind'), 'caption'), (t) => t.template === 'caption' && t.style.anchor === 'bc');
await step('words', () => commit(key('te-f0'), 'Grace Hopper'), (t) => t.text === 'Grace Hopper');
const family = spec.two_weights;
if (family) {
  await step('font', () => commit(key('te-font'), family), (t) => t.style.font === family);
  await step('bold off', () => { key('te-bold').checked = false; key('te-bold').dispatch('change'); }, (t) => t.style.weight === 400);
  await step('bold on', () => { key('te-bold').checked = true; key('te-bold').dispatch('change'); }, (t) => t.style.weight === 700);
}
await step('size', () => commit(key('te-size-r'), '6.5'), (t) => t.style.size === 6.5);
await step('size number', () => commit(key('te-size'), '5'), (t) => t.style.size === 5);
await step('color', () => commit(key('te-color'), '#ff0000'), (t) => t.style.color === '#ff0000');
await step('accent', () => commit(key('te-accent'), '#00ff00'), (t) => t.style.accent === '#00ff00');
await step('outline', () => commit(key('te-outline'), 'thick'), (t) => t.style.outline && t.style.outline.width === 0.09);
await step('shadow', () => commit(key('te-shadow'), 'hard'), (t) => t.style.shadow && t.style.shadow.blur === 0);
await step('box', () => commit(key('te-box'), 'band'), (t) => t.style.box && t.style.box.kind === 'band');
out.anchorButtons = root.find((n) => n.tag === 'button' && n.className === '' && ['Top left', 'Bottom right'].includes(n.title)).length;
await step('anchor', () => buttonWith('Top right').click(), (t) => t.style.anchor === 'tr' && t.style.dx === 0);
await step('align', () => button('Right').click(), (t) => t.style.align === 'right');
await step('nudge', () => commit(key('te-dx'), '5'), (t) => t.style.dx === 5);
await step('nudge y', () => commit(key('te-dy'), '-3'), (t) => t.style.dy === -3);
await step('in', () => commit(key('te-in'), 'type'), (t) => t.in === 'type' && t.in_frames > 0);
await step('out', () => commit(key('te-out'), 'slide'), (t) => t.out === 'slide');
out.slidesFrom = !!key('te-side');
await step('side', () => commit(key('te-side'), 'top'), (t) => t.side === 'top');
await step('motion', () => commit(key('te-motion'), 'crawl'), (t) => t.motion === 'crawl');
await step('motion off', () => commit(key('te-motion'), 'none'), (t) => t.motion === null);
await step('start', () => commit(key('te-start'), '1'), (t) => t.start === 24);
await step('lasts', () => commit(key('te-len'), '1.5'), (t) => t.end - t.start === 36);
state.frame = 60; ctx.emit('frame', 60);
await step('start at playhead', () => buttonWith('Start it at the playhead and keep its length').click(), (t) => t.start === 60 && t.end === 96);
state.frame = 70;
await step('end at playhead', () => buttonWith('End it with the frame at the playhead').click(), (t) => t.end === 71);
state.frame = 10;
const toastsBefore = toasts.length;
buttonWith('End it with the frame at the playhead').click();
await sleep(100);
out.endBeforeStart = toasts.length > toastsBefore;

// typing in the editor previews the change without saving it, leaving the box saves it
await type(key('te-f0'), 'Katherine Johnson');
await until(() => state.draft && state.draft.layerId === id);
out.editDraft = state.draft && { same: state.draft.layerId === id, text: state.draft.shapes.filter((s) => s.type === 'text')[0].text };
out.editDrawn = applyDraft(state.shot, state.draft).layers.find((l) => l.id === id).shapes.filter((s) => s.type === 'text')[0].text;
out.stillSaved = (await title()).text;
await commit(key('te-f0'), 'Katherine Johnson');
await until(async () => (await title()).text === 'Katherine Johnson');
out.draftAfterSave = state.draft;

// a bad number is the studio's to explain, not a crash
await commit(key('te-start'), '9999');
await sleep(200);
out.badStart = toasts.slice(-1)[0];

// ask the director, from the form and from the editor
await type(key('te-ask'), 'make it gold and larger');
buttonWith('Send it to the director').click();
await until(() => asked.length >= 1);
out.askedEdit = asked[0];
out.askedTab = tabs.slice(-1)[0];
button('Opening title').click();
await type(key('ti-new-opening_title-0'), '');
await type(key('ti-new-opening_title-1'), '');
await type(key('ti-wish'), 'add opening titles: Blue Hour, a film by me');
button('Ask the director').click();
await until(() => asked.length >= 2);
out.askedNew = asked[1];
await type(key('ti-new-opening_title-0'), 'Blue Hour');
button('Ask the director').click();
await until(() => asked.length >= 3);
out.askedWords = asked[2];

// remove it
modalAnswer = true;
out.listedBefore = root.find((n) => n.className.includes('ti-item')).length;
buttonWith('Remove this title').click();
await until(async () => !(await layerNow(id)));
out.removed = !(await layerNow(id));
out.modals = modals;

// the credits: the list made from the project fills the box, and goes into a shot of its own
button('End credits').click();
await until(() => key('ti-new-end_credits-0') && key('ti-new-end_credits-0').value.includes('Made with Animator'));
out.credits = { text: key('ti-new-end_credits-0').value, draft: state.draft && state.draft.shapes.length };
const shotsBefore = state.project.shots.length;
button('Add as a new last shot').click();
await until(() => state.project.shots.length > shotsBefore && state.shot.name === 'End credits', 6000);
out.creditsShot = { shots: state.project.shots.length - shotsBefore, now: state.shot.name, layers: state.shot.layers.map((l) => l.title && l.title.template) };

// leaving the tab clears a preview
state.shot = await api.get(`/api/shots/${spec.shot}`); draw();
button('Title card').click();
await type(key('ti-new-title_card-0'), 'Three weeks later');
await until(() => state.draft);
ctx.emit('tab', { area: 'left', tab: 'library' });
out.clearedOnTab = state.draft;
out.toasts = toasts.map((t) => t[0]).slice(0, 40);
process.stdout.write(JSON.stringify(out));
process.exit(0);
"""


@unittest.skipUnless(NODE, "node is not installed")
class TitlesPanelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.studio = server.build(cls.tmp.name, start_engine=False)
        server.Handler.studio = cls.studio
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.httpd.daemon_threads = True
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.studio.update_settings({"credits_name": "Jarrod C", "credits_roles": ["Director"]}, "user")
        project = cls.studio.create_project("Panel", width=960, height=540, fps=24)
        shot = cls.studio.create_shot(project["id"], "One", duration=240)
        bob = cls.studio.create_asset("character", "Bob", "tall")
        cls.studio.add_cast(shot["id"], bob["id"])
        two = next((f for f in fonts.english_families() if {400, 700} <= set(fonts.weights(f)) and f != fonts.resolve("sans")[0]), None)
        env = dict(os.environ, WEB_JS=str(ROOT / "web" / "js"), STUDIO=f"http://127.0.0.1:{cls.httpd.server_address[1]}",
                   SPEC=json.dumps({"project": project["id"], "shot": shot["id"], "two_weights": two}))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", SCRIPT], env=env, capture_output=True, text=True, timeout=240)
        if run.returncode:
            raise AssertionError(f"node could not run the panel: {run.stderr.strip()[:2500]}")
        cls.out = json.loads(run.stdout)
        cls.two = two

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        for handle in (getattr(cls.studio.store, "_db", None), getattr(cls.studio.bus, "_log", None)):
            if handle:
                handle.close()
        cls.tmp.cleanup()

    def test_the_form_explains_itself_and_lists_every_kind(self):
        o = self.out
        self.assertIn("Loading", o["loading"])
        self.assertEqual([k[0] for k in o["kinds"]], ["TOpening title", "“”Title card", "▁▃Lower third", "≡Caption", "§Chapter card", "⇡End credits"])
        self.assertEqual([k[1] for k in o["kinds"]], [True, False, False, False, False, False])
        self.assertTrue(all(k[2] for k in o["kinds"]))                                   # each kind says what it is
        hints = o["fieldHints"]
        self.assertTrue(any("Title" in h and "The name of the film" in h for h in hints), hints)
        self.assertTrue(any(h.startswith("Length") and "seconds" in h for h in hints))

    def test_typing_shows_the_title_on_the_picture_and_saves_nothing(self):
        o = self.out
        self.assertTrue(o["draftArrived"])
        self.assertEqual(o["draft"]["texts"], ["BLUE HOUR", "A FILM BY YOU"])
        self.assertIsNone(o["draft"]["layerId"])
        self.assertEqual(o["savedBefore"], 0)                                            # nothing was added
        self.assertEqual((o["draftDrawn"]["id"], o["draftDrawn"]["draft"], o["draftDrawn"]["parallax"]), ("draft-title", True, 0))
        self.assertEqual(o["draftKeptApart"], {"layers": True, "other": True})           # no draft, or one of another shot: the shot as it is
        self.assertIn("Showing on the picture", o["status"])
        self.assertEqual(o["followsPlayhead"] - o["draftFrom"], 50)                      # the preview moved with the playhead (40 to 90)

    def test_switching_kinds_clears_the_preview_and_keeps_each_kinds_words(self):
        o = self.out
        self.assertIsNone(o["afterSwitch"]["draft"])
        self.assertEqual(o["afterSwitch"]["on"], ["▁▃Lower third"])
        self.assertEqual((o["keptWords"], o["keptWords2"]), ("Blue Hour", "Ada Lovelace"))
        self.assertIsNone(o["emptyDraft"])
        self.assertEqual(o["emptyToast"], ["Type the words first", "warn"])

    def test_adding_puts_the_title_at_the_playhead_and_opens_its_editor(self):
        o = self.out
        self.assertEqual(o["layer"], {"name": "Lower third: Ada Lovelace", "start": 24, "end": 72, "template": "lower_third", "parallax": 0.0, "kind": "vector"})
        a = o["afterAdd"]
        self.assertEqual((a["draft"], a["selected"], a["editor"], a["listed"]), (None, True, True, 1))
        self.assertEqual(a["form"], "")                                                  # the form is empty for the next title

    def test_every_control_of_the_editor_saves_what_it_says(self):
        o = self.out
        steps = ["kind", "words", "size", "size number", "color", "accent", "outline", "shadow", "box", "anchor", "align", "nudge", "nudge y",
                 "in", "out", "side", "motion", "motion off", "start", "lasts", "start at playhead", "end at playhead"]
        if self.two:
            steps += ["font", "bold off", "bold on"]
        bad = {s: o.get(f"{s}_got") for s in steps if o.get(s) is not True}
        self.assertEqual(bad, {}, bad)
        self.assertTrue(o["slidesFrom"])                                                 # "Slides from" appears once something slides
        self.assertEqual(o["anchorButtons"], 2)
        self.assertTrue(o["endBeforeStart"])                                              # ending before it starts is refused with a word

    def test_editing_previews_the_change_and_saves_on_leaving_the_box(self):
        o = self.out
        self.assertEqual(o["editDraft"], {"same": True, "text": "Katherine Johnson"})
        self.assertEqual(o["editDrawn"], "Katherine Johnson")                             # the stage draws it in place of the saved shapes
        self.assertNotIn("katherine", o["stillSaved"].lower())                            # nothing saved while typing
        self.assertIsNone(o["draftAfterSave"])                                            # saved: the stage shows the real layer again

    def test_a_refused_number_comes_back_as_a_message(self):
        self.assertEqual(self.out["badStart"][1], "error")
        self.assertIn("after the end of the shot", self.out["badStart"][0])

    def test_ask_the_director_sends_the_request_in_words(self):
        o = self.out
        self.assertEqual(o["askedEdit"], "Please change the title “Caption: Katherine Johnson”: make it gold and larger.")
        self.assertEqual(o["askedTab"], ["right", "director"])
        self.assertEqual(o["askedNew"], "Add opening titles: Blue Hour, a film by me.")
        self.assertEqual(o["askedWords"], "Please add an opening title to this shot: “Blue Hour”, starting at 0.42 s.")
        self.assertNotIn("lasting", o["askedWords"])                                      # a length typed for the last title is not kept

    def test_removing_a_title_asks_first(self):
        o = self.out
        self.assertEqual((o["listedBefore"], o["removed"], o["modals"]), (1, True, ["Remove this title?"]))

    def test_credits_fill_the_box_from_the_project_and_can_be_a_shot_of_their_own(self):
        o = self.out
        self.assertTrue(o["credits"]["text"].startswith("# Director\nJarrod C"))
        self.assertIn("# Characters\nBob", o["credits"]["text"])
        self.assertGreater(o["credits"]["draft"], 5)                                      # and the roll is previewed
        self.assertEqual(o["creditsShot"], {"shots": 1, "now": "End credits", "layers": ["end_credits"]})

    def test_leaving_the_shot_tab_takes_the_preview_off_the_picture(self):
        self.assertIsNone(self.out["clearedOnTab"])


if __name__ == "__main__":
    unittest.main()
