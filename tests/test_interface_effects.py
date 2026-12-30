"""Tests for the interface options: transparent panels, idle fade and cursor light/ripples."""
import copy
import time

import pytest
from PySide6.QtWidgets import QApplication, QCheckBox

from config import DEFAULT_CONFIG
from gui import qt, settings_page
from gui.app import AstroApp
from gui.cursor_light import CursorLightOverlay


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def make_app(qapp, monkeypatch):
    qt.set_transparent_ui(False)  # isolate from any app built earlier with a transparent config
    monkeypatch.setattr("gui.app.load_config", lambda: copy.deepcopy(DEFAULT_CONFIG))
    monkeypatch.setattr(AstroApp, "refresh", lambda self, *a, **k: None)
    created = []

    def build():
        window = AstroApp()
        created.append(window)
        window.show()
        qapp.processEvents()
        return window

    yield build
    for window in created:
        window.close()
    qapp.processEvents()
    qt.set_transparent_ui(False)


def _wait(qapp, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.01)


class TestTransparentSurfaces:
    def test_surface_widgets_switch_to_translucent_and_back(self, qapp):
        qt.set_transparent_ui(False)  # earlier tests may have built an app with a transparent config
        shell = qt.AppWindow()  # installs the global application stylesheet
        shell.hide()
        root = qt.Frame()
        card = qt.Frame(root, fg_color="#1b1b1b", corner_radius=10)
        panel = qt.TextBox(root, fg_color="#0b1020")
        canvas = qt.Canvas(root, bg="#1b1b1b")
        button = qt.Button(root, text="Go", variant="secondary")
        assert "background:#1b1b1b" in card.styleSheet()
        assert "background:#0b1020" in panel.styleSheet()
        assert canvas.bg == "#1b1b1b"
        assert "#2b2b2b" in button.styleSheet()
        qt.set_transparent_ui(True)
        try:
            assert "rgba(" in card.styleSheet() and "border-radius:10px" in card.styleSheet()
            assert "rgba(" in panel.styleSheet()
            assert "rgba(" in button.styleSheet()
            assert canvas.bg == "transparent"
            assert "rgba(16,24,42" in qapp.styleSheet()  # global field/tab fills turned translucent
        finally:
            qt.set_transparent_ui(False)
        assert "background:#1b1b1b" in card.styleSheet()
        assert "background:#0b1020" in panel.styleSheet()
        assert canvas.bg == "#1b1b1b"
        assert "#2b2b2b" in button.styleSheet()
        assert "#10182a" in qapp.styleSheet()
        root.close()
        shell.close()

    def test_app_applies_transparent_interface_and_restores(self, make_app, qapp):
        w = make_app()
        w.cfg["appearance"] = dict(w.cfg["appearance"], transparent_ui=True)
        w.apply_interface_settings()
        qapp.processEvents()
        assert qt.is_transparent_ui() is True
        assert "0.42" in w.sidebar.styleSheet()
        host = qt.Frame()
        card = qt.Frame(host, fg_color="#1b1b1b", corner_radius=10)
        assert "rgba(" in card.styleSheet()
        w.cfg["appearance"] = dict(w.cfg["appearance"], transparent_ui=False)
        w.apply_interface_settings()
        qapp.processEvents()
        assert qt.is_transparent_ui() is False
        assert "0.78" in w.sidebar.styleSheet()
        assert "background:#1b1b1b" in card.styleSheet()


class TestSettingsInterfaceControls:
    def test_new_controls_write_config_and_apply_immediately(self, make_app, monkeypatch, qapp):
        w = make_app()
        saved = []
        monkeypatch.setattr(settings_page, "save_config", lambda cfg: saved.append(copy.deepcopy(cfg)))
        w.show_page("settings")
        qapp.processEvents()
        assert w.var_transparent.get() is False
        assert w.var_idle_fade.get() is False
        assert w.opt_idle_delay.get() == "1 minute"
        assert w.var_cursor_light.get() is False
        assert w.opt_idle_delay.toolTip()
        # The delay is only editable while auto-fade is switched on.
        assert not w.opt_idle_delay.isEnabled()
        # A literal ampersand must be escaped so Qt doesn't swallow it as a mnemonic.
        checkbox_texts = [c.text() for c in w.findChildren(QCheckBox)]
        assert "Cursor light && ripples" in checkbox_texts
        assert "Cursor light & ripples" not in checkbox_texts
        # Programmatically choose 2 minutes and switch the three options on.
        w.var_transparent.set(True)
        w.var_cursor_light.set(True)
        w.var_idle_fade.set(True)
        w.opt_idle_delay.set("2 minutes")
        w.on_appearance()
        qapp.processEvents()
        app = w.cfg["appearance"]
        assert app["transparent_ui"] is True
        assert app["cursor_light"] is True
        assert app["idle_fade"] is True
        assert app["idle_fade_seconds"] == 120
        assert w._idle_fade_enabled is True and w._idle_fade_ms == 120000
        assert w._idle_timer.isActive()
        assert w.opt_idle_delay.isEnabled()
        assert w.cursor_overlay.enabled() is True
        assert qt.is_transparent_ui() is True
        assert "120" not in w.lbl_appearance.cget("text")  # status is human-readable
        assert "2 minutes" in w.lbl_appearance.cget("text")
        assert "transparent on" in w.lbl_appearance.cget("text")
        assert saved and saved[-1]["appearance"]["idle_fade_seconds"] == 120
        # Turn everything back off; app settles to normal opaque/unfaded/no overlay.
        w.var_transparent.set(False)
        w.var_cursor_light.set(False)
        w.var_idle_fade.set(False)
        w.on_appearance()
        qapp.processEvents()
        assert w._idle_fade_enabled is False and not w._idle_timer.isActive()
        assert not w.opt_idle_delay.isEnabled()
        assert w.cursor_overlay.enabled() is False
        assert qt.is_transparent_ui() is False

    def test_delay_label_and_parser_round_trip(self):
        for seconds in (15, 30, 60, 120, 300, 600, 90, 3600):
            assert settings_page.parse_idle_delay(settings_page.idle_delay_label(seconds)) == seconds
        assert settings_page.idle_delay_label(60) == "1 minute"
        assert "90 seconds" in settings_page.idle_delay_options(90)
        assert settings_page.parse_idle_delay("garbage") == 60


class TestIdleFade:
    def test_timeout_fades_then_activity_restores(self, make_app, qapp):
        w = make_app()
        w.cfg["appearance"] = dict(w.cfg["appearance"], idle_fade=True, idle_fade_seconds=5)
        w.apply_interface_settings()
        assert w._idle_fade_enabled and w._idle_timer.isActive()
        assert w._idle_fade_ms == 5000
        # Ignore stray window-system mouse events while waiting so the fade-out isn't interrupted.
        wake = w._on_user_activity
        w._on_user_activity = lambda event=None: None
        w._on_idle_timeout()
        assert w._ui_faded is True
        assert w._fade_anims
        _wait(qapp, 0.4)
        assert float(w.sidebar._aw_opacity_effect.opacity()) == pytest.approx(0.0, abs=0.01)
        assert float(w.content_area._aw_opacity_effect.opacity()) == pytest.approx(0.0, abs=0.01)
        # Any pointer/key activity wakes the interface and restarts the idle countdown.
        w._on_user_activity = wake
        w._on_user_activity()
        assert w._ui_faded is False
        assert w._idle_timer.isActive()
        _wait(qapp, 0.3)
        assert getattr(w.sidebar, "_aw_opacity_effect", None) is None
        assert getattr(w.content_area, "_aw_opacity_effect", None) is None
        # Disabling removes timers/effects cleanly.
        w.cfg["appearance"] = dict(w.cfg["appearance"], idle_fade=False)
        w.apply_interface_settings()
        assert not w._idle_timer.isActive()
        assert w._ui_faded is False


class TestCursorLightOverlay:
    def test_glow_and_ripple_paint_and_expire(self, qapp):
        overlay = CursorLightOverlay()
        overlay.resize(320, 240)
        overlay.set_enabled(True)
        overlay.show()
        overlay.set_cursor(160, 120, spawn_ripple=False)
        overlay.add_ripple(160, 120, 1.0, 120.0)
        assert overlay.enabled() and overlay.cursor_position() == (160.0, 120.0)
        assert overlay.ripple_count() == 1
        img = overlay.grab().toImage()
        # The glow/ripple changes pixels near the pointer from fully transparent to visible.
        assert any(img.pixelColor(x, 120).alpha() > 0 for x in range(140, 181))
        overlay.advance_for(0.45)
        assert overlay.ripple_count() == 1
        overlay.advance_for(0.7)
        assert overlay.ripple_count() == 0
        assert not overlay._timer.isActive()  # idle glow needs no animation timer
        # Small jitter must not spawn a chain of rings; a meaningful move spawns one.
        overlay.set_cursor(40, 40, spawn_ripple=False)
        overlay.set_cursor(70, 40)
        overlay.set_cursor(95, 40)
        assert overlay.ripple_count() == 0
        overlay.set_cursor(170, 40)  # >120 px from the previous anchor
        assert overlay.ripple_count() == 1
        # Even a long fast sweep stays sparse (no dense overlapping trail).
        for x in range(170, 170 + 120 * 10, 40):
            overlay.set_cursor(min(x, 319), 40)
        assert overlay.ripple_count() <= 5
        overlay.clear_cursor()
        assert overlay.cursor_position() is None
        overlay.set_enabled(False)
        assert not overlay.enabled() and overlay.ripple_count() == 0
        overlay.close()

    def test_app_overlay_enables_with_config(self, make_app, qapp):
        w = make_app()
        w.cfg["appearance"] = dict(w.cfg["appearance"], cursor_light=True)
        w.apply_interface_settings()
        qapp.processEvents()
        assert w.cursor_overlay.enabled() is True
        w.cursor_overlay.set_cursor(50, 60, spawn_ripple=False)
        w.cursor_overlay.add_ripple(50, 60)
        assert w.cursor_overlay.ripple_count() == 1
        w.cfg["appearance"] = dict(w.cfg["appearance"], cursor_light=False)
        w.apply_interface_settings()
        assert w.cursor_overlay.enabled() is False
        assert w.cursor_overlay.ripple_count() == 0
