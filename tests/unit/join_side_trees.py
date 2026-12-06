# Copyright (c) 2026 Kenneth Stott
# Canary: fdc4654d-63e4-4ce7-a575-6d025dcd87c7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A computed join side for a test, written as SQL with ``{alias}`` for its table, as the tree
``JoinMeta.source_expr``/``target_expr`` carry (REQ-913): each column of ``{alias}`` names its
table by the alias hole (``sql_types.hole_column``). The pipeline builds these trees directly;
tests write them as text for readability."""

# Requirements: REQ-913

from __future__ import annotations

import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.sql_types import ALIAS_HOLE

_MARK = "__test_alias_hole__"


def side(template: str) -> exp.Expr:
    """``template`` (``{alias}`` for the side's table) as a join side tree with the alias hole."""
    tree = sqlglot.parse_one(template.replace("{alias}", _MARK), read="postgres")
    for column in tree.find_all(exp.Column):
        if column.table == _MARK:
            column.set("table", exp.Placeholder(this=ALIAS_HOLE))
    return tree
