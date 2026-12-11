# Copyright (c) 2026 Kenneth Stott
# Canary: d6d5a9f1-10ae-4b03-81b3-b1d7dd9cb933
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913 (amended 2026-12-02): views are expanded on the syntax tree, never by pattern over
text. A reference is a view's only where it is a table node of the view's name in its scope: a CTE
or a derived table named like the view is not it, and neither is a string literal spelled like
it."""

# Requirements: REQ-913, REQ-135

from __future__ import annotations

import sqlglot

from provisa.compiler.view_expand import parsed_view, reads_view
from tests.sql_text import expand_view_refs, statement_tree

_BODY = "SELECT a FROM t WHERE b = 'x'"
_VIEWS = {"city.view_x": _BODY}


def _same(left: str, right: str) -> bool:
    return sqlglot.parse_one(left, read="postgres") == sqlglot.parse_one(right, read="postgres")


def test_cte_named_like_view_is_not_expanded_in_its_scope_only():
    # The outer reference is the view; the one inside the WITH reads the CTE of that name.
    sql = "SELECT a FROM view_x WHERE a IN (WITH view_x AS (SELECT 2 AS a) SELECT a FROM view_x)"
    assert _same(
        expand_view_refs(sql, _VIEWS),
        f'SELECT a FROM ({_BODY}) AS "view_x" '
        "WHERE a IN (WITH view_x AS (SELECT 2 AS a) SELECT a FROM view_x)",
    )


def test_cte_named_like_view_is_not_expanded():
    sql = "WITH view_x AS (SELECT 1 AS a) SELECT a FROM view_x"
    assert expand_view_refs(sql, _VIEWS) == sql
    assert not reads_view(statement_tree(sql), "city.view_x", unqualified=True)


def test_cte_named_like_view_folds_as_postgres_does():
    # Unquoted names fold to lower case: VIEW_X is the CTE view_x.
    sql = "WITH view_x AS (SELECT 1 AS a) SELECT a FROM VIEW_X"
    assert expand_view_refs(sql, _VIEWS) == sql


def test_derived_alias_named_like_view_is_not_expanded():
    sql = "SELECT view_x.a FROM (SELECT 1 AS a) AS view_x"
    assert expand_view_refs(sql, _VIEWS) == sql
    assert not reads_view(statement_tree(sql), "city.view_x", unqualified=True)


def test_string_literal_spelled_like_view_is_kept():
    sql = "SELECT 'city.view_x' AS n, 'FROM city.view_x' AS m FROM city.view_x"
    assert _same(
        expand_view_refs(sql, _VIEWS),
        f"SELECT 'city.view_x' AS n, 'FROM city.view_x' AS m FROM ({_BODY}) AS \"view_x\"",
    )


def test_view_in_a_from_list_is_expanded():
    assert _same(
        expand_view_refs("SELECT * FROM t, view_x", _VIEWS),
        f'SELECT * FROM t, ({_BODY}) AS "view_x"',
    )


def test_alias_column_list_is_carried():
    assert _same(
        expand_view_refs("SELECT * FROM city.view_x AS v(c)", _VIEWS),
        f"SELECT * FROM ({_BODY}) AS v(c)",
    )


def test_nested_view_is_expanded():
    views = {"city.outer_v": "SELECT a FROM city.view_x", **_VIEWS}
    assert _same(
        expand_view_refs("SELECT a FROM city.outer_v", views),
        f'SELECT a FROM (SELECT a FROM ({_BODY}) AS "view_x") AS "outer_v"',
    )


def test_view_definition_parsed_once_each_caller_own_copy():
    first = parsed_view(_BODY)
    second = parsed_view(_BODY)
    assert first == second and first is not second
