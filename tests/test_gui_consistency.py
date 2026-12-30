"""Regression tests for the GUI consistency audit (offscreen Qt).

Pins the shared widget/theme contract (button variants, tooltips, text-panel
styling, canvas sizing and global QSS states) plus the page-level layout,
wrapping for long text and the Settings search-button lifecycle across the
six AstroWeather pages.
"""
import copy
import os
import queue
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, QSize
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QApplication

import config
from gui import qt, settings_page
from gui.altitude_graph import AltitudeGraph
from gui.app import AstroApp
from gui.calculators_page import CalculatorsPage
from gui.forecast_page import ForecastPage
from gui.planner_page import PlannerPage
from gui.settings_page import SettingsPage
from gui.sky_page import SkyPage
from gui.theme import (
    ACCENT,
    ACCENT_HOVER,
    ACCENT_PRESSED,
    BORDER,
    BORDER_SOFT,
    CARD,
    CARD_RADIUS,
    DEEP,
    DISABLED_BG,
    DISABLED_FG,
    FOCUS,
    GHOST_HOVER,
    GHOST_PRESSED,
    HDR,
    HEAT_ROWS,
    INFO,
    LBLW,
    MUTED,
    NAV_ACTIVE,
    PANEL_PADDING,
    PANEL_RADIUS,
    RH,
    SECONDARY_BG,
    SECONDARY_HOVER,
    SECONDARY_PRESSED,
    SUB_CARD,
    SUB_CARD_RADIUS,
    TEXT,
    TEXT_BRIGHT,
    TEXT_STRONG,
)
from gui.tonight_page import TonightPage


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def root(qapp):
    widget = qt.Frame()
    yield widget
    widget.close()
    qapp.processEvents()


class _Harness(TonightPage, ForecastPage, SkyPage, PlannerPage, AltitudeGraph, CalculatorsPage, SettingsPage, qt.AppWindow):
    """Same mixin structure as AstroApp, without timers/network."""

    def __init__(self):
        qt.AppWindow.__init__(self)
        self.cfg = copy.deepcopy(config.DEFAULT_CONFIG)
        self.analysis = None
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
        self.geo_req = 0
        self.out, self.ent, self.opt = {}, {}, {}
        self.calls = []

    def card(self, parent, title=None, pady=4):
        frame = qt.Frame(parent, fg_color=CARD, corner_radius=CARD_RADIUS)
        frame.pack(fill="x", padx=4, pady=pady)
        if title:
            qt.Label(frame, text=title, font=self.f_h2).pack(anchor="w", padx=14, pady=(8, 3))
        return frame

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


class _PumpHarness(qt.AppWindow):
    pump = AstroApp.pump


class _SyncThread:
    def __init__(self, target, args=(), daemon=None, **kwargs):
        self.target, self.args, self.daemon = target, args, daemon

    def start(self):
        self.target(*self.args)


@pytest.fixture
def harness(qapp):
    h = _Harness()
    yield h
    h.close()
    qapp.processEvents()


def _events(times=2):
    for _ in range(times):
        QApplication.processEvents()


@contextmanager
def _built(h, builder, width=930, height=674):
    page = qt.Frame()
    builder(page)
    page.resize(width, height)
    page.show()
    _events()
    if page.layout() is not None:
        page.layout().activate()
    _events()
    try:
        yield page
    finally:
        page.close()
        page.deleteLater()
        _events()


def _button(page, text):
    for btn in page.findChildren(qt.Button):
        if btn.text() == text:
            return btn
    raise AssertionError(f"button {text!r} not found")


def _assert_within_page(widget, page):
    pos = widget.mapTo(page, QPoint(0, 0))
    assert pos.x() >= -1, f"{widget} starts left of page: {pos.x()}"
    assert pos.y() >= -1, f"{widget} starts above page: {pos.y()}"
    assert pos.x() + widget.width() <= page.width() + 1, (
        f"{widget} overflows page right edge: {pos.x() + widget.width()} > {page.width()}")
    assert pos.y() + widget.height() <= page.height() + 1, (
        f"{widget} overflows page bottom: {pos.y() + widget.height()} > {page.height()}")


def _assert_horizontally_inside(widget, page):
    pos = widget.mapTo(page, QPoint(0, 0))
    assert pos.x() >= -1, f"{widget} starts left of page: {pos.x()}"
    assert pos.x() + widget.width() <= page.width() + 1, (
        f"{widget} overflows page right edge: {pos.x() + widget.width()} > {page.width()}")


class TestWidgetConsistency:
    def test_button_variants_expose_consistent_state_styles(self, root):
        primary = qt.Button(root, text="Primary", variant="primary", height=30)
        secondary = qt.Button(root, text="Secondary", variant="secondary")
        ghost = qt.Button(root, text="Ghost", variant="ghost")
        custom = qt.Button(root, text="Custom", fg_color="#123456", hover_color="#654321", text_color="#abcdef")

        assert (primary.minimumHeight(), primary.maximumHeight()) == (30, 30)
        assert f"QPushButton{{background:{ACCENT};color:#ffffff;" in primary.styleSheet()
        assert f"QPushButton:hover{{background:{ACCENT_HOVER};}}" in primary.styleSheet()
        assert f"QPushButton:pressed{{background:{ACCENT_PRESSED};}}" in primary.styleSheet()
        assert f"QPushButton:focus{{border:1px solid {FOCUS};}}" in primary.styleSheet()
        assert f"QPushButton:disabled{{background:{DISABLED_BG};color:{DISABLED_FG};" in primary.styleSheet()

        assert f"QPushButton{{background:{SECONDARY_BG};color:{TEXT_BRIGHT};" in secondary.styleSheet()
        assert f"QPushButton:hover{{background:{SECONDARY_HOVER};}}" in secondary.styleSheet()
        assert f"QPushButton:pressed{{background:{SECONDARY_PRESSED};}}" in secondary.styleSheet()

        assert f"QPushButton{{background:transparent;color:{TEXT};" in ghost.styleSheet()
        assert f"QPushButton:hover{{background:{GHOST_HOVER};}}" in ghost.styleSheet()
        assert f"QPushButton:pressed{{background:{GHOST_PRESSED};}}" in ghost.styleSheet()

        assert "QPushButton{background:#123456;color:#abcdef;" in custom.styleSheet()
        assert "QPushButton:hover{background:#654321;}" in custom.styleSheet()
        assert "QPushButton:pressed{background:#654321;}" in custom.styleSheet()
        custom.configure(text="Updated", text_color="#010203", hover_color="#0a0b0c", state="disabled")
        assert custom.cget("text") == "Updated"
        assert "QPushButton{background:#123456;color:#010203;" in custom.styleSheet()
        assert "QPushButton:hover{background:#0a0b0c;}" in custom.styleSheet()
        assert not custom.isEnabled()
        assert custom.toolTip() == ""

    def test_tooltips_supported_by_consistent_widgets(self, root):
        label = qt.Label(root, text="x", tooltip="label tip")
        button = qt.Button(root, text="x", tooltip="button tip")
        entry = qt.Entry(root, tooltip="entry tip")
        textbox = qt.TextBox(root, tooltip="text tip")
        combo = qt.ComboBox(root, values=["a"], tooltip="combo tip")
        switch = qt.Switch(root, text="s", tooltip="switch tip")
        slider = qt.Slider(root, tooltip="slider tip")
        rich = qt.RichTextBox(root, tooltip="rich tip")
        canvas = qt.Canvas(root, tooltip="canvas tip")
        assert [w.toolTip() for w in (label, button, entry, textbox, combo, switch, slider, rich, canvas)] == [
            "label tip", "button tip", "entry tip", "text tip", "combo tip", "switch tip",
            "slider tip", "rich tip", "canvas tip"]
        label.configure(tooltip="label changed")
        button.configure(tooltip="button changed")
        textbox.configure(tooltip="text changed")
        switch.configure(tooltip="switch changed")
        assert label.toolTip() == "label changed"
        assert button.toolTip() == "button changed"
        assert textbox.toolTip() == "text changed"
        assert switch.toolTip() == "switch changed"

    def test_text_panels_share_border_radius_padding_and_height(self, root):
        box = qt.TextBox(root, height=78, fg_color=DEEP)
        rich = qt.RichTextBox(root, fg_color=DEEP)
        assert box.sizeHint() == QSize(box.sizeHint().width(), 78)
        assert box.minimumHeight() == 78
        assert box.sizeHint().height() == 78
        for widget in (box, rich):
            style = widget.styleSheet()
            assert f"background:{DEEP};" in style
            assert f"color:{TEXT};" in style
            assert f"border:1px solid {BORDER_SOFT};" in style
            assert f"border-radius:{PANEL_RADIUS}px;" in style
            assert f"padding:{PANEL_PADDING}px;" in style
        assert "QPlainTextEdit#" in box.styleSheet()
        assert "QTextBrowser#" in rich.styleSheet()

    def test_canvas_hint_does_not_floor_minimum_size(self, root):
        canvas = qt.Canvas(root, width=200, height=100)
        assert canvas.sizeHint() == QSize(200, 100)
        assert canvas.minimumSize() == QSize(0, 0)
        canvas.resize(120, 80)
        assert (canvas.width(), canvas.height()) == (120, 80)

    def test_global_qss_covers_states_and_check_icon(self, qapp):
        window = qt.AppWindow()
        try:
            qss = window._app.styleSheet()
        finally:
            window.close()
            qapp.processEvents()
        for needle in (
            f"QToolTip{{background:{CARD};color:{TEXT_BRIGHT};border:1px solid {BORDER};",
            f"QLabel:disabled,QCheckBox:disabled{{color:{DISABLED_FG};}}",
            f"QLineEdit:focus,QComboBox:focus,QPlainTextEdit:focus,QTextBrowser:focus{{border:1px solid {FOCUS};}}",
            f"QLineEdit:disabled,QComboBox:disabled{{background:#151a24;color:{DISABLED_FG};",
            (f"QCheckBox::indicator:checked{{background:{ACCENT};border-color:{ACCENT_HOVER};"
             f"image:url(\"{qt._CHECK_ICON}\");}}"),
            f"QTabBar::tab:selected{{background:#1d2c46;color:{TEXT_STRONG};border-color:{BORDER};}}",
            f"QSlider::handle:horizontal:hover{{background:#ffffff;border-color:{FOCUS};}}",
            (f"QPlainTextEdit,QTextBrowser{{background:#10182a;color:{TEXT};border:1px solid {BORDER_SOFT};"
             f"border-radius:{PANEL_RADIUS}px;padding:{PANEL_PADDING}px;"),
        ):
            assert needle in qss
        assert qt._CHECK_ICON.endswith("assets/check.svg")
        assert os.path.isfile(qt._CHECK_ICON)


class TestForecastPageConsistency:
    def test_heatmap_and_detail_fit_minimum_page(self, harness):
        h = harness
        with _built(h, h.build_forecast) as page:
            total_h = HDR + len(HEAT_ROWS) * RH
            assert (h.hm_labels.width(), h.hm_labels.height()) == (LBLW, total_h)
            assert (h.hm_labels.minimumWidth(), h.hm_labels.maximumWidth()) == (LBLW, LBLW)
            assert (h.hm_labels.minimumHeight(), h.hm_labels.maximumHeight()) == (total_h, total_h)
            assert h.hm_data.minimumHeight() == total_h
            assert h.hm_data.height() >= total_h
            assert h.hm_data.minimumWidth() == 0
            assert h.box_detail.sizeHint().height() == 155
            assert 140 <= h.box_detail.height() <= 175
            assert abs(h.box_detail.x() - 18) <= 1
            assert h.box_detail.x() + h.box_detail.width() <= page.width() - 17
            assert page.minimumSizeHint().width() <= 930
            wrap = h.hm_labels.parentWidget()
            assert CARD in wrap.styleSheet()
            assert f"border-radius:{CARD_RADIUS}px" in wrap.styleSheet()
            assert h.box_detail.toolTip() == ""
            _assert_within_page(h.hm_data, page)
            _assert_within_page(h.hm_labels, page)
            _assert_within_page(h.box_detail, page)


class TestSettingsPageConsistency:
    def test_gear_boxes_keep_requested_height_and_controls_wrap(self, harness):
        h = harness
        with _built(h, h.build_settings) as page:
            assert h.box_eps.sizeHint().height() == 78
            assert h.box_eps.minimumHeight() == 78
            assert 70 <= h.box_eps.height() <= 110
            assert 70 <= h.box_bl.height() <= 110
            assert h.box_eps.toolTip() and h.box_bl.toolTip()
            for widget in (h.box_eps, h.box_bl):
                assert DEEP in widget.styleSheet()
                assert f"border-radius:{PANEL_RADIUS}px" in widget.styleSheet()

            row = h.search_entry.parentWidget()
            assert h.geo_status.parentWidget() is row.parentWidget()
            assert h.geo_status.wordWrap()
            assert h.geo_status.maximumWidth() == 1000
            assert h.geo_status.x() == 14
            assert h.geo_status.x() + h.geo_status.width() <= h.geo_status.parentWidget().width()
            assert h.geo_status.styleSheet().find(MUTED) >= 0
            assert h.search_entry.toolTip() and h.btn_search.toolTip()

            search = h.btn_search
            assert (search.minimumHeight(), search.maximumHeight()) == (30, 30)
            assert ACCENT in search.styleSheet()
            assert h.ent_lat.toolTip() and h.ent_lon.toolTip()
            use_coords = _button(page, "Use coordinates")
            assert SECONDARY_BG in h.btn_engine.styleSheet()
            assert SECONDARY_BG in use_coords.styleSheet()
            assert use_coords.toolTip() and h.btn_engine.toolTip()
            assert (h.btn_engine.minimumHeight(), h.btn_engine.maximumHeight()) == (30, 30)
            assert h.lbl_engine.wordWrap() and h.lbl_engine.maximumWidth() == 1000
            assert INFO in h.lbl_engine.styleSheet()
            for key in ("name", "mount", "aperture", "focal_length", "obstruction_mm"):
                assert h.gear[key].toolTip()

            save = _button(page, "Save gear")
            assert (save.minimumHeight(), save.maximumHeight()) == (30, 30)
            assert ACCENT in save.styleSheet() and save.toolTip()
            assert h.opt_bortle.toolTip() and h.opt_temp.toolTip() and h.opt_wind.toolTip()
            switches = page.findChildren(qt.Switch)
            assert switches and all(sw.toolTip() for sw in switches)
            rich = page.findChildren(qt.RichTextBox)
            assert rich and all(r.toolTip() for r in rich)
            assert DEEP in rich[0].styleSheet()
            assert f"border-radius:{PANEL_RADIUS}px" in rich[0].styleSheet()
            _assert_within_page(h.box_eps, page)
            _assert_within_page(h.box_bl, page)

    def test_search_button_state_and_status_lifecycle(self, qapp, harness, monkeypatch):
        h = harness
        monkeypatch.setattr(settings_page.threading, "Thread", _SyncThread)
        with _built(h, h.build_settings) as page:
            h.geo_worker = lambda name, req: h.events.put(("geo", req, []))
            h.search_entry.insert(0, "Atlantis")
            h.do_search()
            assert h.geo_status.cget("text") == "searching..."
            assert not h.btn_search.isEnabled()
            assert h.geo_req == 1
            assert h.events.get_nowait() == ("geo", 1, [])

            h.show_geo_results([])
            assert h.btn_search.isEnabled()
            assert h.geo_status.cget("text") == "no matches"

            h.show_geo_results([{"name": "Test City", "lat": 1.25, "lon": 2.5}])
            assert h.geo_status.cget("text") == ""
            assert h.btn_search.isEnabled()
            children = h.geo_frame.winfo_children()
            assert len(children) == 1
            result = children[0]
            assert "Test City" in result.cget("text")
            assert result.toolTip()
            assert SECONDARY_BG in result.styleSheet()
            assert (result.minimumHeight(), result.maximumHeight()) == (30, 30)

            req_before = h.geo_req
            h.search_entry.delete(0, "end")
            h.geo_status.configure(text="keep status")
            h.do_search()
            assert h.geo_req == req_before
            assert h.geo_status.cget("text") == "keep status"
            assert h.btn_search.isEnabled()
            assert page.minimumSizeHint().width() <= 930

    def test_pump_re_enables_search_on_error(self, qapp):
        h = _PumpHarness()
        try:
            h.events = queue.Queue()
            h.req_id, h.geo_req, h.plan_req = 2, 3, 4
            h.busy, h.plan_busy = True, True
            h.analysis = None
            h.calls = []
            h.after = lambda ms, cb: h.calls.append(("after", ms))
            h.btn_search = SimpleNamespace(configure=lambda **k: h.calls.append(("search_btn", k)))
            h.geo_status = SimpleNamespace(configure=lambda **k: h.calls.append(("geo_status", k)))
            h.events.put(("geo_error", 2, "stale"))
            h.pump()
            assert not any(call[0] == "search_btn" for call in h.calls)
            assert not any(call[0] == "geo_status" for call in h.calls)
            h.events.put(("geo_error", 3, "x" * 100))
            h.pump()
            assert ("search_btn", {"state": "normal"}) in h.calls
            assert ("geo_status", {"text": "search failed: " + "x" * 80}) in h.calls
            assert ("after", 150) in h.calls
            # Existing lightweight pump harnesses without btn_search must keep working.
            del h.btn_search
            h.geo_req = 4
            h.events.put(("geo_error", 4, "offline"))
            h.pump()
            assert ("geo_status", {"text": "search failed: offline"}) in h.calls
        finally:
            h.close()
            qapp.processEvents()


class TestPlannerPageConsistency:
    def test_controls_status_graph_and_cards_fit_minimum_page(self, harness):
        h = harness
        with _built(h, h.build_planner) as page:
            assert page.minimumSizeHint().width() <= 930
            alt = h.alt_canvas
            assert alt.minimumSize() == QSize(0, 0)
            assert alt.width() > 250 and alt.height() > 150
            _assert_within_page(alt, page)

            right = alt.parentWidget()
            left = h.plan_list.parentWidget()
            right_pos = right.mapTo(page, QPoint(0, 0))
            left_pos = left.mapTo(page, QPoint(0, 0))
            assert abs(left_pos.x() - 18) <= 1
            assert abs(right_pos.x() + right.width() - (page.width() - 18)) <= 1
            assert CARD in left.styleSheet()
            assert f"border-radius:{CARD_RADIUS}px" in left.styleSheet()
            ctrl = h.plan_status.parentWidget()
            assert CARD in ctrl.styleSheet()
            assert f"border-radius:{CARD_RADIUS}px" in ctrl.styleSheet()

            hint = next(lbl for lbl in right.findChildren(qt.Label) if "click a target" in lbl.text())
            assert hint.wordWrap() and hint.maximumWidth() == 1000
            assert hint.height() >= 2 * QFontMetrics(hint.font()).height() - 2
            assert hint.x() + hint.width() <= right.width() + 1
            assert INFO in hint.styleSheet()
            alt_label = next(lbl for lbl in right.findChildren(qt.Label) if lbl.text() == "Altitude graph:")
            assert TEXT_BRIGHT in alt_label.styleSheet()

            long_text = " | ".join(f"detail {i:02d}" for i in range(40))
            h.plan_status.configure(text=long_text)
            _events(3)
            assert h.plan_status.wordWrap()
            assert h.plan_status.cget("text") == long_text
            assert h.plan_status.x() >= 10
            assert h.plan_status.x() + h.plan_status.width() <= ctrl.width() + 1
            assert h.plan_status.height() >= 2 * QFontMetrics(h.plan_status.font()).height() - 2
            assert MUTED in h.plan_status.styleSheet()

            assert (h.btn_plan.minimumHeight(), h.btn_plan.maximumHeight()) == (30, 30)
            assert ACCENT in h.btn_plan.styleSheet() and h.btn_plan.toolTip()
            for text in ("Tonight", "Tomorrow night", "Next 3 nights", "Whole forecast"):
                btn = _button(page, text)
                assert (btn.minimumHeight(), btn.maximumHeight()) == (30, 30)
                assert SECONDARY_BG in btn.styleSheet() and btn.toolTip()
            for text in ("Top 5", "Planets", "Clear", "Fit"):
                btn = _button(page, text)
                assert (btn.minimumHeight(), btn.maximumHeight()) == (28, 28)
                assert SECONDARY_BG in btn.styleSheet() and btn.toolTip()
            for widget in (h.plan_from, h.plan_to, h.plan_minalt, h.plan_kind, h.box_plan, h.alt_canvas):
                assert widget.toolTip()

    def test_list_rows_use_ghost_selection_style_and_empty_message_wraps(self, qapp, harness):
        h = harness
        with _built(h, h.build_planner):
            h.plan = {"offset": 0, "rows": [
                {"ti": 7, "id": "M31", "name": "Andromeda Galaxy", "score": 85.0, "peak_alt": 61.0,
                 "best_ts": 1760000000, "kind": "GA"},
            ]}
            h.plan_sel, h.plot_set = 0, [7]
            h.refresh_plan_list()
            _events()
            rows = h.plan_list.winfo_children()
            assert len(rows) == 1
            selected = rows[0]
            assert NAV_ACTIVE in selected.styleSheet()
            assert GHOST_HOVER in selected.styleSheet()
            assert "Andromeda Galaxy" in selected.toolTip()
            assert (selected.minimumHeight(), selected.maximumHeight()) == (26, 26)

            h.plan_sel = None
            h.refresh_plan_list()
            _events()
            unselected = h.plan_list.winfo_children()[0]
            assert "background:transparent" in unselected.styleSheet()

            h.plan = {"offset": 0, "rows": []}
            h.refresh_plan_list()
            _events()
            empty = h.plan_list.winfo_children()[0]
            assert "Nothing reaches" in empty.cget("text")
            assert empty.wordWrap()
            assert empty.maximumWidth() == 320
            assert MUTED in empty.styleSheet()
            assert empty.width() <= 320


class TestSkyPageConsistency:
    def test_controls_layered_panels_and_geometry_fit_minimum_page(self, harness):
        h = harness
        with _built(h, h.build_sky) as page:
            assert page.minimumSizeHint().width() <= 930
            canvas = h.sky_canvas
            assert canvas.sizeHint() == QSize(380, 380)
            assert canvas.minimumSize() == QSize(0, 0)
            assert canvas.width() >= 400 and canvas.height() >= 300
            cpos = canvas.mapTo(page, QPoint(0, 0))
            assert 16 <= cpos.x() <= 20
            _assert_within_page(canvas, page)

            right = h.box_info.parentWidget()
            assert right.width() >= 340
            rpos = h.box_info.mapTo(page, QPoint(0, 0))
            assert rpos.x() >= 0
            assert rpos.x() + h.box_info.width() <= page.width() - 15
            assert 240 <= h.box_info.height() <= 270
            _assert_within_page(h.box_info, page)
            assert h.box_info.toolTip() and h.box_leg.toolTip()
            for panel in (h.box_info, h.box_leg):
                assert DEEP in panel.styleSheet()
                assert f"border-radius:{PANEL_RADIUS}px" in panel.styleSheet()

            for text, color in (("Now", ACCENT), ("-", SECONDARY_BG), ("+", SECONDARY_BG), ("Fit", SECONDARY_BG)):
                btn = _button(page, text)
                assert (btn.minimumHeight(), btn.maximumHeight()) == (30, 30)
                assert color in btn.styleSheet() and btn.toolTip()
            assert h.btn_wiki.toolTip()
            assert (h.btn_wiki.minimumHeight(), h.btn_wiki.maximumHeight()) == (30, 30)
            assert SECONDARY_BG in h.btn_wiki.styleSheet()

            assert h.sky_slider.toolTip() and h.star_slider.toolTip()
            switch_tips = {sw.text(): sw.toolTip() for sw in page.findChildren(qt.Switch)}
            assert {"Lines", "Names"} <= set(switch_tips)
            assert all(switch_tips[key] for key in ("Lines", "Names"))
            assert TEXT_BRIGHT in h.lbl_skyinfo.styleSheet()
            stars = next(lbl for lbl in page.findChildren(qt.Label) if lbl.text() == "Stars")
            assert TEXT_BRIGHT in stars.styleSheet()
            assert canvas.toolTip()


class TestTonightPageConsistency:
    def test_wrapped_text_subcards_and_gauge_geometry_fit_minimum_page(self, qapp, harness):
        h = harness
        # Offscreen Qt lacks Segoe UI and uses wider fallback glyphs; 950 leaves the same
        # ~10 px horizontal slack the real font has at the 930 px page width.
        with _built(h, h.build_tonight, width=950) as page:
            body = page.findChild(qt.ScrollableFrame)
            assert body is not None
            assert body.horizontalScrollBar().maximum() == 0
            assert (h.g_dso.width(), h.g_dso.height()) == (188, 162)
            assert (h.g_pl.width(), h.g_pl.height()) == (188, 162)
            assert h.g_dso.sizeHint() == QSize(188, 162)

            cards = {v[0].parentWidget().parentWidget() for v in h.stat.values()}
            assert len(cards) == 9
            for card in cards:
                assert SUB_CARD in card.styleSheet()
                assert f"border-radius:{SUB_CARD_RADIUS}px" in card.styleSheet()

            best_pos = h.lbl_best.mapTo(page, QPoint(0, 0))
            sub_pos = h.lbl_best_sub.mapTo(page, QPoint(0, 0))
            assert h.lbl_best_sub.parentWidget() is not h.lbl_best.parentWidget()
            assert sub_pos.y() >= best_pos.y() + h.lbl_best.height() - 1
            assert INFO in h.lbl_best_sub.styleSheet()
            assert INFO in h.lbl_dark.styleSheet()
            assert MUTED in h.lbl_targets.styleSheet()

            long_text = "word " * 250
            names = ("lbl_targets", "lbl_best_sub", "lbl_dark")
            for name in names:
                label = getattr(h, name)
                assert label.wordWrap()
                assert label.maximumWidth() == 1000
                _assert_horizontally_inside(label, page)
                label.configure(text=long_text)
            assert h.ins_lbl.wordWrap() and h.ins_lbl.maximumWidth() == 1000
            _assert_horizontally_inside(h.ins_lbl, page)
            h.ins_lbl.setText("<p>" + long_text + "</p>")
            _events(3)
            for name in (*names, "ins_lbl"):
                label = getattr(h, name)
                fm = QFontMetrics(label.font())
                assert label.height() > fm.height() * 1.5, f"{name} did not wrap: {label.height()} vs {fm.height()}"
                _assert_horizontally_inside(label, page)
            assert body.horizontalScrollBar().maximum() == 0

            card = h.lbl_targets.parentWidget()
            cpos = card.mapTo(page, QPoint(0, 0))
            assert 16 <= cpos.x() <= 20
            assert cpos.x() + card.width() <= page.width()
            assert h.btn_adv.maximumHeight() == 30
            assert "transparent" in h.btn_adv.styleSheet()
            assert h.btn_adv.toolTip() and h.box_adv.toolTip()
            assert h.box_planets.toolTip() and h.box_targets.toolTip()
            h.toggle_adv()
            _events(3)
            assert h.box_adv.isVisible()
            assert h.box_adv.x() == 12
            _assert_horizontally_inside(h.box_adv, page)


class TestScopePageConsistency:
    def test_camera_rows_alignment_and_wrapping(self, qapp, harness):
        h = harness
        with _built(h, h.build_scope) as page:
            tabs = page.findChild(qt.TabView)
            assert tabs is not None
            assert h.out["specs"].wordWrap() and h.out["specs"].maximumWidth() == 1000
            assert h.box_combos.toolTip()
            assert DEEP in h.box_combos.styleSheet()
            assert f"border-radius:{PANEL_RADIUS}px" in h.box_combos.styleSheet()

            tabs.setCurrentIndex(1)
            _events(3)
            CalculatorsPage.update_calcs(h)
            for key in ("ep_fl", "ep_afov", "ep_barlow", "fit_size", "phys_size", "dbl_sep", "feat", "drift_dec"):
                entry = h.ent[key]
                assert entry.width() == 85
                assert entry.toolTip()
                row = entry.parentWidget()
                labels = [lbl for lbl in row.findChildren(qt.Label) if lbl.width() == 185]
                assert labels, f"no 185px label in row for {key}"
                assert entry.x() == 185
                assert entry.x() + entry.width() <= row.width() + 1
            assert h.ent["ang_val"].width() == 85
            assert h.ent["ang_val"].x() == 185
            assert h.opt["ang_unit"].width() == 112
            assert h.opt["ang_unit"].toolTip()

            for key in ("mag", "fit", "ang", "phys", "res", "drift", "cam"):
                assert h.out[key].wordWrap()
                assert h.out[key].maximumWidth() == 1000
            fit_text = h.out["fit"].cget("text")
            assert "fills" in fit_text and "too big" in fit_text
            assert all(len(line) <= 80 for line in fit_text.splitlines())

            tabs.setCurrentIndex(2)
            _events(3)
            for key in ("cam_preset", "cam_mode"):
                combo = h.opt[key]
                assert combo.width() == 310
                assert combo.toolTip()
                row = combo.parentWidget()
                label = next(lbl for lbl in row.findChildren(qt.Label) if lbl.width() == 185)
                assert label.x() == 0
                assert combo.x() == 185
                assert combo.x() + combo.width() <= row.width() + 1
                _assert_within_page(combo, page)
            for key in ("cam_pix", "cam_w", "cam_h", "cam_lens", "cam_fno", "cam_ep", "cam_barlow",
                        "cam_seeing", "cam_dec"):
                entry = h.ent[key]
                assert entry.width() == 85
                assert entry.toolTip()
                parent = entry.parentWidget()
                epos = entry.mapTo(parent, QPoint(0, 0))
                assert any(
                    lbl.width() == 185 and lbl.x() + lbl.width() == epos.x()
                    and abs((lbl.y() + lbl.height() / 2) - (epos.y() + entry.height() / 2)) <= 1
                    for lbl in parent.findChildren(qt.Label)
                ), f"label not flush with {key} entry"
                assert epos.x() + entry.width() <= parent.width() + 1
                _assert_within_page(entry, page)
            assert h.ent["cam_pix"].x() == 185
            assert h.cam_note.wordWrap() and h.cam_note.maximumWidth() == 1000
            assert MUTED in h.cam_note.styleSheet()
            _assert_within_page(h.cam_note, page)
