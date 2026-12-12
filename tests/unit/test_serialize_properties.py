# Copyright (c) 2026 Kenneth Stott
# Canary: 3d76e3d0-192f-4e36-b566-ac6e0ce1a96e
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Property-based tests for result serialization (REQ-047, REQ-048, REQ-049, REQ-050).

The Rust GraphQL encoder (REQ-2194) turns flat SQL rows into the nested GraphQL JSON every query
result is shaped by; the rows reach it as a row engine's do (ir_arrow.row_batch). A bug here corrupts EVERY response — dropped/duplicated rows, missing
fields, wrong values, children under the wrong parent — with no error. Two contracts:

Flat / many-to-one:
  * the envelope is exactly {"data": {root_field: [...]}};
  * each object carries exactly the projected field names;
  * every row is one object, in its place, equal to another or not (REQ-2405), capped by
    result_limit;
  * each object's values are its row's (fidelity).

One-to-many absorption:
  * a {root: [children]} model flattened to joined rows round-trips to exactly one
    object per root with its children nested — no child dropped, duplicated, or
    attributed to the wrong root (exact-equality oracle).
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from provisa.compiler.sql_types import ColumnRef
from provisa.executor.serialize import _convert_value
from tests.unit.json_encoder.rows import serialize_rows

_ROOT = "items"
# Scalar values for which _convert_value is identity, so fidelity is exact. A column holds one
# type, as an engine's does.
_COLUMN_VALUES = (st.integers(-100, 100), st.text(alphabet="abcde", max_size=3))


@st.composite
def _flat_case(draw):
    """A flat result set: n root columns (no nesting), a list of positional rows,
    and an optional result_limit. Returns (rows, columns, field_names, limit)."""
    n = draw(st.integers(min_value=1, max_value=4))
    fields = [f"f{i}" for i in range(n)]
    columns = [ColumnRef(alias="t0", column=f, field_name=f, nested_in=None) for f in fields]
    kinds = [st.one_of(draw(st.sampled_from(_COLUMN_VALUES)), st.none()) for _ in fields]
    rows = draw(st.lists(st.tuples(*kinds), max_size=10))
    limit = draw(st.one_of(st.none(), st.integers(min_value=0, max_value=12)))
    return rows, columns, fields, limit


@settings(max_examples=300, deadline=None)
@given(case=_flat_case())
def test_flat_serialization_contract(case) -> None:
    rows, columns, fields, limit = case
    out = serialize_rows(rows, columns, _ROOT, result_limit=limit)

    # Envelope shape.
    assert set(out) == {"data"}
    assert set(out["data"]) == {_ROOT}
    data = out["data"][_ROOT]
    assert isinstance(data, list)

    # Every object carries exactly the projected fields.
    for obj in data:
        assert set(obj) == set(fields)

    expected = rows if limit is None else rows[:limit]
    assert len(data) == len(expected), "an answer holds every row, up to the limit"

    # Fidelity: each object holds its row's values.
    for obj, row in zip(data, expected):
        for idx, fname in enumerate(fields):
            assert obj[fname] == _convert_value(row[idx])


# --------------------------------------------------------------------------- #
# One-to-many absorption: flat joined rows -> nested child arrays.
# --------------------------------------------------------------------------- #
_O2M_COLUMNS = [
    ColumnRef(alias="t0", column="id", field_name="id", nested_in=None),
    ColumnRef(alias="t0", column="name", field_name="name", nested_in=None),
    ColumnRef(
        alias="t1", column="cid", field_name="cid", nested_in="children", cardinality="one-to-many"
    ),
    ColumnRef(
        alias="t1",
        column="cval",
        field_name="cval",
        nested_in="children",
        cardinality="one-to-many",
    ),
    # The numbers the statement gives each child's row and each root's (REQ-2405).
    ColumnRef(
        alias="t1",
        column="r1",
        field_name="r1",
        nested_in="children",
        cardinality="one-to-many",
        row_id="number",
    ),
    ColumnRef(alias="t0", column="r0", field_name="r0", nested_in=None, row_id="number"),
]


@st.composite
def _one_to_many_case(draw):
    """A {root: [children]} model flattened to the joined rows SQL would emit (root
    repeated once per child), roots and children of equal values among them. Returns (rows, expected_items) — an exact oracle."""
    roots = draw(
        st.lists(
            st.tuples(st.integers(0, 2), st.text(alphabet="a", max_size=1)), min_size=1, max_size=4
        )
    )
    rows = []
    expected = []
    for root, (rid, rname) in enumerate(roots):
        children = draw(
            st.lists(
                st.tuples(st.integers(0, 2), st.text(alphabet="x", max_size=1)),
                min_size=0,
                max_size=3,
            )
        )
        for child, (cid, cval) in enumerate(children):
            rows.append((rid, rname, cid, cval, child, root))
        if not children:
            rows.append((rid, rname, None, None, None, root))
        expected.append(
            {
                "id": rid,
                "name": rname,
                "children": [{"cid": cid, "cval": cval} for cid, cval in children],
            }
        )
    return rows, expected


@settings(max_examples=300, deadline=None)
@given(case=_one_to_many_case())
def test_one_to_many_absorbs_children_exactly(case) -> None:
    """Joined rows collapse to one object per root with its children nested — no child
    dropped, duplicated, or attributed to the wrong root."""
    rows, expected = case
    out = serialize_rows(rows, _O2M_COLUMNS, _ROOT)
    assert out["data"][_ROOT] == expected
