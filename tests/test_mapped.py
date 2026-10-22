"""Camera-mapped plates, carry and recasting (docs/design.md "Carry", "Camera-mapped plates"). Offline: no model turns."""

import math
import tempfile
import unittest

import numpy as np
from PIL import Image

from animator import compose, model, rig, server
from animator.studio import StudioError


def _shot(s, seconds=2):
    p = s.create_project("P")
    return s.create_shot(p["id"], "S", "Bob runs at the lens", seconds=seconds)


def _plate(w=1536, h=1024):
    """A plate with a diagonal gradient and a grid, so any misplacement shows."""
    y, x = np.mgrid[0:h, 0:w]
    px = np.zeros((h, w, 4), np.uint8)
    px[..., 0] = (x * 255 // w).astype(np.uint8)
    px[..., 1] = (y * 255 // h).astype(np.uint8)
    px[..., 2] = np.where((x // 64 + y // 64) % 2 == 0, 200, 40).astype(np.uint8)
    px[..., 3] = 255
    return Image.fromarray(px, "RGBA")


class PlateMathTest(unittest.TestCase):
    def test_same_camera_maps_the_window(self):
        cam = {"pos": [0, 0.5, 0], "target": [0.3, 1.2, -6], "fov": 52, "roll": 0.0}
        win = [-170.0, -224.0, 2363.0, 1575.0]
        H = compose.plate_homography({"camera": cam}, win, 1536, 1024, cam, 1920, 1080)
        for x, y in ((0, 0), (1920, 1080), (960, 540), (13.5, 900.25)):
            q = H @ [x, y, 1]
            self.assertAlmostEqual(q[0] / q[2], (x - win[0]) * 1536 / win[2], places=6)
            self.assertAlmostEqual(q[1] / q[2], (y - win[1]) * 1024 / win[3], places=6)

    def test_world_points_stay_put_while_the_camera_turns(self):
        plate_cam = {"pos": [0, 0.5, 0], "target": [0, 1.0, -6], "fov": 50, "roll": 0.0}
        win = [-300.0, -400.0, 2520.0, 1680.0]
        proj = {"camera": plate_cam}
        for target, roll, fov in (([1, 2.5, -6], 8, 60), ([-2, 4, -5], -12, 35), ([0.5, 9, -1], 30, 70)):
            cam = {"pos": [0, 0.5, 0], "target": target, "fov": fov, "roll": roll}
            H = compose.plate_homography(proj, win, 1536, 1024, cam, 1920, 1080)
            for P in ([3, 4, -20], [-1, 0.2, -9], [0.4, 6, -7]):
                sx, sy, z = rig.project(cam, P, 1920, 1080)
                px, py, pz = rig.project(plate_cam, P, 1920, 1080)
                if sx is None or px is None:
                    continue
                q = H @ [sx, sy, 1]
                self.assertGreater(q[2], 0)
                self.assertAlmostEqual(q[0] / q[2], (px - win[0]) * 1536 / win[2], places=5)
                self.assertAlmostEqual(q[1] / q[2], (py - win[1]) * 1024 / win[3], places=5)

    def test_card_at_a_depth_gives_parallax(self):
        """A plate on a card D meters away: points on the card stay put while the camera travels."""
        plate_cam = {"pos": [0, 1, 0], "target": [0, 1, -10], "fov": 40, "roll": 0.0}
        proj, win, D = {"camera": plate_cam, "depth": 10.0}, [0.0, 0.0, 1920.0, 1080.0], 10.0
        cam = {"pos": [1.5, 1.4, -2], "target": [0.5, 1.2, -10], "fov": 45, "roll": 4}
        H = compose.plate_homography(proj, win, 1920, 1080, cam, 1920, 1080)
        for P in ([2, 3, -10], [-3, 0.5, -10], [0, 1, -10]):  # on the card plane z = -10
            sx, sy, _ = rig.project(cam, P, 1920, 1080)
            px, py, _ = rig.project(plate_cam, P, 1920, 1080)
            q = H @ [sx, sy, 1]
            self.assertAlmostEqual(q[0] / q[2], px, places=4)
            self.assertAlmostEqual(q[1] / q[2], py, places=4)
        # A camera that has passed through the card sees nothing of it.
        behind = {"pos": [0, 1, -12], "target": [0, 1, -20], "fov": 45}
        self.assertIsNone(compose.plate_homography(proj, win, 1920, 1080, behind, 1920, 1080))

    def test_looking_away_shows_nothing(self):
        plate_cam = {"pos": [0, 0.5, 0], "target": [0, 0.5, -5], "fov": 50}
        img = compose._premultiplied(_plate(256, 128))
        cam = {"pos": [0, 0.5, 0], "target": [0, 0.5, 5], "fov": 50}  # turned around
        H = compose.plate_homography({"camera": plate_cam}, [0, 0, 1920, 1080], 256, 128, cam, 1920, 1080)
        self.assertIsNone(compose._perspective(img, H @ np.diag([1920 / 320, 1080 / 180, 1]), 320, 180))
        # Turned 60 degrees: part of the frame still sees the plate, the rest (looking past its edge) is clear.
        cam = {"pos": [0, 0.5, 0], "target": [math.sin(1.05) * 5, 0.5, -math.cos(1.05) * 5], "fov": 50}
        H = compose.plate_homography({"camera": plate_cam}, [-1000, 0, 3920, 1080], 256, 128, cam, 1920, 1080)
        px = compose._perspective(img, H @ np.diag([1920 / 320, 1080 / 180, 1]), 320, 180)
        self.assertIsNotNone(px)
        self.assertGreater(px[90, 5, 3], 200)    # left edge still on the plate
        self.assertEqual(px[90, 315, 3], 0)      # right edge looks past it

    def test_feather_fades_the_border(self):
        img = compose._premultiplied(_plate(200, 100))
        f = np.asarray(compose.feathered(img, 0.1))
        self.assertLess(f[0, 100, 3], 10)
        self.assertLess(f[50, 0, 3], 10)
        self.assertEqual(f[50, 100, 3], 255)


class MappedStudioTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.s = server.build(self.tmp.name, start_engine=False)

    def tearDown(self):
        self.s.engine.stop()
        self.tmp.cleanup()

    def _tracking_shot(self):
        s = self.s
        bob = s.create_asset("character", "Bob", "courier")
        shot = _shot(s)
        cast = s.add_cast(shot["id"], bob["id"], pos=[0.3, 0, -12])
        s.walk(shot["id"], cast["id"], 0, 40, [0.3, -3], run=True)
        s.set_camera3d_key(shot["id"], 0, pos=[0, 0.5, 0], fov=52, look_at={"cast_id": cast["id"], "joint": "chest"})
        s.set_camera3d_key(shot["id"], 40, pos=[0, 0.5, 0], fov=60, roll=-6,
                           look_at={"cast_id": cast["id"], "joint": "chest"})
        return s.shot(shot["id"]), cast

    def test_mapped_plate_request_freeze_and_approve(self):
        s = self.s
        shot, cast = self._tracking_shot()
        with self.assertRaises(StudioError):
            s.request_background(shot["id"], cover=[0, 30])  # cover needs mapped
        with self.assertRaises(StudioError):  # a sweep that turns right around cannot be one plate
            s.set_camera3d_key(shot["id"], 47, pos=[0, 0.5, 0], target=[0, 0.5, 6], look_at=False)
            s.request_background(shot["id"], mapped=True, frame=10, cover=[0, 47])
        s.delete_camera_key(shot["id"], "3d", 47)
        job = s.request_background(shot["id"], mapped=True, frame=20, cover=[0, 40], name="BG ahead")
        frozen = s.freeze(s._get("jobs", job["id"]))
        self.assertEqual(frozen["projection"]["camera"]["roll"], 0.0)  # painted level; the mapping re-applies roll
        self.assertIn("Camera: a low camera", frozen["prompt"])
        shot = s.shot(shot["id"])
        W, H = shot["width"], shot["height"]
        win = frozen["placement"]
        cam_p = frozen["projection"]["camera"]
        for f in (0, 20, 40):  # every covered frame lies inside the plate's window
            Hm = compose.plate_homography({"camera": cam_p}, [0, 0, W, H], W, H, rig.camera_at(shot, f), W, H)
            q = Hm @ np.array([[0, W, W, 0], [0, 0, H, H], [1, 1, 1, 1]], float)
            xs, ys = q[0] / q[2], q[1] / q[2]
            self.assertTrue((xs >= win[0]).all() and (xs <= win[0] + win[2]).all())
            self.assertTrue((ys >= win[1]).all() and (ys <= win[1] + win[3]).all())
        # Approving pins the plate in the world; renders through the moving camera are covered edge to edge.
        size = frozen["size"]
        blob = s.store.put_blob_image(_plate(*size))
        j = s._get("jobs", job["id"])
        s.set_job(j, "review", frozen=frozen, result={"blob": blob})
        s.approve(job["id"])
        layer = next(l for l in s.shot(shot["id"])["layers"] if l["name"] == "BG ahead")
        self.assertEqual(layer["projection"]["camera"], cam_p)
        shot = s.shot(shot["id"])
        for f in (0, 20, 40):
            px = np.asarray(compose.render_frame(s.store, shot, f, "final", (192, 108)))
            self.assertGreater(px.min(axis=2).max(), 0)
            self.assertTrue((px.max(axis=2) > 0).all(), f"frame {f} has holes")
        # At the painting frame (with its roll removed) the plate lands exactly on its window.
        flat = {**shot, "camera3d": {"keys": [{"f": 0, **cam_p}]}}
        a = np.asarray(compose.render_frame(s.store, flat, 0, "final", (480, 270)), np.float32)
        ref = _plate(*size).convert("RGB").transform(
            (480, 270), Image.AFFINE, (size[0] / win[2] * W / 480, 0, -win[0] * size[0] / win[2],
                                       0, size[1] / win[3] * H / 270, -win[1] * size[1] / win[3]), Image.BICUBIC)
        diff = np.abs(a - np.asarray(ref, np.float32))[8:-8, 8:-8]
        self.assertLess(diff.mean(), 3.0)

    def test_new_plates_continue_the_approved_ones(self):
        s = self.s
        shot, cast = self._tracking_shot()
        job = s.request_background(shot["id"], mapped=True, frame=10, cover=[0, 20], name="A")
        frozen = s.freeze(s._get("jobs", job["id"]))
        s.set_job(s._get("jobs", job["id"]), "review", frozen=frozen,
                  result={"blob": s.store.put_blob_image(_plate(*frozen["size"]))})
        s.approve(job["id"])
        nxt = s.request_background(shot["id"], mapped=True, frame=30, cover=[21, 40], name="B")
        labels = [i["label"] for i in s.freeze(s._get("jobs", nxt["id"]))["images"]]
        self.assertTrue(any(l.startswith("ALREADY PAINTED") for l in labels))

    def test_layout_stands_in_only_without_pictures(self):
        s = self.s
        shot, cast = self._tracking_shot()
        s.add_layer(shot["id"], "background", "Empty plate")
        shot = s.shot(shot["id"])
        bg = [l for l in shot["layers"] if l["kind"] == "background"]
        self.assertIsNotNone(compose._source(s.store, shot, bg[1], 0, "animatic", 0.1, {}))
        bg[0]["blob"] = s.store.put_blob_image(_plate(64, 36))
        self.assertIsNone(compose._source(s.store, shot, bg[1], 0, "animatic", 0.1, {}))


class CarryTest(unittest.TestCase):
    def test_carry_follows_pelvis_and_neck(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(tmp, start_engine=False)
            bob = s.create_asset("character", "Bob", "courier")
            shot = _shot(s)
            cast = s.add_cast(shot["id"], bob["id"], pos=[-1, 0, 0])
            s.walk(shot["id"], cast["id"], 0, 24, [1.5, 0])
            shot = s.shot(shot["id"])
            member = shot["cast"][0]
            self.assertTrue(np.allclose(compose.carry_matrix(shot, member, 6, 6), np.eye(3)))
            C = compose.carry_matrix(shot, member, 6, 9)
            W, H = shot["width"], shot["height"]

            def torso(f):
                w = rig.solve(rig.evaluate(member["keys"], f), member["body"])
                c = [(w["pelvis"]["pos"][i] + w["neck"]["pos"][i]) / 2 for i in range(3)]
                cam = rig.camera_at(shot, f)
                x, y, z = rig.project(cam, c, W, H)
                return x, y, rig.pixels_per_meter(cam, z, H)

            (x0, y0, p0), (x1, y1, p1) = torso(6), torso(9)
            q = C @ [x0, y0, 1]  # the torso center lands where the rig's is
            self.assertAlmostEqual(q[0], x1, places=6)
            self.assertAlmostEqual(q[1], y1, places=6)
            self.assertAlmostEqual(math.sqrt(abs(np.linalg.det(C[:2, :2]))), p1 / p0, places=6)  # scale = perspective
            # A held drawing on a carry layer moves with the rig; without carry it stays at its window.
            layer = next(l for l in shot["layers"] if l["kind"] == "cel")
            blob = s.store.put_blob_image(Image.new("RGBA", (64, 128), (255, 0, 0, 255)))
            box = rig.screen_bounds(shot, member, 6, W, H)
            d = s._new_drawing(shot, layer, 6, "key")
            d.update({"blob": blob, "status": "approved", "placement": [box[0], box[1], box[2] - box[0], box[3] - box[1]]})
            s.store.put("drawings", d)

            def red_center(sh, f):
                px = np.asarray(compose.render_frame(s.store, sh, f, "final", (480, 270)), np.int32)
                ys, xs = np.nonzero((px[..., 0] > 128) & (px[..., 1] < 60))
                return xs.mean() * W / 480

            still = red_center(shot, 6)
            self.assertAlmostEqual(red_center(shot, 11), still, delta=1)
            s.update_layer(shot["id"], layer["id"], {"carry": True})
            shot = s.shot(shot["id"])
            moved = red_center(shot, 11) - still
            self.assertAlmostEqual(moved, torso(11)[0] - torso(6)[0], delta=6)
            s.engine.stop()


class RegistrationTest(unittest.TestCase):
    def _figure(self, size, box):
        img = Image.new("RGBA", size, (0, 0, 0, 0))
        from PIL import ImageDraw
        ImageDraw.Draw(img).rectangle(box, fill=(200, 60, 40, 255))
        return img

    def test_overlap_places_and_canvas_grows_instead_of_clipping(self):
        from animator import imaging
        rig_mask = self._figure((400, 600), (300, 100, 390, 500)).getchannel("A")  # the rig stands at the right
        drawn = self._figure((400, 600), (40, 120, 130, 520))                      # drawn too far left
        target = imaging.silhouette(rig_mask)
        target["grounded"] = True
        out, info = imaging.register(drawn, target, mask=rig_mask)
        self.assertTrue(info["by"].startswith("overlap"))
        self.assertAlmostEqual(info["dx"], 260, delta=6)
        self.assertNotIn("pad", info)
        # The same body with an arm flung out to the right would leave the canvas: the canvas grows instead.
        drawn = self._figure((400, 600), (40, 120, 130, 520))
        from PIL import ImageDraw
        ImageDraw.Draw(drawn).rectangle((130, 200, 260, 240), fill=(200, 60, 40, 255))
        out, info = imaging.register(drawn, target, mask=rig_mask)
        self.assertAlmostEqual(info["dx"], 260, delta=6)
        self.assertIn("pad", info)
        self.assertGreater(out.width, 400)
        a = np.asarray(out.getchannel("A"))
        self.assertEqual(int(a[:, -1].max()), 0)
        self.assertEqual(int(a[:, 0].max()), 0)

    def test_grounded_keeps_the_feet_on_the_floor(self):
        from animator import imaging
        rig_mask = self._figure((400, 600), (150, 100, 250, 500)).getchannel("A")
        drawn = self._figure((400, 600), (150, 60, 250, 420))  # floats 80 px above the floor
        target = imaging.silhouette(rig_mask)
        for grounded in (True, False):
            out, info = imaging.register(drawn, {**target, "grounded": grounded}, mask=rig_mask)
            bottom = imaging.silhouette(out.getchannel("A"))["bottom"]
            self.assertAlmostEqual(bottom, target["bottom"], delta=6)

    def test_reregister_conforms_approved_drawings_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(tmp, start_engine=False)
            bob = s.create_asset("character", "Bob", "courier")
            shot = _shot(s)
            cast = s.add_cast(shot["id"], bob["id"])
            shot = s.shot(shot["id"])
            member, layer = shot["cast"][0], next(l for l in shot["layers"] if l["kind"] == "cel")
            window, size = s.cel_window(shot, member, 0)
            raw = Image.new("RGBA", tuple(size), (0, 0, 0, 0))
            from PIL import ImageDraw
            ImageDraw.Draw(raw).rectangle((80, 300, 380, 1300), fill=(30, 60, 200, 255))
            raw_blob = s.store.put_blob_image(raw)
            job = s._new_job("key", "user", shot_id=shot["id"], layer_id=layer["id"], frame=0, title="k0")
            job.update({"status": "approved", "frozen": {"placement": window, "size": list(size)},
                        "result": {"blob": raw_blob, "raw_blob": raw_blob}})
            s.store.put("jobs", job)
            d = s._new_drawing(shot, layer, 0, "key")
            d.update({"blob": raw_blob, "status": "approved", "approved_job": job["id"], "placement": window})
            s.store.put("drawings", d)
            r = s.reregister(shot["id"], layer["id"])
            self.assertEqual([x["frame"] for x in r["drawings"]], [0])
            d = s._get("drawings", d["id"])
            self.assertNotEqual(d["blob"], raw_blob)
            self.assertEqual(d["history"][-1]["blob"], raw_blob)
            self.assertIn("scale", d["registration"])
            # Re-staged: the character moves; refit follows it, and a later plain re-registration keeps the new window.
            s.set_pose_key(shot["id"], cast["id"], 0, root={"pos": [1.2, 0, 0]})
            s.reregister(shot["id"], layer["id"], refit=True)
            moved = s._get("drawings", d["id"])["placement"]
            self.assertGreater(moved[0], window[0] + 50)
            s.reregister(shot["id"], layer["id"])
            again = s._get("drawings", d["id"])["placement"]
            self.assertAlmostEqual(again[0], moved[0], delta=2)
            s.engine.stop()


class RigAndKeysTest(unittest.TestCase):
    def test_runs_plant_a_foot(self):
        # A walk always has a sole on the floor; a run touches down between flights; neither goes through the floor.
        for run in (True, False):
            keys = rig.walk_keys(0, 48, [0, -8 if run else -2.5], [0.5, 0], 1.75, run=run)
            lows = [rig.lowest_point(rig.evaluate(keys, f), {"height_m": 1.75}) for f in range(49)]
            self.assertGreater(min(lows), -0.005)
            if run:
                self.assertGreater(max(lows), 0.01)
            else:
                self.assertLess(max(lows), 0.005)

    def test_whole_transform_tracks_in_one_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(tmp, start_engine=False)
            shot = _shot(s)
            l = s.add_layer(shot["id"], "image", "Dust")
            keys = {"x": [{"f": 10, "v": 5}, {"f": 2, "v": 1, "ease": "linear"}], "opacity": [{"f": 0, "v": 0}]}
            l = s.update_layer(shot["id"], l["id"], {"transform": {"base": {"y": 3}, "keys": keys}})
            self.assertEqual([k["f"] for k in l["transform"]["keys"]["x"]], [2, 10])
            self.assertEqual(l["transform"]["base"]["y"], 3.0)
            with self.assertRaises(StudioError):
                s.update_layer(shot["id"], l["id"], {"transform": {"keys": {"wobble": []}}})
            s.engine.stop()


class RecastTest(unittest.TestCase):
    def test_recast_keeps_the_animation(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(tmp, start_engine=False)
            bob = s.create_asset("character", "Bob", "courier")
            uni = s.create_asset("outfit", "Uniform", "navy")
            comp = s.create_composite("Bob in Uniform", bob["id"], [uni["id"]], request_sheet=False)
            shot = _shot(s)
            cast = s.add_cast(shot["id"], bob["id"])
            s.apply_preset(shot["id"], cast["id"], 12, "wave_right")
            before = s.shot(shot["id"])["cast"][0]
            m = s.update_cast(shot["id"], cast["id"], {"asset_id": comp["id"], "name": "Bob (dressed)"})
            self.assertEqual(m["asset_id"], comp["id"])
            self.assertEqual(m["keys"], before["keys"])
            self.assertEqual(m["layer_id"], before["layer_id"])
            layer = next(l for l in s.shot(shot["id"])["layers"] if l["id"] == m["layer_id"])
            self.assertEqual(layer["name"], "Bob (dressed)")
            with self.assertRaises(StudioError):
                s.update_cast(shot["id"], cast["id"], {"asset_id": uni["id"]})
            with self.assertRaises(StudioError):
                s.update_cast(shot["id"], cast["id"], {"keys": []})
            s.engine.stop()


if __name__ == "__main__":
    unittest.main()


class PlatePlanTest(unittest.TestCase):
    def test_plan_and_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(tmp, start_engine=False)
            shot = _shot(s, seconds=3)
            # A camera that turns a full half circle: no single plate can cover it.
            s.set_camera3d_key(shot["id"], 0, pos=[0, 1.5, 0], target=[0, 1.5, -5], fov=50, ease="linear")
            s.set_camera3d_key(shot["id"], 36, pos=[0, 1.5, 0], target=[5, 1.5, 0], fov=50, ease="linear")
            s.set_camera3d_key(shot["id"], 71, pos=[0, 1.5, 0], target=[0, 1.5, 5], fov=50)
            plan = s.plan_plates(shot["id"], 0, 71, 0.3)
            self.assertGreater(len(plan), 1)
            self.assertEqual(plan[0]["cover"][0], 0)
            self.assertEqual(plan[-1]["cover"][1], 71)
            for a, b in zip(plan, plan[1:]):
                self.assertEqual(a["cover"][1], b["cover"][0])
            out = s.paint_plates(shot["id"], 0, 71, "BG", "a street", 0.3, start="middle")["plates"]
            self.assertEqual(len(out), len(plan))
            jobs = {j["layer_id"]: s._get("jobs", j["job"]) for j in out}
            heads = [j for j in jobs.values() if not any("plate" in d for d in j["deps"])]
            self.assertEqual(len(heads), 1)  # one start plate; every other one waits for a neighbor
            self.assertEqual(s.deps_state(next(j for j in jobs.values() if j["deps"])), "waiting")
            names = [l["name"] for l in s.shot(shot["id"])["layers"] if l["kind"] == "background"]
            self.assertTrue(all(n in names for n in (o["name"] for o in out)))
            s.engine.stop()


class RegisterBestTest(unittest.TestCase):
    def test_cut_off_rig_is_not_matched_to_its_visible_part(self):
        from animator import imaging
        from PIL import ImageDraw
        drawn = Image.new("RGBA", (400, 600), (0, 0, 0, 0))
        ImageDraw.Draw(drawn).rectangle((150, 100, 250, 599), fill=(200, 60, 40, 255))
        whole = Image.new("L", (400, 600), 0)
        ImageDraw.Draw(whole).rectangle((150, 80, 250, 599), fill=255)       # runs off the bottom of the canvas
        visible = Image.new("L", (400, 600), 0)
        ImageDraw.Draw(visible).rectangle((150, 80, 250, 300), fill=255)     # what a counter leaves visible
        out, info = imaging.register_best(drawn, [(imaging.silhouette(whole), whole), (imaging.silhouette(visible), visible)])
        self.assertEqual(info["by"], "edge bottom")    # anchored on the cut edge, against the whole rig
        self.assertAlmostEqual(info["scale"], 1.0, delta=0.08)

    def test_cut_off_rig_scale_is_recovered_about_the_cut_edge(self):
        from animator import imaging
        from PIL import ImageDraw
        W, H = 400, 600
        rig = Image.new("L", (W, H), 0)
        d = ImageDraw.Draw(rig)
        d.ellipse((170, 120, 230, 180), fill=255)
        d.rectangle((150, 180, 250, 599), fill=255)
        d.rectangle((110, 200, 150, 380), fill=255)
        big = rig.resize((int(W * 1.4), int(H * 1.4)))
        drawn = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        drawn.paste(Image.new("RGBA", big.size, (200, 60, 40, 255)), (40 - int(0.4 * W / 2), H - big.height), big)
        out, info = imaging.register(drawn, imaging.silhouette(rig), mask=rig)
        self.assertAlmostEqual(info["scale"], 1 / 1.4, delta=0.04)
        a, b = np.asarray(out.getchannel("A")) > 128, np.asarray(rig) > 128
        self.assertGreater((a & b).sum() / (a | b).sum(), 0.85)
        self.assertEqual(int(np.asarray(out.getchannel("A"))[-1].max()), 255)  # still cut at the bottom edge


class FillMotionTest(unittest.TestCase):
    def test_moving_rig_gets_twos_and_a_still_one_holds(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(tmp, start_engine=False)
            bob = s.create_asset("character", "Bob", "courier")
            shot = _shot(s, seconds=2)
            cast = s.add_cast(shot["id"], bob["id"], pos=[-1.5, 0, 0])
            s.walk(shot["id"], cast["id"], 0, 24, [1.5, 0])          # walks for a second, then stands still
            shot = s.shot(shot["id"])
            layer = next(l for l in shot["layers"] if l["kind"] == "cel")
            from animator import qa
            member = shot["cast"][0]
            need = qa.needed_frames(s.store, shot, layer, member, 0.03, extra=[0], every=2)
            moving = [f for f in need if f <= 24]
            self.assertTrue(all(b - a <= 2 for a, b in zip([0] + moving, moving)), moving)
            self.assertLessEqual(len([f for f in need if f > 28]), 1)  # still: held
            s.engine.stop()


class ReachAndClearTest(unittest.TestCase):
    def test_reach_puts_the_wrist_on_the_target(self):
        body = {"height_m": 1.5, "head_scale": 1.0, "build": 0.95}
        pose = {"root": {"pos": [0, 0, 0], "yaw": -24}, "joints": dict(rig.preset("stand")["joints"])}
        for target in ([-0.3, 1.1, 0.3], [0.25, 1.3, 0.35], [-0.35, 0.95, 0.15]):
            arm = rig.reach(pose, body, "r" if target[0] < 0 else "l", target)
            side = "r" if target[0] < 0 else "l"
            w = rig.solve({**pose, "joints": {**pose["joints"], **arm}}, body)[f"{side}_wrist"]["pos"]
            self.assertLess(math.dist(w, target), 0.02, (target, arm))

    def test_reach_puts_a_foot_on_the_floor(self):
        body = {"height_m": 1.5, "head_scale": 1.0, "build": 0.95}
        joints = {**rig.preset("stand")["joints"], "l_hip": [110, 0, 10], "l_knee": [120, 0, 0]}
        pose = {"root": {"pos": [0, -0.6, 0], "yaw": 0}, "joints": joints}
        hip = rig.solve(pose, body)["l_hip"]["pos"]
        target = [hip[0] + 0.04, 0.08, hip[2] + 0.3]
        leg = rig.reach(pose, body, "l", target, joint="ankle")
        self.assertEqual(set(leg), {"l_hip", "l_knee"})
        a = rig.solve({**pose, "joints": {**joints, **leg}}, body)["l_ankle"]["pos"]
        self.assertLess(math.dist(a, target), 0.02)

    def test_fill_motion_keys_sparsely_and_clear_drawings(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(tmp, start_engine=False)
            bob = s.create_asset("character", "Bob", "courier")
            shot = _shot(s, seconds=2)
            cast = s.add_cast(shot["id"], bob["id"], pos=[-1.5, 0, 0])
            s.walk(shot["id"], cast["id"], 0, 47, [1.5, 0])
            layer = next(l for l in s.shot(shot["id"])["layers"] if l["kind"] == "cel")
            s.request_key(shot["id"], layer["id"], 20)
            r = s.fill_motion(shot["id"], layer["id"], bound=0.03, every=2, key_every=8)
            jobs = [s.store.get("jobs", j) for j in r["jobs"]]
            keys = sorted(j["frame"] for j in jobs if j.get("review_class") == "key")
            tweens = [j for j in jobs if j.get("review_class") == "inbetween"]
            self.assertTrue(tweens, keys)
            spaced = sorted(keys[:-1] + [20])  # the planned key at 20 seeds the run after it
            self.assertTrue(all(b - a >= 4 for a, b in zip(spaced, spaced[1:])), keys)
            self.assertTrue(all(b - a >= 8 for a, b in zip(spaced, spaced[1:]) if a >= 20), keys)
            self.assertEqual(keys[-1], max(r["frames"]))   # the run's end is a key: nothing to in-between toward
            self.assertEqual(keys[0], min(r["frames"]))
            # Clearing takes the drawings off the x-sheet (except kept frames) and cancels their jobs.
            out = s.clear_drawings(shot["id"], layer["id"], keep=[20])
            self.assertIn(keys[0], out["removed"])
            left = [d["frame"] for d in s.drawings(shot["id"], layer["id"])]
            self.assertEqual(left, [20])
            self.assertTrue(all(s.store.get("jobs", j["id"])["status"] == "cancelled" for j in jobs))
            s.engine.stop()


class PartLayerTest(unittest.TestCase):
    def test_head_layer_animates_a_turn_over_a_held_body(self):
        from animator import qa
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(tmp, start_engine=False)
            bob = s.create_asset("character", "Bob", "courier")
            shot = _shot(s, seconds=2)
            cast = s.add_cast(shot["id"], bob["id"])
            s.set_pose_key(shot["id"], cast["id"], 12, joints={"neck": [0, 40, 0], "head": [0, 25, 0]})
            head = s.add_part_layer(shot["id"], cast["id"])
            sh = s.shot(shot["id"])
            body = next(l for l in sh["layers"] if l["id"] == cast["layer_id"])
            self.assertEqual((head["part"], body["part"]), ("head", "body"))
            self.assertEqual(sh["layers"].index(body) + 1, [l["id"] for l in sh["layers"]].index(head["id"]))
            member = sh["cast"][0]
            hw, _ = s.cel_window(sh, member, 0, part="head")
            bw, _ = s.cel_window(sh, member, 0, part="body")
            self.assertLess(hw[3], 0.5 * bw[3])  # the head canvas is a small window around the head
            hl = next(l for l in sh["layers"] if l["id"] == head["id"])
            self.assertTrue(qa.needed_frames(s.store, sh, hl, member, 0.03, extra=[0], every=2))   # the turn is drawn
            self.assertFalse(qa.needed_frames(s.store, sh, body, member, 0.03, extra=[0], every=2))  # the body holds
            s.engine.stop()


class FillChainTest(unittest.TestCase):
    def test_runs_get_one_key_drawn_from_the_neighbour_then_midpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(tmp, start_engine=False)
            bob = s.create_asset("character", "Bob", "courier")
            shot = _shot(s, seconds=2)
            cast = s.add_cast(shot["id"], bob["id"], pos=[-1.5, 0, 0])
            s.walk(shot["id"], cast["id"], 0, 47, [1.5, 0])
            layer = next(l for l in s.shot(shot["id"])["layers"] if l["kind"] == "cel")
            anchor = s.request_key(shot["id"], layer["id"], 20)
            r = s.fill_motion(shot["id"], layer["id"], bound=0.03, every=2)
            jobs = [s.store.get("jobs", j) for j in r["jobs"]]
            keys = {j["frame"]: j for j in jobs if j["type"] == "key"}
            self.assertEqual(sorted(keys), [min(r["frames"]), max(r["frames"])])  # only the runs' far ends
            for k in keys.values():  # each waits for the planned drawing at 20 and is drawn from it
                self.assertIn({"drawing": anchor["drawing_id"]}, k["deps"])
            s.engine.stop()



class DepthOrderTest(unittest.TestCase):
    def test_counter_between_cook_and_customer(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(tmp, start_engine=False)
            bob = s.create_asset("character", "Bob", "cook")
            shot = _shot(s, seconds=1)
            cook = s.add_cast(shot["id"], bob["id"], pos=[0, 0, -1.0], name="Cook")
            guest = s.add_cast(shot["id"], bob["id"], pos=[0, 0, 0.6], name="Guest")
            counter = s.add_object(shot["id"], "Counter", "box", [0, 0, -0.3], [2.0, 1.0, 0.5])
            sh = s.shot(shot["id"])
            layer = model.new_layer("image", "Counter", fit="none", object_id=counter["id"])
            sh["layers"].insert(0, layer)
            s.store.put("shots", sh)
            out = s.depth_order(shot["id"], 0)
            self.assertEqual(out["order"], ["Cook", "Counter", "Guest"])
            s.engine.stop()



class ContinuousYawTest(unittest.TestCase):
    def test_a_jump_facing_back_does_not_spin_round(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(tmp, start_engine=False)
            bob = s.create_asset("character", "Bob", "courier")
            shot = _shot(s, seconds=2)
            cast = s.add_cast(shot["id"], bob["id"], pos=[0, 0, 0], yaw=-179)
            s.jump(shot["id"], cast["id"], 10, 30, [0.0, -2.0], height=0.5, land="crouch")  # straight away (180)
            m = s.shot(shot["id"])["cast"][0]
            yaws = [rig.evaluate(m["keys"], f)["root"]["yaw"] for f in range(0, 40)]
            self.assertLess(max(abs(b - a) for a, b in zip(yaws, yaws[1:])), 20)
            s.engine.stop()



class DepthSortTest(unittest.TestCase):
    def test_order_follows_the_camera_each_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = server.build(tmp, start_engine=False)
            bob = s.create_asset("character", "Bob", "runner")
            shot = _shot(s, seconds=2)
            cast = s.add_cast(shot["id"], bob["id"], pos=[0, 0, 0])
            box = s.add_object(shot["id"], "Crate", "box", [0, 0, -2.0], [1, 1, 1])
            sh = s.shot(shot["id"])
            crate = model.new_layer("image", "Crate", fit="none", object_id=box["id"])
            sh["layers"].append(crate)
            sh["depth_sort"] = True
            s.store.put("shots", sh)
            s.set_camera3d_key(shot["id"], 0, pos=[0, 1.5, 5], target=[0, 1, 0], fov=40)    # looking at Bob, crate behind
            s.set_camera3d_key(shot["id"], 40, pos=[0, 1.5, -7], target=[0, 1, 0], fov=40)  # from the other side
            sh = s.shot(shot["id"])
            names = lambda f: [l["name"] for l in compose.plate_order(sh["layers"], f, sh) if l["name"] in ("Bob", "Crate")]
            self.assertEqual(names(0), ["Crate", "Bob"])
            self.assertEqual(names(40), ["Bob", "Crate"])
            s.engine.stop()
