// Things the timeline can do to the shot: queue drawings, change cadence, hide layers, delete keys.
// Visible changes (cadence, visibility, deleted keys) are applied locally first, then saved; a failed
// save shows the reason and restores the studio's version.
import { STATUS_LABEL, el } from './ui.js';
import { cadenceName } from './timeline-model.js';
import { FRAME_STATES } from './timeline-frames.js';
import { soundLegend } from './timeline-sound.js';
import { heldNote } from './previs.js';

export function createTimelineActions(ctx) {
  const shot = () => ctx.state.shot;
  const publish = () => ctx.emit('shot', ctx.state.shot);
  const base = () => `/api/shots/${shot().id}`;

  async function guard(what, fn) {
    try { return await fn(); } catch (e) {
      ctx.toast(`${what}: ${e.message}`, 'error', 6500);
      await ctx.refresh('shot');
      await ctx.refresh('scene');
      return undefined;
    }
  }
  const confirm = (title, text, ok = 'Delete') => ctx.modal(title, el('p', { style: { margin: 0, lineHeight: 1.5 } }, text), [{ label: 'Cancel', value: false }, { label: ok, primary: true, value: true }]);

  // The drawings that bracket `frame`: the one at or before it and the next one after it. Key drawings
  // are preferred (in-betweens are planned between keys); with no keys on a side, any drawing will do.
  function fillSpan(row, frame) {
    if (!row?.drawings?.length) return null;
    const all = row.drawings, keys = all.filter((d) => d.origin === 'key');
    const before = [...keys].reverse().find((d) => d.frame <= frame) || [...all].reverse().find((d) => d.frame <= frame);
    const after = keys.find((d) => d.frame > frame) || all.find((d) => d.frame > frame);
    if (!before || !after) return null;
    const step = row.layer.step || 2;
    return { start: before.frame, end: after.frame, step, count: Math.max(0, Math.floor((after.frame - before.frame - 1) / step)) };
  }

  return {
    fillSpan,

    async drawKey(row, f) {
      const d = row.byFrame?.get(f);
      const job = await guard('Could not queue the key drawing', () => ctx.api.post(`${base()}/layers/${row.layer.id}/key-drawing`, { f }));
      if (!job) return;
      const held = heldNote(shot());   // the previs of this shot may not be approved yet: say that the drawing waits
      ctx.toast((d ? `Redrawing the key at frame ${f}. The old one stays until the new one is approved.` : `Key drawing queued at frame ${f}. It shows up in Review when it is ready.`) + held, held ? 'warn' : 'ok', held ? 9000 : 4500);
      ctx.refresh('drawings'); ctx.refresh('jobs');
    },

    async fillInbetweens(row, frame) {
      const span = fillSpan(row, frame);
      if (!span) { ctx.toast('Put the playhead between two drawings first.', 'warn'); return; }
      if (span.count < 1) { ctx.toast(`There is no room for in-betweens between frames ${span.start} and ${span.end} on ${cadenceName(span.step)}.`, 'info', 5000); return; }
      if (span.count > 12 && !(await confirm('Fill in many in-betweens?', `This plans ${span.count} drawings between frames ${span.start} and ${span.end} (on ${cadenceName(span.step)}). Each one uses image-generation time. Continue?`, 'Fill them in'))) return;
      const res = await guard('Could not plan the in-betweens', () => ctx.api.post(`${base()}/layers/${row.layer.id}/inbetweens`, { start: span.start, end: span.end }));
      if (!res) return;
      const rounds = new Map();
      for (const o of [...(res.order || [])].sort((a, b) => a.level - b.level || a.frame - b.frame)) {
        if (!rounds.has(o.level)) rounds.set(o.level, []);
        rounds.get(o.level).push(`f${o.frame}`);
      }
      const order = [...rounds].map(([, fs], i) => `Round ${i + 1}${i === 0 ? ' (the middle)' : ''}: ${fs.join(', ')}`).join('\n');
      ctx.toast(res.frames?.length
        ? `Planned ${res.frames.length} in-betweens from frame ${span.start} to ${span.end} on ${cadenceName(res.step)}, middle first:\n${order}\nEach waits until its two neighbours are approved.${heldNote(shot())}`
        : 'Nothing new to plan: every slot already has a drawing.', 'ok tl-order', 11000);
      ctx.refresh('drawings'); ctx.refresh('jobs');
    },

    // A mouth or eyes cel has no in-betweens: planning it asks for a drawing where the voice, a blink, an expression or a head drawing at
    // another angle changes what it shows, and shows a picture already drawn for the same shape on that head drawing again (no job:
    // docs/design.md "Face layers").
    async planFace(row) {
      const what = row.layer.part === 'mouth' ? 'mouth' : 'eyes';
      const res = await guard(`Could not plan the ${what}`, () => ctx.api.post(`${base()}/layers/${row.layer.id}/fill`, {}));
      if (!res) return;
      const drawn = res.jobs?.length || 0, again = res.reused?.length || 0;
      ctx.toast(drawn || again
        ? `Planned ${drawn} ${what} drawing${drawn === 1 ? '' : 's'}${again ? `, and ${again} more frame${again === 1 ? '' : 's'} show${again === 1 ? 's' : ''} a drawing made for another (no new drawing needed)` : ''}.${heldNote(shot())}`
        : `Nothing new to plan: every change of the ${what} already has its drawing.`, 'ok', 7000);
      ctx.refresh('drawings'); ctx.refresh('jobs');
    },

    async setCadence(layer, step) {
      if (layer.step === step) return;
      layer.step = step; publish();
      await guard('Could not change the cadence', () => ctx.api.patch(`${base()}/layers/${layer.id}`, { step }));
    },

    // A title's bar was dragged: show the new frames at once, then save them (the studio rebuilds its shapes).
    async retimeTitle(layer, span) {
      Object.assign(layer.title, span); publish();
      await guard('Could not retime the title', () => ctx.api.patch(`${base()}/titles/${layer.id}`, { start: span.start, end: span.end }));
      ctx.refresh('shot');
    },

    async setVisible(layer, visible) {
      layer.visible = visible; publish();
      await guard('Could not change visibility', () => ctx.api.patch(`${base()}/layers/${layer.id}`, { visible }));
    },

    async deleteKey(diamond, row) {
      const f = diamond.f;
      if (diamond.kind === 'pose') {
        if (!(await confirm('Delete pose key?', `Remove ${row.cast?.name || 'the character'}’s pose key at frame ${f}? The frames around it will be filled in between the neighbouring keys.`))) return;
        row.cast.keys = row.cast.keys.filter((k) => k.f !== f); publish();
        await guard('Could not remove the key', () => ctx.api.del(`${base()}/cast/${row.cast.id}/keys/${f}`));
      } else if (diamond.kind === 'cam3d' && ctx.cameraTarget?.().kind === 'scene') {   // a key of another camera of the scene (keyed in scene frames)
        const t = ctx.cameraTarget(), sf = f + t.start;
        if (t.camera.keys.length <= 1) { ctx.toast('A camera keeps at least one key.', 'warn'); return; }
        if (!(await confirm('Delete camera key?', `Remove ${t.camera.name}’s key at scene frame ${sf}? The camera will move smoothly between its other keys instead.`))) return;
        t.camera.keys = t.camera.keys.filter((k) => k.f !== sf); ctx.emit('scene', ctx.state.scene);
        await guard('Could not remove the camera key', () => ctx.api.del(`/api/scenes/${t.scene.id}/cameras/${t.camera.id}/keys/${sf}`));
      } else if (diamond.kind === 'cam2d' || diamond.kind === 'cam3d') {
        const cam = diamond.kind === 'cam3d' ? shot().camera3d : shot().camera;
        if (cam.keys.length <= 1) { ctx.toast('A camera keeps at least one key.', 'warn'); return; }
        if (!(await confirm('Delete camera key?', `Remove the ${diamond.kind === 'cam3d' ? 'staging camera' : 'camera move'} key at frame ${f}?`))) return;
        cam.keys = cam.keys.filter((k) => k.f !== f); publish();
        await guard('Could not remove the camera key', () => ctx.api.del(`${base()}/${diamond.kind === 'cam3d' ? 'camera3d' : 'camera'}/keys/${f}`));
      } else if (diamond.kind === 'objkey') {   // a key of a layout block that moves
        const ob = row.object;
        if (!(await confirm('Delete key?', `Remove ${ob.name}’s key at frame ${f}? It will move between its other keys instead.`))) return;
        ob.keys = (ob.keys || []).filter((k) => k.f !== f); if (!ob.keys.length) delete ob.keys; publish();
        await guard('Could not remove the key', () => ctx.api.del(`${base()}/objects/${ob.id}/keys/${f}`));
        ctx.refresh('shot');
      } else if (diamond.kind === 'xform') {
        const names = diamond.props.map((p) => p.prop).join(', ');
        if (!(await confirm('Delete layer move key?', `Remove the ${names} key${diamond.props.length > 1 ? 's' : ''} at frame ${f} on “${row.layer.name}”?`))) return;
        const keys = row.layer.transform.keys;
        for (const p of diamond.props) keys[p.prop] = (keys[p.prop] || []).filter((k) => k.f !== f);
        publish();
        for (const p of diamond.props) await guard('Could not remove the key', () => ctx.api.del(`${base()}/layers/${row.layer.id}/keys/${p.prop}/${f}`));
      }
    },

    // A layout block that moves: key it where it is at frame f, or let go of it there (the studio works out the rest).
    async keyObject(ob, f) {
      const key = await guard('Could not key the block', () => ctx.api.put(`${base()}/objects/${ob.id}/keys`, { f }));
      if (key) { ctx.toast(`${ob.name} keyed at frame ${f}: it stands where it is now, and moves between its keys.`, 'ok', 4000); await ctx.refresh('shot'); await ctx.refresh('scene'); }
    },
    async releaseObject(ob, f) {
      const r = await guard('Could not let go of the block', () => ctx.api.post(`${base()}/objects/${ob.id}/release`, { f }));
      if (r) { ctx.toast(`${r.holder} lets go of ${ob.name} at frame ${f}.`, 'ok', 4000); await ctx.refresh('shot'); await ctx.refresh('scene'); }
    },

    openInReview(drawing) {
      if (!drawing?.job_id) { ctx.toast('This drawing has no job yet.', 'info'); return; }
      ctx.showTab('right', 'review');
      ctx.select('jobId', drawing.job_id);
    },
  };
}

// The legend: what the colors and shapes on the timeline mean.
export function legendNode() {
  const chip = (c, label, hint) => el('div', { class: 'tl-leg-row', title: hint }, el('i', { style: { background: c } }), el('span', {}, label));
  const stat = (s, hint) => chip(`var(--st-${s})`, STATUS_LABEL[s], hint);
  const frameState = ([k, label, hint]) => el('div', { class: 'tl-leg-row', title: `${label}: ${hint}` }, el('i', { class: `tl-fs fs-${k}` }), el('span', {}, label));
  return el('div', { class: 'tl-legend' },
    el('h4', {}, 'Frame strip'),
    el('p', { class: 'tl-leg-note' }, 'Under each drawing layer’s drawings: one small cell for every frame, colored by what that frame shows right now. A dashed amber cell is a drawing on hold until you approve the shot’s previs (the banner above the timeline). A violet cell with a green foot (and a violet dot on its drawing) is an approved drawing that is out of date: what it was drawn from has changed since, and the line above the timeline says what and offers to redraw it. Hover a cell for its job.'),
    el('div', { class: 'tl-leg-grid cols3' }, FRAME_STATES.map(frameState)),
    el('h4', {}, 'Drawing status'),
    el('div', { class: 'tl-leg-grid' },
      stat('planned', 'Planned, not requested yet'), stat('waiting', 'Waiting for something it depends on'), stat('queued', 'Ready, waiting its turn'), stat('running', 'Being drawn now'),
      stat('review', 'Drawn, waiting for approval'), stat('approved', 'Approved: now a source of truth'), stat('rejected', 'Rejected, will be redrawn'), stat('failed', 'Failed, can be retried')),
    el('h4', {}, 'Shapes'),
    el('div', { class: 'tl-leg-list' },
      el('div', {}, el('b', {}, 'Tall cell'), ' key drawing (an extreme pose). ', el('b', {}, 'Short cell'), ' in-between; the number is the order it is drawn in (1 = the middle first).'),
      el('div', {}, el('b', {}, 'Light bar'), ' hold: the last approved drawing stays on screen until the next one.'),
      el('div', {}, el('b', {}, 'Outlined box'), ' an empty slot on the layer’s cadence (ones, twos or threes).'),
      el('div', {}, el('b', {}, 'Mouth and eyes rows'), ' (a character split into cels): the body and head hold; only the mouth and eyes are redrawn. Each bar says what it shows ("wide", "blink", "open · smiling"); ', el('b', {}, '↺'), ' is a drawing shown again, not drawn again. Hover the strip for what a frame wants and what it shows.'),
      el('div', {}, el('span', { class: 'tl-dia pose' }), ' pose key: a pose you set on purpose; the computer fills in between. ', el('span', { class: 'tl-dia xform' }), ' small hollow: a layer move key (slide, scale, rotate, fade).'),
      el('div', {}, el('span', { class: 'tl-dia cam' }), ' staging camera key · ', el('span', { class: 'tl-dia move' }), ' camera move key.'),
      el('div', {}, el('b', {}, 'Cuts row'), ' (a shot in a scene): the edit. Each coloured stretch is one cut, filmed by the camera named on it, and each cut is a shot. The ruler counts the scene’s frames. Drag the edge between two cuts to move the cut point, click a cut to choose its camera, ', el('b', {}, 'Cut here'), ' cuts at the playhead, ', el('b', {}, 'Play scene'), ' plays every cut in turn. The staging-camera row shows the camera picked in Rig & staging, in its colour.'),
      el('div', {}, 'Colored dots on the ruler are review notes (green good, red fix, blue idea, amber question). A note on several frames is a band, with its dot on the primary frame.'),
      el('div', {}, 'Numbered stretches on the ruler, just above the frame ticks, are the beats of the shot’s plan: its story moments. Hover one to read it; each drawing in it is told that moment. Write them in the Shot tab, under Plan.'),
      el('div', {}, el('b', {}, 'Shift-drag'), ' on the ruler or a layer row selects a range of frames (shift-click moves its nearer end). The ', el('span', { class: 'tl-star' }, '★'), ' is its primary frame: the playhead while it is inside the range, otherwise its middle. “Note on frames…” writes a note about the range for the director; ', el('b', {}, 'Review'), ' plays the frames together and shows what the numbers find in their drawings: pops, colours that change, feet that slide.')),
    soundLegend());
}
