"""Planner page: controls, ranked list, plan detail and the planner worker hand-off."""
import copy
import threading
import traceback
from datetime import datetime, timedelta, timezone
from gui.qt import messagebox

from gui import qt

from astro.catalog import KIND_NAMES
from astro.numpy_engine import HAVE_NUMPY
from config import log_error, save_config
from gui.theme import ALT_COLORS, ALT_H, ALT_W, CARD, CARD_RADIUS, DEEP, INFO, MUTED, NAV_ACTIVE, TEXT_BRIGHT, score_color
from planner.planner import PLAN_KINDS, run_planner
from weather.analysis import fmt_clock


def score_bar(score, width=5):
    """Compact ASCII score bar that renders in every monospace font."""
    try:
        pct = max(0.0, min(100.0, float(score))) / 100.0
    except (TypeError, ValueError):
        pct = 0.0
    filled = int(round(pct * width))
    return "#" * filled + "-" * (width - filled)


class PlannerPage:
    """Planner page: controls, ranked list, plan detail and the planner worker hand-off."""

    def build_planner(self, page):
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(1, weight=1)
        ctrl = qt.Frame(page, fg_color=CARD, corner_radius=CARD_RADIUS)
        ctrl.grid(row=0, column=0, sticky="ew", padx=18, pady=(0, 8))
        r1 = qt.Frame(ctrl, fg_color="transparent")
        r1.pack(fill="x", padx=12, pady=(10, 2))
        qt.Label(r1, text="From", font=self.f_ui).pack(side="left")
        self.plan_from = qt.Entry(r1, width=140, font=self.f_ui,
                                  tooltip="Start of the planning window (local time, YYYY-MM-DD HH:MM)")
        self.plan_from.pack(side="left", padx=(6, 12))
        qt.Label(r1, text="To", font=self.f_ui).pack(side="left")
        self.plan_to = qt.Entry(r1, width=140, font=self.f_ui,
                                tooltip="End of the planning window (local time, YYYY-MM-DD HH:MM)")
        self.plan_to.pack(side="left", padx=(6, 12))
        for text, key, tip in (("Tonight", "tonight", "Fill From/To with tonight's dark window"),
                               ("Tomorrow night", "tomorrow", "Fill From/To with tomorrow night's dark window"),
                               ("Next 3 nights", "3nights", "Plan over tonight and the next two nights"),
                               ("Whole forecast", "all", "Plan over the entire downloaded forecast")):
            qt.Button(r1, text=text, width=100, height=30, font=self.f_small, variant="secondary", tooltip=tip,
                          command=lambda k=key: self.plan_preset(k)).pack(side="left", padx=3)
        r2 = qt.Frame(ctrl, fg_color="transparent")
        r2.pack(fill="x", padx=12, pady=(2, 4))
        qt.Label(r2, text="Min altitude (deg)", font=self.f_ui).pack(side="left")
        self.plan_minalt = qt.Entry(r2, width=55, font=self.f_ui,
                                    tooltip="Hide targets that never rise above this altitude")
        self.plan_minalt.insert(0, str(self.cfg.get("planner", {}).get("min_alt", 30)))
        self.plan_minalt.pack(side="left", padx=(6, 14))
        qt.Label(r2, text="Show", font=self.f_ui).pack(side="left")
        self.plan_kind = qt.ComboBox(r2, values=list(PLAN_KINDS), width=150, tooltip="Filter targets by kind")
        self.plan_kind.set(self.cfg.get("planner", {}).get("kind", "All targets"))
        self.plan_kind.pack(side="left", padx=(6, 14))
        self.btn_plan = qt.Button(r2, text="Plan", width=90, height=30, variant="primary", font=self.f_ui,
                                  tooltip="Rank targets for the chosen time range and minimum altitude", command=self.run_plan)
        self.btn_plan.pack(side="left")
        self.plan_status = qt.Label(ctrl, text="Local time, format YYYY-MM-DD HH:MM", font=self.f_small, text_color=MUTED,
                                    anchor="w", justify="left", wraplength=1000)
        self.plan_status.pack(fill="x", padx=12, pady=(0, 8), anchor="w")

        body = qt.Frame(page, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 12))
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(0, weight=1)
        left = qt.Frame(body, fg_color=CARD, corner_radius=CARD_RADIUS)
        left.grid(row=0, column=0, sticky="nsew", padx=4)
        left.grid_rowconfigure(1, weight=1)
        qt.Label(left, text=f"{' #':<4}{'Target':<20}{'Score':<10}{'Peak':<6}Best", font=self.f_mono_s, anchor="w",
                     justify="left", text_color=MUTED, wraplength=1000).grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 0))
        self.plan_list = qt.ScrollableFrame(left, fg_color=DEEP, width=380)
        self.plan_list.grid(row=1, column=0, sticky="nsew", padx=8, pady=8)
        right = qt.Frame(body, fg_color="transparent")
        right.grid(row=0, column=1, sticky="nsew", padx=4)
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(3, weight=1)  # only the altitude graph absorbs spare height
        self.box_plan = qt.TextBox(right, height=250, font=self.f_mono_s, fg_color=DEEP, state="disabled", wrap="word",
                                   tooltip="Details for the selected target and its score breakdown")
        self.box_plan.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        tools = qt.Frame(right, fg_color="transparent")
        tools.grid(row=1, column=0, sticky="ew")
        qt.Label(tools, text="Altitude graph:", font=self.f_small, text_color=TEXT_BRIGHT).pack(side="left")
        for text, key, tip in (("Top 5", "top", "Plot the five highest-ranked targets"),
                               ("Planets", "planets", "Plot all planets and the Moon"),
                               ("Clear", "clear", "Remove every target from the graph")):
            qt.Button(tools, text=text, width=70, height=28, font=self.f_small, variant="secondary", tooltip=tip,
                          command=lambda k=key: self.plot_preset(k)).pack(side="left", padx=4)
        qt.Button(tools, text="Fit", width=44, height=28, font=self.f_small, variant="secondary",
                      tooltip="Reset the graph zoom to the full plan range", command=self.alt_fit).pack(side="left", padx=4)
        hint_row = qt.Frame(right, fg_color="transparent")
        hint_row.grid(row=2, column=0, sticky="ew", pady=(4, 0))
        qt.Label(hint_row, text="click a target to add/remove it; wheel zooms, drag pans", font=self.f_small,
                 text_color=INFO, anchor="w", wraplength=1000).pack(side="left", fill="x", expand=True)
        self.alt_canvas = qt.Canvas(right, width=ALT_W, height=ALT_H, bg=DEEP, highlightthickness=0,
                                    tooltip="Altitude over time for the plotted targets; double-click to fit")
        self.alt_canvas.grid(row=3, column=0, sticky="nsew", pady=(4, 0))
        self.alt_canvas.bind("<Motion>", self.on_alt_motion)
        self.alt_canvas.bind("<Configure>", self.on_alt_resize)
        self.alt_canvas.bind("<MouseWheel>", self.on_alt_wheel)
        self.alt_canvas.bind("<ButtonPress-1>", self.on_alt_press)
        self.alt_canvas.bind("<B1-Motion>", self.on_alt_drag)
        self.alt_canvas.bind("<Double-Button-1>", lambda e: self.alt_fit())
        self.draw_alt_graph()

    def plan_page_refresh(self):
        if self.analysis and not self.plan_from.get().strip():
            self.plan_preset("tonight")
        self.draw_alt_graph()

    def plan_preset(self, key):
        a = self.analysis
        if not a:
            return
        win = a["tonight"]["win"]
        if key == "tonight":
            t0, t1 = win["start"], win["end"]
        elif key == "tomorrow":
            t0, t1 = win["start"] + 86400, win["end"] + 86400
        elif key == "3nights":
            t0, t1 = win["start"], win["end"] + 2 * 86400
        else:
            t0, t1 = a["hours"][0]["ts"], a["hours"][-1]["ts"]
        tz = timezone(timedelta(seconds=a["offset"]))
        for entry, t in ((self.plan_from, t0), (self.plan_to, t1)):
            entry.delete(0, "end")
            entry.insert(0, datetime.fromtimestamp(t, tz).strftime("%Y-%m-%d %H:%M"))

    def run_plan(self):
        a = self.analysis
        if not a:
            self.plan_status.configure(text="Waiting for the forecast...")
            return
        if not HAVE_NUMPY:
            messagebox.showerror("AstroWeather", "The planner needs NumPy:  pip install numpy")
            return
        if self.plan_busy:
            return
        try:
            tz = timezone(timedelta(seconds=a["offset"]))
            parse = lambda e: datetime.strptime(e.get().strip(), "%Y-%m-%d %H:%M").replace(tzinfo=tz).timestamp()
            t0, t1 = parse(self.plan_from), parse(self.plan_to)
            min_alt = float(self.plan_minalt.get())
            if not (0 <= min_alt <= 80) or t1 <= t0:
                raise ValueError
        except ValueError:
            messagebox.showerror("AstroWeather", "Use  YYYY-MM-DD HH:MM  for both times (To after From) and a minimum altitude of 0-80.")
            return
        kind = self.plan_kind.get()
        self.cfg.setdefault("planner", {}).update({"min_alt": min_alt, "kind": kind})
        save_config(self.cfg)
        self.plan_busy = True
        self.plan_req += 1
        self.btn_plan.configure(state="disabled")
        self.plan_status.configure(text="computing...")
        threading.Thread(target=self.planner_worker, args=(self.plan_req, t0, t1, a["hours"], copy.deepcopy(self.cfg), a["offset"],
                                                           min_alt, kind, a.get("elevation") or 0.0), daemon=True).start()

    def planner_worker(self, req, t0, t1, hours, cfg, off, min_alt, kind, elev):
        try:
            res = run_planner(t0, t1, hours, cfg, off, min_alt, 600.0, elev, PLAN_KINDS.get(kind))
            self.events.put(("plan", req, res))
        except Exception as e:
            log_error(traceback.format_exc())
            self.events.put(("plan_error", req, f"{type(e).__name__}: {e}"))

    def show_plan(self, res):
        self.plan = res
        self.alt_view = None  # a new plan shows its whole range
        self.plot_set = [r["ti"] for r in res["rows"][:3]]
        self.plan_sel = 0 if res["rows"] else None
        txt = (f"{len(res['rows'])} ranked, {res['hidden']} never observable | {res['engine']}: {res['t_total_ms']:.0f} ms "
               f"({res['t_pos_ms']:.0f} ms positions, {len(res['ts'])} time steps)")
        if res["note"]:
            txt += " | " + res["note"]
        self.plan_status.configure(text=txt[:170])
        self.refresh_plan_list()
        self.show_plan_detail()
        self.draw_alt_graph()

    def refresh_plan_list(self):
        for w in self.plan_list.winfo_children():
            w.destroy()
        if not self.plan:
            return
        off = self.plan["offset"]
        for k, r in enumerate(self.plan["rows"][:60]):
            mark = "●" if r["ti"] in self.plot_set else " "
            label = f"{r['id']} {r['name']}".strip()[:19]
            bar = score_bar(r["score"], 5)
            text = f"{mark}{k + 1:>2} {label:<19} {bar} {r['score']:>3.0f} {r['peak_alt']:>4.0f}d {fmt_clock(r['best_ts'], off)}"
            qt.Button(self.plan_list, text=text, anchor="w", height=26, font=self.f_mono_s, variant="ghost",
                          fg_color=NAV_ACTIVE if k == self.plan_sel else None,
                          text_color=score_color(r["score"]),
                          tooltip=f"Show details for {r['name']} and toggle it on the altitude graph",
                          command=lambda i=k: self.select_plan(i)).pack(fill="x", pady=1)
        if not self.plan["rows"]:
            qt.Label(self.plan_list, text="Nothing reaches the minimum altitude in a dark enough sky.\nTry a lower altitude or a longer range.",
                         font=self.f_small, text_color=MUTED, justify="center", wraplength=320).pack(pady=20)

    def select_plan(self, i):
        ti = self.plan["rows"][i]["ti"]
        if self.plan_sel == i and ti in self.plot_set:
            self.plot_set.remove(ti)
        else:
            self.plan_sel = i
            if ti not in self.plot_set:
                self.plot_set.append(ti)
                if len(self.plot_set) > len(ALT_COLORS):
                    self.plot_set.pop(0)
        self.refresh_plan_list()
        self.show_plan_detail()
        self.draw_alt_graph()

    def show_plan_detail(self):
        if not self.plan or self.plan_sel is None or self.plan_sel >= len(self.plan["rows"]):
            self.set_text(self.box_plan, "Pick a time range and press Plan.\n\nEach target gets a score from altitude, how detectable it is in your "
                                         "scope, the weather at its best moment, and Moon glare (phase, height and distance from the target).")
            return
        r, off = self.plan["rows"][self.plan_sel], self.plan["offset"]
        ap = float(self.cfg["scope"]["aperture"])
        kind = KIND_NAMES.get(r["kind"], "Planet" if r["kind"] == "PL" else "Moon")
        sym = {"good": "✓", "info": "•", "warn": "!", "bad": "✕"}
        lines = [f"{r['id']}  {r['name']}   [{kind}]",
                 f"Score {r['score']:.0f}/100  ·  best at {fmt_clock(r['best_ts'], off)}  ·  {r['rating']} in {ap:.0f} mm", ""]
        lines += [f" {sym[lv]}  {tx}" for lv, tx in r["reasons"]]
        v = r["view"]
        if v:
            lines += ["", f"Eyepiece: {v['label']} = {v['mag']:.0f}x, {v['tfov'] * 60:.0f}' field, exit pupil {v['pupil']:.1f} mm",
                      f"Why: {r['view_why']}."]
        p = r["parts"]
        lines += ["", "Score breakdown at the best moment:"]
        for label, val in (("Altitude", p["altitude"]), ("Detectability", p["detectability"]),
                           ("Conditions", p["conditions"]), ("Moon", p["moon"]),
                           ("Weather", r["gate"] * 100.0)):
            lines.append(f"  {label:<14}{score_bar(val, 12)} {val:>3.0f}")
        lines.append(f"  Weather factor {r['gate'] * 100:.0f}% (sky quality gate at that moment)")
        self.set_text(self.box_plan, "\n".join(lines))

    def plot_preset(self, which):
        if not self.plan:
            return
        if which == "top":
            self.plot_set = [r["ti"] for r in self.plan["rows"][:5]]
        elif which == "planets":
            self.plot_set = [i for i, o in enumerate(self.plan["targets"]) if o["kind"] == "PL"]
        else:
            self.plot_set = []
        self.refresh_plan_list()
        self.draw_alt_graph()
