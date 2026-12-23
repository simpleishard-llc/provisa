# Copyright (c) 2026 Kenneth Stott
# Canary: 7e1d5b92-0c46-4a3f-9d78-b25f61c3ea80
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-372, REQ-844 (amended 2026-12-15): a Snowflake source table, and a view stored on Snowflake,
read as_recorded in Snowflake's own time-travel form.

The view's rows come from DuckDB through the one pipeline, under each reader's rules on the view's
input: a stand-in engine answers a reference carrying Snowflake's ``AT`` clause from the rows the
view's table held then, and one without it from its rows now."""

# Requirements: REQ-372, REQ-844

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
import sqlglot
from sqlglot import exp

from provisa.executor.result import QueryResult
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry
from provisa.transpiler.router import Route, RouteDecision
from tests.helpers import build_through_a_stand_in_pipeline
from tests.region_launch import EU_US
from tests.unit.test_bitemporal_refresh_e2e import DuckEngine
from tests.unit.test_history_view_rights import _CUSTOMER_SQL, model  # noqa: F401
from tests.unit.test_time_travel import _read, _snapshot_ctx

pytestmark = pytest.mark.unit

_AT = "AT (TIMESTAMP => CAST('2024-01-15 12:00:00.000000+00:00' AS TIMESTAMPTZ))"
_THEN = "2024-01-15T12:00:00"


def _ms(*when: int) -> int:
    return int(datetime(*when, tzinfo=timezone.utc).timestamp() * 1000)  # type: ignore[misc]


#: What information_schema.tables answers: 30 days of retention, created 2023, asked 20 Jan 2024.
_KEPT = [(30, _ms(2023, 1, 1), _ms(2024, 1, 20))]


# -- the compiled statement ------------------------------------------------------------------


def test_a_snowflake_table_is_read_in_snowflakes_own_form():
    sql = _read("snowflake", '{ events(as_recorded: "2024-01-15T12:00:00") { id ts } }')
    assert _AT in sql
    assert "AS OF" not in sql


def test_a_snowflake_table_read_at_no_time_is_read_now():
    assert "AT (" not in _read("snowflake", "{ events { id } }")


def test_a_snowflake_table_maps_no_valid_time():
    with pytest.raises(ValueError, match="as_of"):
        _read("snowflake", '{ events(as_of: "2024-01-15T12:00:00") { id } }')


# -- a source table's route ------------------------------------------------------------------


class _Pools:
    def __init__(self, rows: list[tuple]) -> None:
        self.rows, self.asked = rows, []

    def bound(self, _source_id: str, tree: exp.Expr, _values: Any) -> str:
        return tree.sql(dialect="snowflake")

    async def execute(self, _source_id: str, statement: str) -> QueryResult:
        self.asked.append(statement)
        return QueryResult(rows=self.rows, column_names=["r", "c", "n"])


def _travelled(relation: str = "events") -> tuple[exp.Expr, Any, list]:
    from provisa.mv.bitemporal import request_as_of
    from provisa.mv.time_travel import read_snapshots
    from provisa.mv.warehouse_travel import source_reads

    _, ctx = _snapshot_ctx("snowflake")
    meta = ctx.tables["events"]
    tree = exp.select("*").from_(
        exp.table_(meta.table_name, db=meta.schema_name, catalog=meta.catalog_name, quoted=True)
    )
    read_snapshots(tree, ctx, request_as_of(None, _THEN))
    before = [(m, t.copy()) for m, t in source_reads(tree, ctx)]
    assert len(before) == 1, relation
    return tree, ctx, before


async def _settle(decision: RouteDecision, rows: list[tuple], tree: exp.Expr | None = None):
    from provisa.mv.warehouse_travel import settle_sources

    routed, ctx, before = _travelled()
    pools = _Pools(rows)
    state = SimpleNamespace(source_pools=pools)
    return await settle_sources(before, tree or routed, decision, state, ctx), pools


_DIRECT = RouteDecision(route=Route.DIRECT, source_id="lake-src", dialect="snowflake", reason="t")
_ENGINE = RouteDecision(
    route=Route.ENGINE, source_id=None, dialect=None, reason="reads two sources"
)


async def test_a_direct_read_within_the_retention_is_sent():
    sent, pools = await _settle(_DIRECT, _KEPT)
    assert sent
    [asked] = pools.asked
    assert '"INFORMATION_SCHEMA"."TABLES"' in asked and "'events'" in asked


async def test_a_read_the_engine_runs_is_refused_by_name():
    with pytest.raises(ValueError, match=r"db\.events.*reads two sources"):
        await _settle(_ENGINE, _KEPT)


async def test_a_reference_answered_from_rows_held_is_refused_by_name():
    with pytest.raises(ValueError, match=r"db\.events.*rows held"):
        await _settle(_DIRECT, _KEPT, sqlglot.parse_one("SELECT 1"))


async def test_a_time_before_the_retention_is_refused_naming_the_table_and_its_retention():
    with pytest.raises(ValueError, match=r"db\.events keeps its history for 1 day, back to 2024"):
        await _settle(_DIRECT, [(1, _ms(2023, 1, 1), _ms(2024, 1, 20))])


async def test_a_time_before_the_table_was_created_is_refused_by_name():
    with pytest.raises(ValueError, match=r"db\.events.*created"):
        await _settle(_DIRECT, [(30, _ms(2024, 1, 16), _ms(2024, 1, 20))])


def test_an_over_threshold_landing_of_a_travelled_read_is_refused_by_name():
    from provisa.mv.warehouse_travel import refuse_engine_read

    tree, ctx, _ = _travelled()
    with pytest.raises(ValueError, match=r"db\.events"):
        refuse_engine_read(tree, ctx, "t")


def test_no_view_of_now_answers_a_statement_read_at_a_time():
    from provisa.mv.warehouse_travel import reads_at_a_time

    tree, _, _ = _travelled()
    assert reads_at_a_time(tree)
    assert not reads_at_a_time(sqlglot.parse_one("SELECT * FROM a.b.events"))


def test_rows_held_hot_answer_no_table_read_at_a_time(monkeypatch):
    from provisa.api.data import materialization

    tree, _, _ = _travelled()
    reads = [
        SimpleNamespace(row={"id": 10}, key="events"),
        SimpleNamespace(row={"id": 11}, key="other"),
    ]
    monkeypatch.setattr(materialization, "statement_reads", lambda *_a: reads)
    keys = materialization_keys(tree)
    reads[0].key = keys[0]
    assert materialization._read_now(None, tree, (10, 11)) == (11,)
    assert materialization._read_now(None, sqlglot.parse_one("SELECT 1"), (10, 11)) == (10, 11)


def materialization_keys(tree: exp.Expr) -> list:
    from provisa.compiler.cte_utils import read_tables

    return list(read_tables(tree))


# -- a stored view, under its readers' rules -------------------------------------------------

_NOW_ROWS = [(7, "Ada"), (8, "Bo")]
_THEN_ROWS = [(7, "Ada v1"), (8, "Bo v1")]


@pytest.fixture
def stored(model, monkeypatch, control_plane):  # noqa: F811
    """``sales.customer`` materialized on a Snowflake engine: refreshed since 15 Jan 2024."""
    state, engine = model.state, model.engine
    monkeypatch.setattr(state, "tenant_db", control_plane.org(), raising=False)
    con = engine.con
    for table, suffix in (("customer_rows", ""), ("customer_rows_then", " v1")):
        con.execute(f"CREATE TABLE pg.mv.{table} (id INT, customer_name VARCHAR)")
        con.execute(f"INSERT INTO pg.mv.{table} VALUES (7, 'Ada{suffix}'), (8, 'Bo{suffix}')")
    mv = MVDefinition(
        id="view-sales.customer",
        source_tables=[],
        target_catalog="pg",
        target_schema="mv",
        target_table="customer_rows",
        sql=_CUSTOMER_SQL,
        semantic_sql=_CUSTOMER_SQL,
        view_schema="sales",
        view_table="customer",
    )
    state.mv_registry.register(mv)
    mv.status = MVStatus.FRESH
    mv.settled = mv.definition
    engine.engine.native_store = "snowflake"
    engine.history = _KEPT
    engine.ran_sql = []

    def bound(tree, _values=()):
        return SimpleNamespace(text=tree.sql(dialect="snowflake"))

    async def execute_engine(statement, **_kwargs):
        assert "INFORMATION_SCHEMA" in statement.text and "'customer_rows'" in statement.text
        return QueryResult(rows=engine.history, column_names=["r", "c", "n"])

    async def read(plan, _state=None):
        engine.ran_sql.append(plan.physical_tree.sql(dialect="snowflake"))
        tree = plan.physical_tree.copy()
        for node in tree.find_all(exp.Table):
            if node.args.get("when"):
                node.set("when", None)
                node.set("this", exp.to_identifier(f"{node.name}_then", quoted=True))
        cur = con.execute(tree.sql(dialect="duckdb"))
        return QueryResult(rows=cur.fetchall(), column_names=[d[0] for d in cur.description])

    monkeypatch.setattr(engine, "bound", bound, raising=False)
    monkeypatch.setattr(engine, "execute_engine", execute_engine, raising=False)
    monkeypatch.setattr(engine, "read", read)
    return model


_READ_NOW = "SELECT id, customer_name FROM sales.customer"
_READ_THEN = f"SELECT id, customer_name FROM sales.customer(as_recorded => '{_THEN}')"


def _default() -> str:
    from provisa.mv.bitemporal import request_as_of

    key = request_as_of(None, _THEN)
    assert key is not None
    return key


async def _then(stored, role: str, how: str) -> list[tuple]:
    if how == "reference":
        return await stored.sql(role, _READ_THEN)
    return await stored.sql(role, _READ_NOW, _default())


each_way = pytest.mark.parametrize("how", ["reference", "request"])


@each_way
async def test_a_view_is_read_from_its_stored_rows_at_the_time(stored, how):
    assert await _then(stored, "analyst", how) == _THEN_ROWS
    [sql] = stored.engine.ran_sql
    assert f'"mv"."customer_rows" {_AT}' in sql


async def test_a_view_read_at_no_time_reads_its_rows_now(stored):
    assert await stored.sql("analyst", _READ_NOW) == _NOW_ROWS
    assert "AT (" not in stored.engine.ran_sql[0]


@pytest.mark.parametrize(
    ("role", "rows"),
    [
        ("analyst", sorted(_NOW_ROWS + _THEN_ROWS)),
        ("ruled", [(7, "Ada"), (7, "Ada v1")]),
        ("masked", [(7, "XXX"), (7, "XXX"), (8, "XXX"), (8, "XXX")]),
    ],
)
async def test_one_statement_reads_a_view_then_and_now(stored, role, rows):
    sql = (
        "SELECT n.id, n.customer_name FROM sales.customer AS n UNION ALL "
        f"SELECT t.id, t.customer_name FROM sales.customer(as_recorded => '{_THEN}') AS t"
    )
    assert await stored.sql(role, sql) == rows


async def test_an_untimed_read_beside_a_timed_one_of_the_same_name_is_of_now(stored):
    sql = f"{_READ_THEN} UNION ALL {_READ_NOW}"
    assert await stored.sql("analyst", sql) == sorted(_NOW_ROWS + _THEN_ROWS)


async def test_a_view_over_a_view_naming_it_as_a_timed_read_is_named_reads_now(stored):
    """The alias in a view's own body is not the statement's."""
    from tests.sql_text import lower_to_catalog_physical

    state = stored.state
    state.mv_registry.unregister("view-sales.top")
    state.bitemporal_view_reads.pop("sales.top")
    state.view_sql_map["sales.top"] = lower_to_catalog_physical(
        "SELECT c.id, c.customer_name FROM sales.customer AS c", state.view_context
    )
    sql = (
        "SELECT c.id, c.customer_name FROM "
        f"sales.customer(as_recorded => '{_THEN}') AS c "
        "UNION ALL SELECT t.id, t.customer_name FROM sales.top AS t"
    )
    assert await stored.sql("analyst", sql) == sorted(_NOW_ROWS + _THEN_ROWS)


async def test_each_read_of_a_view_is_at_its_own_time(stored):
    """One statement read at a time, at another, then at none: none answers for another."""
    later = _READ_THEN.replace(_THEN, "2024-01-16T00:00:00")
    for sql in (_READ_THEN, later, _READ_NOW, _READ_THEN):
        await stored.sql("analyst", sql)
    first, second, now, again = stored.engine.ran_sql
    assert "2024-01-15 12:00:00" in first and first == again
    assert "2024-01-16 00:00:00" in second and "AT (" not in now


@each_way
async def test_a_view_whose_build_is_stale_is_still_read_at_the_time(stored, how):
    [mv] = [m for m in stored.state.mv_registry.all() if m.view == "sales.customer"]
    mv.status = MVStatus.STALE
    assert await _then(stored, "analyst", how) == _THEN_ROWS


@each_way
async def test_a_row_rule_on_the_input_filters_the_rows_then(stored, how):
    assert await _then(stored, "ruled", how) == [(7, "Ada v1")]


@each_way
async def test_a_row_rule_the_stored_rows_cannot_hold_is_refused_by_name(stored, how):
    with pytest.raises(PermissionError, match="region"):
        await _then(stored, "region_ruled", how)


@each_way
async def test_a_masked_input_is_masked_in_the_rows_then(stored, how):
    assert await _then(stored, "masked", how) == [(7, "XXX"), (8, "XXX")]


@each_way
async def test_a_hidden_input_is_not_read_from_the_rows_then(stored, how):
    with pytest.raises(PermissionError, match="name"):
        await _then(stored, "hidden", how)


@each_way
async def test_a_time_before_the_views_retention_is_refused_naming_both(stored, how):
    stored.engine.history = [(1, _ms(2023, 1, 1), _ms(2024, 1, 20))]
    with pytest.raises(ValueError, match="customer keeps its history for 1 day"):
        await _then(stored, "analyst", how)
    assert stored.engine.ran_sql == []


@each_way
async def test_a_view_on_an_engine_that_keeps_no_versions_is_refused(stored, how):
    stored.engine.engine.native_store = "duckdb"
    if how == "reference":
        with pytest.raises(ValueError, match="keeps no versions"):
            await _then(stored, "analyst", how)
    else:  # a request's time reaches only what keeps versions, as before
        assert await _then(stored, "analyst", how) == _NOW_ROWS


async def _compiled(stored, role: str) -> Any:
    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.pgwire import _pipeline
    from tests.sql_text import entry_statement

    return await _pipeline._govern_and_route_compiled(
        entry_statement(_READ_THEN),
        role,
        state=stored.state,
        cache_hint=NO_CACHE_HINT,
        sdl_joins=False,
    )


async def test_the_compiled_entry_reads_the_view_at_the_time(stored):
    plan = await _compiled(stored, "ruled")
    assert (await stored.engine.read(plan)).rows == [(7, "Ada v1")]


@pytest.mark.parametrize("known", ["in this process", "by the region's record", "by nothing"])
@pytest.mark.parametrize("how", ["reference", "request", "compiled"])
async def test_rows_of_another_definition_are_read_at_no_time(stored, region_launch, how, known):
    """The reader's masks are applied through the view as it is defined now: rows its rebuild has
    not replaced yet are refused, never shown under them."""
    from provisa.mv.coordination import record_build
    from provisa.mv.view_rebuild import ViewBeingRebuilt

    region_launch(EU_US, requested="eu")
    db = stored.state.tenant_db
    [mv] = [m for m in stored.state.mv_registry.all() if m.view == "sales.customer"]
    mv.settled = None
    if known == "in this process":
        mv.built = mv.definition._replace(sql="SELECT id, ssn AS customer_name FROM people")
    elif known == "by the region's record":
        await record_build(db, mv.id, definition_version="another")
    with pytest.raises(ViewBeingRebuilt, match="customer"):
        if how == "compiled":
            await _compiled(stored, "masked")
        else:
            await _then(stored, "masked", how)
    assert stored.engine.ran_sql == []


@each_way
async def test_rows_another_worker_built_otherwise_are_read_at_no_time(stored, region_launch, how):
    """The record says what the rows are of, whatever this process built last."""
    from provisa.mv.coordination import record_build
    from provisa.mv.view_rebuild import ViewBeingRebuilt

    region_launch(EU_US, requested="eu")
    [mv] = [m for m in stored.state.mv_registry.all() if m.view == "sales.customer"]
    assert mv.holds_its_own
    await record_build(stored.state.tenant_db, mv.id, definition_version="another")
    with pytest.raises(ViewBeingRebuilt, match="customer"):
        await _then(stored, "masked", how)


@each_way
async def test_a_time_before_the_view_was_redefined_is_refused_saying_so(stored, how):
    stored.engine.history = [(30, _ms(2024, 1, 16), _ms(2024, 1, 20))]
    with pytest.raises(ValueError, match="customer.*redefined"):
        await _then(stored, "analyst", how)


@each_way
async def test_a_view_saved_or_restarted_unchanged_is_still_read_at_the_time(
    stored, region_launch, how
):
    from provisa.mv.coordination import record_build

    region_launch(EU_US, requested="eu")
    db = stored.state.tenant_db
    [mv] = [m for m in stored.state.mv_registry.all() if m.view == "sales.customer"]
    mv.settled = None
    await record_build(db, mv.id, definition_version=mv.definition.version)
    assert await _then(stored, "analyst", how) == _THEN_ROWS


# -- a source table, through both entries ----------------------------------------------------

_PEOPLE_THEN = f"SELECT id, name FROM sales.people(as_recorded => '{_THEN}')"


@pytest.fixture
def sourced(model, monkeypatch):  # noqa: F811
    """``sales.people`` a table of a Snowflake source, its statements routed as ``decide`` says."""
    from provisa.pgwire import _pipeline

    state = model.state
    monkeypatch.setattr(state, "source_types", {**state.source_types, "pg": "snowflake"})
    for ctx in (*(state.contexts[r] for r in state.roles), state.view_context):
        for name, meta in list(ctx.tables.items()):
            if meta.source_id == "pg":
                ctx.tables[name] = replace(meta, source_type="snowflake")
    pools = _Pools(_KEPT)
    pools.vector_capability = lambda _sid: None
    monkeypatch.setattr(state, "source_pools", pools, raising=False)
    routed: list[RouteDecision] = [
        RouteDecision(route=Route.DIRECT, source_id="pg", dialect="snowflake", reason="t")
    ]

    async def _route(exec_tree, *_args, **_kwargs):
        return exec_tree, routed[0], False, {"pg"}, (), {}

    monkeypatch.setattr(_pipeline, "_optimize_and_route", _route)
    return SimpleNamespace(state=state, routed=routed, pools=pools)


async def _plan(sourced, entry: str, sql: str, role: str = "analyst", as_of: str | None = None):
    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.pgwire import _pipeline
    from tests.sql_text import entry_statement

    if entry == "raw":
        return await _pipeline._govern_and_route(sql, role, as_of=as_of)
    return await _pipeline._govern_and_route_compiled(
        entry_statement(sql),
        role,
        state=sourced.state,
        cache_hint=NO_CACHE_HINT,
        sdl_joins=False,
        as_of=as_of,
    )


each_entry = pytest.mark.parametrize("entry", ["raw", "compiled"])


@each_entry
async def test_the_source_is_sent_the_read_in_its_own_form(sourced, entry):
    plan = await _plan(sourced, entry, _PEOPLE_THEN)
    assert plan.route == Route.DIRECT
    assert f'"public"."people" {_AT}' in plan.sql
    now = await _plan(sourced, entry, "SELECT id, name FROM sales.people")
    assert "AT (" not in now.sql


@each_entry
async def test_a_source_is_read_then_beside_now(sourced, entry):
    now = "SELECT id, name FROM sales.people"
    plan = await _plan(sourced, entry, f"{_PEOPLE_THEN} UNION ALL {now}")
    assert plan.sql.count('"public"."people"') == 2 and plan.sql.count("AT (TIMESTAMP") == 1


@each_entry
async def test_a_time_with_an_offset_reaches_the_source_in_utc(sourced, entry):
    sql = _PEOPLE_THEN.replace(_THEN, "2024-01-15T14:00:00+02:00")
    assert _AT in (await _plan(sourced, entry, sql)).sql


@each_entry
async def test_a_requests_time_reaches_the_source(sourced, entry):
    plan = await _plan(sourced, entry, "SELECT id, name FROM sales.people", as_of=_default())
    assert f'"public"."people" {_AT}' in plan.sql


@each_entry
async def test_each_read_of_a_source_is_at_its_own_time(sourced, entry):
    now = "SELECT id, name FROM sales.people"
    later = _PEOPLE_THEN.replace(_THEN, "2024-01-16T00:00:00")
    first, second, none, again = [
        (await _plan(sourced, entry, sql)).sql for sql in (_PEOPLE_THEN, later, now, _PEOPLE_THEN)
    ]
    assert "2024-01-15 12:00:00" in first and first == again
    assert "2024-01-16 00:00:00" in second and "AT (" not in none


@each_entry
async def test_a_clients_own_clause_never_reaches_the_source(sourced, entry):
    """The time a source is read at is as_recorded's alone, checked against its history."""
    plan = await _plan(sourced, entry, "SELECT id, name FROM sales.people AT (OFFSET => -60)")
    assert "OFFSET =>" not in plan.sql


@each_entry
async def test_a_reader_rule_still_filters_the_source_read_then(sourced, entry):
    plan = await _plan(sourced, entry, _PEOPLE_THEN, role="ruled")
    assert _AT in plan.sql and "= 7" in plan.sql


@each_entry
async def test_a_source_read_then_that_the_engine_runs_is_refused(sourced, entry):
    sourced.routed[0] = _ENGINE
    with pytest.raises(ValueError, match=r"people.*reads two sources"):
        await _plan(sourced, entry, _PEOPLE_THEN)


@each_entry
async def test_a_source_read_before_its_retention_is_refused(sourced, entry):
    sourced.pools.rows = [(1, _ms(2023, 1, 1), _ms(2024, 1, 20))]
    with pytest.raises(ValueError, match="people keeps its history for 1 day"):
        await _plan(sourced, entry, _PEOPLE_THEN)


# -- the refresh -----------------------------------------------------------------------------


_START = datetime(2024, 1, 15, tzinfo=timezone.utc)
_COLUMNS = [("id", "integer"), ("region", "text"), ("amount", "integer")]


class _Warehouse(DuckEngine):
    """A stand-in Snowflake over DuckDB: each statement that changes a table takes a minute and
    leaves one version of it, and one that makes it anew begins its history."""

    engine = SimpleNamespace(catalog_qualified=True, native_store="snowflake", dialect="duckdb")

    def __init__(self, con: Any) -> None:
        super().__init__(con)
        self.now, self.fails = _START, False
        self.written: list[str] = []
        self.created: dict[str, datetime] = {}
        self.versions: dict[str, list[tuple[datetime, list[tuple]]]] = {}

    def _keep(self, table: str, *, made: bool = False) -> None:
        self.now += timedelta(minutes=1)
        name = table.replace('"', "").split(".")[-1]
        if made:
            self.created[name], self.versions[name] = self.now, []
        rows = self.con.execute(f"SELECT * FROM {table}").fetchall()
        self.versions[name].append((self.now, rows))

    async def execute_engine(self, statement, *args, **kwargs):
        sql = self.ran(statement)
        changes = sql.startswith(("INSERT", "DELETE", "DROP", "CREATE TABLE", "CREATE OR"))
        if changes:
            self.written.append(sql)
        if sql.startswith("INSERT") and self.fails:
            raise RuntimeError("the warehouse is suspended")
        if sql.startswith("INSERT OVERWRITE"):
            # DuckDB has no such statement: its two halves stand in for the one.
            target, select = sql.split(" ", 3)[3].split(" ", 1)
            self.con.execute(f"DELETE FROM {target}")
            self.con.execute(f"INSERT INTO {target} {select}")
            self._keep(target)
            return QueryResult(rows=[], column_names=[])
        if sql.startswith("CREATE OR REPLACE TABLE"):
            target, other = sql.removeprefix("CREATE OR REPLACE TABLE ").split(" CLONE ")
            self.con.execute(f"CREATE OR REPLACE TABLE {target} AS SELECT * FROM {other}")
            self._keep(target, made=True)
            return QueryResult(rows=[], column_names=[])
        result = await super().execute_engine(statement, *args, **kwargs)
        if "_mv_probe" in sql:  # the engine gives a read of no rows its columns' types
            types = [r[1] for r in self.con.execute("DESCRIBE " + sql).fetchall()]
            return replace(result, column_types=types)
        if sql.startswith("INSERT"):
            self._keep(sql.split(" ")[2])
        return result

    async def reconcile_mv_table(self, *, schema, table, columns, pk_columns=None) -> str:
        del pk_columns
        held = "SELECT 1 FROM information_schema.tables WHERE table_schema = ? AND table_name = ?"
        if self.con.execute(held, [schema, table]).fetchall():
            return "kept"
        self.con.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
        typed = ", ".join(f'"{name}" {kind}' for name, kind in columns)
        self.con.execute(f'CREATE TABLE "{schema}"."{table}" ({typed})')
        self._keep(f'"{schema}"."{table}"', made=True)
        return "created"

    async def persist_mv_table(self, *, schema, table, columns, rows, persist, pk_columns=None):
        del pk_columns
        assert persist == "replace"
        if self.fails:
            raise RuntimeError("the warehouse is suspended")
        target = f'"{schema}"."{table}"'
        self.con.execute(f"DELETE FROM {target}")
        for row in rows:
            marks = ", ".join("?" for _ in columns)
            values = [row[name] for name, _ in columns]
            self.con.execute(f"INSERT INTO {target} VALUES ({marks})", values)
        self._keep(target)
        return f"{schema}.{table}"

    def held(self, table: str) -> list[list[tuple]]:
        """What the table answers at each time it answers at all, in order."""
        return [rows for _, rows in self.versions[table]]


@pytest.fixture
def refreshed(monkeypatch):
    """A view's refresh on a stand-in Snowflake, and the statements it writes."""
    import duckdb

    from provisa.mv import refresh as refresh_module
    from provisa.mv.refresh import refresh_mv
    from tests.helpers import hold_registered_tables

    build_through_a_stand_in_pipeline(monkeypatch)
    hold_registered_tables(monkeypatch, "base")
    monkeypatch.setattr(refresh_module, "started_definition", lambda mv: mv.definition)
    con = duckdb.connect()
    con.execute("CREATE TABLE base AS SELECT 1 AS id, 'west' AS region, 10 AS amount")
    engine, registry = _Warehouse(con), MVRegistry()
    mv = MVDefinition(
        id="orders",
        source_tables=[],
        target_catalog="memory",
        target_schema="mvs",
        target_table="orders",
        sql="SELECT id, region, amount FROM base",
        semantic_sql="SELECT id, region, amount FROM base",
    )
    registry.register(mv)

    async def refresh(ledger: Any = None, *, fails: bool = False) -> list[str]:
        engine.written.clear()
        engine.fails = fails
        await refresh_mv(engine, mv, registry, ledger=ledger)
        assert mv.status == (MVStatus.STALE if fails else MVStatus.FRESH), mv.last_error
        engine.fails = False
        return list(engine.written)

    return SimpleNamespace(refresh=refresh, mv=mv, engine=engine, registry=registry)


_ROWS = [(1, "west", 10)]
_OTHER = "SELECT id, region, amount + 1 AS amount FROM base"
_OTHER_ROWS = [(1, "west", 11)]


def _redefine(refreshed, sql: str) -> None:
    """The view saved with another definition: registered anew, what its rows are of unknown."""
    refreshed.mv.sql = refreshed.mv.semantic_sql = sql
    refreshed.mv.settled = None


async def test_a_refresh_on_snowflake_replaces_the_content_in_one_statement(refreshed):
    await refreshed.refresh()
    [statement] = await refreshed.refresh()
    assert statement.startswith("INSERT OVERWRITE ")


async def test_no_time_answers_a_view_before_its_first_rows(refreshed):
    """The table is made with its rows: no version of it is without them."""
    await refreshed.refresh()
    assert refreshed.engine.held("orders") == [_ROWS]
    tables = refreshed.engine.con.execute("SELECT table_name FROM information_schema.tables")
    assert sorted(t for (t,) in tables.fetchall()) == ["base", "orders"]


async def test_a_refresh_after_an_unchanged_save_or_restart_keeps_the_history(
    refreshed, control_plane, region_launch
):
    from provisa.mv.coordination import record_build

    region_launch(EU_US, requested="eu")
    db, mv = control_plane.org(), refreshed.mv
    await refreshed.refresh()
    await record_build(db, mv.id, definition_version=mv.built.version)
    mv.built = mv.settled = None  # as registered anew
    [statement] = await refreshed.refresh(ledger=db)
    assert statement.startswith("INSERT OVERWRITE ")


async def test_a_redefined_views_history_begins_with_its_own_first_rows(refreshed):
    """Rows of another definition are not read under the rules of this one."""
    await refreshed.refresh()
    _redefine(refreshed, _OTHER)
    await refreshed.refresh()
    assert refreshed.engine.held("orders") == [_OTHER_ROWS]
    [statement] = await refreshed.refresh()
    assert statement.startswith("INSERT OVERWRITE ")


async def test_a_redefinitions_failed_first_build_leaves_no_version(refreshed):
    await refreshed.refresh()
    _redefine(refreshed, _OTHER)
    await refreshed.refresh(fails=True)
    assert refreshed.engine.held("orders") == [_ROWS]
    await refreshed.refresh()
    assert refreshed.engine.held("orders") == [_OTHER_ROWS]


async def test_a_failed_refresh_of_an_unchanged_view_keeps_its_history(
    refreshed, control_plane, region_launch
):
    region_launch(EU_US, requested="eu")
    db = control_plane.org()
    await refreshed.refresh(ledger=db)
    await refreshed.refresh(ledger=db, fails=True)
    await refreshed.refresh(ledger=db)
    assert refreshed.engine.held("orders") == [_ROWS, _ROWS]


async def test_another_workers_build_of_another_definition_is_no_part_of_the_history(
    refreshed, control_plane, region_launch
):
    """This process built the view and never loaded its redefinition, which another worker built
    before the view was set back: the region's record says whose the rows are."""
    from provisa.mv.coordination import record_build

    region_launch(EU_US, requested="eu")
    db = control_plane.org()
    await refreshed.refresh(ledger=db)
    assert refreshed.mv.holds_its_own
    refreshed.engine.con.execute("UPDATE mvs.orders SET region = '123-45-6789'")
    refreshed.engine._keep("mvs.orders", made=True)
    await record_build(db, refreshed.mv.id, definition_version="another")
    await refreshed.refresh(ledger=db)
    assert refreshed.engine.held("orders") == [_ROWS]


async def test_a_view_set_back_before_a_build_starts_a_new_history(
    refreshed, control_plane, region_launch, monkeypatch
):
    from provisa.mv import coordination, warehouse_travel
    from provisa.mv.coordination import stored_version

    region_launch(EU_US, requested="eu")
    db, mv = control_plane.org(), refreshed.mv
    await refreshed.refresh(ledger=db)
    earlier = mv.sql

    async def current(_model) -> bool:
        return loaded[0]

    monkeypatch.setattr(coordination, "model_current", current)
    monkeypatch.setattr(warehouse_travel, "versioned_views", lambda _state: {"orders": mv})
    state = SimpleNamespace(tenant_db=db, model_db=None)
    _redefine(refreshed, _OTHER)
    loaded = [False]  # a worker behind the model stored ends no history
    await warehouse_travel.end_redefined_histories(state)
    assert coordination.finished_build_of_another(
        await stored_version(db, mv.id), mv.definition.version
    )
    loaded = [True]
    await warehouse_travel.end_redefined_histories(state)
    _redefine(refreshed, earlier)
    await warehouse_travel.end_redefined_histories(state)
    await refreshed.refresh(ledger=db)
    assert refreshed.engine.held("orders") == [_ROWS]  # one version: the build since


async def test_a_claim_keeps_what_the_record_says_of_an_unfinished_build(
    refreshed, control_plane, region_launch
):
    """An unfinished build had begun the history of its definition: a claim of the same one that
    then fails early does not say the rows are another's."""
    from provisa.mv.coordination import (
        claim_refresh,
        ensure_build_row,
        release_refresh,
        stored_version,
        unfinished_build,
    )

    region_launch(EU_US, requested="eu")
    db = control_plane.org()
    await ensure_build_row(db, refreshed.mv)
    assert await claim_refresh(db, "orders", "w", None, definition_version="a")
    await release_refresh(db, "orders", "w", "failed", written="a")
    assert await claim_refresh(db, "orders", "w", None, definition_version="a")
    assert await stored_version(db, "orders") == unfinished_build("a")
    await release_refresh(db, "orders", "w", "failed early")
    assert await claim_refresh(db, "orders", "w", None, definition_version="b")
    assert await stored_version(db, "orders") == "building:b"


@pytest.mark.parametrize(("sql", "anew"), [(None, False), ("SELECT ssn AS id FROM p", True)])
async def test_the_event_loop_is_told_which_definition_the_rows_are_of(
    control_plane, region_launch, monkeypatch, sql, anew
):
    """A save or a restart registers the view anew, and nothing in memory says what its rows are
    of: the region's record does, and one naming this definition keeps the history."""
    from provisa.events.app_wiring import RegistryMarking
    from provisa.mv import refresh as refresh_mod
    from provisa.mv.coordination import record_build

    region_launch(EU_US, requested="eu")
    monkeypatch.setattr(refresh_mod, "started_definition", lambda mv: mv.definition)
    db, registry = control_plane.org(), MVRegistry()
    mv = MVDefinition(
        id="view-views.t",
        source_tables=[],
        target_catalog="c",
        target_schema="s",
        view_schema="views",
        view_table="t",
        sql="SELECT id FROM p",
        semantic_sql="SELECT id FROM p",
    )
    registry.register(mv)
    await record_build(db, mv.id, definition_version=mv.definition.version)
    if sql is not None:
        mv.sql = mv.semantic_sql = sql
    engine = SimpleNamespace(engine=SimpleNamespace(native_store="snowflake"))
    marking = RegistryMarking(registry, db, db, engine=engine)
    assert await marking.started(mv)() is anew
    if anew:
        # Set back before a build of it is recorded: the rows may be of either.
        mv.sql = mv.semantic_sql = "SELECT id FROM p"
        assert await marking.started(mv)()


async def test_a_table_the_wiring_makes_empty_is_of_no_definition(control_plane, region_launch):
    """Its record named the build whose rows are gone: until the next one it is read at no time."""
    import logging

    from provisa.events.app_wiring import _reconcile_mv_store_schemas, view_node
    from provisa.mv.coordination import record_build, stored_version

    region_launch(EU_US, requested="eu")
    db = control_plane.org()
    mv = MVDefinition(
        id="view-views.t",
        source_tables=[],
        target_catalog="c",
        target_schema="s",
        view_schema="views",
        view_table="t",
        sql="SELECT id FROM p",
    )
    outcomes = ["kept", "recreated"]

    class _Store:
        engine = SimpleNamespace(native_store="snowflake")

        async def reconcile_mv_table(self, **_kwargs):
            return outcomes.pop(0)

    await record_build(db, mv.id, definition_version=mv.definition.version)
    own = []
    for _ in range(2):
        columns = {view_node(mv): [("id", "integer")]}
        log = logging.getLogger(__name__)
        await _reconcile_mv_store_schemas(_Store(), [mv], columns, log, build_state=db)
        own.append(await stored_version(db, mv.id) == mv.definition.version)
    assert own == [True, False]


async def _loop_builds(refreshed, rows: list[dict]) -> Any:
    from provisa.events.handlers import make_mv_generate

    async def run_query() -> list[dict]:
        return rows

    return make_mv_generate(
        refreshed.engine, schema="mvs", table="orders", columns=_COLUMNS, run_query=run_query
    )


async def test_the_event_loop_begins_a_redefined_views_history_with_its_rows(refreshed):
    rows = [{"id": 1, "region": "west", "amount": 10}]
    generate = await _loop_builds(refreshed, rows)
    await generate([], whole=True)
    rows[0]["amount"] = 20
    await generate([], whole=False)
    assert refreshed.engine.held("orders") == [_ROWS, [(1, "west", 20)]]
    rows[0]["amount"] = 11
    await generate([], whole=True)
    assert refreshed.engine.held("orders") == [_OTHER_ROWS]


async def test_a_landing_that_fails_in_the_event_loop_leaves_the_rows_held(refreshed):
    """The view set back is then unchanged: its rows are there."""
    generate = await _loop_builds(refreshed, [{"id": 1, "region": "west", "amount": 10}])
    _, _, digest = await generate([], whole=True)
    refreshed.engine.fails = True
    with pytest.raises(RuntimeError, match="suspended"):
        await generate([], prior_hash=digest, forced=True, whole=True)
    refreshed.engine.fails = False
    assert await generate([], prior_hash=digest, whole=False) is None
    assert refreshed.engine.con.execute("SELECT * FROM mvs.orders").fetchall() == _ROWS


def test_the_overwrite_is_snowflakes():
    from provisa.mv.store_sql import overwrite_select
    from provisa.transpiler.transpile import written

    insert = overwrite_select(
        exp.table_("orders", db="mvs", quoted=True), exp.select("id").from_("base")
    )
    assert written(insert, "snowflake").startswith('INSERT OVERWRITE INTO "mvs"."orders" SELECT')


def test_a_history_begins_in_one_statement_of_snowflakes():
    from provisa.mv.store_sql import replace_with
    from provisa.transpiler.transpile import written

    made = replace_with(
        exp.table_("orders", db="mvs", quoted=True), exp.table_("beside", db="mvs", quoted=True)
    )
    assert (
        written(made, "snowflake") == 'CREATE OR REPLACE TABLE "mvs"."orders" CLONE "mvs"."beside"'
    )
