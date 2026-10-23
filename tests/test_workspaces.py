"""The design workspaces' browser code, checked offline: its table matches the server's, the body editor produces bodies the
server resolves exactly as the sliders showed them, and every web module parses and links (node, when it is installed)."""

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from animator import model, rig, server
from animator.studio import Studio, StudioError

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
JS = WEB / "js"
NODE = shutil.which("node")


def node(script: str, env: dict, stdin: str = "") -> str:
    run = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", script], input=stdin, capture_output=True,
                         text=True, env=dict(os.environ, **env), timeout=120)
    assert run.returncode == 0, run.stderr[:800]
    return run.stdout


@unittest.skipUnless(NODE, "node is not installed")
class WorkspaceTableTest(unittest.TestCase):
    """web/js/wsdata.js mirrors model.WORKSPACES (a kind belongs to exactly one design workspace; the Script desk, which may
    create every kind, is not one of them)."""

    def test_table_matches_the_server(self):
        out = json.loads(node(r"""
const W = await import(process.env.WSDATA);
process.stdout.write(JSON.stringify({ workspaces: W.WORKSPACES, order: W.ORDER, plan: W.PLAN_KINDS, body: W.BODY_KINDS,
  of: Object.fromEntries(['character','composite','outfit','accessory','prop','furniture','architecture','environment','style'].map((k) => [k, W.workspaceOfKind(k)])) }));
""", {"WSDATA": (JS / "wsdata.js").resolve().as_uri()}))
        self.assertEqual(set(out["workspaces"]), set(model.WORKSPACES))
        for name, kinds in model.WORKSPACES.items():
            self.assertEqual(out["workspaces"][name]["kinds"], list(kinds), name)
        self.assertEqual(len(set(out["order"])), len(out["order"]))
        self.assertTrue(set(out["order"]) <= set(model.WORKSPACES))
        for kind in model.KINDS:  # every kind a workspace offers opens in it; the unlisted one (style) opens nowhere
            owner = next(w for w, ks in model.WORKSPACES.items() if kind in ks and w not in model.DESKS)
            self.assertEqual(out["of"][kind], owner if owner in out["order"] else None, kind)
        for desk in model.DESKS:   # a desk is in the switcher and in the table, but owns no kind
            self.assertIn(desk, out["order"])
            self.assertTrue(out["workspaces"][desk]["desk"])
        self.assertEqual(sorted(out["body"]), sorted(k for k in model.KINDS if "body" in model.new_asset(k, "x")))
        self.assertTrue(set(out["plan"]) <= set(model.KINDS))

    def test_switcher_has_a_button_per_workspace(self):
        html = (WEB / "index.html").read_text("utf-8")
        buttons = re.findall(r'<button data-ws="(\w+)"', html)
        self.assertEqual(buttons[0], "studio")
        ws = json.loads(node("const W = await import(process.env.WSDATA); process.stdout.write(JSON.stringify(W.ORDER));",
                             {"WSDATA": (JS / "wsdata.js").resolve().as_uri()}))
        self.assertEqual(buttons[1:], ws)
        self.assertIn('<main id="design"', html)


@unittest.skipUnless(NODE, "node is not installed")
class BodyEditorModelTest(unittest.TestCase):
    """What the sliders show is what the server resolves; what is saved or previewed means exactly that."""

    SCRIPT = r"""
const M = await import(process.env.MODEL);
const spec = JSON.parse(await new Promise((ok) => { let s = ''; process.stdin.on('data', (c) => (s += c)); process.stdin.on('end', () => ok(s)); }));
const rigDoc = spec.rig;
let seed = spec.seed;
const rnd = () => { seed |= 0; seed = (seed + 0x6d2b79f5) | 0; let t = Math.imul(seed ^ (seed >>> 15), 1 | seed); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
const pick = (a) => a[Math.floor(rnd() * a.length)];
const val = () => (rnd() < 0.25 ? 1 : 0.2 + Math.round(rnd() * 46) * 0.05);   // often exactly the natural value
const presets = Object.keys(rigDoc.body_presets);
const out = [];
for (let n = 0; n < spec.cases; n++) {
  const body = M.normBody({ height_m: 0.5 + rnd() * 2, head_scale: 0.8 + rnd() });
  if (rnd() < 0.7) M.setPreset(body, pick(presets));
  for (let i = 0, k = 1 + Math.floor(rnd() * 9); i < k; i++) {
    const op = Math.floor(rnd() * 8);
    if (op === 0) M.setLength(rigDoc, body, pick(M.LENGTH_KEYS), val());
    else if (op === 1) M.setGirth(rigDoc, body, pick(M.GIRTH_KEYS), val());
    else if (op === 2) M.setLevel(rigDoc, body, Math.floor(rnd() * 4), val());
    else if (op === 3) M.setHead(rigDoc, body, Math.floor(rnd() * 3), val());
    else if (op === 4) M.setEars(rigDoc, body, rnd() < 0.5);
    else if (op === 5 && rnd() < 0.3) M.setPreset(body, rnd() < 0.5 ? '' : pick(presets));
    else if (op === 6 && rnd() < 0.2) M.resetShape(body);
    else M.setLength(rigDoc, body, pick(M.LENGTH_KEYS), M.lengthOf(rigDoc, body, 'torso')); // a no-op write must leave nothing behind
  }
  out.push({
    saved: M.toSaved(body), preview: M.toPreview(rigDoc, body),
    shown: { length: Object.fromEntries(M.LENGTH_KEYS.map((k) => [k, M.lengthOf(rigDoc, body, k)])), girth: Object.fromEntries(M.GIRTH_KEYS.map((k) => [k, M.girthOf(rigDoc, body, k)])),
             levels: M.levelsOf(rigDoc, body), head: M.headOf(rigDoc, body), ears: M.earsOf(rigDoc, body) },
  });
}
const joints = rigDoc.joints.map((j) => j.name);
const markers = M.usableMarkers([{ name: '  scar ', joint: 'head', at: [0.1, 'x', 0.2], size: 0, color: 'red' }, { name: '', joint: 'head' }, { name: 'tail', joint: 'tail' },
  { name: 'ring', joint: 'l_hand', at: [0, 0, 0.0204], size: 0.0121, color: '#FFD24D', normal: [0, 1, 0] }], joints);
process.stdout.write(JSON.stringify({ cases: out, markers, fresh: M.newMarker([{ name: 'Marker 1' }, { name: 'Marker 2' }]) }));
"""

    def run_cases(self, cases=60, seed=7):
        rig_json = json.loads(json.dumps(server._rig(None, {}, {}, {}, "user")))
        out = node(self.SCRIPT, {"MODEL": (JS / "ws-bodymodel.js").resolve().as_uri()}, json.dumps({"rig": rig_json, "cases": cases, "seed": seed}))
        return json.loads(out)

    def test_sliders_show_what_the_server_resolves(self):
        got = self.run_cases()
        self.assertEqual(len(got["cases"]), 60)
        for c in got["cases"]:
            saved = rig.check_body(c["saved"])                      # the server accepts what is saved
            shape = rig.body_shape(saved)
            for k, v in c["shown"]["length"].items():
                self.assertAlmostEqual(shape["length"][k], v, places=9, msg=(k, c["saved"]))
            for k, v in c["shown"]["girth"].items():
                self.assertAlmostEqual(shape["girth"][k], v, places=9, msg=(k, c["saved"]))
            for a, b in zip(shape["girth"]["torso"], c["shown"]["levels"]):
                self.assertAlmostEqual(a, b, places=9, msg=c["saved"])
            for a, b in zip(shape["head"], c["shown"]["head"]):
                self.assertAlmostEqual(a, b, places=9, msg=c["saved"])
            self.assertEqual(shape["ears"], c["shown"]["ears"], c["saved"])
            # only what differs from the shape is stored: no override equal to its preset's (or the human's) value
            base = rig.BODY_PRESETS.get(c["saved"].get("preset") or "", {})
            for k, v in (c["saved"].get("proportions") or {}).items():
                self.assertNotAlmostEqual(v, (base.get("proportions") or {}).get(k, 1.0), places=9, msg=(k, c["saved"]))

    def test_preview_means_the_same_as_saving(self):
        """The preview route merges its body into the saved one: keys the draft dropped must be sent empty, not left out."""
        old = {"height_m": 1.7, "head_scale": 1.0, "build": 1.0, "preset": "duck", "proportions": {"thigh": 0.4, "forearm": 2.0},
               "girth": {"leg": 2.0, "torso": [1.4, 2.6, 2.3, 1.2]}, "ears": False}
        for c in self.run_cases(cases=40, seed=3)["cases"]:
            merged = {**old, **rig.check_body(c["preview"])}
            want, got = rig.body_shape(rig.check_body(c["saved"])), rig.body_shape(merged)
            for k in rig.LENGTH_KEYS:
                self.assertAlmostEqual(want["length"][k], got["length"][k], places=9, msg=(k, c))
            for k in ("arm", "leg", "foot", "depth"):
                self.assertAlmostEqual(want["girth"][k], got["girth"][k], places=9, msg=(k, c))
            self.assertEqual(want["girth"]["torso"], got["girth"]["torso"], c)
            self.assertEqual(want["head"], got["head"], c)
            self.assertEqual(want["ears"], got["ears"], c)
            self.assertAlmostEqual(want["h"], got["h"], places=9)

    def test_markers_sent_are_markers_the_server_accepts(self):
        got = self.run_cases(cases=1)
        self.assertEqual([m["name"] for m in got["markers"]], ["scar", "ring"])     # no name or an unknown joint: left out
        checked = Studio._check_markers(got["markers"])
        self.assertEqual(checked[0]["at"], [0.1, 0.0, 0.2])
        self.assertGreater(checked[0]["size"], 0)                                   # a zero size becomes a visible one
        self.assertEqual(checked[0]["color"], "#ff00ff")                            # so does a color that is not #rrggbb
        self.assertEqual(checked[1]["normal"], [0.0, 1.0, 0.0])
        self.assertEqual(got["fresh"]["name"], "Marker 3")
        self.assertEqual(Studio._check_markers([got["fresh"]])[0]["joint"], "head")


@unittest.skipUnless(NODE, "node is not installed")
class WebModulesTest(unittest.TestCase):
    """Every module parses, and every name one module imports from another is exported there."""

    def test_modules_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            for f in sorted(JS.glob("*.js")):
                copy = Path(tmp) / f"{f.stem}.mjs"
                shutil.copy(f, copy)
                run = subprocess.run([NODE, "--check", str(copy)], capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, f"{f.name}: {run.stderr[:400]}")

    def test_imports_resolve_to_exports(self):
        exports = {}
        for f in JS.glob("*.js"):
            src = f.read_text("utf-8")
            names = set(re.findall(r"^export\s+(?:async\s+)?(?:function\*?|const|let|var|class)\s+([\w$]+)", src, re.M))
            for group in re.findall(r"^export\s*\{([^}]*)\}", src, re.M):
                names |= {n.split(" as ")[-1].strip() for n in group.split(",") if n.strip()}
            exports[f.name] = names
        for f in JS.glob("*.js"):
            src = f.read_text("utf-8")
            for names, mod in re.findall(r"import\s*\{([^}]*)\}\s*from\s*'\./([\w-]+\.js)'", src):
                self.assertIn(mod, exports, f"{f.name} imports ./{mod}, which does not exist")
                for n in (x.split(" as ")[0].strip() for x in names.split(",") if x.strip()):
                    self.assertIn(n, exports[mod], f"{f.name} imports {n} from ./{mod}, which does not export it")
            for mod in re.findall(r"import\s*\*\s*as\s+\w+\s+from\s*'\./([\w-]+\.js)'", src):
                self.assertIn(mod, exports, f"{f.name} imports ./{mod}, which does not exist")


if __name__ == "__main__":
    unittest.main()
