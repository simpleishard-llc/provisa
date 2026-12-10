# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6b0d1e-8a27-4c95-b2e4-71d9c0a85f36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: a ``$<digit>`` is a placeholder as the client wrote it, with no text step before the
statement's one read. PostgreSQL's dollar-quote tag cannot start with a digit, so ``$1,$2`` is two
placeholders, never the start of a dollar quote; ``$$...$$`` and ``$tag$...$tag$`` stay strings."""

# Requirements: REQ-913

from __future__ import annotations

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.sql_validator import READ
from provisa.pgwire.client_statement import ClientStatement


def _placeholders(sql: str) -> list[str]:
    tree = sqlglot.parse_one(sql, read=READ)
    return [p.name for p in tree.find_all(exp.Parameter)]


@pytest.mark.parametrize(
    ("sql", "names"),
    [
        ("SELECT a FROM t WHERE a=$1", ["1"]),
        ("SELECT $1::int", ["1"]),
        ("SELECT a FROM t WHERE a IN ($1,$2)", ["1", "2"]),
        ("SELECT $1||$2", ["1", "2"]),
        ("SELECT $1,$2", ["1", "2"]),
        ("SELECT f($1,$2,$3)", ["1", "2", "3"]),
        ("SELECT $1::int,$2::text", ["1", "2"]),
        ("SELECT a FROM t WHERE a=$10", ["10"]),
    ],
)
def test_a_dollar_digit_is_a_placeholder(sql: str, names: list[str]):
    assert sorted(_placeholders(sql)) == sorted(names)


def test_the_client_statement_reads_joined_placeholders():
    tree = ClientStatement("SELECT a FROM t WHERE a=$1 AND b IN ($2,$3)").tree()
    assert tree is not None
    assert sorted(p.name for p in tree.find_all(exp.Parameter)) == ["1", "2", "3"]


def test_a_cast_placeholder_keeps_its_cast():
    tree = sqlglot.parse_one("SELECT $1::int,$2::text", read=READ)
    casts = [c for c in tree.find_all(exp.Cast) if isinstance(c.this, exp.Parameter)]
    assert [c.this.name for c in casts] == ["1", "2"]


def test_the_concatenation_is_of_two_placeholders():
    tree = sqlglot.parse_one("SELECT $1||$2", read=READ)
    concat = tree.find(exp.DPipe)
    assert concat is not None
    assert isinstance(concat.this, exp.Parameter)
    assert isinstance(concat.expression, exp.Parameter)


@pytest.mark.parametrize(
    ("sql", "text"),
    [
        ("SELECT $$ $1,$2 $$", " $1,$2 "),
        ("SELECT $q$ $1,$2 $q$", " $1,$2 "),
        ("SELECT $tag$it's$tag$", "it's"),
        ("SELECT $$$$", ""),
    ],
)
def test_a_dollar_quote_is_a_string(sql: str, text: str):
    tree = sqlglot.parse_one(sql, read=READ)
    literal = tree.find(exp.RawString)
    assert literal is not None
    assert literal.this == text
    assert not list(tree.find_all(exp.Parameter))


def test_a_dollar_quote_beside_a_placeholder():
    tree = sqlglot.parse_one("SELECT $q$ $1,$2 $q$,$3", read=READ)
    assert [p.name for p in tree.find_all(exp.Parameter)] == ["3"]
    assert [raw.this for raw in tree.find_all(exp.RawString)] == [" $1,$2 "]
