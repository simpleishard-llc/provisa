# Copyright (c) 2026 Kenneth Stott
# Canary: 8e2e7389-3bfe-476b-acc0-843b66d199e9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a stand-in PostgreSQL source answers of its functions: a command's is the only one of its
name there."""

from __future__ import annotations

from typing import Any

from provisa.executor.result import QueryResult


def catalog_answer(statement: Any) -> QueryResult | None:
    """The answer where ``statement`` asks the catalog for a name's functions; None for another."""
    if "pg_proc" not in statement.text:
        return None
    return QueryResult(
        rows=[(["qty"], [], ["integer"], 0, False, [False])],
        column_names=[
            "arg_names",
            "arg_modes",
            "arg_types",
            "defaults",
            "variadic",
            "cast_both_ways",
        ],
    )
