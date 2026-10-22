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

    // look_at / follow: {cast_id, joint, offset} to track or ride along with a character; false clears it.
    setCamera(f, { pos, target, fov, roll, look_at, follow }) {
      const s = shot();
      const cur = cameraAt(s, f);
      const existing = s.camera3d.keys.find((k) => k.f === f) || {};
      const key = { f, pos: pos || cur.pos, target: target || cur.target, fov: fov ?? cur.fov, roll: roll ?? cur.roll ?? 0, ease: existing.ease || 'ease_in_out' };
      const body = { ...key };
      for (const [name, v] of [['look_at', look_at], ['follow', follow]]) {
        const keep = v === undefined ? existing[name] : v;
        if (keep) key[name] = keep;
        if (v !== undefined) body[name] = v;
      }
      s.camera3d.keys = upsertKey(s.camera3d.keys, key);
      publish();
      const url = `${base()}/camera3d/keys`;
      return save('Could not save the camera', () => ctx.api.put(url, body));
    },

    deleteCameraKey(f) {
      const s = shot();
      if (s.camera3d.keys.length <= 1) { ctx.toast('The camera keeps at least one key', 'warn'); return Promise.resolve(); }
      s.camera3d.keys = s.camera3d.keys.filter((k) => k.f !== f);
      publish();
      const url = `${base()}/camera3d/keys/${f}`;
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
  };
}
