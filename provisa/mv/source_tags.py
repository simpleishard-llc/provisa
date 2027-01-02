# Copyright (c) 2026 Kenneth Stott
# Canary: 43ba91a6-a355-4b6c-97a8-930eab1c1df6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The tags a derived column is given of the columns it comes from (REQ-1375, A TAG SAYS WHETHER
IT IS COPIED TO DERIVED COLUMNS).

A derived column is a view's, materialized or not, an adopted golden record's, or a table's
calculated one. A tag says by its ``copy_to_derived`` whether a column made from one that carries it,
on itself or through its term, is given it: ``any_use`` where any source has it, ``same_values``
where the column holds its sources' values unchanged and each of them has it. It is given once for
each source: what a person takes off stays off, and a source the column gains later is new. What
each column was given, and of which sources, is recorded on its table
(``registered_tables.copied_tags``).

The columns a view reads stand for themselves, each registered view's among them: a tag taken off
one is not found again beneath it. An entity's own views and a Class's definition, which hold no
tag of a person's, are read through, as :mod:`provisa.mv.source_rules` reads them.

An adopted golden record's identifiers are those its entity declares (REQ-2281), whatever tag its
sources have; its key is a key, not an identifier.

A column that was there before its table had a record is given nothing for what it comes from
already: it starts from that (:func:`_since`). One whose source is not registered, or whose entity
is not in service, waits: it has no record, and a later save that finds its source gives it its
tags."""

# Requirements: REQ-1375, REQ-2281

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple

from sqlalchemy import select

import sqlglot.expressions as exp

from provisa.core.class_identifiers import IDENTIFIER_TAG
from provisa.core.models import DERIVED_SOURCE_ID, TagAssignment, base_tag_id
from provisa.core.schema_org import registered_tables, table_columns, tag_assignments
from provisa.mv.source_rules import Defined, _Copier, _registered

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.core.models import Table

#: Why a copied tag is on its column. Which columns it was copied from is told apart from this, to
#: those who may be told of them (:func:`given`): anyone who sees the tag reads its reason.
REASON = "Copied from a column this one is made from."

_Column = tuple[int, str]
#: What a column comes from, and whether it holds a source's values unchanged.
_Origin = tuple[frozenset[_Column], bool]


class TagNotCopied(ValueError):
    """A save declines a tag that a column has and the save does not copy to it: what is on a
    column already is taken off it as any tag is, with the right that asks."""

    code = "tag.not_copied"

    def __init__(self, column: str, tag_id: str) -> None:
        super().__init__(
            f"Column {column!r} has tag {tag_id!r} from before this save, so the save cannot "
            "decline it; unassignTag removes a tag a column has"
        )
        self.params = {"column": column, "tag": tag_id}


class Was(NamedTuple):
    """A table with derived columns, as stored."""

    columns: frozenset[str]
    #: What a view is defined by; None for a table.
    defined: Defined | None
    computed: list[dict[str, str]]
    #: ``registered_tables.copied_tags``: None where none was ever recorded.
    record: dict[str, dict[str, Any]] | None


class Copied(NamedTuple):
    """A tag given to ``column``, with the address of each source column that has it."""

    column: str
    tag_id: str
    sources: list[list[str]]


async def derived_columns(conn: "Connection") -> dict[int, Was]:
    """The tables in service with derived columns, as stored now: what :func:`copy_source_tags`
    tells what a save changed from. An entity's own views and a domain's library views are none:
    Provisa declares them."""
    from provisa.entities.served import is_entity_view
    from provisa.reference_library.domain_tables import owned_kind

    rows = (
        await conn.execute_core(
            select(registered_tables).where(registered_tables.c.retired.is_(False))
        )
    ).fetchall()
    held = {r.id: dict(r._mapping) for r in rows}
    derived = {
        table_id: row
        for table_id, row in held.items()
        if row["computed_columns"]
        or (
            row["source_id"] == DERIVED_SOURCE_ID
            and row["view_sql"] is not None
            and not is_entity_view(row)
            and owned_kind(row) is None
        )
    }
    names: dict[int, set[str]] = {table_id: set() for table_id in derived}
    found = await conn.execute_core(
        select(table_columns.c.table_id, table_columns.c.column_name).where(
            table_columns.c.table_id.in_(list(derived)), table_columns.c.retired.is_(False)
        )
    )
    for r in found.fetchall():
        names[r.table_id].add(r.column_name)
    return {
        table_id: Was(
            frozenset(names[table_id] | {c["name"] for c in row["computed_columns"]}),
            Defined.of(row) if _is_view(row) else None,
            row["computed_columns"],
            row["copied_tags"],
        )
        for table_id, row in derived.items()
    }


def _is_view(row: Mapping[str, Any]) -> bool:
    return row["source_id"] == DERIVED_SOURCE_ID and row["view_sql"] is not None


async def copy_source_tags(
    conn: "Connection",
    before: Mapping[int, Was],
    *,
    only: int | set[int] | None = None,
    declared: Iterable["Table"] | None = None,
    declined: Mapping[str, Iterable[str]] | None = None,
) -> None:
    """Give each derived column a save makes the tags its sources pass on, and each it had those
    of the sources it gains. ``before``: :func:`derived_columns` as the save began. ``only``: the
    table or tables saved, whose saver declined, by column, the tags of ``declined``; one a column
    has that this save does not copy is refused (:class:`TagNotCopied`). ``declared``: those of a configuration
    loaded, each with the tags it says were taken off (``Table.removed_copied_tags``)."""
    now = await derived_columns(conn)
    off: dict[int, dict[str, set[str]]] = {}
    if declared is not None:
        tables = list(declared)
        saved = await _registered(conn, tables)
        for table in tables:
            if table.removed_copied_tags:
                [table_id] = await _registered(conn, [table])
                off[table_id] = {c: set(tags) for c, tags in table.removed_copied_tags.items()}
    elif only is not None:
        saved = {only} if isinstance(only, int) else only
    else:
        raise ValueError("copy_source_tags is given a table saved, or those declared")
    due = saved & now.keys()
    if declined:
        [table_id] = saved
        off[table_id] = {c: {base_tag_id(t) for t in tags} for c, tags in declined.items()}
    if due:
        giver = await _Giver.of(conn, due, before, off)
        for table_id in sorted(due):
            await giver.settle(table_id)
    if declined:
        await _require_off(conn, off)


async def _require_off(conn: "Connection", declined: Mapping[int, Mapping[str, set[str]]]) -> None:
    """Refuse a tag declined that its column has once all is saved."""
    for table_id, columns in declined.items():
        held = await conn.execute_core(
            select(tag_assignments.c.column_name, tag_assignments.c.base_tag_id).where(
                tag_assignments.c.object_type == "column", tag_assignments.c.table_id == table_id
            )
        )
        for column, tag in sorted((r.column_name, r.base_tag_id) for r in held.fetchall()):
            if tag in columns.get(column, ()):
                raise TagNotCopied(column, tag)


def declined_by_column(declined: Iterable[Any] | None) -> dict[str, list[str]]:
    """The tags a form declined, each a ``column`` and a ``tag_id``, by column."""
    out: dict[str, list[str]] = {}
    for one in declined or ():
        out.setdefault(one.column, []).append(one.tag_id)
    return out


async def offered_by_save(
    conn: "Connection", table: "Table", *, reads: Callable[[int, str], bool] | None = None
) -> list[Copied]:
    """The tags saving ``table`` would copy to its columns: what its form shows before it is
    saved. Nothing is written. ``reads``: told to one who reads only the columns it says, to whom
    any other is a column without tags."""
    before = await derived_columns(conn)
    same = await _registered(conn, [table])
    table_id = next(iter(same)) if same else UNSAVED
    giver = await _Giver.of(conn, {table_id}, before, {}, unsaved=table)
    if reads is not None:
        giver.tags = {column: tags for column, tags in giver.tags.items() if reads(*column)}
    return await giver.offers(table_id)


#: The id of a table not registered yet, among those that are.
UNSAVED = -1


def given(record: Mapping[str, Any] | None) -> list[Copied]:
    """The tags the columns of a table were given, by its ``copied_tags``."""
    return [
        Copied(column, tag_id, sources)
        for column, of_column in (record or {}).items()
        for tag_id, sources in of_column["tags"].items()
    ]


def still_held(record: Mapping[str, Any] | None, held: Iterable[tuple[str, str]]) -> list[Copied]:
    """The tags the columns of a table were given of source columns that they still have, by its
    ``copied_tags`` and the (column, base tag) pairs it holds: what is told beside its columns. One
    declined or taken off is recorded too, and one of its entity's own has no source to tell."""
    has = set(held)
    return [c for c in given(record) if c.sources and (c.column, base_tag_id(c.tag_id)) in has]


def removed(
    record: Mapping[str, Any] | None, held: Iterable[tuple[str, str]]
) -> dict[str, list[str]]:
    """The tags the columns of a table were given that they no longer have, by its ``copied_tags``
    and the (column, base tag) pairs it holds: what a configuration states, so that loading it
    into another store does not put them back."""
    has = set(held)
    out: dict[str, list[str]] = {}
    for column, tag_id, _sources in given(record):
        if (column, base_tag_id(tag_id)) not in has:
            out.setdefault(column, []).append(tag_id)
    return out


@dataclass
class _Giver:
    """What the tables saved were, what their columns come from, and the tags those carry."""

    conn: "Connection"
    before: Mapping[int, Was]
    #: The tags taken off, by table and column: recorded as given and not put on.
    off: Mapping[int, Mapping[str, set[str]]]
    due: set[int]
    copier: _Copier
    #: The tags that are copied, by base id, with how.
    rules: dict[str, str]
    #: The tags each column carries, by its table and name: its own and its term's.
    tags: dict[_Column, list[str]]
    settled: set[int] = field(default_factory=set)

    @classmethod
    async def of(
        cls,
        conn: "Connection",
        due: set[int],
        before: Mapping[int, Was],
        off: Mapping[int, Mapping[str, set[str]]],
        *,
        unsaved: "Table | None" = None,
    ) -> "_Giver":
        """``unsaved``: the one table due, as a form not saved yet states it."""
        from provisa.core.repositories import tag as tag_repo
        from provisa.core.term_tags import effective_column_tags

        # Every view stands for itself: only an entity's and a Class's definitions are read through.
        stored = await conn.execute_core(
            select(registered_tables.c.id).where(
                registered_tables.c.source_id == DERIVED_SOURCE_ID,
                registered_tables.c.view_sql.is_not(None),
            )
        )
        views = set(stored.scalars().all())
        copier = await _Copier.of(
            conn, {t: {} for t in due if unsaved is None and t in views}, views
        )
        if unsaved is not None:
            [table_id] = due
            await copier.read_as(table_id, unsaved)
        rules = {
            t["id"]: t["copy_to_derived"]
            for t in await tag_repo.list_all(conn)
            if t["copy_to_derived"] != "never"
        }
        tags = {
            column: sorted({t["tag_id"] for t in carried if t["base_tag_id"] in rules})
            for column, carried in (await effective_column_tags(conn)).items()
        }
        return cls(conn, before, off, due, copier, rules, tags)

    async def settle(self, table_id: int) -> None:
        """Put on the columns of ``table_id`` what they are given, after those of the tables saved
        with it that they come from."""
        from provisa.core.repositories import table as table_repo
        from provisa.core.repositories import tag as tag_repo

        if table_id in self.settled:
            return
        self.settled.add(table_id)
        origins = await self._origins(table_id)
        for source in sorted({s for sources, _same in origins.values() for s, _name in sources}):
            if source in self.due:
                await self.settle(source)
        record = await self._since(table_id, origins)
        waiting = await self._waiting(table_id)
        declined = self.off.get(table_id, {})
        for name in self._in_order(table_id, origins):
            if name in waiting and name not in record:
                continue
            found = await self._offers(table_id, name, origins[name], record)
            for copied in found:
                if self._had(table_id, copied):
                    continue
                assignment = TagAssignment(
                    tag_id=copied.tag_id,
                    object_type="column",
                    table_id=table_id,
                    column_name=name,
                    reason=REASON,
                )
                if base_tag_id(copied.tag_id) in declined.get(name, ()):
                    await self._take_off_guessed(assignment)
                    continue
                await tag_repo.assign_unless_held(self.conn, assignment)
                carried = self.tags.setdefault((table_id, name), [])
                if copied.tag_id not in carried:
                    carried.append(copied.tag_id)
            before = record.get(name, _NOTHING)
            gained = await self._gained(table_id, name, origins[name][0], before)
            record[name] = {
                "sources": sorted([*before["sources"], *map(self._address, gained)]),
                "tags": before["tags"] | {c.tag_id: c.sources for c in found},
            }
        # A configuration's say of a tag its store took off stands where this one offers none.
        for name, tags in declined.items():
            if name in record:
                given_it = record[name]["tags"]
                has = {base_tag_id(t) for t in given_it}
                more = {t: [] for t in sorted(tags - has)}
                record[name] = {**record[name], "tags": given_it | more}
        if record != self.copier.rows[table_id]["copied_tags"]:
            await table_repo.update_values(self.conn, table_id, {"copied_tags": record})

    async def offers(self, table_id: int) -> list[Copied]:
        """What the columns of ``table_id`` are given, none of it put on."""
        origins = await self._origins(table_id)
        record = await self._since(table_id, origins)
        out: list[Copied] = []
        for name in self._in_order(table_id, origins):
            found = [
                c
                for c in await self._offers(table_id, name, origins[name], record)
                if not self._had(table_id, c)
            ]
            self.tags.setdefault((table_id, name), []).extend(c.tag_id for c in found)
            out += found
        return out

    def _had(self, table_id: int, copied: Copied) -> bool:
        """Whether the column had the tag before this save: what it has is left as it is."""
        was = self.before.get(table_id)
        base = base_tag_id(copied.tag_id)
        return (
            was is not None
            and copied.column in was.columns
            and self._tag((table_id, copied.column), base) is not None
        )

    async def _waiting(self, table_id: int) -> set[str]:
        """The columns of ``table_id`` that read what is not registered, or a value of an entity
        that is not in service."""
        if not _is_view(self.copier.rows[table_id]):
            return set()
        if await self.copier._entity_out(table_id):
            return set(self.copier.columns[table_id])
        if await self.copier._golden_origins(table_id) is not None:
            return set()
        return self.copier._not_registered(table_id)

    async def _take_off_guessed(self, assignment: TagAssignment) -> None:
        """Take off a tag declined that the first registration put on the column by its name."""
        from provisa.core.registration_tags import MODEL
        from provisa.core.repositories import tag as tag_repo

        held = await self.conn.execute_core(
            select(tag_assignments.c.id).where(
                tag_assignments.c.object_key == assignment.object_key(),
                tag_assignments.c.base_tag_id == assignment.base_tag_id(),
                tag_assignments.c.tag_origin == MODEL,
            )
        )
        if held.first() is not None:
            await tag_repo.unassign(self.conn, assignment.tag_id, assignment.object_key(), "column")

    async def _since(
        self, table_id: int, origins: Mapping[str, _Origin]
    ) -> dict[str, dict[str, Any]]:
        """What each column that was there is recorded to have been given, those gone left out.
        Those of a table with no record are taken to have been given what they came from before
        this save; one missing from its table's record waited."""
        was = self.before.get(table_id)
        if was is None:
            return {}
        if was.record is not None:
            return {name: was.record[name] for name in was.record.keys() & origins.keys()}
        earlier = await self._origins(table_id, was)
        return {
            name: {"sources": sorted(map(self._address, earlier[name][0])), "tags": {}}
            for name in was.columns & origins.keys() & earlier.keys()
        }

    def _address(self, column: _Column) -> list[str]:
        return self.copier._address(column)

    async def _gained(
        self, table_id: int, name: str, sources: frozenset[_Column], record: Mapping[str, Any]
    ) -> list[_Column]:
        """Those of ``sources``, what column ``name`` comes from now, that it was never given the
        tags of (``record``)."""
        gained = frozenset(s for s in sources if self._address(s) not in record["sources"])
        was = self.before.get(table_id)
        defines = name in self.copier.columns[table_id]  # no calculated column, which reads its own
        if was is not None and was.defined is not None and defines:
            gained = await self.copier._gained_of_entity(table_id, name, gained, was.defined)
        return sorted(gained)

    async def _offers(
        self,
        table_id: int,
        name: str,
        origin: _Origin,
        record: Mapping[str, Mapping[str, Any]],
    ) -> list[Copied]:
        """The tags column ``name`` is given of ``origin``, by what it was given (``record``)."""
        sources, same = origin
        entitys = await self._identifiers(table_id)
        new = await self._gained(table_id, name, sources, record.get(name, _NOTHING))
        out: list[Copied] = []
        for base, how in sorted(self.rules.items()):
            if base == IDENTIFIER_TAG and entitys is not None:
                if name in entitys and name not in record:
                    out.append(Copied(name, base, []))
                continue
            having = {s: t for s in sorted(sources) if (t := self._tag(s, base)) is not None}
            given_by = [s for s in new if s in having]
            if not given_by or (
                how == "same_values" and not (same and len(having) == len(sources))
            ):
                continue
            told = having if how == "same_values" else given_by
            # Of two that name another parameter of one tag, the first by address.
            first = min(given_by, key=self._address)
            out.append(Copied(name, having[first], sorted(self._address(s) for s in told)))
        return out

    def _tag(self, column: _Column, base: str) -> str | None:
        """The tag of ``base`` that ``column`` carries."""
        return next((t for t in self.tags.get(column, ()) if base_tag_id(t) == base), None)

    async def _identifiers(self, table_id: int) -> set[str] | None:
        """The columns an adopted golden record has for its entity's identifiers and authoritative
        key; None for any other table."""
        from provisa.entities.golden import record_columns
        from provisa.entities.groundings import entity_sources
        from provisa.entities.model import KEY_ROLE

        adopted = self.copier.rows[table_id]["golden_record"]
        if adopted is None:
            return None
        entity = adopted["entity"]
        fed = await entity_sources(self.conn, entity)
        return {c.name for c in record_columns(entity, fed) if c.role in ("identifier", KEY_ROLE)}

    def _in_order(self, table_id: int, origins: Mapping[str, _Origin]) -> list[str]:
        """The columns of ``table_id``, each after those of the same table it is calculated from."""
        from provisa.compiler.computed_expand import made_from

        row = self.copier.rows[table_id]
        depth = made_from(row["table_name"], row["computed_columns"])
        return sorted(origins, key=lambda name: (len(depth.get(name, ())), name in depth))

    async def _origins(self, table_id: int, was: Was | None = None) -> dict[str, _Origin]:
        """Each derived column of ``table_id`` with what it comes from: as it is, or as it
        ``was``."""
        from provisa.core.computed_columns import parsed

        row = self.copier.rows[table_id]
        out: dict[str, _Origin] = {}
        if was is None and _is_view(row):
            out = dict(await self.copier._origins(table_id))
        elif was is not None and was.defined is not None and _is_view(row):
            # What feeds a golden record is its entity's to say, which keeps no earlier one.
            told = await self.copier._golden_origins(table_id)
            out = dict(told or await self.copier._traced(table_id, was.defined.sql))
        for computed in row["computed_columns"] if was is None else was.computed:
            tree = parsed(row["table_name"], computed["name"], computed["expression"])
            read = frozenset((table_id, c.name) for c in tree.find_all(exp.Column))
            out[computed["name"]] = (read, isinstance(tree.unnest(), exp.Column))
        return {name: (sources - {(table_id, name)}, same) for name, (sources, same) in out.items()}


_NOTHING: Mapping[str, Any] = {"sources": [], "tags": {}}
