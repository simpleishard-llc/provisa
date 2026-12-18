# Copyright (c) 2026 SimpleIsHard LLC
# Canary: c9e6c035-4bac-420c-a226-302c1b20ead6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Row-rule fix 20 (REQ-1366, amended 2026-12-17; REQ-2074).

An INSERT's listed columns are the names PostgreSQL reads: ``REGION`` unquoted is the column
``region``, so the grant naming ``region`` admits it and the write names the registered column. A
quoted name is exact: ``"REGION"`` is no column of the table, and is refused."""

# Requirements: REQ-1366, REQ-2074

from __future__ import annotations

import pytest

from provisa.security.mutation_authz import ColumnNotWritable
from tests.write_governance import admitted, write_governance


def _gov():
    return write_governance({"sales.orders": (1, ["id", "region", "note"])})


@pytest.mark.parametrize("listed", ["id, REGION, note", "Id, Region, NOTE"])
def test_an_inserts_unquoted_columns_are_the_registered_names_postgresql_reads(listed):
    written = admitted(f"INSERT INTO sales.orders ({listed}) VALUES (1, 'eu', 'x')", _gov())
    assert '"region"' in written, written
    assert "REGION" not in written and "Region" not in written, written


def test_an_inserts_quoted_column_is_exact():
    with pytest.raises(ColumnNotWritable, match="REGION"):
        admitted("INSERT INTO sales.orders (id, \"REGION\", note) VALUES (1, 'eu', 'x')", _gov())
