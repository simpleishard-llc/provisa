# Copyright (c) 2026 Kenneth Stott
# Canary: 9669c1e4-dcc3-45ff-8bd2-4506fb9969bf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Engine reads outside the query pipeline address a replica-served table at its replica
(REQ-1912).

A table served from its replica has nothing at its registered name on the engine: a floored
source has no live attach at all. The query pipeline renames such a table at the transpile seam;
these are the engine reads that build their own statement — the materialized-view preflight
inputs, the statistics refresh — and each must reach the table through the same published routes,
by the rewrite (``address_replicas``) or, for a statement that is not a query, by the one-table
lookup (``read_address``). A discovery run's sample is not one of them: it is read through the
query pipeline itself.
"""

# Requirements: REQ-1912, REQ-826

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pyarrow as pa
import pytest
import sqlglot

from provisa.executor.result import QueryResult
from provisa.federation.engine import build_engine
from provisa.federation.replica_address import (
    AmbiguousReplica,
    ReplicaRoute,
    ReplicaRoutes,
    read_address,
)
from provisa.federation.replica_guard import ReplicaUnavailable
from provisa.federation.runtime import EngineRuntime
from tests.helpers import engine_plan, build_through_a_stand_in_pipeline

pytestmark = pytest.mark.unit

_LIVE = ("src", "public", "customers")
_REGISTERED = ("src", "public", "orders")
_REPLICA = ("provisa_admin", "org_acme_replicas", "src__public__orders")


def _routes(engine_name: str, **extra: Any) -> ReplicaRoutes:
    return ReplicaRoutes(
        engine_name=engine_name,
        routes={_REGISTERED: ReplicaRoute("src", "orders", _REPLICA)},
        **extra,
    )


class _Runtime(EngineRuntime):
    """The real runtime over the published routes; the engine terminals record what they are
    given instead of dialing an engine."""

    def __init__(self, routes_extra: dict | None = None) -> None:
        engine = build_engine("trino")
        state = SimpleNamespace(
            replica_routes=_routes(engine.name, **(routes_extra or {})), view_sql_map={}
        )
        super().__init__(engine, state)
        self.statements: list[str] = []
        self.analyzed: list[tuple[str | None, str, str]] = []
        self.rows: list[tuple] = []

    async def execute_engine(self, statement: Any, *args: Any, **kwargs: Any) -> QueryResult:
        del args, kwargs
        self.statements.append(self._statement(statement).text)
        return QueryResult(rows=list(self.rows), column_names=[])

    def execute_engine_stream(self, statement: Any, *args: Any, **kwargs: Any) -> tuple[Any, Any]:
        del args, kwargs
        self.statements.append(self._statement(statement).text)
        return object(), iter(pa.Table.from_pylist([{"id": 1}]).to_batches())

    async def analyze_landed_table(self, *, catalog: str | None, schema: str, table: str) -> None:
        self.analyzed.append((catalog, schema, table))


# -- the one-table lookup ---------------------------------------------------------------------------


def test_read_address_is_the_replica_for_a_served_table_and_the_name_itself_for_a_live_one():
    routes = _routes("trino")
    assert read_address(_REGISTERED, routes) == _REPLICA
    assert read_address(_LIVE, routes) == _LIVE


def test_read_address_refuses_what_the_rewrite_refuses():
    cause = RuntimeError("store unreachable")
    unreconciled = _routes("trino", unreconciled={("src", "orders"): cause})
    with pytest.raises(ReplicaUnavailable):
        read_address(_REGISTERED, unreconciled)
    shared = ReplicaRoutes(engine_name="trino", ambiguous={_REGISTERED: ("a", "b")})
    with pytest.raises(AmbiguousReplica):
        read_address(_REGISTERED, shared)


def test_the_runtime_answers_the_lookup_from_the_published_routes():
    rt = _Runtime()
    assert rt.read_address(*_REGISTERED) == _REPLICA
    assert rt.read_address(*_LIVE) == _LIVE
    # A runtime with no registry published has no table served from a replica.
    bare = EngineRuntime(build_engine("trino"), SimpleNamespace())
    assert bare.read_address(*_REGISTERED) == _REGISTERED


# -- discovery: sample -----------------------------------------------------------------------------


async def test_discovery_samples_a_table_through_the_governed_pipeline_at_its_published_name(
    monkeypatch,
):
    """A discovery run builds no engine statement of its own: it reads a table's sample values as
    the profiler does, through the one query pipeline, by the name the table is published under,
    so a replica-served table is read at its replica by the transpile seam. Its columns come from
    the registration, never an engine's information_schema."""
    from provisa.discovery import gather
    from provisa.profiler import run as profiler

    statements: list[str] = []

    async def governed(sql: str) -> tuple[list[str], list[tuple]]:
        statements.append(sql)
        return ["id"], [(7,)]

    monkeypatch.setattr(profiler, "_governed", governed)
    monkeypatch.setattr(
        gather, "_published", lambda state, table_id, name: ('"sales"."orders"', {"id": "id"})
    )
    samples = await gather._samples(object(), 1, "orders", ["id", "absent"], 5)
    assert samples == {"id": ("7",)}
    (sql,) = statements
    assert sql.startswith('SELECT DISTINCT "id" FROM "sales"."orders" WHERE "id" IS NOT NULL ')
    assert "src.public.orders" not in sql.replace('"', "")


# -- materialized-view preflight inputs -------------------------------------------------------------


async def test_a_preflight_stream_reads_the_replica_and_keeps_the_inputs_own_name():
    from provisa.mv.preflight_eval import _open_input_streams

    rt = _Runtime()
    streams = await _open_input_streams(rt, ["src.public.orders", "src.public.customers"])
    # The check names its inputs as the view's definition does.
    assert sorted(streams) == ["src.public.customers", "src.public.orders"]
    served, live = rt.statements
    assert '"provisa_admin"."org_acme_replicas"."src__public__orders"' in served
    assert live == 'SELECT * FROM "src"."public"."customers"'


async def test_a_preflight_count_probe_reads_the_replica():
    from provisa.mv.preflight_eval import evaluate_streams

    rt = _Runtime()
    rt.rows = [(0,)]
    check = (
        "def preflight(streams, ctx):\n"
        "    if any(r['id'] < 0 for r in streams['src.public.orders']):\n"
        "        return ctx.abort('negative id')\n"
        "    return ctx.ok()"
    )
    verdict = await evaluate_streams(rt, check, ["src.public.orders"], SimpleNamespace())
    assert verdict is not None and verdict.is_continue
    (sql,) = rt.statements
    assert "count(*)" in sql.lower() and "_preflight" in sql  # pushed down, not streamed
    assert '"provisa_admin"."org_acme_replicas"."src__public__orders"' in sql
    assert '"src"."public"."orders"' not in sql


async def test_a_refresh_names_its_preflight_inputs_as_the_view_does(monkeypatch):
    """The refresh hands the preflight the view's SELECT with its served inputs already renamed
    to their replicas; the inputs the check is keyed by come from the view's own definition."""
    from provisa.mv.models import MVDefinition
    from provisa.mv.refresh import _build_refresh_sql, _evaluate_preflight

    rt = _Runtime()
    check = (  # not expressible as one count probe: it is evaluated over the input's stream
        "def preflight(streams, ctx):\n"
        "    if len(list(streams['src.public.orders'])) > 2:\n"
        "        return ctx.quarantine('too many')\n"
        "    return ctx.ok()"
    )
    mv = MVDefinition(
        id="mv-orders",
        source_tables=[],
        target_catalog="provisa_admin",
        target_schema="org_acme_mv_cache",
        sql='SELECT "o"."id" FROM "src"."public"."orders" AS "o"',
        refresh_interval=300,
        preprocess=check,
    )
    # The one pipeline's plan for the view reads its served input at its replica (the
    # transpile seam); the build hands that statement on (REQ-1922).
    build_through_a_stand_in_pipeline(
        monkeypatch,
        lambda view: rt.render(rt.engine_physical(sqlglot.parse_one(view.sql, read="postgres"))),
    )
    select = await _build_refresh_sql(mv, rt)
    assert "org_acme_replicas" in select.sql()

    verdict = await _evaluate_preflight(rt, mv, select)

    assert verdict is not None and verdict.is_continue  # the check found its input by name
    (scan,) = rt.statements
    assert '"provisa_admin"."org_acme_replicas"."src__public__orders"' in scan


# -- statistics refresh -----------------------------------------------------------------------------


class _Rows:
    def __init__(self, rows: list) -> None:
        self._rows = rows

    def fetchall(self) -> list:
        return self._rows


class _Conn:
    async def execute_core(self, stmt: Any) -> _Rows:
        del stmt
        return _Rows(
            [
                SimpleNamespace(schema_name="public", table_name="orders"),
                SimpleNamespace(schema_name="public", table_name="customers"),
            ]
        )


class _Acquire:
    async def __aenter__(self) -> _Conn:
        return _Conn()

    async def __aexit__(self, *exc: Any) -> bool:
        del exc
        return False


async def test_refreshing_statistics_analyzes_a_replica_served_table_at_its_replica(monkeypatch):
    from provisa.api.admin import schema_mutation
    from provisa.api.admin.schema_mutation import Mutation
    from tests.unit.gate_identity import grant

    from provisa.audit.context import audit_identity_scope
    from provisa.core.request_context import current_acting_role

    rt = _Runtime()
    state = SimpleNamespace(
        federation_engine=rt, catalog_for=lambda sid: sid, model_stamp=1, org_registry={}
    )
    info, _ = grant(monkeypatch, "source_registration", state=state)
    monkeypatch.setattr("provisa.api.app.state", state)

    async def _pool() -> Any:
        return SimpleNamespace(acquire=lambda: _Acquire())

    monkeypatch.setattr(schema_mutation, "_get_pool", _pool)
    recorded: list = []
    monkeypatch.setattr(
        "provisa.audit.pipeline.enqueue_audit", lambda pending, *_a, **_k: recorded.append(pending)
    )

    token = current_acting_role.set("org_admin")
    try:
        with audit_identity_scope("admin-user", "http"):
            result = await Mutation().refresh_source_statistics(info, source_id="src")
    finally:
        current_acting_role.reset(token)

    assert result.success, result.message
    # The served table is analyzed where it lives, in the store; no statement names its source.
    assert rt.analyzed == [_REPLICA]
    assert rt.statements == ["ANALYZE src.public.customers"]
    # REQ-1760: the catalog statement runs under the system's authorization, recorded with the
    # admin who asked for it.
    assert [(p.user_id, p.role_id, p.query_text) for p in recorded] == [
        ("admin-user", "org_admin", "ANALYZE src.public.customers")
    ]


# -- a registered name resolved to its engine name --------------------------------------------------


def _registry(monkeypatch, *tables: tuple[str, str, str]) -> SimpleNamespace:
    from provisa.federation import registry_view

    async def _registered(_state):
        return [
            SimpleNamespace(source_id=source_id, schema_name=schema, table_name=name)
            for source_id, schema, name in tables
        ]

    monkeypatch.setattr(registry_view, "registered_tables", _registered)
    return SimpleNamespace(catalog_for=lambda source_id: source_id.replace("-", "_"))


async def test_a_registered_table_resolves_to_its_catalog_physical_name(monkeypatch):
    from provisa.federation.replica_routing import registered_table_key
    from provisa.mv.models import TableIdentity

    state = _registry(monkeypatch, ("sales-pg", "public", "orders"), ("crm", "main", "customers"))
    orders = TableIdentity("sales-pg", "public", "orders")
    assert await registered_table_key(build_engine("trino"), state, orders) == (
        "sales_pg",
        "public",
        "orders",
    )
    # An engine whose SQL has no catalog names the table with the catalog folded into the schema.
    assert await registered_table_key(build_engine("pg"), state, orders) == (
        None,
        "sales_pg_public",
        "orders",
    )


async def test_two_sources_same_named_tables_each_resolve_and_an_unknown_one_is_refused(
    monkeypatch,
):
    """Two sources both register ``orders``: each is addressed by its identity, never by the
    name alone."""
    from provisa.federation.replica_routing import UnknownRegisteredTable, registered_table_key
    from provisa.mv.models import TableIdentity

    state = _registry(monkeypatch, ("sales-pg", "public", "orders"), ("erp", "dbo", "orders"))
    engine = build_engine("trino")
    assert await registered_table_key(engine, state, TableIdentity("erp", "dbo", "orders")) == (
        "erp",
        "dbo",
        "orders",
    )
    with pytest.raises(UnknownRegisteredTable, match="sales-pg/public.customers"):
        await registered_table_key(engine, state, TableIdentity("sales-pg", "public", "customers"))


def _join_view() -> Any:
    from provisa.mv.models import JoinPattern, MVDefinition, TableIdentity

    return MVDefinition(
        id="mv-orders-customers",
        source_tables=["orders", "customers"],
        inputs=[TableIdentity("src", "public", t) for t in ("orders", "customers")],
        target_catalog="provisa_admin",
        target_schema="org_acme_mv_cache",
        join_pattern=JoinPattern(
            left_table="orders",
            left_column="customer_id",
            right_table="customers",
            right_column="id",
        ),
    )


def _model(monkeypatch, *tables: tuple[str, str, str]) -> SimpleNamespace:
    """Each table in the model, in a domain named for its source, with an ``id`` column; and the
    one pipeline's entry, recorded."""
    from provisa.api.app import state
    from provisa.federation import query_residency, registry_view
    from provisa.pgwire import _pipeline

    monkeypatch.setattr(
        state,
        "view_context",
        SimpleNamespace(
            tables={
                f"{source}.{name}": SimpleNamespace(
                    source_id=source,
                    schema_name=schema,
                    table_name=name,
                    original_table_name="",
                    domain_id=source,
                    display_name=name,
                    field_name=name,
                )
                for source, schema, name in tables
            }
        ),
        raising=False,
    )

    async def _registered(_state, *, catalog=False):
        return [
            SimpleNamespace(
                source_id=source,
                schema_name=schema,
                table_name=name,
                columns=[SimpleNamespace(name="id")],
            )
            for source, schema, name in tables
        ]

    calls = SimpleNamespace(routed=[], resident=[])

    async def _govern_and_route(sql, _role, **_kw):
        calls.routed.append(sql)
        return engine_plan("SELECT 1")

    async def _resident(_state, plan):
        calls.resident.append(plan.physical_sql)

    monkeypatch.setattr(registry_view, "registered_tables", _registered)
    monkeypatch.setattr(_pipeline, "_govern_and_route", _govern_and_route)
    monkeypatch.setattr(query_residency, "prepare_engine_residency", _resident)
    return calls


async def test_a_join_pattern_reads_a_replica_served_table_at_its_replica(monkeypatch):
    """A join-pattern view is built through the one pipeline (REQ-1922): its tables are named in
    the model's terms, and the plan's inputs are made readable as a read's are -- a served table
    at its replica -- before the build runs it."""
    from provisa.mv.refresh import _build_refresh_sql

    calls = _model(monkeypatch, ("src", "public", "orders"), ("src", "public", "customers"))

    sql = await _build_refresh_sql(_join_view(), _Runtime())

    [semantic] = calls.routed
    assert 'FROM "src"."orders" AS "orders" ' in semantic
    assert 'JOIN "src"."customers" AS "customers" ON ' in semantic
    assert calls.resident == ["SELECT 1"] and sql.sql() == "SELECT 1"


async def test_a_join_pattern_view_keeps_reading_its_table_after_another_source_registers_it(
    monkeypatch,
):
    """The view was bound to src's ``customers`` when it was declared. Another source registers a
    ``customers`` afterwards — that registration is not refused — and the view's refresh still
    reads src's."""
    from provisa.mv.refresh import _build_refresh_sql

    calls = _model(
        monkeypatch,
        ("src", "public", "orders"),
        ("src", "public", "customers"),
        ("crm", "public", "customers"),  # registered after the view
    )

    await _build_refresh_sql(_join_view(), _Runtime())

    [semantic] = calls.routed
    assert 'JOIN "src"."customers" AS "customers" ON ' in semantic
    assert '"crm"' not in semantic
