"""The desktop app (electron/): its files agree with each other, and its Node code passes tests/desktop without Electron
(a fake `electron`, a fake page, and a real paused studio where one is needed). Electron itself is never started."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "electron"
NODE = shutil.which("node")
SIZES = (16, 32, 48, 64, 128, 256, 512)


def desktop_entry():
    entry = {}
    for line in (APP / "animator.desktop").read_text().splitlines():
        if line and not line.startswith(("#", "[")):
            key, _, value = line.partition("=")
            entry[key] = value
    return entry


class PackagingFiles(unittest.TestCase):
    def test_package_json(self):
        pkg = json.loads((APP / "package.json").read_text())
        self.assertEqual((pkg["name"], pkg["productName"], pkg["main"], pkg["desktopName"]),
                         ("animator", "Animator", "main.cjs", "animator.desktop"))
        self.assertTrue(pkg["version"])
        self.assertFalse(pkg.get("dependencies") or pkg.get("devDependencies"), "no npm packages")
        self.assertTrue((APP / pkg["main"]).is_file())

    def test_desktop_entry_matches_the_window_class_and_the_icons(self):
        entry = desktop_entry()
        pkg = json.loads((APP / "package.json").read_text())
        self.assertEqual((entry["Name"], entry["GenericName"], entry["Exec"], entry["Icon"], entry["Terminal"]),
                         ("Animator", "Animation Studio", "animator %U", "animator", "false"))
        self.assertEqual(entry["Categories"], "Graphics;Video;AudioVideo;")
        # Electron gives the window class (WM_CLASS) desktopName without its suffix; main.cjs names the app the same.
        self.assertEqual(entry["StartupWMClass"], pkg["desktopName"].removesuffix(".desktop"))
        self.assertIn("app.setName('animator')", (APP / "main.cjs").read_text())
        validate = shutil.which("desktop-file-validate")
        if validate:
            done = subprocess.run([validate, str(APP / "animator.desktop")], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_icons(self):
        svg = ElementTree.fromstring((APP / "icons" / "animator.svg").read_text())   # well-formed, and an SVG
        self.assertTrue(svg.tag.endswith("}svg"), svg.tag)
        for size in SIZES:
            with Image.open(APP / "icons" / f"animator-{size}.png") as im:
                self.assertEqual((im.size, im.mode), ((size, size), "RGBA"), size)
                self.assertEqual(im.getpixel((0, 0))[3], 0, f"{size}: the corner is transparent")
                self.assertEqual(im.getpixel((size // 2, size // 2))[3], 255, f"{size}: the centre is drawn")
        self.assertTrue((APP / "icons" / "make_icons.py").is_file())

    def test_the_development_launcher_runs_electron_on_this_folder_asking_for_x11(self):
        script = APP / "run.sh"
        self.assertTrue(os.access(script, os.X_OK))
        self.assertIn('"${ELECTRON:-electron-44}" "$(dirname "$0")" "$@"', script.read_text())
        with tempfile.TemporaryDirectory() as tmp:   # an "Electron" that only says how it was started
            fake = Path(tmp) / "electron"
            fake.write_text('#!/bin/sh\necho "$@"\n')
            fake.chmod(0o755)

            def started(ozone=""):
                done = subprocess.run([str(script), "--extra"], capture_output=True, text=True, check=True,
                                      env={**os.environ, "ELECTRON": str(fake), "ANIMATOR_OZONE": ozone})
                return done.stdout.split()
            # Electron 38 and later take Wayland in a Wayland session unless the command line says otherwise.
            self.assertEqual(started(), [str(APP), "--ozone-platform=x11", "--extra"])
            self.assertEqual(started("wayland"), [str(APP), "--ozone-platform=wayland", "--extra"])
            self.assertEqual(started("auto"), [str(APP), "--extra"])

    def test_the_page_loads_the_bridge_only_inside_the_desktop_app(self):
        lines = [ln for ln in (ROOT / "web" / "js" / "app.js").read_text().splitlines() if "desktop.js" in ln]
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("if (window.animatorDesktop) import('./desktop.js')"), lines[0])


@unittest.skipUnless(NODE, "Node.js is not installed")
class NodeSide(unittest.TestCase):
    def test_syntax(self):
        files = [*sorted(APP.glob("*.cjs")), *sorted((ROOT / "tests" / "desktop").glob("*.cjs"))]
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("desktop.js", "app.js"):   # ES modules in .js files: check them as .mjs
                copy = Path(tmp) / (name[:-3] + ".mjs")
                shutil.copy(ROOT / "web" / "js" / name, copy)
                files.append(copy)
            for path in files:
                done = subprocess.run([NODE, "--check", str(path)], capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, f"{path}\n{done.stderr}")

    def test_node_tests(self):
        files = sorted((ROOT / "tests" / "desktop").glob("*.test.cjs"))
        self.assertGreaterEqual(len(files), 5)
        env = {**os.environ, "ANIMATOR_PYTHON": sys.executable}
        done = subprocess.run([NODE, "--test", *map(str, files)], capture_output=True, text=True, env=env, cwd=ROOT, timeout=300)
        self.assertEqual(done.returncode, 0, done.stdout[-6000:] + done.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
