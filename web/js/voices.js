// The Voice tab of a character (design workspace): what the character sounds like when a line of dialogue is recorded.
//   the voice they have now, with a sample to play (or the voice they borrow from the character they are made from)
//   a search of ElevenLabs' public Voice Library (voice-library.js): voices made by real voice actors, with filters and a preview each
//   a search through the voices of the ElevenLabs account, each with a preview, and "Use for <name>"
//   a voice designed from a description: ElevenLabs makes three previews, they are auditioned here and one is kept
// Everything is explained where it is used: the person is not a sound engineer. A voice is kept on the character
// (POST /api/assets/{id}/voice) and every shot that casts them uses it.
import { api } from './api.js';
import { el } from './ui.js';
import { playButton } from './sound.js';
import { plain } from './sound-actions.js';
import { voiceOfAsset } from './sound-math.js';
import { mountVoiceLibrary } from './voice-library.js';

const CATEGORIES = [['', 'Any kind'], ['premade', 'Ready-made voices'], ['generated', 'Voices designed for you'], ['cloned', 'Cloned voices'], ['professional', 'Professional voices']];
const CACHE = new Map();   // 'search|category' -> {at, voices, more}: the account's voices change rarely, and each look is a trip over ssh
const FRESH = 5 * 60 * 1000;
const field = (label, input, help) => el('label', { class: 'field' }, el('span', {}, label), input, help ? el('small', {}, help) : null);
const chips = (labels) => Object.values(labels || {}).filter((v) => typeof v === 'string' && v).slice(0, 5).map((v) => el('span', { class: 'p-pill' }, v.replace(/_/g, ' ')));

// hooks: { ask(text) } sends a request to the workspace's director conversation.
export function mountVoice(host, ctx, hooks = {}) {
  const P = { asset: null, shown: false, sig: '', search: '', category: '', list: [], more: null, loading: false, error: '', key: '', designs: [], design: null, designing: false, quota: null };
  const root = el('div', { class: 'ws-voice' });
  host.replaceChildren(root);
  const settings = () => ctx.state.overview?.settings || {};
  const soundOff = () => settings().audio_enabled === false;

  const voiceOf = (asset) => voiceOfAsset(asset, ctx.state.assets);   // its own voice, else the one of the character it is made from
  // A sample of the character's voice: the preview it was designed from, else the voice's own preview.
  function sampleOf(voice) {
    for (const d of P.designs) for (const [i, id] of Object.entries(d.saved || {})) if (id === voice.voice_id && d.previews[+i]) return { blob: d.previews[+i].blob, ext: d.previews[+i].ext, id: `voice-sample:${voice.voice_id}` };
    return voice.preview_url ? { url: voice.preview_url, id: `voice-sample:${voice.voice_id}` } : null;
  }
  async function done(msg) { await ctx.refresh('assets'); if (msg) ctx.toast(msg, 'ok', 5000); }

  // ---- the voice they have ----------------------------------------------------------------------------------------------------------
  function currentCard() {
    const a = P.asset, got = voiceOf(a), own = !!a.voice;
    const kids = [el('p', { class: 'p-hint' }, `A voice is how ${a.name} sounds when a line of dialogue is recorded. Give each speaking character one voice and keep it for the whole film, so they always sound like themselves. Every shot that casts ${a.name} uses it. A character in an outfit, or a variant, speaks with the voice of the character it is made from.`)];
    if (got) {
      const v = got.voice, sample = sampleOf(v);
      kids.push(el('div', { class: 'vc-now' },
        sample ? playButton(sample, { label: `Hear ${v.name}`, size: 16, cls: 'big' }) : el('span', { class: 'snd-play big ph' }),
        el('div', { class: 'vc-main' }, el('b', {}, v.name), v.description ? el('div', { class: 'vc-desc' }, v.description) : null,
          el('div', { class: 'p-hint' }, own ? (sample ? 'This is its sample. Press play to hear it.' : 'No sample of this voice is kept here. Make a take of one of their lines to hear it.') : `${a.name} has no voice of their own: they speak with ${got.from.name}’s voice.`)),
        own ? el('button', { class: 'sm ghost danger', title: `${a.name} will have no voice until you choose another`, onclick: removeVoice }, 'Remove this voice') : null));
    } else kids.push(el('div', { class: 'ws-warn' }, `${a.name} has no voice yet, so their lines cannot be recorded. Choose a voice from the Voice Library below, design one from the description, or ask the director.`));
    kids.push(el('div', { class: 'p-btns' }, el('button', { class: 'sm', title: 'Send this to the director conversation on the right: it will search the voices and tell you which ones fit',
      onclick: () => hooks.ask?.(`Pick a voice for ${a.name} that fits how they look and sound: search the Voice Library (or the account’s voices, or design one from their description) and give me one pick with the reason, so I can hear it. Keep it as their voice once I agree.`) }, 'Ask the director to cast a voice')));
    return el('section', { class: 'ws-card' }, el('header', {}, el('h3', {}, 'Voice'), el('span', { class: 'spacer' }),
      got ? el('span', { class: 'p-pill', title: 'The voice used for their dialogue' }, got.voice.name) : el('span', { class: 'p-pill' }, 'No voice yet')), el('div', { class: 'ws-card-body' }, kids));
  }
  async function removeVoice() {
    const ok = await ctx.modal('Remove this voice?', el('p', { style: { margin: 0, lineHeight: 1.5 } }, `${P.asset.name} will have no voice until you choose another. Lines already recorded stay as they are, but new takes of their dialogue cannot be made.`), [{ label: 'Keep it', value: false }, { label: 'Remove', primary: true, value: true }]);
    if (!ok) return;
    try { await api.del(`/api/assets/${P.asset.id}/voice`); await done(`${P.asset.name} has no voice now.`); } catch (e) { ctx.toast(plain(e.message), 'error', 6500); }
  }
  async function useVoice(v, btn) {
    btn.disabled = true;
    try { await api.post(`/api/assets/${P.asset.id}/voice`, { voice_id: v.voice_id }); await done(`“${v.name}” is now the voice of ${P.asset.name}.`); } catch (e) { ctx.toast(plain(e.message), 'error', 7000); } finally { btn.disabled = false; }
  }

  // ---- the account's voices ---------------------------------------------------------------------------------------------------------------
  const listBox = el('div', { class: 'vc-list' }), status = el('div', { class: 'p-hint vc-status' }), moreBtn = el('button', { class: 'sm', hidden: true, onclick: () => loadVoices(true) }, 'Show more voices');
  const searchIn = el('input', { type: 'search', placeholder: 'Search by name, accent, mood… e.g. warm, older man, british', 'aria-label': 'Search the voices' });
  const catSel = el('select', { 'aria-label': 'Kind of voice', onchange: () => { P.category = catSel.value; loadVoices(false); } }, CATEGORIES.map(([v, l]) => el('option', { value: v }, l)));
  let timer = 0;
  searchIn.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(() => { P.search = searchIn.value.trim(); loadVoices(false); }, 400); });
  const chooseCard = el('section', { class: 'ws-card' }, el('header', {}, el('h3', {}, 'Choose a voice from your ElevenLabs account')),
    el('div', { class: 'ws-card-body' }, el('p', { class: 'p-hint' }, 'These are the voices your ElevenLabs account can use: ready-made ones, and any you designed or cloned there. Press play to hear a preview, then use the one you like.'),
      el('div', { class: 'vc-search' }, searchIn, catSel), status, listBox, el('div', { class: 'p-btns' }, moreBtn)));

  async function loadVoices(append) {
    if (soundOff()) { status.replaceChildren('Sound is switched off. ', el('button', { class: 'p-link', onclick: () => document.getElementById('settings-open')?.click() }, 'Open Settings')); listBox.replaceChildren(); moreBtn.hidden = true; return; }
    const key = `${P.search}|${P.category}`, hit = CACHE.get(key);
    if (!append && hit && Date.now() - hit.at < FRESH) { P.list = hit.voices; P.more = hit.more; P.key = key; P.error = ''; P.loading = false; drawList(); return; }
    const token = append ? P.more : null, mine = P.key = key;
    P.loading = true; P.error = ''; drawList();
    try {
      const q = new URLSearchParams({ limit: '25' });
      if (P.search) q.set('search', P.search);
      if (P.category) q.set('category', P.category);
      if (token) q.set('page_token', token);
      const page = await api.get(`/api/voices?${q}`);
      if (P.key !== mine) return;   // another search was asked meanwhile
      P.list = append ? [...P.list, ...page.voices] : page.voices;
      P.more = page.has_more ? page.next_page_token : null;
      CACHE.set(key, { at: Date.now(), voices: P.list, more: P.more });
    } catch (e) { if (P.key === mine) P.error = plain(e.message); }
    P.loading = false;
    drawList();
  }
  function drawList() {
    const cur = voiceOf(P.asset)?.voice?.voice_id;
    status.replaceChildren(...(P.loading ? ['Asking ElevenLabs…'] : P.error ? [el('span', { class: 'vc-bad' }, `Could not get the voices: ${P.error} `), el('button', { class: 'p-link', onclick: () => { CACHE.clear(); loadVoices(false); } }, 'Try again')]
      : [P.list.length ? `${P.list.length} voice${P.list.length === 1 ? '' : 's'}${P.more ? ' so far' : ''}` : 'No voice matches. Try fewer or other words.']));
    listBox.replaceChildren(...P.list.map((v) => {
      const using = v.voice_id === cur, use = el('button', { class: 'sm primary', disabled: using, onclick: (e) => useVoice(v, e.currentTarget) }, using ? 'In use' : `Use for ${P.asset.name}`);
      return el('div', { class: `vc-row${using ? ' cur' : ''}` }, v.preview_url ? playButton({ url: v.preview_url, id: `voice:${v.voice_id}` }, { label: `Hear ${v.name}` }) : el('span', { class: 'snd-play ph' }),
        el('div', { class: 'vc-main' }, el('b', {}, v.name), v.description ? el('div', { class: 'vc-desc', title: v.description }, v.description) : null, el('div', { class: 'vc-labels' }, chips(v.labels), v.category ? el('span', { class: 'p-hint' }, v.category) : null)), use);
    }));
    moreBtn.hidden = !P.more || P.loading;
  }

  // ---- design a voice from the description -------------------------------------------------------------------------------------------------
  const descIn = el('textarea', { rows: 3, 'aria-label': 'Describe the voice', placeholder: 'e.g. a tired woman in her late thirties, low and dry, a faint northern accent, speaks slowly and rarely raises her voice' });
  const textIn = el('textarea', { rows: 2, 'aria-label': 'A sample line to be spoken', placeholder: 'Optional. At least 100 characters. Leave it empty and ElevenLabs writes a sample sentence.' });
  const nameIn = el('input', { type: 'text', 'aria-label': 'Name of the voice' });
  const designBtn = el('button', { class: 'primary', onclick: () => designVoice() }, 'Design three voices');
  const results = el('div', { class: 'vc-results' });
  const designCard = el('section', { class: 'ws-card' }, el('header', {}, el('h3', {}, 'Design a voice from a description')),
    el('div', { class: 'ws-card-body' },
      el('p', { class: 'p-hint' }, 'ElevenLabs invents a new voice from your words and makes three versions to listen to. Nothing is added to your ElevenLabs account until you keep one, and keeping one uses one of the account’s voice slots.'),
      field('Describe the voice', descIn, 'Age, gender, accent, tone, pace, manner: 20 to 1000 characters.'),
      el('div', { class: 'p-btns' }, el('button', { class: 'sm ghost', title: 'Start from how the character is described', onclick: () => { descIn.value = `A voice for ${P.asset.name}: ${(P.asset.description || '').replace(/\s+/g, ' ').slice(0, 700)}`; descIn.focus(); } }, 'Start from the character’s description')),
      field('A sample line (optional)', textIn, 'What the previews say. Leave it empty and ElevenLabs writes one.'),
      el('div', { class: 'p-btns' }, designBtn, el('span', { class: 'p-hint' }, 'Uses about 100 characters of credit. It takes a few seconds.')), results));

  async function designVoice() {
    const description = descIn.value.trim(), text = textIn.value.trim();
    if (description.length < 20) { ctx.toast('Describe the voice in at least 20 characters: age, gender, accent, tone, pace.', 'warn'); descIn.focus(); return; }
    if (text && text.length < 100) { ctx.toast('A sample line needs at least 100 characters. Leave it empty to let ElevenLabs write one.', 'warn'); textIn.focus(); return; }
    const mine = P.asset.id;
    P.designing = true; designBtn.disabled = true; designBtn.textContent = 'Designing…';
    results.replaceChildren(el('div', { class: 'p-hint' }, 'ElevenLabs is making three voices. This takes about ten seconds.'));
    try {
      const made = await api.post('/api/voices/design', { description, text: text || undefined, asset_id: mine });
      if (P.asset?.id !== mine) { ctx.toast('The voices are ready; they are with the earlier designs of the character they were made for.', 'ok', 6000); return; }
      P.design = made;
      P.designs = [P.design, ...P.designs.filter((d) => d.id !== P.design.id)];
      nameIn.value = P.asset.name;
      drawResults();
      drawEarlier();   // the design before this one moves down to the earlier ones
    } catch (e) { results.replaceChildren(el('div', { class: 'ws-warn' }, plain(e.message))); } finally { P.designing = false; designBtn.disabled = false; designBtn.textContent = 'Design three voices'; }
  }
  async function keep(design, index, btn) {
    const name = (nameIn.isConnected ? nameIn.value.trim() : '') || P.asset.name;   // an earlier design has no name box on screen: the character's name
    btn.disabled = true;
    try { await api.post(`/api/assets/${P.asset.id}/voice`, { design_id: design.id, index, name }); P.design = null; results.replaceChildren(); await loadDesigns(); await done(`Kept. “${name}” is now the voice of ${P.asset.name}.`); }
    catch (e) { ctx.toast(plain(e.message), 'error', 8000); btn.disabled = false; }
  }
  const previewRow = (design, p, saved) => el('div', { class: `vc-row${saved ? ' cur' : ''}` }, playButton({ blob: p.blob, ext: p.ext, id: `design:${design.id}:${p.index}` }, { label: `Hear voice ${p.index + 1}` }),
    el('div', { class: 'vc-main' }, el('b', {}, `Voice ${p.index + 1}`), el('div', { class: 'p-hint' }, `${p.seconds?.toFixed(1) || '?'} s${p.language ? ` · ${p.language}` : ''}`)),
    saved ? el('span', { class: 'p-pill' }, 'Kept') : el('button', { class: 'sm primary', onclick: (e) => keep(design, p.index, e.currentTarget) }, 'Keep this voice'));
  function drawResults() {
    const d = P.design;
    results.replaceChildren(...(d ? [el('div', { class: 'vc-sample' }, el('b', {}, 'The sample line: '), d.text),
      el('div', { class: 'vc-list' }, d.previews.map((p) => previewRow(d, p, !!d.saved?.[p.index]))),
      field('Name it (this is how it is stored in your ElevenLabs account)', nameIn), el('div', { class: 'p-hint' }, 'None of them right? Change the description and design again; nothing is kept until you press Keep.')] : []));
  }
  const earlier = el('details', { class: 'ws-card vc-earlier' });
  function drawEarlier() {
    const old = P.designs.filter((d) => d.id !== P.design?.id);
    earlier.hidden = !old.length;
    earlier.replaceChildren(el('summary', {}, `Earlier designs for ${P.asset.name} (${old.length})`), el('div', { class: 'ws-card-body' }, old.map((d) => el('div', { class: 'vc-old' },
      el('div', { class: 'vc-desc', title: d.description }, d.description), el('div', { class: 'vc-list' }, d.previews.map((p) => previewRow(d, p, !!d.saved?.[p.index])))))));
  }
  async function loadDesigns() {
    try { P.designs = await api.get(`/api/voices/designs?asset=${P.asset.id}`); } catch (e) { console.warn('voice designs', e.message); P.designs = P.designs || []; }
    drawEarlier();
    drawCurrent();
  }
  const currentSlot = el('div');
  const drawCurrent = () => { if (P.asset) currentSlot.replaceChildren(currentCard()); };

  // A voice taken from the library joins the account: the account's own list (kept for five minutes) is asked for again.
  const libraryDone = async (msg, res) => { if (res?.added) { CACHE.clear(); loadVoices(false); } await done(msg); };
  const library = mountVoiceLibrary({ asset: () => P.asset, voiceId: () => voiceOf(P.asset)?.voice?.voice_id, soundOff, done: libraryDone, fail: (m) => ctx.toast(m, 'error', 8000) });
  root.append(currentSlot, library.node, chooseCard, designCard, earlier);

  // ---- what the workspace calls ------------------------------------------------------------------------------------------------------------
  const signature = () => JSON.stringify([P.asset?.voice, P.asset?.parents, ctx.state.assets.length, soundOff()]);
  async function paint() {
    const a = P.asset, sig = signature(), fresh = P.loadedFor !== a.id;
    if (!fresh && sig === P.sig) return;
    P.sig = sig;
    if (fresh) {   // a different character: start from nothing
      P.loadedFor = a.id; P.design = null; P.designs = []; P.list = []; P.more = null; P.search = ''; P.category = ''; P.key = '';
      searchIn.value = ''; catSel.value = ''; results.replaceChildren(); descIn.value = ''; textIn.value = ''; nameIn.value = '';
      drawEarlier();
    }
    drawCurrent();
    drawList();
    if (fresh) library.reset(); else library.redraw();
    if (fresh) { await loadDesigns(); loadVoices(false); }
  }
  return {
    // The character to show (a character or composite). The workspace calls this whenever it draws while the Voice tab is open, so the
    // account's voices are only asked for once someone looks; it redraws only what changed.
    show(asset) { P.asset = asset || null; if (asset) paint(); },
  };
}
