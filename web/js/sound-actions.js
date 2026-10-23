// Things the interface does to a shot's sound: move or resize a cue, ask for takes, delete, and open the editor. The timeline, the
// editor and Review share them. A change shows at once (the cue in ctx.state.audio is updated), is saved, and the studio's own
// answer replaces it; a refused change shows the reason and the studio's version comes back.
import { el } from './ui.js';
import { KIND_NAME } from './sound-math.js';

// The studio's messages are written for the director's tools; say the same things to a person.
export function plain(message) {
  return String(message || '')
    .replace(/Sound is switched off in Settings \(audio_enabled\): the person can turn it on\./, 'Sound is switched off. Turn it on in Settings, under Sound.')
    .replace(/(\S.*?) has no voice yet: give the character one \(voices_list, voice_design, voice_save\) before recording their lines/, '$1 has no voice yet. Give the character one in Characters, Voice, before recording their lines')
    .replace(/The person can raise it in Settings \(elevenlabs_month_chars\)\./, 'You can raise it in Settings, under Sound.')
    .replace(/\(set cast_id\)|: set cast_id/g, '')
    .replace(/say who speaks this line \(cast_id, see shot_get\)/, 'choose who speaks this line');
}

export function soundActions(ctx) {
  const base = () => `/api/shots/${ctx.state.shot.id}/audio`;
  const shotName = () => ctx.state.shot?.name || 'this shot';
  const api = ctx.api;
  const act = {
    // Change a cue. `local` is what to show before the studio answers (default: the same fields).
    async change(cue, changes, local = changes) {
      Object.assign(cue, local);
      ctx.emit('audio', ctx.state.audio);
      try { await api.patch(`${base()}/${cue.id}`, changes); } catch (e) { ctx.toast(`The sound was not changed: ${plain(e.message)}`, 'error', 6500); }
      await ctx.refresh('audio');
    },
    move(cue, start) { return act.change(cue, { start }, { start, end: cue.end + (start - cue.start) }); },
    resize(cue, length) { return act.change(cue, { length }, { length, end: cue.start + length }); },

    // Ask for takes of a cue. Returns the new jobs, or null when the studio refused (the reason is shown).
    async makeTake(cue, count = 1, note = '') {
      if (cue.kind === 'dialog' && !cue.voice) { ctx.toast(`${cue.speaker || 'This character'} has no voice yet. Give them one in Characters, Voice, then make a take.`, 'warn', 7000); return null; }
      try {
        const jobs = await api.post(`${base()}/${cue.id}/take`, { count, note });
        ctx.toast(`${jobs.length === 1 ? 'A take is' : `${jobs.length} takes are`} on the way. ${ctx.state.overview?.settings?.queue_paused ? 'The queue is paused: resume it to start recording. ' : ''}It shows up here and in Review when it is ready to hear.`, 'ok', 6000);
        await Promise.all([ctx.refresh('audio'), ctx.refresh('jobs'), ctx.refresh('overview')]);
        return jobs;
      } catch (e) { ctx.toast(plain(e.message), 'error', 8000); return null; }
    },

    async remove(cue) {
      const ok = await ctx.modal('Delete this sound?', el('p', { style: { margin: 0, lineHeight: 1.5 } }, `Remove “${cue.label}” from ${shotName()}? Its takes go with it.`), [{ label: 'Keep it', value: false }, { label: 'Delete', primary: true, value: true }]);
      if (!ok) return false;
      try { await api.del(`${base()}/${cue.id}`); await ctx.refresh('audio'); ctx.refresh('jobs'); return true; } catch (e) { ctx.toast(`Not deleted: ${plain(e.message)}`, 'error', 6500); return false; }
    },

    // The editor is a module of its own, loaded when it is first wanted.
    async edit(cueId) { (await import('./sound-editor.js')).openEditor(ctx, { cueId }); },
    async add(kind = 'dialog', start = null) { (await import('./sound-editor.js')).openEditor(ctx, { kind, start: start ?? ctx.state.frame }); },
  };
  return act;
}

export const noun = (kind) => ({ dialog: 'a line of dialogue', sfx: 'an effect', music: 'a piece of music', ambience: 'an ambience' }[kind] || `a ${KIND_NAME[kind] || 'sound'}`);
