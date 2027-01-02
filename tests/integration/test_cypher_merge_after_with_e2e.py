# Copyright (c) 2026 Kenneth Stott
# Canary: 9f75e6df-ea07-414e-9c0c-85989ab1c352
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2176: a MERGE after a WITH that dropped a variable makes what it does not match and
matches it after, over HTTP, on the DuckDB and pg engines."""

# Requirements: REQ-2176

from __future__ import annotations

import pytest

from tests.integration.test_cypher_session_union_e2e import _http, server

__all__ = ["server"]

pytestmark = [pytest.mark.integration]


def _kept(boot, label: str) -> list[int]:
    return [r["k"] for r in _http(boot, f"MATCH (n:{label}) RETURN n.k AS k ORDER BY k")["rows"]]


@pytest.mark.parametrize(
    ("label", "statement"),
    [
        (
            "Unwound",
            "MATCH (o:Orders) WITH collect(o.id) AS ids UNWIND ids AS x MERGE (n:Unwound {k: x})",
        ),
        ("Renamed", "MATCH (o:Orders) WITH o.id AS x MERGE (o:Renamed {k: x})"),
        (
            "Starred",
            "MATCH (o:Orders) WITH * UNWIND [o.id] AS x MERGE (n:Starred {k: x})",
        ),
    ],
)
def test_a_merge_after_a_with_makes_then_matches(server, label, statement):  # noqa: F811
    _http(server, statement)
    assert _kept(server, label) == [1, 2]
    _http(server, statement)
    assert _kept(server, label) == [1, 2]
