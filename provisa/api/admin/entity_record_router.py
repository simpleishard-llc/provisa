# Copyright (c) 2026 Kenneth Stott
# Canary: c71d5e02-9b46-4a8f-b3e7-2f60a94d18c5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2450 (amended 2026-12-23): one record of an entity, read under the reader's own rights.

The record view shows a hub row's golden record (each kept value with the columns it was read from
and the rule that kept it), the source rows matched to it with what matched each, and the golden
record views of the domains that adopted the entity.

Every value is read through the governed pipeline as the reader's role: the hub and values tables
(whose rules withhold a value of a source the role does not read whole, REQ-2281 amended
2026-12-14 and 2026-12-23), the link tables of the domains it reaches, and the source and
MDM crosswalk tables themselves. What a match is told by may itself name a table: a row
locator's column, an authoritative key's table, an alias's column, an MDM crosswalk table. Each is
named only to a role served it; to any other the match is told by its rung and score alone.

REQ-2375: each source row says why it belongs: the rule, the score and the evidence, its own
values the rule compared with the other columns of the record holding their equals, each as the
caller reads it. :func:`why_rows` gives the MCP entity tools the same."""

# Requirements: REQ-2450, REQ-2281, REQ-2375, REQ-2394

from __future__ import annotations

import functools
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Request

from provisa.api.admin.capabilities import allowed_domains_request
from provisa.api.admin.entities_router import _input_judge, _pool, _require_reader
from provisa.api.admin.entity_golden_router import adopted
from provisa.api.errors import ApiError
from provisa.entities import groundings, hub_keys, record_view, store
from provisa.entities.build import STEWARDS_ALIAS
from provisa.entities.crosswalk import COLUMNS, SPACE_PREFIX, named_columns, names_row
from provisa.entities.crosswalk_store import is_text, kind_of
from provisa.entities.model import KEY_ROLE, LOCATOR_ROLE
from provisa.entities.record_view import Evidence, Matched, RowLink, SourceTable

if TYPE_CHECKING:
    from provisa.core.database import Connection

router = APIRouter(prefix="/admin/entities", tags=["admin", "entities"])

#: The data type of each registered column, by (table id, column).
Types = Mapping[tuple[int, str], str | None]


async def _governed(sql: str, role: str) -> list[tuple]:
    from provisa.api.mcp import entity_tools

    return await entity_tools._governed(sql, role)


async def _entity(conn: "Connection", name: str) -> dict:
    entity = await store.get_entity(conn, name)
    if entity is None:
        raise ApiError(404, "entity.not_found", f"No entity {name!r}", name=name)
    return entity


async def _link_domains(request: Request, sources: list[dict]) -> list[str]:
    """The domains feeding the entity that the caller reaches and whose link table stands."""
    from provisa.api.app import state
    from provisa.api.mcp.entity_tools import _built, _readable
    from provisa.entities.served import LINKS

    allowed = allowed_domains_request(request)
    built = await _built(state, LINKS)
    return sorted(
        {
            s["domain_id"]
            for s in sources
            if s["domain_id"] in built and _readable(allowed, s["domain_id"])
        }
    )


@router.get("/{name}/records")
async def records(request: Request, name: str) -> dict:
    """What the Records tab shows before a search, each counted under the caller's own rights: the
    entity's records, the source rows that went into them, and its open alias suggestions
    (``review``: None for a caller who decides none). ``built``: false before the entity's first
    build, when it has no records to count."""
    from provisa.api.admin.entity_alias_review_router import suggested
    from provisa.api.app import state
    from provisa.api.mcp.entity_tools import _domain_table, _hub, hub_built
    from provisa.entities.served import link_table

    _require_reader(request)
    role = request.state.role
    pool = await _pool()
    async with pool.acquire() as acquired:
        conn = cast("Connection", acquired)
        await _entity(conn, name)
        sources = await groundings.entity_sources(conn, name)
    if not await hub_built(state, name):
        return {"built": False, "records": 0, "source_rows": 0, "review": None}
    [(held,)] = await _governed(record_view.records_sql(_hub(name)), role)
    rows = 0
    for domain_id in await _link_domains(request, sources):
        links = _domain_table(link_table(domain_id))
        [(found,)] = await _governed(record_view.rows_count_sql(links, name), role)
        rows += int(found)
    review = await suggested(request, name)
    return {
        "built": True,
        "records": int(held),
        "source_rows": rows,
        "review": len(review["suggestions"]) if review["can_decide"] else None,
    }


class _Reader:
    """What the caller's role is served of the tables a record names: each by its id, as the
    statements of its own name it."""

    def __init__(self, role: str, sources: list[dict], allowed: frozenset[str] | None) -> None:
        from provisa.api.app import state

        self._state = state
        self.role = role
        self._allowed = allowed
        self.sources = sources
        self.rows: dict[int, dict] = {t["id"]: t for t in state.tables}
        self._published: dict[int, tuple[str, dict[str, str]] | None] = {}

    def published(self, table_id: int) -> tuple[str, dict[str, str]] | None:
        """The table's relation and the name each column the role is served is read by; None for a
        table it is not served."""
        from provisa.api.mcp.entity_tools import _readable
        from provisa.discovery.gather import _published_as

        if table_id not in self._published:
            reached = table_id in self.rows and _readable(
                self._allowed, self.rows[table_id]["domain_id"]
            )
            self._published[table_id] = (
                _published_as(self._state, self.role, table_id) if reached else None
            )
        return self._published[table_id]

    def serves(self, table_id: int, *columns: str) -> bool:
        published = self.published(table_id)
        return published is not None and set(columns) <= set(published[1])

    def place(self, table_id: int, column: str) -> dict:
        """A served column as the caller is shown it: its table and column, by id and name."""
        row = self.rows[table_id]
        aliases = {c["column_name"]: c.get("alias") for c in row["columns"]}
        return {
            "table_id": table_id,
            "domain_id": row["domain_id"],
            "table_name": row["table_name"],
            "alias": row.get("alias"),
            "column_name": column,
            "column_alias": aliases[column],
        }

    def of_table(self, table_id: int) -> list[dict]:
        return [s for s in self.sources if s["table_id"] == table_id]

    def of_ref(self, ref: str) -> list[dict]:
        """The served columns a ``source_ref`` names. It names no domain, so two tables of one
        name are each one it may be."""
        found: dict[tuple[int, str], None] = {}
        for s in self.sources:
            at = s if s["lookup"] is None else s["lookup"]
            if f"{at['table_name']}.{at['column_name']}" == ref:
                found[(at["table_id"], at["column_name"])] = None
        return [self.place(t, c) for t, c in found if self.serves(t, c)]

    def crosswalk(self, table_id: int) -> tuple[str, dict[str, str]] | None:
        """MDM crosswalk table ``table_id`` as :meth:`published` tells it, where the role is served
        every canonical column of it."""
        published = self.published(table_id)
        if published is None or not set(COLUMNS) <= set(published[1].values()):
            return None
        return published

    def told_crosswalk(self, space: str) -> str | None:
        """The space of an MDM crosswalk table's master ids, which names the table, where the role
        is served every table it may be."""
        named = [t for t, row in self.rows.items() if crosswalk_space(row) == space]
        return space if named and all(self.crosswalk(t) is not None for t in named) else None

    def space(self, rung: str, space: str | None) -> str | None:
        """The space a row was matched in by ``rung``, where it names nothing the role is not
        served: an identifier's kind; an identity relationship's column or an authoritative key's
        table, by every table it may be. An MDM crosswalk table is told by :func:`_reference`."""
        if space is None or rung == "identifier":
            return space
        if rung == KEY_ROLE:
            named = [
                (s["table_id"], s["column_name"])
                for s in self.sources
                if s["role"] == KEY_ROLE and s["table_name"] == space
            ]
        else:
            named = [
                (s["table_id"], column)
                for s in self.sources
                for column, _space in s["locators"]
                if f"{s['table_name']}.{column}" == space
            ]
        return space if named and all(self.serves(t, c) for t, c in named) else None


def crosswalk_space(row: Mapping[str, Any]) -> str:
    """The key space of the master ids of the MDM crosswalk table ``row`` places."""
    return f"{SPACE_PREFIX}{row['domain_id']}.{row['table_name']}"


def spaces_told(
    request: Request, role: str, sources: list[dict]
) -> Callable[[str, str | None], str | None]:
    """The space a link was matched in (its rung and key space), as ``role`` may be told it, an MDM
    crosswalk table's included; None where it names a table or a column the role is not served.
    Read of the role's schema alone: no source is asked."""
    reader = _Reader(role, sources, allowed_domains_request(request))

    @functools.cache
    def told(rung: str, space: str | None) -> str | None:
        if space is not None and rung == "locator" and space.startswith(SPACE_PREFIX):
            return reader.told_crosswalk(space)
        return reader.space(rung, space)

    return told


def _golden(
    reader: _Reader, hub: Mapping[str, Any], values: list[dict], adopted: dict
) -> dict[str, Any]:
    """The golden record: its values, each with its sources, and the views of the domains that
    adopted it, each with the columns the caller is served and their place in column lineage."""
    from provisa.api.admin.lineage_router import _relation_of
    from provisa.lineage.native import sql_column_name

    views = []
    for view in adopted["views"]:
        published = reader.published(view["table_id"])
        columns = []
        if published is not None:
            row = reader.rows[view["table_id"]]
            relation = _relation_of(row["domain_id"], row["table_name"])
            columns = [
                {"name": c["column_name"], "lineage": f"{relation}.{sql_column_name(c)}"}
                for c in row["columns"]
                if c["column_name"] in published[1]
            ]
        views.append({**view, "columns": columns})
    kept = []
    for v in record_view.golden_values(hub, values):
        refs = v.pop("refs")
        kept.append({**v, "sources": [p for ref in refs for p in reader.of_ref(ref)]})
    return {
        "values": kept,
        # A hub row with no name says so (``no_name``); one whose name is withheld says nothing.
        "name_withheld": hub["display_name"] is None and hub["display_reason"] is None,
        "views": views,
        "hidden_count": adopted["hidden_count"],
        "request_domains": adopted["request_domains"],
        "domains": adopted["domains"],
    }


async def _stands_for(
    name: str, matched: list[Matched], domains: list[str]
) -> Callable[[str, str], bool]:
    """Whether a name a row holds is an alias standing for a name the record was matched by: by a
    steward's alias, a column's or a list's, or a steward's of the name a column's stands for.
    Asked only of names the caller's own read of the values table was given (``matched``)."""
    from provisa.api import _entity_tables

    if not matched:
        return lambda _alias, _canonical: False
    pool = await _pool()
    async with pool.acquire() as acquired:
        stewards = (await store.entity_for_build(cast("Connection", acquired), name)).aliases
    listed = {
        (a["alias"], a["canonical"])
        for a in await _entity_tables.column_aliases(name, domains)
        if not a["conflict"]
    }

    def judge(alias: str, canonical: str) -> bool:
        said = {c for a, c in listed if a == alias}
        return canonical in said | {stewards[n] for n in {alias, *said} if n in stewards}

    return judge


def _alias(
    reader: _Reader,
    links: list[RowLink],
    matched: list[Matched],
    judge: Callable[[str, str], bool],
) -> dict | None:
    """The alias a row was matched by: the name it holds, the name that stands for, and the column
    saying so (none for a steward's alias)."""
    for link in links:
        for m in matched if link.role == "name" else ():
            if m.own == link.source_ref and judge(link.norm_value, m.canonical):
                stewards = m.said_by == STEWARDS_ALIAS
                return {
                    "alias": link.raw_value,
                    "canonical": m.canonical,
                    "stewards": stewards,
                    "sources": [] if stewards else reader.of_ref(m.said_by),
                }
    return None


async def _types(conn: "Connection", table_ids: set[int]) -> Types:
    from sqlalchemy import select

    from provisa.core.schema_org import table_columns

    c = table_columns.c
    rows = await conn.execute_core(
        select(c.table_id, c.column_name, c.data_type).where(c.table_id.in_(table_ids))
    )
    return {(r.table_id, r.column_name): r.data_type for r in rows.fetchall()}


@dataclass(frozen=True)
class _Named:
    """A set of columns an MDM crosswalk table names rows of a source table by: the crosswalk
    table and the key space of its master ids, the columns as its rows write them, and their
    registered names."""

    table_id: int
    space: str
    written: str
    columns: tuple[str, ...]


def _source_name(reader: _Reader, table_id: int) -> tuple[str, str]:
    """The source and the name a crosswalk row names a served table by."""
    published = reader.published(table_id)
    assert published is not None  # asked of a table the caller is served
    return reader.rows[table_id]["source_id"], SourceTable(*published, frozenset()).ref().name


async def _named_by(
    reader: _Reader, entity: str, table_id: int, spaces: Collection[str | None]
) -> list[_Named]:
    """The sets of columns rows of ``table_id`` are named by in the MDM crosswalk tables of
    ``spaces``, of those the caller is served whole: every canonical column of the crosswalk
    table, and each column it names."""
    published = reader.published(table_id)
    if published is None:
        return []
    registered = {served: column for column, served in published[1].items()}
    out: list[_Named] = []
    for marked, row in sorted(reader.rows.items()):
        space = crosswalk_space(row)
        crosswalk = reader.crosswalk(marked) if space in spaces else None
        if crosswalk is None:
            continue
        sql = record_view.crosswalk_columns_sql(
            SourceTable(*crosswalk, frozenset()).ref(), entity, *_source_name(reader, table_id)
        )
        for (written,) in await _governed(sql, reader.role):
            names = named_columns(written)
            if names is not None and set(names) <= set(registered):
                out.append(_Named(marked, space, written, tuple(registered[n] for n in names)))
    return out


async def _reference(
    reader: _Reader,
    entity: str,
    types: Types,
    table_id: int,
    named: list[_Named],
    row: Mapping[str, str | None] | None,
) -> dict | None:
    """The row of an MDM crosswalk table that names a source row the caller reads as ``row``: its
    table, master id and keys, read as the caller. None where the caller is not served the
    crosswalk table's columns, the source row is not known to it, or the table's rules withhold
    the crosswalk row."""
    if row is None:
        return None
    for n in named:
        held = [
            (kind_of(types[(table_id, c)]), text) for c in n.columns if (text := row[c]) is not None
        ]
        if len(held) != len(n.columns):
            continue  # a column with no value: no crosswalk row names it by these columns
        published = reader.published(n.table_id)
        assert published is not None  # _named_by asked it of a table the caller is served
        relation, exposed = published
        sql = record_view.crosswalk_rows_sql(
            SourceTable(relation, exposed, frozenset()).ref(),
            entity,
            *_source_name(reader, table_id),
            n.written,
            held,
        )
        for master_id, keys in await _governed(sql, reader.role):
            if names_row(keys, held):
                [master] = [c for c, served in exposed.items() if served == "master_id"]
                return {**reader.place(n.table_id, master), "master_id": master_id, "keys": keys}
    return None


async def _table_rows(
    reader: _Reader,
    entity: str,
    table_id: int,
    rows: Mapping[str, list[RowLink]],
    types: Types,
    named: list[_Named],
) -> dict[str, dict[str, str | None]]:
    """The rows of source table ``table_id`` that ``rows`` (their links by ``row_key``) name, as
    the caller reads them now: the columns feeding the entity, the key, those an identity
    relationship joins its rows by and those an MDM crosswalk table names its rows by (``named``),
    by ``row_key``. One the
    caller cannot tell by its key -- the key not served, masked, or changed since the build -- is
    not among them, and the record view says so of it."""
    fed = reader.of_table(table_id)
    published = reader.published(table_id)
    if published is None or not fed or not reader.serves(table_id, *fed[0]["key_columns"]):
        return {}
    keys = list(fed[0]["key_columns"])
    relation, exposed = published
    columns = sorted(
        {
            *keys,
            *(s["column_name"] for s in fed if s["column_name"] in exposed),
            *(c for n in named for c in n.columns),
            *(c for c, _space in fed[0]["locators"] if c in exposed),
        }
    )
    text = frozenset(c for (t, c), kind in types.items() if t == table_id and is_text(kind))
    sql = record_view.source_rows_sql(SourceTable(relation, exposed, text), rows.values(), columns)
    if sql is None:
        return {}
    located: dict[str, dict[str, str | None]] = {}
    name = reader.rows[table_id]["table_name"]
    for read in await _governed(sql, reader.role):
        row = {c: None if v is None else str(v) for c, v in zip(columns, read, strict=True)}
        located[record_view.row_key(entity, name, {k: row[k] for k in keys})] = row
    pool = await _pool()
    async with pool.acquire() as acquired:
        held = await hub_keys.of_rows(cast("Connection", acquired), entity, located)
    return {key: located[locator] for locator, key in held.items() if key in rows}


def _shown_values(reader: _Reader, table_id: int, held: Mapping[str, str | None]) -> list[dict]:
    """A source row's values the caller is served, each with its column and the role it feeds the
    entity in."""
    roles = {s["column_name"]: s for s in reversed(reader.of_table(table_id))}
    return [
        {
            **reader.place(table_id, column),
            "value": value,
            "role": roles[column]["role"],
            "key_space": roles[column]["key_space"],
        }
        for column, value in sorted(held.items())
        if column in roles and reader.serves(table_id, column)
    ]


def _evidence(
    reader: _Reader,
    table_id: int,
    links: list[RowLink],
    row: Mapping[str, str | None] | None,
    alias_of: Callable[[list[RowLink]], dict | None],
    unmasked: Callable[[int, str], bool],
) -> list[Evidence]:
    """REQ-2375: the values the source row of ``links`` holds that rows are matched by, and which of
    them it belongs to its record by. An identity relationship's is in no link, so it is read of
    ``row``, the row as the caller reads it; an alias is compared as the name it stands for."""
    held: list[tuple[str, str, tuple[str, str | None, str], bool]] = []
    for k in links:
        alias = alias_of([k])
        as_ = k.norm_value if alias is None else alias["canonical"]
        held.append(
            (k.source_column, k.raw_value, (k.role, k.key_space, as_), record_view.decides(k))
        )
    if row is not None:
        for column, space in reader.of_table(table_id)[0]["locators"]:
            value = row[column] if reader.serves(table_id, column) else None
            if value:  # an empty value joins nothing (``build._text_alone``)
                joined = (links[0].rung, links[0].rung_key_space) == (LOCATOR_ROLE, space)
                held.append((column, value, (LOCATOR_ROLE, space, value), joined))
    return [
        Evidence(
            links[0].row_key,
            table_id,
            column,
            value,
            compared_as if unmasked(table_id, column) else None,
            decides,
        )
        for column, value, compared_as, decides in held
    ]


async def _source_rows(
    reader: _Reader,
    entity: dict,
    domain_id: str,
    links: list[RowLink],
    types: Types,
    alias_of: Callable[[list[RowLink]], dict | None],
    unmasked: Callable[[int, str], bool],
) -> list[tuple[dict, list[Evidence]]]:
    """The source rows of ``domain_id`` that ``links`` name, each with its system, table, key,
    values and what matched it, and beside it the values of it that rows are matched by."""
    by_table: dict[str, dict[str, list[RowLink]]] = {}
    for link in links:
        by_table.setdefault(link.source_table, {}).setdefault(link.row_key, []).append(link)
    out: list[tuple[dict, list[Evidence]]] = []
    for table_name, rows in sorted(by_table.items()):
        # A link names its table by domain and name: two of one name are told apart by their rows.
        ids = [
            t
            for t, row in sorted(reader.rows.items())
            if (row["domain_id"], row["table_name"]) == (domain_id, table_name)
            and reader.published(t) is not None
        ]
        if not ids:
            continue
        spaces = {k.rung_key_space for held in rows.values() for k in held if k.rung == "locator"}
        named = {t: await _named_by(reader, entity["name"], t, spaces) for t in ids}
        read = {t: await _table_rows(reader, entity["name"], t, rows, types, named[t]) for t in ids}
        for row_key, held in sorted(rows.items()):
            [table_id, *_] = [*(t for t in ids if row_key in read[t]), *ids]
            place = reader.rows[table_id]
            key: dict[str, str | None] | None = None
            # A row the caller cannot tell by its key is shown by the values its links hold.
            shown: dict[str, str | None] = {k.source_column: k.raw_value for k in held}
            if row_key in read[table_id]:
                shown = read[table_id][row_key]
                key = {c: shown[c] for c in reader.of_table(table_id)[0]["key_columns"]}
            best = max(held, key=lambda k: k.score)
            alias = alias_of(held)
            shown_row = {
                "row": row_key,
                "source_id": place["source_id"],
                "domain_id": domain_id,
                "table_id": table_id,
                "table_name": table_name,
                "alias": place.get("alias"),
                "key": None
                if key is None
                else [{**reader.place(table_id, c), "value": v} for c, v in key.items()],
                "values": _shown_values(reader, table_id, shown),
                "evidence": {
                    "rung": best.rung,
                    "rule": record_view.rule_of(best.rung, aliased=alias is not None),
                    "key_space": reader.space(best.rung, best.rung_key_space),
                    "score": float(best.score),
                    "alias": alias,
                    "reference": await _reference(
                        reader,
                        entity["name"],
                        types,
                        table_id,
                        [n for n in named[table_id] if n.space == best.rung_key_space]
                        if best.rung == "locator"
                        else [],
                        read[table_id].get(row_key),
                    ),
                },
            }
            told = _evidence(
                reader, table_id, held, read[table_id].get(row_key), alias_of, unmasked
            )
            out.append((shown_row, told))
    return out


def _detail(value: Any) -> Any:
    """A hub row's own field as JSON carries it: a time as its text."""
    return value if value is None or isinstance(value, (bool, str)) else str(value)


async def _hub_row(name: str, key: str, role: str) -> dict:
    """The hub row ``key`` as ``role`` reads it; refused by name where there is none."""
    from provisa.api.app import state
    from provisa.api.mcp.entity_tools import _hub, hub_built

    if await hub_built(state, name):
        for row in await _governed(record_view.hub_sql(_hub(name), key), role):
            return dict(zip(record_view.HUB_READ, row, strict=True))
    raise ApiError(404, "entity.record_not_found", f"No {name} record {key!r}", name=name, key=key)


async def _mentions(request: Request, reader: _Reader, name: str, key: str) -> list[dict]:
    """Where record ``key`` is mentioned in scanned text, as far as the caller may read it, the
    surest first (REQ-2281, amended 2026-12-27, ONE KIND OF ENTITY): the text column, the text and
    the score."""
    from provisa.api.app import state
    from provisa.api.mcp.entity_tools import mentions_read

    out: list[dict] = []
    for domain_id, table_name, column, text, _matched, score in await mentions_read(
        state, reader.role, request, name, key
    ):
        # A link names its table by domain and name; the caller is served the column.
        table_id = next(
            t
            for t, row in sorted(reader.rows.items())
            if (row["domain_id"], row["table_name"]) == (domain_id, table_name)
            and any(c["column_name"] == column for c in row["columns"])
        )
        out.append({**reader.place(table_id, column), "text": text, "score": score})
    return sorted(out, key=lambda m: -m["score"])


async def _explained_rows(
    request: Request, reader: _Reader, entity: dict, key: str, types: Types, values: list[dict]
) -> tuple[list[dict], list[dict]]:
    """The source rows of record ``key`` that the caller may read, each with why it belongs to the
    record (REQ-2375), and the spellings of the values they belong by: each once, a row's evidence
    naming its own by their places in the list (``record_view.spellings``). ``values``: the
    caller's read of the record's rows of the values table."""
    from provisa.api._entity_admission import kept_reads
    from provisa.api.mcp.entity_tools import _domain_table
    from provisa.entities.served import link_table

    name = entity["name"]
    domains = await _link_domains(request, reader.sources)
    sees = _input_judge(request)
    matched = record_view.matched_names(values)
    judge = await _stands_for(name, matched, domains)
    pool = await _pool()
    async with pool.acquire() as acquired:
        reads = await kept_reads(cast("Connection", acquired), reader.role)
    unmasked = functools.cache(reads.unmasked)

    def alias_of(links: list[RowLink]) -> dict | None:
        return _alias(reader, links, matched, judge)

    listed: list[tuple[dict, list[Evidence]]] = []
    for domain_id in domains:
        sql = record_view.links_sql(_domain_table(link_table(domain_id)), name, key)
        links = [
            link
            for link in (RowLink(*r) for r in await _governed(sql, reader.role))
            if sees(domain_id, link.source_table, link.source_column)
        ]
        listed += await _source_rows(reader, entity, domain_id, links, types, alias_of, unmasked)
    spelled, by_row = record_view.spellings([e for _row, held in listed for e in held])
    for row, _held in listed:
        # A row no compared value matched belongs by none.
        row["evidence"]["values"] = by_row[row["row"]] if row["row"] in by_row else []
    return [row for row, _held in listed], [
        {
            **reader.place(s.table_id, s.column),
            "value": s.value,
            "rows": s.rows,
            "equals": s.equals,
        }
        for s in spelled
    ]


async def _inputs(name: str) -> tuple[dict, list[dict], Types]:
    """Entity ``name``, its sources and the types of their tables' columns."""
    pool = await _pool()
    async with pool.acquire() as acquired:
        conn = cast("Connection", acquired)
        entity = await _entity(conn, name)
        sources = await groundings.entity_sources(conn, name)
        return entity, sources, await _types(conn, {s["table_id"] for s in sources})


async def _kept_values(name: str, key: str, role: str) -> list[dict]:
    """The values kept for record ``key``, as ``role`` reads them."""
    from provisa.api.mcp.entity_tools import _values

    return [
        dict(zip(record_view.VALUES_READ, v, strict=True))
        for v in await _governed(record_view.values_sql(_values(name), key), role)
    ]


async def why_rows(
    request: Request, role: str, name: str, key: str
) -> tuple[list[dict], list[dict]]:
    """REQ-2375: each source row of record ``key`` of entity ``name`` that ``role`` may read, with
    the rule, the score and the evidence it belongs by, and the spellings that evidence names
    (:func:`_explained_rows`); none before the entity's first build."""
    from provisa.api.app import state
    from provisa.api.mcp.entity_tools import hub_built

    _require_reader(request)
    entity, sources, types = await _inputs(name)
    if not await hub_built(state, name):
        return [], []
    reader = _Reader(role, sources, allowed_domains_request(request))
    values = await _kept_values(name, key, role)
    return await _explained_rows(request, reader, entity, key, types, values)


@router.get("/{name}/record")
async def record(request: Request, name: str, key: str) -> dict:
    """The record of entity ``name`` whose hub key is ``key``, as the caller may read it."""
    _require_reader(request)
    role = request.state.role
    entity, sources, types = await _inputs(name)
    hub = await _hub_row(name, key, role)
    values = await _kept_values(name, key, role)
    reader = _Reader(role, sources, allowed_domains_request(request))
    listed, spelled = await _explained_rows(request, reader, entity, key, types, values)
    return {
        "entity": name,
        "hub_key": key,
        "display_name": hub["display_name"],
        "details": {
            c: _detail(hub[c])
            for c in ("norm_name", "first_seen", "last_seen", "retired", "excluded")
        },
        "golden": _golden(reader, hub, values, await adopted(request, name)),
        "sources": listed,
        "spellings": spelled,
        "mentions": await _mentions(request, reader, name, key),
        # REQ-2282: the type of name found in text whose names are records of the entity.
        "text_type": entity["text_type"],
    }
