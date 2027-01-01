# Copyright (c) 2026 Kenneth Stott
# Canary: 7c1e5f0a-3b2d-4e8f-9a61-2d4b8c0e7f35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the checks of a save cost (REQ-2438, REQ-2320).

A table save compiles only the metrics that read what it saves, each once, and reads the model for
none when no metric does; what it refuses is unchanged. The column check after it opens one engine
per kind of source, and calls no API to list a table's columns."""

# Requirements: REQ-2438, REQ-2320

from __future__ import annotations

from collections import Counter
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select

from provisa.api.admin import schema_mutation, schema_mutation_ops
from provisa.compiler import metric_expand
from provisa.core.repositories import metric as metric_repo
from provisa.core.listed_types import Listed
from provisa.core.models import Metric
from tests.unit.table_version import as_read
from tests.unit.test_metric_refused_at_save import (
    NOT_COMPILED,
    _column,
    _hold,
    _table,
    model,  # noqa: F401 -- the fixture
)
from tests.unit.test_rebuild_overtaken import state  # noqa: F401 -- the fixture
from tests.unit.test_source_setup_outcomes import DEV, ORG, envs  # noqa: F401 -- the fixture
from tests.unit.test_table_save_atomic import _info, _served, plane  # noqa: F401 -- fixtures


@pytest.fixture
def counted(monkeypatch) -> SimpleNamespace:
    """How often each metric is compiled, and how often the model is read to compile them."""
    from provisa.entities import views

    seen = SimpleNamespace(compiled=Counter(), reads=0)
    compile_one, sync = metric_expand._compile_metric, views.sync

    def _compile(name, *args, **kwargs):
        seen.compiled[name] += 1
        return compile_one(name, *args, **kwargs)

    async def _sync(conn):  # the first step of each read of the model the metrics compile over
        seen.reads += 1
        return await sync(conn)

    monkeypatch.setattr(metric_expand, "_compile_metric", _compile)
    monkeypatch.setattr(views, "sync", _sync)
    return seen


def _orders(alias: str = "bookings", seats: str = "seats"):
    return _table("orders", _column("id"), _column("qty", alias=seats), alias=alias)


async def _update(db, changed):
    return await schema_mutation.Mutation().update_table(_info(), await as_read(db, changed))


# --- the metrics a table save compiles ----------------------------------------------------------


async def test_a_save_no_metric_reads_compiles_none_and_reads_no_model(model, counted):  # noqa: F811
    await _hold(model, refunded="SUM(refunds.amount)")
    counted.compiled.clear()
    made = await _update(model, _orders())
    assert made.success, made.message
    assert (counted.compiled, counted.reads) == (Counter(), 0)


async def test_a_registration_no_metric_reads_compiles_none(model, counted):  # noqa: F811
    await _hold(model, refunded="SUM(refunds.amount)")
    counted.compiled.clear()
    made = await schema_mutation_ops.register_table(_info(), _table("fees", _column("id")))
    assert made.success, made.message
    assert (counted.compiled, counted.reads) == (Counter(), 0)


@pytest.mark.parametrize("read_as", ["SUM(orders.qty)", "SUM(bookings.seats)"])
async def test_a_save_compiles_each_metric_reading_the_table_once(model, counted, read_as):  # noqa: F811
    await _hold(model, booked=read_as, refunded="SUM(refunds.amount)")
    counted.compiled.clear()
    made = await _update(model, _orders())
    assert made.success, made.message
    assert counted.compiled == Counter({"booked": 1})


async def test_a_registration_compiles_each_metric_reading_the_table_once(model, counted):  # noqa: F811
    await _hold(model, booked="SUM(bookings.seats)", refunded="SUM(refunds.amount)")
    counted.compiled.clear()
    made = await schema_mutation_ops.register_table(_info(), _orders())
    assert made.success, made.message
    assert counted.compiled == Counter({"booked": 1})


async def test_a_metric_joining_tables_is_compiled_whichever_table_is_saved(model, counted):  # noqa: F811
    """Its join path may run through the table saved."""
    await _hold(model, net="SUM(bookings.seats) / SUM(refunds.amount)")
    counted.compiled.clear()
    made = await schema_mutation_ops.register_table(_info(), _table("fees", _column("id")))
    assert made.success, made.message
    assert counted.compiled == Counter({"net": 1})


async def test_a_metric_composed_of_one_reading_the_table_is_compiled(model, counted):  # noqa: F811
    await _hold(model, booked="SUM(bookings.seats)")
    await _hold(model, twice="2 * metric('booked')", refunded="SUM(refunds.amount)")
    counted.compiled.clear()
    made = await _update(model, _orders())
    assert made.success, made.message
    assert counted.compiled == Counter({"booked": 1, "twice": 1})


async def test_a_metric_reading_no_registered_table_is_compiled(model, counted):  # noqa: F811
    """An entity view's or a Class's table is the build's to derive: any save may change it."""
    async with model.acquire() as conn:
        await metric_repo.upsert(
            conn, Metric(name="seen", expression="COUNT(somewhere.id)", visible_to=["support"])
        )
    counted.compiled.clear()
    made = await _update(model, _orders())
    assert made.success, made.message
    # No table here is named so: it does not compile, as saved nor as it was.
    assert counted.compiled == Counter({"seen": 2})


async def test_a_metric_reading_a_name_an_entity_view_answers_to_is_compiled(model, counted):  # noqa: F811
    """The view is the build's to derive from the model: any save may change it."""
    from sqlalchemy import insert

    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.core.schema_org import domains, registered_tables, sources

    async with model.acquire() as conn:
        if (
            await conn.execute_core(select(sources.c.id).where(sources.c.id == DERIVED_SOURCE_ID))
        ).first() is None:
            await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
        await conn.execute_core(insert(domains).values(id="links"))
        await conn.execute_core(
            insert(registered_tables).values(
                source_id=DERIVED_SOURCE_ID,
                domain_id="links",
                schema_name="entity",
                table_name="refund_links",
                alias="refunds",
            )
        )
    await _hold(model, refunded="SUM(refunds.amount)")
    counted.compiled.clear()
    made = await schema_mutation_ops.register_table(_info(), _table("fees", _column("id")))
    assert made.success, made.message
    assert counted.compiled == Counter({"refunded": 1})


async def test_a_save_of_a_table_a_class_is_grounded_in_compiles_every_metric(model, counted):  # noqa: F811
    """The Class table the build derives from it is the save's too, whatever its name."""
    from sqlalchemy import insert, update

    from provisa.core.schema_org import glossary_terms, registered_tables

    async with model.acquire() as conn:
        term = (
            await conn.execute_core(
                insert(glossary_terms).values(name="Booking").returning(glossary_terms.c.id)
            )
        ).scalar_one()
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.table_name == "orders")
            .values(class_term_id=term)
        )
    await _hold(model, refunded="SUM(refunds.amount)")
    counted.compiled.clear()
    made = await _update(model, _orders())
    assert made.success, made.message
    assert counted.compiled == Counter({"refunded": 1})


# --- what a table save refuses, unchanged --------------------------------------------------------


@pytest.mark.parametrize(
    "changed", [_orders(alias="journeys"), _orders(seats="places")], ids=["table", "column"]
)
async def test_a_rename_that_breaks_a_metric_is_still_refused(model, counted, changed):  # noqa: F811
    await _hold(model, booked="SUM(bookings.seats)")
    counted.compiled.clear()
    result = await _update(model, changed)
    assert (result.success, result.code) == (False, NOT_COMPILED), result.message
    assert "metric 'booked'" in result.message
    assert counted.compiled == Counter({"booked": 2})  # once as saved, once as it was


async def test_a_registration_under_another_alias_that_breaks_a_metric_is_refused(model):  # noqa: F811
    await _hold(model, booked="SUM(bookings.seats)")
    result = await schema_mutation_ops.register_table(_info(), _orders(alias="journeys"))
    assert (result.success, result.code) == (False, NOT_COMPILED), result.message


async def test_a_metric_that_did_not_compile_before_does_not_refuse_the_save(model, counted):  # noqa: F811
    await _hold(model, broken="SUM(bookings.missing)", refunded="SUM(refunds.amount)")
    counted.compiled.clear()
    made = await _update(model, _orders())
    assert made.success, made.message
    assert counted.compiled == Counter({"broken": 2})


async def test_a_metric_elsewhere_that_does_not_compile_does_not_refuse_the_save(model, counted):  # noqa: F811
    await _hold(model, broken="SUM(refunds.missing)")
    counted.compiled.clear()
    made = await _update(model, _orders())
    assert made.success, made.message
    assert counted.compiled == Counter()


async def test_a_metric_save_checks_every_metric(model, counted):  # noqa: F811
    await _hold(model, booked="SUM(bookings.seats)", refunded="SUM(refunds.amount)")
    counted.compiled.clear()
    result = await schema_mutation.Mutation().update_metric(
        _info(), metric_input(name="booked", expression="SUM(orders.qty)")
    )
    assert result.success, result.message
    assert counted.compiled == Counter({"booked": 1, "refunded": 1})


def metric_input(**kw: Any):
    from provisa.api.admin.types import MetricInput

    return MetricInput(**kw)


# --- the column check after a save ---------------------------------------------------------------


@pytest.fixture
def engines(tmp_path, monkeypatch) -> SimpleNamespace:
    """Two file databases of one kind, each with a table ``orders`` of its own column types,
    listed by attaching them to the bound engine: a lister of their tables, and the engine
    instances opened to list them."""
    import asyncio
    import sqlite3

    from provisa.core.models import SourceType
    from provisa.federation import duckdb_runtime
    from provisa.federation.backend import EngineBackend
    from provisa.federation.engine import build_engine
    from tests.unit.test_json_column_drift import _listed

    sources = {}
    for source_id, amount in (("east", "INTEGER"), ("west", "TEXT")):
        path = tmp_path / f"{source_id}.sqlite"
        db = sqlite3.connect(path)
        db.execute(f"CREATE TABLE orders (id INTEGER, amount {amount})")
        db.commit()
        db.close()
        sources[source_id] = SimpleNamespace(
            id=source_id,
            type=SourceType.sqlite,
            path=str(path),
            max_live_concurrency=None,
            pool_max=10,
            download_from=None,
        )
    opened: list[str] = []

    class Counted(duckdb_runtime.DuckDBFederationRuntime):
        def __init__(self, **kwargs) -> None:
            super().__init__(**kwargs)
            opened.append("open")

    monkeypatch.setattr(duckdb_runtime, "DuckDBFederationRuntime", Counted)
    backend = EngineBackend(build_engine())

    async def listing(source_id, schema, table):
        described = await asyncio.to_thread(
            backend.introspect_columns, None, sources[source_id], schema, table
        )
        return _listed(**{name: (kind, "duckdb") for name, kind in described.items()})

    return SimpleNamespace(listing=listing, opened=opened)


def _orders_of(source_id: str) -> dict:
    from tests.unit.test_json_column_drift import _column, _table

    return {
        **_table(
            "orders", _column("id", "BIGINT", "duckdb"), _column("amount", "BIGINT", "duckdb")
        ),
        "source_id": source_id,
    }


async def test_the_sources_of_one_kind_are_listed_through_one_engine(engines):
    """An engine instance opened for each source made each check after a save open about eight."""
    from provisa.api import column_drift

    tables = [_orders_of("east"), _orders_of("west")]
    kinds = {"east": "sqlite", "west": "sqlite"}
    found = await column_drift.found(tables, engines.listing, {}, {}, kinds)
    assert engines.opened == ["open"]
    # Each source's table is its own, though both are public.orders.
    assert {key: listed.type.lower() for key, listed in found.first.items()} == {
        ("east", "public", "orders", "id"): "bigint",
        ("east", "public", "orders", "amount"): "bigint",
        ("west", "public", "orders", "id"): "bigint",
        ("west", "public", "orders", "amount"): "varchar",
    }


async def test_sources_of_two_kinds_are_listed_through_an_engine_each(engines):
    from provisa.api import column_drift

    tables = [_orders_of("east"), _orders_of("west")]
    kinds = {"east": "sqlite", "west": "duckdb"}
    await column_drift.found(tables, engines.listing, {}, {}, kinds)
    assert engines.opened == ["open", "open"]


def _map_spec() -> dict:
    """A spec whose one operation, declared a query, answers a map whose keys and values it does
    not type: what columns it has is read off an answer of the API when it is registered. (A map
    whose values are typed, as petstore's getInventory, is read as status and count rows.)"""
    answer = {"type": "object", "additionalProperties": True}
    return {
        "openapi": "3.0.0",
        "paths": {
            "/tallies": {
                "get": {
                    "operationId": "getTallies",
                    "x-provisa-kind": "query",
                    "responses": {"200": {"content": {"application/json": {"schema": answer}}}},
                }
            }
        },
    }


@pytest.fixture
def api(monkeypatch) -> SimpleNamespace:
    """A source ``api`` serving :func:`_map_spec`, its table registered with the columns the API
    answered, and every call made to the API."""
    import provisa.api.app as app
    from provisa.api.admin import schema_helpers, schema_query
    from provisa.core.repositories import table as table_repo
    from tests.bound_statements import held_remote

    served = SimpleNamespace(
        source_types={"api": "openapi"},
        openapi_specs=held_remote({}),
        federation_engine=SimpleNamespace(engine=SimpleNamespace(dialect="duckdb")),
    )
    served.openapi_specs.hold(
        "api", {"spec": _map_spec(), "base_url": "https://api.test"}, version=0
    )
    monkeypatch.setattr(app, "state", served)
    monkeypatch.setattr(schema_query, "_engine_reaches_live", lambda _s, _t: False)
    calls: list[str] = []

    async def _call(base_url, query):
        calls.append(base_url + query.path)
        return [{"name": k, "type": schema_helpers.map_value_type(query)} for k in ("ok", "late")]

    monkeypatch.setattr(schema_query, "_dynamic_openapi_columns", _call)
    monkeypatch.setattr(schema_helpers, "_dynamic_openapi_columns", _call)

    class _Pool:
        def acquire(self):
            return self

        async def __aenter__(self):
            return None

        async def __aexit__(self, *_exc):
            return False

    served.model_db = _Pool()  # what the real _get_pool reads

    async def _registered(_conn, source_id, schema_name, table_name):
        assert (source_id, schema_name, table_name) == ("api", "openapi", "getTallies")
        return [
            {"column_name": name, "data_type": "text", "description": None}
            for name in ("ok", "late")
        ]

    async def _no_tags(_conn, _source_type, _table):
        return SimpleNamespace(columns={})

    monkeypatch.setattr("provisa.core.registration_tags.offered_by", _no_tags)
    monkeypatch.setattr(table_repo, "registered_columns", _registered)
    return SimpleNamespace(calls=calls)


def _tallies(**over: Any) -> dict:
    from tests.unit.test_json_column_drift import _column

    return {
        "source_id": "api",
        "schema_name": "openapi",
        "table_name": "getTallies",
        "query_template": None,
        "view_sql": None,
        "columns": [
            _column(name, "text", listed_type=None, listed_by=None) for name in ("ok", "late")
        ],
        **over,
    }


async def test_the_column_check_calls_no_api_to_list_a_tables_columns(api):
    """The columns of a map are the registered ones, typed as its spec types its values: as
    registering the table typed them, so the check finds no drift where the spec is unchanged."""
    from provisa.api import column_drift
    from provisa.api.admin.schema_query import resolve_available_columns_metadata

    drifts, first = await column_drift.found(
        [_tallies()], resolve_available_columns_metadata, {}, {}, {"api": "openapi"}
    )
    assert api.calls == []
    assert drifts == {}
    registered = await resolve_available_columns_metadata("api", "openapi", "getTallies")
    assert {key[3]: listed for key, listed in first.items()} == {
        c.name: Listed(c.native_type or c.data_type, c.listed_by) for c in registered
    }


async def test_registering_a_map_still_asks_the_api_its_columns(api):
    from provisa.api.admin.schema_query import resolve_available_columns_metadata

    columns = await resolve_available_columns_metadata("api", "openapi", "getTallies")
    assert [c.name for c in columns] == ["ok", "late"]
    assert api.calls == ["https://api.test/tallies"]
