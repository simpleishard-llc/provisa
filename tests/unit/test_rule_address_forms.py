# Copyright (c) 2026 Kenneth Stott
# Canary: f69f1b2c-3e7a-457a-b7dc-fb2daebc1075
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The forms a row rule or a statement compares and sorts an address in, each run on DuckDB, and
refused by name where the engine has no address (REQ-2171, REQ-039). A MAC address is one."""

# Requirements: REQ-039, REQ-2171

from __future__ import annotations

import psycopg
import pytest

from provisa.transpiler.native_subtype import SubtypeOperationRefused
from tests.unit import test_governed_relation_source_name as source
from tests.unit import test_rule_address_handed_on as handed
from tests.unit import test_rule_column_lists as rules

#: Trips 1 '9.0.0.1', 2 '10.0.0.1' and 3 with none.
_FORMS = [
    # by a range, which DuckDB takes for a BETWEEN
    ("ip >= '9.0.0.5' AND ip <= '11.0.0.0'", [2]),
    ("NOT (ip >= '9.0.0.5' AND ip <= '11.0.0.0')", [1]),
    ("ip <= '10.0.0.1/32' AND ip >= '9.0.0.1'", [1, 2]),
    ("(ip >= '9.0.0.5') IS NULL", [3]),
    # among rows
    ("ip IN (SELECT ip FROM s.trips WHERE id = 2)", [2]),
    ("ip NOT IN (SELECT ip FROM s.trips WHERE id = 2)", [1]),
    # among the elements of an array's text
    ("ip = ANY('{10.0.0.1/32}')", [2]),
    ("ip = ANY('{10.0.0.1/32,NULL}'::inet[])", [2]),
    ("ip <> ALL('{9.0.0.1/32}')", [2]),
    ("ip <> ALL('{9.0.0.1/32,NULL}')", []),
    # by a query of one value
    ("(SELECT u.ip FROM s.trips u WHERE u.id = trips.id) > '9.0.0.5'", [2]),
    ("id IN (SELECT t.id FROM s.trips t WHERE"
     " (SELECT u.ip FROM s.trips u WHERE u.id = t.id) > '9.0.0.5')", [2]),
    # by the order of a set operation, or of a query in parentheses
    ("id IN (SELECT x.id FROM (SELECT id, ip FROM s.trips WHERE id < 3 UNION"
     " SELECT id, ip FROM s.trips WHERE id < 3 ORDER BY ip LIMIT 1) x)", [1]),
    ("id IN (SELECT x.id FROM (SELECT id, ip FROM s.trips WHERE id < 3 UNION"
     " SELECT id, ip FROM s.trips WHERE id < 3 ORDER BY 2 DESC, id LIMIT 1) x)", [2]),
    ("id IN (SELECT x.id FROM ((SELECT id, ip FROM s.trips WHERE id < 3)"
     " ORDER BY ip LIMIT 1) x)", [1]),
]  # fmt: skip


@pytest.mark.asyncio
@pytest.mark.parametrize(("rule", "ids"), _FORMS)
async def test_each_form_compares_addresses(monkeypatch, rule, ids):
    assert handed._saved(monkeypatch, rule, handed._NAMED, rules._ADDRESS_FACTS) is None
    physical = await handed._physical(monkeypatch, rule)
    assert rules._duckdb(physical.copy(), handed._DUCKDB_NAMED) == ids
    assert source._written(physical.copy(), "postgres")
    for dialect in handed._OTHERS:
        with pytest.raises(SubtypeOperationRefused):
            source._written(physical.copy(), dialect)


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["ip", "2"])
async def test_a_clients_set_operation_is_sorted_by_the_address(monkeypatch, key):
    sql = (
        "SELECT id, ip FROM s.trips WHERE id = 1 UNION ALL"
        f" SELECT id, ip FROM s.trips WHERE id = 2 ORDER BY {key} LIMIT 1"
    )
    physical = await handed._physical(monkeypatch, "id > 0", sql=sql)
    assert rules._duckdb(physical.copy(), handed._DUCKDB) == [1]
    for dialect in handed._OTHERS:
        with pytest.raises(SubtypeOperationRefused):
            source._written(physical.copy(), dialect)


# --- a MAC address ------------------------------------------------------------------------------

_MAC_FACTS = {"subtype_columns": {("s", "trips"): {"ip": "macaddr"}}}
_MAC_ROWS = "(1, '08:00:2b:01:02:03'), (2, '08:00:2b:01:02:04'), (3, NULL)"
_MAC_DUCKDB = handed._DUCKDB_NAMED.replace(handed._ROWS, _MAC_ROWS)
_MAC_CLICKHOUSE = [
    "SET join_use_nulls = 1",
    "CREATE TABLE s.trips(id Int32, ip Nullable(String)) ENGINE = Memory",
    f"INSERT INTO s.trips VALUES {_MAC_ROWS}",
]
_X = handed._X
#: Each written in a spelling of its own, which is no text of a row.
_MACS = [
    ("ip <> '08002B-010203'", [2]),
    (f"id NOT IN (SELECT x.a FROM {_X} WHERE x.b = '08002B-010203')", [2, 3]),
    (f"id IN (SELECT x.a FROM {_X} WHERE x.b > '0800.2b01.0203')", [2]),
    (f"id IN (SELECT x.a FROM {_X} WHERE b BETWEEN '0800.2b01.0204' AND '08002b:010209')", [2]),
    (f"id IN (WITH w AS (SELECT * FROM {_X}) SELECT w.a FROM w WHERE w.b IN ('08002B010204'))",
     [2]),
    ("id IN (SELECT x.id FROM (SELECT id, COALESCE(ip, '08002B010209') AS b FROM s.trips) x"
     " WHERE x.b > '08002B010203')", [2, 3]),
    ("ip = ANY(ARRAY['08002B010204'])", [2]),
    ("ip NOT IN (SELECT ip FROM s.trips WHERE id = 1)", [2]),
    (f"id IN (SELECT x.a FROM {_X} WHERE x.b IN (SELECT ip FROM s.trips WHERE id = 1))", [1]),
]  # fmt: skip


@pytest.mark.asyncio
@pytest.mark.parametrize(("rule", "ids"), _MACS)
async def test_a_mac_address_is_compared_as_one_however_it_is_handed_on(monkeypatch, rule, ids):
    assert handed._saved(monkeypatch, rule, handed._NAMED, _MAC_FACTS) is None
    physical = await handed._physical(monkeypatch, rule, facts=_MAC_FACTS)
    assert rules._duckdb(physical.copy(), _MAC_DUCKDB) == ids
    assert rules._clickhouse(physical.copy(), _MAC_CLICKHOUSE) == ids
    for dialect in ("trino", "snowflake", "postgres"):
        assert source._written(physical.copy(), dialect)


@pytest.mark.parametrize(
    "rule",
    [
        "id NOT IN (SELECT t.id FROM s.trips t JOIN s.trips u USING (ip) WHERE u.id = 1)",
        "(id, ip) NOT IN ((1, '08002B010203'))",
        "ip = '9.0.0.1'::inet",
    ],
)
def test_the_save_refuses_a_mac_address_matched_by_its_text(monkeypatch, rule):
    refused = handed._saved(monkeypatch, rule, handed._NAMED, _MAC_FACTS)
    assert refused is not None and "a macaddr" in refused


@pytest.mark.asyncio
async def test_a_client_sorts_by_the_greatest_mac_address(monkeypatch):
    sql = "SELECT max(ip) AS top FROM s.trips GROUP BY id ORDER BY max(ip) DESC NULLS LAST"
    physical = await handed._physical(monkeypatch, "id > 0", facts=_MAC_FACTS, sql=sql)
    rows = ["08:00:2b:01:02:04", "08:00:2b:01:02:03", None]
    with rules.duckdb.connect() as con:
        con.execute(_MAC_DUCKDB)
        answered = con.execute(source._written(physical, "duckdb")).fetchall()
    assert [row[0] for row in answered] == rows


@pytest.mark.parametrize("dialect", ["duckdb", "trino", "clickhouse"])
@pytest.mark.asyncio
async def test_a_rule_by_the_greatest_text_of_a_mac_address_is_refused(monkeypatch, dialect):
    rule = "EXISTS (SELECT 1 FROM s.trips HAVING max(ip) > '08002B010203')"
    physical = await handed._physical(monkeypatch, rule, facts=_MAC_FACTS)
    with pytest.raises(SubtypeOperationRefused):
        source._written(physical, dialect)


#: Each is a MAC address made of others. Trips 1 and 2 are of one manufacturer, 3 has none and 4 is
#: of another.
_MADE_ROWS = {
    "macaddr": f"{_MAC_ROWS}, (4, '0a:00:2b:01:02:03')",
    "macaddr8": "(1, '08:00:2b:ff:fe:01:02:03'), (2, '08:00:2b:ff:fe:01:02:04'), (3, NULL),"
    " (4, '0a:00:2b:ff:fe:01:02:03')",
}
_MADE_OF_MACS = [
    ("macaddr", "trunc(ip) = '08:00:2b:00:00:00'", [1, 2]),
    ("macaddr", "trunc(ip) <> '08002B-000000'", [4]),
    ("macaddr", "trunc(ip) IN ('0a:00:2b:00:00:00')", [4]),
    ("macaddr", "ip & 'ff:ff:ff:00:00:00' = '08:00:2b:00:00:00'", [1, 2]),
    ("macaddr", "(ip & 'ff:ff:ff:00:00:00'::macaddr) = trunc(ip)", [1, 2, 4]),
    ("macaddr", "ip | '00:00:00:ff:ff:ff' = '08:00:2b:ff:ff:ff'", [1, 2]),
    ("macaddr", "id IN (SELECT t.id FROM s.trips t WHERE trunc(t.ip) > '08:00:2b:00:00:00')", [4]),
    ("macaddr8", "trunc(ip) = '08:00:2b:00:00:00:00:00'", [1, 2]),
    ("macaddr8", "macaddr8_set7bit(ip) = '0a:00:2b:ff:fe:01:02:03'", [1, 4]),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("subtype", "rule", "ids"), _MADE_OF_MACS)
async def test_a_mac_address_made_of_others_is_one(
    monkeypatch, embedded_postgres, subtype, rule, ids
):
    facts = {"subtype_columns": {("s", "trips"): {"ip": subtype}}}
    assert handed._saved(monkeypatch, rule, handed._NAMED, facts) is None
    physical = await handed._physical(monkeypatch, rule, facts=facts)
    rows = _MADE_ROWS[subtype]
    with psycopg.connect(embedded_postgres.dsn()) as con:
        con.execute("CREATE SCHEMA s")
        con.execute(f"CREATE TABLE s.trips(id INT, ip {subtype})")
        con.execute(f"INSERT INTO s.trips VALUES {rows}")
        answered = con.execute(source._written(physical.copy(), "postgres")).fetchall()
        con.rollback()
    assert sorted(row[0] for row in answered) == ids
    # DuckDB and ClickHouse have one of these functions, and answer as PostgreSQL does; each of the
    # others they refuse, and take no text for the address made.
    clickhouse = [statement.replace(_MAC_ROWS, rows) for statement in _MAC_CLICKHOUSE]
    for run, ddl in (
        (rules._duckdb, _MAC_DUCKDB.replace(_MAC_ROWS, rows)),
        (rules._clickhouse, clickhouse),
    ):
        if "set7bit" in rule:
            assert run(physical.copy(), ddl) == ids
            continue
        with pytest.raises((SubtypeOperationRefused, rules.duckdb.Error, RuntimeError)):
            run(physical.copy(), ddl)


@pytest.mark.parametrize(
    "rule",
    ["ip & name = '08:00:2b:00:00:00'", "~ip = 'f7:ff:d4:fe:fd:fc'", "trunc(ip) = '9.0.0.1'::inet"],
)
def test_a_mac_address_beside_what_is_none_is_refused_by_the_save(monkeypatch, rule):
    rule = f"EXISTS (SELECT 1 FROM s.trips t, s.zones z WHERE {rule.replace('ip', 't.ip')})"
    assert handed._saved(monkeypatch, rule, handed._NAMED, _MAC_FACTS) is not None
