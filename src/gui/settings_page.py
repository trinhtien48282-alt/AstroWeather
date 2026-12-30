"""Settings page: location search, units, performance switches and gear."""
import math
import os
import threading
import time
import traceback
from datetime import datetime
from gui.qt import messagebox

from gui import qt

from astro.numpy_engine import apply_perf, HAVE_NUMPY
from astro.sun_moon import moon_info, sun_altitude
from astronomy.scoring import BORTLE_NELM
from config import CACHE_PATH, log_error, save_config
from gui.atmosphere import appearance_settings
from gui.theme import DEEP, INFO, LEVEL_COLORS, MUTED, TEXT_BRIGHT
from planner.planner import engine_check, HAVE_ASTROPY
from weather.analysis import build_insights


IDLE_DELAY_VALUES = (15, 30, 60, 120, 300, 600)


def idle_delay_label(seconds):
    """Human label for an idle-fade delay in seconds."""
    try:
        secs = max(1, int(round(float(seconds))))
    except (TypeError, ValueError):
        secs = 60
    if secs % 3600 == 0:
        mins = secs // 60
        return "1 hour" if mins == 60 else f"{secs} seconds"
    if secs % 60 == 0:
        mins = secs // 60
        return "1 minute" if mins == 1 else f"{mins} minutes"
    return f"{secs} seconds"


def idle_delay_options(seconds):
    """Choices for the delay menu, including a custom stored value when needed."""
    values = list(IDLE_DELAY_VALUES)
    try:
        secs = int(round(float(seconds)))
    except (TypeError, ValueError):
        secs = 60
    if secs not in values:
        values = sorted([*values, secs])
    return [idle_delay_label(v) for v in values]


def parse_idle_delay(label):
    """Reverse idle_delay_label; unknown text falls back to 1 minute."""
    text = str(label or "").strip().lower()
    try:
        if text == "1 hour":
            return 3600
        if text.endswith(("minute", "minutes")):
            return round(float(text.split()[0]) * 60)
        if text.endswith(("second", "seconds")):
            return round(float(text.split()[0]))
    except (ValueError, IndexError):
        pass
    return 60


SCORES_HELP_HTML = """
<div style="font-size:12px; color:#c8d0e0; line-height:1.45;">
  <p style="margin:0 0 4px 0; color:#5ec8ff; font-weight:bold;">DATA SOURCES</p>
  <ul style="margin:0 0 8px 18px; padding:0;">
    <li><b>Weather:</b> cloud cover (total, low, mid, high), rain chance, humidity, dew point, visibility, wind, gusts, CAPE, and upper-air wind from Open-Meteo.</li>
    <li><b>Air quality:</b> aerosol optical depth and PM2.5 from Open-Meteo's air-quality feed.</li>
    <li><b>Astronomy:</b> Sun, Moon, and planet positions are computed locally on your PC (Moon &asymp; 0.3&deg;, planets a few arcmin).</li>
  </ul>

  <p style="margin:6px 0 4px 0; color:#5ec8ff; font-weight:bold;">HOW SCORES ARE CALCULATED</p>
  <ul style="margin:0 0 8px 18px; padding:0;">
    <li><b>Transparency (0&ndash;100):</b> starts at 100 and subtracts penalties for aerosols / PM2.5, humidity above 60%, and low visibility.</li>
    <li><b>Seeing (proxy, 0&ndash;100):</b> <i>estimate, not a measurement</i> &mdash; penalizes strong 250&ndash;300 hPa jet-stream wind, ground wind/gusts, rapid temperature change, and CAPE. Mapped onto 0.8&ndash;4.0 arcsec.</li>
    <li><b>Deep-sky score:</b> 32% transparency &middot; 30% Moon &middot; 14% wind &middot; 12% dew &middot; 12% seeing, gated by cloud &amp; rain.</li>
    <li><b>Planetary score:</b> weights seeing 45% and ignores Moon glare.</li>
    <li><b>Moon interference:</b> accounts for phase (quarter Moon &asymp; 10&times; fainter than full), altitude, and angular separation from the target (minimum glare near 90&deg;).</li>
    <li><b>Planner ranking:</b> combines altitude, detectability in your scope, weather, and Moon glare weighted by object type.</li>
  </ul>
</div>
"""


class SettingsPage:
    """Settings page: location search, units, performance switches and gear."""

    def build_settings(self, page):
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(0, weight=1)
        body = qt.ScrollableFrame(page, fg_color="transparent")
        body.grid(row=0, column=0, sticky="nsew", padx=14, pady=(0, 10))

        c = self.card(body, "Location")
        row = qt.Frame(c, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(2, 2))
        self.search_entry = qt.Entry(row, width=280, placeholder_text="Search a city or town", font=self.f_ui,
                                     tooltip="Type a city or town name, then press Search or Enter")
        self.search_entry.pack(side="left")
        self.search_entry.returnPressed.connect(self.do_search)
        self.btn_search = qt.Button(row, text="Search", width=80, height=30, variant="primary", font=self.f_ui,
                                    tooltip="Look up this place name", command=self.do_search)
        self.btn_search.pack(side="left", padx=8)
        self.geo_status = qt.Label(c, text="", font=self.f_small, text_color=MUTED, anchor="w",
                                   justify="left", wraplength=1000)
        self.geo_status.pack(fill="x", padx=14, pady=(0, 2), anchor="w")
        self.geo_frame = qt.Frame(c, fg_color="transparent")
        self.geo_frame.pack(fill="x", padx=14, pady=2)
        row = qt.Frame(c, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(2, 8))
        loc = self.cfg["location"]
        self.ent_lat = qt.Entry(row, width=105, font=self.f_ui, tooltip="Latitude in decimal degrees (-90 to 90)")
        self.ent_lat.insert(0, f"{loc['lat']:.4f}")
        self.ent_lon = qt.Entry(row, width=105, font=self.f_ui, tooltip="Longitude in decimal degrees (-180 to 180)")
        self.ent_lon.insert(0, f"{loc['lon']:.4f}")
        qt.Label(row, text="Lat", font=self.f_ui).pack(side="left")
        self.ent_lat.pack(side="left", padx=(6, 12))
        qt.Label(row, text="Lon", font=self.f_ui).pack(side="left")
        self.ent_lon.pack(side="left", padx=(6, 12))
        qt.Button(row, text="Use coordinates", width=140, height=30, variant="secondary", font=self.f_ui,
                      tooltip="Set the location from the typed latitude and longitude",
                      command=self.use_coords).pack(side="left")
        self.lbl_live_sky = qt.Label(c, text="", font=self.f_small, text_color=INFO, anchor="w",
                                     justify="left", wraplength=1000,
                                     tooltip="Current Sun, Moon and cloud conditions at this location")
        self.lbl_live_sky.pack(fill="x", padx=14, pady=(0, 8), anchor="w")

        c = self.card(body, "Sky & units")
        row = qt.Frame(c, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(2, 6))
        qt.Label(row, text="Bortle class", font=self.f_ui).pack(side="left")
        self.opt_bortle = qt.ComboBox(row, values=[str(i) for i in range(1, 10)], width=64, command=self.on_bortle,
                                      tooltip="Bortle dark-sky class: 1 is darkest, 9 is inner city")
        self.opt_bortle.set(str(self.cfg["bortle"]))
        self.opt_bortle.pack(side="left", padx=(6, 20))
        qt.Label(row, text="Temperature", font=self.f_ui).pack(side="left")
        self.opt_temp = qt.ComboBox(row, values=["C", "F"], width=64, command=self.on_units,
                                    tooltip="Temperature display unit")
        self.opt_temp.set(self.cfg["units"]["temp"])
        self.opt_temp.pack(side="left", padx=(6, 20))
        qt.Label(row, text="Wind", font=self.f_ui).pack(side="left")
        self.opt_wind = qt.ComboBox(row, values=["km/h", "m/s", "mph"], width=76, command=self.on_units,
                                    tooltip="Wind speed display unit")
        self.opt_wind.set(self.cfg["units"]["wind"])
        self.opt_wind.pack(side="left", padx=6)
        row2 = qt.Frame(c, fg_color="transparent")
        row2.pack(fill="x", padx=14, pady=(0, 8))
        self.var_sysfont = qt.BoolVar(value=bool(self.cfg.get("system_font", False)))
        qt.Switch(row2, text="Use system font (off = app font: Segoe UI / Consolas)", variable=self.var_sysfont,
                  command=self.on_font_toggle, font=self.f_ui,
                  tooltip="Use your operating system font instead of the app's bundled UI and monospace fonts").pack(anchor="w")

        c = self.card(body, "Your telescope")
        self.gear = {}
        sc = self.cfg["scope"]
        ggrid = qt.Frame(c, fg_color="transparent")
        ggrid.pack(fill="x", padx=14, pady=(2, 6))
        ggrid.grid_columnconfigure(1, weight=1)
        ggrid.grid_columnconfigure(3, weight=1)
        fields = (
            (0, 0, "name", "Name", sc.get("name", ""), 180),
            (0, 2, "mount", "Mount", sc.get("mount", "AZ"), 120),
            (1, 0, "aperture", "Aperture (mm)", sc["aperture"], 120),
            (1, 2, "focal_length", "Focal length (mm)", sc["focal_length"], 120),
            (2, 0, "obstruction_mm", "Secondary shadow (mm)", sc.get("obstruction_mm", 0), 120),
        )
        for r_i, c_i, key, label, val, w in fields:
            qt.Label(ggrid, text=label, anchor="w", font=self.f_ui).grid(row=r_i, column=c_i, sticky="w", padx=(0 if c_i == 0 else 20, 8), pady=3)
            e = qt.Entry(ggrid, width=w, font=self.f_ui, tooltip=f"{label} for your telescope")
            e.insert(0, str(val))
            e.grid(row=r_i, column=c_i + 1, sticky="w", pady=3)
            self.gear[key] = e

        tgrid = qt.Frame(c, fg_color="transparent")
        tgrid.pack(fill="x", padx=14, pady=(2, 6))
        tgrid.grid_columnconfigure(0, weight=3)
        tgrid.grid_columnconfigure(1, weight=2)
        qt.Label(tgrid, text="Eyepieces (name, focal length mm, AFOV deg)", font=self.f_small, text_color=MUTED).grid(row=0, column=0, sticky="w", padx=(0, 8), pady=(0, 2))
        qt.Label(tgrid, text="Barlows / reducers (name, factor)", font=self.f_small, text_color=MUTED).grid(row=0, column=1, sticky="w", padx=(8, 0), pady=(0, 2))
        self.box_eps = qt.TextBox(tgrid, height=78, font=self.f_mono, fg_color=DEEP,
                                  tooltip="One eyepiece per line: name, focal length in mm, apparent field of view in degrees")
        self.box_eps.grid(row=1, column=0, sticky="ew", padx=(0, 8))
        self.box_eps.insert("1.0", "\n".join(f"{e['name']}, {e['fl']:g}, {e['afov']:g}" for e in self.cfg["eyepieces"]))
        self.box_bl = qt.TextBox(tgrid, height=78, font=self.f_mono, fg_color=DEEP,
                                 tooltip="One Barlow or reducer per line: name, magnification factor")
        self.box_bl.grid(row=1, column=1, sticky="ew", padx=(8, 0))
        self.box_bl.insert("1.0", "\n".join(f"{b['name']}, {b['factor']:g}" for b in self.cfg["barlows"]))
        row = qt.Frame(c, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(2, 2))
        qt.Button(row, text="Save gear", width=110, height=30, variant="primary", font=self.f_ui,
                  tooltip="Save the telescope, eyepiece and Barlow settings", command=self.save_gear).pack(side="left")
        self.lbl_gear = qt.Label(row, text="", font=self.f_small, text_color=MUTED, anchor="w",
                                 justify="left", wraplength=700)
        self.lbl_gear.pack(side="left", padx=(12, 0), fill="x", expand=True)

        # ---- Appearance: the shared atmosphere backdrop and motion controls
        c = self.card(body, "Appearance")
        app_cfg = appearance_settings(self.cfg)
        row = qt.Frame(c, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(2, 4))
        qt.Label(row, text="Atmosphere background", font=self.f_ui).pack(side="left")
        self.opt_atmosphere = qt.ComboBox(
            row, values=["Off", "Subtle", "Full"], width=96, command=self.on_appearance,
            tooltip="Strength of the procedural sky backdrop (Full on Tonight, softer on dense pages)")
        self.opt_atmosphere.set(app_cfg["atmosphere"].capitalize())
        self.opt_atmosphere.pack(side="left", padx=(8, 0))
        qt.Label(c, text="Reacts to the real Sun, Moon and forecast cloud cover — procedural sky, clouds and water reflection.",
                 font=self.f_small, text_color=MUTED, anchor="w", justify="left", wraplength=700).pack(
            fill="x", padx=14, pady=(0, 4), anchor="w")

        sw_row = qt.Frame(c, fg_color="transparent")
        sw_row.pack(fill="x", padx=14, pady=(0, 2))
        self.var_clouds = qt.BoolVar(value=app_cfg["clouds"])
        self.var_stars = qt.BoolVar(value=app_cfg["stars"])
        self.var_motion = qt.BoolVar(value=app_cfg["motion"])
        self.var_reduce_motion = qt.BoolVar(value=app_cfg["reduce_motion"])
        qt.Switch(sw_row, text="Clouds", variable=self.var_clouds, command=self.on_appearance, font=self.f_ui,
                  tooltip="Draw shader clouds from the forecast cloud cover and wind").pack(side="left", padx=(0, 24))
        qt.Switch(sw_row, text="Stars", variable=self.var_stars, command=self.on_appearance, font=self.f_ui,
                  tooltip="Draw shader stars and the Milky Way after the Sun is below -6 deg").pack(side="left", padx=(0, 24))
        qt.Switch(sw_row, text="Motion", variable=self.var_motion, command=self.on_appearance, font=self.f_ui,
                  tooltip="Slowly drift cloud layers with the forecast wind").pack(side="left", padx=(0, 24))
        qt.Switch(sw_row, text="Reduce motion", variable=self.var_reduce_motion, command=self.on_appearance,
                  font=self.f_ui, tooltip="Keep the procedural backdrop still (freezes clouds, water and stars)").pack(side="left")

        fx_row = qt.Frame(c, fg_color="transparent")
        fx_row.pack(fill="x", padx=14, pady=(4, 2))
        self.var_transparent = qt.BoolVar(value=app_cfg["transparent_ui"])
        self.var_cursor_light = qt.BoolVar(value=app_cfg["cursor_light"])
        qt.Switch(fx_row, text="Transparent interface", variable=self.var_transparent, command=self.on_appearance,
                  font=self.f_ui, tooltip="Make cards, panels and controls translucent so the sky shows through").pack(
            side="left", padx=(0, 24))
        # "&&" escapes the literal ampersand; a single "&" would be eaten as a Qt mnemonic.
        qt.Switch(fx_row, text="Cursor light && ripples", variable=self.var_cursor_light, command=self.on_appearance,
                  font=self.f_ui, tooltip="Follow the mouse with a soft light and ripple rings on movement or clicks").pack(
            side="left")

        idle_row = qt.Frame(c, fg_color="transparent")
        idle_row.pack(fill="x", padx=14, pady=(2, 4))
        self.var_idle_fade = qt.BoolVar(value=app_cfg["idle_fade"])
        qt.Switch(idle_row, text="Auto-fade interface when the mouse is idle", variable=self.var_idle_fade,
                  command=self.on_appearance, font=self.f_ui,
                  tooltip="Fade the interface away after the chosen mouse-inactivity delay; move the mouse to bring it back").pack(
            side="left", padx=(0, 14))
        qt.Label(idle_row, text="Delay", font=self.f_ui).pack(side="left")
        self.opt_idle_delay = qt.ComboBox(
            idle_row, values=idle_delay_options(app_cfg["idle_fade_seconds"]), width=112,
            command=self.on_appearance, tooltip="Mouse-inactivity delay before the interface fades out")
        self.opt_idle_delay.set(idle_delay_label(app_cfg["idle_fade_seconds"]))
        self.opt_idle_delay.setEnabled(bool(app_cfg["idle_fade"]))
        self.opt_idle_delay.pack(side="left", padx=(6, 0))

        self.lbl_appearance = qt.Label(c, text="", font=self.f_small, text_color=MUTED, anchor="w",
                                       justify="left", wraplength=1000)
        self.lbl_appearance.pack(fill="x", padx=14, pady=(0, 8), anchor="w")

        c = self.card(body, "Performance")
        self.var_np = qt.BoolVar(value=bool(self.cfg["perf"].get("numpy", True)) and HAVE_NUMPY)
        self.var_ap = qt.BoolVar(value=bool(self.cfg["perf"].get("astropy", False)) and HAVE_ASTROPY)
        sw = qt.Switch(c, text="Vectorised CPU math (NumPy SIMD engine)", variable=self.var_np, command=self.on_perf,
                       font=self.f_ui, tooltip="Use NumPy for faster position and score calculations")
        sw.pack(anchor="w", padx=14, pady=(2, 2))
        if not HAVE_NUMPY:
            sw.configure(state="disabled", text="Vectorised CPU math: needs  pip install numpy")
        sw2 = qt.Switch(c, text="High-precision positions (Astropy, optional: Moon to arcsec & refraction)", variable=self.var_ap,
                        command=self.on_perf, font=self.f_ui, tooltip="Use Astropy for higher-precision Moon and planet positions")
        sw2.pack(anchor="w", padx=14, pady=2)
        if not HAVE_ASTROPY:
            sw2.configure(state="disabled", text="High-precision positions: needs  pip install astropy")
        qt.Label(c, text="No GPU is used — arrays are small enough that vectorised CPU math is faster. Turn NumPy off to compare with pure Python.",
                 font=self.f_small, text_color=MUTED, wraplength=1000, justify="left", anchor="w").pack(
            fill="x", padx=14, pady=(0, 4), anchor="w")
        row = qt.Frame(c, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(2, 8))
        self.btn_engine = qt.Button(row, text="Run engine check", width=150, height=30, variant="secondary", font=self.f_ui,
                                    tooltip="Measure how long the position math takes on this PC", command=self.run_engine_check)
        self.btn_engine.pack(side="left", anchor="n")
        self.lbl_engine = qt.Label(row, text="", font=self.f_mono_s, text_color=INFO, justify="left", anchor="w",
                                   wraplength=1000)
        self.lbl_engine.pack(side="left", padx=(14, 0), fill="x", expand=True)

        c = self.card(body, "Data & cache")
        row = qt.Frame(c, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(2, 8))
        self.btn_clear_cache = qt.Button(row, text="Clear cache", width=120, height=30, variant="secondary",
                                         font=self.f_ui, tooltip="Delete the cached forecast (the next refresh fetches fresh data)",
                                         command=self.clear_cache)
        self.btn_clear_cache.pack(side="left")
        self.lbl_cache = qt.Label(row, text="", font=self.f_small, text_color=MUTED, anchor="w",
                                  justify="left", wraplength=700)
        self.lbl_cache.pack(side="left", padx=(12, 0), fill="x", expand=True)
        qt.Label(c, text="Weather and air-quality data come from Open-Meteo; scoring runs locally.",
                 font=self.f_small, text_color=MUTED, wraplength=1000, justify="left", anchor="w").pack(
            fill="x", padx=14, pady=(0, 8), anchor="w")

        c = self.card(body, "How the scores work")
        scores_help = qt.RichTextBox(c, font=self.f_small, fg_color=DEEP,
                                     tooltip="Reference: data sources and how AstroWeather scores the sky")
        scores_help.setFixedHeight(190)
        scores_help.pack(fill="x", padx=12, pady=(0, 10))
        scores_help.setHtml(SCORES_HELP_HTML)
        self.update_live_sky()
        self.update_appearance_status()
        self.update_cache_info()
        if hasattr(self, "lbl_gear"):
            self.lbl_gear.configure(text="Changes are applied when you press Save gear.", text_color=MUTED)

    def update_live_sky(self):
        """Live Sun/Moon/cloud summary under the location controls."""
        lbl = getattr(self, "lbl_live_sky", None)
        if lbl is None:
            return
        loc = (self.cfg or {}).get("location") or {}
        try:
            lat, lon = float(loc["lat"]), float(loc["lon"])
            now = time.time()
            sa = sun_altitude(now, lat, lon)
            mi = moon_info(now, lat, lon)
        except Exception:
            lbl.configure(text="")
            return
        if sa > 0:
            sun_txt = f"Sun {sa:+.0f}° (day)"
        elif sa > -6:
            sun_txt = f"Sun {sa:+.0f}° (civil twilight)"
        elif sa > -12:
            sun_txt = f"Sun {sa:+.0f}° (nautical twilight)"
        elif sa > -18:
            sun_txt = f"Sun {sa:+.0f}° (astronomical twilight)"
        else:
            sun_txt = f"Sun {sa:+.0f}° (night)"
        moon_txt = f"Moon {mi['illum'] * 100:.0f}% {mi['name']}"
        if mi.get("alt", -90.0) > 0:
            moon_txt += f", {mi['alt']:+.0f}° alt"
        else:
            moon_txt += " (below horizon)"
        cloud_txt = ""
        a = getattr(self, "analysis", None)
        if isinstance(a, dict) and isinstance(a.get("hours"), list) and a["hours"]:
            try:
                h = min(a["hours"], key=lambda x: abs(float(x.get("ts", 0.0)) - now))
                cloud = h.get("cloud")
                if cloud is not None:
                    layers = "/".join("-" if h.get(k) is None else f"{h[k]:.0f}" for k in ("low", "mid", "high"))
                    cloud_txt = f"  ·  cloud {cloud:.0f}% (L/M/H {layers})"
            except Exception:
                cloud_txt = ""
        lbl.configure(text=f"Now: {sun_txt}  ·  {moon_txt}{cloud_txt}")

    def update_appearance_status(self):
        lbl = getattr(self, "lbl_appearance", None)
        if lbl is None:
            return
        app = appearance_settings(self.cfg)
        motion = "on" if (app["motion"] and not app["reduce_motion"]) else "still"
        fade = f"on after {idle_delay_label(app['idle_fade_seconds'])}" if app["idle_fade"] else "off"
        lbl.configure(text=(f"Atmosphere {app['atmosphere']}  ·  clouds {'on' if app['clouds'] else 'off'}  ·  "
                             f"stars {'on' if app['stars'] else 'off'}  ·  motion {motion}  ·  "
                             f"transparent {'on' if app['transparent_ui'] else 'off'}  ·  idle fade {fade}  ·  "
                             f"cursor light {'on' if app['cursor_light'] else 'off'}"))

    def update_cache_info(self, note=None):
        lbl = getattr(self, "lbl_cache", None)
        if lbl is None:
            return
        try:
            if os.path.exists(CACHE_PATH):
                size_kb = os.path.getsize(CACHE_PATH) / 1024.0
                when = datetime.fromtimestamp(os.path.getmtime(CACHE_PATH)).strftime("%d %b %H:%M")
                text = f"Forecast cache: {size_kb:.0f} KB, saved {when}."
            else:
                text = "No cached forecast yet."
        except OSError:
            text = "Cache status unavailable."
        if note:
            text = f"{note}  ·  {text}"
        lbl.configure(text=text, text_color=TEXT_BRIGHT if note else MUTED)

    def clear_cache(self):
        try:
            if os.path.exists(CACHE_PATH):
                os.remove(CACHE_PATH)
                self.update_cache_info("Cache cleared")
            else:
                self.update_cache_info("Cache was already empty")
        except OSError as e:
            log_error(f"cache clear failed: {e}")
            self.update_cache_info("Could not clear cache")

    def on_perf(self):
        self.cfg["perf"] = {"numpy": bool(self.var_np.get()), "astropy": bool(self.var_ap.get())}
        apply_perf(self.cfg)
        save_config(self.cfg)
        self.reanalyze()

    def run_engine_check(self):
        self.btn_engine.configure(state="disabled")
        self.lbl_engine.configure(text="measuring...")
        loc = self.cfg["location"]
        elev = (self.analysis or {}).get("elevation") or 0.0

        def work():
            try:
                self.events.put(("engine", engine_check(float(loc["lat"]), float(loc["lon"]), time.time(), elev)))
            except Exception as e:
                log_error(traceback.format_exc())
                self.events.put(("engine", f"check failed: {type(e).__name__}: {e}"))
        threading.Thread(target=work, daemon=True).start()

    def do_search(self):
        name = self.search_entry.get().strip()
        if not name:
            return
        self.geo_status.configure(text="searching...")
        btn = getattr(self, "btn_search", None)
        if btn is not None:
            btn.configure(state="disabled")
        self.geo_req += 1
        threading.Thread(target=self.geo_worker, args=(name, self.geo_req), daemon=True).start()

    def show_geo_results(self, results):
        for w in self.geo_frame.winfo_children():
            w.destroy()
        btn = getattr(self, "btn_search", None)
        if btn is not None:
            btn.configure(state="normal")
        self.geo_status.configure(text="" if results else "no matches")
        for r in results:
            qt.Button(self.geo_frame, text=f"{r['name']}   ({r['lat']:.3f}, {r['lon']:.3f})", anchor="w", font=self.f_ui,
                          variant="secondary", height=30, tooltip="Set this as your observing location",
                          command=lambda r=r: self.set_location(r["name"], r["lat"], r["lon"])).pack(fill="x", pady=2)

    def set_location(self, name, lat, lon):
        self.cfg["location"] = {"name": name, "lat": float(lat), "lon": float(lon)}
        save_config(self.cfg)
        self.ent_lat.delete(0, "end")
        self.ent_lat.insert(0, f"{lat:.4f}")
        self.ent_lon.delete(0, "end")
        self.ent_lon.insert(0, f"{lon:.4f}")
        for w in self.geo_frame.winfo_children():
            w.destroy()
        self.update_location_label()
        self.update_live_sky()
        self.analysis = None
        self.plan, self.plot_set, self.plan_sel = None, [], None
        self.plan_req += 1  # a planner run still in flight belongs to the old place: drop its answer
        self.plan_busy = False
        if "planner" in self.built:  # these widgets exist only after the page was visited
            self.btn_plan.configure(state="normal")
            self.plan_status.configure(text="Local time, format YYYY-MM-DD HH:MM")
            for e in (self.plan_from, self.plan_to):  # old range may be in another timezone
                e.delete(0, "end")
            self.refresh_plan_list()
            self.show_plan_detail()
            self.draw_alt_graph()
        self.clear_tonight()
        if "forecast" in self.built:
            self.hm_labels.delete("all")
            self.hm_data.delete("all")
        self.refresh(force=True)

    def use_coords(self):
        try:
            lat, lon = float(self.ent_lat.get()), float(self.ent_lon.get())
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError
        except ValueError:
            messagebox.showerror("AstroWeather", "Latitude must be -90..90 and longitude -180..180.")
            return
        self.set_location(f"{lat:.3f}, {lon:.3f}", lat, lon)

    def on_bortle(self, value):
        self.cfg["bortle"] = int(value)
        self.sky_set_star_limit(BORTLE_NELM.get(int(value), 5.6))
        save_config(self.cfg)
        self.reanalyze()
        self.update_calcs()

    def on_font_toggle(self):
        self.cfg["system_font"] = bool(self.var_sysfont.get())
        save_config(self.cfg)
        self.apply_font_setting(redraw=True)

    def on_appearance(self, _value=None):
        mode = str(self.opt_atmosphere.get()).strip().lower() if hasattr(self, "opt_atmosphere") else "full"
        if mode not in ("off", "subtle", "full"):
            mode = "full"
        self.cfg["appearance"] = {
            "atmosphere": mode,
            "clouds": bool(self.var_clouds.get()),
            "stars": bool(self.var_stars.get()),
            "motion": bool(self.var_motion.get()),
            "reduce_motion": bool(self.var_reduce_motion.get()),
            "transparent_ui": bool(self.var_transparent.get()) if hasattr(self, "var_transparent") else False,
            "idle_fade": bool(self.var_idle_fade.get()) if hasattr(self, "var_idle_fade") else False,
            "idle_fade_seconds": parse_idle_delay(self.opt_idle_delay.get())
            if hasattr(self, "opt_idle_delay") else 60,
            "cursor_light": bool(self.var_cursor_light.get()) if hasattr(self, "var_cursor_light") else False,
        }
        # Only allow picking a delay while auto-fade is actually switched on.
        if hasattr(self, "opt_idle_delay") and hasattr(self, "var_idle_fade"):
            self.opt_idle_delay.setEnabled(bool(self.var_idle_fade.get()))
        save_config(self.cfg)
        self.update_appearance_status()
        apply = getattr(self, "apply_appearance", None)
        if callable(apply):
            apply()
        else:
            update = getattr(self, "update_sky_gradient", None)
            if callable(update):
                update()

    def on_units(self, _value):
        self.cfg["units"] = {"temp": self.opt_temp.get(), "wind": self.opt_wind.get()}
        save_config(self.cfg)
        if self.analysis:
            a = self.analysis
            a["insights"] = build_insights(a["tonight"], a["moon"], self.cfg, a["combos"], a["offset"])
            self.fill_tonight()
            self.dirty.add("forecast")
            self.flush_dirty()

    def save_gear(self):
        try:
            sc = {"name": self.gear["name"].get().strip() or "Scope",
                  "aperture": float(self.gear["aperture"].get()), "focal_length": float(self.gear["focal_length"].get()),
                  "obstruction_mm": float(self.gear["obstruction_mm"].get() or 0), "mount": self.gear["mount"].get().strip() or "AZ"}
            if (not all(math.isfinite(sc[k]) for k in ("aperture", "focal_length", "obstruction_mm"))
                    or sc["aperture"] <= 0 or sc["focal_length"] <= 0
                    or sc["obstruction_mm"] < 0 or sc["obstruction_mm"] >= sc["aperture"]):
                raise ValueError("aperture / focal length / obstruction out of range")
            eps = []
            for line in self.box_eps.get("1.0", "end").splitlines():
                if line.strip():
                    n, f, a = [p.strip() for p in line.split(",")]
                    eps.append({"name": n, "fl": float(f), "afov": float(a)})
            bls = []
            for line in self.box_bl.get("1.0", "end").splitlines():
                if line.strip():
                    n, f = [p.strip() for p in line.split(",")]
                    bls.append({"name": n, "factor": float(f)})
            if (not eps or any(not math.isfinite(e[k]) or e[k] <= 0 for e in eps for k in ("fl", "afov"))
                    or any(not math.isfinite(b["factor"]) or b["factor"] <= 0 for b in bls)):
                raise ValueError("need at least one eyepiece and only positive numbers")
        except Exception as e:
            lbl = getattr(self, "lbl_gear", None)
            if lbl is not None:
                lbl.configure(text=f"Not saved: {e}", text_color=LEVEL_COLORS["bad"])
            messagebox.showerror("AstroWeather", f"Could not read the gear: {e}\nUse the format  name, number, number")
            return
        self.cfg["scope"], self.cfg["eyepieces"], self.cfg["barlows"] = sc, eps, bls
        save_config(self.cfg)
        lbl = getattr(self, "lbl_gear", None)
        if lbl is not None:
            lbl.configure(text=f"Saved {sc['name']} · {len(eps)} eyepiece(s), {len(bls)} Barlow/reducer(s).",
                          text_color=LEVEL_COLORS["good"])
        self.update_calcs()
        self.reanalyze()
