"""The compiled pipeline entry governs a built tree's calls as a parse of its text reads them
(REQ-913).

The Cypher translator builds some calls SQLGlot types by their name alone, as an Anonymous
(``transform``, ``json_extract_scalar``, ``trunc``). Before REQ-913 its tree was written as text and
the pipeline parsed it back, which read each such call as the typed node (a Transform) every
engine renders by its own name; now the pipeline takes the tree itself, and DuckDB was handed
``TRANSFORM(...)``, which it has no function for ("Scalar Function with name transform does not
exist").
"""

# Requirements: REQ-913

from __future__ import annotations

import duckdb
import sqlglot.expressions as exp

from provisa.compiler.params import with_params
from provisa.compiler.sql_validator import calls_as_read
from provisa.cypher.parser import parse_cypher
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import duckdb_lowered
from tests.unit.test_raw_sql_column_governance import _ORDERS_TABLE_DICT, _fake_pipeline_state

_EMPTY = CypherLabelMap(nodes={}, relationships={})


def _translated(query: str) -> exp.Expr:
    sql_ast, _, _ = cypher_to_sql(parse_cypher(query), _EMPTY, {})
    return with_params(sql_ast, [])


def test_a_built_call_is_the_node_a_parse_reads():
    built = exp.select(
        exp.Anonymous(this="transform", expressions=[exp.column("a"), exp.column("f")]).as_("r")
    )
    read = calls_as_read(built)
    assert read.find(exp.Anonymous) is None
    assert isinstance(read.selects[0].this, exp.Transform)


def test_a_call_inside_a_built_call_is_read_too():
    inner = exp.Anonymous(this="trunc", expressions=[exp.column("x")])
    outer = exp.Anonymous(this="json_extract_scalar", expressions=[inner, exp.Literal.string("$")])
    read = calls_as_read(exp.select(outer.as_("r")))
    assert read.find(exp.Anonymous) is None
    # The outer call holds the inner one's built node, not the Anonymous it replaced.
    assert read.find(exp.Trunc).find_ancestor(exp.Select) is read


def test_a_call_no_parser_types_stays_as_written():
    built = exp.select(exp.Anonymous(this="element_at", expressions=[exp.column("a")]).as_("r"))
    read = calls_as_read(built)
    assert read.find(exp.Anonymous).name == "element_at"


async def test_a_list_comprehension_the_translator_built_runs_on_duckdb(monkeypatch):
    import provisa.api.app as app_mod
    from provisa.pgwire import _pipeline

    state = _fake_pipeline_state(tables=[_ORDERS_TABLE_DICT])
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    statement = _translated("RETURN [x IN [1, 2] | x + 1] AS r")
    assert statement.find(exp.Anonymous) is not None  # the built shape, not a parse's
    governed = await _pipeline._govern_compiled(statement, "analyst", state, {}, sdl_joins=False)
    lowered = duckdb_lowered(governed.governed_tree.copy(), generated=True)
    assert duckdb.sql(lowered.sql(dialect="duckdb")).fetchall() == [([2, 3],)]
