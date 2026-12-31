# Copyright (c) 2026 Kenneth Stott
# Canary: 8e47d0a2-6c1b-4f95-b3d8-15a9e2c7f068
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The encoder's binary COPY is PostgreSQL 17's, message for message, for every type it writes
(REQ-2498). The answers are recorded; ``tests/integration/test_copy_binary_pg17.py`` holds the
recording, and the encoder, to a live postgres:17.11."""

# Requirements: REQ-2498

from __future__ import annotations

import struct
from collections.abc import Iterator

import pyarrow as pa
import pytest
from buenavista.core import BVType

from provisa._encoders import pgwire as encoder
from provisa.core.ir_arrow import row_batch
from tests.unit.pgwire_encoder.copy_corpus import COPIES, encoded, payloads
from tests.unit.pgwire_encoder.pg17_copy_answers import RECORDED
from tests.unit.pgwire_encoder.test_rows import DRIVER_VALUES

_HEADER = b"PGCOPY\n\xff\r\n\x00" + bytes(8)
_TRAILER = b"\xff\xff"

#: The types pgwire sends as text only (pgtypes.rs): a binary COPY of one is refused.
_REFUSED = {
    "GEOMETRY",
    "GEOGRAPHY",
    "ACLITEM",
    "ACLITEMARRAY",
    "REGPROCEDURE",
    "REGOPER",
    "REGOPERATOR",
    "PG_NDISTINCT",
    "PG_DEPENDENCIES",
    "GTSVECTOR",
    "REGCONFIG",
    "REGDICTIONARY",
    "REGROLE",
    "REGCOLLATION",
    "PG_BRIN_BLOOM_SUMMARY",
    "PG_BRIN_MINMAX_MULTI_SUMMARY",
    "PG_MCV_LIST",
}
#: No type of PostgreSQL's: a column of no type, and buenavista's list of texts.
_NO_TYPE = {"NULL", "UNKNOWN", "ARRAY"}
#: PostgreSQL reads no text as one: the live test copies a column of the catalog.
_LIVE_ONLY = {"PG_NODE_TREE"}


@pytest.mark.parametrize("name", COPIES)
def test_a_copy_is_postgresqls_message_for_message(name):
    assert [p.hex() for p in encoded(COPIES[name], row_messages=True)] == RECORDED[name]


@pytest.mark.parametrize("name", COPIES)
def test_a_message_a_batch_carries_the_same_stream(name):
    copy = COPIES[name]
    batches = [copy.batch.slice(i, 2) for i in range(0, copy.batch.num_rows, 2)]
    sent = encoded(copy, batches, row_messages=False)
    assert b"".join(sent).hex() == "".join(RECORDED[name])
    assert len(sent) == len(batches) + 1
    assert sent[0].startswith(_HEADER) and sent[-1].endswith(_TRAILER)


def test_every_wire_type_is_compared_or_refused():
    compared = {t for copy in COPIES.values() for t in copy.types}
    assert compared | _REFUSED | _NO_TYPE | _LIVE_ONLY == {t.name for t in BVType} | {"xml[]"}
    assert not compared & _REFUSED


@pytest.mark.parametrize("bvtype", sorted(_REFUSED))
def test_a_type_sent_as_text_only_is_refused(bvtype):
    batch = pa.RecordBatch.from_arrays([pa.array(["x"])], names=["c"])
    with pytest.raises((ValueError, TypeError), match="text"):
        encoder.copy_stream([batch], [bvtype], lambda _: None, row_messages=True)


@pytest.mark.parametrize("value,bvtype,kind", DRIVER_VALUES)
def test_a_row_result_is_copied_as_its_arrow_form_is(value, bvtype, kind):
    rows, arrow = [], []
    n = encoder.copy_rows_stream(
        [[(value,), (None,)]], [bvtype], rows.append, None, [kind], row_messages=True
    )
    batch = row_batch([(value,), (None,)], ["c"], [kind])
    assert n == encoder.copy_stream([batch], [bvtype], arrow.append, row_messages=True) == 2
    assert rows == arrow
    # A tuple is what a binary DataRow carries after its type and length.
    (first, second) = encoder.encode_rows([(value,)], [bvtype], [1], None, [kind]), b"\x00\x01"
    assert payloads(b"".join(rows)) == [
        _HEADER + first[5:],
        second + struct.pack("!i", -1),
        _TRAILER,
    ]


def test_a_batch_is_written_before_the_next_is_pulled():
    seen: list[str] = []

    def batches() -> Iterator[pa.RecordBatch]:
        for i in range(3):
            seen.append(f"pull {i}")
            yield pa.RecordBatch.from_arrays([pa.array([i], pa.int32())], names=["c"])

    def write(data: bytes) -> None:
        seen.append(f"write {len(payloads(data))}")

    assert encoder.copy_stream(batches(), ["INTEGER"], write, row_messages=False) == 3
    assert seen == ["pull 0", "write 1", "pull 1", "write 1", "pull 2", "write 1", "write 1"]


def test_a_batch_of_no_rows_writes_nothing():
    batch = pa.RecordBatch.from_arrays([pa.array([1], pa.int32())], names=["c"])
    writes: list[bytes] = []
    given = [batch.slice(0, 0), batch, batch.slice(0, 0)]
    assert encoder.copy_stream(given, ["INTEGER"], writes.append, row_messages=False) == 1
    assert payloads(b"".join(writes)) == [
        _HEADER + struct.pack("!hii", 1, 4, 1),
        _TRAILER,
    ]
