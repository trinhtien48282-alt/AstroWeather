"""Offscreen integration tests for the GUI page logic: Tonight, Forecast, Planner,
Settings, Sky chart and the altitude graph.

These tests build the real page widgets on a headless Qt window and drive their
logic with a deterministic synthetic forecast, so no network or clock access is
required.
"""
import copy
import queue
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

import config
from gui import qt
from gui.altitude_graph import AltitudeGraph, MIN_SPAN, fit_view, zoom_view
from gui.app import AstroApp
from gui import forecast_page, planner_page, settings_page, sky_page
from gui.forecast_page import ForecastPage
from gui.planner_page import PlannerPage
from gui.settings_page import SettingsPage
from gui.sky_page import SkyPage
from gui.theme import CW, HEAT_ROWS
from gui.tonight_page import TonightPage
from planner import planner
from weather import api
from weather.analysis import analyze

T0 = int(datetime(2026, 10, 14, 10, 0, tzinfo=timezone.utc).timestamp())  # 17:00 UTC+7
LAT, LON = 9.1769, 105.1524


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _make_wx(times):
    n = len(times)
    cols = {k: [1.0] * n for k in api.BASE_VARS + api.UPPER_VARS}
    cols.update({
        "temperature_2m": [26.0] * n, "relative_humidity_2m": [70.0] * n,
        "dew_point_2m": [19.0] * n, "surface_pressure": [1010.0] * n,
        "precipitation_probability": [5.0] * n, "precipitation": [0.0] * n,
        "cloud_cover": [15.0] * n, "cloud_cover_low": [10.0] * n,
        "cloud_cover_mid": [10.0] * n, "cloud_cover_high": [20.0] * n,
        "visibility": [24000.0] * n, "wind_speed_10m": [8.0] * n,
        "wind_direction_10m": [90.0] * n, "wind_gusts_10m": [12.0] * n,
        "cape": [20.0] * n, "wind_speed_250hPa": [32.0] * n,
        "wind_speed_300hPa": [28.0] * n, "time": times,
    })
    return {"hourly": cols, "utc_offset_seconds": 7 * 3600, "elevation": 5.0}


@pytest.fixture(scope="module")
def analysis():
    times = [T0 + i * 3600 for i in range(48)]
    aq = {"hourly": {"time": times, "aerosol_optical_depth": [0.1] * 48, "pm2_5": [5.0] * 48}}
    return analyze(_make_wx(times), aq, copy.deepcopy(config.DEFAULT_CONFIG), T0 + 2 * 3600)


class _Harness(TonightPage, ForecastPage, SkyPage, PlannerPage, AltitudeGraph, SettingsPage, qt.AppWindow):
    """Same mixin structure as AstroApp, without the app shell timers/network."""

    def __init__(self, analysis, cfg=None):
        qt.AppWindow.__init__(self)
        self.cfg = copy.deepcopy(config.DEFAULT_CONFIG if cfg is None else cfg)
        self.analysis = analysis
        self.events = queue.Queue()
        self._last_text = {}
        self.f_title = qt.Font(family="Segoe UI", size=22, weight="bold")
        self.f_h2 = qt.Font(family="Segoe UI", size=15, weight="bold")
        self.f_ui = qt.Font(family="Segoe UI", size=13)
        self.f_small = qt.Font(family="Segoe UI", size=11)
        self.f_mono = qt.Font(family="Consolas", size=12)
        self.f_mono_s = qt.Font(family="Consolas", size=11)
        self.f_big = qt.Font(family="Segoe UI", size=24, weight="bold")
        self.built = set()
        self.current = None
        self.dirty = set()
        self.plan = None
        self.plan_busy = False
        self.plan_req = 0
        self.plan_sel = None
        self.plot_set = []
        self.alt_view = None
        self._alt_job = None
        self._alt_drag = None
        self._sky_job = None
        self._sky_job2 = None
        self._sky_grad = None
        self._tonight_grad = None
        self._star_save = None
        self._zoom_anim_job = None
        self.sky_zoom, self.sky_pan = 1.0, [0.0, 0.0]
        self._zoom_target = 1.0
        self._zoom_anchor = None
        self._pan_target = None
        self.calls = []

    def card(self, parent, title=None, pady=4):
        f = qt.Frame(parent, fg_color="#141822", corner_radius=10)
        f.pack(fill="x", padx=4, pady=pady)
        if title:
            qt.Label(f, text=title, font=self.f_h2).pack(anchor="w", padx=14, pady=(8, 3))
        return f

    def set_text(self, box, text):
        if getattr(box, "_aw_text", None) == text:
            return
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", text)
        box.configure(state="disabled")
        box._aw_text = text
        self._last_text[id(box)] = text

    def update_sky_gradient(self, ts=None):
        pair = ("#112233", "#445566")
        self._sky_grad = pair
        self._tonight_grad = pair
        if hasattr(self, "tonight_page"):
            self.tonight_page.setStyleSheet(
                f"QFrame#aw_tonight_page{{background:qlineargradient(x1:0,y1:0,x2:0,y2:1,"
                f"stop:0 {pair[0]},stop:1 {pair[1]});}}"
            )

    def update_calcs(self):
        self.calls.append("calcs")

    def reanalyze(self):
        self.calls.append("reanalyze")

    def flush_dirty(self):
        cur = getattr(self, "current", None)
        if cur in self.dirty:
            self.dirty.discard(cur)
            if cur == "forecast":
                self.draw_heatmap()
            elif cur == "sky":
                self.draw_sky()
            elif cur == "planner":
                self.plan_page_refresh()


class _FakeAfter:
    """Manual timer queue for deterministic scheduling tests."""

    def __init__(self):
        self.next_id = 0
        self.jobs = {}

    def after(self, ms, callback):
        self.next_id += 1
        self.jobs[self.next_id] = (ms, callback)
        return self.next_id

    def after_cancel(self, ident):
        self.jobs.pop(ident, None)

    def run(self, ident):
        ms, callback = self.jobs.pop(ident)
        callback()


class _SyncThread:
    def __init__(self, target, args=(), daemon=None, **kwargs):
        self.target, self.args, self.daemon = target, args, daemon

    def start(self):
        self.target(*self.args)


@pytest.fixture(scope="module")
def plan_result(analysis):
    if not planner.HAVE_NUMPY:
        pytest.skip("NumPy not installed")
    win = analysis["tonight"]["win"]
    t0 = max(win["start"], analysis["hours"][0]["ts"])
    t1 = min(win["end"], analysis["hours"][-1]["ts"] + 3599)
    return planner.run_planner(t0, t1, analysis["hours"], copy.deepcopy(config.DEFAULT_CONFIG),
                               analysis["offset"], 20.0, 600.0, 5.0)


class TestTonightPage:
    def test_build_fill_clear_and_advanced_toggle(self, qapp, analysis):
        h = _Harness(analysis)
        page = qt.Frame()
        h.build_tonight(page)
        assert h._tonight_grad == ("#112233", "#445566")
        assert "qlineargradient" in h.tonight_page.styleSheet()
        h.fill_tonight()
        assert h.lbl_best.cget("text") != "-"
        assert "dark" in h.lbl_dark.cget("text").lower() or "Sunset" in h.lbl_dark.cget("text")
        assert h.stat["cloud"][0].cget("text").endswith("%")
        assert h.stat["trans"][0].cget("text").endswith("/100")
        assert h.stat["seeing"][0].cget("text")
        assert h.stat["wind"][0].cget("text").endswith("km/h")
        assert h.stat["dew"][0].cget("text") in ("high", "moderate", "low", "-")
        assert h.stat["temp"][0].cget("text")
        assert h.stat["moon"][0].cget("text").endswith("%")
        assert h.stat["rain"][0].cget("text").endswith("%")
        assert h.stat["jet"][0].cget("text").endswith("m/s")
        assert isinstance(h.ins_lbl.text(), str) and "table" in h.ins_lbl.text()
        assert "Mercury" in h.box_planets.get()
        assert "Next new Moon:" in h.box_planets.get()
        assert "Object" in h.box_targets.get()
        # Advanced table toggles visibility and text
        assert h.adv_open is False
        h.toggle_adv()
        assert h.adv_open is True and "[hide]" in h.btn_adv.cget("text")
        assert "Time" in h.box_adv.get()
        h.toggle_adv()
        assert h.adv_open is False and "[show]" in h.btn_adv.cget("text")
        h.clear_tonight()
        assert h.lbl_best.cget("text") == "-"
        assert h.stat["cloud"][0].cget("text") == "-"
        assert h.box_targets.get() == ""
        page.close()

    def test_fill_tonight_without_dark_hours_and_best(self, qapp, analysis):
        h = _Harness(analysis)
        page = qt.Frame()
        h.build_tonight(page)
        a = copy.deepcopy(analysis)
        tn = a["tonight"]
        tn["dark"] = []
        tn["best"] = None
        tn["hours"] = []
        tn["cloud"] = tn["trans"] = tn["seeing"] = tn["wind"] = None
        tn["gust"] = tn["spread"] = tn["tmin"] = tn["tmax"] = tn["pp"] = tn["jet"] = tn["rh"] = None
        tn["fwhm"] = None
        tn["dso"] = None
        tn["planet"] = None
        a["targets"] = []
        h.analysis = a
        h.fill_tonight()
        assert h.lbl_best.cget("text") == "none left"
        assert h.stat["cloud"][1].cget("text") == "no dark hrs"
        assert "No forecast hours" in h.box_adv.get()
        assert "Nothing suitable" in h.lbl_targets.cget("text")
        page.close()

    def test_fill_tonight_without_best_but_dark_hours_and_no_events(self, qapp, analysis):
        h = _Harness(analysis)
        page = qt.Frame()
        h.build_tonight(page)
        a = copy.deepcopy(analysis)
        a["tonight"]["best"] = None
        a["tonight"]["win"]["dusk"] = None
        a["tonight"]["win"]["dawn"] = None
        a["moon"]["events"] = []
        a["tonight"]["rh"] = None
        a["tonight"]["spread"] = None
        a["tonight"]["jet"] = None
        h.analysis = a
        h.fill_tonight()
        assert h.lbl_best.cget("text") == "none left"
        assert h.stat["trans"][1].cget("text") == ""
        assert h.stat["dew"][0].cget("text") == "-"
        assert h.stat["jet"][0].cget("text") == "n/a"
        assert "Astronomical dark" in h.lbl_dark.cget("text")
        page.close()

    def test_status_hero_and_night_timeline_follow_forecast(self, qapp, analysis):
        h = _Harness(analysis)
        page = qt.Frame()
        h.build_tonight(page)
        assert h.timeline_canvas.items == [] or h.lbl_status_hero.cget("text") == ""
        h.fill_tonight()
        status = h.lbl_status_hero.cget("text")
        assert "Dark window" in status or "No astronomical darkness" in status
        assert h.timeline_canvas.items
        # Timeline is painted from the forecast hours (bands, curves and labels), not decoration.
        texts = [i["opts"].get("text", "") for i in h.timeline_canvas.items if i["kind"] == "text"]
        assert texts and any(":" in t for t in texts)
        rects = [i for i in h.timeline_canvas.items if i["kind"] == "rect"]
        lines = [i for i in h.timeline_canvas.items if i["kind"] == "line"]
        assert rects and lines
        h.clear_tonight()
        assert h.lbl_status_hero.cget("text") == ""
        page.close()

    def test_draw_gauge_none_and_bounded_score(self, qapp):
        h = _Harness(None)
        c = qt.Canvas(h, width=188, height=162)
        h.draw_gauge(c, None, "Deep-sky score")
        assert any(i["kind"] == "text" and i["opts"].get("text") == "--" for i in c.items)
        h.draw_gauge(c, 82.4, "Deep-sky score")
        assert any(i["kind"] == "text" and i["opts"].get("text") == "82" for i in c.items)
        arcs = [i for i in c.items if i["kind"] == "arc"]
        assert len(arcs) == 2


class TestForecastPage:
    def _build(self, analysis):
        h = _Harness(analysis)
        page = qt.Frame()
        h.build_forecast(page)
        return h, page

    def test_draw_heatmap_and_select_col(self, qapp, analysis):
        h, page = self._build(analysis)
        h.draw_heatmap()
        assert len(h.hm_data.items) > 100
        assert len(h.hm_labels.items) >= len(HEAT_ROWS)
        assert h.hm_data.scroll_width > 0
        assert h.sel_col is None
        assert h.hm_data.xoff >= 0
        h.select_col(3)
        sel = [i for i in h.hm_data.items if "sel" in str(i.get("tag", ""))]
        assert sel
        text = h.box_detail.get()
        assert "Clouds" in text and "Scores" in text
        # click inside and outside the data range
        h.select_col = lambda i: h.calls.append(("select", i))
        h.on_heat_click(SimpleNamespace(x=CW * 2 + 5))
        h.on_heat_click(SimpleNamespace(x=-5))
        h.on_heat_click(SimpleNamespace(x=CW * 9999))
        assert h.calls == [("select", 2)]
        page.close()

    def test_draw_heatmap_without_analysis(self, qapp, analysis):
        h, page = self._build(None)
        h.draw_heatmap()
        assert h.hm_data.items == []
        h.on_heat_click(SimpleNamespace(x=0))
        h.select_col = lambda i: h.calls.append(i)
        h.on_heat_click(SimpleNamespace(x=0))
        assert h.calls == []
        page.close()

    def test_cell_covers_every_row_and_missing_values(self, qapp, analysis):
        h, page = self._build(analysis)
        hour = dict(analysis["hours"][0])
        hour.update(low=None, mid=None, high=None, rh=None, spread=None, wind=0.0, gust=0.0)
        for _label, kind in HEAT_ROWS:
            text, color = h.cell(hour, kind)
            assert isinstance(text, str) and color.startswith("#")
        assert h.cell(hour, "low")[0] == ""
        assert h.cell(hour, "rh")[0] == ""
        assert h.cell(hour, "dew")[0] == ""
        assert h.cell(hour, "unknown") == ("", "#20242e")
        # Fahrenheit conversion branch
        h.cfg["units"]["temp"] = "F"
        text, _ = h.cell(hour, "temp")
        assert text == f"{hour['temp'] * 9 / 5 + 32:.0f}"
        # Moon below horizon has an empty cell
        mm = dict(hour, moon_alt=-5.0)
        assert h.cell(mm, "moon") == ("", "#141826")
        # Daylight hours dash out DSO/planet scores
        day = dict(hour, sun_alt=5.0)
        assert h.cell(day, "dso")[0] == "-"
        assert h.cell(day, "planet")[0] == "-"
        page.close()

    def test_select_col_handles_optional_fields(self, qapp, analysis):
        h, page = self._build(analysis)
        a = copy.deepcopy(analysis)
        hr = a["hours"][0]
        hr.update(low=None, mid=None, high=None, rh=None, spread=None, vis_km=None, aod=None,
                  pm25=None, jet=None, cape=None, wdir=None, dew=None, press=None)
        h.analysis = a
        h.draw_heatmap()
        h.select_col(0)
        text = h.box_detail.get()
        assert "low -" in text and "humidity -" in text
        assert "visibility -" in text and "aerosol depth -" in text and "PM2.5 -" in text
        assert "jet stream n/a" in text and "CAPE -" in text
        assert "from " not in text and "dew point -" in text and "pressure -" in text
        page.close()


    def test_selected_hour_sky_preview_tracks_column(self, qapp, analysis):
        h, page = self._build(analysis)
        h.draw_heatmap()
        assert h.sky_preview.items
        assert h._preview_idx is not None
        first_texts = [i["opts"].get("text", "") for i in h.sky_preview.items if i["kind"] == "text"]
        assert any("Cloud layers" in t for t in first_texts)
        assert any("Total" == t for t in first_texts)
        # Selecting a column repaints the preview for exactly that hour.
        h.select_col(4)
        assert h._preview_idx == 4
        assert h.sel_col == 4
        texts = [i["opts"].get("text", "") for i in h.sky_preview.items if i["kind"] == "text"]
        assert any("Total" == t for t in texts)
        assert len(h.sky_preview.items) > 10
        # Hover highlights without changing the selected preview.
        h.on_heat_motion(SimpleNamespace(x=CW * 3 + 2))
        assert h.hover_col == 3 and h._preview_idx == 4
        assert any(i.get("tag") == "hover" for i in h.hm_data.items)
        h.on_heat_leave(SimpleNamespace())
        assert h.hover_col is None
        # Day separators and header legend exist in the heat-map canvas.
        dc_texts = [i["opts"].get("text", "") for i in h.hm_data.items if i["kind"] == "text"]
        lc_texts = [i["opts"].get("text", "") for i in h.hm_labels.items if i["kind"] == "text"]
        assert any("Score" in t for t in lc_texts)
        assert any("Oct" in t or ":" in t for t in dc_texts)
        # Selecting a column after the analysis is cleared is safe.
        h.analysis = None
        h.draw_heatmap()
        assert any("Select an hour" in i["opts"].get("text", "") for i in h.sky_preview.items if i["kind"] == "text")
        page.close()


class TestSettingsPage:
    def test_build_and_controls(self, qapp, analysis, monkeypatch):
        h = _Harness(analysis)
        page = qt.Frame()
        h.build_settings(page)
        assert h.search_entry.placeholderText() == "Search a city or town"
        assert h.ent_lat.get() == f"{LAT:.4f}"
        saved = []
        monkeypatch.setattr(settings_page, "save_config", lambda cfg: saved.append(copy.deepcopy(cfg)))
        monkeypatch.setattr(settings_page, "apply_perf", lambda cfg: h.calls.append(("perf", cfg["perf"])))
        calls = []
        h.reanalyze = lambda: calls.append("reanalyze")
        h.var_np.set(False)
        h.var_ap.set(False)
        h.on_perf()
        assert h.cfg["perf"] == {"numpy": False, "astropy": False}
        assert calls == ["reanalyze"] and saved
        # Bortle change updates star limit and triggers recalculation
        h.sky_set_star_limit = lambda v: h.calls.append(("star", v))
        h.update_calcs = lambda: calls.append("calcs")
        h.on_bortle("3")
        assert h.cfg["bortle"] == 3
        assert ("star", 6.6) in h.calls
        assert calls[-2:] == ["reanalyze", "calcs"]
        # Font toggle
        h.apply_font_setting = lambda redraw=True: h.calls.append(("font", redraw))
        h.var_sysfont.set(True)
        h.on_font_toggle()
        assert h.cfg["system_font"] is True
        assert ("font", True) in h.calls
        # Units change recomputes insights and redraws forecast when analysis exists
        h.opt_temp.set("F")
        h.opt_wind.set("mph")
        h.current = "forecast"
        h.dirty = {"forecast"}
        h.draw_heatmap = lambda: h.calls.append("heatmap")
        h.fill_tonight = lambda: h.calls.append("tonight")
        h.on_units("F")
        assert h.cfg["units"] == {"temp": "F", "wind": "mph"}
        assert "heatmap" in h.calls and "tonight" in h.calls
        # Units change without analysis only saves
        h.analysis = None
        h.on_units("C")
        assert h.cfg["units"]["temp"] == "F"
        page.close()

    def test_engine_check_worker_success_and_failure(self, qapp, analysis, monkeypatch):
        h = _Harness(analysis)
        page = qt.Frame()
        h.build_settings(page)
        monkeypatch.setattr(settings_page.threading, "Thread", _SyncThread)
        monkeypatch.setattr(settings_page, "engine_check", lambda lat, lon, now, elev: "check ok")
        h.run_engine_check()
        kind, text = h.events.get_nowait()
        assert kind == "engine" and text == "check ok"
        assert not h.btn_engine.isEnabled()
        assert h.lbl_engine.cget("text") == "measuring..."
        def boom(*a):
            raise RuntimeError("kaboom")
        monkeypatch.setattr(settings_page, "engine_check", boom)
        h.run_engine_check()
        kind, text = h.events.get_nowait()
        assert kind == "engine" and "check failed: RuntimeError: kaboom" in text
        page.close()

    def test_search_results_coordinates_and_location(self, qapp, analysis, monkeypatch):
        h = _Harness(analysis)
        page = qt.Frame()
        h.build_settings(page)
        planner_host = qt.Frame()
        forecast_host = qt.Frame()
        h.build_planner(planner_host)
        h.build_forecast(forecast_host)
        h.built = {"planner", "forecast"}
        saved = []
        monkeypatch.setattr(settings_page, "save_config", lambda cfg: saved.append(copy.deepcopy(cfg)))
        monkeypatch.setattr(settings_page.threading, "Thread", _SyncThread)
        monkeypatch.setattr("gui.app.geocode", lambda name: [
            {"name": "Test City", "lat": 1.25, "lon": 2.5}])
        h.geo_req = 0
        h.geo_worker = lambda name, req: AstroApp.geo_worker(h, name, req)
        h.search_entry.insert(0, "Test City")
        h.do_search()
        assert h.geo_status.cget("text") == "searching..."
        req_before = h.geo_req
        h.search_entry.delete(0, "end")
        h.do_search()  # empty text returns early (status unchanged from prior call)
        assert h.geo_req == req_before and h.geo_status.cget("text") == "searching..."
        kind, req, results = h.events.get_nowait()
        assert kind == "geo" and results[0]["name"] == "Test City"
        # show results creates buttons
        h.show_geo_results(results)
        assert h.geo_status.cget("text") == ""
        assert len(h.geo_frame.winfo_children()) == 1
        h.show_geo_results([])
        assert h.geo_status.cget("text") == "no matches"
        # geo worker failure
        def fail_geo(name):
            raise RuntimeError("offline")
        monkeypatch.setattr("gui.app.geocode", fail_geo)
        h.geo_worker("x", 42)
        assert h.events.get_nowait() == ("geo_error", 42, "offline")
        # set_location resets dependent state
        h.clear_tonight = lambda: h.calls.append("clear")
        h.update_location_label = lambda: h.calls.append("label")
        h.refresh = lambda force=False: h.calls.append(("refresh", force))
        h.plan_busy = True
        h.plan_req = 5
        h.analysis = analysis
        h.set_location("New Place", 10.5, 20.25)
        assert h.cfg["location"] == {"name": "New Place", "lat": 10.5, "lon": 20.25}
        assert h.ent_lat.get() == "10.5000" and h.ent_lon.get() == "20.2500"
        assert h.analysis is None and h.plan_busy is False and h.plan_req == 6
        assert h.plan_from is not None and h.plan_to is not None
        assert h.plan_from.get() == "" and h.plan_to.get() == ""
        assert saved
        # coordinates path, valid and invalid
        errors = []
        monkeypatch.setattr(settings_page, "messagebox", SimpleNamespace(showerror=lambda *a: errors.append(a)))
        h.ent_lat.delete(0, "end")
        h.ent_lat.insert(0, "95")
        h.use_coords()
        assert errors and h.cfg["location"]["name"] == "New Place"
        h.ent_lat.delete(0, "end")
        h.ent_lat.insert(0, "12.34567")
        h.ent_lon.delete(0, "end")
        h.ent_lon.insert(0, "-45.6789")
        h.use_coords()
        assert h.cfg["location"]["name"] == "12.346, -45.679"
        page.close()


class TestPlannerPage:
    def test_build_presets_and_refresh(self, qapp, analysis):
        h = _Harness(analysis)
        page = qt.Frame()
        h.build_planner(page)
        assert h.plan_kind.get() == "All targets"
        assert h.plan_minalt.get() == "30"
        assert h.plan is None
        h.plan_page_refresh()
        assert h.plan_from.get() != "" and h.plan_to.get() != ""
        first_from = h.plan_from.get()
        h.plan_from.delete(0, "end")
        h.plan_from.insert(0, "keep")
        h.plan_page_refresh()
        assert h.plan_from.get() == "keep"
        h.plan_preset("tomorrow")
        tomorrow_from = h.plan_from.get()
        assert tomorrow_from != first_from
        for key in ("3nights", "all", "tonight", "other"):
            h.plan_preset(key)
            assert h.plan_from.get() and h.plan_to.get()
        # No analysis: presets are no-ops
        h.analysis = None
        h.plan_from.delete(0, "end")
        h.plan_preset("tonight")
        assert h.plan_from.get() == ""
        page.close()

    def test_run_plan_validation_and_success(self, qapp, analysis, monkeypatch):
        h = _Harness(analysis)
        page = qt.Frame()
        h.build_planner(page)
        errors = []
        monkeypatch.setattr(planner_page, "messagebox", SimpleNamespace(showerror=lambda *a: errors.append(a)))
        saved = []
        monkeypatch.setattr(planner_page, "save_config", lambda cfg: saved.append(copy.deepcopy(cfg)))
        # no analysis
        h.analysis = None
        h.run_plan()
        assert "Waiting" in h.plan_status.cget("text")
        h.analysis = analysis
        # invalid date format
        h.plan_from.delete(0, "end")
        h.plan_from.insert(0, "bad")
        h.run_plan()
        assert errors and not saved
        # valid dates but bad min altitude
        h.plan_preset("tonight")
        h.plan_minalt.delete(0, "end")
        h.plan_minalt.insert(0, "nan")
        h.run_plan()
        assert len(errors) == 2
        h.plan_minalt.delete(0, "end")
        h.plan_minalt.insert(0, "30")
        h.plan_kind.set("Double stars")
        # NumPy missing path
        monkeypatch.setattr(planner_page, "HAVE_NUMPY", False)
        h.run_plan()
        assert len(errors) == 3
        monkeypatch.setattr(planner_page, "HAVE_NUMPY", True)
        # busy path returns silently
        h.plan_busy = True
        h.run_plan()
        assert len(errors) == 3
        h.plan_busy = False
        # valid run via synchronous worker
        monkeypatch.setattr(planner_page.threading, "Thread", _SyncThread)
        h.run_plan()
        assert h.plan_busy is True and not h.btn_plan.isEnabled()
        assert h.plan_status.cget("text") == "computing..."
        assert h.cfg["planner"] == {"min_alt": 30.0, "kind": "Double stars"}
        kind, req, res = h.events.get_nowait()
        assert kind == "plan" and req == h.plan_req and res["rows"]
        assert saved and saved[-1]["planner"]["kind"] == "Double stars"
        page.close()

    def test_planner_worker_success_and_error(self, qapp, analysis, monkeypatch):
        h = _Harness(analysis)
        captured = {}

        def fake_run(*args):
            captured["args"] = args
            return {"ok": True}
        monkeypatch.setattr(planner_page, "run_planner", fake_run)
        h.planner_worker(7, 1, 2, analysis["hours"], h.cfg, 3600, 25.0, "Planets & Moon", 10.0)
        kind, req, res = h.events.get_nowait()
        assert (kind, req, res) == ("plan", 7, {"ok": True})
        assert captured["args"][-2:] == (10.0, planner.PLAN_KINDS["Planets & Moon"])

        def boom(*a):
            raise RuntimeError("nope")
        monkeypatch.setattr(planner_page, "run_planner", boom)
        h.planner_worker(8, 1, 2, analysis["hours"], h.cfg, 0, 30.0, "All targets", 0.0)
        kind, req, text = h.events.get_nowait()
        assert kind == "plan_error" and req == 8 and "RuntimeError: nope" in text

    def test_show_plan_list_selection_and_detail(self, qapp, analysis, plan_result):
        h = _Harness(analysis)
        page = qt.Frame()
        h.build_planner(page)
        h.show_plan(plan_result)
        assert h.plan is plan_result and h.alt_view is None
        assert h.plan_sel == 0 and len(h.plot_set) == min(3, len(plan_result["rows"]))
        assert "ranked" in h.plan_status.cget("text")
        assert len(h.plan_list.winfo_children()) == min(60, len(plan_result["rows"]))
        detail = h.box_plan.get()
        assert plan_result["rows"][0]["id"] in detail and "Score" in detail
        assert "Eyepiece" in detail or plan_result["rows"][0]["view"] is None
        # selecting a new row adds it to plot_set; selecting same row again removes it
        before = list(h.plot_set)
        h.select_plan(1)
        assert h.plan_sel == 1
        assert h.plan["rows"][1]["ti"] in h.plot_set
        h.select_plan(1)
        assert h.plan["rows"][1]["ti"] not in h.plot_set
        # presets
        h.plot_preset("top")
        assert h.plot_set == [r["ti"] for r in plan_result["rows"][:5]]
        h.plot_preset("planets")
        assert all(plan_result["targets"][i]["kind"] == "PL" for i in h.plot_set)
        h.plot_preset("clear")
        assert h.plot_set == []
        # show detail with no selection / out of range
        h.plan_sel = None
        h.show_plan_detail()
        assert "Pick a time range" in h.box_plan.get()
        # empty plan list message
        h.plan = dict(plan_result, rows=[])
        h.plan_sel = 0
        h.refresh_plan_list()
        assert "Nothing reaches" in h.plan_list.winfo_children()[0].cget("text")
        # plot_preset without a plan is safe
        h.plan = None
        h.plot_preset("top")
        page.close()


    def test_score_bars_and_altitude_hover_cloud_context(self, qapp, analysis, plan_result):
        h = _Harness(analysis)
        page = qt.Frame()
        h.build_planner(page)
        h.show_plan(plan_result)
        assert "Score breakdown" in h.box_plan.get()
        assert "#" in h.box_plan.get()
        rows = h.plan_list.winfo_children()
        assert rows and any("#" in str(r.cget("text")) for r in rows)
        # Altitude graph cloud strip and hover cloud/best context read the forecast data.
        h.alt_canvas = qt.Canvas(h, width=600, height=400)
        h.alt_canvas.resize(600, 400)
        h.plot_set = [0]
        h.alt_view = None
        h.draw_alt_graph()
        assert h._cloud_at(h.plan["ts"][0]) is not None
        v0, v1, L, R, W, T, H, B = h.alt_geom
        h.on_alt_motion(SimpleNamespace(x=L + 10, y=T + 10))
        cross_text = " ".join(i["opts"].get("text", "") for i in h.alt_canvas.items
                              if i.get("tag") == "cross" and i["kind"] == "text")
        assert "cloud" in cross_text and "best" in cross_text
        assert any("Moon (dashed)" == i["opts"].get("text") for i in h.alt_canvas.items)
        # Short cloud strip bars are drawn from real cover (colored rects inside the plot bottom).
        strip = [i for i in h.alt_canvas.items if i["kind"] == "rect"
                 and isinstance(i["opts"].get("fill"), str) and i["opts"]["fill"].startswith("#")]
        assert strip
        page.close()


class TestAltitudeGraph:
    def _graph(self, analysis, plan_result):
        h = _Harness(analysis)
        h.alt_canvas = qt.Canvas(h, width=600, height=400)
        h.alt_canvas.resize(600, 400)
        h.plan = copy.deepcopy(plan_result)
        h.plot_set = [0, 1] if len(plan_result["targets"]) > 1 else [0]
        h.alt_view = None
        h.alt_geom = None
        h._alt_job = None
        h._alt_drag = None
        return h

    def test_draw_empty_and_plan(self, qapp, analysis, plan_result):
        h = self._graph(analysis, plan_result)
        h.plan = None
        h.draw_alt_graph()
        assert h.alt_geom is None and h.alt_view is None
        assert any("Run the planner" in i["opts"].get("text", "") for i in h.alt_canvas.items)
        h.plan = copy.deepcopy(plan_result)
        h.draw_alt_graph()
        assert h.alt_geom is not None
        assert h.alt_canvas.items
        kinds = {i["kind"] for i in h.alt_canvas.items}
        assert {"rect", "line", "text"} <= kinds
        assert any(i["kind"] == "text" and i["opts"].get("text") == "Moon (dashed)" for i in h.alt_canvas.items)
        # long plan exercises the multi-hour tick interval and date labels
        long = copy.deepcopy(plan_result)
        full = 5 * 86400.0
        ts = [h.plan["ts"][0] + i * 1800.0 for i in range(int(full / 1800) + 1)]
        import numpy as np
        n = len(ts)
        long["ts"] = np.array(ts)
        long["sun_alt"] = np.full(n, -20.0)
        long["moon_alt"] = np.full(n, -10.0)
        long["alt"] = np.tile(long["alt"][:, 0:1], (1, n))
        long["now"] = ts[0] + 3600
        h.plan = long
        h.alt_view = None
        h.plot_set = [0]
        h.draw_alt_graph()
        assert any(i["kind"] == "text" and i["opts"].get("text", "").count(":") == 0 for i in h.alt_canvas.items)
        # Moon and targets below the horizon are skipped by runs()
        h.plan["moon_alt"] = np.full(n, -50.0)
        h.plan["alt"] = np.full_like(h.plan["alt"], -50.0)
        h.alt_canvas.delete("all")
        h.draw_alt_graph()
        lines = [i for i in h.alt_canvas.items if i["kind"] == "line"]
        assert all(not (i["opts"].get("dash") == (5, 4)) for i in lines)

    def test_hover_zoom_pan_resize_and_fit(self, qapp, analysis, plan_result):
        h = self._graph(analysis, plan_result)
        h.draw_alt_graph()
        v0, v1, L, R, W, T, H, B = h.alt_geom
        # hover inside and outside
        h.on_alt_motion(SimpleNamespace(x=L + 10, y=T + 10))
        crosses = [i for i in h.alt_canvas.items if i.get("tag") == "cross"]
        assert any(i["kind"] == "line" for i in crosses)
        assert any(i["kind"] == "text" and "Moon" in i["opts"].get("text", "") for i in crosses)
        h.on_alt_motion(SimpleNamespace(x=L - 10, y=T + 10))
        assert not any(i.get("tag") == "cross" for i in h.alt_canvas.items)
        # hover with no plan/geometry does nothing
        h.plan = None
        h.on_alt_motion(SimpleNamespace(x=L + 10, y=T + 10))
        h.plan = copy.deepcopy(plan_result)
        # wheel zoom in then out to fit
        h.on_alt_wheel(SimpleNamespace(x=(L + W - R) / 2, y=T, delta=120))
        assert h.alt_view is not None
        zoomed_geom = h.alt_geom
        assert zoomed_geom[1] - zoomed_geom[0] < v1 - v0
        assert h.alt_view[1] - h.alt_view[0] >= MIN_SPAN - 1e-6
        for _ in range(80):
            h.on_alt_wheel(SimpleNamespace(x=L, y=T, delta=-120))
        assert h.alt_view is None
        # press + drag pans, and fit resets
        h.on_alt_wheel(SimpleNamespace(x=L + 100, y=T, delta=120))
        h.draw_alt_graph()
        h.on_alt_press(SimpleNamespace(x=300))
        h.on_alt_drag(SimpleNamespace(x=250))
        assert h.alt_view is not None
        h.on_alt_drag(SimpleNamespace(x=2000))  # clamps to the full range edge
        assert h.alt_view is not None
        h.alt_fit()
        assert h.alt_view is None
        # press without geometry and drag without press are safe
        h.alt_geom = None
        h.on_alt_press(SimpleNamespace(x=300))
        assert h._alt_drag is None
        h.alt_geom = zoomed_geom
        h._alt_drag = None
        h.on_alt_drag(SimpleNamespace(x=200))
        h.alt_geom = None
        h.on_alt_wheel(SimpleNamespace(x=0, y=0, delta=120))
        # resize is throttled to one pending redraw
        fake = _FakeAfter()
        h.after = fake.after
        h.alt_geom = zoomed_geom
        h.plan = copy.deepcopy(plan_result)
        h.on_alt_resize(None)
        assert len(fake.jobs) == 1
        h.on_alt_resize(None)
        assert len(fake.jobs) == 1
        ident = next(iter(fake.jobs))
        fake.jobs[ident][1]()
        assert h._alt_job is None


class TestSkyPage:
    def _page(self, qapp, analysis):
        h = _Harness(analysis)
        fake = _FakeAfter()
        h.after = fake.after
        h.after_cancel = fake.after_cancel
        page = qt.Frame()
        # sky_kick schedule shouldn't leak into the test loop; build does not trigger it
        h.build_sky(page)
        h.after = fake.after
        h.after_cancel = fake.after_cancel
        h.sky_ts = analysis["now"]
        h._sky_job = None
        h._sky_job2 = None
        return h, page, fake

    def test_build_and_draw_day_night_with_overlays(self, qapp, analysis, monkeypatch):
        h, page, fake = self._page(qapp, analysis)
        assert h.sky_slider.get() == pytest.approx(0.0, abs=0.1)
        assert h.star_slider.get() == pytest.approx(5.6, abs=0.1)
        h.cfg["sky"]["constellation_lines"] = True
        h.cfg["sky"]["constellation_names"] = True
        h.draw_sky()
        assert h.sky_hits
        assert h.lbl_skytime.cget("text")
        info = h.lbl_skyinfo.cget("text")
        assert "zoom 1.0x" in info and "stars" in info and "sun" in info
        assert "Object" in h.box_sky.get()
        keys = {hit[3][0] for hit in h.sky_hits}
        assert keys & {"star", "dso", "planet"}
        # scan the next day to find hours when the Sun and Moon are above the horizon
        seen_sun = seen_moon = False
        for k in range(0, 48, 3):
            h.sky_ts = T0 + k * 3600
            h.draw_sky(table=False)
            for _x, _y, _r, key, _payload in h.sky_hits:
                seen_sun = seen_sun or key[0] == "sun"
                seen_moon = seen_moon or key[0] == "moon"
            if seen_sun and seen_moon:
                break
        assert seen_sun and seen_moon
        # zoom to 2x shows star names, then draw with no extra stars
        h.sky_zoom = 2.0
        h.sky_ts = analysis["now"]
        h.draw_sky(table=False)
        h.sky_zoom = 1.0
        h.cfg["sky"]["star_mag_limit"] = 0.0
        h.sky_ts = analysis["now"]
        h.draw_sky(table=False)
        assert "stars" not in h.lbl_skyinfo.cget("text")
        h.cfg["sky"]["star_mag_limit"] = 5.6
        # empty analysis path (offset fallback)
        h.analysis = None
        h.draw_sky()
        h.analysis = analysis
        # geometry uses the canvas size, and falls back to 620x620 when not laid out
        monkeypatch.setattr(h.sky_canvas, "winfo_width", lambda: 400)
        monkeypatch.setattr(h.sky_canvas, "winfo_height", lambda: 300)
        assert h.sky_geometry() == (400, 300, 200.0, 150.0, 124.0)
        monkeypatch.setattr(h.sky_canvas, "winfo_width", lambda: 10)
        monkeypatch.setattr(h.sky_canvas, "winfo_height", lambda: 10)
        assert h.sky_geometry() == (620, 620, 310.0, 310.0, max(60.0, 620 / 2.0 - 26.0))
        page.close()

    def test_selection_picking_and_descriptions(self, qapp, analysis, monkeypatch):
        h, page, fake = self._page(qapp, analysis)
        h.draw_sky()
        assert h.sky_hits
        h.sky_kick = lambda: h.calls.append("kick")
        h.show_object = lambda key, payload: h.calls.append(("show", key))
        x, y, _hr, _key, _p = h.sky_hits[0]
        h.pick_sky(x, y)
        assert h.sky_sel is not None
        h.pick_sky(9999, 9999)
        assert h.sky_sel is None
        # Hit priority: a later entry wins exact ties
        h.sky_hits = [
            (10, 10, 12, ("dso", "M1"), {}),
            (10, 10, 12, ("planet", "Mars"), {}),
            (100, 100, 5, ("star", "Vega"), ("Vega", 18.6, 38.8, 0.0, 45.0, 90.0)),
        ]
        h.sky_sel = None
        h.pick_sky(11, 11)
        assert h.sky_sel == ("planet", "Mars")
        assert ("show", ("planet", "Mars")) in h.calls
        h.pick_sky(100, 100)
        assert h.sky_sel == ("star", "Vega")
        h.pick_sky(200, 200)
        assert h.sky_sel is None
        # describe_sky covers every object kind and optional fields
        dso = {"obj": {"id": "M45", "name": "Pleiades", "kind": "OC", "ra": 0.0, "dec": 0.0, "mag": 1.6,
                       "size": 1.8, "sep": None},
               "alt": 45.0, "az": 180.0, "rating": "Easy", "margin": 4.5, "drop": 0.9, "sep": 35.0,
               "combo": {"label": "20 mm", "mag": 35.0, "tfov": 1.0}}
        lines, titles = h.describe_sky(("dso", "M45"), dso)
        text = "\n".join(lines)
        assert "Pleiades" in text and "Moon:" in text and "Suggested view" in text
        assert "Messier 45" in titles and "M45" in titles
        ds = {"obj": {"id": "Albireo", "name": "", "kind": "DS", "ra": 0.0, "dec": 0.0, "mag": 3.0,
                      "size": 0.5, "sep": 34.7},
              "alt": 40.0, "az": 90.0, "rating": "Moderate", "margin": 2.0, "drop": 0.0, "sep": 65.0,
              "combo": None}
        lines, titles = h.describe_sky(("dso", "Albireo"), ds)
        assert "separation 34.7\"" in "\n".join(lines)
        star_lines, star_titles = h.describe_sky(("star", "Castor"), ("Castor", 7.5, 31.9, 1.6, 50.0, 120.0))
        assert "magnitude 1.60" in "\n".join(star_lines)
        assert star_titles == ["Castor (star)"]
        pl_st = {"east": True, "mag": -1.0, "diam": 30.0, "phase": 0.8, "dist": 1.2, "elong": 25.0}
        lines, titles = h.describe_sky(("planet", "Jupiter"), ("Jupiter", pl_st, 40.0, 150.0))
        assert "east of the Sun" in "\n".join(lines) and titles == ["Jupiter"]
        pl_st2 = dict(pl_st, east=False)
        lines, titles = h.describe_sky(("planet", "Mars"), ("Mars", pl_st2, 10.0, 150.0))
        assert "west of the Sun" in "\n".join(lines) and titles == ["Mars"]
        moon_p = {"name": "Waxing Gibbous", "illum": 0.8, "age": 10.2, "dist_km": 380000.0,
                  "ang_diam": 1880.0, "alt": 55.0, "az": 200.0}
        lines, titles = h.describe_sky(("moon",), moon_p)
        assert "Waxing Gibbous" in "\n".join(lines) and titles == ["Moon"]
        lines, titles = h.describe_sky(("sun",), (12.0, 180.0))
        assert "Sun" in lines[0] and titles == ["Sun"]
        page.close()

    def test_wiki_worker_cache_and_display(self, qapp, analysis, monkeypatch):
        h, page, fake = self._page(qapp, analysis)
        h.sky_lines = ["Target"]
        h.wiki_req = 1
        # Non-string answers are cached even when stale; errors are not cached.
        before = h.box_info.get()
        h.show_wiki(0, ("T",), {"title": "T", "extract": "x", "url": "https://e"})
        assert h.wiki_cache[("T",)] == {"title": "T", "extract": "x", "url": "https://e"}
        assert h.wiki_url == "" and h.box_info.get() == before
        h.show_wiki(1, ("T",), {"title": "T", "extract": "x", "url": "https://e"})
        assert h.wiki_cache[("T",)] == {"title": "T", "extract": "x", "url": "https://e"}
        assert "Wikipedia - T" in h.box_info.get()
        assert h.wiki_url == "https://e" and h.btn_wiki.isEnabled()
        h.show_wiki(1, ("E",), "offline")
        assert ("E",) not in h.wiki_cache
        assert "lookup failed" in h.box_info.get()
        h.show_wiki(1, ("N",), None)
        assert "no matching article" in h.box_info.get()
        h.show_wiki(1, ("U",), {"title": "U", "extract": "y", "url": ""})
        assert not h.btn_wiki.isEnabled()
        # open_wiki opens only when a URL exists
        calls = []
        monkeypatch.setattr(sky_page.webbrowser, "open", lambda url: calls.append(url))
        h.wiki_url = ""
        h.open_wiki()
        h.wiki_url = "https://example"
        h.open_wiki()
        assert calls == ["https://example"]
        # show_object cached path avoids spawning a worker
        h.wiki_cache[("Castor (star)",)] = {"title": "Castor", "extract": "a star", "url": "https://c"}
        h.show_object(("star", "Castor"), ("Castor", 7.5, 31.9, 1.6, 50.0, 120.0))
        assert "Castor" in h.box_info.get() and "a star" in h.box_info.get()
        # show_object uncached path with synchronous worker
        monkeypatch.setattr(sky_page.threading, "Thread", _SyncThread)
        monkeypatch.setattr(sky_page.wiki, "summary", lambda titles: {"title": "Sun", "extract": "hot", "url": "https://s"})
        h.show_object(("sun",), (10.0, 180.0))
        ev = h.events.get_nowait()
        h.show_wiki(*ev[1:])
        assert "hot" in h.box_info.get()
        # worker error branch
        def fail(titles):
            raise RuntimeError("offline")
        monkeypatch.setattr(sky_page.wiki, "summary", fail)
        h.wiki_worker(99, ("X",))
        event = h.events.get_nowait()
        assert event[0] == "wiki" and event[1] == 99 and "RuntimeError: offline" in event[3]
        page.close()

    def test_zoom_pan_slider_layer_and_star_limit_controls(self, qapp, analysis, monkeypatch):
        h, page, fake = self._page(qapp, analysis)
        h.current = "sky"
        h.sky_zoom, h.sky_pan = 1.0, [0.0, 0.0]
        # slider schedules a fast redraw and a delayed table refresh
        h.draw_sky = lambda table=True: h.calls.append(("draw", table))
        h.on_sky_slider(2.0)
        assert h.sky_ts >= analysis["now"] + 7000
        assert len(fake.jobs) == 2
        fast = min(fake.jobs, key=lambda i: fake.jobs[i][0])
        slow = max(fake.jobs, key=lambda i: fake.jobs[i][0])
        assert fake.jobs[fast][0] == 30 and fake.jobs[slow][0] == 300
        fake.run(fast)
        fake.run(slow)
        assert h.calls == [("draw", False), ("draw", True)]
        assert h._sky_job is None and h._sky_job2 is None
        # a second slider event cancels the previous delayed redraw
        h.on_sky_slider(3.0)
        old_slow = max(fake.jobs, key=lambda i: fake.jobs[i][0])
        h.on_sky_slider(4.0)
        assert old_slow not in fake.jobs
        fake.jobs.clear()
        # Now button resets slider/time and redraws immediately
        h.draw_sky = lambda table=True: h.calls.append(("draw", table))
        h.sky_ts = 0
        h.sky_now()
        assert h.sky_ts > analysis["now"] and h.sky_slider.get() == pytest.approx(0.0, abs=0.1)
        # resize only redraws when sky page is current
        h.current = "home"
        h._sky_job = None
        h.on_sky_resize(None)
        assert h._sky_job is None
        h.current = "sky"
        h.on_sky_resize(None)
        assert h._sky_job is not None
        fake.jobs.clear()
        h._sky_job = None
        # zoom clamps to 1..8 and keeps pan clamped
        h.sky_zoom, h.sky_pan = 1.0, [0.0, 0.0]
        h.draw_sky = lambda table=True: None
        w, hh, cx, cy, R = h.sky_geometry()
        h.sky_zoom_at(cx + 100, cy, 2.0)
        assert h.sky_zoom == pytest.approx(2.0)
        expected_pan = [100.0 - 2.0 * 100.0, 0.0]
        assert h.sky_pan[0] == pytest.approx(expected_pan[0])
        h.sky_clamp_pan()
        assert abs(h.sky_pan[0]) <= 2.0 * R + 1e-6
        h.sky_zoom_at(cx, cy, 100.0)
        assert h.sky_zoom == 8.0
        h.sky_zoom_at(cx, cy, 0.001)
        assert h.sky_zoom == 1.0
        h.sky_pan = [999, -999]
        h.sky_clamp_pan()
        assert h.sky_pan == [0.0, 0.0]
        # animated zoom steps toward the target over several animation frames
        h.sky_zoom, h.sky_pan, h._zoom_anim_job = 1.0, [0.0, 0.0], None
        h.sky_zoom_step(1.5)
        assert h._zoom_anim_job is not None and h._zoom_target == pytest.approx(1.5)
        h.draw_sky = lambda table=True: h.calls.append("drawn")
        for _ in range(80):
            if h._zoom_anim_job is None:
                break
            ident = h._zoom_anim_job
            h._zoom_anim_job = None
            h._animate_zoom()
            assert ident
        assert h.sky_zoom == pytest.approx(1.5, abs=0.01)
        # fit animates back toward 1.0/pan 0
        h.sky_fit()
        assert h._zoom_target == 1.0 and h._pan_target == [0.0, 0.0]
        for _ in range(80):
            if h._zoom_anim_job is None:
                break
            h._zoom_anim_job = None
            h._animate_zoom()
        assert h.sky_zoom == pytest.approx(1.0, abs=0.01)
        assert h.sky_pan == [0.0, 0.0]
        # animation aborts if the page is no longer current
        h.sky_zoom_step(2.0)
        h.current = "home"
        h._zoom_anim_job = None
        h._animate_zoom()
        assert h._zoom_target == h.sky_zoom and h._pan_target is None
        h.current = "sky"
        # wheel sets the zoom target and anchor
        h._zoom_anim_job = None
        h.on_sky_wheel(SimpleNamespace(x=100, y=50, delta=120))
        assert h._zoom_target > h.sky_zoom and h._zoom_anchor == (100, 50)
        h._cancel_zoom_anim()
        assert h._zoom_anim_job is None and h._zoom_anchor is None
        # press/drag/release click versus pan
        h.sky_zoom, h.sky_pan = 2.0, [0.0, 0.0]
        h.on_sky_press(SimpleNamespace(x=100, y=100))
        h.on_sky_drag(SimpleNamespace(x=120, y=110))
        assert h.sky_press[4] is True and h.sky_pan == [20.0, 10.0]
        h.on_sky_release(SimpleNamespace(x=120, y=110))
        assert h.sky_press is None
        picked = []
        h.pick_sky = lambda x, y: picked.append((x, y))
        h.on_sky_press(SimpleNamespace(x=10, y=10))
        h.on_sky_release(SimpleNamespace(x=10, y=10))
        assert picked == [(10, 10)]
        h.on_sky_drag(SimpleNamespace(x=50, y=50))  # no press: safe no-op
        # layer toggle saves config
        saved = []
        monkeypatch.setattr(sky_page, "save_config", lambda cfg: saved.append(copy.deepcopy(cfg)))
        h.on_sky_layer("constellation_lines", True)
        assert h.cfg["sky"]["constellation_lines"] is True and saved
        # star limit validation and debounce
        jobs = {}
        h.after = lambda ms, cb: jobs.setdefault("id", cb) or "id"
        h.after_cancel = lambda ident: jobs.pop(ident, None)
        h._star_save = None
        for raw, expected in ((float("nan"), 5.6), ("bad", 5.6), (-5, 0.0), (99, 8.0), (4.26, 4.3)):
            h.on_star_limit(raw)
            assert h.cfg["sky"]["star_mag_limit"] == pytest.approx(expected)
        assert "id" in jobs
        jobs["id"]()
        assert saved[-1]["sky"]["star_mag_limit"] == pytest.approx(4.3)
        h.sky_set_star_limit(float("nan"))
        assert h.cfg["sky"]["star_mag_limit"] == pytest.approx(4.3)
        h.sky_set_star_limit(99)
        assert h.cfg["sky"]["star_mag_limit"] == 8.0
        page.close()


    def test_playback_search_jump_and_cloud_layer(self, qapp, analysis, monkeypatch):
        h, page, fake = self._page(qapp, analysis)
        h.draw_sky()
        # Playback advances simulated time and schedules a tick without breaking the slider jobs.
        h.sky_toggle_play()
        assert h.sky_playing and h.btn_sky_play.cget("text") == "Pause"
        assert h._sky_play_job is not None
        before = h.sky_ts
        h.sky_ts = before
        tick = h._sky_play_job
        fake.jobs.pop(tick)[1]()
        assert h.sky_ts > before
        assert h._sky_play_job is not None
        h.on_sky_speed("4x")
        assert h.sky_play_speed == pytest.approx(4.0)
        h.on_sky_speed("bad")
        assert h.sky_play_speed == pytest.approx(1.0)
        h.sky_pause()
        assert not h.sky_playing and h.btn_sky_play.cget("text") == "Play"
        # Search selects and centres an object visible on the chart.
        hits = h.sky_hits
        dso = next((hit for hit in hits if hit[3][0] == "dso"), None)
        hit = dso or hits[0]
        query = str(hit[3][1]) if dso else h._hit_label(hit[3], hit[4])
        monkeypatch.setattr(h, "show_object", lambda key, payload: h.calls.append(("show", key)))
        h.sky_search.delete(0, "end")
        h.sky_search.insert(0, query)
        assert h.sky_search_jump() is True
        assert h.sky_sel == hit[3]
        assert ("show", hit[3]) in h.calls
        assert h.btn_center.isEnabled()
        # Unknown query reports a message instead of raising.
        h.sky_search.delete(0, "end")
        h.sky_search.insert(0, "zzz-not-an-object")
        assert h.sky_search_jump() is False
        assert "No chart object" in h.lbl_skyinfo.cget("text")
        # Cloud layer switch is persisted and overlays the forecast cloud cover.
        h.cfg["sky"]["clouds"] = True
        h.var_sky_clouds.set(True)
        h.sky_ts = analysis["hours"][0]["ts"]
        h.draw_sky(table=False)
        assert "clouds" in h.lbl_skyinfo.cget("text")
        h.cfg["sky"]["clouds"] = False
        h.sky_ts = analysis["hours"][0]["ts"]
        h.draw_sky(table=False)
        assert "clouds" not in h.lbl_skyinfo.cget("text")
        page.close()


class TestAppEvents:
    def test_app_pump_handles_data_error_geo_plan_wiki_engine_and_stale(self, qapp, analysis, monkeypatch):
        # Build a lightweight AstroApp-like harness using the real AstroApp methods.
        class _AppHarness(qt.AppWindow):
            pass
        for name in ("pump", "show_wiki", "show_geo_results", "show_plan", "apply_analysis",
                     "show_plan_detail", "refresh_plan_list", "draw_alt_graph"):
            setattr(_AppHarness, name, getattr(AstroApp, name))
        h = _AppHarness()
        h.events = queue.Queue()
        h.req_id, h.geo_req, h.plan_req = 2, 3, 4
        h.busy = True
        h.plan_busy = True
        h.analysis = None
        h.calls = []
        h.btn_refresh = SimpleNamespace(configure=lambda **k: h.calls.append(("refresh_btn", k)))
        h.btn_plan = SimpleNamespace(configure=lambda **k: h.calls.append(("plan_btn", k)))
        h.btn_engine = SimpleNamespace(configure=lambda **k: h.calls.append(("engine_btn", k)))
        h.lbl_status = SimpleNamespace(configure=lambda **k: h.calls.append(("status", k)), cget=lambda k: "ok")
        h.lbl_engine = SimpleNamespace(configure=lambda **k: h.calls.append(("engine", k)))
        h.geo_status = SimpleNamespace(configure=lambda **k: h.calls.append(("geo_status", k)))
        h.plan_status = SimpleNamespace(configure=lambda **k: h.calls.append(("plan_status", k)))
        h.apply_analysis = lambda a, s: h.calls.append(("apply", a, s))
        h.show_geo_results = lambda r: h.calls.append(("geo", r))
        h.show_wiki = lambda *a: h.calls.append(("wiki", a))
        h.show_plan = lambda r: h.calls.append(("plan", r))
        h.after = lambda ms, cb: None
        h.events.put(("data", "stale", "x", 1))       # stale request id ignored
        h.events.put(("data", {"a": 1}, "updated", 2))
        h.events.put(("error", "offline", 2))
        h.events.put(("geo", 2, []))                   # stale geo ignored
        h.events.put(("geo", 3, [{"name": "X", "lat": 0, "lon": 0}]))
        h.events.put(("geo_error", 2, "old"))
        h.events.put(("geo_error", 3, "x" * 100))
        h.events.put(("plan", 3, {"rows": []}))        # stale plan ignored
        h.events.put(("plan", 4, {"rows": [1]}))
        h.events.put(("plan_error", 4, "bad" * 100))
        h.events.put(("wiki", 1, ("T",), {"title": "t"}))
        h.events.put(("engine", "done"))
        h.pump()
        assert ("apply", {"a": 1}, "updated") in h.calls
        assert ("geo", [{"name": "X", "lat": 0, "lon": 0}]) in h.calls
        assert any(c[0] == "geo_status" and len(c[1]["text"]) <= 100 for c in h.calls)
        assert ("plan", {"rows": [1]}) in h.calls
        assert ("wiki", (1, ("T",), {"title": "t"})) in h.calls
        assert ("engine", {"text": "done"}) in h.calls
        assert any(c[0] == "plan_btn" and c[1].get("state") == "normal" for c in h.calls)
        # error status truncation and stale-retention note
        h.busy = True
        h.analysis = {"x": 1}
        h.events.put(("error", "offline" * 30, 2))
        h.pump()
        status_calls = [c for c in h.calls if c[0] == "status"]
        assert any("showing last data" in c[1]["text"] for c in status_calls)
        # exception inside pump is swallowed/logged and pump schedules itself again
        h.events = SimpleNamespace(get_nowait=lambda: (_ for _ in ()).throw(RuntimeError("bad")))
        scheduled = []
        h.after = lambda ms, cb: scheduled.append((ms, cb))
        monkeypatch.setattr("gui.app.log_error", lambda *a: h.calls.append("logged"))
        h.pump()
        assert "logged" in h.calls and scheduled == [(150, h.pump)]

    def test_app_reanalyze_tick_and_apply_font_setting(self, qapp, analysis, monkeypatch):
        class _AppHarness(qt.AppWindow):
            pass
        for name in ("reanalyze", "tick", "apply_font_setting", "update_sky_gradient", "flush_dirty"):
            setattr(_AppHarness, name, getattr(AstroApp, name))
        h = _AppHarness()
        h.cfg = copy.deepcopy(config.DEFAULT_CONFIG)
        h.analysis = analysis
        h.calls = []
        h.lbl_status = SimpleNamespace(cget=lambda k: "cached status")
        h.apply_analysis = lambda a, s: h.calls.append(("apply", a, s))
        h.refresh = lambda: h.calls.append("refresh")
        h.after = lambda ms, cb: None
        # reanalyze only runs when analysis is present
        h.reanalyze()
        assert h.calls and h.calls[-1][0] == "apply"
        assert h.calls[-1][2] == "cached status"
        h.analysis = None
        h.reanalyze()
        assert len(h.calls) == 1
        # tick triggers refresh when stale, and updates the gradient
        h.analysis = {"fetched": 0}
        h.last_try = 0
        h.tick()
        assert "refresh" in h.calls
        # no refresh when a recent attempt exists
        h.calls.clear()
        h.last_try = 1e18
        h.tick()
        assert "refresh" not in h.calls
        # apply_font_setting: redraw=False only updates family attributes
        h.f_title = qt.Font(family="Segoe UI", size=20)
        h.f_h2 = qt.Font(family="Segoe UI", size=15)
        h.f_ui = qt.Font(family="Segoe UI", size=13)
        h.f_small = qt.Font(family="Segoe UI", size=11)
        h.f_big = qt.Font(family="Segoe UI", size=24)
        h.f_mono = qt.Font(family="Consolas", size=12)
        h.f_mono_s = qt.Font(family="Consolas", size=11)
        h.dirty = set()
        h.built = set()
        h.cfg["system_font"] = True
        monkeypatch.setattr("gui.app.qt.set_system_font", lambda flag: ("System UI", "System Mono"))
        monkeypatch.setattr("gui.app.qt.font_families", lambda flag=True: ("System UI", "System Mono"))
        h.apply_font_setting(redraw=False)
        assert h.f_ui.family() == "System UI" and h.f_mono.family() == "System Mono"
        assert h.dirty == set()
        h.apply_font_setting(redraw=True)
        assert h.dirty == {"forecast", "sky", "planner"}
        qt.set_system_font(False)
