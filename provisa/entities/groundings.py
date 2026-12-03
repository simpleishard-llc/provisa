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
  (with its kind), surrogate or attribute (with its name and its own survivorship rule).
* REQ-2281 (amended 2026-12-02): a surrogate has no key space. Which surrogate values denote the
  same row comes from the relationships between their columns (:func:`surrogate_spaces`): through
  an identity relationship the rows are one entity and merge; a surrogate with no relationship
  identifies rows of its own table only. A column that references another grounding of the entity
  through an association relationship is a foreign key (:func:`foreign_keys`): it references the
  entity's hub row through that relationship, is no source and never merges, and takes no role.
* The role is suggested from the column: a unique key is a surrogate, a column classified as an
  identifier kind an identifier, other text a name, anything else an attribute.
* REQ-2281 (amended 2026-12-02): an integer column is a surrogate or an attribute, and an
  identifier only of a named kind the org declares numeric (a classification kind of the numeric
  family); it is never a name. An identifier names its kind, normalized (lowercase, underscores).
* Grounding a column to an entity's term, and confirming its role, needs the right to create
  relationships in the column's domain (:data:`GROUNDING_RIGHT`), or an ordinary request to that
  domain's stewards (:data:`REQUEST_TYPE`).
* A term becomes an entity only with a text grounding -- a name or identifier whose column is
  text -- and the last one cannot be removed while it is an entity: each refusal names the term or
  the entity.
"""

# Requirements: REQ-2281

from __future__ import annotations

import re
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
    tag_assignments,
)
from provisa.compiler.sql_types import is_integer_type
from provisa.core.ir_arrays import ARRAY_SUFFIX, column_array_type
from provisa.core.glossary import key_role, name_role
from provisa.core.models import RelationKind
from provisa.core.repositories.glossary import inferred_key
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
            table_columns.c.array_depth,
            table_columns.c.element_type,
            table_columns.c.is_primary_key,
            table_columns.c.is_alternate_key,
            g.c.role,
            g.c.key_space,
            g.c.survivorship,
            g.c.separator,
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
    return [_with_text_array(_without_surrogate_space(dict(r._mapping))) for r in rows]


def _with_text_array(row: dict) -> dict:
    """``row`` with ``text_array``: whether its column holds arrays of text (one level deep), what
    an alias column is read as a list for (REQ-2281, amended 2026-12-03)."""
    return {**row, "text_array": is_text_array(row)}


def is_text_array(row: dict) -> bool:
    """Whether a column (its ``data_type``, ``array_depth`` and ``element_type``) holds arrays of
    text, one level deep: its typed array where its hidden attributes record one (REQ-1965), else
    the array its type spells (``text[]``, ``varchar[]``)."""
    typed = column_array_type(row.get("array_depth"), row.get("element_type"))
    if typed is not None:
        return typed.depth == 1 and is_text_type(typed.element)
    spelled = (row.get("data_type") or "").strip().lower()
    element = spelled.removesuffix(ARRAY_SUFFIX).rstrip()
    return element != spelled and not element.endswith(ARRAY_SUFFIX) and is_text_type(element)


def _without_surrogate_space(row: dict) -> dict:
    """REQ-2281 (amended 2026-12-02, supersedes the surrogate key space): a surrogate has no key
    space. A surrogate confirmed before the amendment kept one in ``key_space`` (V1 reconciles
    additively, so the stored value stays); it is no part of the grounding and is never read."""
    return {**row, "key_space": None} if row["role"] == "surrogate" else row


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


#: REQ-2281 (amended 2026-12-01, "prose columns are never name groundings"): a text column longer
#: than this many characters, declared or measured when undeclared, is prose.
PROSE_LENGTH = 1024
#: The system tag that marks a column as prose (REQ-2282).
PROSE_TAG = "natural_language"

_DECLARED_LENGTH = re.compile(r"\(\s*(\d+)\s*\)\s*$")


def declared_length(data_type: str) -> int | None:
    """A text type's declared length (``varchar(2000)`` -> 2000); None when it declares none."""
    m = _DECLARED_LENGTH.search(data_type)
    return None if m is None else int(m.group(1))


def is_prose(data_type: str | None, tagged: bool, measured_max: int | None) -> bool:
    """Whether a column is prose: tagged natural_language, or text longer than
    :data:`PROSE_LENGTH` -- its declared length, or with none declared its profiled longest value
    (``measured_max``; None while it has not been profiled)."""
    if tagged:
        return True
    if data_type is None or not is_text_type(data_type):
        return False
    declared = declared_length(data_type)
    length = declared if declared is not None else measured_max
    return length is not None and length > PROSE_LENGTH


async def _measured_max(conn: "Connection", table_id: int) -> dict[str, int]:
    """Each column's longest value in the table's latest profile run, by physical column; empty
    when the table has never been profiled."""
    from provisa.judgments.evidence import latest_run
    from provisa.profiler.schema import result_sa_table

    reg = (
        await conn.execute_core(
            select(
                registered_tables.c.source_id,
                registered_tables.c.schema_name,
                registered_tables.c.table_name,
            ).where(registered_tables.c.id == table_id)
        )
    ).fetchone()
    if reg is None:
        return {}
    run = await latest_run(conn, None, dict(reg._mapping))
    if run is None:
        return {}
    tid, run_id = run
    columns = result_sa_table(reg.table_name, tid, "columns")
    rows = (
        await conn.execute_core(
            select(columns.c.physical_column, columns.c.length_max).where(
                columns.c.run_id == run_id
            )
        )
    ).fetchall()
    return {r.physical_column: int(r.length_max) for r in rows if r.length_max is not None}


async def _tagged_prose(conn: "Connection", table_ids: list[int]) -> set[tuple[int, str]]:
    rows = (
        await conn.execute_core(
            select(tag_assignments.c.table_id, tag_assignments.c.column_name).where(
                (tag_assignments.c.base_tag_id == PROSE_TAG)
                & (tag_assignments.c.object_type == "column")
                & tag_assignments.c.table_id.in_(table_ids)
            )
        )
    ).fetchall()
    return {(r.table_id, r.column_name) for r in rows}


async def prose_columns(conn: "Connection", rows: list[dict]) -> set[tuple[int, str]]:
    """The ``(table_id, column_name)`` of ``rows`` (each with its ``data_type``) that are prose."""
    table_ids = sorted({r["table_id"] for r in rows})
    if not table_ids:
        return set()
    tagged = await _tagged_prose(conn, table_ids)
    measured: dict[int, dict[str, int]] = {}
    out: set[tuple[int, str]] = set()
    for r in rows:
        key = (r["table_id"], r["column_name"])
        data_type = r.get("data_type")
        undeclared = (
            data_type is not None and is_text_type(data_type) and declared_length(data_type) is None
        )
        if undeclared and r["table_id"] not in measured:
            measured[r["table_id"]] = await _measured_max(conn, r["table_id"])
        longest = measured.get(r["table_id"], {}).get(r["column_name"])
        if is_prose(data_type, key in tagged, longest):
            out.add(key)
    return out


async def numeric_kinds(conn: "Connection") -> frozenset[str]:
    """The org's declared numeric code kinds (REQ-2147): its classification kinds of the numeric
    family, the only kinds an integer column is an identifier of (REQ-2281, amended 2026-12-02)."""
    from provisa.profiler.classifications import org_kinds_on

    return frozenset(k.id for k in (await org_kinds_on(conn)).values() if "numeric" in k.families)


async def known_kinds(conn: "Connection") -> list[dict[str, Any]]:
    """The identifier kinds an identifier grounding is chosen from (REQ-2281 amended 2026-12-02,
    REQ-2147): the org's classification kinds, the kinds whose rules the requirement states, and
    every kind an identifier grounding names; each with its label and whether it is a declared
    numeric code kind, by id."""
    from provisa.entities.normalize import IDENTIFIER_KIND_RULES
    from provisa.profiler.classifications import org_kinds_on

    out: dict[str, dict[str, Any]] = {
        k.id: {"id": k.id, "label": k.label, "numeric": "numeric" in k.families}
        for k in (await org_kinds_on(conn)).values()
    }
    named = (
        await conn.execute_core(
            select(entity_groundings.c.key_space)
            .where(entity_groundings.c.role == "identifier")
            .distinct()
        )
    ).fetchall()
    for kind in [*IDENTIFIER_KIND_RULES, *(r.key_space for r in named)]:
        if kind not in out:
            out[kind] = {"id": kind, "label": kind, "numeric": False}
    return [out[k] for k in sorted(out)]


def is_text(data_type: str | None) -> bool:
    """Whether a column of ``data_type`` holds text; a column of no known type does not."""
    return data_type is not None and is_text_type(data_type)


#: REQ-2281 (amended 2026-12-02): an identifier kind as the org names it: lowercase letters and
#: digits, words joined by single underscores.
KIND_FORM = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)*$")


def _attribute(row: dict) -> dict[str, Any]:
    return {"role": "attribute", "key_space": row["column_name"], "survivorship": "most_complete"}


def suggest(
    row: dict, kind: str | None, *, prose: bool = False, key_rank: int | None = None
) -> dict[str, Any]:
    """The role suggested for grounding ``row`` (a :func:`term_groundings` row) whose column a
    steward classified as identifier kind ``kind`` (None: none; for an integer column, only a
    declared numeric code kind, :func:`with_suggestions`). A prose column is an attribute, never a
    name or identifier (REQ-2281 amended 2026-12-01). A table's inferred key, ranked ``key_rank``
    (REQ-2141 amended 2026-12-02, "keys are inferred where a table declares none"), takes its
    rank's role: an id or uuid a surrogate, a key, code, number or reference an identifier unless
    it is an integer counter, a name a name. Otherwise the column's name speaks when its keys and
    classification do not (REQ-2281 amended 2026-12-01, "every name-like column of a class grounds
    to the class term, told apart by role"): a text code is an identifier (its kind left for the
    steward to name), an integer id or key a surrogate, a name, label or title a name, a nickname
    or a description an attribute. An integer column is never suggested a name or an identifier
    of no kind (REQ-2281 amended 2026-12-02). A surrogate has no key space (REQ-2281 amended
    2026-12-02)."""
    if prose:
        return _attribute(row)
    data_type = row.get("data_type")
    integer = is_integer_type(data_type)
    if key_rank is not None:
        return {"role": key_role(key_rank, integer=integer), "key_space": None}
    if _unique(row):
        return {"role": "surrogate", "key_space": None}
    if kind is not None:
        return {"role": "identifier", "key_space": kind}
    by_name = name_role(row["column_name"])
    if by_name == "identifier" and not integer:
        return {"role": "identifier", "key_space": None}
    if by_name == "surrogate" and integer:
        return {"role": "surrogate", "key_space": None}
    if by_name == "attribute":
        return _attribute(row)
    if is_text(data_type):
        return {"role": "name", "key_space": None}
    return _attribute(row)


def _rank_of(key: "tuple[str, int] | None", column: str) -> int | None:
    return key[1] if key is not None and key[0] == column else None


async def with_suggestions(conn: "Connection", rows: list[dict]) -> list[dict]:
    table_ids = sorted({r["table_id"] for r in rows})
    kinds = await accepted_kinds(conn, table_ids)
    numeric = await numeric_kinds(conn)
    prose = await prose_columns(conn, rows)
    keys = {t: await inferred_key(conn, t) for t in table_ids}

    def kind(r: dict) -> str | None:
        found = kinds.get((r["table_id"], r["column_name"]))
        if found is not None and is_integer_type(r.get("data_type")) and found not in numeric:
            return None
        return found

    return [
        {
            **r,
            "suggested": suggest(
                r,
                kind(r),
                prose=(r["table_id"], r["column_name"]) in prose,
                key_rank=_rank_of(keys[r["table_id"]], r["column_name"]),
            ),
        }
        for r in rows
    ]


# -- relationships between groundings (REQ-2281, amended 2026-12-02) -----------------------------


async def _column_relationships(conn: "Connection", kind: RelationKind) -> list[dict]:
    """The relationships in service of ``kind`` that join one column to another directly (no
    function target, no junction)."""
    from provisa.core.repositories.relationship_kind import relationships_of_kind

    return [
        r
        for r in await relationships_of_kind(conn, kind)
        if r["target_table_id"] is not None
        and r["target_column"] is not None
        and r["via_table_id"] is None
    ]


async def surrogate_spaces(conn: "Connection", rows: list[dict]) -> dict[tuple[int, str], str]:
    """For each surrogate grounding of ``rows`` (one entity's groundings), the space its values
    are compared in, ``<table>.<column>``: the least of the surrogate groundings of ``rows`` its
    column reaches through identity relationships, so values equal across them denote the same
    row and merge. A surrogate reaching none through an identity relationship is in its own
    column's space and identifies rows of its own table only. An association never joins two
    spaces."""
    own = {
        (r["table_id"], r["column_name"]): f"{r['table_name']}.{r['column_name']}"
        for r in rows
        if r["role"] == "surrogate"
    }
    if not own:
        return {}
    parent: dict[tuple[int, str], tuple[int, str]] = {}

    def root(c: tuple[int, str]) -> tuple[int, str]:
        while c in parent:
            c = parent[c]
        return c

    for rel in await _column_relationships(conn, RelationKind.identity):
        a = root((rel["source_table_id"], rel["source_column"]))
        b = root((rel["target_table_id"], rel["target_column"]))
        if a != b:
            parent[max(a, b)] = min(a, b)
    least: dict[tuple[int, str], str] = {}
    for column, space in own.items():
        r = root(column)
        if r not in least or space < least[r]:
            least[r] = space
    return {column: least[root(column)] for column in own}


async def foreign_keys(conn: "Connection", rows: list[dict]) -> dict[tuple[int, str], dict]:
    """The groundings of ``rows`` (one entity's groundings) whose column references another of
    them through an association relationship: a foreign key, which references the entity's hub
    row through that relationship rather than being a source. Each with the relationship and the
    column it references."""
    grounded = {(r["table_id"], r["column_name"]): r for r in rows}
    out: dict[tuple[int, str], dict] = {}
    for rel in await _column_relationships(conn, RelationKind.association):
        source = (rel["source_table_id"], rel["source_column"])
        target = (rel["target_table_id"], rel["target_column"])
        if source == target or source in out or source not in grounded or target not in grounded:
            continue
        referenced = grounded[target]
        out[source] = {
            "relationship": rel["id"],
            "table_name": referenced["table_name"],
            "column_name": referenced["column_name"],
        }
    return out


async def entity_sources(conn: "Connection", name: str | None = None) -> list[dict]:
    """Every confirmed grounding feeding an entity in service (entity ``name``, or every one):
    its entity, the term it grounds, its table's id, registered name, source, schema and domain,
    the column that dates its rows, its column and its role, key space (an identifier's kind, a
    surrogate's space from :func:`surrogate_spaces`, an attribute's name) and attribute rule. A
    foreign key (:func:`foreign_keys`) is no source."""
    stmt = select(entities.c.name, entities.c.term_id).where(entities.c.retired.is_(False))
    if name is not None:
        stmt = stmt.where(entities.c.name == name)
    out: list[dict] = []
    for e in (await conn.execute_core(stmt.order_by(entities.c.name))).fetchall():
        rows = await term_groundings(conn, await kind_of_closure(conn, e.term_id))
        fks = await foreign_keys(conn, rows)
        confirmed = [
            g
            for g in rows
            if g["role"] is not None and (g["table_id"], g["column_name"]) not in fks
        ]
        spaces = await surrogate_spaces(conn, confirmed)
        for g in confirmed:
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
                    # A surrogate's space is derived from the relationships between its column
                    # and the entity's other surrogates, never stored (REQ-2281 2026-12-02).
                    "key_space": (
                        spaces[(g["table_id"], g["column_name"])]
                        if g["role"] == "surrogate"
                        else g["key_space"]
                    ),
                    "survivorship": g["survivorship"],
                    "separator": g["separator"],
                    "text_array": g["text_array"],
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


def check_role(
    role: str, key_space: str | None, survivorship: str | None, separator: str | None = None
) -> None:
    """Refuse a role, key space, attribute rule and separator that do not fit together, by name:
    a name, a surrogate and an alias have no key space (REQ-2281, amended 2026-12-02 and
    2026-12-03), an identifier names its kind in :data:`KIND_FORM` and an attribute its name, and
    only an alias states a separator, never an empty one."""
    if role not in ROLES:
        raise EntityRefused(
            f"Role {role!r} is not one of {', '.join(ROLES)}", "entity.bad_role", role=role
        )
    if role == "identifier" and key_space is None:
        raise EntityRefused(
            "An identifier names its kind; one with no kind is refused",
            "entity.identifier_without_kind",
            role=role,
        )
    if (role in ("name", "surrogate", "alias")) != (key_space is None):
        raise EntityRefused(
            "A name, a surrogate and an alias have no key space; an identifier names its kind "
            "and an attribute its name",
            "entity.bad_key_space",
            role=role,
        )
    if role == "identifier" and not KIND_FORM.match(key_space or ""):
        raise EntityRefused(
            f"Identifier kind {key_space!r} is not a kind name: lowercase letters and digits, "
            "words joined by underscores",
            "entity.bad_identifier_kind",
            kind=key_space,
        )
    if (role == "attribute") != (survivorship is not None):
        raise EntityRefused(
            "An attribute, and only an attribute, names the survivorship rule that chooses it",
            "entity.bad_attribute_rule",
            role=role,
        )
    if separator is not None and role != "alias":
        raise EntityRefused(
            "Only an alias column states a separator",
            "entity.separator_without_alias",
            role=role,
        )
    if separator == "":
        raise EntityRefused(
            "A separator is the text an alias column's values are split on; an empty one splits "
            "nothing",
            "entity.empty_separator",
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
    separator: str | None = None,
    by: str | None,
) -> int:
    """Confirm the role of the column's grounding. Refused by name when the column is grounded to
    no term, is a foreign key of an entity the term feeds (:func:`foreign_keys`), or does not take
    the role by its type (:func:`refuse_by_type`), or an identifier's kind has no rules in an
    entity the term feeds. Returns the term the column grounds."""
    term_id = await _grounded_term(conn, table_id, column_name)
    if term_id is None:
        raise EntityRefused(
            f"Column {column_name!r} of table {table_id} is grounded to no term",
            "entity.not_grounded",
            tableId=table_id,
            column=column_name,
        )
    check_role(role, key_space, survivorship, separator)
    await refuse_foreign_key(conn, table_id, column_name, term_id)
    await refuse_by_type(conn, table_id, column_name, role, key_space)
    if role == "alias":
        await refuse_alias_type(conn, table_id, column_name, separator)
    if role in MATCHED_ROLES:
        await refuse_prose(conn, table_id, column_name, role)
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
            "separator": separator,
            "confirmed_by": by,
            "confirmed_at": _now(),
        },
        index_elements=["table_id", "column_name"],
        update_columns=[
            "term_id",
            "role",
            "key_space",
            "survivorship",
            "separator",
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


async def _data_type(conn: "Connection", table_id: int, column_name: str) -> str | None:
    row = (
        await conn.execute_core(
            select(table_columns.c.data_type).where(
                (table_columns.c.table_id == table_id)
                & (table_columns.c.column_name == column_name)
            )
        )
    ).fetchone()
    return None if row is None else row.data_type


async def refuse_by_type(
    conn: "Connection", table_id: int, column_name: str, role: str, kind: str | None
) -> None:
    """Refuse, naming the column, a role an integer column does not take (REQ-2281 amended
    2026-12-02): an integer column is a surrogate or an attribute, and an identifier only of a
    declared numeric code kind (:func:`numeric_kinds`); never a name."""
    if role not in MATCHED_ROLES:
        return
    data_type = await _data_type(conn, table_id, column_name)
    if not is_integer_type(data_type):
        return
    if role == "name":
        raise EntityRefused(
            f"Column {column_name!r} is an integer column, so it cannot be a name grounding; it "
            "may be a surrogate or an attribute",
            "entity.integer_name",
            column=column_name,
        )
    if kind not in await numeric_kinds(conn):
        raise EntityRefused(
            f"Column {column_name!r} is an integer column, so it is an identifier only of a "
            f"declared numeric code kind, and {kind!r} is not one",
            "entity.integer_identifier_kind",
            column=column_name,
            kind=kind,
        )


async def refuse_alias_type(
    conn: "Connection", table_id: int, column_name: str, separator: str | None
) -> None:
    """Refuse, naming the column, an alias role on a column that holds neither text nor arrays of
    text, and a separator on an array column, whose elements are its aliases already (REQ-2281,
    amended 2026-12-03)."""
    row = (
        await conn.execute_core(
            select(
                table_columns.c.data_type, table_columns.c.array_depth, table_columns.c.element_type
            ).where(
                (table_columns.c.table_id == table_id)
                & (table_columns.c.column_name == column_name)
            )
        )
    ).fetchone()
    column = {} if row is None else dict(row._mapping)
    if is_text_array(column):
        if separator is not None:
            raise EntityRefused(
                f"Column {column_name!r} holds arrays of text, read one alias per element; it "
                "states no separator",
                "entity.separator_on_array",
                column=column_name,
            )
        return
    if not is_text(column.get("data_type")):
        raise EntityRefused(
            f"Column {column_name!r} holds neither text nor arrays of text, so it cannot be an "
            "alias grounding",
            "entity.alias_not_text",
            column=column_name,
        )


async def _sharing_terms(conn: "Connection", term_id: int) -> list[int]:
    """Every term whose groundings are sources of an entity ``term_id``'s groundings feed: the
    kind-of closure of ``term_id`` and of every term it is a kind of, transitively."""
    edges = (
        await conn.execute_core(
            select(glossary_term_edges.c.from_term_id, glossary_term_edges.c.to_term_id).where(
                glossary_term_edges.c.rel_type == "KIND_OF"
            )
        )
    ).fetchall()
    broader: dict[int, list[int]] = {}
    for e in edges:
        broader.setdefault(e.from_term_id, []).append(e.to_term_id)
    roots = [term_id]
    i = 0
    while i < len(roots):
        for b in broader.get(roots[i], ()):
            if b not in roots:
                roots.append(b)
        i += 1
    out: list[int] = []
    for r in roots:
        for t in await kind_of_closure(conn, r):
            if t not in out:
                out.append(t)
    return out


async def refuse_foreign_key(
    conn: "Connection", table_id: int, column_name: str, term_id: int
) -> None:
    """Refuse, naming the column and its relationship, a role on a foreign key (REQ-2281 amended
    2026-12-02: "a foreign-key column is shown as referencing its entity through its relationship
    rather than set as a role")."""
    rows = await term_groundings(conn, await _sharing_terms(conn, term_id))
    fk = (await foreign_keys(conn, rows)).get((table_id, column_name))
    if fk is not None:
        raise EntityRefused(
            f"Column {column_name!r} references {fk['table_name']}.{fk['column_name']} through "
            f"relationship {fk['relationship']!r}, so it references the entity rather than "
            "taking a role",
            "entity.foreign_key",
            column=column_name,
            relationship=fk["relationship"],
        )


async def refuse_prose(conn: "Connection", table_id: int, column_name: str, role: str) -> None:
    """Refuse, naming the column, a name or identifier role on a prose column (REQ-2281 amended
    2026-12-01: "never a name or identifier grounding, whether ... confirmed by hand")."""
    data_type = await _data_type(conn, table_id, column_name)
    found = await prose_columns(
        conn, [{"table_id": table_id, "column_name": column_name, "data_type": data_type}]
    )
    if found:
        raise EntityRefused(
            f"Column {column_name!r} is prose (tagged {PROSE_TAG} or longer than "
            f"{PROSE_LENGTH} characters), so it cannot be a {role} grounding; it may be an "
            "attribute",
            "entity.prose_not_name",
            column=column_name,
            role=role,
        )


async def _matched(conn: "Connection", term_id: int) -> list[dict]:
    """The term's text groundings: a name or identifier whose column is text (REQ-2281 amended
    2026-12-02)."""
    return [
        g
        for g in await term_groundings(conn, [term_id])
        if g["role"] in MATCHED_ROLES and is_text(g["data_type"])
    ]


async def term_name(conn: "Connection", term_id: int) -> str:
    """The name of term ``term_id``, which an entity of it takes."""
    name = (
        await conn.execute_core(select(glossary_terms.c.name).where(glossary_terms.c.id == term_id))
    ).scalar()
    assert name is not None  # a grounding's or an entity's term exists (FK)
    return name


async def refuse_without_name_or_identifier(conn: "Connection", term_id: int) -> None:
    """A term becomes an entity only once it has a text grounding: a name or an identifier whose
    column is text (REQ-2281 amended 2026-12-02)."""
    if await _matched(conn, term_id):
        return
    name = (
        await conn.execute_core(select(glossary_terms.c.name).where(glossary_terms.c.id == term_id))
    ).scalar()
    raise EntityRefused(
        f"Term {name!r} has no text grounding -- a name or an identifier whose column is text -- "
        "so it cannot be an entity",
        "entity.term_without_name_or_identifier",
        term=name,
    )


async def refuse_last_role_change(
    conn: "Connection", table_id: int, column_name: str, term_id: int, *, new_role: str | None
) -> None:
    """Refuse, naming the entity, a change that leaves an entity's term with no text grounding:
    this column's grounding is its last one and it would leave that role (``new_role`` None: the
    grounding or its role is removed)."""
    entity = await entity_of_term(conn, term_id)
    if entity is None or new_role in MATCHED_ROLES:
        return
    matched = await _matched(conn, term_id)
    if [(g["table_id"], g["column_name"]) for g in matched] != [(table_id, column_name)]:
        return
    raise EntityRefused(
        f"Column {column_name!r} is the last text grounding of entity {entity!r}",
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
