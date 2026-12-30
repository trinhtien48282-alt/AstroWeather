"""Offscreen Qt and GUI-logic property/edge tests.

Covers tolerant widget setters, Canvas scrolling, altitude-graph zoom/lerp arithmetic,
gear validation and the sky star-limit slider/save flow.  Qt runs headlessly because
tests/conftest.py sets QT_QPA_PLATFORM=offscreen before PySide6 is imported.
"""
import copy
import math
from types import SimpleNamespace

import pytest
from hypothesis import given, settings, strategies as st
from PySide6.QtWidgets import QApplication

import config
from gui import qt
from gui import calculators_page, settings_page, sky_page
from gui.altitude_graph import MIN_SPAN, fit_view, lerp, zoom_view
from gui.calculators_page import CalculatorsPage
from gui.settings_page import SettingsPage
from gui.sky_page import SkyPage


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


class TestSliderWidget:
    def test_zero_span_and_nonfinite_values_do_not_crash(self, qapp):
        calls = []
        root = qt.Frame(None)
        sl = qt.Slider(root, from_=5.0, to=5.0, number_of_steps=100, command=calls.append)
        for value in (0.0, 5.0, 99.0, float("nan"), float("inf"), "bad"):
            sl.set(value)
            assert sl.value() == 0
            assert sl.get() == pytest.approx(5.0)
        assert calls == []  # set() blocks command signals

    def test_bounds_clamping_and_callback(self, qapp):
        calls = []
        root = qt.Frame(None)
        sl = qt.Slider(root, from_=0.0, to=10.0, number_of_steps=10, command=calls.append)
        sl.set(-5.0)
        assert sl.value() == 0 and sl.get() == pytest.approx(0.0)
        sl.set(50.0)
        assert sl.value() == 10 and sl.get() == pytest.approx(10.0)
        sl.set(float("nan"))
        assert sl.value() == 0
        # user/Qt value changes still invoke the command with the mapped value
        sl.setValue(5)
        assert calls and calls[-1] == pytest.approx(5.0)

    def test_reverse_span_maps_correctly(self, qapp):
        root = qt.Frame(None)
        sl = qt.Slider(root, from_=10.0, to=0.0, number_of_steps=10)
        sl.set(5.0)
        assert sl.get() == pytest.approx(5.0)
        sl.set(10.0)
        assert sl.get() == pytest.approx(10.0)
        sl.set(0.0)
        assert sl.get() == pytest.approx(0.0)


class TestScrollBarWidget:
    def test_normal_thumb_and_moveto_command(self, qapp):
        moves = []
        root = qt.Frame(None)
        bar = qt.ScrollBar(root, orientation="horizontal", command=lambda cmd, f: moves.append((cmd, f)))
        bar.set(0.1, 0.35)
        assert bar.maximum() == 7500
        assert bar.pageStep() == 2500
        assert bar.value() == 1000
        bar.setValue(bar.maximum())
        assert moves[-1] == ("moveto", pytest.approx(0.75))

    @pytest.mark.parametrize("first,last", [
        (float("nan"), 0.5),
        (0.0, float("nan")),
        (float("inf"), 0.5),
        (-1.0, 2.0),
        (0.8, 0.2),
        ("bad", None),
    ])
    def test_malformed_ranges_are_clamped(self, qapp, first, last):
        root = qt.Frame(None)
        bar = qt.ScrollBar(root)
        bar.set(first, last)
        assert 0 <= bar.value() <= bar.maximum()
        assert bar.pageStep() >= 1
        assert bar.maximum() >= 0


class TestCanvasBehavior:
    def test_scroll_clamping_callback_and_delete(self, qapp):
        root = qt.Frame(None)
        c = qt.Canvas(root, width=200, height=100, xscrollincrement=10)
        root.show()
        c.show()
        c.resize(200, 100)
        qapp.processEvents()
        seen = []
        c.configure(scrollregion=(0, 0, 1000, 100), xscrollcommand=lambda a, b: seen.append((a, b)))
        assert seen[-1] == pytest.approx((0.0, 0.2))
        c.xview_scroll(3, "units")
        assert c.xoff == 30 and c.canvasx(5) == 35
        assert c.xview()[0] == pytest.approx(30.0 / 1000.0)
        c.xview_moveto(2.0)
        assert c.xoff == 800  # clamped to scroll_width - width
        c.xview_moveto(-1.0)
        assert c.xoff == 0
        c.xview_moveto(1.0)
        assert c.xoff == 800
        c.resize(500, 100)
        qapp.processEvents()
        assert c.xoff == 500  # clamped after growing the viewport

        c.create_line(0, 0, 10, 10, tags="a")
        c.create_rectangle(0, 0, 10, 10, tags="b")
        assert len(c.items) == 2
        c.delete("a")
        assert len(c.items) == 1 and c.items[0]["tag"] == "b"
        c.delete("all")
        assert c.items == []
        root.close()
        qapp.processEvents()

    def test_batch_marks_dirty_and_paint_culls_items(self, qapp):
        root = qt.Frame(None)
        c = qt.Canvas(root, width=120, height=80)
        c.resize(120, 80)
        c.begin_batch()
        c.create_rectangle(10, 10, 30, 30, fill="#ff0000", outline="")
        c.create_rectangle(5000, 10, 5020, 30, fill="#00ff00", outline="")
        assert c._dirty is True
        c.end_batch()
        assert c._dirty is False
        c.grab().toImage()
        assert c.last_paint_count == 1

    def test_mouse_events_include_scroll_offset_and_configure_fires_immediately(self, qapp):
        root = qt.Frame(None)
        c = qt.Canvas(root, width=200, height=100, xscrollincrement=5)
        c.resize(200, 100)
        c.configure(scrollregion=(0, 0, 1000, 100))
        c.xview_scroll(4, "units")
        configured = []
        c.bind("<Configure>", lambda e: configured.append((e.width, e.height)))
        assert configured == [(c.width(), c.height())]
        presses = []
        c.bind("<ButtonPress-1>", lambda e: presses.append((e.x, e.y)))
        # Directly fire the binding with an event-like object, as the Qt handler would.
        c._fire("<ButtonPress-1>", SimpleNamespace(x=10 + c.xoff, y=5, delta=0))
        assert presses == [(30, 5)]


class TestAltitudeGraphMath:
    F0, F1 = 0.0, 36000.0

    @given(st.floats(allow_nan=False, allow_infinity=False, min_value=-10000.0, max_value=46000.0),
           st.floats(allow_nan=False, allow_infinity=False, min_value=-10000.0, max_value=46000.0))
    @settings(max_examples=60, deadline=None)
    def test_fit_view_invariants(self, v0, v1):
        if v0 > v1:
            v0, v1 = v1, v0
        got = fit_view(v0, v1, self.F0, self.F1)
        full = self.F1 - self.F0
        if got is None:
            return
        a, b = got
        assert self.F0 - 1e-9 <= a <= b <= self.F1 + 1e-9
        span = b - a
        assert MIN_SPAN - 1e-9 <= span <= full + 1e-9
        # when the requested window was already within bounds and wide enough, its span is kept
        if v1 - v0 >= MIN_SPAN and v0 >= self.F0 and v1 <= self.F1:
            assert span == pytest.approx(v1 - v0)

    @given(st.floats(allow_nan=False, allow_infinity=False, min_value=0.0, max_value=1.0),
           st.floats(allow_nan=False, allow_infinity=False, min_value=0.01, max_value=100.0))
    @settings(max_examples=50, deadline=None)
    def test_zoom_view_bounds(self, frac, factor):
        got = zoom_view(None, self.F0, self.F1, frac, factor)
        if got is None:
            return
        a, b = got
        assert self.F0 - 1e-9 <= a <= b <= self.F1 + 1e-9
        assert b - a >= min(MIN_SPAN, self.F1 - self.F0) - 1e-9

    def test_fit_and_zoom_edges(self):
        assert fit_view(0.0, 36000.0, 0.0, 0.0) is None
        assert fit_view(100.0, 100.0, 0.0, 36000.0) is not None
        assert fit_view(0.0, 36000.0, 0.0, 1000.0) is None  # full range shorter than MIN_SPAN
        assert zoom_view(None, 0.0, 0.0, 0.5, 2.0) is None
        assert zoom_view((0.0, 36000.0), 0.0, 36000.0, 0.5, 1e-9) is None
        assert zoom_view(None, 0.0, 36000.0, 0.0, 1e6) == pytest.approx((0.0, MIN_SPAN))

    def test_lerp_single_empty_duplicate_and_out_of_range(self):
        assert lerp([], [], 0.0) == 0.0
        assert lerp([10.0], [42.0], 0.0) == 42.0
        assert lerp([10.0], [42.0], 999.0) == 42.0
        assert lerp([0.0, 0.0, 10.0], [1.0, 2.0, 11.0], 0.0) in (1.0, 2.0)
        assert lerp([0.0, 0.0], [1.0, 2.0], 0.0) == 1.0
        assert lerp([0.0, 10.0], [0.0, 100.0], -5.0) == pytest.approx(-50.0)
        assert lerp([0.0, 10.0], [0.0, 100.0], 15.0) == pytest.approx(150.0)
        assert lerp([0.0, 10.0, 20.0], [0.0, 100.0, 0.0], 5.0) == pytest.approx(50.0)

    @given(st.floats(allow_nan=False, allow_infinity=False, min_value=0.0, max_value=1.0),
           st.floats(allow_nan=False, allow_infinity=False, min_value=-1e6, max_value=1e6),
           st.floats(allow_nan=False, allow_infinity=False, min_value=-1e6, max_value=1e6))
    def test_lerp_is_linear_between_two_samples(self, f, y0, y1):
        got = lerp([0.0, 1.0], [y0, y1], f)
        assert got == pytest.approx(y0 + f * (y1 - y0), rel=1e-12, abs=1e-9)


def _make_settings_harness():
    root = qt.Frame(None)
    page = SettingsPage()
    page.gear = {}
    for key in ("name", "mount", "aperture", "focal_length", "obstruction_mm"):
        page.gear[key] = qt.Entry(root)
    page.box_eps = qt.TextBox(root)
    page.box_bl = qt.TextBox(root)
    page.cfg = copy.deepcopy(config.DEFAULT_CONFIG)
    page.calls = []
    page.update_calcs = lambda: page.calls.append("calcs")
    page.reanalyze = lambda: page.calls.append("reanalyze")
    return root, page


def _fill_gear(page, **overrides):
    values = {"name": "My scope", "mount": "EQ", "aperture": "150", "focal_length": "750",
              "obstruction_mm": "30", "eps": "25 mm, 25, 52\n10 mm, 10, 60", "bls": "2x, 2"}
    values.update(overrides)
    for key in ("name", "mount", "aperture", "focal_length", "obstruction_mm"):
        e = page.gear[key]
        e.delete(0, "end")
        e.insert(0, values[key])
    page.box_eps.insert("1.0", values["eps"])
    page.box_bl.insert("1.0", values["bls"])


class TestSaveGear:
    def test_valid_gear_saves_and_recomputes(self, qapp, monkeypatch):
        root, page = _make_settings_harness()
        saved, errors = [], []
        monkeypatch.setattr(settings_page, "save_config", lambda cfg: saved.append(copy.deepcopy(cfg)))
        monkeypatch.setattr(settings_page, "messagebox", SimpleNamespace(showerror=lambda *a: errors.append(a)))
        _fill_gear(page)
        page.save_gear()
        assert errors == []
        assert len(saved) == 1
        assert page.cfg["scope"] == {"name": "My scope", "mount": "EQ", "aperture": 150.0,
                                     "focal_length": 750.0, "obstruction_mm": 30.0}
        assert page.cfg["eyepieces"] == [{"name": "25 mm", "fl": 25.0, "afov": 52.0},
                                         {"name": "10 mm", "fl": 10.0, "afov": 60.0}]
        assert page.cfg["barlows"] == [{"name": "2x", "factor": 2.0}]
        assert page.calls == ["calcs", "reanalyze"]

    def test_blank_name_and_mount_use_defaults_and_empty_barlows_allowed(self, qapp, monkeypatch):
        root, page = _make_settings_harness()
        saved = []
        monkeypatch.setattr(settings_page, "save_config", lambda cfg: saved.append(copy.deepcopy(cfg)))
        monkeypatch.setattr(settings_page, "messagebox", SimpleNamespace(showerror=lambda *a: (_ for _ in ()).throw(AssertionError(a))))
        _fill_gear(page, name="", mount="", obstruction_mm="", bls="")
        page.save_gear()
        assert page.cfg["scope"]["name"] == "Scope"
        assert page.cfg["scope"]["mount"] == "AZ"
        assert page.cfg["scope"]["obstruction_mm"] == 0.0
        assert page.cfg["barlows"] == []
        assert len(saved) == 1

    @pytest.mark.parametrize("override", [
        {"aperture": "0"},
        {"aperture": "-10"},
        {"aperture": "nan"},
        {"aperture": "inf"},
        {"aperture": "not-a-number"},
        {"focal_length": "0"},
        {"focal_length": "nan"},
        {"focal_length": "inf"},
        {"obstruction_mm": "-1"},
        {"obstruction_mm": "nan"},
        {"obstruction_mm": "inf"},
        {"obstruction_mm": "150"},  # equal to aperture
        {"eps": ""},
        {"eps": "25 mm, 25"},
        {"eps": "25 mm, 25, 52, extra"},
        {"eps": "bad, 0, 52"},
        {"eps": "bad, nan, 52"},
        {"eps": "bad, 25, inf"},
        {"eps": "bad, 25, 0"},
        {"bls": "2x, 0"},
        {"bls": "2x, nan"},
        {"bls": "2x, inf"},
        {"bls": "2x"},
        {"bls": "2x, 2, extra"},
    ])
    def test_invalid_gear_reports_error_and_keeps_old_config(self, qapp, monkeypatch, override):
        root, page = _make_settings_harness()
        original = copy.deepcopy(page.cfg)
        saved, errors = [], []
        monkeypatch.setattr(settings_page, "save_config", lambda cfg: saved.append(cfg))
        monkeypatch.setattr(settings_page, "messagebox", SimpleNamespace(showerror=lambda *a: errors.append(a)))
        _fill_gear(page, **override)
        page.save_gear()
        assert len(errors) == 1
        assert saved == []
        assert page.calls == []
        assert page.cfg == original


class _CalcHarness(CalculatorsPage):
    """Headless CalculatorsPage with the few collaborators build_scope() expects."""

    def __init__(self):
        self.cfg = copy.deepcopy(config.DEFAULT_CONFIG)
        self.analysis = None
        self.ent, self.out, self.opt = {}, {}, {}
        self._calc_job = None
        self.f_mono = self.f_ui = self.f_h2 = self.f_small = None
        self._last_text = {}

    def card(self, parent, title=None, pady=4):
        f = qt.Frame(parent, fg_color="#141822")
        f.pack(fill="x", padx=4, pady=pady)
        if title:
            qt.Label(f, text=title)
        return f

    def set_text(self, box, text):
        self._last_text[id(box)] = text
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", text)
        box.configure(state="disabled")

    def after(self, _ms, callback):
        return callback


class TestCalculators:
    def _page(self, qapp):
        root = qt.Frame(None)
        page = _CalcHarness()
        page.build_scope(root)
        page.update_calcs()
        return root, page

    def test_defaults_render_finite_results(self, qapp):
        root, page = self._page(qapp)
        assert "edge to edge:" in page.out["drift"].cget("text")
        assert "Image scale:" in page.out["cam"].cget("text")
        assert "nan" not in page.out["cam"].cget("text").lower()
        root.close()

    @pytest.mark.parametrize("field,value", [
        ("drift_dec", "inf"), ("drift_dec", "-inf"), ("drift_dec", "nan"),
        ("cam_dec", "inf"), ("cam_dec", "-inf"), ("cam_dec", "nan"),
        ("ang_val", "inf"), ("phys_size", "nan"), ("phys_dist", "inf"),
        ("ep_fl", "inf"), ("ep_afov", "nan"), ("ep_barlow", "inf"),
        ("fit_size", "inf"), ("dbl_sep", "nan"), ("feat", "inf"),
        ("cam_pix", "inf"), ("cam_w", "nan"), ("cam_h", "inf"),
        ("cam_lens", "inf"), ("cam_fno", "nan"), ("cam_ep", "inf"),
        ("cam_barlow", "inf"), ("cam_seeing", "nan"),
    ])
    def test_nonfinite_entries_never_crash_or_leak(self, qapp, field, value):
        root, page = self._page(qapp)
        page.ent[field].delete(0, "end")
        page.ent[field].insert(0, value)
        page.update_calcs()
        for key in ("mag", "fit", "ang", "phys", "res", "drift", "cam"):
            text = page.out[key].cget("text").lower()
            assert "inf" not in text and "nan" not in text
        # Invalid drift/camera entries fall back to a usable default rather than crashing.
        assert page.num(field) is None
        if field == "drift_dec":
            assert page.num(field, 0.0) == 0.0
            assert "edge to edge:" in page.out["drift"].cget("text")
        if field == "cam_dec":
            assert page.num(field, 0.0) == 0.0
            assert "Image scale:" in page.out["cam"].cget("text")
        root.close()

    def test_num_accepts_comma_decimal_and_rejects_malformed(self, qapp):
        root, page = self._page(qapp)
        e = page.ent["ep_fl"]
        for raw, expected in (("12,5", 12.5), (" 7 ", 7.0), ("nan", None), ("inf", None),
                              ("-inf", None), ("1e999", None), ("abc", None), ("", None)):
            e.delete(0, "end")
            e.insert(0, raw)
            assert page.num("ep_fl") == expected
        assert page.num("missing", 3.0) == 3.0
        root.close()

    def test_apply_preset_and_moon_fill_entries(self, qapp, monkeypatch):
        root, page = self._page(qapp)
        saved = []
        monkeypatch.setattr(calculators_page, "save_config", lambda cfg: saved.append(cfg))
        page.on_cam_preset("iPhone 16 Pro Max - main 12 MP binned")
        assert page.ent["cam_pix"].get() == "2.44"
        assert page.opt["cam_mode"].get() == calculators_page.CAM_MODES[1]
        assert "2x2 binned" in page.cam_note.cget("text")
        assert saved and saved[-1]["camera"]["preset"] == "iPhone 16 Pro Max - main 12 MP binned"
        page.analysis = {"moon": {"now": {"dist_km": 123456.0}}}
        page.preset_moon()
        assert page.ent["phys_dist"].get() == "123456"
        page.analysis = None
        page.preset_moon()
        assert page.ent["phys_dist"].get().isdigit()
        root.close()


    def test_previews_copy_and_scope_summary(self, qapp):
        root, page = self._page(qapp)
        page.after_cancel = lambda _job: None  # textChanged edits reschedule synchronously in this harness
        # The telescope silhouette was removed; the useful calculation previews remain.
        assert not hasattr(page, "setup_canvas")
        for key in ("fov_canvas", "fit_canvas", "cam_canvas"):
            canvas = getattr(page, key)
            assert canvas.items, f"{key} was not drawn"
            assert any(i["kind"] == "text" for i in canvas.items)
        assert "eyepiece" in page.lbl_setup_summary.cget("text").lower()
        # Copy buttons put the exact result text on the clipboard.
        assert page.copy_out("mag") is True
        assert qapp.clipboard().text() == page.out["mag"].cget("text")
        assert page.copy_out("combos") is True
        assert "Combination" in qapp.clipboard().text()
        # Camera preview reacts to a preset and the afocal eyepiece circle.
        page.on_cam_preset("iPhone 16 Pro Max - main 12 MP binned")
        cam_texts = [i["opts"].get("text", "") for i in page.cam_canvas.items if i["kind"] == "text"]
        assert any("frame" in t for t in cam_texts)
        assert any("eyepiece field" in t for t in cam_texts)
        # Invalid entries clear the camera preview gracefully.
        page.ent["cam_pix"].delete(0, "end")
        page.ent["cam_pix"].insert(0, "0")
        page.update_calcs()
        assert any("Enter valid camera numbers" in i["opts"].get("text", "") for i in page.cam_canvas.items)
        root.close()


class TestStarLimitFlow:
    def test_on_star_limit_rounds_kicks_and_debounces_save(self, qapp, monkeypatch):
        root = qt.Frame(None)
        page = SkyPage()
        page.cfg = copy.deepcopy(config.DEFAULT_CONFIG)
        kicked = []
        page.sky_kick = lambda: kicked.append(1)
        jobs = {}
        next_id = [0]

        def fake_after(ms, callback):
            next_id[0] += 1
            jobs[next_id[0]] = (ms, callback)
            return next_id[0]

        def fake_cancel(job):
            jobs.pop(job, None)

        page.after = fake_after
        page.after_cancel = fake_cancel
        page._star_save = None
        saved = []
        monkeypatch.setattr(sky_page, "save_config", lambda cfg: saved.append(copy.deepcopy(cfg)))
        page.on_star_limit(3.14159)
        assert page.cfg["sky"]["star_mag_limit"] == 3.1
        assert kicked == [1]
        assert len(jobs) == 1
        first_job = next(iter(jobs))
        page.on_star_limit(4.26)
        assert page.cfg["sky"]["star_mag_limit"] == 4.3
        assert len(jobs) == 1 and first_job not in jobs  # previous debounce cancelled
        assert saved == []
        ms, callback = next(iter(jobs.values()))
        assert ms == 400
        callback()
        assert len(saved) == 1 and saved[0]["sky"]["star_mag_limit"] == 4.3

    def test_sky_set_star_limit_updates_config_and_slider_only_when_built(self, qapp):
        root = qt.Frame(None)
        page = SkyPage()
        page.cfg = copy.deepcopy(config.DEFAULT_CONFIG)
        page.built = set()
        kicked = []
        page.sky_kick = lambda: kicked.append(1)
        page.sky_set_star_limit(5.2)
        assert page.cfg["sky"]["star_mag_limit"] == 5.2
        assert kicked == []  # page not built yet: nothing to move

        page.star_slider = qt.Slider(root, from_=0.0, to=8.0, number_of_steps=80)
        page.built.add("sky")
        page.sky_set_star_limit(4.4)
        assert page.cfg["sky"]["star_mag_limit"] == 4.4
        assert page.star_slider.get() == pytest.approx(4.4, abs=0.11)
        assert kicked == [1]

    def test_star_limit_rejects_nonfinite_and_clamps_slider_range(self, qapp, monkeypatch):
        root = qt.Frame(None)
        page = SkyPage()
        page.cfg = copy.deepcopy(config.DEFAULT_CONFIG)
        page.cfg["sky"]["star_mag_limit"] = 3.2
        page.built = set()
        page.sky_kick = lambda: None
        jobs = {}
        page.after = lambda ms, cb: jobs.setdefault("id", cb)
        page.after_cancel = lambda job: jobs.pop("id", None)
        page._star_save = None
        for raw, expected in ((float("nan"), 3.2), (float("inf"), 3.2), ("bad", 3.2),
                              (-4.0, 0.0), (12.0, 8.0), (7.57, 7.6)):
            page.on_star_limit(raw)
            assert page.cfg["sky"]["star_mag_limit"] == pytest.approx(expected)
        assert 0.0 <= page.cfg["sky"]["star_mag_limit"] <= 8.0
        page.sky_set_star_limit(7.1)
        assert page.cfg["sky"]["star_mag_limit"] == pytest.approx(7.1)
        page.sky_set_star_limit(float("nan"))
        assert page.cfg["sky"]["star_mag_limit"] == pytest.approx(7.1)
        page.sky_set_star_limit(99.0)
        assert page.cfg["sky"]["star_mag_limit"] == pytest.approx(8.0)

    def test_star_limit_config_is_sanitized(self, tmp_path, monkeypatch):
        monkeypatch.setattr(config, "CONFIG_DIR", str(tmp_path))
        monkeypatch.setattr(config, "CONFIG_PATH", str(tmp_path / "config.json"))
        monkeypatch.setattr(config, "LOG_PATH", str(tmp_path / "error.log"))
        for raw, expected in ((float("nan"), 5.6), ("bad", 5.6), (-1.0, 5.6), (99.0, 5.6),
                              (4.2, 4.2), (0, 0.0), (7.6, 7.6), (8.0, 8.0)):
            (tmp_path / "config.json").write_text(
                __import__("json").dumps({"sky": {"star_mag_limit": raw}}), encoding="utf-8")
            got = config.load_config()["sky"]
            assert got["star_mag_limit"] == expected
            assert isinstance(got["constellation_lines"], bool)
            assert isinstance(got["constellation_names"], bool)
