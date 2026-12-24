# Copyright (c) 2026 Kenneth Stott
# Canary: 1b207fe0-cefd-4f50-8703-9c32eed460c7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``id(n)`` for a test that runs a translated statement on a DuckDB of its own (REQ-394).

A served statement has each node number put in it by ``graph_analytics.node_numbers``, which reads
the control plane's registry (tests/unit/test_node_numbers.py runs that). A test of the translation
has no control plane: its DuckDB answers the marker from a registry it holds, by the same rules --
one number per graph identity, and a session node's own number negated.
"""

from __future__ import annotations

import duckdb

from provisa.gql.translator_types import NODE_NUMBER


def register(con: duckdb.DuckDBPyConnection) -> dict[str, int]:
    """Give ``con`` the node number function; the registry it numbers by."""
    numbers: dict[str, int] = {}

    def number(identity: str) -> int:
        key = identity.rsplit("|", 1)[-1]
        if key.startswith("e:"):
            return -int(key[2:])
        return numbers.setdefault(identity, 1001 + len(numbers))

    held = "SELECT 1 FROM duckdb_functions() WHERE function_name = lower(?)"
    if con.execute(held, [NODE_NUMBER]).fetchall():
        con.remove_function(NODE_NUMBER)  # a connection a module's tests share
    con.create_function(NODE_NUMBER, number, ["VARCHAR"], "BIGINT")
    return numbers
