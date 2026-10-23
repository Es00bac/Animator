// The Motion tools of the Rig & staging tab (docs/design.md "Gait"): Walk / Run, Turn, Sit (and stand up) and Jump, worked by clicking in
// the 3D view. This is the controller: which tool is active, the clicks it has collected, the studio's preview of what they would do,
// and applying it. motion-panel.js is its inspector section, motion-draw.js what it draws in the viewport, motion-math.js the requests
// and the words. The tools take clicks only while one is active (Esc leaves it); everything else in the viewport works as before.
//
// Every tool asks the studio's route for a preview ("preview": true: the plan comes back, nothing is saved) as the clicks and settings
// change, and the plan is drawn on the floor. Applying sends the same numbers for real: the person's edits carry a reason (api.js asks
// for it on a 428), then the playhead goes to the start and the new motion plays once, with its keys on the timeline.
import { evaluatePose } from './rig3d.js';
import { drawFloor, drawOver } from './motion-draw.js';
import * as MM from './motion-math.js';

export function createMotion(H) {
  const ctx = H.ctx;
  // What the person has set and clicked. The settings stay when a tool is left; the clicks do not.
  const M = {
    tool: null,
    points: [], closed: false, style: 'normal', pace: 'walk', seconds: 3,      // Walk / Run
    face: null, turnN: null,                                                   // Turn: {toward: [x, z]} or {yaw}; turnN: frames (null: suggested)
    seat: null, sitNow: false, sitN: null, standN: null,                       // Sit: {kind: 'floor'} or {kind: 'block', id}
    land: null, height: 0.6, landing: 'crouch', jumpN: null,                   // Jump
  };
  // What the studio said, and the state of asking.
  const R = { plan: null, stand: null, key: '', standKey: '', busy: false, applying: false, error: '', hover: null, seq: 0, timer: 0, once: null };
  const emit = () => H.redraw();   // the state changed: the picture, the panel (they read it when they are drawn) and the toolbar follow

  // Where things are now ------------------------------------------------------------------------------------------------------
  const shot = () => ctx.state.shot;
  const member = () => H.member;
  const fps = () => shot()?.fps || 24;
  const start = () => ctx.state.frame;
  const rootNow = () => { const m = member(); return m ? evaluatePose(m.keys, start()).root : null; };
  const fromNow = () => { const r = rootNow(); return r ? [r.pos[0], r.pos[2]] : null; };
  const yawNow = () => rootNow()?.yaw || 0;
  const blocks = () => shot()?.objects || [];
  const blockName = (id) => blocks().find((b) => b.id === id)?.name;

  // The facing a Turn will end in, and how far that is from the present one.
  function faceYaw() {
    const from = fromNow();
    if (!M.face || !from) return null;
    return M.face.toward ? MM.yawToward(from, M.face.toward) : M.face.yaw;
  }
  const turnAmount = () => (M.face ? MM.turnDelta(yawNow(), faceYaw()) : 0);
  const framesOf = (n, suggested) => Math.max(4, Math.round(n ?? suggested));
  const turnN = () => framesOf(M.turnN, MM.turnFrames(turnAmount(), fps()));
  const jumpN = () => framesOf(M.jumpN, MM.jumpFrames(M.height, fps()));
  const sitN = () => framesOf(M.sitN, MM.sitFrames(fps()));
  const standN = () => framesOf(M.standN, MM.standFrames(fps()));

  // The studio's request for what is set now: {url, body, holdFirst} or {error: what is missing}.
  function request() {
    const s = shot(), m = member();
    if (!s || !m) return { error: 'Pick a character first.' };
    const base = { shot: s, castId: m.id, start: start(), fps: fps(), from: fromNow() };
    if (M.tool === 'walk') return MM.walkRequest(M, base);
    if (M.tool === 'turn') return MM.turnRequest(M, { ...base, frames: turnN() });
    if (M.tool === 'jump') return MM.jumpRequest(M, { ...base, frames: jumpN() });
    if (M.tool === 'sit') return MM.sitRequest(M, { ...base, frames: sitN() });
    return { error: '' };
  }
  const standReq = () => (shot() && member() ? MM.standRequest({ shot: shot(), castId: member().id, start: start(), frames: standN() }) : null);
  // What the plan depends on besides the request: where the character stands at the start, how many keys are there, the blocks.
  const stamp = () => JSON.stringify([rootNow()?.pos.map((c) => Math.round(c * 1000)), Math.round((rootNow()?.yaw || 0) * 10), member()?.keys.length, member()?.id,
    M.tool === 'sit' ? blocks().map((b) => [b.id, b.pos, b.size, b.rot_y]) : 0]);
  // The key of a plan: the request and what it depends on. A plan is only good for the settings it was asked for.
  const keyOf = (req) => JSON.stringify([M.tool, req.url, req.body, req.holdFirst, stamp()]);

  // Previews -------------------------------------------------------------------------------------------------------------------
  function refresh() {
    clearTimeout(R.timer);
    R.timer = setTimeout(plan, 140);
  }
  function plan() {
    if (!M.tool || ctx.state.playing || !ctx.state.shot) return;
    const req = request(), sr = M.tool === 'sit' ? standReq() : null;
    const key = keyOf(req);
    const skey = sr ? JSON.stringify([sr.url, sr.body, stamp()]) : '';
    if (req.error) { R.plan = null; R.key = ''; R.error = ''; R.busy = false; }
    else if (key !== R.key) {
      R.key = key; R.busy = true; R.error = '';
      const seq = ++R.seq;
      ctx.api.post(req.url, { ...req.body, preview: true }).then((p) => {
        if (seq !== R.seq) return;
        R.plan = req.holdFirst != null ? { ...p, start: req.holdFirst, frames: p.end - req.holdFirst } : p;   // the floor: held, then seated
        R.busy = false; emit();
      }, (e) => {
        if (seq !== R.seq) return;
        R.plan = null; R.error = MM.plainError(e.message); R.busy = false; emit();
      });
    }
    if (sr && skey !== R.standKey) {
      R.standKey = skey;
      const seq = R.seq;
      ctx.api.post(sr.url, { ...sr.body, preview: true }).then((p) => { if (R.standKey === skey && seq === R.seq) { R.stand = p; emit(); } }, () => { R.stand = null; emit(); });
    }
    emit();
  }

  // Tools ----------------------------------------------------------------------------------------------------------------------
  let pickedFor = null;   // the character the clicks so far were made for
  function clearPicks() {
    M.points = []; M.closed = false; M.face = null; M.land = null; M.seat = null;
    R.plan = null; R.stand = null; R.key = ''; R.standKey = ''; R.error = ''; R.busy = false; R.seq++;
    pickedFor = member()?.id ?? null;
  }
  function setTool(t) {
    if (t === M.tool) return;
    if (t && !shot()?.cast.length) {
      ctx.toast(shot() ? 'Cast a character first: the Motion tools move the selected character. Add one from the Library.' : 'Open a shot first.', 'info', 5000);
      return;
    }
    M.tool = t;
    clearPicks();
    if (t) {
      H.stopPlayback();
      if (!member() && shot()?.cast.length) ctx.select('castId', shot().cast[0].id);
      H.showMotionPanel();
    }
    emit();
    refresh();
  }
  const toggle = (t) => setTool(M.tool === t ? null : t);

  // Clicks in the viewport. info: {point: [x, z] on the floor or null, hit: what is under the pointer ({type, id}) or null}. Returns
  // true when the tool took the click; characters' name tags, cameras and the like keep working as they always do.
  function click({ point, hit }) {
    if (!M.tool || !member()) return false;
    if (hit && ['tag', 'cam', 'joint'].includes(hit.type)) return false;
    if (hit?.type === 'ring') {   // the ring under the character's feet is for dragging it about; a click on it is the floor where it stands
      if (M.tool === 'sit') { M.seat = { kind: 'floor' }; refresh(); emit(); }
      return true;
    }
    if (hit?.type === 'body') {
      const other = shot().cast.find((c) => c.id === hit.id);
      if (M.tool === 'turn' && other && other.id !== member().id) { const r = evaluatePose(other.keys, start()).root; M.face = { toward: MM.pt([r.pos[0], r.pos[2]]) }; refresh(); emit(); return true; }
      return false;
    }
    if (hit?.type === 'block') {
      const b = blocks().find((x) => x.id === hit.id);
      if (M.tool === 'sit' && b) { M.seat = { kind: 'block', id: b.id }; refresh(); emit(); return true; }
      if (M.tool === 'turn' && b) { M.face = { toward: MM.pt([b.pos[0], b.pos[2]]) }; refresh(); emit(); return true; }
      ctx.toast('That is a layout block, not the floor. Click the floor beside it.', 'info', 3500);
      return true;
    }
    if (!point) { ctx.toast('Click the floor, below the horizon.', 'info', 2500); return true; }
    if (M.tool === 'walk') { M.points = MM.addPoint(M.points, point); M.closed = false; }   // (a finished path is taken up again where it ended)
    else if (M.tool === 'turn') M.face = { toward: point };
    else if (M.tool === 'sit') M.seat = { kind: 'floor' };
    else if (M.tool === 'jump') M.land = point;
    refresh(); emit();
    return true;
  }
  function doubleClick() {
    if (M.tool !== 'walk') return false;
    if (M.points.length) { M.closed = true; emit(); }
    return true;
  }
  function hover(point) {
    if (!M.tool) return;
    const old = R.hover;
    R.hover = point;
    if ((!old) !== (!point) || (old && point && (old[0] !== point[0] || old[1] !== point[1]))) H.repaint();
  }
  function key(e) {
    if (!M.tool) return false;
    if (e.key === 'Escape') { setTool(null); return true; }
    if (M.tool !== 'walk') return false;
    if (e.key === 'Enter') { if (M.points.length) { M.closed = true; emit(); } return true; }
    if (e.key === 'Backspace' || e.key === 'Delete') { undo(); return true; }
    return false;
  }
  function undo() {
    M.points = M.points.slice(0, -1); M.closed = false;
    refresh(); emit();
  }
  const clearPath = () => { M.points = []; M.closed = false; refresh(); emit(); };
  const set = (patch) => { Object.assign(M, patch); refresh(); emit(); };
  const setFace = (face) => { M.face = face; refresh(); emit(); };

  // Applying -------------------------------------------------------------------------------------------------------------------
  // The reason a plan cannot be applied (or ''): the studio's preview must be here and fit the shot.
  function blocker() {
    if (!M.tool) return '';
    const req = request();
    if (req.error) return req.error;
    if (R.error) return R.error;
    if (!R.plan || R.key !== keyOf(req)) return 'Working out the plan…';   // (nothing is applied from a plan made for other settings)
    if (M.tool === 'turn' && Math.abs(R.plan.turned) < 1) return 'The character already faces that way.';
    return MM.overrun(R.plan.end, shot());
  }
  const canApply = () => !R.applying && !R.busy && !blocker();

  async function apply() {
    if (!canApply()) { const why = blocker(); if (why) { R.error = why; emit(); } return; }
    const m = member(), req = request(), plan0 = R.plan, tool = M.tool;
    R.applying = true; R.error = ''; emit();
    H.stopPlayback();
    try {
      if (req.holdFirst != null && !(await H.act.setPose(m.id, req.holdFirst, {}))) throw new Error('The standing pose could not be kept at the first frame.');
      const body = tool === 'walk' ? MM.walkApply(M, plan0, req.body) : req.body;
      const res = await ctx.api.post(req.url, body);
      await ctx.refresh('shot');
      const from = req.holdFirst ?? req.body.start ?? req.body.f, to = plan0.end;
      ctx.toast(done(tool, m.name, res, plan0), 'ok', 4500);
      clearPicks();
      if (to > from) playOnce(from, to); else ctx.setFrame(to);   // (a pose at one frame has nothing to play)
    } catch (e) {
      R.error = MM.plainError(e.message);
      ctx.toast(R.error, 'error', 7000);
    } finally { R.applying = false; emit(); refresh(); }
  }
  function done(tool, name, res, plan) {
    const f = `frames ${plan.start}–${plan.end}`;
    if (tool === 'walk') return `${name} ${plan.gait === 'run' ? 'runs' : 'walks'} ${MM.meters(plan.length)} (${f}).${res.note ? ` ${res.note}` : ''}`;
    if (tool === 'turn') return `${name} turns ${MM.turnWords(plan.turned)} (${f}).`;
    if (tool === 'jump') return `${name} jumps (${f}).`;
    return `${name} sits down (${f}).`;
  }
  async function standUp() {
    const m = member(), sr = standReq();
    if (!m || !sr || R.applying) return;
    R.applying = true; R.error = ''; emit(); H.stopPlayback();
    try {
      await ctx.api.post(sr.url, sr.body);
      await ctx.refresh('shot');
      ctx.toast(`${m.name} stands up (frames ${sr.body.start}–${sr.body.f}).`, 'ok', 4500);
      playOnce(sr.body.start, sr.body.f);
    } catch (e) {
      R.error = MM.plainError(e.message);
      ctx.toast(R.error, 'error', 7000);
    } finally { R.applying = false; R.standKey = ''; emit(); refresh(); }
  }

  // Put the character right in front of the block it is to sit on, its back to it (a pose key at the start frame, kept as it was in
  // every other way): the sitting down puts the hips just behind the feet, so the seat has to be there.
  async function lineUp() {
    const m = member(), b = blocks().find((x) => x.id === M.seat?.id), r = rootNow(), from = fromNow();
    if (!m || !b || !r || !R.plan) return;
    const to = MM.lineUpWith(b, from, r.yaw || 0, [R.plan.hips[0] - from[0], R.plan.hips[2] - from[1]]);
    H.stopPlayback();
    await H.act.setPose(m.id, start(), { root: { pos: [to.pos[0], r.pos[1], to.pos[1]], yaw: to.yaw } });
    R.key = '';
    refresh();
  }

  // The playhead goes to the first frame and the new motion plays once, then stops on its last frame: the character stands where the
  // next motion can start from.
  function playOnce(from, to) {
    ctx.state.scenePlay = false;
    ctx.state.playing = false;
    ctx.setFrame(from);
    R.once = { from, to };
    ctx.state.playing = true; ctx.emit('playing', true);
  }
  ctx.on('frame', (f) => {
    if (R.once && ctx.state.playing && f >= R.once.to) {
      const to = R.once.to;
      R.once = null; ctx.state.playing = false; ctx.emit('playing', false);
      ctx.setFrame(to);
    } else if (R.once && !ctx.state.playing) R.once = null;
  });
  ctx.on('playing', (on) => { if (!on) { R.once = null; if (M.tool) refresh(); } });

  // Asking the director instead -----------------------------------------------------------------------------------------------
  function ask() {
    const m = member();
    if (!m) return;
    const o = { start: start(), fps: fps() };
    let text = '';
    if (M.tool === 'walk') text = MM.askWalk(m.name, M, { ...o, frames: Math.round((M.seconds || 3) * fps()), from: fromNow() });
    else if (M.tool === 'turn') text = MM.askTurn(m.name, M, { ...o, frames: turnN() });
    else if (M.tool === 'sit') text = MM.askSit(m.name, M, { ...o, frames: sitN(), blockName: M.seat?.kind === 'block' ? blockName(M.seat.id) : '' });
    else if (M.tool === 'jump') text = MM.askJump(m.name, M, { ...o, frames: jumpN() });
    if (text) ctx.askDirector(text);
  }
  const askStand = () => { const m = member(); if (m) ctx.askDirector(MM.askStand(m.name, { start: start(), frames: standN(), fps: fps() })); };

  // Words for the viewport's overlay and the panel ------------------------------------------------------------------------------
  function words() {
    const m = member();
    if (!m || !R.plan) return null;
    const f = fps(), n = m.name;
    if (M.tool === 'walk') return MM.walkWords(R.plan, n, f);
    if (M.tool === 'turn') return MM.turnWordsPlan(R.plan, n, f);
    if (M.tool === 'jump') return MM.jumpWords(R.plan, n, f);
    if (M.tool === 'sit') return MM.sitWords(R.plan, n, f);
    return null;
  }
  const standWords = () => (R.stand && member() ? MM.standWords(R.stand, member().name, fps()) : null);
  function prompt() {
    const n = member()?.name || 'the character';
    if (R.applying) return 'Applying…';
    if (M.tool === 'walk') return !M.points.length ? `Walk / Run: click the floor to lay ${n}’s path` : M.closed ? 'Path finished: check the footsteps, then Apply in the Motion panel' : 'Click to add points · double-click or Enter to finish · Backspace removes the last';
    if (M.tool === 'turn') return M.face ? 'Check the arrow, then Apply in the Motion panel' : `Turn: click a point on the floor (or a block, or a character) for ${n} to face`;
    if (M.tool === 'sit') return M.seat ? 'Check the seat, then Apply in the Motion panel' : `Sit: click a layout block for ${n} to sit on, or the floor`;
    if (M.tool === 'jump') return M.land ? 'Check the arc, then Apply in the Motion panel' : `Jump: click the floor where ${n} lands`;
    return '';
  }
  function help(cap, item) {
    const base = [item(cap('click'), M.tool === 'walk' ? 'add a point' : 'choose'), item(cap('Esc'), 'leave the tool'), item(cap('drag'), 'turn the view')];
    if (M.tool === 'walk') return [base[0], item(cap('double-click'), 'finish'), item(cap('Enter'), 'finish'), item(cap('Backspace'), 'remove the last point'), base[1], base[2]];
    return base;
  }

  // Drawing --------------------------------------------------------------------------------------------------------------------
  function scene(T, px) {
    const from = fromNow();
    if (!M.tool || !from) return null;
    return { px, accent: T.accentRgb, halo: T.dark ? 'rgba(20,21,24,.85)' : 'rgba(255,255,255,.85)', tool: M.tool, m: M, plan: R.plan, from, yaw: yawNow(), hover: R.hover, blocks: blocks() };
  }
  const drawUnder = (g, V, T, px) => { const o = scene(T, px); if (o) drawFloor(g, V, o); };
  const drawAbove = (g, V, T, px, kit) => { const o = scene(T, px); if (o) drawOver(g, V, { ...o, pointed: kit.hover }, kit); };

  // A tool and its clicks from the address (the viewport's development shortcuts): tool=walk&pts=1:-1;3:1&style=tired, face=2:2 or
  // face=90 (a yaw), land=2:-1, seat=floor or seat=<block number>, height=0.8, pace, seconds, landing.
  function dev(o) {
    setTool(o.tool);
    const xy = (v) => String(v).split(':').map(Number);
    if (o.pts) { M.points = String(o.pts).split(';').map(xy); M.closed = true; }
    if (o.style) M.style = o.style;
    if (o.pace) M.pace = o.pace;
    if (o.seconds) { M.seconds = +o.seconds; M.pace = 'custom'; }
    if (o.face) M.face = String(o.face).includes(':') ? { toward: xy(o.face) } : { yaw: +o.face };
    if (o.land) M.land = xy(o.land);
    if (o.height) M.height = +o.height;
    if (o.landing) M.landing = o.landing;
    if (o.seat) M.seat = o.seat === 'floor' ? { kind: 'floor' } : blocks()[+o.seat] ? { kind: 'block', id: blocks()[+o.seat].id } : null;
    if ('sitnow' in o) M.sitNow = true;
    refresh(); emit();
  }

  // The tool follows the shot, the character and the playhead.
  let lastShot = null;
  ctx.on('shot', (s) => {
    if (s?.id !== lastShot) { lastShot = s?.id; if (M.tool) { clearPicks(); emit(); } }
    if (M.seat?.kind === 'block' && !(s?.objects || []).some((o) => o.id === M.seat.id)) M.seat = null;   // the block was taken away
    if (M.tool) refresh();
  });
  ctx.on('select', ({ kind } = {}) => {   // another character: the clicks were for the one before (picking the same one again changes nothing)
    if (kind === 'castId' && M.tool && ctx.state.selection.castId !== pickedFor) { clearPicks(); emit(); refresh(); }
  });
  ctx.on('frame', () => { if (M.tool && !ctx.state.playing) refresh(); });

  return {
    state: M, run: R,
    get tool() { return M.tool; },
    setTool, toggle, click, doubleClick, hover, key, undo, clearPath, set, setFace, refresh, apply, standUp, lineUp, ask, askStand, dev,
    request, blocker, canApply, words, standWords, prompt, help, drawUnder, drawAbove,
    member, fps, start, fromNow, yawNow, faceYaw, turnAmount, turnN, jumpN, sitN, standN, blocks, blockName,
  };
}
