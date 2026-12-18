# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 36dfd2a3-6f9f-42c1-9827-6c0f984a1965
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every relation a row rule reads in a write goes by a name governance chooses, so no name the
client's statement gives its target can stand for one of them (REQ-039, REQ-266).

A client alias that an engine reads as a rule's relation -- PostgreSQL cuts every name to 63
bytes, so a longer alias is read as its first 63 -- or a name of governance's own, never turns the
rule's correlation with the row into anything else, on PostgreSQL and on DuckDB. A rule reading a
function's rows reads no registered table and is refused by name, whatever the alias."""

# Requirements: REQ-039, REQ-266

from __future__ import annotations

import duckdb
import pytest
import sqlglot

from provisa.compiler.governed_relation import reserved_names_written
from provisa.compiler.rls import RuleReadsRowsFunction
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.governed_pg import Refused, governed_database
from tests.sql_text import apply_governance
from tests.unit.test_write_rule_binds_its_target import _DELETED, _ROWS, _UPDATED, _gov

#: 63 bytes: the longest name PostgreSQL keeps whole.
_LONG = "a" * 63
#: Order 1's fare matches cell 1's; order 2's (20) matches no cell: the rule keeps order 1 alone,
#: reading its relation under the longest name PostgreSQL keeps.
_LONG_RULE = f"EXISTS (SELECT 1 FROM public.cells AS {_LONG} WHERE {_LONG}.fare = orders.fare)"

_WRITES = {
    "delete, alias cut to the rule's": f"DELETE FROM public.orders AS {_LONG}b WHERE id > 0",
    "delete, alias the rule's": f"DELETE FROM public.orders AS {_LONG} WHERE id > 0",
    "update, alias cut to the rule's": (
        f"UPDATE public.orders AS {_LONG}b SET note = 'x' WHERE id > 0"
    ),
    "update, alias the rule's": f"UPDATE public.orders AS {_LONG} SET note = 'x' WHERE id > 0",
}
_AFTER = {"delete": _DELETED, "update": _UPDATED}


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_write_rule_names_its_own_relations")


def _governed(sql: str) -> str:
    return apply_governance(sql, _gov(_LONG_RULE), session_vars={})


@pytest.mark.parametrize("sql", list(_WRITES.values()), ids=list(_WRITES))
def test_a_long_alias_reaches_only_the_rows_the_rule_keeps_on_postgresql(pg, sql):
    """PostgreSQL reads ``<63 a's>b`` as ``<63 a's>``, the name the rule wrote for its own
    relation; the rule still reads that relation under governance's name: order 1 alone."""
    governed = _governed(sql)
    try:
        after = pg.written(governed, _ROWS).after["public.orders"]
    except Refused as refused:
        pytest.fail(f"a write governance admits is refused by the engine: {refused}\n{governed}")
    assert after == _AFTER[sql.split()[0].lower()], governed


@pytest.mark.parametrize("sql", list(_WRITES.values()), ids=list(_WRITES))
def test_a_long_alias_reaches_only_the_rows_the_rule_keeps_on_duckdb(sql):
    duck = duckdb.connect()
    duck.execute("CREATE SCHEMA public")
    duck.execute("CREATE TABLE public.orders (id BIGINT, fare BIGINT, note TEXT)")
    duck.execute("CREATE TABLE public.cells (id BIGINT, fare BIGINT)")
    for name, rows in _ROWS.items():
        for row in rows:
            marks = ", ".join("?" for _ in row)
            duck.execute(f"INSERT INTO {name} VALUES ({marks})", list(row.values()))
    duck.execute(transpile_to_duckdb(_governed(sql), generated=False))
    after = duck.execute("SELECT id, fare, note FROM public.orders ORDER BY id").fetchall()
    assert after == _AFTER[sql.split()[0].lower()], sql


_FUNCTION_RULES = {
    "unaliased": """EXISTS (SELECT 1 FROM json_each_text('{"k":"10"}') WHERE value = orders.fare::text)""",
    "qualified by its name": (
        """EXISTS (SELECT 1 FROM json_each_text('{"k":"10"}') """
        "WHERE json_each_text.value = orders.fare::text)"
    ),
    "aliased": """EXISTS (SELECT 1 FROM json_each_text('{"k":"10"}') AS j WHERE j.value = orders.fare::text)""",
}


@pytest.mark.parametrize("alias", ["json_each_text", "o"])
@pytest.mark.parametrize("rule", list(_FUNCTION_RULES.values()), ids=list(_FUNCTION_RULES))
def test_a_rule_reading_a_functions_rows_is_refused_whatever_the_alias(rule, alias):
    """A rule reading a function's rows reads no registered table: refused, so a client alias
    named as the function is can never stand for the function's rows."""
    with pytest.raises(RuleReadsRowsFunction):
        apply_governance(
            f"DELETE FROM public.orders AS {alias} WHERE id > 0", _gov(rule), session_vars={}
        )


@pytest.mark.parametrize(
    "alias", ['"_provisa_rule_0"', "_provisa_rule_0", "_PROVISA_TARGET", '"_provisa_target"']
)
@pytest.mark.parametrize("verb", ["DELETE FROM", "UPDATE"])
def test_a_client_alias_of_governances_own_names_is_refused(verb, alias):
    """The names a rule's relations and its target are read by begin with Provisa's prefix, which
    no client statement may write (V008): a write aliasing its target so is refused before
    governance."""
    rest = "SET note = 'x' WHERE id > 0" if verb == "UPDATE" else "WHERE id > 0"
    tree = sqlglot.parse_one(f"{verb} public.orders AS {alias} {rest}", read="postgres")
    assert reserved_names_written(tree), tree.sql(dialect="postgres")
