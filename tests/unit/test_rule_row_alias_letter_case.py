# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 3c7e1f0a-9b52-4d1e-8a6f-2e4b7d9c0f13
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A bare row name inside a rule's subquery, qualified with the alias the rule is applied under
(``rls._qualify_row_names``), is read of the row on DuckDB whatever letter case the client's
alias takes (REQ-039, REQ-263, REQ-1942).

DuckDB binds a relation name in any letter case, quoted or not, to the nearest scope holding it:
``"D"."FareAmt"`` inside a rule subquery reading ``... d`` is read of ``d`` where ``d`` gives the
column. On the change-log route the alias is the client's own (``stage2._alias_for``), so a client
that names the table ``"D"`` turns ``d."FareAmt" = "FareAmt"`` into ``d."FareAmt" =
d."FareAmt"``: every row is admitted. The alias guard compares the client's alias with the rule's
relation names exactly (``relation_name(item) == alias``), so it refuses ``d`` but not ``D``.

trips stores ``id, FareAmt``; cells ``id, FareAmt``. The rule keeps a trip whose fare is its
cell's: trip 1 (10 = 10), not trip 2 (20 vs 99). ``("FareAmt")`` in the rule's derived table is an
output the guard cannot name (a parenthesised column), which every engine names ``FareAmt``."""

# Requirements: REQ-039, REQ-263, REQ-1942

from __future__ import annotations

import dataclasses

import duckdb
import pytest
from sqlglot import exp

from provisa.compiler.rls import RuleNameUnanswered, qualified_filter, read_rule, row_names
from tests.unit import test_governed_relation_source_name as source

_REGISTERED = {
    "trips": [("id", "integer"), ("FareAmt", "integer")],
    "cells": [("id", "integer"), ("FareAmt", "integer")],
}
_STORED = {name: {c for c, _ in columns} for name, columns in _REGISTERED.items()}
_LOG = ("s", "trips_log")
_DUCKDB = """
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, "FareAmt" INT);
INSERT INTO s.trips VALUES (1, 10), (2, 20);
CREATE TABLE s.cells(id INT, "FareAmt" INT);
INSERT INTO s.cells VALUES (1, 10), (2, 99);
CREATE TABLE s.trips_log(__seq BIGINT, __op VARCHAR, id INT, "FareAmt" INT);
"""
_RULE = (
    'id IN (SELECT d.id FROM (SELECT id, ("FareAmt") FROM s.cells) d WHERE d."FareAmt" = "FareAmt")'
)


def _kept(served):
    """The model with trips' change log kept (REQ-1942): the base rows' rule is applied under the
    client's alias."""

    def wrapped(rule, mask):
        state = served(rule, mask)
        context = state.contexts["analyst"]
        context.kept = {1: (_LOG, ["id"])}
        for key, meta in list(context.tables.items()):
            context.tables[key] = dataclasses.replace(meta, source_type="postgresql")
        for table in state.tables:
            for column in table["columns"]:
                column["visible_to"] = ["analyst"]
        return state

    return wrapped


@pytest.fixture
def kept_model(monkeypatch):
    monkeypatch.setattr(source, "_REGISTERED", _REGISTERED)
    monkeypatch.setattr(source, "_served", _kept(source._served))


@pytest.mark.asyncio
@pytest.mark.parametrize("alias", ['"D"', "D", '"x"'])
async def test_a_kept_read_never_admits_a_withheld_row_whatever_the_clients_alias_on_duckdb(
    monkeypatch, kept_model, alias
):
    sql = f"SELECT {alias}.id FROM s.trips {alias} ORDER BY 1"
    try:
        physical = await source._physical(monkeypatch, sql, _RULE)
    except RuleNameUnanswered:
        return
    written = source._written(physical, "duckdb")
    with duckdb.connect() as con:
        con.execute(_DUCKDB)
        rows = con.execute(written).fetchall()
    assert rows == [(1,)], written


def _columns_of(table: exp.Table) -> set[str] | None:
    return _STORED.get(table.name)


@pytest.mark.parametrize("alias", ["d", "D"])
def test_a_rule_relation_going_by_the_rows_alias_in_any_letter_case_is_refused(alias):
    with pytest.raises(RuleNameUnanswered, match="the name the row is read under"):
        qualified_filter(
            read_rule(_RULE),
            alias,
            None,
            frozenset(),
            _columns_of,
            row_names([c for c, _ in _REGISTERED["trips"]], {}),
        )


# --- the write route: the rule is applied under the client's own alias (``_alias_for``) ----------

_ORDERS, _CELLS = 1, 2
_WRITE_RULE = "id IN (SELECT d.id FROM (SELECT id, (fare) FROM cells) d WHERE d.fare = fare)"
_WRITE_DUCKDB = """
CREATE SCHEMA public;
CREATE TABLE public.orders(id INT, fare INT);
INSERT INTO public.orders VALUES (1, 10), (2, 20);
CREATE TABLE public.cells(id INT, fare INT);
INSERT INTO public.cells VALUES (1, 10), (2, 99);
"""


def _write_gov():
    from provisa.compiler.stage2 import GovernanceContext

    gov = GovernanceContext()
    gov.role_id = "customer"
    gov.can_write = True
    gov.table_map = {
        "public.orders": _ORDERS,
        "orders": _ORDERS,
        "public.cells": _CELLS,
        "cells": _CELLS,
    }
    gov.full_names = {_ORDERS: ("public", "orders"), _CELLS: ("public", "cells")}
    gov.all_columns = {
        _ORDERS: [("id", "integer"), ("fare", "integer")],
        _CELLS: [("id", "integer"), ("fare", "integer")],
    }
    grant = {
        "role": "customer",
        "operation": "delete",
        "columns": [],
        "rows": None,
        "check": None,
        "presets": [],
    }
    gov.write_grants = {_ORDERS: {"delete": grant}}
    gov.rls_rules = {_ORDERS: read_rule(_WRITE_RULE)}
    gov.write_ops = {_ORDERS: frozenset({"delete"})}
    gov.write_returns_rows = {_ORDERS: True}
    gov.write_refused_forms = {_ORDERS: frozenset()}
    return gov


@pytest.mark.parametrize("alias", ['"D"', "D", "x"])
def test_a_delete_never_reaches_a_withheld_row_whatever_the_clients_alias_on_duckdb(alias):
    from tests.sql_text import apply_governance

    try:
        governed = apply_governance(
            f"DELETE FROM orders AS {alias} WHERE {alias}.id > 0", _write_gov()
        )
    except RuleNameUnanswered:
        return
    written = exp.maybe_parse(governed, dialect="postgres").sql(dialect="duckdb")
    with duckdb.connect() as con:
        con.execute(_WRITE_DUCKDB)
        con.execute(written)
        kept = con.execute("SELECT id FROM public.orders ORDER BY id").fetchall()
    assert kept == [(2,)], written


_OWN_NAME_RULE = "EXISTS (SELECT 1 FROM cells m WHERE m.id = 1 AND m.fare = orders.fare)"


@pytest.mark.parametrize("alias", ["m", '"M"', "x"])
def test_a_delete_never_reaches_a_withheld_row_when_the_client_takes_the_rules_alias(alias):
    """A rule naming its table's row by the table's own name (REQ-1676) inside a subquery: the
    name is qualified with the client's alias on the write route, so a client alias equal to a
    relation of the rule names that relation instead of the row, on every engine."""
    from tests.sql_text import apply_governance

    gov = _write_gov()
    gov.rls_rules = {_ORDERS: read_rule(_OWN_NAME_RULE)}
    try:
        governed = apply_governance(f"DELETE FROM orders AS {alias} WHERE {alias}.id > 0", gov)
    except RuleNameUnanswered:
        return
    written = exp.maybe_parse(governed, dialect="postgres").sql(dialect="duckdb")
    with duckdb.connect() as con:
        con.execute(_WRITE_DUCKDB)
        con.execute(written)
        kept = con.execute("SELECT id FROM public.orders ORDER BY id").fetchall()
    assert kept == [(2,)], written


_PG_ROWS = {
    "public.orders": [{"id": 1, "fare": 10}, {"id": 2, "fare": 20}],
    "public.cells": [{"id": 1, "fare": 10}, {"id": 2, "fare": 99}],
}


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    from tests.governed_pg import governed_database

    return governed_database(embedded_postgres, "test_rule_row_alias_letter_case")


@pytest.mark.parametrize("alias", ["m", "x"])
def test_a_delete_never_reaches_a_withheld_row_when_the_client_takes_the_rules_alias_on_postgres(
    pg, alias
):
    from tests.governed_pg import Refused
    from tests.sql_text import apply_governance

    gov = _write_gov()
    gov.rls_rules = {_ORDERS: read_rule(_OWN_NAME_RULE)}
    try:
        governed = apply_governance(f"DELETE FROM orders AS {alias} WHERE {alias}.id > 0", gov)
        after = pg.written(governed, _PG_ROWS).after["public.orders"]
    except (RuleNameUnanswered, Refused):
        return
    assert [row[0] for row in after] == [2], governed
