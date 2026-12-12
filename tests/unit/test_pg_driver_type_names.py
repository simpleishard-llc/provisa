# Copyright (c) 2026 Kenneth Stott
# Canary: bce605ea-b1e4-479b-a80e-db42424857e7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The PostgreSQL driver reads its result columns' type names from the source's pg_type with the
OIDs written as integer literals (REQ-883, REQ-1946).

A Salesforce source's pgwire server received the OIDs bound as one array parameter as the text
'{25}' and could not read it as the integer list ``oid = ANY(...)`` needs: every write-route read
of a fresh driver failed "Conversion Error: Type VARCHAR with value '{25}' can't be cast to the
destination type INTEGER[]"."""

# Requirements: REQ-883, REQ-1946

from __future__ import annotations

from typing import Any

import pytest

from provisa.executor.drivers.postgresql import PostgreSQLDriver


class _Held:
    """What the lookup uses of a lent connection: a statement run, and its result's rows."""

    def __init__(self, catalog: dict[int, str]) -> None:
        self.catalog = catalog
        self.executed: list[tuple[str, Any]] = []

    def run(self, sql: Any, args: Any = None) -> list[tuple[int, str]]:
        # A composed query (psycopg.sql) as the text it sends.
        self.executed.append((sql.as_string(None), args))
        return list(self.catalog.items())

    def rows(self, res: list[tuple[int, str]]) -> list[tuple[int, str]]:
        return res


def test_the_oids_are_written_as_integer_literals_not_an_array_parameter():
    held = _Held({25: "text", 1043: "varchar"})
    names = PostgreSQLDriver()._type_names(held, [1043, 25, 1043])  # type: ignore[arg-type]
    assert names == ["varchar", "text", "varchar"]
    assert held.executed == [
        ("SELECT oid::int, typname FROM pg_type WHERE oid IN (25, 1043)", None)
    ]


def test_a_type_once_read_is_not_asked_for_again():
    drv = PostgreSQLDriver()
    held = _Held({25: "text"})
    drv._type_names(held, [25])  # type: ignore[arg-type]
    drv._type_names(held, [25])  # type: ignore[arg-type]
    assert len(held.executed) == 1


def test_an_oid_the_catalog_lacks_is_refused_by_number():
    held = _Held({25: "text"})
    with pytest.raises(RuntimeError, match="9999"):
        PostgreSQLDriver()._type_names(held, [25, 9999])  # type: ignore[arg-type]
