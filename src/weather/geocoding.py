"""Open-Meteo place-name lookup. Stdlib only, no GUI."""
import math
import urllib.parse

from weather.api import http_json

API_GEO = "https://geocoding-api.open-meteo.com/v1/search"


def geocode(name):
    q = {"name": name, "count": 6, "language": "en", "format": "json"}
    data = http_json(API_GEO + "?" + urllib.parse.urlencode(q))
    if not isinstance(data, dict):
        return []
    results = data.get("results")
    if not isinstance(results, list):
        return []
    out = []
    for r in results:
        if not isinstance(r, dict):
            continue
        try:
            lat, lon = float(r["latitude"]), float(r["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (math.isfinite(lat) and math.isfinite(lon) and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            continue
        label = ", ".join(str(x) for x in (r.get("name"), r.get("admin1"), r.get("country")) if x)
        out.append({"name": label, "lat": lat, "lon": lon})
    return out
