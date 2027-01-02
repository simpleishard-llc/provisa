# Copyright (c) 2026 Kenneth Stott
# Canary: 3d7c1f52-9a68-4e0b-b2c4-6f81d5a7e930
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The work of governing a wide statement grows as the statement does (REQ-1882, REQ-1877).

Counted, never timed: a statement of many UNION arms, or of many joins, is read a number of times
that does not grow with its width."""

# Requirements: REQ-1882, REQ-1877, REQ-603

from __future__ import annotations

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.prepared import _structure, shape_text


def _union(arms: int) -> str:
    return " UNION ALL ".join(
        f"SELECT id, name FROM sales.customers WHERE id = {i:04d}" for i in range(arms)
    )


def _read(sql: str) -> exp.Expr:
    return sqlglot.parse_one(sql, read="postgres")


def test_a_statement_s_shape_is_as_long_as_the_statement():
    """Eight times the arms, each nested in the next, is written in eight times the text."""
    small, large = (len(shape_text(_read(_union(arms)))) for arms in (16, 128))
    assert large <= 9 * small, (small, large)


@pytest.mark.parametrize(
    "one, other",
    [
        ("SELECT a FROM t", 'SELECT "a" FROM t'),
        ("SELECT 'a, b'", "SELECT 'a', 'b'"),
        ("SELECT 1", "SELECT '1'"),
        ("SELECT 'a  b'", "SELECT 'a b'"),
        ("SELECT 'a\n b'", "SELECT 'a\nb'"),
        ("SELECT a FROM t UNION SELECT a FROM u", "SELECT a FROM t UNION ALL SELECT a FROM u"),
        ("SELECT a FROM t ORDER BY a NULLS FIRST", "SELECT a FROM t ORDER BY a NULLS LAST"),
        ("SELECT (a + b) + c", "SELECT a + (b + c)"),
        ("SELECT a /* x */ FROM t", "SELECT a FROM t"),
        ("SELECT CAST(a AS INT)", "SELECT CAST(a AS TEXT)"),
    ],
)
def test_two_trees_are_never_written_alike(one, other):
    assert _structure(_read(one)) != _structure(_read(other))
    assert _structure(_read(one)) == _structure(_read(one))


def test_a_node_s_type_is_part_of_its_structure():
    plain, typed = _read("SELECT a FROM t"), _read("SELECT a FROM t")
    typed.find(exp.Column).type = exp.DataType.build("int")
    assert _structure(plain) != _structure(typed)
