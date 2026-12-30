"""Shared pytest configuration for AstroWeather's test suite.

Keeps the repository's source-checkout import layout (``src/`` on ``sys.path``)
and makes sure Qt runs headlessly.  Every test restores the mutable engine
performance flags, so a test that switches NumPy off can never leak into the
next one.
"""
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _path in (_ROOT, os.path.join(_ROOT, "src")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:  # Hypothesis health checks assume one executor; mutmut reruns tests under instrumentation.
    from hypothesis import HealthCheck, settings
except ImportError:
    pass
else:
    settings.register_profile("mutmut", suppress_health_check=[HealthCheck.differing_executors])


@pytest.fixture(autouse=True)
def _restore_perf_flags():
    from astro import numpy_engine

    saved = dict(numpy_engine.PERF)
    try:
        yield
    finally:
        numpy_engine.PERF.clear()
        numpy_engine.PERF.update(saved)
