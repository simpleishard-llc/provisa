# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1224 (amended 2026-12-14): a result saved to a file names its columns as the inline answer
does. The landed statement's outermost projections are renamed to the answer's names, in place."""

# Requirements: REQ-1224

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlglot

from provisa.compiler.sql_types import ColumnRef, answer_names
from provisa.executor.redirect import (
    Delivery,
    RedirectConfig,
    _named_as_answered,
    name_deliveries,
)


def _named(sql: str, names: tuple[str, ...]) -> str:
    return _named_as_answered(sqlglot.parse_one(sql, read="duckdb"), names).sql("duckdb")


def test_a_column_is_landed_under_its_field_not_its_stored_name():
    assert _named(
        'SELECT "t0"."id" AS "id", "t0"."shelf_code" FROM "s" AS "t0" LIMIT 5',
        ("id", "shelfCode"),
    ) == ('SELECT "t0"."id" AS "id", "t0"."shelf_code" AS "shelfCode" FROM "s" AS "t0" LIMIT 5')


def test_an_order_by_a_renamed_column_follows_it():
    assert _named(
        'SELECT "t0"."shelf_code" AS "shelf_code" FROM "s" AS "t0" ORDER BY "shelf_code"',
        ("shelfCode",),
    ) == ('SELECT "t0"."shelf_code" AS "shelfCode" FROM "s" AS "t0" ORDER BY "shelfCode"')


def test_a_union_is_named_by_its_first_read():
    assert _named("SELECT a AS x FROM s UNION ALL SELECT b FROM r ORDER BY x", ("y",)) == (
        'SELECT a AS "y" FROM s UNION ALL SELECT b FROM r ORDER BY "y"'
    )


def test_a_column_past_the_answers_names_keeps_its_name():
    assert _named("SELECT a AS a, b AS b, c AS place FROM t", ("A", "B")) == (
        'SELECT a AS "A", b AS "B", c AS place FROM t'
    )


def test_a_statement_with_fewer_columns_than_its_answer_is_refused():
    with pytest.raises(ValueError, match="has 1 columns, not the 2"):
        _named("SELECT a FROM t", ("a", "b"))


def test_a_star_is_refused():
    with pytest.raises(ValueError):
        _named("SELECT * FROM t", ("a",))


def test_answer_names_are_fields_and_a_relationships_are_dotted():
    columns = [
        ColumnRef(alias="t0", column="shelf_code", field_name="shelfCode", nested_in=None),
        ColumnRef(alias="t1", column="code", field_name="code", nested_in="store"),
    ]
    assert answer_names(columns) == ["shelfCode", "store.code"]


def test_both_deliveries_of_a_plan_are_named():
    config = RedirectConfig(
        enabled=True,
        threshold=10,
        bucket="b",
        endpoint_url="",
        access_key="",
        secret_key="",
        ttl=60,
    )
    plan = SimpleNamespace(
        materialize=Delivery(output_format="csv", config=config),
        auto_deliver=None,
    )
    name_deliveries(plan, ["id", "shelfCode"])
    assert plan.materialize.column_names == ("id", "shelfCode")
    assert plan.auto_deliver is None

    plan = SimpleNamespace(
        materialize=None, auto_deliver=Delivery(output_format="csv", config=config)
    )
    name_deliveries(plan, ["shelfCode"])
    assert plan.auto_deliver.column_names == ("shelfCode",)
