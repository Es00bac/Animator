// The Motion tools' section of the Rig & staging inspector: four tools (Walk / Run, Turn, Sit, Jump), each with plain-language hints on
// every control, the studio's plan in words, Apply, and a way to ask the director in words instead. The clicks themselves happen in
// the 3D view (motion.js); this is where the settings live. Like the other sections it builds its DOM once and refreshes in place.
import { el } from './ui.js';
import { button, numField, section, sliderField } from './viewport-ui.js';
import * as MM from './motion-math.js';

const field = (label, control, hint, title) => el('div', { class: 'rg-field', title }, label ? el('span', {}, label) : null, control, hint ? el('div', { class: 'rg-sub' }, hint) : null);
const select = (options, onchange, title) => {
  const s = el('select', { class: 'rg-full', title, onchange: () => onchange(s.value) }, options.map(([v, l]) => el('option', { value: v }, l)));
  return s;
};

// What the studio said about the plan, in words: what will happen, what to know, a button that fixes it, or what is missing.
function planBox(mo) {
  const root = el('div', { class: 'mt-plan' });
  let sig = '';
  return {
    el: root,
    set(info) {
      const s = JSON.stringify(info);
      if (s === sig) return;
      sig = s;
      const kids = [];
      if (info.error) kids.push(el('div', { class: 'mt-warn bad' }, info.error));
      else if (info.words) {
        kids.push(...info.words.lines.map((l) => el('div', { class: 'mt-line' }, l)));
        kids.push(...info.words.warns.map((w) => el('div', { class: 'mt-warn' }, w)));
        // (rounded up to a tenth of a second, so the time given is never a frame short of what the plan asked for)
        if (info.words.fix) kids.push(button(info.words.fix.label, { cls: 'small', title: 'Give the motion this much time', onclick: () => mo.set({ pace: 'custom', seconds: Math.ceil((info.words.fix.frames / mo.fps()) * 10 - 1e-9) / 10 }) }));
      } else if (info.busy) kids.push(el('div', { class: 'rg-sub' }, 'Working out the plan…'));
      root.replaceChildren(...kids);
      root.classList.toggle('busy', !!info.busy && !!info.words);
    },
  };
}
const planInfo = (mo) => {
  const R = mo.run, req = mo.request();
  return { busy: R.busy, error: R.error, words: R.error || req.error ? null : mo.words() };
};

// The Apply button, the way to ask the director, and why Apply is not ready yet.
function actions(mo, { apply, title, ask }) {
  const go = button(apply, { cls: 'primary', title, onclick: () => mo.apply() });
  const why = el('div', { class: 'rg-sub mt-why' });
  const askBtn = el('button', { type: 'button', class: 'mt-ask', title: 'Puts the request, in words, in the director’s message box. You can change it before you send it. The director can walk, turn, sit and jump a character too, and it reads what you have set here.', onclick: () => mo.ask() }, 'Ask the director instead');
  const leave = button('Leave the tool', { cls: 'small', title: 'Stop the tool and keep the viewport as it was (Esc)', onclick: () => mo.setTool(null) });
  return {
    el: el('div', { class: 'rg-stack' }, el('div', { class: 'rg-row wrap' }, go, leave), why, askBtn),
    update(label) {
      const ready = mo.canApply(), reason = mo.blocker();
      go.disabled = !ready;
      if (label && go.lastChild.textContent !== label) go.lastChild.textContent = label;
      why.textContent = ready || mo.run.applying ? (mo.run.applying ? 'Working on it…' : '') : reason;
      why.hidden = !why.textContent || !!mo.run.error || mo.run.busy;
    },
  };
}

// Walk / Run ---------------------------------------------------------------------------------------------------------------
function walkPane(mo) {
  const M = mo.state;
  const steps = el('div', { class: 'rg-sub mt-steps' });
  const info = el('div', { class: 'mt-line' });
  const undo = button('Remove last point', { cls: 'small', title: 'Take away the last point you clicked (Backspace)', onclick: () => mo.undo() });
  const clear = button('Clear the path', { cls: 'small', title: 'Start the path again', onclick: () => mo.clearPath() });
  const style = select(MM.STYLES.map(([v, l]) => [v, l]), (v) => mo.set({ style: v }), 'The mood of the walk. It changes the posture, the arm swing, the length of the steps and how the feet are lifted.');
  const pace = select(MM.PACES.map(([v, l]) => [v, l]), (v) => mo.set({ pace: v }), 'How quickly the character gets there. The time is worked out from the length of the path and the length of the legs.');
  const moodHint = el('div', { class: 'rg-sub mt-lines' });
  const seconds = numField('Seconds', { step: 0.5, digits: 1, min: 0.3, max: 60, title: 'How long the walk lasts. A walk that would be faster than legs can walk turns into a run, and you are told.', onChange: (v) => mo.set({ seconds: v }) });
  const secRow = el('div', { class: 'rg-row' }, seconds.el);
  const plan = planBox(mo);
  const act = actions(mo, { apply: 'Apply the walk', title: 'Replace the pose keys in these frames with the planned footsteps. Nothing is drawn: this only poses the mannequin, and it plays once so you can see it.' });
  const root = el('div', { class: 'rg-stack' },
    steps,
    el('div', { class: 'mt-pathbar' }, info, el('div', { class: 'rg-row' }, undo, clear)),
    el('div', { class: 'rg-grid2' }, field('How they move', style, null), field('How fast', pace, null)), moodHint, secRow, plan.el, act.el);
  return {
    el: root,
    update() {
      const m = mo.member(), n = m?.name || 'the character';
      steps.textContent = `Click the floor in the 3D view to lay a path from where ${n} stands (frame ${mo.start()}); each click adds a point. Double-click or press Enter to finish, Backspace takes the last point away. The footsteps show before you apply: blue is the left foot, red the right.`;
      const from = mo.fromNow();
      info.textContent = !M.points.length ? 'No points yet.' : `${M.points.length} point${M.points.length === 1 ? '' : 's'} · about ${MM.meters(MM.pathLength(from || M.points[0], M.points))}${M.closed ? ' · finished' : ''}`;
      undo.disabled = clear.disabled = !M.points.length;
      if (style.value !== M.style) style.value = M.style;
      if (pace.value !== M.pace) pace.value = M.pace;
      moodHint.textContent = `${M.style === 'normal' ? '' : `${MM.label(MM.STYLES, M.style)}: ${MM.hint(MM.STYLES, M.style)}\n`}${MM.label(MM.PACES, M.pace)}: ${MM.hint(MM.PACES, M.pace)}`;
      secRow.hidden = M.pace !== 'custom';
      seconds.set(M.seconds);
      plan.set(planInfo(mo));
      act.update(mo.run.plan?.gait === 'run' ? 'Apply the run' : 'Apply the walk');
    },
  };
}

// Turn ---------------------------------------------------------------------------------------------------------------------
function turnPane(mo) {
  const M = mo.state;
  const steps = el('div', { class: 'rg-sub mt-steps' });
  const NS = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('viewBox', '-60 -60 120 120'); svg.setAttribute('class', 'mt-dial');
  svg.innerHTML = '<circle r="50" class="ring"/><circle r="3" class="hub"/><line class="now" x1="0" y1="0" x2="0" y2="40"/><line class="to" x1="0" y1="0" x2="0" y2="46"/><circle class="knob" r="6" cx="0" cy="46"/>';
  const needle = (cls, yaw, r) => { const a = (yaw * Math.PI) / 180, l = svg.querySelector(`.${cls}`); l.setAttribute('x2', (Math.sin(a) * r).toFixed(1)); l.setAttribute('y2', (Math.cos(a) * r).toFixed(1)); return a; };
  const place = (e) => {
    const r = svg.getBoundingClientRect(), dx = e.clientX - (r.left + r.width / 2), dy = e.clientY - (r.top + r.height / 2);
    if (Math.hypot(dx, dy) < 6) return;
    mo.setFace({ yaw: Math.round((Math.atan2(dx, dy) * 180) / Math.PI / 5) * 5 });
  };
  let dragging = false;
  svg.addEventListener('pointerdown', (e) => { dragging = true; svg.setPointerCapture(e.pointerId); place(e); });
  svg.addEventListener('pointermove', (e) => { if (dragging) place(e); });
  svg.addEventListener('pointerup', () => { dragging = false; });
  svg.addEventListener('pointercancel', () => { dragging = false; });
  const readout = el('div', { class: 'mt-line' });
  const dial = el('div', { class: 'mt-dialbox', title: 'The set seen from above, the camera at the bottom. Click or drag to choose the way the character ends up facing; the grey needle is the way it faces now.' },
    el('div', { class: 'mt-dial-label top' }, 'away from the camera'),
    el('div', { class: 'mt-dial-mid' }, el('span', { class: 'mt-dial-label' }, 'screen left'), svg, el('span', { class: 'mt-dial-label' }, 'screen right')),
    el('div', { class: 'mt-dial-label bottom' }, 'toward the camera'));
  const quick = [['Toward camera', 0], ['Screen right', 90], ['Screen left', -90], ['Away', 180]].map(([l, v]) => button(l, { cls: 'small', title: `Face ${MM.facingWords(v)}`, onclick: () => mo.setFace({ yaw: v }) }));
  const frames = numField('Frames', { step: 1, digits: 0, min: 4, max: 480, title: 'How long the turn takes. Each step takes about a third of a second; a bigger turn needs more steps.', onChange: (v) => mo.set({ turnN: Math.round(v) }) });
  const suggest = button('Suggest', { cls: 'small', title: 'Work out a natural time from how far the character has to turn', onclick: () => mo.set({ turnN: null }) });
  const time = el('div', { class: 'rg-sub' });
  const plan = planBox(mo);
  const act = actions(mo, { apply: 'Apply the turn', title: 'Replace the pose keys in these frames with the turn. The character steps around rather than spinning on its feet.' });
  const root = el('div', { class: 'rg-stack' }, steps, dial, readout, el('div', { class: 'rg-row wrap' }, quick),
    field('How long', el('div', { class: 'rg-row' }, frames.el, suggest), null), time, plan.el, act.el);
  return {
    el: root,
    update() {
      const m = mo.member(), n = m?.name || 'the character';
      steps.textContent = `Click a point on the floor in the 3D view (or a layout block, or another character) and ${n} turns to face it, stepping around instead of spinning. Or use the dial. ${n} starts from the way ${n} faces at frame ${mo.start()}.`;
      const now = mo.yawNow(), to = mo.faceYaw();
      needle('now', now, 40);
      const a = needle('to', to ?? now, 46);
      svg.querySelector('.to').style.display = svg.querySelector('.knob').style.display = to == null ? 'none' : '';
      svg.querySelector('.knob').setAttribute('cx', (Math.sin(a) * 46).toFixed(1)); svg.querySelector('.knob').setAttribute('cy', (Math.cos(a) * 46).toFixed(1));
      readout.textContent = to == null ? `Now facing ${MM.facingWords(now)}. Choose where to face.` : `Now facing ${MM.facingWords(now)} → will face ${MM.facingWords(to)}: ${MM.turnWords(mo.turnAmount())}.`;
      frames.set(mo.turnN());
      time.textContent = `${MM.secs(mo.turnN(), mo.fps())}${M.turnN == null ? ' · suggested for this turn' : ''}`;
      suggest.disabled = M.turnN == null;
      plan.set(planInfo(mo));
      act.update();
    },
  };
}

// Sit (and stand up) ------------------------------------------------------------------------------------------------------------
function sitPane(mo) {
  const M = mo.state;
  const steps = el('div', { class: 'rg-sub mt-steps' });
  const on = el('select', { class: 'rg-full', title: 'What the character sits on. You can also click a layout block in the 3D view, or the floor.', onchange: () => {
    mo.set({ seat: !on.value ? null : on.value === 'floor' ? { kind: 'floor' } : { kind: 'block', id: on.value.slice(6) } });
  } });
  const onHint = el('div', { class: 'rg-sub' });
  const mkRadio = (value, text, title) => { const i = el('input', { type: 'radio', name: 'mt-sit-mode', value, onchange: () => mo.set({ sitNow: value === 'now' }) }); return { i, el: el('label', { class: 'rg-check', title }, i, el('span', {}, text)) }; };
  const over = mkRadio('over', 'Sit down over a few frames', 'The character lowers itself onto the seat, starting at the playhead. On a block the feet stay planted and the knees fold; on the floor the studio blends from the standing pose.');
  const now = mkRadio('now', 'Already seated at the playhead', 'Seat the character at the playhead frame in one go (the frames before it blend from the pose they had).');
  const frames = numField('Frames', { step: 1, digits: 0, min: 4, max: 480, title: 'How long the sitting down takes', onChange: (v) => mo.set({ sitN: Math.round(v) }) });
  const framesRow = el('div', { class: 'rg-row' }, frames.el, el('span', { class: 'rg-sub' }, ''));
  const plan = planBox(mo);
  const lineBtn = button('Put the character in front of it', { title: 'Moves the character at the playhead frame to stand right in front of the block, its back to it, so that sitting down puts the hips on it. This changes its pose at that frame.', onclick: () => mo.lineUp() });
  const act = actions(mo, { apply: 'Apply the sitting', title: 'Replace the pose keys in these frames with the character sitting down. The feet stay planted where they are.' });
  // Standing up
  const standHint = el('div', { class: 'rg-sub' });
  const standFrames = numField('Frames', { step: 1, digits: 0, min: 4, max: 480, title: 'How long standing up takes', onChange: (v) => mo.set({ standN: Math.round(v) }) });
  const standPlan = el('div', { class: 'mt-plan' });
  const standGo = button('Stand up', { cls: 'primary', title: 'Replace the pose keys in these frames with the character leaning forward, pushing up over its feet and straightening. It starts from the pose at the playhead, which should be a seated one.', onclick: () => mo.standUp() });
  const standAsk = el('button', { type: 'button', class: 'mt-ask', title: 'Puts the request, in words, in the director’s message box', onclick: () => mo.askStand() }, 'Ask the director to stand up');
  let standSig = '';
  const stand = el('div', { class: 'rg-stack mt-stand' }, el('div', { class: 'mt-sub-title' }, 'Stand up'), standHint, el('div', { class: 'rg-row' }, standFrames.el, standGo), standPlan, standAsk);
  const root = el('div', { class: 'rg-stack' }, steps, field('Sit on', on, null), onHint, over.el, now.el, framesRow, plan.el, lineBtn, act.el, stand);
  let blocksSig = '';
  return {
    el: root,
    update() {
      const m = mo.member(), n = m?.name || 'the character', bl = mo.blocks();
      steps.textContent = `Click a layout block in the 3D view to sit on it, or choose the floor. ${n} sits down on the spot, so the seat has to be right behind ${n}.`;
      const bs = JSON.stringify(bl.map((b) => [b.id, b.name]));
      if (bs !== blocksSig) { blocksSig = bs; on.replaceChildren(el('option', { value: '' }, 'Choose a seat…'), el('option', { value: 'floor' }, 'The floor'), ...bl.map((b) => el('option', { value: `block:${b.id}` }, `Block: ${b.name}`))); }
      on.value = !M.seat ? '' : M.seat.kind === 'floor' ? 'floor' : `block:${M.seat.id}`;
      onHint.textContent = !M.seat ? 'No seat chosen yet.' : M.seat.kind === 'floor' ? 'On the floor the legs go out in front. The studio holds the standing pose and blends to the seated one.' : 'On a block the feet stay planted and the knees fold as the hips lower onto it.';
      over.i.checked = !M.sitNow; now.i.checked = M.sitNow;
      framesRow.hidden = M.sitNow;
      frames.set(mo.sitN()); framesRow.lastChild.textContent = MM.secs(mo.sitN(), mo.fps());
      plan.set(planInfo(mo));
      const off = mo.run.plan?.over_block === false && M.seat?.kind === 'block' && !mo.run.error;
      lineBtn.hidden = !off;
      if (off && lineBtn.lastChild.textContent !== `Put ${n} in front of it`) lineBtn.lastChild.textContent = `Put ${n} in front of it`;
      act.update(M.sitNow ? 'Seat the character' : 'Apply the sitting');
      // standing up
      standHint.textContent = `Stand ${n} up from sitting, starting at the playhead (frame ${mo.start()}). Put the playhead where ${n} is seated.`;
      standFrames.set(mo.standN());
      const sw = mo.standWords(), si = JSON.stringify([sw, mo.run.applying]);
      if (si !== standSig) { standSig = si; standPlan.replaceChildren(...(sw ? [...sw.lines.map((l) => el('div', { class: 'mt-line' }, l)), ...sw.warns.map((w) => el('div', { class: 'mt-warn' }, w))] : [])); }
      standGo.disabled = mo.run.applying || !mo.run.stand;
    },
  };
}

// Jump ---------------------------------------------------------------------------------------------------------------------
function jumpPane(mo) {
  const M = mo.state;
  const steps = el('div', { class: 'rg-sub mt-steps' });
  const where = el('div', { class: 'mt-line' });
  const height = sliderField({ label: 'How high', min: 0.1, max: 2, step: 0.05, digits: 2, unit: 'm', title: 'How high the body rises above where it takes off',
    onInput: (v) => { M.height = v; mo.set({}); }, onChange: (v) => mo.set({ height: v }),
    sub: '0.3 m is a hop, 0.6 m a good jump, 1.2 m a leap off a wall' });
  const frames = numField('Frames', { step: 1, digits: 0, min: 6, max: 480, title: 'How long the whole jump takes: the crouch, the push-off, the flight and the landing', onChange: (v) => mo.set({ jumpN: Math.round(v) }) });
  const suggest = button('Suggest', { cls: 'small', title: 'Work out a natural time from the height: higher jumps hang longer', onclick: () => mo.set({ jumpN: null }) });
  const time = el('div', { class: 'rg-sub' });
  const landing = select(MM.LANDINGS.map(([v, l]) => [v, l]), (v) => mo.set({ landing: v }), 'How the character lands');
  const landingHint = el('div', { class: 'rg-sub' });
  const plan = planBox(mo);
  const act = actions(mo, { apply: 'Apply the jump', title: 'Replace the pose keys in these frames with the jump: crouch, push-off, flight and landing.' });
  const root = el('div', { class: 'rg-stack' }, steps, where, height.el, field('How long', el('div', { class: 'rg-row' }, frames.el, suggest), null), time,
    field('Landing', landing, null), landingHint, plan.el, act.el);
  return {
    el: root,
    update() {
      const n = mo.member()?.name || 'the character';
      steps.textContent = `Click the floor in the 3D view where ${n} lands. ${n} crouches, pushes off, flies along the arc and lands, starting at frame ${mo.start()}.`;
      where.textContent = M.land ? `Lands at ${M.land[0].toFixed(1)}, ${M.land[1].toFixed(1)} (meters across the floor and toward the camera).` : 'No landing point yet.';
      height.set(M.height);
      frames.set(mo.jumpN());
      time.textContent = `${MM.secs(mo.jumpN(), mo.fps())}${M.jumpN == null ? ' · suggested for this height' : ''}`;
      suggest.disabled = M.jumpN == null;
      if (landing.value !== M.landing) landing.value = M.landing;
      landingHint.textContent = MM.hint(MM.LANDINGS, M.landing);
      plan.set(planInfo(mo));
      act.update();
    },
  };
}

// The section ----------------------------------------------------------------------------------------------------------------
export function motionSection(H) {
  const mo = H.motion;
  const intro = el('div', { class: 'rg-sub' }, 'Stage a movement by clicking in the 3D view. Pick a tool, click, look at the plan drawn on the floor, then apply. Nothing is drawn by the image model: this only poses the mannequin, and the new motion plays once. Esc leaves a tool; the view works as usual when no tool is active.');
  const panes = { walk: walkPane(mo), turn: turnPane(mo), sit: sitPane(mo), jump: jumpPane(mo) };
  const bar = el('div', { class: 'mt-tools' });
  const btns = {};
  for (const [key, text, ico, tip] of MM.TOOLS) {
    btns[key] = button(text, { ico, cls: 'mt-tool', title: `${tip} Click again, or press Esc, to leave the tool.`, onclick: () => mo.toggle(key) });
    bar.append(btns[key]);
  }
  const holder = el('div', { class: 'mt-pane' });
  for (const p of Object.values(panes)) { p.el.hidden = true; holder.append(p.el); }
  const body = el('div', { class: 'rg-stack' }, intro, bar, holder);
  const sec = section('motion', 'Motion tools', body, { hint: 'Walk, run, turn, sit and jump a character by clicking in the 3D view', needs: 'cast' });
  const count = el('span', { class: 'rg-sec-count' });
  sec.querySelector('summary').append(count);
  let shown = null;
  return {
    el: sec,
    open: () => { sec.open = true; sec.scrollIntoView({ block: 'nearest' }); },
    update() {
      const t = mo.tool;
      for (const [k, b] of Object.entries(btns)) { b.classList.toggle('on', k === t); b.setAttribute('aria-pressed', String(k === t)); }
      intro.hidden = !!t;
      count.textContent = t ? `${mo.member()?.name || ''} · ${MM.TOOLS.find((x) => x[0] === t)[1]}` : '';
      if (shown !== t) { shown = t; for (const [k, p] of Object.entries(panes)) p.el.hidden = k !== t; }
      if (t && sec.open) panes[t].update();
    },
  };
}
