# Copyright (c) 2026 Kenneth Stott
# Canary: 3e0b8c57-61f4-4a7d-8a52-d90c4f1b7e26
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Tables of one name in one statement, some of them held hot: each reference is answered from its
own table (source, schema and name), under that table's own row rules and masks.

Rows from DuckDB, through the one pipeline and its own optimize stage. A hot table's held rows
say so (``(hot)`` after the name), so an answer tells which of the two it came from."""

# Requirements: REQ-039, REQ-230, REQ-232, REQ-233

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import sqlglot

from provisa.cache import hot_tables
from provisa.cache.hot_tables import HotTableCandidate, HotTableEntry, HotTableManager
from provisa.executor.result import QueryResult
from provisa.federation.connector import Capability
from provisa.mv.registry import MVRegistry
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler.bind_style import BoundStatement
from tests.helpers import RendersTrees
from tests.bound_statements import held_remote
from tests.hot_rows import ProcessMarks, hold

pytestmark = pytest.mark.unit

SALES, HR, CRM, REPORT = 1, 2, 3, 4
_ROLES = ("analyst", "ruled", "masked")
#: Each table's address, and the rows its source holds.
_TABLES = {
    SALES: ("pg", "public", [(1, "sales one"), (2, "sales two")]),
    HR: ("pg", "staff", [(1, "hr one"), (2, "hr two")]),
    CRM: ("crm", "public", [(1, "crm one"), (2, "crm two")]),
}
#: The name a statement reads each by.
_SQL = {SALES: "sales.customer", HR: "hr.customer", CRM: "crm.customer"}


def _rows(table_id: int, *, hot: bool = False) -> list[tuple]:
    mark = " (hot)" if hot else ""
    return [(i, name + mark) for i, name in _TABLES[table_id][2]]


def _table(table_id: int, source: str, schema: str, domain: str, **more: Any) -> dict:
    return {
        "id": table_id,
        "source_id": source,
        "domain_id": domain,
        "schema_name": schema,
        "table_name": "customer",
        "governance": "pre-approved",
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
        "columns": [
            {
                "column_name": c,
                "data_type": "integer" if c == "id" else "varchar",
                "visible_to": list(_ROLES),
                "path": None,
            }
            for c in ("id", "name")
        ],
        **more,
    }


class _Engine(RendersTrees):
    """DuckDB, holding every table's rows at its own address."""

    dialect = "duckdb"

    def __init__(self) -> None:
        import duckdb

        self.con = duckdb.connect()
        for catalog in ("pg", "crm"):
            self.con.execute(f"ATTACH ':memory:' AS {catalog}")
        for catalog, schema, rows in _TABLES.values():
            self.con.execute(f"CREATE SCHEMA IF NOT EXISTS {catalog}.{schema}")
            self.con.execute(f"CREATE TABLE {catalog}.{schema}.customer (id INT, name VARCHAR)")
            self.con.executemany(f"INSERT INTO {catalog}.{schema}.customer VALUES (?, ?)", rows)
        self.engine = SimpleNamespace(
            catalog_qualified=True, backend=self, name="duckdb", dialect="duckdb"
        )

    def connector_pushdown(self, _source):
        return Capability()


class _Model:
    def __init__(self, state: Any, engine: _Engine, manager: HotTableManager) -> None:
        self.state, self.engine, self.manager = state, engine, manager

    def hold(self, *table_ids: int) -> None:
        for table_id in table_ids:
            catalog, schema, _ = _TABLES[table_id]
            hold(
                self.manager,
                HotTableEntry(
                    table_id=table_id,
                    table_name="customer",
                    catalog=catalog,
                    schema=schema,
                    pk_column="id",
                    rows=[{"id": i, "name": name} for i, name in _rows(table_id, hot=True)],
                    column_names=["id", "name"],
                    column_types={"id": "integer", "name": "varchar"},
                ),
            )

    async def sql(self, role: str, statement: str) -> list[tuple]:
        from provisa.pgwire import _pipeline

        plan = await _pipeline._govern_and_route(statement, role)
        return sorted(self.engine.con.execute(plan.physical_sql).fetchall())


@pytest.fixture
def model(monkeypatch):
    import provisa.api.app as appmod
    from provisa.api import app_loaders
    from provisa.compiler.compiled_query_cache import CompiledQueryCache
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.core import domain_policy
    from tests.sql_text import lower_to_catalog_physical

    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    monkeypatch.setattr(hot_tables, "_scope_parts", lambda: ("acme", 7))
    state = appmod.state

    def put(name: str, value: Any) -> None:
        monkeypatch.setattr(state, name, value, raising=False)

    for name in ("roles", "schemas", "contexts", "rls_contexts", "table_path_maps", "proto_files"):
        put(name, {})
    put("graphql_remote_sources", {})
    put("source_types", {"pg": "postgresql", "crm": "postgresql", "__derived__": "duckdb"})
    put("source_dialects", {"pg": "postgres", "crm": "postgres"})
    put("source_catalogs", {"pg": "pg", "crm": "crm"})
    tables = [
        _table(SALES, "pg", "public", "sales"),
        _table(HR, "pg", "staff", "hr"),
        _table(CRM, "crm", "public", "crm"),
        _table(REPORT, "__derived__", "report", "report"),
    ]
    domains = ["sales", "hr", "crm", "report"]
    app_loaders._build_and_register_schemas(
        roles=[
            {
                "id": r,
                "description": "t",
                "capabilities": ["usage", "ignore_relationships"],
                "domain_access": domains,
            }
            for r in _ROLES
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
        domains=[{"id": d} for d in domains],
        domain_prefix=True,
        kafka_physical={},
        tracked_functions=[],
        tracked_webhooks=[],
        gql_object_cols={},
        rls_rules=[
            {
                "table_id": HR,
                "domain_id": None,
                "role_id": "ruled",
                "filter_expr": sqlglot.parse_one("id = 2"),
            }
        ],
        metrics=[],
        withdrawn_tables=[],
        withdrawn_relationships=[],
    )
    mask = MaskingRule(mask_type=MaskType.constant, value="XXX")
    put("masking_rules", {(SALES, "masked"): {"name": (mask, "varchar")}})
    put("tables", tables)
    put("schema_build_cache", {"tables": tables})
    put(
        "view_sql_map",
        {
            "report.customer": lower_to_catalog_physical(
                "SELECT id, name FROM hr.customer", state.view_context
            )
        },
    )
    put("mv_registry", MVRegistry())
    manager = HotTableManager(
        redis_url=None, auto_threshold=100, max_rows=1000, marks=ProcessMarks()
    )
    put("hot_manager", manager)
    # Each case plans its statement anew: nothing a case before it kept answers for it.
    monkeypatch.setattr(CompiledQueryCache, "get", lambda _self, _key: None)
    engine = _Engine()
    put("federation_engine", engine)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    return _Model(state, engine, manager)


_PAIRS = pytest.mark.parametrize(
    ("hot", "other"),
    [(SALES, HR), (HR, SALES), (SALES, CRM), (CRM, SALES)],
    ids=["another schema", "another schema, swapped", "another source", "another source, swapped"],
)


def _joined(a: int, b: int) -> str:
    return f"SELECT a.id, a.name AS a, b.name AS b FROM {_SQL[a]} a JOIN {_SQL[b]} b ON a.id = b.id"


def _both(a: list[tuple], b: list[tuple]) -> list[tuple]:
    return [(i, x, y) for (i, x), (_, y) in zip(a, b, strict=True)]


@_PAIRS
async def test_a_join_of_a_hot_table_and_another_of_its_name(model, hot, other) -> None:
    model.hold(hot)
    assert await model.sql("analyst", _joined(hot, other)) == _both(
        _rows(hot, hot=True), _rows(other)
    )


@_PAIRS
async def test_a_union_of_a_hot_table_and_another_of_its_name(model, hot, other) -> None:
    model.hold(hot)
    rows = await model.sql(
        "analyst",
        f"SELECT id, name FROM {_SQL[hot]} UNION ALL SELECT id, name FROM {_SQL[other]}",
    )
    assert rows == sorted([*_rows(hot, hot=True), *_rows(other)])


@_PAIRS
async def test_two_hot_tables_of_one_name_are_each_answered_from_their_own_rows(
    model, hot, other
) -> None:
    model.hold(hot, other)
    assert await model.sql("analyst", _joined(hot, other)) == _both(
        _rows(hot, hot=True), _rows(other, hot=True)
    )


async def test_a_hot_table_a_statement_does_not_read_answers_none_of_it(model) -> None:
    model.hold(SALES)
    assert await model.sql("analyst", "SELECT id, name FROM hr.customer") == _rows(HR)


async def test_each_tables_row_rule_holds_of_its_own_rows(model) -> None:
    """``ruled`` reads hr.customer's second row alone, and every row of sales.customer."""
    for held in (SALES, HR):
        model.manager._place().empty()
        model.hold(held)
        rows = await model.sql(
            "ruled",
            "SELECT id, name FROM sales.customer UNION ALL SELECT id, name FROM hr.customer",
        )
        hr = [r for r in _rows(HR, hot=held == HR) if r[0] == 2]
        assert rows == sorted([*_rows(SALES, hot=held == SALES), *hr])


async def test_each_tables_mask_holds_of_its_own_rows(model) -> None:
    """``masked`` reads sales.customer's names masked, and hr.customer's as they are."""
    for held in (SALES, HR):
        model.manager._place().empty()
        model.hold(held)
        assert await model.sql("masked", _joined(SALES, HR)) == _both(
            [(1, "XXX"), (2, "XXX")], _rows(HR, hot=held == HR)
        )


async def test_a_view_over_another_table_of_the_name_is_answered_from_that_table(model) -> None:
    """``report.customer`` is a view of hr.customer: beside the hot sales.customer it reads its
    own table's rows."""
    model.hold(SALES)
    rows = await model.sql(
        "analyst",
        "SELECT a.id, a.name AS a, b.name AS b"
        " FROM sales.customer a JOIN report.customer b ON a.id = b.id",
    )
    assert rows == _both(_rows(SALES, hot=True), _rows(HR))


async def test_a_statement_that_reads_a_small_candidate_makes_it_hot_for_the_next(
    model, monkeypatch
) -> None:
    """REQ-236: a plain read of a small many-to-one target loads that table whole; the same
    statement then reads it from memory. The other table of its name stays as it was."""
    from provisa.api.data import materialization

    promotions: list[Any] = []
    monkeypatch.setattr(
        materialization, "spawn_background", lambda coro, *, name: promotions.append(coro)
    )
    monkeypatch.setattr(
        model.engine.engine,
        "connectors",
        {"postgresql": SimpleNamespace(reads_in_place=True)},
        raising=False,
    )
    monkeypatch.setattr(
        model.engine, "engine_physical", lambda tree: tree.sql(dialect="duckdb"), raising=False
    )
    monkeypatch.setattr(
        model.engine, "bound", lambda sql, values: BoundStatement(sql, values, None), raising=False
    )

    async def execute_engine(statement, *_a, **_k):
        done = model.engine.con.execute(statement.text)
        return QueryResult(rows=done.fetchall(), column_names=[c[0] for c in done.description])

    monkeypatch.setattr(model.engine, "execute_engine", execute_engine, raising=False)
    types = {"id": "integer", "name": "varchar"}
    model.manager.register_candidate(HotTableCandidate(HR, "customer", "id", "pg", "staff", types))
    read = "SELECT id, name FROM hr.customer WHERE id = 2"

    assert await model.sql("analyst", read) == [(2, "hr two")]
    assert not model.manager.is_hot(HR)
    (promotion,) = promotions
    await promotion
    assert [tuple(r.values()) for r in model.manager.get_entry(HR).rows] == _rows(HR)

    # Changed at the source only: the next read is answered from the rows held.
    model.engine.con.execute("UPDATE pg.staff.customer SET name = 'changed'")
    assert await model.sql("analyst", read) == [(2, "hr two")]
    assert await model.sql("analyst", "SELECT id, name FROM sales.customer") == _rows(SALES)
    assert len(promotions) == 1


# --- the stages that answer a table from elsewhere -----------------------------------------------


def _remote_state(**more: Any) -> SimpleNamespace:
    """A PostgreSQL ``customer`` and a remote GraphQL ``customer``, in two schemas."""
    return SimpleNamespace(
        tables=[
            {
                "id": SALES,
                "source_id": "pg",
                "schema_name": "public",
                "table_name": "customer",
                "columns": [],
            },
            {
                "id": CRM,
                "source_id": "gql-crm",
                "schema_name": "remote",
                "table_name": "customer",
                "columns": [],
            },
        ],
        source_types={"pg": "postgresql", "gql-crm": "graphql_remote"},
        source_catalogs={"pg": "pg", "gql-crm": "acme_crm"},
        graphql_remote_sources=held_remote(
            {"gql-crm": {"tables": [{"sql_name": "customer", "required_args": [], "columns": []}]}}
        ),
        hot_manager=None,
        api_endpoints={},
        **more,
    )


@pytest.fixture
def fetched(monkeypatch) -> list[int]:
    """The ids of the registered tables fetched from the remote, each landed as ``landed``."""
    from provisa.api.data import materialization

    ids: list[int] = []

    async def fetch(tn, _reg, _tbl, _state, _hot, _most, rewrites, _inline, **kw):
        ids.append(kw["registration"]["id"])
        rewrites[tn] = "landed"

    monkeypatch.setattr(materialization, "_mat_gql_remote_table", fetch)
    return ids


async def _answered(state: Any, sql: str, ids: list[int]) -> dict:
    from provisa.api.data.materialization import _materialize_api_to_engine_cache

    tree = sqlglot.parse_one(sql, read="postgres")
    landed, inline, dropped = await _materialize_api_to_engine_cache(tree, state, table_ids=ids)
    assert (inline, dropped) == ({}, {})
    return landed


async def test_a_database_table_is_not_answered_by_a_remote_one_of_its_name(fetched):
    landed = await _answered(_remote_state(), "SELECT * FROM pg.public.customer", [SALES])
    assert (landed, fetched) == ({}, [])


async def test_only_the_remote_one_of_two_tables_of_a_name_is_fetched(fetched):
    sql = "SELECT * FROM pg.public.customer a JOIN acme_crm.remote.customer b ON a.id = b.id"
    landed = await _answered(_remote_state(), sql, [SALES, CRM])
    assert landed == {'"acme_crm"."remote"."customer"': "landed"}
    assert fetched == [CRM]


async def test_a_temporary_table_is_not_answered_by_a_model_table_of_its_name(fetched, monkeypatch):
    from provisa.compiler import temp_tables

    monkeypatch.setattr(temp_tables, "names", lambda: frozenset({"customer"}))
    landed = await _answered(_remote_state(), "SELECT * FROM customer", [CRM])
    assert (landed, fetched) == ({}, [])


def test_only_the_named_tables_references_read_its_cache():
    from provisa.api_source.engine_cache import CacheLocation, rewrite_all_from_cache

    tree = sqlglot.parse_one(
        "SELECT * FROM pg.public.customer a JOIN acme_crm.remote.customer b ON a.id = b.id",
        read="postgres",
    )
    where = (CacheLocation("cat", "cache", "relational"), "r_1")
    sql = rewrite_all_from_cache(tree, {'"acme_crm"."remote"."customer"': where})
    read = {t.sql() for t in getattr(sql, "find_all", tree.find_all)(sqlglot.exp.Table)}
    assert "pg.public.customer AS a" in read
    assert len(read) == 2 and any("r_1" in r for r in read)
