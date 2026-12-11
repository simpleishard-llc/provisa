# Copyright (c) 2026 Kenneth Stott
# Canary: 0e6a4c19-3d7b-4f25-a8e1-9b52d7c4f063
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The first-compile shapes of the timed competitor run (REQ-2403: startup, first-compile and warm
costs apart): every shape distinct on every product, none of them a measured form or the startup
shape, flat and nested in turn, each returning its N rows, and the same-rows gate covering them."""

# Requirements: REQ-2403

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import competitor_check as cc  # noqa: E402
import competitor_timing as ct  # noqa: E402
import competitor_volume as cv  # noqa: E402
import first_compile as fc  # noqa: E402

ZONE = 132


def test_every_shape_is_a_query_text_of_its_own_on_every_product() -> None:
    shapes = fc.compile_shapes(ZONE, 10, fc.pool_size())
    assert len(shapes) == fc.pool_size()
    for product in cc.PRODUCTS:
        texts = [s.spellings[product].query for s in shapes]
        assert len(set(texts)) == len(texts), product
    assert len({s.id for s in shapes}) == len(shapes)


def test_no_shape_is_a_measured_form_or_the_startup_shape() -> None:
    shapes = fc.compile_shapes(ZONE, 10, fc.pool_size())
    reserved = [*cv.volume_forms(ZONE, [10]), fc.startup_form(10)]
    for product in cc.PRODUCTS:
        taken = {f.spellings[product].query for f in reserved}
        assert not taken & {s.spellings[product].query for s in shapes}, product


def test_the_pool_is_every_selection_but_the_reserved_ones() -> None:
    # 8 trip columns, 2 zone columns: 255 flat selections less the whole one and the startup
    # one, 3 x 255 nested selections less the whole one.
    assert fc.pool_size() == (255 - 2) + (3 * 255 - 1)


def test_more_shapes_than_the_pool_holds_are_refused() -> None:
    with pytest.raises(ValueError, match="distinct shapes"):
        fc.compile_shapes(ZONE, 10, fc.pool_size() + 1)


def test_the_stream_rotates_flat_and_nested() -> None:
    kinds = [s.id.split(".")[0] for s in fc.compile_shapes(ZONE, 10, 6)]
    assert kinds == ["trips_10", "zone_trips_10"] * 3


def test_every_shape_asks_for_the_same_rows_on_every_product() -> None:
    for shape in fc.compile_shapes(ZONE, 10, 40):
        variables = {p: dict(shape.spellings[p].variables) for p in cc.PRODUCTS}
        assert all(v == variables["provisa"] for v in variables.values()), shape.id
        assert cv.size_of(shape) == 10
        if shape.id.startswith("zone_trips_"):
            assert variables["provisa"]["zone"] == ZONE


def test_a_shape_reads_its_answer_as_rows_of_its_own_columns() -> None:
    shape = fc.compile_shapes(ZONE, 10, 1)[0]
    assert shape.columns == ("vendor_id",)
    rows = shape.spellings["postgraphile"].extract({"allTaxiTrips": {"nodes": [{"vendorId": 2}]}})
    assert rows == [{"vendor_id": 2}]


def test_repeated_shapes_are_refused() -> None:
    form = cv.flat_form(10, ("vendor_id",), shape="a")
    twin = cv.flat_form(10, ("vendor_id",), shape="b")
    with pytest.raises(ValueError, match="shapes repeat"):
        fc.check_distinct([form, twin])


def test_the_startup_shape_selects_one_column_and_is_named_apart() -> None:
    form = fc.startup_form(10)
    assert form.columns == ("trip_id",)
    assert form.id == "trips_10.startup"


# --------------------------------------------------------------------------------------------
# The same-rows gate covers the shapes before anything is timed
# --------------------------------------------------------------------------------------------


def _outcome(form: str, rows: int, equal: bool = True) -> cc.Outcome:
    ref = Counter({(i,): 1 for i in range(rows)})
    other = ref if equal else Counter({(-1,): 1})
    return cc.Outcome(form, {p: (ref if p == "provisa" else other) for p in cc.PRODUCTS})


def test_the_gate_refuses_a_shape_answering_another_row_count() -> None:
    shapes = fc.compile_shapes(ZONE, 10, 2)
    with pytest.raises(RuntimeError, match=r"not timing: zone_trips_10\.n000: wanted 10 rows"):
        ct.gate(
            shapes, lambda fs: [_outcome(f.id, 10 if f.id.startswith("trips") else 9) for f in fs]
        )


def test_the_gate_refuses_a_shape_whose_rows_differ() -> None:
    shapes = fc.compile_shapes(ZONE, 10, 1)
    with pytest.raises(RuntimeError, match=r"not timing: trips_10\.f000: DIFFERENT"):
        ct.gate(shapes, lambda fs: [_outcome(f.id, 10, equal=False) for f in fs])


def test_the_gate_passes_shapes_and_the_startup_shape_with_their_rows() -> None:
    forms = [fc.startup_form(10), *fc.compile_shapes(ZONE, 10, 4)]
    ct.gate(forms, lambda fs: [_outcome(f.id, 10) for f in fs])
