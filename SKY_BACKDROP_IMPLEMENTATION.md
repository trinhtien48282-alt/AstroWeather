# AstroWeather — Shader Sky Backdrop (Starlings-style) Implementation Guide

**Goal:** replace the shared `AtmosphereBackdrop` gradient/cached-pixmap painting with the same two-pass WebGL sky effect used by *Fly a Hawk Through Starlings* (`index.html` lines 592–693 / 771–815), adapted to AstroWeather's real astronomy + forecast data and rendered with OpenGL inside Qt.

**Non-goals:** no changes to page layouts, scores, charts, the sky chart renderer, forecasting/network code, or config keys. No birds, hawk, lamp, or audio. No new third-party dependency — PySide6 already ships `QtOpenGL`, `QtOpenGLWidgets` and `QtGui.QOpenGLFunctions`.

The existing QPainter renderer stays in `AtmosphereBackdrop` as an automatic fallback (no OpenGL, OpenGL < 3.3, offscreen tests, shader failure, `ASTROWEATHER_BACKDROP=painter`).

---

## 1. What the Starlings effect is (the thing to port)

In the source page the visible backdrop is one WebGL canvas with two passes:

1. **Sky pass (`FS_SKY`)** → rendered into a low-resolution off-screen texture ~10×/s.
   Procedural gradient (zenith → mid → low → horizon), wide sun glow + faint rays, Milky Way band, moon halo, two perspective cloud decks built from 5-octave value-noise `fbm` with domain warping, lit-side/rim shading toward the sun, and high wisps. **Alpha = cloud coverage.**
2. **Composite pass (`FS_MAIN`)** → rendered to the screen every frame.
   Samples the sky texture; draws the sun disc, hash-grid twinkling stars, shooting star, moon disc with maria; adds a generated tree-line `bank()` (red = far bank, green = near bank) with mist; below the horizon (`hz = 0.735 H`) mirrors and ripples the sky texture as water with sun/moon glitter, ripple rings and distance fade; finishes with horizon mist, vignette and dither grain.

Everything is driven from a handful of uniforms: 7 sky colours, `sun`/`moon` screen positions, `lp` (dusk progress), `night`, `hz`, sun/moon radius, star alpha, cloud coverage, time.

**AstroWeather already has the equivalent data** in `build_atmosphere_state()` (`src/gui/atmosphere.py`): `sun_alt`, `moon_alt`, `moon_az`, `moon_illum`, `bands` (cloud total/low/mid/high + wind + wind direction), `bortle`, `stars` (already gated by sun altitude, high cloud and Bortle), `intensity`, `mode`, `clouds_on`, `stars_on`, `motion`. The only value missing is the Sun's azimuth.

---

## 2. Mapping: Starlings uniforms → AstroWeather data

| Starlings | AstroWeather source | Rule |
|---|---|---|
| `zen/mid/low/hor` (4 sky colours) | `astro.sky_style.sky_colors(sun_alt, 64)` | sample gradient at u = 0, 0.30, 0.62, 1.0 and normalise to 0..1 |
| `sunc` (sun/glow colour) | horizon colour | `mix(hor, (255,224,170), 0.62)` |
| `lit` / `shd` cloud colours | sky colours | `lit = mix(hor, (255,245,235), 0.35)`, `shd = mix(zen, hor, 0.25)` |
| `lp` (dusk progress 0..1) | `sun_alt` | `clamp((6 − sun_alt) / 24)` (0 at +6°, 0.5 at −6°, 1 at −18°) |
| `night` (0..1) | `sun_alt` | `clamp((−6 − sun_alt) / 12)` (0 at −6°, 1 at −18°) |
| `sun.xy` | **new** `sun_az` + `sun_alt` | `x = w·(0.06 + 0.88·az/360)`, `y = hz − (alt/90)·hz·0.84` (may sit below `hz` below the horizon; glow still works) |
| `sun.z` (visible) | `sun_alt` | `smoothstep(−0.8, 0.8, sun_alt)` |
| `sunR` | window size | `clamp(min(w,h)·0.022, 10, 26)` CSS px |
| `moon.xy` | `moon_az`, `moon_alt` | same mapping as the Sun |
| `moon.z` (visible/halo) | `moon_alt`, `moon_illum` | `smoothstep(−1.5, 1.0, moon_alt) · (0.25 + 0.75·illum)` |
| `mrad` (moon radius) | window size | `clamp(min(w,h)·0.020, 9, 24)` CSS px |
| moon phase | `moon_info()["illum"]` + screen direction Moon→Sun | shader terminator: lit if `p.x > −(2·illum − 1)·sqrt(1 − p.y²)` (same formula as `moon_phase_spans`) |
| `cov` (cloud threshold) | `bands.total` | clouds on & cover known: `cov = 0.86 − 0.66·cover` (0 % → 0.86 = no cloud, 100 % → 0.20 = overcast); otherwise `cov = 2.0` (no cloud) |
| `high` (wisps opacity) | `bands.high` | `0.25 + 0.75·high` when clouds on, else 0 |
| `drift` (cloud speed/dir) | `bands.wind`, `bands.wdir` | `sign · (0.006 + 0.0078·clamp(wind,0,60)/60)`, sign = −1 when 180 ≤ wdir < 360 |
| `starsAlpha` | `state["stars"]` × `stars_on` | `(stars if stars_on else 0) · (0.45 + 0.55·intensity)`; also gates Milky Way in sky pass |
| `t` | renderer animation time | advances only when `state["motion"]`; frozen otherwise (reduced motion = still frame) |
| `intensity` | `state["intensity"]` | final blend toward `DEEP`: `c = mix(c, deep, (1 − intensity)·0.72)` — identical formula to `blended_gradient()` |
| sidebar scrim | `backdrop._sidebar_width` | replicated in composite shader exactly as the QPainter scrim (222/196/150 alpha gradient + 1 px 18-alpha line) |
| `trees` texture | generated once per size | port of `paintBank()`: recursive trees in pure red (far) / pure green (near) on black |
| `ring[6]` | renderer | ambient water ripple rings spawned every 2.4–5.5 s while moving |
| `shot` | renderer | optional shooting star at `night > 0.7`, every 5–12 s while moving |
| `lamp`, `bedx` | — | removed (no lone window in AstroWeather) |

Everything except the visual shader stays pure and unit-testable.

---

## 3. Pure data + mapping layer

### 3.1 `astro/sun_moon.py` — add `sun_info()`

Add next to `sun_altitude()` (keep `sun_altitude` delegating to it so existing callers/tests are untouched):

```python
def sun_info(ts, lat, lon):
    """Topocentric altitude and azimuth of the Sun in degrees."""
    jd = jd_from_ts(ts)
    s = sun_pos(jd)
    alt, az = altaz(s["ra"], s["dec"], jd, lat, lon)
    return {"alt": alt, "az": az}


def sun_altitude(ts, lat, lon):
    return sun_info(ts, lat, lon)["alt"]
```

### 3.2 `src/gui/atmosphere.py` — extend `build_atmosphere_state()`

- Call `si = sun_info(ts, lat, lon)` and keep `"sun_alt": si["alt"]`.
- Add `"sun_az": _finite(si.get("az"), 180.0)`.
- Add `"moon_ang": _finite(mi.get("angle"), 0.0)` only if you want phase orientation independent of the Sun's screen direction (optional).
- Keep every existing key and behaviour — `test_atmosphere.py` and `test_config_sky.py` must keep passing unchanged for the pure helpers.

`_state_key()` can include `round(state.get("sun_az", 180.0) / 10.0)` so az changes trigger a rebuild.

### 3.3 Pure shader-parameter mapper (put in new `src/gui/atmosphere_gl.py`)

No Qt needed for this part, so tests can import it anywhere. Imports: `math`, `_clamp`/`_finite` from `gui.atmosphere` (or duplicate those tiny helpers), `sky_colors` from `astro.sky_style`, and `clamp_ = _clamp`:

```python
HORIZON_FRAC = 0.735
_DEEP_RGB = (11.0, 16.0, 32.0)  # keep in sync with gui.theme.DEEP


def _smooth(a, b, x):
    t = _clamp((x - a) / (b - a)) if a != b else (0.0 if x < a else 1.0)
    return t * t * (3.0 - 2.0 * t)


def _mix3(a, b, t):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


def _unit3(c):
    return tuple(_clamp(v / 255.0) for v in c[:3])


def dusk_factor(sun_alt):
    return _clamp((6.0 - sun_alt) / 24.0)


def night_factor(sun_alt):
    return _clamp((-6.0 - sun_alt) / 12.0)


def sky_shader_palette(sun_alt):
    stops = sky_colors(sun_alt, 64)

    def at(u):
        x = _clamp(u) * 63.0
        i = min(62, int(x))
        return _mix3(stops[i], stops[i + 1], x - i)

    zen, mid, low, hor = at(0.0), at(0.30), at(0.62), at(1.0)
    return {
        "zen": _unit3(zen), "mid": _unit3(mid), "low": _unit3(low), "hor": _unit3(hor),
        "sunc": _unit3(_mix3(hor, (255.0, 224.0, 170.0), 0.62)),
        "lit": _unit3(_mix3(hor, (255.0, 245.0, 235.0), 0.35)),
        "shd": _unit3(_mix3(zen, hor, 0.25)),
    }


def _body_xy(az, alt, w, hz):
    x = w * (0.06 + 0.88 * ((float(az) % 360.0) / 360.0))
    y = hz - (float(alt) / 90.0) * (hz * 0.84)
    return x, y


def _cloud_values(state):
    bands = state.get("bands") or {}
    total = _finite(bands.get("total"), None)
    if total is None:
        layers = [_finite(bands.get(k), None) for k in ("low", "mid", "high")]
        layers = [v for v in layers if v is not None]
        total = sum(layers) / len(layers) if layers else None
    if not state.get("clouds_on") or total is None:
        return 2.0, 0.0, 0.0
    frac = _clamp(total / 100.0)
    hi = _finite(bands.get("high"), None)
    hi = frac if hi is None else _clamp(hi / 100.0)
    wind = _clamp(_finite(bands.get("wind"), 0.0) or 0.0, 0.0, 60.0)
    wdir = _finite(bands.get("wdir"), None)
    sign = -1.0 if wdir is not None and 180.0 <= (wdir % 360.0) < 360.0 else 1.0
    return 0.86 - 0.66 * frac, 0.25 + 0.75 * hi, sign * (0.006 + 0.0078 * wind / 60.0)


def sky_shader_params(state, w, h, sidebar_w=0.0):
    """All pure scalar/vector inputs for the GL sky renderer. Sizes in CSS px."""
    if not state or state.get("mode") == "off" or state.get("intensity", 0.0) <= 0.0:
        return {"enabled": False, "intensity": 0.0, "deep": _unit3(_DEEP_RGB)}
    w, h = float(w), float(h)
    hz = round(h * HORIZON_FRAC)
    sun_alt = _finite(state.get("sun_alt"), -30.0)
    moon_alt = _finite(state.get("moon_alt"), -90.0)
    moon_az = _finite(state.get("moon_az"), 180.0)
    moon_illum = _clamp(_finite(state.get("moon_illum"), 0.0))
    sx, sy = _body_xy(_finite(state.get("sun_az"), 180.0), sun_alt, w, hz)
    mx, my = _body_xy(moon_az, moon_alt, w, hz)
    pdx, pdy = sx - mx, sy - my  # phase direction: Moon -> Sun in screen space
    plen = math.hypot(pdx, pdy) or 1.0
    cov, high, drift = _cloud_values(state)
    intensity = _clamp(_finite(state.get("intensity"), 0.0))
    stars_alpha = (state.get("stars", 0.0) if state.get("stars_on") else 0.0) * (0.45 + 0.55 * intensity)
    th = round(clamp_(h * 0.078, 24.0, 92.0) * 1.7)
    p = sky_shader_palette(sun_alt)
    p.update({
        "enabled": True,
        "w": w, "h": h, "hz": hz, "th": th,
        "lp": dusk_factor(sun_alt), "night": night_factor(sun_alt),
        "sun": (sx, sy, _smooth(-0.8, 0.8, sun_alt)), "sun_radius": clamp_(min(w, h) * 0.022, 10.0, 26.0),
        "moon": (mx, my, _smooth(-1.5, 1.0, moon_alt) * (0.25 + 0.75 * moon_illum)),
        "moon_radius": clamp_(min(w, h) * 0.020, 9.0, 24.0), "moon_illum": moon_illum,
        "moon_phase": (pdx / plen, pdy / plen),
        "cov": cov, "high": high, "drift": drift, "stars_alpha": _clamp(stars_alpha),
        "intensity": intensity, "sidebar_w": max(0.0, float(sidebar_w)),
        "motion": bool(state.get("motion")), "deep": _unit3(_DEEP_RGB),
    })
    return p
```

(`clamp_` = `_clamp`; it is a 1-liner in the module.)

---

## 4. New module: `src/gui/atmosphere_gl.py`

### 4.1 OpenGL availability probe

```python
def probe_opengl():
    """True only when a desktop OpenGL >= 3.3 context can be created."""
    if os.environ.get("ASTROWEATHER_BACKDROP", "").strip().lower() == "painter":
        return False
    app = QGuiApplication.instance()
    if app is None or app.platformName() in ("offscreen", "minimal", "vnc"):
        return False  # keeps headless tests on the QPainter fallback
    try:
        fmt = QSurfaceFormat()
        fmt.setVersion(3, 3)
        fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
        fmt.setDepthBufferSize(0)
        fmt.setStencilBufferSize(0)
        ctx = QOpenGLContext()
        ctx.setFormat(fmt)
        if not ctx.create():
            return False
        ok = (ctx.format().majorVersion(), ctx.format().minorVersion()) >= (3, 3)
        ctx.doneCurrent()
        return ok
    except Exception:
        return False
```

### 4.2 `SkyGLWidget(QOpenGLWidget)` — responsibilities

- Custom signal `failed = Signal()`; `__init__` sets `WA_TransparentForMouseEvents`, `NoFocus`, requests the 3.3-core `QSurfaceFormat`, and holds: params dict, animation time, `_sky_fbo` (QOpenGLFramebufferObject), `_sky_dirty`, `_last_sky_time`, `_noise_tex`, `_tree_tex`, `_trees_key`, `_vao`, `_vbo`, `_prog_sky`, `_prog_main`, `_rings`, `_shoot`, `_ready`.
- `initializeGL()`:
  - Build the two QOpenGLShaderPrograms from the sources in §4.4. On compile/link failure: set `_ready = False`, emit `failed`, return.
  - Create a 256×256 RGBA noise image with the existing `seeded()`-style PRNG (any deterministic byte noise works), upload as `QOpenGLTexture` (`WrapMode.Repeat`, `Linear` min/mag, no mipmaps) → unit 0 later.
  - Create a VAO + VBO containing the fullscreen triangle `[-1,-1, 3,-1, -1,3]`; bind attribute 0 (`vec2`), 2 floats, stride 8.
  - **Note:** desktop GLSL 3.30 core is used (not `attribute`/`texture2D`/`gl_FragColor`); adapt the Starlings sources with the small translation shown in §4.4.
  - Connect `self.context().aboutToBeDestroyed` to `_cleanup` (makeCurrent → delete textures/programs/FBO/VAO → doneCurrent).
- `resizeGL(w, h)` (or `resizeEvent`): mark `_sky_dirty = True`; recompute `th`-dependent tree texture; drop/recreate the sky FBO at low resolution:
  `sky_w = min(960, max(200, round(css_w * 0.66)))`, `sky_h = clamp(round(sky_w * hz / css_w), 200, 720)` (Starlings `sizeSky` formula).
- `set_atmosphere(state, css_w, css_h, sidebar_w)`: store `sky_shader_params(state, css_w, css_h, sidebar_w)`, set `_sky_dirty = True`, `update()`.
- `advance(dt)`: only when `params.get("motion")`; `dt = clamp(dt, 0, 0.05)`; `_time += dt`; update ambient rings (spawn every 2.4–5.5 s, `r += dt*42`, `a *= exp(-dt*0.9)`, drop `a < 0.05`, max 6) and shooting star (`night > 0.7`, spawn every 5–12 s, life 0.9 s); call `update()`.
- `paintGL()`:
  1. clear to `deep` colour;
  2. if `not _ready` or `not params.get("enabled")`: return;
  3. refresh the **sky FBO** only if `_sky_dirty` or `_time - _last_sky_time >= 0.09`:
     - bind FBO, `viewport(0, 0, fbo_w, fbo_h)`, use `_prog_sky`;
     - set uniform `tex = (fbo_w, fbo_h)`, `res = (css_w, css_h)`, `px` is not used by this pass, all palette/sun/moon/cov/high/drift/starsAlpha/t uniforms;
     - draw fullscreen triangle; release FBO; `_last_sky_time = _time`, `_sky_dirty = False`;
  4. **composite pass** to default FBO (`0`):
     - bind textures: unit 0 = noise, unit 1 = sky FBO texture (`fbo.texture()`), unit 2 = tree texture;
     - uniform `res = (css_w, css_h)`, `px = fb_pixel_w / css_w` (device-pixel scale of the QOpenGLWidget FBO, e.g. `round(width()*devicePixelRatioF()) / width()`), plus `hz, th, t=_time, night, lp, sun, moon, moon_radius, moon_illum, moon_phase, sun_radius, starsAlpha, intensity, sidebarW, deep, shot, ring[6]`, palette colours;
     - draw fullscreen triangle.
- **High-DPI:** all layout maths in the shaders is in CSS pixels via `res` and `px`; `gl_FragCoord` is in device pixels and is divided by `px` before use (exactly like `px`/`res` in the Starlings page).

### 4.3 Tree texture (`paintBank` port)

Port `tree()`, `bankLayer()` and the canvas setup from `index.html` lines 717–756 to a `QImage(w, th, QImage.Format.Format_RGBA8888)` painted with `QPainter`:

- Fill black, `CompositionMode_Plus`, draw far bank with `#ff0000`, near bank with `#00ff00` (so `.r` and `.g` are independent silhouette masks, as in the shader).
- `treeH = clamp(h*0.078, 24, 92)`; `th = round(treeH*1.7)`; image width `min(2048, round(css_w * dpr))`; paint in CSS coordinates with `k = image_width / css_w` scaling.
- Flip vertically before upload (`.mirrored(False, True)`) so GL `v = 0` is the shore base, matching the shader's `texture(trees, vec2(x/res.x, h/th))`.
- Upload once per `(css_w, th, dpr)` key as `QOpenGLTexture` (linear, clamp-to-edge). Recursive trees use the same deterministic seed so the horizon doesn't shimmer between frames.

---

## 5. Shaders (GLSL 330 core, adapted from the Starlings page)

### 5.1 Vertex shader (both programs)

```glsl
#version 330 core
layout(location = 0) in vec2 p;
void main() { gl_Position = vec4(p, 0.0, 1.0); }
```

### 5.2 `FS_SKY` — procedural sky → FBO texture

Starlings translation: `varying`→`in` not needed here, `texture2D`→`texture`, `gl_FragColor`→`out`, `precision` line removed. New uniforms: `cov`, `drift`, `high`, `starsAlpha`; cloud coordinate `cp` gains `drift`; Milky Way is multiplied by `starsAlpha`.

```glsl
#version 330 core
uniform sampler2D nz;
uniform vec2 tex, res;
uniform float hz, t, night, lp, cov, drift, high, starsAlpha;
uniform vec3 zen, mid, low, hor, sunc, lit, shd;
uniform vec3 sun, moon;
out vec4 fragColor;

float nse(vec2 p) {
    vec2 i = floor(p), f = p - i;
    f = f * f * (3.0 - 2.0 * f);
    return texture(nz, (i + f + 0.5) / 256.0).r;
}
float fbm(vec2 p) {
    float a = 0.5, s = 0.0;
    for (int i = 0; i < 5; i++) { s += a * nse(p); p = p * 2.03 + vec2(17.3, 9.1); a *= 0.5; }
    return s;
}
float dens(vec2 p, float c) {
    vec2 w = vec2(fbm(p * 0.7 + 3.1), fbm(p * 0.7 + 8.4)) - 0.5;
    return smoothstep(c, c + 0.26, fbm(p + w * 1.5));
}

void main() {
    float x = gl_FragCoord.x / tex.x * res.x;
    float el = gl_FragCoord.y / tex.y;
    float y = hz * (1.0 - el);
    float asp = (x - res.x * 0.5) / hz;
    vec3 c = mix(hor, low, smoothstep(0.0, 0.2, el));
    c = mix(c, mid, smoothstep(0.12, 0.52, el));
    c = mix(c, zen, smoothstep(0.42, 0.98, el));
    // sun glow, wide and low
    vec2 ds = vec2(x - sun.x, y - sun.y) / hz;
    float d = length(ds), dw = length(ds * vec2(0.5, 1.7));
    float g = (1.0 - night) * (1.0 - smoothstep(0.9, 1.0, lp) * 0.6);
    c += sunc * g * (exp(-d * 9.0) * 0.5 + exp(-d * 3.2) * 0.2 + exp(-dw * 3.0) * 0.24);
    // faint shafts
    float an = atan(ds.y, ds.x);
    float ray = nse(vec2(an * 9.0 + t * 0.03, 2.0)) * nse(vec2(an * 23.0 - t * 0.05, 7.0));
    c += sunc * g * ray * ray * 0.22 * exp(-d * 2.4) * smoothstep(0.04, 0.2, d) * step(ds.y, 0.02);
    // night: milky way (respects Stars switch + Bortle/cloud density via starsAlpha)
    if (night > 0.01) {
        float band = (el - 0.55) - asp * 0.22;
        float mw = exp(-band * band * 26.0) * fbm(vec2(asp * 5.0, el * 7.0)) * fbm(vec2(asp * 13.0 + 4.0, el * 17.0));
        c += vec3(0.36, 0.44, 0.66) * mw * night * 0.62 * starsAlpha;
    }
    // moon halo
    float md = length(vec2(x - moon.x, y - moon.y)) / hz;
    c += vec3(0.55, 0.66, 0.86) * moon.z * (exp(-md * 13.0) * 0.3 + exp(-md * 3.6) * 0.13);
    // cloud decks, in perspective; lit from the side that faces the sun
    float ph = 1.0 / (el * 1.0 + 0.13);
    vec2 cp = vec2(asp * ph * 1.15 + t * drift, ph * 2.1);
    vec2 toS = normalize(vec2((sun.x - x) / hz, 0.55 + el));
    float a = dens(cp, cov), b = dens(cp + vec2(toS.x * 0.16, toS.y * 0.34), cov);
    float fade = smoothstep(0.015, 0.14, el) * (1.0 - smoothstep(0.72, 1.05, el) * 0.6);
    float rim = clamp(a - b, 0.0, 1.0);
    float near = exp(-d * 1.6);
    vec3 cc = mix(shd, lit, clamp(rim * 1.7 + (1.0 - el * 1.5) * 0.34 + near * 0.35 - a * 0.22, 0.0, 1.0));
    cc += sunc * rim * near * g * 0.7;
    float al = a * fade * 0.93;
    c = mix(c, cc, al);
    // high wisps that keep the light longest
    vec2 wp = vec2(asp * ph * 0.5 - t * 0.003 + 31.0, ph * 5.5);
    float wi = smoothstep(0.5, 0.86, fbm(wp + vec2(fbm(wp * 0.4) * 2.0, 0.0)));
    float wa = wi * smoothstep(0.2, 0.45, el) * 0.55 * high;
    c = mix(c, mix(lit, sunc, 0.3) * (1.0 - night * 0.45), wa * (1.0 - al));
    fragColor = vec4(c, max(al, wa * 0.6));
}
```

### 5.3 `FS_MAIN` — composite to the visible widget

Changes from the Starlings source: `sky()` clamps its sample coordinate (so the FBO texture needs no CLAMP_TO_EDGE setup), sun radius is `sunR`, moon disc uses `moonIllum` + `moonPhase`, the `lamp` and `bedx` code is removed, star alpha is `starsAlpha`, and the final block adds the intensity→DEEP blend + sidebar scrim.

```glsl
#version 330 core
uniform sampler2D nz, skyT, trees;
uniform vec2 res;
uniform float px, hz, t, night, lp, th, mrad, sunR, moonIllum, starsAlpha, intensity, sidebarW;
uniform vec3 zen, mid, low, hor, sunc, sun, moon;
uniform vec2 moonPhase;
uniform vec3 deep;
uniform vec4 shot;
uniform vec4 ring[6];
out vec4 fragColor;

float nse(vec2 p) {
    vec2 i = floor(p), f = p - i;
    f = f * f * (3.0 - 2.0 * f);
    return texture(nz, (i + f + 0.5) / 256.0).r;
}
vec4 sky(float x, float el) {
    return texture(skyT, vec2(clamp(x / res.x, 0.002, 0.998), clamp(el, 0.002, 0.998)));
}
vec3 bank(vec3 c, float x, float h) {
    float ridge = th * (0.16 + 0.34 * nse(vec2(x * 0.0065, 3.0)) + 0.12 * nse(vec2(x * 0.028, 9.0)));
    vec3 ink = mix(vec3(0.11, 0.085, 0.14), vec3(0.02, 0.04, 0.09), night);
    c = mix(c, mix(hor, ink, 0.26), clamp(ridge - h + 0.5, 0.0, 1.0) * step(0.0, h));
    if (h >= 0.0 && h < th) {
        vec4 k = texture(trees, vec2(x / res.x, h / th));
        c = mix(c, mix(hor, ink, 0.55), k.r);
        float mist = exp(-h / (th * 0.16)) * (0.3 + 0.5 * nse(vec2(x * 0.008 - t * 0.09, h * 0.05)));
        c = mix(c, mix(hor, low, 0.5), mist * 0.6);
        c = mix(c, mix(hor, ink, 0.86), k.g);
    }
    return c;
}

void main() {
    vec2 q = vec2(gl_FragCoord.x / px, res.y - gl_FragCoord.y / px);
    vec3 c;
    if (q.y < hz) {
        float el = (hz - q.y) / hz;
        vec4 s = sky(q.x, el);
        c = s.rgb;
        float clear = 1.0 - s.a;
        // sun
        float d = length(q - sun.xy);
        c = mix(c, max(c * 1.02, mix(sunc, vec3(1.0, 0.99, 0.94), 0.97 - 0.55 * smoothstep(sunR * 0.35, sunR, d))),
                smoothstep(sunR + 1.2, sunR - 1.2, d) * (1.0 - night) * sun.z * (0.35 + 0.65 * clear));
        // stars
        float sa = starsAlpha * smoothstep(0.03, 0.3, el) * clear;
        if (sa > 0.01) {
            vec2 cell = floor(q / 19.0);
            vec4 h1 = texture(nz, (mod(cell, 256.0) + 0.5) / 256.0);
            vec2 hb = mod(cell.yx + 71.0, 256.0);
            vec4 h2 = texture(nz, (hb + 0.5) / 256.0);
            vec2 o = (cell + 0.15 + 0.7 * vec2(h1.r, h2.r)) * 19.0;
            float m = pow(texture(nz, (mod(cell * 3.0 + 13.0, 256.0) + 0.5) / 256.0).r, 5.0);
            float tw = 0.82 + 0.18 * sin(t * (1.0 + h1.r * 3.0) + h2.r * 40.0);
            c += vec3(0.86, 0.9, 1.0) * sa * tw *
                 (smoothstep(0.6 + m * 1.5, 0.0, length(q - o)) * (0.25 + m * 1.3) +
                  exp(-length(q - o) * 0.75) * m * m * 0.35);
        }
        // shooting star
        if (shot.w > 0.0) {
            vec2 a = q - shot.xy, dir = normalize(vec2(shot.z, 0.42));
            float u = clamp(dot(a, -dir), 0.0, 150.0);
            c += vec3(0.9, 0.93, 1.0) * exp(-length(a + dir * u) * 1.3) * (1.0 - u / 150.0) * shot.w * clear;
        }
        // moon with phase (same terminator rule as astro.sky_style.moon_phase_spans)
        vec2 mp = (q - moon.xy) / mrad;
        float ml = length(mp);
        if (moon.z > 0.01 && ml < 1.2) {
            float disc = smoothstep(1.0 + 1.3 / mrad, 1.0 - 1.3 / mrad, ml);
            float mare = nse(mp * 2.3 + 11.0) * 0.6 + nse(mp * 5.7 + 3.0) * 0.3 + nse(mp * 13.0) * 0.1;
            vec2 pr = vec2(dot(mp, moonPhase), dot(mp, vec2(-moonPhase.y, moonPhase.x)));
            float ew = sqrt(max(0.0, 1.0 - pr.y * pr.y));
            float lit = smoothstep(-0.05, 0.05, pr.x + (2.0 * moonIllum - 1.0) * ew);
            vec3 mc = vec3(0.99, 0.96, 0.88) * (1.0 - 0.17 * smoothstep(0.4, 0.74, mare)) * (1.0 - 0.18 * ml * ml) * mix(0.04, 1.0, lit);
            c = mix(c, mc, disc * moon.z * (0.45 + 0.55 * clear));
        }
        c = bank(c, q.x, hz - q.y);
    } else {
        // water: perspective ripples bend the mirror, more so close by
        float dp = q.y - hz, n = dp / (res.y - hz);
        float z = 1.0 / (n * 0.9 + 0.06);
        vec2 wp = vec2((q.x - res.x * 0.5) * z * 0.012, z * 9.0);
        float n1 = nse(wp * vec2(0.9, 1.3) + vec2(t * 0.21, -t * 0.55));
        float n2 = nse(wp * vec2(2.3, 3.1) + vec2(-t * 0.33, t * 0.4));
        float n3 = nse(vec2(q.x * 0.004, dp * 0.09 - t * 0.5));
        float sx = (n1 - 0.5) * (1.5 + dp * 0.085) + (n2 - 0.5) * (1.0 + dp * 0.05);
        float sy = (n1 + n2 - 1.0) * (1.0 + dp * 0.11) + (n3 - 0.5) * (2.0 + dp * 0.1);
        for (int i = 0; i < 6; i++) {
            vec4 r = ring[i];
            if (r.w > 0.0) {
                vec2 e = (q - r.xy) * vec2(1.0, 3.4);
                float l = length(e), w = (l - r.z) / 5.0;
                float a = exp(-w * w) * r.w;
                sy += sin(w * 3.0) * a * 7.0;
                sx += sin(w * 3.0) * a * 3.0;
            }
        }
        float rx = q.x + sx, ry = dp * 1.18 + sy;
        vec3 m = sky(rx, max(ry, 0.0) / hz).rgb;
        m = bank(m, rx, ry * 0.92);
        vec3 deepw = mix(zen, vec3(0.03, 0.045, 0.08), 0.55);
        float fr = smoothstep(0.0, 1.0, n);
        c = mix(m * mix(0.93, 0.7, fr), deepw, fr * 0.5);
        c *= 1.0 + (n3 - 0.5) * 0.14 + (n2 - 0.5) * 0.08 * (1.0 - fr);
        // glitter paths under sun and moon
        float sp = nse(vec2(q.x / (2.0 + dp * 0.032) + t * 0.9, dp * 0.7 - t * 2.1)) *
                   nse(vec2(q.x / (6.0 + dp * 0.11) - t * 0.6, dp * 0.21 + t * 1.3));
        float spk = smoothstep(0.34, 0.66, sp);
        float wS = 14.0 + dp * 0.62, dS = (q.x - sun.x + sx * 2.0) / wS;
        float gS = exp(-dS * dS) * (1.0 - night) * (1.0 - smoothstep(0.56, 0.82, lp)) * sun.z;
        c += sunc * gS * (spk * 0.95 + 0.1);
        float wM = 8.0 + dp * 0.34, dM = (q.x - moon.x + sx * 2.0) / wM;
        float gM = exp(-dM * dM) * moon.z;
        c += vec3(0.78, 0.85, 1.0) * gM * (spk * 0.95 + 0.06);
        c = mix(c, mix(hor, low, 0.35), exp(-dp / 9.0) * 0.5);
    }
    // drifting mist
    float mb = (q.y - hz) / (q.y < hz ? th * 0.34 : th * 0.16);
    float mist = exp(-mb * mb) * smoothstep(0.38, 0.85,
        nse(vec2(q.x * 0.005 - t * 0.07, q.y * 0.045)) * 0.65 +
        nse(vec2(q.x * 0.017 + t * 0.05, q.y * 0.09)) * 0.35);
    c = mix(c, mix(hor, mid, 0.3) * 1.04, mist * 0.55);
    // vignette + dither grain
    vec2 v = (q / res - 0.5) * vec2(1.0, 0.8);
    c *= 1.0 - dot(v, v) * 0.34;
    c += (texture(nz, (mod(gl_FragCoord.xy, 256.0) + 0.5) / 256.0).r - 0.5) / 85.0;
    // AstroWeather: per-page intensity blend toward DEEP (same formula as blended_gradient)
    c = mix(c, deep, (1.0 - intensity) * 0.72);
    // AstroWeather: sidebar scrim (same values as the old QPainter scrim)
    if (sidebarW > 0.0) {
        if (q.x < sidebarW) {
            float f = q.x / sidebarW;
            float a = f < 0.86 ? mix(222.0, 196.0, f / 0.86) : mix(196.0, 150.0, (f - 0.86) / 0.14);
            c = mix(c, vec3(8.0, 11.0, 18.0) / 255.0, a / 255.0);
        } else if (q.x < sidebarW + 1.0) {
            c = mix(c, vec3(1.0), 18.0 / 255.0);
        }
    }
    fragColor = vec4(c, 1.0);
}
```

> **Uniform-array note:** if PySide6's `QOpenGLShaderProgram.setUniformValueArray("ring", ...)` refuses a list of `QVector4D`, either upload via the GL function `glUniform4fv`-equivalent or replace the array with six uniforms (`ring0`…`ring5`) and unroll the loop in the shader. Everything else is a scalar/`QVector2D`/`QVector3D` uniform.

---

## 6. Wiring into `AtmosphereBackdrop` (`src/gui/atmosphere.py`)

Keep the whole existing QPainter implementation (pixmap cache, `_paint_gradient`, stars, moon halo, horizon, clouds, scrim) intact — it becomes the fallback renderer. Add a GL renderer path:

```python
from gui.atmosphere_gl import SkyGLWidget, probe_opengl, sky_shader_params
```

In `__init__` (after `self._sidebar_width = 190` and timer setup):

```python
self.renderer = "painter"
self._gl = None
self._last_tick = None
if probe_opengl():
    gl = SkyGLWidget(self)
    gl.setGeometry(self.rect())
    gl.failed.connect(self._fall_back_to_painter)
    gl.show()
    self._gl = gl
    self.renderer = "gl"
    self._timer.setInterval(33)  # ~30 fps for smooth cloud/water drift
```

Add a test seam: `AtmosphereBackdrop(..., force_painter=False)` or simply monkeypatch `gui.atmosphere.probe_opengl` in tests. Make all renderer decisions go through `self.renderer` and `self._gl`.

| Method | Change in GL mode |
|---|---|
| `set_sidebar_width(w)` | also refresh params: `self._rebuild_if_needed(force=True)` (or update `_gl.set_atmosphere(...)`) |
| `update_state()` | unchanged; still rebuilds only when `_state_key` changes, returns bool |
| `_rebuild_if_needed(force)` | unchanged key logic; on change calls `_render(w,h)`, `self.update()`, returns True |
| `_render(w,h)` | increment `render_count`; if GL: `self._gl.set_atmosphere(self._state, w, h, self._sidebar_width)`, set `_base_pixmap = _cloud_pixmap = _horizon_pixmap = None`, `_sync_timer()`, return. Else existing QPainter code. |
| `resizeEvent` | keep existing; also `if self._gl: self._gl.setGeometry(self.rect())` |
| `paintEvent` | top: `if self.renderer == "gl": return` (the GL child paints itself); else existing QPainter painting + scrim |
| `_sync_timer` | GL: `should = state["motion"] and mode != "off" and intensity > 0 and self.isVisible() and self._gl is not None`; fallback: existing condition (clouds_on etc.) |
| `_advance` | GL: stop timer if `not should`; otherwise `dt = 0 if _last_tick is None else min(0.05, time.monotonic() - _last_tick)`, `_last_tick = now`, `self._gl.advance(dt)`. Fallback: existing `_phase = (_phase + 0.018) % 1.0; self.update()`. |
| `showEvent` | existing; ensure `_last_tick = None` |
| `hideEvent` / `closeEvent` | existing timer stop; also `_gl` stops via widget visibility |
| `_fall_back_to_painter` | `self._gl = None; self.renderer = "painter"; self._timer.setInterval(180); self._key = None; self._rebuild_if_needed(force=True)`; log once |

`app.py` needs **no changes**: it already calls `backdrop.set_geometry(rect)`, `backdrop.update_state(analysis, cfg, ts, page)`, `backdrop.set_sidebar_width(190)`, `bd.lower()/raise_()/show()`, and `apply_appearance()` calls `_rebuild_if_needed(force=True)`. Verify once in practice that lowering/raising the parent still composites the QOpenGLWidget child correctly (it is an FBO-rendered child of `backdrop`, not a sibling).

`settings_page.py`: only update the descriptive copy/tooltips to mention the procedural sky (e.g. "Reacts to the real Sun, Moon and forecast cloud cover — procedural sky, clouds and water reflection"). Keep the config keys, combo values and switch labels exactly as they are so `test_config_sky.py` and the appearance tests stay unchanged.

---

## 7. Fallback, power and failure behaviour

- **Automatic fallback** to the existing QPainter backdrop when: `probe_opengl()` is False (no context, < 3.3, platform `offscreen`/`minimal`), shader compile/link fails, FBO incomplete, or `ASTROWEATHER_BACKDROP=painter`. Emit `failed` once and rebuild with the painter path; never crash.
- **Headless tests** therefore keep testing the QPainter renderer; `test_atmosphere.py`'s existing assertions (`_cloud_pixmap`, `_horizon_pixmap`, `render_count`, `cache_key`, `cloud_offset`) remain valid for that path. Run the new GL-param tests unconditionally (they are pure Python).
- **Atmosphere = Off** (`mode == "off"` / `intensity == 0`): GL widget clears to `DEEP` only, timer stopped, no shaders bound.
- **Reduced motion / Motion off**: no timer; `_time` freezes, so clouds, water, stars and mist are a still frame. State changes (page switch, time slider, settings toggle) still trigger one re-render via `_sky_dirty`.
- **Clouds switch**: sets `cov = 2.0`, `high = 0` (no cloud deck/wisps). **Stars switch**: sets `starsAlpha = 0` (no star grid, no Milky Way).
- **Per-page intensity**: unchanged `PAGE_INTENSITY` (Tonight 1.0, Forecast 0.62, Sky 0.65, Planner 0.40, Telescope 0.34, Settings 0.22) and `Subtle = ×0.55`, applied only in the shader's DEEP blend and star brightness — visually equivalent to `blended_gradient`, so readability and existing tests stay valid.
- **Context loss**: `aboutToBeDestroyed` cleans GL objects; Qt re-runs `initializeGL` on restore; if re-init fails, fall back to painter.
- **Performance**: sky pass is throttled to 0.09 s at `min(960, 0.66·W)` width (max height 720), so only the composite pass runs per frame; static mode renders once. Timer only runs when motion is on and the window is visible.

---

## 8. Tests

New pure tests (e.g. in `tests/test_atmosphere.py` or a new `tests/test_atmosphere_gl.py`):

1. `sun_info` altitude equals `sun_altitude` and azimuth is in 0..360.
2. `dusk_factor` / `night_factor` monotonic and bounded (−18° → 1, +10° → 0).
3. `sky_shader_palette(-25)` is darker than `sky_shader_palette(30)`; all channels 0..1; all 7 keys present.
4. `sky_shader_params`: `enabled is False` for `mode="off"` and zero intensity; `hz == round(h*0.735)`; `th` within 41..157; sun `a == 0` well below horizon and > 0 above; moon `a == 0` below horizon; `moon_phase` is unit length; `moon_illum` preserved.
5. Cloud mapping: clouds on with 100 % cover gives smaller `cov` than 0 % cover; clouds off gives `cov == 2.0`, `high == 0`; wind/wdir flips `drift` sign.
6. Stars mapping: `stars_alpha == 0` when `stars_on` False or daylight (state stars 0); positive on dark clear night; higher intensity raises it.
7. Sidebar: `sidebar_w` is echoed in params; `intensity` echoed and clamped.

Existing `TestAtmosphereBackdrop` (QPainter fallback): keep as-is under headless; add `monkeypatch.setattr("gui.atmosphere.probe_opengl", lambda: False)` or a `force_painter` argument so it stays deterministic on developer desktops where GL exists. Add a small fake-GL test that `AtmosphereBackdrop` in GL mode calls `_gl.set_atmosphere(...)` on state/page/resize changes and that `probe_opengl()==False` keeps the old pixmap behaviour.

Manual/visual verification (existing `audit_shots/` workflow, 1920×1080 and 1600×900):

- Day, sunset, astronomical night and full-moon mock analyses on Tonight; confirm readable cards, scrim unchanged.
- Forecast selected-hour changes move Sun/Moon and sky palette; Sky page time slider does the same.
- Settings: toggle Off / Subtle / Full, Clouds, Stars, Motion, Reduce motion — changes apply immediately without restart.
- Resize and multi-monitor DPI change; sidebar width change.
- `ASTROWEATHER_BACKDROP=painter` renders the old look; setting invalid/unsupported GL also falls back.
- Run full suite and linter:
  - `.venv\Scripts\python.exe -m pytest -q`
  - `.venv\Scripts\ruff check src tests`

---

## 9. Implementation order

1. `sun_moon.sun_info()` + `build_atmosphere_state` additions + mapping helpers (§3) with unit tests.
2. `atmosphere_gl.py`: probe, pure params, tree texture painter, GLSL programs, `SkyGLWidget` standalone against a mocked state; capture one offscreen/real-window screenshot.
3. Integrate the GL path into `AtmosphereBackdrop` with timer/failure fallback; update `settings_page.py` copy.
4. Add/adjust tests; run full `pytest` + `ruff`; capture audit screenshots and verify readability/performance.
5. Optional polish: shoot-star/ring timing, subtle sky-scale auto-degrade if frame time is high, re-seed tree line per local date.

## 10. Acceptance checklist

- [ ] Every tab shows the procedural sky (gradient, sun glow/rays, clouds, stars, Milky Way, moon with phase, tree bank, water reflection) instead of the QPainter gradient/pixmaps.
- [ ] Sun/Moon positions and palettes follow real `sun_alt`, `sun_az`, `moon_alt`, `moon_az`, `moon_illum` for the selected time/page; below-horizon bodies are hidden.
- [ ] Clouds follow forecast cover/high/wind; Stars follow `star_density` + Stars switch; per-page intensity and sidebar scrim match existing look; text stays readable.
- [ ] Appearance settings apply live; Off is flat DEEP; Reduce motion is a still frame; no animation timer when hidden/off/motion off.
- [ ] Fallback works with no/old OpenGL, offscreen tests, shader failure, and `ASTROWEATHER_BACKDROP=painter`; no new dependencies or config keys.
- [ ] Full test suite + Ruff pass; screenshots verified.
