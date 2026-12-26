"""Settings page: location search, units, performance switches and gear."""
import math
import threading
import time
import traceback
from gui.qt import messagebox

from gui import qt

from astro.numpy_engine import apply_perf, HAVE_NUMPY
from astronomy.scoring import BORTLE_NELM
from config import log_error, save_config
from gui.theme import DEEP, INFO, MUTED
from planner.planner import engine_check, HAVE_ASTROPY
from weather.analysis import build_insights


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
        self.geo_status.pack(fill="x", padx=14, pady=(0, 2))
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

        c = self.card(body, "Sky, units & appearance")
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
                 font=self.f_small, text_color=MUTED, wraplength=1000, justify="left", anchor="w").pack(fill="x", padx=14, pady=(0, 4))
        row = qt.Frame(c, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(2, 8))
        self.btn_engine = qt.Button(row, text="Run engine check", width=150, height=30, variant="secondary", font=self.f_ui,
                                    tooltip="Measure how long the position math takes on this PC", command=self.run_engine_check)
        self.btn_engine.pack(side="left", anchor="n")
        self.lbl_engine = qt.Label(row, text="", font=self.f_mono_s, text_color=INFO, justify="left", anchor="w",
                                   wraplength=1000)
        self.lbl_engine.pack(side="left", padx=(14, 0), fill="x", expand=True)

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
        qt.Button(c, text="Save gear", width=110, height=30, variant="primary", font=self.f_ui,
                  tooltip="Save the telescope, eyepiece and Barlow settings", command=self.save_gear).pack(anchor="w", padx=14, pady=(2, 8))

        c = self.card(body, "How the scores work")
        scores_help = qt.RichTextBox(c, font=self.f_small, fg_color=DEEP,
                                     tooltip="Reference: data sources and how AstroWeather scores the sky")
        scores_help.setFixedHeight(190)
        scores_help.pack(fill="x", padx=12, pady=(0, 10))
        scores_help.setHtml(SCORES_HELP_HTML)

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
            messagebox.showerror("AstroWeather", f"Could not read the gear: {e}\nUse the format  name, number, number")
            return
        self.cfg["scope"], self.cfg["eyepieces"], self.cfg["barlows"] = sc, eps, bls
        save_config(self.cfg)
        self.update_calcs()
        self.reanalyze()
