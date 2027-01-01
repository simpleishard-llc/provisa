# Copyright (c) 2026 Kenneth Stott
# Canary: 165c64d2-e537-48d6-9ace-6b9108dd42b8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: a ``POST /data/sql`` statement that answers a nested list's rows is not kept."""

# Requirements: REQ-2404

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from provisa.api import http_sql, kept_reads


def test_a_statement_that_answers_a_nested_list_s_rows_is_pythons():
    """One written as the compiler writes a relationship's rows: its column has a shape for a kind
    (PgRows.kinds), which the statement's encoder does not read."""
    written = SimpleNamespace(names=["id", "links"], integers=[True, False], decimal_arrays=False)
    columns = [(23, 23), (25, object())]
    with pytest.raises(kept_reads.Pythons, match="nested list"):
        http_sql._field(None, columns, None, None, [], cast(Any, written), None)
