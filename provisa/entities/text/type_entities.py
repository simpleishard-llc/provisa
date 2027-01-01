# Copyright (c) 2026 Kenneth Stott
# Canary: ed82a104-0689-43bb-bc41-ed17a9da1aa9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-27) A TEXT ENTITY IS A TERM.

The names found in text of one type are the rows of one entity, a glossary term's like any other
(``entities.text_type``). It is made when the first name is added to the type, by a scan or by a
steward (:func:`ensure`): a Concept of the type's plain name, in the whole organization, with the
type's standard definition, whose name is not searched for in prose (``entities.text_term``).

Where a term or an entity of that name exists already nothing is made: the type's names wait, and a
steward chooses once (:func:`choose`) between that term and one of its own, named for its origin.

Retiring the term retires the entity and sets the type to Ignore
(``store.ignore_text_type``); the next name added once the type is set back restores both. The entity
keeps its type while it is retired, so its names are its rows again."""

# Requirements: REQ-2282, REQ-2281

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.core.glossary import ENTERPRISE_DOMAIN
from provisa.core.schema_org import entities, glossary_terms, text_entity_names
from provisa.entities import store
from provisa.entities.model import EntityRefused
from provisa.entities.text.builtin import BY_ENTITY, BuiltinType

if TYPE_CHECKING:
    from provisa.core.database import Connection


@dataclass(frozen=True)
class Candidate:
    """A term in service holding a type's plain name: its domains, whether it is an entity, and
    whether that one takes rows found in text (neither closed nor keyed)."""

    term_id: int
    name: str
    domains: frozenset[str]
    is_entity: bool
    open: bool


async def _of_type(conn: "Connection", key: str) -> Any:
    """The entity the names of type ``key`` are rows of, in service or retired; None before one."""
    return (
        await conn.execute_core(
            select(entities.c.name, entities.c.term_id, entities.c.retired).where(
                entities.c.text_type == key
            )
        )
    ).fetchone()


async def known(conn: "Connection", t: BuiltinType) -> bool:
    """Whether type ``t`` was ever given an entity, in service or retired."""
    return await _of_type(conn, t.key) is not None


async def in_service(conn: "Connection") -> dict[str, str]:
    """The entity in service each type's names are rows of, by the type's key."""
    rows = (
        await conn.execute_core(
            select(entities.c.text_type, entities.c.name).where(
                entities.c.text_type.is_not(None) & entities.c.retired.is_(False)
            )
        )
    ).fetchall()
    return {r.text_type: r.name for r in rows}


async def _taken(conn: "Connection", name: str) -> bool:
    """Whether a term, of any domain, or an entity is named ``name``, a retired one included."""
    term = select(glossary_terms.c.id).where(glossary_terms.c.name == name).limit(1)
    entity = select(entities.c.name).where(entities.c.name == name).limit(1)
    return any([(await conn.execute_core(stmt)).first() is not None for stmt in (term, entity)])


async def _create(conn: "Connection", t: BuiltinType, name: str, *, by: str | None) -> str:
    from provisa.core.repositories.glossary import create_abstract_term

    term_id = await create_abstract_term(
        conn, name, definition=t.definition, domains={ENTERPRISE_DOMAIN}
    )
    return await store.create_entity(
        conn,
        term_id,
        normalization={"name": list(t.name_rules)},
        text_type=t.key,
        text_term=True,
        by=by,
    )


async def _restore(conn: "Connection", term_id: int, name: str, *, by: str | None) -> None:
    from provisa.core.repositories.glossary import restore_term

    retired = (
        await conn.execute_core(
            select(glossary_terms.c.retired).where(glossary_terms.c.id == term_id)
        )
    ).scalar()
    if retired:
        await restore_term(conn, term_id, by=by)
    await store.restore_entity(conn, name, by=by)


async def ensure(conn: "Connection", t: BuiltinType, *, by: str | None = None) -> str | None:
    """The entity a name added to type ``t`` is a row of, made or restored where there is none in
    service. None where a name can not be added until a steward decides: the type's plain name is
    another term's or entity's, or its entity takes no row found in text any more (it was closed)."""
    held = await _of_type(conn, t.key)
    async with conn.transaction():
        if held is None:
            if await _taken(conn, t.term_name):
                return None
            return await _create(conn, t, t.term_name, by=by)
        if held.retired:
            await _restore(conn, held.term_id, held.name, by=by)
    entity = await store.entity_for_build(conn, held.name)
    return None if entity.mints_from_canonical else held.name


async def ensure_for_decision(conn: "Connection", t: BuiltinType, *, by: str | None) -> str:
    """:func:`ensure` for a name a steward adds, refused by name where there is no entity to add it
    to. An ignored type whose entity is not in service makes and restores none."""
    held = await _of_type(conn, t.key)
    if (held is None or held.retired) and await store.text_type_ignored(conn, t.key):
        raise EntityRefused(
            f"The type {t.key!r} is ignored and has no entity in service: set it to add or review "
            "first",
            "entity_text.type_ignored",
            type=t.term_name,
        )
    entity = await ensure(conn, t, by=by)
    if entity is not None:
        return entity
    if held is None:
        raise EntityRefused(
            f"A term named {t.term_name!r} exists already: choose whether the names found in text "
            "are rows of it or of a term of their own",
            "entity_text.type_undecided",
            type=t.term_name,
        )
    raise EntityRefused(
        f"Entity {held.name!r} is closed: only its authoritative sources add rows to it",
        "entity_text.entity_closed",
        entity=held.name,
    )


async def candidates(conn: "Connection", t: BuiltinType) -> list[Candidate]:
    """The terms in service a steward may use for type ``t``: those holding its plain name."""
    from provisa.core.repositories.glossary import terms_named

    named = await terms_named(conn, t.term_name)
    out: list[Candidate] = []
    for term_id, domains in sorted(named.items()):
        row = (
            await conn.execute_core(
                select(
                    glossary_terms.c.retired, entities.c.name, entities.c.closed, entities.c.kind
                )
                .select_from(
                    glossary_terms.outerjoin(entities, entities.c.term_id == glossary_terms.c.id)
                )
                .where(glossary_terms.c.id == term_id)
            )
        ).fetchone()
        if row is None or row.retired:
            continue
        out.append(
            Candidate(
                term_id,
                t.term_name,
                frozenset(domains),
                row.name is not None,
                row.name is None or not (row.closed or row.kind == "keyed"),
            )
        )
    return out


async def undecided(conn: "Connection") -> list[BuiltinType]:
    """The types with a name to add whose plain name another term or entity holds: a steward has
    still to choose for them."""
    rows = (
        await conn.execute_core(
            select(text_entity_names.c.entity, text_entity_names.c.resolved_to).where(
                text_entity_names.c.rejected.is_(False)
            )
        )
    ).fetchall()
    waiting = {r.entity for r in rows if not r.resolved_to}
    return [
        t
        for key, t in BY_ENTITY.items()
        if key in waiting
        and await _of_type(conn, t.key) is None
        and await _taken(conn, t.term_name)
        and not await store.text_type_ignored(conn, t.key)
    ]


def not_offered(t: BuiltinType, term_id: int) -> EntityRefused:
    return EntityRefused(
        f"No glossary term {term_id} in service is named {t.term_name!r}",
        "entity_text.term_not_offered",
        type=t.term_name,
    )


async def choose(conn: "Connection", t: BuiltinType, term_id: int | None, *, by: str | None) -> str:
    """A steward's one choice for type ``t``, whose plain name is held: its names are rows of the
    entity of the existing term ``term_id``, made an entity if it is none, or (None) of a term of
    their own named for its origin. The entity's name."""
    held = await _of_type(conn, t.key)
    if held is not None:
        raise EntityRefused(
            f"The names found in text of type {t.key!r} are rows of entity {held.name!r}",
            "entity.text_type_taken",
            type=t.term_name,
            entity=held.name,
        )
    if term_id is None:
        name = t.separate_name if await _taken(conn, t.term_name) else t.term_name
        if await _taken(conn, name):
            raise EntityRefused(
                f"A term named {name!r} exists already", "entity_text.separate_taken", name=name
            )
        return await _create(conn, t, name, by=by)
    chosen = next((c for c in await candidates(conn, t) if c.term_id == term_id), None)
    if chosen is None:
        raise not_offered(t, term_id)
    if not chosen.open:
        raise EntityRefused(
            f"Entity {chosen.name!r} is closed: only its authoritative sources add rows to it",
            "entity_text.entity_closed",
            entity=chosen.name,
        )
    if not chosen.is_entity:
        return await store.create_entity(
            conn, term_id, normalization={"name": list(t.name_rules)}, text_type=t.key, by=by
        )
    entity = await store.get_entity(conn, chosen.name)
    assert entity is not None  # the candidate's own
    if entity["retired"]:
        await store.restore_entity(conn, chosen.name, by=by)
    await store.set_text_type(conn, chosen.name, t.key, text_term=False)
    return chosen.name
