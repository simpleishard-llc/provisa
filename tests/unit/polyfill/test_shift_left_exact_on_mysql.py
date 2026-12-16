# Copyright (c) 2026 Kenneth Stott
# Canary: 881bc23a-afa4-4a19-bdbd-be16d166ebba
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""int8shl on the MySQL family answers PostgreSQL's exact bigint (REQ-2236).

The form multiplies by 2 to the shift count. A dialect's POWER is a double, and MySQL's cast of a
double to DECIMAL keeps 17 significant digits: 2**57 (144115188075855872) is read as
144115188075855870, so int8shl(-7, -7) answered -1008806316530991090 for PostgreSQL's
-1008806316530991104 (Conformance (functions) run 49697244754). Each power the form takes is at
most 2**32, which every double and every such cast holds exactly."""

# Requirements: REQ-2236

from __future__ import annotations

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.transpiler.transpile import transpile

pytestmark = pytest.mark.unit

_INT8SHL = 'SELECT pg_catalog."int8shl"(({a})::bigint, ({b})::integer) AS v'


def _greatest_power(node: exp.Expr) -> int:
    """The greatest power of 2 an exponent may name: a mask's, else unbounded."""
    if isinstance(node, exp.Paren):
        return _greatest_power(node.this)
    if isinstance(node, exp.BitwiseAnd) and isinstance(node.expression, exp.Literal):
        return int(node.expression.this)
    return 1 << 64


@pytest.mark.parametrize("dialect", ["mysql", "tsql", "oracle"])
def test_each_power_of_two_is_one_a_double_holds_exactly(dialect):
    written = transpile(_INT8SHL.format(a=-7, b=-7), dialect, generated=False)
    powers = list(sqlglot.parse_one(written, read=dialect).find_all(exp.Pow))
    assert powers
    assert all(_greatest_power(p.expression) <= 32 for p in powers), written


@pytest.mark.parametrize(
    "a,b,answer",
    [
        (-7, -7, -1008806316530991104),
        (1, 63, -9223372036854775808),
        (3, 31, 6442450944),
        (5, 0, 5),
        (-1, 64, -1),
    ],
)
def test_the_form_answers_postgresqls_bigint(a, b, answer):
    written = transpile(_INT8SHL.format(a=a, b=b), "duckdb", generated=False)
    assert duckdb.sql(written).fetchall() == [(answer,)]
