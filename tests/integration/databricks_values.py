# Copyright (c) 2026 Kenneth Stott
# Canary: 8b40c7e5-61d2-4fa9-9c3e-27f1a05d84b6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The values and the marker text both Databricks paths (the engine and the direct driver) are
tested with live (REQ-913)."""

# Requirements: REQ-913

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

#: Text that reads as a parameter in some bind style, each inside a string: it is that string's.
MARKERS = ["$2", ":p1", "${1}", "?", "%(p1)s", "50%"]

#: A bound value that itself reads as parameters.
MARKER_VALUE = "it's $1 :p1 ? %(p1)s"

#: ``$2`` ahead of ``$1``, and every marker as a string literal of the statement.
MARKER_STATEMENT = "SELECT $2 AS b, $1 AS a, " + ", ".join(
    f"'{marker}' AS m{i}" for i, marker in enumerate(MARKERS)
)

#: One value of each kind a query binds that is not plain text or a whole number.
TYPED: dict[str, Any] = {
    "null": None,
    "list": ["west", "it's ?", "a\\b\n%(p1)s ${1}", None],
    "list of a thousand": list(range(1000)),
    "empty list": [],
    "date": dt.date(2026, 1, 2),
    "decimal": Decimal("-1234.50"),
    "zoned timestamp": dt.datetime(
        2026, 1, 2, 3, 4, 5, 600, tzinfo=dt.timezone(dt.timedelta(hours=-5))
    ),
}


def assert_markers_unchanged(row: dict[str, Any]) -> None:
    """``row`` is :data:`MARKER_STATEMENT`'s, run with ``[7, MARKER_VALUE]``."""
    assert (int(row["a"]), row["b"]) == (7, MARKER_VALUE)
    assert [row[f"m{i}"] for i in range(len(MARKERS))] == MARKERS


def assert_same_value(got: Any, sent: Any) -> None:  # noqa: ANN401 -- any bound value
    """``got`` is ``sent`` read back: an array as its elements, a timestamp as its instant."""
    if isinstance(sent, list):
        assert list(got) == sent
    else:
        assert got == sent
