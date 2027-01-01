# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 4ef97b20-7bc8-4058-8aa0-2af98e8712d4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281, REQ-203: what a person is shown of the entity values Provisa keeps in tables it
serves to nobody -- vetoed pairs, oversized blocks, names' weights, column aliases -- and of the
names an alias review reads for them. They are copies of registered tables' values, read from the
store as the system, so no statement of the reader's is governed on the way.

They are shown as a read of the reader's own would show them, or not at all:

* a value is shown only where the reader's role reads the columns it was copied from whole
  (``entities.governance.shown``, the one decision, which the rules of the hub and values tables
  are read from too): no row of the table withheld, each column served and unmasked (``entities.governance.reads_whole``),
  and, of a table that is a view, nothing of any table behind it narrowed. A number counted over
  an entity's values (a block's size, a name's weight, a node it would have joined by) asks this
  of every column counted, in every domain feeding it. What is not shown is counted by the caller;
* the approval hook is asked for those tables as the person (:meth:`KeptReads.approved`), and its
  denial, or a filter, refuses the read.
"""

# Requirements: REQ-203, REQ-2281

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext
    from provisa.core.database import Connection
    from provisa.entities.model import Entity, EntityRefused

#: The grounding roles each kind of kept row holds values of.
VETOED = frozenset({"name", "identifier"})
ALIASED = frozenset({"name", "alias"})
BLOCKED = frozenset({"name", "alias", "identifier"})
#: A name's weights: its frequencies count names and aliases, and its m and m_pairs the pairs of
#: rows that share an identifier (``entities.build``).
WEIGHED = BLOCKED
NAMED = frozenset({"name"})

#: The hub columns an alias review names a row by.
_HUB_NAMES = ("display_name", "norm_name")


class KeptReads:
    """One read of kept entity values as ``role_id``: what it may show, and the tables those were
    copied from, which the approval hook is asked for before any is shown."""

    def __init__(
        self,
        state: Any,
        role_id: str,
        gov: "GovernanceContext | None",
        sources: list[dict],
        alias_lists: dict[str, list[dict]],
        recorded: dict[str, list[dict]],
    ) -> None:
        """``sources``: the ``groundings.entity_sources`` rows; ``alias_lists`` and ``recorded``:
        each entity's, by its name, the latter the columns its builds read (``value_sources``);
        ``gov``: the role's governance, None for a role served no data."""
        self._state = state
        self._role_id = role_id
        self._gov = gov
        self._sources = sources
        self._alias_lists = alias_lists
        self._recorded = recorded
        self._served = {t["id"]: t for t in state.tables}
        self._asked: dict[int, set[str]] = {}

    def _columns(
        self, entity: str, domain_id: str | None, roles: Collection[str]
    ) -> dict[int, set[str]]:
        """The columns of ``domain_id`` (None: of every domain) feeding ``entity`` in ``roles``, by
        table: its groundings, and its alias lists for the alias role."""
        out: dict[int, set[str]] = {}
        for s in self._sources:
            if s["entity"] == entity and domain_id in (None, s["domain_id"]) and s["role"] in roles:
                out.setdefault(s["table_id"], set()).add(s["column_name"])
        for a in self._alias_lists[entity] if "alias" in roles else ():
            table = self._served.get(a["table_id"])
            # A list whose table is out of service has no domain here: it is asked of each.
            if table is None or domain_id in (None, table["domain_id"]):
                out.setdefault(a["table_id"], set()).update(
                    (a["canonical_column"], a["alias_column"])
                )
        return out

    def _whole(self, columns: dict[int, set[str]], held: Collection[int] = ()) -> bool:
        """``held``: tables of ``columns`` whose row rule is a hub or values table's held rule of
        a role reading every source of its rows whole (``governance.held_whole``)."""
        from provisa.entities.governance import reads_whole, shown

        gov = self._gov
        if gov is None or not shown(
            [(t, c) for t, named in columns.items() for c in named],
            lambda t, named: reads_whole(t, named, gov, held=t in held) and self._whole_behind(t),
        ):
            return False
        for table_id, named in columns.items():
            self._asked.setdefault(table_id, set()).update(named)
        return True

    def _whole_behind(self, table_id: int) -> bool:
        """Whether, if ``table_id`` is a view, the role reads every table behind it whole: which of
        their columns a value of the view came from is not known here, so a rule on any of them
        narrows it (``mv.view_read.views_behind``)."""
        from provisa.mv.view_read import narrowed, views_behind

        assert self._gov is not None  # judged only for a role served data
        behind = views_behind({table_id}, self._state.view_sql_map, self._state, self._gov)
        behind.discard(table_id)
        return all(t in self._gov.all_columns and not narrowed(t, self._gov) for t in behind)

    def entity(self, entity: str, roles: Collection[str]) -> bool:
        """Whether a number counted over every value of ``entity`` in ``roles``, whichever domain
        holds it, may be shown."""
        return self._whole(self._columns(entity, None, roles))

    def domain(self, entity: str, domain_id: str, roles: Collection[str]) -> bool:
        """Whether a value drawn from every column of ``domain_id`` feeding ``entity`` in
        ``roles`` may be shown."""
        return self._whole(self._columns(entity, domain_id, roles))

    def table(self, entity: str, domain_id: str, table_name: str, roles: Collection[str]) -> bool:
        """Whether a value drawn from ``table_name``'s columns feeding ``entity`` in ``roles`` may
        be shown: of each table of that name in ``domain_id``, as a kept row names no schema. A
        table out of service that is not known to have another name may be the one it came from."""
        names = {table_id: t["table_name"] for table_id, t in self._served.items()}
        names.update(
            {
                s["table_id"]: s["table_name"]
                for s in self._sources
                if s["table_id"] not in self._served
            }
        )
        return self._whole(
            {
                table_id: named
                for table_id, named in self._columns(entity, domain_id, roles).items()
                if table_id not in names or names[table_id] == table_name
            }
        )

    def columns(self, table_id: int, named: Collection[str]) -> bool:
        """Whether a value copied from ``named`` columns of table ``table_id`` may be shown: a
        row of an MDM crosswalk table that is not applied (REQ-2281 amended 2026-12-24) is the
        values of its table's columns."""
        return table_id in self._served and self._whole({table_id: set(named)})

    def unmasked(self, table_id: int, column: str) -> bool:
        """REQ-2375: whether the values the reader is served of ``column`` of table ``table_id``
        are its real ones, so two of them that read alike are equal. Rows withheld by the table's
        own row rule say nothing of those served."""
        from provisa.entities.governance import reads_whole

        return (
            self._gov is not None
            and reads_whole(table_id, {column}, self._gov, held=True)
            and self._whole_behind(table_id)
        )

    def named(self, domain_id: str, table_name: str, named: Collection[str]) -> bool:
        """Whether a value copied from ``named`` columns of ``table_name`` may be shown: of each
        served table of that name in ``domain_id``, as a kept row names no schema; whether that
        table feeds an entity still or not (an excluded link's raw value, REQ-2281 amended
        2026-12-14)."""
        ids = [
            table_id
            for table_id, t in self._served.items()
            if (t["domain_id"], t["table_name"]) == (domain_id, table_name)
        ]
        return bool(ids) and self._whole({table_id: set(named) for table_id in ids})

    def texts(self, scanned: Collection[tuple[int, str]]) -> bool:
        """Whether names and examples found in text may be shown (REQ-2281, amended 2026-12-14):
        a found name records no text it was found in, so the reader reads every text column
        (table id, column) one may have come from (``found.found_texts``: scanned now or
        recorded by a scan or a build) whole; with none, no source can be told and nothing is shown."""
        by_table: dict[int, set[str]] = {}
        for table_id, column in scanned:
            by_table.setdefault(table_id, set()).add(column)
        return all(t in self._served for t in by_table) and self._whole(by_table)

    def found_name(self, name: Mapping[str, Any], texts: Collection[tuple[int, str]]) -> bool:
        """Whether ``name`` (a ``found.found_values`` row), its count and its examples may be shown:
        the texts found names come from are read whole (:meth:`texts`), and its own is among them
        (``text_recorded``): the text of one found before texts were recorded is not known."""
        return bool(name["text_recorded"]) and self.texts(texts)

    def aliases(self, entity: str) -> bool:
        """Whether the aliases of ``entity`` may be shown. An alias is written from a value (a link
        excluded for good, a suggestion accepted) with no record of the column it was a value of, so
        it may be of any column feeding the entity or that one of its builds read. An entity no
        column ever fed has no value one could be."""
        if entity not in self._recorded:  # out of service: nothing here says what fed it
            return False
        columns = self._columns(entity, None, BLOCKED)
        for r in self._recorded[entity]:
            if r["table_id"] is None:  # a source its rows name that no column is known for
                return False
            columns.setdefault(int(r["table_id"]), set()).add(r["column_name"])
        return not columns or self._whole(columns)

    def hub_names(self, entity: str) -> bool:
        """Whether the names of ``entity``'s hub may be shown, as a read of it shows them: never
        while its view is not registered (REQ-2281, amended 2026-12-01)."""
        from provisa.entities.governance import names_shown
        from provisa.entities.served import HUB, served_ids

        hub_id = served_ids(self._served.values()).get((HUB, entity))
        if hub_id is None:
            return False
        return names_shown(
            self._state, self._role_id, self._gov, hub_id, _HUB_NAMES
        ) and self._whole({hub_id: set(_HUB_NAMES)}, held={hub_id})

    async def approved(self, what: str) -> None:
        """Ask the approval hook for every table a value admitted here was copied from; none
        admitted asks nothing. ``what``: the read as it is recorded if it is denied."""
        from provisa.pgwire._pipeline import approved_kept_read

        if self._asked:
            assert self._gov is not None  # nothing is admitted for a role served no data
            await approved_kept_read(what, self._role_id, self._state, self._gov, self._asked)


async def kept_reads(conn: "Connection", role_id: str) -> KeptReads:
    """A read of kept entity values as ``role_id``, over the bound org environment's model."""
    from provisa.api.app import state
    from provisa.api.role_surface import role_surface
    from provisa.entities import groundings, store
    from provisa.pgwire.governed_plan import role_governance

    surface = role_surface(state, role_id)
    listed = await store.list_entities(conn)
    return KeptReads(
        state,
        role_id,
        None if surface is None else role_governance(state, surface, role_id),
        await groundings.entity_sources(conn),
        {e["name"]: e["alias_lists"] for e in listed},
        {e["name"]: e["value_sources"] for e in listed},
    )


async def refusal_told(
    conn: "Connection", role_id: str, refusal: "EntityRefused"
) -> "EntityRefused":
    """``refusal`` as ``role_id`` is told it: one that is for an entity's aliases names them only
    to a role shown them (:meth:`KeptReads.aliases`)."""
    from provisa.entities.model import AliasesRefused

    if not isinstance(refusal, AliasesRefused):
        return refusal
    entity = str(refusal.params["entity"])
    reads = await kept_reads(conn, role_id)
    if not reads.aliases(entity):
        return refusal
    await reads.approved("ENTITY ALIASES")
    return refusal.told


async def built_as_told(conn: "Connection", role_id: str, name: str) -> "Entity":
    """Entity ``name`` as a build reads it, as ``role_id`` is told of it (:func:`as_told`); one
    the store refuses is refused as the role is told that (:func:`refusal_told`)."""
    from provisa.entities import store
    from provisa.entities.model import EntityRefused

    try:
        built = await store.entity_for_build(conn, name)
    except EntityRefused as exc:
        raise await refusal_told(conn, role_id, exc) from exc
    return await as_told(conn, role_id, built)


async def as_told(conn: "Connection", role_id: str, entity: "Entity") -> "Entity":
    """``entity`` as ``role_id`` is told of it (REQ-2281, amended 2026-12-14): with no alias, a
    steward's or a negative one, where its aliases may not be shown (:meth:`KeptReads.aliases`).
    What a value finds, matches or scores by an alias tells the alias, so each answer to a value
    asked about folds it by the entity read through here."""
    if not entity.aliases and not entity.negative_aliases:
        return entity
    reads = await kept_reads(conn, role_id)
    if not reads.aliases(entity.name):
        return replace(entity, aliases={}, negative_aliases=frozenset())
    await reads.approved("ENTITY ALIASES")
    return entity
