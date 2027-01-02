# Copyright (c) 2026 Kenneth Stott
# Canary: c0b93782-cd98-4e6f-a375-358148817bb7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A numeric size a source declares reaches registration (REQ-826, KEY COLUMNS MUST DECLARE A
SIZE): a catalog that reports a decimal's precision and scale beside its type, not in it, is read
for all three, so a key the source sizes is never refused for having none. A decimal the source
declares with no size stays unsized, and an integer is an integer."""

# Requirements: REQ-826, REQ-1961

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from provisa.api.admin import introspect
from provisa.api.admin.introspect import native_column_typings, native_columns
from provisa.core.ir_types import unsized_numeric
from provisa.core.numeric_type import numeric_size_of, stored_type_of
from provisa.executor.drivers.jdbc_source import _jdbc_columns
from tests.bound_statements import Binds


class _Pool(Binds):
    def __init__(self, kind: str, rows: list[tuple]) -> None:
        super().__init__(kind)
        self.rows = rows

    def has(self, _source_id: str) -> bool:
        return True

    async def execute(self, _source_id: str, _statement: Any) -> Any:
        return SimpleNamespace(rows=self.rows)


#: What each kind's catalog calls a decimal, and reports of one with no declared size.
_KINDS: dict[str, tuple[str, tuple[Any, Any]]] = {
    "oracle": ("NUMBER", (None, None)),
    "sqlserver": ("decimal", (18, 0)),
    "mysql": ("decimal", (10, 0)),
    "mariadb": ("decimal", (10, 0)),
    "tidb": ("decimal", (10, 0)),
    "singlestore": ("decimal", (10, 0)),
    "snowflake": ("NUMBER", (38, 0)),
    "saphana": ("DECIMAL", (34, None)),
    "databricks": ("DECIMAL", (10, 0)),
    "fabric": ("decimal", (18, 0)),
    "synapse": ("decimal", (18, 0)),
}


#: The kinds whose statement reads a text's length too (REQ-1961); a number has none.
_REPORT_A_LENGTH = frozenset({"mysql", "mariadb", "tidb", "singlestore"})


@pytest.fixture(autouse=True)
def _catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _database(_source_id: str, _conn: Any) -> str:
        return "cat"

    monkeypatch.setattr(introspect, "_source_database", _database)


async def _listed(kind: str, *rows: tuple) -> dict[str, str]:
    conn: Any = object()
    if kind in _REPORT_A_LENGTH:
        rows = tuple((*row, None) for row in rows)
    columns = await native_columns("s", kind, "sch", "orders", _Pool(kind, list(rows)), conn)
    assert columns is not None
    return dict(columns)


@pytest.mark.parametrize("kind", _KINDS)
async def test_the_size_a_catalog_reports_beside_the_type_is_kept(kind: str) -> None:
    name, _bare = _KINDS[kind]
    listed = await _listed(kind, ("id", name, 12, 0), ("price", name, 12, 4))
    assert {c: stored_type_of(t) for c, t in listed.items()} == {
        "id": "numeric(12,0)",
        "price": "numeric(12,4)",
    }


@pytest.mark.parametrize("kind", ["oracle", "saphana"])
async def test_a_decimal_declared_with_no_size_stays_unsized(kind: str) -> None:
    name, bare = _KINDS[kind]
    listed = await _listed(kind, ("id", name, *bare))
    assert unsized_numeric(listed["id"])


@pytest.mark.parametrize("kind", [k for k in _KINDS if k != "oracle"])
async def test_an_integers_digits_make_no_decimal_of_it(kind: str) -> None:
    listed = await _listed(kind, ("id", "bigint", 19, 0))
    assert listed["id"] == "bigint"


@pytest.mark.parametrize(
    ("reported", "size"),
    [("NUMERIC", (38, 9)), ("NUMERIC(10, 2)", (10, 2)), ("BIGNUMERIC(50, 10)", (50, 10))],
)
async def test_bigquery_declares_a_size_in_every_numeric(
    reported: str, size: tuple[int, int]
) -> None:
    listed = await _listed("bigquery", ("id", reported))
    assert numeric_size_of(listed["id"]) == size


@pytest.mark.parametrize("kind", ["cockroachdb", "redshift"])
async def test_a_wire_kinds_numeric_keeps_its_size(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _measured(*_a: Any) -> Any:
        raise AssertionError("a declared size is not measured")

    monkeypatch.setattr(introspect, "_sized_numeric", _measured)
    row = ("id", "numeric", "numeric", None, None, 12, 4)
    typings = await native_column_typings("s", kind, "sch", "orders", _Pool(kind, [row]))
    assert typings is not None
    assert stored_type_of(dict(typings)["id"].data_type) == "numeric(12,4)"


class _Metadata:
    """A JDBC driver's ``getColumns`` over the rows given."""

    def __init__(self, *rows: dict[str, Any]) -> None:
        self._rows = list(rows)
        self._at = -1

    def next(self) -> bool:
        self._at += 1
        return self._at < len(self._rows)

    def getString(self, name: str) -> Any:  # noqa: N802 -- java.sql.ResultSet
        return self._rows[self._at][name]

    def getInt(self, name: str) -> Any:  # noqa: N802
        return self._rows[self._at][name]

    def close(self) -> None:
        return None


@pytest.mark.parametrize(
    ("type_name", "size", "digits", "expected"),
    [
        ("NUMBER", 12, 4, "NUMBER(12,4)"),
        ("DECIMAL", 12, 0, "DECIMAL(12,0)"),
        ("NUMBER", 0, -127, "NUMBER"),  # Oracle's NUMBER with no size
        ("numeric", 131089, 0, "numeric"),  # PostgreSQL's
        ("BIGINT", 19, 0, "BIGINT"),
    ],
)
def test_a_jdbc_decimal_keeps_its_size(
    type_name: str, size: int, digits: int, expected: str
) -> None:
    given = {
        "COLUMN_NAME": "id",
        "TYPE_NAME": type_name,
        "COLUMN_SIZE": size,
        "DECIMAL_DIGITS": digits,
    }
    metadata = SimpleNamespace(getColumns=lambda *_a: _Metadata(given))
    assert _jdbc_columns(metadata, "sch", "orders") == [("id", expected)]
