// The cue editor: one sound of the shot, written in words. A line of dialogue (who says it, the words, how), an effect (what you hear),
// music (the mood) or an ambience (the place), when it starts and how long it is, and, once it exists, its takes: make some, listen,
// compare with the one in use (A/B), approve, reject or redo. Each kind has a one-line hint, and "Ask the director" sends the request
// in words instead. Opened from the timeline (+ Sound, double-click) and from Review.
import { el } from './ui.js';
import { fillDirector, sendToDirector } from './director.js';
import { DEFAULTS, KINDS, SECONDS, STATE_NAME, cueState, deliveryTags, estimateChars, spokenText, statusWords, supportsTags } from './sound-math.js';
import { abPlayer, playButton, stopPreview, waveCanvas } from './sound.js';
import { plain, soundActions } from './sound-actions.js';

const KIND = {
  dialog: { title: 'Dialogue', need: 'Write what they say first.', hint: 'A line one of the characters says. The mouth on the mannequin follows the recording.', what: 'What do they say?',
    ph: 'e.g. Did you hear that? [pause] Something is out there.', help: 'The words as they are said. Put a feeling in square brackets where it happens: “Wait [pause] what was that? [laughs]”.' },
  sfx: { title: 'Effect', need: 'Describe what you hear first.', hint: 'A sound for something you see happening: a door, footsteps, a glass breaking. Say what you hear.', what: 'What do you hear?',
    ph: 'e.g. heavy wooden door slams in a stone hallway', help: 'Be concrete: what makes the sound, where, how hard. “Heavy wooden door slams in a stone hallway” works better than “door”.' },
  music: { title: 'Music', need: 'Describe the music first.', hint: 'A tune under the scene. Describe the mood and the instruments; there is no singing unless you ask for it.', what: 'What kind of music?',
    ph: 'e.g. warm acoustic guitar, slow and hopeful, a little melancholy', help: 'The mood, the instruments, the speed. It is instrumental unless you say “vocals”, “singing” or “choir”.' },
  ambience: { title: 'Ambience', need: 'Say which place or weather first.', hint: 'The sound of a place that runs under the scene: rain, a busy street, a quiet room. It repeats until it ends.', what: 'Which place or weather?',
    ph: 'e.g. light rain on a tin roof', help: 'What you would hear standing there, with nothing happening. It repeats for as long as you set.' },
};
const TAGS = ['whispers', 'shouts', 'sighs', 'laughs', 'excited', 'nervous', 'sad', 'angry', 'calm', 'pause'];
const TAKE_WORD = { waiting: 'Waiting', queued: 'In line', running: 'Recording…', review: 'Ready to hear', approved: 'Approved', rejected: 'Rejected', failed: 'Failed', cancelled: 'Cancelled' };
const TAKE_HINT = { waiting: 'It is being prepared.', queued: 'It will be recorded as soon as a worker is free (a paused queue holds it).', running: 'ElevenLabs is making it now.',
  review: 'Listen to it, then approve it to use it, or reject it.', approved: 'You approved this one.', rejected: 'You threw this one away.', failed: 'ElevenLabs could not make it.', cancelled: 'Stopped before it was made.' };
const field = (label, input, help) => el('label', { class: 'field' }, el('span', {}, label), input, help ? el('small', {}, help) : null);

// A dialog of the same look as the others, but one the editor can keep open and update (the takes arrive while it is up).
function overlay(title) {
  const root = document.getElementById('modal-root');
  const box = el('div', { class: 'modal snd-modal p-mid', role: 'dialog', 'aria-label': title });
  const wrap = el('div', { class: 'modal-wrap' }, box);
  const self = { box, dirty: () => false, closers: [] };
  self.close = () => { document.removeEventListener('keydown', onKey, true); wrap.remove(); stopPreview(); self.closers.forEach((f) => f()); };
  const onKey = (e) => { if (e.key === 'Escape' && root.lastElementChild === wrap) { e.stopPropagation(); self.close(); } };
  wrap.addEventListener('mousedown', (e) => { if (e.target === wrap && !self.dirty()) self.close(); });   // a click outside closes it, unless there is typing to lose
  document.addEventListener('keydown', onKey, true);
  root.append(wrap);
  return self;
}

export function openEditor(ctx, { cueId = null, kind = 'dialog', start = null } = {}) {
  const shot = ctx.state.shot;
  if (!shot) { ctx.toast('Open a shot first.', 'warn'); return; }
  const fps = shot.fps || 24, act = soundActions(ctx), settings = () => ctx.state.overview?.settings || {};
  const view = () => (ctx.state.audio?.shot_id === shot.id ? ctx.state.audio : { cues: [], voices: [], usage: null });
  const find = (id) => view().cues.find((c) => c.id === id) || null;
  let cue = cueId ? find(cueId) : null;
  if (cueId && !cue) { ctx.toast('That sound is not in this shot any more.', 'warn'); return; }

  const pickSpeaker = () => {
    const cast = shot.cast || [], voiced = (id) => view().voices.find((v) => v.cast_id === id)?.voice;
    return (cast.find((c) => c.id === ctx.state.selection.castId) || cast.find((c) => voiced(c.id)) || cast[0])?.id || '';
  };
  const F = cue ? { kind: cue.kind, text: cue.text, cast_id: cue.cast_id || '', direction: cue.direction || '', start: cue.start, length: cue.length ? +(cue.length / fps).toFixed(2) : '',
    volume_db: cue.volume_db, fade_in: cue.fade_in || 0, fade_out: cue.fade_out || 0, loop: !!cue.loop }
    : { kind, text: '', cast_id: pickSpeaker(), direction: '', start: Math.round(start ?? ctx.state.frame), length: '', volume_db: DEFAULTS[kind].volume_db, fade_in: 0, fade_out: 0, loop: DEFAULTS[kind].loop };
  const original = JSON.stringify(F);
  const dlg = overlay(cue ? `Edit: ${cue.label}` : 'Add a sound');
  dlg.dirty = () => JSON.stringify(F) !== original;

  // ---- the form ----------------------------------------------------------------------------------------------------------------
  const hint = el('p', { class: 'snd-hint' });
  const formBox = el('div', { class: 'form snd-form' });
  const costLine = el('p', { class: 'snd-cost p-hint' });
  const kindBar = el('div', { class: 'p-segbtn snd-kinds', role: 'group', 'aria-label': 'What kind of sound' }, KINDS.map((k) => el('button', { type: 'button', class: 'sm', 'data-kind': k, onclick: () => switchKind(k) }, KIND[k].title)));
  const voiceOf = (castId) => view().voices.find((v) => v.cast_id === castId) || null;
  const modelOf = (castId) => voiceOf(castId)?.voice?.model || settings().tts_model || 'eleven_v3';
  let refs = {};

  function switchKind(k) {
    if (k === F.kind || cue) return;
    if (F.volume_db === DEFAULTS[F.kind].volume_db) F.volume_db = DEFAULTS[k].volume_db;   // a level the person never touched follows the kind
    if (F.loop === DEFAULTS[F.kind].loop) F.loop = DEFAULTS[k].loop;
    F.kind = k;
    drawForm();
  }
  const bind = (key, node) => { node.addEventListener('input', () => { F[key] = node.type === 'checkbox' ? node.checked : node.value; touch(); }); return node; };
  const secondsOf = (frames) => (Number.isFinite(+frames) ? `${(frames / fps).toFixed(2)} s` : '');

  function drawForm() {
    const K = KIND[F.kind], d = F.kind === 'dialog';
    refs = {};
    hint.textContent = K.hint;
    for (const b of kindBar.children) { b.classList.toggle('on', b.dataset.kind === F.kind); b.setAttribute('aria-pressed', String(b.dataset.kind === F.kind)); b.disabled = !!cue; }
    kindBar.hidden = !!cue;
    const kids = [];
    if (d) {
      const cast = shot.cast || [];
      refs.speaker = el('select', { 'aria-label': 'Who says it', onchange: (e) => { F.cast_id = e.target.value; touch(); drawVoiceNote(); } },
        cast.length ? cast.map((c) => el('option', { value: c.id, selected: c.id === F.cast_id }, `${c.name}${voiceOf(c.id)?.voice ? '' : '  (no voice yet)'}`)) : [el('option', { value: '' }, 'Nobody is in this shot')]);
      refs.voiceNote = el('div', { class: 'snd-voicenote' });
      kids.push(cast.length ? field('Who says it', refs.speaker) : el('p', { class: 'ws-warn' }, 'Nobody is in this shot yet, so there is no one to speak. Add a character in the Shot tab (Cast), or ask the director to cast the shot.'), refs.voiceNote);
    }
    refs.text = bind('text', el('textarea', { rows: d ? 3 : 2, placeholder: K.ph, 'data-fk': 'cue-text', 'aria-label': K.what }, F.text));
    kids.push(field(K.what, refs.text, K.help));
    if (d) {
      refs.direction = bind('direction', el('input', { type: 'text', value: F.direction, placeholder: 'e.g. whispering, nervous', 'aria-label': 'How they say it' }));
      const chips = el('div', { class: 'p-chips snd-tags' }, el('span', { class: 'p-hint' }, 'Add:'), TAGS.map((t) => el('button', { type: 'button', class: 'p-chip', title: `Adds [${t}]`,
        onclick: () => { const have = F.direction.split(',').map((x) => x.trim().replace(/^\[|\]$/g, '')).filter(Boolean); if (!have.includes(t)) have.push(t); F.direction = have.join(', '); refs.direction.value = F.direction; touch(); } }, t)));
      refs.preview = el('div', { class: 'snd-preview' });
      kids.push(field('How do they say it? (optional)', refs.direction, 'Short phrases: “whispering”, “angry, fast”, “out of breath”.'), chips, refs.preview,
        el('details', { class: 'snd-about' }, el('summary', {}, 'What are delivery tags?'),
          el('p', {}, 'Eleven v3 voices act on audio tags in square brackets, such as [whispers], [excited], [sighs], [laughs] or [pause]. The tags are never spoken: they change how the line is delivered.'),
          el('p', {}, 'Short phrases you type under “How do they say it” become tags in front of the line. You can also type tags inside the words, where the feeling should change: “I told you [pause] I told you!”.'),
          el('p', {}, 'Older voice models would read a tag aloud, so the studio only sends tags to Eleven v3; with another model, put the feeling into the words themselves.')));
    } else {
      refs.direction = bind('direction', el('input', { type: 'text', value: F.direction, placeholder: F.kind === 'sfx' ? 'e.g. dry, close up, no echo' : 'e.g. no drums, quiet strings', 'aria-label': 'Anything else' }));
      kids.push(field('Anything else? (optional)', refs.direction, 'Added to the description when the sound is made.'));
    }
    const [lo, hi] = SECONDS[F.kind] || [0, 0];
    refs.start = bind('start', el('input', { type: 'number', step: 1, value: F.start, class: 'snd-num', 'aria-label': 'Starts at frame' }));
    refs.startS = el('span', { class: 'p-hint' }, secondsOf(F.start));
    refs.start.addEventListener('input', () => { refs.startS.textContent = secondsOf(Number(F.start)); touch(); });
    const here = el('button', { type: 'button', class: 'sm ghost', title: 'Start at the frame the playhead is on', onclick: () => { F.start = ctx.state.frame; refs.start.value = F.start; refs.startS.textContent = secondsOf(F.start); touch(); } }, `Use the playhead (frame ${ctx.state.frame})`);
    const when = [el('label', { class: 'field snd-when' }, el('span', {}, 'It starts at frame'), el('div', { class: 'row' }, refs.start, refs.startS, here), el('small', {}, `The shot has ${shot.duration} frames, ${fps} a second. The mouth and the mix follow this frame.`))];
    if (!d) {
      refs.length = bind('length', el('input', { type: 'number', step: 0.1, min: 0, value: F.length, class: 'snd-num', placeholder: F.kind === 'sfx' ? 'let it decide' : 'to the end of the shot', 'aria-label': 'How long, in seconds' }));
      when.push(el('label', { class: 'field snd-when' }, el('span', {}, 'How long is it (seconds)?'), el('div', { class: 'row' }, refs.length, el('span', { class: 'p-hint' }, F.kind === 'sfx' ? 'empty: the sound decides' : 'empty: until the shot ends')),
        el('small', {}, `ElevenLabs makes ${F.kind === 'music' ? 'music' : 'effects'} from ${lo} to ${hi} seconds long. You can also drag the end of the block on the timeline.`)));
    }
    if (F.kind === 'ambience') {   // repeating is what an ambience is for: in plain view, not under "Mix"
      refs.loop = bind('loop', el('input', { type: 'checkbox', checked: F.loop, 'aria-label': 'Repeat until it ends' }));
      when.push(el('label', { class: 'snd-check snd-when' }, refs.loop, el('span', {}, 'Repeat until it ends'),
        el('small', {}, 'A place keeps sounding for as long as you set. Untick it to play the recording once.')));
    }
    kids.push(el('div', { class: 'snd-whenbox' }, when));
    const mix = [];
    refs.vol = bind('volume_db', el('input', { type: 'number', step: 1, min: -60, max: 12, value: F.volume_db, class: 'snd-num', 'aria-label': 'Volume in decibels' }));
    refs.fi = bind('fade_in', el('input', { type: 'number', step: 1, min: 0, value: F.fade_in, class: 'snd-num', 'aria-label': 'Fade in, frames' }));
    refs.fo = bind('fade_out', el('input', { type: 'number', step: 1, min: 0, value: F.fade_out, class: 'snd-num', 'aria-label': 'Fade out, frames' }));
    mix.push(field('Volume (dB)', refs.vol, '0 is as recorded; lower is quieter. Dialogue 0, effects −3, music −14, ambience −16 sit well together.'), field('Fade in (frames)', refs.fi), field('Fade out (frames)', refs.fo));
    if (F.kind === 'sfx') {
      refs.loop = bind('loop', el('input', { type: 'checkbox', checked: F.loop, 'aria-label': 'Make it loop smoothly' }));
      mix.push(el('label', { class: 'snd-check' }, refs.loop, el('span', {}, 'Make it loop smoothly'), el('small', {}, 'For a hum or a rattle that should run on.')));
    }
    kids.push(el('details', { class: 'snd-mix' }, el('summary', {}, 'Mix: volume and fades'), el('div', { class: 'snd-mixgrid' }, mix)));
    formBox.replaceChildren(...kids);
    drawVoiceNote();
    touch();
  }

  // Who speaks, and whether they have a voice: a line cannot be recorded without one.
  function drawVoiceNote() {
    if (!refs.voiceNote) return;
    const m = (shot.cast || []).find((c) => c.id === F.cast_id), v = voiceOf(F.cast_id);
    if (!m) { refs.voiceNote.replaceChildren(); return; }
    refs.voiceNote.replaceChildren(v?.voice
      ? el('p', { class: 'p-hint' }, `${m.name} speaks with the voice “${v.voice.name}”${v.from_asset && v.from_asset !== m.asset_id ? ' (their character’s)' : ''}.`)
      : el('div', { class: 'ws-warn snd-novoice' }, el('span', {}, `${m.name} has no voice yet, so this line can be written but not recorded.`),
        el('button', { type: 'button', class: 'sm', onclick: () => { dlg.close(); location.hash = `#ws=character&asset=${m.asset_id}&tab=voice`; } }, `Give ${m.name} a voice…`)));
  }

  // What changes with every keystroke: the preview of what the voice is given, the cost, and whether Save works.
  function touch() {
    const text = F.text.trim();
    if (refs.preview) {
      const model = modelOf(F.cast_id), tags = deliveryTags(F.direction);
      refs.preview.replaceChildren(el('span', { class: 'p-hint' }, 'What the voice is given: '),
        el('code', {}, text ? spokenText({ text, direction: F.direction }, model) : '…'),
        ...(tags && !supportsTags(model) ? [el('div', { class: 'p-hint snd-warn' }, `This voice uses ${model}, which would read tags aloud, so the delivery notes are not sent as tags. Put the feeling into the words.`)] : []));
    }
    const draft = { kind: F.kind, text, direction: F.direction, length: F.kind !== 'dialog' && Number(F.length) > 0 ? Math.round(Number(F.length) * fps) : null };
    const chars = estimateChars(draft, fps, modelOf(F.cast_id)), use = view().usage;
    const month = use ? ` This month so far: ${use.chars.toLocaleString()}${use.cap ? ` of ${use.cap.toLocaleString()}` : ''} characters.` : '';
    costLine.textContent = text ? `One take uses about ${chars.toLocaleString()} characters of ElevenLabs credit.${month}` : '';
    for (const b of [saveBtn, takeBtn]) if (b) b.disabled = !text;
    const noVoice = F.kind === 'dialog' && !voiceOf(F.cast_id)?.voice;
    if (takeBtn) { takeBtn.disabled = !text || noVoice || settings().audio_enabled === false; takeBtn.title = noVoice ? 'Give the speaker a voice first' : settings().audio_enabled === false ? 'Sound is switched off in Settings' : 'Save, then ask ElevenLabs for a recording to listen to'; }
  }

  // ---- saving ---------------------------------------------------------------------------------------------------------------------
  function collect() {
    const text = F.text.trim(), start = Math.round(Number(F.start));
    if (!text) { ctx.toast(KIND[F.kind].need, 'warn'); refs.text?.focus(); return null; }
    if (F.kind === 'dialog' && !F.cast_id) { ctx.toast('Choose who says it.', 'warn'); refs.speaker?.focus(); return null; }
    if (!Number.isFinite(start)) { ctx.toast('The start is a frame number.', 'warn'); refs.start?.focus(); return null; }
    let length = null;
    if (F.kind !== 'dialog' && String(F.length).trim() !== '') {
      const sec = Number(F.length);
      if (!(sec > 0)) { ctx.toast('The length is a number of seconds, or empty.', 'warn'); refs.length?.focus(); return null; }
      length = Math.max(1, Math.round(sec * fps));
    }
    const num = (v, d) => (String(v).trim() === '' || !Number.isFinite(Number(v)) ? d : Number(v));
    const all = { text, start, direction: F.direction.trim(), volume_db: num(F.volume_db, DEFAULTS[F.kind].volume_db), fade_in: Math.max(0, Math.round(num(F.fade_in, 0))), fade_out: Math.max(0, Math.round(num(F.fade_out, 0))), loop: !!F.loop };
    if (F.kind === 'dialog') all.cast_id = F.cast_id; else all.length = length;
    if (!cue) return { body: { kind: F.kind, ...all }, changes: all };
    const changes = {};
    for (const [k, v] of Object.entries(all)) if (JSON.stringify(v) !== JSON.stringify(k === 'length' ? cue.length ?? null : cue[k] ?? (k === 'cast_id' ? null : ''))) changes[k] = v;
    return { body: null, changes };
  }

  // Save what is in the form (a new cue, or the changes to this one). Resolves with the cue, or null when it was not saved.
  async function save() {
    const got = collect();
    if (!got) return null;
    try {
      if (!cue) {
        const made = await ctx.api.post(`/api/shots/${shot.id}/audio`, got.body);
        await ctx.refresh('audio');
        cue = find(made.id) || made;
        cueId = cue.id;
      } else if (Object.keys(got.changes).length) {
        await ctx.api.patch(`/api/shots/${shot.id}/audio/${cue.id}`, got.changes);
        await ctx.refresh('audio');
        cue = find(cue.id) || cue;
      }
      return cue;
    } catch (e) { ctx.toast(`Not saved: ${plain(e.message)}`, 'error', 7000); return null; }
  }
  async function run(btn, fn) {
    btn.disabled = true;
    try { return await fn(); } finally { btn.disabled = false; touch(); }
  }

  // ---- ask the director --------------------------------------------------------------------------------------------------------------
  function request() {
    const at = `at frame ${Math.round(Number(F.start) || 0)} of “${shot.name}”`, text = F.text.trim();
    const who = (shot.cast || []).find((c) => c.id === F.cast_id)?.name;
    const len = F.kind !== 'dialog' && Number(F.length) > 0 ? ` about ${Number(F.length)} seconds long` : '';
    const end = (t) => `${t.replace(/[.!?…\s]+$/, '')}.`;   // one full stop, whether or not the words had one
    const more = F.direction.trim() ? ` ${F.kind === 'dialog' ? 'Delivery' : 'More detail'}: ${end(F.direction.trim())}` : '';
    if (F.kind === 'dialog') return text ? `Add a line of dialogue ${at}${who ? ` for ${who}` : ''}: “${text}”${more} Make sure ${who || 'the speaker'} has a voice, then make a take for me to listen to.`
      : `Write the dialogue for “${shot.name}” from its action and the characters in it${who ? `, starting with ${who}` : ''}. Give any character without a voice a voice that fits, add the lines on the timeline, and make takes for me to listen to.`;
    if (F.kind === 'sfx') return text ? `Add a sound effect ${at}${len}: ${end(text)}${more} Then make a take for me to listen to.`
      : `Add the sound effects “${shot.name}” needs: anything on screen that makes a noise, each at the frame it happens. Make takes for me to listen to.`;
    if (F.kind === 'music') return text ? `Add music ${at}${len}: ${end(text)}${more} Then make a take for me to listen to.`
      : `Add a bed of music under “${shot.name}” that fits its mood. Tell me what you chose and make a take for me to listen to.`;
    return text ? `Add an ambience ${at}${len}: ${end(text)}${more} Loop it, set it well under the voices, and make a take for me to listen to.`
      : `Add an ambience (the sound of the place) under “${shot.name}”, looped for its whole length and set well under the voices. Make a take for me to listen to.`;
  }
  async function askDirector() {
    if (cue) {   // a change to a sound that exists: the person finishes the sentence in the director's own box
      if (!fillDirector(`About the ${KIND[cue.kind].title.toLowerCase()} “${cue.label}” at frame ${cue.start} of “${shot.name}”: `)) { ctx.toast('The director is not available just now.', 'warn', 6000); return; }
      ctx.toast('Finish the sentence in the Director tab and press Enter.', 'ok', 5000);
      dlg.close();
      ctx.showTab('right', 'director');
      return;
    }
    const sent = await sendToDirector(request());
    if (!sent) { ctx.toast('The director could not be reached just now. The form is still here.', 'warn', 6000); return; }
    ctx.toast('The director has your request. It will say what it did in the Director tab.', 'ok', 5000);
    dlg.close();
    ctx.showTab('right', 'director');
  }

  // ---- takes ---------------------------------------------------------------------------------------------------------------------------
  const takesBox = el('section', { class: 'snd-takes' });
  const open = new Set();   // takes whose A/B player is showing
  const redo = new Map();   // take id -> text typed for a redo
  let players = [];
  async function afterTake(msg) {
    await Promise.all([ctx.refresh('audio'), ctx.refresh('jobs'), ctx.refresh('overview')]);
    if (msg) ctx.toast(msg, 'ok', 4500);
  }
  async function takeCall(job, what, body = {}, ok = '') {
    try { await ctx.api.post(`/api/jobs/${job}/${what}`, body); await afterTake(ok); } catch (e) { ctx.toast(plain(e.message), 'error', 7000); await afterTake(); }
  }
  async function useTake(info) {
    try { await ctx.api.post(`/api/shots/${shot.id}/audio/${cue.id}/use`, { job_id: info.job_id }); await afterTake('That take is now the one that plays.'); } catch (e) { ctx.toast(plain(e.message), 'error', 7000); }
  }
  function takeRow(info, n) {
    const using = cue.take && cue.take.job === info.job_id;
    const status = using ? 'In use' : TAKE_WORD[info.status] || info.status;
    const head = el('div', { class: 'snd-take-h' },
      info.blob ? playButton({ blob: info.blob, ext: info.ext, id: `take:${info.job_id}` }, { label: `Play take ${n}` }) : el('span', { class: 'snd-play ph', 'aria-hidden': 'true' }),
      el('b', {}, `Take ${n}`), info.seconds ? el('span', { class: 'p-hint' }, `${info.seconds.toFixed(1)} s`) : null,
      el('span', { class: `snd-pill st-${using ? 'approved' : info.status}`, title: TAKE_HINT[info.status] || '' }, status),
      info.note ? el('span', { class: 'p-hint snd-note', title: 'What was asked for' }, `asked: “${info.note}”`) : null);
    const acts = [];
    if (info.status === 'review') acts.push(el('button', { type: 'button', class: 'sm primary', title: 'Use this take: it plays and goes into exports', onclick: () => takeCall(info.job_id, 'approve', {}, 'Approved. This is the take that plays now.') }, 'Approve'),
      el('button', { type: 'button', class: 'sm', onclick: () => takeCall(info.job_id, 'reject', {}, 'Rejected.') }, 'Reject'));
    if (info.status === 'approved' && !using) acts.push(el('button', { type: 'button', class: 'sm', title: 'Bring this earlier take back', onclick: () => useTake(info) }, 'Use this one'));
    if (['review', 'approved'].includes(info.status) && info.blob) acts.push(el('button', { type: 'button', class: 'sm ghost', onclick: () => { if (redo.has(info.job_id)) redo.delete(info.job_id); else redo.set(info.job_id, ''); drawTakes(); } }, 'Redo with a note…'));
    if (cue.take && info.blob && !using && ['review', 'approved'].includes(info.status)) acts.push(el('button', { type: 'button', class: `sm ghost${open.has(info.job_id) ? ' on' : ''}`, title: 'Hear this one and the one in use, and switch between them while they play',
      onclick: () => { if (open.has(info.job_id)) open.delete(info.job_id); else open.add(info.job_id); drawTakes(); } }, 'A/B with the one in use'));
    if (['waiting', 'queued', 'running'].includes(info.status)) acts.push(el('button', { type: 'button', class: 'sm ghost danger', onclick: () => takeCall(info.job_id, 'cancel', {}, 'Cancelled.') }, 'Cancel'));
    if (info.status === 'failed') acts.push(el('button', { type: 'button', class: 'sm', onclick: () => takeCall(info.job_id, 'retry', {}, 'Trying again.') }, 'Try again'));
    const kids = [head, info.blob ? waveCanvas({ blob: info.blob, ext: info.ext }, { height: 30 }).node : null, acts.length ? el('div', { class: 'p-btns snd-take-a' }, acts) : null];
    if (info.status === 'failed' && info.error) kids.push(el('div', { class: 'ws-warn' }, plain(info.error)));
    if (redo.has(info.job_id)) {
      const note = el('input', { type: 'text', value: redo.get(info.job_id), placeholder: cue.kind === 'dialog' ? 'what should change? e.g. calmer, slower, more worried' : 'what should be different? e.g. less echo, shorter', 'aria-label': 'What should change',
        oninput: (e) => redo.set(info.job_id, e.target.value) });
      kids.push(el('div', { class: 'snd-redo' }, note, el('button', { type: 'button', class: 'sm primary', onclick: () => {
        if (!note.value.trim()) { ctx.toast('Say what should change so the next take is better.', 'warn'); note.focus(); return; }
        redo.delete(info.job_id);
        if (info.status === 'review') takeCall(info.job_id, 'reject', { note: note.value.trim(), regenerate: true }, 'Rejected, and a new take is on the way.');
        else takeCall(info.job_id, 'redraw', { note: note.value.trim() }, 'A new take is on the way.');
      } }, info.status === 'review' ? 'Reject and make a new take' : 'Make a new take with this note')));
    }
    if (open.has(info.job_id) && cue.take) {
      const ab = abPlayer({ a: { blob: cue.take.blob, ext: cue.take.ext, label: 'In use' }, b: { blob: info.blob, ext: info.ext, label: `Take ${n}` } });
      players.push(ab);
      kids.push(ab.node);
    }
    return el('div', { class: `snd-take st-${info.status}${using ? ' using' : ''}` }, kids);
  }
  let takesSig = '';
  function drawTakes() {
    if (!cue) { takesBox.replaceChildren(); return; }
    cue = find(cue.id) || cue;
    // Events arrive all the time while takes are made: draw again only when a take, the one in use or the choices here changed, so a take
    // being listened to is not cut off.
    const sig = JSON.stringify([(cue.takes_info || []).map((t) => [t.job_id, t.status, t.blob, t.error, t.note]), cue.take?.job, cue.stale, cue.voice?.voice_id, [...open], [...redo.keys()], settings().audio_enabled]);
    if (sig === takesSig && takesBox.firstChild) return;
    takesSig = sig;
    players.forEach((p) => p.destroy());
    players = [];
    const infos = cue.takes_info || [], st = cueState(cue);
    const count = el('select', { 'aria-label': 'How many takes' }, [1, 2, 3, 4].map((n) => el('option', { value: n }, n === 1 ? 'one take' : `${n} takes`)));
    const note = el('input', { type: 'text', placeholder: cue.kind === 'dialog' ? 'optional: how should it sound? e.g. calmer' : 'optional: what should be different?', 'aria-label': 'Optional note for the take' });
    const make = el('button', { type: 'button', class: 'primary', title: 'Ask ElevenLabs for a recording to listen to', onclick: () => run(make, async () => {
      const saved = await save();
      if (saved) { await act.makeTake(saved, +count.value, note.value.trim()); note.value = ''; }
    }) }, 'Make a take');
    const noVoice = cue.kind === 'dialog' && !cue.voice;
    make.disabled = noVoice || settings().audio_enabled === false;
    make.title = noVoice ? `${cue.speaker || 'The speaker'} has no voice yet` : settings().audio_enabled === false ? 'Sound is switched off in Settings' : make.title;
    takesBox.replaceChildren(
      el('div', { class: 'snd-takes-h' }, el('h3', {}, 'Takes'), el('span', { class: `snd-pill st-${st.state === 'approved' ? 'approved' : st.state === 'stale' ? 'stale' : st.state === 'review' ? 'review' : st.state === 'queued' ? 'queued' : 'none'}` }, STATE_NAME[st.state])),
      ...(st.state === 'stale' || st.problem ? [el('div', { class: 'ws-warn' }, statusWords(cue, fps).join(' '))] : []),
      el('p', { class: 'p-hint' }, 'A take is one recording of this sound. Make a few and keep the best: a take does nothing until you approve it, then it is what plays and what exports mix.'),
      el('div', { class: 'snd-make' }, make, count, note),
      infos.length ? el('div', { class: 'snd-take-list' }, [...infos].map((t, i) => [t, i + 1]).reverse().map(([t, n]) => takeRow(t, n)))
        : el('div', { class: 'p-hint' }, 'No takes yet. Make one to hear this sound.'));
  }

  // ---- the buttons ---------------------------------------------------------------------------------------------------------------------------
  const askBtn = el('button', { type: 'button', class: 'ghost', title: 'Say it in words and let the director write it, record it and put it on the timeline', onclick: () => askDirector() }, 'Ask the director');
  const delBtn = cue ? el('button', { type: 'button', class: 'ghost danger', onclick: async () => { if (await act.remove(cue)) dlg.close(); } }, 'Delete') : null;
  const cancelBtn = el('button', { type: 'button', class: 'ghost', onclick: () => dlg.close() }, 'Cancel');
  const saveBtn = el('button', { type: 'button', onclick: () => run(saveBtn, async () => { if (await save()) { ctx.toast(cue && original !== JSON.stringify(F) ? 'Saved.' : 'Saved.', 'ok', 2500); dlg.close(); } }) }, cue ? 'Save' : 'Add');
  const takeBtn = el('button', { type: 'button', class: 'primary', onclick: () => run(takeBtn, async () => { const saved = await save(); if (saved) { dlg.close(); await act.makeTake(saved, 1, ''); } }) }, cue ? 'Save and make a take' : 'Add and make a take');
  const bar = el('div', { class: 'modal-actions snd-actions' }, askBtn, delBtn, el('span', { class: 'spacer' }), cancelBtn, saveBtn, takeBtn);
  dlg.box.append(el('h2', {}, cue ? `Edit: ${cue.label}` : 'Add a sound'), hint, kindBar, formBox, costLine, takesBox, bar);
  dlg.box.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); takeBtn.click(); } });

  // The takes and the voices change while the editor is open: redraw the takes, keep what is typed.
  dlg.closers.push(ctx.on('audio', () => {
    if (cue && !find(cue.id)) { ctx.toast('This sound was removed.', 'warn'); dlg.close(); return; }
    drawTakes(); drawVoiceNote(); touch();
  }));
  drawForm();
  drawTakes();
  (refs.text || dlg.box).focus();
}
