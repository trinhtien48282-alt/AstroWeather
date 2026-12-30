"""Colours, sizes, table layouts and small presentation helpers shared by the GUI pages."""
from astro.sky_style import sky_colors
from mathutil import clamp, conv_dtemp, conv_temp, conv_wind  # noqa: F401  (re-exported for the pages)


CARD = "#1b1b1b"
SUB_CARD = "#141822"
DEEP = "#0b1020"
SIDEBAR = "#101216"
NAV_ACTIVE = "#232a36"
ACCENT = "#1f6aa5"

# Shared control/panel tokens: keep colours, radii and state colours in one place so
# every page renders the same buttons, inputs, panels and muted text.
CARD_RADIUS = 10
SUB_CARD_RADIUS = 7
PANEL_RADIUS = 6
PANEL_PADDING = 6
BORDER = "#29334a"
BORDER_SOFT = "#1e2840"
ACCENT_HOVER = "#2a7fc4"
ACCENT_PRESSED = "#185380"
SECONDARY_BG = "#2b2b2b"
SECONDARY_HOVER = "#3a3a3a"
SECONDARY_PRESSED = "#232323"
GHOST_HOVER = "#232830"
GHOST_PRESSED = "#1a202b"
DISABLED_BG = "#1c2432"
DISABLED_FG = "#6b7390"
FOCUS = "#5ec8ff"
TEXT = "#d0d4dc"
TEXT_BRIGHT = "#e2e8f6"
TEXT_STRONG = "#f0f4ff"
MUTED = "#8a93a6"
INFO = "#a9b8d6"
SUBTLE = "#6b7390"

PLANET_COLORS = {"Mercury": "#b8b0a0", "Venus": "#fff2c0", "Mars": "#ff8a5c", "Jupiter": "#f0d9a8",
                 "Saturn": "#e8d28a", "Uranus": "#9be8e8", "Neptune": "#7ea0ff"}


def score_color(s):
    s = clamp(s)
    stops = [(0, (176, 52, 52)), (35, (214, 120, 52)), (60, (214, 186, 62)), (100, (52, 160, 96))]
    for (x0, c0), (x1, c1) in zip(stops, stops[1:]):
        if s <= x1:
            t = (s - x0) / (x1 - x0)
            return "#%02x%02x%02x" % tuple(int(c0[k] + (c1[k] - c0[k]) * t) for k in range(3))
    return "#34a060"


def text_on(hexcolor):
    r, g, b = int(hexcolor[1:3], 16), int(hexcolor[3:5], 16), int(hexcolor[5:7], 16)
    return "#101010" if (0.299 * r + 0.587 * g + 0.114 * b) > 135 else "#f4f4f4"


ALT_W, ALT_H = 600, 300
ALT_BANDS = ["#3d6a9e", "#2a3a6a", "#1a2650", "#101a3a", "#0a0d18"]
ALT_COLORS = ["#5ec8ff", "#ff9f5e", "#7ee787", "#ff7ab8", "#c9a7ff", "#f2e05e", "#6fe3d0", "#ff6b6b"]
CAM_MODES = ["Prime focus (camera at the focuser)", "Phone at the eyepiece (afocal)"]
BAND_COLORS = ["#d8b24a", "#b9783c", "#455a8f", "#27345f", "#0f1630"]
BAND_NAMES = ["day", "civil twilight", "nautical twilight", "astronomical twilight", "full night"]
HEAT_ROWS = [("Light", "band"), ("Moon altitude", "moon"), ("Cloud total %", "cloud"), ("   low %", "low"),
             ("   mid %", "mid"), ("   high %", "high"), ("Rain chance %", "rain"), ("Transparency", "trans"),
             ("Seeing (est.)", "seeing"), ("Wind", "wind"), ("Gusts", "gust"), ("Humidity %", "rh"),
             ("Dew margin", "dew"), ("Temperature", "temp"), ("DEEP-SKY score", "dso"), ("PLANETARY score", "planet")]
CW, RH, HDR, LBLW = 31, 25, 42, 132
LEVEL_COLORS = {"good": "#4cc38a", "info": INFO, "warn": "#e0b84c", "bad": "#e06c6c"}


def fmt_temp(c, units):
    return f"{c * 9 / 5 + 32:.0f}F" if units.get("temp") == "F" else f"{c:.0f}C"


def tonight_gradient_colors(sun_alt):
    """Return (top_hex, bottom_hex) for the Tonight tab background based on solar altitude."""
    top, bot = sky_colors(sun_alt, 2)
    return ("#%02x%02x%02x" % top, "#%02x%02x%02x" % bot)
