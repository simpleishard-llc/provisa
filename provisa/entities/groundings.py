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
  (with its kind), alias or authoritative key.
* REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): no grounding is an attribute. An
  entity's attributes come from its term: the attribute columns of each Class its kind-of closure
  holds (:func:`entity_attributes`, :func:`provisa.core.class_attributes.class_attribute_columns`),
  none for a Property or a Concept, each chosen by its own survivorship rule (most complete unless
  a steward chose another, ``entities.attribute_survivorship``). A grounding stored with the
  attribute role before the amendment is read as unconfirmed, and confirming it is refused by
  name.
* REQ-2281 (amended 2026-12-02, supersedes the surrogate grounding role): there is no surrogate
  role. Each row is located by its table's key, declared or inferred (REQ-2141,
  :func:`table_keys`); a table with no key is unresolvable (:func:`unresolvable_tables`, reported
  on Context Health). A row with no name or identifier of its own reaches a hub row only through
  relationships: an identity relationship a steward confirmed merges the rows it joins
  (:func:`row_locators`), one only suggested proposes those merges as scored candidates
  (:func:`suggested_locators`, REQ-2281 amended 2026-12-01), and a
  hierarchical or related relationship makes the referencing row reference the hub row
  (:func:`foreign_keys`) and yields an entity edge (:mod:`provisa.entities.edge_derivation`). Integer key columns are never groundings.
  A grounding stored with the retired role before the amendment is read as unconfirmed, so it
  feeds no build (V1: no migration rewrites it), and confirming the role is refused by name.
* The role is suggested from the column: a column classified as an identifier kind an identifier,
  other text a name (a unique text name too); anything else is suggested nothing.
* REQ-2281 (amended 2026-12-02): an integer column is an identifier only of a named kind the org
  declares numeric (a classification kind of the numeric family); it is never a name. An
  identifier names its kind, normalized (lowercase, underscores).
* REQ-2281 (amended 2026-12-04, AN ENTITY OWNS ITS PROPERTIES): a Property term grounded on a
  column of a table the entity's Class grounds, or of a reference table related to those (by an
  identity relationship or a shared identifier key space), is a source of the entity without being
  a kind of it (:func:`owned_groundings`).
* Grounding a column to an entity's term, and confirming its role, needs the right to create
  relationships in the column's domain (:data:`GROUNDING_RIGHT`), or an ordinary request to that
  domain's stewards (:data:`REQUEST_TYPE`).
* A term becomes an entity only with a text grounding -- a name or identifier whose column is
  text -- and the last one cannot be removed while it is an entity: each refusal names the term or
  the entity.
* REQ-2281 (amended 2026-12-16): a library documents or sections table holds no instances of a
  term. A grounding on one is no source: it takes no role, is not listed, and feeds no entity's
  canonical record (:func:`library_tables`); a term grounded only on them is refused Make entity
  by name (:func:`refuse_library_grounding_only`).
"""

# Requirements: REQ-2281

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, select

from provisa.core.column_lineage import hubs_read
from provisa.core.schema_org import (
    entities,
    entity_groundings,
    glossary_term_edges,
    glossary_term_refs,
    glossary_terms,
    profiler_classifications,
    registered_tables,
    relationship_candidates,
    table_columns,
    tag_assignments,
)
from provisa.compiler.sql_types import is_integer_type, is_value_kind_type
from provisa.core.ir_arrays import ARRAY_SUFFIX, column_array_type
from provisa.core.glossary import key_role, name_role
from provisa.core.models import EDGE_KINDS, RelationKind
from provisa.core.repositories.computed_column import ComputedRead, computed_reads
from provisa.core.repositories.glossary import inferred_key, table_key
from provisa.core.parameters import parameter_name
from provisa.entities.model import (
    ATTRIBUTE_ROLE,
    KEY_ROLE,
    LOCATOR_ROLE,
    MATCHED_ROLES,
    RETIRED_ROLE,
    ROLES,
    SUPERSEDED_ROLES,
    WITHDRAWN_ROLE,
    EntityRefused,
)
from provisa.entities.reading import in_one_reading, once
from provisa.security.masking import is_text_type
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from collections.abc import Iterable

    from provisa.core.database import Connection

#: The right that grounds a column to an entity's term and confirms its role, in the column's
#: own domain.
GROUNDING_RIGHT = Capability.CREATE_RELATIONSHIP.value
#: The request type raised by someone without :data:`GROUNDING_RIGHT` there.
REQUEST_TYPE = "entity_grounding"

#: The entities' hubs a table's columns trace to, and a table's key, each asked once per reading of
#: the model (``reading.one_reading``).
_hubs_read = once(hubs_read)
_table_key = once(table_key)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# -- the terms an entity spans -------------------------------------------------------------------


@once
async def _narrower_terms(conn: "Connection") -> dict[int, list[int]]:
    """Each term's directly narrower ones (an edge ``(a, b, KIND_OF)`` says a is a kind of b)."""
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
    return narrower


@once
async def kind_of_closure(conn: "Connection", term_id: int) -> list[int]:
    """``term_id`` and every term that is a kind of it, transitively, in the order they are
    reached."""
    narrower = await _narrower_terms(conn)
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
    or a broader one, and those owning a grounding of it as a property (:func:`owned_groundings`)."""
    rows = (
        await conn.execute_core(
            select(entities.c.name, entities.c.term_id).where(entities.c.retired.is_(False))
        )
    ).fetchall()
    return sorted([r.name for r in rows if term_id in await entity_span(conn, r.term_id)])


@once
async def _other_entity_terms(conn: "Connection", term_id: int) -> set[int]:
    """The kind-of closures of every entity in service but the one of ``term_id``."""
    rows = (
        await conn.execute_core(
            select(entities.c.term_id).where(
                entities.c.retired.is_(False) & (entities.c.term_id != term_id)
            )
        )
    ).fetchall()
    out: set[int] = set()
    for r in rows:
        out |= set(await kind_of_closure(conn, r.term_id))
    return out


@once
@in_one_reading
async def owned_groundings(conn: "Connection", term_id: int) -> list[dict]:
    """REQ-2281 (amended 2026-12-04, AN ENTITY OWNS ITS PROPERTIES): the groundings of the entity
    of ``term_id`` beyond its kind-of closure's, each a :func:`term_groundings` row (``role`` None
    while unconfirmed). A Property term (one grounding no table, REQ-2141) is not modelled as a
    kind of the entity; its grounding is the entity's on:

    * a table the entity's Class grounds (a table whose class term is in the closure);
    * a reference table related to those: one whose class term is no entity's (nor a kind of one),
      joined to one of them by an identity relationship, or holding a confirmed identifier
      grounding in a key space an identifier grounding of the entity holds (its closure's or on
      its own tables). On a reference table its own Class term's groundings (its key, its name)
      are the entity's too.

    A grounding of a term of another entity's closure is that entity's, never this one's. A table
    read from the hub of this entity, or of a kind of it, is neither kind of table, whatever its
    class term is: golden records adopted under the entity's own name are of its Class (REQ-2141),
    and are built from its sources (:func:`_own_hub_terms`)."""
    closure = set(await kind_of_closure(conn, term_id))
    others = await _other_entity_terms(conn, term_id) - closure
    classes = {
        r.id: r.class_term_id
        for r in (
            await conn.execute_core(
                select(registered_tables.c.id, registered_tables.c.class_term_id)
            )
        ).fetchall()
    }
    class_terms = {c for c in classes.values() if c is not None}
    own = {t for t, c in classes.items() if c in closure}
    own -= await _built_from(conn, own, closure)
    refs = (
        await conn.execute_core(
            select(
                glossary_term_refs.c.table_id,
                glossary_term_refs.c.column_name,
                glossary_term_refs.c.term_id,
            )
        )
    ).fetchall()

    def owned_ref(table_id: int, ref_term: int) -> bool:
        if ref_term in closure or ref_term in others:
            return False
        if table_id in own:
            return ref_term not in class_terms
        return ref_term not in class_terms or ref_term == classes.get(table_id)

    reference = {t for t, c in classes.items() if t not in own and c not in closure | others}
    pairs = {
        (r.table_id, r.column_name): r.term_id
        for r in refs
        if (r.table_id in own or r.table_id in reference) and owned_ref(r.table_id, r.term_id)
    }
    on_own = await _groundings_on(conn, pairs, own)
    key_spaces = {
        g["key_space"]
        for g in [*await term_groundings(conn, sorted(closure)), *on_own]
        if g["role"] == "identifier" and g["key_space"]
    }
    related: set[int] = set()
    for rel in await _column_relationships(conn, RelationKind.identity):
        ends = {rel["source_table_id"], rel["target_table_id"]}
        if ends & own:
            related |= ends & reference
    # A reference table is related by a key space only when the entity holds one: with none, only
    # the tables an identity relationship relates are read, not every reference table's
    # groundings (each traced for the hubs it reads, term_groundings), which a start paid for
    # every entity declared.
    if not key_spaces:
        related -= await _built_from(conn, related, closure)
        return on_own + await _groundings_on(conn, pairs, related)
    rows = await _groundings_on(conn, pairs, reference)
    related |= {
        g["table_id"] for g in rows if g["role"] == "identifier" and g["key_space"] in key_spaces
    }
    related -= await _built_from(conn, related, closure)
    return on_own + [g for g in rows if g["table_id"] in related]


async def _groundings_on(
    conn: "Connection", pairs: "dict[tuple[int, str], int]", tables: "set[int]"
) -> list[dict]:
    """The :func:`term_groundings` rows of the ``pairs`` (``(table, column)`` -> term) on
    ``tables``, in its order."""
    held = {k: v for k, v in pairs.items() if k[0] in tables}
    return [
        g
        for g in await term_groundings(conn, sorted(set(held.values())))
        if (g["table_id"], g["column_name"]) in held
    ]


@once
async def entity_span(conn: "Connection", term_id: int) -> list[int]:
    """The terms whose groundings feed the entity of ``term_id``: its kind-of closure, then the
    terms of its owned groundings (:func:`owned_groundings`)."""
    out = await kind_of_closure(conn, term_id)
    for g in await owned_groundings(conn, term_id):
        if g["term_id"] not in out:
            out.append(g["term_id"])
    return out


@once
async def entity_groundings_of(conn: "Connection", term_id: int) -> list[dict]:
    """Every grounding feeding the entity of ``term_id`` (``role`` None while unconfirmed): its
    kind-of closure's and its owned ones (:func:`owned_groundings`)."""
    rows = await term_groundings(conn, await kind_of_closure(conn, term_id))
    held = {(g["table_id"], g["column_name"]) for g in rows}
    return rows + [
        g
        for g in await owned_groundings(conn, term_id)
        if (g["table_id"], g["column_name"]) not in held
    ]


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
        # REQ-2248: a retired table keeps its refs, for its restore, and grounds nothing meanwhile.
        .where(glossary_term_refs.c.term_id.in_(term_ids), registered_tables.c.retired.is_(False))
        .order_by(registered_tables.c.domain_id, registered_tables.c.table_name)
    )


@once
async def term_groundings(conn: "Connection", term_ids: list[int]) -> list[dict]:
    """Every column grounding of ``term_ids`` on a table in service, with its table, its column's type and keys, and its
    confirmed role (``role`` None while unconfirmed)."""
    if not term_ids:
        return []
    rows = (await conn.execute_core(_grounding_select(term_ids))).fetchall()
    # REQ-2281 (amended 2026-12-08, 2026-12-09): a parameterized table is left out of entity
    # analysis entirely: its columns are no grounding any entity reads or lists.
    needing = await parameterized_tables(conn, sorted({r.table_id for r in rows}))
    # REQ-2281 (amended 2026-12-16): a library table holds no instances: its columns are no
    # grounding any entity reads or lists.
    library = await library_tables(conn, sorted({r.table_id for r in rows}))
    computed = await computed_reads(conn, {r.table_id for r in rows})
    own_hub = await _own_hub_terms(conn, {r.table_id for r in rows})
    return [
        _with_text_array(
            _withdrawn_unconfirmed(
                _without_retired_role(
                    _as_computed(dict(r._mapping), computed.get((r.table_id, r.column_name)))
                )
            )
        )
        for r in rows
        if r.table_id not in needing
        and r.table_id not in library
        and r.term_id not in own_hub.get(r.table_id, set())
    ]


def _as_computed(row: dict, computed: "ComputedRead | None") -> dict:
    """``row`` with ``formula``: for a computed column (REQ-2378) its expression over its table's
    stored columns, which a build reads its value by, and the type of that value; None for a
    stored column."""
    if computed is None:
        return {**row, "formula": None}
    return {
        **row,
        "data_type": computed.data_type,
        "formula": computed.expression,
    }


async def _built_from(conn: "Connection", table_ids: "set[int]", closure: "set[int]") -> set[int]:
    """Those of ``table_ids`` that read the hub of an entity whose term is in ``closure``."""
    return {t for t, terms in (await _own_hub_terms(conn, table_ids)).items() if terms & closure}


async def _own_hub_terms(conn: "Connection", table_ids: "set[int]") -> dict[int, set[int]]:
    """REQ-2141 (amended 2026-12-08, DERIVED BY LINEAGE): for each of ``table_ids`` whose columns
    trace by lineage to an entity's hub (:func:`provisa.core.column_lineage.hubs_read`), the terms
    of those entities. A hub is built from its entity's groundings, so a ref it carries is never
    evidence for its own entity."""
    out: dict[int, set[int]] = {}
    for table_id in sorted(table_ids):
        names = await _hubs_read(conn, table_id)
        if names:
            out[table_id] = set(
                (
                    await conn.execute_core(
                        select(entities.c.term_id).where(entities.c.name.in_(sorted(names)))
                    )
                ).scalars()
            )
    return out


def _withdrawn_unconfirmed(row: dict) -> dict:
    """REQ-2281 (amended 2026-12-08, NOT A SOURCE IS KEPT): ``row`` with ``withdrawn``, whether a
    person set its column Not a source (:data:`WITHDRAWN_ROLE`). A withdrawn grounding has no
    role, so it is no source; :func:`entity_attributes` and :func:`entity_sources` also keep it
    out as an attribute or a locator."""
    if row["role"] != WITHDRAWN_ROLE:
        return {**row, "withdrawn": False}
    return {**row, "role": None, "key_space": None, "survivorship": None, "withdrawn": True}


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


def _without_retired_role(row: dict) -> dict:
    """REQ-2281 (amended 2026-12-02, supersedes the surrogate grounding role; amended 2026-12-07,
    ATTRIBUTES FROM THE TERM, supersedes the attribute role): a grounding stored with a superseded
    role before its amendment stays in the store (V1 adds no migration) and is read as
    unconfirmed: no role, so it is no source and no build reads it."""
    if row["role"] not in SUPERSEDED_ROLES:
        return row
    return {**row, "role": None, "key_space": None, "survivorship": None}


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


def _value_kind_column(column_name: str, data_type: str | None) -> bool:
    """REQ-2281 (amended 2026-12-05): whether a column is a value kind -- never a name or alias.
    True when its data type is a date, time, timestamp, interval, numeric, decimal, float, double,
    real or money type, or when its name reads as a value-kind suffix (*_at, *_on, *_date,
    *_time, amount, count, quantity, total, price, timestamp) via :func:`name_role`.  Integer
    columns are excluded: they are handled by the separate integer path."""
    if is_integer_type(data_type):
        return False
    if is_value_kind_type(data_type):
        return True
    return name_role(column_name) == "attribute" and data_type is not None and is_text(data_type)


def suggest(
    row: dict,
    kind: str | None,
    *,
    prose: bool = False,
    key_rank: int | None = None,
    key: bool = False,
    attribute: bool = False,
) -> dict[str, Any] | None:
    """The role suggested for grounding ``row`` (a :func:`term_groundings` row) whose column a
    steward classified as identifier kind ``kind`` (None: none; for an integer column, only a
    declared numeric code kind, :func:`with_suggestions`); None where the column suggests no role.
    No column is suggested an attribute: an entity's attributes come from its term (REQ-2281
    amended 2026-12-07, ATTRIBUTES FROM THE TERM). A prose column is suggested nothing, never a
    name or identifier (REQ-2281 amended 2026-12-01). An
    integer column that is its table's key (``key``: declared or inferred), or unique, or named an
    id or key, is suggested nothing: it only locates its table's rows (REQ-2281 amended
    2026-12-02, "integer key columns are never groundings"). A table's inferred key, ranked
    ``key_rank`` (REQ-2141 amended 2026-12-02), takes its rank's role where it has one: a key,
    code, number or reference an identifier, a name a name. Otherwise the column's
    classification, then its name speaks (REQ-2281 amended 2026-12-01): a text code is an
    identifier (its kind left for the steward to name), a name, label or title a name, a nickname
    or a description nothing, and other text a name -- a unique text name included, since
    uniqueness makes a column no surrogate (there is none, amended 2026-12-02).  A value-kind
    column -- one typed as date, time, timestamp, interval, numeric, decimal, float, double, real
    or money, or whose name reads as a value-kind suffix (*_at, *_on, *_date, *_time, amount,
    count, quantity, total, price) -- is suggested nothing, never a name (REQ-2281 amended
    2026-12-05). A text column the entity's Classes hold as an attribute (``attribute``) is
    suggested a name only where its name says so: Attribute is its default (REQ-2281 amended
    2026-12-27)."""
    if prose:
        return None
    data_type = row.get("data_type")
    integer = is_integer_type(data_type)
    if integer and (key or _unique(row) or _key_named(row["column_name"])):
        return None
    if key_rank is not None:
        role = key_role(key_rank, integer=integer)
        return None if role is None else {"role": role, "key_space": None}
    if kind is not None:
        return {"role": "identifier", "key_space": kind}
    by_name = name_role(row["column_name"])
    if by_name == "identifier" and not integer:
        return {"role": "identifier", "key_space": None}
    if by_name == "attribute":
        return None
    # REQ-2281 (amended 2026-12-05): a value-kind data type is never a name.
    if is_value_kind_type(data_type):
        return None
    if is_text(data_type) and (by_name == "name" or not attribute):
        return {"role": "name", "key_space": None}
    return None


def _key_named(column: str) -> bool:
    """Whether ``column`` is named as a key: it ends in a ranked key word naming a row locator
    (an id or uuid, :func:`provisa.core.glossary.key_word`), or in identifier, index or
    reference."""
    from provisa.core.glossary import key_word

    found = key_word(column)
    if found is not None and key_role(found.rank, integer=False) is None:
        return True
    return column.lower().rsplit("_", 1)[-1] in ("identifier", "index", "reference")


def _rank_of(key: "tuple[str, int] | None", column: str) -> int | None:
    return key[1] if key is not None and key[0] == column else None


async def table_keys(conn: "Connection", table_ids: list[int]) -> dict[int, tuple[str, ...]]:
    """Each table's key columns, sorted: its declared primary key, else its inferred key
    (REQ-2141); empty for a table with neither. REQ-2281 (amended 2026-12-02): what locates an
    entity source's rows."""
    return {t: tuple(sorted(await _table_key(conn, t))) for t in table_ids}


async def with_suggestions(
    conn: "Connection", rows: list[dict], attributes: "set[tuple[int, str]] | None" = None
) -> list[dict]:
    """``rows`` with each one's suggested role. ``attributes`` are the columns the listed entity's
    Classes hold as attributes (:func:`attribute_columns`), whose default is Attribute."""
    table_ids = sorted({r["table_id"] for r in rows})
    kinds = await accepted_kinds(conn, table_ids)
    numeric = await numeric_kinds(conn)
    prose = await prose_columns(conn, rows)
    inferred = {t: await inferred_key(conn, t) for t in table_ids}
    keys = await table_keys(conn, table_ids)

    def kind(r: dict) -> str | None:
        found = kinds.get((r["table_id"], r["column_name"]))
        if found is not None and is_integer_type(r.get("data_type")) and found not in numeric:
            return None
        return found

    return [
        {
            **r,
            "key": r["column_name"] in keys[r["table_id"]],
            # REQ-2281 (amended 2026-12-05): value-kind columns never take name or alias.
            "value_kind": _value_kind_column(r["column_name"], r.get("data_type")),
            "suggested": suggest(
                r,
                kind(r),
                prose=(r["table_id"], r["column_name"]) in prose,
                key_rank=_rank_of(inferred[r["table_id"]], r["column_name"]),
                key=r["column_name"] in keys[r["table_id"]],
                attribute=(r["table_id"], r["column_name"]) in (attributes or ()),
            ),
        }
        for r in rows
    ]


# -- relationships between groundings (REQ-2281, amended 2026-12-02) -----------------------------


@once
async def _column_relationships(conn: "Connection", *kinds: RelationKind) -> list[dict]:
    """The relationships in service of one of ``kinds`` that join one column to another directly
    (no function target, no junction)."""
    from provisa.core.repositories.relationship_kind import relationships_of_kind

    return [
        r
        for r in await relationships_of_kind(conn, *kinds)
        if r["target_table_id"] is not None
        and r["target_column"] is not None
        and r["via_table_id"] is None
    ]


async def row_locators(
    conn: "Connection", rows: list[dict]
) -> dict[int, tuple[tuple[str, str], ...]]:
    """REQ-2281 (amended 2026-12-02): for each table of ``rows`` (one entity's source groundings),
    the columns through which a confirmed identity relationship joins its rows to another source
    table's (one only suggested merges nothing: :func:`suggested_locators`), each with the space its values are compared in, ``<table>.<column>``: the least source column
    its column reaches through identity relationships. Rows holding equal values in one space are
    one entity and merge. An association never joins two spaces, and a table no identity
    relationship joins to another source table has none."""
    tables = {r["table_id"]: r["table_name"] for r in rows}
    if len(tables) < 2:
        return {}
    parent: dict[tuple[int, str], tuple[int, str]] = {}

    def root(c: tuple[int, str]) -> tuple[int, str]:
        while c in parent:
            c = parent[c]
        return c

    joined: set[tuple[int, str]] = set()
    for rel in await _column_relationships(conn, RelationKind.identity):
        if not rel["relation_kind_confirmed"]:
            continue
        a_col = (rel["source_table_id"], rel["source_column"])
        b_col = (rel["target_table_id"], rel["target_column"])
        for c in (a_col, b_col):
            if c[0] in tables:
                joined.add(c)
        a, b = root(a_col), root(b_col)
        if a != b:
            parent[max(a, b)] = min(a, b)
    components: dict[tuple[int, str], list[tuple[int, str]]] = {}
    for c in joined:
        components.setdefault(root(c), []).append(c)
    out: dict[int, list[tuple[str, str]]] = {}
    for members in components.values():
        if len({t for t, _ in members}) < 2:
            continue
        space = min(f"{tables[t]}.{c}" for t, c in members)
        for t, c in members:
            out.setdefault(t, []).append((c, space))
    return {t: tuple(sorted(cs)) for t, cs in out.items()}


#: The confidence of a suggested identity whose relationship was declared (by a person, a
#: configuration or the database's foreign key) rather than proposed by discovery: the one
#: discovery gives a declared key (``provisa.discovery.collector``).
DECLARED_CONFIDENCE = 1.0


async def suggested_locators(
    conn: "Connection", rows: list[dict]
) -> dict[int, tuple[tuple[str, str, float], ...]]:
    """REQ-2281 (amended 2026-12-01): for each table of ``rows`` (one entity's source groundings),
    the columns an identity relationship no steward has confirmed joins to another column of them,
    each with the relationship's id (the space its values are compared in) and its suggestion's
    confidence: the one its accepted discovery candidate states, else
    :data:`DECLARED_CONFIDENCE`. The merges it proposes are scored candidates, never merges."""
    tables = {r["table_id"] for r in rows}
    suggested = [
        rel
        for rel in await _column_relationships(conn, RelationKind.identity)
        if not rel["relation_kind_confirmed"]
        and rel["source_table_id"] in tables
        and rel["target_table_id"] in tables
    ]
    if not suggested:
        return {}
    c = relationship_candidates.c
    stated = {
        frozenset(
            {(r.source_table_id, r.source_column), (r.target_table_id, r.target_column)}
        ): float(r.confidence)
        for r in (
            await conn.execute_core(
                select(
                    c.source_table_id,
                    c.source_column,
                    c.target_table_id,
                    c.target_column,
                    c.confidence,
                )
                .where(c.status == "accepted")
                .order_by(c.id)
            )
        ).fetchall()
    }
    out: dict[int, list[tuple[str, str, float]]] = {}
    for rel in suggested:
        ends = (
            (rel["source_table_id"], rel["source_column"]),
            (rel["target_table_id"], rel["target_column"]),
        )
        confidence = stated.get(frozenset(ends), DECLARED_CONFIDENCE)
        for table_id, column in ends:
            out.setdefault(table_id, []).append((column, rel["id"], confidence))
    return {t: tuple(sorted(cs)) for t, cs in out.items()}


def _junction_references(rel: dict) -> list[tuple[tuple[int, str], tuple[int, str]]]:
    """REQ-2281 (amended 2026-12-10): the columns of the junction table ``rel`` routes through, each
    with the column it references: ``via_source_column`` the relationship's source column, and
    ``via_target_column`` its target column. Each side is an ordered column list (REQ-1586), its
    columns paired positionally. Nothing for a relationship with no junction."""
    if rel["via_table_id"] is None:
        return []
    out: list[tuple[tuple[int, str], tuple[int, str]]] = []
    for via, table_id, columns in (
        (rel["via_source_column"], rel["source_table_id"], rel["source_column"]),
        (rel["via_target_column"], rel["target_table_id"], rel["target_column"]),
    ):
        if table_id is None or columns is None:
            # A side with no table column (a function target, REQ-2099) references no table.
            continue
        for v, c in zip(via.split(","), columns.split(","), strict=True):
            out.append(((rel["via_table_id"], v.strip()), (table_id, c.strip())))
    return out


async def foreign_keys(conn: "Connection", rows: list[dict]) -> dict[tuple[int, str], dict]:
    """The groundings of ``rows`` (one entity's groundings) whose column references, through a
    hierarchical or related relationship, a table another of them grounds -- its key (declared or
    inferred) or a grounded column: a foreign key, which references the entity's hub row through that
    relationship rather than being a source (REQ-2281 amended 2026-12-02). REQ-2281 (amended
    2026-12-10): a column of a junction table a relationship routes through (``via_source_column``
    or ``via_target_column``) is a foreign key to the table on its side. Each with the
    relationship and the column it references."""
    from provisa.core.repositories.relationship_kind import relationships_of_kind

    grounded = {(r["table_id"], r["column_name"]): r for r in rows}
    names = {r["table_id"]: r["table_name"] for r in rows}
    keys = await table_keys(conn, sorted(names))
    references: list[tuple[str, tuple[int, str], tuple[int, str]]] = [
        (
            rel["id"],
            (rel["source_table_id"], rel["source_column"]),
            (rel["target_table_id"], rel["target_column"]),
        )
        for rel in await _column_relationships(conn, *EDGE_KINDS)
    ]
    references.extend(
        (rel["id"], column, referenced)
        for rel in await relationships_of_kind(conn, *RelationKind)
        for column, referenced in _junction_references(rel)
    )
    out: dict[tuple[int, str], dict] = {}
    for rel_id, source, target in references:
        if source == target or source in out or source not in grounded:
            continue
        if target not in grounded and target[1] not in keys.get(target[0], ()):
            continue
        out[source] = {
            "relationship": rel_id,
            "table_id": target[0],
            "table_name": names[target[0]],
            "column_name": target[1],
        }
    return out


async def table_aliases(conn: "Connection", ids: "Iterable[int]") -> dict[int, str | None]:
    """The alias of each registered table of ``ids``, None where none is set."""
    rows = (
        await conn.execute_core(
            select(registered_tables.c.id, registered_tables.c.alias).where(
                registered_tables.c.id.in_(sorted(set(ids)))
            )
        )
    ).fetchall()
    return {r.id: r.alias for r in rows}


async def served_aliases(
    conn: "Connection", places: "Iterable[tuple[int, str]]"
) -> dict[tuple[int, str], dict[str, str | None]]:
    """The aliases SQL serves each ``(table_id, column_name)`` of ``places`` by, None where none is
    set: its table's (``alias``) and its own (``column_alias``). What a person is shown in place of
    the registered names, which stay what finds the table and the column."""
    wanted = set(places)
    ids = sorted({t for t, _ in wanted})
    tables = await table_aliases(conn, ids)
    columns = {
        (r.table_id, r.column_name): r.alias
        for r in (
            await conn.execute_core(
                select(
                    table_columns.c.table_id, table_columns.c.column_name, table_columns.c.alias
                ).where(table_columns.c.table_id.in_(ids))
            )
        ).fetchall()
    }
    # A grounding may outlive its column (term_groundings' outer join): it has no alias then.
    return {(t, c): {"alias": tables[t], "column_alias": columns.get((t, c))} for t, c in wanted}


@once
async def _confirmed(conn: "Connection", term_id: int) -> list[dict]:
    """The confirmed groundings feeding the entity of ``term_id``: its kind-of closure's and its
    owned ones (:func:`entity_groundings_of`), less the foreign keys."""
    rows = await entity_groundings_of(conn, term_id)
    fks = await foreign_keys(conn, rows)
    return [
        g for g in rows if g["role"] is not None and (g["table_id"], g["column_name"]) not in fks
    ]


def canonical_roles(kind: str) -> tuple[str, ...]:
    """The roles a canonical source of an entity of ``kind`` holds (REQ-2281): its authoritative
    key for a keyed one, a name or an identifier for a resolved one."""
    return (KEY_ROLE,) if kind == "keyed" else ("name", "identifier")


async def canonical_columns(conn: "Connection", term_id: int, kind: str) -> set[tuple[int, str]]:
    """The ``(table_id, column_name)`` that can be canonical sources of the entity of ``term_id``
    now: each confirmed in one of :func:`canonical_roles`."""
    roles = canonical_roles(kind)
    return {
        (g["table_id"], g["column_name"])
        for g in await _confirmed(conn, term_id)
        if g["role"] in roles
    }


@once
async def withdrawn_columns(conn: "Connection", term_id: int) -> set[tuple[int, str]]:
    """REQ-2281 (amended 2026-12-08, NOT A SOURCE IS KEPT): the ``(table_id, column_name)`` of
    each grounding of the entity of ``term_id`` (:func:`entity_groundings_of`) a person set Not a
    source. None is an attribute of the entity or feeds its build until a role is confirmed
    again."""
    return {
        (g["table_id"], g["column_name"])
        for g in await entity_groundings_of(conn, term_id)
        if g["withdrawn"]
    }


#: REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): the rule that chooses an attribute's
#: value where its entity's steward chose none -- "survivorship stays per attribute (most complete
#: by default, a steward may change it)".
DEFAULT_ATTRIBUTE_SURVIVORSHIP = "most_complete"


@in_one_reading
async def entity_attributes(conn: "Connection", term_id: int) -> list[dict]:
    """REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): the attributes of the entity of
    ``term_id``, never declared on it but derived from its term: the union of the attribute
    columns (:func:`provisa.core.class_attributes.class_attribute_columns`) of every Class of its
    kind-of closure, each once. An entity whose closure holds no Class (its term a Property or a
    Concept) has none. Each as its table (id, registered name, domain), column, data type, the
    term naming it (the Property grounded in the column, else the Class), its attribute name (``attribute``) and ``lookup``
    (None). With them, the columns of each table a lookup relationship joins to one of those
    Classes' tables (amended 2026-12-03, LOOKUP IS A KIND), of the column referencing it and with
    ``lookup`` set (:func:`provisa.entities.lookups.lookup_attributes`). A column that is one of the entity's own groundings (:func:`_confirmed`) is
    not also its attribute (amended 2026-12-07), nor is one a person set Not a source
    (:func:`withdrawn_columns`, amended 2026-12-08), nor one of a table built from the entity's own
    hub, such as its adopted golden records (:func:`_built_from`)."""
    from provisa.core.class_attributes import class_attribute_columns

    out: list[dict] = []
    held: set[tuple[int, str]] = {
        (g["table_id"], g["column_name"]) for g in await _confirmed(conn, term_id)
    } | await withdrawn_columns(conn, term_id)
    closure = await kind_of_closure(conn, term_id)
    found = [(t, a) for t in closure for a in await class_attribute_columns(conn, t)]
    tables = {a.table_id for _, a in found}
    # REQ-2281 (amended 2026-12-08, 2026-12-09): no attribute comes from a parameterized table.
    left_out = set(await parameterized_tables(conn, sorted(tables)))
    left_out |= await _built_from(conn, tables, set(closure))
    for t, a in found:
        if a.table_id in left_out or (a.table_id, a.column_name) in held:
            continue
        held.add((a.table_id, a.column_name))
        out.append(
            {
                "term_id": t if a.property_term_id is None else a.property_term_id,
                "table_id": a.table_id,
                "table_name": a.table_name,
                "domain_id": a.domain_id,
                "column_name": a.column_name,
                "data_type": a.data_type,
                "attribute": a.name,
                "lookup": None,
            }
        )
    return [*out, *await _lookup_attributes(conn, term_id)]


async def _lookup_attributes(conn: "Connection", term_id: int) -> list[dict]:
    """The attributes lookup relationships feed the entity of ``term_id``, less those through a
    column a person set Not a source or of a parameterized table, and those joined to a table built
    from the entity's own hub (:func:`_built_from`)."""
    from provisa.entities.lookups import lookup_attributes

    closure = await kind_of_closure(conn, term_id)
    defined = (
        await conn.execute_core(
            select(registered_tables.c.id, registered_tables.c.class_term_id).where(
                registered_tables.c.class_term_id.in_(closure),
                registered_tables.c.retired.is_(False),
            )
        )
    ).fetchall()
    built = await _built_from(conn, {r.id for r in defined}, set(closure))
    found = await lookup_attributes(
        conn, {r.id: r.class_term_id for r in defined if r.id not in built}
    )
    withdrawn = await withdrawn_columns(conn, term_id)
    needing = await parameterized_tables(conn, sorted({a["table_id"] for a in found}))
    return [
        a
        for a in found
        if a["table_id"] not in needing and (a["table_id"], a["column_name"]) not in withdrawn
    ]


async def _attribute_sources(
    conn: "Connection", term_id: int, chosen: dict[str, str]
) -> list[dict]:
    """The entity's attributes (:func:`entity_attributes`) as source rows: role ``attribute``,
    key space the attribute's name, the survivorship rule its steward chose (``chosen``, by
    attribute name), else :data:`DEFAULT_ATTRIBUTE_SURVIVORSHIP`, and its table's registration."""
    attributes = await entity_attributes(conn, term_id)
    if not attributes:
        return []
    tables = {
        r.id: r
        for r in (
            await conn.execute_core(
                select(
                    registered_tables.c.id,
                    registered_tables.c.source_id,
                    registered_tables.c.schema_name,
                    registered_tables.c.watermark_column,
                ).where(registered_tables.c.id.in_({a["table_id"] for a in attributes}))
            )
        ).fetchall()
    }
    return [
        {
            **a,
            "source_id": tables[a["table_id"]].source_id,
            "schema_name": tables[a["table_id"]].schema_name,
            "watermark_column": tables[a["table_id"]].watermark_column,
            "role": ATTRIBUTE_ROLE,
            "key_space": a["attribute"],
            "survivorship": chosen.get(a["attribute"], DEFAULT_ATTRIBUTE_SURVIVORSHIP),
            "separator": None,
            "text_array": False,
            "formula": None,
        }
        for a in attributes
    ]


async def _identity_sources(conn: "Connection", closure: set[int], held: set[int]) -> list[dict]:
    """REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): each table outside ``held`` (an
    entity's source tables, and each table this adds) whose column an identity relationship joins
    to a column of one of them, where that column holds a ref to a term of the entity's kind-of
    ``closure``: a foreign identifier of its Class, as billing's customer_id is the customer's,
    reached through IS_CUSTOMER. As a source row: role :data:`LOCATOR_ROLE`, the term its column
    holds, its table's registration. Its rows are located by the relationship alone
    (:func:`row_locators`; one only suggested makes them candidates,
    :func:`suggested_locators`) and observe no value of their own."""
    rels = await _column_relationships(conn, RelationKind.identity)
    held = set(held)
    joined: dict[tuple[int, str], int] = {}
    grew = True
    while grew:
        grew = False
        for rel in rels:
            for (t, col), other in (
                ((rel["source_table_id"], rel["source_column"]), rel["target_table_id"]),
                ((rel["target_table_id"], rel["target_column"]), rel["source_table_id"]),
            ):
                if other not in held or t in held:
                    continue
                term = await _grounded_term(conn, t, col)
                if term is None or term not in closure:
                    continue
                joined[(t, col)] = term
                held.add(t)
                grew = True
    if not joined:
        return []
    tables = {
        r.id: r
        for r in (
            await conn.execute_core(
                select(
                    registered_tables.c.id,
                    registered_tables.c.table_name,
                    registered_tables.c.domain_id,
                    registered_tables.c.source_id,
                    registered_tables.c.schema_name,
                    registered_tables.c.watermark_column,
                ).where(registered_tables.c.id.in_({t for t, _ in joined}))
            )
        ).fetchall()
    }
    out: list[dict] = []
    for (t, col), term in sorted(joined.items()):
        data_type = (
            await conn.execute_core(
                select(table_columns.c.data_type).where(
                    (table_columns.c.table_id == t) & (table_columns.c.column_name == col)
                )
            )
        ).scalar_one()
        out.append(
            {
                "term_id": term,
                "table_id": t,
                "table_name": tables[t].table_name,
                "domain_id": tables[t].domain_id,
                "source_id": tables[t].source_id,
                "schema_name": tables[t].schema_name,
                "watermark_column": tables[t].watermark_column,
                "column_name": col,
                "data_type": data_type,
                "role": LOCATOR_ROLE,
                "key_space": None,
                "survivorship": None,
                "separator": None,
                "text_array": False,
                "formula": None,
            }
        )
    return out


@once
@in_one_reading
async def entity_sources(conn: "Connection", name: str | None = None) -> list[dict]:
    """Every source feeding an entity in service (entity ``name``, or every one): each confirmed
    grounding and (REQ-2281 amended 2026-12-07, ATTRIBUTES FROM THE TERM) each attribute
    (:func:`entity_attributes`, role ``attribute``), and each table an identity relationship joins
    to them by a foreign identifier of its Class (:func:`_identity_sources`, role ``locator``).
    Each with its entity, the term it grounds (an
    attribute: the term naming it), its table's id, registered name, source, schema and domain,
    the column that dates its rows, its column and its role, key space (an identifier's kind, an
    attribute's name) and an attribute's survivorship rule, the lookup an attribute is read
    through (``lookup``, else None), its table's key columns
    (``key_columns``: what locates its rows) and the identity relationships' columns joining its
    rows to another source's (``locators``, :func:`row_locators`, and ``suggested``, those no
    steward has confirmed, :func:`suggested_locators`), and whether it grounds a
    Property the entity owns rather than a term of its kind-of closure (``owned``,
    :func:`owned_groundings`; never an attribute, which is no grounding). A foreign key
    (:func:`foreign_keys`) is no source, and neither is a source whose table has no key
    (:func:`unresolvable_tables`), nor a column a person set Not a source
    (:func:`withdrawn_columns`, amended 2026-12-08)."""
    stmt = select(entities.c.name, entities.c.term_id, entities.c.attribute_survivorship).where(
        entities.c.retired.is_(False)
    )
    if name is not None:
        stmt = stmt.where(entities.c.name == name)
    out: list[dict] = []
    for e in (await conn.execute_core(stmt.order_by(entities.c.name))).fetchall():
        confirmed = await _confirmed(conn, e.term_id)
        attributes = await _attribute_sources(conn, e.term_id, e.attribute_survivorship)
        closure = set(await kind_of_closure(conn, e.term_id))
        held = [*confirmed, *attributes]
        held += await _identity_sources(conn, closure, {g["table_id"] for g in held})
        withdrawn = await withdrawn_columns(conn, e.term_id)
        held = [g for g in held if (g["table_id"], g["column_name"]) not in withdrawn]
        ids = sorted({g["table_id"] for g in held})
        keys = await table_keys(conn, ids)
        # REQ-2281 (amended a2d88dfd65, 2026-12-09): a parameterized table is left out of entity
        # analysis; no build, refresh or scan reads it.
        needing = await parameterized_tables(conn, ids)
        # REQ-2281 (amended 2026-12-16): a library documents or sections table is never a source
        # of an entity's canonical record, whatever reaches it.
        library = await library_tables(conn, ids)
        # REQ-2281 (amended 2026-12-01): an entity's hub, values, link or edge view is built from
        # the entities' sources, so it is never one of them, whatever term it is a Class of.
        built = await entity_view_tables(conn, ids)
        keyed = [
            g
            for g in held
            if keys[g["table_id"]]
            and g["table_id"] not in needing
            and g["table_id"] not in library
            and g["table_id"] not in built
        ]
        locators = await row_locators(conn, keyed)
        suggested = await suggested_locators(conn, keyed)
        for g in keyed:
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
                    "separator": g["separator"],
                    "text_array": g["text_array"],
                    "lookup": g["lookup"] if g["role"] == ATTRIBUTE_ROLE else None,
                    # REQ-2378: the expression a computed column is read by, else None.
                    "formula": g["formula"],
                    "key_columns": keys[g["table_id"]],
                    "locators": locators.get(g["table_id"], ()),
                    "suggested": suggested.get(g["table_id"], ()),
                    # REQ-2281 (amended 2026-12-04): a Property the entity owns, not of its closure.
                    "owned": g["role"] not in (ATTRIBUTE_ROLE, LOCATOR_ROLE)
                    and g["term_id"] not in closure,
                }
            )
    return out


async def unresolvable_tables(conn: "Connection") -> list[dict]:
    """REQ-2281 (amended 2026-12-02): each table feeding an entity in service through a confirmed
    grounding whose rows cannot be located, since it has no key, declared or inferred: its
    entity, id, registered name and domain, and the grounded columns it holds. Context Health
    reports them as unresolvable; no build reads them."""
    stmt = select(entities.c.name, entities.c.term_id).where(entities.c.retired.is_(False))
    out: list[dict] = []
    for e in (await conn.execute_core(stmt.order_by(entities.c.name))).fetchall():
        confirmed = await _confirmed(conn, e.term_id)
        keys = await table_keys(conn, sorted({g["table_id"] for g in confirmed}))
        by_table: dict[int, list[dict]] = {}
        for g in confirmed:
            if not keys[g["table_id"]]:
                by_table.setdefault(g["table_id"], []).append(g)
        for table_id, gs in sorted(by_table.items()):
            out.append(
                {
                    "entity": e.name,
                    "table_id": table_id,
                    "table_name": gs[0]["table_name"],
                    "domain_id": gs[0]["domain_id"],
                    "columns": sorted(g["column_name"] for g in gs),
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


def check_role(role: str, key_space: str | None, separator: str | None = None) -> None:
    """Refuse a role, key space and separator that do not fit together, by name: the retired
    surrogate role (REQ-2281 amended 2026-12-02), the superseded attribute role (amended
    2026-12-07, ATTRIBUTES FROM THE TERM), a name, an alias or an authoritative key with a key
    space (amended 2026-12-03), an identifier with no kind or one not in :data:`KIND_FORM`, and a
    separator on any role but an alias, or an empty one."""
    if role == ATTRIBUTE_ROLE:
        raise EntityRefused(
            "No grounding is an attribute: an entity's attributes come from its term, the "
            "attribute columns of its Classes",
            "entity.attribute_role_superseded",
            role=role,
        )
    if role == RETIRED_ROLE:
        raise EntityRefused(
            "There is no surrogate role: a row is located by its table's key, and integer key "
            "columns are never groundings",
            "entity.no_surrogate",
            role=role,
        )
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
    if (role in ("name", "alias", KEY_ROLE)) != (key_space is None):
        raise EntityRefused(
            "A name, an alias and an authoritative key have no key space; an identifier names "
            "its kind",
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


async def _give_kind_rules(
    conn: "Connection", term_id: int, kind: str, stated: "list[str] | None"
) -> None:
    """REQ-2281 (amended 2026-12-27, ONE COLUMN'S RULES REACH EACH ENTITY IT FEEDS): each entity
    the term feeds that has no rules for identifiers of ``kind`` takes the ones ``stated`` with the
    role, else the ones the other entities it feeds hold, when those agree. An entity's own rules
    are never changed. An entity left with none is refused by name."""
    from provisa.entities import store

    fed = [await store.entity_for_build(conn, n) for n in await entities_fed_by_term(conn, term_id)]
    held = {e.identifier_rules[kind] for e in fed if kind in e.identifier_rules}
    rules = stated if stated is not None else list(held.pop()) if len(held) == 1 else None
    for entity in fed:
        if entity.identifier_kind_rules(kind) is not None:
            continue
        if rules is None:
            entity.rules_for("identifier", kind)  # refuses a kind the entity has no rules for
        row = await store.get_entity(conn, entity.name)
        assert row is not None  # entity_for_build refuses an entity that does not exist
        normalization = row["normalization"]
        await store.update_entity(
            conn,
            entity.name,
            normalization={
                **normalization,
                "identifier": {**(normalization.get("identifier") or {}), kind: rules},
            },
        )


async def confirm_role(
    conn: "Connection",
    table_id: int,
    column_name: str,
    *,
    role: str,
    key_space: str | None,
    separator: str | None = None,
    rules: "list[str] | None" = None,
    by: str | None,
) -> int:
    """Confirm the role of the column's grounding. Refused by name when the column is grounded to
    no term, is a foreign key of an entity the term feeds (:func:`foreign_keys`), or does not take
    the role by its type (:func:`refuse_by_type`), or an identifier's kind has no rules in an
    entity the term feeds, neither its own nor ``rules``, the ones stated with the role
    (:func:`_give_kind_rules`). Returns the term the column grounds."""
    term_id = await _grounded_term(conn, table_id, column_name)
    if term_id is None:
        raise EntityRefused(
            f"Column {column_name!r} of table {table_id} is grounded to no term",
            "entity.not_grounded",
            tableId=table_id,
            column=column_name,
        )
    check_role(role, key_space, separator)
    await refuse_parameterized(conn, table_id, column_name)
    await refuse_library_table(conn, table_id, column_name)
    await refuse_foreign_key(conn, table_id, column_name, term_id)
    await refuse_by_type(conn, table_id, column_name, role, key_space)
    if role == "alias":
        await refuse_alias_type(conn, table_id, column_name, separator)
    if role in MATCHED_ROLES:
        await refuse_prose(conn, table_id, column_name, role)
    if role == "identifier":
        assert key_space is not None
        await _give_kind_rules(conn, term_id, key_space, rules)
    if role == KEY_ROLE:
        await _refuse_key_for_entities(conn, table_id, column_name, term_id)
    await refuse_last_role_change(conn, table_id, column_name, term_id, new_role=role)
    await conn.upsert(
        entity_groundings,
        {
            "table_id": table_id,
            "column_name": column_name,
            "term_id": term_id,
            "role": role,
            "key_space": key_space,
            "survivorship": None,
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


@once
async def library_tables(conn: "Connection", table_ids: list[int]) -> dict[int, str]:
    """REQ-2281 (amended 2026-12-16): those of ``table_ids`` that are a domain's library documents
    or sections table (:func:`provisa.reference_library.domain_tables.owned_kind`), each with its
    registered name. They hold no instances of any term: no grounding on one takes a source role
    or feeds an entity's canonical record. They reach an entity only as its mentions and its
    term's Defined sections."""
    from provisa.reference_library.domain_tables import owned_kind

    if not table_ids:
        return {}
    rows = (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.source_id,
                registered_tables.c.schema_name,
                registered_tables.c.domain_id,
                registered_tables.c.table_name,
                registered_tables.c.view_sql,
            ).where(registered_tables.c.id.in_(sorted(set(table_ids))))
        )
    ).fetchall()
    return {int(r.id): str(r.table_name) for r in rows if owned_kind(dict(r._mapping)) is not None}


async def entity_view_tables(conn: "Connection", table_ids: list[int]) -> set[int]:
    """REQ-2281 (amended 2026-12-01): those of ``table_ids`` that are an entity's hub or values
    view or a domain's link or edge view (:func:`provisa.entities.served.is_entity_view`)."""
    from provisa.entities.served import is_entity_view

    if not table_ids:
        return set()
    rows = (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.source_id,
                registered_tables.c.schema_name,
            ).where(registered_tables.c.id.in_(sorted(set(table_ids))))
        )
    ).fetchall()
    return {int(r.id) for r in rows if is_entity_view(dict(r._mapping))}


async def refuse_library_table(conn: "Connection", table_id: int, column_name: str) -> None:
    """Refuse, naming the table, a role on a column of a library table (:func:`library_tables`):
    it holds no records of a term, so it is never an entity's source."""
    table = (await library_tables(conn, [table_id])).get(table_id)
    if table is not None:
        raise EntityRefused(
            f"Table {table!r} is a library table, so column {column_name!r} cannot be an entity "
            "source: it holds no records of the term",
            "entity.library_table_source",
            tableId=table_id,
            table=table,
            column=column_name,
        )


@once
async def _grounded_tables(conn: "Connection") -> dict[int, set[int]]:
    """The tables each term is grounded to, by a column or as the table's Class."""
    out: dict[int, set[int]] = {}
    refs = (
        await conn.execute_core(
            select(glossary_term_refs.c.term_id, glossary_term_refs.c.table_id).where(
                glossary_term_refs.c.table_id.is_not(None)
            )
        )
    ).fetchall()
    for r in refs:
        out.setdefault(r.term_id, set()).add(int(r.table_id))
    for term_id, tables in (await _class_tables(conn)).items():
        out.setdefault(term_id, set()).update(tables)
    return out


@once
async def _class_tables(conn: "Connection") -> dict[int, set[int]]:
    """The tables each Class term grounds."""
    rows = (
        await conn.execute_core(
            select(registered_tables.c.class_term_id, registered_tables.c.id).where(
                registered_tables.c.class_term_id.is_not(None)
            )
        )
    ).fetchall()
    out: dict[int, set[int]] = {}
    for r in rows:
        out.setdefault(r.class_term_id, set()).add(int(r.id))
    return out


async def refuse_library_grounding_only(conn: "Connection", term_id: int) -> None:
    """REQ-2281 (amended 2026-12-16): refuse, naming the term, Make entity on a term whose only
    groundings -- its own and those of every term that is a kind of it, on a column or as a
    table's Class -- are on library tables: it has no data grounding, and must first be grounded
    to a table that holds its records. A term grounded nowhere is not this refusal's: the one for
    a term with no name or identifier names it."""
    held = await _grounded_tables(conn)
    grounded = {t for term in await kind_of_closure(conn, term_id) for t in held.get(term, ())}
    if not grounded:
        return
    every = sorted({t for tables in held.values() for t in tables})
    library = {t: n for t, n in (await library_tables(conn, every)).items() if t in grounded}
    if grounded - library.keys():
        return
    name = await term_name(conn, term_id)
    tables = ", ".join(sorted(library.values()))
    raise EntityRefused(
        f"Term {name!r} is grounded only on library tables ({tables}): they hold no records of "
        "it, so it cannot be an entity. Ground it to a table that holds its records first",
        "entity.library_grounding_only",
        term=name,
        tables=tables,
    )


@once
async def parameterized_tables(conn: "Connection", table_ids: list[int]) -> dict[int, list[str]]:
    """REQ-2281 (amended 2026-12-08, A TABLE THAT NEEDS A PARAMETER IS LEFT OUT OF ENTITY ANALYSIS
    ENTIRELY; amended 2026-12-09): those of ``table_ids`` that are parameterized -- a parameter
    column (REQ-1986's mark, a native filter; the meta view's non-null ``parameter_opaque``),
    required or not -- each with its parameters by the name a caller gives each. A build scans a
    source whole, so such a table mines no names: its columns are no grounding, suggestion,
    attribute or source of any entity, and no entity's make or edit offers or saves one."""
    if not table_ids:
        return {}
    rows = (
        await conn.execute_core(
            select(table_columns.c.table_id, table_columns.c.column_name)
            .where(table_columns.c.table_id.in_(sorted(set(table_ids))))
            .where(table_columns.c.native_filter_type.is_not(None))
            .order_by(table_columns.c.table_id, table_columns.c.column_name)
        )
    ).fetchall()
    out: dict[int, list[str]] = {}
    for r in rows:
        out.setdefault(int(r.table_id), []).append(parameter_name(r))
    return out


async def refuse_parameterized(conn: "Connection", table_id: int, column_name: str) -> None:
    """Refuse, naming the table and its parameters, a role on a column of a parameterized table
    (:func:`parameterized_tables`): an entity build never reads it."""
    parameters = (await parameterized_tables(conn, [table_id])).get(table_id)
    if parameters:
        table = (
            await conn.execute_core(
                select(registered_tables.c.table_name).where(registered_tables.c.id == table_id)
            )
        ).scalar_one()
        raise EntityRefused(
            f"Table {table!r} is parameterized (by {', '.join(parameters)}), so column "
            f"{column_name!r} cannot be an entity source",
            "entity.table_requires_parameters",
            tableId=table_id,
            table=table,
            column=column_name,
            parameters=", ".join(parameters),
        )


async def remove_role(
    conn: "Connection", table_id: int, column_name: str, *, by: str | None
) -> bool:
    """Set the column's grounding Not a source: the column stays grounded and feeds nothing.
    REQ-2281 (amended 2026-12-08, NOT A SOURCE IS KEPT): the choice is recorded as a withdrawn
    grounding (:data:`WITHDRAWN_ROLE`) replacing any confirmed role, not as the absence of one, so
    the column is never the entity's attribute and never feeds its build, even on a table of its
    Class, until a role is confirmed again (:func:`confirm_role` replaces it) or Attribute is
    chosen (:func:`keep_as_attribute` removes it). False when the
    column is grounded to no term: there is nothing to withdraw."""
    term_id = await _grounded_term(conn, table_id, column_name)
    if term_id is None:
        return False
    await refuse_last_role_change(conn, table_id, column_name, term_id, new_role=None)
    await conn.upsert(
        entity_groundings,
        {
            "table_id": table_id,
            "column_name": column_name,
            "term_id": term_id,
            "role": WITHDRAWN_ROLE,
            "key_space": None,
            "survivorship": None,
            "separator": None,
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
    return True


async def attribute_columns(conn: "Connection", term_id: int) -> set[tuple[int, str]]:
    """REQ-2281 (amended 2026-12-27, ATTRIBUTE IS A CHOICE): the ``(table_id, column_name)`` of
    each column the Classes of ``term_id``'s kind-of closure hold as an attribute: what a column
    is until a person confirms a role for it or leaves it out."""
    from provisa.core.class_attributes import class_attribute_columns

    return {
        (a.table_id, a.column_name)
        for t in await kind_of_closure(conn, term_id)
        for a in await class_attribute_columns(conn, t)
    }


def chooses_attribute(role: str, key_space: str | None, separator: str | None) -> bool:
    """Whether a role payload is the choice Attribute, which takes no key space or separator."""
    return role == ATTRIBUTE_ROLE and key_space is None and separator is None


async def keep_as_attribute(conn: "Connection", table_id: int, column_name: str) -> int:
    """REQ-2281 (amended 2026-12-27, ATTRIBUTE IS A CHOICE): make the column an attribute again:
    whatever a person decided about it (a role, or left out) is removed, so its value is kept by
    each entity its table's Class feeds and it matches nothing. Refused by name for a column its
    table's Class holds as no attribute (a key, an identifier, a foreign identifier, or a table no
    Class grounds), and for an entity's last name or identifier. Returns the term the column
    grounds."""
    term_id = await _grounded_term(conn, table_id, column_name)
    if term_id is None:
        raise EntityRefused(
            f"Column {column_name!r} of table {table_id} is grounded to no term",
            "entity.not_grounded",
            tableId=table_id,
            column=column_name,
        )
    class_term_id = (
        await conn.execute_core(
            select(registered_tables.c.class_term_id).where(registered_tables.c.id == table_id)
        )
    ).scalar_one()
    if class_term_id is None or (table_id, column_name) not in await attribute_columns(
        conn, class_term_id
    ):
        check_role(ATTRIBUTE_ROLE, None)
    await refuse_parameterized(conn, table_id, column_name)
    await refuse_library_table(conn, table_id, column_name)
    await refuse_last_role_change(conn, table_id, column_name, term_id, new_role=None)
    await conn.execute_core(
        delete(entity_groundings).where(
            (entity_groundings.c.table_id == table_id)
            & (entity_groundings.c.column_name == column_name)
        )
    )
    return term_id


async def choose_role(
    conn: "Connection",
    table_id: int,
    column_name: str,
    *,
    role: str,
    key_space: str | None,
    separator: str | None = None,
    rules: "list[str] | None" = None,
    by: str | None,
) -> int:
    """What a person chooses for a column: Attribute (:func:`keep_as_attribute`), or a role
    confirmed (:func:`confirm_role`). Returns the term the column grounds."""
    if chooses_attribute(role, key_space, separator):
        return await keep_as_attribute(conn, table_id, column_name)
    return await confirm_role(
        conn,
        table_id,
        column_name,
        role=role,
        key_space=key_space,
        separator=separator,
        rules=rules,
        by=by,
    )


async def move_grounding(
    conn: "Connection", table_id: int, column_name: str, to_term_id: int
) -> list[str]:
    """Move the column's grounding to term ``to_term_id``, refusing the last name or identifier
    grounding of an entity; the entities the move touches."""
    from provisa.core.repositories import glossary as glossary_repo

    await refuse_last_grounding(conn, table_id, column_name)
    before = await _grounded_term(conn, table_id, column_name)
    moved = await glossary_repo.move_ref(conn, table_id, column_name, to_term_id)
    if moved is None:
        raise EntityRefused(
            f"Column {column_name!r} of table {table_id} is grounded to no term",
            "entity.not_grounded",
            tableId=table_id,
            column=column_name,
        )
    touched = set(await entities_fed_by_term(conn, to_term_id))
    if before is not None:
        touched |= set(await entities_fed_by_term(conn, before))
    return sorted(touched)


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
    if row is not None:
        return row.data_type
    computed = (await computed_reads(conn, {table_id})).get((table_id, column_name))  # REQ-2378
    return None if computed is None else computed.data_type


async def _is_table_key(conn: "Connection", table_id: int, column_name: str) -> bool:
    return column_name in await table_key(conn, table_id)


async def refuse_by_type(
    conn: "Connection", table_id: int, column_name: str, role: str, kind: str | None
) -> None:
    """Refuse, naming the column, a role a column does not take by its type.
    REQ-2281 (amended 2026-12-02): an integer key column is a grounding only as an authoritative
    key (:func:`refuse_key_role`); any other integer column is an identifier only of a declared
    numeric code kind (:func:`numeric_kinds`); never a name.
    REQ-2281 (amended 2026-12-05): a value-kind column (date, time, timestamp, interval, numeric,
    decimal, float, double, real, money) is never a name or an alias."""
    if role == KEY_ROLE:
        await refuse_key_role(conn, table_id, column_name)
        return
    data_type = await _data_type(conn, table_id, column_name)
    if is_integer_type(data_type):
        if await _is_table_key(conn, table_id, column_name):
            raise EntityRefused(
                f"Column {column_name!r} is an integer key of its table, so it is a grounding "
                "only as an authoritative key: otherwise it locates its table's rows",
                "entity.integer_key",
                column=column_name,
            )
        if role not in MATCHED_ROLES:
            return
        if role == "name":
            raise EntityRefused(
                f"Column {column_name!r} is an integer column, so it cannot be a name grounding",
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
        return
    # REQ-2281 (amended 2026-12-05): a value-kind type is never a name or an alias.
    if is_value_kind_type(data_type) and role in ("name", "alias"):
        raise EntityRefused(
            f"Column {column_name!r} holds a value type ({data_type}), so it cannot be a "
            f"{role} grounding",
            "entity.value_kind_name",
            column=column_name,
            role=role,
        )


async def refuse_key_role(conn: "Connection", table_id: int, column_name: str) -> None:
    """Refuse, naming the column, an authoritative key (REQ-2281 amended 2026-12-03) on a column
    that is not its table's whole key, declared or inferred: the key is what a keyed entity's
    record is, one per row of its authoritative source."""
    key = tuple(await table_key(conn, table_id))
    if key != (column_name,):
        raise EntityRefused(
            f"Column {column_name!r} is not its table's key, so it cannot be an authoritative key"
            + (f"; the key is {', '.join(key)}" if key else "; the table has no key"),
            "entity.key_not_table_key",
            column=column_name,
        )


async def entity_kind(conn: "Connection", name: str) -> str:
    """The kind of entity ``name``: resolved or keyed (REQ-2281 amended 2026-12-03)."""
    kind = (
        await conn.execute_core(select(entities.c.kind).where(entities.c.name == name))
    ).scalar()
    assert kind is not None  # an entity's name is one entities_fed_by_term or entity_of_term read
    return kind


async def authoritative_keys(conn: "Connection", term_id: int) -> list[dict]:
    """The authoritative key groundings feeding the entity of ``term_id``: those of its kind-of
    closure with the role ``key`` (REQ-2281 amended 2026-12-03)."""
    return [g for g in await entity_groundings_of(conn, term_id) if g["role"] == KEY_ROLE]


async def _refuse_key_for_entities(
    conn: "Connection", table_id: int, column_name: str, term_id: int
) -> None:
    """Refuse, naming the entity, an authoritative key that a resolved entity the term feeds would
    take (it has none), or a second one of a keyed entity (it has one authoritative source)."""
    for name in await entities_fed_by_term(conn, term_id):
        entity = (
            await conn.execute_core(
                select(entities.c.term_id, entities.c.kind).where(entities.c.name == name)
            )
        ).fetchone()
        assert entity is not None  # entities_fed_by_term names entities in service
        if entity.kind != "keyed":
            raise EntityRefused(
                f"Entity {name!r} is resolved, so it takes no authoritative key",
                "entity.key_on_resolved",
                entity=name,
                column=column_name,
            )
        held = [
            g
            for g in await authoritative_keys(conn, entity.term_id)
            if (g["table_id"], g["column_name"]) != (table_id, column_name)
        ]
        if held:
            raise EntityRefused(
                f"Entity {name!r} is keyed by {held[0]['table_name']}.{held[0]['column_name']}; "
                "it has one authoritative source",
                "entity.second_authoritative_key",
                entity=name,
                column=column_name,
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
    column = (
        {"data_type": await _data_type(conn, table_id, column_name)}  # REQ-2378: a computed one
        if row is None
        else dict(row._mapping)
    )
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


async def _entity_term(conn: "Connection", name: str) -> int:
    term_id = (
        await conn.execute_core(select(entities.c.term_id).where(entities.c.name == name))
    ).scalar()
    assert term_id is not None  # entities_fed_by_term names entities in service
    return term_id


async def refuse_foreign_key(
    conn: "Connection", table_id: int, column_name: str, term_id: int
) -> None:
    """Refuse, naming the column and its relationship, a role on a foreign key (REQ-2281 amended
    2026-12-02: "a foreign-key column is shown as referencing its entity through its relationship
    rather than set as a role")."""
    rows = await term_groundings(conn, await _sharing_terms(conn, term_id))
    held = {(g["table_id"], g["column_name"]) for g in rows}
    for name in await entities_fed_by_term(conn, term_id):
        entity_term = await _entity_term(conn, name)
        for g in await entity_groundings_of(conn, entity_term):
            if (g["table_id"], g["column_name"]) not in held:
                held.add((g["table_id"], g["column_name"]))
                rows.append(g)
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
            f"{PROSE_LENGTH} characters), so it cannot be a {role} grounding",
            "entity.prose_not_name",
            column=column_name,
            role=role,
        )


async def _matched(conn: "Connection", term_id: int) -> list[dict]:
    """The text groundings feeding the entity of ``term_id`` (:func:`entity_groundings_of`: its
    kind-of closure's and its owned ones): a name or identifier whose column is text (REQ-2281
    amended 2026-12-02)."""
    return [
        g
        for g in await entity_groundings_of(conn, term_id)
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
    raise _no_name_or_identifier(await term_name(conn, term_id))


@once
async def _groundings_by_term(conn: "Connection") -> dict[int, list[dict]]:
    """Every term's own :func:`term_groundings` rows, in its order."""
    out: dict[int, list[dict]] = {}
    for g in await term_groundings(conn, sorted(await _grounded_tables(conn))):
        out.setdefault(g["term_id"], []).append(g)
    return out


@once
async def _every_prose_column(conn: "Connection") -> set[tuple[int, str]]:
    """The prose columns (:func:`prose_columns`) among every term's groundings."""
    held = await _groundings_by_term(conn)
    return await prose_columns(conn, [g for rows in held.values() for g in rows])


async def _any_usable(conn: "Connection", rows: list[dict]) -> bool:
    """Whether one of an entity's groundings ``rows`` can make it: hold, or be given, a name or
    identifier role on a text column or the authoritative key (:func:`refuse_foreign_key`,
    :func:`refuse_prose` and :func:`refuse_key_role` refuse the others by name)."""
    if any(g["role"] == KEY_ROLE for g in rows) or any(
        g["role"] in MATCHED_ROLES and is_text(g["data_type"]) for g in rows
    ):
        return True
    references = await foreign_keys(conn, rows)
    free = [g for g in rows if (g["table_id"], g["column_name"]) not in references]
    prose = await _every_prose_column(conn)
    if any(
        is_text(g["data_type"]) and (g["table_id"], g["column_name"]) not in prose for g in free
    ):
        return True
    keys = await table_keys(conn, sorted({g["table_id"] for g in free}))
    return any(keys[g["table_id"]] == (g["column_name"],) for g in free)


async def refuse_without_usable_grounding(conn: "Connection", term_id: int, name: str) -> None:
    """REQ-2281 (amended 2026-12-24): refuse, as Make an entity does, term ``term_id`` where none
    of its groundings can take the role an entity needs, whatever a steward confirms: a text name
    or identifier, or its table's authoritative key."""
    held = await _groundings_by_term(conn)
    closure = await kind_of_closure(conn, term_id)
    rows = [g for t in closure for g in held.get(t, ())]
    # Only an entity with a Class table, or an identifier shared with a reference table, owns
    # groundings beyond its closure's (owned_groundings).
    if (await _class_tables(conn)).keys() & set(closure) or any(
        g["role"] == "identifier" for g in rows
    ):
        rows = await entity_groundings_of(conn, term_id)
    if not await _any_usable(conn, rows):
        raise _no_name_or_identifier(name)


def _no_name_or_identifier(name: str) -> EntityRefused:
    return EntityRefused(
        f"Term {name!r} has no text grounding -- a name or an identifier whose column is text -- "
        "so it cannot be an entity",
        "entity.term_without_name_or_identifier",
        term=name,
    )


async def refuse_without_authoritative_key(conn: "Connection", term_id: int) -> dict:
    """A term becomes a keyed entity only with one authoritative key grounding (REQ-2281 amended
    2026-12-03): its one authoritative source. Returns that grounding."""
    keys = await authoritative_keys(conn, term_id)
    if len(keys) == 1:
        return keys[0]
    name = await term_name(conn, term_id)
    if not keys:
        raise EntityRefused(
            f"Term {name!r} has no authoritative key grounding, so it cannot be a keyed entity",
            "entity.keyed_without_key",
            term=name,
        )
    raise EntityRefused(
        f"Term {name!r} has {len(keys)} authoritative key groundings; a keyed entity has one "
        "authoritative source",
        "entity.second_authoritative_key",
        term=name,
    )


async def refuse_key_on_resolved(conn: "Connection", term_id: int) -> None:
    """A resolved entity takes no authoritative key grounding (REQ-2281 amended 2026-12-03)."""
    keys = await authoritative_keys(conn, term_id)
    if keys:
        name = await term_name(conn, term_id)
        raise EntityRefused(
            f"Term {name!r} grounds {keys[0]['table_name']}.{keys[0]['column_name']} as an "
            "authoritative key, so its entity is keyed, not resolved",
            "entity.key_on_resolved",
            entity=name,
            column=keys[0]["column_name"],
        )


async def holds_found_names(conn: "Connection", name: str) -> bool:
    """REQ-2281 (amended 2026-12-27, ONE KIND OF ENTITY): whether the names found in text of a type
    are rows of entity ``name``: they are a source of it, so it needs no grounding."""
    held = (
        await conn.execute_core(select(entities.c.text_type).where(entities.c.name == name))
    ).scalar()
    return held is not None


async def refuse_last_role_change(
    conn: "Connection", table_id: int, column_name: str, term_id: int, *, new_role: str | None
) -> None:
    """Refuse, naming the entity, a change that leaves an entity's term with no text grounding:
    this column's grounding is its last one and it would leave that role (``new_role`` None: the
    grounding or its role is removed). A keyed entity (amended 2026-12-03) needs no text
    grounding; its authoritative key is refused leaving that role instead."""
    entity = await entity_of_term(conn, term_id)
    if entity is None:
        return
    if await entity_kind(conn, entity) == "keyed":
        if new_role == KEY_ROLE:
            return
        keys = await authoritative_keys(conn, term_id)
        if [(g["table_id"], g["column_name"]) for g in keys] == [(table_id, column_name)]:
            raise EntityRefused(
                f"Column {column_name!r} is the authoritative key of entity {entity!r}",
                "entity.last_grounding",
                entity=entity,
                column=column_name,
            )
        return
    if new_role in MATCHED_ROLES:
        return
    if await holds_found_names(conn, entity):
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
