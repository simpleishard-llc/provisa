# Copyright (c) 2026 Kenneth Stott
# Canary: 313bffd1-558c-43c2-a682-6974c8689db7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The PostgreSQL driver reads money as its numeric value (REQ-2171, amended 2026-11-29): on every
JSON surface a money column is written as its number, whichever path read it, never as the source's
formatted text. REST conformance read cMoney of a direct PostgreSQL source as '$12.34' against its
declared number schema."""

# Requirements: REQ-2171

from __future__ import annotations

import struct
from decimal import Decimal

import psycopg
import pytest
from jsonschema import Draft202012Validator
from psycopg.adapt import AdaptersMap, Transformer
from psycopg.pq import Format

from provisa.api.rest.openapi_spec import _gql_to_openapi_schema
from provisa.compiler.type_map import column_type_to_graphql
from provisa.executor.drivers.postgresql import _configure

_MONEY_OID = 790


class _Conn:
    """What _configure sets up on a connection: its adapters and its prepared-statement cache."""

    def __init__(self) -> None:
        self.adapters = AdaptersMap(psycopg.adapters)
        self.connection = None
        self.prepared_max = 0


def _load(data: bytes, fmt: Format) -> object:  # object-ok: whatever the loader answers
    conn = _Conn()
    _configure(conn)  # type: ignore[arg-type]
    return Transformer(conn).get_loader(_MONEY_OID, fmt).load(data)  # type: ignore[arg-type]


#: (PostgreSQL 17's text of a money value under lc_monetary en_US.UTF-8, its numeric value)
TEXTS = [
    ("$12.34", Decimal("12.34")),
    ("-$1,234.57", Decimal("-1234.57")),
    ("$0.00", Decimal("0.00")),
    ("-$92,233,720,368,547,758.08", Decimal("-92233720368547758.08")),
]


@pytest.mark.parametrize("text,value", TEXTS)
def test_money_text_is_read_as_its_decimal(text: str, value: Decimal):
    loaded = _load(text.encode(), Format.TEXT)
    assert isinstance(loaded, Decimal) and loaded == value


def test_money_binary_is_read_as_its_decimal():
    loaded = _load(struct.pack("!q", -123457), Format.BINARY)
    assert isinstance(loaded, Decimal) and loaded == Decimal("-1234.57")


def test_money_read_is_valid_against_its_declared_number_schema():
    scalar = column_type_to_graphql("money")
    schema = _gql_to_openapi_schema(scalar)
    written = scalar.serialize(_load(b"$12.34", Format.TEXT))  # type: ignore[union-attr]
    assert Draft202012Validator(schema).is_valid(written)
    assert written == 12.34
