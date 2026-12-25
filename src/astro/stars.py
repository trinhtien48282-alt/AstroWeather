"""Faint-star layer for the sky chart (no GUI).

Data (d3-celestial, see data/readme.md): stars.6 / stars.8 / stars.14 / stars.20 (the number is the limit magnitude) and
starnames.json. Each level is read from data/binary/<name>.awst when present, else from data/<name>.json. Hipparcos, J2000,
no proper motion; positions of date from astro.core.precess (a few arcminutes). RA is folded back to 0..360 here.

Depends on astro.core, astro.constellations (data_dir) and astro.numpy_engine only. NumPy is optional.
"""
import bisect
import json
import math
import os
import struct

from astro.constellations import data_dir
from astro.core import altaz, precess
from astro.numpy_engine import np, np_altaz, np_precess, use_numpy

STARS_FILE = "stars.6.json"
NAMES_FILE = "starnames.json"
LEVELS = ((6.0, "stars.6"), (8.0, "stars.8"), (14.0, "stars.14"), (20.0, "stars.20"))  # (deepest mag, file stem)
MATCH_DEG = 0.05  # a file star this close to a named catalog star is the same star


def parse_stars(doc):
    """GeoJSON stars document -> [(hip, ra_deg, dec_deg, mag, bv or None)] (J2000)."""
    if not isinstance(doc, dict) or not isinstance(doc.get("features"), list):
        raise ValueError("stars: not a GeoJSON FeatureCollection")
    out = []
    for f in doc["features"]:
        if not isinstance(f, dict):
            raise ValueError("stars: feature is not an object")
        sid = f.get("id")
        g = f.get("geometry")
        g = g if isinstance(g, dict) else {}
        if g.get("type") != "Point":
            raise ValueError(f"stars: {sid}: unsupported geometry {g.get('type')!r}")
        p = f.get("properties")
        p = p if isinstance(p, dict) else {}
        c = g.get("coordinates")
        if not isinstance(c, (list, tuple)) or len(c) < 2:
            raise ValueError(f"stars: {sid}: invalid coordinates {c!r}")
        try:
            lon, lat, mag = float(c[0]), float(c[1]), float(p["mag"])
        except (TypeError, ValueError, KeyError, OverflowError) as e:
            raise ValueError(f"stars: {sid}: invalid values ({e})") from e
        if not (math.isfinite(lon) and math.isfinite(lat) and math.isfinite(mag)
                and -180.0 <= lon <= 360.0 and -90.0 <= lat <= 90.0 and -3.0 <= mag <= 25.0):
            raise ValueError(f"stars: {sid}: value out of range ({lon}, {lat}, {mag})")
        try:
            bv = float(p.get("bv"))
        except (TypeError, ValueError, OverflowError):
            bv = None
        out.append((sid, lon % 360.0, lat, mag, bv))
    return out


class StarSet:
    """Stars sorted by magnitude, so a magnitude limit is a prefix slice and one vectorised pass does the rest."""
    level = ""  # file stem it was loaded from, for the chart read-out

    def __init__(self, rows, named=()):
        """named: [(ra_deg, dec_deg)] of stars the chart already draws and makes clickable; they are left out here."""
        skip = set()
        for ra0, dec0 in named:
            cosd = math.cos(math.radians(dec0))
            best, best_d = None, MATCH_DEG
            for i, (_h, ra, dec, _m, _b) in enumerate(rows):
                if abs(dec - dec0) >= best_d:  # cheap reject: matters with 300k rows
                    continue
                d = math.hypot((((ra - ra0) + 180.0) % 360.0 - 180.0) * cosd, dec - dec0)
                if d < best_d:
                    best, best_d = i, d
            if best is not None:
                skip.add(best)
        kept = sorted((r for i, r in enumerate(rows) if i not in skip), key=lambda r: r[3])
        self.rows = kept
        self.mags = [r[3] for r in kept]
        self.ra = [r[1] for r in kept]
        self.dec = [r[2] for r in kept]
        self.bv = [r[4] for r in kept]  # B-V or None
        self.hip = [r[0] for r in kept]
        self.n_skipped = len(skip)

    def visible(self, jd, lat, lon, mag_limit):
        """[(alt, az, mag, bv or None, hip)] for stars up to mag_limit above the horizon (degrees, azimuth from north)."""
        n = bisect.bisect_right(self.mags, mag_limit)
        if n == 0:
            return []
        if use_numpy():
            a, z = np_altaz(*np_precess(np.asarray(self.ra[:n], float), np.asarray(self.dec[:n], float), jd), jd, lat, lon)
            idx = np.nonzero(a > 0)[0]
            return [(float(a[i]), float(z[i]), self.mags[i], self.bv[i], self.hip[i]) for i in idx]
        out = []
        for r, d, m, b, h in zip(self.ra[:n], self.dec[:n], self.mags[:n], self.bv[:n], self.hip[:n]):
            a, z = altaz(*precess(r, d, jd), jd, lat, lon)
            if a > 0:
                out.append((a, z, m, b, h))
        return out


EMPTY = StarSet([])
_CACHE = {}


def _json_set(path, named):
    try:
        with open(path, "r", encoding="utf-8") as f:
            doc = json.load(f)
    except json.JSONDecodeError as e:
        raise ValueError(f"{os.path.basename(path)}: invalid JSON ({e})") from e
    return StarSet(parse_stars(doc), named)


def load_set(directory=None, named=()):
    """Read stars.6.json. Missing -> empty set (not an error); malformed -> ValueError."""
    try:
        return _json_set(os.path.join(directory or data_dir(), STARS_FILE), named)
    except FileNotFoundError:
        return EMPTY


def load_binary(path, named=()):
    from astro.star_catalog_binary import StarCatalogBinary
    with StarCatalogBinary(path) as cat:
        return StarSet([(r.hip_id, r.ra, r.dec, r.magnitude, r.bv if r.has_bv else None) for r in cat], named)


def _load_level(name, named):
    d = data_dir()
    b, j = os.path.join(d, "binary", name + ".awst"), os.path.join(d, name + ".json")
    if os.path.exists(b):
        return load_binary(b, named)
    if os.path.exists(j):
        return _json_set(j, named)
    return None


def get_stars(named=(), mag_limit=6.0):
    """Lazy, cached per level. -> (StarSet, error text or ''). Never raises: the chart just shows no faint stars.
    Uses the shallowest available level that reaches mag_limit (a limit is a prefix of the sorted set)."""
    err = ""
    named_key = tuple(sorted((float(ra) % 360.0, float(dec)) for ra, dec in named))
    # deep enough first, then deeper, then the deepest shallower one that exists (never 'no stars' just because stars.8 is absent)
    for name in [n for d, n in LEVELS if d >= mag_limit] + [n for d, n in reversed(LEVELS) if d < mag_limit]:
        key = (name, named_key)
        if key not in _CACHE:
            try:
                got = _load_level(name, named_key)
                if got is not None:
                    got.level = name
                _CACHE[key] = (got, "")
            except (ValueError, OSError, KeyError, TypeError, IndexError, AttributeError,
                    OverflowError, struct.error) as e:
                _CACHE[key] = (None, f"star data unusable ({name}): {e}")
        st, e = _CACHE[key]
        if st is not None:
            return st, err
        err = err or e
    return EMPTY, err


def get_names():
    """{hip string: proper name} from starnames.json; {} when missing or unusable."""
    if "names" not in _CACHE:
        out = {}
        try:
            with open(os.path.join(data_dir(), NAMES_FILE), "r", encoding="utf-8") as f:
                for k, v in json.load(f).items():
                    n = (v.get("name") or v.get("desig") or v.get("bayer") or "").strip() if isinstance(v, dict) else ""
                    if n:
                        out[str(k)] = n
        except (OSError, ValueError, AttributeError):
            out = {}
        _CACHE["names"] = out
    return _CACHE["names"]
