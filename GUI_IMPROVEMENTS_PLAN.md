# AstroWeather GUI Improvements Plan

This plan keeps AstroWeather's existing visual identity, data and astronomy logic intact while making the interface feel connected to the real sky. The guiding rule is simple: **the background and environment react to real forecast and astronomy data already in `analysis`, not random decoration.**

## 1. Shared Atmosphere Backdrop

- Draw one time-aware, multi-stop sky gradient using `sky_colors(sun_alt, n)` across the window, with the content gradient still synced for compatibility.
- Extend the atmosphere behind the sidebar with a darkened sky gradient/scrim and give cards a translucent dark surface so the gradient shows through without hurting readability.
- Add cached procedural environment layers above the gradient:
  - **Clouds**: low/mid/high bands driven by the forecast cloud-cover percentages; drift direction/speed follows wind. Hidden when data is missing.
  - **Stars**: deterministic star field visible only when the Sun is below about -6 deg; density reduced by high cloud and Bortle class.
  - **Moon glow**: subtle halo when the Moon is above the horizon, scaled by illumination and altitude.
  - **Horizon**: quiet treeline/hill silhouette at the bottom.
- Apply per-page atmosphere intensity: full on **Tonight**, medium on **Forecast** and **Sky chart**, subtle on **Planner**, **Telescope** and **Settings**.
- Add **Settings -> Appearance**: Atmosphere background (Off / Subtle / Full), Clouds, Stars, Motion and Reduce motion.
- Cache background layers on a pixmap, repaint only when data/time/size changes, and stop motion when reduced motion is enabled.

## 2. Every Tab

### Tonight
- Night timeline strip: sunset -> astronomical dark -> best 2-hour window -> dawn/sunrise, with Moon rise/set markers and current-time marker.
- Weather-driven backdrop using tonight's darkness conditions.
- Clearer stat presentation with compact status cues and cloud-layer context.
- Grouped, icon-led insight rows for good/info/warn/bad messages.
- Keep the score gauges, tables and advanced hourly toggle intact.

### Forecast
- Make the page gradient track the **selected hour**.
- Add a compact selected-hour sky preview card with colour gradient, Sun/Moon state and cloud-layer bars.
- Improve the heat map with day separators, clearer grouping, score-colour legend, selected-column highlight and hover column highlighting.
- Structure the detail readout into labelled sections while retaining all values.

### Planner
- Give the altitude graph an atmospheric sky/twilight gradient, cloud-cover strip and horizon shadow.
- Add target visibility-window markers and richer hover readout including cloud context and best time.
- Add score bars to the ranked list and score-breakdown bars to the detail panel.
- Keep zoom/pan/fit and plot presets unchanged.

### Sky chart
- Keep the 24-ring `sky_colors` dome gradient; add rim/horizon glow and a subtle Moon halo.
- Add an optional **Clouds** layer using the nearest forecast hour (off by default).
- Add time playback (Play/Pause + speed) alongside the time slider.
- Add object search/jump-to and a "Center on chart" action.
- Separate object facts from the Wikipedia extract in the info panel.
- Let the page backdrop share the atmosphere at reduced intensity.

### Telescope
- Keep clouds minimal and use the atmosphere subtly behind instrument cards.
- Add a scope silhouette/setup summary.
- Add an eyepiece FOV preview showing target vs field circle.
- Add a camera sensor-frame preview showing frame, eyepiece circle and Moon size.
- Add Copy buttons for calculator and camera results.

### Settings
- Use the atmosphere at its lowest intensity so forms stay readable.
- Add the Appearance controls above.
- Add a live sky summary under Location.
- Add inline status/validation text for gear and saved confirmations.
- Add Data & cache status with a Clear cache action.

## 3. Cross-Tab Polish

- Monochrome navigation glyphs and a stronger active-tab treatment.
- Contextual top-bar summary (dark-hours/cloud/Moon or current status).
- Darker scrims behind dense text, preserved 4.5:1-style contrast, and reduced-motion support.
- Performance-safe caching for painted layers and throttled redraws.

## 4. Implementation Order

1. Config + shared atmosphere renderer/backdrop + appearance settings.
2. Tonight timeline and Forecast preview/hover.
3. Planner graph/list/detail enhancements.
4. Sky chart playback/search/clouds/halo and Telescope previews/copy.
5. Settings grouping/status/cache controls.
6. Regression tests, full pytest + Ruff, native screenshots.
