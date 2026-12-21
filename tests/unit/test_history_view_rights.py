# Copyright (c) 2026 Kenneth Stott
# Canary: 4f1c8e27-9a3d-4b6e-8c05-d27a6b91e3f4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2131 (amended 2026-12-13, VIEWS THAT KEEP THEIR HISTORY): a bitemporal view is read from
its kept history, whose rows were written before any reader's rules on the view's inputs applied.
A role a rule on any input narrows, at any depth, reads it as a stored transform view is read: the
history is filtered by that rule where the rule's columns are in it, and the read is refused by
name where they are not; an output computed from a masked input is masked. This holds for the
current rows and for a read as of an earlier time. A role nothing narrows reads the history as
before.

Rows from DuckDB, through the one pipeline: each view's history is a log of two recordings, so a
current read and a read as of the first recording answer different rows."""

# Requirements: REQ-2131, REQ-1163

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from provisa.federation.connector import Capability
from provisa.mv.bitemporal import BitemporalSpec, parse_as_of
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry
from provisa.security.masking import MaskingRule, MaskType
from tests.helpers import RendersTrees
from tests.region_launch import kept_launch

pytestmark = pytest.mark.unit

HIST, PEOPLE, CUSTOMER, TOP, REGIONAL = 2, 4, 1, 5, 6
_READERS = ("analyst", "ruled", "region_ruled", "masked", "hidden")

#: A bitemporal view straight over the input table.
_HIST_SQL = "SELECT id, name AS customer_name FROM sales.people"
#: A plain view over the input table, and a bitemporal view over that view.
_CUSTOMER_SQL = "SELECT id, name AS customer_name FROM sales.people"
_TOP_SQL = "SELECT id, customer_name FROM sales.customer"
#: A bitemporal view that keeps the input's region beside its name.
_REGIONAL_SQL = "SELECT id, name AS customer_name, region FROM sales.people"

#: The two recordings each log holds: the first, then the current one.
FIRST, NOW = "2026-01-01 00:00:00", "2026-02-01 00:00:00"
BETWEEN = parse_as_of("2026-01-15T00:00:00").key()
OLD = [(7, "Ada v1"), (8, "Bo v1")]
CURRENT = [(7, "Ada"), (8, "Bo")]


def _table(table_id: int, name: str, columns: list[str], **more: Any) -> dict:
    hidden_name = name == "people"
    return {
        "id": table_id,
        "source_id": "__derived__",
        "domain_id": "sales",
        "schema_name": "sales",
        "table_name": name,
        "governance": "pre-approved",
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
        "columns": [
            {
                "column_name": c,
                "data_type": "integer" if c == "id" else "varchar",
                # The role "hidden" is served no name of the people.
                "visible_to": [
                    r for r in _READERS if not (hidden_name and c == "name" and r == "hidden")
                ],
            }
            for c in columns
        ],
        **more,
    }


class _Engine(RendersTrees):
    """DuckDB, holding the input table and each bitemporal view's log of two recordings."""

    dialect = "duckdb"

    def __init__(self) -> None:
        import duckdb

        self.con = duckdb.connect()
        self.con.execute("ATTACH ':memory:' AS pg")
        for schema in ("public", "mv"):
            self.con.execute(f"CREATE SCHEMA IF NOT EXISTS pg.{schema}")
        self.con.execute("CREATE TABLE pg.public.people (id INT, name VARCHAR, region VARCHAR)")
        self.con.execute(
            "INSERT INTO pg.public.people VALUES (7, 'Ada', 'east'), (8, 'Bo', 'west')"
        )
        for log, extra in (("bt_hist", ""), ("bt_top", ""), ("bt_regional", ", region VARCHAR")):
            self.con.execute(
                f"CREATE TABLE pg.mv.{log} (id INT, customer_name VARCHAR{extra},"
                " sys_recorded_at TIMESTAMP)"
            )
            for at, suffix in ((FIRST, " v1"), (NOW, "")):
                regions = ", 'east'" if extra else "", ", 'west'" if extra else ""
                self.con.execute(
                    f"INSERT INTO pg.mv.{log} VALUES (7, 'Ada{suffix}'{regions[0]}, '{at}'),"
                    f" (8, 'Bo{suffix}'{regions[1]}, '{at}')"
                )
        self.engine = SimpleNamespace(catalog_qualified=True, backend=self, name="duckdb")

    def connector_pushdown(self, _source):
        return Capability()

    async def read(self, plan, _state=None):
        from provisa.executor.result import QueryResult

        cur = self.con.execute(plan.physical_sql)
        names = [d[0] for d in cur.description]
        return QueryResult(rows=[tuple(r) for r in cur.fetchall()], column_names=names)


class _Model:
    def __init__(self, state: Any, engine: _Engine) -> None:
        self.state, self.engine = state, engine

    async def sql(self, role: str, statement: str, as_of: str | None = None) -> list[tuple]:
        from provisa.pgwire import _pipeline

        plan = await _pipeline._govern_and_route(statement, role, as_of=as_of)
        return sorted((await self.engine.read(plan)).rows)


def _bitemporal(view: str, log: str, definition: str, columns: tuple[str, ...]) -> tuple:
    """The view's build (its definition, its log) and its read over that log, as app_rebuild
    registers a bitemporal view."""
    from sqlglot import exp

    from provisa.mv.bitemporal import view_read

    schema, name = view.split(".")
    spec = BitemporalSpec(key=("id",), columns=columns)
    mv = MVDefinition(
        id=f"view-{view}",
        source_tables=[],
        target_catalog="pg",
        target_schema="mv",
        target_table=log,
        sql=definition,
        semantic_sql=definition,
        view_schema=schema,
        view_table=name,
        bitemporal=spec,
    )
    mv.status = MVStatus.FRESH
    mv.settled = mv.definition
    table = exp.to_table(f"pg.mv.{log}", dialect="postgres")
    return mv, spec, table, view_read(table, spec).sql(dialect="postgres")


@pytest.fixture
def model(monkeypatch):
    import sqlglot

    import provisa.api.app as appmod
    from provisa.api import app_loaders
    from provisa.compiler.compiled_query_cache import CompiledQueryCache
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.core import domain_policy, process_region
    from provisa.pgwire import _pipeline
    from provisa.transpiler.router import Route, RouteDecision
    from tests.sql_text import lower_to_catalog_physical

    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    state = appmod.state

    def put(name: str, value: Any) -> None:
        monkeypatch.setattr(state, name, value, raising=False)

    for name in ("roles", "schemas", "contexts", "rls_contexts", "table_path_maps", "proto_files"):
        put(name, {})
    put("graphql_remote_sources", {})
    put("source_types", {"pg": "postgresql", "__derived__": "duckdb"})
    put("source_catalogs", {"pg": "pg"})
    people = _table(
        PEOPLE, "people", ["id", "name", "region"], source_id="pg", schema_name="public"
    )
    tables = [
        people,
        _table(HIST, "hist", ["id", "customer_name"]),
        _table(CUSTOMER, "customer", ["id", "customer_name"]),
        _table(TOP, "top", ["id", "customer_name"]),
        _table(REGIONAL, "regional", ["id", "customer_name", "region"]),
    ]
    app_loaders._build_and_register_schemas(
        roles=[
            {
                "id": r,
                "description": "t",
                "capabilities": ["usage"],
                "domain_access": ["sales"],
            }
            for r in _READERS
        ],
        tables=tables,
        relationships=[],
        col_types_converted={
            t["id"]: [
                ColumnMetadata(c["column_name"], data_type=c["data_type"], is_nullable=True)
                for c in t["columns"]
            ]
            for t in tables
        },
        naming_rules=[],
        domains=[{"id": "sales"}],
        domain_prefix=False,
        kafka_physical={},
        tracked_functions=[],
        tracked_webhooks=[],
        gql_object_cols={},
        rls_rules=[
            # Rules on the INPUT the views read, never on the views themselves.
            {
                "table_id": PEOPLE,
                "domain_id": None,
                "role_id": "ruled",
                "filter_expr": sqlglot.parse_one("id = 7"),
            },
            {
                "table_id": PEOPLE,
                "domain_id": None,
                "role_id": "region_ruled",
                "filter_expr": sqlglot.parse_one("region = 'east'"),
            },
        ],
        metrics=[],
        withdrawn_tables=[],
        withdrawn_relationships=[],
    )
    mask = MaskingRule(mask_type=MaskType.constant, value="XXX")
    put("masking_rules", {(PEOPLE, "masked"): {"name": (mask, "varchar")}})
    put("tables", tables)
    put("schema_build_cache", {"tables": tables})
    put("class_tables", {})
    put("class_bodies", {})
    registry = MVRegistry()
    reads: dict = {}
    view_map = {"sales.customer": lower_to_catalog_physical(_CUSTOMER_SQL, state.view_context)}
    for view, log, definition, columns in (
        ("sales.hist", "bt_hist", _HIST_SQL, ("id", "customer_name")),
        ("sales.top", "bt_top", _TOP_SQL, ("id", "customer_name")),
        ("sales.regional", "bt_regional", _REGIONAL_SQL, ("id", "customer_name", "region")),
    ):
        mv, spec, table, read = _bitemporal(view, log, definition, columns)
        registry.register(mv)
        mv.status = MVStatus.FRESH
        reads[view] = (table, spec)
        view_map[view] = read
    put("view_sql_map", view_map)
    put("bitemporal_view_reads", reads)
    put("mv_registry", registry)
    monkeypatch.setattr(CompiledQueryCache, "get", lambda _self, _key: None)
    engine = _Engine()
    put("federation_engine", engine)
    decision = RouteDecision(route=Route.ENGINE, source_id=None, dialect="duckdb", reason="t")

    async def _route(exec_tree, *_args, **_kwargs):
        return exec_tree, decision, False, {"pg"}, (), {}

    monkeypatch.setattr(_pipeline, "_optimize_and_route", _route)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    with kept_launch():
        process_region.bind_launch(
            {"regions": [{"id": "us", "description": "us", "purposes": ["residency"]}]},
            requested="us",
        )
        yield _Model(state, engine)


when = pytest.mark.parametrize("as_of", [None, BETWEEN], ids=["current", "as of before"])


def _at(as_of: str | None) -> list[tuple]:
    return CURRENT if as_of is None else OLD


@when
async def test_a_role_nothing_narrows_reads_the_history_as_before(model, as_of) -> None:
    for view in ("hist", "top"):
        read = f"SELECT id, customer_name FROM sales.{view}"
        assert await model.sql("analyst", read, as_of) == _at(as_of)


@when
async def test_a_row_rule_on_the_input_filters_the_history(model, as_of) -> None:
    """id is in the history: the reader's rule on the input filters it."""
    read = "SELECT id, customer_name FROM sales.hist"
    assert await model.sql("ruled", read, as_of) == [r for r in _at(as_of) if r[0] == 7]


@when
async def test_a_row_rule_on_a_column_the_history_keeps_filters_it(model, as_of) -> None:
    read = "SELECT id, customer_name FROM sales.regional"
    assert await model.sql("region_ruled", read, as_of) == [r for r in _at(as_of) if r[0] == 7]


@when
async def test_a_row_rule_on_a_column_the_history_lacks_is_refused_by_name(model, as_of) -> None:
    """region is no column of sales.hist's history: its rows cannot be filtered by the rule."""
    with pytest.raises(PermissionError, match="region"):
        await model.sql("region_ruled", "SELECT id, customer_name FROM sales.hist", as_of)


@when
async def test_a_masked_input_masks_the_history_computed_from_it(model, as_of) -> None:
    read = "SELECT id, customer_name FROM sales.hist"
    assert await model.sql("masked", read, as_of) == [(7, "XXX"), (8, "XXX")]


@when
async def test_a_hidden_input_column_is_not_read_from_the_history(model, as_of) -> None:
    with pytest.raises(PermissionError, match="name"):
        await model.sql("hidden", "SELECT id, customer_name FROM sales.hist", as_of)


@when
async def test_a_mask_on_the_input_of_a_view_below_masks_the_history(model, as_of) -> None:
    read = "SELECT id, customer_name FROM sales.top"
    assert await model.sql("masked", read, as_of) == [(7, "XXX"), (8, "XXX")]


@when
async def test_a_row_rule_below_a_view_the_history_reads_is_refused_by_name(model, as_of) -> None:
    """The rule is on the table the plain view below reads: the history above holds rows of
    that view, never the input's own, so the read is refused naming the table."""
    with pytest.raises(PermissionError, match="people"):
        await model.sql("ruled", "SELECT id, customer_name FROM sales.top", as_of)


async def test_each_reference_read_at_its_own_time_is_filtered(model) -> None:
    """REQ-1163: two references at two times, each under the reader's rule."""
    read = (
        "SELECT a.id, a.customer_name FROM sales.hist(as_of => '2026-01-15T00:00:00') a"
        " UNION ALL SELECT id, customer_name FROM sales.hist"
    )
    assert await model.sql("ruled", read) == [(7, "Ada"), (7, "Ada v1")]
    assert await model.sql("analyst", read) == sorted([*OLD, *CURRENT])
