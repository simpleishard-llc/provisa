# Copyright (c) 2026 SimpleIsHard LLC
# Canary: e078b1f8-7212-4d70-805a-8372f26142d3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The compiled pipeline entry governs a built lambda's reads of its variable as a parse of its
text reads them (REQ-913).

The Cypher translator lowers ``none(x IN [{a: 2}] WHERE x.a = 2)`` to ``NONE_MATCH(..., x ->
x."a" = 2)`` with the member read as a Column of a relation ``x``. sqlglot's parser reads the same
text as a Dot over the lambda's variable (_replace_lambda); governance, handed the built tree
itself, refused the column ("Column x."a": 'x' names no relation in scope", TCK Quantifier1-4 [7]).
"""

# Requirements: REQ-913

from __future__ import annotations

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.pgwire.governed_plan import ModelView
from provisa.compiler.params import entry_statement
from provisa.compiler.sql_validator import READ, lambdas_as_read
from provisa.cypher.parser import parse_cypher
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import duckdb_lowered
from tests.unit.test_raw_sql_column_governance import _ORDERS_TABLE_DICT, _fake_pipeline_state

_EMPTY = CypherLabelMap(nodes={}, relationships={})


def _translated(query: str) -> exp.Expr:
    sql_ast, _, _ = cypher_to_sql(parse_cypher(query), _EMPTY, {})
    return sql_ast


def test_a_member_of_a_lambda_s_variable_is_read_as_a_parse_reads_it():
    statement = _translated("RETURN none(x IN [{a: 2, b: 5}, {a: 4}] WHERE x.a = 2) AS r")
    parsed = sqlglot.parse_one(statement.sql(dialect="postgres"), read=READ)
    lambdas_as_read(statement)
    assert statement.find(exp.Lambda) == parsed.find(exp.Lambda)
    assert not any(c.table == "x" for c in statement.find_all(exp.Column))


def test_an_inner_lambda_s_variable_and_an_outer_one_are_both_read():
    # x -> ANY(x, y -> y = x."a"): the inner lambda reads its own y and the outer x.
    inner = exp.Lambda(
        this=exp.EQ(this=exp.column("y"), expression=exp.column("a", table="x")),
        expressions=[exp.to_identifier("y")],
    )
    outer = exp.Lambda(
        this=exp.Anonymous(this="f", expressions=[exp.column("x"), inner]),
        expressions=[exp.to_identifier("x")],
    )
    tree = exp.select(exp.Anonymous(this="g", expressions=[exp.column("l"), outer]).as_("r"))
    parsed = sqlglot.parse_one(tree.sql(dialect="postgres"), read=READ)
    lambdas_as_read(tree)
    assert tree == parsed


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("RETURN none(x IN [{a: 2, b: 5}, {a: 4}] WHERE x.a = 2) AS r", [(False,)]),
        ("RETURN all(x IN [{a: 2, b: 5}, {a: 4}] WHERE x.a = 2) AS r", [(False,)]),
        ("RETURN any(x IN [{a: 2, b: 5}, {a: 4}] WHERE x.a = 2) AS r", [(True,)]),
        ("RETURN single(x IN [{a: 2, b: 5}, {a: 4}] WHERE x.a = 2) AS r", [(True,)]),
    ],
)
async def test_a_lambda_over_maps_the_translator_built_is_governed_and_runs(
    monkeypatch, query, expected
):
    import provisa.api.app as app_mod
    from provisa.pgwire import _pipeline

    state = _fake_pipeline_state(tables=[_ORDERS_TABLE_DICT])
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    statement = _translated(query)
    governed = await _pipeline._govern_compiled(
        entry_statement(statement, []), ModelView(state, "analyst"), {}, sdl_joins=False
    )
    lowered = duckdb_lowered(governed.governed_tree.copy(), generated=True)
    assert duckdb.sql(lowered.sql(dialect="duckdb")).fetchall() == expected


@pytest.mark.parametrize(
    "query",
    [
        "RETURN none(x IN [{a: 2, b: 5}, {a: 4}] WHERE x.a = 2) AS r",
        "RETURN all(x IN [{a: 2, b: 5}, {a: 4}] WHERE x.a = 2) AS r",
        "RETURN any(x IN [{a: 2, b: 5}, {a: 4}] WHERE x.a = 2) AS r",
        "RETURN single(x IN [{a: 2, b: 5}, {a: 4}] WHERE x.a = 2) AS r",
    ],
)
def test_the_cypher_entry_s_access_check_reads_a_built_lambda_as_a_parse_reads_it(query):
    """The Cypher HTTP entry validates the translator's tree (access_violations) before the
    pipeline governs it: that check reads the lambda as governance does, so it refuses nothing a
    parse of the statement's text would pass (TCK Quantifier1-4 [7])."""
    from provisa.api.rest.cypher_router import access_violations

    state = _fake_pipeline_state(tables=[_ORDERS_TABLE_DICT])
    statement = _translated(query)
    before = statement.sql(dialect="postgres")
    refusal = access_violations(statement, state.surfaces["analyst"], ModelView(state, "analyst"))
    assert refusal is None, refusal.body if refusal is not None else None
    # Judged on a copy: the entry keeps the translator's tree for the pipeline as it was.
    assert statement.sql(dialect="postgres") == before
