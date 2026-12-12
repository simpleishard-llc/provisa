# Copyright (c) 2026 Kenneth Stott
# Canary: 97a52412-094a-4354-a97b-49f2de1c89f9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The PostgreSQL driver reads each element of a bytea array as its own bytes, under either
bytea_output. psycopg 3.3.4's array loader (psycopg/psycopg#1555) reads an element written with no
backslash, which only ``escape`` output has, on to the end of the array's text: ``{"",a}`` came back
as ``[b'",a}', b'a}']``."""

# Requirements: REQ-2194

from __future__ import annotations

import psycopg
import pytest
from psycopg.adapt import AdaptersMap, Transformer
from psycopg.pq import Format

from provisa.executor.drivers import postgresql as pgd

_BYTEA_ARRAY_OID = 1001


class _Conn:
    """What _configure sets up on a connection: its adapters and its prepared-statement cache."""

    def __init__(self) -> None:
        self.adapters = AdaptersMap(psycopg.adapters)
        self.connection = None
        self.prepared_max = 0


def _load(data: bytes) -> object:  # object-ok: whatever the loader answers
    conn = _Conn()
    pgd._configure(conn)  # type: ignore[arg-type]
    return Transformer(conn).get_loader(_BYTEA_ARRAY_OID, Format.TEXT).load(data)  # type: ignore[arg-type]


#: (PostgreSQL's text of a bytea[], its elements)
TEXTS = [
    # bytea_output = escape
    (rb'{""}', [b""]),
    (rb'{"",a}', [b"", b"a"]),
    (rb'{a,""}', [b"a", b""]),
    (rb"{a,b}", [b"a", b"b"]),
    (rb'{"","","x,y"}', [b"", b"", b"x,y"]),
    (rb'{"\\001",ab,"",NULL,"NULL"}', [b"\x01", b"ab", b"", None, b"NULL"]),
    (rb'{"\"\\\\",""}', [b'"\\', b""]),
    (rb'{{a,""},{NULL,b}}', [[b"a", b""], [None, b"b"]]),
    (rb'[0:1]={"",a}', [b"", b"a"]),
    # bytea_output = hex
    (rb'{"\\x","\\x61",NULL}', [b"", b"a", None]),
    (rb"{}", []),
]


@pytest.mark.parametrize("text,elements", TEXTS)
def test_each_element_is_its_own_bytes(text: bytes, elements: list):
    assert _load(text) == elements


@pytest.mark.parametrize("output", ["hex", "escape"])
def test_the_rows_hold_the_servers_bytes(embedded_postgres, output: str):
    """The rows a row consumer (pgwire, Bolt, a response-cache store) reads of a direct read."""
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as con:
        pgd._configure(con)
        con.execute(f"SET bytea_output = '{output}'")
        cur = con.cursor()
        cur.execute(
            "SELECT ARRAY[''::bytea, 'a'], ARRAY[''::bytea], ARRAY['a b'::bytea, '', NULL, '\\x00ff'], "
            "''::bytea, 'a'::bytea"
        )
        raw = pgd._raw_rows(con, cur)
        assert raw is not None, "the libpq reader still reads the column"
        expected = ([b"", b"a"], [b""], [b"a b", b"", None, b"\x00\xff"], b"", b"a")
        assert list(raw) == [expected]
        assert cur.fetchall() == [expected]
