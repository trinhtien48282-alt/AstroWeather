"""AstroWeather configuration: file locations, defaults, load/save and the error log.

Stdlib only. No GUI, no astronomy.
"""
import copy
import json
import math
import os
from datetime import datetime

APP_NAME = "AstroWeather"
CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config"), APP_NAME)
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
CACHE_PATH = os.path.join(CONFIG_DIR, "cache.json")
LOG_PATH = os.path.join(CONFIG_DIR, "error.log")

DEFAULT_CONFIG = {
    "location": {"name": "Ca Mau, Vietnam", "lat": 9.1769, "lon": 105.1524},
    "units": {"temp": "C", "wind": "km/h"},
    "system_font": False,
    "bortle": 5,
    "auto_refresh_min": 30,
    "perf": {"numpy": True, "astropy": False},
    "planner": {"min_alt": 30, "kind": "All targets"},
    "camera": {"preset": "Custom"},
    # Sky-chart overlays: lines and names stay off so an upgrade does not change the chart; star_mag_limit is the faintest
    # catalogue star drawn (0 = only the named bright stars, max 8 to match the chart slider/Bortle limits).
    "sky": {"constellation_lines": False, "constellation_names": False, "star_mag_limit": 5.6, "clouds": False},
    # Appearance: shared atmosphere backdrop (off/subtle/full), procedural clouds/stars, motion,
    # transparent panels, idle UI fade and the cursor light/ripple overlay.
    "appearance": {"atmosphere": "full", "clouds": True, "stars": True, "motion": True, "reduce_motion": False,
                   "transparent_ui": False, "idle_fade": False, "idle_fade_seconds": 60, "cursor_light": False},
    "scope": {"name": "D76F700", "aperture": 76.0, "focal_length": 700.0, "obstruction_mm": 0.0, "mount": "AZ"},
    "eyepieces": [
        {"name": "20 mm", "fl": 20.0, "afov": 35.0},
        {"name": "12.5 mm", "fl": 12.5, "afov": 35.0},
        {"name": "4 mm", "fl": 4.0, "afov": 35.0},
    ],
    "barlows": [
        {"name": "1.5x Barlow", "factor": 1.5},
        {"name": "2x Barlow", "factor": 2.0},
    ],
}


def log_error(msg):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 512 * 1024:
            os.replace(LOG_PATH, LOG_PATH + ".old")
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")
    except OSError:
        pass


def _finite_float(value, default, low=None, high=None):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(result):
        return default
    if low is not None and result < low:
        return default
    if high is not None and result > high:
        return default
    return result


def _sanitize_config(cfg):
    # Dict sections: never let a wrong JSON type replace the defaults with a scalar/list.
    for key in ("units", "perf", "planner", "camera", "sky", "appearance", "scope"):
        default = DEFAULT_CONFIG[key]
        sec = cfg.get(key)
        if not isinstance(sec, dict):
            cfg[key] = copy.deepcopy(default)
            continue
        merged = copy.deepcopy(default)
        merged.update(sec)
        cfg[key] = merged

    if not isinstance(cfg.get("system_font"), bool):
        cfg["system_font"] = DEFAULT_CONFIG["system_font"]
    refresh = cfg.get("auto_refresh_min")
    if isinstance(refresh, bool):
        refresh = DEFAULT_CONFIG["auto_refresh_min"]
    refresh = _finite_float(refresh, DEFAULT_CONFIG["auto_refresh_min"])
    # minutes; clamp so minutes * 60000 fits a signed 32-bit Qt timer interval
    cfg["auto_refresh_min"] = int(min(35791.0, max(10.0, refresh)))

    units = cfg["units"]
    if units.get("temp") not in ("C", "F"):
        units["temp"] = DEFAULT_CONFIG["units"]["temp"]
    if units.get("wind") not in ("km/h", "m/s", "mph"):
        units["wind"] = DEFAULT_CONFIG["units"]["wind"]

    perf = cfg["perf"]
    for key in ("numpy", "astropy"):
        if not isinstance(perf.get(key), bool):
            perf[key] = DEFAULT_CONFIG["perf"][key]

    planner = cfg["planner"]
    planner["min_alt"] = _finite_float(planner.get("min_alt"), DEFAULT_CONFIG["planner"]["min_alt"], -90.0, 90.0)
    if not isinstance(planner.get("kind"), str) or not planner["kind"]:
        planner["kind"] = DEFAULT_CONFIG["planner"]["kind"]

    camera = cfg["camera"]
    if not isinstance(camera.get("preset"), str) or not camera["preset"]:
        camera["preset"] = DEFAULT_CONFIG["camera"]["preset"]

    sky = cfg["sky"]
    for key in ("constellation_lines", "constellation_names", "clouds"):
        if not isinstance(sky.get(key), bool):
            sky[key] = DEFAULT_CONFIG["sky"][key]
    sky["star_mag_limit"] = _finite_float(sky.get("star_mag_limit"), DEFAULT_CONFIG["sky"]["star_mag_limit"], 0.0, 8.0)

    appearance = cfg["appearance"]
    mode = appearance.get("atmosphere")
    if isinstance(mode, str) and mode.strip().lower() in ("off", "subtle", "full"):
        appearance["atmosphere"] = mode.strip().lower()
    else:
        appearance["atmosphere"] = DEFAULT_CONFIG["appearance"]["atmosphere"]
    for key in ("clouds", "stars", "motion", "reduce_motion", "transparent_ui", "idle_fade", "cursor_light"):
        if not isinstance(appearance.get(key), bool):
            appearance[key] = DEFAULT_CONFIG["appearance"][key]
    # Idle-fade delay: 5 seconds to 1 hour; minutes * 60000 must also fit a signed 32-bit Qt timer.
    appearance["idle_fade_seconds"] = int(_finite_float(
        appearance.get("idle_fade_seconds"), DEFAULT_CONFIG["appearance"]["idle_fade_seconds"], 5.0, 3600.0))

    loc = cfg.get("location")
    try:
        lat, lon = float(loc["lat"]), float(loc["lon"])
    except (TypeError, ValueError, KeyError):
        cfg["location"] = copy.deepcopy(DEFAULT_CONFIG["location"])
    else:
        if not (isinstance(loc, dict) and math.isfinite(lat) and math.isfinite(lon)
                and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            cfg["location"] = copy.deepcopy(DEFAULT_CONFIG["location"])
        else:
            name = loc.get("name")
            cfg["location"] = {"name": name if isinstance(name, str) and name else DEFAULT_CONFIG["location"]["name"],
                               "lat": lat, "lon": lon}

    scope = cfg["scope"]
    ap = _finite_float(scope.get("aperture"), DEFAULT_CONFIG["scope"]["aperture"], low=1e-9)
    fl = _finite_float(scope.get("focal_length"), DEFAULT_CONFIG["scope"]["focal_length"], low=1e-9)
    obs = _finite_float(scope.get("obstruction_mm"), DEFAULT_CONFIG["scope"]["obstruction_mm"], low=0.0)
    if obs >= ap:
        obs = DEFAULT_CONFIG["scope"]["obstruction_mm"]
    scope["aperture"], scope["focal_length"], scope["obstruction_mm"] = ap, fl, obs
    if not isinstance(scope.get("name"), str) or not scope["name"]:
        scope["name"] = DEFAULT_CONFIG["scope"]["name"]
    if not isinstance(scope.get("mount"), str) or not scope["mount"].strip():
        scope["mount"] = DEFAULT_CONFIG["scope"]["mount"]

    eyepieces = cfg.get("eyepieces")
    if not isinstance(eyepieces, list):
        eyepieces = copy.deepcopy(DEFAULT_CONFIG["eyepieces"])
    else:
        clean = []
        for ep in eyepieces:
            if not isinstance(ep, dict):
                continue
            fl = _finite_float(ep.get("fl"), None, low=1e-9)
            afov = _finite_float(ep.get("afov"), None, low=1e-9)
            name = ep.get("name")
            if fl is None or afov is None or not isinstance(name, str) or not name:
                continue
            clean.append({"name": name, "fl": fl, "afov": afov})
        eyepieces = clean or copy.deepcopy(DEFAULT_CONFIG["eyepieces"])
    cfg["eyepieces"] = eyepieces

    barlows = cfg.get("barlows")
    if not isinstance(barlows, list):
        barlows = copy.deepcopy(DEFAULT_CONFIG["barlows"])
    else:
        clean = []
        for b in barlows:
            if not isinstance(b, dict):
                continue
            factor = _finite_float(b.get("factor"), None, low=1e-9)
            name = b.get("name")
            if factor is None or not isinstance(name, str) or not name:
                continue
            clean.append({"name": name, "factor": factor})
        barlows = clean
    cfg["barlows"] = barlows


def load_config():
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            for key in DEFAULT_CONFIG:
                if key in loaded:
                    cfg[key] = copy.deepcopy(loaded[key]) if isinstance(loaded[key], (dict, list)) else loaded[key]
    except FileNotFoundError:
        pass
    except Exception as e:
        log_error(f"config load failed: {e}")
    _sanitize_config(cfg)
    try:
        cfg["bortle"] = min(9, max(1, int(cfg["bortle"])))
    except (TypeError, ValueError, OverflowError):
        cfg["bortle"] = DEFAULT_CONFIG["bortle"]
    return cfg


def save_config(cfg):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        os.replace(tmp, CONFIG_PATH)
    except Exception as e:
        log_error(f"config save failed: {e}")
