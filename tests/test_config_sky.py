"""Sky-overlay settings: defaults and backward compatibility (stdlib unittest). Run: python -m unittest tests.test_config_sky -v"""
import json
import os
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import config  # noqa: E402


class SkyConfigTests(unittest.TestCase):
    def load_with(self, content):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            if content is not None:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(content, f)
            old = config.CONFIG_PATH
            config.CONFIG_PATH = path
            try:
                return config.load_config()
            finally:
                config.CONFIG_PATH = old

    def test_defaults_are_off_and_independent(self):
        sky = self.load_with(None)["sky"]
        self.assertEqual(sky, {"constellation_lines": False, "constellation_names": False, "star_mag_limit": 5.6,
                               "clouds": False})

    def test_appearance_defaults_and_sanitization(self):
        cfg = self.load_with(None)
        self.assertEqual(cfg["appearance"], {"atmosphere": "full", "clouds": True, "stars": True,
                                             "motion": True, "reduce_motion": False,
                                             "transparent_ui": False, "idle_fade": False,
                                             "idle_fade_seconds": 60, "cursor_light": False})
        cfg = self.load_with({"appearance": {"atmosphere": " Subtle ", "clouds": "yes", "stars": False,
                                             "motion": 0, "reduce_motion": True, "transparent_ui": True,
                                             "idle_fade": True, "idle_fade_seconds": 90, "cursor_light": 1}})
        self.assertEqual(cfg["appearance"], {"atmosphere": "subtle", "clouds": True, "stars": False,
                                             "motion": True, "reduce_motion": True,
                                             "transparent_ui": True, "idle_fade": True,
                                             "idle_fade_seconds": 90, "cursor_light": False})
        cfg = self.load_with({"appearance": {"atmosphere": "neon", "clouds": False,
                                             "idle_fade_seconds": 1}})
        self.assertEqual(cfg["appearance"], {"atmosphere": "full", "clouds": False, "stars": True,
                                             "motion": True, "reduce_motion": False,
                                             "transparent_ui": False, "idle_fade": False,
                                             "idle_fade_seconds": 60, "cursor_light": False})
        cfg = self.load_with({"appearance": {"idle_fade_seconds": "nan"}})
        self.assertEqual(cfg["appearance"]["idle_fade_seconds"], 60)
        self.assertEqual(self.load_with({"appearance": "oops"})["appearance"]["atmosphere"], "full")

    def test_old_config_without_sky_key_gets_defaults_and_keeps_user_values(self):
        cfg = self.load_with({"bortle": 7, "units": {"temp": "F", "wind": "mph"}, "scope": {"aperture": 114.0}})
        self.assertEqual(cfg["sky"], {"constellation_lines": False, "constellation_names": False, "star_mag_limit": 5.6,
                                      "clouds": False})
        self.assertEqual((cfg["bortle"], cfg["units"]["temp"], cfg["scope"]["aperture"]), (7, "F", 114.0))
        self.assertEqual(cfg["scope"]["focal_length"], 700.0)  # untouched default still filled in

    def test_partial_sky_dict_keeps_the_other_default(self):
        sky = self.load_with({"sky": {"constellation_lines": True}})["sky"]
        self.assertEqual(sky, {"constellation_lines": True, "constellation_names": False, "star_mag_limit": 5.6,
                               "clouds": False})

    def test_toggles_round_trip_through_save(self):
        with tempfile.TemporaryDirectory() as d:
            old = (config.CONFIG_DIR, config.CONFIG_PATH)
            config.CONFIG_DIR, config.CONFIG_PATH = d, os.path.join(d, "config.json")
            try:
                cfg = config.load_config()
                cfg["sky"]["constellation_names"] = True
                cfg["sky"]["clouds"] = True
                cfg["appearance"]["atmosphere"] = "subtle"
                config.save_config(cfg)
                loaded = config.load_config()
                self.assertEqual(loaded["sky"], {"constellation_lines": False, "constellation_names": True,
                                                 "star_mag_limit": 5.6, "clouds": True})
                self.assertEqual(loaded["appearance"]["atmosphere"], "subtle")
            finally:
                config.CONFIG_DIR, config.CONFIG_PATH = old


if __name__ == "__main__":
    unittest.main()
