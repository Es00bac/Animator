// Edits made from the rig viewport. Each one changes the local shot at once (so the picture and
// the timeline respond instantly), tells the shared state ('shot' event), then saves to the studio.
// If saving fails the person sees why and the server's version is restored.
import { cameraAt } from './rig3d.js';
import { makeKey, upsertKey } from './viewport-data.js';

export function createActions(ctx) {
  let chain = Promise.resolve();   // saves go out in order
  const shot = () => ctx.state.shot;
  const publish = () => ctx.emit('shot', ctx.state.shot);
  const find = (castId) => shot()?.cast.find((c) => c.id === castId);

  // Resolves with fn's value (undefined if saving failed).
  function save(what, fn) {
    const run = chain.then(fn);
    chain = run.then(() => {}, async (e) => {
      ctx.toast(`${what}: ${e.message}`, 'error', 6000);
      await ctx.refresh('shot');
      await ctx.refresh('scene');   // a scene camera's keys live there (no-op for a shot that is not in a scene)
    });
    return run.catch(() => undefined);
  }
  const base = () => `/api/shots/${shot().id}`;

  return {
    // patch: {joints:{name:[x,y,z]}, root:{pos,yaw}, expression, ease, replace}
    setPose(castId, f, patch) {
      const m = find(castId);
      if (!m) return Promise.resolve();
      m.keys = upsertKey(m.keys, makeKey(m, f, patch));
      publish();
      const body = { f };
      for (const k of ['joints', 'root', 'expression', 'ease']) if (patch[k] !== undefined) body[k] = patch[k];
      if (patch.replace) body.replace = true;
      const url = `${base()}/cast/${castId}/keys`;
      return save('Could not save the pose', () => ctx.api.put(url, body));
    },

    // Presets are defined on the server, so wait for its answer.
    applyPreset(castId, f, preset, mirror) {
      const url = `${base()}/cast/${castId}/preset`;
      return save('Could not apply the pose', async () => {
        const key = await ctx.api.post(url, { f, preset, mirror: !!mirror });
        const m = find(castId);
        if (m && key) { m.keys = upsertKey(m.keys, key); publish(); }
      });
    },

    deletePoseKey(castId, f) {
      const m = find(castId);
      if (!m) return Promise.resolve();
      m.keys = m.keys.filter((k) => k.f !== f);
      publish();
      const url = `${base()}/cast/${castId}/keys/${f}`;
      return save('Could not remove the key', () => ctx.api.del(url));
    },

    // Key the camera being worked on at shot frame f: the shot's own staging camera, or (in a scene, when another camera is picked)
    // that camera of the scene, at scene frame start + f. look_at / follow: {cast_id, joint, offset} to track or ride along with a
    // character; false clears it.
    setCamera(f, { pos, target, fov, roll, look_at, follow }) {
      const t = ctx.cameraTarget();
      const s = shot();
      const own = t.kind !== 'scene';
      const keys = own ? s.camera3d.keys : t.camera.keys, at = own ? f : t.start + f;
      const cur = cameraAt(ctx.cameraShot(), f);
      const existing = keys.find((k) => k.f === at) || {};
      const key = { f: at, pos: pos || cur.pos, target: target || cur.target, fov: fov ?? cur.fov, roll: roll ?? cur.roll ?? 0, ease: existing.ease || 'ease_in_out' };
      const body = { ...key };
      for (const [name, v] of [['look_at', look_at], ['follow', follow]]) {
        const keep = v === undefined ? existing[name] : v;
        if (keep) key[name] = keep;
        if (v !== undefined) body[name] = v;
      }
      if (own) { s.camera3d.keys = upsertKey(s.camera3d.keys, key); publish(); } else { t.camera.keys = upsertKey(t.camera.keys, key); ctx.emit('scene', ctx.state.scene); }
      const url = own ? `${base()}/camera3d/keys` : `/api/scenes/${t.scene.id}/cameras/${t.camera.id}/keys`;
      return save('Could not save the camera', () => ctx.api.put(url, body));
    },

    deleteCameraKey(f) {
      const t = ctx.cameraTarget();
      const s = shot();
      const own = t.kind !== 'scene';
      const keys = own ? s.camera3d.keys : t.camera.keys, at = own ? f : t.start + f;
      if (keys.length <= 1) { ctx.toast('The camera keeps at least one key', 'warn'); return Promise.resolve(); }
      if (own) { s.camera3d.keys = keys.filter((k) => k.f !== f); publish(); } else { t.camera.keys = keys.filter((k) => k.f !== at); ctx.emit('scene', ctx.state.scene); }
      const url = own ? `${base()}/camera3d/keys/${f}` : `/api/scenes/${t.scene.id}/cameras/${t.camera.id}/keys/${at}`;
      return save('Could not remove the camera key', () => ctx.api.del(url));
    },

    addObject(body) {
      const url = `${base()}/objects`;
      return save('Could not add the block', async () => {
        const obj = await ctx.api.post(url, body);
        shot().objects.push(obj);
        publish();
        return obj;
      });
    },

    patchObject(id, changes) {
      const ob = shot().objects.find((o) => o.id === id);
      if (!ob) return Promise.resolve();
      Object.assign(ob, changes);
      publish();
      const url = `${base()}/objects/${id}`;
      return save('Could not change the block', () => ctx.api.patch(url, changes));
    },

    deleteObject(id) {
      const s = shot();
      s.objects = s.objects.filter((o) => o.id !== id);
      publish();
      const url = `${base()}/objects/${id}`;
      return save('Could not remove the block', () => ctx.api.del(url));
    },

    // Blocks that move (docs/design.md "Props that move"). The studio works out where a block is at each frame, and what a character's
    // arm does to pick something up or put it down, so these wait for its answer and then take its version of the shot (and scene).
    keyObject(id, f, patch) {   // patch: {pos, rot_y, rot, ease}; what is left out stays what the block is at that frame
      const url = `${base()}/objects/${id}/keys`;
      return save('Could not key the block', async () => { const key = await ctx.api.put(url, { f, ...patch }); await again(); return key; });
    },
    deleteObjectKey(id, f) {
      const url = `${base()}/objects/${id}/keys/${f}`;
      return save('Could not remove the key', async () => { await ctx.api.del(url); await again(); return true; });
    },
    releaseObject(id, f) {
      const url = `${base()}/objects/${id}/release`;
      return save('Could not let go of the block', async () => { const r = await ctx.api.post(url, { f }); await again(); return r; });
    },
    deleteHold(id, start) {
      const url = `${base()}/objects/${id}/holds/${start}`;
      return save('Could not remove the hold', async () => { await ctx.api.del(url); await again(); return true; });
    },
    pickUp(castId, objectId, f, side) {
      const url = `${base()}/cast/${castId}/pick-up`;
      return save('Could not pick it up', async () => { const r = await ctx.api.post(url, { object_id: objectId, f, ...(side ? { side } : {}) }); await again(); return r; });
    },
    putDown(castId, f, { objectId, onto } = {}) {
      const url = `${base()}/cast/${castId}/put-down`;
      return save('Could not put it down', async () => { const r = await ctx.api.post(url, { f, ...(objectId ? { object_id: objectId } : {}), ...(onto ? { onto } : {}) }); await again(); return r; });
    },
  };

  async function again() { await ctx.refresh('shot'); await ctx.refresh('scene'); }   // (a scene's shots share the action: its document changed too)
}
