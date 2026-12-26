# AstroWeather GUI Consistency Audit

**Date:** 2026-12-26  
**Baseline:** commit `e260094` (working tree changes uncommitted)  
**Scope:** all six pages — Tonight, Forecast, Planner, Sky chart, Telescope, Settings — plus the shared Qt compatibility layer, theme tokens and app shell.  
**Out of scope:** astronomy calculations, weather algorithms, planner scoring and other business logic. No functionality was removed.

## 1. Executive Summary

- Audited every page at normal (`1260×820`) and minimum (`1120×720`) native window sizes and added offscreen Qt regression coverage.
- Consolidated shared colours, radii, spacing, button variants, input/panel styling and tooltip support in `gui/theme.py` and `gui/qt.py`.
- Fixed page-level margin/radius drift, button-height drift, missing hover/pressed/focus/disabled states, inconsistent label/entry columns, unwrapped long text, clipping/overflow risks and two Settings search-state bugs.
- **Tests:** `545 passed in 38.05s` (`531` pre-existing + `14` new GUI consistency tests). Existing tests were not weakened or skipped.
- **Ruff:** no new findings introduced. `src/gui` has 62 pre-existing findings before and after; the new test file is clean. Full `src/gui tests` count remains 152 pre-existing findings.
- **Native screenshots:** after captures are in `audit_shots/afterwin_*`; baseline native captures are `audit_shots/beforewin_*`.
- **Remaining limitations:** PyInstaller packaging was not executed (PyInstaller not installed); offscreen Qt uses a wider fallback font than native Segoe UI/Consolas; pre-existing Ruff debt was intentionally left untouched.

## 2. Shared Layer Fixes

### `src/gui/theme.py`
- Added shared surface tokens: `SUB_CARD`, `SIDEBAR`, `NAV_ACTIVE`.
- Added shared radii/spacing: `CARD_RADIUS`, `SUB_CARD_RADIUS`, `PANEL_RADIUS`, `PANEL_PADDING`.
- Added shared border/state/accent tokens: `BORDER`, `BORDER_SOFT`, `ACCENT_HOVER`, `ACCENT_PRESSED`, `FOCUS`.
- Added secondary/ghost/disabled button colours: `SECONDARY_BG/HOVER/PRESSED`, `GHOST_HOVER/PRESSED`, `DISABLED_BG`, `DISABLED_FG`.
- Added text hierarchy tokens: `TEXT`, `TEXT_BRIGHT`, `TEXT_STRONG`, `MUTED`, `INFO`, `SUBTLE`.
- `LEVEL_COLORS["info"]` now uses the shared `INFO` token.

### `src/gui/qt.py`
- **Button variants:** added `primary`, `secondary` and `ghost`; explicit `fg_color`/`hover_color`/`text_color` still override the variant; `height=` is now a fixed height; hover, pressed, disabled and keyboard-focus border states are generated consistently.
- **Tooltips:** added `tooltip=` support across `Label`, `Button`, `Entry`, `TextBox`, `ComboBox`, `Switch`, `Slider`, `RichText` and `Canvas`, plus `configure(tooltip=...)` where widgets already expose a configure method.
- **Read-only text panels:** `TextBoxWidget` and `RichTextWidget` share `_panel_style()` (background, text colour, border, radius, padding). `TextBoxWidget` now honours its requested height through `sizeHint()` while keeping `minimumHeight`.
- **Canvas sizing:** requested width/height is a size hint only. Canvases in resizable layouts can shrink; pages that need a hard floor set it explicitly.
- **Global QSS:** added styled tooltips, disabled/focus/selection states for inputs, styled combo dropdown/popup, custom checkbox indicator with checked checkmark glyph, consistent tab pane/tab states (selected/hover/focus), and slider groove/sub-page/handle/hover/pressed/disabled styling.
- **Checked checkbox glyph:** added `src/gui/assets/check.svg` and resolved the asset through `_MEIPASS` when frozen so PyInstaller builds find the root `assets/check.svg`; wheel packaging (`uv_build` module list including `gui`) carries the asset.

## 3. Per-Page Findings and Fixes

### App shell (`src/gui/app.py`)
- Sidebar/nav colours and active nav state moved to shared tokens (`SIDEBAR`, `NAV_ACTIVE`, `TEXT_BRIGHT`, `TEXT_STRONG`, `MUTED`).
- Content top bar padding reduced from 24 px to the shared 18 px gutter; location title and status use shared text tokens.
- Refresh button is a consistent 30 px primary button with tooltip; nav buttons use the ghost variant and tooltips; page cards use `CARD_RADIUS`.
- **Search error lifecycle bug:** a `geo_error` event left the Search button disabled. `pump()` now re-enables `btn_search` when present (kept optional for lightweight test harnesses) and still truncates the error status to 80 chars.

### Tonight (`src/gui/tonight_page.py`)
- `lbl_best_sub` moved out of the “Best window” header row into the right pane so long text wraps instead of pushing the header; added wrapping/`fill="x"` to `lbl_best_sub`, `lbl_dark`, `lbl_targets` and the insights label.
- Applied shared `SUB_CARD`/`SUB_CARD_RADIUS`/`MUTED`/`INFO`/`TEXT` tokens to stat cards, gauge drawing and secondary labels.
- Standardised card inner padding and advanced-panel padding; added tooltips to the Advanced toggle/table, planets box and targets box.
- Added tooltips/copy behavior remains unchanged; gauge geometry stays pinned at 188×162.

### Forecast (`src/gui/forecast_page.py`)
- Aligned page margins to the shared 18 px gutter and card radius to `CARD_RADIUS`.
- Heat-map label canvas gets an explicit fixed 132 × `HDR + rows*RH` size; heat-map data canvas gets matching minimum height and is allowed to shrink horizontally.
- Detail box height pinned to 155 px via `TextBoxWidget.sizeHint`; gap at bottom aligned with other pages.
- Header label wraps (`anchor="w"`, `justify="left"`, `wraplength=1000`) so narrow windows/small system fonts do not force page overflow.

### Planner (`src/gui/planner_page.py`)
- Controls card, left table card and page gutters now use 18/14+4 = 18 px alignment and `CARD_RADIUS`.
- Status label moved from the second control row to a full-width wrapped line below the controls; long plan status no longer clips/overflows.
- Left table header now wraps/stretches with the card; empty-state message is centred, muted, wrapped at 320 px.
- Plan list rows use the ghost button variant, shared `NAV_ACTIVE` selection and hover tokens, and tooltips explaining selection/graph toggling.
- Altitude graph now expands to take spare height; toolbar buttons use consistent 28 px secondary styling and tooltips; graph canvas uses `DEEP` and no longer imposes a minimum-size floor; hint label uses `INFO` and wraps.
- Added tooltips to From/To, minimum altitude, target-kind combo, Plan button and plan detail box; Plan button is a 30 px primary button; preset buttons are 30 px secondary buttons.

### Settings (`src/gui/settings_page.py`)
- Search row: Search button is a 30 px primary button, Enter triggers search, and `geo_status` moved out of the row to a full-width wrapped muted line so long statuses do not push the row.
- **Search button state bug:** Search is now disabled while a geocode request is in flight and re-enabled for results, no matches, or errors.
- Added tooltips to search entry/button, coordinate entries and Use coordinates button, unit combos, all switches, gear entries, eyepiece/Barlow boxes, engine-check button, Save gear button and scoring-help rich text.
- Gear text boxes now keep the requested 78 px height; labels use shared `MUTED`/`INFO` tokens; rows are wrapped so long engine-check output and explanatory notes fit.
- Standardised button heights (30 px) and variants (primary Search/Save gear, secondary Use coordinates/Run engine check/result rows).

### Telescope / Calculators (`src/gui/calculators_page.py`)
- Unified calculator label column to 185 px and entry width to 85 px across all cards; “Convert angle” and “Distance (km)” rows now match the same 185 px label/85 px entry grid.
- Camera tab split the previously crowded preset+mode row into two rows; both combo boxes are 310 px wide and aligned at x=185 px. Camera grid labels/entries are flush (removed 6 px trailing label padding) so entries align with the combo boxes.
- Wrapped all output labels and camera notes at 1000 px with `fill="x"` so long calculator output cannot force horizontal overflow; camera note uses `MUTED` and left alignment.
- Output `fit` wording changed from `target fills` to `fills` to keep lines within 80 characters.
- Added tooltips to eyepiece/Barlow combo box, calculator entries, angle unit, Moon shortcut button and every camera entry; camera fields use 85 px entries.
- Card radii and button styles use shared tokens (`CARD_RADIUS`, secondary 30 px Moon button).

### Sky chart (`src/gui/sky_page.py`)
- Top control/options rows, info line, canvas and right column aligned to the shared 18 px gutter; canvas left edge now starts at the 18 px page gutter instead of 24/26 px.
- “Now” uses the primary variant; `-`, `+`, Fit and Wikipedia buttons use consistent 30 px secondary styling.
- Added tooltips to time slider, Now/zoom/fit, Lines/Names switches, star slider, canvas, info box, Wikipedia button, Visible now box and Legend rich text.
- `lbl_skyinfo` and the “Stars” label use `TEXT_BRIGHT`; `box_info`/`box_leg` use shared text-panel styling.
- Chart canvas is resizable (no minimum-size floor) while still requesting 380×380.

### New asset
- `src/gui/assets/check.svg`: white checkmark for checked checkbox indicators.

## 4. Files Modified / Added

| File | Change |
|---|---|
| `src/gui/theme.py` | Shared colour/radius/spacing/state/text tokens |
| `src/gui/qt.py` | Button variants/states, tooltips, shared panel style, TextBox height hint, Canvas hint sizing, global QSS, check icon path |
| `src/gui/app.py` | Shell tokens/tooltips/refresh button/radius, search-error button re-enable |
| `src/gui/tonight_page.py` | Wrapped labels, subcard/token consistency, padding, tooltips |
| `src/gui/forecast_page.py` | 18 px margins, `CARD_RADIUS`, fixed heat-map/detail geometry, wrapped header |
| `src/gui/planner_page.py` | Margin/radius alignment, wrapped status/header, graph sizing, ghost list rows, tooltips/button styles |
| `src/gui/settings_page.py` | Search state lifecycle, wrapped search status, height-preserving gear boxes, tooltips/buttons/tokens |
| `src/gui/calculators_page.py` | 185/85 column alignment, camera rows aligned to x=185, wrapped outputs, tooltips/buttons |
| `src/gui/sky_page.py` | 18 px gutters, button styles/tooltips, contrast, text-panel styling |
| `src/gui/assets/check.svg` | New checked checkbox glyph |
| `tests/test_gui_consistency.py` | 14 new offscreen regression tests |
| `GUI_CONSISTENCY_REPORT.md` | This report |
| `audit_shots/` | Before/after screenshots (untracked artefacts) |

## 5. Tests Added

`tests/test_gui_consistency.py` adds 14 tests in six classes:

- **Widget consistency (`TestWidgetConsistency`, 5 tests):** button variants and explicit overrides/states/height; tooltip support across all nine widgets and `configure`; TextBox/RichText shared panel style and height hint/minimum; Canvas sizeHint without minimum floor; global QSS tooltip/focus/disabled/checkbox/tab/slider/text-panel rules and check-icon file existence.
- **Forecast (`TestForecastPageConsistency`, 1 test):** fixed heat-map label geometry, matching data minimum height, 155 px detail box within 140–175 px, 18 px margins, card radius, bounds, header wrapping width guard.
- **Settings (`TestSettingsPageConsistency`, 3 tests):** gear box requested/actual heights, wrapped full-width status, control/button/tooltip/panel checks, complete search lifecycle (`searching` disabled → no matches → results → empty input no-op), and `pump()` stale/fresh geo-error handling including re-enabled Search button and optional-button compatibility.
- **Planner (`TestPlannerPageConsistency`, 2 tests):** minimum-size fit, resizable graph canvas, 18 px alignment/radii, wrapped hint/status, contrast, button variants/heights/tooltips; ghost list-row selection style, tooltips, transparent unselection, wrapped muted empty state.
- **Sky chart (`TestSkyPageConsistency`, 1 test):** minimum-size fit, canvas hint/minimum and gutter geometry, right column/panel radius, button variants/heights/tooltips, switch/slider/canvas tooltips and label contrast.
- **Tonight (`TestTonightPageConsistency`, 1 test):** no horizontal overflow at the documented offscreen width, fixed 188×162 gauges, nine sub-card tokens, repositioned “Best window” subtitle, wrapped long text inside the page, card gutter, Advanced button/panel tooltip and collapse/expand behavior.
- **Telescope (`TestScopePageConsistency`, 1 test):** wrapped spec/output labels, shared text-panel style, 185/85 label/entry alignment, angle unit tooltip/width, ≤80-char fit output, camera combo width/alignment/tooltip, flush camera label/entry alignment, wrapped muted camera note.

Commands and final results:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_gui_consistency.py -q
# 14 passed in 1.40s

.venv\Scripts\python.exe -m pytest tests -q
# 545 passed in 38.05s
```

No existing test was modified or removed.

## 6. Visual Verification / Screenshots

Native Windows Qt screenshots (`QT_QPA_PLATFORM=windows`) were captured at `1260×820` and `1120×720` for all six pages:

- Before: `audit_shots/beforewin_normal_*.png`, `audit_shots/beforewin_min_*.png`
- After: `audit_shots/afterwin_normal_*.png`, `audit_shots/afterwin_min_*.png`
- Extra after views: `afterwin_extra_settings.png`, `afterwin_extra_planner.png`, `afterwin_extra_scope_tab0/1/2.png`, `afterwin_extra_sky_legend.png`
- Offscreen captures are also present (`before_*`/`after_*`); native captures are the visual reference because offscreen Qt lacks Segoe UI/Consolas and substitutes much wider fallback glyphs.

Native layout measurements after the fixes:

| Page | Minimum-size check (`1120×720` window) |
|---|---|
| Tonight | page `930×674`, no clipping; gauges 188×162 |
| Forecast | page `930×674`, minHint `176×670`; heat map and 155 px detail box fit |
| Planner | page `930×674`, minHint `844×430`; altitude canvas `490×244`, list `380` wide |
| Sky chart | page `930×674`, minHint `762×498`; canvas `524×589`, info box `356×250` |
| Telescope | page `930×674`, minHint `161×117`; camera controls aligned at x=185 |
| Settings | page `930×674`, minHint `94×76`; gear boxes 80 px high, search row fits |

Visual checks confirmed: shared 18 px page gutters, consistent card radii/backgrounds, 30 px primary/secondary action buttons, aligned Telescope columns, wrapped Planner status/hint, and no clipped controls at the minimum window size.

## 7. Ruff Results

```powershell
.venv\Scripts\ruff.exe check tests/test_gui_consistency.py --output-format concise
# All checks passed!

.venv\Scripts\ruff.exe check src/gui --output-format concise
# Found 62 errors (all pre-existing; identical rule set before and after)

.venv\Scripts\ruff.exe check src/gui tests --output-format concise
# Found 152 errors (all pre-existing in tests/src; unchanged)
```

A normalized baseline comparison of `src/gui` at `HEAD` versus the working tree showed **no new Ruff findings**; only line numbers shifted. Existing debt (unused imports, import-block formatting, percent-format warnings, blind `except`, unused unpacked locals) was left untouched to keep this audit scoped to GUI consistency.

## 8. Remaining Issues / Limitations

1. **PyInstaller packaging not executed** — PyInstaller is not installed in this environment. The new `check.svg` asset path uses the same `sys._MEIPASS` pattern as the existing app icon and is copied by `AstroWeather.spec`; verify the glyph renders after an actual frozen build.
2. **Offscreen font substitution** — Qt's offscreen platform lacks Segoe UI/Consolas in this environment and substitutes wider glyphs (e.g. 11 px font `"Hello world"` measures 121 px). Offscreen regression tests therefore assert wrapping/geometry within the configured page, and the Tonight test uses 950 px width with a documented comment. Native screenshots/measurements are the authoritative visual check.
3. **Pre-existing Ruff findings** — 62 in `src/gui` and 152 across `src/gui tests` remain; no new findings were introduced and `tests/test_gui_consistency.py` is clean.
4. **Sky “Visible now” panel** — intentionally keeps `wrap="none"` with a horizontal scrollbar for the tabular target list; this is a deliberate fixed-width tabular view, not clipping.
5. **Optional dependencies** — NumPy is installed; Astropy/Pillow/pystray are not. Their settings switches remain disabled exactly as before; this does not affect the consistency fixes.
6. **Uncommitted work** — all audit changes remain uncommitted on top of `e260094` for review.
