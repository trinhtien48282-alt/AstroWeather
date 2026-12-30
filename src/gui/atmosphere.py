"""Shared, cached atmosphere backdrop: a time-of-day sky gradient plus weather-driven layers.

The backdrop is deliberately data-driven: the sky gradient follows the real Sun altitude,
cloud bands follow the forecast cloud cover, stars only appear after the Sun is below -6 deg
and their density falls with high cloud and Bortle class, and the Moon halo follows the Moon's
altitude and illumination.  Everything is painted into cached pixmaps and only rebuilt when the
size, time, data or appearance setting changes.
"""
from __future__ import annotations

import logging
import math
import random
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPixmap, QPolygonF, QRadialGradient
from PySide6.QtWidgets import QWidget

from astro.sky_style import sky_colors
from astro.sun_moon import moon_info, sun_info
from gui.atmosphere_gl import SkyGLWidget, probe_opengl
from gui.theme import DEEP

logger = logging.getLogger(__name__)

PAGE_INTENSITY = {
    "tonight": 1.0,
    "forecast": 0.62,
    "sky": 0.65,
    "planner": 0.40,
    "scope": 0.34,
    "settings": 0.22,
}
APPEARANCE_MODES = ("off", "subtle", "full")
IDLE_FADE_MIN = 5
IDLE_FADE_MAX = 3600
APPEARANCE_DEFAULTS = {"atmosphere": "full", "clouds": True, "stars": True, "motion": True, "reduce_motion": False,
                       "transparent_ui": False, "idle_fade": False, "idle_fade_seconds": 60, "cursor_light": False}


def _clamp(v, lo=0.0, hi=1.0):
    return lo if v < lo else hi if v > hi else v


def _finite(value, default=None):
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return f if math.isfinite(f) else default


def _hex(rgb):
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(round(c)))) for c in rgb[:3])


def appearance_settings(cfg):
    """Return a sanitized appearance dict from a config mapping (tolerant of old/partial configs)."""
    raw = cfg.get("appearance") if isinstance(cfg, dict) else None
    raw = raw if isinstance(raw, dict) else {}
    mode = str(raw.get("atmosphere", APPEARANCE_DEFAULTS["atmosphere"]) or "").strip().lower()
    if mode not in APPEARANCE_MODES:
        mode = APPEARANCE_DEFAULTS["atmosphere"]
    out = {"atmosphere": mode}
    for key in ("clouds", "stars", "motion", "reduce_motion", "transparent_ui", "idle_fade", "cursor_light"):
        value = raw.get(key, APPEARANCE_DEFAULTS[key])
        out[key] = value if isinstance(value, bool) else APPEARANCE_DEFAULTS[key]
    default_secs = APPEARANCE_DEFAULTS["idle_fade_seconds"]
    raw_secs = raw.get("idle_fade_seconds", default_secs)
    secs = _finite(None if isinstance(raw_secs, bool) else raw_secs, default_secs)
    if secs is None or secs < IDLE_FADE_MIN or secs > IDLE_FADE_MAX:
        secs = default_secs
    out["idle_fade_seconds"] = int(secs)
    return out


def intensity_for(page, cfg):
    """Effective per-page atmosphere strength in 0..1 (0 when the user turns atmosphere off)."""
    app = appearance_settings(cfg)
    if app["atmosphere"] == "off":
        return 0.0
    base = PAGE_INTENSITY.get(str(page or ""), 0.40)
    if app["atmosphere"] == "subtle":
        base *= 0.55
    return _clamp(base)


def effective_motion(cfg):
    app = appearance_settings(cfg)
    return bool(app["motion"] and not app["reduce_motion"])


def sky_stops(sun_alt, n=12):
    """Raw sky colours from zenith (index 0) to horizon (index n-1) as hex strings."""
    return [_hex(rgb) for rgb in sky_colors(sun_alt, max(2, int(n)))]


def blended_gradient(sun_alt, n=12, strength=1.0, dark=DEEP):
    """Sky gradient blended toward the dark page colour for a given atmosphere strength."""
    base = sky_colors(sun_alt, max(2, int(n)))
    dark_rgb = QColor(dark).getRgb()[:3] if QColor(dark).isValid() else (11, 16, 32)
    mix = _clamp(1.0 - _clamp(strength)) * 0.72
    return [tuple(c[i] + (dark_rgb[i] - c[i]) * mix for i in range(3)) for c in [tuple(rgb) for rgb in base]]


def star_density(sun_alt, high_cloud, bortle):
    """0..1 star-field density: only after the Sun is below -6 deg, dimmed by high cloud and light pollution."""
    alt = _finite(sun_alt, -30.0)
    if alt > -6.0:
        return 0.0
    night = _clamp((-6.0 - alt) / 12.0)  # 0 at -6 deg, 1 at -18 deg and below
    high = _clamp(_finite(high_cloud, 0.0) / 100.0)
    b = int(_clamp(_finite(bortle, 5.0), 1.0, 9.0))
    bortle_factor = _clamp((10.0 - b) / 9.0, 0.12, 1.0)
    return _clamp(night * (1.0 - 0.82 * high) * bortle_factor)


def _mean(values):
    vals = [v for v in values if v is not None and math.isfinite(v)]
    return sum(vals) / len(vals) if vals else None


def _nearest_hour(analysis, ts):
    if not isinstance(analysis, dict):
        return None
    hours = analysis.get("hours")
    if not isinstance(hours, list) or not hours:
        return None
    t = _finite(ts, time.time())
    return min(hours, key=lambda h: abs(_finite(h.get("ts"), 0.0) - t))


def _band_dict(hours):
    total = _mean([_finite(h.get("cloud")) for h in hours])
    low = _mean([_finite(h.get("low")) for h in hours])
    mid = _mean([_finite(h.get("mid")) for h in hours])
    high = _mean([_finite(h.get("high")) for h in hours])
    if total is None and low is None and mid is None and high is None:
        return None
    return {"total": total, "low": low, "mid": mid, "high": high}


def cloud_bands(analysis, ts=None, page="tonight"):
    """Forecast cloud bands (percentages) for the backdrop, or None when data is missing."""
    if not isinstance(analysis, dict):
        return None
    hour = _nearest_hour(analysis, ts)
    dark = None
    if page == "tonight":
        tn = analysis.get("tonight")
        if isinstance(tn, dict) and isinstance(tn.get("dark"), list) and tn["dark"]:
            dark = tn["dark"]
    bands = _band_dict(dark if dark else ([hour] if hour else []))
    if bands is None:
        return None
    source_hour = hour or (dark[0] if dark else {})
    bands["wind"] = _finite(source_hour.get("wind"), 0.0) or 0.0
    bands["wdir"] = _finite(source_hour.get("wdir"), None)
    bands["precip"] = _finite(source_hour.get("pp"), 0.0) or 0.0
    bands["has_layers"] = any(bands.get(k) is not None for k in ("low", "mid", "high"))
    return bands


def build_atmosphere_state(analysis, cfg, ts=None, page="tonight"):
    """Pure-ish state dict consumed by AtmosphereBackdrop and testable without a window."""
    ts = time.time() if ts is None else float(ts)
    loc = (cfg or {}).get("location") or {}
    try:
        lat, lon = float(loc.get("lat", 0.0)), float(loc.get("lon", 0.0))
    except (TypeError, ValueError):
        lat, lon = 0.0, 0.0
    try:
        si = sun_info(ts, lat, lon)
    except Exception:
        si = {"alt": -30.0, "az": 180.0}
    sun_alt = _finite(si.get("alt"), -30.0)
    sun_az = _finite(si.get("az"), 180.0)
    try:
        mi = moon_info(ts, lat, lon)
    except Exception:
        mi = {"alt": -90.0, "az": 180.0, "illum": 0.0}
    app = appearance_settings(cfg)
    bands = cloud_bands(analysis, ts, page)
    bortle = (cfg or {}).get("bortle", 5)
    try:
        bortle = int(bortle)
    except (TypeError, ValueError):
        bortle = 5
    return {
        "ts": ts,
        "page": page,
        "sun_alt": sun_alt,
        "sun_az": sun_az,
        "moon_alt": _finite(mi.get("alt"), -90.0),
        "moon_az": _finite(mi.get("az"), 180.0),
        "moon_illum": _clamp(_finite(mi.get("illum"), 0.0)),
        "bands": bands,
        "bortle": bortle,
        "intensity": intensity_for(page, cfg),
        "mode": app["atmosphere"],
        "clouds_on": bool(app["clouds"] and bands is not None and bands.get("has_layers")),
        "stars_on": bool(app["stars"]),
        "stars": star_density(sun_alt, (bands or {}).get("high"), bortle),
        "motion": bool(effective_motion(cfg)),
        "transparent_ui": bool(app["transparent_ui"]),
        "dark": DEEP,
    }


def _state_key(state, w, h):
    bands = state.get("bands") or {}
    return (
        int(w), int(h), state.get("page"), state.get("mode"),
        round(state.get("intensity", 0.0), 3),
        round((state.get("sun_alt") or 0.0) * 2.0) / 2.0,
        round(state.get("sun_az", 180.0) / 10.0),
        round(state.get("moon_alt", -90.0) / 2.0) / 2.0,
        round(state.get("moon_az", 180.0) / 10.0),
        round(state.get("moon_illum", 0.0), 2),
        state.get("bortle"), state.get("clouds_on"), state.get("stars_on"),
        round(state.get("stars", 0.0), 2), state.get("motion"), state.get("transparent_ui"),
        tuple(None if bands.get(k) is None else round(bands.get(k), 0) for k in ("total", "low", "mid", "high")),
        round(bands.get("wind", 0.0), 1), None if bands.get("wdir") is None else round(bands.get("wdir"), 0),
    )


class AtmosphereBackdrop(QWidget):
    """Window-level backdrop widget: cached gradient/stars/moon/horizon plus a drifting cloud layer."""

    def __init__(self, parent=None, force_painter=False):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._state = None
        self._key = None
        self._base_pixmap = None
        self._cloud_pixmap = None
        self._horizon_pixmap = None
        self._cloud_extra = 120
        self._phase = 0.0
        self._sidebar_width = 190
        self._render_count = 0
        self._timer = QTimer(self)
        self._timer.setInterval(180)
        self._timer.timeout.connect(self._advance)
        self._cloud_offset = 0
        self.renderer = "painter"
        self._gl = None
        self._last_tick = None
        if not force_painter and probe_opengl():
            try:
                gl = SkyGLWidget(self)
                gl.setGeometry(self.rect())
                gl.failed.connect(self._fall_back_to_painter)
                gl.show()
                self._gl = gl
                self.renderer = "gl"
                self._timer.setInterval(33)  # ~30 fps for smooth cloud/water drift
            except Exception as exc:
                logger.warning("atmosphere GL setup failed, using painter fallback: %s", exc)
                self._gl = None
                self.renderer = "painter"
                self._timer.setInterval(180)

    # ---- state / caching -------------------------------------------------------------------------------------
    def set_sidebar_width(self, width):
        self._sidebar_width = max(0, int(width))
        self._rebuild_if_needed(force=True)
        self.update()

    def update_state(self, analysis, cfg, ts=None, page="tonight"):
        """Rebuild the cached pixmaps only when the visual state (data/time/size/settings) changed."""
        state = build_atmosphere_state(analysis, cfg, ts, page)
        self._state = state
        return self._rebuild_if_needed()

    def _rebuild_if_needed(self, force=False):
        if self._state is None:
            return False
        w, h = self.width(), self.height()
        if w <= 1 or h <= 1:
            # Not laid out yet: paintEvent/resizeEvent will render once the real size is known.
            return False
        key = _state_key(self._state, w, h)
        rendered = self.renderer == "gl" and self._gl is not None or self._base_pixmap is not None
        if not force and key == self._key and rendered:
            return False
        self._key = key
        self._render(w, h)
        self.update()
        return True

    def cache_key(self):
        return self._key

    def render_count(self):
        return self._render_count

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._gl is not None:
            self._gl.setGeometry(self.rect())
        self._rebuild_if_needed(force=True)

    def showEvent(self, event):
        super().showEvent(event)
        self._last_tick = None
        self._rebuild_if_needed()
        self._sync_timer()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._timer.stop()
        self._last_tick = None

    def closeEvent(self, event):
        self._timer.stop()
        self._last_tick = None
        super().closeEvent(event)

    def _sync_timer(self):
        state = self._state or {}
        if self.renderer == "gl":
            should = bool(
                state.get("motion") and state.get("mode") != "off"
                and state.get("intensity", 0.0) > 0 and self.isVisible() and self._gl is not None
            )
        else:
            should = bool(
                state.get("motion") and state.get("clouds_on") and state.get("mode") != "off"
                and state.get("intensity", 0.0) > 0 and self._cloud_pixmap is not None and self.isVisible()
            )
        if should and not self._timer.isActive():
            self._timer.start()
        elif not should and self._timer.isActive():
            self._timer.stop()

    def _advance(self):
        state = self._state or {}
        if self.renderer == "gl":
            gl = self._gl
            should = bool(
                gl is not None and state.get("motion") and state.get("mode") != "off"
                and state.get("intensity", 0.0) > 0 and self.isVisible()
            )
            if not should:
                self._timer.stop()
                self._last_tick = None
                return
            now = time.monotonic()
            dt = 0.0 if self._last_tick is None else min(0.05, max(0.0, now - self._last_tick))
            self._last_tick = now
            gl.advance(dt)
            return
        if not (state.get("motion") and state.get("clouds_on") and self.isVisible()):
            self._timer.stop()
            return
        self._phase = (self._phase + 0.018) % 1.0
        self.update()

    def _fall_back_to_painter(self):
        if self.renderer == "painter":
            return
        self.renderer = "painter"
        gl = self._gl
        self._gl = None
        if gl is not None:
            try:
                gl.failed.disconnect(self._fall_back_to_painter)
            except Exception:
                pass
            try:
                gl.hide()
                gl.deleteLater()
            except Exception:
                pass
        logger.warning("atmosphere GL renderer failed; falling back to the QPainter backdrop")
        self._timer.setInterval(180)
        self._last_tick = None
        self._key = None
        self._rebuild_if_needed(force=True)
        self.update()

    # ---- painting --------------------------------------------------------------------------------------------
    def _render(self, w, h):
        self._render_count += 1
        state = self._state
        if self.renderer == "gl" and self._gl is not None:
            sidebar_w = self._sidebar_width * (0.5 if state.get("transparent_ui") else 1.0)
            self._gl.set_atmosphere(state, w, h, sidebar_w)
            self._base_pixmap = None
            self._cloud_pixmap = None
            self._horizon_pixmap = None
            self._sync_timer()
            return
        intensity = _clamp(state.get("intensity", 0.0))
        base = QPixmap(w, h)
        base.fill(QColor(DEEP))
        if intensity > 0.0 and state.get("mode") != "off":
            p = QPainter(base)
            try:
                p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                self._paint_gradient(p, w, h, state, intensity)
                self._paint_glow_vignette(p, w, h, state, intensity)
                if state.get("stars_on") and state.get("stars", 0.0) > 0.0:
                    self._paint_stars(p, w, h, state, intensity)
                if state.get("moon_alt", -90.0) > -3.0 and state.get("moon_illum", 0.0) > 0.015:
                    self._paint_moon_halo(p, w, h, state, intensity)
            finally:
                p.end()
        self._base_pixmap = base

        if intensity > 0.0 and state.get("mode") != "off":
            self._horizon_pixmap = self._render_horizon(w, h, state, intensity)
        else:
            self._horizon_pixmap = None
        if intensity > 0.0 and state.get("mode") != "off" and state.get("clouds_on"):
            self._cloud_pixmap = self._render_clouds(w, h, state, intensity)
        else:
            self._cloud_pixmap = None
        self._sync_timer()

    def _paint_gradient(self, p, w, h, state, intensity):
        colors = blended_gradient(state.get("sun_alt", -30.0), 12, intensity, DEEP)
        grad = QLinearGradient(0.0, 0.0, 0.0, float(h))
        n = len(colors)
        for i, rgb in enumerate(colors):
            c = QColor(int(rgb[0]), int(rgb[1]), int(rgb[2]))
            grad.setColorAt(i / (n - 1), c)
        p.fillRect(QRectF(0, 0, w, h), grad)

    def _paint_glow_vignette(self, p, w, h, state, intensity):
        # Horizon glow: the lower sky gets a soft bloom from the real horizon colour.
        ring = sky_colors(state.get("sun_alt", -30.0), 12)
        hr, hg, hb = ring[-1]
        glow = QLinearGradient(0.0, h * 0.70, 0.0, float(h))
        glow.setColorAt(0.0, QColor(int(hr), int(hg), int(hb), 0))
        glow.setColorAt(1.0, QColor(min(255, int(hr) + 20), min(255, int(hg) + 18), min(255, int(hb) + 16),
                                   int(38 + 34 * intensity)))
        p.fillRect(QRectF(0, h * 0.70, w, h * 0.30), glow)
        # Slight edge vignette keeps dense text readable without flattening the sky.
        vig = QRadialGradient(QPointF(w * 0.5, h * 0.42), max(w, h) * 0.72)
        vig.setColorAt(0.0, QColor(0, 0, 0, 0))
        vig.setColorAt(0.70, QColor(0, 0, 0, 0))
        vig.setColorAt(1.0, QColor(0, 0, 0, int(34 + 26 * intensity)))
        p.fillRect(QRectF(0, 0, w, h), vig)

    def _paint_stars(self, p, w, h, state, intensity):
        rng = random.Random(20260417)
        area = max(0.35, min(1.7, (w * h) / float(1260 * 820)))
        count = int(round(185 * state.get("stars", 0.0) * area))
        p.setPen(Qt.PenStyle.NoPen)
        for _ in range(count):
            x = rng.random() * w
            y = rng.random() * h * 0.88
            # a few bright stars, mostly faint pinpoints
            mag = rng.random() ** 2.4
            r = 0.55 + 1.25 * mag
            alpha = int((42 + 150 * (1.0 - mag)) * (0.45 + 0.55 * intensity))
            tint = rng.choice(((214, 224, 255), (232, 232, 245), (255, 238, 214), (204, 220, 255)))
            p.setBrush(QColor(tint[0], tint[1], tint[2], max(0, min(210, alpha))))
            p.drawEllipse(QPointF(x, y), r, r)

    def _paint_moon_halo(self, p, w, h, state, intensity):
        alt = _clamp(state.get("moon_alt", 0.0), 0.0, 90.0)
        az = _finite(state.get("moon_az"), 180.0) % 360.0
        illum = _clamp(state.get("moon_illum", 0.0))
        x = w * (0.08 + 0.84 * (az / 360.0))
        y = h * (0.76 - 0.58 * (alt / 90.0))
        radius = min(w, h) * (0.10 + 0.10 * (alt / 90.0))
        # Soft halo: strong enough to notice on full Moon, barely there at new Moon / below horizon.
        below = _clamp((state.get("moon_alt", 0.0) + 3.0) / 6.0)
        strength = (0.25 + 0.75 * illum) * max(0.0, below) * (0.45 + 0.55 * intensity)
        halo = QRadialGradient(QPointF(x, y), radius)
        halo.setColorAt(0.0, QColor(240, 234, 205, int(62 * strength)))
        halo.setColorAt(0.35, QColor(226, 222, 200, int(24 * strength)))
        halo.setColorAt(1.0, QColor(200, 202, 214, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QPointF(x, y), radius, radius)

    def _render_horizon(self, w, h, state, intensity):
        pix = QPixmap(w, h)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            self._paint_horizon(p, w, h, state, intensity)
        finally:
            p.end()
        return pix

    def _paint_horizon(self, p, w, h, state, intensity):
        rng = random.Random(7331)
        base_y = h * 0.955
        pts = [QPointF(0, h), QPointF(0, base_y)]
        steps = max(10, int(w / 42))
        for i in range(steps + 1):
            x = w * i / steps
            # gentle hills with small treeline bumps
            y = base_y - h * (0.012 + 0.020 * math.sin(i * 0.7) ** 2 + rng.random() * 0.022)
            pts.append(QPointF(x, y))
        pts += [QPointF(w, base_y), QPointF(w, h)]
        alpha = int(150 + 80 * intensity)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(6, 9, 17, min(245, alpha)))
        p.drawPolygon(QPolygonF(pts))

    def _render_clouds(self, w, h, state, intensity):
        bands = state.get("bands") or {}
        extra = max(120, int(w * 0.16))
        pix = QPixmap(w + extra, h)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        try:
            specs = (("high", 0.14, 0.11, 9, (205, 214, 235), 0.50),
                     ("mid", 0.32, 0.12, 7, (196, 206, 228), 0.56),
                     ("low", 0.54, 0.13, 5, (176, 188, 212), 0.64))
            for key, y_center, y_spread, max_blobs, tint, alpha_scale in specs:
                pct = _finite(bands.get(key), None)
                if pct is None or pct <= 0:
                    continue
                pct = _clamp(pct, 0.0, 100.0)
                rng = random.Random(9100 + int(round(pct)) * 17 + len(key))
                blobs = max(1, int(round(max_blobs * (pct / 100.0))))
                alpha_base = int(min(70, (9.0 + 28.0 * pct / 100.0) * alpha_scale * (0.55 + 0.45 * intensity)))
                for _ in range(blobs):
                    cx = rng.random() * (w + extra)
                    cy = h * (y_center + (rng.random() - 0.5) * y_spread)
                    rx = (0.11 + 0.16 * rng.random()) * w * (0.75 + 0.55 * pct / 100.0)
                    ry = max(16.0, rx * (0.16 + 0.12 * rng.random()))
                    alpha = max(4, int(alpha_base * (0.65 + 0.55 * rng.random())))
                    grad = QRadialGradient(QPointF(cx, cy), max(rx, ry))
                    grad.setColorAt(0.0, QColor(tint[0], tint[1], tint[2], alpha))
                    grad.setColorAt(0.62, QColor(tint[0], tint[1], tint[2], max(2, alpha // 2)))
                    grad.setColorAt(1.0, QColor(tint[0], tint[1], tint[2], 0))
                    p.setBrush(grad)
                    p.drawEllipse(QPointF(cx, cy), rx, ry)
        finally:
            p.end()
        self._cloud_extra = extra
        return pix

    def cloud_offset(self):
        state = self._state or {}
        if not self._cloud_pixmap or not state.get("clouds_on"):
            return 0.0
        bands = state.get("bands") or {}
        speed = _clamp(_finite(bands.get("wind"), 0.0) or 0.0, 0.0, 60.0)
        wdir = _finite(bands.get("wdir"), None)
        sign = -1.0 if wdir is not None and 180.0 <= (wdir % 360.0) < 360.0 else 1.0
        if not state.get("motion"):
            # static, still slightly shifted by wind direction so it does not look centred
            return sign * min(40.0, 6.0 + speed * 0.6)
        amplitude = min(getattr(self, "_cloud_extra", 120) * 0.75, 30.0 + speed * 2.2)
        return sign * amplitude * math.sin(self._phase * 2.0 * math.pi)

    def paintEvent(self, event):
        if self.renderer == "gl":
            return
        p = QPainter(self)
        try:
            w, h = self.width(), self.height()
            if self._base_pixmap is not None and not self._base_pixmap.isNull():
                p.drawPixmap(0, 0, self._base_pixmap)
            else:
                p.fillRect(self.rect(), QColor(DEEP))
            if self._cloud_pixmap is not None and not self._cloud_pixmap.isNull():
                dx = self.cloud_offset()
                p.drawPixmap(int(round(dx)), 0, self._cloud_pixmap)
            if self._horizon_pixmap is not None and not self._horizon_pixmap.isNull():
                p.drawPixmap(0, 0, self._horizon_pixmap)
            # Darkened sidebar scrim so navigation text stays high-contrast over the sky.
            # Transparent-interface mode lets the sky show through with a much lighter scrim.
            sw = min(self._sidebar_width, w)
            if sw > 0:
                light = bool((self._state or {}).get("transparent_ui"))
                scrim = QLinearGradient(0.0, 0.0, float(sw), 0.0)
                if light:
                    scrim.setColorAt(0.0, QColor(8, 11, 18, 108))
                    scrim.setColorAt(0.86, QColor(9, 12, 20, 76))
                    scrim.setColorAt(1.0, QColor(9, 12, 20, 46))
                else:
                    scrim.setColorAt(0.0, QColor(8, 11, 18, 222))
                    scrim.setColorAt(0.86, QColor(9, 12, 20, 196))
                    scrim.setColorAt(1.0, QColor(9, 12, 20, 150))
                p.fillRect(QRectF(0, 0, sw, h), scrim)
                p.fillRect(QRectF(sw, 0, 1, h), QColor(255, 255, 255, 18))
        finally:
            p.end()
