# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 353ccb7d-427e-477c-bc50-4148da0e6e42
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A SET that names a list of columns writes each of them (REQ-2074): an UPDATE's, an INSERT's
ON CONFLICT DO UPDATE's and a MERGE's WHEN ... THEN UPDATE's. Each column of the list is checked
against the grant as a column set on its own, and a SET target that is neither a column nor a
list of columns set to a row of as many values is refused by name (V006)."""

# Requirements: REQ-2074

from __future__ import annotations

import pytest

from provisa.compiler.write_admission import WriteNotAdmitted
from provisa.security.mutation_authz import ColumnNotWritable
from tests.write_governance import admitted, write_governance


def _gov(update_columns: list[str]):
    gov = write_governance({"sales.orders": (1, ["id", "region", "note"])})
    gov.write_grants[1]["update"]["columns"] = list(update_columns)
    return gov


@pytest.mark.parametrize(
    "assignment",
    ["(note, region) = ('y', 'us')", "(region) = ROW('us')", "(region, note) = ROW('us', 'y')"],
)
def test_an_update_setting_a_column_list_writes_only_the_columns_its_grant_names(assignment):
    with pytest.raises(ColumnNotWritable, match="region"):
        admitted(f"UPDATE sales.orders SET {assignment} WHERE id = 1", _gov(["note"]))


def test_an_update_setting_a_column_list_writes_each_column_to_its_value():
    written = admitted(
        "UPDATE sales.orders SET (note, region) = ('y', 'us') WHERE id = 1",
        _gov(["note", "region"]),
    )
    assert "note = 'y'" in written and "region = 'us'" in written, written
    assert "(note, region)" not in written, written


def test_an_update_check_reads_each_column_of_a_list():
    """The update grant's check reads ``region``: a list setting it to a value outside the check is
    refused, as ``SET region = 'eu'`` is."""
    gov = _gov(["note", "region"])
    gov.write_grants[1]["update"]["check"] = "region = 'us'"
    with pytest.raises(WriteNotAdmitted):
        admitted("UPDATE sales.orders SET (note, region) = ('y', 'eu') WHERE id = 1", gov)
    admitted("UPDATE sales.orders SET (note, region) = ('y', 'us') WHERE id = 1", gov)


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE sales.orders SET (note, region) = (SELECT 'y', 'us') WHERE id = 1",
        "UPDATE sales.orders SET (note, region) = ('y') WHERE id = 1",
        "INSERT INTO sales.orders (id, note) VALUES (1, 'x') "
        "ON CONFLICT (id) DO UPDATE SET (note, region) = (SELECT 'y', 'us')",
        "MERGE INTO sales.orders USING sales.orders AS s ON sales.orders.id = s.id "
        "WHEN MATCHED THEN UPDATE SET (note, region) = (SELECT 'y', 'us')",
    ],
)
def test_a_column_list_not_set_to_a_row_of_as_many_values_is_refused_by_name(sql):
    with pytest.raises(WriteNotAdmitted, match=r"\[V006\].*SET item"):
        admitted(sql, _gov(["id", "note", "region"]))


def test_an_on_conflict_update_with_a_column_list_its_grant_names_is_admitted():
    written = admitted(
        "INSERT INTO sales.orders (id, note) VALUES (1, 'x') "
        "ON CONFLICT (id) DO UPDATE SET (note) = ROW('y')",
        _gov(["note"]),
    )
    assert "SET note = 'y'" in written, written


def test_a_merge_update_setting_a_column_list_writes_each_column():
    written = admitted(
        "MERGE INTO sales.orders USING sales.orders AS s ON sales.orders.id = s.id "
        "WHEN MATCHED THEN UPDATE SET (note, region) = (s.note, s.region)",
        _gov(["id", "note", "region"]),
    )
    assert "note = s.note" in written and "region = s.region" in written, written
