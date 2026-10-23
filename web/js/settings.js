// Studio settings dialog: how pictures are drawn (Codex), which agent directs, how sound is made (ElevenLabs), who approves, and the canvas size.
import { api } from './api.js';
import { el } from './ui.js';
import { CLASS_HINT, CLASS_LABEL, POLICY, ask } from './review.js';

const EFFORTS = [['low', 'Low: fastest'], ['medium', 'Medium'], ['high', 'High'], ['max', 'Max: slowest, most careful']];
const SIZES = [['1536x1024', 'Wide, 1536×1024 (3:2, the default for shots)'], ['1024x1024', 'Square, 1024×1024'], ['1024x1536', 'Tall, 1024×1536']];

const LOOKS = [['auto', 'Automatic: lit when the shot has a look or lights'], ['lit', 'Always lit'], ['plain', 'Always plain (the grey guide)']];
const TTS_MODELS = [['eleven_v3', 'Eleven v3: the most expressive, understands delivery tags like [whispers]'], ['eleven_multilingual_v2', 'Multilingual v2: steady, many languages'],
  ['eleven_flash_v2_5', 'Flash v2.5: fast and cheap (half the cost)'], ['eleven_turbo_v2_5', 'Turbo v2.5: quick, a little cheaper']];
const fmt = (n) => Number(n || 0).toLocaleString();
const field = (label, input, help) => el('label', { class: 'field' }, el('span', {}, label), input, help ? el('small', {}, help) : null);
const select = (options, value) => el('select', {}, options.map(([v, l]) => el('option', { value: v, selected: String(v) === String(value) }, l)));

export async function open(ctx) {
  let s;
  try { s = await api.get('/api/settings'); } catch (e) { ctx.toast(e.message, 'error'); return; }
  const models = el('datalist', { id: 'set-models' });
  const modelNote = el('small', {}, 'Which Codex model draws the pictures. Leave empty to use whatever your own Codex setup picks.');
  const model = el('input', { value: s.codex_model || '', list: 'set-models', placeholder: 'e.g. gpt-6.1-sol' });
  const fillModels = (list) => models.replaceChildren(...list.map((m) => el('option', { value: m })));
  if (ctx.state.codex?.models?.length) fillModels(ctx.state.codex.models);
  else {
    modelNote.textContent = 'Asking Codex which models your plan offers…';
    api.get('/api/codex').then((c) => {
      ctx.state.codex = c;
      if (c.models?.length) { fillModels(c.models); modelNote.textContent = `${c.models.length} models available on your plan. You can also type a name.`; }
      else modelNote.textContent = c.error ? `Could not reach Codex (${c.error}). You can still type a model name.` : 'Codex did not list any models. You can still type a name.';
    }).catch((e) => { modelNote.textContent = `Could not reach Codex (${e.message}). You can still type a model name.`; });
  }
  const effort = select([...(EFFORTS.some(([v]) => v === s.codex_effort) ? [] : [[s.codex_effort || '', s.codex_effort || 'Codex default']]), ...EFFORTS], s.codex_effort);
  const workers = el('input', { type: 'number', min: 1, max: 4, step: 1, value: s.image_workers });
  const backend = select([['claude', 'Claude Code'], ['codex', 'Codex']], s.director_backend);
  const dmodel = el('input', { value: s.director_model || '', placeholder: 'empty = the agent’s own default' });
  const maxd = el('input', { type: 'number', min: 1, max: 5, step: 1, value: s.max_directors });
  const policy = Object.fromEntries(Object.keys(CLASS_LABEL).map((k) => [k, select(Object.entries(POLICY), s.review_policy?.[k] || 'human')]));
  const sound = {
    on: el('input', { type: 'checkbox', checked: s.audio_enabled !== false, 'aria-label': 'Make sound with ElevenLabs' }),
    workers: el('input', { type: 'number', min: 0, max: 8, step: 1, value: s.audio_workers ?? 2 }),
    month: el('input', { type: 'number', min: 0, step: 1000, value: s.elevenlabs_month_chars || 0 }),
    model: select([...(TTS_MODELS.some(([v]) => v === s.tts_model) ? [] : [[s.tts_model || '', s.tts_model || 'ElevenLabs’ default']]), ...TTS_MODELS], s.tts_model || 'eleven_v3'),
  };
  // What has been spent: this studio's own count at once, the ElevenLabs account's (a live question, so it can take a moment) when it answers.
  const spent = el('div', { class: 'set-usage p-hint' }, 'Counting…');
  const fillUsage = (q) => {
    const u = q.usage || {}, bits = [];
    bits.push(el('div', {}, el('b', {}, 'This studio, this month: '), `${fmt(u.chars)} ${u.cap ? `of ${fmt(u.cap)} ` : ''}characters over ${fmt(u.takes)} take${u.takes === 1 ? '' : 's'}${u.designs ? ` and ${fmt(u.designs)} voice design${u.designs === 1 ? '' : 's'}` : ''}${u.cap ? '' : ' (no limit set)'}`));
    if (u.cap) bits.push(el('div', { class: 'set-bar', role: 'progressbar', 'aria-valuenow': Math.min(100, Math.round((u.chars / u.cap) * 100)), 'aria-valuemin': 0, 'aria-valuemax': 100 }, el('i', { style: { width: `${Math.min(100, (u.chars / u.cap) * 100)}%` } })));
    const e = q.elevenlabs;
    if (!e) bits.push(el('div', {}, 'Asking ElevenLabs about your account…'));
    else if (e.error) bits.push(el('div', { class: 'ws-warn' }, `Could not ask ElevenLabs about your account: ${String(e.error).replace(/\s+/g, ' ').slice(0, 220)}`));
    else bits.push(el('div', {}, el('b', {}, 'Your ElevenLabs account: '), `${fmt(e.used)} of ${fmt(e.limit)} characters used${e.resets ? `, resets ${new Date(e.resets * 1000).toLocaleDateString(undefined, { month: 'long', day: 'numeric' })}` : ''}`
      + `${e.voice_limit ? ` · ${fmt(e.voice_slots_used)} of ${fmt(e.voice_limit)} voice slots in use` : ''}${e.tier ? ` · ${e.tier} plan` : ''}`));
    spent.replaceChildren(...bits);
  };
  api.get('/api/audio/quota?live=0').then((q) => { fillUsage(q); return s.audio_enabled === false ? null : api.get('/api/audio/quota'); }).then((q) => q && fillUsage(q)).catch((e) => { if (!spent.children.length) spent.textContent = `Usage could not be read: ${e.message}`; });
  const size = select(SIZES, (s.gen_size || [1536, 1024]).join('x'));
  const credName = el('input', { value: s.credits_name || '', placeholder: 'e.g. Jarrod C', maxlength: 120 });
  const credRoles = el('input', { value: (s.credits_roles || []).join(', '), placeholder: 'e.g. Director, Writer, Animator' });
  const previs = el('input', { type: 'checkbox', checked: s.require_previs !== false });
  const look = select(LOOKS, s.animatic_look || 'auto');
  const cmds = { codex_command: el('input', { value: s.codex_command || '' }), claude_command: el('input', { value: s.claude_command || '' }) };

  const body = el('div', { class: 'form set-form' },
    el('h3', {}, 'Drawing (Codex)'),
    el('label', { class: 'field' }, el('span', {}, 'Model'), model, models, modelNote),
    field('Effort', effort, 'How hard the model works on each picture. Higher is slower and usually more accurate.'),
    field('Pictures drawn at once', workers, 'Each one is a separate Codex image request on your ChatGPT plan, running side by side.'),
    field('Canvas size', size, 'The size of every generated picture. Match it to your shots; wide suits most film frames.'),
    el('h3', {}, 'Director (the agent you talk to)'),
    field('Agent', backend, 'Claude Code or Codex can operate the studio for you.'),
    field('Model', dmodel, 'Optional. Leave empty for the agent’s default.'),
    field('Conversations at once', maxd, 'More than one director can work on separate things at once; each turn uses your Claude or Codex plan.'),
    el('h3', {}, 'Sound (ElevenLabs)'),
    el('label', { class: 'snd-check' }, sound.on, el('span', {}, 'Make sound with ElevenLabs'),
      el('small', {}, 'Voices, dialogue, effects, music and ambience. Switch it off and nothing is sent to ElevenLabs and nothing is spent. The sounds already written stay on the timeline.')),
    field('Recordings at once', sound.workers, 'How many sounds are asked of ElevenLabs side by side, 0 to 8. An ElevenLabs plan only lets a few run together, so 2 or 3 is plenty. 0 holds every take.'),
    field('Monthly allowance (characters)', sound.month, 'The most ElevenLabs credit this studio may spend on sound in a month; 0 means no limit. A spoken line costs one character per letter, an effect about 20 a second and music about 40 a second. A take that would go over is refused with a message.'),
    field('Voice model', sound.model, 'The ElevenLabs model that speaks dialogue. A character’s voice can name its own. Delivery tags such as [whispers] work only with Eleven v3.'),
    spent,
    el('h3', {}, 'Before anything is drawn'),
    el('label', { class: 'field check' }, previs, el('span', {}, 'Ask me to approve the 3D animatic (the previs) first'),
      el('small', {}, 'On: nothing is drawn for a shot until you have watched its animatic (the mannequins acting on the set, seen through the camera) and pressed Approve. The poses, set, cameras, lights and length are approved together; if any of them changes afterwards, you are asked again. Drawings already queued or being drawn carry on; library sheets and sound are never held. Off: drawings start as soon as they are ready.')),
    el('h3', {}, 'The 3D animatic'),
    field('How it is drawn', look, 'Lit draws the layout and the mannequin stand-ins in color and light, as the shot’s look, lights, block colors and the characters’ palettes say: in the Composite, in exports and in the picture the director looks at. Plain draws the grey guide. Automatic lights the shots that have a look or lights. The Lit and Plain buttons above the Composite and the Rig & staging view override this for you, in this browser.'),
    el('h3', {}, 'Who approves what'),
    ...Object.keys(CLASS_LABEL).map((k) => field(CLASS_LABEL[k], policy[k], CLASS_HINT[k])),
    el('h3', {}, 'Credits'),
    field('Your name', credName, 'How you are credited in the end credits. Only you can change it; the director never does.'),
    field('Your roles', credRoles, 'Words like Director, Writer, Animator, separated by commas. They head your name in the credits.'),
    el('details', { class: 'set-adv' }, el('summary', {}, 'Advanced: program names'),
      field('Codex command', cmds.codex_command, 'The program that starts Codex.'), field('Claude command', cmds.claude_command, 'The program that starts Claude Code.')));

  const read = () => {
    const w = parseInt(workers.value, 10), d = parseInt(maxd.value, 10);
    if (!(w >= 1 && w <= 4)) { ctx.toast('Pictures at once: choose 1 to 4', 'warn'); return undefined; }
    if (!(d >= 1 && d <= 5)) { ctx.toast('Conversations at once: choose 1 to 5', 'warn'); return undefined; }
    const aw = parseInt(sound.workers.value, 10), am = parseInt(sound.month.value || '0', 10);
    if (!(aw >= 0 && aw <= 8)) { ctx.toast('Recordings at once: choose 0 to 8', 'warn'); return undefined; }
    if (!(am >= 0)) { ctx.toast('Monthly allowance: a number of characters, or 0 for no limit', 'warn'); return undefined; }
    const next = { codex_model: model.value.trim(), codex_effort: effort.value, image_workers: w, director_backend: backend.value, director_model: dmodel.value.trim(),
      max_directors: d, require_previs: previs.checked, animatic_look: look.value, review_policy: Object.fromEntries(Object.keys(policy).map((k) => [k, policy[k].value])), gen_size: size.value.split('x').map(Number),
      audio_enabled: sound.on.checked, audio_workers: aw, elevenlabs_month_chars: am, tts_model: sound.model.value,
      codex_command: cmds.codex_command.value.trim() || s.codex_command, claude_command: cmds.claude_command.value.trim() || s.claude_command,
      credits_name: credName.value.trim(), credits_roles: credRoles.value.split(',').map((r) => r.trim()).filter(Boolean) };
    return Object.fromEntries(Object.entries(next).filter(([k, v]) => JSON.stringify(v) !== JSON.stringify(s[k])));
  };

  for (;;) {
    if (location.hash.includes('settings=sound')) setTimeout(() => body.querySelector('.set-usage')?.scrollIntoView({ block: 'center' }), 300);   // dev hook for screenshots
    const changes = await ask(ctx, 'Studio settings', body, read, 'Save settings', true);
    if (!changes) return;
    if (!Object.keys(changes).length) { ctx.toast('Nothing was changed'); return; }
    try {
      await api.patch('/api/settings', changes);
      ctx.toast('Settings saved', 'ok');
      await ctx.refresh('overview');
      return;
    } catch (e) { ctx.toast(e.message, 'error'); }
  }
}
