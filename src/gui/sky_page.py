"""Sky chart page: live alt-az chart with a time slider, wheel zoom, drag pan, click-to-inspect and Wikipedia look-ups."""
import math
import random
import threading
import time
import webbrowser
from datetime import datetime, timedelta, timezone
from astro.constellations import get_constellations
from config import log_error, save_config

from gui import qt

import wiki
from astro.catalog import BRIGHT_STARS, KIND_NAMES
from astro.core import altaz, jd_from_ts
from astro.numpy_engine import star_altaz
from astro.planets import planet_state, PLANETS
from astro.sun_moon import moon_info, sun_pos
from astronomy.optics import build_combos, fmt_angle
from astronomy.scoring import BORTLE_NELM
from gui.theme import DEEP, PLANET_COLORS, TEXT_BRIGHT
from mathutil import clamp, rad
from weather.analysis import rank_targets
from astro.sky_style import bv_color, layer_colors, moon_color, moon_phase_spans, sky_colors
from astro.stars import get_names as get_star_names, get_stars

ZOOM_MAX = 8.0
# Wikipedia titles that differ from the catalog name (the plain name is a disambiguation page or another article)
WIKI_TITLES = {"Mercury": ["Mercury (planet)"], "Castor": ["Castor (star)"], "Pollux": ["Pollux (star)"],
               "Mimosa": ["Beta Crucis"], "Rigil Kent": ["Alpha Centauri"], "Kaus Aus.": ["Kaus Australis"],
               "Hadar": ["Beta Centauri"], "Eps Lyr": ["Epsilon Lyrae"]}


SKY_LEGEND_HTML = """
<div style="font-size:12px; color:#d0d4dc; line-height:1.45;">
  <p style="margin:0 0 6px 0; color:#5ec8ff; font-weight:bold; font-size:13px;">READING THE CHART</p>
  <p style="margin:0 0 10px 0;">
    Looking straight up: the <b>centre</b> is the zenith (90&deg;) and the <b>rim</b> is the horizon (0&deg;).
    Cardinal directions: <b>N</b> top, <b>S</b> bottom, <b>E</b> left, <b>W</b> right.
    Dashed rings mark <b>30&deg;</b> and <b>60&deg;</b> altitude.
  </p>

  <p style="margin:10px 0 6px 0; color:#5ec8ff; font-weight:bold; font-size:13px;">SKY BACKGROUND</p>
  <p style="margin:0 0 10px 0;">
    Smooth gradient based on Sun altitude: bright blue by day, warm orange/violet during civil &amp; nautical twilight,
    and deep dark blue when the Sun is below &minus;18&deg; (astronomical night).
  </p>

  <p style="margin:10px 0 6px 0; color:#5ec8ff; font-weight:bold; font-size:13px;">SYMBOLS</p>
  <table cellspacing="0" cellpadding="3" style="width:100%; border-collapse:collapse; margin-bottom:10px;">
    <tr>
      <td style="width:74px; vertical-align:top; white-space:nowrap;">
        <span style="color:#9bb0ff;">&#9679;</span>
        <span style="color:#fff4ea;">&#9679;</span>
        <span style="color:#ffbe78;">&#9679;</span>
      </td>
      <td>
        <b>Stars</b> &mdash; size follows magnitude; tint follows B&minus;V colour index (blue-white hot stars to warm orange giants).
        Name threshold scales smoothly with zoom (mag &le; 1.3 at 1x, ~2.8 at 2x, ~4.3 at 3x).
      </td>
    </tr>
    <tr>
      <td style="vertical-align:top; color:#8fa3c8;">&#9675; &#9671; &#9633;</td>
      <td>
        <b>Deep-sky &amp; doubles</b> &mdash; <b>&#9675;</b> cluster, <b>&#9671;</b> galaxy, <b>&#9633;</b> nebula / other.
        Click any marker for details. Colour shows visibility in your scope:
        <span style="color:#4cc38a; font-weight:bold;">Easy</span> &middot;
        <span style="color:#e0b84c; font-weight:bold;">Moderate</span> &middot;
        <span style="color:#d98a52; font-weight:bold;">Hard</span> &middot;
        <span style="color:#6b7390; font-weight:bold;">Beyond</span>.
      </td>
    </tr>
    <tr>
      <td style="vertical-align:top; color:#f0d9a8; font-weight:bold;">&#9679; Planet</td>
      <td>Coloured disc with name; apparent size scales with brightness.</td>
    </tr>
    <tr>
      <td style="vertical-align:top; color:#ece6c8; font-weight:bold;">&#9790; Moon</td>
      <td>Rendered with illuminated phase and orientation facing the Sun, reddened near the horizon.</td>
    </tr>
    <tr>
      <td style="vertical-align:top; color:#ffd34a; font-weight:bold;">&#9728; Sun</td>
      <td><span style="color:#ffe08a;">Never view without a certified solar filter.</span></td>
    </tr>
    <tr>
      <td style="vertical-align:top; color:#ffffff; font-weight:bold;">&#9711; Ring</td>
      <td>Currently selected object. Click empty sky to clear.</td>
    </tr>
  </table>

  <p style="margin:10px 0 6px 0; color:#5ec8ff; font-weight:bold; font-size:13px;">CONTROLS</p>
  <p style="margin:0 0 10px 0;">
    <b>Mouse wheel</b> &mdash; smooth zoom toward cursor (1x&ndash;8x) &nbsp;&bull;&nbsp;
    <b>Drag</b> &mdash; pan when zoomed in &nbsp;&bull;&nbsp;
    <b>Fit</b> &mdash; smoothly reset view &nbsp;&bull;&nbsp;
    <b>Lines / Names</b> &mdash; toggle constellation figures &amp; labels &nbsp;&bull;&nbsp;
    <b>Stars slider</b> &mdash; faintest catalogue magnitude drawn.
  </p>

  <p style="margin:10px 0 6px 0; color:#5ec8ff; font-weight:bold; font-size:13px;">NOTATION</p>
  <table cellspacing="0" cellpadding="2" style="width:100%; border-collapse:collapse;">
    <tr><td style="width:74px; color:#8fa3c8;"><b>Alt / Az</b></td><td>Altitude above horizon (0&ndash;90&deg;) and azimuth from north through east (N 0, E 90, S 180, W 270).</td></tr>
    <tr><td style="color:#8fa3c8;"><b>mag</b></td><td>Apparent magnitude (smaller is brighter). Margin = how much brighter than your scope's limit.</td></tr>
    <tr><td style="color:#8fa3c8;"><b>Rating</b></td><td>Easy (&ge; +3), Moderate (&ge; +1.2), Hard (&ge; 0), Beyond (&lt; 0) for your aperture, Bortle &amp; Moon.</td></tr>
    <tr><td style="color:#8fa3c8;"><b>Moon col</b></td><td>Angular separation from the Moon (&deg;) / sky-limit magnitudes lost to glare.</td></tr>
    <tr><td style="color:#8fa3c8;"><b>RA, Dec</b></td><td>Right ascension and declination (J2000).</td></tr>
    <tr><td style="color:#8fa3c8;"><b>Units</b></td><td><code>'</code> arcminute &middot; <code>"</code> arcsecond &middot; <code>d</code> degrees &middot; <code>x</code> magnification.</td></tr>
  </table>
</div>
"""


def _ra_text(ra_h):
    h, m = divmod(round(ra_h * 60.0, 1), 60.0)
    return f"{int(h)}h {m:04.1f}m"


def _mix_hex(c1, c2, t):
    """Blend two '#rrggbb' colours (t=0 -> c1, t=1 -> c2)."""
    t = max(0.0, min(1.0, float(t)))
    try:
        a = [int(c1[j:j + 2], 16) for j in (1, 3, 5)]
        b = [int(c2[j:j + 2], 16) for j in (1, 3, 5)]
    except (TypeError, ValueError, IndexError):
        return c1
    return "#%02x%02x%02x" % tuple(int(round(a[k] + (b[k] - a[k]) * t)) for k in range(3))


class SkyPage:
    """Sky chart page: live alt-az chart with a time slider, wheel zoom, drag pan, click-to-inspect and Wikipedia look-ups."""

    def build_sky(self, page):
        self._sky_cache = None
        self._con_cache = None
        self._sky_grad_cache = None
        self.sky_zoom, self.sky_pan = 1.0, [0.0, 0.0]
        self._zoom_target = 1.0
        self._zoom_anchor = None
        self._pan_target = None
        self._zoom_anim_job = None
        self.sky_hits, self.sky_sel, self.sky_press, self.sky_lines = [], None, None, []
        self.wiki_req, self.wiki_cache, self.wiki_url = 0, {}, ""
        self.sky_playing = False
        self._sky_play_job = None
        self.sky_play_speed = 1.0
        page.grid_columnconfigure(0, weight=3)  # the chart takes the spare width, the info column keeps a readable minimum
        page.grid_columnconfigure(1, weight=2, minsize=380)
        page.grid_rowconfigure(3, weight=1)
        ctrl = qt.Frame(page, fg_color="transparent")
        ctrl.grid(row=0, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 2))
        self.lbl_skytime = qt.Label(ctrl, text="", font=self.f_h2, width=210, anchor="w")
        self.lbl_skytime.pack(side="left")
        self.sky_slider = qt.Slider(ctrl, from_=-3, to=36, number_of_steps=156, width=300, command=self.on_sky_slider,
                                    tooltip="Chart time offset from now (-3 to +36 hours)")
        self.sky_slider.set(0)
        self.sky_slider.pack(side="left", padx=10)
        qt.Button(ctrl, text="Now", width=60, height=30, variant="primary", font=self.f_ui,
                  tooltip="Jump the chart back to the current time", command=self.sky_now).pack(side="left")
        self.btn_sky_play = qt.Button(ctrl, text="Play", width=58, height=30, variant="secondary", font=self.f_ui,
                                      tooltip="Play or pause the sky chart in time", command=self.sky_toggle_play)
        self.btn_sky_play.pack(side="left", padx=(8, 0))
        self.opt_sky_speed = qt.ComboBox(ctrl, values=["1x", "2x", "4x", "8x", "16x"], width=58,
                                         command=self.on_sky_speed,
                                         tooltip="Time playback speed in simulated hours per second")
        self.opt_sky_speed.set("1x")
        self.opt_sky_speed.pack(side="left", padx=(4, 0))
        for text, f, tip in (("-", 1 / 1.5, "Zoom out"), ("+", 1.5, "Zoom in")):
            qt.Button(ctrl, text=text, width=34, height=30, variant="secondary", font=self.f_ui, tooltip=tip,
                      command=lambda f=f: self.sky_zoom_step(f)).pack(side="left", padx=(8, 0))
        qt.Button(ctrl, text="Fit", width=44, height=30, variant="secondary", font=self.f_ui,
                  tooltip="Reset the zoom and pan to show the whole sky", command=self.sky_fit).pack(side="left", padx=(8, 0))
        opts = qt.Frame(page, fg_color="transparent")
        opts.grid(row=1, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 2))
        for key, text, tip in (("constellation_lines", "Lines", "Draw constellation stick figures"),
                               ("constellation_names", "Names", "Label constellations")):
            var = qt.BoolVar(value=bool(self.cfg["sky"][key]))
            qt.Switch(opts, text=text, variable=var, font=self.f_small, tooltip=tip, text_color=TEXT_BRIGHT,
                      command=lambda k=key, v=var: self.on_sky_layer(k, v.get())).pack(side="left", padx=(12, 0))
        self.var_sky_clouds = qt.BoolVar(value=bool(self.cfg["sky"].get("clouds", False)))
        qt.Switch(opts, text="Clouds", variable=self.var_sky_clouds, font=self.f_small, text_color=TEXT_BRIGHT,
                  tooltip="Overlay forecast cloud cover for the chart time (nearest hourly forecast)",
                  command=lambda: self.on_sky_layer("clouds", self.var_sky_clouds.get())).pack(side="left", padx=(12, 0))
        self.lbl_skyinfo = qt.Label(page, text="", font=self.f_small, text_color=TEXT_BRIGHT, anchor="w")
        qt.Label(opts, text="Stars", font=self.f_small, text_color=TEXT_BRIGHT).pack(side="left", padx=(12, 4))
        sl = qt.Slider(
            opts,
            from_=0,
            to=8,
            number_of_steps=80,
            width=110,
            command=self.on_star_limit,
            tooltip="Faintest star magnitude drawn (higher shows more stars)",
        )
        self.star_slider = sl
        sl.set(float(self.cfg["sky"].get("star_mag_limit", 5.6)))
        sl.pack(side="left")
        self.sky_search = qt.Entry(opts, width=148, placeholder_text="Find object...", font=self.f_small,
                                   tooltip="Search the chart for a visible star, planet, Moon, Sun or deep-sky object")
        self.sky_search.returnPressed.connect(self.sky_search_jump)
        self.sky_search.pack(side="left", padx=(14, 0))
        qt.Button(opts, text="Go", width=46, height=28, variant="secondary", font=self.f_small,
                  tooltip="Select and jump to the matching object on the chart",
                  command=self.sky_search_jump).pack(side="left", padx=(4, 0))
        self.lbl_skyinfo.setSizePolicy(qt.QSizePolicy.Policy.Ignored, qt.QSizePolicy.Policy.Fixed)  # its text changes with time: must not resize the chart
        self.lbl_skyinfo.grid(row=2, column=0, columnspan=2, sticky="ew", padx=18, pady=(0, 4))
        self.sky_canvas = qt.Canvas(page, width=380, height=380, bg="#0a0d18", highlightthickness=0,
                                    tooltip="Click an object for details; mouse wheel zooms, drag pans when zoomed in")
        self.sky_canvas.grid(row=3, column=0, sticky="nsew", padx=(18, 8), pady=(0, 14))
        self.sky_canvas.bind("<Configure>", self.on_sky_resize)
        self.sky_canvas.bind("<MouseWheel>", self.on_sky_wheel)
        self.sky_canvas.bind("<ButtonPress-1>", self.on_sky_press)
        self.sky_canvas.bind("<B1-Motion>", self.on_sky_drag)
        self.sky_canvas.bind("<ButtonRelease-1>", self.on_sky_release)
        right = qt.Frame(page, fg_color="transparent")
        right.grid(row=3, column=1, sticky="nsew", padx=(6, 18), pady=(0, 14))
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(2, weight=1)
        self.box_info = qt.TextBox(right, height=250, font=self.f_mono, fg_color=DEEP, state="disabled", wrap="word",
                                   tooltip="Details for the selected sky object and its Wikipedia summary")
        self.box_info.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        btn_row = qt.Frame(right, fg_color="transparent")
        btn_row.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        self.btn_wiki = qt.Button(btn_row, text="Open the Wikipedia article", width=190, height=30, variant="secondary",
                                  font=self.f_small, state="disabled", tooltip="Open this object's Wikipedia article in your browser",
        command=self.open_wiki)
        self.btn_wiki.pack(side="left")
        self.btn_center = qt.Button(btn_row, text="Center on chart", width=136, height=30, variant="secondary",
                                    font=self.f_small, state="disabled",
                                    tooltip="Pan and zoom the chart so the selected object is centred",
                                    command=self.center_selected)
        self.btn_center.pack(side="left", padx=(6, 0))
        tabs = qt.TabView(right)
        tabs.grid(row=2, column=0, sticky="nsew")
        tabs.add("Visible now")
        tabs.add("Legend")
        self.box_sky = qt.TextBox(tabs.tab("Visible now"), font=self.f_mono, fg_color=DEEP, state="disabled", wrap="none",
                                  tooltip="Targets currently above the horizon in your scope")
        self.box_sky.pack(fill="both", expand=True)
        self.box_leg = qt.RichTextBox(tabs.tab("Legend"), font=self.f_small, fg_color=DEEP,
                                      tooltip="How to read the sky chart symbols and controls")
        self.box_leg.pack(fill="both", expand=True)
        self.box_leg.setHtml(SKY_LEGEND_HTML)
        self.set_text(self.box_info, "Click an object on the chart to see its details and a Wikipedia summary.\n\n"
                                     "Mouse wheel zooms, dragging pans when zoomed in, Fit resets the view.")

    # ---- redraw scheduling -----------------------------------------------------------------------------------------
    def sky_kick(self):
        """Throttle: at most one chart redraw per ~30 ms, however many events (slider, wheel, drag, resize) arrive."""
        if not self._sky_job:
            self._sky_job = self.after(30, self._sky_fast)

    def _sky_fast(self):
        self._sky_job = None
        self.draw_sky(table=False)

    def _sky_full(self):
        self._sky_job2 = None
        self.draw_sky()

    def on_sky_slider(self, value):
        # a drag fires dozens of events: redraw the chart at most every ~30 ms and the table once the drag settles
        self.sky_ts = time.time() + float(value) * 3600.0
        self.sky_kick()
        if self._sky_job2:
            self.after_cancel(self._sky_job2)
        self._sky_job2 = self.after(300, self._sky_full)

    def sky_now(self):
        self.sky_ts = time.time()
        self.sky_slider.set(0)
        self.draw_sky()

    def sky_toggle_play(self):
        if getattr(self, "sky_playing", False):
            self.sky_pause()
        else:
            self.sky_play()

    def sky_play(self):
        self.sky_playing = True
        btn = getattr(self, "btn_sky_play", None)
        if btn is not None:
            btn.configure(text="Pause")
        self._sky_play_tick()

    def sky_pause(self):
        self.sky_playing = False
        job = getattr(self, "_sky_play_job", None)
        if job:
            try:
                self.after_cancel(job)
            except Exception:
                pass
            self._sky_play_job = None
        btn = getattr(self, "btn_sky_play", None)
        if btn is not None:
            btn.configure(text="Play")

    def on_sky_speed(self, value):
        try:
            speed = float(str(value).lower().rstrip("x"))
        except (TypeError, ValueError):
            speed = 1.0
        self.sky_play_speed = speed if math.isfinite(speed) and speed > 0 else 1.0

    def _sky_play_tick(self):
        self._sky_play_job = None
        if not getattr(self, "sky_playing", False):
            return
        cur = getattr(self, "current", None)
        if cur not in (None, "sky"):
            self.sky_pause()
            return
        speed = getattr(self, "sky_play_speed", 1.0)
        self.sky_ts = getattr(self, "sky_ts", time.time()) + 0.12 * speed * 3600.0
        slider = getattr(self, "sky_slider", None)
        if slider is not None:
            try:
                off_h = (self.sky_ts - time.time()) / 3600.0
                slider.set(max(-3.0, min(36.0, off_h)))
            except Exception:
                pass
        self.sky_kick()
        self._sky_play_job = self.after(120, self._sky_play_tick)

    def on_sky_resize(self, _event):
        if getattr(self, "current", None) == "sky":  # the other pages sit under this one and must not redraw it
            self.sky_kick()

    # ---- view: size, zoom, pan ---------------------------------------------------------------------------------------
    def sky_geometry(self):
        """Canvas size, centre and dome radius. The dome fills the smaller side, leaving room for the N/E/S/W letters."""
        c = self.sky_canvas
        w, h = c.winfo_width(), c.winfo_height()
        if w < 100 or h < 100:  # not laid out yet
            w, h = 620, 620
        return w, h, w / 2.0, h / 2.0, max(60.0, min(w, h) / 2.0 - 26.0)

    def sky_zoom_at(self, mx, my, factor):
        w, h, cx, cy, R = self.sky_geometry()
        z0 = self.sky_zoom
        z1 = clamp(z0 * factor, 1.0, ZOOM_MAX)
        if z1 == z0:
            return
        k, (px, py) = z1 / z0, self.sky_pan
        self.sky_zoom = z1
        self._zoom_target = z1
        self.sky_pan = [(mx - cx) - k * ((mx - cx) - px), (my - cy) - k * ((my - cy) - py)]  # keeps the point under the cursor fixed
        self.sky_clamp_pan()
        self.sky_kick()

    def _cancel_zoom_anim(self):
        job = getattr(self, "_zoom_anim_job", None)
        if job:
            self.after_cancel(job)
            self._zoom_anim_job = None
        self._zoom_target = self.sky_zoom
        self._pan_target = None
        self._zoom_anchor = None

    def _start_zoom_anim(self):
        if not getattr(self, "_zoom_anim_job", None):
            self._zoom_anim_job = self.after(16, self._animate_zoom)

    def _animate_zoom(self):
        self._zoom_anim_job = None
        if getattr(self, "current", None) != "sky":
            self._cancel_zoom_anim()
            return
        w, h, cx, cy, R = self.sky_geometry()
        z0 = self.sky_zoom
        zt = clamp(self._zoom_target, 1.0, ZOOM_MAX)
        dz = zt - z0
        pt = self._pan_target
        ease = 0.28
        done_z = abs(dz) < 0.004
        z1 = zt if done_z else z0 + dz * ease
        z1 = clamp(z1, 1.0, ZOOM_MAX)

        if pt is not None:
            dx, dy = pt[0] - self.sky_pan[0], pt[1] - self.sky_pan[1]
            done_p = abs(dx) < 0.5 and abs(dy) < 0.5
            self.sky_pan = [pt[0], pt[1]] if done_p else [self.sky_pan[0] + dx * ease, self.sky_pan[1] + dy * ease]
            self.sky_zoom = z1
        else:
            mx, my = self._zoom_anchor or (cx, cy)
            if z0 > 0 and z1 != z0:
                k, (px, py) = z1 / z0, self.sky_pan
                self.sky_pan = [(mx - cx) - k * ((mx - cx) - px), (my - cy) - k * ((my - cy) - py)]
            self.sky_zoom = z1
            done_p = True

        self.sky_clamp_pan()
        self.draw_sky(table=False)
        if not (done_z and done_p):
            self._zoom_anim_job = self.after(16, self._animate_zoom)
        else:
            self._pan_target = None
            self._zoom_anchor = None

    def sky_zoom_step(self, factor):
        w, h, cx, cy, R = self.sky_geometry()
        base = self._zoom_target if getattr(self, "_zoom_anim_job", None) else self.sky_zoom
        self._zoom_target = clamp(base * factor, 1.0, ZOOM_MAX)
        self._zoom_anchor = (cx, cy)
        self._pan_target = None
        self._start_zoom_anim()

    def sky_fit(self):
        self._zoom_target = 1.0
        self._pan_target = [0.0, 0.0]
        self._zoom_anchor = None
        self._start_zoom_anim()

    def on_sky_layer(self, key, value):
        self.cfg["sky"][key] = bool(value)
        if key == "clouds" and hasattr(self, "var_sky_clouds"):
            self.var_sky_clouds.set(bool(value))
        save_config(self.cfg)
        self.sky_kick()

    def on_star_limit(self, value):
        try:
            mag = float(value)
        except (TypeError, ValueError, OverflowError):
            mag = self.cfg["sky"].get("star_mag_limit", 5.6)
        if not math.isfinite(mag):
            mag = self.cfg["sky"].get("star_mag_limit", 5.6)
        self.cfg["sky"]["star_mag_limit"] = round(clamp(mag, 0.0, 8.0), 1)
        self.sky_kick()
        if getattr(self, "_star_save", None):
            self.after_cancel(self._star_save)
        self._star_save = self.after(
            400, lambda: save_config(self.cfg)
        )

    def sky_set_star_limit(self, v):
        """Bortle changed: the chart shows stars down to that sky's naked-eye limit."""
        try:
            mag = float(v)
        except (TypeError, ValueError, OverflowError):
            mag = self.cfg["sky"].get("star_mag_limit", 5.6)
        if not math.isfinite(mag):
            mag = self.cfg["sky"].get("star_mag_limit", 5.6)
        mag = clamp(mag, 0.0, 8.0)
        self.cfg["sky"]["star_mag_limit"] = mag
        if "sky" in getattr(self, "built", ()):
            self.star_slider.set(mag)
            self.sky_kick()

    def sky_clamp_pan(self):
        w, h, cx, cy, R = self.sky_geometry()
        lim = self.sky_zoom * R
        self.sky_pan = [clamp(self.sky_pan[0], -lim, lim), clamp(self.sky_pan[1], -lim, lim)] if self.sky_zoom > 1.0 else [0.0, 0.0]

    def on_sky_wheel(self, e):
        base = self._zoom_target if getattr(self, "_zoom_anim_job", None) else self.sky_zoom
        self._zoom_target = clamp(base * (1.28 ** (e.delta / 120.0)), 1.0, ZOOM_MAX)
        self._zoom_anchor = (e.x, e.y)
        self._pan_target = None
        self._start_zoom_anim()

    def on_sky_press(self, e):
        self._cancel_zoom_anim()
        self.sky_press = (e.x, e.y, self.sky_pan[0], self.sky_pan[1], False)

    def on_sky_drag(self, e):
        p = self.sky_press
        if not p:
            return
        moved = p[4] or abs(e.x - p[0]) + abs(e.y - p[1]) > 4
        self.sky_press = p[:4] + (moved,)
        if moved and self.sky_zoom > 1.0:
            self.sky_pan = [p[2] + e.x - p[0], p[3] + e.y - p[1]]
            self.sky_clamp_pan()
            self.sky_kick()

    def on_sky_release(self, e):
        p, self.sky_press = self.sky_press, None
        if p and not p[4]:  # a click, not the end of a pan
            self.pick_sky(e.x, e.y)

    # ---- picking and object info -------------------------------------------------------------------------------------
    def pick_sky(self, x, y):
        best, best_d = None, 1e9
        for hx, hy, hr, key, payload in self.sky_hits:
            d = math.hypot(hx - x, hy - y)
            if d <= hr and d <= best_d:  # later entries (planets, Moon) win ties over catalog objects
                best, best_d = (key, payload), d
        if best is None:
            if self.sky_sel is not None:
                self.sky_sel = None
                self._set_center_enabled(False)
                self.sky_kick()
            return
        self.sky_sel = best[0]
        self._set_center_enabled(True)
        self.show_object(*best)
        self.sky_kick()

    def _set_center_enabled(self, enabled):
        btn = getattr(self, "btn_center", None)
        if btn is not None:
            btn.configure(state="normal" if enabled else "disabled")

    def _hit_label(self, key, payload):
        kind = key[0] if key else ""
        if kind == "dso":
            o = (payload or {}).get("obj") or {}
            return f"{o.get('id', '')} {o.get('name', '')}".strip()
        if kind == "star":
            return str(payload[0]) if payload else ""
        if kind == "planet":
            return str(key[1]) if len(key) > 1 else (str(payload[0]) if payload else "")
        if kind == "moon":
            return "Moon"
        if kind == "sun":
            return "Sun"
        return str(key)

    def sky_search_jump(self):
        """Select, describe and centre the best chart-object match for the typed name/ID."""
        entry = getattr(self, "sky_search", None)
        if entry is None:
            return False
        query = entry.get().strip().lower()
        if not query:
            return False
        hits = getattr(self, "sky_hits", None) or []
        best, best_rank = None, 99
        for hit in hits:
            x, y, hr, key, payload = hit
            label = self._hit_label(key, payload).lower()
            ident = (str(key[1]) if len(key) > 1 else "").lower()
            if query in (label, ident):
                rank = 0
            elif label.startswith(query) or ident.startswith(query):
                rank = 1
            elif query in label or query in ident:
                rank = 2
            else:
                continue
            if rank < best_rank:
                best, best_rank = hit, rank
        if best is None:
            lbl = getattr(self, "lbl_skyinfo", None)
            if lbl is not None:
                lbl.configure(text=f"No chart object matches '{entry.get().strip()}' right now.")
            return False
        x, y, hr, key, payload = best
        self.sky_sel = key
        self._set_center_enabled(True)
        self.show_object(key, payload)
        self.center_selected()
        self.sky_kick()
        return True

    def center_selected(self):
        """Pan/zoom so the currently selected hit sits in the centre of the chart."""
        key = getattr(self, "sky_sel", None)
        if key is None:
            return False
        hit = next((h for h in (getattr(self, "sky_hits", None) or []) if h[3] == key), None)
        if hit is None:
            return False
        x, y = hit[0], hit[1]
        w, h, cx, cy, _R = self.sky_geometry()
        z0 = max(float(getattr(self, "sky_zoom", 1.0)), 0.05)
        z1 = max(z0, 2.0)
        cancel = getattr(self, "_cancel_zoom_anim", None)
        if callable(cancel):
            cancel()
        pan_x, pan_y = self.sky_pan
        base_x = (x - cx - pan_x) * (z1 / z0)
        base_y = (y - cy - pan_y) * (z1 / z0)
        self.sky_zoom = z1
        self._zoom_target = z1
        self.sky_pan = [-base_x, -base_y]
        self._pan_target = None
        self.sky_clamp_pan()
        self.sky_kick()
        return True

    def describe_sky(self, key, p):
        """-> (info lines, candidate Wikipedia titles) for a clicked chart object."""
        kind = key[0]
        if kind == "dso":
            o = p["obj"]
            size = (f"separation {o['sep']:.1f}\"" if o["kind"] == "DS" else f"size {o['size']:.0f}'" if o["size"] >= 1
                    else f"size {o['size'] * 60:.0f}\"")
            lines = [f"{o['id']}  {o['name']}".rstrip(), f"{KIND_NAMES[o['kind']]}, mag {o['mag']:.1f}, {size}",
                     f"RA {_ra_text(o['ra'])}  Dec {o['dec']:+.1f} deg  (J2000)",
                     f"At chart time: altitude {p['alt']:.0f} deg, azimuth {p['az']:.0f} deg",
                     f"In your scope: {p['rating']} ({p['margin']:+.1f} mag margin)"]
            if p["drop"] > 0.05:
                lines.append(f"Moon: {p['sep']:.0f} deg away, costs about {p['drop']:.1f} mag of sky limit")
            if p["combo"]:
                cb = p["combo"]
                lines.append(f"Suggested view: {cb['label']} = {cb['mag']:.0f}x, {cb['tfov'] * 60:.0f}' field")
            titles = list(WIKI_TITLES.get(o["id"]) or ([o["id"]] if o["kind"] == "DS" else []))
            if o["name"]:
                titles = titles + [o["name"]]
            if o["id"][0] == "M" and o["id"][1:].isdigit():
                titles.append("Messier " + o["id"][1:])
            titles.append(o["id"])
            return lines, list(dict.fromkeys(titles))
        if kind == "star":
            name, ra_h, dec, mag, alt, az = p
            return ([name, f"Star, magnitude {mag:.2f}", f"RA {_ra_text(ra_h)}  Dec {dec:+.1f} deg  (J2000)",
                     f"At chart time: altitude {alt:.0f} deg, azimuth {az:.0f} deg"], WIKI_TITLES.get(name) or [name])
        if kind == "planet":
            name, st, alt, az = p
            side = "east of the Sun (evening sky)" if st["east"] else "west of the Sun (morning sky)"
            return ([name, f"Planet, magnitude {st['mag']:.1f}, disc {fmt_angle(st['diam'])}, {st['phase'] * 100:.0f}% lit",
                     f"Distance {st['dist']:.2f} AU, {st['elong']:.0f} deg {side}",
                     f"At chart time: altitude {alt:.0f} deg, azimuth {az:.0f} deg"], WIKI_TITLES.get(name) or [name])
        if kind == "moon":
            return (["Moon", f"{p['name']}, {p['illum'] * 100:.0f}% lit, age {p['age']:.1f} days",
                     f"Distance {p['dist_km']:.0f} km, apparent size {fmt_angle(p['ang_diam'])}",
                     f"At chart time: altitude {p['alt']:.0f} deg, azimuth {p['az']:.0f} deg"], ["Moon"])
        alt, az = p
        return (["Sun", f"At chart time: altitude {alt:.0f} deg, azimuth {az:.0f} deg",
                 "Never point a telescope at the Sun without a certified solar filter."], ["Sun"])

    def show_object(self, key, payload):
        lines, titles = self.describe_sky(key, payload)
        self.sky_lines, self.wiki_url = lines, ""
        self.btn_wiki.configure(state="disabled")
        self.wiki_req += 1
        tk_key = tuple(titles)
        if tk_key in self.wiki_cache:
            self.show_wiki(self.wiki_req, tk_key, self.wiki_cache[tk_key])
            return
        self._set_center_enabled(True)
        self.set_text(self.box_info, "OBJECT FACTS\n" + "\n".join(lines) + "\n\nWikipedia: looking up...")
        threading.Thread(target=self.wiki_worker, args=(self.wiki_req, tk_key), daemon=True).start()

    def wiki_worker(self, req, titles):
        try:
            self.events.put(("wiki", req, titles, wiki.summary(titles)))
        except Exception as e:  # offline, timeout, bad JSON: shown in the panel, not fatal
            self.events.put(("wiki", req, titles, f"{type(e).__name__}: {e}"))

    def show_wiki(self, req, titles, res):
        if not isinstance(res, str):  # cache answers, never errors
            self.wiki_cache[titles] = res
        if req != self.wiki_req:  # the user clicked something else meanwhile
            return
        if isinstance(res, str):
            tail = "Wikipedia lookup failed (offline?): " + res[:120]
        elif res is None:
            tail = "Wikipedia: no matching article found."
        else:
            tail = f"Wikipedia - {res['title']}\n{res['extract']}"
            self.wiki_url = res["url"]
            self.btn_wiki.configure(state="normal" if res["url"] else "disabled")
        self.set_text(self.box_info, "OBJECT FACTS\n" + "\n".join(self.sky_lines) + "\n\n" + tail)

    def open_wiki(self):
        if self.wiki_url:
            webbrowser.open(self.wiki_url)

    # ---- drawing -----------------------------------------------------------------------------------------------------
    def _forecast_hour(self, ts):
        """Nearest forecast hour from the loaded analysis, or None."""
        a = self.analysis
        hours = a.get("hours") if isinstance(a, dict) else None
        if not hours:
            return None
        best, best_d = None, None
        for h in hours:
            try:
                d = abs(float(h.get("ts", 0.0)) - ts)
            except (TypeError, ValueError):
                continue
            if best_d is None or d < best_d:
                best, best_d = h, d
        return best

    def _draw_cloud_layer(self, c, ts, ring, project, Rz, zoom):
        """Optional forecast cloud overlay on the dome; returns the mean cover percent drawn."""
        hour = self._forecast_hour(ts)
        if not hour:
            return None
        vals = {}
        for key in ("cloud", "low", "mid", "high"):
            v = hour.get(key)
            try:
                vals[key] = None if v is None or not math.isfinite(float(v)) else max(0.0, min(100.0, float(v)))
            except (TypeError, ValueError):
                vals[key] = None
        if all(v is None for v in vals.values()):
            return None
        rng = random.Random(4242 + int(round(float(ts) // 3600.0)))
        # (band key, altitude lo, altitude hi, max patches, panel radius in altitude degrees)
        specs = (("high", 58.0, 82.0, 7, 13.0), ("mid", 30.0, 55.0, 6, 11.0), ("low", 6.0, 24.0, 5, 9.0))
        for key, alt_lo, alt_hi, max_patches, rad_alt in specs:
            pct = vals.get(key)
            if pct is None or pct <= 0:
                continue
            patches = max(1, int(round(max_patches * pct / 55.0)))
            for _ in range(patches):
                alt = rng.uniform(alt_lo, alt_hi)
                az = rng.uniform(0.0, 360.0)
                px, py = project(alt, az)
                if not (-60 <= px <= c.width() + 60 and -60 <= py <= c.height() + 60):
                    continue
                idx = int(clamp((90.0 - alt) / 90.0 * (len(ring) - 1), 0, len(ring) - 1))
                base = ring[idx]
                rx = max(9.0, Rz * rad_alt / 90.0 * (0.75 + 0.55 * pct / 100.0) * rng.uniform(0.75, 1.25))
                ry = rx * rng.uniform(0.32, 0.48)
                strength = 0.10 + 0.20 * pct / 100.0
                tint = "#d4dcf0" if key != "low" else "#bcc4d8"
                for scale_k, mix_k in ((1.0, 0.55), (0.72, 0.85), (0.45, 1.0)):
                    rr_x, rr_y = rx * scale_k, ry * scale_k
                    c.create_oval(px - rr_x, py - rr_y, px + rr_x, py + rr_y,
                                  fill=_mix_hex(base, tint, strength * mix_k), outline="")
        present = [v for v in vals.values() if v is not None]
        return vals.get("cloud") if vals.get("cloud") is not None else (sum(present) / len(present) if present else None)

    def _sky_state(self, ts, jd, lat, lon, ap_eff, nelm, combos, cap):
        """Everything that depends only on time, place and gear (not on zoom, pan or toggles): cached, so those redraws skip it."""
        key = (ts, lat, lon, round(ap_eff, 3), nelm, round(cap, 2), tuple((c["label"], round(c["mag"], 2)) for c in combos))
        if self._sky_cache and self._sky_cache[0] == key:
            return self._sky_cache[1]
        planets = []
        for name in PLANETS:
            st = planet_state(name, jd)
            alt, az = altaz(st["ra"], st["dec"], jd, lat, lon)
            planets.append((name, st, alt, az))
        state = {"stars": star_altaz(jd, lat, lon), "planets": planets, "moon": moon_info(ts, lat, lon),
                 "rows": rank_targets(ts, lat, lon, ap_eff, nelm, combos, cap)}
        self._sky_cache = (key, state)
        return state

    def draw_sky(self, table=True):
        c = self.sky_canvas
        c.begin_batch()
        try:
            self._draw_sky_inner(c, table)
        finally:
            c.end_batch()

    def _draw_sky_inner(self, c, table=True):
        c.delete("all")
        W, H, cx, cy, R = self.sky_geometry()
        z, (pan_x, pan_y) = self.sky_zoom, self.sky_pan
        fs = 1.0  # fixed pixel sizes: markers and fonts must not grow with the window
        f8 = ("Segoe UI", max(7, round(8 * fs)))
        f9b = ("Segoe UI", max(7, round(9 * fs)), "bold")
        f12b = ("Segoe UI", max(7, round(12 * fs)), "bold")
        ox, oy, Rz = cx + pan_x, cy + pan_y, R * z  # dome centre and radius on screen
        loc = self.cfg["location"]
        lat, lon = float(loc["lat"]), float(loc["lon"])
        ts = self.sky_ts
        jd = jd_from_ts(ts)
        off = self.analysis["offset"] if self.analysis else 0
        s = sun_pos(jd)
        sun_alt, sun_az = altaz(s["ra"], s["dec"], jd, lat, lon)
        cfg = self.cfg
        nelm = BORTLE_NELM.get(int(cfg["bortle"]), 5.6)
        sc = cfg["scope"]
        obs = float(sc.get("obstruction_mm", 0) or 0)
        ap_eff = math.sqrt(max(float(sc["aperture"]) ** 2 - obs * obs, 1.0))
        combos = build_combos(sc, cfg["eyepieces"], cfg["barlows"])
        cap = self.analysis["tonight"]["cap"] if self.analysis else 2 * ap_eff
        state = self._sky_state(ts, jd, lat, lon, ap_eff, nelm, combos, cap)
        mi = state["moon"]
        n_ring = 24
        gkey = (round(sun_alt, 2), n_ring)
        if not self._sky_grad_cache or self._sky_grad_cache[0] != gkey:
            self._sky_grad_cache = (gkey, ["#%02x%02x%02x" % rgb for rgb in sky_colors(sun_alt, n_ring)])
        ring = self._sky_grad_cache[1]  # index 0 = zenith ... n-1 = horizon (darker rim)
        # Soft horizon/rim glow behind the dome (blended with the page background).
        hcol = ring[-1]
        for extra, mix in ((18, 0.08), (11, 0.15), (5, 0.24)):
            rg = Rz + extra
            c.create_oval(ox - rg, oy - rg, ox + rg, oy + rg, fill=_mix_hex("#0a0d18", hcol, mix), outline="")
        for i in range(n_ring - 1, -1, -1):
            rr = Rz * (i + 1) / n_ring
            c.create_oval(ox - rr, oy - rr, ox + rr, oy + rr, fill=ring[i], outline="")
        c.create_oval(ox - Rz, oy - Rz, ox + Rz, oy + Rz, outline="#4a5d8f", width=2)
        for alt in (30, 60):
            r = Rz * (90 - alt) / 90.0
            c.create_oval(ox - r, oy - r, ox + r, oy + r, outline="#26335a", dash=(2, 4))
        c.create_line(ox, oy - Rz, ox, oy + Rz, fill="#1d2848")
        c.create_line(ox - Rz, oy, ox + Rz, oy, fill="#1d2848")

        def vis(x, y, m=20):
            return -m <= x <= W + m and -m <= y <= H + m

        for txt, x, y in (("N", ox, oy - Rz - 12), ("S", ox, oy + Rz + 12), ("E", ox - Rz - 12, oy), ("W", ox + Rz + 12, oy)):
            if vis(x, y, 0):
                c.create_text(x, y, text=txt, fill="#9fb2e0", font=f12b)
        if vis(ox, oy):
            c.create_text(ox + 4, oy - 4, text="zenith", fill="#3a4a78", font=f8, anchor="w")

        _sin, _cos, _d2r = math.sin, math.cos, math.pi / 180.0
        _scale = Rz / 90.0

        def project(alt, az):
            r = (90.0 - alt) * _scale
            ar = az * _d2r
            return ox - r * _sin(ar), oy - r * _cos(ar)

        # Subtle Moon halo when the Moon is above the horizon (scaled by altitude/illumination).
        if mi.get("alt", -90.0) > 0:
            mx, my = project(mi["alt"], mi["az"])
            idx = int(clamp((90.0 - mi["alt"]) / 90.0 * (n_ring - 1), 0, n_ring - 1))
            base_col = ring[idx]
            glow_strength = 0.45 + 0.55 * clamp(mi.get("illum", 0.0))
            for rad, mix in ((34 * z, 0.06), (22 * z, 0.11), (13 * z, 0.18)):
                rr = max(5.0, rad)
                c.create_oval(mx - rr, my - rr, mx + rr, my + rr,
                              fill=_mix_hex(base_col, "#f4ecc8", mix * glow_strength), outline="")

        sky = self.cfg["sky"]
        if sky["constellation_lines"] or sky["constellation_names"]:
            cset, err = get_constellations()
            if err and err != getattr(self, "_con_err", None):
                self._con_err = err
                log_error(err)
            ckey = (ts, lat, lon, id(cset))
            if not self._con_cache or self._con_cache[0] != ckey:
                self._con_cache = (ckey, {})
            cc = self._con_cache[1]
            if sky["constellation_lines"]:
                if "segs" not in cc:
                    cc["segs"] = cset.segments(jd, lat, lon)
                for alt1, az1, alt2, az2 in cc["segs"]:
                    x1, y1 = project(alt1, az1)
                    x2, y2 = project(alt2, az2)
                    if not (vis(x1, y1, 40) or vis(x2, y2, 40)):
                        continue
                    c.create_line(x1, y1, x2, y2, fill="#2f4a7a")
            if sky["constellation_names"]:
                if "labels" not in cc:
                    cc["labels"] = cset.label_positions(jd, lat, lon)
                for name, alt_c, az_c in cc["labels"]:
                    x, y = project(alt_c, az_c)
                    if vis(x, y):
                        c.create_text(x, y, text=name, fill="#4d6aa8", font=f8)

        hits = []  # (x, y, hit radius, key, payload): what a click at that spot selects

        s_alts, s_azs = state["stars"]
        name_lim = 1.3 + 1.5 * (z - 1.0)  # faintest star whose name is drawn: 1.3 at fit, ~2.8 at 2x, ~4.3 at 3x
        mag_lim = clamp(
            float(self.cfg["sky"].get("star_mag_limit", 5.6)),
            0.0,
            8.0,
        )
        if mag_lim > 0:
            fset, ferr = get_stars(
                [(h * 15.0, d) for _n, h, d, _m in BRIGHT_STARS],
                mag_lim,
            )
            if ferr and ferr != getattr(self, "_star_err", None):
                self._star_err = ferr
                log_error(ferr)

            skey = (ts, lat, lon, mag_lim, id(fset))  # pan, zoom and toggles reuse the last above-horizon list
            if getattr(self, "_star_vis", (None,))[0] != skey:
                self._star_vis = (skey, fset.visible(jd, lat, lon, mag_lim))
            snames = get_star_names() if z >= 2.0 else {}
            x_lo, x_hi, y_lo, y_hi = -20.0, W + 20.0, -20.0, H + 20.0
            for alt, az, mag, bv, hip in self._star_vis[1]:
                x, y = project(alt, az)
                if x < x_lo or x > x_hi or y < y_lo or y > y_hi:
                    continue  # off screen: no canvas item at all
                r = max(0.8, 2.6 - 0.45 * mag) * fs
                c.create_oval(x - r, y - r, x + r, y + r, fill=bv_color(bv), outline="")
                if mag <= name_lim:
                    nm = snames.get(str(hip))
                    if nm:
                        c.create_text(x + r + 3, y, text=nm, anchor="w", fill="#8e9bc4", font=f8)
        star_note = ""
        if mag_lim > 0:
            top = fset.mags[-1] if fset.mags else 0.0
            star_note = f"   stars {len(self._star_vis[1])} (to mag {min(mag_lim, top):.1f}, {fset.level or 'no star file'})"
        for (name, ra_h, dec, mag), alt, az in zip(BRIGHT_STARS, s_alts, s_azs):
            if alt <= 0:
                continue
            x, y = project(alt, az)
            if not vis(x, y):
                continue
            r = max(1.4, 3.3 - 0.85 * mag) * fs
            c.create_oval(x - r, y - r, x + r, y + r, fill="#e9eeff", outline="")
            if mag <= name_lim:
                c.create_text(x + r + 3, y, text=name, anchor="w", fill="#8e9bc4", font=f8)
            hits.append((x, y, max(8.0, r + 4), ("star", name), (name, ra_h, dec, mag, alt, az)))

        cloud_note = ""
        if sky.get("clouds"):
            cloud_cover = self._draw_cloud_layer(c, ts, ring, project, Rz, z)
            if cloud_cover is not None:
                cloud_note = f"   clouds {cloud_cover:.0f}%"
        rows = state["rows"]
        colors = {"Easy": "#4cc38a", "Moderate": "#e0b84c", "Hard": "#d98a52", "Beyond": "#6b7390"}
        for r in rows:
            if r["alt"] <= 3:
                continue
            x, y = project(r["alt"], r["az"])
            if not vis(x, y):
                continue
            col = colors[r["rating"]]
            m = 3 * fs
            kind = r["obj"]["kind"]
            if kind in ("OC", "GC"):
                c.create_oval(x - m, y - m, x + m, y + m, outline=col)
            elif kind == "GX":
                c.create_line(x - m, y, x, y - m, x + m, y, x, y + m, x - m, y, fill=col)
            else:
                c.create_rectangle(x - m, y - m, x + m, y + m, outline=col)
            if (r["rating"] in ("Easy", "Moderate") and r["alt"] > 12) or (z >= 2.5 and r["rating"] != "Beyond"):
                c.create_text(x + m + 3, y, text=r["obj"]["id"], anchor="w", fill=col, font=f8)
            hits.append((x, y, max(8.0, m + 5), ("dso", r["obj"]["id"]), r))

        planet_list = state["planets"]
        for name, st, alt, az in planet_list:
            if alt > 0:
                x, y = project(alt, az)
                if not vis(x, y):
                    continue
                r = (max(3.0, 6.5 - 0.8 * st["mag"]) if st["mag"] < 3 else 3.0) * fs
                c.create_oval(x - r, y - r, x + r, y + r, fill=PLANET_COLORS[name], outline="")
                c.create_text(x + r + 3, y, text=name, anchor="w", fill=PLANET_COLORS[name], font=f9b)
                hits.append((x, y, max(10.0, r + 4), ("planet", name), (name, st, alt, az)))
        if mi["alt"] > 0:
            x, y = project(mi["alt"], mi["az"])
            if vis(x, y):
                m = 11 * fs
                sx, sy = project(sun_alt, sun_az)  # also valid below the horizon: the bright limb faces the Sun
                th = math.atan2(sy - y, sx - x)
                ct, st_ = math.cos(th), math.sin(th)
                c.create_oval(x - m, y - m, x + m, y + m, fill="#23262e", outline="#5b6070")
                col = "#%02x%02x%02x" % moon_color(mi["alt"])
                dy = 2 * m / max(8, int(m * 2))
                for yy, x0, x1 in moon_phase_spans(m, mi["illum"]):
                    c.create_line(x + x0 * ct - yy * st_, y + x0 * st_ + yy * ct,
                                  x + x1 * ct - yy * st_, y + x1 * st_ + yy * ct, fill=col, width=dy + 1)
                c.create_text(x + m + 4, y, text=f"Moon {mi['illum'] * 100:.0f}%", anchor="w", fill=col, font=f9b)
                hits.append((x, y, m + 4, ("moon",), mi))
        if sun_alt > 0:
            x, y = project(sun_alt, sun_az)
            if vis(x, y):
                m = 9 * fs
                c.create_oval(x - m, y - m, x + m, y + m, fill="#ffd34a", outline="")
                c.create_text(x + m + 4, y, text="Sun: never view without a solar filter", anchor="w", fill="#ffe08a", font=f8)
                hits.append((x, y, m + 4, ("sun",), (sun_alt, sun_az)))
        for x, y, hr, key, _p in hits:
            if key == self.sky_sel:
                c.create_oval(x - hr, y - hr, x + hr, y + hr, outline="#ffffff", width=2)
        self.sky_hits = hits

        tz = timezone(timedelta(seconds=off))
        self.lbl_skytime.configure(text=datetime.fromtimestamp(ts, tz).strftime("%a %d %b  %H:%M"))
        self.lbl_skyinfo.configure(text=f"sun {sun_alt:+.0f} deg   Moon {mi['alt']:+.0f} deg, {mi['illum'] * 100:.0f}% lit   "
                                        f"green=easy yellow=moderate orange=hard in your scope   zoom {z:.1f}x{cloud_note}{star_note}")

        if not table:
            return
        visible = [r for r in rows if r["alt"] >= 10 and r["rating"] != "Beyond"]
        order = {"Easy": 0, "Moderate": 1, "Hard": 2}
        visible.sort(key=lambda r: (order[r["rating"]], r["obj"]["mag"]))
        lines = [f"{'Object':<9}{'Name':<20}{'Mag':>5}{'Alt':>5}{'Az':>5}{'Moon':>10} {'Rating':<9}View"]
        for r in visible[:40]:
            o = r["obj"]
            combo = r["combo"]
            moon = f"{r['sep']:.0f}d/-{r['drop']:.1f}" if r["drop"] > 0.05 else "-"
            lines.append(f"{o['id'][:8]:<9}{o['name'][:19]:<20}{o['mag']:>5.1f}{r['alt']:>4.0f}d{r['az']:>4.0f}d{moon:>10} "
                         f"{r['rating']:<9}" + (f"{combo['mag']:.0f}x" if combo else ""))
        lines.append("")
        lines.append("Moon: separation / magnitudes lost to lunar glare.")
        lines.append("")
        lines.append("Planets now:")
        for name, st, alt, az in planet_list:
            lines.append(f"  {name:<9} mag {st['mag']:>5.1f}   {fmt_angle(st['diam']):>10}   alt {alt:>4.0f}d  az {az:>4.0f}d" + ("" if alt > 0 else "   (below horizon)"))
        self.set_text(self.box_sky, "\n".join(lines))
