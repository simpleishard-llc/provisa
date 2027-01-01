# Copyright (c) 2026 Kenneth Stott
# Canary: 9759d3c7-c978-4433-a281-21c805d8cd21
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The derived table a compiled DISTINCT or GROUP BY over graph values reads its rows from
(REQ-347, REQ-349, REQ-350).

The compiler (provisa.gql.graph_rewriter) names each column of it by what it holds, so the
statement stays engine-neutral and no cast is written for an engine that needs none. PostgreSQL
alone has no equality for json: there each JSON column is compared as jsonb, and read back as the
json it is (``compared_as_jsonb``)."""

# Requirements: REQ-347, REQ-349, REQ-350

from __future__ import annotations

import sqlglot.expressions as exp

#: The derived table's alias.
DISTINCT_ROWS = "_distinct_rows"
#: The first letters of its columns: a value every engine compares, a JSON value, a list of them.
VALUE, JSON, JSON_LIST = "_d", "_j", "_l"
#: What PostgreSQL holds a JSON column as, and what it compares it as.
_TYPES = {JSON: ("JSON", "JSONB"), JSON_LIST: ("JSON[]", "JSONB[]")}


def compared_as_jsonb(tree: exp.Expr) -> exp.Expr:
    """``tree`` for a PostgreSQL server: each JSON column of a compiled DISTINCT's or GROUP BY's
    rows compared as jsonb, and read as json by the SELECT over them."""
    for rows in tree.find_all(exp.Subquery):
        if rows.alias != DISTINCT_ROWS:
            continue
        for projection in rows.this.expressions:
            types = _TYPES.get(projection.alias[:2])
            if types is not None:
                projection.set("this", exp.cast(projection.this, types[1], dialect="postgres"))
    for column in list(tree.find_all(exp.Column)):
        types = _TYPES.get(column.name[:2]) if column.table == DISTINCT_ROWS else None
        # A grouping key stays the jsonb it is compared as.
        if types is not None and not isinstance(column.parent, exp.Group):
            column.replace(exp.cast(column.copy(), types[0], dialect="postgres"))
    return tree
