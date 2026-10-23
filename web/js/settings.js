// Studio settings dialog: how pictures are drawn (Codex), which agent directs, who approves, and the canvas size.
import { api } from './api.js';
import { el } from './ui.js';
import { CLASS_HINT, CLASS_LABEL, POLICY, ask } from './review.js';

const EFFORTS = [['low', 'Low: fastest'], ['medium', 'Medium'], ['high', 'High'], ['max', 'Max: slowest, most careful']];
const SIZES = [['1536x1024', 'Wide, 1536×1024 (3:2, the default for shots)'], ['1024x1024', 'Square, 1024×1024'], ['1024x1536', 'Tall, 1024×1536']];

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
  const size = select(SIZES, (s.gen_size || [1536, 1024]).join('x'));
  const previs = el('input', { type: 'checkbox', checked: s.require_previs !== false });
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
    el('h3', {}, 'Before anything is drawn'),
    el('label', { class: 'field check' }, previs, el('span', {}, 'Ask me to approve the 3D animatic (the previs) first'),
      el('small', {}, 'On: nothing is drawn for a shot until you have watched its animatic (the mannequins acting on the set, seen through the camera) and pressed Approve. The poses, set, cameras, lights and length are approved together; if any of them changes afterwards, you are asked again. Drawings already queued or being drawn carry on; library sheets and sound are never held. Off: drawings start as soon as they are ready.')),
    el('h3', {}, 'Who approves what'),
    ...Object.keys(CLASS_LABEL).map((k) => field(CLASS_LABEL[k], policy[k], CLASS_HINT[k])),
    el('details', { class: 'set-adv' }, el('summary', {}, 'Advanced: program names'),
      field('Codex command', cmds.codex_command, 'The program that starts Codex.'), field('Claude command', cmds.claude_command, 'The program that starts Claude Code.')));

  const read = () => {
    const w = parseInt(workers.value, 10), d = parseInt(maxd.value, 10);
    if (!(w >= 1 && w <= 4)) { ctx.toast('Pictures at once: choose 1 to 4', 'warn'); return undefined; }
    if (!(d >= 1 && d <= 5)) { ctx.toast('Conversations at once: choose 1 to 5', 'warn'); return undefined; }
    const next = { codex_model: model.value.trim(), codex_effort: effort.value, image_workers: w, director_backend: backend.value, director_model: dmodel.value.trim(),
      max_directors: d, require_previs: previs.checked, review_policy: Object.fromEntries(Object.keys(policy).map((k) => [k, policy[k].value])), gen_size: size.value.split('x').map(Number),
      codex_command: cmds.codex_command.value.trim() || s.codex_command, claude_command: cmds.claude_command.value.trim() || s.claude_command };
    return Object.fromEntries(Object.entries(next).filter(([k, v]) => JSON.stringify(v) !== JSON.stringify(s[k])));
  };

  for (;;) {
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
