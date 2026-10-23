// The Script workspace's model: plain functions with no DOM, shared by script.js and checked offline (tests/test_script.py runs
// them in node). They turn what the studio says about the script (GET /api/script) into what the page shows: a small tag for
// each thing a line made, the wording of a scene's breakdown status, and the mapping between lines of text and positions in
// the editor.

// A scene's breakdown status: [label, what it means]. The server decides which (animator/studio_script.py _scene_status).
export const STATUS = {
  none: ['Not started', 'Nothing has been made from this scene yet.'],
  partly: ['Partly made', 'The director has started: some things exist, but the scene is not set up yet or a spoken line has no sound cue.'],
  done: ['Made', 'The scene is set up and every spoken line has a sound cue. Each line shows what it made.'],
  stale: ['Needs update', 'You changed lines the director had already used. Ask it to update what changed.'],
};

// Where a recording stands (a sound cue's `take`).
export const TAKE = {
  none: 'not recorded yet', making: 'being recorded', review: 'waiting for you to listen and approve', approved: 'approved',
  stale: 'recorded from the old words', failed: 'the recording failed',
};
const PLACE = ['environment', 'architecture'], PEOPLE = ['character', 'composite'];
const short = (s, n = 18) => (String(s).length > n ? `${String(s).slice(0, n - 1)}…` : String(s));
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

// A thing a line made, as a small tag: { cls, label, title, stale, state? }. `cls` picks its colour; `state` a status dot.
export function badgeOf(link) {
  const stale = link.state === 'stale';
  const old = stale ? 'Out of date: the line changed after this was made. ' : '';
  const open = (what) => `${old}${what} Click to open it.`;
  switch (link.type) {
    case 'asset': {
      const cls = PEOPLE.includes(link.kind) ? 'character' : PLACE.includes(link.kind) ? 'place' : 'prop';
      return { cls, label: short(link.name), stale, title: open(`${link.name} (${link.kind} in the library${link.ready ? '' : ', its reference sheet is not approved yet'}).`) };
    }
    case 'scene':
      return { cls: 'scene', label: 'scene', stale, title: open(`The scene “${link.name}” (${plural(link.shots || 0, 'shot')}). It opens its first shot in the Studio.`) };
    case 'shot':
      return { cls: 'shot', label: 'shot', stale, title: open(`The shot “${link.name}”, in the Studio.`) };
    case 'cast':
      return { cls: 'cast', label: `cast ${short(link.name, 12)}`, stale, title: open(`${link.name} is cast in the shot because of this line.`) };
    case 'motion':
      return { cls: 'motion', label: short(link.name || 'movement', 20), stale, title: open(`${link.cast}: ${link.name || 'movement'}, frames ${link.start} to ${link.end}. It opens the shot there.`) };
    case 'cue': {
      if (link.kind === 'dialog') {
        const state = link.take || 'none';
        return { cls: 'take', label: 'take', state, stale, title: open(`A spoken line (${link.name}): ${TAKE[state] || state}.`) };
      }
      const music = link.kind === 'music' || link.kind === 'ambience';
      const state = link.take || 'none';
      return { cls: music ? 'music' : 'effect', label: link.kind === 'ambience' ? 'ambience' : music ? 'music' : 'effect', state, stale,
        title: open(`${link.name}: ${TAKE[state] || state}.`) };
    }
    default:
      return { cls: 'prop', label: short(link.name || link.type), stale, title: open(`${link.name || link.type}.`) };
  }
}

// The tags of a line: one for each thing it made, and a voice tag beside a character that has one.
export function badgesOf(links) {
  const out = [];
  for (const link of links || []) {
    out.push({ ...badgeOf(link), link });
    if (link.type === 'asset' && PEOPLE.includes(link.kind) && link.voice) {
      out.push({ cls: 'voice', label: 'voice', stale: link.state === 'stale', link, title: `${link.name} has a voice. Click to open ${link.name}.` });
    }
  }
  return out;
}

// What a summary line under "Script" says.
export function summaryLine(view) {
  const s = view?.summary;
  if (!s || !s.scenes) return 'No scenes yet.';
  return [plural(s.scenes, 'scene'), plural(s.characters.length, 'speaking role'), plural(s.dialogue_lines, 'spoken line')].join(' · ');
}

// How many things are out of date, and how many lines they came from.
export function staleCounts(view) {
  const stale = view?.stale || [];
  return { lines: stale.length, items: stale.reduce((n, s) => n + s.items.length, 0), gone: stale.filter((s) => !s.now).length };
}

// Positions in the text. Lines count from 1, offsets from 0.
export function lineStarts(text) {
  const out = [0];
  for (let i = 0; i < text.length; i++) if (text.charCodeAt(i) === 10) out.push(i + 1);
  return out;
}
export const offsetOfLine = (text, line) => lineStarts(text)[Math.max(0, line - 1)] ?? text.length;
export function lineAtOffset(text, offset) {
  let n = 1;
  for (let i = 0, end = Math.min(offset, text.length); i < end; i++) if (text.charCodeAt(i) === 10) n++;
  return n;
}
// The element that holds a line of the text: the last one that starts on or before it (blank lines belong to the one above).
export function elementAtLine(elements, line) {
  let found = null;
  for (const e of elements || []) { if (e.line > line) break; found = e; }
  return found;
}

// The scene whose number is `number`, or the first scene that is a real one.
export const sceneOf = (view, number) => (view?.scenes || []).find((s) => s.number === number) || null;
export const firstScene = (view) => (view?.scenes || []).find((s) => !s.preamble) || null;

// What the editor tells the person while it saves: [text, kind].
export function saveNote(state, detail = '') {
  return {
    saved: ['Saved', 'ok'], saving: ['Saving…', 'busy'], dirty: ['Unsaved changes…', 'busy'], reason: ['Waiting for your reason', 'warn'],
    conflict: ['The director changed the script', 'warn'], error: [`Not saved: ${detail}`, 'bad'],
  }[state] || ['', ''];
}
