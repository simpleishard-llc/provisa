# Copyright (c) 2026 Kenneth Stott
# Canary: 3e0b7a94-6c1d-4f52-9a88-d15f2b7c4e60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A MySQL CHAR(n) column registers as text with its length kept as its native type (REQ-1961,
VARCHAR AND CHAR KEEP THEIR TYPE), so pgwire describes it as character(n) and cuts nothing: a type
with no length is character(1) to PostgreSQL, and a UUID was read back as its first digit."""

# Requirements: REQ-1961

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from provisa.api.admin.import_typing import _discover
from provisa.api.admin.introspect import native_column_typings
from provisa.core.ir_types import ColumnTyping, column_typing
from provisa.core.models import Source, SourceType
from provisa.pgwire.cast_types import described_type, registered_spelling
from tests.bound_statements import Binds

_FAMILY = ["mysql", "mariadb", "tidb", "singlestore"]
_UUID = "0f8fad5b-d9cb-469f-a165-70867728950e"
#: information_schema.COLUMNS: name, type, a number's precision and scale, a text's length.
_ROWS = [
    ("id", "char", None, None, 36),
    ("currency", "char", None, None, 3),
    ("note", "varchar", None, None, 64),
    ("body", "text", None, None, 65535),
    ("kind", "enum", None, None, 5),
    ("price", "decimal", 12, 4, None),
]


class _Pool(Binds):
    def has(self, _source_id: str) -> bool:
        return True

    async def execute(self, _source_id: str, statement: Any) -> Any:
        assert "CHARACTER_MAXIMUM_LENGTH" in statement.text.upper()
        return SimpleNamespace(rows=_ROWS)


def _char(length: int, kind: str) -> ColumnTyping:
    return ColumnTyping("text", native_type=f"char({length})", native_platform=kind)


@pytest.mark.parametrize("kind", _FAMILY)
async def test_a_char_column_registers_with_its_length(kind: str) -> None:
    listed = await native_column_typings("s", kind, "shop", "orders", _Pool(kind))  # type: ignore[arg-type]
    assert dict(listed or []) == {
        "id": _char(36, kind),
        "currency": _char(3, kind),
        "note": ColumnTyping("varchar"),
        "body": ColumnTyping("text"),
        "kind": ColumnTyping("text"),
        "price": ColumnTyping("decimal(12,4)"),
    }


async def test_an_imported_char_column_keeps_its_length() -> None:
    source = Source(
        id="s",
        type=SourceType.mysql,
        host="h",
        port=1,
        database="shop",
        username="u",
        password="p",
    )
    found = await _discover(_Pool("mysql"), source, "shop", "orders")
    assert found["id"] == _char(36, "mysql")
    assert found["currency"] == _char(3, "mysql")
    assert found["note"] == ColumnTyping("text")


@pytest.mark.parametrize("kind", _FAMILY)
def test_a_char_with_no_length_stated_is_text(kind: str) -> None:
    assert column_typing("char", kind) == ColumnTyping("text")


@pytest.mark.parametrize(("spelling", "value"), [("char(36)", _UUID), ("char(3)", "USD")])
def test_pgwire_serves_the_value_whole(spelling: str, value: str) -> None:
    typing = column_typing(spelling, "mysql")
    wire = described_type(registered_spelling(typing.data_type, typing.native_type))
    assert wire is not None and wire.coerce is not None
    assert (wire.oid, wire.typmod) == (1042, len(value) + 4)
    assert wire.coerce(value) == value
