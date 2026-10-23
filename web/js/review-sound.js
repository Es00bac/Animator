// A take waiting in the Review tab: something to listen to rather than look at. It shows the waveform, plays, compares with the take
// that is in use now (A/B, switching while both play from the same place), says exactly what ElevenLabs was asked, and approves or
// rejects like a drawing (a note on a rejection becomes the delivery or the correction of the next take).
// review.js builds the card around this; `H` holds what it shares: {s (this card's state), pol, approve, reject, redraw, goto, pill}.
import { el, timeAgo } from './ui.js';
import { KIND_NAME } from './sound-math.js';
import { abPlayer, audioViewOf, playButton, waveCanvas } from './sound.js';

// "What was sent to ElevenLabs": the exact words, the voice and the settings.
function sentToSound(job) {
  const d = el('details', { class: 'p-sent' }, el('summary', {}, 'What was sent to ElevenLabs'));
  d.addEventListener('toggle', () => {
    if (!d.open || d.dataset.built) return;
    d.dataset.built = '1';
    const fz = job.frozen, req = job.request || {};
    if (!fz) { d.append(el('p', { class: 'p-hint' }, 'Not decided yet: the studio writes the exact request when the take is about to be recorded.')); return; }
    const bits = [fz.api === 'speech' ? `a line spoken by ${fz.voice?.name || 'a voice'}` : fz.api === 'music' ? `music${fz.instrumental ? ', instrumental' : ''}, ${(fz.length_ms / 1000).toFixed(0)} s` : `a sound effect${fz.seconds ? `, ${fz.seconds.toFixed(1)} s` : ''}${fz.loop ? ', looping' : ''}`,
      fz.model ? `model ${fz.model}` : 'ElevenLabs’ current model', `about ${(job.cost?.chars ?? fz.chars ?? 0).toLocaleString()} characters of credit`];
    const box = el('div', { class: 'p-sent-body' }, el('p', { class: 'p-hint' }, bits.join(' · ')));
    if (req.note) box.append(el('p', {}, el('b', {}, 'Correction from the last attempt: '), req.note));
    box.append(el('h5', {}, fz.api === 'speech' ? 'The words, with the delivery tags in front (exactly as sent)' : 'The description (exactly as sent)'), el('pre', { class: 'p-prompt' }, fz.text || ''));
    if (fz.voice_settings) box.append(el('p', { class: 'p-hint' }, `Voice settings: ${Object.entries(fz.voice_settings).map(([k, v]) => `${k.replace(/_/g, ' ')} ${v}`).join(', ')}`));
    d.append(box);
  });
  return d;
}

export function audioCard(ctx, job, H) {
  const s = H.s, res = job.result?.audio || {}, fz = job.frozen || {};
  const spec = { blob: res.blob, ext: res.ext, id: `rv:${job.id}` };
  const kind = job.audio_kind || fz.kind || 'dialog';
  const wave = waveCanvas(spec, { height: 56 });
  const play = playButton(spec, { label: 'Play this take', size: 18, cls: 'big' });
  const compare = el('div', { class: 'rv-snd-ab' }, el('span', { class: 'p-hint' }, 'Looking for the take in use…'));
  let ab = null;
  const flip = el('button', { type: 'button', class: 'sm ghost snd-flip', title: 'Switch between this take and the one in use while they play (F)', hidden: true, onclick: (e) => { e.stopPropagation(); ab?.flip(); } }, 'Flip A/B (F)');
  // The take that plays now, if there is one: the other half of an A/B.
  audioViewOf(ctx, job.shot_id).then((view) => {
    const cue = view.cues.find((c) => c.id === job.cue_id);
    if (!cue) { compare.replaceChildren(el('span', { class: 'p-hint' }, 'This sound is not in the shot any more.')); return; }
    if (cue.take && cue.take.job !== job.id && cue.take.blob) {
      ab = abPlayer({ a: { blob: cue.take.blob, ext: cue.take.ext, label: 'In use' }, b: { blob: res.blob, ext: res.ext, label: 'This take' } });
      compare.replaceChildren(el('span', { class: 'p-hint' }, 'Compare with the take that plays now:'), ab.node);
      flip.hidden = false;
    } else compare.replaceChildren(el('span', { class: 'p-hint' }, cue.take ? 'This is the take in use.' : 'Nothing is approved for this sound yet, so this would be the first.'));
  }).catch(() => compare.replaceChildren(el('span', { class: 'p-hint' }, 'The shot’s sound could not be loaded.')));

  const note = el('textarea', { rows: 2, 'data-fk': `note-${job.id}`, oninput: (e) => { s.note = e.target.value; },
    placeholder: kind === 'dialog' ? 'What should change? e.g. calmer, slower, more worried (needed for Reject & redo; becomes the delivery)' : 'What should change? e.g. less echo, shorter, no drums (needed for Reject & redo)' }, s.note);
  const btn = (label, cls, fn, title) => el('button', { class: cls, title, onclick: async (e) => { const b = e.currentTarget; b.disabled = true; try { await fn(job); } finally { b.disabled = false; } } }, label);
  const pol = H.pol;
  return el('article', { class: `rv-card rv-snd${job.id === H.cur ? ' is-current' : ''}`, 'data-id': job.id, onclick: () => H.setCurrent(job.id, false) },
    el('header', {},
      el('div', { class: 'rv-title' }, el('b', {}, job.title || 'A take'), el('span', { class: 'p-pill', title: H.hint }, H.label)),
      el('div', { class: 'p-hint' }, `${KIND_NAME[kind] || 'Sound'} · asked by ${job.requested_by || 'someone'} · recorded by ${job.worker || 'ElevenLabs'} · attempt ${job.attempt || 1} · ready `,
        el('span', { class: 'rv-ago', dataset: { ts: H.since } }, timeAgo(H.since)), ' · ', el('span', { class: pol === 'human' ? 'rv-you' : '' }, H.policyText))),
    el('div', { class: 'rv-snd-main' }, play, el('div', { class: 'rv-snd-wave' }, wave.node,
      el('div', { class: 'p-hint' }, `${res.seconds ? `${res.seconds.toFixed(1)} s` : ''}${fz.voice?.name ? ` · voice: ${fz.voice.name}` : ''}`))),
    compare,
    note,
    el('div', { class: 'p-btns' },
      btn('Approve (A)', 'primary', H.approve, 'Use this take: it plays with the shot and goes into exports'), btn('Reject (R)', 'danger', H.reject, 'Throw this take away'),
      btn('Reject & redo', '', H.redraw, 'Reject it and ask for a new take using your note'), flip,
      job.shot_id ? el('button', { class: 'ghost sm', onclick: (e) => { e.stopPropagation(); H.goto(job); } }, 'Show in shot') : null),
    sentToSound(job));
}
