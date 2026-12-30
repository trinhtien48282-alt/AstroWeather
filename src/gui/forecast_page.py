"""Forecast page: the hour-by-hour heat map and the per-hour detail box."""
from datetime import datetime, timedelta, timezone

from gui import qt

from astronomy.scoring import score_wind, seeing_fwhm
from astro.sky_style import sky_colors
from gui.theme import (BAND_COLORS, BAND_NAMES, CARD, CARD_RADIUS, conv_dtemp, conv_temp, conv_wind, CW, DEEP, fmt_temp, HDR,
                       HEAT_ROWS, INFO, LBLW, MUTED, RH, score_color, TEXT_BRIGHT, text_on)
from mathutil import clamp, piecewise


class ForecastPage:
    """Forecast page: the hour-by-hour heat map and the per-hour detail box."""

    def build_forecast(self, page):
        page.grid_columnconfigure(0, weight=1)
        page.grid_columnconfigure(1, weight=0)
        # Card + detail keep their natural height at the top; trailing space shows the atmosphere backdrop.
        page.grid_rowconfigure(1, weight=0)
        page.grid_rowconfigure(3, weight=1)
        hdr = qt.Frame(page, fg_color="transparent")
        hdr.grid(row=0, column=0, columnspan=2, sticky="ew", padx=18, pady=(2, 4))
        qt.Label(hdr, text="Hour-by-hour (local time). Click a column for full details.   "
                               "Green = good for observing, red = bad.", font=self.f_small, text_color=TEXT_BRIGHT,
                anchor="w", justify="left", wraplength=1000).pack(side="left", fill="x", expand=True)
        wrap = qt.Frame(page, fg_color=CARD, corner_radius=CARD_RADIUS)
        wrap.grid(row=1, column=0, columnspan=2, sticky="new", padx=18, pady=(0, 6))
        wrap.grid_columnconfigure(1, weight=1)
        wrap.grid_rowconfigure(0, weight=0)
        h = HDR + len(HEAT_ROWS) * RH
        self.hm_labels = qt.Canvas(wrap, width=LBLW, height=h, bg=CARD, highlightthickness=0)
        self.hm_labels.setFixedSize(LBLW, h)
        self.hm_labels.grid(row=0, column=0, sticky="n", padx=(8, 0), pady=8)
        self.hm_data = qt.Canvas(wrap, height=h, bg=CARD, highlightthickness=0, xscrollincrement=CW)
        self.hm_data.setMinimumHeight(h)
        self.hm_data.grid(row=0, column=1, sticky="ew", padx=0, pady=8)
        sb = qt.ScrollBar(wrap, orientation="horizontal", command=self.hm_data.xview)
        sb.grid(row=1, column=0, columnspan=2, sticky="ew", padx=8, pady=(0, 8))
        self.hm_data.configure(xscrollcommand=sb.set)
        self.hm_data.bind("<Button-1>", self.on_heat_click)
        self.hm_data.bind("<Motion>", self.on_heat_motion)
        self.hm_data.bind("<Leave>", self.on_heat_leave)
        self.hm_data.bind("<MouseWheel>", lambda e: self.hm_data.xview_scroll(-3 if e.delta > 0 else 3, "units"))
        # Detail readout (left) and a compact selected-hour sky preview (right).
        self.box_detail = qt.TextBox(page, height=155, font=self.f_mono, fg_color=DEEP, state="disabled")
        self.box_detail.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 12))
        self.sky_preview = qt.Canvas(page, width=250, height=155, bg=CARD, highlightthickness=0,
                                     tooltip="Sky preview for the selected hour: real sky gradient, Sun and Moon position, and forecast cloud layers")
        self.sky_preview.setFixedSize(250, 155)
        self.sky_preview.grid(row=2, column=1, sticky="ne", padx=(10, 18), pady=(0, 12))
        qt.Frame(page, fg_color="transparent").grid(row=3, column=0, columnspan=2, sticky="nsew")
        self.sel_col = None
        self.hover_col = None
        self._preview_idx = None
        self.set_text(self.box_detail, "Click an hour above to see every value for it.")
        self.draw_sky_preview(None)

    def cell(self, h, kind):
        u = self.cfg["units"]
        dim = "#20242e"
        if kind == "band":
            return "", BAND_COLORS[h["dark"]]
        if kind == "moon":
            if h["moon_alt"] <= 0:
                return "", "#141826"
            k = clamp(h["moon_illum"], 0, 1)
            col = "#%02x%02x%02x" % (int(42 + 190 * k), int(53 + 175 * k), int(80 + 112 * k))
            return f"{h['moon_alt']:.0f}", col
        if kind == "cloud":
            return f"{h['cloud']:.0f}", score_color(100 - h["cloud"])
        if kind in ("low", "mid", "high"):
            v = h[kind]
            return ("", dim) if v is None else (f"{v:.0f}", score_color(100 - v))
        if kind == "rain":
            return f"{h['pp']:.0f}", score_color(piecewise(h["pp"], [(0, 100), (10, 95), (30, 60), (60, 20), (100, 0)]))
        if kind == "trans":
            return f"{h['sc_trans']:.0f}", score_color(h["sc_trans"])
        if kind == "seeing":
            return f"{seeing_fwhm(h['sc_seeing']):.1f}\"", score_color(h["sc_seeing"])
        if kind == "wind":
            return f"{conv_wind(h['wind'], u):.0f}", score_color(score_wind(h["wind"], 0))
        if kind == "gust":
            return f"{conv_wind(h['gust'], u):.0f}", score_color(piecewise(h["gust"], [(0, 100), (15, 100), (30, 60), (50, 20), (70, 0)]))
        if kind == "rh":
            return ("", dim) if h["rh"] is None else (f"{h['rh']:.0f}", score_color(piecewise(h["rh"], [(0, 100), (60, 100), (80, 70), (90, 40), (100, 15)])))
        if kind == "dew":
            return ("", dim) if h["spread"] is None else (f"{conv_dtemp(h['spread'], u):.1f}", score_color(h["sc_dew"]))
        if kind == "temp":
            return f"{h['temp'] * 9 / 5 + 32:.0f}" if u.get("temp") == "F" else f"{h['temp']:.0f}", "#2b3a55"
        if kind == "dso":
            return ("-", dim) if h["sun_alt"] >= -12 else (f"{h['dso']:.0f}", score_color(h["dso"]))
        if kind == "planet":
            return ("-", dim) if h["sun_alt"] >= -6 else (f"{h['planet']:.0f}", score_color(h["planet"]))
        return "", dim

    def draw_heatmap(self):
        lc, dc = self.hm_labels, self.hm_data
        lc.delete("all")
        dc.delete("all")
        a = self.analysis
        if not a:
            self.draw_sky_preview(None)
            return
        hours, off = a["hours"], a["offset"]
        tz = timezone(timedelta(seconds=off))
        n = len(hours)
        total_h = HDR + len(HEAT_ROWS) * RH
        dc.configure(scrollregion=(0, 0, n * CW, total_h))
        # Score-colour legend in the header of the fixed row-label strip.
        lc.create_text(6, 10, text="Score", anchor="w", fill="#8fa3c8", font=("Segoe UI", 8))
        for k, score in enumerate((0, 25, 50, 75, 100)):
            x0 = 44 + k * 11
            lc.create_rectangle(x0, 5, x0 + 9, 15, fill=score_color(score), outline="")
        lc.create_text(6, 28, text="low  \u2192  high", anchor="w", fill="#6b7390", font=("Segoe UI", 7))
        for i, h in enumerate(hours):
            x = i * CW
            dt = datetime.fromtimestamp(h["ts"], tz)
            dc.create_text(x + CW / 2, HDR - 12, text=f"{dt.hour:02d}", fill="#cfd6e4", font=("Segoe UI", 9))
            if dt.hour == 0 or i == 0:
                dc.create_text(x + 3, 11, text=dt.strftime("%a %d %b"), anchor="w", fill="#8fa3c8", font=("Segoe UI", 9, "bold"))
        for r, (label, kind) in enumerate(HEAT_ROWS):
            y = HDR + r * RH
            bold = kind in ("dso", "planet")
            lc.create_text(6, y + RH / 2, text=label, anchor="w", fill="#e4e8f0" if bold else "#b9c0cf",
                           font=("Segoe UI", 9, "bold" if bold else "normal"))
            for i, h in enumerate(hours):
                text, color = self.cell(h, kind)
                x = i * CW
                dc.create_rectangle(x + 1, y + 1, x + CW - 1, y + RH - 1, fill=color, outline="")
                if text:
                    dc.create_text(x + CW / 2, y + RH / 2, text=text, fill=text_on(color), font=("Segoe UI", 8))
        # Day separators and subtle group rules keep the dense grid readable.
        for i, h in enumerate(hours):
            dt = datetime.fromtimestamp(h["ts"], tz)
            if i > 0 and dt.hour == 0:
                x = i * CW
                dc.create_line(x, HDR - 4, x, total_h - 1, fill="#3a4a6b", width=1)
        for r in (2, 7, 14):
            y = HDR + r * RH
            if 0 < r < len(HEAT_ROWS):
                dc.create_line(0, y, n * CW, y, fill="#2e3a57")
        now_i = max([i for i, h in enumerate(hours) if h["ts"] <= a["now"]] or [0])
        dc.create_rectangle(now_i * CW, HDR - 2, (now_i + 1) * CW, total_h, outline="#5ec8ff", width=2)
        dc.xview_moveto(max(0, (now_i - 1) * CW) / float(max(1, n * CW)))
        self.sel_col = None
        self.hover_col = None
        self.draw_sky_preview(hours[min(now_i, n - 1)], now_i)

    def _mix_hex(self, a, b, t):
        """Blend two '#rrggbb' colours (t=0 -> a, t=1 -> b)."""
        t = clamp(t)
        try:
            ca = [int(a[j:j + 2], 16) for j in (1, 3, 5)]
            cb = [int(b[j:j + 2], 16) for j in (1, 3, 5)]
        except (TypeError, ValueError):
            return b
        return "#%02x%02x%02x" % tuple(int(round(ca[k] + (cb[k] - ca[k]) * t)) for k in range(3))

    def draw_sky_preview(self, h, idx=None):
        """Compact sky preview card for the selected forecast hour (gradient, Sun/Moon, cloud layers)."""
        c = getattr(self, "sky_preview", None)
        if c is None:
            return
        c.delete("all")
        W, H = 250, 155
        if h is None or not isinstance(self.analysis, dict):
            c.create_text(W / 2, H / 2, text="Select an hour to preview\nthe sky and cloud layers.",
                          fill=MUTED, font=("Segoe UI", 9), justify="center")
            return
        self._preview_idx = idx
        off = self.analysis.get("offset", 0)
        tz = timezone(timedelta(seconds=off))
        dt = datetime.fromtimestamp(h["ts"], tz)
        sky_h = 86
        stops = sky_colors(h["sun_alt"], 8)
        colors = ["#%02x%02x%02x" % rgb for rgb in stops]
        for i, col in enumerate(colors):
            y0 = sky_h * i / len(colors)
            y1 = sky_h * (i + 1) / len(colors)
            c.create_rectangle(0, y0, W, y1 + 0.5, fill=col, outline="")
        # Horizon haze / glow strip.
        horizon = self._mix_hex(colors[-1], "#ffffff", 0.10)
        c.create_rectangle(0, sky_h - 6, W, sky_h, fill=horizon, outline="")
        c.create_rectangle(0, 0, W, 19, fill="#0b1220", outline="")
        c.create_text(8, 10, text=f"{dt:%a %d %b %H:%M}  \u00b7  {BAND_NAMES[h['dark']]}", anchor="w",
                      fill="#e8eefc", font=("Segoe UI", 8, "bold"))
        # Sun and Moon markers positioned by real altitude.
        sun_alt = h.get("sun_alt", -90.0)
        if sun_alt > -18.0:
            sx = W * 0.80
            sy = sky_h - 8 - clamp((sun_alt + 18.0) / 108.0) * 50.0
            col = "#ffd34a" if sun_alt > -0.8 else "#ff9d70"
            r = 7 if sun_alt > -0.8 else 5
            c.create_oval(sx - r - 3, sy - r - 3, sx + r + 3, sy + r + 3,
                          fill=self._mix_hex(colors[3], col, 0.25), outline="")
            c.create_oval(sx - r, sy - r, sx + r, sy + r, fill=col, outline="")
            c.create_text(W - 7, sky_h - 13, text=f"Sun {sun_alt:+.0f}\u00b0", anchor="e", fill="#ffe7ae", font=("Segoe UI", 7, "bold"))
        if (h.get("moon_alt") or -90) > 0:
            mx = W * 0.28
            my = sky_h - 8 - clamp(h["moon_alt"] / 90.0) * 50.0
            lit = clamp(h.get("moon_illum") or 0.0)
            mcol = self._mix_hex("#3b4050", "#f4ecc8", 0.35 + 0.65 * lit)
            c.create_oval(mx - 7, my - 7, mx + 7, my + 7, fill=self._mix_hex(colors[3], mcol, 0.22), outline="")
            c.create_oval(mx - 5, my - 5, mx + 5, my + 5, fill=mcol, outline="")
            c.create_text(mx - 12, my, text=f"Moon {h['moon_alt']:.0f}\u00b0", anchor="e", fill="#efe8c8", font=("Segoe UI", 7, "bold"))
        # Cloud layer bars.
        c.create_rectangle(0, sky_h, W, H, fill="#10182a", outline="")
        c.create_text(8, sky_h + 9, text="Cloud layers", anchor="w", fill=INFO, font=("Segoe UI", 8, "bold"))
        rows = (("Total", h.get("cloud")), ("Low", h.get("low")), ("Mid", h.get("mid")), ("High", h.get("high")))
        bar_x0, bar_x1 = 48, W - 38
        for k, (label, val) in enumerate(rows):
            y = sky_h + 20 + k * 11
            c.create_text(8, y, text=label, anchor="w", fill="#b9c6e0", font=("Segoe UI", 8))
            c.create_rectangle(bar_x0, y - 3, bar_x1, y + 3, fill="#1b2438", outline="")
            if val is None:
                c.create_text(W - 8, y, text="-", anchor="e", fill=MUTED, font=("Segoe UI", 8))
                continue
            pct = clamp(float(val), 0.0, 100.0)
            fill = score_color(100.0 - pct)
            if pct > 0:
                c.create_rectangle(bar_x0, y - 3, bar_x0 + (bar_x1 - bar_x0) * pct / 100.0, y + 3, fill=fill, outline="")
            c.create_text(W - 8, y, text=f"{pct:.0f}%", anchor="e", fill=fill, font=("Segoe UI", 8, "bold"))

    def on_heat_motion(self, event):
        a = self.analysis
        if not a or not a.get("hours"):
            return
        i = int(event.x // CW)
        n = len(a["hours"])
        if i < 0 or i >= n:
            self.on_heat_leave(event)
            return
        if getattr(self, "hover_col", None) == i:
            return
        self.hover_col = i
        dc = self.hm_data
        dc.delete("hover")
        total_h = HDR + len(HEAT_ROWS) * RH
        dc.create_rectangle(i * CW + 1, HDR - 2, (i + 1) * CW - 1, total_h - 1,
                            outline="#8fa3c8", width=1, tags="hover")

    def on_heat_leave(self, _event):
        self.hover_col = None
        c = getattr(self, "hm_data", None)
        if c is not None:
            c.delete("hover")

    def on_heat_click(self, event):
        a = self.analysis
        if not a:
            return
        i = int(event.x // CW)
        if 0 <= i < len(a["hours"]):
            self.select_col(i)

    def select_col(self, i):
        a, u = self.analysis, self.cfg["units"]
        dc = self.hm_data
        dc.delete("sel")
        total_h = HDR + len(HEAT_ROWS) * RH
        dc.create_rectangle(i * CW, 0, (i + 1) * CW, total_h, outline="#ffffff", width=2, tags="sel")
        h = a["hours"][i]
        self.sel_col = i
        tz = timezone(timedelta(seconds=a["offset"]))
        dt = datetime.fromtimestamp(h["ts"], tz)
        wu = u.get("wind", "km/h")
        lo = h["low"] if h["low"] is not None else "-"
        mi = h["mid"] if h["mid"] is not None else "-"
        hi = h["high"] if h["high"] is not None else "-"
        rh_txt = "-" if h["rh"] is None else round(h["rh"])
        vis_txt = ("%.0f km" % h["vis_km"]) if h["vis_km"] is not None else "-"
        aod_txt = ("%.2f" % h["aod"]) if h["aod"] is not None else "-"
        pm_txt = ("%.0f" % h["pm25"]) if h["pm25"] is not None else "-"
        jet_txt = ("%.0f m/s" % h["jet"]) if h["jet"] is not None else "n/a"
        cape_txt = ("%.0f" % h["cape"]) if h["cape"] is not None else "-"
        dew_txt = ("%.1f deg" % conv_temp(h["dew"], u)) if h["dew"] is not None else "-"
        spread_txt = ("%.1f" % conv_dtemp(h["spread"], u)) if h["spread"] is not None else "-"
        press_txt = ("%.0f hPa" % h["press"]) if h["press"] else "-"
        wdir_txt = (f", from {h['wdir']:.0f} deg" if h["wdir"] is not None else "")
        lines = [
            f"TIME & SKY   {dt:%A %d %b, %H:%M} local     {BAND_NAMES[h['dark']]} (sun {h['sun_alt']:+.0f} deg)",
            f"  Moon {h['moon_alt']:+.0f} deg up, {h['moon_illum'] * 100:.0f}% lit",
            f"Clouds & rain   total {h['cloud']:.0f}%   low {lo}   mid {mi}   high {hi}",
            f"  rain chance {h['pp']:.0f}%   precipitation {h['precip']:.1f} mm",
            f"AIR   transparency {h['sc_trans']:.0f}/100   humidity {rh_txt}   visibility {vis_txt}   "
            f"aerosol depth {aod_txt}   PM2.5 {pm_txt}",
            f"SEEING   about {seeing_fwhm(h['sc_seeing']):.1f} arcsec ({h['sc_seeing']:.0f}/100)   jet stream "
            f"{jet_txt}   CAPE {cape_txt}   temp change {h['dtdt']:+.1f} deg/h",
            f"WIND   {conv_wind(h['wind'], u):.0f} {wu}, gusts {conv_wind(h['gust'], u):.0f} {wu}{wdir_txt}",
            f"DEW & PRESSURE   temp {fmt_temp(h['temp'], u)}, dew point {dew_txt}, margin {spread_txt} deg   pressure {press_txt}",
            f"Scores   deep-sky {h['dso']:.0f}   planetary {h['planet']:.0f}   (moon {h['sc_moon']:.0f}, wind {h['sc_wind']:.0f}, dew {h['sc_dew']:.0f})",
        ]
        self.set_text(self.box_detail, "\n".join(lines))
        self.draw_sky_preview(h, i)
        grad = getattr(self, "update_sky_gradient", None)
        if callable(grad):
            grad()
