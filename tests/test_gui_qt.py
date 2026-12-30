"""Basic offscreen Qt startup and navigation check."""
import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (_ROOT, os.path.join(_ROOT, "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QFrame, QLabel, QLineEdit, QWidget

from gui.app import AstroApp
from gui.qt import Canvas


class QtStartupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt_app = QApplication.instance() or QApplication([])

    def test_all_pages_build_and_navigate(self):
        window = AstroApp()
        try:
            self.assertEqual(set(window.pages), {"tonight", "forecast", "planner", "sky", "scope", "settings"})
            window.show()
            for key in window.pages:
                window.show_page(key)
                self.assertEqual(window.current, key)
                self.assertIs(window.page_stack.currentWidget(), window.pages[key])
                self.assertIsInstance(window.pages[key], QWidget)
            self.qt_app.processEvents()
            self.assertEqual(window.built, set(window.pages))
            self.assertIsInstance(window.g_dso, Canvas)
            self.assertIsInstance(window.plan_from, QLineEdit)
            self.assertIsInstance(window.lbl_loc, QLabel)
            self.assertIsInstance(window.pages["settings"], QFrame)
            self.assertIn("20 mm", window.box_eps.get("1.0", "end"))
            window.nav["forecast"].click()
            self.assertEqual(window.current, "forecast")
            window.resize(1280, 820)
            self.qt_app.processEvents()
            self.assertGreater(window.pages["forecast"].width(), 900)
        finally:
            window.close()
            self.qt_app.processEvents()



class WidgetLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt_app = QApplication.instance() or QApplication([])

    def test_destroy_removes_from_winfo_children_synchronously(self):
        """destroy() must immediately detach from parent so clear/rebuild loops work correctly.

        Regression: the original implementation called deleteLater() without setParent(None),
        so winfo_children() still returned the widget until the next event-loop tick.  This
        caused ghost widgets in fill_tonight insights, show_geo_results and refresh_plan_list.
        """
        from gui.qt import Frame, Label

        parent = Frame(None, fg_color="transparent")
        child = Label(parent, text="ghost")
        child.pack()

        before = len(parent.winfo_children())
        child.destroy()
        after = len(parent.winfo_children())

        self.assertEqual(before, 1, "child should be present before destroy()")
        self.assertEqual(after, 0,
                         "destroy() must remove child synchronously (setParent(None) before deleteLater)")

    def test_rebuild_loop_no_ghost_widgets(self):
        """Simulate the clear-then-add pattern used by fill_tonight, show_geo_results etc."""
        from gui.qt import Frame, Label

        parent = Frame(None, fg_color="transparent")

        for _cycle in range(3):
            # Clear
            for w in parent.winfo_children():
                w.destroy()
            self.assertEqual(len(parent.winfo_children()), 0, "clear must leave zero children")
            # Populate
            for i in range(4):
                Label(parent, text=f"item {i}").pack()
            self.assertEqual(len(parent.winfo_children()), 4)

        # Final clear
        for w in parent.winfo_children():
            w.destroy()
        self.assertEqual(len(parent.winfo_children()), 0)

    def test_system_font_toggle(self):
        import tempfile
        import config
        from gui import qt

        with tempfile.TemporaryDirectory() as d:
            old = (config.CONFIG_DIR, config.CONFIG_PATH)
            config.CONFIG_DIR, config.CONFIG_PATH = d, os.path.join(d, "config.json")
            try:
                window = AstroApp()
                try:
                    window.show_page("settings")
                    self.assertFalse(window.cfg["system_font"])
                    self.assertEqual(window.f_ui.family(), qt.APP_UI_FONT)
                    self.assertEqual(window.f_mono.family(), qt.APP_MONO_FONT)

                    window.var_sysfont.set(True)
                    window.on_font_toggle()
                    sys_ui, sys_mono = qt.font_families(True)
                    self.assertTrue(window.cfg["system_font"])
                    self.assertEqual(window.f_ui.family(), sys_ui)
                    self.assertEqual(window.f_mono.family(), sys_mono)
                    self.assertEqual(window.lbl_loc.font().family(), sys_ui)
                    self.assertEqual(qt._font(("Segoe UI", 10)).family(), sys_ui)

                    window.var_sysfont.set(False)
                    window.on_font_toggle()
                    self.assertFalse(window.cfg["system_font"])
                    self.assertEqual(window.f_ui.family(), qt.APP_UI_FONT)
                    self.assertEqual(window.f_mono.family(), qt.APP_MONO_FONT)
                    self.assertEqual(window.lbl_loc.font().family(), qt.APP_UI_FONT)
                    self.assertEqual(qt._font(("Segoe UI", 10)).family(), qt.APP_UI_FONT)
                finally:
                    qt.set_system_font(False)
                    window.close()
            finally:
                config.CONFIG_DIR, config.CONFIG_PATH = old

    def test_tonight_time_gradient(self):
        from datetime import datetime, timezone
        from gui.theme import tonight_gradient_colors

        day_top, day_bot = tonight_gradient_colors(45.0)
        night_top, night_bot = tonight_gradient_colors(-25.0)
        self.assertNotEqual((day_top, day_bot), (night_top, night_bot))
        # Day gradient is a brighter blue than night gradient
        self.assertGreater(int(day_top[5:7], 16), int(night_top[5:7], 16))

        window = AstroApp()
        try:
            window.cfg["location"] = {"name": "Equator", "lat": 0.0, "lon": 0.0}
            noon_utc = datetime(2026, 3, 20, 12, 0, tzinfo=timezone.utc).timestamp()
            midnight_utc = datetime(2026, 3, 20, 0, 0, tzinfo=timezone.utc).timestamp()

            window.update_tonight_gradient(ts=noon_utc)
            self.assertEqual(window._tonight_grad, (day_top, day_bot))
            self.assertIn("qlineargradient", window.tonight_page.styleSheet())
            self.assertIn(day_top, window.tonight_page.styleSheet())

            window.update_tonight_gradient(ts=midnight_utc)
            self.assertEqual(window._tonight_grad, (night_top, night_bot))
            self.assertIn(night_top, window.tonight_page.styleSheet())
        finally:
            window.close()


if __name__ == "__main__":
    unittest.main()
