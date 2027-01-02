# Copyright (c) 2026 Kenneth Stott
# Canary: 88eeae5a-1358-45f8-89ed-8a7cffdc5381
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Nested string calls written in SQL whose size is linear in their depth (REQ-2236). A form that
reads its argument more than once evaluates it once (matching.once: a lambda's parameter), so a
call nested in another's text is written once per level, not once per reading: DuckDB's
regexp_replace walk (regex._duckdb_every) and Trino's replace (trino_texts.replaced) copied it at
every level, and 14 levels of the entity normalization rules grew a statement past 40 GB. Each
depth's size is checked before the next is written, so a form that grows by a power of the depth
fails at the first level past its bound instead of writing the next."""

# Requirements: REQ-2236

from __future__ import annotations

import re

import duckdb
import pytest

from provisa.transpiler.transpile import transpile, transpile_to_duckdb

DEPTH = 20
#: The most a level may add to the statement, as a multiple of one call's own form: a level's
#: form is written once, and only its operand is the level below.
PER_LEVEL = 1.5


def _nested(call: str, depth: int, value: str = "s") -> str:
    """``call`` ({} the text) nested ``depth`` deep around ``value``."""
    for _ in range(depth):
        value = call.format(value)
    return value


def _query(call: str, depth: int) -> str:
    return f"SELECT {_nested(call, depth)} AS v FROM t"


CALLS = {
    # The empty-match walk on DuckDB, every level's operand a call of the level below.
    "regexp_replace": "regexp_replace({}, 'a|', 'X', 'g')",
    # The empty text to replace, read on Trino by a CASE of its operand.
    "replace": "replace({}, c, 'd')",
}


#: The depth each dialect is read to. ClickHouse's statement is parsed again after it is written
#: (clickhouse.typed_null_columns), and sqlglot's parser recurses past Python's limit on any call
#: nested some 38 deep (lower of lower), sooner where a level nests more (14 deep here): a limit of
#: its own, apart from the size each level adds.
DEPTHS = {"duckdb": DEPTH, "trino": DEPTH, "presto": DEPTH, "clickhouse": 12}


@pytest.mark.parametrize("dialect", sorted(DEPTHS))
@pytest.mark.parametrize("name", sorted(CALLS))
def test_nested_calls_grow_linearly_with_depth(name: str, dialect: str):
    call = CALLS[name]
    one = len(transpile(_query(call, 1), dialect, generated=False))
    for depth in range(2, DEPTHS[dialect] + 1):
        size = len(transpile(_query(call, depth), dialect, generated=False))
        bound = one * (1 + PER_LEVEL * (depth - 1))
        assert size <= bound, f"{name} on {dialect}: {size} characters at depth {depth} > {bound}"


@pytest.mark.parametrize("dialect", ["trino", "presto"])
def test_a_nested_split_part_grows_linearly_with_depth_on_trino(dialect: str):
    """Its text is read for its NULL, its empty delimiter and its split, and evaluated once."""
    call = "split_part({}, c, n)"
    one = len(transpile(_query(call, 1), dialect, generated=False))
    for depth in range(2, DEPTH + 1):
        size = len(transpile(_query(call, depth), dialect, generated=False))
        assert size <= one * (1 + PER_LEVEL * (depth - 1)), f"{dialect}, depth {depth}: {size}"


def test_trino_replace_of_a_regexp_replace_reads_its_g_flag():
    """replace is read before any pattern (Rewrite.first): its operand is rewritten first, so a
    regexp_replace inside it has PostgreSQL's g flag read (Trino's replaces every match) and an
    inner replace its own form."""
    sql = "SELECT replace(replace(regexp_replace(s, 'a', 'X', 'g'), '', 'q'), 'c', 'd') AS v FROM t"
    written = transpile(sql, "trino", generated=False)
    assert "'g'" not in written
    assert written == (
        "SELECT REPLACE(TRANSFORM(ARRAY[REGEXP_REPLACE(s, 'a', 'X')], _bound1 -> CASE WHEN 'q' "
        "IS NULL THEN NULL WHEN '' = '' THEN _bound1 ELSE REPLACE(_bound1, '', 'q') END)[1], "
        "'c', 'd') AS v FROM t"
    )


def test_trino_replace_binds_a_repeated_operand_once():
    sql = "SELECT replace(lower(s), c, 'd') AS v FROM t"
    assert transpile(sql, "trino", generated=False) == (
        "SELECT TRANSFORM(ARRAY[LOWER(s)], _bound1 -> CASE WHEN 'd' IS NULL THEN NULL "
        "WHEN c = '' THEN _bound1 ELSE REPLACE(_bound1, c, 'd') END)[1] AS v FROM t"
    )


#: Each level of the chain run on DuckDB: an empty-match walk that writes a character between every
#: two (the bound operand), then a search that takes them out again, so the text stays short.
_INSERT = "regexp_replace({}, 'b|', '-', 'g')"
_REMOVE = "regexp_replace({}, '-+', '', 'g')"
_TEXTS = ["abc", "", "bbb", None]


def _postgresql(text: str | None) -> str | None:
    """PostgreSQL's answer of the chain: its search replaces an empty match at the end of a
    non-empty one, as Python's re.sub does (3.7 on)."""
    if text is None:
        return None
    for level in range(DEPTH):
        text = re.sub("b|", "-", text) if level % 2 == 0 else re.sub("-+", "", text)
    return text


def test_duckdb_runs_twenty_nested_levels_with_postgresqls_answer():
    chain = "s"
    for level in range(DEPTH):
        chain = (_INSERT if level % 2 == 0 else _REMOVE).format(chain)
    rows = ", ".join("(NULL)" if t is None else f"('{t}')" for t in _TEXTS)
    sql = f"SELECT {chain} AS v FROM (VALUES {rows}) AS t(s)"
    written = transpile_to_duckdb(sql, generated=False)
    got = [row[0] for row in duckdb.connect().execute(written).fetchall()]
    assert got == [_postgresql(t) for t in _TEXTS]


def test_duckdb_runs_twenty_nested_replaces():
    chain = _nested("replace({}, 'ab', 'ba')", DEPTH)
    written = transpile_to_duckdb(
        f"SELECT {chain} AS v FROM (VALUES ('aab')) AS t(s)", generated=False
    )
    want = "aab"
    for _ in range(DEPTH):
        want = want.replace("ab", "ba")
    assert duckdb.connect().execute(written).fetchone()[0] == want


def test_operands_holding_subqueries_are_never_bound_in_a_duckdb_lambda():
    """Each operand of array_cat is read twice by its form; a subquery operand is written where it
    is read, never bound by a binder a second binder's lambda would hold (DuckDB refuses a
    subquery in a lambda). A Cypher ``[(n)-[:T|U]->() | 1]`` concatenates two such lists."""
    written = transpile_to_duckdb(
        "SELECT array_cat(ARRAY(SELECT 1), ARRAY(SELECT 2)) AS v", generated=True
    )
    assert "LAMBDA" not in written.upper()
    assert duckdb.connect().execute(written).fetchone()[0] == [1, 2]
