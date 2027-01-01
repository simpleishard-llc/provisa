"""Probe, removed before landing: each role's surface takes a second more to build."""

import time

from provisa.api import role_surface
from tests.kept_reads_main import app  # noqa: F401

_resolve = role_surface.LazySurface.resolve


def _slow(self, *args, **how):
    if not self.built:
        time.sleep(1.0)
    return _resolve(self, *args, **how)


role_surface.LazySurface.resolve = _slow
