# Copyright (c) 2026 Kenneth Stott
# Canary: 7d1e4b9a-3c62-4f08-9a5e-b81c2f6d0e73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2399: the GraphQL field writer, ``graphql.open_field(columns, result_limit)``, writes a
root field in steps: ``push(batches)`` the bytes of the roots its rows closed, ``finish()`` the
rest with what ``encode_field`` says of the rows. Rows arrive ordered by the root key, so the
pushes, concatenated, are ``encode_field``'s answer byte for byte, and what the writer holds
between pushes does not grow with the rows."""

from __future__ import annotations

import json
import random

import pyarrow as pa
import pytest

from provisa._encoders import json as encoders
from provisa.executor.json_encoders import arrow_batches, plan_tuples
from tests.unit.json_encoder.cases import CASES, C, orders, project
from tests.unit.json_encoder.test_compare import NEST_PLANS, random_plan, shapes

SCALAR = [(name, arr, mode) for name, arr, modes in CASES for mode in modes]


def key_columns(plan) -> list[int]:
    """The columns the encoder keys a root by: every root column when a relationship is a list,
    else the root columns that are not aggregates (all columns when none is)."""
    root = [i for i, c in enumerate(plan) if c.nested_in is None]
    if root and any(c.cardinality == "one-to-many" for c in plan if c.nested_in):
        return root
    keyed = [i for i in root if not plan[i].is_agg]
    return keyed or list(range(len(plan)))


def written(table: pa.Table, plan, i: int) -> list:
    """Column ``i``'s values as the encoder writes them (numbers with their digits), each with
    whether it is null, one per row; None for each row when the column cannot be written
    (encode_field refuses the table then, the order of its rows aside). Two cells the encoder keys
    alike are written alike and two it keys apart are written apart (a NaN, written "NaN", is not
    null, an infinity is not a NaN), so this text is the encoder's key."""
    c = plan[i]
    probe = [C("n"), C("v", json=c.json, json_text=c.json_text, integer=c.integer)]
    t = pa.table({"n": pa.array(range(table.num_rows), pa.int64()), "v": table.column(i)})
    try:
        body, *_ = encoders.graphql.encode_field(arrow_batches(t.to_batches()), plan_tuples(probe))
    except encoders.EncodeError:
        return [None] * table.num_rows
    rows = json.loads(
        body,
        parse_float=lambda s: ("float", s),
        parse_int=lambda s: ("int", s),
        object_pairs_hook=lambda pairs: ("object", pairs),
    )
    column = table.column(i)
    if pa.types.is_floating(column.type):
        # A NaN and an infinity are written as text; the float itself tells them from a string.
        return [repr(x) for x in column.to_pylist()]
    nulls = column.is_null().to_pylist()
    return [(null, repr(row[1][1][1])) for null, row in zip(nulls, rows, strict=True)]


def by_root_key(table: pa.Table, plan) -> pa.Table:
    """The rows grouped by root key, each group where its first row was: the order the SQL of a
    read whose roots repeat gives them."""
    cols = key_columns(plan)
    values = [written(table, plan, i) for i in cols]
    groups: dict = {}
    for r in range(table.num_rows):
        groups.setdefault(tuple(v[r] for v in values), []).append(r)
    order = [r for rows in groups.values() for r in rows]
    if order == list(range(table.num_rows)):
        return table
    return pa.concat_tables([table.slice(r, 1) for r in order]).combine_chunks()


def pushed(batches, plan, limit, push_sizes):
    """The writer's answer: each push's bytes, then finish's, concatenated, with finish's facts."""
    w = encoders.graphql.open_field(plan_tuples(plan), limit)
    out = bytearray()
    at = 0
    sizes = iter(push_sizes * (len(batches) + 1))
    while at < len(batches):
        n = next(sizes)
        out += w.push(arrow_batches(batches[at : at + n]))
        at += n
    tail, rows, joined, truncated = w.finish()
    return bytes(out + tail), rows, joined, truncated


def same_answer(table: pa.Table, plan, limit=None, chunk=None) -> str:
    """encode_field and the writer agree on ``table`` ordered by root key: the same bytes and
    facts, or the same refusal. Returns 'ok' or 'raise'."""
    table = by_root_key(table, plan)
    batches = table.to_batches(max_chunksize=chunk) if chunk else table.to_batches()
    try:
        want = encoders.graphql.encode_field(arrow_batches(batches), plan_tuples(plan), limit)
    except Exception as refused:  # noqa: BLE001 — the writer must refuse alike
        for sizes in ([1], [2, 1]):
            with pytest.raises(type(refused)) as got:
                pushed(batches, plan, limit, sizes)
            assert got.value.args == refused.args
        return "raise"
    body, rows, joined, truncated = want
    for sizes in ([1], [2, 1], [len(batches) or 1]):
        assert pushed(batches, plan, limit, sizes) == (body, rows, joined, truncated)
    return "ok"


@pytest.mark.parametrize("plan", list(NEST_PLANS), ids=list(NEST_PLANS))
@pytest.mark.parametrize("limit", [None, 0, 1, 2, 100])
@pytest.mark.parametrize("chunk", [None, 1, 3])
def test_nesting_shapes(plan, limit, chunk):
    same_answer(project(orders(), NEST_PLANS[plan]), NEST_PLANS[plan], limit, chunk)


@pytest.mark.parametrize("plan", list(NEST_PLANS), ids=list(NEST_PLANS))
def test_empty(plan):
    t = project(orders(), NEST_PLANS[plan]).slice(0, 0)
    assert same_answer(t, NEST_PLANS[plan]) == "ok"
    w = encoders.graphql.open_field(plan_tuples(NEST_PLANS[plan]), None)
    assert w.finish() == encoders.graphql.encode_field([], plan_tuples(NEST_PLANS[plan]), None)


@pytest.mark.parametrize("name,arr,mode", SCALAR, ids=[f"{c[0]}-{c[2]}" for c in SCALAR])
def test_scalar_shapes(name, arr, mode):
    for table, cols in shapes(arr, mode):
        same_answer(table, cols, chunk=2)


@pytest.mark.parametrize("seed", range(300))
def test_random_shapes(seed):
    r, t, plan = random_plan(seed)
    same_answer(t, plan, limit=r.choice([None, None, 3]), chunk=r.choice([1, 4, 16]))


def test_repeated_row_refusal_after_its_root_was_written():
    """A refusal in a root's repeated row comes after the root's first row was pushed: the
    writer refuses there as encode_field does."""
    t = pa.table({"id": [1, 1], "v": ["[1]", "[NaN]"]})
    plan = [C("id"), C("v", "rel", "many-to-one", json=True)]
    assert same_answer(t, plan, chunk=1) == "raise"


def test_finished_writer_refuses_more():
    w = encoders.graphql.open_field(plan_tuples([C("id")]), None)
    w.finish()
    with pytest.raises(encoders.EncodeError):
        w.push(arrow_batches(pa.table({"id": [1]}).to_batches()))
    with pytest.raises(encoders.EncodeError):
        w.finish()


def _big(plan, roots: int, per_root: int) -> list[pa.RecordBatch]:
    rng = random.Random(2399)
    n = roots * per_root
    t = pa.table(
        {
            "id": pa.array([i // per_root for i in range(n)], pa.int64()),
            "status": [rng.choice(["new", "paid", None]) for _ in range(n)],
            "item_id": pa.array([i % per_root for i in range(n)], pa.int64()),
            "item_qty": pa.array([rng.randint(0, 9) for _ in range(n)], pa.int32()),
        }
    )
    return t.select(list(range(len(plan)))).to_batches(max_chunksize=per_root * 4)


@pytest.mark.parametrize(
    "plan",
    [
        [C("id"), C("status")],
        [
            C("id"),
            C("status"),
            C("item_id", "items", "one-to-many"),
            C("item_qty", "items", "one-to-many"),
        ],
        [C("id"), C("status"), C("item_id", "item", "many-to-one")],
    ],
    ids=["flat", "one-to-many", "many-to-one"],
)
def test_memory_per_push_independent_of_rows(plan):
    """What the writer holds after a push (its open root) and what one push answers are the same
    after 10 pushes as after 1000: neither grows with the rows already written."""
    per_root = 5
    batches = _big(plan, roots=4000, per_root=per_root)
    w = encoders.graphql.open_field(plan_tuples(plan), None)
    held, sizes = [], []
    for b in batches:
        sizes.append(len(w.push(arrow_batches([b]))))
        held.append(w.held)
    w.finish()
    assert len(held) == 1000
    # The open root only: its values' digits grow with the rows, its entries do not.
    assert max(held) <= 2 * max(held[:10])
    assert max(sizes[10:]) <= 2 * max(sizes[1:10])
