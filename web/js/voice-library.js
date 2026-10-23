// The Voice Library card of a character's Voice tab (voices.js): search ElevenLabs' public library of voices made by real voice
// actors, with filters (voice, age, accent, language, what it is for), hear each one and use it for the character.
// "Use for this character" sends the voice's two ids (POST /api/assets/{id}/voice): the studio adds the voice to the person's
// ElevenLabs account first when it is not there yet, then makes it the character's voice, so one press does both.
// Each search is a trip to ElevenLabs over ssh, so answers are kept for five minutes.
import { api } from './api.js';
import { el } from './ui.js';
import { playButton } from './sound.js';
import { plain } from './sound-actions.js';
import { ACCENTS, AGES, GENDERS, KINDS, LANGUAGES, USES, countLine, libraryKey, libraryQuery, popularity, startFilters, voiceChips } from './voice-library-model.js';

const CACHE = new Map();   // filters -> {at, voices, more, total}
const FRESH = 5 * 60 * 1000;
const field = (label, input) => el('label', { class: 'field' }, el('span', {}, label), input);

// hooks: { asset() the character shown, voiceId() the id of the voice they have, soundOff(), done(message, answer) after a voice
//          is set (answer.added: the account gained a voice), fail(message) }. Returns { node, reset() for a different character, redraw() when their voice or the settings changed }.
export function mountVoiceLibrary(hooks) {
  const S = { f: startFilters(), list: [], total: null, more: null, loading: false, error: '', key: '', adding: '' };
  const status = el('div', { class: 'p-hint vc-status' }), listBox = el('div', { class: 'vc-list' });
  const moreBtn = el('button', { class: 'sm', hidden: true, onclick: () => search(true) }, 'Show more voices');

  // ---- the filters ------------------------------------------------------------------------------------------------------------------
  let timer = 0;
  const later = () => { clearTimeout(timer); timer = setTimeout(() => search(false), 450); };
  const text = (key, props) => {
    const input = el('input', { ...props, onkeydown: (e) => { if (e.key === 'Enter') { clearTimeout(timer); search(false); } } });
    input.addEventListener('input', () => { S.f[key] = input.value; later(); });
    return input;
  };
  const choice = (key, list, label) => {
    const sel = el('select', { 'aria-label': label, onchange: () => { S.f[key] = sel.value; search(false); } }, list.map(([v, l]) => el('option', { value: v }, l)));
    return sel;
  };
  const inputs = {
    search: text('search', { type: 'search', placeholder: 'Search by name or mood… e.g. gruff, goblin, warm grandmother', 'aria-label': 'Search the Voice Library' }),
    gender: choice('gender', GENDERS, 'Gender'), age: choice('age', AGES, 'Age'), language: choice('language', LANGUAGES, 'Language'),
    use_case: choice('use_case', USES, 'What the voice is for'), category: choice('category', KINDS, 'Kind of voice'),
    accent: text('accent', { type: 'text', list: 'vc-accents', placeholder: 'Any accent', 'aria-label': 'Accent' }),
  };
  const sync = () => { for (const [k, input] of Object.entries(inputs)) input.value = S.f[k] || ''; };
  sync();
  const filters = el('div', { class: 'vc-filters' }, field('Gender', inputs.gender), field('Age', inputs.age), field('Accent', inputs.accent), field('Language', inputs.language),
    field('Made for', inputs.use_case), field('Kind', inputs.category), el('datalist', { id: 'vc-accents' }, ACCENTS.map((a) => el('option', { value: a }))));

  // ---- the search ---------------------------------------------------------------------------------------------------------------------
  async function search(append) {
    if (hooks.soundOff()) { S.loading = false; S.list = []; S.more = null; S.key = ''; draw(); return; }
    const key = libraryKey(S.f), hit = CACHE.get(key);
    if (!append && hit && Date.now() - hit.at < FRESH) { Object.assign(S, { list: hit.voices, more: hit.more, total: hit.total, key, error: '', loading: false }); draw(); return; }
    const token = append ? S.more : null, mine = S.key = key;
    if (!append) { S.list = []; S.more = null; S.total = null; }   // the old answer is not this question's: say that it is being asked
    S.loading = true; S.error = ''; draw();
    try {
      const page = await api.get(`/api/voices/library?${libraryQuery(S.f, token)}`);
      if (S.key !== mine) return;   // another search was asked meanwhile
      S.list = append ? [...S.list, ...page.voices] : page.voices;
      S.more = page.has_more ? page.next_page_token : null;
      S.total = page.total;
      CACHE.set(key, { at: Date.now(), voices: S.list, more: S.more, total: S.total });
    } catch (e) { if (S.key === mine) S.error = plain(e.message); }
    if (S.key !== mine) return;
    S.loading = false;
    draw();
  }
  function startOver() { S.f = startFilters(); sync(); search(false); }

  // ---- the list -----------------------------------------------------------------------------------------------------------------------
  function row(v, current) {
    const using = v.voice_id === current, busy = S.adding === v.voice_id;
    const use = el('button', { class: 'sm primary', disabled: using || !!S.adding,
      title: using ? 'This is the voice they have now' : v.in_account ? 'Already in your ElevenLabs account: it becomes this character’s voice' : 'Adds this voice to your ElevenLabs account and makes it this character’s voice',
      onclick: () => useVoice(v) }, using ? 'In use' : busy ? 'Adding…' : 'Use for this character');
    const pop = popularity(v);
    return el('div', { class: `vc-row${using ? ' cur' : ''}` },
      v.preview_url ? playButton({ url: v.preview_url, id: `library:${v.voice_id}` }, { label: `Hear ${v.name}` }) : el('span', { class: 'snd-play ph' }),
      el('div', { class: 'vc-main' }, el('b', {}, v.name), v.description ? el('div', { class: 'vc-desc', title: v.description }, v.description) : null,
        el('div', { class: 'vc-labels' }, voiceChips(v, S.f).map((t) => el('span', { class: 'p-pill' }, t)), pop ? el('span', { class: 'p-hint' }, pop) : null)), use);
  }
  function draw() {
    if (hooks.soundOff()) {
      status.replaceChildren('Sound is switched off. ', el('button', { class: 'p-link', onclick: () => document.getElementById('settings-open')?.click() }, 'Open Settings'));
      listBox.replaceChildren(); moreBtn.hidden = true;
      return;
    }
    const current = hooks.voiceId();
    const line = countLine({ loading: S.loading && !S.list.length, error: S.error, shown: S.list.length, total: S.total, more: !!S.more });
    status.replaceChildren(...(S.error ? [el('span', { class: 'vc-bad' }, `${line} `), el('button', { class: 'p-link', onclick: () => { CACHE.clear(); search(false); } }, 'Try again')]
      : [line, ...(!S.loading && !S.list.length ? [' ', el('button', { class: 'p-link', onclick: startOver }, 'Start over')] : [])]));
    listBox.replaceChildren(...S.list.map((v) => row(v, current)));
    moreBtn.hidden = !S.more || S.loading;
  }

  // ---- use a voice --------------------------------------------------------------------------------------------------------------------
  async function useVoice(v) {
    const asset = hooks.asset();
    S.adding = v.voice_id; draw();
    try {
      const res = await api.post(`/api/assets/${asset.id}/voice`, { voice_id: v.voice_id, public_owner_id: v.public_owner_id, name: v.name });
      S.adding = '';
      await hooks.done(`“${v.name}” is now the voice of ${asset.name}.${res.added ? ' It was added to your ElevenLabs account.' : ''}`, res);
    } catch (e) { S.adding = ''; hooks.fail(plain(e.message)); }
    draw();
  }

  const card = el('section', { class: 'ws-card vc-library' }, el('header', {}, el('h3', {}, 'Voice Library'), el('span', { class: 'spacer' }),
    el('span', { class: 'p-pill', title: 'Voices made by real voice actors, shared by ElevenLabs' }, 'Real voice actors')),
    el('div', { class: 'ws-card-body' },
      el('p', { class: 'p-hint' }, 'ElevenLabs’ public library: thousands of voices made by real voice actors, each with its own accent and way of speaking. Choose who the voice is for, press play to hear a preview, then use the one you like. Using a voice adds it to your ElevenLabs account.'),
      el('div', { class: 'vc-search' }, inputs.search), filters, status, listBox, el('div', { class: 'p-btns' }, moreBtn)));

  return {
    node: card,
    // A different character: who the voice is for starts open again; the language, kind and use stay as they were chosen.
    reset() { clearTimeout(timer); S.f = { ...S.f, search: '', gender: '', age: '', accent: '' }; S.list = []; S.more = null; S.total = null; S.error = ''; sync(); search(false); },
    // Their voice or the settings changed: the "In use" mark moves, and a list that could not be asked for while sound was off is asked for now.
    redraw() { if (!S.list.length && !S.loading && !S.error && !hooks.soundOff()) search(false); else draw(); },
  };
}
