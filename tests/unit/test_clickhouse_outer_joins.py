# Copyright (c) 2026 Kenneth Stott
# Canary: d18b6f3e-0a47-4c92-b5e8-94c7f1062ea5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An outer join on ClickHouse reads PostgreSQL's rows (embedded ClickHouse), in a statement and in
a row rule's subquery; and which statements a ClickHouse source is sent ``join_use_nulls`` with."""

# Requirements: REQ-912, REQ-986, REQ-2167

import asyncio
from contextlib import closing

import clickhouse_connect
import pyarrow as pa
import pytest

import provisa.api.app as app_mod
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.executor.drivers.clickhouse import ClickHouseDriver
from provisa.federation.clickhouse_outer_joins import SETTING
from provisa.federation.clickhouse_runtime import TYPED_PARAMETERS, ClickHouseFederationRuntime
from provisa.pgwire import _pipeline
from provisa.transpiler.function_macros import RowRefused
from provisa.transpiler.transpile import transpile
from tests.bound_statements import bound
from tests.unit import test_governed_relation_source_name as source

# s.trips holds 1, 2, 3, 5 and s.zones 1 a, 2 b, 4 d, 5 b.
_SEED = [
    "DROP DATABASE IF EXISTS s",
    "CREATE DATABASE s",
    "CREATE TABLE s.trips (id Int32, fare Int32) ENGINE = Memory",
    "INSERT INTO s.trips VALUES (1, 10), (2, 20), (3, 30), (5, 2)",
    "CREATE TABLE s.zones (id Int32, name String) ENGINE = Memory",
    "INSERT INTO s.zones VALUES (1, 'a'), (2, 'b'), (4, 'd'), (5, 'b')",
]
_NONE = "(SELECT id FROM s.zones WHERE id > 99) AS n"
_ONE = "(SELECT id FROM s.zones WHERE id = 4) AS n"
_MISSED = "s.zones AS z LEFT JOIN s.zones AS y ON y.id = z.id AND y.name = 'zz'"


@pytest.fixture
def engine():
    with closing(ClickHouseFederationRuntime.embedded()) as runtime:
        for statement in _SEED:
            runtime._backend.command(statement)
        yield runtime
        runtime._backend.command("DROP DATABASE s")


def _rows(engine, sql: str) -> list[tuple]:
    statement = bound(sql, style=TYPED_PARAMETERS, dialect="clickhouse")
    return [tuple(row) for row in engine.run_sync(statement).rows]


#: Each statement and PostgreSQL's answer.
_ANSWERS = {
    f"SELECT w.id FROM {_NONE}, s.trips AS t RIGHT JOIN s.zones AS w ON w.id = t.id": [],
    f"SELECT w.id FROM {_NONE}, s.trips AS t FULL JOIN s.zones AS w ON w.id = t.id": [],
    f"SELECT count(*) FROM {_NONE}, s.trips AS t RIGHT JOIN s.zones AS w ON w.id = t.id": [(0,)],
    f"SELECT n.id, t.id, w.id FROM {_ONE}, s.trips AS t RIGHT JOIN s.zones AS w ON w.id = t.id "
    "ORDER BY w.id": [(4, 1, 1), (4, 2, 2), (4, None, 4), (4, 5, 5)],
    f"SELECT n.id, t.id, w.id FROM {_ONE}, s.trips AS t FULL JOIN s.zones AS w ON w.id = t.id "
    "ORDER BY COALESCE(w.id, t.id)": [(4, 1, 1), (4, 2, 2), (4, 3, None), (4, None, 4), (4, 5, 5)],
    # The columns of * in the statement's order.
    f"SELECT * FROM {_ONE}, s.trips AS t RIGHT JOIN s.zones AS w ON w.id = t.id ORDER BY w.id": [
        (4, 1, 10, 1, "a"),
        (4, 2, 20, 2, "b"),
        (4, None, None, 4, "d"),
        (4, 5, 2, 5, "b"),
    ],
    # The item is one of three, and another holds a left join of its own.
    f"SELECT n.id, w.id, m.id, k.name FROM {_ONE}, s.trips AS t RIGHT JOIN s.zones AS w "
    "ON w.id = t.id, s.zones AS m LEFT JOIN s.zones AS k ON k.id = m.id AND k.name = 'a' "
    "WHERE m.id < 3 AND w.id = 4 ORDER BY m.id": [(4, 4, 1, "a"), (4, 4, 2, None)],
    # The first item's, and a cross join's: as ClickHouse reads them.
    f"SELECT w.id FROM s.trips AS t RIGHT JOIN s.zones AS w ON w.id = t.id, {_NONE}": [],
    "SELECT w.id, m.id FROM s.trips AS t RIGHT JOIN s.zones AS w ON w.id = t.id, s.zones AS m "
    "WHERE w.id = 4 AND m.id < 3 ORDER BY m.id": [(4, 1), (4, 2)],
    "SELECT w.id, m.id FROM s.trips AS t RIGHT JOIN s.zones AS w ON w.id = t.id "
    "CROSS JOIN s.zones AS m WHERE w.id = 4 AND m.id < 3 ORDER BY m.id": [(4, 1), (4, 2)],
    f"SELECT w.id FROM {_NONE} CROSS JOIN s.trips AS t RIGHT JOIN s.zones AS w ON w.id = t.id "
    "ORDER BY w.id": [(1,), (2,), (4,), (5,)],
    f"SELECT z.id FROM {_MISSED} WHERE y.name IS NOT NULL": [],
    f"SELECT z.id FROM {_MISSED} WHERE y.id IS NOT NULL": [],
    f"SELECT z.id FROM {_MISSED} WHERE y.id IS NULL ORDER BY z.id": [(1,), (2,), (4,), (5,)],
}


@pytest.mark.parametrize("sql", _ANSWERS)
def test_a_statement_answers_postgresqls_rows(engine, sql):
    assert _rows(engine, sql) == _ANSWERS[sql]


#: Each row rule of s.trips and the trips PostgreSQL shows under it.
_RULES = {
    f"id IN (SELECT w.id FROM {_NONE}, s.trips t RIGHT JOIN s.zones w ON w.id = t.id)": [],
    f"id IN (SELECT w.id FROM {_NONE}, s.trips t FULL JOIN s.zones w ON w.id = t.id)": [],
    "NOT EXISTS (SELECT 1 FROM (SELECT id FROM s.zones WHERE id > 99) n, s.trips t "
    "RIGHT JOIN s.zones w ON w.id = t.id)": [(1,), (2,), (3,), (5,)],
    f"id IN (SELECT z.id FROM {_MISSED} WHERE y.name IS NOT NULL)": [],
    f"id IN (SELECT z.id FROM {_MISSED} WHERE y.id IS NOT NULL)": [],
    f"id IN (SELECT z.id FROM {_MISSED} WHERE y.id IS NULL)": [(1,), (2,), (5,)],
}


@pytest.mark.parametrize("rule", _RULES)
def test_a_row_rule_keeps_postgresqls_rows(monkeypatch, engine, rule):
    monkeypatch.setattr(app_mod, "state", source._served(rule, None), raising=False)
    governed = asyncio.run(_pipeline.govern_statement("SELECT id FROM s.trips", "analyst"))
    physical = lowered_to_physical(governed.tree.copy(), governed.ctx)
    lowered = transpile(physical, "clickhouse", generated=False)
    rows, _ = engine._backend.query(lowered)
    assert sorted(rows) == _RULES[rule]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a.id FROM s.trips AS a RIGHT JOIN s.zones AS b ON b.id = a.id, "
        "s.trips AS c FULL JOIN s.zones AS d ON d.id = c.id",
        f"SELECT * FROM {_NONE}, s.trips AS t RIGHT JOIN s.zones AS w USING (id)",
    ],
)
def test_a_list_clickhouse_cannot_be_told_is_refused_by_name(sql):
    with pytest.raises(RowRefused, match="RIGHT or FULL JOIN"):
        transpile(sql, "clickhouse", generated=False)


class _Client:
    """clickhouse-connect's client of a server, answering a UUID column and what it is."""

    server_version = "26.8.46.6"
    server_settings: dict = {}

    def __init__(self) -> None:
        self.sent: list[tuple[bool, dict]] = []

    def create_query_context(self, query=None, parameters=None, **_kw):
        from clickhouse_connect.driver.query import QueryContext

        return QueryContext(query=query or "", parameters=parameters)

    def query_arrow(self, sql, parameters=None, settings=None, use_strings=None):
        described = sql.startswith("DESCRIBE")
        self.sent.append((described, dict(settings or {})))
        if described:
            return pa.table({"type": ["Nullable(UUID)"]})
        return pa.table({"u": pa.array([None], pa.binary(16))})

    def close(self) -> None:
        pass


@pytest.mark.parametrize(
    ("sql", "sent"),
    [
        ("SELECT y.u FROM z LEFT JOIN y ON y.id = z.id", True),
        ("SELECT u FROM z WHERE id IN (SELECT y.id FROM z FULL JOIN y ON y.id = z.id)", True),
        ("SELECT y.u FROM z JOIN y ON y.id = z.id", False),
        ("SELECT u FROM own_view", False),
    ],
)
def test_a_source_is_sent_the_setting_with_an_outer_join_alone(monkeypatch, sql, sent):
    client = _Client()
    monkeypatch.setattr(clickhouse_connect, "get_client", lambda **_k: client)
    driver = ClickHouseDriver()
    asyncio.run(driver.connect("h", 8123, "default", "u", "p", max_pool=1))
    statement = bound(sql, style=ClickHouseDriver.bind_style, dialect="clickhouse")
    asyncio.run(driver.execute(statement))
    # The read and the description of its types alike, or a type said is not the value read.
    assert [(described, SETTING in settings) for described, settings in client.sent] == [
        (False, sent),
        (True, sent),
    ]
