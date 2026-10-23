// The sound of the open shot, played with the picture. When playback starts, every cue with an approved take is scheduled on the
// browser's audio clock from the playhead (the same slices, levels and fades the export mixes: sound-math.js playPlan); pausing
// stops it, and stepping or dragging the playhead stays silent. The picture's clock (app.js) drives the frames and the audio clock
// drives the sound, so each frame the two are compared and the sound is started again where the picture is if they drift apart
// (a stall, the shot looping). A mute switch (ctx.setMuted) silences it without stopping the picture.
import { audioContext, decode, resumeAudio, stopPreview } from './sound.js';
import { playPlan } from './sound-math.js';

const LEAD = 0.03;       // seconds between "now" and the first sample: time to schedule every source
const DRIFT = 3;         // frames the sound may be off the picture before it is started again
const AGAIN = 400;       // milliseconds: the sound is never started again more often than this

export function mount(ctx) {
  let run = null;         // {nodes, base (audio time), from (frame at base), shot}
  let armed = false;      // playing was pressed and the first frame has not come yet
  let master = null, seq = 0, sig = '', began = 0, session = false;   // session: this stretch of playing has been given its sound
  const shot = () => ctx.state.shot;
  const cues = () => {
    const v = ctx.state.audio;
    return v && v.shot_id === shot()?.id ? v.cues.filter((c) => c.take?.blob) : [];
  };
  const signature = () => JSON.stringify([shot()?.id, shot()?.fps, shot()?.duration, cues().map((c) => [c.id, c.start, c.length, c.loop, c.volume_db, c.fade_in, c.fade_out, c.take.blob, c.take.seconds])]);

  function preload() { for (const c of cues()) decode(c.take.blob, c.take.ext).catch(() => {}); }

  function stop() {
    seq++;
    armed = false;
    if (!run) return;
    for (const n of run.nodes) { n.src.onended = null; try { n.src.stop(); } catch { /* not started */ } try { n.gain.disconnect(); } catch { /* gone */ } }
    run = null;
  }

  async function begin() {
    stop();
    began = Date.now();
    if (ctx.state.muted || !ctx.state.playing || !shot()) return;
    const list = cues(), a = audioContext();
    if (!list.length || !a) return;
    const mine = ++seq;
    stopPreview();   // a take being auditioned gives way: the shot plays
    await resumeAudio();
    const ready = (await Promise.all(list.map(async (c) => { try { return [c, await decode(c.take.blob, c.take.ext)]; } catch (e) { console.warn('sound', e); return null; } }))).filter(Boolean);
    if (mine !== seq || !ctx.state.playing || ctx.state.muted) return;   // paused, muted or started again while the takes loaded
    const s = shot(), fps = s.fps || 24;
    master ||= a.createGain();
    master.connect(a.destination);
    const base = a.currentTime + LEAD, from = ctx.state.frame + LEAD * fps, nodes = [];
    for (const [cue, res] of ready) {
      const plan = playPlan(cue, from, fps, s.duration);
      if (!plan) continue;
      const src = a.createBufferSource(), gain = a.createGain(), at = base + plan.delay;
      src.buffer = res.buffer;
      gain.gain.setValueAtTime(plan.points[0][1], at);
      for (const [tau, g] of plan.points.slice(1)) gain.gain.linearRampToValueAtTime(g, at + tau);
      src.connect(gain).connect(master);
      if (plan.loop) { src.loop = true; src.start(at, plan.offset); src.stop(at + plan.play); }
      else src.start(at, Math.min(plan.offset, Math.max(0, res.seconds - 0.001)), plan.play);
      nodes.push({ src, gain });
    }
    run = { nodes, base, from, s };
    sig = signature();
  }

  // Playing started: wake the audio now (a click or key press is what lets the browser start it) and begin on the first frame, so the
  // sound starts with the picture rather than with the button.
  ctx.on('playing', (on) => {
    if (!on) { session = false; stop(); return; }
    resumeAudio();
    armed = true;
    setTimeout(() => { if (armed && ctx.state.playing) { armed = false; session = true; begin(); } }, 120);
  });
  ctx.on('frame', (f) => {
    // Stepping, scrubbing and the end of a shot stop playback without saying so: the sound goes with it.
    if (!ctx.state.playing) { session = false; if (run || armed) stop(); return; }
    if (armed) { armed = false; session = true; begin(); return; }
    if (!session) { session = true; begin(); return; }   // playing began without the event (another module set it)
    if (!run) return;
    const a = audioContext(), fps = run.s.fps || 24;
    if (a.state !== 'running') return;   // the browser has not let the sound start (no click yet): nothing to compare
    const heard = run.from + (a.currentTime - run.base) * fps;   // the frame the sound is at
    if (Math.abs(heard - f) > DRIFT && Date.now() - began > AGAIN) begin();
  });
  setInterval(() => { if (!ctx.state.playing && (run || armed)) { session = false; stop(); } }, 250);   // a stop that no frame announced
  ctx.on('mute', () => { if (ctx.state.muted) stop(); else if (ctx.state.playing) begin(); });
  ctx.on('shot', () => { stop(); preload(); sig = ''; });
  ctx.on('audio', () => {
    preload();
    if (ctx.state.playing && !ctx.state.muted && signature() !== sig) begin();   // a take was approved or a cue moved while playing
  });
  document.addEventListener('visibilitychange', () => { if (document.hidden) stop(); else if (ctx.state.playing) { session = true; begin(); } });   // the picture stops with the page; the sound follows it back
  preload();
}
