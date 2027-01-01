# Copyright (c) 2026 Kenneth Stott
# Canary: 2a6f93d8-b10e-4c75-a4d2-7e58c0913fb6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SPARQL's hash functions and ENCODE_FOR_URI as each engine is sent them (REQ-2135,
provisa.transpiler.digests): replayed on DuckDB and PostgreSQL, refused by name where an engine has
no form, and left to the engine where a source has none. The other engines' replay is
tests/integration/test_text_digests_on_engines.py."""

# Requirements: REQ-2135

from __future__ import annotations

import pytest
import sqlglot

from provisa.transpiler.digests import FORMS, PRODUCTS
from provisa.transpiler.function_macros import FunctionRefused
from provisa.transpiler.router import Route, decide_route
from provisa.transpiler.transpile import transpile, transpile_to_duckdb, transpile_to_trino
from tests.unit.test_crypto_hashes import (  # noqa: F401 -- fixtures: DuckDB as the engine opens it
    con,
    crypto_extension,
    crypto_staged,
)
from tests.unit.text_digest_values import FUNCTIONS, call, expected, refused_and_wrong


def test_duckdb_answers_every_function(con):  # noqa: F811
    assert refused_and_wrong(lambda sql: con.execute(sql).fetchall(), "duckdb") == ([], {})


def test_postgres_answers_all_but_sha1(embedded_postgres):
    import psycopg

    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as conn:
        run = lambda sql: conn.execute(sql).fetchall()  # noqa: E731
        assert refused_and_wrong(run, "postgres") == (["SHA1"], {})


def test_postgres_encodes_an_aggregate_a_group_and_a_function_of_itself(embedded_postgres):
    """The form is a subquery: its argument is read in the statement around it."""
    import psycopg

    of = "(SELECT 'a b' AS v UNION ALL SELECT 'é' AS v) AS t"
    cases = {
        f"SELECT {call('ENCODE_FOR_URI', 'max(v)')} AS h FROM {of}": ["%C3%A9"],
        f"SELECT string_agg({call('ENCODE_FOR_URI', 'v')}, ',' ORDER BY v) AS h FROM {of}": [
            "a%20b,%C3%A9"
        ],
        f"SELECT {call('ENCODE_FOR_URI', 'v')} AS h FROM {of} "
        f"GROUP BY {call('ENCODE_FOR_URI', 'v')} ORDER BY h": ["%C3%A9", "a%20b"],
        "SELECT " + call("ENCODE_FOR_URI", call("ENCODE_FOR_URI", "v")) + f" AS h FROM {of} "
        "WHERE v = 'é'": ["%25C3%25A9"],
    }
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as conn:
        for sql, want in cases.items():
            got = conn.execute(transpile(sql, "postgres", generated=True)).fetchall()
            assert sorted(h for (h,) in got) == sorted(want), sql


@pytest.mark.parametrize("dialect", ["trino", "duckdb"])
@pytest.mark.parametrize("function", FUNCTIONS)
def test_each_engines_own_lowering_writes_the_same_form(dialect, function):
    sql = f"SELECT {call(function, 'v')} AS h FROM t"
    own = {"trino": transpile_to_trino, "duckdb": transpile_to_duckdb}[dialect]
    if function not in FORMS[dialect]:
        with pytest.raises(FunctionRefused, match=rf"^{function}\(\) has no form on {dialect}$"):
            own(sql, generated=True)
        return
    assert own(sql, generated=True) == transpile(sql, dialect, generated=True)
    assert "provisa_" not in own(sql, generated=True).lower()


@pytest.mark.parametrize("function", FUNCTIONS)
@pytest.mark.parametrize(
    "dialect", ["snowflake", "bigquery", "databricks", "oracle", "exasol", "sqlite", "redshift"]
)
def test_an_engine_with_no_form_refuses_the_function_by_name(dialect, function):
    with pytest.raises(FunctionRefused, match=rf"^{function}\(\) has no form on {dialect}$"):
        transpile(f"SELECT {call(function, 'v')} AS h FROM t", dialect, generated=True)


def test_a_product_with_no_form_is_the_one_named():
    sql = f"SELECT {call('SHA256', 'v')} AS h FROM t"
    for product in ("opengauss", "greenplum"):
        assert "SHA256" not in PRODUCTS[product]
        with pytest.raises(FunctionRefused, match=rf"^SHA256\(\) has no form on {product}$"):
            transpile(sql, "postgres", generated=True, engine_kind=product)


@pytest.mark.parametrize(
    "written", ["provisa_text_hash(v)", "provisa_text_hash(v, 'crc')", "provisa_text_hash(v, v)"]
)
def test_a_call_naming_no_hash_function_is_refused(written):
    with pytest.raises(FunctionRefused, match="^provisa_text_hash"):
        transpile(f"SELECT {written} AS h FROM t", "duckdb", generated=False)


def _reason(source_type: str, dialect: str, function: str) -> str | None:
    """Why a read of one source is the engine's; None where the source answers it."""
    sql = f"SELECT {call(function, 'v')} AS h FROM t"
    decision = decide_route(
        {"s"},
        {"s": source_type},
        {"s": dialect},
        statement=sql,
        tree=sqlglot.parse_one(sql, read="postgres"),
        operator_floor={},
    )
    return None if decision.route == Route.DIRECT else decision.reason


@pytest.mark.parametrize(
    ("source_type", "dialect", "left_to_the_engine"),
    [
        ("postgresql", "postgres", {"SHA1"}),
        ("greenplum", "postgres", {"SHA1", "SHA256", "SHA384", "SHA512"}),
        ("mysql", "mysql", {"ENCODE_FOR_URI"}),
        ("sqlserver", "tsql", {"SHA384", "ENCODE_FOR_URI"}),
        ("snowflake", "snowflake", set(FUNCTIONS)),
        # The crypto extension is the engine's own connection's, not a source's.
        ("duckdb", "duckdb", {"SHA384", "SHA512"}),
    ],
)
def test_a_source_that_does_not_compute_one_leaves_it_to_the_engine(
    source_type, dialect, left_to_the_engine
):
    reasons = {f: _reason(source_type, dialect, f) for f in FUNCTIONS}
    assert reasons == {
        f: f"landed: dialect_supports: source 's' cannot run {f}"
        if f in left_to_the_engine
        else None
        for f in FUNCTIONS
    }


def test_the_oracle_is_the_suites_own_answer():
    """The W3C suite's expected results (functions/sha1-02, sha256-02, encode01-non-bmp)."""
    assert expected("SHA1", "食") == "d46696735b6a09ff407bfc1a9407e008840db9c9"
    assert expected("SHA256", "食") == (
        "0fbe868d1df356ca9df7ebff346da3a56280e059a7ea81186ef885b140d254ee"
    )
    assert expected("ENCODE_FOR_URI", "👪") == "%F0%9F%91%AA"
