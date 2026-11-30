# Copyright (c) 2026 Kenneth Stott
# Canary: 6ae8976b-f2d6-44f9-8e97-8bfca531f092
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: the entities model store -- entities, their aliases, the formatting rules columns add
and the exclusions stewards made. The control plane holds what was declared; the hubs and links
are built from it on the serving engine (:mod:`provisa.entities.build`).

An entity is created from a glossary term and shares its name and definition. Its name is
org-wide: it is the key, and the value the ``entity`` tag takes (``entity:<name>``), so creating
an entity adds it to that tag's closed value list (REQ-1467).

Aliases are stored normalized by the entity's rules. The rules are one PostgreSQL expression
(:func:`provisa.entities.normalize.normalize_sql`); the control plane is PostgreSQL (REQ-2014),
so an alias is normalized by the same expression its values meet on the engine.
"""

# Requirements: REQ-2281

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, select, update

from provisa.core.models import TagParamValue
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import (
    entities,
    entity_aliases,
    entity_column_rules,
    entity_exclusions,
    glossary_terms,
)
from provisa.entities.model import DISCLOSURES, ENTITY_TAG, SURVIVORSHIP, Entity, EntityRefused
from provisa.entities.normalize import effective_rules, normalize_sql, validate_rules

if TYPE_CHECKING:
    from provisa.core.database import Connection


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _check_disclosure(disclosure: str) -> None:
    if disclosure not in DISCLOSURES:
        raise EntityRefused(
            f"Disclosure {disclosure!r} is not one of {', '.join(sorted(DISCLOSURES))}",
            "entity.bad_disclosure",
            disclosure=disclosure,
        )


def _check_fuzzy_threshold(threshold: float | None) -> None:
    if threshold is not None and not 0 < threshold < 1:
        raise EntityRefused(
            f"A fuzzy-matching threshold is a similarity between 0 and 1, not {threshold!r}",
            "entity.bad_fuzzy_threshold",
            threshold=str(threshold),
        )


def _check_survivorship(rule: str) -> None:
    if rule not in SURVIVORSHIP:
        raise EntityRefused(
            f"Survivorship {rule!r} is not one of {', '.join(sorted(SURVIVORSHIP))}",
            "entity.bad_survivorship",
            survivorship=rule,
        )


async def create_entity(
    conn: "Connection",
    term_id: int,
    *,
    rules: "list[str] | None" = None,
    disclosure: str = "count",
    survivorship: str = "preferred_source",
    fuzzy_threshold: float | None = None,
    by: str | None,
) -> str:
    """Create the entity of glossary term ``term_id``; its name is the term's. Refused when the
    term does not exist or is retired, or when an entity of that name exists (names are org-wide,
    and a term is one entity at most). Returns the entity's name."""
    ordered = validate_rules(rules or [])
    _check_disclosure(disclosure)
    _check_survivorship(survivorship)
    _check_fuzzy_threshold(fuzzy_threshold)
    term = (
        await conn.execute_core(
            select(
                glossary_terms.c.name, glossary_terms.c.definition, glossary_terms.c.retired
            ).where(glossary_terms.c.id == term_id)
        )
    ).fetchone()
    if term is None or term.retired:
        raise EntityRefused(
            f"No glossary term {term_id} to make an entity of",
            "entity.term_not_found",
            termId=term_id,
        )
    taken = (
        await conn.execute_core(
            select(entities.c.name).where(
                (entities.c.name == term.name) | (entities.c.term_id == term_id)
            )
        )
    ).fetchone()
    if taken is not None:
        raise EntityRefused(
            f"An entity named {taken.name!r} already exists: entity names are org-wide",
            "entity.name_taken",
            name=taken.name,
        )
    async with conn.transaction():
        await conn.execute_core(
            entities.insert().values(
                name=term.name,
                term_id=term_id,
                normalization=list(ordered),
                disclosure=disclosure,
                survivorship=survivorship,
                fuzzy_threshold=fuzzy_threshold,
                created_by=by,
                created_at=_now(),
            )
        )
        # REQ-1467: the entity tag's values are a closed list; an entity is one of them.
        await tag_repo.upsert_param_value(
            conn,
            TagParamValue(tag_id=ENTITY_TAG, value=term.name, description=term.definition or ""),
        )
    return term.name


def _entity_row(row: Any) -> dict:
    out = dict(row._mapping)
    out["rules"] = list(out.pop("normalization") or [])
    return out


def _entity_select():
    return select(
        entities,
        glossary_terms.c.definition,
    ).join(glossary_terms, entities.c.term_id == glossary_terms.c.id)


async def get_entity(conn: "Connection", name: str) -> dict | None:
    """The entity ``name`` with its term's definition, or None."""
    row = (await conn.execute_core(_entity_select().where(entities.c.name == name))).fetchone()
    return None if row is None else _entity_row(row)


async def list_entities(conn: "Connection") -> list[dict]:
    """Every entity in service, by name."""
    rows = (
        await conn.execute_core(
            _entity_select().where(entities.c.retired.is_(False)).order_by(entities.c.name)
        )
    ).fetchall()
    return [_entity_row(r) for r in rows]


async def _require(conn: "Connection", name: str) -> dict:
    entity = await get_entity(conn, name)
    if entity is None:
        raise EntityRefused(f"No entity {name!r}", "entity.not_found", name=name)
    return entity


async def update_entity(
    conn: "Connection",
    name: str,
    *,
    rules: "list[str] | None" = None,
    disclosure: str | None = None,
    survivorship: str | None = None,
    fuzzy_threshold: float | None = None,
    no_fuzzy: bool = False,
) -> None:
    """Change an entity's rules, disclosure, survivorship rule or fuzzy-matching threshold; None
    leaves one as it is. ``no_fuzzy`` turns fuzzy matching off."""
    await _require(conn, name)
    values: dict[str, Any] = {}
    if rules is not None:
        values["normalization"] = list(validate_rules(rules))
    if disclosure is not None:
        _check_disclosure(disclosure)
        values["disclosure"] = disclosure
    if survivorship is not None:
        _check_survivorship(survivorship)
        values["survivorship"] = survivorship
    if no_fuzzy:
        values["fuzzy_threshold"] = None
    elif fuzzy_threshold is not None:
        _check_fuzzy_threshold(fuzzy_threshold)
        values["fuzzy_threshold"] = fuzzy_threshold
    if values:
        await conn.execute_core(update(entities).where(entities.c.name == name).values(**values))


async def _normalized(conn: "Connection", rules: list[str], value: str) -> str:
    out = await conn.fetchval(f"SELECT {normalize_sql('CAST($1 AS TEXT)', rules)}", value)
    if out is None:
        raise EntityRefused(
            f"{value!r} normalizes to nothing under the entity's rules", "entity.empty_value"
        )
    return out


async def add_alias(
    conn: "Connection", name: str, alias: str, *, canonical: str, by: str | None
) -> None:
    """``alias`` matches as ``canonical`` does; both are stored normalized."""
    entity = await _require(conn, name)
    rules = entity["rules"]
    await conn.upsert(
        entity_aliases,
        {
            "entity": name,
            "alias": await _normalized(conn, rules, alias),
            "canonical": await _normalized(conn, rules, canonical),
            "negative": False,
            "reason": None,
            "created_by": by,
            "created_at": _now(),
        },
        index_elements=["entity", "alias"],
        update_columns=["canonical", "negative", "reason", "created_by", "created_at"],
    )


async def add_negative_alias(
    conn: "Connection", name: str, alias: str, *, reason: str, by: str | None
) -> None:
    """``alias`` never matches entity ``name`` anywhere."""
    entity = await _require(conn, name)
    await conn.upsert(
        entity_aliases,
        {
            "entity": name,
            "alias": await _normalized(conn, entity["rules"], alias),
            "canonical": None,
            "negative": True,
            "reason": _reason(reason),
            "created_by": by,
            "created_at": _now(),
        },
        index_elements=["entity", "alias"],
        update_columns=["canonical", "negative", "reason", "created_by", "created_at"],
    )


async def remove_alias(conn: "Connection", name: str, alias: str) -> bool:
    result = await conn.execute_core(
        delete(entity_aliases).where(
            (entity_aliases.c.entity == name) & (entity_aliases.c.alias == alias)
        )
    )
    return (result.rowcount or 0) > 0


async def aliases(conn: "Connection", name: str) -> list[dict]:
    rows = (
        await conn.execute_core(
            select(entity_aliases)
            .where(entity_aliases.c.entity == name)
            .order_by(entity_aliases.c.alias)
        )
    ).fetchall()
    return [dict(r._mapping) for r in rows]


def _reason(reason: str | None) -> str:
    if reason is None or not reason.strip():
        raise EntityRefused("A reason is required", "entity.reason_required")
    return reason.strip()


async def exclude(
    conn: "Connection",
    name: str,
    hub_key: str,
    *,
    domain_id: str | None = None,
    table_name: str | None = None,
    column_name: str | None = None,
    raw_value: str | None = None,
    reason: str,
    by: str | None,
) -> int:
    """Exclude one link (its domain, table, column and raw value to ``hub_key``) or, with those
    four None, the whole hub entity ``hub_key``. Returns the exclusion's id."""
    await _require(conn, name)
    return await conn.insert_returning(
        entity_exclusions,
        {
            "entity": name,
            "hub_key": hub_key,
            "domain_id": domain_id,
            "table_name": table_name,
            "column_name": column_name,
            "raw_value": raw_value,
            "reason": _reason(reason),
            "excluded_by": by,
            "excluded_at": _now(),
        },
        returning="id",
    )


async def reverse_exclusion(
    conn: "Connection", exclusion_id: int, *, reason: str, by: str | None
) -> bool:
    """Reverse an active exclusion; the row is kept with the reversal recorded."""
    result = await conn.execute_core(
        update(entity_exclusions)
        .where((entity_exclusions.c.id == exclusion_id) & (entity_exclusions.c.reversed.is_(False)))
        .values(reversed=True, reversal_reason=_reason(reason), reversed_by=by, reversed_at=_now())
    )
    return (result.rowcount or 0) > 0


async def exclusions(conn: "Connection", name: str) -> list[dict]:
    """Every exclusion of entity ``name``, reversed ones included, oldest first."""
    rows = (
        await conn.execute_core(
            select(entity_exclusions)
            .where(entity_exclusions.c.entity == name)
            .order_by(entity_exclusions.c.id)
        )
    ).fetchall()
    return [dict(r._mapping) for r in rows]


async def active_exclusions(conn: "Connection", name: str) -> list[dict]:
    return [e for e in await exclusions(conn, name) if not e["reversed"]]


async def set_column_rules(
    conn: "Connection", table_name: str, column_name: str, rules: list[str]
) -> None:
    """The formatting rules column ``table_name.column_name`` adds to its entity's."""
    effective_rules((), rules)  # refuses a meaning rule by name
    await conn.upsert(
        entity_column_rules,
        {
            "table_name": table_name,
            "column_name": column_name,
            "rules": list(validate_rules(rules)),
        },
        index_elements=["table_name", "column_name"],
        update_columns=["rules"],
    )


async def column_rules(conn: "Connection") -> dict[tuple[str, str], list[str]]:
    rows = (await conn.execute_core(select(entity_column_rules))).fetchall()
    return {(r.table_name, r.column_name): list(r.rules or []) for r in rows}


async def entity_for_build(conn: "Connection", name: str) -> Entity:
    """Entity ``name`` as a build reads it."""
    entity = await _require(conn, name)
    listed = await aliases(conn, name)
    return Entity(
        name=name,
        rules=tuple(entity["rules"]),
        aliases={a["alias"]: a["canonical"] for a in listed if not a["negative"]},
        negative_aliases=frozenset(a["alias"] for a in listed if a["negative"]),
        disclosure=entity["disclosure"],
        survivorship=entity["survivorship"],
        fuzzy_threshold=entity["fuzzy_threshold"],
    )


async def declared_columns(conn: "Connection", name: str | None = None) -> list[dict]:
    """Every column tagged ``entity:<name>`` (of entity ``name``, or of every entity): its entity,
    its table's id, registered name, source, schema and domain, the column that dates its rows
    (``watermark_column``, None where it declares none), and the column."""
    from provisa.core.schema_org import registered_tables, tag_assignments

    stmt = (
        select(
            tag_assignments.c.tag_id,
            tag_assignments.c.column_name,
            registered_tables.c.id.label("table_id"),
            registered_tables.c.table_name,
            registered_tables.c.source_id,
            registered_tables.c.schema_name,
            registered_tables.c.domain_id,
            # REQ-2281 (amended 2026-11-30): the column that dates the table's rows, if declared.
            registered_tables.c.watermark_column,
        )
        .join(registered_tables, tag_assignments.c.table_id == registered_tables.c.id)
        .where(
            (tag_assignments.c.base_tag_id == ENTITY_TAG)
            & (tag_assignments.c.object_type == "column")
        )
        .order_by(registered_tables.c.domain_id, registered_tables.c.table_name)
    )
    if name is not None:
        stmt = stmt.where(tag_assignments.c.tag_id == f"{ENTITY_TAG}:{name}")
    rows = (await conn.execute_core(stmt)).fetchall()
    out = []
    for r in rows:
        row = dict(r._mapping)
        row["entity"] = row.pop("tag_id").split(":", 1)[1]
        out.append(row)
    return out
