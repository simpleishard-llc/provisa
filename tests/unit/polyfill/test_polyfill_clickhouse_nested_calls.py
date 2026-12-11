# Copyright (c) 2026 Kenneth Stott
# Canary: 6fc226de-b266-4564-b167-dcfb2b53ad95
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement of deeply nested calls reaches ClickHouse written once (REQ-913).

transpile() takes the pipeline's tree and writes it once: no step reads its written text again.
A NULL column is typed on the tree before it is written (clickhouse.typed_null_columns), where it
once read the written ClickHouse SQL back, and sqlglot's parser ran out of stack at about 38
nested calls."""

# Requirements: REQ-913, REQ-2236

from __future__ import annotations

import sqlglot.expressions as exp

from provisa.transpiler.transpile import transpile

_DEPTH = 50


def _nested(depth: int) -> exp.Select:
    """SELECT lower(lower(...(NULL::text)...)) AS v, NULL AS n FROM t, ``depth`` calls deep."""
    value: exp.Expr = exp.cast(exp.null(), exp.DataType.Type.TEXT)
    for _ in range(depth):
        value = exp.Lower(this=value)
    return exp.select(exp.alias_(value, "v"), exp.alias_(exp.null(), "n")).from_("t")


def test_fifty_nested_calls_are_written_for_clickhouse():
    # Each lower() in the fold of the ClickHouse product (REQ-2236, amended 2026-12-05): chDB's
    # translateUTF8 where no product is named, a server's lowerUTF8.
    written = transpile(_nested(_DEPTH), "clickhouse", generated=False)
    assert written.count("translateUTF8(") == _DEPTH, written
    on_server = transpile(
        _nested(_DEPTH), "clickhouse", generated=False, engine_kind="clickhouse-server"
    )
    assert on_server.count("lowerUTF8(") == _DEPTH, on_server


def test_the_null_column_beside_them_is_typed_on_the_tree():
    written = transpile(_nested(_DEPTH), "clickhouse", generated=False)
    assert written.endswith("CAST(NULL AS Nullable(String)) AS n FROM t"), written
