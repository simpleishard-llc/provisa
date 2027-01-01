# Copyright (c) 2026 Kenneth Stott
# Canary: ca81c90a-0168-4fe2-81fe-104cd48307ee
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-26): what a steward makes of a name found in text.

:data:`KEEP` makes it a row of the entity its type's names are rows of
(:mod:`.type_entities`), made if there is none yet, and :data:`REJECT` none. :data:`ADD`
makes it a row of one or more of the open entities its type resolves against, as one person may be
a vet and a customer. :data:`ALIAS` makes it another name of a row: a steward's alias of an entity
its type resolves against, open or closed, or an alias of another name of its own type.

A name given to an entity is a name or an alias of it from then on, so every later scan links it
there. A decision on an entity leaves what was decided of the name on another; keeping or rejecting
it, or making it an alias in its own type, withdraws them all. The texts the name came from are
recorded as sources of each entity it is given to, so its row and alias are judged by them (REQ-2281,
WHO SEES AN ENTITY'S VALUES).

Where an ``add`` type resolves against one entity and it is open there is nothing to choose, so a
name is given to it with no steward (``ner.TextScanSettings.given_to``). A name the scan added by
itself follows its type's setting as that changes (:func:`follow`); a steward's decision stays."""

# Requirements: REQ-2282, REQ-2281

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy import select, update

from provisa.core.schema_org import text_entity_names
from provisa.entities import store
from provisa.entities.build import FOUND_SOURCE
from provisa.entities.model import EntityRefused
from provisa.entities.text import found, type_entities
from provisa.entities.text.builtin import BY_ENTITY, TYPES, BuiltinType
from provisa.entities.text.ner import ADD as ADD_TYPE, IGNORE, TextScanSettings

if TYPE_CHECKING:
    from provisa.core.database import Connection

KEEP = "keep"
REJECT = "reject"
ADD = "add"
ALIAS = "alias"
DECISIONS = (KEEP, REJECT, ADD, ALIAS)

#: A found name: its type's entity key (``text_person``) and its normalized name.
Name = tuple[str, str]


class NameNotFound(LookupError):
    def __init__(self, entity: str, norm_value: str) -> None:
        super().__init__(f"No found value {norm_value!r} of {entity!r}")


def _at(name: Name) -> Any:
    return (text_entity_names.c.entity == name[0]) & (text_entity_names.c.norm_value == name[1])


async def _held(conn: "Connection", name: Name, *, told: bool) -> Any:
    """The name's row; with ``told``, one whose text is not known is none: no steward is shown it,
    and nothing says which texts would judge it."""
    row = (await conn.execute_core(select(text_entity_names).where(_at(name)))).fetchone()
    if row is None or (told and not row.text_recorded):
        raise NameNotFound(*name)
    return row


async def _withdraw(conn: "Connection", targets: Iterable[dict]) -> None:
    """Remove the steward's aliases among ``targets``; a row goes with the entity's next build."""
    for t in targets:
        if "canonical" in t:
            await store.remove_alias(conn, t["entity"], t["alias"])


async def _give(
    conn: "Connection", name: Name, row: Any, target: dict[str, str], by: str | None
) -> None:
    """Record ``target`` as what the name is in that entity, in place of what it was there."""
    entity = target["entity"]
    await _feed(conn, name[0], entity)
    await conn.execute_core(
        update(text_entity_names)
        .where(_at(name))
        .values(
            approved=False,
            rejected=False,
            alias_of=None,
            resolved_to=[*(t for t in row.resolved_to if t["entity"] != entity), target],
            decided_by=by,
            decided_at=found._now(),
        )
    )


def _offered(settings: TextScanSettings, name: Name, entity: str, *, row: bool) -> None:
    """Refuse an entity the name's type does not resolve against, and, for a ``row`` of its own, one
    that is closed."""
    if entity not in settings.types[BY_ENTITY[name[0]].key].resolve_against:
        raise EntityRefused(
            f"{name[0]!r} does not resolve against entity {entity!r}",
            "entity_text.entity_not_listed",
            type=name[0],
            entity=entity,
        )
    if row and entity not in settings.open:
        raise EntityRefused(
            f"Entity {entity!r} is closed: only its authoritative sources add rows to it",
            "entity_text.entity_closed",
            entity=entity,
        )


async def settle_as_type(
    conn: "Connection", names: Sequence[Name], *, keep: bool, by: str | None
) -> set[str]:
    """Keep each name as its type, a row of the type's own entity, or reject it; the entities that
    change. A name whose text is not known is no row until a scan finds it again."""
    changed: set[str] = set()
    for name in names:
        row = await _held(conn, name, told=False)
        if keep and row.text_recorded:
            t = BY_ENTITY[name[0]]
            own = await type_entities.ensure_for_decision(conn, t, by=by)
            await _refuse_unheld(conn, own, row.display_value)
            await _feed(conn, name[0], own)
        await _withdraw(conn, row.resolved_to)
        await found.decide_value(conn, *name, approve=keep, by=by)
        changed |= {t["entity"] for t in row.resolved_to}
    return changed | await _own(conn, names)


async def _own(conn: "Connection", names: Iterable[Name]) -> set[str]:
    """The entities in service whose rows the names of the types of ``names`` are."""
    held = await type_entities.in_service(conn)
    keys = {BY_ENTITY[name[0]].key for name in names}
    return {entity for key, entity in held.items() if key in keys}


async def _feed(conn: "Connection", entity: str, target: str) -> None:
    """Record the texts of type key ``entity``'s names as sources of the entity ``target``."""
    columns = (await found.found_sources(conn))[entity]
    await store.add_value_sources(conn, target, FOUND_SOURCE, columns)


async def _refuse_unheld(conn: "Connection", entity: str, display: str) -> None:
    if await store.row_name(conn, entity, display) is None:
        raise EntityRefused(
            f"{display!r} never matches entity {entity!r}, by its name rules or its excluded names",
            "entity_text.name_never_matches",
            name=display,
            entity=entity,
        )


async def follow(conn: "Connection", settings: TextScanSettings) -> set[str]:
    """Each name no steward decided that is still its type's own, waiting or added by the scan, as
    the type's setting now has it; the entities that change. An ``add`` type's name goes where a new
    one would, with no review, unless it is ambiguous. A ``review`` type's stays as it is, but one
    the scan added to the type's own entity waits where another entity is expected. Without this a
    name found before the type resolved against an entity would match its own row for good.

    A name approved before its type had an entity makes it now, whoever approved it (amended
    2026-12-27, A TEXT ENTITY IS A TERM); where that takes a steward's decision, one the scan added
    waits and a steward's own approval stands until the choice is made."""
    changed: set[str] = set()
    for t in TYPES:
        setting = settings.types[t.key]
        if setting.handling == IGNORE:
            continue
        changed |= await _entity_of_approved(conn, settings, t)
        given = settings.given_to(setting)
        elsewhere = settings.ambiguous(setting) or settings.expected(setting) is not None
        rows = (
            await conn.execute_core(
                select(text_entity_names).where(
                    (text_entity_names.c.entity == t.entity)
                    & text_entity_names.c.rejected.is_(False)
                    & text_entity_names.c.text_recorded.is_(True)
                    & (
                        text_entity_names.c.decided_by.is_(None)
                        | (text_entity_names.c.decided_by == found.MODEL_FINDER)
                    )
                )
            )
        ).fetchall()
        for row in rows:
            if row.resolved_to or (row.approved and row.decided_by is None):
                continue  # given already, or decided by a steward no identity names
            name = (t.entity, row.norm_value)
            if given is not None and await store.row_name(conn, given, row.display_value):
                await _give(conn, name, row, {"entity": given}, found.MODEL_FINDER)
                changed |= {given, *await _own(conn, [name])}
            elif elsewhere and row.approved:
                await _wait(conn, _at(name))
                changed |= await _own(conn, [name])
            elif not elsewhere and setting.handling == ADD_TYPE and not row.approved:
                own = await type_entities.ensure(conn, t)
                if own is None or await store.row_name(conn, own, row.display_value) is None:
                    continue
                await _feed(conn, t.entity, own)
                await found.decide_value(conn, *name, approve=True, by=found.MODEL_FINDER)
                changed.add(own)
    return changed


async def _wait(conn: "Connection", names: Any) -> None:
    """The names the condition ``names`` holds wait for a decision again."""
    await conn.execute_core(
        update(text_entity_names).where(names).values(approved=False, decided_by=None)
    )


async def _entity_of_approved(
    conn: "Connection", settings: TextScanSettings, t: BuiltinType
) -> set[str]:
    """The entity of type ``t`` where names of it are approved and it never had one: made and
    returned, or the names a scan approved wait where a term of its name exists. A retired one is
    left as it is: only the next name added restores it."""
    approved = (
        (text_entity_names.c.entity == t.entity)
        & text_entity_names.c.approved.is_(True)
        & text_entity_names.c.text_recorded.is_(True)
    )
    by_model = approved & (text_entity_names.c.decided_by == found.MODEL_FINDER)
    if settings.ambiguous(settings.types[t.key]) or settings.expected(settings.types[t.key]):
        approved = approved & text_entity_names.c.decided_by.is_distinct_from(found.MODEL_FINDER)
    if (
        await conn.execute_core(select(text_entity_names).where(approved).limit(1))
    ).first() is None:
        return set()
    if await type_entities.known(conn, t):
        return set()
    own = await type_entities.ensure(conn, t)
    if own is None:
        await _wait(conn, by_model)
        return set()
    await _feed(conn, t.entity, own)
    return {own}


async def add_to(
    conn: "Connection",
    settings: TextScanSettings,
    names: Sequence[Name],
    entities: Sequence[str],
    *,
    by: str | None,
) -> set[str]:
    """Make each name a row of each of ``entities``; the entities that change."""
    for entity in entities:
        for name in names:
            _offered(settings, name, entity, row=True)
            row = await _held(conn, name, told=True)
            await _withdraw(conn, [t for t in row.resolved_to if t["entity"] == entity])
            await _refuse_unheld(conn, entity, row.display_value)
            await _give(conn, name, row, {"entity": entity}, by)
    return {*entities, *await _own(conn, names)}


async def alias_of(
    conn: "Connection",
    settings: TextScanSettings,
    names: Sequence[Name],
    entity: str,
    canonical: str,
    *,
    by: str | None,
) -> set[str]:
    """Make each name an alias of ``canonical``: a name of ``entity``, or, where that is the names'
    own text entity, the normalized name of another found name kept as a row; the entities that
    change."""
    if entity in BY_ENTITY:
        return await _alias_in_type(conn, names, entity, canonical, by=by)
    items: list[dict[str, str]] = []
    for name in names:
        _offered(settings, name, entity, row=False)
        row = await _held(conn, name, told=True)
        await _withdraw(conn, [t for t in row.resolved_to if t["entity"] == entity])
        target = {"entity": entity, "alias": row.display_value, "canonical": canonical}
        await store.add_alias(conn, entity, row.display_value, canonical=canonical, by=by)
        await _give(conn, name, row, target, by)
        items.append(target)
    await store.refuse_chained(conn, items)
    return {entity, *await _own(conn, names)}


async def _alias_in_type(
    conn: "Connection", names: Sequence[Name], entity: str, canonical: str, *, by: str | None
) -> set[str]:
    stands = await _held(conn, (entity, canonical), told=False)
    if not stands.approved or stands.alias_of is not None or (entity, canonical) in names:
        raise EntityRefused(
            f"{stands.display_value!r} is no row of {entity!r} of its own, so no name can be an "
            "alias of it",
            "entity_text.alias_of_no_row",
            name=stands.display_value,
            entity=entity,
        )
    if any(name[0] != entity for name in names):
        raise EntityRefused(
            f"Only a name of {entity!r} can be an alias of one of its rows",
            "entity_text.alias_of_other_type",
            entity=entity,
        )
    changed = await settle_as_type(conn, names, keep=True, by=by)
    for name in names:
        # A name that stood for others hands them to the one it now stands for.
        moved = (text_entity_names.c.entity == entity) & (text_entity_names.c.alias_of == name[1])
        await conn.execute_core(
            update(text_entity_names).where(_at(name) | moved).values(alias_of=canonical)
        )
    return changed
