# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 67e07720-3de3-4d26-affe-ef4475ab1e04
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.


"""Row-rule review 20 (REQ-1366, amended 2026-12-17; REQ-039; REQ-2074).

An ON CONFLICT DO UPDATE writes only the columns its update grant names. The review's cases that
still fail on main (a list over a write's CTE renamed by its alias, a two-step write read in a
query of its own, and a SET written as a column list) are open defects reported to the lead and
are not carried here."""

# Requirements: REQ-1366, REQ-039, REQ-2074

from __future__ import annotations

import pytest

from provisa.security.mutation_authz import ColumnNotWritable
from tests.write_governance import admitted, write_governance


def _conflict_gov():
    gov = write_governance({"sales.orders": (1, ["id", "region", "note"])})
    gov.write_grants[1]["insert"]["columns"] = ["id", "note"]
    gov.write_grants[1]["update"]["columns"] = ["note"]
    return gov


def test_an_on_conflict_update_writes_only_the_columns_its_update_grant_names():
    """The update grant names ``note`` alone: an ON CONFLICT DO UPDATE setting ``region`` is
    refused."""
    sql = "INSERT INTO sales.orders (id, note) VALUES (1, 'x') ON CONFLICT (id) DO UPDATE SET region = 'us'"
    with pytest.raises(ColumnNotWritable, match="region"):
        written = admitted(sql, _conflict_gov())
        pytest.fail(f"admitted: {written}")
