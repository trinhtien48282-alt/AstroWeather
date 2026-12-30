"""Property and edge-case tests for config, sky styling, catalogs and the NumPy twin engine."""
import json
import math
import os
import struct
from types import SimpleNamespace

import pytest
from hypothesis import given, settings, strategies as st

import config
from astro import constellations, dso_layer, numpy_engine as ne, sky_style, stars
from astro.constellations import ConstellationSet, _centroid, _horizon_cut
from astro.dso_catalog_binary import DsoCatalogBinary, DsoRecord
from astro.star_catalog_binary import StarCatalogBinary, StarRecord


@pytest.fixture
def cfg_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(config, "CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setattr(config, "CACHE_PATH", str(tmp_path / "cache.json"))
    monkeypatch.setattr(config, "LOG_PATH", str(tmp_path / "error.log"))
    return tmp_path


def write_cfg(path, text):
    path.write_text(text, encoding="utf-8")


class TestConfig:
    def test_defaults_are_deep_copied(self, cfg_env):
        a = config.load_config()
        a["scope"]["aperture"] = 999
        a["eyepieces"].clear()
        a["location"]["lat"] = 0
        b = config.load_config()
        assert b["scope"]["aperture"] == config.DEFAULT_CONFIG["scope"]["aperture"]
        assert len(b["eyepieces"]) == len(config.DEFAULT_CONFIG["eyepieces"])
        assert b["location"] == config.DEFAULT_CONFIG["location"]

    def test_save_roundtrip_is_atomic(self, cfg_env):
        cfg = config.load_config()
        cfg["sky"]["constellation_lines"] = True
        cfg["bortle"] = 8
        config.save_config(cfg)
        assert json.loads((cfg_env / "config.json").read_text(encoding="utf-8"))["bortle"] == 8
        assert not (cfg_env / "config.json.tmp").exists()
        again = config.load_config()
        assert again["sky"]["constellation_lines"] is True and again["bortle"] == 8

    def test_save_failure_is_logged_not_raised(self, cfg_env):
        # CONFIG_PATH points at an existing directory, so opening it for write must fail
        config.CONFIG_PATH = str(cfg_env)
        config.save_config(config.load_config())
        assert (cfg_env / "error.log").exists()
        assert "config save failed" in (cfg_env / "error.log").read_text(encoding="utf-8")

    def test_log_error_rotates_large_log(self, cfg_env):
        big = cfg_env / "error.log"
        big.write_bytes(b"x" * (512 * 1024 + 1))
        config.log_error("fresh")
        assert (cfg_env / "error.log.old").exists()
        assert (cfg_env / "error.log.old").stat().st_size > 512 * 1024
        content = big.read_text(encoding="utf-8")
        assert "fresh" in content and len(content) < 512

    def test_invalid_json_logs_and_returns_defaults(self, cfg_env):
        write_cfg(cfg_env / "config.json", "{ not json")
        cfg = config.load_config()
        assert cfg["bortle"] == config.DEFAULT_CONFIG["bortle"]
        assert "config load failed" in (cfg_env / "error.log").read_text(encoding="utf-8")

    def test_non_dict_json_is_tolerated(self, cfg_env):
        for raw in ("null", "[1, 2]", "42", '"text"'):
            write_cfg(cfg_env / "config.json", raw)
            cfg = config.load_config()
            assert cfg["bortle"] == config.DEFAULT_CONFIG["bortle"]

    @pytest.mark.parametrize("raw, expected", [
        (0, 1), (-5, 1), (10, 9), (5, 5), ("7", 7), ("abc", 5), (None, 5),
        (True, 1), (5.9, 5), (float("nan"), 5),
    ])
    def test_bortle_clamped_or_defaulted(self, cfg_env, raw, expected):
        write_cfg(cfg_env / "config.json", json.dumps({"bortle": raw}))
        assert config.load_config()["bortle"] == expected

    @pytest.mark.parametrize("loc, ok", [
        ({"lat": "9.5", "lon": "105.5"}, True),
        ({"lat": 90, "lon": 180}, True),
        ({"lat": -90, "lon": -180}, True),
        ({"lat": 91, "lon": 0}, False),
        ({"lat": 0, "lon": 181}, False),
        ({"lat": float("nan"), "lon": 0}, False),
        ({"lat": float("inf"), "lon": 0}, False),
        ({"lat": "abc", "lon": 0}, False),
        ({"lat": 0}, False),
        (None, False),
        ("bad", False),
    ])
    def test_location_validation(self, cfg_env, loc, ok):
        write_cfg(cfg_env / "config.json", json.dumps({"location": loc}))
        cfg_loc = config.load_config()["location"]
        if ok:
            assert cfg_loc["lat"] == float(loc["lat"]) and cfg_loc["lon"] == float(loc["lon"])
        else:
            assert cfg_loc == config.DEFAULT_CONFIG["location"]

    def test_wrong_section_types_and_invalid_gear_fall_back_safely(self, cfg_env):
        raw = {
            "units": "F",
            "perf": [],
            "sky": None,
            "location": {"lat": 10.0, "lon": 20.0},
            "scope": {"aperture": 0, "focal_length": -5, "obstruction_mm": -1, "name": "Bad", "mount": "AZ"},
            "eyepieces": [{"name": "zero", "fl": 0, "afov": 35},
                          {"name": "nan", "fl": float("nan"), "afov": 35},
                          {"name": "good", "fl": 15.0, "afov": 50}],
            "barlows": [{"name": "bad", "factor": 0}, {"name": "ok", "factor": 2.0}],
        }
        write_cfg(cfg_env / "config.json", json.dumps(raw))
        cfg = config.load_config()
        assert cfg["units"]["temp"] in ("C", "F") and cfg["units"]["wind"] in ("km/h", "m/s", "mph")
        assert isinstance(cfg["perf"], dict) and cfg["perf"]["numpy"] in (True, False)
        assert isinstance(cfg["sky"], dict) and "star_mag_limit" in cfg["sky"]
        assert cfg["location"]["lat"] == 10.0 and cfg["location"]["lon"] == 20.0
        assert cfg["scope"]["aperture"] > 0 and cfg["scope"]["focal_length"] > 0
        assert 0 <= cfg["scope"]["obstruction_mm"] < cfg["scope"]["aperture"]
        assert [e["name"] for e in cfg["eyepieces"]] == ["good"]  # invalid entries dropped
        assert [b["name"] for b in cfg["barlows"]] == ["ok"]

    def test_non_dict_scope_and_non_list_gear_use_defaults(self, cfg_env):
        raw = {"scope": "oops", "eyepieces": "oops", "barlows": "oops"}
        write_cfg(cfg_env / "config.json", json.dumps(raw))
        cfg = config.load_config()
        assert cfg["scope"] == config.DEFAULT_CONFIG["scope"]
        assert cfg["eyepieces"] == config.DEFAULT_CONFIG["eyepieces"]
        assert cfg["barlows"] == config.DEFAULT_CONFIG["barlows"]

    def test_empty_eyepieces_uses_defaults_and_empty_barlows_is_allowed(self, cfg_env):
        write_cfg(cfg_env / "config.json", json.dumps({"eyepieces": [], "barlows": []}))
        cfg = config.load_config()
        assert len(cfg["eyepieces"]) == len(config.DEFAULT_CONFIG["eyepieces"])
        assert cfg["barlows"] == []

    @pytest.mark.parametrize("raw, expected", [
        (15, 15), ("45", 45), (45.9, 45), (5, 10), (-10, 10),
        ("abc", 30), (None, 30), (True, 30), (float("nan"), 30),
        (float("inf"), 30), ([], 30), (10 ** 400, 30),
    ])
    def test_auto_refresh_min_sanitized(self, cfg_env, raw, expected):
        write_cfg(cfg_env / "config.json", json.dumps({"auto_refresh_min": raw}))
        cfg = config.load_config()
        assert cfg["auto_refresh_min"] == expected
        assert 10 * 60 <= cfg["auto_refresh_min"] * 60 <= 2**31 - 1

    @pytest.mark.parametrize("raw", ["yes", 1, None, [], {}])
    def test_system_font_must_be_bool(self, cfg_env, raw):
        write_cfg(cfg_env / "config.json", json.dumps({"system_font": raw}))
        assert config.load_config()["system_font"] is False
        write_cfg(cfg_env / "config.json", json.dumps({"system_font": True}))
        assert config.load_config()["system_font"] is True


class TestSkyStyle:
    @given(st.one_of(st.none(), st.just(float("nan")),
                     st.floats(allow_nan=False, allow_infinity=False, min_value=-5.0, max_value=30.0)))
    def test_bv_color_valid_or_neutral(self, bv):
        result = sky_style.bv_color(bv)
        if bv is None or bv != bv:
            assert result == sky_style.STAR_NEUTRAL
        else:
            assert len(result) == 7 and result.startswith("#")
            int(result[1:], 16)

    def test_bv_color_quantised_and_clamped(self):
        assert sky_style.bv_color(-100) == sky_style.bv_color(-0.3)
        assert sky_style.bv_color(100) == sky_style.bv_color(1.6)
        assert sky_style.bv_color(0.01) == sky_style.bv_color(0.04)  # both round to tenths 0

    @pytest.mark.parametrize("n", [0, 1, 2, 5, 24])
    @pytest.mark.parametrize("alt", [-40.0, -18.0, -12.0, -6.0, -0.001, 0.0, 6.0, 20.0, 80.0])
    def test_sky_colors_shape_and_range(self, alt, n):
        colors = sky_style.sky_colors(alt, n)
        assert len(colors) == max(0, n)
        for c in colors:
            assert isinstance(c, tuple) and len(c) == 3
            assert all(isinstance(v, int) and 0 <= v <= 255 for v in c)

    def test_sky_colors_nan_does_not_crash(self):
        got = sky_style.sky_colors(float("nan"), 4)
        assert len(got) == 4
        assert all(0 <= v <= 255 for c in got for v in c)
        # unknown sunlight is treated as night, never left unbound
        assert got == sky_style.sky_colors(-18.0, 4)

    def test_sky_colors_infinities(self):
        assert sky_style.sky_colors(float("inf"), 3) == sky_style.sky_colors(20.0, 3)
        assert sky_style.sky_colors(float("-inf"), 3) == sky_style.sky_colors(-18.0, 3)

    def test_layer_colors_thresholds(self):
        assert sky_style.layer_colors(0.001) == ("#c8d8f4", "#f4f8ff")
        assert sky_style.layer_colors(0.0) == ("#8fa6d6", "#d4e0fa")
        assert sky_style.layer_colors(-11.999) == ("#8fa6d6", "#d4e0fa")
        assert sky_style.layer_colors(-12.0) == ("#31508a", "#7f9bd6")

    @given(st.floats(allow_nan=False, allow_infinity=False, min_value=-30.0, max_value=90.0))
    def test_moon_color_domain(self, alt):
        rgb = sky_style.moon_color(alt)
        assert isinstance(rgb, tuple) and len(rgb) == 3
        assert all(isinstance(v, int) and 0 <= v <= 255 for v in rgb)

    def test_moon_color_endpoints_and_nan(self):
        assert sky_style.moon_color(90) == sky_style.moon_color(120) == sky_style.MOON_BASE
        assert sky_style.moon_color(float("nan")) == sky_style.moon_color(5.0)
        low, high = sky_style.moon_color(5), sky_style.moon_color(90)
        assert low[0] > low[1] > low[2] and high[0] >= high[2]

    @given(st.floats(allow_nan=False, allow_infinity=False, min_value=0.1, max_value=200.0),
           st.floats(allow_nan=False, allow_infinity=False, min_value=0.0, max_value=1.0),
           st.integers(min_value=1, max_value=100))
    def test_moon_phase_spans_geometry(self, radius, illum, rows):
        spans = sky_style.moon_phase_spans(radius, illum, rows)
        assert len(spans) <= rows
        for y, x0, x1 in spans:
            assert -radius <= y <= radius
            assert x1 == pytest.approx(math.sqrt(max(0.0, radius * radius - y * y)))
            assert x0 <= x1

    def test_moon_phase_spans_edge_inputs(self):
        assert sky_style.moon_phase_spans(0, 0.5) == []
        assert sky_style.moon_phase_spans(-5, 0.5) == []
        full = sky_style.moon_phase_spans(20, 1.0)
        clamped = sky_style.moon_phase_spans(20, 5.0)
        assert clamped == full
        assert sky_style.moon_phase_spans(20, -3.0) == []
        assert all(x0 >= -x1 for _y, x0, x1 in full)


def star_feature(sid, lon, lat, mag, bv=None):
    props = {"mag": mag}
    if bv is not None:
        props["bv"] = bv
    return {"id": sid, "type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]},
            "properties": props}


class TestStars:
    def test_parse_stars_folds_longitude_and_bv(self):
        doc = {"type": "FeatureCollection", "features": [
            star_feature(1, -10.0 % 360.0, 20.0, 5.0, 0.5),
            star_feature(2, 360.0, -90.0, -2.5, None),
            star_feature(3, 0.0, 90.0, 25.0, "bad"),
        ]}
        rows = stars.parse_stars(doc)
        assert rows[0] == (1, 350.0, 20.0, 5.0, 0.5)
        assert rows[1][1:] == (0.0, -90.0, -2.5, None)
        assert rows[2][4] is None

    @pytest.mark.parametrize("doc", [
        None, {}, {"features": "nope"},
        {"features": [{"geometry": {"type": "Polygon"}, "properties": {"mag": 1}}]},
        {"features": [{"geometry": {"type": "Point", "coordinates": [361, 0]}, "properties": {"mag": 1}}]},
        {"features": [{"geometry": {"type": "Point", "coordinates": [0, 91]}, "properties": {"mag": 1}}]},
        {"features": [{"geometry": {"type": "Point", "coordinates": [0, 0]}, "properties": {"mag": 30}}]},
        {"features": [{"geometry": {"type": "Point", "coordinates": [0, 0]}, "properties": {"mag": -4}}]},
        {"features": [{"geometry": {"type": "Point", "coordinates": [float("nan"), 0]}, "properties": {"mag": 1}}]},
    ])
    def test_parse_stars_rejects_bad_documents(self, doc):
        with pytest.raises((ValueError, KeyError, TypeError)):
            stars.parse_stars(doc)

    def test_starset_sorts_and_dedupes_named_nearest_with_wraparound(self):
        rows = [
            ("h1", 0.01, 0.0, 5.0, None),   # close across the 0/360 seam to named 359.99
            ("h2", 120.0, 30.0, 3.0, 0.4),
            ("h3", 200.0, -10.0, 7.0, 1.1),
        ]
        st_ = stars.StarSet(rows, named=[(359.99, 0.0)])
        assert st_.n_skipped == 1
        assert [h for h in st_.hip] == ["h2", "h3"]
        assert st_.mags == sorted(st_.mags)
        assert len(st_.ra) == len(st_.dec) == len(st_.bv) == len(st_.hip) == 2

    def test_starset_visible_mag_limit_and_scalar_numpy_agreement(self):
        rows = [("h1", 10.0, 20.0, 4.0, None), ("h2", 100.0, -30.0, 6.5, 0.2),
                ("h3", 250.0, 60.0, 9.0, None)]
        st_ = stars.StarSet(rows)
        jd = 2460000.5
        if ne.HAVE_NUMPY:
            ne.PERF["numpy"] = True
            vec = st_.visible(jd, 45.0, 10.0, 7.0)
            ne.PERF["numpy"] = False
            sca = st_.visible(jd, 45.0, 10.0, 7.0)
            assert len(vec) == len(sca)
            for a, b in zip(vec, sca):
                assert a[0] == pytest.approx(b[0], abs=1e-9)
                assert a[2:] == b[2:]
            assert all(x[0] > 0 and x[2] <= 7.0 for x in vec)
        assert st_.visible(jd, 45.0, 10.0, 3.0) == []

    def test_get_stars_cache_key_respects_named(self, tmp_path, monkeypatch):
        doc = {"type": "FeatureCollection", "features": [star_feature(1, 10.0, 20.0, 5.0)]}
        (tmp_path / "stars.6.json").write_text(json.dumps(doc), encoding="utf-8")
        monkeypatch.setattr(stars, "data_dir", lambda: str(tmp_path))
        monkeypatch.setattr(stars, "_CACHE", {})
        first, err = stars.get_stars((), 6.0)
        assert err == "" and len(first.rows) == 1 and first.level == "stars.6"
        second, err2 = stars.get_stars(((10.0, 20.0),), 6.0)
        assert err2 == ""
        assert len(second.rows) == 0 and second.n_skipped == 1

    def test_get_stars_missing_and_malformed(self, tmp_path, monkeypatch):
        monkeypatch.setattr(stars, "data_dir", lambda: str(tmp_path))
        monkeypatch.setattr(stars, "_CACHE", {})
        empty, err = stars.get_stars((), 6.0)
        assert empty.rows == [] and err == ""
        (tmp_path / "stars.6.json").write_text("{ bad json", encoding="utf-8")
        monkeypatch.setattr(stars, "_CACHE", {})
        empty, err = stars.get_stars((), 6.0)
        assert empty.rows == [] and "star data unusable (stars.6)" in err

    @pytest.mark.parametrize("bad_features", [
        ["not a feature"],
        [{"id": 1, "geometry": [], "properties": {"mag": 1}}],
        [{"id": 1, "geometry": {"type": "Point", "coordinates": []}, "properties": {"mag": 1}}],
        [{"id": 1, "geometry": {"type": "Point", "coordinates": 3}, "properties": {"mag": 1}}],
        [{"id": 1, "geometry": {"type": "Point", "coordinates": [0, 0]}, "properties": []}],
        [{"id": 1, "geometry": {"type": "Point", "coordinates": [0, 0]}, "properties": {}}],
        [{"id": 1, "geometry": {"type": "Point", "coordinates": [0, 0]}, "properties": {"mag": "x"}}],
        [{"id": 1, "geometry": {"type": "Point", "coordinates": [0, 0]}, "properties": {"mag": 10 ** 400}}],
    ])
    def test_parse_stars_normalizes_malformed_shapes_to_value_error(self, bad_features):
        with pytest.raises(ValueError):
            stars.parse_stars({"type": "FeatureCollection", "features": bad_features})

    @pytest.mark.parametrize("bad_features", [
        ["not a feature"],
        [{"id": 1, "geometry": {"type": "Point", "coordinates": []}, "properties": {"mag": 1}}],
        [{"id": 1, "geometry": {"type": "Point", "coordinates": [0, 0]}, "properties": []}],
    ])
    def test_get_stars_never_raises_on_malformed_shapes(self, tmp_path, monkeypatch, bad_features):
        (tmp_path / "stars.6.json").write_text(json.dumps({"features": bad_features}), encoding="utf-8")
        monkeypatch.setattr(stars, "data_dir", lambda: str(tmp_path))
        monkeypatch.setattr(stars, "_CACHE", {})
        got, err = stars.get_stars((), 6.0)
        assert got.rows == [] and "star data unusable (stars.6)" in err

    def test_get_names_priority_and_errors(self, tmp_path, monkeypatch):
        monkeypatch.setattr(stars, "data_dir", lambda: str(tmp_path))
        monkeypatch.setattr(stars, "_CACHE", {})
        (tmp_path / "starnames.json").write_text(json.dumps({
            "1": {"name": " Sirius ", "desig": "d", "bayer": "b"},
            "2": {"name": "", "desig": "Alpha", "bayer": "b"},
            "3": {"bayer": "Beta"},
            "4": "not a dict",
            "5": {"name": "   "},
        }), encoding="utf-8")
        assert stars.get_names() == {"1": "Sirius", "2": "Alpha", "3": "Beta"}
        (tmp_path / "starnames.json").write_text("broken", encoding="utf-8")
        monkeypatch.setattr(stars, "_CACHE", {})
        assert stars.get_names() == {}


class TestBinaryCatalogs:
    AWST_BLOB = struct.pack("<4sHHQ", b"AWST", 1, 28, 2) + b"".join(
        struct.pack("<Iddff", *r) for r in [(32349, 101.28, -16.72, -1.46, 0.0), (1, 2.0, 3.0, 5.5, math.nan)])

    def test_awst_roundtrip_and_indexing(self, tmp_path):
        path = tmp_path / "stars.awst"
        path.write_bytes(self.AWST_BLOB)
        with StarCatalogBinary(path) as cat:
            assert len(cat) == 2
            assert cat[0].hip_id == 32349 and cat[-1].hip_id == 1
            assert [r.hip_id for r in cat] == [32349, 1]
            assert [r.hip_id for r in cat[::-1]] == [1, 32349]
            assert not cat[1].has_bv and cat[0].has_bv
            with pytest.raises(IndexError):
                cat[2]
            with pytest.raises(TypeError):
                cat["x"]
            with pytest.raises(IndexError):
                cat.get(5)
        # context manager closes the handle
        assert cat._file.closed

    @given(st.binary(min_size=0, max_size=80))
    @settings(max_examples=60, deadline=None)
    def test_awst_fuzz_never_crashes_unexpectedly(self, blob):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "f.awst")
            with open(p, "wb") as f:
                f.write(blob)
            try:
                cat = StarCatalogBinary(p)
            except ValueError:
                return
            try:
                for r in cat:
                    assert isinstance(r.hip_id, int)
            finally:
                cat.close()

    def test_awds_roundtrip_with_weird_types_and_utf8(self, tmp_path):
        def awds(records):
            table, recs = bytearray(), bytearray()
            for strings, *nums in records:
                offs, lens = [], []
                for s in strings:
                    b = s.encode("utf-8")
                    offs.append(len(table)); lens.append(len(b)); table += b
                recs += struct.pack("<7I7Hddffff", *offs, *lens, *nums)
            return struct.pack("<4sHHQQ", b"AWDS", 1, 74, len(records), len(table)) + bytes(recs) + bytes(table)

        recs = [((f"id{i}", "Nébula Ω", "g", "", "", "", ""), 10.0 + i, -2.5 * i, 5.0 + i, 3.0, 2.0, 0.4)
                for i in range(3)]
        path = tmp_path / "dsos.awds"
        path.write_bytes(awds(recs))
        cat = DsoCatalogBinary(path)
        assert len(cat) == 3
        assert [r.desig for r in cat] == ["Nébula Ω"] * 3
        assert cat[-1].ra == 12.0 and cat[0].feature_id == "id0"
        assert cat[0].has_mag and cat[0].has_dim
        with pytest.raises(IndexError):
            cat[3]
        with pytest.raises(TypeError):
            cat[1.0]

    @given(st.binary(min_size=0, max_size=120))
    @settings(max_examples=60, deadline=None)
    def test_awds_fuzz_never_crashes_unexpectedly(self, blob):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "f.awds")
            with open(p, "wb") as f:
                f.write(blob)
            try:
                cat = DsoCatalogBinary(p)
            except ValueError:
                return
            for r in cat:
                assert isinstance(r.desig, str)


class _DsoRec(SimpleNamespace):
    @property
    def has_mag(self):
        return math.isfinite(self.mag) and self.mag < 998.5

    @property
    def has_dim(self):
        return math.isfinite(self.dim_major)


def dso_rec(typ="g", ra=10.0, dec=20.0, mag=5.0, dim=2.0, desig="X", fid="F"):
    return _DsoRec(type=typ, ra=ra, dec=dec, mag=mag, dim_major=dim, dim_minor=math.nan, bv=math.nan,
                   desig=desig, feature_id=fid)


class TestDsoLayer:
    def test_rows_from_filters(self):
        recs = [
            dso_rec(typ="g", ra=10.0, dec=20.0, mag=5.0, dim=3.0, desig="M31"),
            dso_rec(typ="dn", ra=10.0, dec=20.0, mag=5.0),             # unmapped type
            dso_rec(typ="g", mag=999.0),                               # unknown magnitude
            dso_rec(typ="g", ra=float("nan")),                         # non-finite
            dso_rec(typ="g", ra=360.0),                                # out of [0, 360)
            dso_rec(typ="g", dec=-91.0),                               # out of [-90, 90]
            dso_rec(typ="gg", ra=1.0, dec=2.0, mag=6.0, dim=float("nan"), desig="", fid="FID"),
        ]
        rows, dropped = dso_layer.rows_from(recs)
        assert len(rows) == 2 and dropped == 5
        assert rows[0]["id"] == "M31" and rows[0]["kind"] == "GX" and rows[0]["size"] == 3.0
        assert rows[1]["id"] == "FID" and rows[1]["size"] == 0.0

    def test_dsoset_dedup_wraparound_first_priority_and_visible(self):
        rows = [
            {"id": "A", "kind": "GX", "ra": 359.99, "dec": 0.0, "mag": 5.0, "size": 1.0},
            {"id": "B", "kind": "GX", "ra": 0.01, "dec": 0.0, "mag": 4.0, "size": 1.0},  # 0.02 deg from A
            {"id": "C", "kind": "GX", "ra": 100.0, "dec": 20.0, "mag": 3.0, "size": 1.0},
        ]
        ds = dso_layer.DsoSet(rows)
        assert [r["id"] for r in ds.rows] == ["C", "B"]  # brighter B wins, then sorted by magnitude
        assert ds.mags == sorted(ds.mags) and ds.n_skipped == 1

        named = [(359.99, 0.0)]
        ds2 = dso_layer.DsoSet(rows, named=named,
                               first=[{"id": "FIRST", "kind": "EN", "ra": 100.05, "dec": 20.0, "mag": 9.0, "size": 1.0}])
        ids = [r["id"] for r in ds2.rows]
        assert "B" not in ids and "A" not in ids and "FIRST" in ids and "C" not in ids

        jd = 2451545.0
        vis_low = ds2.visible(jd, 45.0, 10.0, 2.0)
        assert vis_low == []
        vis = ds2.visible(jd, 90.0, 0.0, 10.0)  # north pole: every dec >= 0 object is above horizon
        assert {r[2]["id"] for r in vis} == set(ids)
        assert all(a > 0 and r["mag"] <= 10.0 for a, z, r in vis)

    def test_get_dsos_cache_uses_named_and_reports_errors(self, monkeypatch):
        calls = []
        monkeypatch.setattr(dso_layer, "_CACHE", {})
        fake = dso_layer.DsoSet([{"id": "X", "kind": "GX", "ra": 1.0, "dec": 1.0, "mag": 5.0, "size": 1.0}])

        def fake_load(name, directory=None, named=()):
            calls.append((name, tuple(named)))
            return fake

        monkeypatch.setattr(dso_layer, "load_set", fake_load)
        a, err = dso_layer.get_dsos((), 9.0)
        assert err == "" and a is fake
        b, err2 = dso_layer.get_dsos(((1.0, 1.0),), 9.0)
        assert err2 == "" and len(calls) == 2 and calls[1][1] == ((1.0, 1.0),)

        def broken(name, directory=None, named=()):
            raise ValueError("bad file")

        monkeypatch.setattr(dso_layer, "load_set", broken)
        monkeypatch.setattr(dso_layer, "_CACHE", {})
        got, err = dso_layer.get_dsos((), 9.0)
        assert got is dso_layer.EMPTY and "deep-sky data unusable" in err

    def test_load_set_missing_and_corrupt(self, tmp_path):
        # No binary directory at all -> EMPTY, not an error
        assert dso_layer.load_set("dsos.6.awds", directory=str(tmp_path)) is dso_layer.EMPTY
        bin_dir = tmp_path / "binary"
        bin_dir.mkdir()
        (bin_dir / "messier.awds").write_bytes(b"corrupt")
        with pytest.raises(ValueError):
            dso_layer.load_set("dsos.6.awds", directory=str(tmp_path))


class TestConstellations:
    def lines_doc(self, features):
        return {"type": "FeatureCollection", "features": features}

    def test_parse_lines_variants_and_duplicates(self):
        def f(cid, geom):
            return {"id": cid, "geometry": geom}
        doc = self.lines_doc([
            f("Ori", {"type": "MultiLineString", "coordinates": [[[0, 0], [10, 0]], [[0, 0]]]}),
            f("Ser", {"type": "LineString", "coordinates": [[-10, 5], [-20, 10]]}),
            f("Ser", {"type": "LineString", "coordinates": [[350, 1], [355, 2]]}),
            f(None, {"type": "Point", "coordinates": [0, 0]}),
        ])
        with pytest.raises(ValueError, match="without an id"):
            constellations.parse_lines(doc)
        doc["features"] = doc["features"][:3]
        out = constellations.parse_lines(doc)
        assert set(out) == {"Ori", "Ser", "Ser#2"}
        assert out["Ori"] == [[(0.0, 0.0), (10.0, 0.0)]]  # too-short line dropped
        assert out["Ser"][0][0] == (350.0, 5.0)  # -10 folded to 350
        assert out["Ser#2"][0][0] == (350.0, 1.0)

    @pytest.mark.parametrize("geom", [
        {"type": "Point", "coordinates": [0, 0]},
        {"type": "MultiLineString", "coordinates": "bad"},
        {"type": "LineString", "coordinates": [[0, 0], [361, 0]]},
        {"type": "LineString", "coordinates": [[0, 0], [0, -91]]},
    ])
    def test_parse_lines_rejects_bad_geometry(self, geom):
        with pytest.raises((ValueError, KeyError, TypeError)):
            constellations.parse_lines(self.lines_doc([{"id": "X", "geometry": geom}]))

    def test_parse_names_fallbacks(self):
        doc = self.lines_doc([
            {"id": "Ori", "geometry": {"type": "Point", "coordinates": [-10, 5]},
             "properties": {"name": "Orion", "la": "ignored"}},
            {"id": "Tau", "geometry": {"type": "Point", "coordinates": [20, 10]},
             "properties": {"la": "Taurus"}},
            {"id": "Gem", "geometry": {"type": "Point", "coordinates": [30, 20]}, "properties": {}},
        ])
        out = constellations.parse_names(doc)
        assert out["Ori"] == ("Orion", 350.0, 5.0)
        assert out["Tau"] == ("Taurus", 20.0, 10.0)
        assert out["Gem"] == ("Gem", 30.0, 20.0)

    def test_centroid_and_horizon_cut(self):
        ra, dec = _centroid([(359.0, 0.0), (1.0, 0.0)])
        assert ra == pytest.approx(0.0, abs=1e-6) and dec == pytest.approx(0.0, abs=1e-6)
        assert _centroid([(0.0, 5.0), (180.0, -5.0)]) == (0.0, 5.0)  # cancellation fallback
        assert _horizon_cut(30.0, 90.0, 0.0, 270.0) == pytest.approx(270.0, abs=1e-6)
        az = _horizon_cut(10.0, 10.0, -10.0, 20.0)
        assert 10.0 < az < 20.0

    def test_constellation_set_segments_and_labels(self):
        jd = 2451545.0
        gmst = 280.46061837 % 360.0
        north_ra = gmst % 360.0
        # At lat=0, lon=0: H=60 => alt=30; H=120 => alt=-30 (dec=0)
        lines = {"X": [[(north_ra + 60.0, 0.0), (north_ra + 120.0, 0.0)]]}
        names = {"X": ("Test", 0.0, 0.0)}
        cset = ConstellationSet(lines, names)
        segs = cset.segments(jd, 0.0, 0.0)
        assert len(segs) == 1
        a1, z1, a2, z2 = segs[0]
        assert a1 == pytest.approx(30.0, abs=1e-6)
        assert a2 == pytest.approx(0.0, abs=1e-6)
        labels = cset.label_positions(jd, 90.0, 0.0)  # north pole: dec 0/centroid? point above horizon
        assert isinstance(labels, list) and all(a > 0 for _n, a, _z in labels)
        empty = ConstellationSet({}, {})
        assert empty.segments(jd, 0.0, 0.0) == [] and empty.label_positions(jd, 0.0, 0.0) == []

        if ne.HAVE_NUMPY:
            ne.PERF["numpy"] = True
            vec = cset.segments(jd, 0.0, 0.0)
            ne.PERF["numpy"] = False
            sca = cset.segments(jd, 0.0, 0.0)
            assert len(vec) == len(sca) == 1
            assert all(abs(vec[0][i] - sca[0][i]) < 1e-7 for i in range(4))

    def test_load_set_missing_malformed_and_cache(self, tmp_path, monkeypatch):
        cset = constellations.load_set(directory=str(tmp_path))
        assert cset.segments(2451545.0, 0.0, 0.0) == []
        (tmp_path / constellations.LINES_FILE).write_text("{bad", encoding="utf-8")
        with pytest.raises(ValueError, match="invalid JSON"):
            constellations.load_set(directory=str(tmp_path))

        monkeypatch.setattr(constellations, "_CACHE", {})
        monkeypatch.setattr(constellations, "data_dir", lambda: str(tmp_path))
        got, err = constellations.get_constellations()
        assert got is constellations.EMPTY and "constellation data unusable" in err

    @pytest.mark.parametrize("bad_features", [
        ["not a feature"],
        [{"id": "X", "geometry": [], "properties": {}}],
        [{"id": "X", "geometry": {"type": "LineString", "coordinates": [[], [1, 2]]}}],
        [{"id": "X", "geometry": {"type": "LineString", "coordinates": [1, 2]}}],
        [{"id": "X", "geometry": {"type": "LineString", "coordinates": [[None, 0], [1, 2]]}}],
        [{"properties": [], "geometry": {"type": "LineString", "coordinates": [[0, 0], [1, 1]]}}],
    ])
    def test_parse_lines_normalizes_malformed_shapes_to_value_error(self, bad_features):
        with pytest.raises(ValueError):
            constellations.parse_lines(self.lines_doc(bad_features))

    @pytest.mark.parametrize("bad_features", [
        ["not a feature"],
        [{"id": "X", "geometry": {"type": "Point", "coordinates": []}, "properties": {}}],
        [{"id": "X", "geometry": {"type": "Point", "coordinates": {"lon": 0, "lat": 0}}, "properties": {}}],
        [{"id": "X", "geometry": {"type": "Point", "coordinates": "ab"}, "properties": {}}],
        [{"id": "X", "geometry": {"type": "Point", "coordinates": [10 ** 400, 0]}, "properties": {}}],
    ])
    def test_parse_names_normalizes_malformed_shapes_to_value_error(self, bad_features):
        with pytest.raises(ValueError):
            constellations.parse_names(self.lines_doc(bad_features))

    def test_get_constellations_never_raises_on_malformed_shapes(self, tmp_path, monkeypatch):
        doc = {"features": ["not a feature"]}
        (tmp_path / constellations.LINES_FILE).write_text(json.dumps(doc), encoding="utf-8")
        monkeypatch.setattr(constellations, "_CACHE", {})
        monkeypatch.setattr(constellations, "data_dir", lambda: str(tmp_path))
        got, err = constellations.get_constellations()
        assert got is constellations.EMPTY and "constellation data unusable" in err


class TestNumpyEngine:
    def test_apply_perf_tolerates_non_dict_sections(self):
        ne.apply_perf({"perf": {"numpy": False, "astropy": True}})
        assert ne.PERF == {"numpy": False, "astropy": True}
        ne.apply_perf({"perf": "bad"})
        assert ne.PERF == {"numpy": True, "astropy": False}
        ne.apply_perf({"perf": None})
        assert ne.PERF == {"numpy": True, "astropy": False}
        ne.apply_perf(None)
        assert ne.PERF == {"numpy": True, "astropy": False}
        ne.apply_perf({})
        assert ne.PERF["numpy"] is True and ne.PERF["astropy"] is False

    def test_np_crossings_linear_interpolation(self):
        ts = [0.0, 1.0, 2.0, 3.0, 4.0]
        alt = [-2.0, -1.0, 0.0, 1.0, 2.0]  # exactly zero at t=2 counts as non-negative
        out = ne.np_crossings(ts, alt, 0.0)
        assert out == [("rise", 2.0)]
        out2 = ne.np_crossings(ts, [2.0, 1.0, 0.0, -1.0, -2.0], 0.0)
        assert out2 == [("set", 2.0)]
        out3 = ne.np_crossings(ts, [-1.0, 1.0, -1.0, 1.0, -1.0], 0.0)
        assert [k for k, _t in out3] == ["rise", "set", "rise", "set"]
        assert [t for _k, t in out3] == pytest.approx([0.5, 1.5, 2.5, 3.5])
        assert ne.np_crossings(ts, [1.0, 2.0, 3.0, 4.0, 5.0], 0.0) == []

    def test_body_events_numpy_matches_scalar(self):
        if not ne.HAVE_NUMPY:
            pytest.skip("NumPy not installed")
        t0 = 1774000000.0  # equinox-ish
        ne.PERF["numpy"] = True
        vec = ne.body_events("sun", t0, t0 + 2 * 86400, 600, -0.833, 45.0, 10.0)
        ne.PERF["numpy"] = False
        sca = ne.body_events("sun", t0, t0 + 2 * 86400, 600, -0.833, 45.0, 10.0)
        rise_vec = [t for k, t in vec if k == "rise"]
        rise_sca = [t for k, t in sca if k == "rise"]
        assert len(rise_vec) == len(rise_sca) == 2
        assert len(vec) == len(sca) == 4
        for a, b in zip(rise_vec, rise_sca):
            assert abs(a - b) < 300.0

    def test_scan_body_numpy_matches_scalar(self):
        if not ne.HAVE_NUMPY:
            pytest.skip("NumPy not installed")
        t0 = 1760400000.0
        for name in ("Jupiter", "Moon"):
            ne.PERF["numpy"] = True
            bv, vv = ne.scan_body(name, t0, t0 + 8 * 3600, 32, 10.0, 105.0)
            ne.PERF["numpy"] = False
            bs, vs = ne.scan_body(name, t0, t0 + 8 * 3600, 32, 10.0, 105.0)
            assert bv[0] == pytest.approx(bs[0], abs=1e-6)
            assert bv[1] == pytest.approx(bs[1], abs=1e-6)
            assert len(vv) == len(vs)
            if vv:
                assert vv[0] == pytest.approx(vs[0], abs=1e-6)

    def test_catalog_and_star_lists_numpy_match_scalar(self):
        if not ne.HAVE_NUMPY:
            pytest.skip("NumPy not installed")
        jd = 2460000.5
        mpos = {"ra": 120.0, "dec": -10.0}
        ne.PERF["numpy"] = True
        a1, z1, s1 = ne.catalog_altaz_sep(jd, 20.0, 30.0, mpos)
        sa1, sz1 = ne.star_altaz(jd, 20.0, 30.0)
        ne.PERF["numpy"] = False
        a2, z2, s2 = ne.catalog_altaz_sep(jd, 20.0, 30.0, mpos)
        sa2, sz2 = ne.star_altaz(jd, 20.0, 30.0)
        for x, y in zip(a1, a2):
            assert x == pytest.approx(y, abs=1e-7)
        for x, y in zip(z1, z2):
            assert abs((x - y + 180.0) % 360.0 - 180.0) < 1e-7
        for x, y in zip(s1, s2):
            assert x == pytest.approx(y, abs=1e-7)
        for x, y in zip(sa1, sa2):
            assert x == pytest.approx(y, abs=1e-7)
        for x, y in zip(sz1, sz2):
            assert abs((x - y + 180.0) % 360.0 - 180.0) < 1e-7
