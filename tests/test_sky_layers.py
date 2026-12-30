"""Sky chart with constellation layers: no crash, hit-testing unchanged (offscreen Qt)."""
import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from gui.app import AstroApp


class SkyLayerRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt_app = QApplication.instance() or QApplication([])

    def test_all_layer_combinations_draw_and_keep_hits(self):
        w = AstroApp()
        sky = w.cfg["sky"]
        saved = dict(sky)
        try:
            w.show()
            w.show_page("sky")
            self.qt_app.processEvents()
            seen = {}
            for lines in (False, True):
                for names in (False, True):
                    sky["constellation_lines"], sky["constellation_names"] = lines, names
                    w.draw_sky()  # must not raise
                    self.assertIn("zoom 1.0x", w.lbl_skyinfo.text(), f"zoom display corrupted with layers {(lines, names)}")
                    seen[(lines, names)] = (len(w.sky_canvas.items), [h[3] for h in w.sky_hits])
            base_items, base_hits = seen[(False, False)]
            for combo, (items, hits) in seen.items():
                self.assertEqual(hits, base_hits, f"hit list changed with layers {combo}")
                self.assertGreaterEqual(items, base_items)
        finally:
            sky.update(saved)
            w.close()
            self.qt_app.processEvents()

    def test_smooth_zoom_animation_and_legend(self):
        from types import SimpleNamespace
        from PySide6.QtWidgets import QTextBrowser

        w = AstroApp()
        try:
            w.show()
            w.show_page("sky")
            self.qt_app.processEvents()

            self.assertIsInstance(w.box_leg, QTextBrowser)
            html = w.box_leg.toHtml()
            self.assertIn("READING THE CHART", html)
            self.assertIn("CONTROLS", html)

            # Wheel zoom sets target and eases smoothly instead of jumping immediately
            w.on_sky_wheel(SimpleNamespace(x=200, y=200, delta=240))
            target = w._zoom_target
            self.assertGreater(target, 1.5)
            self.assertEqual(w.sky_zoom, 1.0)
            w._animate_zoom()
            self.assertGreater(w.sky_zoom, 1.0)
            self.assertLess(w.sky_zoom, target)
            for _ in range(40):
                if not w._zoom_anim_job:
                    break
                w._animate_zoom()
            self.assertAlmostEqual(w.sky_zoom, target, places=2)

            # Fit smoothly animates back to 1.0x and [0, 0]
            w.sky_fit()
            for _ in range(40):
                if not w._zoom_anim_job:
                    break
                w._animate_zoom()
            self.assertAlmostEqual(w.sky_zoom, 1.0, places=2)
            self.assertAlmostEqual(w.sky_pan[0], 0.0, places=1)
            self.assertAlmostEqual(w.sky_pan[1], 0.0, places=1)
        finally:
            w.close()
            self.qt_app.processEvents()


if __name__ == "__main__":
    unittest.main()