# Copyright (c) 2026 Kenneth Stott
# Canary: 9cc56681-a583-4947-a582-68017f0cfa84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-20, THE MDM ADAPTER IS BACK IN SCOPE, THE WIZARD STAYS DEFERRED): a
cross-reference adapter as a steward declares it on an entity, checked and stored in the model
store (``entities.crosswalks``), read back by address, and loaded as a build reads it
(:mod:`provisa.entities.crosswalk`).

A declaration names its cross-reference table and each mapped table as ``domain.table``, and its
columns by name::

    {"table": "mdm.c_party_xref", "golden_column": "rowid_object",
     "system_column": "rowid_system", "source_table_column": null,
     "key_column": "pkey_src_object",
     "mappings": [{"system": "CRM", "source_table": null, "table": "crm.customers",
                   "separator": null, "columns": ["id"]}]}

``columns`` is the mapped table's key columns in the order their pieces appear in the key text;
left out, it is the table's one key column (a cast). A composite key needs its order and a
separator. Stored, each table is its registered id."""

# Requirements: REQ-2281

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlglot import exp
from sqlglot.errors import ParseError

from provisa.core.schema_org import registered_tables, table_columns
from provisa.entities.crosswalk import Crosswalk, CrosswalkMapping
from provisa.entities.model import EntityRefused

if TYPE_CHECKING:
    from provisa.core.database import Connection

__all__ = [
    "CrosswalkTable",
    "ReadColumns",
    "addressed",
    "check_crosswalks",
    "declared_form",
    "decoding_of",
    "load_crosswalks",
    "read_columns",
]

_SHAPE = (
    "Cross-reference adapters are a list of {table, golden_column, system_column, "
    "source_table_column, key_column, mappings: [{system, source_table, table, separator, "
    "columns}]}"
)
#: The keys of a stored adapter, and of each of its mappings.
_KEYS = (
    "table_id",
    "golden_column",
    "system_column",
    "source_table_column",
    "key_column",
    "mappings",
)
_MAPPING_KEYS = ("system", "source_table", "table_id", "separator", "columns")


def decoding_of(data_type: str | None) -> str | None:
    """How a key piece decodes into a column of ``data_type`` (``crosswalk.DECODINGS``): an
    integer type as an integer, a text type as text; None for any other type."""
    if data_type is None:
        return None
    try:
        built = exp.DataType.build(data_type, dialect="postgres")
    except ParseError:  # a type name no dialect parses decodes nothing
        return None
    if built.is_type(*exp.DataType.INTEGER_TYPES):
        return "integer"
    if built.is_type(*exp.DataType.TEXT_TYPES):
        return "text"
    return None


def _bad() -> EntityRefused:
    return EntityRefused(_SHAPE, "entity.bad_crosswalks")


async def _place(conn: "Connection", address: Any, readable: "frozenset[str] | None") -> Any:
    """The registered table at ``address`` (``domain.table``) a caller reaching ``readable``
    domains (None: every one) may read, not withdrawn; refused by its address otherwise."""
    text = address if isinstance(address, str) else ""
    row = None
    if "." in text:
        row = (
            await conn.execute_core(
                select(
                    registered_tables.c.id,
                    registered_tables.c.domain_id,
                    registered_tables.c.table_name,
                ).where(
                    (registered_tables.c.domain_id + "." + registered_tables.c.table_name) == text,
                    registered_tables.c.withdrawn.is_(False),
                )
            )
        ).fetchone()
    if row is None or (readable is not None and row.domain_id not in readable):
        raise EntityRefused(
            f"No table {address!r} you can read: a cross-reference adapter names tables as "
            "domain.table",
            "entity.crosswalk_table_not_found",
            address=str(address),
        )
    return row


async def _columns(conn: "Connection", table_id: int) -> dict[str, str | None]:
    rows = (
        await conn.execute_core(
            select(table_columns.c.column_name, table_columns.c.data_type).where(
                table_columns.c.table_id == table_id
            )
        )
    ).fetchall()
    return {r.column_name: r.data_type for r in rows}


async def _refuse_parameterized(conn: "Connection", place: Any) -> None:
    from provisa.entities.groundings import parameterized_tables

    parameters = (await parameterized_tables(conn, [place.id])).get(place.id)
    if parameters:
        raise EntityRefused(
            f"Table {place.table_name!r} is parameterized (by {', '.join(parameters)}), so a "
            "cross-reference adapter cannot read it whole",
            "entity.crosswalk_requires_parameters",
            table=place.table_name,
            parameters=", ".join(parameters),
        )


def _column(columns: dict[str, str | None], place: Any, name: Any, *, optional: bool) -> Any:
    if name is None and optional:
        return None
    if not isinstance(name, str) or name not in columns:
        raise EntityRefused(
            f"Table {place.domain_id}.{place.table_name} has no column {name!r}",
            "entity.crosswalk_column_not_found",
            table=f"{place.domain_id}.{place.table_name}",
            column=str(name),
        )
    return name


async def _mapping(
    conn: "Connection",
    item: Any,
    by_table_column: bool,
    readable: "frozenset[str] | None",
) -> dict:
    """One mapping as stored, checked: its system (and source table, exactly when the adapter has
    a source-table column), its table, readable and keyed, and the key columns its key text
    decodes into."""
    from provisa.entities.groundings import table_keys

    if not isinstance(item, dict):
        raise _bad()
    system = item.get("system")
    if not isinstance(system, str) or not system:
        raise _bad()
    source_table = item.get("source_table")
    if by_table_column != (isinstance(source_table, str) and bool(source_table)):
        raise EntityRefused(
            "A mapping names a source-table value exactly when the adapter has a source-table "
            f"column (system {system!r})",
            "entity.crosswalk_source_table_value",
            system=system,
        )
    place = await _place(conn, item.get("table"), readable)
    await _refuse_parameterized(conn, place)
    keys = (await table_keys(conn, [place.id]))[place.id]
    address = f"{place.domain_id}.{place.table_name}"
    if not keys:
        raise EntityRefused(
            f"Table {address} has no key, declared or inferred, so no key text can locate its rows",
            "entity.crosswalk_table_without_key",
            table=address,
        )
    columns = item.get("columns")
    if columns is None and len(keys) == 1:
        columns = list(keys)
    if (
        not isinstance(columns, list)
        or not all(isinstance(c, str) for c in columns)
        or len(columns) != len(set(columns))
        or set(columns) != set(keys)
    ):
        raise EntityRefused(
            f"Table {address}'s key is {', '.join(keys)}: a mapping lists each of its columns "
            "once, in the order their pieces appear in the key text",
            "entity.crosswalk_key_columns",
            table=address,
            key=", ".join(keys),
        )
    separator = item.get("separator")
    if separator is not None and (not isinstance(separator, str) or not separator):
        raise EntityRefused(
            "A separator is text that is not empty", "entity.crosswalk_bad_separator"
        )
    if len(columns) > 1 and separator is None:
        raise EntityRefused(
            f"Table {address}'s key has {len(columns)} columns: its key text needs a separator",
            "entity.crosswalk_separator_needed",
            table=address,
        )
    types = await _columns(conn, place.id)
    for c in columns:
        if decoding_of(types.get(c)) is None:
            raise EntityRefused(
                f"Key column {c!r} of {address} is {types.get(c) or 'of no known type'}: a key "
                "text decodes only into an integer or a text column",
                "entity.crosswalk_key_type_unsupported",
                table=address,
                column=c,
                dataType=types.get(c),
            )
    return {
        "system": system,
        "source_table": source_table if by_table_column else None,
        "table_id": int(place.id),
        "separator": separator,
        "columns": list(columns),
    }


async def _checked(conn: "Connection", item: dict, readable: "frozenset[str] | None") -> dict:
    """A new adapter as stored, checked."""
    place = await _place(conn, item.get("table"), readable)
    await _refuse_parameterized(conn, place)
    columns = await _columns(conn, place.id)
    golden = _column(columns, place, item.get("golden_column"), optional=False)
    system = _column(columns, place, item.get("system_column"), optional=False)
    table = _column(columns, place, item.get("source_table_column"), optional=True)
    key = _column(columns, place, item.get("key_column"), optional=False)
    named = [c for c in (golden, system, table, key) if c is not None]
    if len(set(named)) != len(named):
        raise EntityRefused(
            "A cross-reference adapter's golden-id, source-system, source-table and source-key "
            "columns are different columns",
            "entity.crosswalk_columns_repeat",
            table=f"{place.domain_id}.{place.table_name}",
        )
    mappings = item.get("mappings")
    if not isinstance(mappings, list) or not mappings:
        raise _bad()
    out: list[dict] = []
    for m in mappings:
        stored = await _mapping(conn, m, table is not None, readable)
        if any(
            (o["system"], o["source_table"]) == (stored["system"], stored["source_table"])
            for o in out
        ):
            raise EntityRefused(
                f"Source system {stored['system']!r}"
                + ("" if stored["source_table"] is None else f" table {stored['source_table']!r}")
                + " is mapped twice",
                "entity.crosswalk_mapping_repeated",
                system=stored["system"],
            )
        out.append(stored)
    return {
        "table_id": int(place.id),
        "golden_column": golden,
        "system_column": system,
        "source_table_column": table,
        "key_column": key,
        "mappings": out,
    }


def _stored(item: dict) -> dict:
    return {
        **{k: item.get(k) for k in _KEYS if k != "mappings"},
        "mappings": [
            {k: m.get(k) for k in _MAPPING_KEYS} if isinstance(m, dict) else m
            for m in item.get("mappings") or []
        ],
    }


async def check_crosswalks(
    conn: "Connection", name: str, given: Any, readable: "frozenset[str] | None"
) -> list[dict]:
    """REQ-2281 (amended 2026-12-20): entity ``name``'s cross-reference adapters as stored, from
    ``given``: each named by address (the module's shape) among the tables a caller reaching
    ``readable`` domains may read, or one the entity holds already, sent back as stored with its
    ``table_id`` (one in a domain the caller cannot read is kept as it is). Refused by name: a
    table or column that does not resolve, a parameterized table, columns repeated, a mapping
    naming a source-table value without a source-table column (or none with one), a mapped table
    with no key, key columns that are not its key, a composite key without a separator, a key
    column neither integer nor text, a system mapped twice and a cross-reference table given
    twice."""
    from provisa.entities.store import get_entity

    entity = await get_entity(conn, name)
    if entity is None:
        raise EntityRefused(f"No entity {name!r}", "entity.not_found", name=name)
    if not isinstance(given, list):
        raise _bad()
    held = [_stored(h) for h in entity["crosswalks"]]
    out: list[dict] = []
    for item in given:
        if not isinstance(item, dict):
            raise _bad()
        if "table_id" in item:
            stored = _stored(item)
            if stored not in held:
                raise EntityRefused(
                    f"Entity {name!r} holds no such cross-reference adapter; name a new one by "
                    "its table",
                    "entity.crosswalk_not_held",
                    entity=name,
                )
        else:
            stored = await _checked(conn, item, readable)
        if any(o["table_id"] == stored["table_id"] for o in out):
            raise EntityRefused(
                f"Entity {name!r} is given one cross-reference table twice",
                "entity.crosswalk_repeated",
                entity=name,
            )
        out.append(stored)
    return out


async def _places(conn: "Connection", stored: list[dict]) -> dict[int, Any]:
    """The registered tables of ``stored`` adapters by id (their cross-reference and mapped
    tables): domain, name, source, schema and whether withdrawn. One no longer registered is
    absent."""
    ids = sorted(
        {int(w["table_id"]) for w in stored}
        | {int(m["table_id"]) for w in stored for m in w["mappings"]}
    )
    if not ids:
        return {}
    rows = (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.domain_id,
                registered_tables.c.table_name,
                registered_tables.c.source_id,
                registered_tables.c.schema_name,
                registered_tables.c.withdrawn,
            ).where(registered_tables.c.id.in_(ids))
        )
    ).fetchall()
    return {r.id: r for r in rows}


async def addressed(conn: "Connection", stored: list[dict]) -> list[dict]:
    """``stored`` adapters as a declaration names them (each table ``domain.table``), each still
    carrying its ``table_id`` so it can be sent back unchanged. A table no longer registered is
    named ``None``."""
    places = await _places(conn, stored)

    def address(table_id: int) -> str | None:
        place = places.get(int(table_id))
        return None if place is None else f"{place.domain_id}.{place.table_name}"

    return [
        {
            **_stored(w),
            "table": address(w["table_id"]),
            "mappings": [
                {**{k: m.get(k) for k in _MAPPING_KEYS}, "table": address(m["table_id"])}
                for m in w["mappings"]
            ],
        }
        for w in stored
    ]


def declared_form(addressed_item: dict) -> dict:
    """An addressed adapter as config declares it: by address alone, no table ids."""
    return {
        "table": addressed_item["table"],
        "golden_column": addressed_item["golden_column"],
        "system_column": addressed_item["system_column"],
        "source_table_column": addressed_item["source_table_column"],
        "key_column": addressed_item["key_column"],
        "mappings": [
            {
                "system": m["system"],
                "source_table": m["source_table"],
                "table": m["table"],
                "separator": m["separator"],
                "columns": list(m["columns"]),
            }
            for m in addressed_item["mappings"]
        ],
    }


@dataclass(frozen=True)
class CrosswalkTable:
    """A cross-reference table feeding an entity, in one domain its adapter writes observations
    to (its own, for its refusals, and each mapped table's, for their row locators): its registered
    table (id, source and schema: what its change signal names), so a change to it rebuilds that
    domain's observations."""

    table_id: int
    source_id: str
    schema_name: str
    table_name: str
    domain_id: str


async def load_crosswalks(
    conn: "Connection",
    entity: dict,
    table_node: Callable[[dict], Awaitable[exp.Table]],
    source_tables: set[int],
) -> tuple[tuple[Crosswalk, ...], tuple[CrosswalkTable, ...]]:
    """Entity ``entity``'s adapters as a build reads them, and the domains each feeds. Refused by
    name, so a build never reads one and never builds without it unsaid: an adapter one of whose
    tables is no longer registered, is withdrawn or is parameterized (``crosswalk_unreadable``),
    one mapping a table that is not a source of the entity (``source_tables``: its rows have
    nothing to link), and one whose mapped table's key or key column types changed since it was
    declared (``crosswalk_key_changed``)."""
    from provisa.entities.groundings import parameterized_tables, table_keys

    stored = entity["crosswalks"]
    places = await _places(conn, stored)
    needing = await parameterized_tables(conn, sorted(places))
    name = entity["name"]

    def readable(table_id: int) -> Any:
        place = places.get(int(table_id))
        if place is None or place.withdrawn or place.id in needing:
            raise EntityRefused(
                f"Entity {name!r} has a cross-reference adapter reading table {table_id} that a "
                "build cannot read (no longer registered, withdrawn or parameterized); remove it",
                "entity.crosswalk_unreadable",
                entity=name,
                tableId=int(table_id),
            )
        return place

    async def node(place: Any) -> exp.Table:
        return await table_node(
            {
                "source_id": place.source_id,
                "schema_name": place.schema_name,
                "table_name": place.table_name,
            }
        )

    walks: list[Crosswalk] = []
    fed: list[CrosswalkTable] = []
    for w in stored:
        xref = readable(w["table_id"])
        mappings: list[CrosswalkMapping] = []
        for m in w["mappings"]:
            place = readable(m["table_id"])
            if place.id not in source_tables:
                raise EntityRefused(
                    f"Entity {name!r} maps source system {m['system']!r} to table "
                    f"{place.domain_id}.{place.table_name}, which is no source of it: ground a "
                    "name or identifier of its rows first",
                    "entity.crosswalk_table_not_a_source",
                    entity=name,
                    table=f"{place.domain_id}.{place.table_name}",
                )
            keys = (await table_keys(conn, [place.id]))[place.id]
            types = await _columns(conn, place.id)
            decodings = [decoding_of(types.get(c)) for c in m["columns"]]
            if set(keys) != set(m["columns"]) or None in decodings:
                raise EntityRefused(
                    f"Table {place.domain_id}.{place.table_name}'s key changed since entity "
                    f"{name!r} mapped source system {m['system']!r} to it; map it again",
                    "entity.crosswalk_key_changed",
                    entity=name,
                    table=f"{place.domain_id}.{place.table_name}",
                )
            mappings.append(
                CrosswalkMapping(
                    system=m["system"],
                    source_table=m["source_table"],
                    domain_id=place.domain_id,
                    table_name=place.table_name,
                    table_ref=await node(place),
                    columns=tuple(
                        (c, d) for c, d in zip(m["columns"], decodings, strict=True) if d
                    ),
                    separator=m["separator"],
                )
            )
        walk = Crosswalk(
            domain_id=xref.domain_id,
            table_name=xref.table_name,
            table_ref=await node(xref),
            golden_column=w["golden_column"],
            system_column=w["system_column"],
            key_column=w["key_column"],
            source_table_column=w["source_table_column"],
            mappings=tuple(mappings),
        )
        walks.append(walk)
        for domain in sorted({xref.domain_id, *(m.domain_id for m in mappings)}):
            fed.append(
                CrosswalkTable(
                    table_id=xref.id,
                    source_id=xref.source_id,
                    schema_name=xref.schema_name,
                    table_name=xref.table_name,
                    domain_id=domain,
                )
            )
    return tuple(walks), tuple(fed)


@dataclass(frozen=True)
class ReadColumns:
    """A cross-reference table an adapter reads, with the columns a refusal of one of its rows
    shows: its golden-id, source-system, source-table and source-key columns."""

    table_id: int
    domain_id: str
    table_name: str
    columns: tuple[str, ...]


async def read_columns(conn: "Connection", stored: list[dict]) -> list[ReadColumns]:
    """The cross-reference tables of ``stored`` adapters still registered, each with the columns
    its refusals show."""
    places = await _places(conn, stored)
    out: list[ReadColumns] = []
    for w in stored:
        place = places.get(int(w["table_id"]))
        if place is None:
            continue
        named = (
            w["golden_column"],
            w["system_column"],
            w["source_table_column"],
            w["key_column"],
        )
        out.append(
            ReadColumns(
                table_id=int(place.id),
                domain_id=place.domain_id,
                table_name=place.table_name,
                columns=tuple(c for c in named if c is not None),
            )
        )
    return out
