"""The AstroWeather window: shell, page switching and the data-flow / worker / event-queue plumbing."""
import copy
import json
import os
import sys
import queue
import threading
import time
import traceback
from datetime import datetime

from gui import qt

from astro.numpy_engine import apply_perf
from astro.sun_moon import sun_altitude
from config import CACHE_PATH, CONFIG_DIR, load_config, log_error
from gui.altitude_graph import AltitudeGraph
from gui.atmosphere import AtmosphereBackdrop
from gui.calculators_page import CalculatorsPage
from gui.forecast_page import ForecastPage
from gui.planner_page import PlannerPage
from gui.settings_page import SettingsPage
from gui.sky_page import SkyPage
from gui.theme import (CARD, CARD_RADIUS, INFO, MUTED, NAV_ACTIVE, SIDEBAR, TEXT_BRIGHT, TEXT_STRONG,
                       tonight_gradient_colors)
from gui.tonight_page import TonightPage
from weather.analysis import analyze, fmt_clock
from weather.api import fetch_weather
from weather.geocoding import geocode




class AstroApp(TonightPage, ForecastPage, SkyPage, CalculatorsPage, PlannerPage, AltitudeGraph, SettingsPage, qt.AppWindow):
    def __init__(self):
        super().__init__()
        base_dir = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
        icon_path = os.path.join(base_dir, "assets", "astroweather.ico")
        self.iconbitmap(icon_path)
        self.cfg = load_config()
        qt.set_system_font(bool(self.cfg.get("system_font", False)))
        apply_perf(self.cfg)
        self.events = queue.Queue()
        self.analysis = None
        self.busy = False
        self.sky_ts = time.time()
        self.sel_col = None
        self.ent, self.out, self.opt = {}, {}, {}
        self.req_id, self.dirty = 0, set()
        self.geo_req, self.last_try = 0, 0.0
        self._calc_job = self._sky_job = self._sky_job2 = None
        self.plan, self.plan_busy, self.plan_req, self.plan_sel, self.plot_set = None, False, 0, None, []
        self.alt_view, self._alt_job, self._alt_drag = None, None, None  # altitude graph: zoom window, resize throttle, pan start
        self.title("AstroWeather")
        self.geometry("1260x820")
        self.minsize(1120, 720)
        self.f_title = qt.Font(family="Segoe UI", size=22, weight="bold")
        self.f_h2 = qt.Font(family="Segoe UI", size=15, weight="bold")
        self.f_ui = qt.Font(family="Segoe UI", size=13)
        self.f_small = qt.Font(family="Segoe UI", size=11)
        self.f_mono = qt.Font(family="Consolas", size=12)
        self.f_mono_s = qt.Font(family="Consolas", size=11)
        self.f_big = qt.Font(family="Segoe UI", size=24, weight="bold")
        # One shared, cached backdrop behind the sidebar and all transparent page stacks.
        self.backdrop = AtmosphereBackdrop(self)
        self.backdrop.set_sidebar_width(190)
        self.backdrop.setGeometry(self.rect())
        self.backdrop.show()
        self.build_ui()
        self.update_location_label()
        self.update_calcs()
        self.load_cache()
        self.after(150, self.pump)
        self.after(300, self.refresh)
        self.update_sky_gradient()
        self.after(60000, self.tick)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        bd = getattr(self, "backdrop", None)
        if bd is not None:
            bd.setGeometry(self.rect())
            bd.lower()

    def build_ui(self):
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        side = qt.Frame(self, width=190, corner_radius=0, fg_color=SIDEBAR)
        # Translucent scrim: the atmosphere continues behind the navigation while text stays readable.
        side.setObjectName("aw_sidebar")
        side.setStyleSheet("QFrame#aw_sidebar{background:rgba(12,15,22,0.78);}")
        side.grid(row=0, column=0, sticky="nsew")
        side.grid_propagate(False)
        qt.Label(side, text="AstroWeather", font=self.f_title).pack(anchor="w", padx=20, pady=(24, 0))
        qt.Label(side, text="observing planner", font=self.f_small, text_color=MUTED).pack(anchor="w", padx=21, pady=(0, 20))
        self.nav = {}
        for key, label, glyph in (("tonight", "Tonight", "◐"), ("forecast", "Forecast", "▦"),
                                  ("planner", "Planner", "◇"), ("sky", "Sky chart", "✦"),
                                  ("scope", "Telescope", "◎"), ("settings", "Settings", "⚙")):
            b = qt.Button(side, text=f"{glyph}  {label}", anchor="w", height=38, variant="ghost", font=self.f_ui,
                          tooltip=f"Open the {label} page", command=lambda k=key: self.show_page(k))
            b.pack(fill="x", padx=12, pady=3)
            self.nav[key] = b

        content = qt.Frame(self, fg_color="transparent")
        content.grid(row=0, column=1, sticky="nsew")
        content.grid_columnconfigure(0, weight=1)
        content.grid_rowconfigure(1, weight=1)
        content.setObjectName("aw_content_area")
        content.setAttribute(qt.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.content_area = content
        self._sky_grad = None
        bar = qt.Frame(content, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", padx=18, pady=(12, 4))
        self.lbl_loc = qt.Label(bar, text="", font=self.f_h2, text_color=TEXT_STRONG)
        self.lbl_loc.pack(side="left")
        self.btn_refresh = qt.Button(bar, text="Refresh", width=90, height=30, variant="primary", font=self.f_ui,
                                     tooltip="Fetch fresh weather and air-quality data for this location",
                                     command=self.refresh)
        self.btn_refresh.pack(side="right")
        self.lbl_status = qt.Label(bar, text="", font=self.f_small, text_color=TEXT_BRIGHT)
        self.lbl_status.pack(side="right", padx=12)
        self.lbl_context = qt.Label(bar, text="", font=self.f_small, text_color=INFO, anchor="w",
                                    tooltip="Tonight's dark window, cloud cover, best block and Moon")
        self.lbl_context.pack(side="left", padx=(18, 0))

        host = qt.PageStack(content)
        host.setStyleSheet("QStackedWidget{background:transparent;}")
        host.grid(row=1, column=0, sticky="nsew")
        self.page_stack = host
        self.pages, self.builders, self.built = {}, {}, set()  # a page is built on its first visit: see show_page
        for key, builder in (("tonight", self.build_tonight), ("forecast", self.build_forecast), ("planner", self.build_planner),
                             ("sky", self.build_sky), ("scope", self.build_scope), ("settings", self.build_settings)):
            page = qt.Frame(fg_color="transparent")
            host.addWidget(page)
            self.pages[key], self.builders[key] = page, builder
        self.update_sky_gradient()
        self.show_page("tonight")
        self.backdrop.lower()

    def update_top_status(self):
        """Contextual top-bar summary driven by the current analysis."""
        lbl = getattr(self, "lbl_context", None)
        if lbl is None:
            return
        a = self.analysis
        if not a:
            lbl.configure(text="waiting for forecast")
            return
        tn = a.get("tonight") or {}
        win = tn.get("win") or {}
        off = a.get("offset", 0)
        if tn.get("dark"):
            parts = []
            if win.get("dusk") and win.get("dawn"):
                parts.append(f"dark {fmt_clock(win['dusk'], off)}–{fmt_clock(win['dawn'], off)}")
            if tn.get("best"):
                b = tn["best"]
                parts.append(f"best {fmt_clock(b[1], off)}–{fmt_clock(b[2], off)}")
            if tn.get("cloud") is not None:
                parts.append(f"cloud {tn['cloud']:.0f}%")
            m = (a.get("moon") or {}).get("mid") or {}
            if m.get("illum") is not None:
                parts.append(f"Moon {m['illum'] * 100:.0f}%")
            lbl.configure(text="  ·  ".join(parts) if parts else "dark hours available")
        else:
            lbl.configure(text="no astronomical darkness tonight")

    def apply_appearance(self):
        """Repaint the atmosphere after an Appearance setting change."""
        if hasattr(self, "backdrop"):
            self.backdrop.setGeometry(self.rect())
            self.backdrop._rebuild_if_needed(force=True)
        self.update_sky_gradient()
        if hasattr(self, "backdrop"):
            self.backdrop.lower()
        if "sky" in getattr(self, "built", ()) and hasattr(self, "sky_kick"):
            self.sky_kick()
        if "tonight" in getattr(self, "built", ()) and hasattr(self, "draw_timeline"):
            self.draw_timeline()

    def update_sky_gradient(self, ts=None):
        """Apply the time-of-day sky gradient/backdrop across the window (every tab)."""
        cur = getattr(self, "current", None)
        if ts is None:
            if cur == "forecast" and self.analysis and getattr(self, "sel_col", None) is not None:
                try:
                    ts = self.analysis["hours"][self.sel_col]["ts"]
                except (KeyError, IndexError, TypeError):
                    ts = None
            elif cur == "sky" and hasattr(self, "sky_ts"):
                ts = self.sky_ts
        ts = time.time() if ts is None else float(ts)
        loc = self.cfg["location"]
        try:
            lat, lon = float(loc["lat"]), float(loc["lon"])
        except (KeyError, TypeError, ValueError):
            lat, lon = 0.0, 0.0
        alt = sun_altitude(ts, lat, lon)
        pair = tonight_gradient_colors(alt)
        # Always keep _tonight_grad in sync and apply the stylesheet to widgets built lazily:
        # build_tonight() resets _tonight_grad, and a cached pair must still repaint that page.
        self._sky_grad = pair
        self._tonight_grad = pair
        # The shared backdrop owns the real gradient and layers; page frames stay transparent so it shows through.
        if hasattr(self, "content_area"):
            self.content_area.setStyleSheet("QFrame#aw_content_area{background:transparent;}")
        if hasattr(self, "tonight_page"):
            self.tonight_page.setStyleSheet("QFrame#aw_tonight_page{background:transparent;}")
        bd = getattr(self, "backdrop", None)
        if bd is not None:
            bd.setGeometry(self.rect())
            bd.update_state(getattr(self, "analysis", None), self.cfg, ts, cur or "tonight")
            bd.lower()
            bd.show()
            bd.raise_()  # above the window's own fill, below the opaque sidebar/content children
            side = getattr(self, "nav", {}).get("tonight")
            if side is not None and side.parentWidget() is not None:
                side.parentWidget().raise_()
            content = getattr(self, "content_area", None)
            if content is not None:
                content.raise_()
        self.update_top_status()

    def show_page(self, key):
        if key not in self.built:  # building a page costs hundreds of ms, so only pay it when it is opened
            self.built.add(key)
            self.builders[key](self.pages[key])
            if key == "scope":
                self.update_calcs()
        self.current = key
        self.page_stack.setCurrentWidget(self.pages[key])
        for k, b in self.nav.items():
            b.configure(fg_color=NAV_ACTIVE if k == key else "transparent")
        if key == "sky":
            self.dirty.add("sky")
        self.update_sky_gradient()
        self.flush_dirty()

    def flush_dirty(self):
        """Draw the expensive pages only when they are on screen (the heat map alone is ~3,800 canvas items)."""
        cur = getattr(self, "current", None)
        if cur in self.dirty:
            self.dirty.discard(cur)
            if cur == "forecast":
                self.draw_heatmap()
            elif cur == "sky":
                self.draw_sky()
            elif cur == "planner":
                self.plan_page_refresh()

    def update_location_label(self):
        loc = self.cfg["location"]
        self.lbl_loc.configure(text=f"{loc['name']}   ({loc['lat']:.3f}, {loc['lon']:.3f})")

    def card(self, parent, title=None, pady=4):
        f = qt.Frame(parent, fg_color=CARD, corner_radius=CARD_RADIUS)
        f.pack(fill="x", padx=4, pady=pady)
        if title:
            qt.Label(f, text=title, font=self.f_h2).pack(anchor="w", padx=14, pady=(8, 3))
        return f

    def set_text(self, box, text):
        if getattr(box, "_aw_text", None) == text:
            return  # rewriting an identical text widget is surprisingly slow
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", text)
        box.configure(state="disabled")
        box._aw_text = text

    def load_cache(self):
        try:
            with open(CACHE_PATH, "r", encoding="utf-8") as f:
                c = json.load(f)
            loc = self.cfg["location"]
            if abs(c["lat"] - loc["lat"]) < 0.05 and abs(c["lon"] - loc["lon"]) < 0.05:
                self.apply_analysis(analyze(c["wx"], c["aq"], self.cfg, time.time()),
                                    f"cached data from {datetime.fromtimestamp(c['fetched']):%H:%M %d %b}")
        except Exception:
            pass

    def refresh(self, force=False):
        if self.busy and not force:
            return
        self.busy = True
        self.last_try = time.time()
        self.req_id += 1
        self.btn_refresh.configure(state="disabled")
        self.lbl_status.configure(text="updating...")
        # the worker gets its own copy of the settings, so edits in the UI can't race with the analysis
        threading.Thread(target=self.worker, args=(self.req_id, copy.deepcopy(self.cfg)), daemon=True).start()

    def worker(self, req, cfg):
        loc = dict(cfg["location"])
        try:
            wx, aq = fetch_weather(float(loc["lat"]), float(loc["lon"]))
            try:
                os.makedirs(CONFIG_DIR, exist_ok=True)
                tmp = f"{CACHE_PATH}.{req}.tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump({"lat": loc["lat"], "lon": loc["lon"], "fetched": time.time(), "wx": wx, "aq": aq}, f)
                os.replace(tmp, CACHE_PATH)
            except OSError:
                pass
            result = analyze(wx, aq, cfg, time.time())
            self.events.put(("data", result, "updated " + datetime.now().strftime("%H:%M"), req))
        except Exception as e:
            log_error(traceback.format_exc())
            self.events.put(("error", f"{type(e).__name__}: {e}", req))

    def geo_worker(self, name, req):
        try:
            self.events.put(("geo", req, geocode(name)))
        except Exception as e:
            self.events.put(("geo_error", req, str(e)))

    def tick(self):
        mins = max(10, int(self.cfg.get("auto_refresh_min", 30)))
        if time.time() - max(self.analysis["fetched"] if self.analysis else 0, self.last_try) > mins * 60:
            self.refresh()
        self.update_sky_gradient()
        self.after(60000, self.tick)

    def pump(self):
        try:
            while True:
                ev = self.events.get_nowait()
                kind = ev[0]
                if kind in ("data", "error"):
                    if ev[-1] != self.req_id:
                        continue  # stale answer for an older request (location changed meanwhile)
                    self.busy = False
                    self.btn_refresh.configure(state="normal")
                    if kind == "data":
                        self.apply_analysis(ev[1], ev[2])
                    else:
                        note = "offline: " + ev[1]
                        self.lbl_status.configure(text=note[:90] + (" (showing last data)" if self.analysis else ""))
                elif kind == "geo":
                    if ev[1] == self.geo_req:
                        self.show_geo_results(ev[2])
                elif kind == "geo_error":
                    if ev[1] == self.geo_req:
                        btn = getattr(self, "btn_search", None)
                        if btn is not None:
                            btn.configure(state="normal")
                        self.geo_status.configure(text="search failed: " + ev[2][:80])
                elif kind == "plan":
                    if ev[1] == self.plan_req:
                        self.plan_busy = False
                        self.btn_plan.configure(state="normal")
                        self.show_plan(ev[2])
                elif kind == "plan_error":
                    if ev[1] == self.plan_req:
                        self.plan_busy = False
                        self.btn_plan.configure(state="normal")
                        self.plan_status.configure(text=ev[2][:110])
                elif kind == "wiki":
                    self.show_wiki(*ev[1:])
                elif kind == "engine":
                    self.lbl_engine.configure(text=ev[1])
                    self.btn_engine.configure(state="normal")
        except queue.Empty:
            pass
        except Exception:
            log_error(traceback.format_exc())
        self.after(150, self.pump)

    def reanalyze(self):
        """Re-score the data already downloaded (Bortle, gear or engine changed): no network."""
        a = self.analysis
        if a:
            new = analyze(a["wx"], a["aq"], self.cfg, time.time())
            new["fetched"] = a["fetched"]
            self.apply_analysis(new, self.lbl_status.cget("text"))

    def apply_font_setting(self, redraw=True):
        old_ui, old_mono = qt.font_families()
        ui_fam, mono_fam = qt.set_system_font(bool(self.cfg.get("system_font", False)))
        for f in (self.f_title, self.f_h2, self.f_ui, self.f_small, self.f_big):
            f.setFamily(ui_fam)
        for f in (self.f_mono, self.f_mono_s):
            f.setFamily(mono_fam)
        if not redraw:
            return
        for w in self.findChildren(qt.QWidget):
            wf = w.font()
            fam = wf.family()
            if fam in (old_mono, qt.APP_MONO_FONT):
                wf.setFamily(mono_fam)
                w.setFont(wf)
            elif fam in (old_ui, qt.APP_UI_FONT):
                wf.setFamily(ui_fam)
                w.setFont(wf)
        if "tonight" in getattr(self, "built", ()):
            tn = (self.analysis or {}).get("tonight") or {}
            self.draw_gauge(self.g_dso, tn.get("dso"), "Deep-sky score")
            self.draw_gauge(self.g_pl, tn.get("planet"), "Planetary score")
        self.dirty |= {"forecast", "sky", "planner"}
        self.flush_dirty()

    def apply_analysis(self, a, status):
        self.analysis = a
        self.lbl_status.configure(text=status)
        self.fill_tonight()
        self.dirty |= {"forecast", "sky", "planner"}
        self.flush_dirty()
        self.update_calcs()
