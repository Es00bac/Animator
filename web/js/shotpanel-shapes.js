// Vector layer shapes: a JSON editor with validation and one-click presets.
import { el } from './ui.js';
import { validateShapes } from './stage-vector.js';
import { btn, note } from './shotpanel-ui.js';

// Each preset returns shapes in frame pixels; f = the playhead frame, so timed ones start where you are.
const PRESETS = [
  {
    label: 'Speed lines', hint: 'Radial focus lines — a burst of speed or impact. A new pattern appears on every drawing step (twos, threes).',
    make: ({ W, H }) => [{ type: 'speedlines', cx: W / 2, cy: H / 2, count: 48, inner: Math.round(H * 0.42), outer: Math.round(H * 1.1), width: 12, color: '#000000', seed: 7 }],
  },
  {
    label: 'Impact flash circle', hint: 'A white circle that bursts outward and fades over 8 frames, starting at the playhead.',
    make: ({ W, H, f }) => [{
      type: 'ellipse', cx: W / 2, cy: H / 2, rx: 60, ry: 60, fill: '#ffffff', stroke: null, from: f, to: f + 8,
      keys: {
        rx: [{ f, v: 60, ease: 'ease_out' }, { f: f + 7, v: Math.round(H * 0.6) }],
        ry: [{ f, v: 60, ease: 'ease_out' }, { f: f + 7, v: Math.round(H * 0.6) }],
        opacity: [{ f, v: 1, ease: 'ease_in' }, { f: f + 7, v: 0 }],
      },
    }],
  },
  {
    label: 'Rain streaks', hint: 'Slanted streaks. To make rain fall, key this layer’s Position Y downward.',
    make: ({ W, H }) => {
      let s = 7;
      const r = () => (s = (s * 16807) % 2147483647) / 2147483647;
      return Array.from({ length: 40 }, () => {
        const x = Math.round(r() * W), y = Math.round(r() * H), len = 60 + r() * 60;
        return { type: 'line', points: [[x, y], [Math.round(x - len * 0.25), Math.round(y + len)]], stroke: '#cfe3ff', stroke_width: 2, opacity: 0.55 };
      });
    },
  },
  {
    label: 'Title text', hint: 'Big white text with a dark outline, visible for two seconds from the playhead.',
    make: ({ W, H, f, shot }) => [{
      type: 'text', x: W / 2, y: Math.round(H * 0.55), text: 'Title', font_size: Math.round(H / 9), align: 'center',
      fill: '#ffffff', stroke: '#000000', stroke_width: 6, from: f, to: Math.min(shot.duration, f + (shot.fps || 24) * 2),
    }],
  },
];

export function shapesEditor(kit, layer) {
  const shot = kit.shot();
  const text = el('textarea', { class: 'sp-json', rows: 9, spellcheck: 'false', 'aria-label': 'Shapes as JSON', dataset: { k: 'shapes' } },
    JSON.stringify(layer.shapes || [], null, 2));
  const status = el('div', { class: 'sp-status', role: 'status' });
  const apply = btn('Apply shapes', () => save(), 'primary');

  function parse() {
    try { const v = JSON.parse(text.value || '[]'); return [v, validateShapes(v)]; } catch (e) { return [null, [`That is not valid JSON: ${e.message}`]]; }
  }
  function check() {
    const [v, errs] = parse();
    status.className = `sp-status ${errs.length ? 'bad' : 'ok'}`;
    status.textContent = errs.length ? errs.slice(0, 5).join('\n') : `${v.length} shape${v.length === 1 ? '' : 's'} — looks good`;
    apply.disabled = errs.length > 0;
    return [v, errs];
  }
  async function save(shapes) {
    const [v, errs] = shapes ? [shapes, validateShapes(shapes)] : check();
    if (errs.length) { kit.ctx.toast(errs[0], 'warn'); return; }
    delete text.dataset.dirty;
    await kit.patchLayer(layer, { shapes: v });
  }
  text.addEventListener('input', () => { text.dataset.dirty = '1'; check(); });
  check();

  const addPreset = (p) => {
    const [cur, errs] = parse();
    if (errs.length) { kit.ctx.toast('Fix the shapes JSON first, then add a preset', 'warn'); return; }
    save([...cur, ...p.make({ W: shot.width, H: shot.height, f: kit.frame(), shot })]);
  };
  return el('div', { class: 'sp-shapes' },
    note('Vector shapes are drawn in frame pixels (0,0 is the top-left corner). Quick-add a ready-made one, or edit the list below.'),
    el('div', { class: 'sp-presets' }, PRESETS.map((p) => el('button', { type: 'button', class: 'sp-preset', title: p.hint, onclick: () => addPreset(p) }, `+ ${p.label}`))),
    text, status,
    el('div', { class: 'sp-actions' }, apply),
    el('details', { class: 'sp-ref' }, el('summary', {}, 'Shape reference'),
      el('div', { class: 'sp-refbody' },
        el('p', {}, 'Types: rect {x,y,w,h,radius}, ellipse {cx,cy,rx,ry}, line / polyline / polygon {points:[[x,y],…]}, path {commands:[["M",x,y],["L",x,y],["Q",x1,y1,x,y],["C",x1,y1,x2,y2,x,y],["Z"]]}, text {x,y,text,font_size,align,font,weight,shadow,reveal}, speedlines {cx,cy,count,inner,outer,width,color,seed}.'),
        el('p', {}, 'All shapes may have fill and stroke (#rrggbb or null), stroke_width, opacity, from / to (frames where it shows) and keys to animate any number: {"opacity":[{"f":0,"v":1},{"f":8,"v":0,"ease":"ease_out"}]}.'))));
}
