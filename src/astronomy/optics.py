"""Telescope / eyepiece optics (pure calculations): eyepiece + Barlow combinations, exit-pupil notes, scope numbers,
drift time and angle formatting.

Stdlib only (depends on mathutil). No GUI, no NumPy.
"""
import math

from mathutil import rad


def _positive(name, value):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as e:
        raise ValueError(f"{name} must be a positive finite number") from e
    if not math.isfinite(result) or result <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return result


def _nonnegative(name, value):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as e:
        raise ValueError(f"{name} must be a non-negative finite number") from e
    if not math.isfinite(result) or result < 0:
        raise ValueError(f"{name} must be a non-negative finite number")
    return result


def build_combos(scope, eyepieces, barlows):
    ap, fl = _positive("aperture", scope["aperture"]), _positive("focal length", scope["focal_length"])
    barlows = [] if barlows is None else barlows
    eyepieces = [] if eyepieces is None else eyepieces
    options = [("", 1.0)]
    for b in barlows:
        if not isinstance(b, dict):
            raise ValueError("barlow entries must be mappings")
        options.append((str(b.get("name", "")), _positive("barlow factor", b["factor"])))
    combos = []
    for ep in eyepieces:
        if not isinstance(ep, dict):
            raise ValueError("eyepiece entries must be mappings")
        ep_fl = _positive("eyepiece focal length", ep["fl"])
        ep_afov = _positive("eyepiece AFOV", ep["afov"])
        ep_name = str(ep.get("name", ""))
        for bname, bf in options:
            mag = fl * bf / ep_fl
            combos.append({"label": ep_name + (f" + {bname}" if bname else ""), "mag": mag,
                           "pupil": ap / mag, "tfov": ep_afov / mag, "barlow": bf})
    combos.sort(key=lambda c: c["mag"])
    return combos


def quality_note(mag, pupil, ap):
    if pupil > 7.0:
        return "pupil > 7 mm (light wasted)"
    if pupil > 4.5:
        return "widest field / big targets"
    if pupil > 2.0:
        return "general viewing"
    if pupil > 1.0:
        return "high power: Moon, planets"
    if mag <= 2.0 * ap:
        return "very high: needs steady air"
    return "beyond useful magnification"


def scope_numbers(sc, nelm):
    ap, fl = _positive("aperture", sc["aperture"]), _positive("focal length", sc["focal_length"])
    obs = _nonnegative("obstruction", sc.get("obstruction_mm", 0) or 0)
    if obs >= ap:
        raise ValueError("obstruction must be smaller than the aperture")
    try:
        nelm = float(nelm)
    except (TypeError, ValueError, OverflowError) as e:
        raise ValueError("limiting magnitude must be finite") from e
    if not math.isfinite(nelm):
        raise ValueError("limiting magnitude must be finite")
    ap_eff = math.sqrt(max(ap * ap - obs * obs, 1.0))
    return {"ap": ap, "fl": fl, "obs": obs, "ap_eff": ap_eff, "f": fl / ap,
            "min_mag": ap / 7.0, "max_mag": 2.0 * ap, "comfort": 1.5 * ap,
            "dawes": 116.0 / ap_eff, "rayleigh": 138.0 / ap_eff, "gather": (ap_eff / 7.0) ** 2,
            "lim": nelm + 5.0 * math.log10(ap_eff / 7.0), "lim_ideal": 6.5 + 5.0 * math.log10(ap_eff / 7.0),
            "scale_mm": 206265.0 / fl, "moon_mm": fl * math.tan(rad(0.52)), "airy": 2.44 * 0.55e-3 * (fl / ap)}


def drift_seconds(tfov_deg, dec_deg):
    try:
        tfov, dec = float(tfov_deg), float(dec_deg)
    except (TypeError, ValueError, OverflowError) as e:
        raise ValueError("field of view and declination must be finite") from e
    if not (math.isfinite(tfov) and math.isfinite(dec)) or tfov < 0:
        raise ValueError("field of view and declination must be finite, with a non-negative field")
    return tfov * 3600.0 / (15.041 * max(0.05, math.cos(rad(dec))))


def fmt_angle(arcsec):
    if arcsec >= 3600:
        return f"{arcsec / 3600.0:.3g} deg"
    if arcsec >= 60:
        return f"{arcsec / 60.0:.3g} arcmin"
    return f"{arcsec:.3g} arcsec"
