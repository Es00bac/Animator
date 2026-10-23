// Scenes with several cameras, as the interface uses them: the helpers every module shares (which camera is live, which one is picked,
// the shot as seen through it) and the edits the person can make (cut the scene, add a camera, make a shot a scene). Pure decisions are
// in scene-cams.js; this file talks to the studio and keeps ctx.state.scene up to date.
//
//   ctx.sceneDoc()               the scene of the open shot (cameras, cuts), or null for a plain shot
//   ctx.sceneNow()               the playhead as a scene frame (the shot's frame plus where the shot starts in the scene)
//   ctx.liveCameraId(f)          the camera the cut list makes live at shot frame f (default: the playhead), or null
//   ctx.activeCameraId()         the camera being worked on: the one picked in the viewport, else the open shot's own
//   ctx.selectCamera(id)         pick a camera (null: back to the shot's own)
//   ctx.cameraShot()             the open shot with the active camera's keys as camera3d (the shot itself for its own camera)
//   ctx.cameraTarget()           where a camera edit goes: {kind: 'shot'} (PUT /api/shots/{id}/camera3d/keys) or {kind: 'scene', ...}
//   ctx.sceneOps                 the edits (below); each says what it did in a toast and keeps the shots and the playhead in step
//   ctx.scenePlayer              playback of the whole scene (scene-play.js)
//
// Every write goes through the studio's own routes, which ask the person for a reason (api.js prompts on HTTP 428).
import { api } from './api.js';
import { el } from './ui.js';
import * as SC from './scene-cams.js';
import { createScenePlayer } from './scene-play.js';

export function initScene(ctx) {
  const S = ctx.state;
  const sceneDoc = () => (SC.inScene(S.shot, S.scene) ? S.scene : null);
  const sceneNow = () => SC.sceneFrame(S.shot, S.frame);
  const liveCameraId = (f = S.frame) => { const sc = sceneDoc(); return sc ? SC.liveCameraId(sc, SC.sceneFrame(S.shot, f)) : null; };
  const activeCameraId = () => SC.activeCameraId(S.shot, sceneDoc(), S.selection.cameraId);
  const selectCamera = (id) => { if ((S.selection.cameraId || null) !== (id || null)) ctx.select('cameraId', id || null); };
  const cameraShot = () => SC.withCamera(S.shot, sceneDoc(), activeCameraId());
  function cameraTarget() {
    const sc = sceneDoc();
    if (!sc) return { kind: 'shot' };
    const id = activeCameraId(), camera = SC.cameraOf(sc, id);
    return id === S.shot.scene.camera_id ? { kind: 'shot', scene: sc, camera } : { kind: 'scene', scene: sc, camera, start: SC.sceneStart(S.shot) };
  }

  // A picked camera that the scene no longer has (another scene opened, say) is let go.
  ctx.on('scene', () => { if (S.selection.cameraId && !SC.cameraOf(sceneDoc(), S.selection.cameraId)) selectCamera(null); });
  // Someone else re-cut the scene (the director, say) and the open shot is no longer in the edit: show the shot that holds this moment.
  let following = false;
  async function followEdit() {
    // (Only for the project the shot belongs to: choosing another project replaces the project before it replaces the shot.)
    if (busy || following || !S.project || !S.shot?.scene || !sceneDoc() || S.shot.project_id !== S.project.id || S.project.shots.includes(S.shot.id) || S.scenePlay) return;
    following = true;
    try { await settle(sceneNow()); } finally { following = false; }
  }
  ctx.on('project', followEdit);
  ctx.on('scene', followEdit);

  // Edits -------------------------------------------------------------------------------------------------------------------------
  let busy = false;
  // One edit at a time: run(fn) returns fn's value, or undefined when another edit is still going or fn failed (the person is told why).
  async function run(fn) {
    if (busy) return undefined;
    busy = true;
    try { return await fn(); } catch (e) {
      ctx.toast(e.message, 'warn', 6500);
      await ctx.refresh('scene');
      return undefined;
    } finally { busy = false; }
  }

  // After the edit changed which shots exist: show the one that holds scene frame sf (the open one, if it is still cut).
  async function settle(sf) {
    const sc = S.scene;
    const cut = SC.cutAt(sc, sf) || sc.cuts.find((c) => c.start >= sf) || sc.cuts[sc.cuts.length - 1];
    if (!cut?.shot_id) { await ctx.refresh('shot'); return; }
    if (cut.shot_id === S.shot.id) {
      await ctx.refresh('shot');   // its length may have changed with the cut
      ctx.setFrame(S.frame);
    } else await ctx.openShot(cut.shot_id, { frame: Math.max(0, sf - cut.start), keep: true });
  }

  async function putCuts(cuts, label) {
    const sc = sceneDoc();
    if (!sc) return undefined;
    const sf = sceneNow();
    const out = await api.put(`/api/scenes/${sc.id}/cuts`, { cuts: SC.cutsBody(cuts) });
    S.scene = out.scene;
    ctx.emit('scene', S.scene);
    await ctx.refresh('project');
    await settle(sf);
    ctx.toast(SC.reportCuts(label, out), (out.aside || []).some((s) => s.drawings > 0) ? 'warn' : 'ok', 9000);
    return out;
  }

  // The result of a cut-list edit: {cuts} to send, or a sentence to show.
  const apply = (r, label) => {
    if (r.error) { ctx.toast(r.error, 'warn', 6000); return undefined; }
    if (r.same) return undefined;
    return putCuts(r.cuts, typeof label === 'function' ? label(r) : label);
  };

  const camName = (id) => SC.cameraOf(sceneDoc(), id)?.name || 'the camera';

  const ops = {
    // Cut at the playhead: from this frame on the scene is filmed by `cameraId`.
    cutHere: (cameraId) => run(async () => {
      const sc = sceneDoc();
      if (!sc) return undefined;
      return apply(SC.splitCut(sc.cuts, sceneNow(), cameraId), `Cut to ${camName(cameraId)} at scene frame ${sceneNow()}.`);
    }),
    // Move the cut point between cut i and the next to scene frame `to`.
    moveCut: (i, to) => run(async () => {
      const sc = sceneDoc();
      return sc ? apply(SC.moveCutPoint(sc.cuts, i, to), (r) => `Cut moved to scene frame ${r.at}.`) : undefined;
    }),
    // Film cut i with another camera (a cut next to one on the same camera joins it).
    setCutCamera: (i, cameraId) => run(async () => {
      const sc = sceneDoc();
      return sc ? apply(SC.setCutCamera(sc.cuts, i, cameraId), (r) => `Cut ${i + 1} is filmed by ${camName(cameraId)} now${r.joined ? `; it joined its neighbour${r.joined > 1 ? 's' : ''} on the same camera, so there ${r.joined > 1 ? 'are' : 'is'} ${r.joined} cut${r.joined > 1 ? 's' : ''} fewer` : ''}.`) : undefined;
    }),
    // Take away the cut point before cut i: the cut before it carries on.
    removeCutPoint: (i) => run(async () => {
      const sc = sceneDoc();
      return sc ? apply(SC.removeCutPoint(sc.cuts, i), `Cut ${i + 1} is gone: ${camName(sc.cuts[i - 1]?.camera_id)} carries on.`) : undefined;
    }),

    // Add a camera placed at `view` ({pos, target, fov}: the editor view). A shot that is not in a scene is made one first.
    addCamera: (view) => run(async () => {
      if (!sceneDoc() && !(await makeScene('The new camera will be a second way to film the same action.'))) return undefined;
      const sc = sceneDoc();
      const v = await ctx.form('Add a camera', [
        { name: 'name', label: 'Name', value: SC.nextCameraName(sc), required: true, help: 'e.g. Wide, From above, Over his shoulder. It labels the camera in the viewport and on the timeline.' },
      ], 'Add camera');
      if (!v) return undefined;
      const cam = await api.post(`/api/scenes/${sc.id}/cameras`, { name: v.name.trim(), ...(view ? { pos: view.pos, target: view.target, fov: view.fov } : {}) });
      await ctx.refresh('scene');
      selectCamera(cam.id);
      ctx.toast(`${cam.name} added and picked. It films the same action from ${view ? 'where you were looking' : 'a default angle'}. To use it in the edit, cut to it: “Cut here” on the timeline, or click a stretch of the Cuts row.`, 'ok', 9000);
      return cam;
    }),
    renameCamera: (id) => run(async () => {
      const sc = sceneDoc(), cam = SC.cameraOf(sc, id);
      if (!cam) return undefined;
      const v = await ctx.form('Rename the camera', [{ name: 'name', label: 'Name', value: cam.name, required: true }], 'Rename');
      if (!v || v.name.trim() === cam.name) return undefined;
      await api.patch(`/api/scenes/${sc.id}/cameras/${id}`, { name: v.name.trim() });
      await ctx.refresh('scene');
      return v.name.trim();
    }),

    // Make the open shot a scene (POST /api/shots/{id}/to-scene) after saying what that means.
    makeScene: (why) => run(() => makeScene(why)),

    // Show scene frame sf: in the open shot if it lies there, else the shot of the cut that holds it. The latest request wins.
    gotoSceneFrame,
  };

  async function makeScene(why) {
    const shot = S.shot;
    if (!shot || shot.scene) return false;
    const ok = await ctx.modal(`Make “${shot.name}” a scene?`, el('div', { class: 'sc-explain' },
      el('p', {}, 'A scene is one action filmed by several cameras. The characters, the set and the lights are staged once for the whole scene; each shot is then a stretch of it seen through one camera.'),
      el('p', {}, `Nothing is lost or redrawn: “${shot.name}” becomes the first shot of the scene, seen through the camera it has now. Then you can add cameras and cut between them.`),
      el('p', { class: 'p-hint' }, 'From then on, editing the action in any shot of the scene changes it in all of them.'),
      why ? el('p', { class: 'p-hint' }, why) : null),
    [{ label: 'Cancel', value: false }, { label: 'Make it a scene', primary: true, value: true }]);
    if (!ok) return false;
    await api.post(`/api/shots/${shot.id}/to-scene`, {});
    await ctx.openShot(shot.id, { frame: S.frame, keep: true });
    ctx.refresh('project');
    ctx.toast(`“${shot.name}” is a scene now: one camera, one cut. Add cameras in Rig & staging, then cut between them on the timeline.`, 'ok', 7000);
    return true;
  }

  let wanted = null, going = false;
  async function gotoSceneFrame(sf) {
    const sc = sceneDoc();
    if (!sc) return;
    sf = Math.max(0, Math.min(sc.duration - 1, Math.round(sf)));
    const cut = SC.cutAt(sc, sf) || sc.cuts.find((c) => c.start >= sf) || sc.cuts[sc.cuts.length - 1];
    if (!cut) return;
    if (cut.shot_id === S.shot.id || !cut.shot_id) { ctx.setFrame(Math.max(0, Math.min(S.shot.duration - 1, sf - SC.sceneStart(S.shot)))); return; }
    wanted = { id: cut.shot_id, frame: Math.max(0, sf - cut.start) };
    if (going) return;
    going = true;
    try { while (wanted) { const w = wanted; wanted = null; await ctx.openShot(w.id, { frame: w.frame, keep: true }); } } finally { going = false; }
  }

  // "Ask the director": a request goes into the Director tab's message box (not sent: the person adds details and presses Enter).
  function askDirector(text) {
    ctx.showTab('right', 'director');
    if (ctx.directorChat) ctx.directorChat.fill(text);
    else ctx.toast('The director is not available just now.', 'warn');
  }

  ctx.scenePlayer = createScenePlayer(ctx);
  Object.assign(ctx, { sceneDoc, sceneNow, liveCameraId, activeCameraId, selectCamera, cameraShot, cameraTarget, askDirector, sceneOps: ops });
}
