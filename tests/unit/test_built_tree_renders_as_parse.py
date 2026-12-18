# Copyright (c) 2026 SimpleIsHard LLC
# Canary: f69297ef-ce37-4cba-a693-0c7309134720
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A built tree renders on every engine as the parse of its text renders (REQ-913).

The pipeline takes the Cypher translator's tree itself, no longer a parse of its PostgreSQL text.
Where the built tree's nodes lacked the flags the parse gives them, the two wrote the same
PostgreSQL but differed elsewhere: COUNT against COUNT_BIG on SQL Server, ``a || b`` against
Trino's CONCAT(CAST(...)), ORDER BY without BigQuery's NULLS LAST, ``AS on`` against ``AS [on]``.

Every Cypher query of the golden corpus (tests/fixtures/cypher_golden) is translated; its tree,
read as the pipeline reads it (built_as_read), must render on each engine exactly as the parse
of its PostgreSQL text renders."""

# Requirements: REQ-913

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.params import with_params
from provisa.compiler.sql_validator import READ, built_as_read, names_as_read
from provisa.cypher.parser import parse_cypher
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO / "scripts"))

import cypher_golden  # noqa: E402

_DIALECTS = ("bigquery", "tsql", "snowflake", "trino", "duckdb")

_ENTRIES = [
    json.loads(line)
    for name in ("entries.jsonl", "approved.jsonl")
    for line in (cypher_golden.GOLDEN / name).read_text().splitlines()
    if line.strip()
]
# The corpus entries that translate (the rest are refusals, which build no tree).
_TRANSLATED = [e for e in _ENTRIES if "sql" in e["expected"]]
_EMPTY = CypherLabelMap(nodes={}, relationships={})


def _built(entry: dict) -> exp.Expr:
    ast = parse_cypher(entry["cypher"])
    if entry["call"] is not None:
        ast = ast.call_subqueries[entry["call"]].body
    label_map = cypher_golden.load_blob(entry["label_map"])
    sql_ast, _, _ = cypher_to_sql(ast, label_map, cypher_golden.load_blob(entry["params"]))
    return with_params(sql_ast, [])


def _rendered(tree: exp.Expr, dialect: str) -> str:
    try:
        return tree.sql(dialect=dialect)
    except Exception as exc:  # a dialect that cannot write a construct: compared as that refusal
        return f"!{type(exc).__name__}: {exc}"


def test_the_corpus_has_queries_to_compare():
    assert len(_TRANSLATED) >= 700


@pytest.mark.parametrize(
    "entry", _TRANSLATED, ids=[f"{i}:{e['origin'][:80]}" for i, e in enumerate(_TRANSLATED)]
)
def test_a_built_tree_renders_as_the_parse_of_its_text(entry):
    built = _built(entry)
    parsed = sqlglot.parse_one(built.sql(dialect="postgres"), read=READ)
    read = built_as_read(built.copy())
    for dialect in _DIALECTS:
        assert _rendered(read, dialect) == _rendered(parsed, dialect), dialect


def _translated(query: str) -> exp.Expr:
    sql_ast, _, _ = cypher_to_sql(parse_cypher(query), _EMPTY, {})
    return with_params(sql_ast, [])


def test_a_built_count_is_the_big_int_count_a_parse_reads():
    count = _translated("UNWIND [1, 2] AS x RETURN count(*) AS c").find(exp.Count)
    assert count is not None and count.args.get("big_int") is True


def test_a_built_try_cast_is_safe_as_a_parse_reads_it():
    cast = _translated("RETURN toInteger('1') AS i").find(exp.TryCast)
    assert cast is not None and cast.args.get("safe") is True


def test_a_built_string_join_is_safe_and_left_to_right_as_a_parse_reads_it():
    tree = _translated("RETURN 'a' + 'b' + 'c' AS s")
    joins = list(tree.find_all(exp.DPipe))
    assert joins and all(j.args.get("safe") is True for j in joins)
    assert not any(isinstance(j.expression, exp.DPipe) for j in joins)


def test_a_built_order_key_carries_postgres_null_order():
    tree = _translated("UNWIND [2, 1] AS x RETURN x ORDER BY x")
    (key,) = tree.find_all(exp.Ordered)
    assert key.args.get("nulls_first") is False


def test_an_unwind_parameter_is_the_parameter_node_a_parse_reads():
    sql_ast, ordered, _ = cypher_to_sql(parse_cypher("UNWIND $list AS x RETURN x"), _EMPTY, {})
    assert ordered == ["list"]
    unnest = sql_ast.find(exp.Unnest)
    assert isinstance(unnest.expressions[0], exp.Parameter)


def test_a_keyword_result_name_is_quoted_as_a_parse_reads_it():
    tree = exp.select(exp.alias_(exp.column("x"), "on"))
    names_as_read(tree)
    assert tree.sql(dialect="tsql") == "SELECT x AS [on]"


def test_an_unquoted_name_is_held_as_not_quoted_never_unset():
    tree = exp.select(exp.column("x", table="t"))
    names_as_read(tree)
    assert all(i.args.get("quoted") is False for i in tree.find_all(exp.Identifier))


def test_a_call_of_no_typed_node_is_named_as_postgres_writes_it():
    tree = exp.select(exp.Anonymous(this="to_json", expressions=[exp.column("x")]))
    names_as_read(tree)
    assert tree.sql(dialect="bigquery") == "SELECT TO_JSON(x)"


def test_a_qualified_call_keeps_its_written_name():
    call = exp.Anonymous(this="my_fn", expressions=[])
    tree = exp.select(exp.Dot(this=exp.to_identifier("s"), expression=call))
    names_as_read(tree)
    assert call.this == "my_fn"


@pytest.mark.parametrize("name", ["to_hex", "abs", "lpad"])
def test_a_qualified_call_is_built_as_a_parse_reads_it(name):
    # A parse reads pg_catalog.to_hex(x) as a qualified call of that name, never sqlglot's HEX:
    # a catalog form (pg_export_snapshot) written as a tree is governed as its text is read.
    text = f"SELECT pg_catalog.{name}(x, 1) AS v"
    parsed = sqlglot.parse_one(text, read=READ)
    read = built_as_read(sqlglot.parse_one(text, read="postgres"))
    for dialect in ("postgres", *_DIALECTS):
        assert _rendered(read, dialect) == _rendered(parsed, dialect), dialect
