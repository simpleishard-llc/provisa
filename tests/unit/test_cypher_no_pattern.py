# Copyright (c) 2026 Kenneth Stott
# Canary: 5b2e8c47-1d93-4a6f-b0e5-7c3a9d2f6e18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Cypher statement with no pattern -- RETURN 1 + 1, WITH 1 AS x RETURN x, UNWIND [1, 2] AS x
WITH x RETURN x -- is a SELECT with no FROM: it reads no table, so it needs no data source
(REQ-345; openCypher TCK)."""

# Requirements: REQ-345

from __future__ import annotations

import duckdb
import pytest
import sqlglot

from provisa.cypher.parser import parse_cypher
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql

pytestmark = pytest.mark.unit

_EMPTY = CypherLabelMap(nodes={}, relationships={})


def _rows(query: str, params: dict | None = None) -> list[tuple]:
    sql_ast, _, _ = cypher_to_sql(parse_cypher(query), _EMPTY, params or {})
    sql = sqlglot.transpile(sql_ast.sql(dialect="postgres"), read="postgres", write="duckdb")[0]
    return duckdb.sql(sql).fetchall()


@pytest.mark.parametrize(
    ("query", "rows"),
    [
        ("RETURN 1 + 1 AS n", [(2,)]),
        ("RETURN 'a' AS s, true AS b", [("a", True)]),
        ("WITH 1 AS x RETURN x + 1 AS y", [(2,)]),
        ("WITH 1 AS x WITH x * 3 AS y RETURN y", [(3,)]),
        ("WITH 2 AS x WHERE x > 1 RETURN x", [(2,)]),
        ("WITH 2 AS x WHERE x > 5 RETURN x", []),
        ("UNWIND [1, 2] AS x WITH x RETURN x * 10 AS y ORDER BY y", [(10,), (20,)]),
        ("WITH [1, 2, 3] AS xs UNWIND xs AS x RETURN x ORDER BY x", [(1,), (2,), (3,)]),
    ],
)
def test_a_statement_with_no_pattern_reads_no_table(query, rows):
    assert _rows(query) == rows


@pytest.mark.parametrize(
    ("query", "rows"),
    [
        (
            "RETURN 0x1F AS a, 0o17 AS b, .5 AS c, 1e3 AS d, 2.5E-1 AS e",
            [(31, 15, 0.5, 1000.0, 0.25)],
        ),
        ("RETURN 2 ^ 3 AS a", [(8.0,)]),
        ("RETURN [[[[[[[]]]]]]] AS literal", [([[[[[[[]]]]]]],)]),
        ("WITH [1, 2] AS list UNWIND list AS x RETURN *", [([1, 2], 1), ([1, 2], 2)]),
        ("UNWIND [0, 2, 1, 2, 0, 1] AS x WITH DISTINCT x ORDER BY x LIMIT 1 RETURN x", [(0,)]),
    ],
)
def test_literals_operators_and_clauses_the_tck_reads(query, rows):
    assert _rows(query) == rows


def test_a_character_no_token_reads_is_refused_not_skipped():
    from provisa.cypher.parser import CypherParseError

    with pytest.raises(CypherParseError, match="Unexpected character '!'"):
        parse_cypher("RETURN 1 ! 2 AS a")


def test_an_expression_that_does_not_parse_is_a_parse_refusal():
    from provisa.cypher.parser import CypherParseError

    with pytest.raises(CypherParseError, match="cannot parse Cypher expression"):
        parse_cypher("RETURN 1 + AS a")


def test_a_list_of_values_of_several_types_is_one_list_in_the_answer():
    from provisa.gql.assembler import assemble_rows

    query = "RETURN [2E-01, 'a', null, 71034856, false] AS literal"
    sql_ast, _, graph_vars = cypher_to_sql(parse_cypher(query), _EMPTY, {})
    sql = sqlglot.transpile(sql_ast.sql(dialect="postgres"), read="postgres", write="duckdb")[0]
    raw = duckdb.sql(sql).fetchall()
    rows = assemble_rows([{"literal": raw[0][0]}], graph_vars)
    assert rows == [{"literal": [0.2, "a", None, 71034856, False]}]


@pytest.mark.parametrize(
    ("literal", "value"),
    [
        ("[" * 40 + "]" * 40, eval("[" * 40 + "]" * 40)),
        ("{a: " * 40 + "1" + "}" * 40, eval('{"a": ' * 40 + "1" + "}" * 40)),
    ],
)
def test_a_literal_nested_40_deep_answers_in_time(literal, value):
    # openCypher TCK Literals7 [12], Literals8 [16]: written as one JSON literal past
    # expr_visitor._DEEPEST_NESTED levels, so the SQL's parse never meets 40 levels of ARRAY[.
    import time

    from provisa.gql.assembler import assemble_rows

    started = time.perf_counter()
    sql_ast, _, graph_vars = cypher_to_sql(parse_cypher(f"RETURN {literal} AS l"), _EMPTY, {})
    sql = sqlglot.transpile(sql_ast.sql(dialect="postgres"), read="postgres", write="duckdb")[0]
    raw = duckdb.sql(sql).fetchall()
    assert time.perf_counter() - started < 10.0
    assert assemble_rows([{"l": raw[0][0]}], graph_vars) == [{"l": value}]


def test_a_literal_nested_40_deep_with_computed_items_answers_in_time():
    # Its JSON text built from flat pieces, each computed item's JSON joined in: no nesting of
    # the literal's depth reaches the SQL's parse.
    import time

    from provisa.gql.assembler import assemble_rows

    query = "WITH 7 AS x, null AS z RETURN " + "[" * 40 + "x, 'a', z, {k: x}" + "]" * 40 + " AS l"
    started = time.perf_counter()
    sql_ast, _, graph_vars = cypher_to_sql(parse_cypher(query), _EMPTY, {})
    sql = sqlglot.transpile(sql_ast.sql(dialect="postgres"), read="postgres", write="duckdb")[0]
    raw = duckdb.sql(sql).fetchall()
    assert time.perf_counter() - started < 10.0
    (row,) = assemble_rows([{"l": raw[0][0]}], graph_vars)
    inner = row["l"]
    for _ in range(39):
        (inner,) = inner
    assert inner == [7, "a", None, {"k": 7}]


def test_a_nested_literals_parse_grows_with_its_nesting_whatever_enabled_packrat_first():
    # The 40-deep literal's time is its parse's: with the grammar's packrat cache at pyparsing's
    # default 128 entries, doubling the nesting tripled the parse (62 507 tries at 20, 200 907 at
    # 40), and the test above ran 11 s on a loaded runner. pyiceberg enables packrat at 128 as
    # it is imported, so it is imported first here, in a process of its own.
    import subprocess
    import sys

    probe = (
        "import pyiceberg.expressions.parser\n"
        "import pyparsing as pp\n"
        "from provisa.cypher.expr_parser import _GRAMMAR\n"
        "for depth in (20, 40):\n"
        "    text = '[' * depth + \"x, 'a', z, {k: x}\" + ']' * depth\n"
        "    _GRAMMAR.parse_string(text, parse_all=True)\n"
        "    print(pp.ParserElement.packrat_cache_stats[1])\n"
        "    pp.ParserElement.reset_cache()\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, timeout=120
    )
    at_20, at_40 = (int(line) for line in done.stdout.split())
    assert at_40 < 2.5 * at_20, (at_20, at_40)


def test_a_time_value_is_written_in_the_answer_as_iso_8601():
    import datetime

    from provisa.gql.assembler import to_serializable

    assert to_serializable({"t": datetime.time(10, 35, 1, 500)}) == {"t": "10:35:01.0005"}


def test_a_temporal_value_built_from_a_map_is_that_value():
    """REQ-2173: a map of components builds the value (it was refused by name before)."""
    import datetime

    assert _rows("RETURN localtime({hour: 10, minute: 35}) AS t") == [(datetime.time(10, 35),)]


@pytest.mark.parametrize(
    "query",
    [
        "CREATE ()",
        "CREATE (:A)",
        "CREATE (n:A {name: 'x'}) WITH n RETURN n",  # CREATE ... RETURN is read; WITH between is not
        "UNWIND [1] AS i CREATE (:A)",
    ],
)
def test_a_write_in_a_form_not_read_is_refused_naming_the_forms_that_are(query):
    from provisa.cypher.parser import CypherParseError

    with pytest.raises(CypherParseError) as refused:
        parse_cypher(query)
    message = str(refused.value)
    assert "is not supported" not in message
    assert "CREATE (n:Label {key: value})" in message


def test_an_unaliased_expression_is_named_as_the_statement_writes_it():
    sql_ast, _, _ = cypher_to_sql(
        parse_cypher("UNWIND [1, 3, 2] AS x RETURN min(x), count(x) > 1"), _EMPTY, {}
    )
    assert [s.alias_or_name for s in sql_ast.expressions] == ["min(x)", "count(x) > 1"]


@pytest.mark.parametrize(
    ("query", "value"),
    [
        ("RETURN date('2015-07-21') AS v", "2015-07-21"),
        ("RETURN localdatetime('2015-07-21T21:40:32') AS v", "2015-07-21 21:40:32"),
        ("RETURN localtime('21:40:32') AS v", "21:40:32"),
        ("RETURN datetime('2015-07-21T21:40:32+00:00') AS v", "2015-07-21 21:40:32+00"),
    ],
)
def test_a_temporal_value_written_as_a_string_is_a_value_of_its_type(query, value):
    from provisa.transpiler.transpile import transpile

    sql_ast, _, _ = cypher_to_sql(parse_cypher(query), _EMPTY, {})
    duck = duckdb.connect()
    duck.execute("SET TimeZone = 'UTC'")
    [(got,)] = duck.sql(
        transpile(sql_ast.sql(dialect="postgres"), "duckdb", generated=True)
    ).fetchall()
    assert str(got).startswith(value)


def test_the_current_temporal_value_is_the_engines_own():
    sql_ast, _, _ = cypher_to_sql(
        parse_cypher("RETURN date() AS d, datetime() AS t, localdatetime() AS l"), _EMPTY, {}
    )
    assert sql_ast.sql(dialect="postgres") == (
        "SELECT CURRENT_DATE AS d, CURRENT_TIMESTAMP AS t, LOCALTIMESTAMP AS l"
    )


def test_size_of_a_list_is_its_length_zero_when_empty_and_null_when_null():
    """openCypher: size([]) is 0 and size(null) null, on every engine. A list written in the
    statement is counted where it is written; a computed one by each engine's own function."""
    from provisa.transpiler.transpile import transpile, transpile_to_duckdb

    query = (
        "WITH [1, 2, 3] AS three RETURN size(three) AS three, size([]) AS empty, "
        "size(null) AS nothing, size([1, 2]) AS two"
    )
    sql_ast, _, _ = cypher_to_sql(parse_cypher(query), _EMPTY, {})
    semantic = sql_ast.sql(dialect="postgres")
    assert duckdb.sql(transpile_to_duckdb(semantic, generated=False)).fetchall() == [
        (3, 0, None, 2)
    ]
    for dialect in ("postgres", "trino"):
        written = transpile(semantic, dialect, generated=False)
        assert "CARDINALITY(" in written, (dialect, written)
        assert "ARRAY[]" not in written, (dialect, written)
