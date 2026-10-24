"""A shot drawn in a style of its own (an opening unlike its episode) is told that style alone: not the house cel look, the
project's own words or the TV background conventions, which would pull against it. Lights that are off are not described."""
import unittest

from animator import lights, prompts

STYLE = {"id": "ast_style", "name": "Gold Relay", "description": "black and gold engraving, grain and halftone wanted", "views": {}}
PROJECT = {"id": "prj_1", "description": "Episode 1: flat cel colouring"}


def shot(**kw):
    return {"id": "sht_1", "name": "OP-017", "action": "", "width": 1920, "height": 1080, "fps": 24, "duration": 24, **kw}


class OwnStyleTest(unittest.TestCase):
    def test_a_shot_in_its_own_style_is_told_that_style_alone(self):
        own = prompts.background(shot(style_id="ast_style"), [], None, PROJECT, STYLE)
        self.assertIn("Gold Relay", own)
        self.assertIn("replaces the production's usual cel look", own)
        for word in ("TV anime background art", "flat cel coloring", "Episode 1: flat cel colouring"):
            self.assertNotIn(word, own)
        usual = prompts.background(shot(), [], None, PROJECT, STYLE)
        for word in ("TV anime background art", "flat cel coloring", "Episode 1: flat cel colouring", "Gold Relay"):
            self.assertIn(word, usual)

    def test_lights_that_are_off_are_not_described(self):
        rig_ = [{"name": "Moon", "role": "key", "color": "#ffe8a0", "intensity": 1.0, "dir": [0.3, 0.8, 0.5]},
                {"name": "Red flare", "role": "key", "color": "#ff2020", "intensity": 0.0, "dir": [-0.5, 0.2, 0.5]},
                {"name": "Off shadow", "role": "ambient", "color": "#000000", "intensity": 0.0}]
        s = shot(lights=rig_, camera3d={"keys": [{"f": 0, "pos": [0, 1.5, 6], "target": [0, 1, 0], "fov": 40}]})
        for text in (lights.describe_set(s, 0), lights.describe(s, None, 0)):
            self.assertIn("Moon", text)
            self.assertNotIn("Red flare", text)
            self.assertNotIn("shadows are", text)


    def test_a_light_out_of_reach_lights_nobody_and_an_own_style_drops_the_cel_sentence(self):
        member = {"id": "c1", "keys": [{"f": 0, "root": {"pos": [0, 0, 0], "yaw": 0}, "joints": {}}], "body": {}}
        rig_ = [{"name": "Moon", "role": "key", "color": "#ffe8a0", "intensity": 1.0, "dir": [0.3, 0.8, 0.5]},
                {"name": "Vial glow", "role": "practical", "color": "#7cf05a", "intensity": 1.0, "pos": [0.3, 1.2, 0.2]},
                {"name": "Neon across the city", "role": "practical", "color": "#ff40c0", "intensity": 1.5, "pos": [40, 20, -300]}]
        s = shot(lights=rig_, camera3d={"keys": [{"f": 0, "pos": [0, 1.5, 6], "target": [0, 1, 0], "fov": 40}]})
        text = lights.describe(s, member, 0)
        self.assertIn("Vial glow", text)
        self.assertNotIn("Neon across the city", text)
        self.assertIn("Cel shading", text)
        self.assertNotIn("Cel shading", lights.describe(s, member, 0, cel=False))

if __name__ == "__main__":
    unittest.main()
