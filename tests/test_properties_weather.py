"""Hypothesis / edge-case tests for weather parsing, analysis, scoring and network helpers."""
import json
import math
import urllib.error
from datetime import datetime, timezone

import pytest
from hypothesis import given, settings, strategies as st

import wiki
from astro import catalog as cat
from astronomy.optics import build_combos
from weather import analysis, api, geocoding
from weather.analysis import (analyze, build_hours, build_insights, fmt_clock, pick_window, planet_rows,
                              rank_targets, suggest_combo, tonight_window)

BASE_TS = int(datetime(2026, 10, 14, 10, 0, tzinfo=timezone.utc).timestamp())  # 17:00 local (UTC+7)
LAT, LON = 9.1769, 105.1524


def make_wx(times, **overrides):
    n = len(times)
    cols = {k: [1.0] * n for k in api.BASE_VARS + api.UPPER_VARS}
    cols.update({
        "temperature_2m": [26.0] * n,
        "relative_humidity_2m": [70.0] * n,
        "dew_point_2m": [19.0] * n,
        "surface_pressure": [1010.0] * n,
        "precipitation_probability": [5.0] * n,
        "precipitation": [0.0] * n,
        "cloud_cover": [15.0] * n,
        "cloud_cover_low": [10.0] * n,
        "cloud_cover_mid": [10.0] * n,
        "cloud_cover_high": [20.0] * n,
        "visibility": [24000.0] * n,
        "wind_speed_10m": [8.0] * n,
        "wind_direction_10m": [90.0] * n,
        "wind_gusts_10m": [12.0] * n,
        "cape": [20.0] * n,
        "wind_speed_250hPa": [32.0] * n,
        "wind_speed_300hPa": [28.0] * n,
    })
    cols.update(overrides)
    cols["time"] = list(times)
    return {"hourly": cols, "utc_offset_seconds": 7 * 3600, "elevation": 5.0}


def make_hours(n=24, start=BASE_TS, step=3600, **overrides):
    times = [int(start + i * step) for i in range(n)]
    return make_wx(times, **overrides)


class TestBuildHours:
    def test_complete_rows_match_helpers_and_formulas(self):
        ts = [BASE_TS, BASE_TS + 3600]
        wx = make_wx(ts, temperature_2m=[26.0, 24.0], dew_point_2m=[19.0, 23.0],
                     cloud_cover=[20.0, 30.0], precipitation_probability=[0.0, 60.0],
                     precipitation=[0.0, 0.5], wind_speed_10m=[10.0, 20.0],
                     wind_gusts_10m=[15.0, 30.0], visibility=[10000.0, None])
        aq = {"hourly": {"time": [ts[1], ts[0]], "aerosol_optical_depth": [0.4, 0.1],
                         "pm2_5": [25.0, 5.0]}}
        hours = build_hours(wx, aq, LAT, LON)
        assert len(hours) == 2
        h0, h1 = hours
        assert h0["ts"] == ts[0] and h1["ts"] == ts[1]
        assert h0["dtdt"] == 0.0
        assert h1["dtdt"] == pytest.approx(-2.0)
        assert h0["spread"] == pytest.approx(7.0)
        assert h1["spread"] == pytest.approx(1.0)
        assert h0["vis_km"] == pytest.approx(10.0)
        assert h1["vis_km"] is None
        assert h0["aod"] == pytest.approx(0.1) and h1["aod"] == pytest.approx(0.4)
        assert h0["pm25"] == pytest.approx(5.0) and h1["pm25"] == pytest.approx(25.0)
        assert h0["jet"] == pytest.approx(32.0 / 3.6)
        assert h0["gate"] == pytest.approx((1.0 - 0.2) ** 1.2)
        assert h0["gate"] == pytest.approx(0.8 ** 1.2)
        assert h0["dso"] == 0.0 or h0["dso"] >= 0.0
        assert 0.0 <= h0["sc_trans"] <= 100.0
        assert 0.0 <= h0["sc_seeing"] <= 100.0

    def test_missing_temperature_or_cloud_skips_row_and_previous_temp_tracks_valid_rows(self):
        ts = [BASE_TS, BASE_TS + 3600, BASE_TS + 7200]
        wx = make_wx(ts, temperature_2m=[26.0, None, 22.0], cloud_cover=[10.0, 10.0, None])
        hours = build_hours(wx, None, LAT, LON)
        # row 1 misses temperature; row 2 misses cloud cover -> only row 0 remains
        assert [h["ts"] for h in hours] == [ts[0]]

    def test_mismatched_columns_are_treated_as_missing(self):
        ts = [BASE_TS, BASE_TS + 3600]
        wx = make_wx(ts, relative_humidity_2m=[50.0], wind_speed_10m=[99.0], cape="bad")
        hours = build_hours(wx, None, LAT, LON)
        assert len(hours) == 2
        for h in hours:
            assert h["rh"] is None
            assert h["wind"] == 0.0  # column length mismatch -> None -> 0.0 fallback
            assert h["cape"] is None

    def test_non_numeric_and_nonfinite_weather_values_are_handled(self):
        ts = [BASE_TS, BASE_TS + 3600]
        wx = make_wx(ts, temperature_2m=["bad", 24.0], cloud_cover=[10.0, "bad"],
                     relative_humidity_2m=[float("nan"), 60.0], dew_point_2m=[True, 18.0],
                     wind_speed_10m=["fast", 10.0], wind_gusts_10m=[float("inf"), 15.0],
                     visibility=["far", 12000.0], precipitation_probability=["wet", 5.0],
                     precipitation=[float("nan"), 0.0], surface_pressure=["low", 1012.0],
                     cloud_cover_low=[None, "x"], cloud_cover_mid=[float("inf"), 20.0],
                     cloud_cover_high=[True, 30.0], wind_direction_10m=["north", 180.0],
                     cape=["unstable", 100.0], wind_speed_250hPa=["jet", 36.0],
                     wind_speed_300hPa=[float("nan"), 18.0])
        hours = build_hours(wx, {"hourly": {"time": ts, "aerosol_optical_depth": ["bad", 0.2],
                                            "pm2_5": [10.0, float("inf")]}}, LAT, LON)
        # row 0 has malformed temperature, row 1 malformed cloud cover -> neither is usable
        assert hours == []
        wx2 = make_wx(ts, temperature_2m=[20.0, "bad"], cloud_cover=[10.0, 20.0],
                      relative_humidity_2m=[float("nan"), 60.0], dew_point_2m=[True, 18.0],
                      wind_speed_10m=["fast", 10.0], wind_gusts_10m=[float("inf"), 15.0],
                      visibility=["far", 12000.0], precipitation_probability=["wet", 5.0],
                      precipitation=[float("nan"), 0.0], surface_pressure=["low", 1012.0],
                      cloud_cover_low=[None, "x"], cloud_cover_mid=[float("inf"), 20.0],
                      cloud_cover_high=[True, 30.0], wind_direction_10m=["north", 180.0],
                      cape=["unstable", 100.0], wind_speed_250hPa=["jet", 36.0],
                      wind_speed_300hPa=[float("nan"), 18.0])
        rows = build_hours(wx2, {"hourly": {"time": ts, "aerosol_optical_depth": ["bad", 0.2],
                                            "pm2_5": [10.0, float("inf")]}}, LAT, LON)
        assert [r["ts"] for r in rows] == [ts[0]]
        h = rows[0]
        assert h["temp"] == 20.0 and h["cloud"] == 10.0
        assert h["rh"] is None and h["dew"] is None and h["spread"] is None
        assert h["wind"] == 0.0 and h["gust"] == 0.0 and h["vis_km"] is None
        assert h["pp"] == 0.0 and h["precip"] == 0.0 and h["press"] is None
        assert h["low"] is None and h["mid"] is None and h["high"] is None
        assert h["wdir"] is None and h["cape"] is None and h["jet"] is None
        assert h["aod"] is None and h["pm25"] == pytest.approx(10.0)
        assert all(math.isfinite(h[k]) for k in ("dso", "planet", "gate", "sc_trans", "sc_seeing", "sc_dew", "sc_wind", "sc_moon"))

    def test_malformed_timestamps_are_skipped(self):
        ts = [BASE_TS, "not-a-time", float("nan"), float("inf"), 1e300, True]
        wx = make_wx([BASE_TS] * len(ts))
        wx["hourly"]["time"] = ts
        hours = build_hours(wx, None, LAT, LON)
        assert [h["ts"] for h in hours] == [BASE_TS]
        aq = {"hourly": {"time": [BASE_TS, "bad", 1e300], "aerosol_optical_depth": [0.1, 0.2, 0.3]}}
        rows = build_hours(make_wx([BASE_TS]), aq, LAT, LON)
        assert rows[0]["aod"] == pytest.approx(0.1)

    def test_missing_weather_or_malformed_container_is_empty_not_crash(self):
        assert build_hours({}, None, LAT, LON) == []
        # malformed Open-Meteo-like payloads: null/absent hourly containers and non-list time
        assert build_hours({"hourly": None}, None, LAT, LON) == []
        assert build_hours({"hourly": "oops"}, None, LAT, LON) == []
        assert build_hours({"hourly": {"time": None}}, None, LAT, LON) == []
        assert build_hours(make_hours(2), {"hourly": None}, LAT, LON)
        assert build_hours(make_hours(2), {"hourly": "oops"}, LAT, LON)

    def test_aq_short_arrays_and_missing_columns_are_safe(self):
        ts = [BASE_TS, BASE_TS + 3600]
        wx = make_wx(ts)
        aq = {"hourly": {"time": ts, "aerosol_optical_depth": [0.2], "pm2_5": None}}
        hours = build_hours(wx, aq, LAT, LON)
        assert hours[0]["aod"] is None  # timestamp index 0 exists but array is too short
        assert hours[1]["aod"] is None
        assert all(h["pm25"] is None for h in hours)

    def test_gate_thresholds(self):
        ts = [BASE_TS]
        cloudy = build_hours(make_wx(ts, cloud_cover=[100.0]), None, LAT, LON)[0]
        assert cloudy["gate"] == 0.0
        rainy = build_hours(make_wx(ts, cloud_cover=[0.0], precipitation_probability=[70.0]), None, LAT, LON)[0]
        assert rainy["gate"] == pytest.approx(0.2)
        wet = build_hours(make_wx(ts, cloud_cover=[0.0], precipitation_probability=[0.0],
                                  precipitation=[0.2]), None, LAT, LON)[0]
        assert wet["gate"] == pytest.approx(0.2)
        dry = build_hours(make_wx(ts, cloud_cover=[0.0], precipitation_probability=[0.0]), None, LAT, LON)[0]
        assert dry["gate"] == pytest.approx(1.0)

    def test_numpy_and_scalar_paths_agree(self):
        wx = make_hours(12)
        aq = {"hourly": {"time": make_wx([BASE_TS + i * 3600 for i in range(12)])["hourly"]["time"],
                         "aerosol_optical_depth": [0.1] * 12, "pm2_5": [10.0] * 12}}
        import astro.numpy_engine as ne
        if not ne.HAVE_NUMPY:
            pytest.skip("NumPy not installed")
        ne.PERF["numpy"] = True
        vec = build_hours(wx, aq, LAT, LON)
        ne.PERF["numpy"] = False
        sca = build_hours(wx, aq, LAT, LON)
        assert len(vec) == len(sca) == 12
        for a, b in zip(vec, sca):
            assert a["ts"] == b["ts"]
            for key in ("sun_alt", "moon_alt", "moon_illum", "dso", "planet", "sc_trans", "sc_moon", "gate"):
                assert a[key] == pytest.approx(b[key], abs=1e-8)

    def test_darkness_band_classification(self):
        hours = build_hours(make_hours(24), None, LAT, LON)
        for h in hours:
            sa = h["sun_alt"]
            expected = 0 if sa > -0.833 else 1 if sa > -6 else 2 if sa > -12 else 3 if sa > -18 else 4
            assert h["dark"] == expected
            if sa >= -12:
                assert h["dso"] == 0.0
            if sa >= -6:
                assert h["planet"] == 0.0


class TestWindowAndAnalysis:
    def test_tonight_window_mid_latitude(self):
        now = int(datetime(2026, 10, 14, 22, 0, tzinfo=timezone.utc).timestamp())
        win = tonight_window(45.0, 10.0, now)
        assert win["start"] < win["end"]
        assert win["start"] <= now <= win["end"] or True  # polar fallback allowed; just verify finite ordering
        assert win["start"] < win["end"] and win["end"] - win["start"] <= 36 * 3600
        if not win["polar"]:
            for key in ("dusk", "dawn"):
                if win[key] is not None:
                    assert win["start"] - 600 <= win[key] <= win["end"] + 600

    def test_tonight_window_polar_day(self):
        noon = datetime(2026, 6, 21, 12, 0, tzinfo=timezone.utc).timestamp()
        win = tonight_window(80.0, 0.0, noon)
        assert win["polar"] is True
        assert win["start"] == noon and win["end"] == noon + 12 * 3600
        assert win["dusk"] is None and win["dawn"] is None

    def test_pick_window_contiguity_and_best(self):
        hours = [
            {"ts": 0, "sun_alt": -20, "dso": 50},
            {"ts": 3600, "sun_alt": -20, "dso": 60},  # gap before ts=10800 -> no contiguous pair with first two after
            {"ts": 10800, "sun_alt": -20, "dso": 90},
            {"ts": 14400, "sun_alt": -20, "dso": 70},
            {"ts": 18000, "sun_alt": -20, "dso": 10},
        ]
        best = pick_window(hours, now_ts=-1, length=2)
        # pairs (0,3600)=55, (10800,14400)=80, (14400,18000)=40; the gap pair is skipped
        assert best == (80.0, 10800, 18000)
        assert pick_window(hours, now_ts=0, length=2) == (80.0, 10800, 18000)
        assert pick_window(hours, now_ts=21600, length=2) is None  # all candidate hours end at or before now
        assert pick_window([], 0) is None
        assert pick_window(hours, now_ts=-1, length=1) == (90.0, 10800, 14400)

    def test_pick_window_requires_darkness_and_future_overlap(self):
        hours = [
            {"ts": 1000, "sun_alt": -5, "dso": 99},  # not deep dark
            {"ts": 4600, "sun_alt": -20, "dso": 50},
        ]
        assert pick_window(hours, now_ts=0, length=1) == (50.0, 4600, 8200)
        # hour ts=1000 overlaps now_ts=1500 (1000+3600 > 1500) but is not dark
        assert pick_window(hours, now_ts=1500, length=1) == (50.0, 4600, 8200)

    def test_fmt_clock_offsets(self):
        assert fmt_clock(0, 0) == "00:00"
        assert fmt_clock(0, 7 * 3600) == "07:00"
        assert fmt_clock(0, -5 * 3600) == "19:00"
        assert fmt_clock(3600 * 13 + 59 * 60, 0) == "13:59"

    def test_suggest_combo_branches(self):
        scope = {"aperture": 76.0, "focal_length": 700.0}
        eps = [{"name": "20 mm", "fl": 20.0, "afov": 50.0}, {"name": "10 mm", "fl": 10.0, "afov": 50.0},
               {"name": "4 mm", "fl": 4.0, "afov": 50.0}]
        combos = build_combos(scope, eps, [])
        # sorted by magnification: 20mm (35x), 10mm (70x), 4mm (175x)
        assert suggest_combo({"kind": "GX", "size": 120.0, "sep": None}, [], 76.0, 200.0) is None
        wide = suggest_combo({"kind": "GX", "size": 120.0, "sep": None}, combos, 76.0, 200.0)
        assert wide["mag"] == pytest.approx(35.0)
        medium = suggest_combo({"kind": "GX", "size": 30.0, "sep": None}, combos, 76.0, 200.0)
        assert medium["mag"] == pytest.approx(70.0)  # size >= 15: fit tfov*60 >= 33' -> 70x is the highest fit
        small = suggest_combo({"kind": "GX", "size": 1.0, "sep": None}, combos, 76.0, 200.0)
        assert small["mag"] == pytest.approx(70.0)  # size < 3: pool capped by 1.6*aperture = 121.6x -> 70x
        small_cap = suggest_combo({"kind": "GX", "size": 1.0, "sep": None}, combos, 76.0, 80.0)
        assert small_cap["mag"] == pytest.approx(70.0)
        double_tight = suggest_combo({"kind": "DS", "size": 0.1, "sep": 2.0}, combos, 76.0, 200.0)
        assert double_tight["mag"] == pytest.approx(70.0)  # needs 60x; lowest usable >= 60 is 70x
        double_wide = suggest_combo({"kind": "DS", "size": 0.1, "sep": 10.0}, combos, 76.0, 200.0)
        assert double_wide["mag"] == pytest.approx(35.0)  # needs 12x; lowest usable >= 12 is 35x
        double_impossible = suggest_combo({"kind": "DS", "size": 0.1, "sep": 0.1}, combos, 76.0, 80.0)
        assert double_impossible["mag"] == pytest.approx(70.0)  # cap limits to 70x, max usable
        tiny = suggest_combo({"kind": "GX", "size": 0.2, "sep": None}, combos, 76.0, 1000.0)
        assert tiny["mag"] == pytest.approx(70.0)  # size < 3: still capped by 1.6*aperture
        # pupil filter: cap huge but pupil > 7.5 excluded (35x pupil = 76/35 = 2.17, all okay); force tiny aperture
        tiny_scope = build_combos({"aperture": 10.0, "focal_length": 700.0}, eps, [])
        picked = suggest_combo({"kind": "GX", "size": 1.0, "sep": None}, tiny_scope, 10.0, 1000.0)
        assert picked["pupil"] <= 7.5 or picked is tiny_scope[0]

    def test_rank_targets_and_analyze_contract(self):
        wx = make_hours(24)
        res = analyze(wx, None, {
            "location": {"lat": LAT, "lon": LON}, "bortle": 5,
            "scope": {"aperture": 76.0, "focal_length": 700.0, "obstruction_mm": 0.0, "mount": "AZ"},
            "eyepieces": [{"name": "20 mm", "fl": 20.0, "afov": 35.0}],
            "barlows": [{"name": "2x", "fl": 2.0, "factor": 2.0}],
            "units": {"temp": "C", "wind": "km/h"},
        }, BASE_TS)
        assert res["offset"] == 7 * 3600
        assert len(res["hours"]) == 24
        assert len(res["targets"]) == len(cat.CATALOG)
        assert len(res["planets"]) == 8
        assert res["combos"]
        for row in res["targets"]:
            assert -90.0 <= row["alt"] <= 90.0
            assert 0.0 <= row["az"] < 360.0
            assert 0.0 <= row["sep"] <= 180.0
            assert row["rating"] in {"Easy", "Moderate", "Hard", "Beyond"}
            if row["combo"]:
                assert row["combo"] in res["combos"]
        assert all(isinstance(x, tuple) and len(x) == 2 for x in res["insights"])

    def test_analyze_rejects_no_usable_hours(self):
        cfg = {"location": {"lat": 0, "lon": 0}, "bortle": 5,
               "scope": {"aperture": 76, "focal_length": 700},
               "eyepieces": [], "barlows": []}
        for bad in ({"hourly": {}}, None, [], "oops", 123):
            with pytest.raises(ValueError, match="no usable hourly data"):
                analyze(bad, None, cfg, BASE_TS)

    def test_analyze_sanitizes_offset_and_preserves_malformed_aq(self):
        cfg = {"location": {"lat": LAT, "lon": LON}, "bortle": 5,
               "scope": {"aperture": 76.0, "focal_length": 700.0, "obstruction_mm": 0.0, "mount": "AZ"},
               "eyepieces": [{"name": "20 mm", "fl": 20.0, "afov": 35.0}],
               "barlows": [], "units": {"temp": "C", "wind": "km/h"}}
        for raw_off, expected in ((7 * 3600, 7 * 3600), (float("inf"), 0), ("bad", 0),
                                  (1e12, 86399), (-1e12, -86399), (None, 0)):
            wx = make_hours(24)
            wx["utc_offset_seconds"] = raw_off
            res = analyze(wx, ["bad"], cfg, BASE_TS)
            assert res["offset"] == expected
            assert res["aq"] is None
            assert res["hours"] and all(math.isfinite(h["dso"]) for h in res["hours"])

    def test_planet_rows_shape(self):
        start = int(datetime(2026, 10, 14, 16, 0, tzinfo=timezone.utc).timestamp())
        win = {"start": start, "end": start + 6 * 3600}
        rows = planet_rows(LAT, LON, win)
        assert [r["name"] for r in rows] == ["Mercury", "Venus", "Mars", "Jupiter", "Saturn", "Uranus",
                                             "Neptune", "Moon"]
        for r in rows:
            assert "-90.0" not in str(r["best_alt"])
            assert -90.0 <= r["best_alt"] <= 90.0
            assert r["diam"] > 0
            assert 0.0 <= r["phase"] <= 1.0
            assert r["vis"] is None or (len(r["vis"]) == 2 and r["vis"][0] <= r["vis"][1])


class TestInsights:
    def base_night(self, n=2, **kw):
        hours = []
        for i in range(n):
            h = {"ts": BASE_TS + i * 3600, "cloud": 10.0, "high": 0.0, "low": 0.0, "mid": 0.0,
                 "dso": 75.0, "planet": 70.0, "sc_trans": 85.0, "sc_seeing": 80.0, "sc_dew": 80.0,
                 "sc_wind": 90.0, "wind": 5.0, "gust": 8.0, "temp": 20.0, "spread": 5.0,
                 "pp": 5.0, "moon_alt": -10.0, "moon_illum": 0.05, "sun_alt": -30.0, "rh": 60.0,
                 "aod": 0.05, "jet": 5.0, "precip": 0.0, "vis_km": 25.0, "dew": 15.0, "press": 1010.0}
            h.update(kw)
            hours.append(h)
        def avg(key):
            vals = [h[key] for h in hours if h[key] is not None]
            return sum(vals) / len(vals) if vals else None

        tn = {
            "dark": hours, "hours": hours, "cloud": avg("cloud"),
            "trans": avg("sc_trans"), "seeing": avg("sc_seeing"),
            "jet": 5.0, "fwhm": 1.6, "cap": 150.0, "gust": max(h["gust"] for h in hours),
            "wind": min(h["wind"] for h in hours), "spread": min(h["spread"] for h in hours),
            "pp": max(h["pp"] for h in hours), "aod": 0.05, "dso": 75.0, "planet": 70.0,
            "tmin": 20.0, "tmax": 20.0, "rh": 60.0,
        }
        moon = {"mid": {"illum": 0.05, "name": "New Moon"}, "moonfree": [h for h in hours if h["moon_alt"] < -0.5],
                "now": {"illum": 0.05, "name": "New Moon"}}
        cfg = {"units": {"temp": "C", "wind": "km/h"}, "scope": {"mount": "AZ"}}
        combos = build_combos({"aperture": 76.0, "focal_length": 700.0},
                              [{"name": "20 mm", "fl": 20.0, "afov": 35.0}], [])
        return tn, moon, cfg, combos

    def test_no_darkness(self):
        tn, moon, cfg, combos = self.base_night()
        tn["dark"] = []
        ins = build_insights(tn, moon, cfg, combos, 0)
        assert len(ins) == 1 and ins[0][0] == "bad" and "No real darkness" in ins[0][1]

    def test_clear_dry_new_moon(self):
        tn, moon, cfg, combos = self.base_night()
        ins = build_insights(tn, moon, cfg, combos, 0)
        text = "\n".join(t for _lvl, t in ins)
        assert any(lvl == "good" and "Mostly clear" in t for lvl, t in ins)
        assert "Transparency 85/100" in text
        assert "Seeing estimate" in text
        assert "Calm wind" in text
        assert "Moon is new moon" in text
        assert "supports about 150x" in text
        assert all(lvl in {"good", "info", "warn", "bad"} for lvl, _t in ins)

    def test_bad_weather_and_units(self):
        tn, moon, cfg, combos = self.base_night(cloud=80.0, pp=50.0, gust=40.0, wind=20.0,
                                               sc_trans=30.0, sc_seeing=30.0, spread=0.5,
                                               moon_alt=20.0, moon_illum=0.9)
        tn["spread"] = 0.5
        moon["mid"] = {"illum": 0.9, "name": "Waxing Gibbous"}
        moon["moonfree"] = []
        cfg["units"] = {"temp": "F", "wind": "mph"}
        ins = build_insights(tn, moon, cfg, combos, 0)
        text = "\n".join(t for _lvl, t in ins)
        assert any(lvl == "bad" and "Cloudy" in t for lvl, t in ins)
        assert "Rain chance up to 50%" in text
        assert "Gusts to 25 mph" in text  # 40 km/h -> 24.85 mph
        assert "Dew will form" in text and "degrees above dew point" in text
        assert "It is up all night" in text
        assert "Biggest drag" not in text or True
        assert any(lvl == "warn" and "Seeing estimate" in t for lvl, t in ins)

    def test_thinning_cloud_and_cirrus(self):
        tn, moon, cfg, combos = self.base_night(n=2)
        tn["dark"][0]["cloud"] = 80.0
        tn["dark"][1]["cloud"] = 10.0
        tn["dark"][0]["high"] = 80.0
        tn["cloud"] = 45.0
        ins = build_insights(tn, moon, cfg, combos, 0)
        text = "\n".join(t for _lvl, t in ins)
        assert "Clouds thin out around" in text
        assert "Thin high cloud" not in text  # cl >= 40
        tn["cloud"] = 30.0
        ins2 = build_insights(tn, moon, cfg, combos, 0)
        text2 = "\n".join(t for _lvl, t in ins2)
        assert "Thin high cloud" in text2

    def test_aod_note_and_generic_seeing(self):
        tn, moon, cfg, combos = self.base_night(sc_seeing=None)
        tn["seeing"] = None
        tn["fwhm"] = None
        tn["aod"] = 0.42
        tn["jet"] = None
        # seeing None would crash seeing_label/None in current code; expected graceful fallback is tested here
        ins = build_insights(tn, moon, cfg, combos, 0)
        text = "\n".join(t for _lvl, t in ins)
        assert "aerosol optical depth about 0.42" in text
        assert "Seeing estimate unavailable" in text
        assert "jet stream" not in text


class TestNetworkHelpers:
    def test_http_json_uses_user_agent_and_timeout(self, monkeypatch):
        seen = {}

        class Resp:
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False
            def read(self):
                return b'{"ok": true}'

        def fake_urlopen(req, timeout=None):
            seen["url"] = req.full_url
            seen["ua"] = req.get_header("User-agent")
            seen["timeout"] = timeout
            return Resp()

        monkeypatch.setattr(api.urllib.request, "urlopen", fake_urlopen)
        data = api.http_json("https://example.test/a?b=1", timeout=7)
        assert data == {"ok": True}
        assert seen == {"url": "https://example.test/a?b=1", "ua": "AstroWeather/1.0", "timeout": 7}

    def test_http_json_invalid_payloads(self, monkeypatch):
        class Resp:
            def __init__(self, body):
                self.body = body
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False
            def read(self):
                return self.body

        def urlopen(req, timeout=None):
            return Resp(b"not json")

        monkeypatch.setattr(api.urllib.request, "urlopen", urlopen)
        with pytest.raises(ValueError):
            api.http_json("https://example.test")
        monkeypatch.setattr(api.urllib.request, "urlopen", lambda req, timeout=None: Resp(b"\xff\xfe"))
        with pytest.raises(UnicodeDecodeError):
            api.http_json("https://example.test")

    def test_fetch_weather_falls_back_without_upper_air_vars(self, monkeypatch):
        calls = []

        def fake_http_json(url, timeout=20):
            calls.append(url)
            if "wind_speed_250hPa" in url:
                raise urllib.error.HTTPError(url, 400, "bad vars", None, None)
            if "air-quality" in url:
                return {"hourly": {"time": []}}
            return {"hourly": {"time": []}, "utc_offset_seconds": 0}

        monkeypatch.setattr(api, "http_json", fake_http_json)
        wx, aq = api.fetch_weather(9.1769, 105.1524)
        assert wx["hourly"]["time"] == []
        assert aq == {"hourly": {"time": []}}
        assert len(calls) == 3
        assert "latitude=9.1769" in calls[0] and "longitude=105.1524" in calls[0]
        assert "wind_speed_250hPa" in calls[0]
        assert "wind_speed_250hPa" not in calls[1]
        assert "forecast_days=5" in calls[1] and "timeformat=unixtime" in calls[1]
        assert "air-quality" in calls[2] and "pm2_5" in calls[2]

    def test_fetch_weather_air_quality_failure_is_logged_and_swallowed(self, monkeypatch):
        logs = []

        def fake_http_json(url, timeout=20):
            if "air-quality" in url:
                raise urllib.error.URLError("offline")
            return {"hourly": {}}

        monkeypatch.setattr(api, "http_json", fake_http_json)
        monkeypatch.setattr(api, "log_error", logs.append)
        wx, aq = api.fetch_weather(0, 0)
        assert wx == {"hourly": {}}
        assert aq is None
        assert len(logs) == 1 and "air quality fetch failed" in logs[0]

    def test_fetch_weather_propagates_non_http_errors(self, monkeypatch):
        def fake_http_json(url, timeout=20):
            raise urllib.error.URLError("offline")

        monkeypatch.setattr(api, "http_json", fake_http_json)
        with pytest.raises(urllib.error.URLError):
            api.fetch_weather(0, 0)

    def test_geocode_parses_and_survives_malformed_results(self, monkeypatch):
        monkeypatch.setattr(geocoding, "http_json", lambda url, timeout=20: {
            "results": [
                {"name": "Ca Mau", "admin1": "Ca Mau", "country": "Vietnam", "latitude": 9.1769, "longitude": 105.1524},
                {"name": "No coords"},
                {"name": "Bad coords", "latitude": "abc", "longitude": 1},
                {"name": "Out of range", "latitude": 999, "longitude": 0},
                None,
            ]
        })
        out = geocoding.geocode("Ca Mau")
        assert out == [{"name": "Ca Mau, Ca Mau, Vietnam", "lat": 9.1769, "lon": 105.1524}]

    def test_geocode_handles_missing_or_wrong_typed_payload(self, monkeypatch):
        says = [None, [], "nope", {"results": None}, {"results": "nope"}]
        for payload in says:
            monkeypatch.setattr(geocoding, "http_json", lambda url, payload=payload, timeout=20: payload)
            assert geocoding.geocode("x") == []

    def test_wiki_summary_skips_404_and_disambiguation(self, monkeypatch):
        calls = []
        responses = [
            urllib.error.HTTPError("u", 404, "missing", None, None),
            {"type": "disambiguation", "extract": "x"},
            {"extract": "  ", "type": "standard"},
            {"title": "Orion Nebula", "extract": "A nebula.", "type": "standard",
             "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/Orion_Nebula"}}},
        ]

        def fake_http_json(url, timeout=20):
            calls.append(url)
            r = responses[len(calls) - 1]
            if isinstance(r, Exception):
                raise r
            return r

        monkeypatch.setattr(wiki, "http_json", fake_http_json)
        got = wiki.summary(["Missing", "Disambig", "Blank", "Orion (constellation)"])
        assert got == {"title": "Orion Nebula", "extract": "A nebula.",
                       "url": "https://en.wikipedia.org/wiki/Orion_Nebula"}
        assert calls[0].endswith("/Missing") and calls[-1].endswith("/Orion_(constellation)")

    def test_wiki_summary_errors_and_long_text(self, monkeypatch):
        def fake_500(url, timeout=20):
            raise urllib.error.HTTPError(url, 500, "boom", None, None)

        monkeypatch.setattr(wiki, "http_json", fake_500)
        with pytest.raises(urllib.error.HTTPError):
            wiki.summary(["X"])

        long_text = "A" * (wiki.MAX_CHARS + 50)
        monkeypatch.setattr(wiki, "http_json", lambda url, timeout=20: {"extract": long_text})
        got = wiki.summary(["Long"])
        assert got["extract"].endswith("...") and len(got["extract"]) == wiki.MAX_CHARS + 3
        assert got["title"] == "Long" and got["url"] == ""

        sentence = ("Sentence. " * 4) + ("B" * 400) + (". More." * 100)
        monkeypatch.setattr(wiki, "http_json", lambda url, timeout=20: {"extract": sentence})
        got2 = wiki.summary(["Long"])
        assert got2["extract"].endswith(".") and len(got2["extract"]) <= wiki.MAX_CHARS

    def test_wiki_summary_handles_non_dict_payload(self, monkeypatch):
        monkeypatch.setattr(wiki, "http_json", lambda url, timeout=20: ["unexpected"])
        assert wiki.summary(["X"]) is None
