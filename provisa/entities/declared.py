# Copyright (c) 2026 Kenneth Stott
# Canary: 4b7e2a91-6c3d-4f58-9e10-d2a8c5f73b64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-03, ENTITIES ARE DECLARED IN CONFIG; AN ENTITY IS A PROPERTY OF ITS
TERM): an entity as a configuration declares it, the entity block of its class term
(:class:`provisa.core.models.EntityBlockConfig`), written into the store and read back.

Writing goes through the functions the admin API calls -- :func:`groundings.move_grounding`,
:func:`groundings.confirm_role`, :func:`store.create_entity`, :func:`store.update_entity`,
:func:`store.add_alias`, :func:`store.add_negative_alias`, :func:`store.check_alias_lists` -- so a
configuration and a steward edit one model under the same refusals. A refusal is raised as a ``ValueError`` naming the entity, as
every other configuration section's is.

Reading is the inverse: what :func:`declare` writes, as the configuration states it -- a table by
its virtual name, a term by its name, never a serial.
"""

# Requirements: REQ-2281, REQ-2374

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa.core.schema_org import (
    entity_groundings,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
)
from provisa.entities import groundings, store
from provisa.entities.reading import in_one_reading
from provisa.entities.model import (
    DEFAULT_BLOCK_SIZE_LIMIT,
    DEFAULT_HUB_SIZE_LIMIT,
    ENTITIES_DOMAIN_ID,
    KEY_ROLE,
    SUPERSEDED_ROLES,
    WITHDRAWN_ROLE,
)

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.core.models import EntityBlockConfig, EntityGroundingConfig


class EntityDeclarationRefused(ValueError):
    """A configuration's entity the store refuses, named."""

    def __init__(self, entity: str, reason: str) -> None:
        super().__init__(f"entity {entity!r}: {reason}")
        self.entity = entity


async def _held_tables(conn: "Connection", entity: str) -> tuple[int, ...]:  # REQ-014
    """The tables the entity's groundings are stored on: what a declaration naming a table by a
    name a second table took since keeps meaning."""
    rows = (
        await conn.execute_core(
            select(entity_groundings.c.table_id)
            .join(glossary_terms, entity_groundings.c.term_id == glossary_terms.c.id)
            .where(glossary_terms.c.name == entity)
        )
    ).fetchall()
    return tuple(int(r.table_id) for r in rows)


async def _table(conn: "Connection", entity: str, name: str, held: tuple[int, ...]) -> dict:
    """The table a declaration names, by ``source.schema.table`` or its virtual name."""
    from provisa.core.repositories import table as table_repo

    try:
        found = await table_repo.find_by_table_name(conn, name, held=held)
    except ValueError as exc:
        raise EntityDeclarationRefused(entity, str(exc)) from exc
    if found is None:
        raise EntityDeclarationRefused(entity, f"names table {name!r}, which no registration holds")
    return found


async def _term(conn: "Connection", entity: str, name: str, near: set[str]) -> int:
    from provisa.core.repositories import glossary as glossary_repo

    # REQ-1844: every term name in the catalog is lowercase. REQ-1591: a name is unique only within
    # a domain, so the term is found from the grounded tables' domains and the Entities domain.
    try:
        term_id = await glossary_repo.resolve_reference(conn, name.strip().lower(), near=near)
    except ValueError as exc:
        raise EntityDeclarationRefused(entity, str(exc)) from exc
    if term_id is None:
        raise EntityDeclarationRefused(
            entity, f"names term {name!r}, which does not exist in this config or the catalog"
        )
    return term_id


async def _grounded_to(conn: "Connection", table_id: int, column: str) -> int | None:
    row = (
        await conn.execute_core(
            select(glossary_term_refs.c.term_id).where(
                (glossary_term_refs.c.table_id == table_id)
                & (glossary_term_refs.c.column_name == column)
            )
        )
    ).fetchone()
    return None if row is None else row.term_id


async def _move(
    conn: "Connection", entity_term: int, table_id: int, column: str, held: int, target: int
) -> None:
    """Move the column's ref from ``held`` to ``target``, the term its declaration names, or to
    the Class that has it by derivation (REQ-2141), which no hand moves a ref to or from:

    * ``target`` is where derivation puts it, and ``held`` a term it was on before: its table was
      of another Class, or it was no key, when an earlier configuration was applied;
    * it is a key of a Class that is a kind of the entity, which it feeds from there as declared.
      A column becomes a key after a configuration naming a term of its own was written -- its
      source declares it UNIQUE (REQ-2170), a relationship or a steward marks it -- and a demo's
      every start applies that configuration again.

    A key of any other Class would feed no source of the entity: its move is refused, naming it."""
    from provisa.core.repositories import glossary as glossary_repo

    if await glossary_repo.derived_term(conn, table_id, column) == target:
        placed = target
    else:
        placed = await glossary_repo.key_class(conn, table_id, column, target)
        if placed not in await groundings.kind_of_closure(conn, entity_term):
            placed = None
    if placed is None:
        await groundings.move_grounding(conn, table_id, column, target)
    elif placed != held:
        await groundings.refuse_last_grounding(conn, table_id, column)
        await glossary_repo.place_derived(conn, table_id, column, placed)


async def _ground(
    conn: "Connection",
    entity: str,
    term_id: int,
    grounding: "EntityGroundingConfig",
    table: dict,
    near: set[str],
) -> None:
    """The column grounded to its term (the entity's, or the narrower one it names), moving its
    ref there as a steward's move does, or placing it there when the column holds none (a view's
    computed column), and its role confirmed."""
    from provisa.core.repositories import glossary as glossary_repo

    target = (
        term_id
        if grounding.term is None
        else await _term(conn, entity, grounding.term, near | {table["domain_id"]})
    )
    table_id = int(table["id"])
    held = await _grounded_to(conn, table_id, grounding.column)
    if held is None and await glossary_repo.place_ref(conn, table_id, grounding.column, target):
        held = target
    if held is None:
        raise EntityDeclarationRefused(
            entity,
            f"column {grounding.column!r} of table {grounding.table!r} is grounded to no term",
        )
    if grounding.role == WITHDRAWN_ROLE:
        # REQ-2281 (amended 2026-12-08, NOT A SOURCE IS KEPT): the choice is recorded where the
        # column is grounded.
        if grounding.term is not None and held != target:
            await _move(conn, term_id, table_id, grounding.column, held, target)
        await groundings.remove_role(conn, table_id, grounding.column, by=None)
        return
    if held != target:
        await _move(conn, term_id, table_id, grounding.column, held, target)
    await groundings.confirm_role(
        conn,
        table_id,
        grounding.column,
        role=grounding.role,
        key_space=grounding.key_space,
        separator=grounding.separator,
        by=None,
    )


async def _canonical(
    conn: "Connection", entity: str, decl: "EntityBlockConfig", held: tuple[int, ...]
) -> list[dict]:
    """The declared canonical sources; a keyed entity declaring none takes its authoritative key,
    its one canonical source (REQ-2281 amended 2026-12-03)."""
    listed = [(c.table, c.column) for c in decl.canonical]
    if decl.kind == "keyed" and not listed:
        listed = [(g.table, g.column) for g in decl.groundings if g.role == KEY_ROLE]
    out = []
    for table_name, column in listed:
        table = await _table(conn, entity, table_name, held)
        out.append({"table_id": int(table["id"]), "column_name": column})
    return out


def _settings(decl: "EntityBlockConfig") -> dict[str, Any]:
    """What :func:`store.update_entity` sets from the declaration: every setting, an unset one
    reset to the design's (no fuzzy matching, every equal name merging, the roles' blocking keys,
    the design's block and hub size limits)."""
    return {
        "normalization": decl.normalization or {},
        "disclosure": decl.disclosure,
        "survivorship": decl.survivorship,
        "fuzzy_threshold": decl.fuzzy_threshold,
        "no_fuzzy": decl.fuzzy_threshold is None,
        "name_frequency_threshold": decl.name_frequency_threshold,
        "no_name_frequency": decl.name_frequency_threshold is None,
        "blocking_keys": decl.blocking_keys,
        "default_blocking": decl.blocking_keys is None,
        # REQ-2374: a declaration stating no limit takes the entity's design default, as the
        # admin API's create does.
        "block_size_limit": (
            DEFAULT_BLOCK_SIZE_LIMIT if decl.block_size_limit is None else decl.block_size_limit
        ),
        # REQ-2375: as the block size limit.
        "hub_size_limit": (
            DEFAULT_HUB_SIZE_LIMIT if decl.hub_size_limit is None else decl.hub_size_limit
        ),
        "attribute_survivorship": decl.attribute_survivorship,
    }


async def declare(conn: "Connection", term: str, decl: "EntityBlockConfig") -> str:
    """Make the store hold the entity block ``decl`` of term ``term`` as declared: its groundings
    confirmed, the entity created or updated, its canonical sources, closed setting and aliases
    set. Returns its name, the term's. Within the caller's transaction."""
    entity = term.strip().lower()
    stored = await _held_tables(conn, entity)
    tables = {g.table: await _table(conn, entity, g.table, stored) for g in decl.groundings}
    near = {ENTITIES_DOMAIN_ID} | {str(t["domain_id"]) for t in tables.values()}
    term_id = await _term(conn, entity, term, near)
    settings = _settings(decl)
    try:
        held = await store.get_entity(conn, entity)
        if held is not None and held["kind"] != decl.kind:
            # REQ-2281 (amended 2026-12-03): the kind is chosen when the entity is made; a keyed
            # entity's authoritative key and a resolved one's text groundings exclude each other.
            raise EntityDeclarationRefused(
                entity, f"is {held['kind']} in the store, so it cannot be declared {decl.kind}"
            )
        if held is not None:
            # Before the groundings: an identifier kind is confirmed against the entity's rules.
            await store.update_entity(conn, entity, **settings)
            # REQ-2282 (amended 2026-12-27): a declaration naming no type leaves the one this
            # environment's own scans made the entity of.
            if decl.text_type is not None:
                await store.set_text_type(conn, entity, decl.text_type, text_term=decl.text_term)
        for grounding in decl.groundings:
            await _ground(conn, entity, term_id, grounding, tables[grounding.table], near)
        if held is None:
            created = await store.create_entity(
                conn,
                term_id,
                normalization=settings["normalization"],
                disclosure=decl.disclosure,
                survivorship=decl.survivorship,
                fuzzy_threshold=decl.fuzzy_threshold,
                name_frequency_threshold=decl.name_frequency_threshold,
                blocking_keys=decl.blocking_keys,
                block_size_limit=settings["block_size_limit"],
                hub_size_limit=settings["hub_size_limit"],
                kind=decl.kind,
                text_type=decl.text_type,
                text_term=decl.text_term,
                by=None,
            )
            if created != entity:
                raise EntityDeclarationRefused(
                    entity, f"its term {term!r} is named {created!r}, the entity's name"
                )
        await store.update_entity(
            conn,
            entity,
            canonical=await _canonical(conn, entity, decl, stored),
            closed=decl.closed,
            attribute_survivorship=decl.attribute_survivorship,
            # REQ-2281 (amended 2026-12-08): checked as the admin API checks a steward's, a
            # configuration reaching every domain.
            alias_lists=await store.check_alias_lists(
                conn, entity, [a.model_dump() for a in decl.alias_lists], None
            ),
        )
        for alias in decl.aliases:
            await store.add_alias(conn, entity, alias.alias, canonical=alias.canonical, by=None)
        for negative in decl.negative_aliases:
            await store.add_negative_alias(
                conn, entity, negative.alias, reason=negative.reason, by=None
            )
    except EntityDeclarationRefused:
        raise
    except ValueError as exc:
        raise EntityDeclarationRefused(entity, str(exc)) from exc
    await _settle_adopted(conn, entity)
    return entity


async def _settle_adopted(conn: "Connection", entity: str) -> None:
    """REQ-2281 (amended 2026-12-29, ADOPTION ADMITS THE ENTITY TO THE MODEL): ground each view
    adopting ``entity`` by the entity as now declared; a configuration registers its views first."""
    from provisa.core.repositories import glossary as glossary_repo

    adopted = await conn.execute_core(
        select(registered_tables.c.id, registered_tables.c.golden_record)
        .where(registered_tables.c.golden_record.is_not(None))
        .order_by(registered_tables.c.id)
    )
    for view in adopted.fetchall():
        if view.golden_record["entity"] == entity:
            await glossary_repo.resync_table_refs(conn, view.id)


# -- reading back ----------------------------------------------------------------------------------


async def _term_names(conn: "Connection") -> dict[int, str]:
    rows = (await conn.execute_core(select(glossary_terms.c.id, glossary_terms.c.name))).fetchall()
    return {r.id: r.name for r in rows}


async def _confirmed(
    conn: "Connection", term_ids: list[int], owned: set[tuple[int, str]]
) -> list[Any]:
    """The confirmed groundings of ``term_ids`` and those at ``owned`` (table, column) pairs; a
    grounding stored with a superseded role (REQ-2281, :data:`SUPERSEDED_ROLES`) is unconfirmed."""
    rows = (
        await conn.execute_core(
            select(entity_groundings).order_by(
                entity_groundings.c.table_id, entity_groundings.c.column_name
            )
        )
    ).fetchall()
    return [
        r
        for r in rows
        if r.role not in SUPERSEDED_ROLES
        and (r.term_id in term_ids or (r.table_id, r.column_name) in owned)
    ]


async def _alias_lists(conn: "Connection", entity: dict) -> list[dict[str, Any]]:
    """The entity's alias lists as a configuration declares them: each column by its address
    (``domain.table.column``), as :func:`store.check_alias_lists` reads it."""
    places = await store.alias_list_places(conn, entity["alias_lists"])
    out: list[dict[str, Any]] = []
    for a in entity["alias_lists"]:
        place = places.get(int(a["table_id"]))
        if place is None:
            raise ValueError(
                f"entity {entity['name']!r}: an alias list names table {a['table_id']}, which no "
                "registration holds"
            )
        table = f"{place.domain_id}.{place.table_name}"
        out.append(
            {
                "canonical": f"{table}.{a['canonical_column']}",
                "alias": f"{table}.{a['alias_column']}",
                "score": None if a["score_column"] is None else f"{table}.{a['score_column']}",
                "cutoff": a["cutoff"],
            }
        )
    return out


@in_one_reading
async def declared(conn: "Connection", name_of: dict[int, str]) -> dict[int, dict[str, Any]]:
    """Every entity in service as a configuration declares it, the entity block of its term, by
    the term's id; ``name_of`` names each registered table as a configuration names it
    (:func:`provisa.core.store_config.table_namer`). A grounding of a
    narrower term is listed under the entity it feeds, naming that term."""
    from provisa.core.models import EntityBlockConfig

    terms = await _term_names(conn)
    out: dict[int, dict[str, Any]] = {}
    for entity in await store.list_entities(conn):
        closure = await groundings.kind_of_closure(conn, entity["term_id"])
        # REQ-2281 (amended 2026-12-04): the properties it owns, beside its closure's groundings.
        owned = {
            (g["table_id"], g["column_name"])
            for g in await groundings.owned_groundings(conn, entity["term_id"])
        }
        listed = await store.aliases(conn, entity["name"])
        normalization = entity["normalization"]
        decl = EntityBlockConfig.model_validate(
            dict(
                kind=entity["kind"],
                groundings=[
                    {
                        "table": name_of[g.table_id],
                        "column": g.column_name,
                        "role": g.role,
                        "key_space": g.key_space,
                        "separator": g.separator,
                        "term": None if g.term_id == entity["term_id"] else terms[g.term_id],
                    }
                    # By what names each grounding, never its serial: the same model reads the same.
                    for g in sorted(
                        (
                            g
                            for g in await _confirmed(conn, closure, owned)
                            if g.table_id in name_of
                        ),
                        key=lambda g: (name_of[g.table_id], g.column_name),
                    )
                ],
                canonical=[
                    {"table": name_of[int(c["table_id"])], "column": c["column_name"]}
                    for c in entity["canonical"]
                ],
                # The stored shape of "the requirement's rules" ({"identifier": {}}) is stated as none.
                normalization=normalization if any(normalization.values()) else None,
                aliases=[
                    {"alias": a["alias"], "canonical": a["canonical"]}
                    for a in listed
                    if not a["negative"]
                ],
                negative_aliases=[
                    {"alias": a["alias"], "reason": a["reason"]} for a in listed if a["negative"]
                ],
                disclosure=entity["disclosure"],
                survivorship=entity["survivorship"],
                fuzzy_threshold=entity["fuzzy_threshold"],
                name_frequency_threshold=entity["name_frequency_threshold"],
                blocking_keys=entity["blocking_keys"],
                block_size_limit=entity["block_size_limit"],
                hub_size_limit=entity["hub_size_limit"],
                closed=bool(entity["closed"]),
                attribute_survivorship=entity["attribute_survivorship"],
                alias_lists=await _alias_lists(conn, entity),
                text_type=entity["text_type"],
                text_term=entity["text_term"],
            )
        )
        out[int(entity["term_id"])] = decl.model_dump(exclude_defaults=True)
    return out
