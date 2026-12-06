# Copyright (c) 2026 Kenneth Stott
# Canary: 820f23b6-b00d-4b4f-a5c8-bb0db1d0c0b7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: a Cypher statement's comments ride on its SQL tree as node comments, never as line
comments written ahead of its text, and the statement's semantic form is made on the tree.

The node they are put on is the one SQLGlot's parser gives a statement's leading comments to, so
the statement written for the pipeline is the text the earlier line-comment prefix became once
read: the same comments in the same places."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlglot

from provisa.api.rest.cypher_router import CypherRequest, _build_sql_from_ast

_SHAPES = [
    'SELECT "n"."id" FROM "s"."t" AS "n"',
    "SELECT 1 UNION SELECT 2",
    "SELECT 1 UNION ALL SELECT 2 UNION SELECT 3 ORDER BY 1 LIMIT 3",
    "(SELECT 1) UNION SELECT 2",
    'WITH "x" AS (SELECT 1 AS "a") SELECT "a" FROM "x"',
    'WITH "x" AS (SELECT 1 AS "a") SELECT "a" FROM "x" UNION SELECT 2',
    'SELECT /* kept */ "a" FROM "t"',
]
_COMMENTS = ["@provisa cache=true", "a person's note"]


def _built(shape: str, comments: list[str]) -> str:
    tree = sqlglot.parse_one(shape, read="postgres")
    result = _build_sql_from_ast(
        SimpleNamespace(comments=comments),
        None,
        CypherRequest(query="MATCH (n) RETURN n"),
        lambda ast, label_map, params: (tree, [], {}),
        lambda sql_ast, graph_vars, label_map: sql_ast,
        "admin",
        SimpleNamespace(),
    )
    assert isinstance(result, tuple), result
    built, _params, _vars = result
    assert built is tree, "the translated tree itself is handed on, never its text"
    return built.sql(dialect="postgres")


@pytest.mark.parametrize("shape", _SHAPES)
def test_the_comments_are_where_a_parse_of_the_old_prefix_put_them(shape):
    rendered = sqlglot.parse_one(shape, read="postgres").sql(dialect="postgres")
    prefixed = "\n".join(f"-- {c}" for c in _COMMENTS) + "\n" + rendered
    expected = sqlglot.parse_one(prefixed, read="postgres").sql(dialect="postgres")
    assert _built(shape, _COMMENTS) == expected


@pytest.mark.parametrize("shape", _SHAPES)
def test_a_statement_without_comments_is_the_translation_as_written(shape):
    assert _built(shape, []) == sqlglot.parse_one(shape, read="postgres").sql(dialect="postgres")


def test_no_comment_is_written_as_a_line_comment():
    assert "--" not in _built(_SHAPES[0], _COMMENTS)
