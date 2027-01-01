# Copyright (c) 2026 Kenneth Stott
# Canary: 22b4fc1a-3137-43d6-be05-b9191c8899f0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A MERGE in which a second source row writes one target row is refused on DuckDB as PostgreSQL
refuses it (SQLSTATE 21000), and writes nothing (REQ-066, REQ-2001).

DuckDB 2.0.1 writes one of the source rows and counts each; 2.0.0 refused the statement."""

# Requirements: REQ-066, REQ-2001

from __future__ import annotations

from typing import Any

import duckdb
import pytest
import sqlglot

from provisa.core.pg_error import from_engine
from provisa.transpiler.duckdb_merge import once_per_row
from provisa.transpiler.transpile import transpile
from tests.governed_pg import Refused, governed_database
from tests.sql_text import apply_governance
from tests.unit.test_merge_target_columns import _TABLES, _Duck, _gov

_SECOND_TIME = "MERGE command cannot affect row a second time"
_BEFORE = [(1, "s1", "x1", "w"), (2, "s2", "x2", "w"), (3, "s3", "x3", "w")]


def _rows(*rows: tuple[int, str]) -> str:
    return "(VALUES " + ", ".join(f"({i}, '{v}')" for i, v in rows) + ")"


def _query(*rows: tuple[int, str]) -> str:
    """The rows as a derived table ``s``, which a join in parentheses may be led by."""
    return f"(SELECT * FROM {_rows(*rows)} AS r(id, v)) AS s"


_JOIN = f"({_query((1, 'a'), (1, 'b'), (2, 'c'))} JOIN hr.badge AS b ON b.id"
_TWO = _rows((1, "a"), (1, "b"), (2, "c"))
_INTO = "MERGE INTO sales.customer AS t USING"
_ON = f"{_INTO} {_TWO} AS s(id, v) ON t.id = s.id"
_SET = "THEN UPDATE SET region = s.v"
_ADD = "WHEN NOT MATCHED THEN INSERT (id, region) VALUES (s.id, s.v)"


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_merge_writes_a_row_once")


@pytest.fixture(params=["postgres", "duckdb"])
def engine(request):
    return request.getfixturevalue("pg") if request.param == "postgres" else _Duck()


def _done(engine, sql: str, **gov: Any) -> tuple[int, list[tuple]]:
    """The rows ``sql`` counts, and the customers after it."""
    duck = isinstance(engine, _Duck)
    governed = apply_governance(sql, _gov(dialect="duckdb" if duck else "postgres", **gov))
    written = engine.written(governed, _TABLES)
    count = written.returned[0][0] if duck else written.count
    return count, written.after["sales.customer"]


_REFUSED = {
    "updated twice": f"{_ON} WHEN MATCHED {_SET}",
    "deleted twice": f"{_ON} WHEN MATCHED THEN DELETE",
    "updated, then deleted": f"{_ON} WHEN MATCHED AND s.v = 'a' {_SET} WHEN MATCHED THEN DELETE",
    "beside an insert": f"{_ON} WHEN MATCHED {_SET} {_ADD}",
    "two of three under the condition": (
        f"{_INTO} {_rows((1, 'a'), (1, 'b'), (1, 'c'))} AS s(id, v) ON t.id = s.id "
        f"WHEN MATCHED AND s.v <> 'c' {_SET}"
    ),
    "a condition on the target": f"{_ON} WHEN MATCHED AND t.region = 'w' {_SET}",
    "an ON of no equality": f"{_INTO} {_TWO} AS s(id, v) ON t.id >= s.id WHEN MATCHED {_SET}",
    "a registered table": (
        f"{_INTO} hr.badge AS b ON b.id <> t.id WHEN MATCHED THEN UPDATE SET region = b.code"
    ),
    "a table and a target by their own names": (
        "MERGE INTO sales.customer USING hr.badge ON hr.badge.id <> sales.customer.id "
        "WHEN MATCHED THEN UPDATE SET region = hr.badge.code"
    ),
    "a join": (f"{_INTO} {_JOIN} >= s.id) ON t.id = b.id WHEN MATCHED {_SET}"),
    "a CTE": (
        f"WITH q AS (SELECT * FROM {_TWO} AS r(id, v)) {_INTO} q AS s ON t.id = s.id "
        f"WHEN MATCHED {_SET}"
    ),
}


@pytest.mark.parametrize("sql", list(_REFUSED.values()), ids=list(_REFUSED))
def test_a_row_two_source_rows_write_is_refused(engine, sql):
    with pytest.raises(Refused, match=_SECOND_TIME):
        _done(engine, sql)


_ANSWERED = {
    "one row passes the condition": (
        f"{_ON} WHEN MATCHED AND s.v <> 'b' {_SET}",
        2,
        {1: "a", 2: "c"},
    ),
    "an earlier clause does nothing": (
        f"{_ON} WHEN MATCHED AND s.v = 'b' THEN DO NOTHING WHEN MATCHED {_SET}",
        2,
        {1: "a", 2: "c"},
    ),
    "nothing is done with a match": (f"{_ON} WHEN MATCHED THEN DO NOTHING", 0, {}),
    "no clause for a match": (f"{_ON} {_ADD}", 0, {}),
    "one source row writes each target row": (
        f"{_INTO} {_rows((3, 'z'))} AS s(id, v) ON t.id <= s.id WHEN MATCHED {_SET}",
        3,
        {1: "z", 2: "z", 3: "z"},
    ),
    "no source row": (
        f"{_INTO} (SELECT * FROM {_TWO} AS r(id, v) WHERE r.id > 9) AS s ON t.id = s.id "
        f"WHEN MATCHED {_SET}",
        0,
        {},
    ),
    "a source column by no relation's name": (
        f"{_INTO} {_rows((1, 'a'))} AS s(num, v) ON t.id = s.num WHEN MATCHED {_SET} "
        "WHEN NOT MATCHED AND num > 0 THEN INSERT (id, region) VALUES (num, v)",
        1,
        {1: "a"},
    ),
    "a query in a clause": (
        f"{_ON} WHEN MATCHED AND s.v = (SELECT min(r.v) FROM {_TWO} AS r(id, v) "
        f"WHERE r.id = s.id) {_SET}",
        2,
        {1: "a", 2: "c"},
    ),
    "a query in a clause over a join": (
        f"{_INTO} {_JOIN} = s.id) ON t.id = b.id WHEN "
        f"MATCHED AND s.v = (SELECT min(s.v) FROM {_TWO} AS s(id, v) WHERE s.id = b.id) {_SET}",
        1,
        {2: "c"},
    ),
}


@pytest.mark.parametrize("sql, count, regions", list(_ANSWERED.values()), ids=list(_ANSWERED))
def test_a_row_one_source_row_writes_is_written(engine, sql, count, regions):
    after = [(i, name, ssn, regions.get(i, was)) for i, name, ssn, was in _BEFORE]
    assert _done(engine, sql) == (count, after)


def test_source_rows_that_match_nothing_are_each_inserted(engine):
    sql = (
        f"{_INTO} {_rows((7, 'a'), (7, 'b'), (1, 'c'))} AS s(id, v) ON t.id = s.id "
        f"WHEN MATCHED {_SET} {_ADD}"
    )
    count, after = _done(engine, sql)
    assert count == 3
    assert [r[3] for r in after if r[0] == 7] == ["a", "b"]


def test_a_joins_columns_are_inserted_by_no_relations_name(engine):
    sql = (
        f"{_INTO} ((SELECT * FROM {_rows((2, 'a'), (4, 'd'))} AS r(num, v)) AS s JOIN hr.badge AS b "
        "ON b.id = s.num) "
        "ON t.id = b.id WHEN MATCHED THEN UPDATE SET region = b.code "
        "WHEN NOT MATCHED AND v = 'd' THEN INSERT (id, region) VALUES (num, v)"
    )
    count, after = _done(engine, sql)
    assert (count, after[1], after[3]) == (2, (2, "s2", "x2", "b2"), (4, None, None, "d"))


def test_the_source_rows_the_role_reads_alone_are_counted(engine):
    sql = f"{_INTO} hr.badge AS b ON t.id = 1 WHEN MATCHED THEN UPDATE SET region = b.code"
    with pytest.raises(Refused, match=_SECOND_TIME):
        _done(engine, sql)
    count, after = _done(engine, sql, rules={2: "id = 3"})
    assert (count, after) == (1, [(1, "s1", "x1", "b3"), *_BEFORE[1:]])


def _duck(target: str = "id INTEGER, v INTEGER") -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(f"CREATE SCHEMA a; CREATE SCHEMA b; CREATE TABLE a.t ({target})")
    con.execute("CREATE TABLE b.t (id INTEGER, v INTEGER)")
    return con


_BY_ID = "MERGE INTO a.t USING b.t ON a.t.id = b.t.id WHEN MATCHED THEN UPDATE SET v = b.t.v"


def _sent(sql: str) -> str:
    return transpile(sql, "duckdb", generated=False)


def test_a_source_that_has_the_targets_name_is_read_as_itself():
    con = _duck()
    con.execute("INSERT INTO a.t VALUES (1, 0), (2, 0); INSERT INTO b.t VALUES (1, 5)")
    assert con.execute(_sent(_BY_ID)).fetchall() == [(1,)]
    assert con.execute("FROM a.t ORDER BY id").fetchall() == [(1, 5), (2, 0)]
    con.execute("INSERT INTO b.t VALUES (1, 6)")
    with pytest.raises(duckdb.Error, match=_SECOND_TIME):
        con.execute(_sent(_BY_ID))


def test_a_targets_own_rowid_column_is_not_taken_for_its_rows():
    con = _duck("id INTEGER, v INTEGER, rowid INTEGER")
    con.execute(
        "INSERT INTO a.t VALUES (1, 0, 7), (2, 0, 7); INSERT INTO b.t VALUES (1, 5), (2, 6)"
    )
    assert con.execute(_sent(_BY_ID)).fetchall() == [(2,)]
    assert con.execute("FROM a.t ORDER BY id").fetchall() == [(1, 5, 7), (2, 6, 7)]


def test_rows_no_source_row_matches_are_still_deleted():
    con = _duck()
    con.execute("INSERT INTO a.t VALUES (1, 0), (2, 0); INSERT INTO b.t VALUES (1, 5)")
    sent = _sent(f"{_BY_ID} WHEN NOT MATCHED BY SOURCE THEN DELETE")
    assert con.execute(sent).fetchall() == [(2,)]
    assert con.execute("FROM a.t").fetchall() == [(1, 5)]


def test_a_refused_merge_leaves_its_transaction_as_it_was_and_has_postgresqls_state():
    con = _duck()
    con.execute("INSERT INTO a.t VALUES (1, 0), (2, 0); INSERT INTO b.t VALUES (1, 5), (1, 6)")
    sql = f"{_BY_ID} WHEN NOT MATCHED THEN INSERT (id, v) VALUES (b.t.id, b.t.v)"
    con.execute("INSERT INTO b.t VALUES (9, 9)")
    with pytest.raises(duckdb.Error) as refused:
        con.execute(_sent(sql))
    raised = from_engine(refused.value)
    assert raised is not None and (raised.sqlstate, str(raised)) == ("21000", _SECOND_TIME)
    assert con.execute("FROM a.t ORDER BY id").fetchall() == [(1, 0), (2, 0)]


def test_the_values_a_merge_binds_are_bound_as_they_were():
    con = _duck()
    con.execute("INSERT INTO a.t VALUES (1, 0), (2, 0); INSERT INTO b.t VALUES (1, 5), (1, 6)")
    sent = _sent(
        "MERGE INTO a.t USING b.t ON a.t.id = b.t.id + $1 WHEN MATCHED AND b.t.v <> $2 "
        "THEN UPDATE SET v = b.t.v + $3"
    )
    assert con.execute(sent, [1, 6, 10]).fetchall() == [(1,)]
    assert con.execute("FROM a.t ORDER BY id").fetchall() == [(1, 0), (2, 15)]
    with pytest.raises(duckdb.Error, match=_SECOND_TIME):
        con.execute(sent, [1, 0, 10])


async def test_the_client_is_told_postgresqls_error(tmp_path):
    """Through the source's driver, as a role's write runs it."""
    from provisa.executor.drivers.duckdb_driver import DuckDBDriver
    from provisa.security.source_errors import source_errors
    from provisa.transpiler.bind_style import DOLLAR
    from provisa.transpiler.transpile import Lowered, lowered

    path = tmp_path / "shop.duckdb"
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE SCHEMA a; CREATE SCHEMA b; CREATE TABLE a.t (id INTEGER, v INTEGER)")
        con.execute("CREATE TABLE b.t (id INTEGER, v INTEGER); INSERT INTO a.t VALUES (1, 0)")
        con.execute("INSERT INTO b.t VALUES (1, 5), (1, 6)")
    statement = Lowered(lowered(_BY_ID, "duckdb", generated=False), "duckdb").bound(DOLLAR, [])
    driver = DuckDBDriver()
    await driver.connect("", 0, str(path), "", "")
    try:
        with pytest.raises(duckdb.Error) as told, source_errors(statement, of_a_role=True):
            await driver.execute(statement)
    finally:
        await driver.close()
    assert (getattr(told.value, "sqlstate"), str(told.value)) == ("21000", _SECOND_TIME)
    with duckdb.connect(str(path), read_only=True) as con:
        assert con.execute("FROM a.t").fetchall() == [(1, 0)]


async def test_a_merge_reports_the_rows_it_wrote_as_its_count(tmp_path):
    """As an UPDATE does: not as the one-row ``Count`` result DuckDB answers it with."""
    from provisa.executor.drivers.duckdb_driver import DuckDBDriver
    from provisa.transpiler.bind_style import DOLLAR
    from provisa.transpiler.transpile import Lowered, lowered

    path = tmp_path / "shop.duckdb"
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE SCHEMA a; CREATE SCHEMA b; CREATE TABLE a.t (id INTEGER, v INTEGER)")
        con.execute("CREATE TABLE b.t (id INTEGER, v INTEGER); INSERT INTO a.t VALUES (1, 0)")
        con.execute("INSERT INTO a.t VALUES (2, 0); INSERT INTO b.t VALUES (1, 5), (2, 6)")
    statement = Lowered(lowered(_BY_ID, "duckdb", generated=False), "duckdb").bound(DOLLAR, [])
    driver = DuckDBDriver()
    await driver.connect("", 0, str(path), "", "")
    try:
        written = await driver.execute(statement)
    finally:
        await driver.close()
    assert (written.rowcount, written.rows, written.column_names) == (2, [], [])


@pytest.mark.parametrize(
    "sql",
    [
        "MERGE INTO a.t USING b.t AS s ON t.id = s.id WHEN NOT MATCHED THEN INSERT (id) VALUES (1)",
        "MERGE INTO a.t USING b.t AS s ON t.id = s.id WHEN MATCHED THEN DO NOTHING",
        "UPDATE a.t SET v = 1",
    ],
)
def test_a_statement_that_writes_no_matched_row_is_sent_as_before(sql):
    tree = sqlglot.parse_one(sql, read="postgres")
    assert once_per_row(tree.copy()) == tree
