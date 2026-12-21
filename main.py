"""
ASTROWEATHER - observing forecast + telescope toolkit

  python -m pip install -r requirements.txt
  python main.py

Pages
  Tonight    deep-sky and planetary scores, best window, insights, planets, targets
  Forecast   hour-by-hour heat map: light, moon, 3 cloud layers, rain, transparency,
             seeing, wind, gusts, humidity, dew margin, temperature, scores
  Planner    rank targets over a date/time range, with reasons, eyepiece advice and an altitude graph
  Sky        live alt-az sky chart with a time slider (sun, moon, planets, stars, deep sky)
  Telescope  specs, eyepiece table, magnification / field / arcs / resolution /
             drift-time calculators and a camera (imaging) calculator
  Settings   location search, units, light pollution (Bortle), your gear

Data: Open-Meteo (free, no API key) for weather + air quality. Sun, Moon, planets and
sky positions are computed locally (no internet needed for those).
Honest note: no free service gives a true "seeing" forecast, so Seeing and
Transparency here are scientifically-motivated proxies (jet-stream wind, ground wind,
thermal change, CAPE / aerosols, humidity, visibility). See Settings > How scores work.

This file is only a launcher for a source checkout; the startup logic lives in src/astroweather/app.py.
"""
import os
import sys

_SRC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")
if os.path.isdir(_SRC_DIR) and _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)  # the checkout wins over any older installed copy

from astroweather.app import main

if __name__ == "__main__":
    sys.exit(main())
