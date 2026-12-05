# Copyright (c) 2026 Kenneth Stott
# Canary: 6b2d8e15-4f7a-4c39-a1e0-9d3c5b7f2a48
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Statements written for a driver as the DIRECT path writes them (REQ-913): a PostgreSQL
statement lowered for the driver's dialect and written in its bind style with its values."""

# Requirements: REQ-913

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from provisa.transpiler.bind_style import BindStyle, BoundStatement
from provisa.transpiler.transpile import lowered_statement


def bound(
    sql: str, values: Sequence[Any] = (), *, style: BindStyle, dialect: str = "postgres"
) -> BoundStatement:
    """``sql`` (PostgreSQL, its values ``$1`` ... ``$N``) written for a driver of ``style`` in
    ``dialect``; a statement with no values is the driver's own text (``BoundStatement.native``)."""
    if not values:
        return BoundStatement.native(sql)
    return lowered_statement(sql, dialect, generated=False).bound(style, values)


def native(sql: str) -> BoundStatement:
    """``sql`` as its author wrote it in the driver's own SQL, with no values."""
    return BoundStatement.native(sql)
