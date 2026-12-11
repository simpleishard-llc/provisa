# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0d7c2e-8f41-4a7a-9d36-2c1e6f0a9b47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The query shapes of the timed run's first-compile measurement (REQ-2403, amended 2026-12-11:
startup, first-compile and warm costs measured apart).

A first-compile figure needs every request to be a shape the product has not seen, so that it
misses each product's plan, statement and document caches. The shapes here are the volume forms
of competitor_volume with a different selection each: the flat form (the first N trips) and the
nested form (the busiest zone with its first N trips), rotated, each with its own subset of the
trip columns and, nested, of the zone columns. A different set of selected columns is a different
query text on every product and a different SQL statement under it, and every shape still returns
the same N rows (of its own columns) on all four products, which the same-rows gate checks before
anything is timed. The zone filter is the only filter the four schemas spell alike (PostGraphile's
``condition`` takes equality only), so the filter does not rotate.

Two shapes are reserved and never streamed: the measured forms themselves (every column), and the
startup shape (the flat form selecting ``trip_id`` alone), which is the first request after each
restart: its time is the product's startup cost and its answer is checked, then discarded.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator, Sequence

import competitor_check as cc
import competitor_volume as cv

STARTUP_TRIP_COLUMNS = ("trip_id",)
STARTUP_SHAPE = "startup"


def subsets(columns: Sequence[str]) -> list[tuple[str, ...]]:
    """Every non-empty subset of ``columns``, smallest first, each in the columns' order."""
    return [c for k in range(1, len(columns) + 1) for c in itertools.combinations(columns, k)]


def startup_form(size: int) -> cc.Form:
    """The first request after a restart: a shape outside the measured set and the stream."""
    return cv.flat_form(size, STARTUP_TRIP_COLUMNS, shape=STARTUP_SHAPE)


def _flat_pool(size: int) -> Iterator[cc.Form]:
    reserved = {tuple(cv.TRIP_FORM_COLUMNS), STARTUP_TRIP_COLUMNS}
    picks = (t for t in subsets(cv.TRIP_FORM_COLUMNS) if t not in reserved)
    for i, trips in enumerate(picks):
        yield cv.flat_form(size, trips, shape=f"f{i:03d}")


def _nested_pool(size: int, zone_id: int) -> Iterator[cc.Form]:
    zones = subsets(cv.ZONE_FORM_COLUMNS)
    whole = (tuple(cv.ZONE_FORM_COLUMNS), tuple(cv.TRIP_FORM_COLUMNS))
    i = 0
    for trips in subsets(cv.TRIP_FORM_COLUMNS):
        for zone in zones:
            if (zone, trips) == whole:
                continue
            yield cv.nested_form(size, zone_id, zone, trips, shape=f"n{i:03d}")
            i += 1


def pool_size() -> int:
    """How many distinct shapes there are to stream."""
    flat = len(subsets(cv.TRIP_FORM_COLUMNS)) - 2
    nested = len(subsets(cv.ZONE_FORM_COLUMNS)) * len(subsets(cv.TRIP_FORM_COLUMNS)) - 1
    return flat + nested


def compile_shapes(zone_id: int, size: int, count: int) -> list[cc.Form]:
    """``count`` distinct shapes of ``size`` rows, flat and nested in turn while both last."""
    if count > pool_size():
        raise ValueError(f"{count} shapes asked for, there are {pool_size()} distinct shapes")
    rotated = itertools.chain.from_iterable(
        itertools.zip_longest(_flat_pool(size), _nested_pool(size, zone_id))
    )
    shapes = list(itertools.islice((f for f in rotated if f is not None), count))
    check_distinct([*shapes, startup_form(size), *cv.volume_forms(zone_id, [size])])
    return shapes


def check_distinct(forms: Sequence[cc.Form]) -> None:
    """Every form a query text of its own on every product; otherwise a cache could answer one
    from another."""
    for product in cc.PRODUCTS:
        texts = [f.spellings[product].query for f in forms]
        repeated = sorted({t for t in texts if texts.count(t) > 1})
        if repeated:
            raise ValueError(f"{product}: shapes repeat: {repeated[:3]}")
    ids = [f.id for f in forms]
    if len(set(ids)) != len(ids):
        raise ValueError(f"form ids repeat: {sorted({i for i in ids if ids.count(i) > 1})}")
