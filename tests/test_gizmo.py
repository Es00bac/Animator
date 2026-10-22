"""The composite's transform gizmo (web/js/gizmo-math.js) and click picking (web/js/compositor-hit.js), run under node.

The handles must sit where the compositor draws the layer, whatever the camera does (pan, zoom, roll, parallax, shake), and a
drag must do what it shows: a move shifts every corner by the pointer's travel, a corner scale keeps the opposite corner where it
is, a rotation keeps the center and turns by the pointer's angle, a skew keeps the opposite edge. No browser, no model turn.
"""

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")

SCRIPT = r"""
import { pathToFileURL } from 'node:url';
const dir = process.env.WEB_JS;
const C = await import(pathToFileURL(`${dir}/compositor.js`).href);
const Hit = await import(pathToFileURL(`${dir}/compositor-hit.js`).href);
const G = await import(pathToFileURL(`${dir}/gizmo-math.js`).href);

let seed = 20261022;
const rnd = () => (seed = (seed * 1664525 + 1013904223) % 4294967296) / 4294967296;
const uni = (a, b) => a + (b - a) * rnd();
const pick = (list) => list[Math.floor(rnd() * list.length)];
const W = 1920, H = 1080;

function scene({ skewed = true, carry = true } = {}) {
  const cam = { pan_x: uni(-200, 200), pan_y: uni(-120, 120), zoom: uni(0.7, 1.8), rotation: uni(-25, 25) };
  const placed = rnd() < 0.5;
  const src = placed
    ? { w: W, h: H, fit: 1, box: [uni(-100, 600), uni(-80, 400), uni(200, 900), uni(200, 700)] }
    : (() => { const w = uni(300, 900), h = uni(300, 900); return { w, h, fit: pick([1, 1, 0.8, 1.6]), box: [0, 0, w, h] }; })();
  if (placed && carry && rnd() < 0.5) { const a = uni(-0.3, 0.3), k = uni(0.7, 1.4); src.carry = [k * Math.cos(a), k * Math.sin(a), -k * Math.sin(a), k * Math.cos(a), uni(-90, 90), uni(-90, 90)]; }
  const base = { x: uni(-300, 300), y: uni(-200, 200), scale_x: uni(0.5, 2), scale_y: uni(0.5, 2), rotation: uni(-60, 60),
    skew_x: skewed ? uni(-20, 20) : 0, skew_y: skewed ? uni(-20, 20) : 0, opacity: 1 };
  return { cam, src, shake: [uni(-6, 6), uni(-6, 6)], layer: { id: 'l', anchor: [uni(0.2, 0.8), uni(0.2, 0.8)], parallax: pick([0, 0.5, 1, 1.3]) }, base };
}

// What compositor.js drawLayer() does for a layer with these values.
function place(sc, v) {
  const layer = { ...sc.layer, transform: { base: { ...v, opacity: 1 }, keys: {} } };
  const vv = C.layerValues(layer, 0);
  let M = C.finalMatrix(W, H, sc.cam, layer, vv, sc.src.w, sc.src.h, sc.src.fit, sc.shake);
  if (sc.src.carry) M = C.mul(M, sc.src.carry);
  const outer = C.mul(C.T(sc.shake[0], sc.shake[1]), C.cameraMatrix(W, H, sc.cam, layer.parallax));
  const e = {};
  Hit.recordPlacement(e, { layer, src: { ...sc.src, paint() {} }, M, outer, v: vv, W, H, f: 0, alpha: 1 });
  return e;
}
const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
const add = (a, b) => [a[0] + b[0], a[1] + b[1]];
const sub = (a, b) => [a[0] - b[0], a[1] - b[1]];
const dot = (a, b) => a[0] * b[0] + a[1] * b[1];
const scl = (a, k) => [a[0] * k, a[1] * k];
const ang = (a) => Math.atan2(a[1], a[0]);
const wrap = (a) => a - Math.round(a / (2 * Math.PI)) * 2 * Math.PI;
const checks = {};
const note = (name, err) => { const c = (checks[name] ||= { worst: 0, cases: 0 }); c.cases++; if (!(err <= c.worst)) c.worst = Number.isNaN(err) ? Infinity : err; };
const handles = (e) => G.shape(e.place).pts;

for (let i = 0; i < 300; i++) {
  const sc = scene();
  const e0 = place(sc, sc.base), p0 = handles(e0);

  // the gizmo's quad is the quad the compositor reports
  const sh = G.shape(e0.place);
  note('quad', Math.max(...e0.quad.map((q, k) => dist(q, sh.quad[k]))));

  // move: every corner travels by the pointer's travel, whatever the camera does
  const down = [uni(0, W), uni(0, H)], delta = [uni(-300, 300), uni(-300, 300)];
  let s = G.begin(e0.place, down);
  let e1 = place(sc, G.move(s, add(down, delta)));
  note('move', Math.max(...e1.quad.map((q, k) => dist(q, add(e0.quad[k], delta)))));
  s = G.begin(e0.place, down);
  e1 = place(sc, G.move(s, add(down, delta), { axis: true }));
  const ax = Math.abs(delta[0]) >= Math.abs(delta[1]) ? [delta[0], 0] : [0, delta[1]];
  note('move-axis', Math.max(...e1.quad.map((q, k) => dist(q, add(e0.quad[k], ax)))));

  // corner scale: the opposite corner stays, the dragged one lands on the diagonal at the pointer's projection
  const corner = pick(['nw', 'ne', 'se', 'sw']), opp = { nw: 'se', ne: 'sw', se: 'nw', sw: 'ne' }[corner];
  const grab = add(p0[corner], [uni(-4, 4), uni(-4, 4)]);
  const toward = scl(sub(p0[corner], p0[opp]), uni(0.5, 2.2) - 1);        // a drag along the diagonal ...
  const away = scl([-(p0[corner][1] - p0[opp][1]), p0[corner][0] - p0[opp][0]], uni(-0.3, 0.3));   // ... and a little across it
  const d = add(toward, away);
  s = G.begin(e0.place, grab);
  e1 = place(sc, G.scale(s, corner, add(grab, d)));
  const p1 = handles(e1);
  note('scale-corner-pivot', dist(p1[opp], p0[opp]));
  const diag = sub(p0[corner], p0[opp]), tgt = sub(add(p0[corner], d), p0[opp]);
  const k = dot(tgt, diag) / dot(diag, diag);
  note('scale-corner-uniform', dist(sub(p1[corner], p1[opp]), scl(diag, k)) / Math.max(1, Math.hypot(...diag)));
  note('scale-corner-value', Math.abs(e1.place.v.scale_x / sc.base.scale_x - k) + Math.abs(e1.place.v.scale_y / sc.base.scale_y - k));

  // Alt: scale about the center
  s = G.begin(e0.place, grab);
  e1 = place(sc, G.scale(s, corner, add(grab, d), { center: true }));
  note('scale-center-pivot', dist(handles(e1).c, p0.c));

  // an edge scales one axis about the opposite edge
  const edge = pick(['n', 'e', 's', 'w']), oe = { n: 's', e: 'w', s: 'n', w: 'e' }[edge];
  const grabE = add(p0[edge], [uni(-4, 4), uni(-4, 4)]), dE = [uni(-60, 60), uni(-60, 60)];
  s = G.begin(e0.place, grabE);
  e1 = place(sc, G.scale(s, edge, add(grabE, dE)));
  note('scale-edge-pivot', dist(handles(e1)[oe], p0[oe]));
  const axisProp = edge === 'e' || edge === 'w' ? 'scale_y' : 'scale_x';   // the other axis is not touched
  note('scale-edge-other-axis', Math.abs(e1.place.v[axisProp] - sc.base[axisProp]));

  // rotate: the center stays, the layer turns by the angle the pointer turned about it
  const c = p0.c, r = scl([Math.cos(uni(0, 6.28)), Math.sin(uni(0, 6.28))], uni(60, 400)), turn = uni(-3.0, 3.0);
  const R = (v, a) => [v[0] * Math.cos(a) - v[1] * Math.sin(a), v[0] * Math.sin(a) + v[1] * Math.cos(a)];
  s = G.begin(e0.place, add(c, r));
  e1 = place(sc, G.rotate(s, add(c, scl(R(r, turn), uni(0.5, 1.5)))));
  const q0 = sub(e0.quad[1], e0.quad[0]), q1 = sub(e1.quad[1], e1.quad[0]);
  note('rotate-center', dist(handles(e1).c, c));
  note('rotate-angle', Math.abs(wrap(ang(q1) - ang(q0) - turn)));
  note('rotate-shape', Math.abs(Math.hypot(...q1) / Math.hypot(...q0) - 1));

  // the same turn reached in steps of 90 degrees (past half a revolution)
  s = G.begin(e0.place, add(c, r));
  let v = null;
  for (let t = 1; t <= 5; t++) v = G.rotate(s, add(c, R(r, (t * Math.PI) / 2.2)));
  note('rotate-wind', Math.abs(v.rotation - sc.base.rotation - ((5 * Math.PI) / 2.2) * 180 / Math.PI));

  // skew: the opposite edge stays; only the matching skew angle moves
  const sk = pick(['n', 's', 'e', 'w']), osk = { n: 's', e: 'w', s: 'n', w: 'e' }[sk];
  const grabS = add(p0[sk], [uni(-3, 3), uni(-3, 3)]), dS = [uni(-40, 40), uni(-40, 40)];
  s = G.begin(e0.place, grabS);
  v = G.skew(s, sk, add(grabS, dS));
  e1 = place(sc, v);
  note('skew-pivot', dist(handles(e1)[osk], p0[osk]));
  const other = sk === 'n' || sk === 's' ? 'skew_y' : 'skew_x';
  note('skew-other-axis', Math.abs(v[other] - sc.base[other]));
  note('skew-limit', Math.max(0, Math.abs(v.skew_x) - 80, Math.abs(v.skew_y) - 80));
}

// Without skew or a carry an edge drag is exact: the dragged edge ends where the pointer's travel along the axis puts it.
for (let i = 0; i < 200; i++) {
  const sc = scene({ skewed: false, carry: false });
  const e0 = place(sc, sc.base), p0 = handles(e0);
  const edge = pick(['e', 'w']), oe = edge === 'e' ? 'w' : 'e';
  const axis = sub(p0.e, p0.w), len = Math.hypot(...axis), u = scl(axis, 1 / len);
  const grab = add(p0[edge], [uni(-3, 3), uni(-3, 3)]), d = [uni(-80, 80), uni(-80, 80)];
  const along = dot(d, u) * (edge === 'e' ? 1 : -1);
  if (len + along < 0.3 * len) continue;                                  // would collapse: the clamp takes over
  const s = G.begin(e0.place, grab);
  const e1 = place(sc, G.scale(s, edge, add(grab, d)));
  note('scale-edge-exact', Math.abs(dist(handles(e1).e, handles(e1).w) - (len + along)) / len);
  note('scale-edge-exact-pivot', dist(handles(e1)[oe], p0[oe]));
}

// A scale never flips or collapses a layer
{
  const sc = scene({ skewed: false, carry: false }), e0 = place(sc, sc.base), p0 = handles(e0);
  const s = G.begin(e0.place, p0.se);
  const v = G.scale(s, 'se', p0.nw);                                      // drag the corner across the opposite one
  note('scale-no-flip', v.scale_x > 0 && v.scale_y > 0 && v.scale_x >= G.MIN_SCALE - 1e-9 ? 0 : 1);
}

// Values
{
  const v0 = { x: 10, y: 20, scale_x: 1, scale_y: 1, rotation: 0, skew_x: 0, skew_y: 0 };
  const same = G.changed(v0, { ...v0, x: 10.001, scale_x: 1.0002, rotation: 0.001 });
  const moved = G.changed(v0, { ...v0, x: 12.34567, scale_y: 1.23456, rotation: -0.4 });
  checks.changed = { same, moved };
}

// Shapes of a vector layer
{
  const hit = (s, x, y, r = 0) => Hit.shapeHit(s, 0, x, y, r, W, H);
  const rect = { type: 'rect', x: 100, y: 100, w: 200, h: 100, fill: '#fff' };
  const hollow = { type: 'rect', x: 100, y: 100, w: 200, h: 100, fill: null, stroke: '#fff', stroke_width: 10 };
  const disc = { type: 'ellipse', cx: 500, cy: 300, rx: 80, ry: 40, fill: '#fff' };
  const tri = { type: 'polygon', points: [[0, 0], [100, 0], [50, 100]], fill: '#fff' };
  const line = { type: 'line', points: [[0, 0], [200, 0]], stroke_width: 6 };
  const path = { type: 'path', commands: [['M', 0, 0], ['L', 100, 0], ['Q', 140, 50, 100, 100], ['L', 0, 100], ['Z']], fill: '#fff' };
  const wedge = { type: 'ellipse', cx: 0, cy: 0, rx: 10, ry: 10, fill: '#fff', keys: { cx: [{ f: 0, v: 0 }, { f: 10, v: 100 }] } };
  checks.shapes = {
    rect: [hit(rect, 150, 150), hit(rect, 99, 150), hit(rect, 99, 150, 3), hit(rect, 350, 150)],
    hollow: [hit(hollow, 200, 150), hit(hollow, 100, 150), hit(hollow, 200, 100)],
    ellipse: [hit(disc, 500, 300), hit(disc, 578, 300), hit(disc, 585, 300), hit(disc, 500, 345)],
    polygon: [hit(tri, 50, 40), hit(tri, 5, 80), hit(tri, 50, 130)],
    line: [hit(line, 100, 2), hit(line, 100, 12), hit(line, 100, 12, 10), hit(line, 230, 0)],
    path: [hit(path, 50, 50), hit(path, 110, 50), hit(path, 130, 50), hit(path, 50, 120)],   // the curve bulges out to x = 120
    keyed: [Hit.shapeHit(wedge, 0, 0, 0, 0, W, H), Hit.shapeHit(wedge, 10, 100, 0, 0, W, H), Hit.shapeHit(wedge, 10, 0, 0, 0, W, H)],
    visible: [Hit.shapesHit({ shapes: [{ ...rect, from: 5, to: 8 }] }, 4, 150, 150, 0, W, H), Hit.shapesHit({ shapes: [{ ...rect, from: 5, to: 8 }] }, 6, 150, 150, 0, W, H),
      Hit.shapesHit({ shapes: [{ ...rect, opacity: 0 }] }, 0, 150, 150, 0, W, H)],
  };
}

// The box around a vector layer's shapes (strokes included, only the shapes shown at that frame)
{
  const layer = { shapes: [
    { type: 'rect', x: 100, y: 100, w: 200, h: 100, fill: '#fff', stroke: '#000', stroke_width: 10 },
    { type: 'ellipse', cx: 500, cy: 300, rx: 80, ry: 40, fill: '#fff' },
    { type: 'polygon', points: [[0, 0], [100, 0], [50, 100]], from: 5, to: 8 },
    { type: 'rect', x: 0, y: 0, w: 5000, h: 5000, opacity: 0 }] };
  checks.bounds = { early: Hit.shapesBounds(layer, 0, W, H), late: Hit.shapesBounds(layer, 6, W, H), none: Hit.shapesBounds({ shapes: [] }, 0, W, H),
    glow: Hit.shapesBounds({ shapes: [{ type: 'glow', cx: 300, cy: 200, r: 50 }] }, 0, W, H),
    line: Hit.shapesBounds({ shapes: [{ type: 'line', points: [[0, 50], [100, 50]], stroke_width: 2 }] }, 0, W, H) };
}

// pickAll: topmost first, locked layers skipped
{
  const mk = (id, ok) => ({ id, hit: () => ok });
  const rep = { layers: [mk('bg', true), mk('mid', false), mk('top', true)] };
  checks.pick = {
    all: Hit.pickAll(rep, 0, 0).map((e) => e.id),
    top: Hit.pickAt(rep, 0, 0).id,
    skipped: Hit.pickAt(rep, 0, 0, 0, (e) => e.id === 'top').id,
    none: Hit.pickAt(rep, 0, 0, 0, () => true),
  };
}
process.stdout.write(JSON.stringify(checks));
"""


@unittest.skipUnless(NODE, "node is not installed")
class GizmoMathTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = dict(os.environ, WEB_JS=str(ROOT / "web" / "js"))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", SCRIPT], env=env,
                             capture_output=True, text=True, timeout=120)
        if run.returncode:
            raise AssertionError(f"node could not run the gizmo checks: {run.stderr.strip()[:1500]}")
        cls.js = json.loads(run.stdout)

    def worst(self, name):
        c = self.js[name]
        self.assertGreater(c["cases"], 100, name)
        return c["worst"]

    def test_the_gizmo_sits_where_the_layer_is_drawn(self):
        self.assertLess(self.worst("quad"), 1e-6)

    def test_move_travels_with_the_pointer_through_any_camera(self):
        self.assertLess(self.worst("move"), 1e-6)
        self.assertLess(self.worst("move-axis"), 1e-6)

    def test_corner_scale_keeps_the_opposite_corner_and_the_aspect(self):
        self.assertLess(self.worst("scale-corner-pivot"), 1e-6)
        self.assertLess(self.worst("scale-corner-uniform"), 1e-6)
        self.assertLess(self.worst("scale-corner-value"), 1e-9)
        self.assertLess(self.worst("scale-center-pivot"), 1e-6)

    def test_edge_scale_changes_one_axis_about_the_opposite_edge(self):
        self.assertLess(self.worst("scale-edge-pivot"), 1e-6)
        self.assertLess(self.worst("scale-edge-other-axis"), 1e-9)
        self.assertLess(self.worst("scale-edge-exact"), 1e-9)
        self.assertLess(self.worst("scale-edge-exact-pivot"), 1e-6)

    def test_scale_never_flips_or_collapses(self):
        self.assertEqual(self.js["scale-no-flip"]["worst"], 0)

    def test_rotate_turns_about_the_center_by_the_pointers_angle(self):
        self.assertLess(self.worst("rotate-center"), 1e-6)
        self.assertLess(self.worst("rotate-angle"), 1e-9)
        self.assertLess(self.worst("rotate-shape"), 1e-9)
        self.assertLess(self.worst("rotate-wind"), 1e-6)   # past half a revolution without jumping

    def test_skew_keeps_the_opposite_edge(self):
        self.assertLess(self.worst("skew-pivot"), 1e-6)
        self.assertLess(self.worst("skew-other-axis"), 1e-9)
        self.assertEqual(self.js["skew-limit"]["worst"], 0)

    def test_changed_values_are_tidied_and_noise_is_dropped(self):
        c = self.js["changed"]
        self.assertEqual(c["same"], [])
        self.assertEqual(c["moved"], [["x", 12.35], ["scale_y", 1.235], ["rotation", -0.4]])

    def test_shapes_are_hit_where_they_are_drawn(self):
        s = self.js["shapes"]
        self.assertEqual(s["rect"], [True, False, True, False])
        self.assertEqual(s["hollow"], [False, True, True])
        self.assertEqual(s["ellipse"], [True, True, False, False])
        self.assertEqual(s["polygon"], [True, False, False])
        self.assertEqual(s["line"], [True, False, True, False])
        self.assertEqual(s["path"], [True, True, False, False])
        self.assertEqual(s["keyed"], [True, True, False])
        self.assertEqual(s["visible"], [False, True, False])

    def test_a_vector_layers_box_hugs_its_shapes(self):
        b = self.js["bounds"]
        self.assertEqual(b["early"], [91, 91, 493, 253])               # rect with its stroke, the ellipse, and 4 px of air
        self.assertEqual(b["late"], [-4, -4, 588, 348])                # the polygon shows from frame 5; the invisible rect never counts
        self.assertIsNone(b["none"])
        self.assertEqual(b["glow"], [246, 146, 108, 108])
        self.assertEqual(b["line"], [-5, 45, 110, 10])                 # a flat line still gets a box, with its stroke and air

    def test_picking_takes_the_topmost_unlocked_layer(self):
        p = self.js["pick"]
        self.assertEqual((p["all"], p["top"], p["skipped"], p["none"]), (["top", "bg"], "top", "bg", None))


LOCK_SCRIPT = r"""
import { pathToFileURL } from 'node:url';
const url = pathToFileURL(`${process.env.WEB_JS}/layer-lock.js`).href;
const out = {};
const store = new Map();
globalThis.window = { addEventListener() {} };
globalThis.localStorage = { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)) };
{
  const L = await import(`${url}?plain`), seen = [];
  L.onLockChange((s, l, on) => seen.push([s, l, on]));
  out.before = L.isLocked('sht_1', 'lyr_1');
  L.setLocked('sht_1', 'lyr_1', true);
  out.locked = [L.isLocked('sht_1', 'lyr_1'), L.isLocked('sht_2', 'lyr_1'), L.isLocked('sht_1', 'lyr_2'), L.isLocked(null, 'lyr_1')];
  out.saved = JSON.parse(store.get('animator.layerlocks'));
  L.setLocked('sht_1', 'lyr_1', false);
  out.after = [L.isLocked('sht_1', 'lyr_1'), JSON.parse(store.get('animator.layerlocks'))];
  out.seen = seen;
}
store.set('animator.layerlocks', JSON.stringify({ 'sht_9/lyr_9': 1 }));
{
  const L = await import(`${url}?reload`);   // a fresh page reads what an earlier one saved
  out.reloaded = [L.isLocked('sht_9', 'lyr_9'), L.isLocked('sht_9', 'lyr_8')];
}
store.set('animator.layerlocks', '{not json');
{
  const L = await import(`${url}?broken`);
  out.broken = L.isLocked('sht_9', 'lyr_9');
}
globalThis.localStorage = { getItem() { throw new Error('storage is blocked'); }, setItem() { throw new Error('storage is blocked'); } };
{
  const L = await import(`${url}?blocked`);
  out.blocked = [L.isLocked('a', 'b')];
  L.setLocked('a', 'b', true);   // must not throw; the lock lasts until the page closes
  out.blocked.push(L.isLocked('a', 'b'));
}
process.stdout.write(JSON.stringify(out));
"""


@unittest.skipUnless(NODE, "node is not installed")
class LayerLockTest(unittest.TestCase):
    """web/js/layer-lock.js: locks live in the browser only, per shot and layer, and never break the page."""

    @classmethod
    def setUpClass(cls):
        env = dict(os.environ, WEB_JS=str(ROOT / "web" / "js"))
        run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", LOCK_SCRIPT], env=env,
                             capture_output=True, text=True, timeout=60)
        if run.returncode:
            raise AssertionError(f"node could not run the lock checks: {run.stderr.strip()[:1500]}")
        cls.js = json.loads(run.stdout)

    def test_a_lock_belongs_to_one_shot_and_one_layer(self):
        js = self.js
        self.assertFalse(js["before"])
        self.assertEqual(js["locked"], [True, False, False, False])
        self.assertEqual(js["saved"], {"sht_1/lyr_1": 1})
        self.assertEqual(js["after"], [False, {}])
        self.assertEqual(js["seen"], [["sht_1", "lyr_1", True], ["sht_1", "lyr_1", False]])

    def test_locks_survive_a_reload_and_bad_storage_is_harmless(self):
        js = self.js
        self.assertEqual(js["reloaded"], [True, False])
        self.assertFalse(js["broken"])                 # unreadable storage: nothing is locked
        self.assertEqual(js["blocked"], [False, True])  # blocked storage: the lock still holds for this page


if __name__ == "__main__":
    unittest.main()
