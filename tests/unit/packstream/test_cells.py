# Copyright (c) 2026 Kenneth Stott
# Canary: 1703b58e-a71e-4749-83c4-d9418ebd76e6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""The records the PackStream encoder writes from an engine's cells are, byte for byte, those of the
rows Python makes of the same cells (``assemble_rows``, ``to_serializable``, the registered numbers):
infinities, reals, money and the types of values are read from the cell, not from a Python row."""

# Requirements: REQ-2194, REQ-2404, REQ-394, REQ-1908, REQ-2173

from __future__ import annotations

import datetime
import random
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pyarrow as pa
import pytest

from provisa._encoders.json import RowBatches  # pyright: ignore[reportMissingModuleSource]
from provisa._encoders.packstream import Read  # pyright: ignore[reportMissingModuleSource]
from provisa.bolt import messages as msg
from provisa.bolt.framing import write_message
from provisa.core.ir_arrow import column_values
from provisa.core.ir_types import infinite_date, infinite_timestamp
from provisa.executor.money_typing import _money_digits
from provisa.gql import assembler
from provisa.gql.translator_types import GraphVarKind
from tests.unit.packstream import cases, oracle

KINDS = {
    "node": GraphVarKind.NODE,
    "edge": GraphVarKind.EDGE,
    "path": GraphVarKind.PATH,
    "either": GraphVarKind.PASSTHROUGH,
    "json": GraphVarKind.JSON_VALUE,
    "properties": GraphVarKind.PROPERTIES,
    "duration": GraphVarKind.DURATION,
    "durations": GraphVarKind.DURATION_LIST,
    "zoned": GraphVarKind.ZONED,
    "point": GraphVarKind.POINT,
}
V5 = (5, 4)


class _Wire:
    def __init__(self) -> None:
        self.data = b""

    def write(self, data: bytes) -> None:
        self.data += data


def _by_python(rows: list[list], holds: list[str]) -> tuple[bytes, dict, dict]:
    """The rows as Bolt answered them by way of Python, and the nodes and relationships they
    register, each numbered by its place."""
    names = [f"c{i}" for i in range(len(holds))]
    graph = {n: KINDS[h] for n, h in zip(names, holds) if h in KINDS}
    raw = [
        {n: _money_digits(v) if h == "money" else v for n, h, v in zip(names, holds, row)}
        for row in rows
    ]
    made = [
        assembler.to_serializable(row, keep_values=True)
        for row in assembler.assemble_rows(raw, graph)
    ]
    nodes: dict[str, tuple[str, dict]] = {}
    edges: dict[str, tuple[str, dict]] = {}
    for row in made:
        assembler._walk_for_nodes(list(row.values()), nodes)
        assembler._walk_for_edges(list(row.values()), edges)
    wire = _Wire()
    for row in made:
        numbered = assembler._apply_id_map(list(row.values()), _numbers(nodes))
        numbered = assembler._apply_rel_id_map(numbered, _numbers(edges))
        write_message(wire, oracle.pack_message(msg.RECORD, numbered))  # type: ignore[arg-type]
    return wire.data, nodes, edges


def _numbers(found: dict) -> dict[str, int]:
    return {identity: at * 1000 for at, identity in enumerate(sorted(found), start=1)}


def _same(rows: list[list], holds: list[str], batches: Any) -> None:
    wanted, nodes, edges = _by_python(rows, holds)
    read = Read(batches, [(f"c{i}", h) for i, h in enumerate(holds)])
    assert read.unnumbered({}, {}) == (nodes, edges)
    numbers = _numbers(nodes), _numbers(edges)
    assert read.unnumbered(*numbers) == ({}, {})
    written = read.records(*numbers, V5)
    assert written is not None
    data, ends = written
    assert data == wanted
    assert len(ends) == len(rows)
    assert ends[-1] == len(wanted)


@pytest.mark.parametrize("seed", range(25))
def test_graph_cells_at_random_are_the_rows_bytes(seed: int) -> None:
    r = random.Random(seed)
    of = ["node", "edge", "path", "either", "nodes", "json", "properties"]
    rows = [[cases.stated(r, kind) for kind in of] for _ in range(30)]
    holds = ["node" if kind == "nodes" else kind for kind in of]
    columns = list(zip(*rows, strict=True))
    batch = pa.record_batch(
        [pa.array(c, pa.string()) for c in columns], [f"c{i}" for i in range(7)]
    )
    _same(rows, holds, [batch])
    _same(rows, holds, RowBatches([rows[:10], rows[10:]]))


def _value(r: random.Random) -> Any:
    while True:
        value = cases.scalar(r)
        # Those a source never gives as a cell: they come as parts, or not at all.
        if not isinstance(value, (cases.Duration, cases.Point, tuple)):
            return value


@pytest.mark.parametrize("seed", range(25))
def test_values_at_random_are_the_rows_bytes(seed: int) -> None:
    r = random.Random(seed)
    rows = [[_value(r) for _ in range(4)] for _ in range(50)]
    _same(rows, ["value"] * 4, RowBatches([rows]))


INFINITE = [
    infinite_date(1),
    infinite_date(-1),
    infinite_timestamp(1, aware=False),
    infinite_timestamp(-1, aware=False),
    infinite_timestamp(1, aware=True),
    infinite_timestamp(-1, aware=True),
]


def test_a_real_of_typed_rows_is_the_double_the_row_holds() -> None:
    """A row of a source's holds a REAL as its shortest text says it, or widened: each is sent as
    it is."""
    rows = [[1.1], [-2.5], [None], [3e7], [float("nan")], [float("-inf")], [1.100000023841858]]
    _same(rows, ["value"], RowBatches([rows], ["real"]))


def test_a_time_with_a_zone_is_its_time_and_offset() -> None:
    def at(hours: float) -> datetime.time:
        zone = datetime.timezone(datetime.timedelta(hours=hours))
        return datetime.time(12, 34, 56, 789000, tzinfo=zone)

    rows = [[at(0)], [at(2)], [at(-5.5)], [[at(2), None]], [{"a": at(2)}], [None]]
    _same(rows, ["value"], RowBatches([rows]))


def test_a_row_s_tuple_is_a_list_and_a_map_s_key_is_text() -> None:
    """As an engine's batch of the same cells is written: Bolt has no tuple, and no other key."""
    written = Read(RowBatches([[[(1, 2), {1: "a"}]]]), [("a", "value"), ("b", "value")])
    alike = Read(RowBatches([[[[1, 2], {"1": "a"}]]]), [("a", "value"), ("b", "value")])
    assert written.records({}, {}, V5) == alike.records({}, {}, V5) is not None


def test_an_infinity_is_read_from_the_cell() -> None:
    rows = [[value, [value, None]] for value in INFINITE]
    _same(rows, ["value", "value"], RowBatches([rows]))


@pytest.mark.parametrize(
    "column",
    [
        pa.array([2**31 - 1, 1 - 2**31, 0, -719_162, None], pa.int32()).cast(pa.date32()),
        *(
            pa.array([2**63 - 1, 1 - 2**63, 0, -1, None], pa.int64()).cast(pa.timestamp("us", zone))
            for zone in (None, "UTC", "Asia/Tokyo", "+05:30")
        ),
        pa.array([1.1, 3.4e38, 16_777_216.0, float("nan"), float("-inf")], pa.float32()),
        pa.array([1.1, -0.0, 1e300, float("nan"), float("inf")], pa.float64()),
        pa.array([Decimal("1.500"), Decimal("-0.001"), None], pa.decimal128(12, 3)),
        pa.array([0, 1, 86_399_999_999], pa.int64()).cast(pa.time64("us")),
        pa.array([[1, None], [], None], pa.list_(pa.int64())),
        pa.array([True, None, False]),
        pa.array([2**63 - 1, -(2**63)], pa.int64()),
        pa.array([b"", b"\x00\xff"]),
    ],
    ids=lambda c: str(c.type),
)
def test_an_arrow_column_is_its_values_bytes(column: pa.Array) -> None:
    rows = [[value] for value in column_values(column)]
    _same(rows, ["value"], [pa.record_batch([column], ["c0"])])


def test_money_is_its_digits_in_every_form() -> None:
    digits = ("1.5000", "1.2345", "15", "0.0000", "-0.10", "1E+3")
    rows = [[Decimal(d)] for d in digits]
    _same(rows, ["money"], RowBatches([rows]))


def test_a_value_of_parts_is_the_value() -> None:
    summer = 1_750_000_000_000_001
    rows = [
        [[14, 3, -1], [[1, 2, 3], [None] * 3], [summer, "Europe/London"], [4326.0, 1.5, -2.0]],
        [[None] * 3, [], [-1, "Z"], [9157.0, 1.0, 2.0, 3.0]],
        [None, None, [0, "UTC"], None],
        [[0, 0, 0], None, [summer, "-01:30"], None],
    ]
    _same(rows, ["duration", "durations", "zoned", "point"], RowBatches([rows]))


@pytest.mark.parametrize(
    "value",
    [
        2**63,
        "\ud800",
        bytearray(b"a"),
        Decimal("-0.0"),
        datetime.time(1, tzinfo=ZoneInfo("Europe/London")),
        {"nodes": [], "edges": []},
        {"id": 1, "label": "", "properties": {}},
    ],
    ids=repr,
)
def test_what_is_python_s_to_write_is_not_written(value: Any) -> None:
    read = Read(RowBatches([[[1], [value]]]), [("c0", "value")])
    assert read.records({}, {}, V5) is None


def test_a_node_with_no_number_is_not_written() -> None:
    node = '{"id":"T|1","label":"T","tableLabel":"T","properties":{"a":1}}'
    read = Read(RowBatches([[[node]]]), [("n", "node")])
    assert read.unnumbered({}, {}) == ({"T|1": ("T", {"a": 1})}, {})
    assert read.records({}, {}, V5) is None
    assert read.records({"T|1": 7}, {}, V5) is not None


def test_the_records_have_the_form_of_the_version() -> None:
    node = '{"id":"T|1","label":"T","tableLabel":"T","properties":{}}'
    at = datetime.datetime(1970, 1, 1, 9, tzinfo=ZoneInfo("Asia/Tokyo"))
    read = Read(RowBatches([[[node, at]]]), [("n", "node"), ("at", "value")])
    written = read.records({"T|1": 7}, {}, (4, 4))
    assert written is not None
    assert written[0][2:-2] == (
        b"\xb1\x71\x92\xb3N\x07\x91\x81T\xa0\xb3f\xc9\x7e\x90\x00\x8aAsia/Tokyo"
    )


def test_a_column_of_no_known_kind_is_refused() -> None:
    with pytest.raises(ValueError, match="shape"):
        Read(RowBatches([]), [("a", "shape")])
    with pytest.raises(ValueError, match="2 columns, not 1"):
        Read(RowBatches([[[1, 2]]]), [("a", "value")])
