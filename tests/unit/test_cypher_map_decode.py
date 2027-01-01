# Copyright (c) 2026 Kenneth Stott
# Canary: b7e94971-b043-45e3-a3c7-72e71af963b9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A map a statement returns is decoded once, on every engine (REQ-345).

A map literal holds each value as its JSON on DuckDB and Trino and as the value itself in
PostgreSQL's jsonb, so the answer decoding each value again read a pg map's text 'x' as JSON and
failed, and read its text 'NaN' as a float. A map returned is answered as one JSON value instead
(a list of maps as a list of them), and a map a WITH, a CALL { } or an UNWIND hands on is decoded
as one returned where it is built."""

# Requirements: REQ-345

from __future__ import annotations

import math

import duckdb
import pytest

from provisa.cypher.parser import parse_cypher
from provisa.gql.assembler import assemble_rows, to_serializable
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import transpile, transpile_to_duckdb
from tests.unit.test_cypher_junction_relationships import _term_node


@pytest.fixture
def lm():
    return CypherLabelMap(nodes={"GlossaryTerm": _term_node()}, relationships={})


@pytest.fixture
def answer(lm):
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS provisa_admin")
    con.execute("CREATE SCHEMA provisa_admin.public")
    con.execute("CREATE TABLE provisa_admin.public.glossary_terms (id INTEGER, name VARCHAR)")
    con.execute("INSERT INTO provisa_admin.public.glossary_terms VALUES (1, 'ab')")

    def _answer(cypher: str) -> list[dict]:
        sql_ast, _, graph_vars = cypher_to_sql(parse_cypher(cypher), lm, {})
        cur = con.execute(transpile_to_duckdb(sql_ast.sql(dialect="postgres"), generated=True))
        cols = [d[0] for d in cur.description]
        named = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
        return [to_serializable(r) for r in assemble_rows(named, graph_vars)]

    return _answer


@pytest.mark.parametrize(
    "cypher, expected",
    [
        ("WITH {a: 1, b: 'x'} AS m RETURN m", {"a": 1, "b": "x"}),
        ("WITH {a: 1, b: 'x'} AS m WITH m AS n RETURN n AS m", {"a": 1, "b": "x"}),
        ("MATCH (t:GlossaryTerm) WITH t {.name} AS m RETURN m", {"name": "ab"}),
        (
            "MATCH (t:GlossaryTerm) WITH CASE WHEN t.id = 1 THEN {n: t.name} END AS m RETURN m",
            {"n": "ab"},
        ),
        ("CALL { RETURN {a: 1, b: 'x'} AS m } RETURN m", {"a": 1, "b": "x"}),
        (
            "MATCH (t:GlossaryTerm) CALL { WITH t RETURN {n: t.name} AS m } RETURN m",
            {"n": "ab"},
        ),
    ],
)
def test_a_map_handed_on_answers_as_a_map(answer, cypher, expected):
    assert answer(cypher) == [{"m": expected}]


@pytest.mark.parametrize(
    "cypher",
    [
        "WITH [{a: 1}, {a: 'x'}] AS l RETURN l",
        "MATCH (t:GlossaryTerm) WITH collect({a: t.name}) AS l RETURN l",
        "UNWIND [{a: 1}, {a: 'x'}] AS m WITH collect(m) AS l RETURN l",
    ],
)
def test_a_list_of_maps_handed_on_answers_as_maps(answer, cypher):
    (row,) = answer(cypher)
    assert row["l"] in ([{"a": 1}, {"a": "x"}], [{"a": "ab"}]), row


def test_a_name_bound_again_is_what_it_is_bound_to(answer):
    assert answer("WITH {a: 'x'} AS m WITH m.a AS m RETURN m") == [{"m": "x"}]
    assert answer(
        "MATCH (t:GlossaryTerm) WITH collect({a: t.name}) AS l WITH size(l) AS l RETURN l"
    ) == [{"l": 1}]


def test_a_map_value_read_back_is_the_value(answer):
    assert answer("CALL { RETURN {a: 1, b: 'x'} AS m } RETURN m.b AS v, m") == [
        {"v": "x", "m": {"a": 1, "b": "x"}}
    ]


def test_a_list_of_lists_of_maps_answers_as_maps(answer):
    assert answer("RETURN [[{a: 1}], [{a: 'x'}]] AS l") == [{"l": [[{"a": 1}], [{"a": "x"}]]}]


def test_a_text_that_reads_nan_stays_a_text(answer):
    assert answer("RETURN {a: 'NaN', b: 'Infinity', c: '1'} AS m") == [
        {"m": {"a": "NaN", "b": "Infinity", "c": "1"}}
    ]


def test_a_nan_in_a_map_is_still_a_float(answer):
    ((m,),) = [tuple(r.values()) for r in answer("RETURN {a: 0.0 / 0} AS m")]
    assert isinstance(m["a"], float) and math.isnan(m["a"]), m


def test_maps_kept_once_and_counted(answer):
    assert sorted(
        answer("UNWIND [1, 1, 2] AS x RETURN DISTINCT {a: x} AS m"), key=lambda r: r["m"]["a"]
    ) == [{"m": {"a": 1}}, {"m": {"a": 2}}]
    assert sorted(
        answer("UNWIND [1, 1, 2] AS x RETURN {a: x} AS m, count(*) AS c"),
        key=lambda r: r["m"]["a"],
    ) == [{"m": {"a": 1}, "c": 2}, {"m": {"a": 2}, "c": 1}]
    assert answer("RETURN {a: 1} AS m UNION RETURN {a: 1} AS m") == [{"m": {"a": 1}}]


def _pg(lm, cypher: str) -> tuple[str, dict]:
    sql_ast, _, graph_vars = cypher_to_sql(parse_cypher(cypher), lm, {})
    return transpile(sql_ast.sql(dialect="postgres"), "postgres", generated=True), graph_vars


def test_the_pg_engine_s_map_is_answered_as_one_jsonb_value(lm):
    """PostgreSQL's driver hands back jsonb decoded: each value as it is, a text a text."""
    sql, graph_vars = _pg(lm, "RETURN {a: 1, b: 'x', c: 'NaN'} AS m")
    assert sql.startswith("SELECT CAST(JSONB_BUILD_OBJECT("), sql
    assert sql.endswith(' AS JSONB) AS "m"'), sql
    rows = assemble_rows([{"m": {"a": 1, "b": "x", "c": "NaN"}}], graph_vars)
    assert to_serializable(rows[0]) == {"m": {"a": 1, "b": "x", "c": "NaN"}}


def test_the_pg_engine_s_list_of_maps_is_a_list_of_jsonb(lm):
    """PostgreSQL casts no jsonb[] to jsonb: a list of maps is a list of jsonb values."""
    sql, graph_vars = _pg(lm, "RETURN [{a: 1}, {a: 'x'}] AS l")
    assert sql.endswith(' AS JSONB[]) AS "l"'), sql
    rows = assemble_rows([{"l": [{"a": 1}, {"a": "x"}]}], graph_vars)
    assert to_serializable(rows[0]) == {"l": [{"a": 1}, {"a": "x"}]}


def test_a_map_a_subquery_returns_is_cast_only_where_the_statement_answers_it(lm):
    sql, _ = _pg(
        lm,
        "MATCH (t:GlossaryTerm) RETURN COLLECT { MATCH (u:GlossaryTerm) RETURN {id: u.id} AS row }"
        " AS l",
    )
    assert sql.count("AS JSONB") == 1 and "ARRAY(SELECT JSONB_BUILD_OBJECT(" in sql, sql


def test_trino_reads_a_list_of_maps_as_a_list_of_json(lm):
    sql_ast, _, _ = cypher_to_sql(parse_cypher("RETURN [{a: 1}] AS l, {a: 1} AS m"), lm, {})
    sql = transpile(sql_ast.sql(dialect="postgres"), "trino", generated=True)
    assert ' AS ARRAY(JSON)) AS "l"' in sql and ' AS JSON) AS "m"' in sql, sql


@pytest.mark.parametrize("union", ["UNION ALL", "UNION"])
def test_a_map_a_call_of_a_union_returns_answers_as_a_map(answer, union):
    assert sorted(
        answer(f"CALL {{ RETURN {{a: 1}} AS m {union} RETURN {{a: 2}} AS m }} RETURN m"),
        key=lambda r: r["m"]["a"],
    ) == [{"m": {"a": 1}}, {"m": {"a": 2}}]


def test_maps_a_collect_of_a_union_returns_answer_as_maps(answer):
    (row,) = answer("RETURN COLLECT { RETURN {a: 1} AS m UNION ALL RETURN {a: 'x'} AS m } AS l")
    assert sorted(row["l"], key=repr) == [{"a": "x"}, {"a": 1}], row


def test_maps_ordered_by_a_value_of_theirs(answer):
    assert answer("UNWIND [2, 1, 1] AS x RETURN DISTINCT {a: x} AS m ORDER BY m.a") == [
        {"m": {"a": 1}},
        {"m": {"a": 2}},
    ]
    assert answer("UNWIND [2, 1, 1] AS x RETURN {a: x} AS m, count(*) AS c ORDER BY m.a") == [
        {"m": {"a": 1}, "c": 2},
        {"m": {"a": 2}, "c": 1},
    ]
