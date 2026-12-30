"""Tests for the procedural OpenGL sky backdrop mapping and renderer wiring."""
import copy

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from astro.sun_moon import sun_altitude, sun_info
from config import DEFAULT_CONFIG
from gui.atmosphere import AtmosphereBackdrop, build_atmosphere_state
from gui.atmosphere_gl import (dusk_factor, night_factor, sky_shader_palette, sky_shader_params)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _analysis(cloud=60.0, low=30.0, mid=50.0, high=80.0):
    hours = [{"ts": 1_700_000_000 + k * 3600, "cloud": cloud, "low": low, "mid": mid, "high": high,
              "wind": 12.0, "wdir": 270.0, "pp": 5.0} for k in range(4)]
    return {"hours": hours, "tonight": {"dark": hours}}


def _state(**overrides):
    state = {
        "mode": "full", "intensity": 1.0, "motion": True,
        "sun_alt": -20.0, "sun_az": 300.0,
        "moon_alt": 30.0, "moon_az": 150.0, "moon_illum": 0.6,
        "clouds_on": True, "stars_on": True, "stars": 0.8,
        "bands": {"total": 40.0, "low": 20.0, "mid": 30.0, "high": 50.0,
                  "wind": 18.0, "wdir": 270.0},
    }
    state.update(overrides)
    return state


class TestSunInfo:
    def test_sun_info_matches_altitude_and_azimuth_range(self):
        ts, lat, lon = 1_700_025_200, 9.1769, 105.1524
        info = sun_info(ts, lat, lon)
        assert info["alt"] == pytest.approx(sun_altitude(ts, lat, lon))
        assert 0.0 <= info["az"] < 360.0

    def test_state_exposes_sun_azimuth_and_key_changes(self, qapp):
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["location"] = {"lat": 9.1769, "lon": 105.1524}
        a = _analysis()
        state = build_atmosphere_state(a, cfg, ts=1_700_025_200, page="tonight")
        assert 0.0 <= state["sun_az"] < 360.0
        assert state["sun_alt"] > 30.0


class TestShaderMapping:
    def test_dusk_and_night_factors_monotonic_and_bounded(self):
        assert dusk_factor(10.0) == 0.0
        assert night_factor(10.0) == 0.0
        assert dusk_factor(-18.0) == 1.0
        assert night_factor(-18.0) == 1.0
        assert 0.0 < dusk_factor(-6.0) < 1.0
        assert dusk_factor(-12.0) > dusk_factor(0.0) > dusk_factor(6.0)
        assert night_factor(-12.0) > night_factor(-7.0) > 0.0

    def test_palette_darkens_at_night_and_stays_unit_range(self):
        night = sky_shader_palette(-25.0)
        day = sky_shader_palette(30.0)
        keys = {"zen", "mid", "low", "hor", "sunc", "lit", "shd"}
        assert set(night) == keys
        assert set(day) == keys
        for palette in (night, day):
            for key in keys:
                rgb = palette[key]
                assert len(rgb) == 3
                assert all(0.0 <= c <= 1.0 for c in rgb)
        assert sum(sum(night[k]) for k in keys) < sum(sum(day[k]) for k in keys)

    def test_params_disabled_and_geometry(self):
        assert sky_shader_params(None, 800, 600)["enabled"] is False
        assert sky_shader_params(_state(mode="off"), 800, 600)["enabled"] is False
        assert sky_shader_params(_state(intensity=0.0), 800, 600)["enabled"] is False
        p = sky_shader_params(_state(), 1600, 900, sidebar_w=190)
        assert p["enabled"] is True
        assert p["hz"] == round(900 * 0.735)
        assert 41 <= p["th"] <= 157
        assert p["sun_radius"] == pytest.approx(900 * 0.022)
        assert 10.0 <= p["sun_radius"] <= 26.0
        assert 9.0 <= p["moon_radius"] <= 24.0
        assert 41 <= sky_shader_params(_state(), 150, 100)["th"] <= 157

    def test_sun_moon_visibility_phase_and_illumination(self):
        low = sky_shader_params(_state(sun_alt=-20.0, moon_alt=-20.0), 1600, 900)
        assert low["sun"][2] == 0.0
        assert low["moon"][2] == 0.0
        high = sky_shader_params(_state(sun_alt=12.0, moon_alt=25.0, moon_illum=0.42), 1600, 900)
        assert high["sun"][2] > 0.0
        assert high["moon"][2] > 0.0
        assert high["moon_illum"] == pytest.approx(0.42)
        px, py = high["moon_phase"]
        assert px * px + py * py == pytest.approx(1.0)

    def test_cloud_mapping_cover_switch_and_wind_direction(self):
        clear = sky_shader_params(_state(bands={"total": 0.0, "high": 0.0, "wind": 10.0, "wdir": 90.0}),
                                  1600, 900)
        cloudy = sky_shader_params(_state(bands={"total": 100.0, "high": 100.0, "wind": 10.0, "wdir": 90.0}),
                                   1600, 900)
        assert cloudy["cov"] < clear["cov"]
        assert cloudy["high"] > clear["high"]
        off = sky_shader_params(_state(clouds_on=False), 1600, 900)
        assert off["cov"] == 2.0
        assert off["high"] == 0.0
        assert off["drift"] == 0.0
        east = sky_shader_params(_state(clouds_on=True), 1600, 900)
        west = sky_shader_params(_state(clouds_on=True,
                                        bands={"total": 40.0, "high": 50.0, "wind": 18.0, "wdir": 20.0}),
                                 1600, 900)
        assert east["drift"] < 0.0 < west["drift"]

    def test_stars_follow_switches_daylight_and_intensity(self):
        day = sky_shader_params(_state(stars=0.0), 1200, 800)
        assert day["stars_alpha"] == 0.0
        off = sky_shader_params(_state(stars=0.8, stars_on=False), 1200, 800)
        assert off["stars_alpha"] == 0.0
        dim = sky_shader_params(_state(stars=0.8, intensity=0.4), 1200, 800)
        bright = sky_shader_params(_state(stars=0.8, intensity=1.0), 1200, 800)
        assert dim["stars_alpha"] > 0.0
        assert bright["stars_alpha"] > dim["stars_alpha"]

    def test_sidebar_and_intensity_are_echoed_and_clamped(self):
        p = sky_shader_params(_state(intensity=1.6), 1200, 800, sidebar_w=210)
        assert p["sidebar_w"] == 210.0
        assert p["intensity"] == 1.0
        p0 = sky_shader_params(_state(intensity=1.0), 1200, 800, sidebar_w=-5)
        assert p0["sidebar_w"] == 0.0


class _FakeGL(QObject):
    failed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.parent_widget = parent
        self.calls = []
        self.geometry_updates = 0
        self.shown = False
        self.hidden = False
        self.deleted = False
        self.advanced = []

    def setGeometry(self, rect):
        self.geometry_updates += 1

    def show(self):
        self.shown = True

    def hide(self):
        self.hidden = True

    def deleteLater(self):
        self.deleted = True

    def set_atmosphere(self, state, w, h, sidebar_w):
        self.calls.append((state, w, h, sidebar_w))

    def advance(self, dt):
        self.advanced.append(dt)


class TestAtmosphereBackdropGLWiring:
    def test_gl_mode_updates_widget_and_falls_back_to_painter(self, qapp, monkeypatch):
        created = []

        def make_gl(parent=None):
            gl = _FakeGL(parent)
            created.append(gl)
            return gl

        monkeypatch.setattr("gui.atmosphere.probe_opengl", lambda: True)
        monkeypatch.setattr("gui.atmosphere.SkyGLWidget", make_gl)
        w = AtmosphereBackdrop()
        w.resize(640, 400)
        w.show()
        qapp.processEvents()
        assert w.renderer == "gl"
        gl = created[-1]
        assert gl.shown is True
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["appearance"] = {"atmosphere": "full", "clouds": True, "stars": True, "motion": False,
                             "reduce_motion": False}
        a = _analysis()
        ts = 1_700_000_000
        assert w.update_state(a, cfg, ts=ts, page="tonight") is True
        assert w.render_count() == 1
        assert len(gl.calls) == 1
        state, sw, sh, sidebar = gl.calls[-1]
        assert state["mode"] == "full"
        assert (sw, sh, sidebar) == (640, 400, 190)
        # Same state/time/size: no GL refresh.
        assert w.update_state(a, cfg, ts=ts, page="tonight") is False
        assert len(gl.calls) == 1
        # Page change refreshes the widget with the new intensity.
        assert w.update_state(a, cfg, ts=ts, page="planner") is True
        assert len(gl.calls) == 2
        # Sidebar width change refreshes params.
        w.set_sidebar_width(220)
        assert gl.calls[-1][3] == 220
        # Resize moves the child and updates params dimensions.
        w.resize(700, 420)
        qapp.processEvents()
        assert gl.geometry_updates >= 2
        assert gl.calls[-1][1:3] == (700, 420)
        # Shader/context failure falls back to the QPainter renderer.
        gl.failed.emit()
        assert w.renderer == "painter"
        assert w._gl is None
        assert gl.hidden is True
        assert w._base_pixmap is not None
        assert w._cloud_pixmap is not None
        assert w._horizon_pixmap is not None
        w.close()

    def test_probe_false_keeps_painter_path(self, qapp, monkeypatch):
        monkeypatch.setattr("gui.atmosphere.probe_opengl", lambda: False)
        w = AtmosphereBackdrop()
        w.resize(640, 400)
        assert w.renderer == "painter"
        assert w._gl is None
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        w.update_state(_analysis(), cfg, ts=1_700_000_000, page="tonight")
        assert w._base_pixmap is not None
        w.close()
