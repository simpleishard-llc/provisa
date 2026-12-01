# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0f3a8e-8d47-4c61-9b2e-2f7e1d6a4c93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-01): an entity's value sources are its term's groundings, each with
a role, and those of every term that is a kind of it.

* A column grounding of a term (``glossary_term_refs``) feeds every entity whose term is that term
  or a broader one (KIND_OF, transitively), once a steward confirmed its role: name, identifier
  (with its kind), surrogate (with the key space whose rows it locates, by default its own column)
  or attribute (with its name and its own survivorship rule).
* The role is suggested from the column: a unique key is a surrogate, a column classified as an
  identifier kind an identifier, other text a name, anything else an attribute.
* Grounding a column to an entity's term, and confirming its role, needs the right to create
  relationships in the column's domain (:data:`GROUNDING_RIGHT`), or an ordinary request to that
  domain's stewards (:data:`REQUEST_TYPE`).
* A term becomes an entity only with a name or identifier grounding, and the last one cannot be
  removed while it is an entity: each refusal names the term or the entity.
"""

# Requirements: REQ-2281

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, select

from provisa.core.schema_org import (
    entities,
    entity_groundings,
    glossary_term_edges,
    glossary_term_refs,
    glossary_terms,
    profiler_classifications,
    registered_tables,
    table_columns,
)
from provisa.entities.model import MATCHED_ROLES, ROLES, SURVIVORSHIP, EntityRefused
from provisa.security.masking import is_text_type
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: The right that grounds a column to an entity's term and confirms its role, in the column's
#: own domain.
GROUNDING_RIGHT = Capability.CREATE_RELATIONSHIP.value
#: The request type raised by someone without :data:`GROUNDING_RIGHT` there.
REQUEST_TYPE = "entity_grounding"


def _now() -> datetime:
    return datetime.now(timezone.utc)


# -- the terms an entity spans -------------------------------------------------------------------


async def kind_of_closure(conn: "Connection", term_id: int) -> list[int]:
    """``term_id`` and every term that is a kind of it, transitively (an edge ``(a, b, KIND_OF)``
    says a is a kind of b), in the order they are reached."""
    edges = (
        await conn.execute_core(
            select(glossary_term_edges.c.from_term_id, glossary_term_edges.c.to_term_id).where(
                glossary_term_edges.c.rel_type == "KIND_OF"
            )
        )
    ).fetchall()
    narrower: dict[int, list[int]] = {}
    for e in edges:
        narrower.setdefault(e.to_term_id, []).append(e.from_term_id)
    out = [term_id]
    seen = {term_id}
    i = 0
    while i < len(out):
        for n in sorted(narrower.get(out[i], ())):
            if n not in seen:
                seen.add(n)
                out.append(n)
        i += 1
    return out


async def entity_of_term(conn: "Connection", term_id: int) -> str | None:
    row = (
        await conn.execute_core(
            select(entities.c.name).where(
                (entities.c.term_id == term_id) & entities.c.retired.is_(False)
            )
        )
    ).fetchone()
    return None if row is None else row.name


async def entities_fed_by_term(conn: "Connection", term_id: int) -> list[str]:
    """The entities in service whose sources a grounding of ``term_id`` is: those whose term is it
    or a broader one."""
    rows = (
        await conn.execute_core(
            select(entities.c.name, entities.c.term_id).where(entities.c.retired.is_(False))
        )
    ).fetchall()
    return sorted([r.name for r in rows if term_id in await kind_of_closure(conn, r.term_id)])


# -- groundings ------------------------------------------------------------------------------------


def _grounding_select(term_ids: list[int]):
    g = entity_groundings
    return (
        select(
            glossary_term_refs.c.term_id,
            glossary_terms.c.name.label("term_name"),
            glossary_term_refs.c.table_id,
            glossary_term_refs.c.column_name,
            registered_tables.c.table_name,
            registered_tables.c.source_id,
            registered_tables.c.schema_name,
            registered_tables.c.domain_id,
            registered_tables.c.watermark_column,
            registered_tables.c.unique_constraints,
            table_columns.c.data_type,
            table_columns.c.is_primary_key,
            table_columns.c.is_alternate_key,
            g.c.role,
            g.c.key_space,
            g.c.survivorship,
            g.c.confirmed_by,
        )
        .join(glossary_terms, glossary_terms.c.id == glossary_term_refs.c.term_id)
        .join(registered_tables, registered_tables.c.id == glossary_term_refs.c.table_id)
        .outerjoin(
            table_columns,
            (table_columns.c.table_id == glossary_term_refs.c.table_id)
            & (table_columns.c.column_name == glossary_term_refs.c.column_name),
        )
        .outerjoin(
            g,
            (g.c.table_id == glossary_term_refs.c.table_id)
            & (g.c.column_name == glossary_term_refs.c.column_name)
            # A role is the grounding's to the term it was confirmed for, and lapses when the
            # column is grounded elsewhere.
            & (g.c.term_id == glossary_term_refs.c.term_id),
        )
        .where(glossary_term_refs.c.term_id.in_(term_ids))
        .order_by(registered_tables.c.domain_id, registered_tables.c.table_name)
    )


async def term_groundings(conn: "Connection", term_ids: list[int]) -> list[dict]:
    """Every column grounding of ``term_ids``, with its table, its column's type and keys, and its
    confirmed role (``role`` None while unconfirmed)."""
    if not term_ids:
        return []
    rows = (await conn.execute_core(_grounding_select(term_ids))).fetchall()
    return [dict(r._mapping) for r in rows]


def _unique(row: dict) -> bool:
    if row.get("is_primary_key") or row.get("is_alternate_key"):
        return True
    for constraint in row.get("unique_constraints") or []:
        columns = constraint.get("columns") if isinstance(constraint, dict) else constraint
        if list(columns or []) == [row["column_name"]]:
            return True
    return False


def _identifier_kind(kind: str) -> bool:
    """Whether classification ``kind`` names an identifier (a pattern kind), not a reference
    list's value such as a country."""
    from provisa.profiler.classify import kind_of

    try:
        return kind_of(kind).reference is None
    except KeyError:
        return True  # an org's own kind is a pattern kind (REQ-2147, amended 2026-11-25)


async def accepted_kinds(conn: "Connection", table_ids: list[int]) -> dict[tuple[int, str], str]:
    """The identifier kind a steward accepted for each column of ``table_ids`` (REQ-2147)."""
    if not table_ids:
        return {}
    rows = (
        await conn.execute_core(
            select(
                profiler_classifications.c.table_id,
                profiler_classifications.c.physical_column,
                profiler_classifications.c.kind,
            )
            .where(
                profiler_classifications.c.table_id.in_(table_ids)
                & (profiler_classifications.c.status == "accepted")
            )
            .order_by(profiler_classifications.c.decided_at)
        )
    ).fetchall()
    return {(r.table_id, r.physical_column): r.kind for r in rows if _identifier_kind(r.kind)}


def suggest(row: dict, kind: str | None) -> dict[str, Any]:
    """The role suggested for grounding ``row`` (a :func:`term_groundings` row) whose column a
    steward classified as identifier kind ``kind`` (None: none)."""
    if _unique(row):
        return {"role": "surrogate", "key_space": f"{row['table_name']}.{row['column_name']}"}
    if kind is not None:
        return {"role": "identifier", "key_space": kind}
    if row.get("data_type") is not None and is_text_type(row["data_type"]):
        return {"role": "name", "key_space": None}
    return {"role": "attribute", "key_space": row["column_name"], "survivorship": "most_complete"}


async def with_suggestions(conn: "Connection", rows: list[dict]) -> list[dict]:
    kinds = await accepted_kinds(conn, sorted({r["table_id"] for r in rows}))
    return [
        {**r, "suggested": suggest(r, kinds.get((r["table_id"], r["column_name"])))} for r in rows
    ]


async def entity_sources(conn: "Connection", name: str | None = None) -> list[dict]:
    """Every confirmed grounding feeding an entity in service (entity ``name``, or every one):
    its entity, the term it grounds, its table's id, registered name, source, schema and domain,
    the column that dates its rows, its column and its role, key space and attribute rule."""
    stmt = select(entities.c.name, entities.c.term_id).where(entities.c.retired.is_(False))
    if name is not None:
        stmt = stmt.where(entities.c.name == name)
    out: list[dict] = []
    for e in (await conn.execute_core(stmt.order_by(entities.c.name))).fetchall():
        for g in await term_groundings(conn, await kind_of_closure(conn, e.term_id)):
            if g["role"] is None:
                continue
            out.append(
                {
                    "entity": e.name,
                    "term_id": g["term_id"],
                    "table_id": g["table_id"],
                    "table_name": g["table_name"],
                    "source_id": g["source_id"],
                    "schema_name": g["schema_name"],
                    "domain_id": g["domain_id"],
                    "watermark_column": g["watermark_column"],
                    "column_name": g["column_name"],
                    "data_type": g["data_type"],
                    "role": g["role"],
                    "key_space": g["key_space"],
                    "survivorship": g["survivorship"],
                }
            )
    return out


# -- confirming a role -----------------------------------------------------------------------------


async def _grounded_term(conn: "Connection", table_id: int, column_name: str) -> int | None:
    row = (
        await conn.execute_core(
            select(glossary_term_refs.c.term_id).where(
                (glossary_term_refs.c.table_id == table_id)
                & (glossary_term_refs.c.column_name == column_name)
            )
        )
    ).fetchone()
    return None if row is None else row.term_id


def check_role(role: str, key_space: str | None, survivorship: str | None) -> None:
    """Refuse a role, key space and attribute rule that do not fit together, by name."""
    if role not in ROLES:
        raise EntityRefused(
            f"Role {role!r} is not one of {', '.join(ROLES)}", "entity.bad_role", role=role
        )
    # A surrogate with no key space takes its own column's (confirm_role).
    if (role == "name") != (key_space is None) and not (role == "surrogate" and key_space is None):
        raise EntityRefused(
            "A name has no key space; an identifier names its kind, a surrogate its key space "
            "and an attribute its name",
            "entity.bad_key_space",
            role=role,
        )
    if (role == "attribute") != (survivorship is not None):
        raise EntityRefused(
            "An attribute, and only an attribute, names the survivorship rule that chooses it",
            "entity.bad_attribute_rule",
            role=role,
        )
    if survivorship is not None and survivorship not in SURVIVORSHIP:
        raise EntityRefused(
            f"Survivorship {survivorship!r} is not one of {', '.join(sorted(SURVIVORSHIP))}",
            "entity.bad_survivorship",
            survivorship=survivorship,
        )


async def _refuse_kind_without_rules(conn: "Connection", term_id: int, kind: str) -> None:
    from provisa.entities import store

    for name in await entities_fed_by_term(conn, term_id):
        entity = await store.entity_for_build(conn, name)
        entity.rules_for("identifier", kind)  # refuses a kind the entity has no rules for


async def confirm_role(
    conn: "Connection",
    table_id: int,
    column_name: str,
    *,
    role: str,
    key_space: str | None,
    survivorship: str | None = None,
    by: str | None,
) -> int:
    """Confirm the role of the column's grounding. A surrogate's key space is by default its own
    column (REQ-2281, amended 2026-12-01: "by default its own source's column"). Refused by name
    when the column is grounded to no term, or an identifier's kind has no rules in an entity the
    term feeds. Returns the term the column grounds."""
    term_id = await _grounded_term(conn, table_id, column_name)
    if term_id is None:
        raise EntityRefused(
            f"Column {column_name!r} of table {table_id} is grounded to no term",
            "entity.not_grounded",
            tableId=table_id,
            column=column_name,
        )
    if role == "surrogate" and key_space is None:
        table = (
            await conn.execute_core(
                select(registered_tables.c.table_name).where(registered_tables.c.id == table_id)
            )
        ).fetchone()
        assert table is not None  # the ref's table_id is a registered table's (FK)
        key_space = f"{table.table_name}.{column_name}"
    check_role(role, key_space, survivorship)
    if role == "identifier":
        assert key_space is not None
        await _refuse_kind_without_rules(conn, term_id, key_space)
    await refuse_last_role_change(conn, table_id, column_name, term_id, new_role=role)
    await conn.upsert(
        entity_groundings,
        {
            "table_id": table_id,
            "column_name": column_name,
            "term_id": term_id,
            "role": role,
            "key_space": key_space,
            "survivorship": survivorship,
            "confirmed_by": by,
            "confirmed_at": _now(),
        },
        index_elements=["table_id", "column_name"],
        update_columns=[
            "term_id",
            "role",
            "key_space",
            "survivorship",
            "confirmed_by",
            "confirmed_at",
        ],
    )
    return term_id


async def remove_role(conn: "Connection", table_id: int, column_name: str) -> bool:
    """Withdraw a grounding's confirmed role: the column stays grounded and feeds nothing."""
    term_id = await _grounded_term(conn, table_id, column_name)
    if term_id is not None:
        await refuse_last_role_change(conn, table_id, column_name, term_id, new_role=None)
    result = await conn.execute_core(
        delete(entity_groundings).where(
            (entity_groundings.c.table_id == table_id)
            & (entity_groundings.c.column_name == column_name)
        )
    )
    return (result.rowcount or 0) > 0


# -- the refusals ----------------------------------------------------------------------------------


async def _matched(conn: "Connection", term_id: int) -> list[dict]:
    return [g for g in await term_groundings(conn, [term_id]) if g["role"] in MATCHED_ROLES]


async def refuse_without_name_or_identifier(conn: "Connection", term_id: int) -> None:
    """A term becomes an entity only once it has a name or identifier grounding."""
    if await _matched(conn, term_id):
        return
    name = (
        await conn.execute_core(select(glossary_terms.c.name).where(glossary_terms.c.id == term_id))
    ).scalar()
    raise EntityRefused(
        f"Term {name!r} has no name or identifier grounding, so it cannot be an entity",
        "entity.term_without_name_or_identifier",
        term=name,
    )


async def refuse_last_role_change(
    conn: "Connection", table_id: int, column_name: str, term_id: int, *, new_role: str | None
) -> None:
    """Refuse, naming the entity, a change that leaves an entity's term with no name or
    identifier grounding: this column's grounding is its last one and it would leave that role
    (``new_role`` None: the grounding or its role is removed)."""
    entity = await entity_of_term(conn, term_id)
    if entity is None or new_role in MATCHED_ROLES:
        return
    matched = await _matched(conn, term_id)
    if [(g["table_id"], g["column_name"]) for g in matched] != [(table_id, column_name)]:
        return
    raise EntityRefused(
        f"Column {column_name!r} is the last name or identifier grounding of entity {entity!r}",
        "entity.last_grounding",
        entity=entity,
        column=column_name,
    )


async def refuse_last_grounding(conn: "Connection", table_id: int, column_name: str) -> None:
    """Refuse taking column ``column_name`` of ``table_id`` off its term (a move to another term)
    when it is the last name or identifier grounding of the entity that term is."""
    term_id = await _grounded_term(conn, table_id, column_name)
    if term_id is not None:
        await refuse_last_role_change(conn, table_id, column_name, term_id, new_role=None)
