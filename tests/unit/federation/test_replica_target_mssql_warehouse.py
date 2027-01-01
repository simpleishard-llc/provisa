# Copyright (c) 2026 Kenneth Stott
# Canary: 054c339a-85e6-4a01-a18f-e28ff5e98269
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A replica's rows written into a T-SQL warehouse (Fabric, Synapse): each value is bound as its
column's type takes it (REQ-1915), and one it does not hold is refused by its column and type and
not by the value (REQ-2087)."""

# Requirements: REQ-1915, REQ-2087

from __future__ import annotations

import datetime
import traceback
from typing import Any

import pytest

from provisa.federation.replica_address import replica_schema
from provisa.federation.replica_target_warehouse import MssqlWarehouseStoreTarget

_COLUMNS = [("id", "bigint"), ("name", "text"), ("opened", "date"), ("seen", "timestamp")]
_HIDDEN = "hidden-from-the-reader"


class _Warehouse:
    """A stand-in ODBC connection, its own cursor: it keeps the rows bound to it until a commit."""

    def __init__(self) -> None:
        self.fast_executemany = False
        self.pending: list[tuple[str, list[tuple[Any, ...]]]] = []
        self.committed: list[tuple[str, list[tuple[Any, ...]]]] = []
        self.open_cursors = 0

    def cursor(self) -> _Warehouse:
        self.open_cursors += 1
        return self

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        del sql, params

    def fetchone(self) -> None:
        return None  # neither the schema nor a table stands yet

    def executemany(self, sql: str, rows: list[tuple[Any, ...]]) -> None:
        self.pending.append((sql, rows))

    def commit(self) -> None:
        self.committed += self.pending
        self.pending = []

    def close(self) -> None:
        self.open_cursors -= 1


async def _begun(warehouse: _Warehouse) -> MssqlWarehouseStoreTarget:
    target = MssqlWarehouseStoreTarget(
        lambda: warehouse,
        schema=replica_schema("o1"),
        table="src__public__accounts",
        columns=_COLUMNS,
        transactional=True,
    )
    await target.begin()
    return target


async def test_a_row_is_written_with_each_value_as_its_column_takes_it():
    warehouse = _Warehouse()
    target = await _begun(warehouse)
    target._write(
        [{"id": 1, "name": "Ada", "opened": "2025-03-01", "seen": "2025-03-01T09:15:00Z"}]
    )
    [(statement, rows)] = warehouse.committed
    assert statement.startswith("INSERT INTO ") and statement.count("?") == len(_COLUMNS)
    seen = datetime.datetime(2025, 3, 1, 9, 15, tzinfo=datetime.UTC)
    assert rows == [(1, "Ada", datetime.date(2025, 3, 1), seen)]
    assert warehouse.open_cursors == 0


@pytest.mark.parametrize(("column", "type_"), [("opened", "date"), ("seen", "timestamp")])
async def test_a_refused_value_is_named_by_its_column_and_type(column, type_):
    warehouse = _Warehouse()
    target = await _begun(warehouse)
    with pytest.raises(ValueError) as raised:
        target._write([{"id": 1, "name": "Ada", column: _HIDDEN}])
    assert str(raised.value) == f"column {column!r} was given a value that is not of type {type_}"
    assert _HIDDEN not in "".join(traceback.format_exception(raised.value))
    assert warehouse.committed == [] and warehouse.pending == []
    assert warehouse.open_cursors == 0
