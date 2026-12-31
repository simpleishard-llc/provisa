# Copyright (c) 2026 Kenneth Stott
# Canary: 5d7e1f82-3c49-4ab6-8e05-91f6c2d4b7a3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SPARQL's MD5, SHA1, SHA256, SHA384, SHA512 and ENCODE_FOR_URI (REQ-2135), each query compiled
and run on DuckDB as the endpoint runs it, over a column holding the texts of
tests/unit/text_digest_values.py: lower-case hex over the UTF-8 bytes, RFC 3986's unreserved
characters kept."""

# Requirements: REQ-2135

from __future__ import annotations

import pytest

from provisa.gql.translator import cypher_to_sql
from provisa.sparql_query.compiler import compile_sparql
from provisa.sparql_query.vocabulary import build_vocabulary
from tests.unit.test_crypto_hashes import (  # noqa: F401 -- fixtures: DuckDB as the engine opens it
    con,
    crypto_extension,
    crypto_staged,
)
from tests.unit.test_sparql_compiler import (  # noqa: F401 -- public_url is its fixture
    _COLUMNS,
    _TYPES,
    BASE,
    PREFIXES,
    _answer,
    _model,
    public_url,
)
from tests.unit.text_digest_values import FUNCTIONS, HASHES, TEXTS, expected


@pytest.fixture
def people(con):  # noqa: F811
    """The model's persons, one for each text, its name; the last has no name."""
    con.execute("ATTACH ':memory:' AS pg")
    con.execute("CREATE SCHEMA pg.public")
    con.execute(
        "CREATE TABLE pg.public.persons (id INTEGER, name VARCHAR, age INTEGER, knows_id INTEGER, "
        "company_id INTEGER)"
    )
    con.execute("CREATE TABLE pg.public.companies (id INTEGER, name VARCHAR, parent_id INTEGER)")
    rows = [(i, text, i) for i, text in enumerate((*TEXTS, None))]
    con.executemany("INSERT INTO pg.public.persons VALUES (?, ?, ?, NULL, NULL)", rows)
    return con


@pytest.mark.parametrize("function", FUNCTIONS)
def test_each_function_of_a_column(people, function):
    rows = _answer(people, f"SELECT ?n ?x WHERE {{ ?s p:name ?n BIND({function}(?n) AS ?x) }}")
    assert {r["n"]: r["x"] for r in rows} == {t: expected(function, t) for t in TEXTS}


#: The suite's own cases (sparql11/functions), each a call in the SELECT clause: the text its data
#: holds, and its expected answer.
_W3C = {
    ("SHA1", "食"): "d46696735b6a09ff407bfc1a9407e008840db9c9",
    ("SHA256", "食"): "0fbe868d1df356ca9df7ebff346da3a56280e059a7ea81186ef885b140d254ee",
    (
        "SHA384",
        "食",
    ): "adfda7e9ad8789b391855038d0d74dce3efe3af1eefcea35d50b91d6c244a0c546375445b518c9fb"
    "61e03e6a060bc95d",
    (
        "SHA512",
        "食",
    ): "b433ed0e60c818bea72d3aa1a43db89b3ed2b624597407b7912bbb7685f2e45ae5500e092da5f938"
    "391d282b26bc43e4035b12460c93ab5e2e1a05d582331d85",
    ("ENCODE_FOR_URI", "👪"): "%F0%9F%91%AA",
}


@pytest.mark.parametrize(("function", "text"), list(_W3C))
def test_the_w3c_suites_answers(people, function, text):
    rows = _answer(
        people, f'SELECT ({function}(?l) AS ?x) WHERE {{ ?s p:name ?l FILTER(?l = "{text}") }}'
    )
    assert [r["x"] for r in rows] == [_W3C[function, text]]


@pytest.mark.parametrize("function", FUNCTIONS)
def test_an_unbound_argument_leaves_the_result_unbound(people, function):
    rows = _answer(
        people,
        f"SELECT ?a ?x WHERE {{ ?s p:age ?a OPTIONAL {{ ?s p:name ?n }} "
        f"BIND({function}(?n) AS ?x) }}",
    )
    assert {r["a"]: r["x"] for r in rows}[len(TEXTS)] is None


@pytest.mark.parametrize("function", FUNCTIONS)
def test_a_literal_argument(people, function):
    rows = _answer(people, f'SELECT ?x WHERE {{ ?s p:age 0 BIND({function}("食べ 物") AS ?x) }}')
    assert [r["x"] for r in rows] == [expected(function, "食べ 物")]


@pytest.mark.parametrize("function", FUNCTIONS)
def test_an_argument_that_is_an_expression_is_lowered_too(people, function):
    rows = _answer(
        people,
        f'SELECT ?x WHERE {{ ?s p:name ?n FILTER(?n = "abc") '
        f"BIND({function}(SUBSTR(UCASE(?n), 2)) AS ?x) }}",
    )
    assert [r["x"] for r in rows] == [expected(function, "BC")]


def test_one_function_of_another(people):
    rows = _answer(
        people,
        'SELECT ?x ?y WHERE { ?s p:name ?n FILTER(?n = "é") '
        "BIND(MD5(SHA1(?n)) AS ?x) BIND(ENCODE_FOR_URI(ENCODE_FOR_URI(?n)) AS ?y) }",
    )
    assert [(r["x"], r["y"]) for r in rows] == [
        (expected("MD5", expected("SHA1", "é")), "%25C3%25A9")
    ]


def test_a_function_in_a_filter_an_order_and_a_group(people):
    wanted = expected("SHA256", "abc")
    rows = _answer(people, f'SELECT ?n WHERE {{ ?s p:name ?n FILTER(SHA256(?n) = "{wanted}") }}')
    assert [r["n"] for r in rows] == ["abc"]
    rows = _answer(people, "SELECT ?n WHERE { ?s p:name ?n } ORDER BY MD5(?n)")
    assert [r["n"] for r in rows] == sorted(TEXTS, key=lambda t: expected("MD5", t) or "")
    rows = _answer(
        people, "SELECT ?h (COUNT(?s) AS ?c) WHERE { ?s p:name ?n } GROUP BY (SHA1(?n) AS ?h)"
    )
    assert {r["h"]: r["c"] for r in rows} == {expected("SHA1", t): 1 for t in TEXTS}


@pytest.mark.parametrize("function", FUNCTIONS)
def test_the_semantic_sql_holds_the_call_and_passes_governance(function):
    """What the endpoint governs is the semantic statement, before any engine's form is written:
    the call it holds is one the validator lets through (V007)."""
    from provisa.compiler.sql_validator import _check_server_functions

    lm = _model()
    compiled = compile_sparql(
        f"{PREFIXES}SELECT ?x WHERE {{ ?s p:name ?n BIND({function}(?n) AS ?x) }}",
        build_vocabulary(lm, BASE, _TYPES, _COLUMNS),
        lm,
    )
    assert compiled.ast is not None
    sql, _, _ = cypher_to_sql(compiled.ast, lm, {})
    written = sql.sql(dialect="postgres").lower()
    name = "provisa_text_hash(" if function in HASHES else "provisa_uri_encode("
    assert name in written
    assert _check_server_functions(sql) == []
