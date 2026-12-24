"""Regression tests for the Qt compatibility layer (gui.qt). Runs without a display."""
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication

from gui import qt


def settle():
    QApplication.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def wheel(widget, dx=0, dy=0):
    QApplication.sendEvent(widget, QWheelEvent(
        QPointF(5, 5), QPointF(5, 5), QPoint(), QPoint(dx, dy), Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))


class QtLayerTests(unittest.TestCase):
    def setUp(self):
        self.win = qt.AppWindow()
        self.addCleanup(settle)
        self.addCleanup(self.win.deleteLater)

    def test_fired_timers_are_deleted(self):
        fired = []
        for _ in range(20):
            self.win.after(0, lambda: fired.append(1))
        for _ in range(5):
            settle()
        self.assertEqual(len(fired), 20)
        self.assertEqual(len(self.win.findChildren(QTimer)), 0)

    def test_cancelled_timer_does_not_fire(self):
        fired = []
        self.win.after_cancel(self.win.after(0, lambda: fired.append(1)))
        settle()
        self.assertEqual(fired, [])

    def test_wheel_does_not_change_combo(self):
        changes = []
        box = qt.ComboBox(self.win, values=["1", "2", "3"], command=changes.append)
        box.set("2")
        wheel(box, dy=-120)
        wheel(box, dy=120)
        self.assertEqual((box.get(), changes), ("2", []))

    def test_scrollbar_thumb_matches_view(self):
        moves = []
        bar = qt.ScrollBar(self.win, orientation="horizontal", command=lambda _, f: moves.append(f))
        bar.set(0.0, 0.25)
        self.assertEqual((bar.maximum(), bar.pageStep()), (7500, 2500))
        bar.setValue(bar.maximum())
        self.assertEqual(moves, [0.75])

    def test_canvas_resize_updates_scroll_position(self):
        seen = []
        canvas = qt.Canvas(self.win, height=100)
        self.win.show()
        canvas.show()
        canvas.resize(200, 100)
        settle()
        canvas.configure(scrollregion=(0, 0, 1000, 100), xscrollcommand=lambda a, b: seen.append((a, b)))
        canvas.xview("moveto", 1.0)
        canvas.resize(500, 100)
        settle()
        self.assertEqual(canvas.xoff, 500)
        self.assertEqual(seen[-1], (0.5, 1.0))

    def test_horizontal_wheel_is_not_a_vertical_scroll(self):
        deltas = []
        canvas = qt.Canvas(self.win)
        canvas.bind("<MouseWheel>", lambda e: deltas.append(e.delta))
        wheel(canvas, dx=120)
        self.assertEqual(deltas, [])
        wheel(canvas, dy=120)
        self.assertEqual(deltas, [120])


if __name__ == "__main__":
    unittest.main()
