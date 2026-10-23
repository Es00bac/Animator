// Play the whole scene as it is cut. The studio's playback clock (app.js) advances the playhead one frame at a time; with scenePlay on
// it asks this player for the next frame instead, which can lie in another shot: the scene's cuts are each a shot (its own layers
// and drawings, seen through one camera), so crossing a cut switches the open shot. Every shot of the scene is loaded once when
// playback starts, so the pictures change at the cut with no wait. The viewport and the composite follow the playhead as ever:
// the live camera is the one the cut list names at the scene frame.
import { api } from './api.js';
import * as SC from './scene-cams.js';

export function createScenePlayer(ctx) {
  const S = ctx.state;
  let cache = new Map();   // shot id -> {shot, drawings}
  let loading = false;

  function stop() {
    const was = S.scenePlay;
    S.scenePlay = false;
    cache = new Map();
    if (S.playing) { S.playing = false; ctx.emit('playing', false); }
    if (was && S.shot) {
      try { localStorage.setItem('animator.shot', S.shot.id); } catch { /* private mode */ }
      ctx.refresh('notes'); ctx.refresh('frames');   // what the shots we passed left out: the notes and frame strips of the one we stopped on
    }
  }

  // Put the playhead on scene frame sf, inside `cut`, switching shots when the cut belongs to another one.
  function place(cut, sf) {
    const entry = cache.get(cut.shot_id);
    if (!entry) { stop(); return; }
    if (S.shot.id !== cut.shot_id) {
      const layer = S.shot.layers.find((l) => l.id === S.selection.layerId);
      S.shot = entry.shot; S.drawings = entry.drawings; S.notes = []; S.frames = {};
      const member = entry.shot.cast.find((c) => c.id === S.selection.castId) || entry.shot.cast[0];
      S.selection.castId = member?.id || null;
      S.selection.layerId = layer?.cast_id ? entry.shot.cast.find((c) => c.id === layer.cast_id)?.layer_id || null : null;
      S.frame = Math.max(0, sf - SC.sceneStart(entry.shot));
      ctx.emit('shot', S.shot);
    } else S.frame = Math.max(0, sf - SC.sceneStart(S.shot));
    ctx.emit('frame', S.frame);
  }

  return {
    get active() { return !!S.scenePlay && !!S.playing; },

    // Load every shot of the scene, then play from the playhead (from the start when it is on the last frame).
    async start() {
      const sc = ctx.sceneDoc();
      if (!sc || loading) return false;
      loading = true;
      try {
        const ids = [...new Set(sc.cuts.map((c) => c.shot_id).filter(Boolean))];
        const next = new Map();
        await Promise.all(ids.map(async (id) => {
          if (id === S.shot.id) next.set(id, { shot: S.shot, drawings: S.drawings });
          else {
            const [shot, drawings] = await Promise.all([api.get(`/api/shots/${id}`), api.get(`/api/shots/${id}/drawings`)]);
            next.set(id, { shot, drawings });
          }
        }));
        cache = next;
        for (const e of cache.values()) ctx.stage?.comp?.preload(e.shot, e.drawings);   // the pictures are in memory before their cut comes
        const last = sc.cuts[sc.cuts.length - 1];
        const sf = SC.sceneFrame(S.shot, S.frame);
        if (!SC.cutAt(sc, sf) || sf >= last.end - 1) place(sc.cuts[0], sc.cuts[0].start);
        S.scenePlay = true; S.playing = true;
        ctx.emit('playing', true);
        return true;
      } catch (e) {
        ctx.toast(`Could not load the scene to play it: ${e.message}`, 'error');
        return false;
      } finally { loading = false; }
    },

    stop,

    // One frame on, called by the playback clock. Gaps in the edit are skipped; the end of the scene loops or stops.
    step() {
      const sc = ctx.sceneDoc();
      if (!sc || !sc.cuts.length) { stop(); return; }
      let sf = SC.sceneFrame(S.shot, S.frame) + 1, cut = SC.cutAt(sc, sf);
      if (!cut) {
        const later = sc.cuts.find((c) => c.start >= sf);
        if (later) { cut = later; sf = later.start; }
        else if (S.loop !== false) { cut = sc.cuts[0]; sf = cut.start; }
        else { stop(); return; }
      }
      place(cut, sf);
    },
  };
}
