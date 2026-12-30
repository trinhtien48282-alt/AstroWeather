"""OpenGL sky backdrop: a two-pass procedural shader (sky FBO -> composited sky/water).

The pure parameter mapping at the top of this module has no Qt/GL dependency beyond the
module imports, so it can be tested headlessly.  ``SkyGLWidget`` renders the effect with
desktop OpenGL 3.3 core inside a ``QOpenGLWidget``; ``gui.atmosphere.AtmosphereBackdrop``
falls back to its cached QPainter renderer whenever OpenGL is unavailable or fails.
"""
from __future__ import annotations

import logging
import math
import os
import random

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QImage,
    QOpenGLContext,
    QPainter,
    QPainterPath,
    QPen,
    QSurfaceFormat,
    QVector2D,
    QVector3D,
    QVector4D,
)
from PySide6.QtOpenGL import (
    QOpenGLBuffer,
    QOpenGLFramebufferObject,
    QOpenGLFramebufferObjectFormat,
    QOpenGLShader,
    QOpenGLShaderProgram,
    QOpenGLTexture,
    QOpenGLVertexArrayObject,
)
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from astro.sky_style import sky_colors

logger = logging.getLogger(__name__)

HORIZON_FRAC = 0.735
_DEEP_RGB = (11.0, 16.0, 32.0)  # keep in sync with gui.theme.DEEP

_GL_COLOR_BUFFER_BIT = 0x4000
_GL_DEPTH_TEST = 0x0B71
_GL_TRIANGLES = 0x0004
_GL_FLOAT = 0x1406
_GL_TEXTURE_2D = 0x0DE1
_GL_TEXTURE0 = 0x84C0

_SOLID_LINE = Qt.PenStyle.SolidLine
_ROUND_CAP = Qt.PenCapStyle.RoundCap
_ROUND_JOIN = Qt.PenJoinStyle.RoundJoin
_NO_PEN = Qt.PenStyle.NoPen
_GL_FRAMEBUFFER = 0x8D40


def _clamp(v, lo=0.0, hi=1.0):
    return lo if v < lo else hi if v > hi else v


def _finite(value, default=None):
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return f if math.isfinite(f) else default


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
    plen = math.hypot(pdx, pdy)
    if plen <= 1e-9:
        pdx, pdy, plen = 1.0, 0.0, 1.0
    cov, high, drift = _cloud_values(state)
    intensity = _clamp(_finite(state.get("intensity"), 0.0))
    stars = _finite(state.get("stars"), 0.0) or 0.0
    stars_alpha = (stars if state.get("stars_on") else 0.0) * (0.45 + 0.55 * intensity)
    th = round(_clamp(h * 0.078, 24.0, 92.0) * 1.7)
    p = sky_shader_palette(sun_alt)
    p.update({
        "enabled": True,
        "w": w, "h": h, "hz": hz, "th": th,
        "lp": dusk_factor(sun_alt), "night": night_factor(sun_alt),
        "sun": (sx, sy, _smooth(-0.8, 0.8, sun_alt)), "sun_radius": _clamp(min(w, h) * 0.022, 10.0, 26.0),
        "moon": (mx, my, _smooth(-1.5, 1.0, moon_alt) * (0.25 + 0.75 * moon_illum)),
        "moon_radius": _clamp(min(w, h) * 0.020, 9.0, 24.0), "moon_illum": moon_illum,
        "moon_phase": (pdx / plen, pdy / plen),
        "cov": cov, "high": high, "drift": drift, "stars_alpha": _clamp(stars_alpha),
        "intensity": intensity, "sidebar_w": max(0.0, float(sidebar_w)),
        "motion": bool(state.get("motion")), "deep": _unit3(_DEEP_RGB),
    })
    return p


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


# ---------------------------------------------------------------------------------------------------------------
# GLSL shaders (desktop GLSL 3.30 core, adapted from the Starlings two-pass sky effect)
# ---------------------------------------------------------------------------------------------------------------
VERT_SRC = """#version 330 core
layout(location = 0) in vec2 p;
void main() { gl_Position = vec4(p, 0.0, 1.0); }
"""

FS_SKY_SRC = """#version 330 core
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
"""

FS_MAIN_SRC = """#version 330 core
uniform sampler2D nz, skyT, trees;
uniform vec2 res;
uniform float px, hz, t, night, lp, th, mrad, sunR, moonIllum, starsAlpha, intensity, sidebarW;
uniform vec3 zen, mid, low, hor, sunc, sun, moon;
uniform vec2 moonPhase;
uniform vec3 deep;
uniform vec4 shot;
uniform vec4 ring0, ring1, ring2, ring3, ring4, ring5;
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
vec2 ringDisp(vec4 r, vec2 q) {
    if (r.w <= 0.0) return vec2(0.0);
    vec2 e = (q - r.xy) * vec2(1.0, 3.4);
    float l = length(e), w = (l - r.z) / 5.0;
    float a = exp(-w * w) * r.w;
    return vec2(sin(w * 3.0) * a * 3.0, sin(w * 3.0) * a * 7.0);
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
        vec2 rd = ringDisp(ring0, q);
        sx += rd.x; sy += rd.y;
        rd = ringDisp(ring1, q); sx += rd.x; sy += rd.y;
        rd = ringDisp(ring2, q); sx += rd.x; sy += rd.y;
        rd = ringDisp(ring3, q); sx += rd.x; sy += rd.y;
        rd = ringDisp(ring4, q); sx += rd.x; sy += rd.y;
        rd = ringDisp(ring5, q); sx += rd.x; sy += rd.y;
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
"""


def _make_noise_image():
    """Deterministic 256x256 RGBA noise used by the hash grids and fbm."""
    rng = random.Random(20260417)
    data = rng.randbytes(256 * 256 * 4)
    img = QImage(data, 256, 256, 256 * 4, QImage.Format.Format_RGBA8888)
    return img.copy()


def _seeded(seed):
    """JavaScript-style seeded PRNG (matches the original Starlings bank painter)."""
    state = seed & 0xFFFFFFFF
    mask = 0xFFFFFFFF

    def rnd():
        nonlocal state
        state = (state + 0x6D2B79F5) & mask
        t = ((state ^ (state >> 15)) * (1 | state)) & mask
        t = ((t + (((t ^ (t >> 7)) * (61 | t)) & mask)) ^ t) & mask
        return ((t ^ (t >> 14)) & mask) / 4294967296.0

    return rnd


def _bump(u, c, w):
    d = (u - c) / w
    return math.exp(-d * d)


def _quad_point(t, x0, y0, qx, qy, x1, y1):
    m = 1.0 - t
    return (m * m * x0 + 2.0 * m * t * qx + t * t * x1,
            m * m * y0 + 2.0 * m * t * qy + t * t * y1)


def _paint_tree(p, x, h, th, color, rng):
    """Bare winter tree: recursive forked branches using the Starlings segment stack."""
    lim = (th - 3.0) / 1.35
    if lim > 0.0:
        h = lim * math.tanh(h / lim)
    base = th
    stack = [(x, base, -math.pi / 2.0 + (rng() - 0.5) * 0.42,
              h * (0.26 + 0.15 * rng()), max(1.0, h * (0.04 + 0.03 * rng())), 0)]
    leaf = QColor(color.red(), color.green(), color.blue(), int(255 * 0.55))
    leaf_pen = QPen(leaf, 1.7, _SOLID_LINE, _ROUND_CAP, _ROUND_JOIN)
    pen = QPen(color, 1.0, _SOLID_LINE, _ROUND_CAP, _ROUND_JOIN)
    while stack:
        sx, sy, ang, length, width, depth = stack.pop()
        ex = sx + math.cos(ang) * length
        ey = sy + math.sin(ang) * length
        pen.setWidthF(max(0.45, width))
        p.setPen(pen)
        p.drawLine(QPointF(sx, sy), QPointF(ex, ey))
        if depth < 5 and length > 1.6:
            n = 3 if depth < 2 else 2
            for j in range(n):
                na = ang + (j - (n - 1) / 2.0) * (0.55 + rng() * 0.35) + (rng() - 0.5) * 0.3
                nl = length * (0.66 + rng() * 0.22)
                nw = width * 0.62
                stack.append((ex, ey, na, nl, nw, depth + 1))
        else:
            p.setPen(leaf_pen)
            p.drawPoint(QPointF(ex, ey))


def _paint_reed_clump(p, x, base, height, spread, color, rng, rich=True):
    """A sedge/reed tassel: arched blades, cattail heads and feathery plumes."""
    p.save()
    p.setBrush(Qt.BrushStyle.NoBrush)
    blades = 12 if rich else 8
    for _ in range(blades):
        off = (rng() - 0.5) * spread
        bx = x + off
        h = height * (0.34 + 0.66 * rng())
        lean = off * 1.45 + (rng() - 0.5) * height * 0.42
        tx = bx + lean
        ty = base - h
        qx = bx + lean * 0.28 + (rng() - 0.5) * spread * 0.18
        qy = base - h * (0.62 + 0.22 * rng())
        path = QPainterPath()
        path.moveTo(bx, base)
        path.quadTo(qx, qy, tx, ty)
        p.setPen(QPen(color, 0.85 + 1.15 * rng(), _SOLID_LINE, _ROUND_CAP, _ROUND_JOIN))
        p.drawPath(path)
        if rich and rng() < 0.28:
            # Cattail head / seed plume: a thick capsule along the top of the stem.
            x0, y0 = _quad_point(0.74, bx, base, qx, qy, tx, ty)
            x1, y1 = _quad_point(0.98, bx, base, qx, qy, tx, ty)
            p.setPen(QPen(color, 2.8 + 1.3 * rng(), _SOLID_LINE, _ROUND_CAP, _ROUND_JOIN))
            p.drawLine(QPointF(x0, y0), QPointF(x1, y1))
    p.restore()


def _paint_shore_fringe(p, css_w, th, tree_h, color, scale, rng, near):
    """Continuous band of low scrub with taller reed clumps along the bank foot."""
    p.save()
    p.setPen(_NO_PEN)
    p.setBrush(color)
    x = -6.0
    step = tree_h * scale * (0.24 if near else 0.2)
    while x < css_w + 8.0:
        u = x / css_w
        edge = _bump(u, 0.0, 0.13) + _bump(u, 1.0, 0.13)
        patch = 0.58 + 0.42 * math.sin(x * 0.023 + (0.9 if near else 2.4))
        patch *= 0.72 + 0.28 * math.sin(x * 0.071 + 0.6)
        h = tree_h * scale * (0.09 + 0.15 * rng() + 0.26 * edge * patch)
        spread = tree_h * scale * (0.22 + 0.24 * rng())
        # Scrub mound at the shoreline, overlapped by the next tuft.
        p.drawEllipse(QPointF(x, th + 0.4), spread * 0.72, max(1.1, h * 0.30))
        _paint_reed_clump(p, x, th + 0.6, h, spread, color, rng, rich=near or rng() < 0.45)
        x += step * (0.58 + 0.84 * rng())
    p.restore()


def _paint_bank_layer(p, css_w, th, tree_h, color, env, scale, gap, rng, near=False):
    """One bank: clustered trees, scrub ellipses and reed/sedge tufts along the shore."""
    _paint_shore_fringe(p, css_w, th, tree_h, color, scale, rng, near)
    x = -10.0
    while x < css_w + 10.0:
        u = x / css_w
        e = env(u)
        h = min(th - 3.0, tree_h * 1.35 * scale * e * (0.6 + 0.65 * rng()))
        if h > 7.0 and rng() < 0.82:
            _paint_tree(p, x, h, th, color, rng)
        # scrub clump at the foot of the bank
        bh = 1.5 + e * tree_h * 0.13 * scale * (0.4 + rng())
        p.save()
        p.setPen(_NO_PEN)
        p.setBrush(color)
        p.drawEllipse(QPointF(x, th), 3.0 + rng() * 7.0, bh)
        _paint_reed_clump(p, x, th, bh * (2.2 + rng() * 1.8), 10.0 + 6.0 * rng(),
                          color, rng, rich=near)
        p.restore()
        x += gap * (0.5 + rng()) * max(1.0, tree_h / 58.0)
    if near:
        # Framing reed stands at the edges, plus a central marsh clearing, echoing
        # the original foreground clumps without covering the water reflection.
        for cx, hh, spread in ((css_w * 0.018, th * 0.46, 38.0),
                               (css_w * 0.062, th * 0.30, 25.0),
                               (css_w * 0.552, th * 0.34, 34.0),
                               (css_w * 0.615, th * 0.24, 24.0),
                               (css_w * 0.932, th * 0.38, 31.0),
                               (css_w * 0.982, th * 0.50, 42.0)):
            _paint_reed_clump(p, cx, th + 1.0, hh, spread, color, rng, rich=True)


def make_tree_image(css_w, th, image_w):
    """Port of the Starlings painted tree-line texture (red = far bank, green = near bank)."""
    css_w = max(1.0, float(css_w))
    th = max(1.0, float(th))
    image_w = max(1, round(image_w))
    scale = image_w / css_w
    image_h = max(1, round(th * scale))
    tree_h = th / 1.7
    img = QImage(image_w, image_h, QImage.Format.Format_RGBA8888)
    img.fill(QColor(0, 0, 0, 255))
    p = QPainter(img)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
        p.scale(scale, scale)
        rng = _seeded(4242)  # fixed evening=0; deterministic between frames/resizes

        def far_env(u):
            return (0.16 + 0.5 * _bump(u, 0.45, 0.15) + 0.6 * _bump(u, 0.66, 0.11)
                    + 0.4 * _bump(u, 0.05, 0.1) + 0.2 * _bump(u, 0.9, 0.07))

        def near_env(u):
            return (0.06 + 0.95 * _bump(u, 0.16, 0.09) + 0.5 * _bump(u, 0.3, 0.05)
                    + 0.7 * _bump(u, 0.86, 0.08) + 0.3 * _bump(u, 0.98, 0.05))

        _paint_bank_layer(p, css_w, th, tree_h, QColor(255, 0, 0, 255), far_env, 0.72, 6.0, rng, near=False)
        _paint_bank_layer(p, css_w, th, tree_h, QColor(0, 255, 0, 255), near_env, 1.0, 8.0, rng, near=True)
    finally:
        p.end()
    return img


class SkyGLWidget(QOpenGLWidget):
    """OpenGL child widget rendering the procedural two-pass sky backdrop."""

    failed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        fmt = QSurfaceFormat()
        fmt.setVersion(3, 3)
        fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
        fmt.setDepthBufferSize(0)
        fmt.setStencilBufferSize(0)
        self.setFormat(fmt)
        self._params = {"enabled": False, "intensity": 0.0, "deep": _unit3(_DEEP_RGB)}
        self._time = 0.0
        self._sky_fbo = None
        self._sky_fbo_size = (0, 0)
        self._sky_dirty = True
        self._last_sky_time = -1.0
        self._noise_tex = None
        self._tree_tex = None
        self._trees_key = None
        self._vao = None
        self._vbo = None
        self._prog_sky = None
        self._prog_main = None
        self._f = None
        self._ready = False
        self._failed = False
        self._rng = random.Random(8128)
        self._rings = []
        self._ring_wait = None
        self._shoot = None
        self._shoot_wait = None

    # ---- lifecycle -------------------------------------------------------------------------------------------
    def initializeGL(self):
        self._failed = False
        self._ready = False
        ctx = self.context()
        if ctx is None:
            self._fail("no OpenGL context")
            return
        try:
            ctx.aboutToBeDestroyed.connect(self._cleanup)
        except Exception:
            pass
        try:
            self._f = ctx.functions()
            if self._f is None:
                raise RuntimeError("OpenGL functions unavailable")
            self._prog_sky = self._build_program(FS_SKY_SRC)
            self._prog_main = self._build_program(FS_MAIN_SRC)
            if self._prog_sky is None or self._prog_main is None:
                self._fail("shader compile/link failed")
                return
            self._noise_tex = self._upload_texture(_make_noise_image(), repeat=True)
            self._vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
            self._vbo.create()
            self._vbo.bind()
            import struct
            self._vbo.allocate(struct.pack("6f", -1.0, -1.0, 3.0, -1.0, -1.0, 3.0), 6 * 4)
            self._vao = QOpenGLVertexArrayObject()
            if not self._vao.create():
                raise RuntimeError("failed to create VAO")
            binder = QOpenGLVertexArrayObject.Binder(self._vao)
            try:
                self._prog_sky.bind()
                self._prog_sky.enableAttributeArray(0)
                self._prog_sky.setAttributeBuffer(0, _GL_FLOAT, 0, 2, 8)
                self._prog_main.bind()
                self._prog_main.enableAttributeArray(0)
                self._prog_main.setAttributeBuffer(0, _GL_FLOAT, 0, 2, 8)
                self._prog_main.release()
            finally:
                del binder
            self._vbo.release()
            self._f.glDisable(_GL_DEPTH_TEST)
            self._ready = True
            self._sky_dirty = True
            self._trees_key = None
        except Exception as exc:
            self._fail(f"OpenGL initialization failed: {exc}")

    def _build_program(self, frag_src):
        prog = QOpenGLShaderProgram()
        if not prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, VERT_SRC):
            logger.warning("atmosphere sky vertex shader: %s", prog.log())
            return None
        if not prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, frag_src):
            logger.warning("atmosphere sky fragment shader: %s", prog.log())
            return None
        if not prog.link():
            logger.warning("atmosphere sky program link: %s", prog.log())
            return None
        return prog

    def _upload_texture(self, image, repeat=False):
        tex = QOpenGLTexture(image)
        if repeat:
            tex.setWrapMode(QOpenGLTexture.WrapMode.Repeat)
        else:
            tex.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
        tex.setMinMagFilters(QOpenGLTexture.Filter.Linear, QOpenGLTexture.Filter.Linear)
        tex.setAutoMipMapGenerationEnabled(False)
        return tex

    def _fail(self, reason):
        if self._failed:
            return
        self._failed = True
        self._ready = False
        logger.warning("atmosphere sky OpenGL failed: %s", reason)
        self.failed.emit()

    def _cleanup(self):
        ctx = self.context()
        if ctx is None:
            return
        try:
            self.makeCurrent()
        except Exception:
            pass
        try:
            if self._sky_fbo is not None:
                self._sky_fbo = None
            if self._tree_tex is not None:
                self._tree_tex.destroy()
                self._tree_tex = None
            if self._noise_tex is not None:
                self._noise_tex.destroy()
                self._noise_tex = None
            if self._vbo is not None:
                self._vbo.destroy()
                self._vbo = None
            if self._vao is not None:
                self._vao.destroy()
                self._vao = None
            for prog in (self._prog_sky, self._prog_main):
                if prog is not None:
                    prog.release()
                    if self._f is not None and prog.programId():
                        self._f.glDeleteProgram(prog.programId())
                    prog.removeAllShaders()
            self._prog_sky = None
            self._prog_main = None
            self._trees_key = None
            self._sky_fbo_size = (0, 0)
            self._ready = False
        except Exception:
            logger.debug("atmosphere sky cleanup failed", exc_info=True)
        finally:
            try:
                self.doneCurrent()
            except Exception:
                pass

    # ---- public API -----------------------------------------------------------------------------------------
    def set_atmosphere(self, state, css_w, css_h, sidebar_w=0.0):
        self._params = sky_shader_params(state, css_w, css_h, sidebar_w)
        self._sky_dirty = True
        self.update()

    def advance(self, dt):
        if not self._params.get("motion"):
            return
        dt = _clamp(float(dt), 0.0, 0.05)
        self._time += dt
        p = self._params
        if p.get("enabled"):
            w = float(p.get("w", 0.0))
            h = float(p.get("h", 0.0))
            hz = float(p.get("hz", 0.0))
            # ambient ripple rings in the water
            if self._ring_wait is None:
                self._ring_wait = self._rng.uniform(2.4, 5.5)
            self._ring_wait -= dt
            if self._ring_wait <= 0.0:
                self._ring_wait = self._rng.uniform(2.4, 5.5)
                if len(self._rings) < 6 and h > hz > 0.0:
                    x = self._rng.uniform(0.04 * w, 0.96 * w)
                    y = self._rng.uniform(hz + 0.08 * (h - hz), h - 0.04 * (h - hz))
                    self._rings.append((x, y, 0.0, 0.6))
            updated = []
            for x, y, r, a in self._rings:
                r += dt * 42.0
                a *= math.exp(-dt * 0.9)
                if a >= 0.05:
                    updated.append((x, y, r, a))
            self._rings = updated
            # optional shooting star on dark, moving scenes
            night = float(p.get("night", 0.0))
            if night > 0.7:
                if self._shoot_wait is None:
                    self._shoot_wait = self._rng.uniform(5.0, 12.0)
                self._shoot_wait -= dt
                if self._shoot is None and self._shoot_wait <= 0.0:
                    self._shoot_wait = self._rng.uniform(5.0, 12.0)
                    if w > 0.0 and h > 0.0:
                        direction = 1.0 if self._rng.random() < 0.5 else -1.0
                        speed = self._rng.uniform(190.0, 320.0)
                        x0 = (self._rng.uniform(0.06, 0.52) if direction > 0 else
                              self._rng.uniform(0.48, 0.94)) * w
                        y0 = self._rng.uniform(0.05, 0.32) * h
                        self._shoot = {"x0": x0, "y0": y0, "vx": direction * speed,
                                       "vy": speed * 0.42, "dir": direction, "age": 0.0, "life": 0.9}
                if self._shoot is not None:
                    self._shoot["age"] += dt
                    if self._shoot["age"] >= self._shoot["life"]:
                        self._shoot = None
            else:
                self._shoot = None
        self.update()

    # ---- GL rendering ---------------------------------------------------------------------------------------
    def resizeGL(self, w, h):
        self._sky_dirty = True
        self._trees_key = None

    def _ensure_sky_fbo(self, w, h):
        if self._sky_fbo is not None and self._sky_fbo_size == (w, h):
            return True
        self._sky_fbo = None
        fmt = QOpenGLFramebufferObjectFormat()
        fmt.setAttachment(QOpenGLFramebufferObject.Attachment.NoAttachment)
        fbo = QOpenGLFramebufferObject(int(w), int(h), fmt)
        if not fbo.isValid():
            return False
        self._sky_fbo = fbo
        self._sky_fbo_size = (int(w), int(h))
        return True

    def _ensure_tree_texture(self, css_w, th, dpr):
        key = (round(float(css_w), 1), int(th), round(float(dpr), 2))
        if self._tree_tex is not None and self._trees_key == key:
            return True
        image_w = min(2048, max(1, int(round(css_w * dpr))))
        image = make_tree_image(css_w, th, image_w).mirrored(False, True)
        if self._tree_tex is not None:
            self._tree_tex.destroy()
        self._tree_tex = self._upload_texture(image, repeat=False)
        self._trees_key = key
        return self._tree_tex is not None

    @staticmethod
    def _uf(prog, name, value):
        prog.setUniformValue1f(name, float(value))

    @staticmethod
    def _ui(prog, name, value):
        prog.setUniformValue1i(name, int(value))

    @staticmethod
    def _uv(prog, name, value):
        prog.setUniformValue(name, value)

    def _set_palette(self, prog, p):
        for name in ("zen", "mid", "low", "hor", "sunc", "lit", "shd"):
            r, g, b = p[name]
            self._uv(prog, name, QVector3D(r, g, b))

    def _bind_texture(self, unit, texture_id):
        self._f.glActiveTexture(_GL_TEXTURE0 + unit)
        self._f.glBindTexture(_GL_TEXTURE_2D, int(texture_id))

    def _draw(self):
        self._vao.bind()
        self._f.glDrawArrays(_GL_TRIANGLES, 0, 3)
        self._vao.release()

    def paintGL(self):
        deep = self._params.get("deep", _unit3(_DEEP_RGB))
        if self._f is not None:
            self._f.glDisable(_GL_DEPTH_TEST)
            self._f.glClearColor(float(deep[0]), float(deep[1]), float(deep[2]), 1.0)
            self._f.glClear(_GL_COLOR_BUFFER_BIT)
        if not self._ready or not self._params.get("enabled"):
            return
        p = self._params
        dpr = max(1.0, float(self.devicePixelRatioF()))
        css_w = float(p.get("w", self.width()))
        css_h = float(p.get("h", self.height()))
        if css_w <= 1.0 or css_h <= 1.0:
            return
        hz = float(p.get("hz", round(css_h * HORIZON_FRAC)))
        sky_w = min(960, max(200, round(css_w * 0.66)))
        sky_h = int(_clamp(round(sky_w * hz / css_w), 200, 720))
        if not self._ensure_sky_fbo(sky_w, sky_h):
            self._fail("incomplete sky framebuffer")
            return
        if not self._ensure_tree_texture(css_w, p.get("th", 41), dpr):
            self._fail("failed to upload tree texture")
            return

        sx, sy, sz = p["sun"]
        mx, my, mz = p["moon"]

        # --- pass 1: procedural sky into the low-resolution FBO (throttled ~10 Hz)
        if self._sky_dirty or (self._time - self._last_sky_time) >= 0.09:
            fbo = self._sky_fbo
            fbo.bind()
            self._f.glViewport(0, 0, int(sky_w), int(sky_h))
            prog = self._prog_sky
            prog.bind()
            self._bind_texture(0, self._noise_tex.textureId())
            self._ui(prog, "nz", 0)
            self._uv(prog, "tex", QVector2D(float(sky_w), float(sky_h)))
            self._uv(prog, "res", QVector2D(css_w, css_h))
            self._uf(prog, "hz", hz)
            self._uf(prog, "t", self._time)
            self._uf(prog, "night", p["night"])
            self._uf(prog, "lp", p["lp"])
            self._uf(prog, "cov", p["cov"])
            self._uf(prog, "drift", p["drift"])
            self._uf(prog, "high", p["high"])
            self._uf(prog, "starsAlpha", p["stars_alpha"])
            self._set_palette(prog, p)
            self._uv(prog, "sun", QVector3D(sx, sy, sz))
            self._uv(prog, "moon", QVector3D(mx, my, mz))
            self._draw()
            prog.release()
            fbo.release()
            self._f.glBindFramebuffer(_GL_FRAMEBUFFER, int(self.defaultFramebufferObject()))
            self._last_sky_time = self._time
            self._sky_dirty = False

        # --- pass 2: composite to the visible widget FBO
        fb_w = max(1, int(round(self.width() * dpr)))
        fb_h = max(1, int(round(self.height() * dpr)))
        self._f.glViewport(0, 0, fb_w, fb_h)
        prog = self._prog_main
        prog.bind()
        self._bind_texture(0, self._noise_tex.textureId())
        self._bind_texture(1, self._sky_fbo.texture())
        self._bind_texture(2, self._tree_tex.textureId())
        self._ui(prog, "nz", 0)
        self._ui(prog, "skyT", 1)
        self._ui(prog, "trees", 2)
        self._uv(prog, "res", QVector2D(css_w, css_h))
        self._uf(prog, "px", float(fb_w) / css_w)
        self._uf(prog, "hz", hz)
        self._uf(prog, "t", self._time)
        self._uf(prog, "night", p["night"])
        self._uf(prog, "lp", p["lp"])
        self._uf(prog, "th", p["th"])
        self._uf(prog, "mrad", p["moon_radius"])
        self._uf(prog, "sunR", p["sun_radius"])
        self._uf(prog, "moonIllum", p["moon_illum"])
        self._uf(prog, "starsAlpha", p["stars_alpha"])
        self._uf(prog, "intensity", p["intensity"])
        self._uf(prog, "sidebarW", p["sidebar_w"])
        self._set_palette(prog, p)
        self._uv(prog, "sun", QVector3D(sx, sy, sz))
        self._uv(prog, "moon", QVector3D(mx, my, mz))
        mp = p["moon_phase"]
        self._uv(prog, "moonPhase", QVector2D(float(mp[0]), float(mp[1])))
        self._uv(prog, "deep", QVector3D(*[float(v) for v in p["deep"]]))
        shot = (0.0, 0.0, 0.0, 0.0)
        if self._shoot is not None and self._params.get("night", 0.0) > 0.7:
            s = self._shoot
            t = _clamp(s["age"] / s["life"])
            alpha = math.sin(math.pi * t)
            shot = (s["x0"] + s["vx"] * s["age"], s["y0"] + s["vy"] * s["age"], s["dir"], alpha)
        self._uv(prog, "shot", QVector4D(*[float(v) for v in shot]))
        rings = list(self._rings) + [(0.0, 0.0, 0.0, 0.0)] * 6
        for i in range(6):
            r = rings[i]
            self._uv(prog, f"ring{i}", QVector4D(float(r[0]), float(r[1]), float(r[2]), float(r[3])))
        self._draw()
        prog.release()
