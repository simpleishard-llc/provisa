# Copyright (c) 2026 Kenneth Stott
# Canary: a4a188d8-b236-42cb-be41-070fa9eefc28
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement's failure that a database driver carried reaches the pgwire client with the
driver's code and the driver's own text (pg_error.postgres_error). Exasol's error under
SQLAlchemy's reads as an empty message: the websocket DBAPI driver's error is empty and
pyexasol's below it carries Exasol's text. It reached the client with that empty text before."""

# Requirements: REQ-2167

from __future__ import annotations

import struct
from typing import Any, cast

import pytest

from provisa.pgwire.server import ProvisaHandler
from tests.unit.pgwire.test_driver_sqlstate import _SHAPES, _exasol_chain


def _fields(exc: BaseException) -> dict[str, str]:
    written: list[bytes] = []

    class _W:
        def write(self, data):
            written.append(bytes(data))

        def flush(self):
            pass

    handler = ProvisaHandler.__new__(ProvisaHandler)
    handler.wfile = cast(Any, _W())
    handler.send_error(exc)
    blob = b"".join(written)
    assert blob[:1] == b"E"
    (length,) = struct.unpack("!i", blob[1:5])
    body = blob[5 : 1 + length]
    fields: dict[str, str] = {}
    for part in body.rstrip(b"\x00").split(b"\x00"):
        fields[part[:1].decode()] = part[1:].decode()
    return fields


@pytest.mark.parametrize(
    ("code", "text", "sqlstate"),
    [
        ("22012", "data exception - division by zero", "22012"),
        ("22003", "data exception - numeric value out of range", "22003"),
        ("22002", "VM error: user function failed", "38000"),
    ],
)
def test_exasol_s_code_and_text_reach_the_client(code, text, sqlstate):
    fields = _fields(_exasol_chain(code, text))
    assert (fields["C"], fields["M"]) == (sqlstate, text)


@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_a_postgresql_driver_s_error_is_unchanged(shape):
    fields = _fields(_SHAPES[shape]())
    assert (fields["C"], fields["M"]) == (
        "22000",
        "argument must be empty or one-dimensional array",
    )


def test_an_error_with_no_driver_code_keeps_its_own_text():
    fields = _fields(RuntimeError("no driver said this"))
    assert (fields["C"], fields["M"]) == ("XX000", "no driver said this")
