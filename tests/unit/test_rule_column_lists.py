# Copyright (c) 2026 Kenneth Stott
# Canary: 4fe14c0b-3b65-4d97-bc49-00a15e9a9870
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A column alias list in a row rule names the registered columns of its table, in registered
order (REQ-039, REQ-263): each rule is governed, lowered and run on DuckDB and ClickHouse (chdb),
and reads what the same rule written with the columns' own names reads."""

# Requirements: REQ-039, REQ-263, REQ-1676, REQ-1908, REQ-2171, REQ-2188, REQ-2320

from __future__ import annotations

import duckdb
import pytest
from chdb.session import Session

import provisa.api.app as app_mod
from provisa.compiler.rls import RuleNameUnanswered
from provisa.compiler.rls_validate import validate_rls_predicate
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.compiler.write_admission import WriteNotAdmitted
from provisa.core.json_refusal import JsonColumnDrift
from provisa.pgwire import _pipeline
from provisa.transpiler.native_subtype import SubtypeOperationRefused
from tests.unit import test_governed_relation_source_name as source
from tests.unit.test_rule_qualifier_forms import PLAIN_NAMING

_READ = "SELECT id FROM s.trips ORDER BY id"
_ZONES = [("id", "integer"), ("name", "varchar")]


def _state(monkeypatch, rule: str, trips: list, facts: dict | None = None):
    """The served model with ``rule`` on ``s.trips`` registered as ``trips``; ``facts`` sets
    fields of its compilation context."""
    monkeypatch.setattr(source, "_REGISTERED", {"trips": trips, "zones": _ZONES})
    state = source._served(rule, None)
    for field, value in (facts or {}).items():
        setattr(state.contexts["analyst"], field, value)
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    return state


async def _physical(monkeypatch, rule: str, trips: list, facts: dict | None = None, sql=_READ):
    _state(monkeypatch, rule, trips, facts)
    governed = await _pipeline.govern_statement(sql, "analyst")
    return lowered_to_physical(governed.tree.copy(), governed.ctx)


def _saved(monkeypatch, rule: str, trips: list, naming=PLAIN_NAMING) -> str | None:
    tables = _state(monkeypatch, rule, trips).tables
    return validate_rls_predicate(rule, tables[:1], tables, naming=naming)


def _duckdb(physical, ddl: str) -> list[int]:
    with duckdb.connect() as con:
        con.execute(ddl)
        return [r[0] for r in con.execute(source._written(physical, "duckdb")).fetchall()]


def _clickhouse(physical, ddl: list[str]) -> list[int]:
    with Session() as engine:
        try:
            for statement in ["CREATE DATABASE s ENGINE = Memory", *ddl]:
                engine.query(statement)
            text = source.transpile.transpile(physical, "clickhouse", generated=False)
            said = engine.query(text, "TabSeparated").bytes().decode().splitlines()
            return [int(line) for line in said]
        finally:
            engine.query("DROP DATABASE IF EXISTS s")


#: Registered: id, fare. The physical table holds a column nobody registered between them.
_TRIPS = [("id", "integer"), ("fare", "integer")]
_TRIPS_DUCKDB = """
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, secret INT, fare INT);
INSERT INTO s.trips VALUES (1, 99, 10), (2, 0, 20);
CREATE TABLE s.zones(id INT, name VARCHAR);
INSERT INTO s.zones VALUES (1, 'a'), (2, 'b');
"""
_TRIPS_CLICKHOUSE = [
    "CREATE TABLE s.trips(id Int32, secret Int32, fare Int32) ENGINE = Memory",
    "INSERT INTO s.trips VALUES (1, 99, 10), (2, 0, 20)",
    "CREATE TABLE s.zones(id Int32, name String) ENGINE = Memory",
    "INSERT INTO s.zones VALUES (1, 'a'), (2, 'b')",
]
#: Each keeps trip 1 (fare 10) and excludes trip 2 (fare 20).
_BY_PLACE = [
    "id NOT IN (SELECT t.id FROM s.trips AS t(id, fare) WHERE t.fare > 15)",
    "id NOT IN (SELECT t.i FROM s.trips AS t(i, f) WHERE t.f > 15)",
    "id NOT IN (SELECT i FROM s.trips AS t(i, f) WHERE f > 15)",
    "id NOT IN (SELECT t.fare FROM s.trips AS t(fare, id) WHERE t.id > 15)",
    "id NOT IN (SELECT x.i FROM (SELECT t.i, t.f FROM s.trips AS t(i, f)) AS x WHERE x.f > 15)",
    "id NOT IN (SELECT x.i FROM (SELECT * FROM s.trips AS t(i, f)) AS x WHERE x.f > 15)",
    "id NOT IN (SELECT x.i FROM (SELECT * FROM s.trips) AS x(i, f) WHERE x.f > 15)",
    "id NOT IN (WITH w AS (SELECT t.i, t.f FROM s.trips AS t(i, f))"
    " SELECT w.i FROM w WHERE w.f > 15)",
    "id NOT IN (WITH w AS (SELECT * FROM s.trips) SELECT x.i FROM w AS x(i, f) WHERE x.f > 15)",
    "id NOT IN (WITH w AS (SELECT id, fare FROM s.trips)"
    " SELECT x.fare FROM w AS x(fare, id) WHERE x.id > 15)",
    "id IN (SELECT t.i FROM s.trips AS t(i, f) ORDER BY t.f LIMIT 1)",
    "id IN (SELECT i FROM s.trips AS t(i, f) ORDER BY f LIMIT 1)",
    "id NOT IN (SELECT z.id FROM s.zones z JOIN s.trips AS t(i, f) ON t.i = z.id WHERE t.f > 15)",
    "id NOT IN (SELECT id FROM s.zones z JOIN s.trips AS t(i, f) ON i = id WHERE f > 15)",
    "id NOT IN (SELECT t.id FROM s.zones z JOIN s.trips AS t(id, f) USING (id) WHERE t.f > 15)",
]
#: Correlated on the row: the same rows.
_CORRELATED = [
    "NOT EXISTS (SELECT 1 FROM s.trips AS t(i, f) WHERE t.f > 15 AND t.i = trips.id)",
    "NOT EXISTS (SELECT * FROM s.trips AS t(i, f) WHERE t.f > 15 AND t.i = trips.id)",
]
#: Rules PostgreSQL reads and the save is stricter than (a name in another letter case, a column
#: after a short list, ``t.*``), as a configuration or a deploy may bring them in.
_BROUGHT_IN = [
    "id NOT IN (SELECT t.i FROM s.trips AS t(I, F) WHERE t.f > 15)",
    "id NOT IN (SELECT t.i FROM s.trips AS t(i) WHERE t.fare > 15)",
    "id NOT IN (SELECT x.i FROM (SELECT t.* FROM s.trips AS t(i, f)) AS x WHERE x.f > 15)",
    "id NOT IN (SELECT x.i FROM (SELECT t.f, t.i, z.* FROM s.zones z JOIN s.trips AS t(i, f)"
    " ON t.i = z.id) AS x WHERE x.f > 15)",
    "NOT EXISTS (SELECT t.* FROM s.trips AS t(i, f) WHERE t.f > 15 AND t.i = trips.id)",
]


@pytest.mark.parametrize("rule", [*_BY_PLACE, *_CORRELATED])
def test_the_save_takes_it(monkeypatch, rule):
    assert _saved(monkeypatch, rule, _TRIPS) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", [*_BY_PLACE, *_CORRELATED, *_BROUGHT_IN])
async def test_a_listed_name_is_the_registered_column_at_its_place(monkeypatch, rule):
    physical = await _physical(monkeypatch, rule, _TRIPS)
    assert _duckdb(physical, _TRIPS_DUCKDB) == [1]
    assert _clickhouse(physical, _TRIPS_CLICKHOUSE) == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize("dialect", ["trino", "snowflake", "duckdb", "clickhouse", "postgres"])
@pytest.mark.parametrize("rule", _BY_PLACE[:2])
async def test_no_list_is_written_over_the_physical_table(monkeypatch, dialect, rule):
    text = source._written(await _physical(monkeypatch, rule, _TRIPS), dialect)
    listed = [
        t.sql(dialect)
        for t in source.sqlglot.parse_one(text, read=dialect).find_all(source.exp.Table)
        if t.args.get("alias") and t.args["alias"].args.get("columns")
    ]
    assert listed == [], text


#: Lists PostgreSQL refuses, or that a join reads by name: the save refuses each, and every read.
_REFUSED = [
    "EXISTS (SELECT 1 FROM s.trips AS t(a, b, c) WHERE t.a = 2)",
    "EXISTS (SELECT 1 FROM s.trips AS t(a, b) WHERE t.fare = 20)",
    "EXISTS (SELECT 1 FROM s.trips AS t(a, a) WHERE t.a = 2)",
    "EXISTS (SELECT 1 FROM s.trips AS t(fare) WHERE t.fare = 2)",
    "2 = (SELECT count(t.*) FROM s.trips AS t(i, f))",
    "EXISTS (SELECT 1 FROM s.zones z JOIN s.trips AS t(f, id) USING (id) WHERE z.id = 2)",
    "EXISTS (SELECT 1 FROM s.zones z NATURAL JOIN s.trips AS t(f, id) WHERE z.id = 2)",
]


@pytest.mark.parametrize("rule", _REFUSED)
def test_the_save_refuses_a_list_that_names_no_one_column(monkeypatch, rule):
    assert _saved(monkeypatch, rule, _TRIPS) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _REFUSED)
async def test_every_read_refuses_a_list_that_names_no_one_column(monkeypatch, rule):
    with pytest.raises(RuleNameUnanswered):
        await _physical(monkeypatch, rule, _TRIPS)


#: An epoch-stored time, 2025-06-01 and 2026-06-01 in milliseconds (REQ-1908).
_EPOCH = [("id", "integer"), ("ts", "timestamp")]
_EPOCH_ROWS = "(1, 1748736000000), (2, 1780272000000)"
_EPOCH_DUCKDB = f"""
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, ts BIGINT);
INSERT INTO s.trips VALUES {_EPOCH_ROWS};
"""
_EPOCH_CLICKHOUSE = [
    "CREATE TABLE s.trips(id Int32, ts Int64) ENGINE = Memory",
    f"INSERT INTO s.trips VALUES {_EPOCH_ROWS}",
]
_EPOCH_FACTS = {"epoch_columns": {("s", "trips"): {"ts": ("ms", "timestamp")}}}


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["'2026-01-01T00:00:00Z'", "TIMESTAMP '2026-01-01 00:00:00'"])
@pytest.mark.parametrize(("listed", "read"), [("id, ts", "ts"), ("i, moment", "moment")])
@pytest.mark.parametrize(("test", "ids"), [("NOT IN", [1]), ("IN", [2])])
async def test_an_epoch_column_is_compared_as_its_instant(
    monkeypatch, value, listed, read, test, ids
):
    key = listed.split(",")[0]
    rule = f"id {test} (SELECT t.{key} FROM s.trips AS t({listed}) WHERE t.{read} > {value})"
    physical = await _physical(monkeypatch, rule, _EPOCH, _EPOCH_FACTS)
    assert _duckdb(physical, _EPOCH_DUCKDB) == ids
    assert _clickhouse(physical, _EPOCH_CLICKHOUSE) == ids


_DRIFT = [("id", "integer"), ("fare", "integer"), ("held", "integer")]
_DRIFT_FACTS = {
    "drifted_columns": {("s", "trips"): {"held": ("trips", "held", "integer", "varchar")}}
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rule",
    [
        "id NOT IN (SELECT t.id FROM s.trips AS t(id, fare, held) WHERE t.held > 15)",
        "id NOT IN (SELECT t.id FROM s.trips AS t(id, fare, held) WHERE held > 15)",
        "id NOT IN (SELECT t.a FROM s.trips AS t(a, b, c) WHERE t.c > 15)",
        "id NOT IN (SELECT a FROM s.trips AS t(a, b, c) WHERE c > 15)",
    ],
)
async def test_a_drifted_column_is_refused(monkeypatch, rule):
    with pytest.raises(JsonColumnDrift):
        await _physical(monkeypatch, rule, _DRIFT, _DRIFT_FACTS)


@pytest.mark.asyncio
async def test_a_drifted_column_listed_and_not_read_is_no_refusal(monkeypatch):
    rule = "id NOT IN (SELECT t.a FROM s.trips AS t(a, b, c) WHERE t.b > 15)"
    physical = await _physical(monkeypatch, rule, _DRIFT, _DRIFT_FACTS)
    assert _duckdb(physical, _TRIPS_DUCKDB) == [1]


_ADDRESS = [("id", "integer"), ("ip", "varchar")]
_ADDRESS_FACTS = {"subtype_columns": {("s", "trips"): {"ip": "inet"}}}


@pytest.mark.asyncio
@pytest.mark.parametrize("dialect", ["trino", "snowflake", "clickhouse"])
@pytest.mark.parametrize(
    "rule",
    [
        "id NOT IN (SELECT t.id FROM s.trips AS t(id, ip) WHERE t.ip > '9.0.0.0')",
        "id NOT IN (SELECT t.a FROM s.trips AS t(a, b) WHERE t.b > '9.0.0.0')",
    ],
)
async def test_an_address_is_not_compared_as_text(monkeypatch, dialect, rule):
    physical = await _physical(monkeypatch, rule, _ADDRESS, _ADDRESS_FACTS)
    with pytest.raises(SubtypeOperationRefused):
        source._written(physical, dialect)


#: A write is bounded by the rule, and may not set a column the rule reads (REQ-2188).
_WRITTEN = [("id", "integer"), ("fare", "integer"), ("note", "varchar")]
_WRITTEN_DUCKDB = """
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, secret INT, fare INT, note VARCHAR);
INSERT INTO s.trips VALUES (1, 99, 10, 'a'), (2, 0, 20, 'b');
"""
_WRITE_RULES = [
    "id NOT IN (SELECT t.id FROM s.trips AS t(id, fare) WHERE t.fare > 15)",
    "id NOT IN (SELECT t.i FROM s.trips AS t(i, f) WHERE t.f > 15)",
    "id NOT IN (SELECT i FROM s.trips AS t(i, f) WHERE f > 15)",
    "NOT EXISTS (SELECT 1 FROM s.trips AS t(i, f) WHERE t.f > 15 AND t.i = trips.id)",
    "id NOT IN (SELECT x.i FROM (SELECT t.i, t.f FROM s.trips AS t(i, f)) AS x WHERE x.f > 15)",
    "id NOT IN (SELECT x.i FROM (SELECT id, fare FROM s.trips) AS x(i, f) WHERE x.f > 15)",
]
#: By the table's bare name.
_BARE_TABLE = "id NOT IN (SELECT t.i FROM trips AS t(i, f) WHERE t.f > 15)"
#: Read through a ``*``, every column of the table is one the rule reads.
_WRITE_RULES_OF_A_STAR = [
    "id NOT IN (SELECT x.i FROM (SELECT * FROM s.trips AS t(i, f)) AS x WHERE x.f > 15)",
    "id NOT IN (SELECT x.i FROM (SELECT * FROM s.trips) AS x(i, f) WHERE x.f > 15)",
]


async def _written(monkeypatch, rule: str, sql: str) -> list[tuple]:
    """The rows left on DuckDB by ``sql``, a write of a role holding ``rule``."""
    state = _state(monkeypatch, rule, _WRITTEN)
    state.roles["analyst"]["capabilities"].append("write")
    trips = state.tables[0]
    trips |= {
        "write_ops": ["delete", "update"],
        "write_returns_rows": False,
        "write_refused_forms": [],
    }
    trips["columns"][0]["is_primary_key"] = True
    trips["write_grants"] = [
        {"role": "analyst", "operation": op, "columns": ["id", "fare", "note"], "presets": []}
        for op in ("delete", "update")
    ]
    state.contexts["analyst"].pk_columns = {1: ["id"]}
    governed = await _pipeline.govern_statement(sql, "analyst")
    text = source._written(lowered_to_physical(governed.tree.copy(), governed.ctx), "duckdb")
    with duckdb.connect() as con:
        con.execute(_WRITTEN_DUCKDB)
        con.execute(text)
        return con.execute("SELECT id, fare, note FROM s.trips ORDER BY id").fetchall()


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", [*_WRITE_RULES, *_WRITE_RULES_OF_A_STAR])
async def test_a_delete_reaches_only_the_rows_the_rule_keeps(monkeypatch, rule):
    left = await _written(monkeypatch, rule, "DELETE FROM s.trips WHERE id > 0")
    assert left == [(2, 20, "b")]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _WRITE_RULES)
async def test_an_update_of_a_column_the_rule_does_not_read_is_bounded_by_it(monkeypatch, rule):
    left = await _written(monkeypatch, rule, "UPDATE s.trips SET note = 'x' WHERE id > 0")
    assert left == [(1, 10, "x"), (2, 20, "b")]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", [*_WRITE_RULES, *_WRITE_RULES_OF_A_STAR])
async def test_an_update_of_a_column_the_rule_reads_is_refused(monkeypatch, rule):
    with pytest.raises(WriteNotAdmitted):
        await _written(monkeypatch, rule, "UPDATE s.trips SET fare = -1 WHERE id > 0")


@pytest.mark.asyncio
async def test_a_rule_naming_its_table_bare_is_admitted_by_alike(monkeypatch):
    sql = "UPDATE s.trips SET note = 'x' WHERE id > 0"
    left = await _written(monkeypatch, _BARE_TABLE, sql)
    assert left == [(1, 10, "x"), (2, 20, "b")]
    with pytest.raises(WriteNotAdmitted):
        await _written(monkeypatch, _BARE_TABLE, "UPDATE s.trips SET fare = -1 WHERE id > 0")


@pytest.mark.asyncio
async def test_a_statements_own_list_reads_the_governed_columns(monkeypatch):
    monkeypatch.setattr(source, "_REGISTERED", {"trips": _TRIPS, "zones": _ZONES})
    monkeypatch.setattr(app_mod, "state", source._served(None, source._MASK), raising=False)
    governed = await _pipeline.govern_statement(
        "SELECT z.a, z.b FROM s.trips AS z(a, b) ORDER BY 1", "analyst"
    )
    text = source._written(lowered_to_physical(governed.tree.copy(), governed.ctx), "duckdb")
    with duckdb.connect() as con:
        con.execute(_TRIPS_DUCKDB)
        assert con.execute(text).fetchall() == [(1, None), (2, None)]
