# Copyright (c) 2026 Kenneth Stott
# Canary: 3c3f5b30-11e0-4925-8113-f13d0ac6df17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The lists of functions a statement may call beside PostgreSQL's (REQ-870), held to the engines
that ship them, and the names sqlglot reads as nodes of its own, held to what it writes them as."""

# Requirements: REQ-870, REQ-1156

from __future__ import annotations

import re

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler import shipped_functions as shipped
from provisa.compiler.called_functions import _GRAMMAR, _typed_names, is_shipped
from provisa.compiler.sql_validator import READ, postgres_functions
from provisa.transpiler.server_functions import (
    CLICKHOUSE_SERVER,
    CLICKHOUSE_SERVER_TABLES,
    DUCKDB_SERVER,
)

_WORD = re.compile(r"[a-z_][a-z_0-9]*")


def test_duckdbs_list_is_what_duckdb_ships():
    rows = duckdb.connect().execute(
        "SELECT DISTINCT lower(function_name) FROM duckdb_functions() "
        "WHERE function_type IN ('scalar', 'aggregate', 'macro', 'window')"
    )
    ships = {name for (name,) in rows.fetchall() if _WORD.fullmatch(name)}
    assert shipped.DUCKDB | DUCKDB_SERVER == ships - postgres_functions()
    assert not shipped.DUCKDB & DUCKDB_SERVER


def test_duckdbs_types_are_what_duckdb_ships():
    rows = duckdb.connect().execute("SELECT DISTINCT lower(type_name) FROM duckdb_types()")
    assert shipped.DUCKDB_TYPES == {name for (name,) in rows.fetchall() if _WORD.fullmatch(name)}


def test_clickhouses_types_are_what_clickhouse_ships():
    import chdb

    said = str(chdb.query("SELECT lower(name) FROM system.data_type_families", "TSV"))
    assert shipped.CLICKHOUSE_TYPES == {n for n in said.splitlines() if _WORD.fullmatch(n)}


@pytest.mark.parametrize("name", sorted(shipped.DUCKDB_BOUND))
def test_duckdb_answers_the_names_it_does_not_list(name):
    con = duckdb.connect()
    said = ""
    try:
        con.execute(f"SELECT {name}(a, a) FROM (SELECT 1 AS a) GROUP BY a")
    except duckdb.Error as refusal:
        said = str(refusal)
    assert "does not exist" not in said, said
    listed = "SELECT count(*) FROM duckdb_functions() WHERE lower(function_name) = ?"
    assert con.execute(listed, [name]).fetchone() == (0,)


def _chdb(query: str) -> set[str]:
    import chdb

    return {line.strip('"').lower() for line in str(chdb.query(query, "CSV")).split()}


#: What ClickHouse ships where it is built with ICU, which its macOS build is not.
_OF_ICU = {
    f"{name}utf8" for name in ("casefold", "lower", "removeaccents", "removediacritics", "upper")
} | {
    "convertcharset",
    *(f"normalizeutf8{form}" for form in ("nfc", "nfd", "nfkc", "nfkccasefold", "nfkd")),
}


def test_clickhouses_lists_are_what_clickhouse_ships():
    of = "SELECT name FROM system.functions WHERE origin = 'System' AND "
    live = _chdb(of + "NOT is_aggregate") - postgres_functions()
    # A name ClickHouse adds is in neither list until it is judged: served, or the engine's own.
    assert shipped.CLICKHOUSE | CLICKHOUSE_SERVER == live | _OF_ICU
    assert not shipped.CLICKHOUSE & CLICKHOUSE_SERVER
    assert shipped.CLICKHOUSE_AGGREGATES == _chdb(of + "is_aggregate")
    combinators = _chdb("SELECT name FROM system.aggregate_function_combinators")
    assert set(shipped.CLICKHOUSE_COMBINATORS) == combinators


#: The names ClickHouse shares with PostgreSQL, each a function of its arguments or of the session
#: Provisa gives the statement: served as PostgreSQL's.
_SHARED = frozenset(
    """
    abs acos acosh age any_value array_agg array_position array_remove array_to_string ascii
    asin asinh atan atan2 atanh avg bit_and bit_or bit_xor bitand bitnot bitor bitshiftleft
    bitshiftright bitxor bool_and bool_or cardinality cbrt ceil ceiling char char_length
    character_length concat concat_ws corr cos cosh count covar_pop covar_samp cume_dist
    current_database current_schema current_schemas current_setting current_user date date_bin
    date_trunc degrees dense_rank erf erfc exp extract factorial first_value floor format
    format_type gcd initcap isfinite json_array_length lag last_value lcm lead left length like
    ln log log10 lower lpad ltrim max md5 min mod notlike now nth_value ntile octet_length
    overlay path percent_rank pg_get_userbyid pg_table_is_visible pi position pow power radians
    rank regexp_instr regexp_like regexp_matches regexp_replace regexp_substr regr_avgx
    regr_avgy regr_count regr_intercept regr_r2 regr_slope regr_sxx regr_sxy regr_syy repeat
    replace reverse right round row_number rpad rtrim session_user sha224 sha256 sha384 sha512
    sign sin sinh sqrt starts_with stddev stddev_pop stddev_samp string_agg substr substring sum
    tan tanh timestamp timezone to_hex translate trunc unnest upper var_pop var_samp version
    width_bucket
    """.split()
)


def test_a_name_clickhouse_shares_with_postgresql_is_judged():
    live = _chdb("SELECT name FROM system.functions WHERE origin = 'System'")
    assert live & postgres_functions() == _SHARED


#: ClickHouse's table functions that answer from their arguments alone. None is a relation a
#: statement may read (V006), so none is refused by name.
_ROWS_OF_ARGUMENTS = frozenset(
    """
    format fuzzjson fuzzquery generate_series generaterandom generateseries null numbers
    numbers_mt primes sqlstandardvalues values zeros zeros_mt
    """.split()
)
#: Those of some builds of ClickHouse alone.
_OF_SOME_BUILDS = re.compile(r"(deltalake|hdfs|iceberghdfs|paimonhdfs)[a-z0-9]*")


def test_every_table_function_of_clickhouse_is_judged():
    live = _chdb("SELECT name FROM system.table_functions")
    assert live - _ROWS_OF_ARGUMENTS <= CLICKHOUSE_SERVER_TABLES
    assert not _ROWS_OF_ARGUMENTS & CLICKHOUSE_SERVER_TABLES
    stale = CLICKHOUSE_SERVER_TABLES - live
    assert not [name for name in stale if not _OF_SOME_BUILDS.fullmatch(name)], stale


def test_an_engines_own_functions_are_none_of_postgresqls():
    own = DUCKDB_SERVER | CLICKHOUSE_SERVER | CLICKHOUSE_SERVER_TABLES
    assert not own & (postgres_functions() | _GRAMMAR)


@pytest.mark.parametrize(
    ("name", "dialect", "ships"),
    [
        ("lower", "postgres", True),
        ("coalesce", "postgres", True),
        ("list_sum", "duckdb", True),
        ("list_sum", "postgres", False),
        ("sumif", "clickhouse", True),
        ("uniqexactmergestate", "clickhouse", True),
        ("sumif", "postgres", False),
        ("hidden_upif", "clickhouse", False),
        ("approx_percentile", "trino", True),
        ("st_intersects", "postgres", True),
        ("st_estimatedextent", "postgres", False),
        ("similarity", "postgres", False),
        ("crosstab", "postgres", False),
        ("hidden_up", "snowflake", False),
    ],
)
def test_what_an_engine_ships(name, dialect, ships):
    assert is_shipped(name, dialect) is ships


def _read_as_its_own_node() -> dict[str, exp.Expr]:
    """Each name sqlglot reads as a node of its own, with that node."""
    found: dict[str, exp.Expr] = {}
    for name in READ.Parser.FUNCTIONS:
        for count in range(5):
            args = ", ".join("abcde"[:count])
            try:
                tree = sqlglot.parse_one(f"SELECT {name}({args})", read=READ)
                tree.sql(dialect="postgres")
            except Exception:  # noqa: BLE001, S112 -- it takes other arguments: nothing is sent on
                continue
            call = tree.expressions[0]
            if isinstance(call, exp.Func) and not isinstance(call, exp.Anonymous):
                found[name.lower()] = call
                break
    return found


def unjudged_names() -> dict[str, list[str]]:
    """The names sent on as a call of another database's function and judged by none."""
    unjudged = {}
    for name, call in _read_as_its_own_node().items():
        written = call.sql(dialect="postgres").lower()
        sent = set(re.findall(r"([a-z_][a-z_0-9]*)\(", written))
        foreign = sent - postgres_functions() - _GRAMMAR
        if foreign and not _typed_names(call):
            unjudged[name] = sorted(foreign)
    return unjudged


def test_a_name_with_a_node_of_its_own_is_judged_where_it_is_sent_on_as_a_call():
    """One written in PostgreSQL as a call of a function PostgreSQL does not ship reaches a source
    as that name, so it is judged by name as one sqlglot does not know is."""
    assert unjudged_names() == {}
