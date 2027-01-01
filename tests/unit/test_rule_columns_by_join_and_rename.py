# Copyright (c) 2026 Kenneth Stott
# Canary: 5c4ce746-b83d-4033-a1ff-d401ee60e217
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which columns a row rule reads where it does not name each as a column (REQ-2188, REQ-2171): one
a join matches by name, and one a derived table or a CTE hands on under another name."""

# Requirements: REQ-039, REQ-2171, REQ-2188

from __future__ import annotations

import pytest

from provisa.compiler.write_admission import WriteNotAdmitted
from provisa.transpiler.native_subtype import SubtypeOperationRefused
from tests.unit import test_governed_relation_source_name as source
from tests.unit import test_rule_column_lists as rules

#: The fares the rules exclude, by a column of the trips' own name.
_FARES = [("fare", "integer"), ("label", "varchar")]
_WRITTEN_DUCKDB = """
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, secret INT, fare INT, note VARCHAR);
INSERT INTO s.trips VALUES (1, 99, 10, 'a'), (2, 0, 20, 'b');
CREATE TABLE s.zones(fare INT, label VARCHAR);
INSERT INTO s.zones VALUES (20, 'dear');
"""
_USING = [
    "id NOT IN (SELECT t.id FROM s.trips t JOIN s.zones z USING (fare))",
    "id NOT IN (SELECT t.id FROM s.zones z JOIN s.trips t USING (FARE))",
    'id NOT IN (SELECT t.id FROM s.trips t LEFT JOIN s.zones z USING ("fare")'
    " WHERE z.label IS NOT NULL)",
    "id NOT IN (SELECT t.i FROM s.trips AS t(i, fare) JOIN s.zones z USING (fare))",
    "id NOT IN (WITH w AS (SELECT * FROM s.trips) SELECT w.id FROM w JOIN s.zones z USING (fare))",
    "NOT EXISTS (SELECT 1 FROM s.trips t JOIN s.zones z USING (fare) WHERE t.id = trips.id)",
]
_NATURAL = [
    "id NOT IN (SELECT t.id FROM s.trips t NATURAL JOIN s.zones z)",
    "id NOT IN (SELECT t.id FROM s.zones z NATURAL JOIN s.trips t)",
    "id NOT IN (SELECT x.id FROM (SELECT * FROM s.trips) AS x NATURAL JOIN s.zones z)",
    "id NOT IN (WITH w AS (SELECT * FROM s.trips) SELECT w.id FROM w NATURAL JOIN s.zones z)",
]
#: A NATURAL join of relations that are not the rule's table.
_NATURAL_OF_OTHERS = [
    "id NOT IN (SELECT 2 FROM s.zones z NATURAL JOIN (SELECT label FROM s.zones) AS y)",
]


@pytest.fixture(autouse=True)
def _fares(monkeypatch):
    monkeypatch.setattr(rules, "_ZONES", _FARES)
    monkeypatch.setattr(rules, "_WRITTEN_DUCKDB", _WRITTEN_DUCKDB)


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["20", "11"])
@pytest.mark.parametrize("rule", [*_USING, *_NATURAL])
async def test_an_update_of_a_column_a_join_matches_by_name_is_refused(monkeypatch, rule, value):
    with pytest.raises(WriteNotAdmitted):
        await rules._written(monkeypatch, rule, f"UPDATE s.trips SET fare = {value} WHERE id > 0")


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", [*_USING, *_NATURAL_OF_OTHERS])
async def test_an_update_of_a_column_no_join_matches_is_bounded_by_the_rule(monkeypatch, rule):
    left = await rules._written(monkeypatch, rule, "UPDATE s.trips SET note = 'x' WHERE id > 0")
    assert left == [(1, 10, "x"), (2, 20, "b")]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", [*_USING, *_NATURAL, *_NATURAL_OF_OTHERS])
async def test_a_delete_is_bounded_by_the_rule(monkeypatch, rule):
    left = await rules._written(monkeypatch, rule, "DELETE FROM s.trips WHERE id > 0")
    assert left == [(2, 20, "b")]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _NATURAL)
async def test_a_natural_join_matches_what_the_model_may_not_register(monkeypatch, rule):
    """The table joined may hold a ``note`` nobody registered, which the join matches too."""
    with pytest.raises(WriteNotAdmitted):
        await rules._written(monkeypatch, rule, "UPDATE s.trips SET note = 'x' WHERE id > 0")


# --- an address under another name --------------------------------------------------------------

_ADDRESS_DUCKDB = """
INSTALL inet; LOAD inet;
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, ip VARCHAR);
INSERT INTO s.trips VALUES (1, '9.0.0.1'), (2, '10.0.0.1');
"""
#: Each keeps trip 1: as text '10.0.0.1' is before '9.0.0.5', as an address it is after.
_RENAMED = [
    "id NOT IN (SELECT x.a FROM (SELECT t.id AS a, t.ip AS b FROM s.trips t) AS x"
    " WHERE x.b > '9.0.0.5')",
    "id NOT IN (SELECT a FROM (SELECT t.id AS a, t.ip AS b FROM s.trips t) AS x"
    " WHERE b > '9.0.0.5')",
    "id NOT IN (SELECT x.id FROM (SELECT id, ip FROM s.trips) AS x WHERE x.ip > '9.0.0.5')",
    "id NOT IN (SELECT x.a FROM (SELECT id, ip FROM s.trips) AS x(a, b) WHERE x.b > '9.0.0.5')",
    "id NOT IN (SELECT x.a FROM (SELECT * FROM s.trips) AS x(a, b) WHERE x.b > '9.0.0.5')",
    "id NOT IN (WITH w AS (SELECT id AS a, ip AS b FROM s.trips)"
    " SELECT w.a FROM w WHERE w.b > '9.0.0.5')",
    "id NOT IN (WITH w(a, b) AS (SELECT id, ip FROM s.trips)"
    " SELECT w.a FROM w WHERE w.b BETWEEN '9.0.0.5' AND '11.0.0.0')",
    "id NOT IN (SELECT y.c FROM (SELECT x.a AS c, x.b AS d FROM"
    " (SELECT id AS a, ip AS b FROM s.trips) AS x) AS y WHERE y.d > '9.0.0.5')",
    "id NOT IN (SELECT x.a FROM (SELECT id AS a, ip AS b FROM s.trips"
    " UNION ALL SELECT id, ip FROM s.trips) AS x WHERE x.b > '9.0.0.5')",
    "id IN (SELECT x.a FROM (SELECT id AS a, ip AS b FROM s.trips) AS x ORDER BY x.b LIMIT 1)",
    "id IN (SELECT q.a FROM (SELECT x.a, x.b AS c FROM (SELECT id AS a, ip AS b FROM s.trips) AS x"
    " ORDER BY 2 LIMIT 1) AS q)",
    "NOT EXISTS (SELECT 1 FROM (SELECT 1 AS one) AS x WHERE trips.ip > '9.0.0.5')",
    "NOT EXISTS (SELECT 1 FROM (SELECT id AS a, ip AS b FROM s.trips) AS x"
    " WHERE x.a = trips.id AND x.b > '9.0.0.5')",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("dialect", ["trino", "snowflake", "clickhouse"])
@pytest.mark.parametrize("rule", _RENAMED)
async def test_a_renamed_address_is_not_compared_as_text(monkeypatch, dialect, rule):
    physical = await rules._physical(monkeypatch, rule, rules._ADDRESS, rules._ADDRESS_FACTS)
    with pytest.raises(SubtypeOperationRefused):
        source._written(physical, dialect)


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _RENAMED)
async def test_a_renamed_address_is_compared_as_an_address(monkeypatch, rule):
    physical = await rules._physical(monkeypatch, rule, rules._ADDRESS, rules._ADDRESS_FACTS)
    assert rules._duckdb(physical, _ADDRESS_DUCKDB) == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize("ip", ["ip", "x.b"])
@pytest.mark.parametrize(
    ("test", "ids"),
    [
        ("BETWEEN '9.0.0.5' AND '11.0.0.0'", [2]),
        ("NOT BETWEEN '9.0.0.5' AND '11.0.0.0'", [1]),
        ("BETWEEN '11.0.0.0' AND '9.0.0.5'", []),
        ("BETWEEN SYMMETRIC '11.0.0.0' AND '9.0.0.5'", [2]),
    ],
)
async def test_an_address_is_between_two(monkeypatch, ip, test, ids):
    rule = f"id IN (SELECT x.a FROM (SELECT id AS a, ip AS b FROM s.trips) AS x WHERE x.b {test})"
    if ip == "ip":
        rule = f"ip {test}"
    physical = await rules._physical(monkeypatch, rule, rules._ADDRESS, rules._ADDRESS_FACTS)
    assert rules._duckdb(physical, _ADDRESS_DUCKDB) == ids


@pytest.mark.asyncio
@pytest.mark.parametrize("ip", ["ip", "x.b"])
@pytest.mark.parametrize(
    ("test", "ids"),
    [
        ("> '9.0.0.5'", [2]),
        ("<> '9.0.0.1'", [2]),
        ("NOT IN ('9.0.0.1')", [2]),
        ("NOT BETWEEN '9.0.0.5' AND '11.0.0.0'", [1]),
        ("IS DISTINCT FROM '9.0.0.1'", [2, 3]),
    ],
)
async def test_no_address_compares_as_null(monkeypatch, ip, test, ids):
    rule = f"id IN (SELECT x.a FROM (SELECT id AS a, ip AS b FROM s.trips) AS x WHERE x.b {test})"
    if ip == "ip":
        rule = f"ip {test}"
    physical = await rules._physical(monkeypatch, rule, rules._ADDRESS, rules._ADDRESS_FACTS)
    ddl = _ADDRESS_DUCKDB + "INSERT INTO s.trips VALUES (3, NULL);"
    assert rules._duckdb(physical, ddl) == ids


@pytest.mark.asyncio
@pytest.mark.parametrize("dialect", ["trino", "snowflake", "clickhouse"])
async def test_an_address_handed_on_and_not_compared_is_no_refusal(monkeypatch, dialect):
    rule = "id IN (SELECT x.a FROM (SELECT id AS a, ip AS b FROM s.trips) AS x WHERE x.a = 1)"
    physical = await rules._physical(monkeypatch, rule, rules._ADDRESS, rules._ADDRESS_FACTS)
    assert "ip" in source._written(physical, dialect)


_SOUGHT = (
    "id {test} (SELECT x.a FROM (SELECT id AS a, ip AS b FROM s.trips) AS x WHERE x.b {sought})"
)
_ELEMENTS = [("NOT IN", "= ANY(ARRAY['10.0.0.1/32'])"), ("IN", "<> ALL(ARRAY['10.0.0.1/32'])")]


@pytest.mark.asyncio
@pytest.mark.parametrize("dialect", ["duckdb", "clickhouse"])
async def test_a_renamed_address_is_sought_among_addresses(monkeypatch, dialect):
    """One column may hold two texts of one address, so a rule does not match it by its text."""
    rule = _SOUGHT.format(test="IN", sought="IN (SELECT ip FROM s.trips WHERE id = 1)")
    physical = await rules._physical(monkeypatch, rule, rules._ADDRESS, rules._ADDRESS_FACTS)
    if dialect == "duckdb":
        assert rules._duckdb(physical, _ADDRESS_DUCKDB) == [1]
    else:
        with pytest.raises(SubtypeOperationRefused):
            source._written(physical, dialect)


@pytest.mark.asyncio
@pytest.mark.parametrize("direct", [True, False])
@pytest.mark.parametrize(("test", "sought"), _ELEMENTS)
async def test_an_address_is_sought_among_written_ones(monkeypatch, direct, test, sought):
    rule = f"ip {sought}" if direct else _SOUGHT.format(test=test, sought=sought)
    physical = await rules._physical(monkeypatch, rule, rules._ADDRESS, rules._ADDRESS_FACTS)
    kept = [2] if direct and "ANY" in sought else [1]
    assert rules._duckdb(physical, _ADDRESS_DUCKDB) == kept
    assert "ARRAY['10.0.0.1/32'] AS INET[]" in source._written(physical, "postgres")


@pytest.mark.asyncio
@pytest.mark.parametrize("dialect", ["trino", "snowflake", "clickhouse"])
@pytest.mark.parametrize(("test", "sought"), _ELEMENTS)
async def test_a_renamed_address_is_not_sought_as_text(monkeypatch, dialect, test, sought):
    rule = _SOUGHT.format(test=test, sought=sought)
    physical = await rules._physical(monkeypatch, rule, rules._ADDRESS, rules._ADDRESS_FACTS)
    with pytest.raises(SubtypeOperationRefused):
        source._written(physical, dialect)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("order", "ids"),
    [
        ("ip DESC", [3, 2, 1]),
        ("ip", [1, 2, 3]),
        ("ip DESC NULLS LAST", [2, 1, 3]),
        ("ip NULLS FIRST", [3, 1, 2]),
    ],
)
async def test_no_address_sorts_where_postgresql_sorts_it(monkeypatch, order, ids):
    sql = f"SELECT id FROM s.trips ORDER BY {order}"
    physical = await rules._physical(
        monkeypatch, "id > 0", rules._ADDRESS, rules._ADDRESS_FACTS, sql
    )
    ddl = _ADDRESS_DUCKDB + "INSERT INTO s.trips VALUES (3, NULL);"
    assert rules._duckdb(physical, ddl) == ids
