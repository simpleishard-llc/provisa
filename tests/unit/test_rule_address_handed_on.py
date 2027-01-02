# Copyright (c) 2026 Kenneth Stott
# Canary: 8d0a6f0e-5b0d-4c53-9e1c-2f7f4a1f6c35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a name in a row rule is where it may be an address (REQ-2171, REQ-039): it is an address
however it is handed on, or it is none, or the rule is refused, saved and applied alike."""

# Requirements: REQ-039, REQ-1676, REQ-2171, REQ-2188

from __future__ import annotations

import pytest

from provisa.compiler.rls import RuleNameUnanswered
from provisa.compiler.rls_validate import validate_rls_predicate
from provisa.pgwire import _pipeline
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.transpiler.native_subtype import SubtypeOperationRefused
from tests.unit import test_governed_relation_source_name as source
from tests.unit import test_rule_column_lists as rules
from tests.unit.test_rule_qualifier_forms import PLAIN_NAMING

_TRIPS = [("id", "integer"), ("ip", "varchar")]
_NAMED = [("id", "integer"), ("name", "varchar")]
#: Trip 2's address is after '9.0.0.5' and before it as text; trip 3 has none.
_ROWS = "(1, '9.0.0.1'), (2, '10.0.0.1'), (3, NULL)"
_DUCKDB = f"""
INSTALL inet; LOAD inet;
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, ip VARCHAR);
INSERT INTO s.trips VALUES {_ROWS};
"""
_DUCKDB_NAMED = (
    _DUCKDB
    + "CREATE TABLE s.zones(id INT, name VARCHAR);"
    + "INSERT INTO s.zones VALUES (1, '9.0.0.1'), (2, '10.0.0.1');"
)
_CLICKHOUSE = [
    "CREATE TABLE s.trips(id Int32, ip Nullable(String)) ENGINE = Memory",
    f"INSERT INTO s.trips VALUES {_ROWS}",
]
#: Zones with a network of its own: cidr, whose text has the mask.
_NETS = [("id", "integer"), ("ip", "varchar")]
_NETS_FACTS = {"subtype_columns": {("s", "trips"): {"ip": "inet"}, ("s", "zones"): {"ip": "cidr"}}}
_DUCKDB_NETS = (
    _DUCKDB
    + "CREATE TABLE s.zones(id INT, ip VARCHAR);"
    + "INSERT INTO s.zones VALUES (2, '10.0.0.1/32'), (7, '9.9.9.9/32'), (3, NULL);"
)
_OTHERS = ["trino", "snowflake", "clickhouse"]
_X = "(SELECT id AS a, ip AS b FROM s.trips) AS x"

#: Each keeps trips 1 and 3.
_HANDED_ON = [
    # of a query around it, past a registered table that has no such column
    "id NOT IN (SELECT t.id FROM s.trips t WHERE EXISTS"
    " (SELECT 1 FROM s.zones z WHERE z.id = 1 AND ip > '9.0.0.5'))",
    f"id NOT IN (SELECT x.a FROM {_X} WHERE EXISTS"
    " (SELECT 1 FROM s.zones z WHERE z.id = 1 AND b > '9.0.0.5'))",
    f"id NOT IN (SELECT x.a FROM {_X} WHERE EXISTS"
    " (SELECT 1 FROM s.zones z WHERE z.id = 1 AND b IN ('10.0.0.1/32')))",
    # by LATERAL
    "id NOT IN (SELECT t.id FROM s.trips t, LATERAL (SELECT t.ip AS b) AS x WHERE x.b > '9.0.0.5')",
    "id NOT IN (SELECT t.id FROM s.trips t CROSS JOIN LATERAL (SELECT ip AS b) AS x"
    " WHERE b > '9.0.0.5')",
    # by an aliased join group
    "id NOT IN (SELECT j.id FROM (s.trips t JOIN s.zones z USING (id)) AS j WHERE j.ip > '9.0.0.5')",
    # by a value that is one of several
    "id NOT IN (SELECT x.id FROM (SELECT id, COALESCE(ip, '1.1.1.1') AS b FROM s.trips) x"
    " WHERE x.b > '9.0.0.5')",
    "id NOT IN (SELECT t.id FROM s.trips t WHERE COALESCE(t.ip, '1.1.1.1') > '9.0.0.5')",
    "id NOT IN (SELECT x.a FROM (SELECT id AS a, ip AS b FROM s.trips"
    " UNION ALL SELECT 9, '1.1.1.1') x WHERE x.b > '9.0.0.5')",
    # by a cast
    "id NOT IN (SELECT x.id FROM (SELECT id, ip::inet AS b FROM s.trips) x WHERE x.b > '9.0.0.5')",
    "id NOT IN (SELECT x.id FROM (SELECT id, name::inet AS b FROM s.zones) x"
    " WHERE x.b > '9.0.0.5')",
    # sought from the other side
    f"id NOT IN (SELECT x.a FROM {_X} WHERE '10.0.0.1/32' IN (x.b))",
    f"id NOT IN (SELECT x.a FROM {_X} WHERE x.b IN (SELECT COALESCE(ip, '1.1.1.1/32')"
    " FROM s.trips WHERE id = 2))",
    f"id NOT IN (SELECT x.a FROM {_X} WHERE x.b = ANY(ARRAY['10.0.0.1/32'::inet]))",
]


async def _physical(monkeypatch, rule, zones=None, facts=None, sql=rules._READ):
    monkeypatch.setattr(rules, "_ZONES", zones or _NAMED)
    return await rules._physical(monkeypatch, rule, _TRIPS, facts or rules._ADDRESS_FACTS, sql)


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _HANDED_ON)
async def test_an_address_handed_on_is_compared_as_one(monkeypatch, rule):
    physical = await _physical(monkeypatch, rule)
    assert rules._duckdb(physical, _DUCKDB_NAMED) == [1, 3]


@pytest.mark.asyncio
@pytest.mark.parametrize("dialect", _OTHERS)
@pytest.mark.parametrize("rule", _HANDED_ON)
async def test_an_address_handed_on_is_not_compared_as_text(monkeypatch, dialect, rule):
    physical = await _physical(monkeypatch, rule)
    with pytest.raises(SubtypeOperationRefused):
        source._written(physical, dialect)


@pytest.mark.asyncio
async def test_a_nearer_tables_own_column_is_read_before_an_address_around_it(monkeypatch):
    """``ip`` of the zones is a name, no address, and is compared as the text it is."""
    rule = (
        "id IN (SELECT t.id FROM s.trips t WHERE EXISTS"
        " (SELECT 1 FROM s.zones z WHERE z.id = t.id AND ip > '9.0.0.0'))"
    )
    physical = await _physical(monkeypatch, rule, _NETS)
    named = (
        "CREATE TABLE s.zones(id INT, ip VARCHAR);INSERT INTO s.zones VALUES (1, 'a'), (2, '1');"
    )
    assert rules._duckdb(physical, _DUCKDB + named) == [1]


#: The greatest or the least of addresses is not that of their texts. On DuckDB neither is known.
_EXTREME = [
    "'9.0.0.5' < (SELECT max(ip) FROM s.trips)",
    "EXISTS (SELECT 1 FROM (SELECT max(ip) AS b FROM s.trips) x WHERE x.b > '9.0.0.5')",
    "EXISTS (SELECT 1 FROM (SELECT min(ip) AS b FROM s.trips) x WHERE x.b = '9.0.0.1/32')",
    "EXISTS (SELECT 1 FROM s.trips HAVING max(ip) > '9.0.0.5')",
    "id IN (SELECT id FROM s.trips GROUP BY id ORDER BY max(ip) DESC LIMIT 1)",
    "id IN (SELECT x.id FROM (SELECT id, max(ip) AS b FROM s.trips GROUP BY id) x"
    " ORDER BY b DESC LIMIT 1)",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("dialect", [*_OTHERS, "duckdb"])
@pytest.mark.parametrize("rule", _EXTREME)
async def test_the_greatest_text_is_not_the_greatest_address(monkeypatch, dialect, rule):
    physical = await _physical(monkeypatch, rule)
    with pytest.raises(SubtypeOperationRefused):
        source._written(physical, dialect)


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _EXTREME)
async def test_postgresql_takes_the_greatest_address(monkeypatch, rule):
    text = source._written(await _physical(monkeypatch, rule), "postgres").upper()
    assert "MAX(CAST(" in text or "MIN(CAST(" in text


#: Rules that compare what is not known to be an address, and joins that match one by its text.
_UNTOLD = [
    "id NOT IN (SELECT x.a FROM (SELECT id AS a, ip AS b FROM s.trips"
    " UNION ALL SELECT id, name FROM s.zones) x WHERE x.b > '9.0.0.5')",
    "id NOT IN (SELECT x.a FROM (SELECT id AS a, ip AS b FROM s.trips"
    " UNION ALL SELECT id, 'none' FROM s.zones) x WHERE x.b > '9.0.0.5')",
    "id NOT IN (SELECT x.id FROM (SELECT id, COALESCE(ip, name) AS b FROM s.trips"
    " JOIN s.zones z USING (id)) x WHERE x.b > '9.0.0.5')",
    "id NOT IN (SELECT x.id FROM (SELECT id, ip + 1 AS b FROM s.trips) x WHERE x.b > '9.0.0.5')",
    "NOT EXISTS (SELECT 1 FROM (SELECT max(ip) FROM s.trips) x WHERE x.max > '9.0.0.5')",
    "(id, ip) NOT IN ((1, '9.0.0.1/32'))",
    "NULLIF(ip, '9.0.0.1/32') IS NOT NULL",
    "CASE ip WHEN '9.0.0.1/32' THEN FALSE ELSE TRUE END",
    "id IN (SELECT id FROM s.zones WHERE name IN (SELECT ip FROM s.trips))",
    "id NOT IN (SELECT t.id FROM s.trips t JOIN (SELECT name AS ip FROM s.zones) u USING (ip))",
    "(ip, id) > ('9.0.0.5', 1)",
    # One column may hold two texts of one address, so it does not meet itself by name either.
    "id IN (SELECT t.id FROM s.trips t JOIN s.trips u USING (ip))",
    "id IN (SELECT t.id FROM s.trips t NATURAL JOIN s.trips u)",
    "EXISTS (SELECT t.ip FROM s.trips t WHERE t.id = trips.id"
    " INTERSECT SELECT u.ip FROM s.trips u WHERE u.id = 1)",
    "EXISTS (SELECT t.ip FROM s.trips t WHERE t.id = trips.id"
    " EXCEPT SELECT u.ip FROM s.trips u WHERE u.id = 1)",
]
_BY_NAME = [
    "id NOT IN (SELECT t.id FROM s.trips t JOIN s.zones z USING (ip))",
    "id NOT IN (SELECT t.id FROM s.trips t JOIN s.zones z USING (ip) WHERE ip > '9.0.0.5')",
    "id NOT IN (SELECT t.id FROM s.trips t NATURAL JOIN s.zones z)",
    "id NOT IN (SELECT t.id FROM s.zones z NATURAL JOIN s.trips t)",
    "id NOT IN (SELECT x.id FROM (SELECT id, ip FROM s.trips) x JOIN s.zones z USING (ip))",
    "id NOT IN (SELECT t.id FROM (s.trips t JOIN s.zones z USING (ip)))",
    "NOT EXISTS (SELECT t.ip FROM s.trips t WHERE t.id = trips.id"
    " INTERSECT SELECT z.ip FROM s.zones z)",
    "EXISTS (SELECT t.ip FROM s.trips t WHERE t.id = trips.id EXCEPT SELECT z.ip FROM s.zones z)",
]


def _saved(monkeypatch, rule, zones, facts):
    monkeypatch.setattr(rules, "_ZONES", zones)
    tables = rules._state(monkeypatch, rule, _TRIPS).tables
    for table in tables:
        held = facts["subtype_columns"].get(("s", table["table_name"]), {})
        for column in table["columns"]:
            column["subtype"] = held.get(column["column_name"])
    return validate_rls_predicate(rule, tables[:1], tables, naming=PLAIN_NAMING)


_REFUSED = [(rule, _NAMED, rules._ADDRESS_FACTS) for rule in _UNTOLD]
_REFUSED += [(rule, _NETS, _NETS_FACTS) for rule in _BY_NAME]


@pytest.mark.parametrize(("rule", "zones", "facts"), _REFUSED)
def test_the_save_refuses_what_cannot_be_told(monkeypatch, rule, zones, facts):
    refused = _saved(monkeypatch, rule, zones, facts)
    assert refused is not None and "an inet or a cidr" in refused


@pytest.mark.asyncio
@pytest.mark.parametrize(("rule", "zones", "facts"), _REFUSED)
async def test_the_read_refuses_what_cannot_be_told(monkeypatch, rule, zones, facts):
    with pytest.raises(RuleNameUnanswered):
        await _physical(monkeypatch, rule, zones, facts)


#: No address is compared: each is saved, and runs anywhere.
_PLAIN = [
    ("id IN (SELECT x.id FROM (SELECT id, count(ip) AS n FROM s.trips GROUP BY id) x"
     " WHERE x.n = 1)", [1, 2]),
    ("id IN (SELECT x.id FROM (SELECT id, length(ip) AS n FROM s.trips) x WHERE x.n > 7)", [2]),
    ("id IN (SELECT x.id FROM (SELECT id, ip::text AS t FROM s.trips) x WHERE x.t = '9.0.0.1')",
     [1]),
    ("1 < (SELECT sum(CASE WHEN ip IS NULL THEN 0 ELSE 1 END) FROM s.trips)", [1, 2, 3]),
    ("id IN (SELECT t.id FROM s.trips t JOIN s.zones z USING (id) WHERE z.name > 'a' OR id = 1)",
     [1]),
]  # fmt: skip


#: One registered column of addresses compared with itself.
_WITH_ITSELF = [
    (f"id IN (SELECT x.a FROM {_X} JOIN {_X.replace('AS x', 'AS y')} ON x.b = y.b)", [1, 2]),
    (f"id IN (SELECT x.a FROM {_X} WHERE x.b IN (SELECT ip FROM s.trips WHERE id = 1))", [1]),
]


def test_the_save_reads_a_stored_name_in_any_letter_case(monkeypatch):
    """A stored name is read in any letter case, as where the rule is applied."""
    rule = "NULLIF(ip, '9.0.0.1/32') IS NOT NULL"
    tables = rules._state(monkeypatch, rule, _TRIPS).tables
    column = next(c for c in tables[0]["columns"] if c["column_name"] == "ip")
    column |= {"column_name": "Ip", "subtype": "inet"}
    refused = validate_rls_predicate(rule, tables[:1], tables, naming=PLAIN_NAMING)
    assert refused is not None and "an inet or a cidr" in refused


@pytest.mark.parametrize(
    "rule", [*_HANDED_ON, *_EXTREME, *(r for r, _ in [*_PLAIN, *_WITH_ITSELF])]
)
def test_the_save_takes_what_is_told(monkeypatch, rule):
    assert _saved(monkeypatch, rule, _NAMED, rules._ADDRESS_FACTS) is None


def test_the_save_reads_a_written_list_joined_by_a_column_of_its_own(monkeypatch):
    rule = "id IN (SELECT v.a FROM ((VALUES (1, TRUE)) AS v(a, b) JOIN s.zones z ON v.b))"
    assert _saved(monkeypatch, rule, _NAMED, rules._ADDRESS_FACTS) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("rule", "ids"), _PLAIN)
async def test_what_is_no_comparison_of_addresses_runs_as_it_is(monkeypatch, rule, ids):
    physical = await _physical(monkeypatch, rule)
    assert rules._duckdb(physical.copy(), _DUCKDB_NAMED) == ids
    clickhouse = [
        *_CLICKHOUSE,
        "CREATE TABLE s.zones(id Int32, name String) ENGINE = Memory",
        "INSERT INTO s.zones VALUES (1, '9.0.0.1'), (2, '10.0.0.1')",
    ]
    assert rules._clickhouse(physical.copy(), clickhouse) == ids
    for dialect in ("trino", "snowflake"):
        assert source._written(physical.copy(), dialect)


@pytest.mark.asyncio
@pytest.mark.parametrize(("rule", "ids"), _WITH_ITSELF)
async def test_a_rule_does_not_match_a_column_with_itself_by_text(monkeypatch, rule, ids):
    physical = await _physical(monkeypatch, rule)
    assert rules._duckdb(physical.copy(), _DUCKDB_NAMED) == ids
    for dialect in _OTHERS:
        with pytest.raises(SubtypeOperationRefused):
            source._written(physical.copy(), dialect)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rule",
    [
        "ip NOT IN (SELECT t.ip FROM s.trips t WHERE t.id = 1)",
        "NOT EXISTS (SELECT 1 FROM s.trips t WHERE t.id = 1 AND t.ip = trips.ip)",
        "id NOT IN (SELECT t.id FROM s.trips t JOIN s.trips u ON t.ip = u.ip WHERE u.id = 1)",
        "id NOT IN (SELECT t.id FROM s.trips t"
        " WHERE t.ip IN (SELECT u.ip FROM s.trips u WHERE u.id = 1))",
    ],
)
async def test_one_column_may_hold_two_texts_of_one_address(monkeypatch, rule):
    """Trips 1 and 2 have one address, each in a text of its own, as its source wrote it."""
    rows = "(1, '2001:db8::1'), (2, '2001:DB8:0:0::1'), (3, '9.0.0.1')"
    physical = await _physical(monkeypatch, rule)
    assert rules._duckdb(physical.copy(), _DUCKDB.replace(_ROWS, rows)) == [3]
    for dialect in _OTHERS:
        with pytest.raises(SubtypeOperationRefused):
            source._written(physical.copy(), dialect)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rule",
    [
        "id NOT IN (SELECT t.id FROM s.trips t JOIN s.zones z ON t.ip = z.ip)",
        "id NOT IN (SELECT t.id FROM s.trips t WHERE t.ip IN (SELECT z.ip FROM s.zones z))",
        f"id NOT IN (SELECT x.a FROM {_X} WHERE x.b IN (SELECT ip FROM s.zones))",
        f"id NOT IN (SELECT x.a FROM {_X} WHERE x.b = ANY(SELECT ip FROM s.zones))",
    ],
)
async def test_an_address_is_matched_with_a_network(monkeypatch, rule):
    physical = await _physical(monkeypatch, rule, _NETS, _NETS_FACTS)
    assert rules._duckdb(physical.copy(), _DUCKDB_NETS) == [1, 3]
    for dialect in _OTHERS:
        with pytest.raises(SubtypeOperationRefused):
            source._written(physical.copy(), dialect)


@pytest.mark.asyncio
async def test_two_columns_of_a_rule_are_not_matched_by_their_text(monkeypatch):
    """A landing writes a host's mask or leaves it out, by its source."""
    facts = {"subtype_columns": {("s", "trips"): {"ip": "inet"}, ("s", "zones"): {"ip": "inet"}}}
    rule = f"id NOT IN (SELECT x.a FROM {_X} WHERE x.b IN (SELECT ip FROM s.zones))"
    physical = await _physical(monkeypatch, rule, _NETS, facts)
    assert rules._duckdb(physical.copy(), _DUCKDB_NETS) == [1, 3]
    for dialect in _OTHERS:
        with pytest.raises(SubtypeOperationRefused):
            source._written(physical.copy(), dialect)


@pytest.mark.asyncio
@pytest.mark.parametrize("direct", [True, False])
@pytest.mark.parametrize(("test", "ids"), [("= ANY", [2]), ("<> ALL", [7])])
async def test_a_network_is_sought_among_written_ones(monkeypatch, direct, test, ids):
    sought = f"{test}(ARRAY['10.0.0.1/32'])"
    rule = (
        f"ip {sought}"
        if direct
        else f"id IN (SELECT x.a FROM (SELECT id AS a, ip AS b FROM s.trips) x WHERE x.b {sought})"
    )
    facts = {"subtype_columns": {("s", "trips"): {"ip": "cidr"}}}
    physical = await _physical(monkeypatch, rule, facts=facts)
    ddl = _DUCKDB.replace(_ROWS, "(2, '10.0.0.1/32'), (7, '9.9.9.9/32'), (3, NULL)")
    assert rules._duckdb(physical.copy(), ddl) == ids
    assert "ARRAY['10.0.0.1/32'] AS CIDR[])" in source._written(physical, "postgres")


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _HANDED_ON[:2])
async def test_a_delete_takes_only_the_rows_the_rule_keeps(monkeypatch, rule):
    monkeypatch.setattr(rules, "_ZONES", _NAMED)
    monkeypatch.setattr(
        rules, "_WRITTEN", [("id", "integer"), ("fare", "integer"), ("note", "varchar")]
    )
    trips = [("id", "integer"), ("ip", "varchar")]
    state = rules._state(monkeypatch, rule, trips, rules._ADDRESS_FACTS)
    state.roles["analyst"]["capabilities"].append("write")
    table = state.tables[0]
    table |= {"write_ops": ["delete"], "write_returns_rows": False, "write_refused_forms": []}
    table["columns"][0]["is_primary_key"] = True
    table["write_grants"] = [
        {"role": "analyst", "operation": "delete", "columns": ["id", "ip"], "presets": []}
    ]
    state.contexts["analyst"].pk_columns = {1: ["id"]}
    governed = await _pipeline.govern_statement("DELETE FROM s.trips WHERE id > 0", "analyst")
    text = source._written(lowered_to_physical(governed.tree.copy(), governed.ctx), "duckdb")
    with rules.duckdb.connect() as con:
        con.execute(_DUCKDB_NAMED)
        con.execute(text)
        assert con.execute("SELECT id FROM s.trips").fetchall() == [(2,)]


@pytest.mark.asyncio
@pytest.mark.parametrize("test", ["x.b > z.name", "z.name < x.b"])
async def test_an_address_beside_a_text_column_is_compared_as_an_address(monkeypatch, test):
    """Trip 2's address is after zone 1's, and before it as text."""
    rule = (
        "id NOT IN (SELECT t.id FROM s.trips t JOIN (SELECT id, ip AS b FROM s.trips) x"
        f" ON x.id = t.id WHERE EXISTS (SELECT 1 FROM s.zones z WHERE {test}))"
    )
    assert _saved(monkeypatch, rule, _NAMED, rules._ADDRESS_FACTS) is None
    physical = await _physical(monkeypatch, rule)
    assert rules._duckdb(physical.copy(), _DUCKDB_NAMED) == [1, 3]
    for dialect in _OTHERS:
        with pytest.raises(SubtypeOperationRefused):
            source._written(physical.copy(), dialect)


_NOT_AMONG = [
    "ip NOT IN (SELECT ip FROM s.trips WHERE id <> 2)",
    "NOT (id = 1 OR ip IN (SELECT ip FROM s.trips WHERE id <> 2))",
    "ip <> ALL(SELECT ip FROM s.trips WHERE id <> 2)",
    f"id IN (SELECT x.a FROM {_X} WHERE x.b NOT IN (SELECT ip FROM s.trips WHERE id <> 2))",
    "(ip IN (SELECT ip FROM s.trips WHERE id <> 2)) IS NOT NULL AND id = 2",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _NOT_AMONG)
async def test_an_address_not_found_beside_a_null_is_not_known_to_be_missing(monkeypatch, rule):
    """ClickHouse says it is missing, and would keep the row; no engine but DuckDB and PostgreSQL
    looks for the address itself."""
    physical = await _physical(monkeypatch, rule)
    assert rules._duckdb(physical.copy(), _DUCKDB_NAMED) == []
    for dialect in _OTHERS:
        with pytest.raises(SubtypeOperationRefused):
            source._written(physical.copy(), dialect)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rule",
    [
        "ip IN (SELECT t.ip FROM s.trips t WHERE t.id = trips.id AND t.id = 1)",
        f"id IN (SELECT x.a FROM {_X} WHERE x.b IN (SELECT t.ip FROM s.trips t"
        " WHERE t.id = x.a AND x.a = 1))",
    ],
)
async def test_an_address_is_sought_among_the_rows_of_its_own_row(monkeypatch, rule):
    physical = await _physical(monkeypatch, rule)
    assert rules._duckdb(physical, _DUCKDB_NAMED) == [1]


#: A client's statement: one registered column is equal to itself where their texts are.
_CLIENT = [
    "SELECT t.id FROM s.trips t JOIN s.trips u ON t.ip = u.ip ORDER BY 1",
    "SELECT x.id FROM (SELECT id, ip FROM s.trips) x JOIN (SELECT id, ip FROM s.trips) y"
    " ON x.ip = y.ip ORDER BY 1",
    "SELECT id FROM s.trips WHERE ip IN (SELECT ip FROM s.trips) ORDER BY id",
    "SELECT id FROM s.trips WHERE ip = ANY(SELECT ip FROM s.trips) ORDER BY id",
    "SELECT t.id FROM s.trips t JOIN s.trips u USING (ip) ORDER BY 1",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("sql", _CLIENT)
async def test_a_client_matches_a_column_of_addresses_with_itself(monkeypatch, sql):
    physical = await _physical(monkeypatch, "id > 0", sql=sql)
    assert rules._duckdb(physical.copy(), _DUCKDB) == [1, 2]
    assert rules._clickhouse(physical.copy(), _CLICKHOUSE) == [1, 2]
    for dialect in ("trino", "snowflake"):
        assert source._written(physical.copy(), dialect)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sql", "ids"),
    [
        ("SELECT t.id FROM s.trips t JOIN (VALUES (1), (2)) AS v(a) ON t.id = v.a ORDER BY 1", [1, 2]),
        ("SELECT t.id FROM s.trips t JOIN (VALUES (1), (2)) AS v(a) ON t.id = a ORDER BY 1", [1, 2]),
        ("SELECT t.id FROM s.trips t, (VALUES (2)) AS v(a) WHERE t.id = v.a AND t.ip = '10.0.0.1'",
         [2]),
        ("WITH v(a) AS (VALUES (1), (2)) SELECT t.id FROM s.trips t JOIN v ON t.id = v.a ORDER BY 1",
         [1, 2]),
        ("SELECT t.id FROM s.trips t, unnest(ARRAY[1, 2]) AS v(a) WHERE t.id = v.a ORDER BY 1",
         [1, 2]),
    ],
)  # fmt: skip
async def test_a_client_reads_a_written_list_beside_addresses(monkeypatch, sql, ids):
    physical = await _physical(monkeypatch, "id > 0", sql=sql)
    assert rules._duckdb(physical, _DUCKDB) == ids


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT t.id FROM s.trips t JOIN s.zones z ON t.ip = z.ip ORDER BY 1",
        "SELECT id FROM s.trips WHERE ip IN (SELECT ip FROM s.zones) ORDER BY id",
    ],
)
async def test_a_client_matches_two_columns_of_addresses_by_the_address(monkeypatch, sql):
    """'10.0.0.1' of one source is '10.0.0.1/32' of the other."""
    facts = {"subtype_columns": {("s", "trips"): {"ip": "inet"}, ("s", "zones"): {"ip": "inet"}}}
    physical = await _physical(monkeypatch, "id > 0", _NETS, facts, sql)
    assert rules._duckdb(physical.copy(), _DUCKDB_NETS) == [2]
    for dialect in _OTHERS:
        with pytest.raises(SubtypeOperationRefused):
            source._written(physical.copy(), dialect)


@pytest.mark.asyncio
@pytest.mark.parametrize("dialect", _OTHERS)
@pytest.mark.parametrize("test", ["= '9.0.0.1'", "IN ('9.0.0.1')", "> '9.0.0.1'"])
async def test_a_clients_written_address_is_not_compared_as_text(monkeypatch, dialect, test):
    """The text a person writes an address in need not be the canonical one."""
    physical = await _physical(monkeypatch, "id > 0", sql=f"SELECT id FROM s.trips WHERE ip {test}")
    with pytest.raises(SubtypeOperationRefused):
        source._written(physical, dialect)
