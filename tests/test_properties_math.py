"""Hypothesis property tests for the pure math / astronomy / optics / planner core."""
import copy
import math
from datetime import datetime, timezone

import pytest
from hypothesis import given, settings, strategies as st

from config import DEFAULT_CONFIG
import astro.core as core
import astro.numpy_engine as ne
import astro.planets as planets
import astro.sun_moon as sun_moon
from astronomy import camera, optics, scoring
from mathutil import clamp, conv_dtemp, conv_temp, conv_wind, deg, mean, piecewise, rad
from planner import planner

finite = st.floats(allow_nan=False, allow_infinity=False, width=64, min_value=-1e6, max_value=1e6)
lat = st.floats(allow_nan=False, allow_infinity=False, min_value=-90.0, max_value=90.0)
lon = st.floats(allow_nan=False, allow_infinity=False, min_value=-180.0, max_value=180.0)
ra = st.floats(allow_nan=False, allow_infinity=False, min_value=0.0, max_value=360.0)
dec = st.floats(allow_nan=False, allow_infinity=False, min_value=-90.0, max_value=90.0)
mag = st.floats(allow_nan=False, allow_infinity=False, min_value=-5.0, max_value=30.0)
ts_2000_2050 = st.floats(allow_nan=False, allow_infinity=False, min_value=946684800.0, max_value=2524608000.0)


class TestMathUtil:
    @given(finite)
    def test_rad_deg_roundtrip(self, x):
        assert deg(rad(x)) == pytest.approx(x, rel=1e-12, abs=1e-12)

    @given(st.floats(allow_nan=False, allow_infinity=False),
           st.floats(allow_nan=False, allow_infinity=False),
           st.floats(allow_nan=False, allow_infinity=False))
    def test_clamp_bounds(self, x, lo, hi):
        if lo > hi:
            lo, hi = hi, lo
        got = clamp(x, lo, hi)
        assert lo <= got <= hi

    def test_clamp_default_and_nan(self):
        assert clamp(-5) == 0.0
        assert clamp(150) == 100.0
        # NaN must not escape as NaN (current implementation treats it as the upper bound)
        assert 0.0 <= clamp(float("nan")) <= 100.0

    @given(st.lists(finite, min_size=2, max_size=8), st.lists(finite, min_size=8, max_size=8), finite)
    def test_piecewise_is_clamped_and_continuous(self, raw_xs, raw_ys, x):
        xs = sorted(set(raw_xs))
        if len(xs) < 2:
            return
        ys = raw_ys[:len(xs)]
        clean = list(zip(xs, ys))
        val = piecewise(x, clean)
        assert min(ys) - 1e-9 <= val <= max(ys) + 1e-9
        assert piecewise(xs[0] - abs(xs[0]) - 1.0, clean) == pytest.approx(ys[0], rel=1e-12, abs=1e-9)
        assert piecewise(xs[-1] + abs(xs[-1]) + 1.0, clean) == pytest.approx(ys[-1], rel=1e-12, abs=1e-9)

    @given(st.lists(st.one_of(st.none(), finite), max_size=20))
    def test_mean_ignores_none(self, vals):
        present = [v for v in vals if v is not None]
        got = mean(vals)
        if not present:
            assert got is None
        else:
            assert got == pytest.approx(sum(present) / len(present), rel=1e-12, abs=1e-12)

    def test_unit_conversions(self):
        assert conv_temp(0, {"temp": "C"}) == 0
        assert conv_temp(0, {"temp": "F"}) == 32
        assert conv_temp(100, {"temp": "F"}) == 212
        assert conv_dtemp(10, {"temp": "C"}) == 10
        assert conv_dtemp(10, {"temp": "F"}) == 18  # difference: no +32
        assert conv_wind(36, {"wind": "m/s"}) == pytest.approx(10)
        assert conv_wind(10, {"wind": "mph"}) == pytest.approx(6.21371)
        assert conv_wind(10, {"wind": "km/h"}) == 10
        assert conv_wind(10, {}) == 10


class TestCoreGeometry:
    @given(st.floats(allow_nan=False, allow_infinity=False, min_value=-1e9, max_value=1e9),
           st.floats(allow_nan=False, allow_infinity=False, min_value=-1e9, max_value=1e9))
    def test_jd_linear(self, a, b):
        assert core.jd_from_ts(a) - core.jd_from_ts(b) == pytest.approx((a - b) / 86400.0, rel=1e-12, abs=1e-9)

    @given(ra, dec, ts_2000_2050, lat, lon)
    def test_altaz_output_bounds_and_scalar_vector_agreement(self, ra, dec, ts, lat, lon):
        jd = core.jd_from_ts(ts)
        a, z = core.altaz(ra, dec, jd, lat, lon)
        assert -90.0 - 1e-9 <= a <= 90.0 + 1e-9
        assert 0.0 <= z < 360.0
        assert math.isfinite(a) and math.isfinite(z)
        if ne.HAVE_NUMPY:
            av, zv = ne.np_altaz(ra, dec, jd, lat, lon)
            assert float(av) == pytest.approx(a, abs=1e-10)
            # azimuth can wrap by 360 deg at the 0/360 seam
            dz = abs((float(zv) - z + 180.0) % 360.0 - 180.0)
            assert dz == pytest.approx(0.0, abs=1e-9)

    def test_altaz_zenith_and_pole(self):
        # At the equator an object with dec = 0 on the meridian is at the zenith.
        jd = 2460000.5
        ra_meridian = (core.gmst_deg(jd) + 0.0) % 360.0
        alt, az = core.altaz(ra_meridian, 0.0, jd, 0.0, 0.0)
        assert alt == pytest.approx(90.0, abs=1e-9)
        assert math.isfinite(az)
        # Polaris-like star at the north pole stays at nearly constant altitude.
        a1, _ = core.altaz(0.0, 89.0, jd, 90.0, 0.0)
        a2, _ = core.altaz(180.0, 89.0, jd + 0.25, 90.0, 0.0)
        assert a1 == pytest.approx(89.0, abs=1e-6)
        assert a2 == pytest.approx(89.0, abs=1e-6)

    @given(ra, dec, ts_2000_2050)
    def test_precess_bounds_and_scalar_vector_agreement(self, ra, dec, ts):
        jd = core.jd_from_ts(ts)
        r, d = core.precess(ra, dec, jd)
        assert 0.0 <= r < 360.0
        assert -90.0 - 1e-9 <= d <= 90.0 + 1e-9
        if ne.HAVE_NUMPY:
            rv, dv = ne.np_precess(ra, dec, jd)
            assert float(rv) == pytest.approx(r, abs=1e-10)
            assert float(dv) == pytest.approx(d, abs=1e-10)

    def test_precess_identity_at_j2000(self):
        r, d = core.precess(123.456, -45.678, 2451545.0)
        assert r == pytest.approx(123.456, abs=1e-9)
        assert d == pytest.approx(-45.678, abs=1e-9)


class TestSunMoon:
    @given(ts_2000_2050)
    def test_sun_and_moon_bounds_and_vector_agreement(self, ts):
        jd = core.jd_from_ts(ts)
        s, m = sun_moon.sun_pos(jd), sun_moon.moon_pos(jd)
        for body in (s, m):
            assert 0.0 <= body["ra"] < 360.0
            assert -90.0 <= body["dec"] <= 90.0
            assert body["dist"] > 0
            assert math.isfinite(body["dist"])
        assert abs(m["lat"]) <= 6.0
        assert 0.9 < m["par"] < 1.1
        if ne.HAVE_NUMPY:
            sv, mv = ne.np_sun(jd), ne.np_moon(jd)
            assert float(sv["ra"]) == pytest.approx(s["ra"], abs=1e-9)
            assert float(sv["dec"]) == pytest.approx(s["dec"], abs=1e-9)
            assert float(mv["ra"]) == pytest.approx(m["ra"], abs=1e-9)
            assert float(mv["dec"]) == pytest.approx(m["dec"], abs=1e-9)
            assert float(mv["dist"]) == pytest.approx(m["dist"], rel=1e-9)

    @given(st.floats(allow_nan=False, allow_infinity=False, min_value=0.0, max_value=360.0))
    def test_phase_name_always_valid_and_periodic(self, angle):
        names = {"New Moon", "Waxing Crescent", "First Quarter", "Waxing Gibbous", "Full Moon",
                 "Waning Gibbous", "Last Quarter", "Waning Crescent"}
        assert sun_moon.phase_name(angle) in names
        assert sun_moon.phase_name(angle) == sun_moon.phase_name(angle + 360.0)

    def test_moon_info_and_vector_agreement(self):
        ts = datetime(2026, 10, 14, 17, 0, tzinfo=timezone.utc).timestamp()
        info = sun_moon.moon_info(ts, 9.1769, 105.1524)
        assert 0.0 <= info["illum"] <= 1.0
        assert 0.0 <= info["angle"] < 360.0
        assert info["ang_diam"] > 0
        assert -90.0 <= info["alt"] <= 90.0
        jd = core.jd_from_ts(ts)
        _, illum, alt, az = ne.np_moon_state(jd, 9.1769, 105.1524)
        assert float(illum) == pytest.approx(info["illum"], abs=1e-9)
        assert float(alt) == pytest.approx(info["alt"], abs=1e-9)
        assert float(az) == pytest.approx(info["az"], abs=1e-9)

    @given(st.sampled_from([0.0, 90.0, 180.0, 270.0]),
           ts_2000_2050)
    @settings(max_examples=12, deadline=None)
    def test_next_phase_time_is_future_and_near_target(self, target, ts):
        got = sun_moon.next_phase_time(ts, target)
        assert got is not None
        assert ts < got <= ts + 32 * 86400
        jd = core.jd_from_ts(got)
        ang = (sun_moon.moon_pos(jd)["lon"] - sun_moon.sun_pos(jd)["lon"]) % 360.0
        delta = ((ang - target + 180.0) % 360.0) - 180.0
        assert abs(delta) < 0.05


class TestPlanets:
    @given(ts_2000_2050)
    def test_planet_state_bounds_and_vector_agreement(self, ts):
        jd = core.jd_from_ts(ts)
        for name in planets.PLANETS:
            st_ = planets.planet_state(name, jd)
            assert 0.0 <= st_["ra"] < 360.0
            assert -90.0 <= st_["dec"] <= 90.0
            assert 0.0 <= st_["elong"] <= 180.0
            assert 0.0 <= st_["phase"] <= 1.0
            assert st_["dist"] > 0 and st_["r"] > 0
            assert st_["diam"] > 0
            assert math.isfinite(st_["mag"])
            assert isinstance(st_["east"], bool)
            if ne.HAVE_NUMPY:
                v = ne.np_planet(name, jd)
                assert float(v["ra"]) == pytest.approx(st_["ra"], abs=1e-8)
                assert float(v["dec"]) == pytest.approx(st_["dec"], abs=1e-8)
                assert float(v["dist"]) == pytest.approx(st_["dist"], rel=1e-8)
                assert float(v["mag"]) == pytest.approx(st_["mag"], abs=1e-8)
                assert float(v["diam"]) == pytest.approx(st_["diam"], rel=1e-8)
                assert bool(v["east"]) == st_["east"]

    def test_unknown_planet_rejected(self):
        with pytest.raises(KeyError):
            planets.planet_state("Pluto", 2451545.0)

    @given(st.floats(allow_nan=False, allow_infinity=False, min_value=-720.0, max_value=720.0),
           st.floats(allow_nan=False, allow_infinity=False, min_value=0.0, max_value=0.3))
    def test_kepler_residual(self, m_deg, e):
        big_e = planets._kepler(m_deg, e)
        m = rad(((m_deg + 180.0) % 360.0) - 180.0)
        residual = big_e - e * math.sin(big_e) - m
        assert abs(residual) < 1e-8

    @given(st.floats(allow_nan=False, allow_infinity=False, min_value=0.5, max_value=24.0),
           st.floats(allow_nan=False, allow_infinity=False, min_value=0.05, max_value=0.45))
    def test_find_events_synthetic_crossings(self, period, phase_fraction):
        phase = phase_fraction * period

        def fn(t):
            return math.sin(2.0 * math.pi * (t - phase) / period)

        t0, t1 = 0.0, 3.0 * period
        events = planets.find_events(fn, t0, t1, period / 16.0, 0.0)
        assert len(events) == 6
        for k, (kind, t) in enumerate(events):
            assert kind == ("rise" if k % 2 == 0 else "set")
            assert abs(fn(t)) < 1e-6
            assert t0 <= t <= t1
        # no crossing for a constant function
        assert planets.find_events(lambda _t: 5.0, t0, t1, period / 16.0, 1.0) == []


class TestScoring:
    def test_verdict_boundaries(self):
        assert scoring.verdict(None) == ("no data", "(・_・)")
        assert scoring.verdict(100)[0] == "Excellent"
        assert scoring.verdict(80)[0] == "Excellent"
        assert scoring.verdict(79.999)[0] == "Good"
        assert scoring.verdict(65)[0] == "Good"
        assert scoring.verdict(64.999)[0] == "Fair"
        assert scoring.verdict(45)[0] == "Fair"
        assert scoring.verdict(44.999)[0] == "Poor"
        assert scoring.verdict(25)[0] == "Poor"
        assert scoring.verdict(24.999)[0] == "Stay in"

    @given(st.floats(allow_nan=False, allow_infinity=False, min_value=-100, max_value=200))
    def test_seeing_fwhm_and_label_domain(self, score):
        f = scoring.seeing_fwhm(score)
        assert 0.8 <= f <= 4.0
        assert scoring.seeing_label(score) in {"excellent", "good", "average", "poor", "bad"}

    @given(st.one_of(st.none(), finite), st.one_of(st.none(), finite),
           st.one_of(st.none(), finite), st.one_of(st.none(), finite))
    def test_transparency_score_bounds(self, rh, aod, pm25, vis):
        sc = scoring.score_transparency(rh, aod, pm25, vis)
        assert 0.0 <= sc <= 100.0

    @given(st.one_of(st.none(), finite), st.one_of(st.none(), finite),
           st.one_of(st.none(), finite), st.one_of(st.none(), finite), st.one_of(st.none(), finite))
    def test_seeing_score_bounds(self, jet, wind, gust, dtdt, cape):
        sc = scoring.score_seeing(jet, wind, gust, dtdt, cape)
        assert 0.0 <= sc <= 100.0
        sc_w = scoring.score_wind(wind, gust)
        assert 0.0 <= sc_w <= 100.0

    def test_higher_penalties_lower_scores(self):
        assert scoring.score_transparency(0, 0, 0, 20) >= scoring.score_transparency(95, 0, 0, 20)
        assert scoring.score_transparency(None, 0.6, 100, 1) == pytest.approx(22.0)
        assert scoring.score_seeing(80, 45, 0, 5, 2000) == 0.0
        assert scoring.score_seeing(0, 0, 0, 0, 0) == 100.0
        assert scoring.score_dew(None) == 60
        assert scoring.score_dew(0) == 0
        assert scoring.score_dew(20) == 100
        assert scoring.score_wind(0, 0) == 100
        assert scoring.score_wind(100, 100) == 0

    @given(st.floats(allow_nan=False, allow_infinity=False, min_value=0.0, max_value=1.0))
    def test_moon_flux_and_sep_factor(self, illum):
        flux = scoring.moon_flux_rel(illum)
        assert 0.0 < flux <= 1.0 + 1e-12
        assert scoring.moon_flux_rel(1.0) == pytest.approx(1.0)
        assert scoring.moon_flux_rel(0.0) < 0.1

    @given(st.floats(allow_nan=False, allow_infinity=False, min_value=0.0, max_value=180.0))
    def test_moon_sep_factor_positive(self, sep):
        f = scoring.moon_sepf(sep)
        assert math.isfinite(f) and f > 0.0
        # the Moon is much brighter on the sky near itself than 90 degrees away
        assert scoring.moon_sepf(0.0) > scoring.moon_sepf(90.0) * 5

    @given(st.floats(allow_nan=False, allow_infinity=False, min_value=0.0, max_value=1.0),
           st.floats(allow_nan=False, allow_infinity=False, min_value=-20.0, max_value=90.0),
           st.floats(allow_nan=False, allow_infinity=False, min_value=0.0, max_value=180.0))
    def test_moon_drop_properties_and_vector_agreement(self, illum, alt, sep):
        d = scoring.moon_drop(illum, alt, sep)
        if alt <= 0:
            assert d == 0.0
        else:
            assert d >= 0.0 and math.isfinite(d)
        if ne.HAVE_NUMPY:
            dv = ne.np_moon_drop(illum, alt, sep)
            assert float(dv) == pytest.approx(d, abs=1e-10)

    def test_moon_drop_monotonic(self):
        # fuller Moon and higher Moon cost more; lower altitude Moon costs nothing below horizon
        assert scoring.moon_drop(1.0, 45, 60) > scoring.moon_drop(0.25, 45, 60) > scoring.moon_drop(0.0, 45, 60)
        assert scoring.moon_drop(1.0, -1, 60) == 0.0
        assert scoring.moon_drop(1.0, 45, 0) > scoring.moon_drop(1.0, 45, 90)

    @given(ra, dec, ra, dec)
    def test_angular_separation_metric(self, ra1, dec1, ra2, dec2):
        d = scoring.ang_sep(ra1, dec1, ra2, dec2)
        assert 0.0 <= d <= 180.0 + 1e-9
        assert scoring.ang_sep(ra1, dec1, ra1, dec1) == pytest.approx(0.0, abs=1e-9)
        assert scoring.ang_sep(ra1, dec1, ra2, dec2) == pytest.approx(scoring.ang_sep(ra2, dec2, ra1, dec1), abs=1e-9)
        if ne.HAVE_NUMPY:
            dv = float(ne.np_sep(ra1, dec1, ra2, dec2))
            assert dv == pytest.approx(d, abs=1e-9)

    def test_antipodal_and_vector_drop(self):
        assert scoring.ang_sep(0.0, 0.0, 180.0, 0.0) == pytest.approx(180.0)
        assert scoring.ang_sep(0.0, 90.0, 0.0, -90.0) == pytest.approx(180.0)
        if ne.HAVE_NUMPY:
            ts = ne.np.array([0.0, 3600.0, 7200.0])
            sv = ne.sky_series(ts, 10.0, 20.0)
            for k, t in enumerate(ts):
                info = sun_moon.moon_info(float(t), 10.0, 20.0)
                assert float(sv["sun_alt"][k]) == pytest.approx(sun_moon.sun_altitude(float(t), 10.0, 20.0), abs=1e-9)
                assert float(sv["moon_alt"][k]) == pytest.approx(info["alt"], abs=1e-9)
                assert float(sv["moon_illum"][k]) == pytest.approx(info["illum"], abs=1e-9)


class TestOptics:
    def test_build_combos_shape_sort_and_formulas(self):
        scope = {"aperture": 76.0, "focal_length": 700.0}
        eps = [{"name": "20 mm", "fl": 20.0, "afov": 35.0}, {"name": "4 mm", "fl": 4.0, "afov": 35.0}]
        bls = [{"name": "2x", "factor": 2.0}]
        combos = optics.build_combos(scope, eps, bls)
        assert len(combos) == len(eps) * (len(bls) + 1)
        assert [c["mag"] for c in combos] == sorted(c["mag"] for c in combos)
        for ep in eps:
            for b in [None] + bls:
                factor = 1.0 if b is None else b["factor"]
                label = ep["name"] + (f" + {b['name']}" if b else "")
                combo = next(c for c in combos if c["label"] == label)
                assert combo["mag"] == pytest.approx(scope["focal_length"] * factor / ep["fl"])
                assert combo["pupil"] == pytest.approx(scope["aperture"] / combo["mag"])
                assert combo["tfov"] == pytest.approx(ep["afov"] / combo["mag"])
                assert combo["barlow"] == factor

    @given(st.floats(allow_nan=False, allow_infinity=False, min_value=20.0, max_value=1000.0),
           st.floats(allow_nan=False, allow_infinity=False, min_value=100.0, max_value=5000.0),
           st.floats(allow_nan=False, allow_infinity=False, min_value=0.0, max_value=900.0))
    def test_scope_numbers_positive_and_obstruction_effect(self, ap, fl, obs):
        obs = min(obs, ap * 0.95)
        sc = {"aperture": ap, "focal_length": fl, "obstruction_mm": obs}
        out = optics.scope_numbers(sc, 5.6)
        for key in ("ap", "fl", "obs", "ap_eff", "f", "min_mag", "max_mag", "comfort",
                    "dawes", "rayleigh", "gather", "lim", "lim_ideal", "scale_mm", "moon_mm", "airy"):
            assert math.isfinite(out[key])
        assert out["ap_eff"] <= ap + 1e-9
        assert out["dawes"] > 0 and out["rayleigh"] > 0 and out["gather"] > 0
        # larger effective aperture resolves finer and gathers more light
        bigger = optics.scope_numbers({"aperture": ap + 10, "focal_length": fl, "obstruction_mm": obs}, 5.6)
        if obs < ap * 0.9:
            assert bigger["gather"] >= out["gather"]
            assert bigger["dawes"] <= out["dawes"] + 1e-12

    def test_quality_note_branches(self):
        assert "light wasted" in optics.quality_note(10, 8.0, 100)
        assert "widest" in optics.quality_note(15, 5.0, 100)
        assert "general" in optics.quality_note(25, 3.0, 100)
        assert "high power" in optics.quality_note(60, 1.5, 100)
        assert "steady air" in optics.quality_note(120, 0.5, 100)
        assert "beyond" in optics.quality_note(250, 0.5, 100)

    @given(st.floats(allow_nan=False, allow_infinity=False, min_value=0.01, max_value=20.0),
           st.floats(allow_nan=False, allow_infinity=False, min_value=-90.0, max_value=90.0))
    def test_drift_seconds_positive_and_finite(self, tfov, dec):
        got = optics.drift_seconds(tfov, dec)
        assert math.isfinite(got) and got > 0
        # cos(dec) is bounded below by 0.05 in the formula, so the poles never explode
        assert math.isfinite(optics.drift_seconds(tfov, 90.0))

    def test_fmt_angle_thresholds(self):
        assert optics.fmt_angle(3600) == "1 deg"
        assert optics.fmt_angle(3599.999).endswith("arcmin")
        assert optics.fmt_angle(60) == "1 arcmin"
        assert optics.fmt_angle(59.99).endswith("arcsec")
        assert optics.fmt_angle(0) == "0 arcsec"


class TestCameraAndPlanner:
    @given(st.floats(allow_nan=False, allow_infinity=False, min_value=100.0, max_value=5000.0),
           st.floats(allow_nan=False, allow_infinity=False, min_value=20.0, max_value=1000.0),
           st.floats(allow_nan=False, allow_infinity=False, min_value=0.5, max_value=20.0),
           st.integers(min_value=1, max_value=12000),
           st.integers(min_value=1, max_value=12000),
           st.floats(allow_nan=False, allow_infinity=False, min_value=0.2, max_value=10.0),
           st.floats(allow_nan=False, allow_infinity=False, min_value=-90.0, max_value=90.0))
    def test_camera_numbers(self, fl, ap, pix, w, h, fwhm, dec):
        n = camera.camera_numbers(fl, ap, pix, w, h, fwhm, dec)
        for key in ("scale", "fov_w", "fov_h", "n", "sampling", "npf", "rule500", "ideal_lo", "ideal_hi"):
            assert math.isfinite(n[key])
        assert n["scale"] == pytest.approx(206.265 * pix / fl)
        assert n["fov_w"] == pytest.approx(n["scale"] * w / 3600.0)
        assert n["sampling"] == pytest.approx(fwhm / n["scale"])
        assert n["npf"] > 0 and n["rule500"] == pytest.approx(500.0 / fl)
        assert n["ideal_lo"] < n["ideal_hi"]

    def test_phone_presets_shape(self):
        assert camera.PHONE_PRESETS["Custom"] is None
        for name, preset in camera.PHONE_PRESETS.items():
            if preset is None:
                continue
            assert all(preset[k] > 0 for k in ("pix", "w", "h", "lens", "fno"))
            assert preset["note"]

    @given(st.floats(allow_nan=False, allow_infinity=False, min_value=-5.0, max_value=90.0))
    def test_airmass_positive_and_decreasing(self, alt):
        a = planner.airmass(alt)
        assert math.isfinite(a) and a >= 1.0
        if alt < 89.0:
            assert planner.airmass(alt + 1.0) <= a + 1e-12

    def test_plan_group_and_targets(self):
        assert planner.plan_group("DS") == "DS"
        assert planner.plan_group("PL") == "PL"
        assert planner.plan_group("MOON") == "MOON"
        for kind in ("GC", "GX", "EN", "DSO", "unknown"):
            assert planner.plan_group(kind) == "DSO"
        targets = planner.plan_targets()
        ids = [t["id"] for t in targets]
        assert len(ids) == len(set(ids))
        for pn in planets.PLANETS + ["Moon"]:
            assert pn in ids

    def test_positions_numpy_matches_scalar(self):
        if not ne.HAVE_NUMPY:
            pytest.skip("NumPy not installed")
        ts = ne.np.array([1760400000.0, 1760414400.0, 1760428800.0])
        scalar = planner.positions_scalar(ts, 9.1769, 105.1524)
        vector = planner.positions_numpy(ts, 9.1769, 105.1524)
        assert scalar["alt"].shape == vector["alt"].shape == (len(planner.CATALOG) + len(planets.PLANETS) + 1, len(ts))
        assert ne.np.allclose(scalar["alt"], vector["alt"], atol=1e-7)
        assert ne.np.allclose(scalar["az"], vector["az"], atol=1e-7)
        assert ne.np.allclose(scalar["sep"], vector["sep"], atol=1e-7)
        assert ne.np.allclose(scalar["sun_alt"], vector["sun_alt"], atol=1e-7)
        assert ne.np.allclose(scalar["moon_alt"], vector["moon_alt"], atol=1e-7)
        assert ne.np.allclose(scalar["moon_illum"], vector["moon_illum"], atol=1e-7)

    def test_recommend_view_contract(self):
        scope = {"aperture": 76.0, "focal_length": 700.0}
        cfg_eps = [{"name": "20 mm", "fl": 20.0, "afov": 35.0}, {"name": "4 mm", "fl": 4.0, "afov": 35.0}]
        combos = optics.build_combos(scope, cfg_eps, [])
        assert planner.recommend_view({"kind": "GX"}, [], 76.0, 150.0) == (None, "")
        targets = [
            {"kind": "MOON", "size": 31.0, "diam": 1872.0, "sep": None},
            {"kind": "PL", "size": 0.7, "diam": 45.0, "sep": None},
            {"kind": "DS", "size": 0.5, "diam": 45.0, "sep": 4.0},
            {"kind": "GX", "size": 120.0, "diam": 0.0, "sep": None},
            {"kind": "EN", "size": 30.0, "diam": 0.0, "sep": None},
            {"kind": "PN", "size": 1.0, "diam": 0.0, "sep": None},
        ]
        for obj in targets:
            for cap, drop in ((300.0, 0.0), (80.0, 2.0), (10.0, 0.0)):
                pick, why = planner.recommend_view(obj, combos, 76.0, cap, drop)
                assert pick in combos
                assert isinstance(why, str) and why

    def test_plan_info_all_bodies(self):
        ts = datetime(2026, 10, 14, 17, 0, tzinfo=timezone.utc).timestamp()
        info = planner.plan_info(ts, 9.1769, 105.1524)
        assert set(info) == set(planets.PLANETS) | {"Moon"}
        for body, vals in info.items():
            assert math.isfinite(vals["mag"])
            assert vals["diam"] > 0
            assert 0.0 <= vals["phase"] <= 1.0
            if body != "Moon":
                assert -180.0 <= vals["elong"] <= 180.0


def _planner_hours(start, n=48):
    out = []
    for i in range(n):
        out.append({"ts": start + i * 3600, "press": 1013.0, "cloud": 5.0, "sc_trans": 85.0,
                    "sc_seeing": 70.0, "gate": 0.95, "sc_wind": 85.0, "sc_dew": 80.0})
    return out


_MISSING = object()


class TestPlannerEngine:
    T0 = datetime(2026, 10, 14, 10, 0, tzinfo=timezone.utc).timestamp()  # 17:00 UTC+7

    def _run(self, hours=_MISSING, **kwargs):
        if not ne.HAVE_NUMPY:
            pytest.skip("NumPy not installed")
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        hours = _planner_hours(self.T0) if hours is _MISSING else hours
        args = {"t0": self.T0, "t1": self.T0 + 48 * 3600, "hours": hours, "cfg": cfg,
                "off": 7 * 3600, "min_alt": 30.0, "step_s": 600.0, "elev": 5.0, "kind_filter": None}
        args.update(kwargs)
        return planner.run_planner(**args)

    def test_run_planner_contract_rows_ranking_and_reasons(self):
        res = self._run()
        assert res["engine"] in ("NumPy", "pure Python", "Astropy")
        assert res["offset"] == 7 * 3600
        assert res["min_alt"] == 30.0
        assert res["step_s"] == 600.0
        assert len(res["ts"]) == 288
        assert res["ts"][0] >= self.T0 and res["ts"][-1] <= self.T0 + 48 * 3600
        assert len(res["rows"]) > 0 and res["hidden"] >= 0
        assert len(res["rows"]) + res["hidden"] == len(res["targets"]) == len(planner.plan_targets())
        scores = [r["score"] for r in res["rows"]]
        assert scores == sorted(scores, reverse=True)
        for r in res["rows"]:
            assert 0.0 < r["score"] <= 100.0
            assert 0 <= r["ti"] < len(res["targets"])
            assert 0 <= r["best_ts"] <= self.T0 + 48 * 3600
            assert r["peak_alt"] > 0.0
            assert r["rating"] in ("Easy", "Moderate", "Hard", "Beyond")
            assert isinstance(r["reasons"], list) and r["reasons"]
            for level, text in r["reasons"]:
                assert level in ("good", "info", "warn", "bad")
                assert isinstance(text, str) and text
            assert set(r["parts"]) == {"altitude", "detectability", "conditions", "moon"}
            assert all(0.0 <= v <= 100.0 for v in r["parts"].values())
            assert r["view"] is None or isinstance(r["view"], dict)
            assert isinstance(r["view_why"], str)
            assert math.isfinite(r["score"]) and math.isfinite(r["hours_up"])
        assert "M45" in {r["id"] for r in res["rows"]}
        assert res["t_total_ms"] >= 0 and res["t_pos_ms"] >= 0

    def test_run_planner_kind_filter_keeps_per_kind_counts(self):
        full = self._run()
        for label, kinds in planner.PLAN_KINDS.items():
            if kinds is None:
                continue
            filtered = self._run(kind_filter=kinds)
            assert {r["kind"] for r in filtered["rows"]} <= set(kinds)
            matching = [t for t in filtered["targets"] if t["kind"] in kinds]
            assert len(filtered["rows"]) + filtered["hidden"] == len(matching)
            expected = sum(1 for r in full["rows"] if r["kind"] in kinds)
            assert len(filtered["rows"]) == expected, label
            # filtering preserves the relative ranking of the retained rows
            ids = [r["id"] for r in filtered["rows"]]
            assert ids == [r["id"] for r in full["rows"] if r["kind"] in kinds]

    def test_run_planner_unsorted_hours_are_sorted_before_interpolation(self):
        hours = _planner_hours(self.T0)
        rev = list(reversed(hours))
        a, b = self._run(hours=hours), self._run(hours=rev)
        assert [r["id"] for r in a["rows"]] == [r["id"] for r in b["rows"]]
        for ra, rb in zip(a["rows"], b["rows"]):
            assert ra["score"] == pytest.approx(rb["score"], abs=1e-9)
            assert ra["best_ts"] == pytest.approx(rb["best_ts"], abs=1e-6)
        assert ne.np.allclose(a["ts"], b["ts"])

    def test_run_planner_clamps_range_and_malformed_offset_elevation(self):
        hours = _planner_hours(self.T0, n=6)
        res = self._run(hours=hours, t0=self.T0 - 50000, t1=self.T0 + 10**9, off="bad", elev=float("nan"))
        assert res["offset"] == 0
        assert res["ts"][0] >= self.T0 and res["ts"][-1] <= hours[-1]["ts"] + 3599
        assert self._run(hours=hours, off=10**20)["offset"] == 86399
        assert self._run(hours=hours, off=-10**20)["offset"] == -86399

    def test_run_planner_custom_and_negative_min_altitude(self):
        low = self._run(min_alt=-90.0, hours=_planner_hours(self.T0, n=3))
        assert low["min_alt"] == -90.0
        assert len(low["rows"]) + low["hidden"] == len(low["targets"])

    @pytest.mark.parametrize("kwargs", [
        {"hours": []},
        {"hours": None},
        {"hours": "bad"},
        {"hours": [None]},
        {"hours": [{"ts": "bad"}]},
        {"hours": [{"ts": float("nan")}]},
        {"hours": [{}]},
        {"step_s": 0},
        {"step_s": -10},
        {"step_s": float("nan")},
        {"step_s": float("inf")},
        {"min_alt": -91},
        {"min_alt": 91},
        {"min_alt": float("nan")},
        {"t0": "bad"},
        {"t1": float("inf")},
        {"t0": 10, "t1": 20},
    ])
    def test_run_planner_rejects_invalid_arguments(self, kwargs):
        with pytest.raises(ValueError):
            self._run(**kwargs)

    @pytest.mark.parametrize("key,value", [
        ("cloud", "bad"), ("cloud", float("nan")),
        ("sc_seeing", float("inf")), ("gate", "x"), ("sc_wind", object()),
        ("sc_dew", float("inf")),
    ])
    def test_run_planner_rejects_malformed_weather_fields(self, key, value):
        hours = _planner_hours(self.T0)
        hours[3][key] = value
        with pytest.raises(ValueError):
            self._run(hours=hours)

    def test_run_planner_accepts_missing_optional_weather_and_pressure(self):
        hours = [{"ts": self.T0 + i * 3600} for i in range(4)]
        res = self._run(hours=hours, t0=self.T0, t1=self.T0 + 4 * 3600)
        assert len(res["rows"]) + res["hidden"] == len(res["targets"])
        for r in res["rows"]:
            assert math.isfinite(r["score"])

    def test_positions_and_compute_positions_validate_time_samples(self):
        with pytest.raises(ValueError):
            planner.positions_scalar([], 0.0, 0.0)
        with pytest.raises(ValueError):
            planner.positions_numpy([], 0.0, 0.0)
        with pytest.raises(ValueError):
            planner.positions_scalar([float("nan")], 0.0, 0.0)
        with pytest.raises(ValueError):
            planner.positions_numpy([float("nan")], 0.0, 0.0)
        with pytest.raises(ValueError):
            planner.compute_positions([], 0.0, 0.0)
        with pytest.raises(ValueError):
            planner.compute_positions([float("inf")], 0.0, 0.0)
        if not planner.HAVE_ASTROPY:
            with pytest.raises(RuntimeError):
                planner.positions_astropy([0.0], 0.0, 0.0)

    def test_engine_check_reports_grid_and_engines(self, monkeypatch):
        out = planner.engine_check(9.1769, 105.1524, self.T0, 5.0)
        assert "Grid: 432 times x" in out
        assert "pure Python" in out and "NumPy" in out
        assert "NumPy vs pure Python: max altitude difference" in out
        if not planner.HAVE_ASTROPY:
            assert "Astropy: not installed" in out
        monkeypatch.setattr(planner, "HAVE_NUMPY", False)
        assert "NumPy is not installed" in planner.engine_check(0.0, 0.0, self.T0)

    def test_positions_numpy_empty_and_nonfinite_guards(self):
        if not ne.HAVE_NUMPY:
            pytest.skip("NumPy not installed")
        with pytest.raises(ValueError):
            planner.positions_numpy(ne.np.array([]), 0.0, 0.0)
        with pytest.raises(ValueError):
            planner.positions_scalar([float("nan")], 0.0, 0.0)


class TestOpticsCameraValidation:
    SCOPE = {"aperture": 76.0, "focal_length": 700.0}
    EPS = [{"name": "20 mm", "fl": 20.0, "afov": 35.0}]
    BLS = [{"name": "2x", "factor": 2.0}]

    @pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf"), "bad", None])
    def test_build_combos_rejects_bad_scope_numbers(self, value):
        with pytest.raises(ValueError):
            optics.build_combos({"aperture": value, "focal_length": 700.0}, self.EPS, self.BLS)
        with pytest.raises(ValueError):
            optics.build_combos({"aperture": 76.0, "focal_length": value}, self.EPS, self.BLS)

    @pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf"), "bad", None])
    def test_build_combos_rejects_bad_eyepiece_and_barlow(self, value):
        with pytest.raises(ValueError):
            optics.build_combos(self.SCOPE, [{"name": "x", "fl": value, "afov": 35.0}], [])
        with pytest.raises(ValueError):
            optics.build_combos(self.SCOPE, [{"name": "x", "fl": 20.0, "afov": value}], [])
        with pytest.raises(ValueError):
            optics.build_combos(self.SCOPE, self.EPS, [{"name": "x", "factor": value}])

    def test_build_combos_rejects_non_mapping_entries_and_handles_none_lists(self):
        with pytest.raises(ValueError):
            optics.build_combos(self.SCOPE, ["not a dict"], [])
        with pytest.raises(ValueError):
            optics.build_combos(self.SCOPE, self.EPS, ["not a dict"])
        assert optics.build_combos(self.SCOPE, None, None) == []

    @pytest.mark.parametrize("scope", [
        {"aperture": 0, "focal_length": 700},
        {"aperture": -5, "focal_length": 700},
        {"aperture": float("nan"), "focal_length": 700},
        {"aperture": 76, "focal_length": 0},
        {"aperture": 76, "focal_length": "bad"},
        {"aperture": 76, "focal_length": 700, "obstruction_mm": -1},
        {"aperture": 76, "focal_length": 700, "obstruction_mm": float("inf")},
        {"aperture": 76, "focal_length": 700, "obstruction_mm": 76},
        {"aperture": 76, "focal_length": 700, "obstruction_mm": 100},
    ])
    def test_scope_numbers_rejects_invalid_inputs(self, scope):
        with pytest.raises(ValueError):
            optics.scope_numbers(scope, 5.6)

    @pytest.mark.parametrize("nelm", [float("nan"), float("inf"), "bad", None])
    def test_scope_numbers_rejects_invalid_nelm(self, nelm):
        with pytest.raises(ValueError):
            optics.scope_numbers(self.SCOPE, nelm)

    @pytest.mark.parametrize("tfov,dec", [
        (-1.0, 0.0), (float("nan"), 0.0), (1.0, float("nan")), (float("inf"), 0.0),
        (1.0, float("inf")), ("bad", 0.0), (1.0, None),
    ])
    def test_drift_seconds_rejects_invalid_inputs(self, tfov, dec):
        with pytest.raises(ValueError):
            optics.drift_seconds(tfov, dec)

    def test_drift_seconds_zero_field_is_zero(self):
        assert optics.drift_seconds(0.0, 0.0) == 0.0
        assert math.isfinite(optics.drift_seconds(1.0, -90.0))

    @pytest.mark.parametrize("args", [
        (0, 100, 3, 4000, 3000, 2, 0),
        (-100, 100, 3, 4000, 3000, 2, 0),
        (500, 0, 3, 4000, 3000, 2, 0),
        (500, -1, 3, 4000, 3000, 2, 0),
        (500, 100, 0, 4000, 3000, 2, 0),
        (500, 100, -1, 4000, 3000, 2, 0),
        (500, 100, 3, 0, 3000, 2, 0),
        (500, 100, 3, 4000, -1, 2, 0),
        (500, 100, 3, 4000, 3000, -1, 0),
        (500, 100, 3, 4000, 3000, float("nan"), 0),
        (500, 100, 3, 4000, 3000, 2, float("inf")),
        (float("nan"), 100, 3, 4000, 3000, 2, 0),
        ("bad", 100, 3, 4000, 3000, 2, 0),
        (None, 100, 3, 4000, 3000, 2, 0),
    ])
    def test_camera_numbers_rejects_invalid_inputs(self, args):
        with pytest.raises(ValueError):
            camera.camera_numbers(*args)

    def test_camera_numbers_allows_zero_seeing_and_polar_declination(self):
        out = camera.camera_numbers(500, 100, 3.0, 4000, 3000, 0.0, 90.0)
        assert out["sampling"] == 0.0
        assert all(math.isfinite(v) for v in out.values())
