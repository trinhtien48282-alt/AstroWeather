"""Transparent, click-through overlay: a soft cursor-following light with ripple rings.

The overlay sits above the page widgets, ignores mouse events itself and is driven by
AstroApp's application event filter.  It paints a warm/cool radial glow at the pointer
and spawns sparse, short-lived ripples as the pointer moves a meaningful distance or clicks.
"""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QWidget

MAX_RIPPLES = 5          # hard cap on live rings; trail ripples are kept sparse
TRAIL_SPACING = 120.0    # px between trailing ripples (avoids a dense "slinky" chain)
TRAIL_INTERVAL = 0.10    # seconds between trailing ripples
TRAIL_LIFE = 0.85        # seconds for a trailing ripple to expand and fade
TRAIL_RADIUS = 78.0
TRAIL_STRENGTH = 0.55


def _ease_out_cubic(t):
    t = max(0.0, min(1.0, float(t)))
    return 1.0 - (1.0 - t) ** 3


class CursorLightOverlay(QWidget):
    """Paint-only overlay for the cursor light and ripples (never intercepts the mouse)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._enabled = False
        self._pos = None          # local cursor position (x, y) or None when outside
        self._ripples = []        # [x, y, age, life, strength, max_radius]
        self._last_ripple_pos = None
        self._last_ripple_time = 0.0
        self._last_tick = None
        self._timer = QTimer(self)
        self._timer.setInterval(16)  # ~60 fps, and only while a ripple is alive
        self._timer.timeout.connect(self._advance)
        self.hide()

    # ---- state ---------------------------------------------------------------------------------------------
    def enabled(self):
        return bool(self._enabled)

    def set_enabled(self, enabled):
        enabled = bool(enabled)
        if enabled == self._enabled:
            if enabled and self.isVisible():
                self._sync_timer()
            return
        self._enabled = enabled
        if not enabled:
            self._ripples.clear()
            self._pos = None
            self._last_ripple_pos = None
            self._timer.stop()
            self._last_tick = None
            self.update()
            self.hide()
        else:
            self.show()
            self.raise_()
            self._sync_timer()
            self.update()

    def set_cursor(self, x, y, spawn_ripple=True):
        """Move the light to local (x, y); moving far enough spawns a trailing ripple."""
        if not self._enabled:
            return
        x, y = float(x), float(y)
        # Track the anchor that the next trailing ripple is measured from: the point where the
        # cursor first appeared, then the location of the most recent ripple.
        if self._last_ripple_pos is None:
            self._last_ripple_pos = self._pos if self._pos is not None else (x, y)
        self._pos = (x, y)
        if spawn_ripple:
            now = time.monotonic()
            lx, ly = self._last_ripple_pos
            dist = math.hypot(x - lx, y - ly)
            if dist >= TRAIL_SPACING and now - self._last_ripple_time >= TRAIL_INTERVAL:
                self.add_ripple(x, y, strength=TRAIL_STRENGTH, max_radius=TRAIL_RADIUS, life=TRAIL_LIFE)
                self._last_ripple_pos = (x, y)
                self._last_ripple_time = now
        else:
            # A programmatic jump (no trail) becomes the new anchor.
            self._last_ripple_pos = (x, y)
        self.update()

    def clear_cursor(self):
        self._pos = None
        self._last_ripple_pos = None
        self.update()

    def add_ripple(self, x, y, strength=1.0, max_radius=140.0, life=0.9):
        if not self._enabled:
            return
        self._ripples.append([float(x), float(y), 0.0, max(0.05, float(life)), float(strength), float(max_radius)])
        if len(self._ripples) > MAX_RIPPLES:
            del self._ripples[:len(self._ripples) - MAX_RIPPLES]
        self._sync_timer()
        self.update()

    def ripple_count(self):
        return len(self._ripples)

    def cursor_position(self):
        return self._pos

    # ---- animation -----------------------------------------------------------------------------------------
    def _sync_timer(self):
        # Only animate while ripples are expanding: a static glow needs no timer, so an idle
        # pointer costs no continuous repaint.
        should = bool(self._enabled and self.isVisible() and self._ripples)
        if should and not self._timer.isActive():
            self._last_tick = None
            self._timer.start()
        elif not should and self._timer.isActive():
            self._timer.stop()
            self._last_tick = None

    def _advance(self):
        now = time.monotonic()
        dt = 0.016 if self._last_tick is None else min(0.05, max(0.0, now - self._last_tick))
        self._last_tick = now
        alive = []
        for rip in self._ripples:
            rip[2] += dt
            if rip[2] < rip[3]:
                alive.append(rip)
        self._ripples = alive
        if not self._enabled or not self._ripples:
            self._timer.stop()
            self._last_tick = None
        self.update()

    def advance_for(self, seconds):
        """Advance ripple ages deterministically (used by tests and previews)."""
        dt = max(0.0, float(seconds))
        for rip in self._ripples:
            rip[2] += dt
        self._ripples = [rip for rip in self._ripples if rip[2] < rip[3]]
        self._sync_timer()
        self.update()

    # ---- Qt events ----------------------------------------------------------------------------------------
    def showEvent(self, event):
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._timer.stop()
        self._last_tick = None

    # ---- painting -----------------------------------------------------------------------------------------
    def paintEvent(self, event):
        if not self._enabled:
            return
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            if self._pos is not None:
                self._paint_glow(p)
            for rip in self._ripples:
                self._paint_ripple(p, rip)
        finally:
            p.end()

    def _paint_glow(self, p):
        x, y = self._pos
        w, h = max(1, self.width()), max(1, self.height())
        radius = max(120.0, min(230.0, max(w, h) * 0.19))
        grad = QRadialGradient(QPointF(x, y), radius)
        grad.setColorAt(0.0, QColor(255, 246, 220, 62))
        grad.setColorAt(0.16, QColor(255, 236, 196, 42))
        grad.setColorAt(0.42, QColor(164, 208, 255, 20))
        grad.setColorAt(0.72, QColor(100, 150, 255, 7))
        grad.setColorAt(1.0, QColor(80, 120, 255, 0))
        p.save()
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawEllipse(QPointF(x, y), radius, radius)
        # Small hot core makes the light read as a lantern under the pointer.
        core = QRadialGradient(QPointF(x, y), 16.0)
        core.setColorAt(0.0, QColor(255, 252, 235, 90))
        core.setColorAt(0.45, QColor(255, 240, 205, 30))
        core.setColorAt(1.0, QColor(255, 240, 205, 0))
        p.setBrush(core)
        p.drawEllipse(QPointF(x, y), 16.0, 16.0)
        p.restore()

    def _paint_ripple(self, p, rip):
        x, y, age, life, strength, max_radius = rip
        t = max(0.0, min(1.0, age / max(1e-6, life)))
        radius = 8.0 + (max_radius - 8.0) * _ease_out_cubic(t)
        fade = (1.0 - t) ** 1.65
        alpha = int(max(0.0, min(255.0, 165.0 * strength * fade)))
        if alpha <= 1:
            return
        p.setBrush(Qt.BrushStyle.NoBrush)
        # Outer ring: cool blue-white; inner echo: warm core.
        pen = QPen(QColor(172, 222, 255, alpha))
        pen.setWidthF(1.8 - 0.7 * t)
        p.setPen(pen)
        p.drawEllipse(QPointF(x, y), radius, radius)
        if t < 0.78:
            alpha2 = int(alpha * 0.62)
            pen = QPen(QColor(255, 238, 205, alpha2))
            pen.setWidthF(1.2 - 0.4 * t)
            p.setPen(pen)
            r2 = radius * 0.64
            p.drawEllipse(QPointF(x, y), r2, r2)
        if t < 0.22:
            # Brief bright centre sparkle on new ripples.
            a0 = int(alpha * (1.0 - t / 0.22))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(220, 240, 255, a0))
            r0 = 2.2 + 2.0 * t
            p.drawEllipse(QRectF(x - r0, y - r0, r0 * 2, r0 * 2))
