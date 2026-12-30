# AstroWeather Testing & Reliability Audit

**Date:** 2026-12-25  
**Baseline:** commit `1cd9779` (`Release v1.1.0`) plus uncommitted audit changes  
**Environment:** Windows, Python 3.12.15 in `.venv`, PySide6 / NumPy installed; Astropy, Pillow and pystray not installed; PyInstaller not installed; Qt offscreen platform for GUI tests.

## 1. Executive Summary

- **Full test suite:** 531 passed, 0 failed, 0 skipped (34.50 s plain; 43.07 s under coverage).
- **Code coverage (`src/`):** 95% — 4,717 statements, 237 missed.
- **Property tests:** 5 new Hypothesis suites covering math/astronomy, weather parsing, config/catalog data, GUI logic and offscreen page integration. No Hypothesis failures remain in the final suite.
- **Mutation testing (targeted):** 1,084 mutants over 5 core modules using the math/property test selection: **784 killed (72.3%), 287 survived (26.5%), 13 no-tests (1.2%)**. Surviving mutants expose weak exact-value oracles in `scoring.py`, `optics.py` and `camera.py`; many others are equivalent mutants. Details in §5.
- **Verified production fixes:** 19 source files under `src/` hardened (NaN/inf, malformed API/GeoJSON/config inputs, planner direct-API validation, unstable angular separation formula, GUI input/cache issues). No critical security issue found.
- **Static analysis:** Ruff reports 114 findings in `src/` (style/pre-existing debt plus a few unused imports/variables); mypy reports 33 errors in 12 files (mostly optional stubs, PySide6 `destroy` override incompatibilities, and unannotated caches). See §6.
- **Performance/memory:** ~19k-star sky view (mag limit 7.2) loads a 41,376-row binary star set in ~0.37 s (median; first load) with ~10.8 MB tracemalloc peak; cold catalog + sky redraw ~384 ms untraced; warm redraw ~40 ms build + ~165 ms offscreen paint; whole-process working set ~106 MB after cold draw. Details in §7.
- **Packaging/launch:** Wheel builds cleanly (1.92 MB, 83 entries), contains packages, binary catalogs and icon, excludes large JSON/archive/optimized assets; extracted wheel launches offscreen, builds all six pages and loads its icon. PyInstaller build was not run because PyInstaller is not installed. See §8.

## 2. Architecture Overview

- `src/astro/` — pure-Python astronomy core and optional NumPy engine (`core.py`, `sun_moon.py`, `planets.py`, `numpy_engine.py`, `sky_style.py`, `catalog.py`); GeoJSON/binary catalog loaders (`stars.py`, `constellations.py`, `dso_layer.py`, `star_catalog_binary.py`, `dso_catalog_binary.py`); bundled data under `src/astro/data/`.
- `src/astronomy/` — pure calculation modules: scoring, optics, camera, planner positions/recommendations (`scoring.py`, `optics.py`, `camera.py`, `planner.py` is under `src/planner/`).
- `src/planner/` — planner target catalog, engine selection (Astropy / NumPy / scalar fallback) and ranking (`run_planner`).
- `src/weather/` — Open-Meteo HTTP layer (`api.py`), geocoding (`geocoding.py`) and forecast analysis (`analysis.py`).
- `src/config/` — config schema/defaults, JSON load/save, sanitization and error log.
- `src/gui/` — thin Tk-compatible Qt layer (`qt.py`), offscreen-testable page mixins (`tonight_page.py`, `forecast_page.py`, `planner_page.py`, `sky_page.py`, `calculators_page.py`, `settings_page.py`, `altitude_graph.py`) and shell/worker plumbing (`app.py`).
- `src/astroweather/` — package entry point / desktop shell; `main.py` and `pyproject.toml` script `astroweather = astroweather:main`.
- `src/wiki/` — Wikipedia summary lookup with fallback/error handling.
- `tests/` — original unit tests plus new Hypothesis property suites; `tools/` — benchmark scripts; `scripts/test_star_catalog_binary.py` — standalone binary-catalog verifier.

## 3. Test Infrastructure

Added:

| File | Purpose |
|---|---|
| `tests/conftest.py` | Shared `sys.path` setup, offscreen Qt, restore `numpy_engine.PERF` after each test, register Hypothesis `mutmut` profile suppressing `differing_executors`. |
| `tests/test_properties_math.py` | Hypothesis + example tests for mathutil, astronomy core/sun/moon/planets, scoring, optics, camera, planner engines and validation. |
| `tests/test_properties_weather.py` | Weather API/analysis/insights properties, malformed payloads, NaN/inf, leap years/timestamp boundaries, geocoding/wiki fallback. |
| `tests/test_properties_config_data.py` | Config load/sanitization, sky style, star/DSO/constellation parsing, binary catalog round-trips/fuzz/malformed files, NumPy engine consistency. |
| `tests/test_properties_gui.py` | Offscreen Qt widget/property tests and GUI logic hot paths. |
| `tests/test_properties_pages.py` | Offscreen integration of real page logic against deterministic 48 h synthetic forecast (Tonight, Forecast, Planner, Sky chart, Settings, altitude graph) with no network/clock dependence. |
| `tools/bench_audit.py` | Reproducible catalog/sky/planner/weather benchmark with tracemalloc, working-set and cProfile output. |

Fixes to test/verification infrastructure:

- `scripts/test_star_catalog_binary.py` had stale `ROOT/data` paths and crashed pytest collection. Paths now point to `src/astro/data` and `src/`; it passes for `stars.6` (5,044 records), `stars.8` (41,411) and `stars.14` (118,216).
- `pyproject.toml` now sets `[tool.pytest.ini_options] testpaths = ["tests"]`, so bare `pytest` collects only the real suite (531 tests) and does not execute standalone scripts.

Test-expectation corrections made during audit (test assumptions, not production bugs):

- Star/constellation longitude contract accepts `[-180, 360]` before normalization.
- `score_transparency(None, 0.6, 100, 1) == 22.0` matches documented default penalty.
- `suggest_combo` output follows documented behavior; `_horizon_cut` tests use non-degenerate inputs; averaging helpers intentionally tolerate `None`.

## 4. Final Test & Coverage Results

Commands:

```powershell
.venv\Scripts\python.exe -m pytest tests -q
.venv\Scripts\python.exe -m pytest -q --collect-only
.venv\Scripts\python.exe -m coverage run --source=src -m pytest tests -q
.venv\Scripts\python.exe -m coverage report -m
```

Result: **531 passed in 34.50s** (final plain run); **531 passed in 43.07s** under coverage. Coverage: **95% total (4,717 statements, 237 missed)**.

Notable module coverage:

| Module | Cover | Notes |
|---|---:|---|
| `src/astronomy/{scoring,optics,camera}.py`, `src/mathutil/__init__.py` | 99% / 97% / 100% / 100% | Property + validation tests. |
| `src/astro/{core,stars,planets,constellations,dso_layer,numpy_engine}.py` | 100% / 100% / 100% / 99% / 97% / 99% | Malformed data/cache/NumPy parity tests. |
| `src/weather/{analysis,api,geocoding}.py`, `src/wiki/__init__.py` | 99% / 100% / 100% / 100% | Malformed/network payload tests. |
| `src/gui/{app,qt,sky_page,settings_page,calculators_page,planner_page,altitude_graph}.py` | 96% / 96% / 98% / 99% / 98% / 98% / 99% | Offscreen integration and widget tests. |
| `src/planner/planner.py` | 85% | Missing lines are mainly Astropy engine and some fallback branches. |
| `src/astro/star_catalog_binary.py` | 61% | Writer/validation error paths; script verifies real files. |
| `src/gui/tray.py`, `src/astroweather/app.py` | 0% / 17% | Optional tray and desktop shell largely untested (see §9). |
| `src/config/__init__.py` | 91% | Mostly error-log/OSError branches. |

## 5. Mutation Testing

Tool/version: `mutmut 3.10.0` (`.venv\Scripts\mutmut.exe`; `python -m mutmut` hits a Windows spawn pickling bug). Scope: `src/astronomy/scoring.py`, `src/astronomy/optics.py`, `src/astronomy/camera.py`, `src/mathutil/__init__.py`, `src/astro/core.py`; selected tests: `tests/test_properties_math.py`, `tests/test_scores.py`; `pytest_add_cli_args = ["-q","-x","-p","no:cacheprovider","--hypothesis-profile=mutmut"]`; `max-children=8`; 1.11 mutations/s.

Final result: **1,084 mutants — 784 killed, 287 survived, 13 no tests**.

| Module | Total | Killed | Survived | No tests |
|---|---:|---:|---:|---:|
| `src/astro/core.py` | 173 | 165 | 8 | 0 |
| `src/astronomy/camera.py` | 90 | 60 | 30 | 0 |
| `src/astronomy/optics.py` | 312 | 196 | 116 | 0 |
| `src/astronomy/scoring.py` | 422 | 282 | 127 | 13 (`sky_nelm` not covered by selected tests) |
| `src/mathutil/__init__.py` | 87 | 81 | 6 | 0 |

Survivor review:

- **Equivalent / near-equivalent mutants:** `core.altaz` clamp upper bound (`1.0` → `2.0`/omitted; `sin_alt` is mathematically within `[-1,1]`), `altaz` `+math.pi` vs `-math.pi` modulo 360 (same angle), `precess` clamp bounds, `piecewise` `<=` vs `<` at first breakpoint (first segment returns same y at the breakpoint), and error-message `ValueError(None/"XX...")` mutants.
- **Weak oracle gaps (real follow-up work):** `camera_numbers` exact formulas (`fov_h`, `ideal_lo`), validation boundaries (`fl <= 1`, `w_px < 0` survived); `quality_note` exact strings/boundary `pupil > 7.0` vs `>=`; `score_seeing` / `score_transparency` / `score_dew` / `score_wind` piecewise thresholds and exact values; `score_seeing`, `score_transparency`, `score_dew`, `score_wind` return constants/branches; `moon_score_from_drop`, `seeing_label`, `verdict` exact outcomes. Current property tests assert domains/bounds/monotonicity more than exact values, which explains high line coverage but lower mutation score.
- **Recommendation:** add exact-value parametrized tests for scoring/optics/camera formulas and boundaries, add a direct test for `sky_nelm`, then rerun the same mutation scope to track score improvement.

## 6. Static Analysis

Commands:

```powershell
.venv\Scripts\ruff.exe check src --statistics
.venv\Scripts\mypy.exe src
```

**Ruff:** 114 findings in `src/` (not auto-fixed). Top rules: ISC004 19, BLE001 16, UP031 16, I001 13, RUF059 13, TRY004 11, F401 5, RUF007 5, SIM115 4, PLR0124 3, F841 3, plus small counts of UP035, PYI034, UP037, PLW0127, S110. Several findings are intentional/expected in this codebase (broad exception handling at UI/network boundaries, Tk-style printf formatting, unused unpacked tuple names, `x != x` NaN checks). Unused imports/variables in `sky_page.py`, `tonight_page.py`, `planner.py`, `weather/analysis.py` are non-behavioral cleanup candidates.

**Mypy:** 33 errors in 12 files. Categories:
- Optional dependency stubs absent: `pystray`/`PIL` (`gui/tray.py`), `astropy` (`planner/planner.py`).
- PySide6/Qt override incompatibilities for `_LayoutMixin.destroy` across `gui/qt.py` widgets and `AstroApp`.
- Missing container annotations: `_CACHE` (`constellations.py`, `stars.py`, `dso_layer.py`), `_FONT_CACHE` (`gui/qt.py`), `numpy_engine.np = None`.
- Reused exception variable `e` in `stars.py` (`get_stars`), `DsoRecord` unpack typing in `dso_catalog_binary.py:92`, and script-level `E` annotations in `src/fixes/*.py` (these fixer scripts are excluded from the wheel).

These are documented as pre-existing/type-debt items rather than risked refactors.

## 7. Performance & Memory

Commands:

```powershell
.venv\Scripts\python.exe tools\bench_audit.py
.venv\Scripts\python.exe tools\bench_sky.py
```

Single-machine offscreen measurements (not hardware-normalized; tracemalloc runs are marked and include instrumentation overhead):

- **Star catalog (`stars.8` binary `.awst`, 41,376 rows after excluding 35 named bright stars):** plain load median **371.1 ms** (min 296.5 ms); traced load 2,067 ms; tracemalloc current **10.39 MB**, peak **10.75 MB**; `visible()` math 29.0 ms for 9,667 above-horizon stars at a fixed test epoch. JSON fallback (`stars.8.json`) took 2.39 s traced and **44.20 MB** current / **44.55 MB** peak (~4× binary memory).
- **Sky chart with `star_mag_limit=7.2` (19,019 stars within magnitude prefix; 9,248 above horizon at benchmark time):**
  - Cold draw traced: 3,992 ms, 9,804 canvas items, tracemalloc peak **20.66 MB**; process working set **85.2 → 106.1 MB**, peak **168.8 MB**.
  - Untraced redraw with cold catalog cache: **384.1 ms**.
  - Warm redraw (20 runs): build median **39.9 ms** (p95 58.9 ms), offscreen canvas paint median **164.6 ms**.
  - cProfile warm draw + grab: 315k calls in 0.407 s; top cumulative: `paintEvent` 0.317 s (`grab` total 0.318 s), `draw_sky` 0.089 s, `drawEllipse` 0.053 s (9,313 calls), `_item_box` 0.066 s (9,804 calls), `bv_color` 0.009 s. Main hot spots are Qt painting of ~9.8k items and per-item Python geometry bookkeeping in `qt.py`, not star visibility math.
- **Default config (`bench_sky.py`, star limit 5.6):** 540–962 canvas items depending on constellation lines/names; build median 2.4–4.0 ms, paint median 14.2–21.7 ms across the four toggle combinations.
- **Weather analysis (48-hour synthetic forecast):** median **10.8 ms** (min 9.7, max 12.9).
- **Planner (15 ranked rows, 600 s step):** median **8.7 ms** (min 8.4, max 9.0).

## 8. Packaging & Launch Verification

Commands/tools:

```powershell
uv build --wheel --out-dir "$env:TEMP\aw_wheel_final"
# extracted wheel smoke test with QT_QPA_PLATFORM=offscreen and temp APPDATA
.venv\Scripts\python.exe scripts\test_star_catalog_binary.py
```

- Wheel built: `astroweather-1.1.0-py3-none-any.whl`, 1,923,575 bytes compressed, 83 entries, 9 top-level packages + dist-info.
- Entry point: `[console_scripts] astroweather = astroweather:main`.
- Metadata requires `pyside6>=6.12.1`, `numpy>=2.5.5`; extras `astropy` (`astropy>=8.0.3`) and `tray` (`pillow>=13.0.0`, `pystray`), consistent with `requirements.txt` core list and `pyproject.toml`.
- Included assets: `gui/assets/astroweather.ico`, binary catalogs (`stars.6.awst`, `stars.8.awst`, `dsos.6/14.awds`, `dsos.bright.awds`, `lg.awds`, `messier.awds`), constellation/starnames/small catalogs. Excluded as intended: large `stars.*.json`, `dsos.*.json`, `stars.14.awst`, `milkyway.json`/`mw.json`/`timezones.json`, topojson, `archive`, `optimized`, and `fixes` (not in package module list).
- Extracted-wheel offscreen smoke test: imports resolved from extracted wheel, window created 1260×820 with non-null icon, all six pages (`tonight`, `forecast`, `planner`, `sky`, `scope`, `settings`) built without network, default sky canvas built 1,667 items; no exceptions.
- PyInstaller (`AstroWeather.spec`) was inspected only: `PyInstaller` is not installed in `.venv`, so executable build was not run. Spec paths for `main.py`, `src/gui/assets` and `src/astro/data` are consistent with the repository layout. When PyInstaller is available: `.venv\Scripts\pyinstaller.exe AstroWeather.spec --noconfirm --clean` (or install `requirements-build.txt`).

## 9. Verified Bugs & Fixes

All fixes were reproduced and retested; regression tests are in the new property suites and existing suites. Line numbers refer to final modified files.

| # | Severity | Problem / Root cause | Fix / Regression coverage |
|---|---|---|---|
| 1 | High | Angular separation via `acos(clamped dot)` loses precision near 0°/antipodal and mishandles floating edge cases (`scoring.ang_sep`, vector `np_sep`). | Robust cross/dot `atan2(hypot, dot)` in `src/astronomy/scoring.py:104` and `src/astro/numpy_engine.py:79`; property tests `test_angular_separation_metric`, `test_antipodal_and_vector_drop`. |
| 2 | High | Corrupt/partial config JSON could replace dict sections with wrong types, non-finite numbers, invalid scope/eyepieces/barlows, star limit > slider max, or huge refresh minutes overflowing Qt timer. | Added `_sanitize_config` and safe raw loading in `src/config/__init__.py:67,174`; clamps `auto_refresh_min` to finite integer 10..35791, `star_mag_limit` 0..8, fixes dict/list/string/bool/numeric fields, validates location/scope/eyepieces/barlows. Tests in `tests/test_properties_config_data.py`, `tests/test_config_sky.py`. |
| 3 | High | Planner direct API/forecast data with malformed, empty, unsorted or non-finite timestamps/weather values caused `TypeError`/`KeyError`/`ValueError` or silently interpolated wrong data; zero/negative step and invalid min altitude were not validated; empty/non-finite position samples failed deep inside NumPy. | Validation/sorting/normalization in `src/planner/planner.py:75-85,109,162,204,272` (`_finite_number`, timestamp sort, `step_s > 0`, `min_alt` range, finite time samples, malformed weather rejection). `TestPlannerEngine` covers contract, sorting, clamping, invalid args/weather, NumPy/scalar parity. |
| 4 | Medium-High | Weather `build_hours`/`analyze`/`build_insights` crashed on non-dict `wx`/`aq`, wrong-length/missing columns, booleans/NaN/out-of-range timestamps, bad `utc_offset_seconds`, or missing `seeing`/`fwhm`. | Hardened parsing/finite conversions in `src/weather/analysis.py:21-45,240,296`; timestamps validated/rejected individually, NumPy sky path only for valid timestamps. Weather property suite covers malformed payloads, NaN/inf, leap-year/day boundary timestamps. |
| 5 | Medium | Star/DSO cache keyed only by catalog name, so different `named` bright-star exclusion lists could reuse the wrong `StarSet`/`DsoSet`; malformed GeoJSON features/geometry/coordinates produced raw TypeError/AttributeError or accepted NaN. | Cache key includes normalized named positions and normalized GeoJSON validation in `src/astro/stars.py:25,58,139`, `src/astro/dso_layer.py:100`, `src/astro/constellations.py:58,74,100,172,185`; `apply_perf` tolerates non-dict `perf` (`src/astro/numpy_engine.py:28`). Tests in `test_properties_config_data.py`, `test_constellations.py`, `test_stars.py`, `test_dso_layer.py`. |
| 6 | Medium | Pure optics/camera APIs raised raw `ZeroDivisionError`/`TypeError` or returned NaN for zero/negative/non-finite aperture, focal length, obstruction, eyepiece/barlow values, FOV, declination, sensor dimensions. | Explicit finite/positive validation in `src/astronomy/optics.py:11-31,69,88` and `src/astronomy/camera.py:26`; `TestOpticsCameraValidation`, `TestOptics`, `TestCameraAndPlanner`. |
| 7 | Medium | GUI numeric inputs accepted `inf`/`nan` (`CalculatorsPage.num`), sliders/scrollbars mishandled non-finite/out-of-range values, and Settings gear save accepted non-finite aperture/focal length/eyepiece values. | Finite guards in `src/gui/calculators_page.py:158`, `src/gui/qt.py:372,430`, `src/gui/settings_page.py:251-270`; tests in `tests/test_properties_gui.py` and existing GUI suites. |
| 8 | Medium | Sky style/rendering helpers did not tolerate NaN/inf/None altitude, NaN sun altitude, non-positive radius/rows, or invalid illum in `moon_color`/`sky_colors`/`moon_phase_spans`. | Sanitization/clamping in `src/astro/sky_style.py:43,53,79`; property tests in `test_properties_config_data.py` / `test_sky_style.py`. |
| 9 | Low-Medium | Star-limit handlers could set out-of-range/NaN/non-numeric `star_mag_limit`; `sky_set_star_limit` failed if sky page not built. | Clamp/sanitize in `src/gui/sky_page.py:315,330`, using `getattr(self, "built", ())`; GUI/pages tests. |
| 10 | Low-Medium | Geocoding/Wikipedia payloads assumed dict/list/string shapes; malformed API responses raised exceptions instead of degrading to no results. | Defensive type/finite/range checks in `src/weather/geocoding.py:10` and `src/wiki/__init__.py:11`; weather property suite covers non-dict/malformed payloads. |
| 11 | Low | Altitude graph `lerp` crashed on empty arrays, single samples or duplicate timestamps (IndexError/ZeroDivisionError). | Guarded in `src/gui/altitude_graph.py:30`; `test_properties_gui.py`, `test_altitude_graph.py`. |
| 12 | Low | `update_sky_gradient` early-returned when gradient pair was cached, skipping stylesheet sync for lazily built Tonight page (build_tonight resets `_tonight_grad`). | Removed stale early return and always sync `_sky_grad`/`_tonight_grad` and stylesheets in `src/gui/app.py:118`; offscreen page test verifies gradient applied. |
| 13 | Low | Test infrastructure: bare `pytest` collected stale `scripts/test_star_catalog_binary.py`, which referenced nonexistent root `data/` paths and failed collection. | Fixed script paths/sys.path to `src/astro/data` and `src`; added `testpaths = ["tests"]` in `pyproject.toml`. Script now verifies all 3 star catalog files; bare `pytest --collect-only` finds 531 tests. |

## 10. Remaining Risks / Untested Components

- **Optional Astropy engine:** Astropy is not installed; `planner.py` Astropy branches (85% coverage, lines 147–219) are only error/mocking-tested, not validated against a real Astropy installation. `pip install astropy`/extra `astropy` and rerun planner parity tests is recommended.
- **Desktop shell/tray:** `src/gui/tray.py` is 0% covered and not wired into the app; `src/astroweather/app.py` is 17% covered. Tray behavior and desktop shell packaging need a real GUI/OS test.
- **Live network:** Weather, geocoding and Wikipedia tests use synthetic payloads/mocks; live API changes, TLS/proxy errors and rate limits were not integration-tested.
- **Real display/GPU:** Painting benchmarks are Qt offscreen software; real GPU/display timings and interaction feel may differ. 20k-star benchmark has ~9.2k above-horizon items at the test time/location; worst-case all-sky visibility not measured.
- **Mutation score:** 287 surviving mutants remain; most actionable gaps are exact scoring/optics/camera assertions and `sky_nelm` coverage (see §5).
- **Static analysis debt:** 114 Ruff findings and 33 mypy errors remain; all are documented in §6.
- **PyInstaller executable:** Not built in this environment; only wheel extraction/launch was verified.
- **Test dependency declarations:** pytest/Hypothesis/mutmut/pytest-cov/ruff/mypy are available in the existing `.venv` but are not declared in `pyproject.toml` dev groups/extras; CI environment setup must pin them separately.

## 11. Reproduction Commands

From repository root on Windows PowerShell:

```powershell
# Full suite (pytest tests) and bare pytest collection check
.venv\Scripts\python.exe -m pytest tests -q
.venv\Scripts\python.exe -m pytest -q --collect-only

# Coverage
.venv\Scripts\python.exe -m coverage run --source=src -m pytest tests -q
.venv\Scripts\python.exe -m coverage report -m

# Static analysis
.venv\Scripts\ruff.exe check src --statistics
.venv\Scripts\mypy.exe src

# Benchmarks
.venv\Scripts\python.exe tools\bench_audit.py
.venv\Scripts\python.exe tools\bench_sky.py

# Binary catalog validation script
.venv\Scripts\python.exe scripts\test_star_catalog_binary.py

# Wheel build and extracted-wheel smoke test (powershell; temp paths)
uv build --wheel --out-dir "$env:TEMP\aw_wheel_final"
```

Mutation testing reproduction (run on Windows with the console script; temporarily add this block to `pyproject.toml`, run, then remove it and delete `mutants/`):

```toml
[tool.mutmut]
source_paths = ["src"]
only_mutate = [
    "src/astronomy/scoring.py",
    "src/astronomy/optics.py",
    "src/astronomy/camera.py",
    "src/mathutil/__init__.py",
    "src/astro/core.py",
]
pytest_add_cli_args = ["-q", "-x", "-p", "no:cacheprovider", "--hypothesis-profile=mutmut"]
pytest_add_cli_args_test_selection = ["tests/test_properties_math.py", "tests/test_scores.py"]
use_git_change_detection = false
```

```powershell
.venv\Scripts\mutmut.exe run --max-children 8
.venv\Scripts\mutmut.exe results
Remove-Item -Recurse -Force mutants
```

Note: `python -m mutmut run` fails on Windows spawn with `_init_mutant_generation_worker` pickling error; use `.venv\Scripts\mutmut.exe`. The `mutmut` Hypothesis profile is registered in `tests/conftest.py` to avoid `HealthCheck.differing_executors`.
