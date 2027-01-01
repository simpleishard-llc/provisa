# Copyright (c) 2026 Kenneth Stott
# Canary: 90d4c7be-1f52-4b6a-a3d9-7c28e6015bfa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ClickHouse's ``join_use_nulls``, on for what Provisa sends (REQ-912, REQ-986).

Off, its default, the side of an outer join with no matching row reads as its type's default (0, an
empty string) where PostgreSQL reads NULL. The engine's own connections carry it with every
statement. A source's carry it with a statement that holds an outer join and with no other: a view
of the source's owner that was made with it off and holds an outer join itself is refused under it
(INCORRECT_QUERY), and a ``readonly = 1`` user may change no setting.

Leaf module: sqlglot only.
"""

# Requirements: REQ-912, REQ-986

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlglot.expressions as exp

if TYPE_CHECKING:
    from provisa.transpiler.bind_style import BoundStatement

SETTING = "join_use_nulls"
ON = "1"


def settings_of(statement: BoundStatement) -> dict[str, str]:
    """The settings ``statement`` is sent to a source with: :data:`SETTING` where its tree holds an
    outer join, else none."""
    tree = statement.lowered
    if tree is None:
        raise TypeError("a statement a driver composed itself has no tree to read")
    outer = any(
        (join.args.get("side") or "").upper() in ("LEFT", "RIGHT", "FULL")
        for join in tree.find_all(exp.Join)
    )
    return {SETTING: ON} if outer else {}
