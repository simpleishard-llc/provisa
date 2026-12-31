# Copyright (c) 2026 Kenneth Stott
# Canary: e721e332-731d-4a3a-bc7e-efb5d0e0cf6c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A parenthesised join group reads the same rows after lowering as written: in a row rule, a
view's definition, a write and a statement (REQ-039, REQ-263). Each join of a group here decides
which rows are read. ClickHouse has no such group: it is sent the flat join, or refused by name."""

# Requirements: REQ-039, REQ-041, REQ-263, REQ-1676

from __future__ import annotations

from types import SimpleNamespace

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp
from chdb.session import Session

from provisa.compiler.join_groups import put_in_place
from provisa.compiler.rls import RuleNameUnanswered
from provisa.compiler.rls_validate import validate_rls_predicate
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.mv.time_travel import lift
from provisa.mv.view_read import _lowered_definition
from provisa.transpiler.row_sample import rows_sampled
from provisa.transpiler.transpile import JoinGroupRefused
from tests.sql_text import read_versions
from tests.unit.rule_naming_fixture import PLAIN_NAMING
from tests.unit.test_governed_relation_source_name import _physical, _served, _written

_ROWS = [
    "INSERT INTO s.trips VALUES (1, 10), (2, 20), (3, 30)",
    "INSERT INTO s.zones VALUES (1, 'a'), (2, 'b'), (3, 'c')",
]
_DUCKDB = [
    "CREATE SCHEMA s",
    "CREATE TABLE s.trips(id INTEGER, fare INTEGER)",
    "CREATE TABLE s.zones(id INTEGER, name VARCHAR)",
    *_ROWS,
]
_CLICKHOUSE = [
    "CREATE DATABASE s ENGINE = Memory",
    "CREATE TABLE s.trips(id Int32, fare Int32) ENGINE = Memory",
    "CREATE TABLE s.zones(id Int32, name String) ENGINE = Memory",
    *_ROWS,
]
_READ = "SELECT id FROM s.trips ORDER BY id"
#: Trip 2 alone is of zone 'b'.
_GROUP = "(s.trips t JOIN s.zones y ON y.id = t.id AND y.name = 'b')"

# A FROM with a group -> the ids it reads of the trips.
_FLAT = {
    f"SELECT t.id FROM {_GROUP}": [2],
    f"SELECT t.id FROM ({_GROUP} JOIN s.zones z ON z.id = t.id)": [2],
    f"SELECT t.id FROM s.zones z JOIN {_GROUP} ON z.id = t.id": [2],
    f"SELECT DISTINCT t.id FROM s.zones z CROSS JOIN {_GROUP}": [2],
    f"SELECT t.id FROM s.zones z, {_GROUP} WHERE z.id = t.id": [2],
    f"SELECT t.id FROM s.zones z JOIN (s.zones w JOIN {_GROUP} ON w.id = t.id) ON z.id = t.id": [2],
    "SELECT t.id FROM s.zones z JOIN (s.trips t JOIN s.zones y ON y.id = t.id)"
    " ON z.id = t.id AND (y.name = 'b' OR y.name = 'c')": [2, 3],
    "SELECT t.id FROM s.zones z JOIN (s.trips t CROSS JOIN s.zones y)"
    " ON z.id = t.id AND y.id = t.id AND y.name = 'b'": [2],
    "SELECT t.id FROM (s.trips t JOIN s.zones y USING (id)) JOIN s.zones z ON z.id = t.id"
    " WHERE y.name = 'b'": [2],
    "SELECT trips.id FROM (s.trips JOIN s.zones y ON y.id = trips.id AND y.name = 'b')"
    " WHERE trips.fare > 15": [2],
    f"SELECT g.fare / 10 FROM {_GROUP} AS g": [2],
}  # fmt: skip
_OUTER = "(s.trips t LEFT JOIN s.zones y ON y.id = t.id AND y.name = 'b')"
_FLAT |= {
    f"SELECT t.id FROM {_OUTER} WHERE y.id IS NOT NULL": [2],
    f"SELECT t.id FROM ({_OUTER} JOIN s.zones z ON z.id = t.id) WHERE y.id IS NOT NULL": [2],
    "SELECT t.id FROM ((s.trips t) LEFT JOIN s.zones y ON y.id = t.id AND y.name = 'b')"
    " WHERE y.id IS NOT NULL": [2],
    f"SELECT g.fare / 10 FROM {_OUTER} AS g WHERE g.name IS NOT NULL": [2],
}  # fmt: skip
# Those with no flat form.
_GROUPED = {
    f"SELECT t.id FROM s.zones z LEFT JOIN {_GROUP} ON z.id = t.id WHERE t.id IS NOT NULL": [2],
    "SELECT t.id FROM s.zones z JOIN (s.trips t LEFT JOIN s.zones y ON y.id = t.id"
    " AND y.name = 'b') ON z.id = t.id WHERE y.id IS NOT NULL": [2],
    "SELECT t.id FROM s.zones z JOIN (s.trips t JOIN s.zones y USING (id)) ON z.id = t.id"
    " WHERE y.name = 'b'": [2],
}
_RULED = {**_FLAT, **_GROUPED}
# One with a bare name in its ON, which a rule may not hold (test_join_group_names).
_ALL = {
    **_RULED,
    "SELECT t.id FROM s.zones z JOIN (s.trips t JOIN s.zones y ON y.id = t.id AND name = 'b')"
    " ON z.id = t.id": [2],
}


def _on_duckdb(*statements: str) -> list[int]:
    with duckdb.connect() as con:
        for statement in _DUCKDB:
            con.execute(statement)
        for statement in statements[:-1]:
            con.execute(statement)
        return sorted(int(row[0]) for row in con.execute(statements[-1]).fetchall())


@pytest.fixture
def clickhouse():
    """chdb's engine is one per process: its database is dropped when the test ends."""
    with Session() as engine:
        engine.query("SET join_use_nulls = 1")
        for statement in _CLICKHOUSE:
            engine.query(statement)
        try:
            yield engine
        finally:
            engine.query("DROP DATABASE IF EXISTS s")


def _on_clickhouse(engine: Session, text: str) -> list[int]:
    answer = engine.query(text, "TabSeparated").bytes().decode()
    return sorted(int(float(line)) for line in answer.split())


def _lowered(sql: str) -> exp.Expr:
    context = _served(None, None).contexts["analyst"]
    return lowered_to_physical(sqlglot.parse_one(sql, read="postgres"), context)


def _joined(text: str, dialect: str) -> int:
    return len(list(sqlglot.parse_one(text, read=dialect).find_all(exp.Join)))


@pytest.mark.parametrize("group", _RULED)
async def test_a_rule_keeps_the_rows_its_group_reads(monkeypatch, group):
    kept = await _physical(monkeypatch, _READ, f"id IN ({group})")
    assert _on_duckdb(_written(kept, "duckdb")) == _ALL[group]
    left = await _physical(monkeypatch, _READ, f"id NOT IN ({group})")
    assert _on_duckdb(_written(left, "duckdb")) == [i for i in (1, 2, 3) if i not in _ALL[group]]


async def test_a_rule_keeps_the_rows_its_group_reads_on_clickhouse(monkeypatch, clickhouse):
    for group, ids in _FLAT.items():
        kept = await _physical(monkeypatch, _READ, f"id IN ({group})")
        assert _on_clickhouse(clickhouse, _written(kept, "clickhouse")) == ids, group
        left = await _physical(monkeypatch, _READ, f"id NOT IN ({group})")
        rest = [i for i in (1, 2, 3) if i not in ids]
        assert _on_clickhouse(clickhouse, _written(left, "clickhouse")) == rest, group


@pytest.mark.parametrize("group", [group for group in _ALL if group not in _FLAT])
def test_a_group_with_no_flat_form_is_refused_on_clickhouse(group):
    kept = _lowered(f"SELECT id FROM s.trips WHERE id IN ({group})")
    with pytest.raises(JoinGroupRefused, match="no form on ClickHouse"):
        _written(kept, "clickhouse")


@pytest.mark.parametrize("dialect", ["postgres", "trino", "snowflake", "bigquery", "databricks"])
@pytest.mark.parametrize("group", _RULED)
async def test_every_join_of_a_group_is_written(monkeypatch, group, dialect):
    kept = await _physical(monkeypatch, _READ, f"id IN ({group})")
    assert _joined(_written(kept, dialect), dialect) == _joined(group, "postgres")


@pytest.mark.parametrize("group", _ALL)
def test_a_views_definition_reads_the_rows_its_group_reads(group):
    assert _on_duckdb(_written(_lowered(group), "duckdb")) == _ALL[group]
    state = SimpleNamespace(view_context=_served(None, None).contexts["analyst"])
    kept = _lowered_definition(SimpleNamespace(name="v", semantic_sql=group), state)  # pyright: ignore[reportArgumentType]
    assert _joined(kept, "postgres") == _joined(group, "postgres")


def test_a_write_reads_the_rows_its_group_and_its_from_read():
    held = "SELECT id FROM s.trips WHERE fare > 0"
    for group, ids in _ALL.items():
        write = _written(_lowered(f"DELETE FROM s.trips WHERE id IN ({group})"), "duckdb")
        assert _on_duckdb(write, held) == [i for i in (1, 2, 3) if i not in ids], group
    for source in (
        "s.zones z JOIN s.zones y ON y.id = z.id",
        "(s.zones z JOIN s.zones y ON y.id = z.id)",
    ):
        sql = f"UPDATE s.trips SET fare = 0 FROM {source} AND y.name = 'b' WHERE z.id = trips.id"
        if source.startswith("("):
            sql = sql.replace(") AND y.name = 'b'", " AND y.name = 'b')")
        assert _on_duckdb(_written(_lowered(sql), "duckdb"), held) == [1, 3], source


async def test_a_statements_group_of_its_own_queries_reads_the_same_rows(monkeypatch, clickhouse):
    sql = (
        "WITH a AS (SELECT id FROM s.trips), b AS (SELECT id FROM s.zones WHERE name = 'b')"
        " SELECT a.id FROM s.zones z JOIN (a JOIN b ON b.id = a.id) ON z.id = a.id"
    )
    physical = await _physical(monkeypatch, sql)
    assert _on_duckdb(_written(physical.copy(), "duckdb")) == [2]
    assert _on_clickhouse(clickhouse, _written(physical, "clickhouse")) == [2]


@pytest.mark.parametrize("item", [_GROUP, f"({_GROUP})", "(s.trips)"])
async def test_a_column_list_on_a_rules_group_is_refused_at_save_and_on_read(monkeypatch, item):
    rule = f"id IN (SELECT g.a FROM {item} AS g(a, b))"
    tables = _served(rule, None).tables
    why = validate_rls_predicate(rule, tables[:1], tables, naming=PLAIN_NAMING)
    assert why is not None and "gives a parenthesised join a list of column names" in why
    with pytest.raises(RuleNameUnanswered, match="'g' gives a parenthesised join a list"):
        await _physical(monkeypatch, _READ, rule)


async def test_a_column_list_on_a_derived_table_is_read(monkeypatch):
    rule = (
        "id IN (SELECT g.a FROM ((SELECT t.id, t.fare FROM s.trips t)) AS g(a, b) WHERE g.b > 15)"
    )
    kept = await _physical(monkeypatch, _READ, rule)
    assert _on_duckdb(_written(kept, "duckdb")) == [2, 3]


def test_a_versioned_table_read_in_its_place_keeps_the_joins_of_its_group():
    from tests.unit import test_bitemporal_tables as ledger

    sql = (
        "SELECT g.amount FROM (fin.payments p JOIN fin.kinds k"
        " ON k.payment_id = p.payment_id AND k.kind = 'b') AS g"
    )
    out = read_versions(sql, ledger._state(["row_id"]), ledger._gov(), None)
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA fin")
        con.execute(
            "CREATE TABLE fin.payments (row_id INT, payment_id VARCHAR, business_date DATE,"
            " updated_at TIMESTAMP, amount INT)"
        )
        con.executemany("INSERT INTO fin.payments VALUES (?, ?, ?, ?, ?)", ledger._ROWS)
        con.execute("CREATE TABLE fin.kinds (payment_id VARCHAR, kind VARCHAR)")
        con.execute("INSERT INTO fin.kinds VALUES ('p1', 'a'), ('p2', 'b')")
        assert con.execute(out).fetchall() == [(50,)]


def test_a_relation_put_in_a_tables_place_keeps_the_joins_written_on_it():
    tree = sqlglot.parse_one(f"SELECT t.id FROM {_GROUP} AS g", read="postgres")
    table = next(t for t in tree.find_all(exp.Table) if t.name == "trips")
    put_in_place(table, exp.select("id").from_("s.other").subquery("t"))
    assert tree.sql(dialect="postgres") == (
        "SELECT t.id FROM ((SELECT id FROM s.other) AS t"
        " JOIN s.zones AS y ON y.id = t.id AND y.name = 'b') AS g"
    )


def test_a_sampled_tables_filter_keeps_the_joins_of_its_group():
    sql = (
        "SELECT t.id FROM (s.trips t TABLESAMPLE BERNOULLI (50) JOIN s.zones y ON y.id = t.id) AS g"
    )
    tree = rows_sampled(sqlglot.parse_one(sql, read="postgres"), "clickhouse")
    (group,) = [s for s in tree.find_all(exp.Subquery) if s.alias == "g"]
    assert [j.this.name for j in group.this.args["joins"]] == ["zones"]
    assert group.this.this.args.get("joins") is None
    assert "RAND" in tree.sql(dialect="clickhouse").upper()


def test_a_table_read_at_a_time_keeps_the_joins_of_its_group():
    sql = (
        "SELECT p.id FROM (fin.payments(as_of => '2026-10-03') p JOIN s.zones y ON y.id = p.id)"
        " WHERE p.id > 0"
    )
    tree = sqlglot.parse_one(sql, read="postgres")
    lift(tree, lambda table: "bitemporal")
    assert tree.sql(dialect="postgres") == (
        "SELECT p.id FROM (fin.payments AS p JOIN s.zones AS y ON y.id = p.id) WHERE p.id > 0"
    )
