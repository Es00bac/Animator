// The previs approval gate in the interface (docs/design.md "Previs"). Nothing is drawn for a shot until the person has watched its
// 3D animatic (the staged, animated mannequins, cameras and lights) and approved it. The studio answers with `shot.previs_state`
// (GET /api/shots/{id}) and `overview.previs` (GET /api/state); this file turns them into words (pure, no DOM: `describe`,
// `queueParts`, `heldNote`) and into the banner that sits at the top of the Shot panel and above the timeline (`previsBanner`):
// "Watch the animatic, then approve it to start drawing", with Play and Approve, and the approved / changed state with when and
// what changed. The approval itself is POST /api/shots/{id}/previs (only the person; an agent is refused), taking it back DELETE.
import { api } from './api.js';
import { el } from './ui.js';

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const list = (names) => (names.length > 1 ? `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}` : names[0] || '');
// How the studio names the parts of a staging that can change (animator/previs.py WORDS).
export const PART_WORDS = { poses: 'poses', set: 'set', lights: 'lights', cameras: 'cameras', frames: 'length or size' };
export const partsWords = (parts) => list((parts || []).map((p) => PART_WORDS[p] || p));

export function whenText(ts) {
  if (!ts) return '';
  try { return new Date(ts * 1000).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }); } catch { return ''; }
}

// How many drawings wait for the previs of a shot (of every cut, in a scene): from the studio's overview, which follows the jobs.
export function heldCount(overview, shot, scene) {
  const by = overview?.previs?.shots;
  if (!by) return shot?.previs_state?.held || 0;
  const ids = scene && shot?.previs_state?.scope === 'scene' ? [...new Set((scene.cuts || []).map((c) => c.shot_id).filter(Boolean)), shot.id] : [shot?.id];
  return [...new Set(ids)].reduce((n, id) => n + (by[id] || 0), 0);
}

// What the banner says about the open shot. `shot` carries previs_state; `held` is heldCount(...); `fmt` formats a time.
// Returns null when there is nothing to say (no shot, or an older studio that does not know previs).
export function describe(shot, { held = 0, fmt = whenText } = {}) {
  const st = shot?.previs_state;
  if (!st) return null;
  const scene = st.scope === 'scene', what = scene ? 'scene' : 'shot', cuts = st.cuts || 0;
  const out = {
    kind: !st.required ? 'off' : st.status, scene, cuts, held, changed: st.changed || [], changedWords: partsWords(st.changed),
    when: fmt(st.approved_at), signature: st.signature, newCut: !!st.new_cut,
    heldWords: held ? `${plural(held, 'drawing is', 'drawings are')} waiting for your approval` : '',
    canApprove: st.required && st.status !== 'approved', canRevoke: st.required && st.status !== 'none',
  };
  const all = scene && cuts > 1 ? ` Approving covers all ${cuts} cuts of the scene as they stand now.` : '';
  if (out.kind === 'off') {
    Object.assign(out, { title: 'Previs approval is off', short: 'Previs approval is off',
      lead: 'Drawings of this shot start as soon as they are ready. Turn it on in Settings to hold them until you have approved the animatic.' });
  } else if (out.kind === 'approved') {
    Object.assign(out, { title: 'Previs approved', short: `Previs approved${out.when ? ` ${out.when}` : ''}`,
      lead: `You approved ${scene ? `the scene’s animatic (${plural(cuts, 'cut', 'cuts')})` : 'this animatic'}${out.when ? ` on ${out.when}` : ''}. Drawings of this ${what} can start. If the staging changes, you will be asked again.` });
  } else if (out.kind === 'changed') {
    const what2 = out.changedWords ? ` (${out.changedWords})` : '';
    Object.assign(out, { title: 'Previs changed since you approved it', short: `Previs changed since you approved it${what2}: watch it again, then approve`,
      lead: `The staging changed since you approved it${out.when ? ` on ${out.when}` : ''}${out.changedWords ? `: ${out.changedWords}` : ''}. Watch the animatic again and approve it. New drawings of this ${what} wait until you do; drawings already queued or being drawn carry on.${all}` });
  } else {
    Object.assign(out, { title: 'Watch the animatic, then approve it to start drawing', short: 'Watch the animatic, then approve it to start drawing',
      lead: out.newCut
        ? 'This cut was added after you approved the scene’s previs, so it needs your approval too. Nothing in it is drawn until you have watched it and approved it.'
        : `Nothing is drawn for this ${what} until you have watched its 3D animatic (the mannequins acting on the set, seen through the shot’s camera) and approved it. Their poses, the set, the cameras, the lights and the length are approved together. Library sheets and sound are not held.${all}` });
  }
  out.approveLabel = out.kind === 'changed' ? 'Approve again' : scene && cuts > 1 ? `Approve all ${cuts} cuts` : 'Approve previs';
  return out;
}

// The top bar's queue summary as parts: waiting drawings that the previs holds back are named on their own.
export function queueParts(counts, previs) {
  const j = counts || {}, held = previs?.required ? Math.min(previs.held || 0, j.waiting || 0) : 0;
  const parts = [];
  if (j.running) parts.push(`${j.running} drawing`);
  if (j.queued) parts.push(`${j.queued} queued`);
  if (j.waiting - held > 0) parts.push(`${j.waiting - held} waiting`);
  if (held) parts.push(`${held} waiting for previs approval`);
  if (j.review) parts.push(`${j.review} to review`);
  if (j.failed) parts.push(`${j.failed} failed`);
  return parts;
}

// A sentence to add to "queued" messages when the previs will hold the drawing, else ''.
export function heldNote(shot) {
  const st = shot?.previs_state;
  if (!st || st.ok) return '';
  return st.status === 'changed'
    ? ' It waits: the staging changed since you approved the previs. Watch the animatic again and approve it to start drawing.'
    : ' It waits: the previs of this shot is not approved yet. Watch the animatic and approve it (the banner above the timeline) to start drawing.';
}

// ---- the banner ---------------------------------------------------------------------------------------------------------------
const svg = (d) => `<svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
const ICONS = {
  none: svg('<path d="M1.5 8s2.3-4.5 6.5-4.5S14.5 8 14.5 8 12.2 12.5 8 12.5 1.5 8 1.5 8z"/><circle cx="8" cy="8" r="2"/>'),
  changed: svg('<path d="M8 2.2l6.2 11H1.8z"/><path d="M8 6.6v3.2M8 11.7v.1"/>'),
  approved: svg('<circle cx="8" cy="8" r="6.3"/><path d="M5.2 8.3l2 2 3.6-4"/>'),
  off: svg('<circle cx="8" cy="8" r="6.3"/><path d="M4.6 11.4l6.8-6.8"/>'),
  play: svg('<path d="M4.5 3.2v9.6L12.6 8z" fill="currentColor"/>'),
  pause: svg('<path d="M5 3.4v9.2M11 3.4v9.2"/>'),
};
const made = new WeakMap();

// The banner for this studio page: 'panel' (the Shot tab: the full explanation) or 'bar' (above the timeline: one line). Each is built
// once and kept up to date by the events; the Shot tab and the timeline put the same node back after they redraw themselves.
export function previsBanner(ctx, mode) {
  if (!made.has(ctx)) made.set(ctx, createBanners(ctx));
  return made.get(ctx)[mode];
}

function createBanners(ctx) {
  const S = ctx.state;
  const watched = new Set();   // the stagings (signatures) the person has played here: Approve asks first if this one was not
  let busy = false;
  const current = () => describe(S.shot, { held: heldCount(S.overview, S.shot, ctx.sceneDoc?.()) });

  function markWatched() { const sig = S.shot?.previs_state?.signature; if (sig && S.playing) watched.add(sig); }

  // Play the animatic: the Composite tab in Animatic mode, from the first frame; for a scene, the whole edit cut to cut.
  async function play() {
    if (!S.shot) return;
    if (S.playing) {
      if (S.scenePlay && ctx.scenePlayer) ctx.scenePlayer.stop();
      else { S.playing = false; ctx.emit('playing', false); }
      return;
    }
    ctx.showTab('center', 'stage');
    ctx.stage?.setMode?.('animatic');
    const sc = ctx.sceneDoc?.();
    if (sc && sc.cuts.length > 1 && ctx.scenePlayer) {
      await ctx.sceneOps.gotoSceneFrame(0);
      await ctx.scenePlayer.start();
    } else {
      S.scenePlay = false;
      ctx.setFrame(0);
      S.playing = true;
      ctx.emit('playing', true);
    }
    markWatched();
  }

  async function approve() {
    const shot = S.shot, v = current();
    if (!shot || !v || busy) return;
    if (!watched.has(v.signature)) {
      const pick = await ctx.modal('You have not played this animatic yet',
        el('div', { class: 'pv-ask' }, el('p', {}, 'Approving the previs tells the studio the staged animation is right, so it can start drawing: every pose, camera move and light. It is worth a look first.'),
          el('p', { class: 'p-hint' }, v.scene && v.cuts > 1 ? 'Play scene shows every cut in turn.' : 'Play shows the shot from the first frame: the mannequins acting on the set, seen through the camera.')),
        [{ label: 'Cancel', value: null }, { label: 'Approve without playing', value: 'approve' }, { label: 'Play it first', primary: true, value: 'play' }]);
      if (pick === 'play') { await play(); return; }
      if (pick !== 'approve') return;
    }
    busy = true; paintAll();
    try {
      await api.post(`/api/shots/${shot.id}/previs`, { signature: v.signature });
      await Promise.all([ctx.refresh('shot'), ctx.refresh('overview'), ctx.refresh('frames'), ctx.refresh('jobs')]);
      ctx.toast(`Previs approved. Drawings of ${v.scene && v.cuts > 1 ? `all ${v.cuts} cuts` : `“${shot.name}”`} can start now${v.held ? ` (${plural(v.held, 'drawing was', 'drawings were')} waiting)` : ''}.`, 'ok', 6000);
    } catch (e) {
      ctx.toast(e.message, 'warn', 8000);
      await ctx.refresh('shot');
    } finally { busy = false; paintAll(); }
  }

  async function revoke() {
    const shot = S.shot, v = current();
    if (!shot || !v || busy) return;
    const ok = await ctx.modal('Take back the approval?',
      el('div', {}, el('p', {}, `New drawings of ${v.scene && v.cuts > 1 ? 'every cut of this scene' : `“${shot.name}”`} will wait again until you approve the animatic. Drawings already queued or being drawn carry on, and nothing is deleted.`)),
      [{ label: 'Keep it approved', value: false }, { label: 'Take it back', primary: true, value: true }]);
    if (!ok) return;
    busy = true; paintAll();
    try {
      await api.del(`/api/shots/${shot.id}/previs`);
      await Promise.all([ctx.refresh('shot'), ctx.refresh('overview'), ctx.refresh('frames')]);
      ctx.toast('Approval taken back: new drawings wait for your approval again.', 'ok', 5000);
    } catch (e) { ctx.toast(e.message, 'warn', 8000); } finally { busy = false; paintAll(); }
  }

  // Both variants share their buttons' behaviour; each paints its own words.
  const playBtn = (cls) => el('button', { type: 'button', class: `pv-play ${cls}`.trim(), onclick: play });
  const approveBtn = (cls) => el('button', { type: 'button', class: `pv-approve primary ${cls}`.trim(), onclick: approve });
  const revokeBtn = (cls) => el('button', { type: 'button', class: `pv-revoke ghost ${cls}`.trim(), onclick: revoke });

  // The Shot tab's banner.
  const panel = el('section', { class: 'pv pv-panel', hidden: true, 'aria-live': 'polite' });
  const P = { ico: el('span', { class: 'pv-ico' }), title: el('b', { class: 'pv-title' }), lead: el('p', { class: 'pv-lead' }), held: el('p', { class: 'pv-held' }),
    play: playBtn(''), approve: approveBtn(''), revoke: revokeBtn('') };
  panel.append(el('div', { class: 'pv-head' }, P.ico, P.title), P.lead, P.held, el('div', { class: 'pv-actions' }, P.play, P.approve, P.revoke));

  // The line above the timeline.
  const bar = el('div', { class: 'pv pv-bar', hidden: true, 'aria-live': 'polite' });
  const B = { ico: el('span', { class: 'pv-ico' }), text: el('span', { class: 'pv-text' }), held: el('em', { class: 'pv-held' }),
    play: playBtn('pv-sm'), approve: approveBtn('pv-sm'), revoke: revokeBtn('pv-sm') };
  bar.append(B.ico, el('span', { class: 'pv-msg' }, B.text, B.held), el('span', { class: 'pv-actions' }, B.play, B.approve, B.revoke));

  function setPlay(btn, v, sm) {
    const playing = !!S.playing;
    const label = playing ? 'Pause' : v.scene && v.cuts > 1 ? 'Play scene' : v.kind === 'approved' ? 'Watch again' : 'Play animatic';
    btn.replaceChildren(el('span', { class: 'pv-bi', html: playing ? ICONS.pause : ICONS.play }), sm && label === 'Play animatic' ? 'Play' : label);
    btn.title = playing ? 'Pause the animatic' : v.scene && v.cuts > 1
      ? 'Play the whole scene as it is cut, from the first frame: the mannequins acting on the set, seen through each cut’s camera, in the Composite tab'
      : 'Play this shot from the first frame as an animatic: the mannequins acting on the set, seen through the staging camera, in the Composite tab';
    btn.disabled = busy;
  }

  function paint() {
    const v = current();
    panel.className = `pv pv-panel${v ? ` pv-${v.kind}` : ''}`;
    bar.className = `pv pv-bar${v ? ` pv-${v.kind}` : ''}`;
    panel.hidden = !v;
    bar.hidden = !v || v.kind === 'off';   // nothing to say above the timeline when the gate is off (the Shot tab says so)
    if (!v) return;
    const icon = ICONS[v.kind] || ICONS.none;
    // the panel
    P.ico.innerHTML = icon; P.title.textContent = v.title; P.lead.textContent = v.lead;
    P.held.textContent = v.heldWords ? `${v.heldWords}.` : ''; P.held.hidden = !v.heldWords || v.kind === 'approved';
    setPlay(P.play, v, false); P.play.hidden = v.kind === 'off';
    P.approve.textContent = v.approveLabel; P.approve.hidden = !v.canApprove; P.approve.disabled = busy;
    P.approve.title = 'Tell the studio this staged animation is right, so it can start drawing. Only you can do this';
    P.revoke.textContent = 'Take back approval'; P.revoke.hidden = !v.canRevoke || v.kind === 'changed'; P.revoke.disabled = busy;
    P.revoke.title = 'New drawings wait again until you approve the animatic. Drawings already queued or being drawn carry on';
    // the bar
    B.ico.innerHTML = icon; B.text.textContent = v.short;
    B.held.textContent = v.heldWords && v.kind !== 'approved' ? ` · ${v.heldWords}` : '';
    setPlay(B.play, v, true);
    B.approve.textContent = v.kind === 'changed' ? 'Approve again' : v.scene && v.cuts > 1 ? `Approve ${v.cuts} cuts` : 'Approve'; B.approve.hidden = !v.canApprove; B.approve.disabled = busy;
    B.approve.title = P.approve.title;
    B.revoke.textContent = 'Take back'; B.revoke.hidden = v.kind !== 'approved'; B.revoke.disabled = busy; B.revoke.title = P.revoke.title;
    bar.title = v.lead;
  }
  const paintAll = paint;

  let lastPlaying = !!S.playing;
  for (const name of ['shot', 'scene', 'overview', 'jobs', 'project']) ctx.on(name, () => { markWatched(); paint(); });
  ctx.on('playing', () => { lastPlaying = !!S.playing; markWatched(); paint(); });
  ctx.on('frame', () => { if (lastPlaying !== !!S.playing) { lastPlaying = !!S.playing; paint(); } });   // playback stopped on its own (no loop, a scene's end)
  paint();
  return { panel, bar };
}
