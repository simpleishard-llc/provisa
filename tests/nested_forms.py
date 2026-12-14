# Copyright (c) 2026 Kenneth Stott
# Canary: 8b7c2e19-54af-4d06-b1e3-6f0a9d27c584
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The city's nested reads in the two forms they have (REQ-2404): each relationship a JSON value of
its root, as the product states them, and the flat joined rows, as a file of rows is asked for.
Both are read on an engine and their answers compared, the flat rows' put together here."""

# Requirements: REQ-2404, REQ-2405

from __future__ import annotations

import json
import random

from graphql import parse, validate

from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.compiler.sql_types import ColumnRef
from provisa.executor import json_encoders as je
from tests import city_rows


def city(trip_count: int = 600) -> dict[str, list[tuple]]:
    """Forty zones, some of no trip, whose trips tie in fare, miss a fare or have no driver."""
    rng = random.Random(2404)
    trips = [
        (i, rng.randrange(1, 36), rng.choice([None, *range(6)]), rng.choice([None, 1, 2, 9]))
        for i in range(1, trip_count + 1)
    ]
    return {
        "zones": [(i, i % 4, i % 3) for i in rng.sample(range(1, 41), 40)],
        "trips": rng.sample(trips, len(trips)),
        "signs": [(z, c) for z in range(1, 30) for c in range(z % 5)],
        "drivers": [(1, 9), (2, None), (3, 9)],
        "stops": [(t, p) for t in range(1, trip_count + 1, 2) for p in range(t % 4)],
    }


def compiled(query: str, *, flat: bool = False):
    schema, ctx = city_rows.schema_and_context()
    document = parse(query)
    assert not validate(schema, document)
    (root,) = compile_query(document, ctx, flat=flat)
    return root, make_semantic_sql(root.statement_tree.copy(), ctx)


def regrouped(columns: list[ColumnRef], rows: list[tuple]) -> list[dict]:
    """The answer the flat rows spell, each level's rows told apart by their values, which no two
    rows of one parent here share."""

    def level(path: str, rows: list[tuple]) -> list[dict]:
        own = [i for i, c in enumerate(columns) if (c.nested_in or "") == path]
        prefix = f"{path}." if path else ""
        below = {
            c.nested_in: c.cardinality
            for c in columns
            if c.nested_in
            and c.nested_in.startswith(prefix)
            and "." not in c.nested_in[len(prefix) :]
        }
        groups: dict[tuple, list[tuple]] = {}
        for row in rows:
            groups.setdefault(tuple(row[i] for i in own), []).append(row)
        out = []
        for values, held in groups.items():
            if path and all(v is None for v in values):
                continue
            one = {columns[i].field_name: v for i, v in zip(own, values)}
            for field, cardinality in below.items():
                found = level(field, held)
                name = field[len(prefix) :]
                one[name] = found if cardinality == "one-to-many" else (found or [None])[0]
            out.append(one)
        return out

    return level("", rows)


def answer(read, query: str, *, flat: bool) -> list[dict]:
    root, tree = compiled(query, flat=flat)
    rows = read(tree, root.params)
    if flat:
        return regrouped(root.columns, rows)
    batches = je._encoders().RowBatches([rows], None)
    body = je.graphql_field(batches, root.columns, root.result_limit, "postgres").body
    return json.loads(body)


_TRIPS = "id fare driver { id grade }"
#: A total order at every list, so the two forms' answers are one text of the same rows.
QUERIES = {
    "every row": f"trips(order_by: [{{id: asc}}]) {{ {_TRIPS} }}",
    "nulls in their place": "trips(order_by: [{fare: desc_nulls_last}, {id: desc}]) { id fare }",
    "nulls first": "trips(order_by: [{fare: asc_nulls_first}, {id: asc}]) { id fare }",
    "a filter": f"trips(where: {{fare: {{gt: 2}}}}, order_by: [{{id: asc}}]) {{ {_TRIPS} }}",
    "a page": f"trips(order_by: [{{id: desc}}], limit: 4, offset: 2) {{ {_TRIPS} }}",
    "no row of a page": "trips(order_by: [{id: asc}], offset: 500) { id }",
    "a limit of none": "trips(order_by: [{id: asc}], limit: 0) { id }",
    "one of each fare": (
        "trips(distinct_on: [fare], order_by: [{fare: asc}, {id: desc}], limit: 5) { id fare }"
    ),
    "two lists": (
        f"trips(order_by: [{{id: asc}}]) {{ {_TRIPS} }} signs(order_by: [{{colour: desc}}])"
        " { colour }"
    ),
    "a list in a list": (
        "trips(order_by: [{id: asc}], limit: 5) { id stops(order_by: [{place: desc}], limit: 2)"
        " { place } zone { id signs(order_by: [{colour: asc}]) { colour } } }"
    ),
}

#: The roots of each query.
ROOTS = ["order_by: [{id: asc}]", "order_by: [{id: desc}], limit: 9"]
