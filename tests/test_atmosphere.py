"""Tests for the cached, weather-driven atmosphere backdrop."""
import copy

import pytest
from PySide6.QtWidgets import QApplication

from config import DEFAULT_CONFIG
from gui.atmosphere import (APPEARANCE_DEFAULTS, AtmosphereBackdrop, appearance_settings, blended_gradient,
                            build_atmosphere_state, cloud_bands, effective_motion, intensity_for, sky_stops,
                            star_density)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _analysis(cloud=60.0, low=30.0, mid=50.0, high=80.0):
    hours = [{"ts": 1_700_000_000 + k * 3600, "cloud": cloud, "low": low, "mid": mid, "high": high,
              "wind": 12.0, "wdir": 270.0, "pp": 5.0} for k in range(4)]
    return {"hours": hours, "tonight": {"dark": hours}}


class TestAppearanceHelpers:
    def test_defaults_and_partial_config(self):
        assert appearance_settings({}) == APPEARANCE_DEFAULTS
        assert appearance_settings(None) == APPEARANCE_DEFAULTS
        cfg = {"appearance": {"atmosphere": "SUBTLE", "clouds": False, "stars": "yes"}}
        got = appearance_settings(cfg)
        assert got["atmosphere"] == "subtle"
        assert got["clouds"] is False
        assert got["stars"] is True  # invalid type falls back to default
        assert got["transparent_ui"] is False and got["cursor_light"] is False
        assert got["idle_fade"] is False and got["idle_fade_seconds"] == 60
        assert appearance_settings({"appearance": {"atmosphere": "neon"}})["atmosphere"] == "full"
        custom = appearance_settings({"appearance": {
            "transparent_ui": True, "idle_fade": True, "idle_fade_seconds": 120, "cursor_light": True}})
        assert (custom["transparent_ui"], custom["idle_fade"], custom["idle_fade_seconds"],
                custom["cursor_light"]) == (True, True, 120, True)
        for bad in (0, -5, 99999, "nan", True, "abc"):
            assert appearance_settings({"appearance": {"idle_fade_seconds": bad}})["idle_fade_seconds"] == 60

    def test_intensity_per_page_and_off(self):
        full = intensity_for("tonight", {"appearance": {"atmosphere": "full"}})
        assert full == 1.0
        assert intensity_for("forecast", {}) > intensity_for("planner", {})
        assert intensity_for("planner", {}) > intensity_for("settings", {}) > 0.0
        subtle = intensity_for("tonight", {"appearance": {"atmosphere": "subtle"}})
        assert pytest.approx(subtle, abs=1e-6) == 0.55
        assert intensity_for("tonight", {"appearance": {"atmosphere": "off"}}) == 0.0
        assert intensity_for("unknown-page", {}) == pytest.approx(0.40)

    def test_motion_respects_switches(self):
        assert effective_motion({}) is True
        assert effective_motion({"appearance": {"motion": False}}) is False
        assert effective_motion({"appearance": {"reduce_motion": True}}) is False


class TestBackdropState:
    def test_sky_stops_and_blended_gradient(self):
        stops = sky_stops(45.0, 12)
        assert len(stops) == 12
        assert all(len(c) == 7 and c.startswith("#") for c in stops)
        # Daylight zenith is bluer/brighter than the horizon, and deeper at night.
        day = sky_stops(45.0, 12)
        night = sky_stops(-30.0, 12)
        assert day[0] != night[0]
        blended = blended_gradient(45.0, 12, strength=0.0)
        blended_full = blended_gradient(45.0, 12, strength=1.0)
        # Zero intensity is dark; full intensity keeps the real sky brighter.
        assert sum(blended[0]) < sum(blended_full[0])
        assert len(blended) == 12

    def test_star_density_requires_darkness_and_drops_with_cloud_and_light(self):
        assert star_density(0.0, 0.0, 3) == 0.0
        assert star_density(-5.0, 0.0, 3) == 0.0
        clear = star_density(-25.0, 0.0, 1)
        assert clear == pytest.approx(1.0)
        darker_sky = star_density(-25.0, 0.0, 3)
        assert 0.5 < darker_sky < clear
        assert star_density(-25.0, 80.0, 1) < clear
        assert star_density(-25.0, 0.0, 8) < clear
        # Partial darkness interpolates rather than jumping.
        assert 0.0 < star_density(-10.0, 0.0, 1) < clear

    def test_cloud_bands_from_dark_hours_or_nearest_hour(self):
        a = _analysis()
        bands = cloud_bands(a, ts=a["hours"][0]["ts"], page="tonight")
        assert bands["total"] == pytest.approx(60.0)
        assert bands["high"] == pytest.approx(80.0)
        assert bands["wind"] == pytest.approx(12.0)
        assert bands["wdir"] == pytest.approx(270.0)
        assert bands["has_layers"] is True
        # Forecast page uses the nearest hour, not the night mean.
        a2 = copy.deepcopy(a)
        a2["hours"][2].update({"cloud": 5.0, "low": 0.0, "mid": 0.0, "high": 5.0})
        near = cloud_bands(a2, ts=a2["hours"][2]["ts"], page="forecast")
        assert near["total"] == pytest.approx(5.0)
        assert cloud_bands({}, ts=0) is None
        assert cloud_bands(None) is None

    def test_build_state_tracks_data_settings_and_location(self, qapp):
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["appearance"] = {"atmosphere": "full", "clouds": True, "stars": True, "motion": False,
                             "reduce_motion": False}
        a = _analysis()
        cfg["location"] = {"lat": 9.1769, "lon": 105.1524}
        noon_ts = 1_700_025_200  # 12:13 local time at UTC+7
        day = build_atmosphere_state(a, cfg, ts=noon_ts, page="forecast")
        assert day["sun_alt"] > 30.0
        assert day["stars"] == 0.0  # no stars while the Sun is up
        assert day["intensity"] == pytest.approx(0.62)
        # Night at this longitude/latitude region.
        night_ts = 1_700_000_000  # 05:13 local, before sunrise
        night = build_atmosphere_state(a, cfg, ts=night_ts, page="forecast")
        assert night["stars"] > 0.0
        assert night["clouds_on"] is True
        assert night["motion"] is False
        # Turning clouds off or atmosphere off flips the state flags.
        cfg["appearance"]["clouds"] = False
        assert build_atmosphere_state(a, cfg, ts=night_ts, page="forecast")["clouds_on"] is False
        cfg["appearance"]["transparent_ui"] = True
        assert build_atmosphere_state(a, cfg, ts=night_ts, page="forecast")["transparent_ui"] is True
        cfg["appearance"]["atmosphere"] = "off"
        assert build_atmosphere_state(a, cfg, ts=night_ts, page="forecast")["intensity"] == 0.0


class TestAtmosphereBackdrop:
    def test_cached_rendering_and_invalidation(self, qapp):
        w = AtmosphereBackdrop(force_painter=True)
        w.resize(640, 400)
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        a = _analysis()
        ts = 1_700_000_000
        assert w.update_state(a, cfg, ts=ts, page="tonight") is True
        assert w.render_count() == 1
        key = w.cache_key()
        # Same data/time/size/settings: no repaint.
        assert w.update_state(a, cfg, ts=ts, page="tonight") is False
        assert w.render_count() == 1
        assert w.cache_key() == key
        # Settings change rebuilds.
        cfg["appearance"] = dict(cfg["appearance"], atmosphere="off")
        assert w.update_state(a, cfg, ts=ts, page="tonight") is True
        assert w.render_count() == 2
        assert w._cloud_pixmap is None
        assert w._horizon_pixmap is None
        # Page change with atmosphere on rebuilds with the new intensity.
        cfg["appearance"] = dict(cfg["appearance"], atmosphere="full")
        w.update_state(a, cfg, ts=ts, page="tonight")
        before = w.render_count()
        assert w.update_state(a, cfg, ts=ts, page="planner") is True
        assert w.render_count() == before + 1
        # Resize forces a rebuild.
        w.resize(700, 420)
        assert w.render_count() == before + 1
        w.close()

    def test_cloud_switches_control_pixmaps_and_offset(self, qapp):
        w = AtmosphereBackdrop(force_painter=True)
        w.resize(400, 300)
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["appearance"] = {"atmosphere": "full", "clouds": True, "stars": True, "motion": True,
                             "reduce_motion": False}
        a = _analysis(cloud=100.0, low=100.0, mid=100.0, high=100.0)
        w.update_state(a, cfg, ts=1_700_000_000, page="tonight")
        assert w._cloud_pixmap is not None
        assert w._horizon_pixmap is not None
        assert isinstance(w.cloud_offset(), float)
        # No cloud forecast -> no cloud layer, but the horizon remains.
        assert w.update_state({"hours": [], "tonight": {}}, cfg, ts=1_700_000_000, page="tonight") is True
        assert w._cloud_pixmap is None
        assert w._horizon_pixmap is not None
        assert w.cloud_offset() == 0.0
        w.close()
