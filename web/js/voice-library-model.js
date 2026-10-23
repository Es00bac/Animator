// The Voice Library search of a character's Voice tab (voices.js, voice-library.js): what the filters offer, the question they make
// and how a voice is told in words. No DOM here, so node can run it (tests/test_sound_ui.py).
// The words are the library's own (animator/elevenlabs.py LIBRARY_*); a test checks every one of them against the studio's own
// check (`library_query`), which explains any word the library does not have.

export const GENDERS = [['', 'Any gender'], ['female', 'Female'], ['male', 'Male'], ['neutral', 'Neutral']];
export const AGES = [['', 'Any age'], ['young', 'Young'], ['middle_aged', 'Middle-aged'], ['old', 'Older']];
export const USES = [['', 'Any use'], ['characters_animation', 'Characters & animation'], ['narrative_story', 'Narration & stories'], ['conversational', 'Conversation'],
  ['advertisement', 'Advertising'], ['entertainment_tv', 'Entertainment & TV'], ['informative_educational', 'Teaching & explaining'], ['social_media', 'Social media']];
export const KINDS = [['professional', 'Professional voice actors'], ['high_quality', 'High quality'], ['', 'Any kind']];
export const LANGUAGES = [['en', 'English'], ['', 'Any language'], ['es', 'Spanish'], ['fr', 'French'], ['de', 'German'], ['it', 'Italian'], ['pt', 'Portuguese'], ['ja', 'Japanese'],
  ['ko', 'Korean'], ['zh', 'Chinese'], ['hi', 'Hindi'], ['ar', 'Arabic'], ['ru', 'Russian'], ['pl', 'Polish'], ['nl', 'Dutch'], ['tr', 'Turkish'], ['sv', 'Swedish']];
export const ACCENTS = ['american', 'british', 'australian', 'irish', 'scottish', 'indian', 'canadian', 'south african', 'new zealand', 'african', 'jamaican'];
export const PAGE = 12;   // voices asked for at a time ("Show more voices" asks for the next page)

// What the search starts as: English, voice actors, made for characters. Who the voice is for (gender, age, accent) is the character's.
export const startFilters = () => ({ search: '', gender: '', age: '', accent: '', language: 'en', use_case: 'characters_animation', category: 'professional' });
export const FILTER_KEYS = ['search', 'gender', 'age', 'accent', 'language', 'use_case', 'category'];

const words = (list, value) => (list.find(([v]) => v === value) || [])[1];
const sentence = (s) => (s ? s[0].toUpperCase() + s.slice(1) : s);
const title = (s) => String(s).replace(/\b[a-z]/g, (c) => c.toUpperCase());

// The query string of GET /api/voices/library for these filters (and the page to continue from).
export function libraryQuery(filters, pageToken) {
  const q = new URLSearchParams({ limit: String(PAGE) });
  for (const k of FILTER_KEYS) { const v = String(filters[k] ?? '').trim(); if (v) q.set(k, v); }
  if (pageToken) q.set('page_token', String(pageToken));
  return q.toString();
}
// Same filters, same answer: the key results are kept under.
export const libraryKey = (filters) => libraryQuery(filters, '');

// The small labels under a voice's name, in words: who it sounds like and what it is for. The language is left out when the
// search already asked for it.
export function voiceChips(v, filters = {}) {
  const out = [];
  const gender = words(GENDERS, v.gender), age = words(AGES, v.age);
  if (gender) out.push(gender);
  if (age) out.push(age);
  if (v.accent && v.accent !== 'standard') out.push(`${title(v.accent)} accent`);
  if (v.language && v.language !== filters.language) out.push(words(LANGUAGES, v.language) || v.language.toUpperCase());
  if (v.use_case) out.push(words(USES, v.use_case) || v.use_case.replace(/_/g, ' '));
  if (v.descriptive) out.push(sentence(String(v.descriptive).replace(/_/g, ' ')));
  if (v.category === 'high_quality') out.push('High quality');
  return out;
}
// "Added by 431 people": how many accounts hold the voice. Nothing for a voice no one has yet.
export const popularity = (v) => (v.cloned_by_count > 0 ? `Added by ${Number(v.cloned_by_count).toLocaleString('en-US')} ${v.cloned_by_count === 1 ? 'person' : 'people'}` : '');

// The line above the list.
export function countLine({ loading, error, shown, total, more }) {
  if (loading) return 'Asking ElevenLabs…';
  if (error) return `Could not search the Voice Library: ${error}`;
  if (!shown) return 'No voice matches. Try fewer filters or other words.';
  if (Number.isFinite(total) && total > shown) return `${total.toLocaleString('en-US')} voices match. Showing ${shown}.`;
  if (more) return `${shown} voices so far.`;
  return shown === 1 ? '1 voice matches.' : `${shown} voices match.`;
}
