"""Tonight page: score gauges, best window, stat cards, insights and tables."""
from datetime import datetime, timedelta, timezone
import html
import time

from gui import qt

from astro.catalog import KIND_NAMES
from astro.sun_moon import sun_altitude
from astronomy.optics import fmt_angle
from astronomy.scoring import score_dew, score_wind, seeing_label, verdict
from gui.theme import (CARD, conv_dtemp, conv_wind, DEEP, fmt_temp, INFO, LEVEL_COLORS, MUTED, score_color,
                       SUB_CARD, SUB_CARD_RADIUS, TEXT)
from mathutil import clamp
from weather.analysis import fmt_clock


class TonightPage:
    """Tonight page: score gauges, best window, stat cards, insights and tables."""

    def build_tonight(self, page):
        self.tonight_page = page
        self._tonight_grad = None
        page.setObjectName("aw_tonight_page")
        page.setAttribute(qt.Qt.WidgetAttribute.WA_StyledBackground, True)
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(0, weight=1)
        body = qt.ScrollableFrame(page, fg_color="transparent")
        body.setStyleSheet("QScrollArea{background:transparent;border:none;}")
        body.viewport().setAutoFillBackground(False)
        body.content.setAutoFillBackground(False)
        body.grid(row=0, column=0, sticky="nsew", padx=14, pady=(0, 10))

        top = self.card(body)
        top_inner = qt.Frame(top, fg_color="transparent")
        top_inner.pack(fill="x", padx=12, pady=10)
        top_inner.grid_columnconfigure(2, weight=1)

        self.g_dso = qt.Canvas(top_inner, width=188, height=162, bg=CARD, highlightthickness=0)
        self.g_dso.setFixedSize(188, 162)
        self.g_dso.grid(row=0, column=0, rowspan=2, sticky="", padx=(0, 6))
        self.g_pl = qt.Canvas(top_inner, width=188, height=162, bg=CARD, highlightthickness=0)
        self.g_pl.setFixedSize(188, 162)
        self.g_pl.grid(row=0, column=1, rowspan=2, sticky="", padx=(0, 14))
        self.lbl_status_hero = qt.Label(top, text="", font=self.f_small, text_color=INFO, anchor="w",
                                        justify="left", wraplength=1000, tooltip="Current Nautical/astronomical night status")
        self.lbl_status_hero.pack(fill="x", padx=14, pady=(0, 2), anchor="w")

        right = qt.Frame(top_inner, fg_color="transparent")
        right.grid(row=0, column=2, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)

        hdr_row = qt.Frame(right, fg_color="transparent")
        hdr_row.pack(fill="x", pady=(0, 2))
        qt.Label(hdr_row, text="Best window: ", font=self.f_small, text_color=MUTED).pack(side="left", anchor="s", pady=(0, 2))
        self.lbl_best = qt.Label(hdr_row, text="-", font=self.f_h2, anchor="w")
        self.lbl_best.pack(side="left")
        self.lbl_best_sub = qt.Label(right, text="", font=self.f_small, text_color=INFO, anchor="w",
                                     justify="left", wraplength=1000)
        self.lbl_best_sub.pack(fill="x", pady=(0, 2), anchor="w")
        self.lbl_dark = qt.Label(right, text="", font=self.f_small, text_color=INFO, justify="left", anchor="w",
                                 wraplength=1000)
        self.lbl_dark.pack(fill="x", pady=(0, 6), anchor="w")

        stats_grid = qt.Frame(right, fg_color="transparent")
        stats_grid.pack(fill="x")
        self.stat = {}
        names = [("cloud", "Clouds"), ("trans", "Transparency"), ("seeing", "Seeing (est.)"),
                 ("wind", "Wind / gusts"), ("dew", "Dew risk"), ("temp", "Temperature"),
                 ("moon", "Moon"), ("rain", "Rain chance"), ("jet", "Jet stream")]
        for i, (key, title) in enumerate(names):
            stats_grid.grid_columnconfigure(i % 3, weight=1, uniform="st")
            c = qt.Frame(stats_grid, fg_color=SUB_CARD, corner_radius=SUB_CARD_RADIUS)
            c.grid(row=i // 3, column=i % 3, sticky="nsew", padx=3, pady=2)
            qt.Label(c, text=title, font=self.f_small, text_color=MUTED).pack(anchor="w", padx=8, pady=(3, 0))
            val_row = qt.Frame(c, fg_color="transparent")
            val_row.pack(fill="x", padx=8, pady=(0, 3))
            v = qt.Label(val_row, text="-", font=self.f_h2, anchor="w")
            v.pack(side="left")
            s = qt.Label(val_row, text="", font=self.f_small, text_color=INFO, anchor="w")
            s.pack(side="left", padx=(6, 0))
            self.stat[key] = (v, s)

        tl_card = self.card(body, "Night timeline")
        self.timeline_canvas = qt.Canvas(tl_card, width=800, height=104, bg=CARD, highlightthickness=0,
                                         tooltip="Tonight from sunset to sunrise: darkness, best window, Moon events and now")
        self.timeline_canvas.setMinimumHeight(104)
        self.timeline_canvas.pack(fill="x", padx=12, pady=(0, 10))
        self.timeline_canvas.bind("<Configure>", lambda _e: self.draw_timeline())

        c = self.card(body, "What to know tonight")
        self.ins_lbl = qt.Label(c, text="", font=self.f_ui, justify="left", anchor="w", wraplength=1000)
        self.ins_lbl.setTextFormat(qt.Qt.TextFormat.RichText)
        self.ins_lbl.setWordWrap(True)
        self.ins_lbl.pack(fill="x", padx=14, pady=(0, 8), anchor="w")
        c = self.card(body)
        self.adv_open = False
        self.btn_adv = qt.Button(c, text="Advanced: hourly weather data  [show]", anchor="w", height=30, font=self.f_ui,
                                 variant="ghost", tooltip="Show or hide the hour-by-hour weather table for tonight",
                                 command=self.toggle_adv)
        self.btn_adv.pack(fill="x", padx=8, pady=4)
        self.box_adv = qt.TextBox(c, height=260, font=self.f_mono, fg_color=DEEP, state="disabled", wrap="none",
                                  tooltip="Hour-by-hour weather values for tonight's forecast window")
        c = self.card(body, "Sun, Moon and planets tonight")
        self.box_planets = qt.TextBox(c, height=215, font=self.f_mono, fg_color=DEEP, state="disabled", wrap="none",
                                      tooltip="Planet positions and Moon phases for tonight")
        self.box_planets.pack(fill="x", padx=12, pady=(0, 10))
        c = self.card(body, "Top targets for your scope")
        self.lbl_targets = qt.Label(c, text="", font=self.f_small, text_color=MUTED, anchor="w",
                                    justify="left", wraplength=1000)
        self.lbl_targets.pack(fill="x", padx=14, anchor="w")
        self.box_targets = qt.TextBox(c, height=270, font=self.f_mono, fg_color=DEEP, state="disabled", wrap="none",
                                      tooltip="Targets ranked for your telescope tonight")
        self.box_targets.pack(fill="x", padx=12, pady=(2, 10))
        self.draw_gauge(self.g_dso, None, "Deep-sky score")
        self.draw_gauge(self.g_pl, None, "Planetary score")
        self.lbl_status_hero.configure(text="")
        self.update_tonight_gradient()
        self.draw_timeline()

    def update_tonight_gradient(self, ts=None):
        self.update_sky_gradient(ts)

    def draw_timeline(self):
        """Night timeline strip: sunset -> twilight -> astronomical dark -> best window -> dawn -> sunrise."""
        c = getattr(self, "timeline_canvas", None)
        if c is None:
            return
        c.delete("all")
        W, H = c.winfo_width(), c.winfo_height()
        if W < 200 or H < 60:
            W, H = 800, 104
        a = getattr(self, "analysis", None)
        if not isinstance(a, dict) or not a.get("tonight"):
            c.create_text(W / 2, H / 2, text="Timeline appears when the forecast loads.",
                          fill="#6b7390", font=("Segoe UI", 9))
            return
        tn = a.get("tonight") or {}
        win = tn.get("win") or {}
        off = a.get("offset", 0)
        t0, t1 = win.get("start"), win.get("end")
        if t0 is None or t1 is None or t1 <= t0:
            c.create_text(W / 2, H / 2, text="No night window available for this location.",
                          fill="#6b7390", font=("Segoe UI", 9))
            return
        L, R = 22, 22
        bar_y0, bar_y1 = 30, 54
        span = float(t1 - t0)

        def X(t):
            return L + max(0.0, min(1.0, (float(t) - t0) / span)) * (W - L - R)

        # Background bar + twilight -> night -> twilight segments
        c.create_rectangle(L, bar_y0, W - R, bar_y1, fill="#121a2c", outline="#26324a")
        dusk, dawn = win.get("dusk"), win.get("dawn")
        if dusk and dawn and t0 < dusk < dawn < t1:
            twilight_stops = [(t0, dusk, ["#7d5a7a", "#4a3f7a", "#2a2c5e", "#1b2146"]),
                              (dusk, dawn, ["#121a34", "#0d1428", "#0b1224"]),
                              (dawn, t1, ["#1b2146", "#2a2c5e", "#4a3f7a", "#7d5a7a"])]
            for s0, s1, cols in twilight_stops:
                x0, x1 = X(s0), X(s1)
                for i, col in enumerate(cols):
                    xa = x0 + (x1 - x0) * i / len(cols)
                    xb = x0 + (x1 - x0) * (i + 1) / len(cols)
                    c.create_rectangle(xa, bar_y0 + 1, xb, bar_y1 - 1, fill=col, outline="")
            for mark in (dusk, dawn):
                c.create_line(X(mark), bar_y0 - 3, X(mark), bar_y1 + 3, fill="#8fa3c8", width=1)
        else:
            c.create_rectangle(L + 1, bar_y0 + 1, W - R - 1, bar_y1 - 1, fill="#10182e", outline="")
            c.create_text(W / 2, (bar_y0 + bar_y1) / 2, text="no astronomical darkness", fill="#8fa3c8",
                          font=("Segoe UI", 8))
        best = tn.get("best")
        if best and len(best) == 3:
            _avg, b0, b1 = best
            bx0, bx1 = max(X(b0), L), min(X(b1), W - R)
            if bx1 > bx0:
                c.create_rectangle(bx0, bar_y0 - 3, bx1, bar_y1 + 3, fill="#1f4d3a", outline="#4cc38a", width=2)
                c.create_text((bx0 + bx1) / 2, bar_y0 - 12, text="best 2 h", fill="#8fe0b4",
                              font=("Segoe UI", 8, "bold"))
        now = a.get("now") or time.time()
        if t0 <= now <= t1:
            nx = X(now)
            c.create_line(nx, bar_y0 - 8, nx, bar_y1 + 8, fill="#5ec8ff", width=2)
            c.create_text(nx, bar_y1 + 16, text="now", fill="#5ec8ff", font=("Segoe UI", 8, "bold"))

        # Labels under the bar
        left_txt = f"Sunset {fmt_clock(t0, off)}"
        right_txt = f"Sunrise {fmt_clock(t1, off)}"
        c.create_text(L, H - 8, text=left_txt, anchor="w", fill="#b9c0cf", font=("Segoe UI", 9))
        c.create_text(W - R, H - 8, text=right_txt, anchor="e", fill="#b9c0cf", font=("Segoe UI", 9))
        if dusk and dawn:
            c.create_text(W / 2, H - 8, text=f"Astronomical dark {fmt_clock(dusk, off)}–{fmt_clock(dawn, off)}",
                          fill="#a9b8d6", font=("Segoe UI", 9))

        # Moon rise/set markers near the bar
        evs = ((a.get("moon") or {}).get("events") or [])
        evs = [(k, t) for k, t in evs if t0 - 1800 <= t <= t1 + 1800]
        for i, (kind, t) in enumerate(evs[:4]):
            ex = X(t)
            ey = bar_y1 + 9 + (i % 2) * 12
            c.create_oval(ex - 3, bar_y0 - 3, ex + 3, bar_y0 + 3, fill="#ece6c8", outline="")
            label = f"Moon {'rise' if kind == 'rise' else 'set'} {fmt_clock(t, off)}"
            anchor = "w" if ex < W * 0.78 else "e"
            c.create_text(ex + (5 if anchor == "w" else -5), ey, text=label, anchor=anchor,
                          fill="#d8d2a8", font=("Segoe UI", 8))

    def draw_gauge(self, c, score, title):
        c.delete("all")
        w, h = c.width(), c.height()

        # Keep the original geometry until the widget has a usable size.
        if w < 60 or h < 60:
            w, h = 230, 200

        title_h = 20
        r = max(20.0, min(w / 2 - 14, (h - title_h) / 2 - 14))
        k = r / 76.0
        cx = w / 2
        cy = (h - title_h) / 2 + 8 * k

        def font(size, bold=False):
            result = ("Segoe UI", max(7, round(size * k)))
            return result + (("bold",) if bold else ())

        stroke = max(6, round(14 * k))
        bounds = (cx - r, cy - r, cx + r, cy + r)

        c.create_arc(
            *bounds, start=225, extent=-270, style="arc",
            width=stroke, outline="#2a2e36"
        )

        word, face = verdict(score)

        if score is not None:
            c.create_arc(
                *bounds, start=225,
                extent=-270 * clamp(score) / 100.0,
                style="arc", width=stroke,
                outline=score_color(score)
            )
            c.create_text(
                cx, cy - 8 * k, text=f"{score:.0f}",
                fill="#ffffff", font=font(36, True)
            )
        else:
            c.create_text(
                cx, cy - 8 * k, text="--",
                fill="#777777", font=font(36, True)
            )

        c.create_text(
            cx, cy + 32 * k, text=word,
            fill=TEXT, font=font(12, True)
        )
        c.create_text(
            cx, cy + 52 * k, text=face,
            fill=INFO, font=font(11)
        )
        c.create_text(
            cx, h - 10, text=title,
            fill=MUTED, font=("Segoe UI", 10)
        )


    def clear_tonight(self):
        self.update_tonight_gradient()
        self.draw_gauge(self.g_dso, None, "Deep-sky score")
        self.draw_gauge(self.g_pl, None, "Planetary score")
        self.lbl_best.configure(text="-")
        self.lbl_best_sub.configure(text="")
        self.lbl_dark.configure(text="")
        for v, s in self.stat.values():
            v.configure(text="-", text_color="#ffffff")
            s.configure(text="")
        if hasattr(self, "lbl_status_hero"):
            self.lbl_status_hero.configure(text="")
        self.draw_timeline()
        self.ins_lbl.setText("")
        self.lbl_targets.configure(text="")
        self.set_text(self.box_planets, "")
        self.set_text(self.box_targets, "")
        self.set_text(self.box_adv, "")
        live = getattr(self, "update_live_sky", None)
        if callable(live):
            live()

    def fill_tonight(self):
        self.update_tonight_gradient()
        a, u, off = self.analysis, self.cfg["units"], self.analysis["offset"]
        tn, win = a["tonight"], a["tonight"]["win"]
        self.draw_gauge(self.g_dso, tn["dso"], "Deep-sky score")
        self.draw_gauge(self.g_pl, tn["planet"], "Planetary score")
        if tn["best"]:
            avg, t0, t1 = tn["best"]
            self.lbl_best.configure(text=f"{fmt_clock(t0, off)} - {fmt_clock(t1, off)}")
            self.lbl_best_sub.configure(text=f"average deep-sky score {avg:.0f}/100 in the best 2-hour block")
        else:
            self.lbl_best.configure(text="none left")
            self.lbl_best_sub.configure(text="no dark hours remain in the forecast window")
        # Compact contextual status line in the hero card (driven by the real forecast window).
        status = getattr(self, "lbl_status_hero", None)
        if status is not None:
            if tn.get("best") and tn.get("dark"):
                avg, b0, b1 = tn["best"]
                status.configure(
                    text=f"Dark window {fmt_clock(win['start'], off)}\u2013{fmt_clock(win['end'], off)}  \u00b7  "
                         f"best block {fmt_clock(b0, off)}\u2013{fmt_clock(b1, off)} ({avg:.0f}/100)  \u00b7  "
                         f"mean cloud {tn.get('cloud', 0) or 0:.0f}%",
                    text_color=INFO)
            elif tn.get("dark"):
                status.configure(text=f"Dark window {fmt_clock(win['start'], off)}\u2013{fmt_clock(win['end'], off)}  \u00b7  "
                                      f"mean cloud {tn.get('cloud', 0) or 0:.0f}%", text_color=INFO)
            else:
                status.configure(text="No astronomical darkness in tonight's forecast window.", text_color=INFO)
        dusk = fmt_clock(win["dusk"], off) if win.get("dusk") else "-"
        dawn = fmt_clock(win["dawn"], off) if win.get("dawn") else "-"
        self.lbl_dark.configure(text=f"Sunset {fmt_clock(win['start'], off)}  ·  Astronomical dark {dusk}–{dawn}  ·  Sunrise {fmt_clock(win['end'], off)}")

        def setv(key, big, sub, score=None):
            v, s = self.stat[key]
            v.configure(text=big, text_color=score_color(score) if score is not None else "#ffffff")
            s.configure(text=sub)

        if not tn["dark"]:
            for k in self.stat:
                setv(k, "-", "no dark hrs")
        else:
            setv("cloud", f"{tn['cloud']:.0f}%", "sun < -12°", 100 - tn["cloud"])
            setv("trans", f"{tn['trans']:.0f}/100", f"RH {tn['rh']:.0f}%" if tn["rh"] is not None else "", tn["trans"])
            setv("seeing", seeing_label(tn["seeing"]), f"{tn['fwhm']:.1f}\" ({tn['seeing']:.0f})", tn["seeing"])
            unit = u.get("wind", "km/h")
            setv("wind", f"{conv_wind(tn['wind'], u):.0f} {unit}", f"gust {conv_wind(tn['gust'], u):.0f}", score_wind(tn["wind"], tn["gust"]))
            sp = tn["spread"]
            if sp is None:
                setv("dew", "-", "")
            else:
                label = "high" if sp < 1.5 else "moderate" if sp < 3 else "low"
                setv("dew", label, f"+{conv_dtemp(sp, u):.1f}° spread", score_dew(sp))
            setv("temp", f"{fmt_temp(tn['tmin'], u)}–{fmt_temp(tn['tmax'], u)}", "dark hrs")
            setv("rain", f"{tn['pp']:.0f}%", "max tonight", 100 - tn["pp"])
            setv("jet", f"{tn['jet']:.0f} m/s" if tn["jet"] is not None else "n/a",
                 "250–300 hPa" if tn["jet"] is not None else "unavailable")
        m = a["moon"]["mid"]
        evs = []
        for kind, ts in a["moon"]["events"]:
            if win["start"] - 3600 <= ts <= win["end"] + 3600:
                evs.append(f"{'rise' if kind == 'rise' else 'set'} {fmt_clock(ts, off)}")
        v, s = self.stat["moon"]
        v.configure(text=f"{m['illum'] * 100:.0f}%", text_color="#ffffff")
        short_ev = (" · " + ", ".join(evs)) if evs else ""
        s.configure(text=m["name"] + short_ev)

        rows_html = []
        icons = {"good": "&#10003;", "info": "&bull;", "warn": "!", "bad": "&#10007;"}
        for level, text in a["insights"]:
            col = LEVEL_COLORS.get(level, LEVEL_COLORS["info"])
            rows_html.append(
                f'<tr><td width="18" valign="top" style="color:{col};padding:1px 0;">{icons.get(level, "&bull;")}</td>'
                f'<td style="color:{col};padding:1px 0;">{html.escape(text)}</td></tr>'
            )
        self.ins_lbl.setText(f'<table align="left" cellspacing="0" cellpadding="0" style="width:100%;">{"".join(rows_html)}</table>')

        mn = a["moon"]
        lines = [f"{'Body':<9}{'Mag':>6}{'Size':>10}{'Phase':>8}{'Elong':>8}   {'Best alt':>8}  {'at':<6}  Visible (alt>10, dark)"]
        for p in a["planets"]:
            el = f"{p['elong']:+.0f}" if p["elong"] is not None else "-"
            vis = f"{fmt_clock(p['vis'][0], off)} - {fmt_clock(p['vis'][1], off)}" if p["vis"] else "not up tonight"
            lines.append(f"{p['name']:<9}{p['mag']:>6.1f}{fmt_angle(p['diam']):>10}{p['phase'] * 100:>7.0f}%{el:>8}   "
                         f"{p['best_alt']:>7.0f}d  {fmt_clock(p['best_ts'], off):<6}  {vis}")
        nn, nf = mn["next_new"], mn["next_full"]
        lines.append("")
        lines.append("Next new Moon: " + (datetime.fromtimestamp(nn, timezone(timedelta(seconds=off))).strftime("%a %d %b %H:%M") if nn else "-")
                     + "    Next full Moon: " + (datetime.fromtimestamp(nf, timezone(timedelta(seconds=off))).strftime("%a %d %b %H:%M") if nf else "-"))
        lines.append("Elong = degrees from the Sun (+ east/evening, - west/morning). Never point a telescope at the Sun without a certified solar filter.")
        self.set_text(self.box_planets, "\n".join(lines))
        self.fill_advanced()
        self.fill_targets()
        self.draw_timeline()

    def toggle_adv(self):
        self.adv_open = not self.adv_open
        if self.adv_open:
            self.box_adv.pack(fill="x", padx=12, pady=(0, 10))
        else:
            self.box_adv.pack_forget()
        self.btn_adv.configure(text="Advanced: hourly weather data  [hide]" if self.adv_open else "Advanced: hourly weather data  [show]")

    def fill_advanced(self):
        """Hourly table for tonight's window from the data analyze() already holds ('-' = not provided)."""
        a, u = self.analysis, self.cfg["units"]
        hours, off = a["tonight"]["hours"], a["offset"]
        if not hours:
            self.set_text(self.box_adv, "No forecast hours in tonight's window.")
            return
        v = lambda x, spec="{:.0f}": "-" if x is None else spec.format(x)
        lines = [f"{'Time':<6}{'Cloud%':>7}{'Low':>5}{'Mid':>5}{'High':>5}{'Temp':>6}{'RH%':>5}{'Wind':>6}{'Gust':>6}{'Vis km':>8}{'Rain%':>7}{'mm':>6}"]
        for hr in hours:
            lines.append(f"{fmt_clock(hr['ts'], off):<6}{v(hr['cloud']):>7}{v(hr['low']):>5}{v(hr['mid']):>5}{v(hr['high']):>5}"
                         f"{fmt_temp(hr['temp'], u):>6}{v(hr['rh']):>5}{conv_wind(hr['wind'], u):>6.0f}{conv_wind(hr['gust'], u):>6.0f}"
                         f"{v(hr['vis_km']):>8}{v(hr['pp']):>7}{v(hr['precip'], '{:.1f}'):>6}")
        lines += ["", f"Wind and gusts in {u.get('wind', 'km/h')}. Local time. '-' = not provided for this place and hour."]
        self.set_text(self.box_adv, "\n".join(lines))

    def fill_targets(self):
        a, off = self.analysis, self.analysis["offset"]
        rows = [r for r in a["targets"] if r["alt"] >= 25 and r["rating"] != "Beyond"]
        order = {"Easy": 0, "Moderate": 1, "Hard": 2}
        rows.sort(key=lambda r: (order[r["rating"]], -(r["alt"] // 15), r["obj"]["mag"]))
        sc = self.cfg["scope"]
        self.lbl_targets.configure(text=f"Evaluated for {fmt_clock(a['eval_ts'], off)}, sky limit about mag {rows[0]['lim_dark']:.1f} before Moon glare "
                                        f"({sc['aperture']:.0f} mm, rough estimate)" if rows else "Nothing suitable is high enough then.")
        lines = [f"{'Object':<10}{'Name':<24}{'Type':<15}{'Mag':>5}{'Size':>9}{'Alt':>5}{'Moon':>11}  {'Rating':<9}Suggested view"]
        for r in rows[:16]:
            o = r["obj"]
            size = f"{o['sep']:.1f}\"" if o["kind"] == "DS" else (f"{o['size']:.0f}'" if o["size"] >= 1 else f"{o['size'] * 60:.0f}\"")
            combo = r["combo"]
            view = f"{combo['label']} ({combo['mag']:.0f}x, {combo['tfov'] * 60:.0f}' field)" if combo else "-"
            lines.append(f"{o['id'][:9]:<10}{o['name'][:23]:<24}{KIND_NAMES[o['kind']]:<15}{o['mag']:>5.1f}{size:>9}{r['alt']:>4.0f}d{(f"{r['sep']:.0f}d/-{r['drop']:.1f}m" if r['drop'] > 0.05 else '-'):>11}  {r['rating']:<9}{view}")
        self.set_text(self.box_targets, "\n".join(lines))
