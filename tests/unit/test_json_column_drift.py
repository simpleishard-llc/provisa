# Copyright (c) 2026 Kenneth Stott
# Canary: 7d3b81b1-1b93-4fda-b0cf-173c1edc5496
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2320: a natively nested column whose type at its source is no longer the recorded one is
found when the sources are listed again, and every read of it is refused by name until its table
is registered again."""

# Requirements: REQ-2320

from __future__ import annotations

import contextlib
import copy
from types import SimpleNamespace

import pytest

import sqlglot

from provisa.api import column_drift
from provisa.api.admin.introspect import SourceNotListable
from provisa.api.column_drift import Drift
from provisa.core.ir_types import column_typing
from provisa.core.json_refusal import JsonColumnDrift
from provisa.core.listed_types import Listed
from provisa.compiler.drifted_columns import refuse_drifted_reads
from tests.sql_text import lower_to_catalog_physical

pytestmark = pytest.mark.unit


def _column(name, native, platform="postgresql", **over):
    typing = column_typing(native, platform)
    return {
        "column_name": name,
        "data_type": typing.data_type,
        "native_type": typing.native_type,
        "native_platform": typing.native_platform,
        "array_depth": typing.array_depth,
        "element_type": typing.element_type,
        "listed_type": typing.native_type or typing.data_type,
        "listed_by": None if platform == "postgresql" else platform,
        "native_filter_type": None,
        "embedding": False,
        **over,
    }


def _table(name, *columns, **over):
    return {
        "source_id": "shop",
        "schema_name": "public",
        "table_name": name,
        "query_template": None,
        "view_sql": None,
        "columns": list(columns),
        **over,
    }


def recorded(tables):
    """The types ``tables`` are recorded with, as the store gives them."""
    return {
        (t["source_id"], t["schema_name"], t["table_name"], c["column_name"]): Listed(
            c["listed_type"], c["listed_by"]
        )
        for t in tables
        for c in t["columns"]
        if c["listed_type"] is not None
    }


async def drifts(tables, listing, held):
    """What a check of ``tables`` as they are recorded finds to have drifted."""
    return (await column_drift.found(tables, listing, held, recorded(tables), kinds(tables))).drifts


def kinds(tables):
    """Each source of ``tables`` with its type: all of one kind here."""
    return {t["source_id"]: "postgresql" for t in tables}


def _listed(**columns):
    """What a source lists: each column's type now, as ``(spelling, platform)``."""
    out = []
    for name, (spelling, platform) in columns.items():
        typing = column_typing(spelling, platform)
        by = None if platform == "postgresql" else platform
        out.append(SimpleNamespace(name=name, listed_by=by, **vars(typing)))
    return out


def _lister(listings):
    async def listing(source_id, schema, table):
        answer = listings[table]
        if isinstance(answer, Exception):
            raise answer
        return answer

    return listing


_TAGS = ("shop", "public", "orders", "tags")


async def test_a_changed_type_is_found_and_an_unchanged_one_is_not():
    tables = [_table("orders", _column("tags", "text[]"), _column("nums", "integer[]"))]
    listing = _lister(
        {"orders": _listed(tags=("integer[]", "postgresql"), nums=("int4[]", "postgresql"))}
    )
    # int4[] is integer[], spelled another way.
    assert await drifts(tables, listing, {}) == {_TAGS: Drift("text[]", "integer[]")}


async def test_a_column_that_is_no_longer_nested_is_found():
    tables = [_table("orders", _column("tags", "text[]"))]
    listing = _lister({"orders": _listed(tags=("text", "postgresql"))})
    assert await drifts(tables, listing, {}) == {_TAGS: Drift("text[]", "text")}


async def test_a_listing_through_another_system_is_compared_by_the_arrays_shape():
    tables = [_table("orders", _column("tags", "text[]"))]
    same = _lister({"orders": _listed(tags=("array(varchar)", "trino"))})
    assert await drifts(tables, same, {}) == {}
    other = _lister({"orders": _listed(tags=("array(array(varchar))", "trino"))})
    assert list(await drifts(tables, other, {})) == [_TAGS]
    # An engine may name an element by another type than the source does (numeric[] as an array of
    # doubles): its own earlier answer tells whether it has changed.
    element = _lister({"orders": _listed(tags=("array(bigint)", "trino"))})
    assert await drifts(tables, element, {}) == {}
    by_trino = _column("tags", "array(varchar)", listed_type="array(varchar)", listed_by="trino")
    assert list(await drifts([_table("orders", by_trino)], element, {})) == [_TAGS]


async def test_a_source_that_does_not_answer_keeps_what_was_found_and_hides_no_other():
    tables = [_table("orders", _column("tags", "text[]")), _table("b", _column("x", "text[]"))]
    held = {_TAGS: Drift("text[]", "integer[]")}
    listing = _lister({"orders": ConnectionError("down"), "b": _listed(x=("text[][]", "duckdb"))})
    found = await drifts(tables, listing, held)
    assert found[_TAGS] == held[_TAGS]


async def test_a_source_with_no_listing_and_a_table_of_a_query_have_nothing_to_drift_from():
    tables = [
        _table("orders", _column("tags", "text[]")),
        _table("q", _column("tags", "text[]"), query_template="SELECT 1"),
    ]
    listing = _lister({"orders": SourceNotListable("shop", "openapi", "duckdb", "columns")})
    assert await drifts(tables, listing, {}) == {}


def test_a_column_registered_again_is_not_marked():
    drifts = {_TAGS: Drift("text[]", "integer[]")}
    stale = [_table("orders", _column("tags", "text[]"))]
    again = [_table("orders", _column("tags", "integer[]"))]
    column_drift.apply(stale, drifts)
    column_drift.apply(again, drifts)
    assert stale[0]["columns"][0]["drifted_to"] == "integer[]"
    assert "drifted_to" not in again[0]["columns"][0]


async def test_the_model_is_built_again_once_with_the_column_marked(monkeypatch):
    from provisa.api import app
    from provisa.api.admin import schema_query
    from provisa.core.repositories import source_loss
    from provisa.core.repositories import table as table_repo
    from provisa.synthetic import datasets

    stored = [_table("orders", _column("tags", "text[]"))]
    runtime = SimpleNamespace(tables=copy.deepcopy(stored), column_drift={})
    builds = []

    async def build(**asked):
        builds.append(asked)
        runtime.tables = copy.deepcopy(stored)
        column_drift.apply(runtime.tables, runtime.column_drift)

    async def held(_conn):
        return recorded(stored)

    async def bound(_conn):
        return {}

    listings = {"orders": _listed(tags=("integer[]", "postgresql"))}
    monkeypatch.setattr(app, "_rebuild_schemas", build)
    monkeypatch.setattr(schema_query, "resolve_available_columns_metadata", _lister(listings))
    monkeypatch.setattr(table_repo, "listed_types", held)
    monkeypatch.setattr(datasets, "synthetic_sources", bound)
    lost = []

    async def settle(_conn, found):
        lost.append(found)

    monkeypatch.setattr(source_loss, "settle", settle)
    state = SimpleNamespace(
        _active_runtime=lambda: runtime,
        source_types={"shop": "postgresql"},
        source_pools=SimpleNamespace(has=lambda _source_id: True),
        model_db=SimpleNamespace(acquire=lambda: contextlib.nullcontext()),
    )

    await column_drift.settle_column_drift(state)
    assert runtime.tables[0]["columns"][0]["drifted_to"] == "integer[]"
    await column_drift.settle_column_drift(state)  # the check that build starts finds the same
    assert builds == [{"announce": False}]
    assert lost == [{("shop", "public", "orders"): frozenset()}] * 2  # REQ-1387

    stored[0]["columns"][0] = _column("tags", "integer[]")  # registered again
    await build()
    assert "drifted_to" not in runtime.tables[0]["columns"][0]


_DRIFTED = {
    ("public", "orders"): {
        "tags": ("orders", "tags", "text[]", "integer[]"),
    }
}
_HELD = {("public", "orders"): frozenset({"id", "tags", "nums"})}


@pytest.mark.parametrize(
    "sql",
    [
        'SELECT o.tags FROM "public"."orders" AS o',
        'SELECT o.id FROM "public"."orders" AS o WHERE o.tags IS NULL',
        'SELECT o.id FROM "public"."orders" AS o WHERE o.tags = ARRAY[\'a\']',
        'SELECT s.tags FROM (SELECT o.tags FROM "public"."orders" AS o) AS s',
    ],
)
def test_every_read_of_a_drifted_column_is_refused_by_name(sql):
    with pytest.raises(JsonColumnDrift) as refused:
        refuse_drifted_reads(sqlglot.parse_one(sql, read="postgres"), _DRIFTED, _HELD)
    assert refused.value.code == "model.json_column_drift"
    assert refused.value.params == {
        "table": "orders",
        "column": "tags",
        "recorded_type": "text[]",
        "current_type": "integer[]",
    }


def test_a_statement_that_reads_the_tables_other_columns_is_answered():
    said = 'SELECT o.id, o.nums FROM "public"."orders" AS o'
    refuse_drifted_reads(sqlglot.parse_one(said, read="postgres"), _DRIFTED, _HELD)


def _built(drifts: dict, **tags):
    """The context of a build of ``orders``, its ``tags`` column as ``drifts`` and ``tags`` say."""
    from provisa.compiler.context import build_context
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.compiler.schema_gen import SchemaInput

    table = _table(
        "orders",
        _column("id", "integer", visible_to=["admin"]),
        _column("tags", "text[]", visible_to=["admin"], **tags),
        id=1,
        domain_id="shop",
        write_ops=[],
        write_returns_rows=False,
        write_refused_forms=[],
    )
    column_drift.apply([table], drifts)
    return build_context(
        SchemaInput(
            tables=[table],
            relationships=[],
            column_types={
                1: [
                    ColumnMetadata(column_name="id", data_type="integer", is_nullable=False),
                    ColumnMetadata(column_name="tags", data_type="json", is_nullable=True),
                ]
            },
            naming_rules=[],
            role={"id": "admin", "capabilities": ["admin"], "domain_access": ["*"]},
            domains=[{"id": "shop", "description": "Shop"}],
            source_types={"shop": "postgresql"},
        )
    )


def test_a_build_of_the_marked_rows_refuses_the_columns_reads():
    """The rows a build is made from, to the statement it lowers."""
    ctx = _built({_TAGS: Drift("text[]", "integer[]")})
    with pytest.raises(JsonColumnDrift, match="orders.tags was registered as text"):
        lower_to_catalog_physical('SELECT o.tags FROM "public"."orders" AS o', ctx)


def test_a_build_refuses_the_reads_of_a_column_missing_at_its_source_and_no_others():
    """REQ-1387: a remote read leaves the column out, so it is never answered with nulls."""
    ctx = _built({}, missing_at_source=True)
    with pytest.raises(JsonColumnDrift) as refused:
        lower_to_catalog_physical('SELECT o.tags FROM "public"."orders" AS o', ctx)
    assert refused.value.code == "model.column_missing_at_source"
    lower_to_catalog_physical('SELECT o.id FROM "public"."orders" AS o', ctx)
