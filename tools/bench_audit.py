"""Reproducible performance / memory audit benchmark for AstroWeather.

Run from the repository root:
    .venv\\Scripts\\python.exe tools\\bench_audit.py

Covers:
  * star catalog load (binary AWST and JSON fallback) time + tracemalloc peak
  * offscreen sky-chart cold/warm draw with ~19k catalog stars (star_mag_limit=7.2)
  * tracemalloc peak and process working set during the cold draw
  * cProfile top functions for a warm draw + canvas paint
  * planner and weather-analysis timings on a deterministic 48-hour forecast
"""
import copy
import cProfile
import io
import os
import pstats
import statistics
import sys
import tempfile
import time
import tracemalloc
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
# Keep the benchmark away from the user's real config/cache/log.
os.environ["APPDATA"] = os.path.join(tempfile.gettempdir(), "astroweather-bench-audit")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from astro import stars  # noqa: E402
from astro.catalog import BRIGHT_STARS  # noqa: E402
from astro.constellations import data_dir  # noqa: E402
from config import DEFAULT_CONFIG  # noqa: E402
from planner import planner  # noqa: E402
from weather import api  # noqa: E402
from weather.analysis import analyze  # noqa: E402


def working_set_mb():
    """Best-effort Windows process working set (None on other platforms)."""
    try:
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

        pmc = PMC()
        pmc.cb = ctypes.sizeof(pmc)
        k32, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        if not psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
            return None
        return pmc.WorkingSetSize / (1024 * 1024), pmc.PeakWorkingSetSize / (1024 * 1024)
    except Exception:
        return None


def named_list():
    return [(h * 15.0, d) for _n, h, d, _m in BRIGHT_STARS]


def bench_catalog():
    named = named_list()
    samples, st, err = [], None, None
    for _ in range(5):
        stars._CACHE.clear()
        t = time.perf_counter()
        st, err = stars.get_stars(named, 7.2)
        samples.append(time.perf_counter() - t)
    stars._CACHE.clear()
    tracemalloc.start()
    t = time.perf_counter()
    st, err = stars.get_stars(named, 7.2)
    dt = time.perf_counter() - t
    cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    vis_t = time.perf_counter()
    vis = st.visible(2450000.5, 9.1769, 105.1524, 7.2) if st is not None else []
    vis_dt = time.perf_counter() - vis_t
    print(f"catalog binary: level={st.level if st else None} stars={len(st.rows) if st else 0} "
          f"visible={len(vis)} err={err!r} load plain median={statistics.median(samples) * 1000:.1f} ms "
          f"min={min(samples) * 1000:.1f} ms traced={dt * 1000:.1f} ms "
          f"tracemalloc cur={cur / 1e6:.2f} MB peak={peak / 1e6:.2f} MB "
          f"visible_math={vis_dt * 1000:.1f} ms")
    # JSON fallback (same data, parsed from stars.8.json) for comparison.
    import json
    path = os.path.join(data_dir(), "stars.8.json")
    tracemalloc.start()
    t = time.perf_counter()
    with open(path, "r", encoding="utf-8") as f:
        doc = json.load(f)
    js = stars.StarSet(stars.parse_stars(doc), named)
    dt_json = time.perf_counter() - t
    cur_j, peak_j = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    del doc
    print(f"catalog JSON:   stars={len(js.rows)} traced load={dt_json * 1000:.1f} ms "
          f"tracemalloc cur={cur_j / 1e6:.2f} MB peak={peak_j / 1e6:.2f} MB")


def bench_sky():
    from PySide6.QtWidgets import QApplication
    from gui.app import AstroApp

    app = QApplication.instance() or QApplication([])
    w = AstroApp()
    w.resize(1260, 820)
    w.show()
    w.cfg["sky"]["star_mag_limit"] = 7.2
    w.cfg["sky"]["constellation_lines"] = True
    w.cfg["sky"]["constellation_names"] = True
    stars._CACHE.clear()  # cold catalog load in the first draw
    ws = working_set_mb()
    tracemalloc.start()
    t = time.perf_counter()
    w.show_page("sky")
    app.processEvents()
    cold_dt = time.perf_counter() - t
    cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    ws_after = working_set_mb()
    n_items = len(w.sky_canvas.items)
    n_vis = len(w._star_vis[1]) if getattr(w, "_star_vis", None) else 0
    print(f"sky cold draw (traced): {cold_dt * 1000:.1f} ms items={n_items} visible_stars={n_vis} "
          f"tracemalloc peak={peak / 1e6:.2f} MB"
          + (f" working_set={ws[0]:.1f}->{ws_after[0]:.1f} MB (peak {ws_after[1]:.1f} MB)"
             if ws and ws_after else ""))

    # Realistic (untraced) redraw with a cold catalog cache and no cached visible list.
    stars._CACHE.clear()
    if hasattr(w, "_star_vis"):
        delattr(w, "_star_vis")
    t = time.perf_counter()
    w.draw_sky()
    cold_plain = time.perf_counter() - t
    print(f"sky redraw with cold catalog (untraced): {cold_plain * 1000:.1f} ms")

    N = 20
    builds, paints = [], []
    for _ in range(2):  # warm-up
        w.draw_sky(); w.sky_canvas.grab()
    for _ in range(N):
        t = time.perf_counter(); w.draw_sky(); builds.append(time.perf_counter() - t)
        t = time.perf_counter(); w.sky_canvas.grab(); paints.append(time.perf_counter() - t)
    print(f"sky warm {N} runs: items={len(w.sky_canvas.items)} "
          f"build median={statistics.median(builds) * 1000:.1f} ms "
          f"paint median={statistics.median(paints) * 1000:.1f} ms "
          f"build p95={sorted(builds)[int(0.95 * (N - 1))] * 1000:.1f} ms")

    pr = cProfile.Profile()
    pr.enable()
    w.draw_sky()
    w.sky_canvas.grab()
    pr.disable()
    s = io.StringIO()
    pstats.Stats(pr, stream=s).sort_stats("cumulative").print_stats(18)
    print("cProfile warm draw_sky + grab (top cumulative):")
    print(s.getvalue())
    s = io.StringIO()
    pstats.Stats(pr, stream=s).sort_stats("tottime").print_stats(12)
    print("cProfile warm draw_sky + grab (top tottime):")
    print(s.getvalue())
    w.close()


def _make_wx(times):
    n = len(times)
    cols = {k: [1.0] * n for k in api.BASE_VARS + api.UPPER_VARS}
    cols.update({
        "temperature_2m": [26.0] * n, "relative_humidity_2m": [70.0] * n,
        "dew_point_2m": [19.0] * n, "surface_pressure": [1010.0] * n,
        "precipitation_probability": [5.0] * n, "precipitation": [0.0] * n,
        "cloud_cover": [15.0] * n, "cloud_cover_low": [10.0] * n,
        "cloud_cover_mid": [10.0] * n, "cloud_cover_high": [20.0] * n,
        "visibility": [24000.0] * n, "wind_speed_10m": [8.0] * n,
        "wind_direction_10m": [90.0] * n, "wind_gusts_10m": [12.0] * n,
        "cape": [20.0] * n, "wind_speed_250hPa": [32.0] * n,
        "wind_speed_300hPa": [28.0] * n, "time": times,
    })
    return {"hourly": cols, "utc_offset_seconds": 7 * 3600, "elevation": 5.0}


def bench_weather_and_planner():
    t0 = int(datetime(2026, 10, 14, 10, 0, tzinfo=timezone.utc).timestamp())
    times = [t0 + i * 3600 for i in range(48)]
    aq = {"hourly": {"time": times, "aerosol_optical_depth": [0.1] * 48, "pm2_5": [5.0] * 48}}
    wx = _make_wx(times)
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    n = 20
    samples = []
    analysis = None
    for _ in range(n):
        t = time.perf_counter()
        analysis = analyze(wx, aq, copy.deepcopy(cfg), t0 + 2 * 3600)
        samples.append(time.perf_counter() - t)
    print(f"weather analyze (48h): median={statistics.median(samples) * 1000:.1f} ms "
          f"min={min(samples) * 1000:.1f} ms max={max(samples) * 1000:.1f} ms")
    if not planner.HAVE_NUMPY:
        print("planner: NumPy unavailable, skipped")
        return
    win = analysis["tonight"]["win"]
    p0 = max(win["start"], analysis["hours"][0]["ts"])
    p1 = min(win["end"], analysis["hours"][-1]["ts"] + 3599)
    planner.run_planner(p0, p1, analysis["hours"], copy.deepcopy(cfg), analysis["offset"], 20.0, 600.0, 5.0)
    samples = []
    res = None
    for _ in range(5):
        t = time.perf_counter()
        res = planner.run_planner(p0, p1, analysis["hours"], copy.deepcopy(cfg),
                                  analysis["offset"], 20.0, 600.0, 5.0)
        samples.append(time.perf_counter() - t)
    rows = res[0] if isinstance(res, tuple) else res
    print(f"planner: rows={len(rows)} median={statistics.median(samples) * 1000:.1f} ms "
          f"min={min(samples) * 1000:.1f} ms max={max(samples) * 1000:.1f} ms")


if __name__ == "__main__":
    bench_catalog()
    bench_sky()
    bench_weather_and_planner()
