# Copyright (c) 2026 Kenneth Stott
# Canary: bc89cc7c-5bff-49c3-b520-105d9e0e3320
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2394: the keys of an org's hub rows and of its linked source rows (``entity_hub_keys`` and
``entity_row_keys``, the model store's).

Each is a random v4 UUID made here, whatever UUID an engine makes, and held against what it is the
key of: a hub row's identity (``build.identity_expr``), a source row's locator
(``sql_tree.row_key_expr``). It is derived from no value and no secret. Kept once for the org: a hub
is built in each region's own store, a store may be built again from nothing, a text scan runs
beside a build, and a steward's exclusion names a hub row by its key in all of them, so each asks
here. The first to ask for an identity's key gives it one; everyone after is answered that key. No
key is removed, a gone source row's included, so one that returns has its key again in every region;
none is given to a second identity.

An identity and a locator are digests of values, so neither is in a statement, a parameter or an
error raised here: they go to the store as COPY data, and a failure is raised as
:class:`KeysNotSettled`, which names the entity and the kind of failure alone.
"""

# Requirements: REQ-2394

from __future__ import annotations

import os
import uuid
import zlib
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    Table,
    Text,
    Uuid,
    and_,
    cast,
    exists,
    func,
    insert,
    literal,
    or_,
    select,
)
from sqlalchemy.schema import CreateTable, DropTable

from provisa.core.schema_org import (
    entity_edge_exclusions,
    entity_exclusions,
    entity_hub_keys,
    entity_row_keys,
    entity_text_edges,
)
from provisa.entities.failures import OwnWords, failure_kind, holds_driver_text
from provisa.entities.text.patterns import FORMER_KEY, name_identity

if TYPE_CHECKING:
    import numpy as np
    import pyarrow as pa

    from provisa.core.database import Connection

#: What a key is the key of: a hub row, by its identity; a linked source row, by its locator.
HUB = "hub"
ROW = "row"

_TABLES = {HUB: entity_hub_keys, ROW: entity_row_keys}

#: Namespace of the advisory lock under which an entity's keys of one kind are settled ('EKEY').
_LOCK = 0x454B4559


class KeysNotSettled(OwnWords, RuntimeError):
    """The org's keys of entity ``entity_name`` could not be read or written: the kind of failure
    alone, as the store's own text may hold the identities asked for."""

    def __init__(self, entity_name: str, kind: str) -> None:
        super().__init__(f"the keys of entity {entity_name!r} could not be settled: {kind}")
        self.entity_name = entity_name
        self.kind = kind


@contextmanager
def _untold(entity: str) -> "Iterator[None]":
    """A failure of the model store raised as :class:`KeysNotSettled`, with no trace of the
    driver's text: the driver's own spans are not made here, as a failed statement's records it."""
    from opentelemetry.instrumentation.utils import suppress_instrumentation

    try:
        with suppress_instrumentation():
            yield
    except Exception as exc:
        if not holds_driver_text(exc):
            raise
        raise KeysNotSettled(entity, failure_kind(exc)) from None


def _random(count: int) -> bytes:
    """``count`` new version 4 UUIDs, one after another."""
    import numpy as np

    made = np.frombuffer(bytearray(os.urandom(16 * count)), np.uint8).reshape(count, 16)
    made[:, 6] = made[:, 6] & 0x0F | 0x40
    made[:, 8] = made[:, 8] & 0x3F | 0x80
    return made.tobytes()


def _octets(texts: "pa.Array") -> bytes:
    """``texts``, each a UUID's text or a digest's 32 hexadecimal digits, as 16 bytes each."""
    from pyarrow.compute import ReplaceSubstringOptions, call_function

    plain = ReplaceSubstringOptions(pattern="-", replacement="")
    digits = call_function("replace_substring", [texts], plain)
    lengths = call_function("min_max", [call_function("binary_length", [digits])]).as_py()
    if lengths != {"min": 32, "max": 32}:
        raise ValueError("a key or an identity is not of 16 bytes")
    return bytes.fromhex(_joined(digits))


def _joined(digits: "pa.Array") -> str:
    """The characters of ``digits``, which holds no null, one value after another."""
    import numpy as np

    _valid, offsets, data = digits.buffers()
    if data is None:
        return ""
    ends = np.frombuffer(offsets, np.int64)[digits.offset : digits.offset + len(digits) + 1]
    return data[int(ends[0]) : int(ends[-1])].to_pybytes().decode("ascii")


def _texts(octets: bytes) -> "pa.Array":
    """The text of each 16 bytes of ``octets`` as a UUID."""
    import numpy as np
    import pyarrow as pa

    count = len(octets) // 16
    digits = np.frombuffer(octets.hex().encode("ascii"), np.uint8).reshape(count, 32)
    out = np.full((count, 36), ord("-"), np.uint8)
    for to, start, end in ((0, 0, 8), (9, 8, 12), (14, 12, 16), (19, 16, 20), (24, 20, 32)):
        out[:, to : to + end - start] = digits[:, start:end]
    ends = np.arange(count + 1, dtype=np.int64) * 36
    return pa.LargeStringArray.from_buffers(count, pa.py_buffer(ends), pa.py_buffer(out.tobytes()))


def _records(count: int, *fields: "bytes | np.ndarray") -> bytes:
    """PostgreSQL's binary COPY of ``count`` rows of ``fields``: each the same bytes in every row
    (``bytes``) or 16 bytes or one big-endian integer a row (an array)."""
    import numpy as np

    layout: list[Any] = [("columns", ">i2")]
    for i, field in enumerate(fields):
        kind = f"V{len(field)}" if isinstance(field, bytes) else field.dtype
        layout += [(f"size{i}", ">i4"), (f"value{i}", kind)]
    rows = np.empty(count, np.dtype(layout))
    rows["columns"] = len(fields)
    for i, field in enumerate(fields):
        value = np.void(field) if isinstance(field, bytes) else field
        rows[f"size{i}"] = rows.dtype[f"value{i}"].itemsize
        rows[f"value{i}"] = value
    return b"PGCOPY\n\xff\r\n\x00" + bytes(8) + rows.tobytes() + b"\xff\xff"


def _asked_table(*offered: Column) -> Table:
    """The transaction's own table of what is asked: each identity's place, and what is
    ``offered`` for it."""
    return Table(
        f"asked_keys_{uuid.uuid4().hex}",
        MetaData(),
        Column("place", Integer, nullable=False),
        Column("identity", Uuid(as_uuid=False), nullable=False),
        *offered,
        prefixes=["TEMPORARY"],
        postgresql_on_commit="DROP",
    )


async def settle(
    conn: "Connection", kind: str, entity: str, identities: "pa.Array", held: "pa.Array"
) -> "pa.Array":
    """The key of each of ``identities``, distinct hub rows (:data:`HUB`) or source rows
    (:data:`ROW`) of ``entity``, in their order. One with none yet is given the key a store already
    holds for it (its value in ``held``: a store copied from another org's keeps its keys), else a
    new random one; of two askers at once, both are answered the first one's.

    One bulk write: every identity is offered with a key, and what comes back is only the keys the
    org already held others of."""
    import numpy as np
    import pyarrow as pa
    from pyarrow.compute import call_function

    count = len(identities)
    if not count:
        return pa.array([], pa.large_string())
    table = _TABLES[kind]
    named, keyed = list(table.c)[1:3]
    asked_for = np.frombuffer(_octets(identities.cast(pa.large_string())), "V16")
    octets = _random(count)
    offered = _texts(octets)
    if held.null_count < count:
        offered = call_function("coalesce", [held.cast(pa.large_string()), offered])
        octets = _octets(offered)
    given = np.frombuffer(octets, "V16")
    with _untold(entity):
        async with conn.transaction():
            schema = (await conn.execute_core(select(func.current_schema()))).scalar_one()
            await conn.advisory_xact_lock(_lock(schema, kind, entity))
            first = select(literal(1)).select_from(table).where(table.c.entity == entity).limit(1)
            if (await conn.execute_core(first)).first() is None:
                # The entity's first keys, which no other asker can be adding (the lock).
                rows = _records(count, entity.encode(), asked_for, given)
                await conn.copy_binary(table, ["entity", named.name, keyed.name], rows)
                return offered
            # The key each identity is given where the org holds none.
            asked = _asked_table(Column("given", Uuid(as_uuid=False), nullable=False))
            await conn.execute_core(CreateTable(asked))
            places = np.arange(count, dtype=">i4")
            rows = _records(count, places, asked_for, given)
            await conn.copy_binary(asked, ["place", "identity", "given"], rows)
            same = and_(table.c.entity == entity, named == asked.c.identity)
            unheld = ~exists(select(literal(1)).select_from(table).where(same))
            added = select(literal(entity), asked.c.identity, asked.c.given).where(unheld)
            other = select(asked.c.place, cast(keyed, Text)).join(table, same)
            differing = (await conn.execute_core(other.where(keyed != asked.c.given))).all()
            await conn.execute_core(insert(table).from_select(["entity", named, keyed], added))
            await conn.execute_core(DropTable(asked))
    if not differing:
        return offered
    replaced = np.zeros(count, bool)
    replaced[[place for place, _ in differing]] = True
    differing.sort()
    keys = pa.array([key for _, key in differing], pa.large_string())
    return call_function("replace_with_mask", [offered, pa.array(replaced), keys])


def _lock(schema: str, kind: str, entity: str) -> int:
    return (_LOCK << 32) | zlib.crc32(f"{schema}|{kind}|{entity}".encode())


async def of_names(conn: "Connection", entity: str, names: Collection[str]) -> dict[str, str]:
    """The key of the hub row of ``entity`` each of ``names`` (normalized) is the least node of,
    by name, whether or not a build has made the row yet."""
    import pyarrow as pa

    ordered = sorted(names)
    identities = pa.array([name_identity(entity, n) for n in ordered], pa.large_string())
    keys = await settle(conn, HUB, entity, identities, pa.nulls(len(ordered), pa.large_string()))
    return dict(zip(ordered, keys.to_pylist(), strict=True))


async def of_rows(conn: "Connection", entity: str, locators: Collection[str]) -> dict[str, str]:
    """The key held for each of ``locators``, linked source rows of ``entity``: one the org holds
    no key for is not among them, and none is given one here. Each is asked for by the table's
    primary key, so an answer does not read the entity's every row."""
    import numpy as np
    import pyarrow as pa

    ordered = sorted(set(locators))
    if not ordered:
        return {}
    octets = np.frombuffer(_octets(pa.array(ordered, pa.large_string())), "V16")
    held = entity_row_keys.c
    with _untold(entity):
        async with conn.transaction():
            asked = _asked_table()
            await conn.execute_core(CreateTable(asked))
            rows = _records(len(ordered), np.arange(len(ordered), dtype=">i4"), octets)
            await conn.copy_binary(asked, ["place", "identity"], rows)
            key = (
                select(cast(held.row_key, Text))
                .where(held.entity == entity, held.locator == asked.c.identity)
                .scalar_subquery()
            )
            answered = (await conn.execute_core(select(asked.c.place, key))).all()
            await conn.execute_core(DropTable(asked))
    return {ordered[place]: key for place, key in answered if key is not None}


async def remove_former(conn: "Connection") -> None:
    """REQ-2394: a steward's decisions that name a hub row by a key made of its value (how keys
    were made before they were random) name no hub row any more, and hold the digest: removed, so
    none is served. A steward decides those again. Part of the model, so run in the change that
    brings the entity views to the model (``views.sync``)."""
    edges, links, hubs = entity_text_edges, entity_edge_exclusions, entity_exclusions
    for table, held in (
        (edges, and_(edges.c.target_kind == "entity", _former(edges.c.target_key))),
        (links, or_(_former(links.c.from_key), _former(links.c.to_key))),
        (hubs, _former(hubs.c.hub_key)),
    ):
        await conn.execute_core(table.delete().where(held))


def _former(column: Any) -> Any:
    return column.regexp_match(FORMER_KEY)
