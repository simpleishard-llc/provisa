# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 71c8e2f4-0b95-4d3a-8a67-f4d19b52c08e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""On a real Trino an unaliased call is a column of the name it is called by, as PostgreSQL names
it (REQ-2204). PostgreSQL, DuckDB and ClickHouse: tests/unit/test_called_name_columns.py."""

# Requirements: REQ-2204

from __future__ import annotations

import pytest

from provisa.transpiler.transpile import transpile_to_trino
from tests.called_names import CALLS, SHAPES, expected, statement

pytestmark = [pytest.mark.integration, pytest.mark.requires_trino]


@pytest.mark.parametrize("call", list(CALLS))
@pytest.mark.parametrize("shape", list(SHAPES))
def test_trino_answers_the_column_by_the_name_of_the_call(trino_conn, shape, call):
    cursor = trino_conn.cursor()
    cursor.execute(transpile_to_trino(statement(shape, call), generated=False))
    assert cursor.fetchall()
    assert [column[0] for column in cursor.description] == expected(shape, call)
