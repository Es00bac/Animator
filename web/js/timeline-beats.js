// The beats of the shot's plan on the timeline's ruler: a coloured stretch for each story moment, just above the line under the frame
// ticks, numbered in the order of time, brighter while the playhead is inside it. Hovering one says what it is (the story moment and
// its frames); the plan itself is written in the Shot tab. No DOM here: drawing is given a canvas context, the rest is arithmetic.
import { rangeText, secondsText } from './plan-model.js';

export const BEAT_TOP = 21, BEAT_BOTTOM = 29;   // px from the top of the ruler: between the frame numbers and the line under the ticks

// The beat under a pixel of the ruler (the narrowest that holds the frame, then the latest), or null.
export function beatHit(beats, geo, x, y) {
  if (!beats?.length || y < BEAT_TOP - 1 || y > BEAT_BOTTOM + 2) return null;
  const f = geo.frameAt(x);
  let best = null;
  beats.forEach((b, i) => {
    if (f < b.start || f > b.end) return;
    if (best === null || b.end - b.start < beats[best].end - beats[best].start || (b.end - b.start === beats[best].end - beats[best].start && b.start > beats[best].start)) best = i;
  });
  return best;
}

// What the tooltip says about beat i of n.
export function beatTip(beats, i, fps) {
  const b = beats[i];
  return { title: `Beat ${i + 1} of ${beats.length} · ${rangeText(b.start, b.end)} · ${secondsText(b.start, fps)} to ${secondsText(b.end + 1, fps)}`,
    lines: [b.text, 'The drawings of these frames are told this story moment.', 'Written in the Shot tab, under Plan'] };
}

// geo: the timeline's frame axis; S.M.beats the plan's beats; T the theme (T.beats: two alternating colours); S.frame the playhead.
export function drawBeats(g, S, T) {
  const { geo } = S, beats = S.M?.beats || [];
  if (!beats.length) return;
  const [f0, f1] = geo.visible(), h = BEAT_BOTTOM - BEAT_TOP;
  beats.forEach((b, i) => {
    if (b.end < f0 - 1 || b.start > f1 + 1) return;
    const x0 = geo.x(b.start), w = Math.max(2, geo.x(b.end + 1) - x0 - 1), color = T.beats[i % T.beats.length];
    const now = S.frame >= b.start && S.frame <= b.end;
    g.fillStyle = color;
    g.globalAlpha = now ? 0.5 : 0.3; g.fillRect(x0, BEAT_TOP, w, h);
    g.globalAlpha = 0.95; g.fillRect(x0, BEAT_BOTTOM - 2, w, 2); g.fillRect(x0, BEAT_TOP, 1.5, h);
    if (w >= 14) {   // its number, in the text colour so that it reads over the band
      g.globalAlpha = 0.9; g.fillStyle = T.text; g.font = `700 10px ${T.font}`; g.textAlign = 'left'; g.textBaseline = 'middle';
      g.fillText(String(i + 1), x0 + 4, BEAT_TOP + 4.5);
    }
  });
  g.globalAlpha = 1;
}
