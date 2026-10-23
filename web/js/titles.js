// Titles and credits, browser side: small pure helpers shared by the Titles section of the Shot tab, the timeline and the stage.
// The studio builds a title's shapes (animator/titles.py); a title is a vector layer whose `title` holds its source:
// {template, text, style, start, end, in, out, motion, ...}. Nothing here draws.

export const isTitle = (layer) => !!(layer && layer.title);
export const titleLayers = (shot) => (shot?.layers || []).filter(isTitle);

export const TEMPLATE_ICON = { opening_title: 'T', title_card: '“”', lower_third: '▁▃', caption: '≡', chapter_card: '§', end_credits: '⇡' };
export const ANCHORS = [['tl', 'Top left'], ['tc', 'Top center'], ['tr', 'Top right'], ['ml', 'Middle left'], ['mc', 'Middle'], ['mr', 'Middle right'],
  ['bl', 'Bottom left'], ['bc', 'Bottom center'], ['br', 'Bottom right']];

// The shot with a title being typed on it, for the stage to draw (draft = {shotId, layerId, shapes}, shapes built by the studio and not
// saved): in place of the shapes of the title it changes, or as a layer of its own on top. Not a layer to pick or save (`draft`).
export function applyDraft(shot, draft) {
  if (!draft || !shot || draft.shotId !== shot.id) return shot;
  if (draft.layerId) return { ...shot, layers: shot.layers.map((l) => (l.id === draft.layerId ? { ...l, shapes: draft.shapes } : l)) };
  return { ...shot, layers: [...shot.layers, { id: 'draft-title', draft: true, kind: 'vector', name: 'Title preview', visible: true, opacity: 1,
    blend: 'normal', parallax: 0, step: 1, shapes: draft.shapes }] };
}

// "1.5 s" for a number of frames.
export function secondsText(frames, fps) {
  const s = Math.round((frames / (fps || 24)) * 100) / 100;
  return `${s} s`;
}

// A template's input boxes <-> the title's text (one line each; the last box takes every line that is left over).
export function textToFields(template, text) {
  const n = Math.max(1, template?.fields?.length || 1);
  const lines = String(text ?? '').split('\n');
  if (n === 1) return [String(text ?? '')];
  const head = lines.slice(0, n - 1);
  while (head.length < n - 1) head.push('');
  return [...head, lines.slice(n - 1).join('\n')];
}
export function fieldsToText(values) {
  const lines = values.map((v) => String(v ?? '').replace(/\s+$/g, '')).join('\n').split('\n');
  while (lines.length && !lines[lines.length - 1].trim()) lines.pop();
  return lines.join('\n');
}

// The sentence the director receives from the "Ask the director" button. It carries the words typed in the form, so the director
// can build the title without asking again; the studio context line already says which shot and frame are open. A request in the
// person's own words (no form words) goes as they wrote it.
const article = (label) => (/^[aeiou]/i.test(label) ? 'an' : 'a');
const cap = (t) => { const x = String(t).trim(); return x.charAt(0).toUpperCase() + x.slice(1); };
const stop = (t) => (/[.!?\u2026]$/.test(t) ? t : `${t}.`);
export function askSentence({ label, template, words, startText, lengthText, wish, title }) {
  if (title) return stop(`Please change the title \u201c${title}\u201d: ${String(wish).trim()}`);
  const given = String(words || '').split('\n').map((l) => l.trim()).filter(Boolean);
  if (wish && !given.length && template !== 'end_credits') return stop(cap(wish));
  const when = startText ? `starting at ${startText}${lengthText ? ` and lasting ${lengthText}` : ''}` : '';
  const what = template === 'end_credits'
    ? 'Please make the end credits from this project'
    : `Please add ${article(label)} ${String(label).toLowerCase()} to this shot${given.length ? `: ${given.map((l) => `\u201c${l}\u201d`).join(', ')}` : ''}`;
  return stop(`${what}${when ? `, ${when}` : ''}${wish ? `. ${cap(wish)}` : ''}`);
}

// Dragging a title's bar on the timeline: `kind` is "start" (the left end), "end" (the right end) or "move". `frames` is the
// pointer's travel since the press. The title keeps at least one frame and a start of 0 or more; ends past the shot are clipped.
export function retime({ start, end }, kind, frames, duration) {
  const len = end - start, d = Math.round(frames);
  if (kind === 'start') start = Math.max(0, Math.min(end - 1, start + d));
  else if (kind === 'end') end = Math.max(start + 1, Math.min(duration, end + d));
  else { start = Math.max(0, Math.min(Math.max(0, duration - 1), start + d)); end = start + len; }
  return { start, end: kind === 'move' ? Math.min(end, Math.max(duration, start + 1)) : end };
}

// Which part of a title's bar (from pixel x0 to x1) the pointer at pixel x is on: its left end, its right end, the middle, or none.
// The grip is a few pixels wide on either side of an end, never more than a third of a short bar.
export function barPart(x, x0, x1, grip = 6) {
  if (x < x0 - grip || x > x1 + grip) return null;
  const g = Math.min(grip, Math.max(2, (x1 - x0) / 3));
  if (Math.abs(x - x0) <= g) return 'start';
  if (Math.abs(x - x1) <= g) return 'end';
  return x > x0 && x < x1 ? 'move' : null;
}
