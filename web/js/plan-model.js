// A shot's plan in the browser, with no DOM: what each field is for (the one-line hints), the words for a check and for its result,
// the list edits the panel sends, and the request that asks the director to draft a plan from the script. The studio decides
// everything that matters (animator/shotplan.py: `shot_update` validates a plan, `GET /api/shots/{id}/acceptance` measures it);
// this file only says it in plain words. Frames are the open shot's own.

// [label, one line saying what it is for]
export const HINTS = {
  purpose: ['Purpose', 'One or two sentences: what this shot is for in the story. The director reads it before it stages or draws.'],
  beats: ['Beats', 'The story moments of the shot, by frame. Every drawing is told the moment its frame falls in, so the acting matches the story.'],
  composition: ['Composition', 'How the shot is framed: who is in it, how big, from where.'],
  screen_direction: ['Screen direction', 'Which way people and things move across the frame. It keeps cuts from flipping left and right.'],
  contacts: ['Contacts', 'What must stay planted or touching: a foot on the floor, a hand on a table. The studio measures that it does.'],
  key_poses: ['Key poses', 'The poses the acting turns on, by frame. They are the drawings worth getting right first.'],
  timing: ['Timing', 'The pace: where it is slow, where it snaps, where it holds.'],
  layer_strategy: ['Layer strategy', 'What is drawn and what is cheap motion: a held body with a moving head, a pan over one drawing.'],
  acceptance: ['Done when', 'The checklist that says this shot is finished. The studio measures some of it itself; the rest is yours to judge and tick.'],
};
export const PARTS = [['left foot', 'Left foot'], ['right foot', 'Right foot'], ['both feet', 'Both feet'], ['left hand', 'Left hand'], ['right hand', 'Right hand'], ['both hands', 'Both hands']];
export const DIRS = [['right', 'Left to right'], ['left', 'Right to left'], ['toward', 'Toward the camera'], ['away', 'Away from the camera']];
export const AREAS = [['frame', 'the picture'], ['action_safe', 'the action-safe area'], ['title_safe', 'the title-safe area']];

// What the studio can measure by itself (animator/shotplan.py CHECK_HELP). `fields` are the inputs the add form shows.
export const CHECK_KINDS = [
  { type: 'coverage', label: 'Every frame is drawn', fields: ['who'], hint: 'Each frame of the characters shows an approved drawing that still fits the pose.' },
  { type: 'direction', label: 'Travels across the frame', fields: ['who', 'dir'], hint: 'The character moves the way you say, as the camera sees it: left to right, right to left, toward or away from the camera.' },
  { type: 'contacts', label: 'Planted feet and hands hold', fields: [], hint: 'The feet and hands listed under Contacts stay where they planted.' },
  { type: 'framing', label: 'Stays in the picture', fields: ['who', 'area'], hint: 'The character stays inside the picture, or inside the title-safe or action-safe area, the whole time.' },
  { type: 'duration', label: 'Length of the shot', fields: ['min', 'max'], hint: 'The shot runs as long as you say, in seconds.' },
];
export const checkKind = (type) => CHECK_KINDS.find((k) => k.type === type) || null;

export const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
export const rangeText = (a, b) => (a === b ? `frame ${a}` : `frames ${a}–${b}`);
export const chipText = (a, b) => (a === b ? `f${a}` : `f${a}–${b}`);
export const secondsText = (frames, fps = 24) => `${Math.round((frames / fps) * 100) / 100} s`;
const lower = (s) => (s ? s[0].toLowerCase() + s.slice(1) : s);

// A measured criterion in words, from its check. `who` is how the plan names the character.
export function checkWords(check) {
  if (!check) return '';
  const who = check.who || '';
  switch (check.type) {
    case 'coverage': return who ? `Every frame of ${who} is drawn` : 'Every frame is drawn';
    case 'direction': return `${who || 'The character'} travels ${lower((DIRS.find(([k]) => k === check.dir) || [0, 'across the frame'])[1])}`;
    case 'contacts': return who && check.part ? `${who}’s ${check.part} stays put` : 'Planted feet and hands hold';
    case 'framing': return `${who || 'Everyone'} stays inside ${(AREAS.find(([k]) => k === (check.area || 'frame')) || AREAS[0])[1]}`;
    case 'duration': {
      const { min, max } = check;
      return min != null && max != null ? `The shot runs ${min} to ${max} seconds` : min != null ? `The shot runs at least ${min} seconds` : `The shot runs at most ${max} seconds`;
    }
    case 'sequence': return 'The drawn frames read well in a row';
    default: return `Checked by the studio (${check.type})`;
  }
}

// One criterion with its live result: how it looks and what it says. `result` is an entry of GET .../acceptance (or null: not measured yet).
export function view(item, result) {
  const judged = item.kind === 'judged';
  const status = result?.status || (judged ? item.status || 'open' : 'unknown');
  const word = judged ? { open: 'Yours to judge', pass: 'You ticked it', fail: 'You said not yet' }[status] || 'Yours to judge'
    : { pass: 'Passes', fail: 'Fails', unknown: result ? 'Cannot tell yet' : 'Measuring…' }[status];
  const how = judged ? 'Judged by you' : `Measured: ${checkWords(item.check)}`;
  return { status, word, how, why: judged ? '' : result?.why || '', at: result?.at ?? null, judged };
}

// "3 of 5 pass · 1 fails · 1 is yours to judge" for the section's header and the checklist.
export function countsWords(counts) {
  const n = (counts.pass || 0) + (counts.fail || 0) + (counts.unknown || 0) + (counts.open || 0);
  if (!n) return '';
  const bits = [`${counts.pass || 0} of ${n} pass`];
  if (counts.fail) bits.push(counts.fail === 1 ? '1 fails' : `${counts.fail} fail`);
  if (counts.unknown) bits.push(`${counts.unknown} cannot be measured yet`);
  if (counts.open) bits.push(counts.open === 1 ? '1 is yours to judge' : `${counts.open} are yours to judge`);
  return bits.join(' · ');
}

export const hasPlan = (shot) => !!shot?.plan && Object.keys(shot.plan).length > 0;
export const beatsOf = (shot) => (shot?.plan?.beats || []);
// The beat the playhead is in (the narrowest, then the latest, as the drawings are told), or null.
export function beatAt(shot, f) {
  const hit = beatsOf(shot).filter((b) => b.start <= f && f <= b.end);
  return hit.length ? hit.reduce((a, b) => (b.end - b.start < a.end - a.start || (b.end - b.start === a.end - a.start && b.start > a.start) ? b : a)) : null;
}

// ---- list edits: the whole list to send (a plan's lists are replaced as a whole) --------------------------------------------------------
const byStart = (a, b) => a.start - b.start || a.end - b.end;
export const addBeat = (beats, beat) => [...(beats || []), beat].sort(byStart);
export const setItem = (list, i, changes) => (list || []).map((x, k) => (k === i ? { ...x, ...changes } : x));
export const dropItem = (list, i) => (list || []).filter((_, k) => k !== i);
// Where a beat (or a contact) goes when you press "Set to the selection": the selected frames, else the playhead with the length it had.
export function retimed(item, range, playhead) {
  if (range) return { start: range.start, end: range.end };
  const len = Math.max(0, (item.end ?? item.start) - item.start);
  return { start: playhead, end: playhead + len };
}
export const asFrame = (v, max) => {
  const n = Math.round(Number(v));
  return Number.isFinite(n) ? Math.max(0, max != null ? Math.min(max, n) : n) : null;
};

// ---- asking the director ---------------------------------------------------------------------------------------------------------------
// The script lines a shot was made from (its own, its scene's, its cast's, their movements' and its sound cues'): [{id, text}].
export function planSources(shot, scene) {
  const out = [], seen = new Set();
  const add = (src) => { if (src && src.element_id && !seen.has(src.element_id)) { seen.add(src.element_id); out.push({ id: src.element_id, text: src.text || '' }); } };
  add(shot?.source); add(scene?.source);
  for (const m of shot?.cast || []) { add(m.source); for (const mo of m.motions || []) add(mo.source); }
  for (const c of shot?.audio || []) add(c.source);
  return out;
}
const clip = (t, n) => { const s = String(t || '').replace(/\s+/g, ' ').trim(); return s.length > n ? `${s.slice(0, n - 1)}…` : s; };

// The sentence sent to the director to draft a plan (nothing else is sent: the director writes it with the plan field of shot_update).
export function askText(shot, sources) {
  const fps = shot.fps || 24;
  const from = sources.length
    ? `It was made from these script lines (script_get shows them in their scene): ${sources.map((s) => `${s.id}${s.text ? ` “${clip(s.text, 90)}”` : ''}`).join('; ')}.`
    : `What happens in it: ${clip(shot.action, 300) || 'nothing is written yet'}.`;
  return [`Draft the plan for the shot “${shot.name}” (${shot.duration} frames, ${secondsText(shot.duration, fps)}). ${from}`,
    'Write it with shot_update (plan): the purpose in a sentence or two, the beats (the story moments, by frame), the contacts that must stay planted, the key poses, and acceptance criteria that say when the shot is done (measured ones where the studio can check them, judged ones for me to tick).',
    'Do not stage or draw anything yet. Tell me what you wrote.'].join(' ');
}

// What the add-a-criterion form sends. `v` is the form: {kind, type, who, dir, area, min, max, text}. Returns {item} or {error}.
export function newCriterion(v) {
  const text = String(v.text || '').trim();
  if (v.kind === 'judged') return text ? { item: { text, kind: 'judged' } } : { error: 'Write what you will judge, e.g. “Hana reads as surprised”' };
  const k = checkKind(v.type);
  if (!k) return { error: 'Choose what to measure' };
  const check = { type: k.type };
  if (k.fields.includes('who') && v.who) check.who = v.who;
  if (k.type === 'direction') check.dir = v.dir || 'right';
  if (k.type === 'framing') check.area = v.area || 'frame';
  if (k.type === 'duration') {
    for (const e of ['min', 'max']) { const n = parseFloat(v[e]); if (Number.isFinite(n) && n >= 0) check[e] = n; }
    if (check.min == null && check.max == null) return { error: 'Say at least a shortest or a longest length, in seconds' };
    if (check.min != null && check.max != null && check.max < check.min) return { error: 'The longest length is shorter than the shortest' };
  }
  return { item: { text: text || checkWords(check), kind: 'measured', check } };
}
