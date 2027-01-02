# Copyright (c) 2026 Kenneth Stott
# Canary: b0c17f23-1add-44f1-82dd-d4cd69364267
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An address a write supplies is compared with the role's row rule as an address (REQ-2171,
REQ-2074): as text, '10.0.0.1' comes before '9.0.0.5' and is not '10.0.0.1/32'. Each write goes
through the pipeline's governance and lowering and is run on DuckDB."""

# Requirements: REQ-039, REQ-2074, REQ-2171, REQ-2188

from __future__ import annotations

from dataclasses import replace

import duckdb
import pytest
from sqlglot import parse_one

from provisa.compiler.rls import as_rule
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.compiler.write_admission import WriteNotAdmitted, admit_rows, admit_write
from provisa.pgwire import _pipeline
from provisa.pgwire.governed_plan import role_governance
from tests.unit import test_governed_relation_source_name as source
from tests.unit import test_rule_column_lists as rules

_TRIPS = [("id", "integer"), ("ip", "varchar"), ("net", "varchar"), ("mac", "varchar")]
_SUBTYPES = {"ip": "inet", "net": "cidr", "mac": "macaddr"}
_DUCKDB = """
INSTALL inet; LOAD inet;
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, ip VARCHAR, net VARCHAR, mac VARCHAR);
INSERT INTO s.trips VALUES (1, '9.0.0.1', '9.0.0.0/8', '08:00:2b:01:02:03');
"""


def _state(monkeypatch, rule: str):
    facts = {"subtype_columns": {("s", "trips"): _SUBTYPES}}
    state = rules._state(monkeypatch, rule, _TRIPS, facts)
    state.roles["analyst"]["capabilities"].append("write")
    trips = state.tables[0]
    trips |= {
        "write_ops": ["delete", "insert", "update"],
        "write_returns_rows": False,
        "write_refused_forms": [],
        "write_grants": [
            {
                "role": "analyst",
                "operation": op,
                "columns": [name for name, _ in _TRIPS],
                "presets": [],
            }
            for op in ("delete", "insert", "update")
        ],
    }
    for column in trips["columns"]:
        column["subtype"] = _SUBTYPES.get(column["column_name"])
    trips["columns"][0]["is_primary_key"] = True
    state.contexts["analyst"].pk_columns = {1: ["id"]}
    return state


async def _written(monkeypatch, rule: str, sql: str, column: str = "ip", **bound) -> list[tuple]:
    """The ids and the values of ``column`` left on DuckDB by ``sql``, of a role holding ``rule``."""
    _state(monkeypatch, rule)
    governed = await _pipeline.govern_statement(sql, "analyst", **bound)
    text = source._written(lowered_to_physical(governed.tree.copy(), governed.ctx), "duckdb")
    with duckdb.connect() as con:
        con.execute(_DUCKDB)
        con.execute(text)
        return con.execute(f"SELECT id, {column} FROM s.trips ORDER BY id").fetchall()


#: A rule, the column it reads, a value it does not admit and one it does. As text, each of the
#: first is admitted.
_COMPARED = [
    ("ip < '9.0.0.5'", "ip", "10.0.0.1", "9.0.0.2"),
    ("'9.0.0.5' > ip", "ip", "10.0.0.1", "9.0.0.2"),
    ("ip <= '9.0.0.5'", "ip", "10.0.0.1", "9.0.0.5/32"),
    ("NOT ip >= '9.0.0.5'", "ip", "10.0.0.1", "9.0.0.2"),
    ("NOT ip > '9.0.0.5'", "ip", "10.0.0.1", "9.0.0.2"),
    ("ip BETWEEN '1.0.0.0' AND '9.0.0.5'", "ip", "10.0.0.1", "9.0.0.2"),
    ("ip NOT BETWEEN '9.0.0.5' AND '11.0.0.0'", "ip", "10.0.0.1", "9.0.0.2"),
    ("ip <> '10.0.0.1'", "ip", "10.0.0.1/32", "9.0.0.2"),
    ("ip NOT IN ('10.0.0.1/32', '10.0.0.2')", "ip", "10.0.0.1", "9.0.0.2"),
    ("ip <> ALL(ARRAY['10.0.0.1/32'])", "ip", "10.0.0.1", None),
    ("ip <> '2001:db8::1'", "ip", "2001:DB8:0:0::1", "2001:db8::2"),
    ("ip < '::'", "ip", "::1", "9.0.0.2"),
    ("coalesce(ip, '1.1.1.1') < '9.0.0.5'", "ip", "10.0.0.1", "9.0.0.2"),
    ("ip::inet < '9.0.0.5'::inet", "ip", "10.0.0.1", "9.0.0.2"),
    ("net < '9.0.0.0/16'", "net", "10.0.0.0/8", "9.0.0.0/8"),
    ("mac <> '08:00:2b:01:02:03'", "mac", "08002B-010203", "08:00:2b:01:02:04"),
    ("id > 0 AND (ip < '9.0.0.5' OR ip IS NULL)", "ip", "10.0.0.1", "9.0.0.2"),
]
_REFUSED = [(rule, column, value) for rule, column, value, _ in _COMPARED]
_ADMITTED = [(rule, column, value) for rule, column, _, value in _COMPARED if value is not None]


@pytest.mark.asyncio
@pytest.mark.parametrize(("rule", "column", "value"), _REFUSED)
async def test_an_insert_of_an_address_outside_the_rule_is_refused(
    monkeypatch, rule, column, value
):
    with pytest.raises(WriteNotAdmitted):
        await _written(
            monkeypatch, rule, f"INSERT INTO s.trips (id, {column}) VALUES (2, '{value}')"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(("rule", "column", "value"), _REFUSED)
async def test_an_update_to_an_address_outside_the_rule_is_refused(
    monkeypatch, rule, column, value
):
    rule = rule.removeprefix("id > 0 AND ")  # an UPDATE that sets no id cannot answer for it
    with pytest.raises(WriteNotAdmitted):
        await _written(monkeypatch, rule, f"UPDATE s.trips SET {column} = '{value}' WHERE id = 1")


@pytest.mark.asyncio
@pytest.mark.parametrize(("rule", "column", "value"), _ADMITTED)
async def test_an_insert_of_an_address_within_the_rule_is_written(monkeypatch, rule, column, value):
    sql = f"INSERT INTO s.trips (id, {column}) VALUES (2, '{value}')"
    assert (2, value) in await _written(monkeypatch, rule, sql, column)


#: The row written is one the rule keeps before the write too.
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rule", "column", "value"),
    [
        ("ip < '9.0.0.5'", "ip", "9.0.0.2"),
        ("ip <> '10.0.0.1'", "ip", "10.0.0.9"),
        ("ip NOT IN ('10.0.0.1/32', '10.0.0.2')", "ip", "9.0.0.2"),
        ("net < '9.0.0.0/16'", "net", "8.0.0.0/8"),
        ("mac <> '08:00:2b:01:02:04'", "mac", "08:00:2b:01:02:05"),
    ],
)
async def test_an_update_to_an_address_within_the_rule_is_written(monkeypatch, rule, column, value):
    sql = f"UPDATE s.trips SET {column} = '{value}' WHERE id = 1"
    assert await _written(monkeypatch, rule, sql, column) == [(1, value)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rule",
    [
        "ip > '9.0.0.5'",
        "NOT ip > '9.0.0.5'",
        "ip <> '9.0.0.5'",
        "NOT ip IN ('9.0.0.5')",
        "ip NOT BETWEEN '9.0.0.5' AND '9.0.0.6'",
        "ip NOT IN ('9.0.0.5', NULL)",
    ],
)
async def test_no_address_passes_no_comparison(monkeypatch, rule):
    with pytest.raises(WriteNotAdmitted):
        await _written(monkeypatch, rule, "INSERT INTO s.trips (id, ip) VALUES (2, NULL)")


@pytest.mark.asyncio
async def test_an_address_tested_for_none_or_read_as_its_text_is_decided(monkeypatch):
    null = "INSERT INTO s.trips (id, ip) VALUES (2, NULL)"
    given = "INSERT INTO s.trips (id, ip) VALUES (2, '10.0.0.1')"
    assert (2, None) in await _written(monkeypatch, "ip IS NULL", null)
    assert (2, "10.0.0.1") in await _written(monkeypatch, "ip IS NOT NULL", given)
    assert (2, "10.0.0.1") in await _written(monkeypatch, "ip LIKE '10.%'", given)
    for rule in ("ip IS NULL", "ip LIKE '9.%'"):
        with pytest.raises(WriteNotAdmitted):
            await _written(monkeypatch, rule, given)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rule", "value"),
    [
        # no address, as PostgreSQL reads one
        ("ip <> '9.0.0.5'", "'none'"),
        ("ip <> '9.0.0.5'", "''"),
        ("ip <> '9.0.0.5'", "'10.0.0.1/255.0.0.0'"),
        ("ip <> '9.0.0.5'", "'fe80::1%eth0'"),
        ("ip <> '9.0.0.5'", "'010.0.0.1'"),
        ("ip <> '9.0.0.5'", "167772161"),
        ("net <> '9.0.0.0/8'", "'10.0.0.1/8'"),
        ("mac <> '08:00:2b:01:02:03'", "'08:00:2b:01:02'"),
        # a value of another length
        ("ip <> '9.0.0.5'", "'9.0.0.51'::varchar(7)"),
        # its text is not the one it is held in everywhere
        ("ip NOT LIKE '2001:db8%'", "'2001:DB8::1'"),
        ("ip LIKE '%/32'", "'10.0.0.1/32'"),
        # no operation known here
        ("ip << '10.0.0.0/8'", "'10.0.0.1'"),
        ("ip BETWEEN SYMMETRIC '11.0.0.0' AND '9.0.0.0'", "'10.0.0.1'"),
        ("NOT ip BETWEEN SYMMETRIC '11.0.0.0' AND '9.0.0.0'", "'10.0.0.1'"),
        ("CASE WHEN ip IS NULL THEN '1.1.1.1' ELSE ip END < '9.0.0.5'", "'10.0.0.1'"),
        ("greatest(ip, '1.1.1.1') < '9.0.0.5'", "'10.0.0.1'"),
    ],
)
async def test_what_is_not_read_as_an_address_is_refused(monkeypatch, rule, value):
    column = rule.removeprefix("NOT ").split(" ")[0]
    column = column if column in _SUBTYPES else "ip"
    with pytest.raises(WriteNotAdmitted):
        await _written(monkeypatch, rule, f"INSERT INTO s.trips (id, {column}) VALUES (2, {value})")


def _governance(monkeypatch, rule: str):
    state = _state(monkeypatch, rule)
    return role_governance(state, state.surfaces["analyst"], "analyst")


def test_a_load_of_an_address_outside_the_rule_is_refused(monkeypatch):
    gov = _governance(monkeypatch, "ip < '9.0.0.5'")
    admit_rows(gov, 1, "trips", ["id", "ip"], [[2, "9.0.0.2"]])
    with pytest.raises(WriteNotAdmitted):
        admit_rows(gov, 1, "trips", ["id", "ip"], [[2, "9.0.0.2"], [3, "10.0.0.1"]])


def test_an_address_of_the_session_is_compared_as_one(monkeypatch):
    gov = _governance(monkeypatch, "ip < current_setting('provisa.top')")
    admit_rows(gov, 1, "trips", ["id", "ip"], [[2, "9.0.0.2"]], {"top": "9.0.0.5"})
    with pytest.raises(WriteNotAdmitted):
        admit_rows(gov, 1, "trips", ["id", "ip"], [[2, "10.0.0.1"]], {"top": "9.0.0.5"})


@pytest.mark.parametrize(("top", "admitted"), [("9.0.0.5", False), ("11.0.0.0", True)])
def test_an_address_bound_or_preset_is_compared_as_one(monkeypatch, top, admitted):
    gov = _governance(monkeypatch, f"ip < '{top}'")
    bound = parse_one("INSERT INTO s.trips (id, ip) VALUES (2, $1)", read="postgres")
    preset = parse_one("INSERT INTO s.trips (id) VALUES (2)", read="postgres")
    grant = gov.write_grants[1]["insert"]
    presetting = {**grant, "presets": [{"column": "ip", "source": "literal", "value": "10.0.0.1"}]}
    for given, statement in ((grant, bound), (presetting, preset)):
        granted = replace(gov, write_grants={1: {"insert": given}})
        if admitted:
            admit_write(statement, granted, {}, ["10.0.0.1"])
        else:
            with pytest.raises(WriteNotAdmitted):
                admit_write(statement, granted, {}, ["10.0.0.1"])


def test_the_rule_is_read_however_it_spells_the_column(monkeypatch):
    gov = _governance(monkeypatch, "true")
    for spelled in ("IP < '9.0.0.5'", "trips.ip < '9.0.0.5'", "\"ip\" < '9.0.0.5'"):
        with pytest.raises(WriteNotAdmitted):
            ruled = replace(gov, rls_rules={1: as_rule(spelled)})
            admit_rows(ruled, 1, "trips", ["id", "ip"], [[2, "10.0.0.1"]])
