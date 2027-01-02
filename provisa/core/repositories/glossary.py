# Copyright (c) 2026 Kenneth Stott
# Canary: 8c2d4e91-6f3a-4b7c-9d05-1a8e7f2b6c44
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Business-glossary repository, via SQLAlchemy Core (dialect-portable).

Terms are the normalized vocabulary derived from physical field names (REQ-1387).
Lifecycle is derived from semantic-layer membership: ``sync_table_refs`` runs inside
the table repository's upsert (the single write path for ``table_columns``), and
``sweep_refless_terms`` runs after any deletion path whose FK cascade removed refs.
A term losing its last physical ref is REMOVED unless it carries curator work (a
definition, a relationship, an expert, a retirement) or deleting it would leave an
abstract term dangling — with no path to any rooted term — in which case the term is
deprecated (kept, out of service, revived if its column returns) instead.

A term's status is set by people (draft, approved, deprecated, retired) and its grounding is
computed from the graph (``core.glossary.term_grounding``); what an agent may see follows from
both (``core.glossary.agent_view``).
"""

# Requirements: REQ-1387, REQ-1591, REQ-2130

from provisa.core import model_change, model_uri
from provisa.core.model_row_rules import as_delete
from provisa.core.class_identifiers import projected_keys, projected_keys_of, table_identifiers
from provisa.core.column_lineage import reading_tables, traced_columns
from provisa.core.ontology_exclusion import (
    excluded_columns,
    table_tagged,
    technical_domains,
)
from collections.abc import Collection
from typing import TYPE_CHECKING, Any, NamedTuple

import json
import logging
import re
from dataclasses import dataclass
from graphlib import TopologicalSorter
from datetime import UTC, date, datetime

from sqlalchemy import and_, delete as _delete, func, insert, or_, select, update

from provisa.core.term_edge_proposals import (
    CONFIRMED,
    PROPOSED,
    PROPOSED_TYPES,
    REJECTED,
    proposals,
)

from provisa.core.glossary import (
    CLASS_EDGE,
    EQUIVALENCE_EDGE_TYPES,
    GROUNDED,
    NARROWING_EDGE_TYPES,
    NOT_GROUNDED,
    TERM_EDGE_TYPES,
    AgentView,
    TableLink,
    agent_view,
    approvals_that_ground,
    grounded_term_ids,
    grounding_edge_kind,
    infer_key,
    metric_groundings,
    table_business_name,
    key_word,
    normalize_term,
    own_key_rank,
    term_grounding,
    term_status,
    readable_term,
    table_concept,
    table_excluded_from_ontology,
    term_excluded_from_ontology,
)
from provisa.compiler.naming import model_column_name, model_table_name
from provisa.compiler.sql_types import is_text_type, key_list
from provisa.core.models import Cardinality
from provisa.core.repositories import identity
from provisa.core.repositories.computed_column import computed_names
from provisa.core.repositories.consequences import Change, admit_delete, assess
from provisa.core.repositories.integrity import Dependent, ObjectRef, remove_parts
from provisa.reference_library.domain_tables import owned_kind
from provisa.core.schema_org import (
    entities,
    glossary_term_commands,
    glossary_term_domains,
    glossary_term_edges,
    glossary_term_experts,
    glossary_term_refs,
    glossary_term_sources,
    glossary_term_statements,
    glossary_term_value_refs,
    glossary_terms,
    metrics,
    registered_tables,
    relationships,
    table_columns,
    tag_assignments,
)

#: REQ-2281 rule 2 (amended 2026-12-03): a term edge states its relationship once a steward
#: confirmed it; a proposed edge (a table relationship's kind proposed it) is shown on the term
#: edge list for confirming and is read nowhere else.
_CONFIRMED = glossary_term_edges.c.status == CONFIRMED

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from provisa.core.class_identifiers import Kind
    from collections.abc import Iterable, Mapping

    from provisa.core.database import Connection


def _now() -> datetime:
    """REQ-2259: the time a write to a term records as when it last changed (``changed_at``)."""
    return datetime.now(UTC)


def _business(row: Any) -> str:
    """The business name of a registered-table row selected with its alias, table_name and
    view_sql (:func:`provisa.core.glossary.table_business_name`, REQ-2141)."""
    return table_business_name(row.alias, row.table_name, view=row.view_sql is not None)


def _class_name(row: Any) -> str:
    """The name a registered-table row's Class is proposed from, the row selected with its
    class_name beside what :func:`_business` reads: the name the table had before its alias was
    first edited, or its business name where it never was. A SQL alias is no Class (REQ-2141), so
    editing one gives the table none, changes none and takes none away."""
    return _business(row) if row.class_name is None else row.class_name


def _concept(row: Any) -> str:
    """The concept that names a registered-table row's Class (:func:`_class_name`)."""
    return table_concept(_class_name(row))


async def _touch(conn: "Connection", *term_ids: int) -> None:
    """REQ-2259: a write that changes a term without updating its row -- its declared domains, an
    edge at either end -- records the time on each term it changed."""
    await conn.execute_core(
        update(glossary_terms).where(glossary_terms.c.id.in_(term_ids)).values(changed_at=_now())
    )


# ---------------------------------------------------------------------------
# Domain scope (REQ-1591)
# ---------------------------------------------------------------------------


async def term_domains(conn: "Connection") -> dict[int, set[str]]:
    """Every term's effective domains, by the one rule (REQ-1591).

    A term's domains are the distinct domains of the tables its refs point at while it HOLDS
    refs, and its declared rows otherwise. Derivation is preferred where it is possible because
    a derived answer cannot drift out of sync with the model; the declared rows carry the two
    cases derivation cannot reach — an abstract term, which has no refs by definition, and a
    rooted term whose last ref has departed, stamped at that moment by ``_settle_terms`` so a
    deprecated term stays curatable by the people who owned it.

    A term absent from the result has NO domains, which is not the same as no access: an
    unscoped term is reachable by any holder of the glossary rights (REQ-1591), and the create
    path is what prevents an empty scope being minted deliberately.
    """
    derived: dict[int, set[str]] = {}
    rows = (
        await conn.execute_core(
            select(glossary_term_refs.c.term_id, registered_tables.c.domain_id)
            .join(registered_tables, glossary_term_refs.c.table_id == registered_tables.c.id)
            .distinct()
        )
    ).fetchall()
    # REQ-1387 (GROUNDED TO A TABLE): a class term holds its tables as a rooted term holds its
    # columns, so their domains derive its own the same way.
    rows += (
        await conn.execute_core(
            select(
                registered_tables.c.class_term_id.label("term_id"), registered_tables.c.domain_id
            )
            .where(registered_tables.c.class_term_id.is_not(None))
            .distinct()
        )
    ).fetchall()
    # REQ-1159 (amended 2026-11-25): a command's output column it holds is in the command's domain.
    from provisa.core.schema_org import tracked_functions, tracked_webhooks

    for registry in (tracked_functions, tracked_webhooks):
        rows += (
            await conn.execute_core(
                select(glossary_term_refs.c.term_id, registry.c.domain_id)
                .join(registry, glossary_term_refs.c.command_name == registry.c.name)
                .where(registry.c.domain_id.is_not(None), registry.c.domain_id != "")
                .distinct()
            )
        ).fetchall()
    for r in rows:
        derived.setdefault(r.term_id, set()).add(r.domain_id)
    declared: dict[int, set[str]] = {}
    for r in (
        await conn.execute_core(
            select(glossary_term_domains.c.term_id, glossary_term_domains.c.domain_id)
        )
    ).fetchall():
        declared.setdefault(r.term_id, set()).add(r.domain_id)
    return {**declared, **derived}


class TermNameTaken(ValueError):
    """A term name already held in one of the domains a term belongs to (REQ-1591, amended
    2026-11-18): a name is unique only within a domain. ``domain`` is the domain both share; an
    empty one means a term with no domains, which is reachable from every domain."""

    def __init__(self, name: str, domain: str) -> None:
        if domain:
            super().__init__(f"a term named {name!r} already exists in domain {domain!r}")
        else:
            super().__init__(
                f"a term named {name!r} already exists with no domain, so it reaches every domain"
            )
        self.code = "glossary.name_taken" if domain else "glossary.name_taken_unscoped"
        self.name = name
        self.domain = domain


class TermNameAmbiguous(ValueError):
    """A name several terms hold, looked up without the domain that tells them apart
    (REQ-1591, amended 2026-11-18)."""

    code = "glossary.name_ambiguous"

    def __init__(self, name: str, domains: "list[str]") -> None:
        super().__init__(
            f"several terms are named {name!r}, in domains {', '.join(domains)}; name the domain"
        )
        self.name = name
        self.domains = domains


async def terms_named(conn: "Connection", name: str) -> dict[int, set[str]]:
    """Every term named ``name``, with its domains by the one rule (:func:`term_domains`)."""
    ids = [
        r.id
        for r in (
            await conn.execute_core(
                select(glossary_terms.c.id).where(glossary_terms.c.name == name)
            )
        ).fetchall()
    ]
    if not ids:
        return {}
    scopes = await term_domains(conn)
    return {term_id: scopes.get(term_id, set()) for term_id in ids}


async def name_taken(
    conn: "Connection", name: str, domains: "set[str]", *, other_than: int | None = None
) -> str | None:
    """The domain in which another term already holds ``name`` for a term belonging to
    ``domains`` (REQ-1591, amended 2026-11-18); "" when the clash is with a term of no domains
    or ``domains`` is empty, None when the name is free. A term with no domains is reachable
    from every domain, so it shares one with any term, and an unscoped name shares one with
    every term of that name."""
    for term_id, held in sorted((await terms_named(conn, name)).items()):
        if term_id == other_than:
            continue
        shared = held & domains
        if shared:
            return sorted(shared)[0]
        if not held or not domains:
            return ""
    return None


async def refuse_name_taken(
    conn: "Connection", name: str, domains: "set[str]", *, other_than: int | None = None
) -> None:
    """Refuse ``name`` where :func:`name_taken` finds it held, naming the domain."""
    domain = await name_taken(conn, name, domains, other_than=other_than)
    if domain is not None:
        raise TermNameTaken(name, domain)


async def resolve_term(
    conn: "Connection", name: str, *, domains: "Collection[str] | None"
) -> int | None:
    """The id of the term named ``name``, told apart by ``domains`` (REQ-1591, amended
    2026-11-18); None when no such term exists.

    With domains: the term of that name belonging to one of them, else the one with no domains
    (an unscoped term is reachable from every domain). With None or none (an unscoped lookup
    reaches every domain): the only term of that name. Several matches are refused with
    :class:`TermNameAmbiguous`, naming their domains, never guessed."""
    found = await terms_named(conn, name)
    if domains:
        wanted = set(domains)
        hits = [t for t, held in found.items() if held & wanted] or [
            t for t, held in found.items() if not held
        ]
    else:
        hits = list(found)
    if len(hits) > 1:
        raise TermNameAmbiguous(name, sorted({d for t in hits for d in found[t]}))
    return hits[0] if hits else None


async def resolve_reference(
    conn: "Connection", name: str, *, near: "Collection[str]"
) -> int | None:
    """The term one object names from within the domains ``near`` -- an edge's target, a
    successor (REQ-1591, amended 2026-11-18): the term of that name in one of those domains,
    else the only term of that name, since such a reference may cross domains. Several elsewhere
    are refused with :class:`TermNameAmbiguous`."""
    found = await resolve_term(conn, name, domains=near)
    if found is not None:
        return found
    return await resolve_term(conn, name, domains=None)


async def term_refs(conn: "Connection") -> tuple[tuple[str, tuple[str, ...]], ...]:  # REQ-2219
    """(name, effective domain ids) of every term: what a term_owner list can name."""
    domains = await term_domains(conn)
    rows = (await conn.execute_core(select(glossary_terms.c.id, glossary_terms.c.name))).fetchall()
    return tuple((r.name, tuple(sorted(domains.get(r.id, ())))) for r in rows)


async def set_declared_domains(conn: "Connection", term_id: int, domain_ids: "set[str]") -> None:
    """Replace a term's declared domains outright — the abstract term's scope, and the stamp."""
    await conn.execute_core(
        _delete(glossary_term_domains).where(glossary_term_domains.c.term_id == term_id)
    )
    for domain_id in sorted(domain_ids):
        await conn.upsert(
            glossary_term_domains,
            {"term_id": term_id, "domain_id": domain_id},
            index_elements=["term_id", "domain_id"],
            update_columns=["domain_id"],
        )
    await _touch(conn, term_id)


# ---------------------------------------------------------------------------
# Lifecycle (driven by the table repository)
# ---------------------------------------------------------------------------


def _class_term_ids():
    """The class term of every grounded table, one row per table (REQ-2130)."""
    return select(registered_tables.c.class_term_id.label("term_id")).where(
        registered_tables.c.class_term_id.is_not(None)
    )


async def _class_term_of(conn: "Connection", table_id: int) -> int | None:
    row = (
        await conn.execute_core(
            select(registered_tables.c.class_term_id).where(registered_tables.c.id == table_id)
        )
    ).first()
    return None if row is None else row.class_term_id


async def _primary_keys(conn: "Connection", table_id: int) -> list[str]:
    """The table's declared primary key columns, in the order the table declares them."""
    rows = (
        await conn.execute_core(
            select(table_columns.c.column_name)
            .where((table_columns.c.table_id == table_id) & table_columns.c.is_primary_key)
            .order_by(table_columns.c.id)
        )
    ).fetchall()
    return [r.column_name for r in rows]


async def _references(conn: "Connection", table_id: int) -> dict[str, int]:
    """Each foreign-key column of ``table_id`` -- every part of a composite one -- with the table
    it refers to, as declared relationships say: the many side of a many-to-one (its source
    column) or a one-to-many (its target column), the source side of a one-to-one to another
    table, and a junction's two keys. REQ-2141 (amended 2026-12-07): a class's grounded columns
    include every foreign key elsewhere that refers to its instances, and a one-to-one's source
    column (billing.accounts.customer_id, unique, IS_CUSTOMER to crm.customers) refers to the
    target's rows as a many-to-one's does, though it is also a key of its own table."""
    rows = (
        await conn.execute_core(
            select(relationships).where(
                (relationships.c.source_table_id == table_id)
                | (relationships.c.target_table_id == table_id)
                | (relationships.c.via_table_id == table_id),
                # REQ-2248: a retired relationship declares no key.
                relationships.c.retired.is_(False),
            )
        )
    ).fetchall()
    out: dict[str, int] = {}
    for r in rows:
        if r.via_table_id is not None:
            if r.via_table_id == table_id and r.target_table_id is not None:
                out.update({c: r.source_table_id for c in key_list(r.via_source_column or "")})
                out.update({c: r.target_table_id for c in key_list(r.via_target_column or "")})
            continue
        if r.target_table_id is None:
            continue
        if r.cardinality == Cardinality.many_to_one.value and r.source_table_id == table_id:
            out.update({c: r.target_table_id for c in key_list(r.source_column)})
        elif (
            r.cardinality == Cardinality.one_to_one.value
            and r.source_table_id == table_id
            and r.target_table_id != table_id
        ):
            out.update({c: r.target_table_id for c in key_list(r.source_column)})
        elif r.cardinality == Cardinality.one_to_many.value and r.target_table_id == table_id:
            out.update({c: r.source_table_id for c in key_list(r.target_column or "")})
    return out


async def _profiled_unique(conn: "Connection", table_id: int) -> set[str]:
    """The physical columns the table's latest profile run measured unique -- distinct non-null
    values equal to the rows profiled; empty when it has never been profiled."""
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
    assert reg is not None  # a registered table's key is asked for
    run = await latest_run(conn, None, dict(reg._mapping))
    if run is None:
        return set()
    tid, run_id = run
    columns = result_sa_table(reg.table_name, tid, "columns")
    rows = (
        await conn.execute_core(
            select(columns.c.physical_column, columns.c.row_count, columns.c.distinct_count).where(
                columns.c.run_id == run_id
            )
        )
    ).fetchall()
    return profiled_unique_columns((r.physical_column, r.row_count, r.distinct_count) for r in rows)


def profiled_unique_columns(rows: "Iterable[tuple[str, int | None, int | None]]") -> set[str]:
    """The columns of profile rows ``(physical_column, row_count, distinct_count)`` measured
    unique: as many distinct non-null values as rows, over at least one row."""
    return {column for column, count, distinct in rows if count and distinct == count}


async def inferred_key(conn: "Connection", table_id: int) -> tuple[str, int] | None:
    """The key of a table declaring no primary key (REQ-2141 amended 2026-12-02, "keys are
    inferred where a table declares none"): its first UNIQUE column -- declared unique, or measured
    unique by the latest profile run -- in the ranked key words' order
    (:data:`provisa.core.glossary.KEY_WORDS`). None for a table with a declared primary key, or
    with no unique ranked column; else the physical column with its rank."""
    table = (
        await conn.execute_core(
            select(
                registered_tables.c.class_name,
                registered_tables.c.alias,
                registered_tables.c.table_name,
                registered_tables.c.view_sql,
                registered_tables.c.unique_constraints,
            ).where(registered_tables.c.id == table_id)
        )
    ).fetchone()
    assert table is not None  # a registered table's key is asked for
    rows = (
        await conn.execute_core(
            select(
                table_columns.c.column_name,
                table_columns.c.alias,
                table_columns.c.is_primary_key,
                table_columns.c.is_alternate_key,
            )
            .where(table_columns.c.table_id == table_id)
            .order_by(table_columns.c.id)
        )
    ).fetchall()
    if any(r.is_primary_key for r in rows):
        return None
    context = _class_name(table)
    business = {r.column_name: r.alias or r.column_name for r in rows}
    declared = {r.column_name for r in rows if r.is_alternate_key}
    # REQ-1093: stored as UniqueConstraint.model_dump() -- {name, columns}.
    declared |= {c["columns"][0] for c in table.unique_constraints if len(c["columns"]) == 1}
    names = [r.column_name for r in rows]
    ranked = [c for c in names if own_key_rank(business[c], context) is not None]
    if not ranked:
        return None
    # The profile is read only when a ranked column is not declared unique.
    unique = (
        declared if set(ranked) <= declared else declared | await _profiled_unique(conn, table_id)
    )
    key = infer_key([business[c] for c in names], {business[c] for c in unique}, context)
    if key is None:
        return None
    column = next(c for c in names if business[c] == key)
    rank = own_key_rank(key, context)
    assert rank is not None  # infer_key picks a ranked column
    return column, rank


async def _projected_primary(conn: "Connection", table_id: int) -> list[str]:
    """REQ-2141 (amended 2026-12-07, PROJECTIONS AND DEMO GROUNDING): the columns of view
    ``table_id`` projecting the whole key of the table it reads unchanged (:func:`projected_keys`),
    the view's own key derived from its lineage, in that key's order; empty when the view projects
    no whole key."""
    projected = await projected_keys(conn, table_id)
    if not projected:
        return []
    [source] = {s for s, _ in projected.values()}  # a projecting view reads one table
    key = await ordered_table_key(conn, source)
    if not key or not set(key) <= {c for _, c in projected.values()}:
        return []
    return [output for column in key for output, (_, c) in projected.items() if c == column]


async def table_key(conn: "Connection", table_id: int) -> set[str]:
    """The columns of :func:`ordered_table_key`, for a reader their order does not matter to."""
    return set(await ordered_table_key(conn, table_id))


async def ordered_table_key(conn: "Connection", table_id: int) -> list[str]:
    """The table's own key columns, in declared order: its declared primary key, else the key a
    view projects unchanged (:func:`_projected_primary`), else its inferred key (REQ-2141); empty
    for a table with none. REQ-2281 (amended 2026-12-02): what locates an entity source's rows."""
    declared = await _primary_keys(conn, table_id)
    if declared:
        return declared
    projected = await _projected_primary(conn, table_id)
    if projected:
        return projected
    key = await inferred_key(conn, table_id)
    return [] if key is None else [key[0]]


class _KeyFacts(NamedTuple):
    """What says where a table's keys belong, read once for every question asked of it between two
    writes: the control plane is asked for it again after a write, never within one answer."""

    identifiers: "Mapping[str, Kind]"  # :func:`table_identifiers`
    projected: "Mapping[str, tuple[int, str]]"  # :func:`projected_keys`
    references: "Mapping[str, int]"  # :func:`_references`

    @property
    def soft(self) -> set[str]:
        """:func:`_soft_identifiers` of the table."""
        return _soft(self.identifiers, self.references)


async def _key_facts(conn: "Connection", table_id: int) -> _KeyFacts:
    return _KeyFacts(
        await table_identifiers(conn, table_id),
        await projected_keys(conn, table_id),
        await _references(conn, table_id),
    )


async def _key_targets(
    conn: "Connection",
    table_id: int,
    *,
    assume: "dict[int, int] | None" = None,
    facts: _KeyFacts | None = None,
) -> dict[str, int]:
    """Where each key column of ``table_id`` puts its ref (REQ-2141, KEYS ON THE CLASS): an
    identifier -- a key or an identifier-tagged column (:func:`table_identifiers`, amended
    2026-12-07) -- on its table's Class term, a foreign key -- by its declared many-to-one
    relationship, whatever the column is called -- on the target table's Class term, which wins
    for an identifier that is also a foreign key. A table with no Class contributes nothing.
    ``assume`` maps a table to the Class it is about to have; ``facts`` is the table's
    :func:`_key_facts` when the caller has read them."""
    assume = assume or {}
    facts = facts or await _key_facts(conn, table_id)

    async def class_of(tid: int) -> int | None:
        return assume[tid] if tid in assume else await _class_term_of(conn, tid)

    out: dict[str, int] = {}
    own = await class_of(table_id)
    if own is not None:
        out = dict.fromkeys(facts.identifiers, own)
    # REQ-2141 (amended 2026-12-07, PROJECTIONS AND DEMO GROUNDING): a view's column projecting
    # the key of the table it reads unchanged is that table's key, a reference to its rows, so it
    # is on that table's Class, as a foreign key is: the view is another definition table of it.
    for col, (source, _) in facts.projected.items():
        parent = await class_of(source)
        if parent is not None:
            out[col] = parent
    for col, target in facts.references.items():
        parent = await class_of(target)
        if parent is not None:
            out[col] = parent
    return out


async def _soft_identifiers(conn: "Connection", table_id: int) -> set[str]:
    """The columns of ``table_id`` a curator may put on any Class (REQ-2141 amended 2026-12-07,
    "what if there were identifiers in ref'd tables, for example, pet_name"): each carrying the
    identifier tag that is neither a key nor a declared foreign key. Held by a Class it stays
    there, in one of the Class's own tables an own identifier, in any other table a ref to the
    Class; removing the tag makes it an ordinary column again."""
    return _soft(await table_identifiers(conn, table_id), await _references(conn, table_id))


def _soft(identifiers: "Mapping[str, Kind]", references: "Mapping[str, int]") -> set[str]:
    return {c for c, kind in identifiers.items() if kind == "identifier"} - set(references)


async def _without_soft_identifiers(conn: "Connection", rows: "list[Any]") -> list[Any]:
    """``rows`` (held refs, each with ``table_id`` and ``column_name``) but the soft identifiers
    (:func:`_soft_identifiers`): a Class may hold those whatever table they are in."""
    soft = {t: await _soft_identifiers(conn, t) for t in dict.fromkeys(r.table_id for r in rows)}
    return [r for r in rows if r.column_name not in soft[r.table_id]]


async def _undeclared_references(
    conn: "Connection",
    table_id: int,
    rows: "list[Any]",
    placed: "Mapping[str, int]",
    assume: "Mapping[int, int]",
) -> dict[str, tuple[str, int]]:
    """Each column of ``table_id`` (``rows``: column_name, alias) named <concept>_<ranked key
    word> that declares no foreign key and is not already ``placed``, with the concept and the
    Class it keys (REQ-2141 amended 2026-12-02, "keys are inferred where a table declares none"):
    the Class whose key an approved relationship joins it to, or else the one Class of a table
    whose concept is the column's after the same folding as names -- preferring the column's
    own domain; none where that is still ambiguous (the deterministic layer may under-merge,
    never over-merge). A steward removes a wrong grounding by hand."""
    wanted = {
        r.column_name: found.concept
        for r in rows
        if r.column_name not in placed
        and (found := key_word(r.alias or r.column_name)) is not None
        and found.concept is not None
    }
    if not wanted:
        return {}
    out: dict[str, tuple[str, int]] = {}
    joined = (
        await conn.execute_core(
            select(relationships).where(
                (
                    (relationships.c.source_table_id == table_id)
                    | (relationships.c.target_table_id == table_id)
                ),
                relationships.c.retired.is_(False),
                relationships.c.via_table_id.is_(None),
                relationships.c.target_table_id.is_not(None),
            )
        )
    ).fetchall()
    for r in joined:
        for here, there, col, other_col in (
            (r.source_table_id, r.target_table_id, r.source_column, r.target_column),
            (r.target_table_id, r.source_table_id, r.target_column, r.source_column),
        ):
            if here != table_id or there == table_id or col not in wanted or col in out:
                continue
            if other_col is None or other_col not in await table_key(conn, there):
                continue
            class_id = assume[there] if there in assume else await _class_term_of(conn, there)
            if class_id is not None:
                out[col] = (await _concept_of(conn, there), class_id)
    domain = await _table_domain(conn, table_id)
    tables = (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.class_name,
                registered_tables.c.alias,
                registered_tables.c.table_name,
                registered_tables.c.view_sql,
                registered_tables.c.domain_id,
                registered_tables.c.class_term_id,
            ).where(registered_tables.c.id != table_id)
        )
    ).fetchall()
    by_concept: dict[str, list[tuple[str, int]]] = {}
    concepts = set(wanted.values())
    for t in tables:
        concept = _concept(t)
        if concept not in concepts:
            continue  # asks ``assume`` only of the tables it reads (class_tables relies on it)
        class_id = assume[t.id] if t.id in assume else t.class_term_id
        if class_id is not None:
            by_concept.setdefault(concept, []).append((t.domain_id, class_id))
    for col, concept in wanted.items():
        if col in out:
            continue
        candidates = by_concept.get(concept, [])
        classes = {c for _, c in candidates}
        if len(classes) > 1:
            classes = {c for d, c in candidates if d == domain}
        if len(classes) == 1:
            out[col] = (concept, classes.pop())
    return out


async def _class_targets(
    conn: "Connection",
    table_id: int,
    *,
    assume: "dict[int, int] | None" = None,
    facts: _KeyFacts | None = None,
) -> dict[str, int]:
    """Where each column of ``table_id`` that a Class holds puts its ref: its keys
    (:func:`_key_targets`), and every other column whose phrase names its own table's thing or the
    thing one of its foreign keys refers to -- breeds.breed_code and breeds.breed_name on "breed"
    with breeds.breed_id, a view's customer_name on "customer" beside its customer_id. REQ-1387
    (amended 2026-12-01, "table sync folds a thing's name and ids onto one term"); REQ-2281
    (amended 2026-12-01, "every name-like column of a class grounds to the class term, told apart
    by role"). Unlike a key's, a name's ref is the steward's to move by hand."""
    assume = assume or {}
    facts = facts or await _key_facts(conn, table_id)
    out = await _key_targets(conn, table_id, assume=assume, facts=facts)
    # REQ-2141 (amended 2026-12-07): a soft identifier folds onto the Class its name derives
    # (pets.breed_name on "breed", invoices.status_code on "invoice status"), as a name does; only
    # one whose name derives no Class is its own table's.
    soft = facts.soft
    for col in soft:
        out.pop(col, None)

    async def class_of(tid: int) -> int | None:
        return assume[tid] if tid in assume else await _class_term_of(conn, tid)

    own = await class_of(table_id)
    # REQ-2141 (amended 2026-12-02): a table declaring no primary key has its inferred key there.
    if own is not None:
        key = await inferred_key(conn, table_id)
        if key is not None and key[0] not in out:
            out[key[0]] = own
    # By the table's concept, not its Class term's name: a curated Class (customers grounded on
    # "party") does not make a "party" column a name of the customer.
    things: dict[str, int] = {}
    for tid, class_id in [(t, await class_of(t)) for t in facts.references.values()]:
        if class_id is not None:
            things[await _concept_of(conn, tid)] = class_id
    table = (
        await conn.execute_core(
            select(
                registered_tables.c.alias,
                registered_tables.c.table_name,
                registered_tables.c.view_sql,
                registered_tables.c.domain_id,
            ).where(registered_tables.c.id == table_id)
        )
    ).fetchone()
    assert table is not None  # a registered table's columns are asked for
    context = _business(table)
    rows = (
        await conn.execute_core(
            select(table_columns.c.column_name, table_columns.c.alias).where(
                table_columns.c.table_id == table_id
            )
        )
    ).fetchall()
    named: list[tuple[str, str]] = [(r.column_name, r.alias or r.column_name) for r in rows]
    # REQ-2378: a computed column is grounded as any column is, by its name.
    named += [(name, name) for name in await computed_names(conn, table_id)]
    for col, (concept, class_id) in (
        await _undeclared_references(conn, table_id, rows, out, assume)
    ).items():
        out[col] = class_id
        things.setdefault(concept, class_id)
    if own is not None:
        things[await _concept_of(conn, table_id)] = own  # its own thing first, where both name one
    for column, business in named:
        if column in out:
            continue
        wanted = normalize_term(business, table_context=context)
        thing = things.get(wanted)
        if thing is None and column in soft:
            thing = await _class_named(conn, wanted, table.domain_id)
            if thing is None:
                thing = own
        if thing is not None:
            out[column] = thing
    return out


async def _class_named(conn: "Connection", name: str, domain: str) -> int | None:
    """The Class term a column deriving ``name`` in ``domain`` joins (:func:`_derivation_target`),
    or None when that term is not a Class or there is none. Creates no term."""
    found = await _derivation_target(conn, name, domain)
    if found is None or not await _term_table_ids(conn, found):
        return None
    return found


async def _property_term(
    conn: "Connection", business: str, table_context: str | None, domain: str
) -> int:
    """The Property term a column that is no key derives (REQ-1387): its normalized phrase; when
    that names a Class, the phrase qualified with its own table's concept -- a column with no
    declared relationship is not its Class's (REQ-2141). TermIsClass when that too is a Class.
    ``domain`` is the column's table's, which tells same-named terms apart (REQ-1591).

    Exception: when the qualified form equals the wanted form (the column's phrase already carries
    the table's concept as a prefix and matches the Class term), the column is a code-style
    reference to that Class -- the lookup table shape (REQ-2371, REQ-1387 proxy-token rule:
    invoices.status_code sheds "code" and qualifies to "invoice status" = the invoice_status
    Class). Return the Class term directly; a boot must never fail on this ordinary shape."""
    wanted = normalize_term(business, table_context=table_context)
    term_id = await _find_or_create_term(conn, wanted, domain)
    if table_context is None or not await _term_table_ids(conn, term_id):
        return term_id
    concept = table_concept(table_context)
    qualified = wanted if wanted.startswith(f"{concept} ") else f"{concept} {wanted}"
    if qualified == wanted:
        # REQ-1387/REQ-2371: qualified == wanted means the column's phrase already starts with
        # the table's concept and matches an existing Class term -- it IS a code reference to
        # that Class (e.g. invoices.status_code → "invoice status" = invoice_status Class).
        # The same as breed_code landing on "breed". Return the Class term; not a violation.
        return term_id
    term_id = await _find_or_create_term(conn, qualified, domain)
    await refuse_property_on_class(conn, term_id)
    return term_id


async def draft_class_terms(conn: "Connection") -> set[int]:
    """The terms grounding a table only as sync's drafts and carrying no curator work: derived
    (REQ-2141). A term a configuration declared or a person grounded, or a curated one, is not."""
    rows = (
        await conn.execute_core(
            select(registered_tables.c.class_term_id, registered_tables.c.class_term_derived).where(
                registered_tables.c.class_term_id.is_not(None)
            )
        )
    ).fetchall()
    drafts = {r.class_term_id for r in rows if r.class_term_derived} - {
        r.class_term_id for r in rows if not r.class_term_derived
    }
    if not drafts:
        return set()
    graph = await _load_graph(conn)
    return {t for t in drafts if t in graph.terms and not _is_curated(graph, graph.terms[t])}


async def _concept_of(conn: "Connection", table_id: int) -> str:
    row = (
        await conn.execute_core(
            select(
                registered_tables.c.class_name,
                registered_tables.c.alias,
                registered_tables.c.table_name,
                registered_tables.c.view_sql,
            ).where(registered_tables.c.id == table_id)
        )
    ).fetchone()
    if row is None:
        raise ValueError(f"table {table_id} is not registered")
    return _concept(row)


async def _table_domain(conn: "Connection", table_id: int) -> str:
    row = (
        await conn.execute_core(
            select(registered_tables.c.domain_id).where(registered_tables.c.id == table_id)
        )
    ).fetchone()
    if row is None:
        raise ValueError(f"table {table_id} is not registered")
    return row.domain_id


class TableExcludedFromOntology(ValueError):
    """A term grounded in a table the ontology leaves out (REQ-1375, REQ-2141, amended
    2026-12-08): a technical table, or a table of a technical domain."""

    code = "glossary.table_excluded_from_ontology"

    def __init__(self, table: str, domain: str) -> None:
        super().__init__(
            f"table {table} (domain {domain!r}) is technical, so it is never part of the "
            "ontology: no term is grounded in it or its columns"
        )
        self.table = table
        self.domain = domain


async def excluded_from_ontology(conn: "Connection", table_id: int) -> bool:
    """Is ``table_id`` left out of the ontology? (REQ-1375, REQ-2141, amended 2026-12-08) The one
    question table sync, derivation and every grounding path ask of a table
    (:func:`provisa.core.glossary.table_excluded_from_ontology`)."""
    row = (
        await conn.execute_core(
            select(registered_tables.c.domain_id, registered_tables.c.technical_removed).where(
                registered_tables.c.id == table_id
            )
        )
    ).fetchone()
    if row is None:
        raise ValueError(f"table {table_id} is not registered")
    return table_excluded_from_ontology(
        table_technical=await table_tagged(conn, table_id),
        domain_technical=row.domain_id in await technical_domains(conn),
        technical_removed=row.technical_removed,
    )


async def refuse_excluded_table(conn: "Connection", table_id: int) -> None:
    """Refuse grounding a term in ``table_id`` or one of its columns when the ontology leaves the
    table out (:class:`TableExcludedFromOntology`, REQ-2141 amended 2026-12-08)."""
    if not await excluded_from_ontology(conn, table_id):
        return
    table = (
        await conn.execute_core(
            select(*_TABLE_ADDRESS[:3], registered_tables.c.domain_id).where(
                registered_tables.c.id == table_id
            )
        )
    ).fetchone()
    assert table is not None  # excluded_from_ontology found it
    raise TableExcludedFromOntology(_address(table), table.domain_id)


async def library_table(conn: "Connection", table_id: int) -> bool:
    """Is ``table_id`` one of Provisa's own system tables for term generation? A domain's library
    documents or sections table (:func:`provisa.reference_library.domain_tables.owned_kind`,
    REQ-2282 amended 2026-12-16), or an entity view: a hub, values, link or edge table
    (:func:`provisa.entities.served.view_of`, REQ-2281: registered as materialized views, they are
    the entity build's output, and a hub's refs are no evidence for its entity). The system derives
    no Class term for them and no column term for their columns."""
    from provisa.entities.served import view_of

    row = (
        await conn.execute_core(
            select(
                registered_tables.c.source_id,
                registered_tables.c.schema_name,
                registered_tables.c.table_name,
                registered_tables.c.alias,
                registered_tables.c.domain_id,
                registered_tables.c.view_sql,
            ).where(registered_tables.c.id == table_id)
        )
    ).fetchone()
    if row is None:
        raise ValueError(f"table {table_id} is not registered")
    mapping = dict(row._mapping)
    return owned_kind(mapping) is not None or view_of(mapping) is not None


async def lineage_terms(conn: "Connection", table_id: int) -> dict[str, int]:
    """REQ-2141 (amended 2026-12-08, DERIVED BY LINEAGE): each column of ``table_id`` that traces
    by lineage (:func:`provisa.core.column_lineage.traced_columns`) to a column already grounded
    elsewhere, with the term that column grounds: a registered column's ref, or, for a column
    reading an entity's hub, the entity's term. Non-empty means the table proposes no new term."""
    out: dict[str, int] = {}
    for column, trace in (await traced_columns(conn, table_id)).items():
        if trace.hub_of is not None:
            term_id = (
                await conn.execute_core(
                    select(entities.c.term_id).where(entities.c.name == trace.hub_of)
                )
            ).scalar_one()
        else:
            term_id = (
                await conn.execute_core(
                    select(glossary_term_refs.c.term_id).where(
                        glossary_term_refs.c.table_id == trace.table_id,
                        glossary_term_refs.c.column_name == trace.column,
                    )
                )
            ).scalar_one_or_none()
        if term_id is not None:
            out[column] = term_id
    return out


async def own_grain(conn: "Connection", table_id: int) -> bool:
    """REQ-2141 (amended 2026-12-10, A KEYED VIEW PROPOSES ITS CLASS): whether ``table_id`` is
    keyed (:func:`table_key`) by columns carried through from its source by lineage
    (:func:`provisa.core.column_lineage.traced_columns`) that are not the whole key of the one
    table they trace to: a grain of its own (view_slowest_pages, one row per access_log
    request_id), which proposes its Class even when its columns trace. A view keyed by its
    source's key is that source's grain and joins its Class (dim_pet the "pet" of pets); a key
    carried from an entity's hub is that entity's."""
    key = await table_key(conn, table_id)
    if not key:
        return False
    traced = await traced_columns(conn, table_id)
    if not key <= set(traced):
        return False
    traces = [traced[c] for c in key]
    if any(t.hub_of is not None for t in traces):
        return False
    read = {t.table_id for t in traces}
    if len(read) == 1:
        [source] = read
        assert source is not None  # a trace names a table or a hub
        if {t.column for t in traces} == await table_key(conn, source):
            return False
    return True


class _Adopted(NamedTuple):
    """A view a domain adopted an entity's records as, and what its Class is decided by."""

    term_id: int | None  # the entity's term; None until a configuration has declared the entity
    in_service: bool  # the entity is there, and neither it nor the view is retired
    has_attributes: bool

    @property
    def class_term(self) -> int | None:
        """The Class the view is a table of, or None when it is of none."""
        return self.term_id if self.in_service and self.has_attributes else None


async def _adopted(conn: "Connection", table_id: int) -> _Adopted | None:
    """The adoption ``table_id`` is (``registered_tables.golden_record``), or None for every other
    table. REQ-2281 (amended 2026-12-29, ADOPTION ADMITS THE ENTITY TO THE MODEL): its Class is its
    entity's term when the entity has attributes, and it has none otherwise (REQ-2141, ADOPTED
    ENTITIES); neither its name nor its lineage decides it. A configuration registers its tables
    before it declares its entities, which settles the views adopting them (``declared.declare``)."""
    view = (
        await conn.execute_core(
            select(registered_tables.c.golden_record, registered_tables.c.retired).where(
                registered_tables.c.id == table_id
            )
        )
    ).one()
    if view.golden_record is None:
        return None
    entity = (
        await conn.execute_core(
            select(entities.c.term_id, entities.c.retired).where(
                entities.c.name == view.golden_record["entity"]
            )
        )
    ).one_or_none()
    if entity is None:
        return _Adopted(None, False, False)
    from provisa.entities.groundings import entity_attributes

    return _Adopted(
        entity.term_id,
        not view.retired and not entity.retired,
        bool(await entity_attributes(conn, entity.term_id)),
    )


async def _adopted_class(conn: "Connection", table_id: int, adopted: _Adopted) -> int | None:
    """The Class adopted view ``table_id`` is a table of (:func:`_adopted`): its entity's term. None
    when the entity has no attributes, and when its term holds attribute columns of its own, which
    the class_and_attribute finding reports (REQ-2141)."""
    term_id = adopted.class_term
    if term_id is None or await _non_key_refs(conn, term_id, also_grounding={table_id}):
        return None
    return term_id


async def _unclassed_keyed(conn: "Connection", concept: str, domain: str) -> set[int]:
    """The keyed tables of ``concept`` in ``domain`` with no Class term: each derives the
    concept's draft Class on its own sync (REQ-2141). An adopted view is not one: its entity
    decides its Class (:func:`_adopted`)."""
    rows = (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.class_name,
                registered_tables.c.alias,
                registered_tables.c.table_name,
                registered_tables.c.view_sql,
            ).where(
                registered_tables.c.domain_id == domain,
                registered_tables.c.class_term_id.is_(None),
                registered_tables.c.golden_record.is_(None),
            )
        )
    ).fetchall()
    return {r.id for r in rows if _concept(r) == concept and await table_key(conn, r.id)}


async def _derive_class(conn: "Connection", table_id: int, concept: str, domain: str) -> int | None:
    """Ground a keyed table in a draft Class term named for its concept (REQ-2141): the term of
    that name when it holds no non-key column ref (it may already ground other tables of the same
    concept), else a new one. None -- no draft -- when the concept is already a Property with
    non-key refs; the class_and_attribute finding reports that table. ``domain`` is the table's
    (REQ-1591).

    Every other keyed table of the concept in ``domain`` that has no Class yet derives this same
    term (tables of one concept share one term), so the refs their keys hold are the Class's keys,
    not non-key refs: a key a table gained after its first sync (assignments_by_breed.id, landed on
    "assignment" before it was a key) does not stop the concept becoming the Class.

    None for a table of the ontology schema (REQ-2163): its definition tables (_terms ...
    _closure) are the ontology itself, not instances of a Class, and a Class derived from one
    names the field its definition table takes (_closure's draft "closure", refused in every org)."""
    # REQ-2141 (amended 2026-12-08): nor for any table the ontology leaves out, nor (REQ-2282,
    # amended 2026-12-16) for a domain's library documents or sections table, nor (REQ-2281) for
    # an entity view.
    if await excluded_from_ontology(conn, table_id) or await library_table(conn, table_id):
        return None
    adopted = await _adopted(conn, table_id)
    term_id = (
        await _concept_class(conn, table_id, concept, domain)
        if adopted is None
        else await _adopted_class(conn, table_id, adopted)
    )
    if term_id is None:
        return None
    await conn.execute_core(
        update(registered_tables)
        .where(registered_tables.c.id == table_id)
        .values(class_term_id=term_id, class_term_derived=True)
    )
    return term_id


async def _concept_class(
    conn: "Connection", table_id: int, concept: str, domain: str
) -> int | None:
    """The Class a keyed table derives from its concept (:func:`_derive_class`), or None."""
    held = await _derivation_target(conn, concept, domain)
    # REQ-2141 (amended 2026-12-08, DERIVED BY LINEAGE): a table derived by lineage from columns
    # already grounded proposes no new term: it joins its concept's Class when there is one
    # (dim_pet the "pet" of pets), and is left with none otherwise. A draft term of the concept's
    # name that grounds no other table is no Class to join (amended 2026-12-09: a view registered
    # before its source proposed "customer region" for its own id column); a curated one is not
    # proposed by the table (TABLE PROPOSALS: a proposal is a grounding on a term no one has
    # curated), so the table joins it (the weblogs config's "slowest page").
    # REQ-2141 (amended 2026-12-10, A KEYED VIEW PROPOSES ITS CLASS): a view of its own grain
    # (:func:`own_grain`) proposes its Class all the same (view_slowest_pages "slowest page").
    if (
        await lineage_terms(conn, table_id)
        and (
            held is None
            or (
                not await _term_table_ids(conn, held) - {table_id}
                and not await _term_curated(conn, held)
            )
        )
        and not await own_grain(conn, table_id)
    ):
        return None
    if held is None:
        return await _find_or_create_term(conn, concept, domain)
    if await _non_key_refs(
        conn, held, also_grounding={table_id} | await _unclassed_keyed(conn, concept, domain)
    ):
        return None
    return held


async def rehome_keys(
    conn: "Connection",
    table_ids: "set[int]",
    *,
    keep: "frozenset[int]" = frozenset(),
    gave_way: "frozenset[int]" = frozenset(),
) -> None:
    """Re-settle the key refs of ``table_ids`` and of every table referring to one of them
    (REQ-2141): a key column's ref goes to the Class its key targets name; a ref on a Class that
    is no longer its key goes back to the Property its name derives. A ref on a curated Property
    stays, as a curated column term does. A soft identifier (:func:`_soft_identifiers`) a Class
    holds stays on it, but on a Class that has just stopped being its table's (``keep``, or
    ``gave_way``, a draft that gave way). The terms refs leave are settled, but for ``keep``.
    Run when a table's Class changes, when a relationship is saved or removed, and when a
    column's identifier tag is added or removed."""
    referring = (
        await conn.execute_core(
            select(relationships.c.source_table_id).where(
                relationships.c.target_table_id.in_(table_ids)
            )
        )
    ).fetchall()
    tables = set(table_ids) | {r.source_table_id for r in referring}
    # REQ-2141 (amended 2026-12-02): and every table with an undeclared key naming their concept.
    concepts = {await _concept_of(conn, t) for t in table_ids}
    columns = (
        await conn.execute_core(
            select(table_columns.c.table_id, table_columns.c.column_name, table_columns.c.alias)
        )
    ).fetchall()
    tables |= {
        c.table_id
        for c in columns
        if (found := key_word(c.alias or c.column_name)) is not None and found.concept in concepts
    }
    # REQ-2141 (amended 2026-12-07, PROJECTIONS AND DEMO GROUNDING): and every view projecting
    # the key of one of them, whose projected key is on that table's Class.
    views = (
        await conn.execute_core(
            select(registered_tables.c.id).where(registered_tables.c.view_sql.is_not(None))
        )
    ).fetchall()
    for view_id, projected in (await projected_keys_of(conn, [v.id for v in views])).items():
        if any(source in table_ids for source, _ in projected.values()):
            tables.add(view_id)
    # REQ-2141: a relationship keys its target (relationship.upsert marks the target column the
    # primary key), so a table its first sync found unkeyed -- employees, keyed only by
    # assignments.employee_id -- derives its draft Class here, as its sync would have.
    for table_id in sorted(tables):
        if await _class_term_of(conn, table_id) is None and await table_key(conn, table_id):
            await _derive_class(
                conn,
                table_id,
                await _concept_of(conn, table_id),
                await _table_domain(conn, table_id),
            )
    domains_before = await term_domains(conn)
    graph = await _load_graph(conn)
    left: set[int] = set()
    for table_id in sorted(tables):
        # REQ-2282 (amended 2026-12-16): a library table's refs are a steward's alone, and the
        # system moves none of them to a term it would derive.
        if await library_table(conn, table_id):
            continue
        # REQ-2141 (amended 2026-12-08, DERIVED BY LINEAGE): a traced column's ref is its source's.
        facts = await _key_facts(conn, table_id)
        targets = await _held_targets(conn, table_id, facts=facts)
        soft = facts.soft
        computed = await computed_names(conn, table_id)  # REQ-2378: stored on the table's row
        rows = (
            await conn.execute_core(
                select(
                    glossary_term_refs.c.id,
                    glossary_term_refs.c.term_id,
                    glossary_term_refs.c.column_name,
                    table_columns.c.alias,
                    registered_tables.c.alias.label("table_alias"),
                    registered_tables.c.table_name,
                    registered_tables.c.view_sql,
                    registered_tables.c.domain_id,
                )
                .outerjoin(
                    table_columns,
                    (table_columns.c.table_id == glossary_term_refs.c.table_id)
                    & (table_columns.c.column_name == glossary_term_refs.c.column_name),
                )
                .join(registered_tables, glossary_term_refs.c.table_id == registered_tables.c.id)
                .where(
                    glossary_term_refs.c.table_id == table_id,
                    table_columns.c.id.is_not(None)
                    | glossary_term_refs.c.column_name.in_(computed),
                )
            )
        ).fetchall()
        for r in rows:
            node = graph.terms.get(r.term_id)
            # a term just ungrounded (``keep``) held its refs as a Class
            held_is_class = r.term_id in keep or bool(await _term_table_ids(conn, r.term_id))
            # REQ-2141 (amended 2026-12-07): a Class holds a soft identifier wherever it lives.
            if held_is_class and r.column_name in soft and r.term_id not in keep | gave_way:
                continue
            target = targets.get(r.column_name)
            if target is None:
                if not held_is_class:
                    continue  # a Property, where a column with no key belongs
                target = await _property_term(
                    conn,
                    r.alias or r.column_name,
                    table_business_name(r.table_alias, r.table_name, view=r.view_sql is not None),
                    r.domain_id,
                )
            elif not held_is_class and node is not None and _is_curated(graph, node):
                continue
            if target != r.term_id:
                await conn.execute_core(
                    update(glossary_term_refs)
                    .where(glossary_term_refs.c.id == r.id)
                    .values(term_id=target)
                )
                left.add(r.term_id)
    if left - keep:
        await _settle_terms(conn, left - keep, domains_before=domains_before)


async def sync_table_refs(
    conn: "Connection",
    table_id: int,
    columns: "list[tuple[str, str]]",
    *,
    domain: str,
    table_context: str | None = None,
) -> None:
    """Reconcile one table's refs with its current column set (:func:`_sync_refs`), then resync
    every table whose definition reads it (:func:`_resync_readers`), in the caller's
    transaction."""
    await _sync_refs(conn, table_id, columns, domain=domain, table_context=table_context)
    await _resync_readers(conn, table_id)


async def _sync_refs(
    conn: "Connection",
    table_id: int,
    columns: "list[tuple[str, str]]",
    *,
    domain: str,
    table_context: str | None = None,
) -> None:
    """Reconcile one table's refs with its current column set, in the caller's transaction.

    ``columns`` pairs each column's physical name -- the ref's identity, which is what a query
    compiles against -- with its BUSINESS name, the alias when the modeller gave it one. The term
    derives from the business name (REQ-1581): aliasing ``usr_nm`` to ``user name`` is the stronger
    move than renaming the term it produced, because the alias travels with the data to every
    surface, while a term rename corrects one catalog entry and leaves the column still reading
    ``usr_nm`` to the next agent.

    New columns create-or-link terms by deterministic normalization (relinking a
    deprecated term revives it); departed columns drop their refs and the affected
    terms are settled under the remove-or-deprecate rule, which keeps any term a
    curator has worked on. A re-aliased column re-derives, so the glossary follows the model --
    but only while the term it currently points at is still an untouched draft. Once a curator
    has defined, related, or staffed that term, the link is their work and an alias edit does not
    move it. ``table_context`` is the
    table's business name -- it qualifies TOO-GENERIC phrases (employees.first_name ->
    "employee first name") so unrelated tables' name/date/id columns never over-merge.
    """
    # REQ-1387 (THE TECHNICAL TAG EXCLUDES): a column tagged technical holds no ref. Left out of
    # the current set, an excluded column's existing ref departs and its term settles as for any
    # departed column; an untagged column is new again and derives its term.
    excluded = await excluded_columns(conn, table_id)
    columns = [c for c in columns if c[0] not in excluded]
    existing = {
        r.column_name: r.term_id
        for r in (
            await conn.execute_core(
                select(glossary_term_refs.c.column_name, glossary_term_refs.c.term_id).where(
                    glossary_term_refs.c.table_id == table_id
                )
            )
        ).fetchall()
    }
    # REQ-1591: taken BEFORE any ref is dropped. A term's domains are derived from its refs, so
    # by the time the settle decides to deprecate one there is nothing left to derive them from.
    domains_before = await term_domains(conn)
    # REQ-2141 (amended 2026-12-08): a table the ontology leaves out derives no term and grounds
    # none. Every ref it holds departs and its Class, derived or declared, is withdrawn; the terms
    # they leave settle like any term left grounding nothing (a draft goes, a curated one is kept).
    withdrawn: set[int] = set()
    left_out = await excluded_from_ontology(conn, table_id)
    if left_out:
        columns = []
        table_context = None
        held_class = await _class_term_of(conn, table_id)
        if held_class is not None:
            await conn.execute_core(
                update(registered_tables)
                .where(registered_tables.c.id == table_id)
                .values(class_term_id=None, class_term_derived=False)
            )
            withdrawn.add(held_class)
    # REQ-2141 (amended 2026-12-08, DERIVED BY LINEAGE): a table whose columns trace by lineage
    # to columns already grounded proposes no new term. Each traced column's ref is on the term its
    # source column grounds; a column that traces to nothing holds no ref. Only a table with no
    # traceable source derives terms below.
    placed: set[str] = set()
    # REQ-2282 (amended 2026-12-16): a domain's library documents and sections table derives no
    # Class and no column term. What a steward made stays: a Class they grounded and a ref on a
    # term they curated. A ref or a Class the system derived on a blank draft departs, and its
    # term settles like any term left grounding nothing.
    if not left_out and await library_table(conn, table_id):
        columns = []
        table_context = None
        if existing:
            held_graph = await _load_graph(conn)
            # REQ-1387 (THE TECHNICAL TAG EXCLUDES) holds here too: a technical column keeps no
            # ref, a curated term's included (REQ-2281: an entity view's columns are technical).
            placed = {
                c
                for c, t in existing.items()
                if c not in excluded
                and t in held_graph.terms
                and _is_curated(held_graph, held_graph.terms[t])
            }
        held_class = await _class_term_of(conn, table_id)
        if (
            held_class is not None
            and await _class_derived(conn, table_id)
            and not await _term_curated(conn, held_class)
        ):
            await conn.execute_core(
                update(registered_tables)
                .where(registered_tables.c.id == table_id)
                .values(class_term_id=None, class_term_derived=False)
            )
            withdrawn.add(held_class)
    # REQ-2281 (amended 2026-12-29): an adopted view leaves a Class the system gave it when its
    # entity stands for another term or has no attributes any more, and when it is removed; a
    # person's stays.
    adopted = None if left_out else await _adopted(conn, table_id)
    if adopted is not None:
        held_class = await _class_term_of(conn, table_id)
        if (
            held_class is not None
            and held_class != adopted.class_term
            and await _class_derived(conn, table_id)
        ):
            await conn.execute_core(
                update(registered_tables)
                .where(registered_tables.c.id == table_id)
                .values(class_term_id=None, class_term_derived=False)
            )
            withdrawn.add(held_class)
    lineage = await lineage_terms(conn, table_id) if columns else {}
    if lineage:
        # REQ-1387 (amended 2026-12-10): a term a person grounded on a column keeps that ref on
        # resync, a column that traces to nothing included. A person's term is a curated one (a
        # draft made from the column's description carries it as its definition); a ref sync
        # derived itself, on a blank term, still departs.
        untraced_held = [c for c, _ in columns if c not in lineage and c in existing]
        if untraced_held:
            held_graph = await _load_graph(conn)
            placed = {
                c
                for c in untraced_held
                if existing[c] in held_graph.terms
                and _is_curated(held_graph, held_graph.terms[existing[c]])
            }
        columns = [c for c in columns if c[0] in lineage]
        # REQ-2141 (amended 2026-12-09): a table registered before its source was grounded
        # proposed its own draft Class then; traced now, it proposes nothing new, so a draft only
        # it grounds is withdrawn and settles with the refs it leaves. A Class another table
        # grounds too (its concept's, which it joined) stays, and so does a curated term it
        # joined (TABLE PROPOSALS: a grounding on a curated term is no proposal).
        # REQ-2141 (amended 2026-12-10, A KEYED VIEW PROPOSES ITS CLASS): but a view of its own
        # grain (:func:`own_grain`) keeps the Class it proposed.
        held_class = await _class_term_of(conn, table_id)
        if (
            held_class is not None
            and adopted is None
            and await _derived_here_only(conn, table_id, held_class)
            and not await _term_curated(conn, held_class)
            and not await own_grain(conn, table_id)
        ):
            await conn.execute_core(
                update(registered_tables)
                .where(registered_tables.c.id == table_id)
                .values(class_term_id=None, class_term_derived=False)
            )
            withdrawn.add(held_class)
    if adopted is not None and adopted.term_id is not None and not adopted.in_service:
        # "With no adopted view and no other table the term is a Concept again" (REQ-2281): the
        # columns carried from the entity's hub leave its term with the view. A ref a person put on
        # another term is theirs and stays (REQ-2248).
        columns = [c for c in columns if lineage.get(c[0]) != adopted.term_id]
        held_graph = await _load_graph(conn)
        placed |= {
            c
            for c, t in existing.items()
            if c not in excluded
            and t != adopted.term_id
            and t in held_graph.terms
            and _is_curated(held_graph, held_graph.terms[t])
        }
    current = {physical for physical, _ in columns} | placed
    departed = [c for c in existing if c not in current]
    if departed:
        await conn.execute_core(
            _delete(glossary_term_refs).where(
                (glossary_term_refs.c.table_id == table_id)
                & (glossary_term_refs.c.column_name.in_(departed))
            )
        )
    orphaned = {existing[c] for c in departed} | withdrawn
    # REQ-2141 (TABLE PROPOSALS, KEYS ON THE CLASS): the table's Class term -- its grounding, or a
    # draft derived now from its concept -- and the key columns whose refs belong on a Class.
    if await _class_term_of(conn, table_id) is None and table_context is not None:
        if await table_key(conn, table_id):
            await _derive_class(conn, table_id, await _concept_of(conn, table_id), domain)
    facts = await _key_facts(conn, table_id)
    targets = {**await _class_targets(conn, table_id, facts=facts), **lineage}
    soft = facts.soft
    graph = await _load_graph(conn) if existing else None
    for physical, business in columns:
        target = targets.get(physical)
        wanted = normalize_term(business, table_context=table_context)
        held = existing.get(physical)
        if held is not None:
            assert graph is not None
            node = graph.terms.get(held)
            if node is None or held == target:
                continue
            on_class = held in {t for t in targets.values()} or bool(
                await _term_table_ids(conn, held)
            )
            # REQ-2141 (amended 2026-12-07): a Class holds a soft identifier wherever it lives.
            if physical in soft and await _term_table_ids(conn, held):
                continue
            if (
                target is None
                and not on_class
                and (_is_curated(graph, node) or node["name"] == wanted)
            ):
                continue
            if target is not None and not on_class and _is_curated(graph, node):
                continue
            orphaned.add(held)
        # a key is its Class's, whatever the column is called; any other column is a Property
        term_id = (
            target
            if target is not None
            else await _property_term(conn, business, table_context, domain)
        )
        await conn.upsert(
            glossary_term_refs,
            {"term_id": term_id, "table_id": table_id, "column_name": physical},
            index_elements=["table_id", "column_name"],
            update_columns=["term_id"],
        )
        orphaned.discard(term_id)
    if adopted is not None and adopted.term_id is not None:
        # Its entity stands on the term, so it is a Concept again, never deprecated or dropped.
        orphaned.discard(adopted.term_id)
    if orphaned:
        await _settle_terms(conn, orphaned, domains_before=domains_before)


async def lacks_computed_ref(conn: "Connection", table_id: int) -> bool:
    """Whether a computed column of the table (REQ-2378) has no ref: one of a table no save has
    synced since its computed columns are grounded, or of a table whose sync gives it none."""
    held = await conn.execute_core(
        select(glossary_term_refs.c.column_name).where(glossary_term_refs.c.table_id == table_id)
    )
    return not set(await computed_names(conn, table_id)) <= {r.column_name for r in held.fetchall()}


async def resync_table_refs(conn: "Connection", table_id: int) -> None:
    """Reconcile the table's refs from its stored columns, as its registration does -- for a
    change to the table's ontology exclusion (REQ-1387), which moves no column -- then resync
    every table whose definition reads it (:func:`_resync_readers`)."""
    await _resync_refs(conn, table_id)
    await _resync_readers(conn, table_id)


async def _resync_readers(conn: "Connection", table_id: int) -> None:
    """REQ-2141 (amended 2026-12-09, DERIVED BY LINEAGE: "a view or copy registered before its
    source was grounded is resynced after the source syncs, so its refs move onto the source's
    terms"): resync each table whose definition reads ``table_id``, and each reading one of those
    (:func:`provisa.core.column_lineage.reading_tables`), once each, every table after the tables
    it reads -- a view of a view takes its refs from the view's refs as they now stand."""
    reads: dict[int, set[int]] = {}
    pending = [table_id]
    while pending:
        read = pending.pop()
        for reader in await reading_tables(conn, read):
            if reader == table_id:
                continue
            if reader not in reads:
                reads[reader] = set()
                pending.append(reader)
            reads[reader].add(read)
    order = TopologicalSorter({t: r - {table_id} for t, r in reads.items()})
    for reader in order.static_order():
        await _resync_refs(conn, reader)


async def _resync_refs(conn: "Connection", table_id: int) -> None:
    """Reconcile the table's refs from its stored columns (:func:`_sync_refs`)."""
    row = (
        await conn.execute_core(
            select(
                registered_tables.c.alias,
                registered_tables.c.table_name,
                registered_tables.c.view_sql,
                registered_tables.c.domain_id,
            ).where(registered_tables.c.id == table_id)
        )
    ).fetchone()
    if row is None:
        raise ValueError(f"table {table_id} is not registered")
    stored = (
        await conn.execute_core(
            select(table_columns.c.column_name, table_columns.c.alias)
            .where(
                (table_columns.c.table_id == table_id)
                & table_columns.c.native_filter_type.is_(None)
                & ~table_columns.c.column_name.startswith("_nf_")
            )
            .order_by(table_columns.c.id)
        )
    ).fetchall()
    await _sync_refs(
        conn,
        table_id,
        [
            *((c.column_name, c.alias or c.column_name) for c in stored),
            *((name, name) for name in await computed_names(conn, table_id)),  # REQ-2378
        ],
        domain=row.domain_id,
        table_context=_business(row),
    )


@dataclass(frozen=True)
class RemovalSnapshot:
    """What a deletion path reads BEFORE it removes rows its refs depend on (REQ-1591): every
    term's domains, and the terms holding column refs. The sweep after it settles the terms that
    held refs and hold none now; a term that never held one is a Concept and is not settled."""

    domains: dict[int, set[str]]
    held_refs: frozenset[int]


async def before_ref_removal(conn: "Connection") -> RemovalSnapshot:
    held = {
        r.term_id
        for r in (
            await conn.execute_core(select(glossary_term_refs.c.term_id).distinct())
        ).fetchall()
    }
    # REQ-2141: a Class holds its tables' keys, but only a draft is derived and goes with
    # them; a declared or curated Class is kept, a Concept again.
    grounded = {
        r.term_id for r in (await conn.execute_core(_class_term_ids().distinct())).fetchall()
    }
    curated = grounded - await draft_class_terms(conn)
    return RemovalSnapshot(await term_domains(conn), frozenset(held - curated))


async def sweep_refless_terms(conn: "Connection", *, before: RemovalSnapshot) -> None:
    """Settle every term that held refs before a deletion and holds none now (FK-cascade paths).

    Table/source deletion and config purges remove registered_tables rows out of this
    repository's sight; the deletion paths call this afterwards so those terms still get
    the remove-or-deprecate rule. Refs are pruned here by a departed-table probe rather
    than FK cascade, because the SQLite backend runs without PRAGMA foreign_keys and its
    cascades never fire.

    ``before`` is :func:`before_ref_removal`, taken BEFORE the caller deleted the rows, and is
    required rather than computed here (REQ-1591): a term's domains are derived by joining its
    refs to ``registered_tables``, so once the caller has removed the table row there is nothing
    left to derive from and a snapshot taken here would already be empty. It also says which
    terms held refs: a term with none is a Concept unless it lost them (REQ-2141). Requiring it
    makes the ordering a caller cannot skip — a new deletion path has to take the snapshot to
    compile.
    """
    await conn.execute_core(
        _delete(glossary_term_refs).where(
            ~glossary_term_refs.c.table_id.in_(select(registered_tables.c.id))
        )
    )
    still = {
        r.term_id
        for r in (
            await conn.execute_core(select(glossary_term_refs.c.term_id).distinct())
        ).fetchall()
    }
    lost = set(before.held_refs) - still
    if lost:
        await _settle_terms(conn, lost, domains_before=before.domains)


async def _derivation_target(conn: "Connection", name: str, domain: str) -> int | None:
    """The existing term a ref derived in ``domain`` joins by name (REQ-1591): the term of that
    name in the ref's own domain (or one with no domains); else, under THE COMBINED MODEL, the
    only term of that name, which then spans both domains. Several elsewhere and none here: no
    term -- choosing among another domain's same-named terms would be a guess, and a new term in
    this domain collides with none of them."""
    found = await terms_named(conn, name)
    here = [t for t, held in found.items() if domain in held] or [
        t for t, held in found.items() if not held
    ]
    if here:
        return min(here)
    return next(iter(found)) if len(found) == 1 else None


async def keep_in_service(conn: "Connection", term_id: int) -> bool:
    """Revive a term the model deprecated when it lost its last column (:func:`_settle_terms`):
    something names it again -- a column ref deriving it, a classification kind (REQ-2147). A
    curator's deprecation (``deprecation_asserted``) is not this flag and is left alone. True when
    the term was deprecated so. The save passes the consequences gate (REQ-1969) as every save of
    a term does; it neither deletes the term nor takes anything out of it."""
    assessment = await assess(conn, Change(ObjectRef("glossary_term", term_id)))
    if not assessment.passes(None):
        raise RuntimeError(
            f"glossary term {term_id}: the consequences gate did not pass keeping it in service "
            f"({assessment.verdict.value})"
        )
    result = await conn.execute_core(
        update(glossary_terms)
        .where(glossary_terms.c.id == term_id, glossary_terms.c.deprecated.is_(True))
        .values(deprecated=False, changed_at=_now())
    )
    return (result.rowcount or 0) > 0


async def _find_or_create_term(conn: "Connection", name: str, domain: str) -> int:
    """Attach a column ref's term by name, told apart by the ref's ``domain`` (REQ-1591),
    creating it if needed; a deprecated one is revived. (Its role follows from the ref it gains:
    REQ-2141.)"""
    term_id = await _derivation_target(conn, name, domain)
    if term_id is not None:
        await keep_in_service(conn, term_id)
        return term_id
    return await conn.insert_returning(
        glossary_terms, {"name": name, "deprecated": False, "changed_at": _now()}, returning="id"
    )


async def _settle_terms(
    conn: "Connection", term_ids: set[int], *, domains_before: dict[int, set[str]]
) -> set[int]:
    """Apply the remove-or-deprecate rule to each candidate that is refless and rooted-born.

    Returns the ids that were removed, so a caller holding a reference to one of them
    (the admin surface, whose client has the losing term open) can be told it is gone
    rather than discovering it as a 404 on the next read.

    ``domains_before`` is the caller's snapshot of every term's domains taken BEFORE it dropped
    the refs that brought us here (REQ-1591). A term kept by this rule has no refs left to derive
    its domains from, so the snapshot is stamped onto it here; without that stamp a deprecated or
    retired term becomes unscoped, and the curators who owned it lose the right to touch it.
    """
    removed: set[int] = set()
    if not term_ids:
        return removed
    graph = await _load_graph(conn)
    for term_id in sorted(term_ids):
        node = graph.terms.get(term_id)
        if node is None or node["deprecated"] or node["rooted"]:
            continue
        if _is_curated(graph, node) or _dangling_grows(graph, term_id):
            await conn.execute_core(
                update(glossary_terms)
                .where(glossary_terms.c.id == term_id)
                .values(deprecated=True, changed_at=_now())
            )
            await set_declared_domains(conn, term_id, domains_before.get(term_id, set()))
            node["deprecated"] = True
        else:
            # The term lost its last ref, so nothing blocks it; its edges, domain links and
            # experts go with it (the inventory's parts — no cascade is relied on). REQ-2248
            # (ruling 2026-11-15): this sweep of a derived term nothing names REMOVES it; it is
            # derived from columns, not a person's object, so it is not retired.
            await remove_parts(conn, ObjectRef("glossary_term", term_id))
            await conn.execute_core(_delete(glossary_terms).where(glossary_terms.c.id == term_id))
            graph.remove(term_id)
            removed.add(term_id)
    return removed


def _is_concept(node: dict) -> bool:
    """A Concept, in service: rooted in no column and no table, and not a deprecated term that
    lost its columns (REQ-2141)."""
    return not node["rooted"] and not node["deprecated"]


class _TermGraph:
    """In-memory term graph for the dangling-abstract-term reachability check."""

    def __init__(
        self,
        terms: dict[int, dict],
        edges: list[tuple[int, int, str]],
        metric_grounds: "dict[int, list[str]] | None" = None,
        found_in_text: "frozenset[int]" = frozenset(),
    ):
        self.terms = terms
        self.edges = edges
        # REQ-1387 (amended 2026-12-19, A METRIC GROUNDS ITS TERM): the metrics grounding each
        # term, by name. They root the term for its grounding only, never its ``rooted`` flag:
        # the term is still a Concept (REQ-2141), and settling its refs is unchanged.
        self.metric_grounds = metric_grounds or {}
        # REQ-2281 (amended 2026-12-27, ONE KIND OF ENTITY): the terms whose entity holds names
        # found in text, a source like any other. They root the term as a metric does.
        self.found_in_text = found_in_text

    def remove(self, term_id: int) -> None:
        self.terms.pop(term_id, None)
        self.edges = [e for e in self.edges if term_id not in (e[0], e[1])]

    def dangling(
        self,
        excluded: frozenset[int] = frozenset(),
        extra_roots: frozenset[int] = frozenset(),
    ) -> set[int]:
        """Concept terms (in service, rooted in nothing) with no undirected path to any rooted term.

        ``extra_roots`` counts the named terms as rooted regardless of refs — the settle
        baseline treats the candidate term as still-anchoring (it was rooted until the
        operation being judged), so its dependents never read as "already dangling".
        """
        adjacency: dict[int, set[int]] = {}
        for a, b, _ in self.edges:
            if a in excluded or b in excluded:
                continue
            adjacency.setdefault(a, set()).add(b)
            adjacency.setdefault(b, set()).add(a)
        frontier = [
            tid
            for tid, node in self.terms.items()
            if tid not in excluded and (node["rooted"] or tid in extra_roots)
        ]
        reached = set(frontier)
        while frontier:
            nxt = frontier.pop()
            for neighbor in adjacency.get(nxt, ()):
                if neighbor not in reached:
                    reached.add(neighbor)
                    frontier.append(neighbor)
        return {
            tid
            for tid, node in self.terms.items()
            if _is_concept(node) and tid not in excluded and tid not in reached
        }


async def _load_graph(conn: "Connection") -> _TermGraph:
    term_rows = (
        await conn.execute_core(
            select(
                glossary_terms.c.id,
                glossary_terms.c.name,
                glossary_terms.c.deprecated,
                glossary_terms.c.retired,
                glossary_terms.c.definition,
                glossary_terms.c.approved,
                glossary_terms.c.deprecation_asserted,
                glossary_terms.c.iri,
            )
        )
    ).fetchall()
    ref_rows = (await conn.execute_core(select(glossary_term_refs.c.term_id))).fetchall()
    counts: dict[int, int] = {}
    for r in ref_rows:
        counts[r.term_id] = counts.get(r.term_id, 0) + 1
    # REQ-1387 (GROUNDED TO A TABLE): a term grounding a table is rooted as one holding a column.
    classes = {
        r.term_id for r in (await conn.execute_core(_class_term_ids().distinct())).fetchall()
    }
    # REQ-2385 (amended 2026-12-08): a value ref is data for its term, as a column ref is.
    valued = {
        r.term_id
        for r in (
            await conn.execute_core(select(glossary_term_value_refs.c.term_id).distinct())
        ).fetchall()
    }
    edge_rows = (
        await conn.execute_core(
            select(
                glossary_term_edges.c.from_term_id,
                glossary_term_edges.c.to_term_id,
                glossary_term_edges.c.rel_type,
            ).where(_CONFIRMED)
        )
    ).fetchall()
    expert_rows = (
        await conn.execute_core(select(glossary_term_experts.c.term_id).distinct())
    ).fetchall()
    with_experts = {r.term_id for r in expert_rows}
    linked = {link.term_id for link in await _command_links(conn)}  # REQ-2178
    # REQ-2145: a tag on a term is a curator's.
    tagged = {
        r.term_id
        for r in (
            await conn.execute_core(
                select(tag_assignments.c.term_id)
                .where(tag_assignments.c.object_type == "term")
                .distinct()
            )
        ).fetchall()
    }
    terms = {
        r.id: {
            "id": r.id,
            "name": r.name,
            "deprecated": bool(r.deprecated),
            "retired": bool(r.retired),
            "definition": r.definition,
            "approved": bool(r.approved),
            "deprecation_asserted": bool(r.deprecation_asserted),
            "iri": r.iri,
            "has_expert": r.id in with_experts,
            "has_command": r.id in linked,
            "tagged": r.id in tagged,
            "ref_count": counts.get(r.id, 0),
            "rooted": counts.get(r.id, 0) > 0 or r.id in classes or r.id in valued,
        }
        for r in term_rows
    }
    return _TermGraph(
        terms,
        [(r.from_term_id, r.to_term_id, r.rel_type) for r in edge_rows],
        await metric_groundings_of(conn),
        await _found_in_text(conn),
    )


async def _found_in_text(conn: "Connection") -> frozenset[int]:
    """The terms whose entity in service holds the names found in text of a type (REQ-2282)."""
    from provisa.core.schema_org import entities

    stmt = select(entities.c.term_id).where(
        entities.c.text_type.is_not(None) & entities.c.retired.is_(False)
    )
    return frozenset(r.term_id for r in (await conn.execute_core(stmt)).fetchall())


async def metric_groundings_of(conn: "Connection") -> dict[int, list[str]]:
    """Each term a metric grounds, with the metrics grounding it (REQ-1387, amended 2026-12-19):
    the metrics in service naming a term (REQ-2243) whose expression reads a registered table,
    by its virtual name (alias, else table name), as ``dataset_metrics`` resolves one."""
    named = (
        await conn.execute_core(
            select(metrics.c.name, metrics.c.expression, metrics.c.term_id).where(
                metrics.c.term_id.is_not(None), metrics.c.retired.is_(False)
            )
        )
    ).fetchall()
    if not named:
        return {}
    tables = {
        r.alias or r.table_name
        for r in (
            await conn.execute_core(
                select(registered_tables.c.table_name, registered_tables.c.alias)
            )
        ).fetchall()
    }
    return metric_groundings(((r.name, r.expression, r.term_id) for r in named), tables)


async def _metric_table_refs(conn: "Connection") -> list[dict]:
    """Each (term, metric, table) a metric grounds its term through (REQ-1387, amended
    2026-12-19): the registered tables, by config identity, whose virtual name the metric's
    expression reads, for the metrics :func:`metric_groundings_of` finds grounding a term."""
    from provisa.compiler.metric_expand import metric_reference_tables

    grounding = await metric_groundings_of(conn)
    if not grounding:
        return []
    by_name: dict[str, list[dict]] = {}
    for r in (
        await conn.execute_core(
            select(
                registered_tables.c.source_id,
                registered_tables.c.schema_name,
                registered_tables.c.table_name,
                registered_tables.c.alias,
            )
        )
    ).fetchall():
        by_name.setdefault(r.alias or r.table_name, []).append(
            {"source_id": r.source_id, "schema_name": r.schema_name, "table_name": r.table_name}
        )
    expressions = {
        r.name: r.expression
        for r in (
            await conn.execute_core(
                select(metrics.c.name, metrics.c.expression).where(
                    metrics.c.name.in_([m for names in grounding.values() for m in names])
                )
            )
        ).fetchall()
    }
    return [
        {"term_id": term_id, "metric": name, **table}
        for term_id, names in sorted(grounding.items())
        for name in names
        for read in metric_reference_tables(name, expressions[name])
        for table in by_name.get(read, [])
    ]


def _rooted(graph: _TermGraph) -> set[int]:
    """The terms holding data for grounding (REQ-1387): those holding a column, a value or a
    table, those a metric grounds (amended 2026-12-19, A METRIC GROUNDS ITS TERM), and those whose
    entity holds names found in text (REQ-2281, amended 2026-12-27, ONE KIND OF ENTITY)."""
    return {tid for tid, node in graph.terms.items() if node["rooted"]} | {
        tid for tid in (*graph.metric_grounds, *graph.found_in_text) if tid in graph.terms
    }


async def grounding(conn: "Connection") -> dict[int, str]:
    """Every term's grounding (REQ-1387): grounded, grounded_pending or not_grounded. Every term
    holding a ref -- to a column or a table -- is rooted here; the exporter runs the same rule over
    its own, narrower notion of rooted (only refs whose column actually publishes)."""
    graph = await _load_graph(conn)
    return term_grounding(graph.terms.values(), graph.edges, _rooted(graph))


async def grounded_ids(conn: "Connection") -> set[int]:
    """Ids of terms with a path to data over in-service terms, whatever the statuses on it:
    every term whose grounding is not not_grounded."""
    graph = await _load_graph(conn)
    return grounded_term_ids(graph.terms.values(), graph.edges, _rooted(graph))


async def agent_visible(conn: "Connection") -> AgentView:
    """What an agent may see of the term graph (REQ-1387): ``core.glossary.agent_view``."""
    graph = await _load_graph(conn)
    return agent_view(graph.terms.values(), graph.edges, _rooted(graph))


async def pending_on(conn: "Connection") -> dict[int, list[int]]:
    """For each grounded_pending term, the draft terms whose approval alone grounds it."""
    graph = await _load_graph(conn)
    return approvals_that_ground(graph.terms.values(), graph.edges, _rooted(graph))


def _is_curated(graph: _TermGraph, node: dict) -> bool:
    """True when a term carries curator work that losing its last column must not destroy.

    A derived term is born blank, so a definition, a relationship, or a named expert can only
    have come from a person; deleting the row would discard that silently and the next
    registration of the same column would put a blank term in its place. Such a term is
    deprecated instead — kept, out of service, and revived by ``_find_or_create_term`` if its
    column comes back. ``retired`` counts too: a curator's withdrawal is itself the work, and so
    does a tag on the term (REQ-2145): sync never re-derives the term's columns away from it.
    So does a link to a command (REQ-2178), a steward's as an expert is.
    So does an IRI (REQ-2237): a steward aligned the term with an imported concept as the same
    entity, and that alignment is lost with the row.
    """
    return bool(
        (node["definition"] or "").strip()
        or node["iri"]
        or node["retired"]
        or node["has_expert"]
        or node["has_command"]
        or node["tagged"]
        or any(node["id"] in (a, b) for a, b, _ in graph.edges)
    )


async def _term_curated(conn: "Connection", term_id: int) -> bool:
    """Whether ``term_id`` carries curator work (:func:`_is_curated`)."""
    graph = await _load_graph(conn)
    return _is_curated(graph, graph.terms[term_id])


def _dangling_grows(graph: _TermGraph, term_id: int) -> bool:
    """True when removing ``term_id`` would newly disconnect an abstract term from all roots."""
    kept = graph.dangling(extra_roots=frozenset({term_id}))
    removed = graph.dangling(excluded=frozenset({term_id}))
    return bool(removed - kept)


# ---------------------------------------------------------------------------
# Curation (admin surface)
# ---------------------------------------------------------------------------


_SEARCH_TOKEN = re.compile(r'(-?)"([^"]*)"|(-?)(\()|(\))|([^\s()]+)')


@dataclass(frozen=True)
class SearchItem:
    """One item of a page search: its text, lower-cased, and whether it must not be found."""

    text: str
    excluded: bool = False


@dataclass(frozen=True)
class SearchGroup:
    """REQ-2143 (PARENTHESES GROUP ITEMS): a parenthesised group of a page search: the search
    inside it, and whether it must not hold."""

    groups: "list[list[SearchItem | SearchGroup]]"
    excluded: bool = False


SearchGroups = list[list[SearchItem | SearchGroup]]


def _search_tokens(q: str) -> list[SearchItem | str]:
    """The search's tokens (items, "or", "(", "-(", ")"), an unmatched parenthesis dropped."""
    out: list[SearchItem | str] = []
    open_at: list[int] = []
    matched: set[int] = set()
    for sign, phrase, paren_sign, opening, closing, word in _SEARCH_TOKEN.findall(q):
        if opening:
            open_at.append(len(out))
            out.append("-(" if paren_sign else "(")
            continue
        if closing:
            if open_at:
                matched.update((open_at.pop(), len(out)))
                out.append(")")
            continue
        if word:
            word = word.replace('"', "")
            if word.lower() == "or":
                out.append("or")
                continue
            excluded = word.startswith("-")
            text = word[1:] if excluded else word
        else:
            excluded, text = sign == "-", phrase
        text = text.strip().lower()
        if text:
            out.append(SearchItem(text, excluded))
    return [t for i, t in enumerate(out) if t not in ("(", "-(", ")") or i in matched]


def search_items(q: str) -> SearchGroups:
    """REQ-2143 (PAGE SEARCH USES THE WEB-SEARCH SYNTAX): a page search as it is read, the same
    rule as the page filters and the Ontology View's graph (searchItems.ts). Every group must hold,
    and a group holds when any of its terms does. Items separated by spaces are each a group; the
    word or (unquoted, any case) joins the items either side of it into one; an item with a leading
    - must not be found; a phrase in double quotes is one item, spaces and all. A leading, trailing
    or doubled or, a lone -, and stray quote marks are dropped. (Amended 2026-12-10, PARENTHESES
    GROUP ITEMS:) parentheses group items, read by the same rules inside, and a group stands where
    an item does; groups nest; a - before a group excludes it; a parenthesis inside quotes is text;
    an unmatched parenthesis is dropped."""
    toks = _search_tokens(q)
    at = 0

    def level() -> SearchGroups:
        nonlocal at
        groups: SearchGroups = []
        either = False
        while at < len(toks):
            t = toks[at]
            at += 1
            if t == ")":
                break
            if t == "or":
                either = bool(groups)
                continue
            term: SearchItem | SearchGroup
            if isinstance(t, SearchItem):
                term = t
            else:
                inner = level()
                if not inner:
                    continue
                term = SearchGroup(inner, t == "-(")
            if either:
                groups[-1].append(term)
            else:
                groups.append([term])
            either = False
        return groups

    return level()


def _search_where(groups: SearchGroups) -> Any:
    """The terms holding ``groups``: an item is found in the name or the definition, whatever its
    case, its own % _ and \\ taken literally; a group holds when all its groups do."""

    def found(t: SearchItem | SearchGroup) -> Any:
        if isinstance(t, SearchGroup):
            held = _search_where(t.groups)
        else:
            pattern = "%" + re.sub(r"([\\%_])", r"\\\1", t.text) + "%"
            held = glossary_terms.c.name.ilike(pattern, escape="\\") | func.coalesce(
                glossary_terms.c.definition, ""
            ).ilike(pattern, escape="\\")
        return ~held if t.excluded else held

    return and_(*(or_(*(found(t) for t in g)) for g in groups))


async def list_terms(
    conn: "Connection",
    *,
    q: str | None = None,
    include_deprecated: bool = True,
    domains: "frozenset[str] | None" = None,
) -> list[dict]:
    """List terms, optionally narrowed to those touching ``domains`` (REQ-1591).

    ``None`` means no narrowing — the caller's role is unlimited, the deployment is in
    single-domain mode, or every domain is selected — and is a different answer from an empty
    set, which admits only the unscoped terms and the enterprise-wide ones. Narrowing happens here
    rather than in the router because ``q`` searches over the same rows and the two must not
    disagree about the population.

    REQ-1592: the rule is ``readable_term``, not ``within_domains`` — a term scoped to ``*`` is the
    org's shared vocabulary and is listed for everyone, whatever the caller's domains.
    """
    stmt = select(glossary_terms)
    groups = search_items(q or "")
    if groups:
        stmt = stmt.where(_search_where(groups))
    if not include_deprecated:
        stmt = stmt.where(~glossary_terms.c.deprecated)
    rows = (await conn.execute_core(stmt.order_by(glossary_terms.c.name))).fetchall()
    ref_rows = (await conn.execute_core(select(glossary_term_refs.c.term_id))).fetchall()
    counts: dict[int, int] = {}
    for r in ref_rows:
        counts[r.term_id] = counts.get(r.term_id, 0) + 1
    # REQ-2141: the tables a class term grounds, counted beside its columns in one query.
    table_rows = (await conn.execute_core(_class_term_ids())).fetchall()
    table_counts: dict[int, int] = {}
    for r in table_rows:
        table_counts[r.term_id] = table_counts.get(r.term_id, 0) + 1
    # ``grounding`` rides the row so the admin surface shows the rule the agent and export
    # surfaces enforce, rather than guessing at it: it is a property of the graph, not of any row.
    grounded = await grounding(conn)
    agents = set((await agent_visible(conn)).named)  # REQ-1387: what an agent sees by name
    gaps = await identity.identity_gap_ids(conn)  # REQ-2130: grounded in tables not all joined
    from provisa.core.glossary_findings import findings as _findings

    found = await _findings(conn)  # REQ-2146: counted on the row, so a list filters on it
    scope = await term_domains(conn)
    technical = await technical_domains(conn)  # REQ-1375 (amended 2026-12-08)
    # REQ-1387 (RELATED_TO HOLDS THE PLACE): the RELATED_TO edges each term is on, either end,
    # counted on the row so the list filters on the ones that want review.
    related_rows = (
        await conn.execute_core(
            select(glossary_term_edges.c.from_term_id, glossary_term_edges.c.to_term_id).where(
                (glossary_term_edges.c.rel_type == "RELATED_TO") & _CONFIRMED
            )
        )
    ).fetchall()
    related: dict[int, int] = {}
    for e in related_rows:
        for tid in (e.from_term_id, e.to_term_id):
            related[tid] = related.get(tid, 0) + 1
    return [
        dict(r._mapping)
        | {
            "ref_count": counts.get(r.id, 0),
            "related_to": related.get(r.id, 0),
            "table_count": table_counts.get(r.id, 0),
            # REQ-2141: derived -- a term rooted in no column and no table is a Concept.
            "is_abstract": not counts.get(r.id) and not table_counts.get(r.id),
            "status": term_status(r._mapping),  # REQ-1387, REQ-2144
            "grounding": grounded[r.id],  # REQ-1387
            "agent_visible": r.id in agents,
            "findings": len(found.get(r.id, [])),  # REQ-2146
            "identity_gap": r.id in gaps,
            "domains": sorted(scope.get(r.id, set())),
        }
        for r in rows
        if readable_term(domains, scope.get(r.id, set()))
        # REQ-2141 (amended 2026-12-08): nor a term the ontology leaves out.
        and not term_excluded_from_ontology(scope.get(r.id, set()), technical)
    ]


async def bindings(conn: "Connection") -> list[tuple[int, int, str | None]]:
    """Every (term id, table id, column) a term is bound to: its column refs, and with column
    None the tables it grounds as a class (REQ-2141)."""
    refs = (
        await conn.execute_core(
            select(
                glossary_term_refs.c.term_id,
                glossary_term_refs.c.table_id,
                glossary_term_refs.c.column_name,
            )
        )
    ).fetchall()
    classes = (
        await conn.execute_core(
            select(registered_tables.c.class_term_id, registered_tables.c.id).where(
                registered_tables.c.class_term_id.is_not(None)
            )
        )
    ).fetchall()
    return [(r[0], r[1], r[2]) for r in refs] + [(r[0], r[1], None) for r in classes]


async def _edge_kinds(conn: "Connection", refs: "list[dict]") -> list[str]:
    """The name of each column grounding of ``refs`` (its ``term_id``, ``table_id`` and
    ``column_name``), in their order: ``own`` or ``ref`` (REQ-2141, NAMED GROUNDING EDGES;
    :func:`provisa.core.glossary.grounding_edge_kind`), derived from the model as it is now."""
    if not refs:
        return []
    classed: dict[int, set[int]] = {}
    for r in (
        await conn.execute_core(
            select(registered_tables.c.class_term_id, registered_tables.c.id).where(
                registered_tables.c.class_term_id.in_(sorted({r["term_id"] for r in refs}))
            )
        )
    ).fetchall():
        classed.setdefault(r.class_term_id, set()).add(r.id)
    table_ids = sorted({r["table_id"] for r in refs})
    primary: dict[int, set[str]] = {}
    for r in (
        await conn.execute_core(
            select(table_columns.c.table_id, table_columns.c.column_name).where(
                table_columns.c.table_id.in_(table_ids), table_columns.c.is_primary_key
            )
        )
    ).fetchall():
        primary.setdefault(r.table_id, set()).add(r.column_name)
    links: dict[int, list[TableLink]] = {}
    for r in (
        await conn.execute_core(
            select(relationships).where(
                relationships.c.source_table_id.in_(table_ids)
                | relationships.c.target_table_id.in_(table_ids)
            )
        )
    ).fetchall():
        link = TableLink.read(r._mapping, r.source_table_id, r.target_table_id, r.via_table_id)
        if link is not None:
            for end in {r.source_table_id, r.target_table_id}:
                links.setdefault(end, []).append(link)
    return [
        grounding_edge_kind(
            r["table_id"],
            r["column_name"],
            classed=classed.get(r["term_id"], set()),
            primary_key=primary.get(r["table_id"], set()),
            links=links.get(r["table_id"], ()),
        )
        for r in refs
    ]


async def named_bindings(conn: "Connection") -> list[dict]:
    """REQ-2277 (amended 2026-12-23): what each term is grounded to, named as a term's detail names
    its refs: first the tables it grounds as a class (``column_name`` None), then its columns, then
    the columns it is bound to at a value (REQ-2385); each kind by table, then column. Each has its
    grounding edge's name, ``edge_kind`` (REQ-2141)."""
    table = (
        registered_tables.c.table_name,
        registered_tables.c.alias,
        registered_tables.c.domain_id,
    )
    out: list[dict] = [
        dict(r._mapping) | {"column_name": None, "column_alias": None, "edge_kind": CLASS_EDGE}
        for r in (
            await conn.execute_core(
                select(
                    registered_tables.c.class_term_id.label("term_id"),
                    registered_tables.c.id.label("table_id"),
                    *table,
                )
                .where(registered_tables.c.class_term_id.is_not(None))
                .order_by(registered_tables.c.table_name, registered_tables.c.id)
            )
        ).fetchall()
    ]
    for refs in (glossary_term_refs, glossary_term_value_refs):
        rows = (
            await conn.execute_core(
                select(
                    refs.c.term_id,
                    refs.c.table_id,
                    refs.c.column_name,
                    table_columns.c.alias.label("column_alias"),
                    *table,
                )
                .join(registered_tables, refs.c.table_id == registered_tables.c.id)
                .outerjoin(
                    table_columns,
                    (table_columns.c.table_id == refs.c.table_id)
                    & (table_columns.c.column_name == refs.c.column_name),
                )
                .order_by(
                    registered_tables.c.table_name, registered_tables.c.id, refs.c.column_name
                )
            )
        ).fetchall()
        columns = [dict(r._mapping) for r in rows]
        kinds = await _edge_kinds(conn, columns)
        out.extend(c | {"edge_kind": kind} for c, kind in zip(columns, kinds, strict=True))
    return out


#: REQ-2281 (THE GLOSSARY SAYS WHAT THINGS MEAN, THE TABLES SAY HOW THEY CONNECT): a stored proposal
#: of a type no relationship kind proposes, which nobody confirmed or rejected. The next derivation
#: removes it (:func:`propose_term_edges`); until then nothing counts it.
_NO_LONGER_PROPOSED = (glossary_term_edges.c.status == PROPOSED) & (
    glossary_term_edges.c.rel_type.not_in(sorted(PROPOSED_TYPES))
)


async def relationship_counts(conn: "Connection") -> dict[int, int]:
    """REQ-2277 (amended 2026-12-23): how many relationships each term is on, either end, as its
    detail lists them: proposed and confirmed, never rejected (REQ-2281 rule 2)."""
    rows = (
        await conn.execute_core(
            select(glossary_term_edges.c.from_term_id, glossary_term_edges.c.to_term_id).where(
                glossary_term_edges.c.status != REJECTED, ~_NO_LONGER_PROPOSED
            )
        )
    ).fetchall()
    counts: dict[int, int] = {}
    for r in rows:
        for term_id in (r.from_term_id, r.to_term_id):
            counts[term_id] = counts.get(term_id, 0) + 1
    return counts


async def get_term(conn: "Connection", term_id: int) -> dict | None:
    row = (
        await conn.execute_core(select(glossary_terms).where(glossary_terms.c.id == term_id))
    ).fetchone()
    if row is None:
        return None
    term = dict(row._mapping)
    refs = (
        await conn.execute_core(
            select(
                glossary_term_refs.c.table_id,
                glossary_term_refs.c.column_name,
                registered_tables.c.source_id,
                registered_tables.c.schema_name,
                registered_tables.c.table_name,
                registered_tables.c.alias,
                registered_tables.c.domain_id,
                table_columns.c.data_type,
                table_columns.c.alias.label("column_alias"),
            )
            .join(registered_tables, glossary_term_refs.c.table_id == registered_tables.c.id)
            .outerjoin(
                table_columns,
                (table_columns.c.table_id == glossary_term_refs.c.table_id)
                & (table_columns.c.column_name == glossary_term_refs.c.column_name),
            )
            .where(glossary_term_refs.c.term_id == term_id)
            .order_by(registered_tables.c.table_name, glossary_term_refs.c.column_name)
        )
    ).fetchall()
    # REQ-2145 (amended 2026-12-21): whether each column is text, the only kind natural_language
    # on the term reaches; the detail lists the others as linked but not text.
    kinds = await _edge_kinds(conn, [dict(r._mapping) | {"term_id": term_id} for r in refs])
    term["refs"] = [
        {
            **{k: v for k, v in r._mapping.items() if k != "data_type"},
            "text": is_text_type(r.data_type),
            "edge_kind": kind,  # REQ-2141: own or ref
        }
        for r, kind in zip(refs, kinds, strict=True)
    ]
    term["ref_count"] = len(term["refs"])
    # REQ-1159 (amended 2026-11-25): the commands' output columns the term is the meaning of.
    command_refs = (
        await conn.execute_core(
            select(glossary_term_refs.c.command_name, glossary_term_refs.c.column_name)
            .where(
                glossary_term_refs.c.term_id == term_id,
                glossary_term_refs.c.command_name.is_not(None),
            )
            .order_by(glossary_term_refs.c.command_name, glossary_term_refs.c.column_name)
        )
    ).fetchall()
    term["command_refs"] = [dict(r._mapping) for r in command_refs]
    # REQ-2178: the commands that carry the term out, by name.
    term["commands"] = [r.command_name for r in await _command_links(conn, term_id)]
    # REQ-2141: the tables this term grounds as a class.
    term["table_count"] = (
        await conn.execute_core(
            select(func.count()).where(registered_tables.c.class_term_id == term_id)
        )
    ).scalar_one()
    term["is_abstract"] = not term["ref_count"] and not term["table_count"]  # REQ-2141: derived
    term["status"] = term_status(row._mapping)  # REQ-1387, REQ-2144
    term["grounding"] = (await grounding(conn))[term_id]  # REQ-1387
    # REQ-1387 (amended 2026-12-19, A METRIC GROUNDS ITS TERM): the metrics grounding the term,
    # which the term panel names as its grounding.
    term["grounding_metrics"] = (await metric_groundings_of(conn)).get(term_id, [])
    # REQ-1387 findings: the draft terms whose approval alone would ground a pending term.
    unlocking = (await pending_on(conn)).get(term_id, [])
    term["pending_on"] = [{"term_id": tid, "name": await term_name(conn, tid)} for tid in unlocking]
    term["identity_gap"] = term_id in await identity.identity_gap_ids(conn)
    other = glossary_terms.alias("other")
    outgoing = (
        await conn.execute_core(
            select(
                glossary_term_edges.c.to_term_id.label("term_id"),
                glossary_term_edges.c.rel_type,
                glossary_term_edges.c.status,  # REQ-2281 rule 2: proposed or confirmed
                other.c.name,
            )
            .join(other, glossary_term_edges.c.to_term_id == other.c.id)
            .where(glossary_term_edges.c.from_term_id == term_id)
        )
    ).fetchall()
    incoming = (
        await conn.execute_core(
            select(
                glossary_term_edges.c.from_term_id.label("term_id"),
                glossary_term_edges.c.rel_type,
                glossary_term_edges.c.status,  # REQ-2281 rule 2: proposed or confirmed
                other.c.name,
            )
            .join(other, glossary_term_edges.c.from_term_id == other.c.id)
            .where(glossary_term_edges.c.to_term_id == term_id)
        )
    ).fetchall()
    # REQ-1591: each related term's domains, which tell two related terms of one name apart
    scopes = await term_domains(conn)

    def edge(r: Any) -> dict:
        return {**r._mapping, "domains": sorted(scopes.get(r.term_id, set()))}

    # REQ-2281 rule 2: a rejected edge is read nowhere but the term's rejected list, each with the
    # side this term is on, from which a steward restores it to a proposal.
    term["edges_out"] = [edge(r) for r in outgoing if r.status != REJECTED]
    term["edges_in"] = [edge(r) for r in incoming if r.status != REJECTED]
    term["edges_rejected"] = [
        edge(r) | {"direction": side}
        for side, rows in (("out", outgoing), ("in", incoming))
        for r in rows
        if r.status == REJECTED and not (side == "in" and r.term_id == term_id)
    ]
    experts = (
        await conn.execute_core(
            select(glossary_term_experts.c.user_id, glossary_term_experts.c.kind)
            .where(glossary_term_experts.c.term_id == term_id)
            .order_by(glossary_term_experts.c.user_id)
        )
    ).fetchall()
    term["experts"] = [dict(r._mapping) for r in experts]
    term["tags"] = await term_tags(conn, term_id)  # REQ-2145
    # REQ-1591: the same rule the list and the gates use, rather than reading the refs above —
    # those are empty for an abstract term and for a deprecated one whose columns have gone,
    # which are exactly the two cases the declared rows exist to answer.
    term["domains"] = sorted(scopes.get(term_id, set()))
    # REQ-2237: what an imported ontology stated about it that a term does not model.
    term["statements"] = (await term_statements(conn, [term_id])).get(term_id, [])
    return term


async def term_statements(
    conn: "Connection", term_ids: "list[int] | None" = None
) -> dict[int, list[dict]]:  # REQ-2237
    """Each term's kept statements (provisa/ontology_import/kept.py), in the order kept: of
    ``term_ids``, or of every term."""
    query = select(glossary_term_statements.c.term_id, glossary_term_statements.c.statement)
    if term_ids is not None:
        query = query.where(glossary_term_statements.c.term_id.in_(term_ids))
    rows = (
        await conn.execute_core(
            query.order_by(glossary_term_statements.c.term_id, glossary_term_statements.c.ordinal)
        )
    ).fetchall()
    out: dict[int, list[dict]] = {}
    for term_id, statement in rows:
        out.setdefault(term_id, []).append(json.loads(statement))
    return out


async def keep_statements(
    conn: "Connection", term_id: int, statements: "list[dict]"
) -> None:  # REQ-2237
    """Keep ``statements`` on the term, after those it holds; one it holds already is not kept
    twice."""
    held = (await term_statements(conn, [term_id])).get(term_id, [])
    seen = {json.dumps(s, sort_keys=True) for s in held}
    rows = []
    for statement in statements:
        text = json.dumps(statement, sort_keys=True)
        if text in seen:
            continue
        seen.add(text)
        rows.append(
            {
                "term_id": term_id,
                "ordinal": len(held) + len(rows),
                "kind": statement["kind"],
                "statement": text,
            }
        )
    if rows:
        await conn.execute_core_many(insert(glossary_term_statements), rows)


async def add_term_source(
    conn: "Connection", term_id: int, *, catalog: str, catalog_ref: str, at: datetime
) -> None:  # REQ-2247
    """Record that ``catalog``'s term ``catalog_ref`` became this term at ``at``. Several terms of
    one catalog may become the same term, each with its own row."""
    await conn.upsert(
        glossary_term_sources,
        {"term_id": term_id, "catalog": catalog, "catalog_ref": catalog_ref, "sourced_at": at},
        index_elements=["term_id", "catalog", "catalog_ref"],
        update_columns=["sourced_at"],
    )


async def set_term_source(
    conn: "Connection", term_id: int, *, catalog: str, catalog_ref: str, at: datetime
) -> None:  # REQ-2147
    """Record ``catalog_ref`` as the one thing of ``catalog`` the term is from, in place of any
    recorded before."""
    await conn.execute_core(
        _delete(glossary_term_sources)
        .where(glossary_term_sources.c.term_id == term_id)
        .where(glossary_term_sources.c.catalog == catalog)
    )
    await add_term_source(conn, term_id, catalog=catalog, catalog_ref=catalog_ref, at=at)


async def terms_from_catalog(conn: "Connection", catalog: str) -> dict[str, int]:  # REQ-2247
    """The term each of ``catalog``'s terms became, by the catalog's id for it: the one it became
    last, where it was taken again."""
    rows = await conn.execute_core(
        select(glossary_term_sources.c.catalog_ref, glossary_term_sources.c.term_id)
        .where(glossary_term_sources.c.catalog == catalog)
        .order_by(glossary_term_sources.c.sourced_at, glossary_term_sources.c.id)
    )
    return {r.catalog_ref: r.term_id for r in rows.fetchall()}


async def term_sources(conn: "Connection", term_id: int) -> list[dict]:  # REQ-2247
    """The catalog terms the term was sourced from, oldest first."""
    rows = (
        await conn.execute_core(
            select(
                glossary_term_sources.c.catalog,
                glossary_term_sources.c.catalog_ref,
                glossary_term_sources.c.sourced_at,
            )
            .where(glossary_term_sources.c.term_id == term_id)
            .order_by(glossary_term_sources.c.sourced_at, glossary_term_sources.c.catalog)
        )
    ).fetchall()
    return [dict(r._mapping) for r in rows]


async def create_abstract_term(
    conn: "Connection", name: str, *, definition: str | None = None, domains: "set[str]"
) -> int:
    """Create an abstract term, declaring the domains it belongs to (REQ-1591).

    ``domains`` is required rather than defaulted: an abstract term holds no refs, so nothing
    derives its scope, and a term minted with an empty set is UNSCOPED — reachable by every
    holder of the glossary rights. That is a legitimate state in a single-domain deployment and
    a way around the gate in a multi-domain one, so the caller (the router, which knows the
    deployment's domain policy) decides, and the decision is never made here by omission.
    """
    # REQ-1844: every term name in this catalog is lowercase — auto-derived ones already are
    # (normalize_term case-folds), so a manually-created one that isn't would be the one
    # inconsistent entry, and silently invite a same-word duplicate differing only in case
    # ("Sepal Length" alongside "sepal length"). Never left to the caller to remember.
    name = name.strip().lower()
    model_change.name("create", model_change.uri(model_uri.term_uri, name))  # REQ-1524
    if not name:
        raise ValueError("term name is required")
    await refuse_name_taken(conn, name, domains)  # REQ-1591: unique only within a domain
    term_id = await conn.insert_returning(
        glossary_terms,
        {"name": name, "definition": definition, "deprecated": False, "changed_at": _now()},
        returning="id",
    )
    await set_declared_domains(conn, term_id, domains)
    return term_id


async def find_declared_term(conn: "Connection", name: str, domains: "set[str]") -> int | None:
    """The term a configuration entry declaring ``name`` in ``domains`` names (REQ-1591): the term
    of that name belonging to one of them, by the one rule or by the rows a prior load of the
    entry declared (a rooted term it defines takes its domains from its refs, but keeps the
    declared rows), else the one with no domains. A same-named term of other domains is another
    term. Several are refused with :class:`TermNameAmbiguous`."""
    found = await terms_named(conn, name)
    if not found:
        return None
    declared: dict[int, set[str]] = {}
    for r in (
        await conn.execute_core(
            select(glossary_term_domains.c.term_id, glossary_term_domains.c.domain_id).where(
                glossary_term_domains.c.term_id.in_(sorted(found))
            )
        )
    ).fetchall():
        declared.setdefault(r.term_id, set()).add(r.domain_id)
    scope = {t: held | declared.get(t, set()) for t, held in found.items()}
    hits = [t for t, held in scope.items() if held & domains] or [
        t for t, held in scope.items() if not held
    ]
    if len(hits) > 1:
        raise TermNameAmbiguous(name, sorted({d for t in hits for d in scope[t]}))
    return hits[0] if hits else None


async def upsert_declared_term(
    conn: "Connection",
    name: str,
    *,
    definition: str | None = None,
    calculation_method: str | None = None,
    domains: "set[str]",
) -> int:
    """Upsert a config-declared glossary term by name (REQ-1641).

    Config reload is idempotent, unlike the curator's "new term" action: a name already
    present in the table -- whether auto-derived from a column ref or declared by a prior
    load of this same config -- gets its definition (re)set in place rather than rejected.
    This is also how a config entry grounds an already-physical term: naming an existing
    rooted term adds a definition without touching its column refs.
    """
    name = name.strip().lower()  # REQ-1844: every term name in this catalog is lowercase
    model_change.name("upsert", model_change.uri(model_uri.term_uri, name))  # REQ-1524
    if not name:
        raise ValueError("term name is required")
    held = await find_declared_term(conn, name, domains)  # REQ-1591
    if held is not None:
        await _refuse_clearing_tagged(conn, held, definition)  # REQ-2145
        await conn.execute_core(
            update(glossary_terms)
            .where(glossary_terms.c.id == held)
            .values(
                definition=definition,
                calculation_method=calculation_method,  # REQ-2243
                changed_at=_now(),
            )
        )
        term_id = held
    else:
        term_id = await conn.insert_returning(
            glossary_terms,
            {
                "name": name,
                "definition": definition,
                "calculation_method": calculation_method,  # REQ-2243
                "deprecated": False,
                "changed_at": _now(),
            },
            returning="id",
        )
    await set_declared_domains(conn, term_id, domains)
    return term_id


class TermIsEntity(ValueError):
    """A rename of a term that is an entity (REQ-2281, amended 2026-11-30): the entity shares the
    term's name, which names its hub and every link of it."""

    code = "glossary.term_is_entity"

    def __init__(self, term: str, entity: str) -> None:
        super().__init__(f"Term {term!r} is the entity {entity!r}, whose name it keeps")
        self.term = term
        self.entity = entity


async def rename_term(conn: "Connection", term_id: int, new_name: str) -> bool:
    new_name = new_name.strip().lower()  # REQ-1844: every term name in this catalog is lowercase
    if not new_name:
        raise ValueError("term name is required")
    from provisa.core.schema_org import entities

    entity = (
        await conn.execute_core(select(entities.c.name).where(entities.c.term_id == term_id))
    ).fetchone()
    if entity is not None and entity.name != new_name:
        raise TermIsEntity(await term_name(conn, term_id), entity.name)
    # REQ-1591: refused only when a term of the new name already belongs to one of its domains.
    scope = (await term_domains(conn)).get(term_id, set())
    await refuse_name_taken(conn, new_name, scope, other_than=term_id)
    result = await conn.execute_core(
        update(glossary_terms)
        .where(glossary_terms.c.id == term_id)
        .values(name=new_name, changed_at=_now())
    )
    return (result.rowcount or 0) > 0


class TermIsTagged(ValueError):
    """A definition cleared on a term that carries tags (REQ-2145): an undefined term governs
    nothing, so clearing it would take the tags off every column the term means, unannounced."""

    code = "tag.term_is_tagged"

    def __init__(self, term: str, tags: list[str]) -> None:
        super().__init__(f"Unmark {', '.join(tags)} first, or keep a definition")
        self.term = term
        self.tags = tags


async def _refuse_clearing_tagged(conn: "Connection", term_id: int, definition: str | None) -> None:
    if (definition or "").strip():
        return
    tags = [t["tag_id"] for t in await term_tags(conn, term_id)]
    if tags:
        raise TermIsTagged(await term_name(conn, term_id), tags)


async def set_definition(conn: "Connection", term_id: int, definition: str | None) -> bool:
    await _refuse_clearing_tagged(conn, term_id, definition)  # REQ-2145
    result = await conn.execute_core(
        update(glossary_terms)
        .where(glossary_terms.c.id == term_id)
        .values(definition=definition, changed_at=_now())
    )
    return (result.rowcount or 0) > 0


async def set_calculation_method(conn: "Connection", term_id: int, method: str | None) -> bool:
    """Set the term's calculation method (REQ-2243), written and versioned as its definition is."""
    result = await conn.execute_core(
        update(glossary_terms)
        .where(glossary_terms.c.id == term_id)
        .values(calculation_method=method, changed_at=_now())
    )
    return (result.rowcount or 0) > 0


async def set_iri(conn: "Connection", term_id: int, iri: str) -> None:
    """Give the term the IRI of the imported concept it is (REQ-2237). One concept is one term:
    an IRI another term carries is refused, naming that term, and so is replacing the term's own."""
    held = (
        await conn.execute_core(
            select(glossary_terms.c.id, glossary_terms.c.name, glossary_terms.c.iri).where(
                (glossary_terms.c.iri == iri) | (glossary_terms.c.id == term_id)
            )
        )
    ).fetchall()
    for row in held:
        if row.id != term_id and row.iri == iri:
            raise ValueError(f"term {row.name!r} already carries the IRI {iri}")
        if row.id == term_id and row.iri not in (None, iri):
            raise ValueError(f"term {row.name!r} already carries the IRI {row.iri}")
    if not any(row.id == term_id for row in held):
        raise ValueError(f"term {term_id} does not exist")
    model_change.name(  # REQ-1524
        "align", model_change.uri(model_uri.term_uri, await term_name(conn, term_id)), "with", iri
    )
    await conn.execute_core(
        update(glossary_terms).where(glossary_terms.c.id == term_id).values(iri=iri)
    )


# ---------------------------------------------------------------------------
# Status (REQ-1387, REQ-2144): draft | approved | deprecated | retired, all set by people
# ---------------------------------------------------------------------------


class StatusRefused(ValueError):
    """A status change refused by name: ``code`` (glossary.<code>) and its ``params``."""

    def __init__(self, code: str, message: str, **params: Any) -> None:
        super().__init__(message)
        self.code = code
        self.params = params


async def term_statuses(conn: "Connection") -> dict[int, str]:
    rows = (
        await conn.execute_core(
            select(
                glossary_terms.c.id,
                glossary_terms.c.approved,
                glossary_terms.c.retired,
                glossary_terms.c.deprecated,
                glossary_terms.c.deprecation_asserted,
            )
        )
    ).fetchall()
    return {r.id: term_status(r._mapping) for r in rows}


async def approve_term(conn: "Connection", term_id: int, *, by: "str | None") -> None:
    """A steward approves a draft term (REQ-1387, REQ-2130): it needs a definition."""
    row = (
        await conn.execute_core(
            select(
                glossary_terms.c.name,
                glossary_terms.c.definition,
                glossary_terms.c.approved,
                glossary_terms.c.retired,
                glossary_terms.c.deprecated,
                glossary_terms.c.deprecation_asserted,
            ).where(glossary_terms.c.id == term_id)
        )
    ).fetchone()
    if row is None:
        raise TermNotFound(f"term {term_id} not found")
    status = term_status(row._mapping)
    if status != "draft":
        raise StatusRefused(
            "term_not_draft", f"only a draft term is approved; this one is {status}", status=status
        )
    if not (row.definition or "").strip():
        raise StatusRefused(
            "definition_required", f"term {row.name!r} needs a definition before it is approved"
        )
    await conn.execute_core(
        update(glossary_terms)
        .where(glossary_terms.c.id == term_id)
        .values(approved=True, status_by=by, status_at=func.now(), changed_at=_now())
    )
    model_change.name(  # REQ-1524
        "approve", model_change.uri(model_uri.term_uri, await term_name(conn, term_id))
    )


async def bulk_approvable(conn: "Connection") -> list[int]:
    """The draft terms a steward may approve together (REQ-2144): defined and grounded."""
    graph = await _load_graph(conn)
    grounded = term_grounding(graph.terms.values(), graph.edges, _rooted(graph))
    return sorted(
        tid
        for tid, node in graph.terms.items()
        if term_status(node) == "draft"
        and (node["definition"] or "").strip()
        and grounded[tid] == GROUNDED
    )


async def bulk_approve(conn: "Connection", term_ids: "list[int]", *, by: "str | None") -> list[int]:
    """Approve ``term_ids`` together (REQ-2144). Each must be a defined, grounded draft; one that
    is not refuses the whole batch by name, so nothing is half-approved."""
    allowed = set(await bulk_approvable(conn))
    refused = sorted(set(term_ids) - allowed)
    if refused:
        names = [await term_name(conn, tid) for tid in refused]
        raise StatusRefused(
            "not_bulk_approvable",
            "only defined, grounded draft terms are approved together; not: " + ", ".join(names),
            terms=", ".join(names),
        )
    for tid in sorted(set(term_ids)):
        await approve_term(conn, tid, by=by)
    return sorted(set(term_ids))


def _reason(reason: "str | None") -> str:
    text = (reason or "").strip()
    if not text:
        raise StatusRefused("reason_required", "a reason is required")
    return text


async def deprecate_term(
    conn: "Connection",
    term_id: int,
    *,
    reason: "str | None",
    retire_on: "date | None",
    by: "str | None",
    today: "date",
) -> None:
    """A curator deprecates an approved term (REQ-2144) until ``retire_on``, when the scheduler
    retires it. A deprecated term breaks the chain through it (REQ-1387)."""
    text = _reason(reason)
    if retire_on is not None and retire_on < today:
        raise StatusRefused(
            "retire_on_past",
            f"the planned retirement date {retire_on.isoformat()} is in the past",
            retire_on=retire_on.isoformat(),
        )
    status = (await term_statuses(conn)).get(term_id)
    if status is None:
        raise TermNotFound(f"term {term_id} not found")
    if status != "approved":
        raise StatusRefused(
            "term_not_approved",
            f"only an approved term is deprecated; this one is {status}",
            status=status,
        )
    await conn.execute_core(
        update(glossary_terms)
        .where(glossary_terms.c.id == term_id)
        .values(
            deprecation_asserted=True,
            status_reason=text,
            retire_on=retire_on,
            status_by=by,
            status_at=func.now(),
            changed_at=_now(),
        )
    )
    model_change.name(  # REQ-1524
        "deprecate", model_change.uri(model_uri.term_uri, await term_name(conn, term_id))
    )


#: A retired term's successor takes its role (REQ-2144): a Class's is a Class or a Concept, a
#: Property's a Property or a Concept.
_SUCCESSOR_ROLES = {"class": {"class", "concept"}, "property": {"property", "concept"}}


async def _move_to_successor(conn: "Connection", term_id: int, successor: int, role: str) -> None:
    """Everything attached to a retiring term goes to its successor (REQ-2144): a Class's table
    groundings, whose keys follow their tables, or a Property's column refs. THE move a retirement
    makes; the move check on tags (ci-fix's) is called here."""
    if role == "class":
        tables = await _term_table_ids(conn, term_id)
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.class_term_id == term_id)
            .values(class_term_id=successor, class_term_derived=False)
        )
        # the retiring term is kept, as the record of what it was, not settled away
        await rehome_keys(conn, tables, keep=frozenset({term_id}))
    else:
        await conn.execute_core(
            update(glossary_term_refs)
            .where(glossary_term_refs.c.term_id == term_id)
            .values(term_id=successor)
        )


async def retire_term(
    conn: "Connection",
    term_id: int,
    *,
    reason: "str | None",
    successor: "int | None",
    by: "str | None",
) -> None:
    """A curator retires a term (REQ-2144). Its column refs, or its table groundings with their
    keys, move to ``successor`` -- required when anything is attached, and of a role that fits --
    and the term is kept as an inert record: its definition, edges and experts, the REPLACES edge
    successor -> term, and the reason. A successor that is the term itself, or retired, is
    refused."""
    text = _reason(reason)
    statuses = await term_statuses(conn)
    if term_id not in statuses:
        raise TermNotFound(f"term {term_id} not found")
    role = await term_role(conn, term_id)
    if successor is None and role != "concept":
        raise StatusRefused(
            "successor_required",
            f"the term holds {'tables' if role == 'class' else 'columns'}; retiring it moves them "
            "to a successor, which is required",
            role=role,
        )
    if successor is not None:
        if successor == term_id:
            raise StatusRefused("successor_is_self", "a term cannot succeed itself")
        if successor not in statuses:
            raise TermNotFound(f"term {successor} not found")
        name = await term_name(conn, successor)
        if statuses[successor] == "retired":
            raise StatusRefused(
                "successor_retired", f"the successor {name!r} is retired", successor=name
            )
        successor_role = await term_role(conn, successor)
        if role != "concept" and successor_role not in _SUCCESSOR_ROLES[role]:
            raise StatusRefused(
                "successor_role",
                f"a {role}'s successor is a {role} or a concept; {name!r} is a {successor_role}",
                role=role,
                successor=name,
                successor_role=successor_role,
            )
        if role != "concept":
            # REQ-1591: read before the move, which takes what its domains derive from. Without
            # them the retired term, still published (REQ-1387), would be read by everyone.
            held = (await term_domains(conn)).get(term_id, set())
            await _move_to_successor(conn, term_id, successor, role)
            await set_declared_domains(conn, term_id, held)
    await _mark_retired(conn, term_id, reason=text, successor=successor, by=by)


async def _mark_retired(
    conn: "Connection",
    term_id: int,
    *,
    reason: "str | None",
    successor: "int | None",
    by: "str | None",
    deleted: bool = False,
) -> None:
    """THE retirement of a term (REQ-2144, REQ-2248), once what it holds has gone to
    ``successor`` or there was nothing to move: kept as an inert record with who, when and why,
    replaced by ``successor`` when there is one. ``deleted``: a person's delete, held to the D
    rule (REQ-2188) as the DELETE it replaces; a curator's retirement is a U write."""
    stmt = (
        update(glossary_terms)
        .where(glossary_terms.c.id == term_id)
        .values(
            retired=True,
            approved=False,
            deprecation_asserted=False,
            retire_on=None,
            status_reason=reason,
            status_by=by,
            status_at=func.now(),
            changed_at=_now(),
        )
    )
    await conn.execute_core(as_delete(stmt) if deleted else stmt)
    # REQ-2281 (amended 2026-12-03, AN ENTITY IS A PROPERTY OF ITS TERM): retiring or deleting a
    # term takes its entity with it, retired with the same who, when and why.
    from provisa.core.schema_org import entities

    in_service = (entities.c.term_id == term_id) & entities.c.retired.is_(False)
    entity = (
        await conn.execute_core(select(entities.c.name, entities.c.text_type).where(in_service))
    ).fetchone()
    if entity is not None:
        await conn.execute_core(
            update(entities)
            .where(in_service)
            .values(retired=True, status_reason=reason, status_by=by, status_at=func.now())
        )
        from provisa.entities.store import ignore_text_type, resolve_no_longer_against

        await resolve_no_longer_against(conn, entity.name, by=by)
        if entity.text_type is not None:  # REQ-2282 (amended 2026-12-27, RETIRING)
            await ignore_text_type(conn, entity.text_type, by=by)
    if successor is not None:
        await add_edge(conn, successor, term_id, "REPLACES")
    model_change.name(  # REQ-1524
        "retire", model_change.uri(model_uri.term_uri, await term_name(conn, term_id))
    )


async def restore_term(conn: "Connection", term_id: int, *, by: "str | None") -> bool:
    """Clear what a curator asserted -- a retirement or a deprecation (REQ-2144); the term's
    status is computed again. A retired term comes back with its record -- definition, edges,
    experts -- and nothing attached (its columns and tables went to its successor), less the
    REPLACES edge its retirement wrote: an empty Concept, a draft. False when there is no such
    term."""
    result = await conn.execute_core(
        update(glossary_terms)
        .where(glossary_terms.c.id == term_id)
        .values(
            retired=False,
            deprecation_asserted=False,
            retire_on=None,
            status_reason=None,
            status_by=by,
            status_at=func.now(),
            changed_at=_now(),
        )
    )
    # Back in service, it is replaced by nothing: the succession its retirement wrote goes, so
    # it does not reach data through its successor -- it comes back an empty Concept, a draft.
    successors = [
        r.from_term_id
        for r in (
            await conn.execute_core(
                select(glossary_term_edges.c.from_term_id).where(
                    (glossary_term_edges.c.to_term_id == term_id)
                    & (glossary_term_edges.c.rel_type == "REPLACES")
                )
            )
        ).fetchall()
    ]
    if successors:  # REQ-2259: each lost an edge
        await _touch(conn, *successors)
    await conn.execute_core(
        _delete(glossary_term_edges).where(
            (glossary_term_edges.c.to_term_id == term_id)
            & (glossary_term_edges.c.rel_type == "REPLACES")
        )
    )
    restored = (result.rowcount or 0) > 0
    if restored:  # no such term: nothing changed, and nothing to name
        model_change.name(  # REQ-1524
            "restore", model_change.uri(model_uri.term_uri, await term_name(conn, term_id))
        )
    return restored


async def retire_due(conn: "Connection", today: "date") -> list[int]:
    """Retire every deprecated term whose planned retirement date has come (REQ-2144), keeping
    the deprecation's reason. A term that still holds columns or tables needs a successor to
    take them, which a date cannot name: it stays deprecated, a retirement_blocked finding
    (REQ-2146). Returns the ids retired."""
    due = (
        await conn.execute_core(
            select(
                glossary_terms.c.id,
                glossary_terms.c.name,
                glossary_terms.c.status_reason,
                glossary_terms.c.status_by,
            )
            .where(glossary_terms.c.deprecation_asserted & ~glossary_terms.c.retired)
            .where(glossary_terms.c.retire_on <= today)
        )
    ).fetchall()
    retired = []
    for r in due:
        if await term_role(conn, r.id) != "concept":
            log.warning(
                "term %r is due for retirement but still holds columns or tables; it stays "
                "deprecated, a retirement_blocked finding (REQ-2146)",
                r.name,
            )
            continue
        await _mark_retired(conn, r.id, reason=r.status_reason, successor=None, by=r.status_by)
        retired.append(r.id)
    return retired


async def set_export_excluded(conn: "Connection", term_id: int, excluded: bool) -> bool:
    """Opt a term out of (or back into) metadata export; curation is untouched."""
    result = await conn.execute_core(
        update(glossary_terms)
        .where(glossary_terms.c.id == term_id)
        .values(export_excluded=excluded)
    )
    return (result.rowcount or 0) > 0


class ColumnNotDraftable(ValueError):
    """A draft from a column's description refused (REQ-1387, amended 2026-12-07): only a
    described, uncovered column is offered one. ``code`` says why: the column already grounds a
    term, is left out of the ontology, or has no description."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


async def draft_term_from_description(conn: "Connection", table_id: int, column_name: str) -> dict:
    """REQ-1387 (amended 2026-12-07, COVERAGE STATES): ground a described, uncovered column in a
    new draft Property term whose definition is the column's description, for a steward to
    confirm. The term is named as the column's derived term is (:func:`_property_term`): its
    normalized business name, qualified with its table's concept when another term in the column's
    domain holds that name. A qualified name held too is refused (:class:`TermNameTaken`): the
    description is this column's, so it never becomes another term's definition. Returns
    ``{id, name}``."""
    column = (
        await conn.execute_core(
            select(table_columns.c.alias, table_columns.c.description).where(
                (table_columns.c.table_id == table_id)
                & (table_columns.c.column_name == column_name)
                & table_columns.c.retired.is_(False)
            )
        )
    ).fetchone()
    if column is None:
        raise LookupError(f"column {column_name!r} of table {table_id} not found")
    table = (
        await conn.execute_core(
            select(
                registered_tables.c.alias,
                registered_tables.c.table_name,
                registered_tables.c.view_sql,
                registered_tables.c.domain_id,
            ).where(registered_tables.c.id == table_id)
        )
    ).fetchone()
    assert table is not None  # table_columns.table_id references it
    await refuse_excluded_table(conn, table_id)
    if column_name in await excluded_columns(conn, table_id):
        raise ColumnNotDraftable(
            "glossary.column_excluded",
            f"column {column_name!r} is tagged technical or not modeled, so it holds no term",
        )
    held = (
        await conn.execute_core(
            select(glossary_term_refs.c.term_id).where(
                (glossary_term_refs.c.table_id == table_id)
                & (glossary_term_refs.c.column_name == column_name)
            )
        )
    ).fetchone()
    if held is not None:
        raise ColumnNotDraftable(
            "glossary.column_covered", f"column {column_name!r} already grounds a term"
        )
    # An undescribed column (no description, or only blanks) is what column_coverage counts so.
    if column.description is None or not column.description.strip():
        raise ColumnNotDraftable(
            "glossary.column_undescribed",
            f"column {column_name!r} has no description to draft a term from",
        )
    description = column.description.strip()
    context = _business(table)
    name = normalize_term(column.alias or column_name, table_context=context)
    if await name_taken(conn, name, {table.domain_id}) is not None:
        # The phrase is another term's: qualified with the table's concept, as a derived column
        # phrase naming a Class is (_property_term).
        concept = table_concept(context)
        name = name if name.startswith(f"{concept} ") else f"{concept} {name}"
    await refuse_name_taken(conn, name, {table.domain_id})  # REQ-1591
    model_change.name("create", model_change.uri(model_uri.term_uri, name))  # REQ-1524
    term_id = await conn.insert_returning(
        glossary_terms,
        {"name": name, "definition": description, "deprecated": False, "changed_at": _now()},
        returning="id",
    )
    await conn.execute_core(
        insert(glossary_term_refs).values(
            term_id=term_id, table_id=table_id, column_name=column_name
        )
    )
    return {"id": term_id, "name": name}


class TermDeleteRefused(ValueError):
    """A term that may not be deleted because it has physical refs; ``dependents`` lists the
    tables whose columns it is rooted in."""

    def __init__(self, term_id: int, dependents: list[Dependent]) -> None:
        self.term_id = term_id
        self.dependents = dependents
        # What a refusal says before naming its dependents (REQ-2152: the API layer names only
        # those its caller may read).
        self.lead = "The term has physical refs in"
        super().__init__(
            "term has physical refs; retire it, or move its refs to another term, first"
        )


async def delete_term(  # REQ-1918, REQ-2248
    conn: "Connection", term_id: int, *, reason: str | None = None
) -> bool:
    """Delete a term with no physical refs (abstract or deprecated): THE delete, for every
    surface. It RETIRES the term (REQ-2248) as :func:`retire_term` does, by the acting person,
    for ``reason``: its row, name, definition, edges, domain links and experts are kept, and a
    link to it (a metric naming it, an alignment) is kept for a person to move. False when there
    is no such term, or it is retired already.

    Rooted terms are lifecycle-managed: their removal happens only when the schema element
    departs. So a term's physical refs block it (:class:`TermDeleteRefused`, naming the tables)
    — something that points an object at real data is a dependent, not a part. One
    transaction."""
    ref = ObjectRef("glossary_term", term_id)
    async with conn.transaction():
        found = (
            await conn.execute_core(
                select(glossary_terms.c.retired).where(glossary_terms.c.id == term_id)
            )
        ).fetchone()
        if found is None or found.retired:
            return False
        # REQ-2141: a Class's tables are ungrounded first, so the primary-key refs it holds for
        # them go back to their own terms rather than blocking the delete.
        for table_id in sorted(await _term_table_ids(conn, term_id)):
            await unground_table(conn, term_id, table_id)
        await admit_delete(conn, ref, lambda blocking: TermDeleteRefused(term_id, blocking))
        # Nothing is attached now, so nothing moves; a delete's reason is optional, as every
        # kind's delete is (a curator's retire_term asks for one).
        text = reason.strip() if reason is not None else None
        await _mark_retired(
            conn,
            term_id,
            reason=text or None,
            successor=None,
            by=model_change.actor(),
            deleted=True,
        )
    return True


async def place_ref(conn: "Connection", table_id: int, column_name: str, to_term_id: int) -> bool:
    """Ground a column that holds no term -- a view's computed column, which table sync leaves
    ungrounded (REQ-2141, DERIVED BY LINEAGE) -- in ``to_term_id``, as a person's own grounding,
    which a resync keeps on a curated term (REQ-1387 amended 2026-12-10). False when the table
    has no such column. Refused as :func:`move_ref` refuses, and for a column left out of the
    ontology; a Class takes only a column it would hold by derivation (:func:`_class_targets`)."""
    column = (
        await conn.execute_core(
            select(table_columns.c.id).where(
                (table_columns.c.table_id == table_id)
                & (table_columns.c.column_name == column_name)
                & table_columns.c.retired.is_(False)
            )
        )
    ).fetchone()
    if column is None:
        return False
    await refuse_excluded_table(conn, table_id)
    if column_name in await excluded_columns(conn, table_id):
        raise ColumnNotDraftable(
            "glossary.column_excluded",
            f"column {column_name!r} is tagged technical or not modeled, so it holds no term",
        )
    if (await _class_targets(conn, table_id)).get(column_name) != to_term_id:
        await refuse_property_on_class(conn, to_term_id)
    await conn.execute_core(
        insert(glossary_term_refs).values(
            term_id=to_term_id, table_id=table_id, column_name=column_name
        )
    )
    return True


async def _soft_on_class(
    conn: "Connection", table_id: int, column_name: str, to_term_id: int
) -> bool:
    """Whether the column is a soft identifier and ``to_term_id`` a Class: any Class may hold it."""
    return column_name in await _soft_identifiers(conn, table_id) and bool(
        await _term_table_ids(conn, to_term_id)
    )


async def key_class(
    conn: "Connection", table_id: int, column_name: str, to_term_id: int
) -> int | None:
    """The Class the column's ref follows as a key does (REQ-2141), so that :func:`move_ref`
    refuses to move it to ``to_term_id``; None where the ref is a curator's to move there."""
    if await _soft_on_class(conn, table_id, column_name, to_term_id):
        return None
    return (await _key_targets(conn, table_id)).get(column_name)


async def move_ref(
    conn: "Connection", table_id: int, column_name: str, to_term_id: int
) -> dict | None:
    """Move one physical ref to another term (consolidation); the losing term is settled.

    Returns ``None`` when no such ref exists, otherwise ``{"source_term_removed": bool}`` —
    moving a term's last ref is the retire path, so the losing term is frequently deleted by
    the settle and the caller must not read it again.
    """
    row = (
        await conn.execute_core(
            select(glossary_term_refs.c.id, glossary_term_refs.c.term_id).where(
                (glossary_term_refs.c.table_id == table_id)
                & (glossary_term_refs.c.column_name == column_name)
            )
        )
    ).fetchone()
    if row is None:
        return None
    target = (
        await conn.execute_core(
            select(glossary_terms.c.id).where(glossary_terms.c.id == to_term_id)
        )
    ).fetchone()
    if target is None:
        raise ValueError(f"term {to_term_id} does not exist")
    if row.term_id == to_term_id:
        return {"source_term_removed": False}
    await refuse_excluded_table(conn, table_id)  # REQ-2141 (amended 2026-12-08)
    # REQ-2141: a key's ref is placed by derivation alone, and a Class takes no ref by hand but a
    # soft identifier's (amended 2026-12-07): any Class may hold one, whatever table it is in.
    follows = await key_class(conn, table_id, column_name, to_term_id)
    if follows is not None:
        table = (
            await conn.execute_core(
                select(*_TABLE_ADDRESS[:3]).where(registered_tables.c.id == table_id)
            )
        ).fetchone()
        raise KeyColumnDerived(column_name, _address(table), await term_name(conn, follows))
    if not await _soft_on_class(conn, table_id, column_name, to_term_id):
        await refuse_property_on_class(conn, to_term_id)
    return {"source_term_removed": await _put_ref(conn, row.id, row.term_id, to_term_id)}


async def _put_ref(conn: "Connection", ref_id: int, from_term_id: int, to_term_id: int) -> bool:
    """Put the ref on ``to_term_id`` and settle the term it leaves; whether that term went."""
    # REQ-1591: before the move, so a losing term the settle keeps is stamped with the domains it
    # held rather than the empty set it is left with.
    domains_before = await term_domains(conn)
    await conn.execute_core(
        update(glossary_term_refs)
        .where(glossary_term_refs.c.id == ref_id)
        .values(term_id=to_term_id)
    )
    return from_term_id in await _settle_terms(conn, {from_term_id}, domains_before=domains_before)


async def derived_term(conn: "Connection", table_id: int, column_name: str) -> int | None:
    """The term derivation puts the column's ref on (:func:`_held_targets`): the Class it keys or
    names, or its source column's; None for a column that is a Property's."""
    return (await _held_targets(conn, table_id)).get(column_name)


async def place_derived(
    conn: "Connection", table_id: int, column_name: str, to_term_id: int
) -> None:
    """Put the column's ref on ``to_term_id``, the Class it keys or the term derivation gives it,
    where a curated term still holds it: the column became a key, or its table's Class changed,
    after it was grounded there, and a resync moves no ref off a curated term
    (:func:`rehome_keys`). For no other term, which :func:`move_ref` moves a ref to or refuses."""
    assert to_term_id in {
        await derived_term(conn, table_id, column_name),
        (await _key_targets(conn, table_id)).get(column_name),
    }
    held = (
        await conn.execute_core(
            select(glossary_term_refs.c.id, glossary_term_refs.c.term_id).where(
                (glossary_term_refs.c.table_id == table_id)
                & (glossary_term_refs.c.column_name == column_name)
            )
        )
    ).one()
    if held.term_id != to_term_id:
        await _put_ref(conn, held.id, held.term_id, to_term_id)


async def ground_command_column(
    conn: "Connection", term_id: int, command_name: str, column_name: str
) -> None:
    """Make ``term_id`` the meaning of a command's output column (REQ-1159, amended 2026-11-25):
    the column's ref, held as a table column's is, named by the command and the column. A Class
    takes no ref by hand (REQ-2141). No term is derived from a command's column (sync derives
    terms from tables alone), so the term a column leaves is a steward's and stays as it is."""
    if not await term_exists(conn, term_id):
        raise ValueError(f"term {term_id} does not exist")
    await refuse_property_on_class(conn, term_id)
    refs = glossary_term_refs
    held = (
        await conn.execute_core(
            select(refs.c.id, refs.c.term_id).where(
                (refs.c.command_name == command_name) & (refs.c.column_name == column_name)
            )
        )
    ).fetchone()
    if held is not None and held.term_id == term_id:
        return
    if held is None:
        await conn.execute_core(
            insert(refs).values(term_id=term_id, command_name=command_name, column_name=column_name)
        )
        await _touch(conn, term_id)
        return
    await conn.execute_core(update(refs).where(refs.c.id == held.id).values(term_id=term_id))
    await _touch(conn, term_id, held.term_id)


async def unground_command_column(conn: "Connection", command_name: str, column_name: str) -> bool:
    """Take the term off a command's output column (REQ-1159); the term, a steward's, stays as it
    is. False when the column holds none."""
    refs = glossary_term_refs
    held = (
        await conn.execute_core(
            select(refs.c.id, refs.c.term_id).where(
                (refs.c.command_name == command_name) & (refs.c.column_name == column_name)
            )
        )
    ).fetchone()
    if held is None:
        return False
    await conn.execute_core(_delete(refs).where(refs.c.id == held.id))
    await _touch(conn, held.term_id)
    return True


# ---------------------------------------------------------------------------
# Value refs: a term bound to one value of a column (REQ-2385, amended 2026-12-08)
# ---------------------------------------------------------------------------


class ValueColumnNotBound(ValueError):
    """A value ref refused: its column is bound, whole, to no term."""

    def __init__(self, table: str, column: str) -> None:
        super().__init__(
            f"column {column} of {table} is bound to no term; a term binds a column at a value "
            "only when the whole column is bound to the term it is a valid value of"
        )
        self.table = table
        self.column = column


class NotValidValueOf(ValueError):
    """A value ref refused: the value term is not a confirmed VALID_VALUE_OF the column's term."""

    def __init__(self, term: str, column_term: str, column: str) -> None:
        super().__init__(
            f"term {term!r} is not VALID_VALUE_OF {column_term!r}, the term column {column} is "
            "bound to"
        )
        self.term = term
        self.column_term = column_term
        self.column = column


class ValueAlreadyBound(ValueError):
    """A value ref refused: another term holds that value of the column."""

    def __init__(self, column: str, value: str, term_id: int, term_name: str) -> None:
        super().__init__(f"value {value!r} of column {column} is already bound to {term_name!r}")
        self.column = column
        self.value = value
        self.term_id = term_id
        self.term_name = term_name


async def bind_value(
    conn: "Connection", term_id: int, table_id: int, column_name: str, value: str
) -> None:
    """Bind ``term_id`` to ``value`` of a table's column (REQ-2385, amended 2026-12-08). Refused by
    name unless the column is bound, whole, to a term ``term_id`` is a confirmed VALID_VALUE_OF,
    and when another term holds that value. Binding the same term again changes nothing."""
    if not await term_exists(conn, term_id):
        raise TermNotFound(f"term {term_id} not found")
    table = (
        await conn.execute_core(
            select(*_TABLE_ADDRESS[:3]).where(registered_tables.c.id == table_id)
        )
    ).fetchone()
    if table is None:
        raise TableNotFound(f"table {table_id} not found")
    whole = (
        await conn.execute_core(
            select(glossary_term_refs.c.term_id).where(
                (glossary_term_refs.c.table_id == table_id)
                & (glossary_term_refs.c.column_name == column_name)
            )
        )
    ).fetchone()
    if whole is None:
        raise ValueColumnNotBound(_address(table), column_name)
    edge = (
        await conn.execute_core(
            select(glossary_term_edges.c.id).where(
                _edge_where(term_id, whole.term_id, "VALID_VALUE_OF") & _CONFIRMED
            )
        )
    ).fetchone()
    if edge is None:
        raise NotValidValueOf(
            await term_name(conn, term_id), await term_name(conn, whole.term_id), column_name
        )
    refs = glossary_term_value_refs
    held = (
        await conn.execute_core(
            select(refs.c.term_id).where(
                (refs.c.table_id == table_id)
                & (refs.c.column_name == column_name)
                & (refs.c.value == value)
            )
        )
    ).fetchone()
    if held is not None and held.term_id == term_id:
        return
    if held is not None:
        raise ValueAlreadyBound(
            column_name, value, held.term_id, await term_name(conn, held.term_id)
        )
    await conn.execute_core(
        insert(refs).values(
            term_id=term_id, table_id=table_id, column_name=column_name, value=value
        )
    )
    await _touch(conn, term_id)


async def unbind_value(
    conn: "Connection", term_id: int, table_id: int, column_name: str, value: str
) -> bool:
    """Take ``term_id`` off ``value`` of a table's column (REQ-2385); False when it held none."""
    refs = glossary_term_value_refs
    result = await conn.execute_core(
        _delete(refs).where(
            (refs.c.term_id == term_id)
            & (refs.c.table_id == table_id)
            & (refs.c.column_name == column_name)
            & (refs.c.value == value)
        )
    )
    removed = (result.rowcount or 0) > 0
    if removed:
        await _touch(conn, term_id)
    return removed


async def term_value_refs(conn: "Connection", term_id: int) -> list[dict]:
    """The column values ``term_id`` is bound to (REQ-2385), each with its table's address."""
    refs = glossary_term_value_refs
    rows = (
        await conn.execute_core(
            select(refs.c.table_id, refs.c.column_name, refs.c.value, *_TABLE_ADDRESS)
            .join(registered_tables, registered_tables.c.id == refs.c.table_id)
            .where(refs.c.term_id == term_id)
            .order_by(registered_tables.c.table_name, refs.c.column_name, refs.c.value)
        )
    ).fetchall()
    return [dict(r._mapping) for r in rows]


async def column_value_refs(conn: "Connection", table_id: int, column_name: str) -> dict[str, int]:
    """The values of a table's column bound to a term (REQ-2385), each with its term's id."""
    refs = glossary_term_value_refs
    rows = (
        await conn.execute_core(
            select(refs.c.value, refs.c.term_id).where(
                (refs.c.table_id == table_id) & (refs.c.column_name == column_name)
            )
        )
    ).fetchall()
    return {r.value: r.term_id for r in rows}


async def term_column_refs(conn: "Connection", term_id: int) -> list[dict]:
    """The table columns ``term_id`` is bound to whole: ``{table_id, column_name, column}``, the
    ``column`` as it is shown, by its logical name (:func:`_labelled_columns`)."""
    refs = glossary_term_refs
    rows = (
        await conn.execute_core(
            select(
                refs.c.table_id,
                refs.c.column_name,
                *_TABLE_ADDRESS,
                registered_tables.c.alias,
                table_columns.c.alias.label("column_alias"),
            )
            .join(registered_tables, registered_tables.c.id == refs.c.table_id)
            .outerjoin(table_columns, _ref_column(refs))
            .where(refs.c.term_id == term_id)
            .order_by(registered_tables.c.table_name, refs.c.column_name)
        )
    ).fetchall()
    return [
        {
            "table_id": r.table_id,
            "column_name": r.column_name,
            "column": _column_label(r),
        }
        for r in rows
    ]


@dataclass(frozen=True)
class TwoValues:
    """A column measured to hold exactly two values and no null (REQ-2385): its latest profile
    run read the whole table and found ``rows`` rows, no null and these two distinct values."""

    values: tuple[str, str]
    rows: int
    run_id: str


async def two_valued_column(
    conn: "Connection", table_id: int, column_name: str
) -> TwoValues | None:
    """The column's two values when the table's latest measured profile run read the whole table
    (not a sample: a sample proves no value absent) and found the column holds exactly two
    distinct values and no null (REQ-2385). None otherwise, and for a table never profiled."""
    from provisa.judgments.evidence import latest_run
    from provisa.profiler.schema import result_exists, result_sa_table

    reg = (
        await conn.execute_core(
            select(*_TABLE_ADDRESS[:3]).where(registered_tables.c.id == table_id)
        )
    ).fetchone()
    if reg is None:
        return None
    run = await latest_run(conn, None, dict(reg._mapping))
    if run is None:
        return None
    tid, run_id = run
    runs = result_sa_table(reg.table_name, tid, "runs")
    sampled = (
        await conn.execute_core(select(runs.c.sampled).where(runs.c.run_id == run_id))
    ).scalar_one()
    if sampled is not False:
        return None
    columns = result_sa_table(reg.table_name, tid, "columns")
    measured = (
        await conn.execute_core(
            select(
                columns.c.column_name,
                columns.c.row_count,
                columns.c.null_count,
                columns.c.distinct_count,
            ).where((columns.c.run_id == run_id) & (columns.c.physical_column == column_name))
        )
    ).fetchone()
    if (
        measured is None
        or not measured.row_count
        or measured.null_count != 0
        or measured.distinct_count != 2
    ):
        return None
    if not await result_exists(conn, reg.table_name, tid, "top_values", None):
        return None
    top = result_sa_table(reg.table_name, tid, "top_values")
    values = sorted(
        {
            r.value
            for r in (
                await conn.execute_core(
                    select(top.c.value).where(
                        (top.c.run_id == run_id)
                        & (top.c.column_name == measured.column_name)
                        & (top.c.kind == "frequency")
                    )
                )
            ).fetchall()
        }
    )
    if len(values) != 2:
        return None
    return TwoValues(values=(values[0], values[1]), rows=int(measured.row_count), run_id=run_id)


async def orphaned_value_refs(conn: "Connection") -> list[dict]:
    """The value refs whose column ref was dropped or moved (REQ-2385): the column is no longer
    bound whole, or is bound whole to a term the value's term is not a confirmed VALID_VALUE_OF.
    Each ``{term_id, table_id, column_name, value, column, column_term_id}``, the ``column`` as
    it is shown, by its logical name; ``column_term_id`` is None for a dropped column ref."""
    refs = glossary_term_value_refs
    whole = glossary_term_refs
    rows = (
        await conn.execute_core(
            select(
                refs.c.term_id,
                refs.c.table_id,
                refs.c.column_name,
                refs.c.value,
                whole.c.term_id.label("column_term_id"),
                *_TABLE_ADDRESS,
                registered_tables.c.alias,
                table_columns.c.alias.label("column_alias"),
            )
            .join(registered_tables, registered_tables.c.id == refs.c.table_id)
            .outerjoin(table_columns, _ref_column(refs))
            .outerjoin(
                whole,
                (whole.c.table_id == refs.c.table_id) & (whole.c.column_name == refs.c.column_name),
            )
            .order_by(registered_tables.c.table_name, refs.c.column_name, refs.c.value)
        )
    ).fetchall()
    parents = {
        (r.from_term_id, r.to_term_id)
        for r in (
            await conn.execute_core(
                select(glossary_term_edges.c.from_term_id, glossary_term_edges.c.to_term_id).where(
                    (glossary_term_edges.c.rel_type == "VALID_VALUE_OF") & _CONFIRMED
                )
            )
        ).fetchall()
    }
    return [
        {
            "term_id": r.term_id,
            "table_id": r.table_id,
            "column_name": r.column_name,
            "value": r.value,
            "column": _column_label(r),
            "column_term_id": r.column_term_id,
        }
        for r in rows
        if r.column_term_id is None or (r.term_id, r.column_term_id) not in parents
    ]


async def _command_links(conn: "Connection", term_id: "int | None" = None) -> list[Any]:
    """The links of terms to the commands that carry them out (REQ-2178), ``(term_id,
    command_name)`` in name order: ``term_id``'s, or every term's."""
    links = glossary_term_commands
    query = select(links.c.term_id, links.c.command_name).order_by(links.c.command_name)
    if term_id is not None:
        query = query.where(links.c.term_id == term_id)
    return list((await conn.execute_core(query)).fetchall())


async def link_command(conn: "Connection", term_id: int, command_name: str) -> None:
    """Link ``term_id`` to a command that carries it out (REQ-2178). A term of any role takes the
    link, and it grounds nothing: it is no ref. A link already held changes nothing."""
    if not await term_exists(conn, term_id):
        raise TermNotFound(f"term {term_id} not found")
    if command_name in {r.command_name for r in await _command_links(conn, term_id)}:
        return
    await conn.execute_core(
        insert(glossary_term_commands).values(term_id=term_id, command_name=command_name)
    )
    await _touch(conn, term_id)


async def unlink_command(conn: "Connection", term_id: int, command_name: str) -> bool:
    """Remove a link of :func:`link_command`. False when the term holds none."""
    links = glossary_term_commands
    removed = await conn.execute_core(
        _delete(links).where((links.c.term_id == term_id) & (links.c.command_name == command_name))
    )
    if not removed.rowcount:
        return False
    await _touch(conn, term_id)
    return True


async def terms_of_command(conn: "Connection", command_name: str) -> list[dict]:
    """The terms a command carries out (REQ-2178), by name: each its id, name and domains. A
    retired term keeps its links as the record of what it was, and is not told of here."""
    links = glossary_term_commands
    rows = (
        await conn.execute_core(
            select(glossary_terms.c.id, glossary_terms.c.name)
            .join(links, links.c.term_id == glossary_terms.c.id)
            .where(links.c.command_name == command_name, glossary_terms.c.retired.is_(False))
            .order_by(glossary_terms.c.name, glossary_terms.c.id)
        )
    ).fetchall()
    scopes = await term_domains(conn)
    return [{"id": r.id, "name": r.name, "domains": scopes.get(r.id, set())} for r in rows]


async def command_column_terms(conn: "Connection", command_name: str) -> dict[str, dict]:
    """The term each of a command's output columns means (REQ-1159), by column: its id and name."""
    refs = glossary_term_refs
    rows = (
        await conn.execute_core(
            select(refs.c.column_name, glossary_terms.c.id, glossary_terms.c.name)
            .join(glossary_terms, glossary_terms.c.id == refs.c.term_id)
            .where(refs.c.command_name == command_name)
        )
    ).fetchall()
    return {r.column_name: {"id": r.id, "name": r.name} for r in rows}


async def term_edges(conn: "Connection") -> list[tuple[int, int, str]]:  # REQ-2135
    """Every confirmed edge between terms: (from term id, to term id, relationship type). A
    proposed edge (REQ-2281 rule 2) states nothing until a steward confirms it."""
    rows = await conn.execute_core(
        select(
            glossary_term_edges.c.from_term_id,
            glossary_term_edges.c.to_term_id,
            glossary_term_edges.c.rel_type,
        ).where(_CONFIRMED)
    )
    return [(r.from_term_id, r.to_term_id, r.rel_type) for r in rows.fetchall()]


#: REQ-2281 rule 3 (amended 2026-12-06): the one term edge type that may run from a term to itself,
#: a hierarchy among the term's own members.
SELF_EDGE_TYPE = "PART_OF"


async def add_edge(
    conn: "Connection",
    from_term_id: int,
    to_term_id: int,
    rel_type: str,
) -> None:
    """Add (or restate) the edge, confirmed: a person stating an edge confirms it, a proposed one
    included (REQ-2281 rule 2). Only a PART_OF edge may relate a term to itself: a hierarchy among
    the term's own members (a customer and its parent customer; REQ-2281, amended 2026-12-06);
    every other self-edge is refused."""
    if rel_type not in TERM_EDGE_TYPES:
        raise ValueError(f"rel_type must be one of {TERM_EDGE_TYPES}")
    if from_term_id == to_term_id and rel_type != SELF_EDGE_TYPE:
        raise ValueError(f"a term cannot relate to itself by {rel_type}; only {SELF_EDGE_TYPE} can")
    for tid in (from_term_id, to_term_id):
        exists = (
            await conn.execute_core(select(glossary_terms.c.id).where(glossary_terms.c.id == tid))
        ).fetchone()
        if exists is None:
            raise ValueError(f"term {tid} does not exist")
    await conn.upsert(
        glossary_term_edges,
        {
            "from_term_id": from_term_id,
            "to_term_id": to_term_id,
            "rel_type": rel_type,
            "status": CONFIRMED,
        },
        index_elements=["from_term_id", "to_term_id", "rel_type"],
        update_columns=["status"],
    )
    await _touch(conn, from_term_id, to_term_id)


def _edge_where(from_term_id: int, to_term_id: int, rel_type: str) -> Any:
    return (
        (glossary_term_edges.c.from_term_id == from_term_id)
        & (glossary_term_edges.c.to_term_id == to_term_id)
        & (glossary_term_edges.c.rel_type == rel_type)
    )


async def confirm_edge(
    conn: "Connection", from_term_id: int, to_term_id: int, rel_type: str
) -> bool:
    """REQ-2281 rule 2 (amended 2026-12-03): a steward confirms a proposed term edge, its type as
    the table relationship's kind proposed it. False when there is no such proposed edge."""
    return await _move_edge(conn, from_term_id, to_term_id, rel_type, PROPOSED, CONFIRMED)


async def unconfirm_edge(
    conn: "Connection", from_term_id: int, to_term_id: int, rel_type: str
) -> bool:
    """REQ-2281 (BULK ACCEPT UNDOES AS ONE): a confirmed term edge is the proposal it was again.
    False when there is no such confirmed edge."""
    return await _move_edge(conn, from_term_id, to_term_id, rel_type, CONFIRMED, PROPOSED)


async def reject_edge(
    conn: "Connection", from_term_id: int, to_term_id: int, rel_type: str
) -> bool:
    """REQ-2281 rule 2: a steward rejects a proposed term edge. The row stays, rejected, so the
    kind never proposes the pair and type again; it is read nowhere but the term's rejected list.
    False when there is no such proposed edge."""
    return await _move_edge(conn, from_term_id, to_term_id, rel_type, PROPOSED, REJECTED)


async def edge_rejected(
    conn: "Connection", from_term_id: int, to_term_id: int, rel_type: str
) -> bool:
    """Whether a steward rejected this term edge (REQ-2281 rule 2)."""
    found = await conn.execute_core(
        select(glossary_term_edges.c.id).where(
            _edge_where(from_term_id, to_term_id, rel_type)
            & (glossary_term_edges.c.status == REJECTED)
        )
    )
    return found.fetchone() is not None


async def restore_edge(
    conn: "Connection", from_term_id: int, to_term_id: int, rel_type: str
) -> bool:
    """REQ-2281 rule 2: a steward restores a rejected term edge to a proposal, to confirm or
    reject again. False when there is no such rejected edge."""
    return await _move_edge(conn, from_term_id, to_term_id, rel_type, REJECTED, PROPOSED)


async def _move_edge(
    conn: "Connection", from_term_id: int, to_term_id: int, rel_type: str, was: str, now: str
) -> bool:
    result = await conn.execute_core(
        update(glossary_term_edges)
        .where(
            _edge_where(from_term_id, to_term_id, rel_type) & (glossary_term_edges.c.status == was)
        )
        .values(status=now)
    )
    if (result.rowcount or 0) == 0:
        return False
    await _touch(conn, from_term_id, to_term_id)
    return True


async def propose_term_edges(conn: "Connection") -> list[tuple[int, int, str]]:
    """REQ-2281 rule 2 (amended 2026-12-03): write the term edges the table relationships' kinds
    propose (:func:`provisa.core.term_edge_proposals.proposals`) that no edge states yet, as
    proposed, and return them. A rejected edge is an edge stated, so its pair and type are never
    proposed again. A proposal of a type no kind proposes (RELATED_TO, once proposed by the kind
    related) is removed; a confirmed or a rejected edge of it stays. Current with the model: run whenever the term edges are read for
    a steward, so a new relationship, kind, class term or approval shows its proposal."""
    rels = [
        dict(r._mapping)
        for r in (
            await conn.execute_core(
                select(
                    relationships.c.source_table_id,
                    relationships.c.target_table_id,
                    relationships.c.cardinality,
                    relationships.c.relation_kind,
                    relationships.c.via_table_id,
                ).where(relationships.c.retired.is_(False))
            )
        ).fetchall()
    ]
    class_terms = {
        r.id: r.class_term_id
        for r in (
            await conn.execute_core(
                select(registered_tables.c.id, registered_tables.c.class_term_id).where(
                    registered_tables.c.class_term_id.is_not(None)
                )
            )
        ).fetchall()
    }
    approved = {
        r.id
        for r in (await conn.execute_core(select(glossary_terms))).fetchall()
        if term_status(r._mapping) == "approved"
    }
    edges = (
        await conn.execute_core(
            select(
                glossary_term_edges.c.from_term_id,
                glossary_term_edges.c.to_term_id,
                glossary_term_edges.c.rel_type,
                glossary_term_edges.c.status,
            )
        )
    ).fetchall()
    # A read proposes, so nothing is written where there is nothing to remove; the statement states
    # the status again, so an edge a steward confirms meanwhile stays.
    if any(r.status == PROPOSED and r.rel_type not in PROPOSED_TYPES for r in edges):
        await conn.execute_core(_delete(glossary_term_edges).where(_NO_LONGER_PROPOSED))
    existing = [(r.from_term_id, r.to_term_id, r.rel_type) for r in edges]
    found = proposals(rels, class_terms, approved, existing)
    for a, b, rel_type in found:
        await conn.upsert(
            glossary_term_edges,
            {"from_term_id": a, "to_term_id": b, "rel_type": rel_type, "status": PROPOSED},
            index_elements=["from_term_id", "to_term_id", "rel_type"],
            update_columns=[],
        )
    return found


async def retype_edge(
    conn: "Connection", from_term_id: int, to_term_id: int, rel_type: str, new_rel_type: str
) -> bool:
    """Change an existing relationship's type, keeping its direction and endpoints.

    ``rel_type`` is part of the edge's identity, so this is a delete and an insert rather
    than an UPDATE; doing it here keeps the pair atomic within the caller's transaction. A
    curator retyping SYNONYM_OF to KIND_OF is correcting the same statement about the same
    two terms, not withdrawing one relationship and asserting another, so the UI must not
    make them delete and re-add it.
    """
    if new_rel_type not in TERM_EDGE_TYPES:
        raise ValueError(f"rel_type must be one of {TERM_EDGE_TYPES}")
    if not await remove_edge(conn, from_term_id, to_term_id, rel_type):
        return False
    await add_edge(conn, from_term_id, to_term_id, new_rel_type)
    return True


async def remove_edge(
    conn: "Connection", from_term_id: int, to_term_id: int, rel_type: str
) -> bool:
    result = await conn.execute_core(
        _delete(glossary_term_edges).where(
            (glossary_term_edges.c.from_term_id == from_term_id)
            & (glossary_term_edges.c.to_term_id == to_term_id)
            & (glossary_term_edges.c.rel_type == rel_type)
        )
    )
    removed = (result.rowcount or 0) > 0
    if removed:
        await _touch(conn, from_term_id, to_term_id)
    return removed


async def add_expert(
    conn: "Connection", term_id: int, user_id: str, *, kind: str = "expert"
) -> None:
    if kind not in ("expert", "author"):
        raise ValueError("kind must be 'expert' or 'author'")
    exists = (
        await conn.execute_core(select(glossary_terms.c.id).where(glossary_terms.c.id == term_id))
    ).fetchone()
    if exists is None:
        raise ValueError(f"term {term_id} does not exist")
    await conn.upsert(
        glossary_term_experts,
        {"term_id": term_id, "user_id": user_id, "kind": kind},
        index_elements=["term_id", "user_id"],
        update_columns=["kind"],
    )


async def term_authors(conn: "Connection", term_id: int) -> set[str]:
    """The user ids that AUTHORED this term — the stewardship half of the curation gate (REQ-1592).

    ``kind='author'`` only. An expert is a contact ("ask me about this"), and turning that list
    into an access-control list would make naming a knowledgeable colleague a hostile act: it would
    hand them the term and cost the person who named them nothing but their own authority. An
    author claimed the definition, so an author owns it.

    An empty result is the UNCLAIMED state, in which the ordinary domain rule decides — that is the
    window in which a term's first author claims it.
    """
    rows = (
        await conn.execute_core(
            select(glossary_term_experts.c.user_id).where(
                (glossary_term_experts.c.term_id == term_id)
                & (glossary_term_experts.c.kind == "author")
            )
        )
    ).fetchall()
    return {r.user_id for r in rows}


async def remove_expert(conn: "Connection", term_id: int, user_id: str) -> bool:
    result = await conn.execute_core(
        _delete(glossary_term_experts).where(
            (glossary_term_experts.c.term_id == term_id)
            & (glossary_term_experts.c.user_id == user_id)
        )
    )
    return (result.rowcount or 0) > 0


async def axioms(conn: "Connection") -> list[dict]:  # REQ-2163
    """The ontology's RDFS/OWL/SKOS statements, one per row of the ontology schema's _axioms
    view: the view states them, so its rule is the one every reader of axioms gets."""
    from sqlalchemy import text

    rows = await conn.execute_core(
        text(
            "SELECT subject_term_id, predicate, object_term_id, object_iri, object_literal "
            "FROM _axioms_ontology WHERE object_table_id IS NULL ORDER BY id"
        )
    )
    return [dict(r._mapping) for r in rows.fetchall()]


async def export_graph(conn: "Connection") -> dict:
    """The whole term graph in one shape for the metadata-export builder (REQ-1387):
    terms, column and table refs joined to their table's config identity, edges, and experts."""
    terms = [
        dict(r._mapping)
        for r in (
            await conn.execute_core(select(glossary_terms).order_by(glossary_terms.c.id))
        ).fetchall()
    ]
    refs = [
        dict(r._mapping)
        for r in (
            await conn.execute_core(
                select(
                    glossary_term_refs.c.term_id,
                    glossary_term_refs.c.column_name,
                    registered_tables.c.source_id,
                    registered_tables.c.schema_name,
                    registered_tables.c.table_name,
                ).join(
                    registered_tables,
                    glossary_term_refs.c.table_id == registered_tables.c.id,
                )
            )
        ).fetchall()
    ]
    edges = [
        dict(r._mapping)
        for r in (
            await conn.execute_core(
                select(
                    glossary_term_edges.c.from_term_id,
                    glossary_term_edges.c.to_term_id,
                    glossary_term_edges.c.rel_type,
                ).where(_CONFIRMED)
            )
        ).fetchall()
    ]
    experts = [
        dict(r._mapping)
        for r in (
            await conn.execute_core(
                select(
                    glossary_term_experts.c.term_id,
                    glossary_term_experts.c.user_id,
                    glossary_term_experts.c.kind,
                )
            )
        ).fetchall()
    ]
    # REQ-1387 (GROUNDED TO A TABLE): a class term's tables, by their config identity.
    table_refs = [
        dict(r._mapping)
        for r in (
            await conn.execute_core(
                select(
                    registered_tables.c.class_term_id.label("term_id"),
                    registered_tables.c.source_id,
                    registered_tables.c.schema_name,
                    registered_tables.c.table_name,
                ).where(registered_tables.c.class_term_id.is_not(None))
            )
        ).fetchall()
    ]
    # REQ-2385 (amended 2026-12-08): the column values terms are bound to, by config identity.
    value_refs = [
        dict(r._mapping)
        for r in (
            await conn.execute_core(
                select(
                    glossary_term_value_refs.c.term_id,
                    glossary_term_value_refs.c.column_name,
                    glossary_term_value_refs.c.value,
                    registered_tables.c.source_id,
                    registered_tables.c.schema_name,
                    registered_tables.c.table_name,
                ).join(
                    registered_tables,
                    glossary_term_value_refs.c.table_id == registered_tables.c.id,
                )
            )
        ).fetchall()
    ]
    # REQ-1387 (amended 2026-12-19, A METRIC GROUNDS ITS TERM): each table, by config identity,
    # a metric naming a term reads -- the term is rooted in the export when one of them publishes.
    metric_refs = await _metric_table_refs(conn)
    # REQ-2141 (amended 2026-12-08): a term the ontology leaves out is not exported, nor anything
    # of it, nor an edge reaching it.
    scope = await term_domains(conn)
    technical = await technical_domains(conn)  # REQ-1375 (amended 2026-12-08)
    kept = {
        t["id"]
        for t in terms
        if not term_excluded_from_ontology(scope.get(t["id"], set()), technical)
    }
    terms = [t for t in terms if t["id"] in kept]
    refs, table_refs, value_refs, metric_refs, experts = (
        [r for r in rows if r["term_id"] in kept]
        for rows in (refs, table_refs, value_refs, metric_refs, experts)
    )
    edges = [e for e in edges if e["from_term_id"] in kept and e["to_term_id"] in kept]
    # REQ-2141: abstract is derived -- a term rooted in no column and no table is a Concept.
    rooted = {r["term_id"] for r in refs} | {r["term_id"] for r in table_refs}
    statuses = await term_statuses(conn)  # REQ-2144
    for term in terms:
        term["is_abstract"] = term["id"] not in rooted
        term["status"] = statuses[term["id"]]
    # REQ-1591: each term's domains, by the one rule -- a catalog that files terms by domain
    # (Purview's Unified Catalog) places them from these.
    domains = [
        {"term_id": term_id, "domain_id": domain_id}
        for term_id, held in sorted(scope.items())
        if term_id in kept
        for domain_id in sorted(held)
    ]
    return {
        "terms": terms,
        "refs": refs,
        "table_refs": table_refs,
        "value_refs": value_refs,
        "metric_refs": metric_refs,
        "edges": edges,
        "experts": experts,
        "domains": domains,
        # REQ-2237: each term's kept statements, written back out by the ontology exports.
        "statements": [
            {"term_id": term_id, "statements": held}
            for term_id, held in sorted((await term_statements(conn)).items())
            if term_id in kept
        ],
    }


# ---------------------------------------------------------------------------
# Class grounding: a term names what a whole table's rows are (REQ-2130)
# ---------------------------------------------------------------------------


class TermNotFound(LookupError):
    pass


class TableNotFound(LookupError):
    pass


class TableHasNoPrimaryKey(ValueError):
    def __init__(self, table: str) -> None:
        super().__init__(f"table {table} has no primary key")
        self.table = table


class TableAlreadyGrounded(ValueError):
    def __init__(self, table: str, term_id: int, term_name: str) -> None:
        super().__init__(f"table {table} is already grounded by term {term_name!r}")
        self.table = table
        self.term_id = term_id
        self.term_name = term_name


# REQ-2141 (amended 2026-10-23): a term's ontology role is exclusive. It is a Class, grounded in
# tables, or a Property, owning column refs -- never both, so a term names one thing.
_ROLES_EXCLUSIVE = (
    "a term is either a Class, grounded in tables, or a Property, owning column refs, never both"
)


class TermIsProperty(ValueError):
    """A table grounding refused: the term holds columns that do not refer to the table's rows --
    value columns, not the table's key nor a reference to it (REQ-2141 amended 2026-12-05)."""

    def __init__(self, term: str, columns: list[str]) -> None:
        super().__init__(
            f"term {term!r} holds columns that are not the table's key or a reference to it "
            f"({', '.join(columns)}), so it cannot ground the table: those columns make it a "
            "Property"
        )
        self.term = term
        self.columns = columns


class KeyColumnDerived(ValueError):
    """A move refused: the column is a key, whose ref is placed by derivation on its table's (or
    its target's) Class term, never by hand (REQ-2141)."""

    def __init__(self, column: str, table: str, cls: str) -> None:
        super().__init__(
            f"column {table}.{column} is a key: it follows its table's class ({cls!r}), and is "
            "not moved by hand"
        )
        self.column = column
        self.table = table
        self.cls = cls


class TermIsClass(ValueError):
    """A column ref refused: the term is grounded in tables (it is a Class)."""

    def __init__(self, term: str, tables: list[str]) -> None:
        super().__init__(
            f"term {term!r} grounds tables ({', '.join(tables)}), so it cannot own a column ref: "
            + _ROLES_EXCLUSIVE
        )
        self.term = term
        self.tables = tables


_TABLE_ADDRESS = (
    registered_tables.c.source_id,
    registered_tables.c.schema_name,
    registered_tables.c.table_name,
    registered_tables.c.domain_id,
)


def _address(row: Any) -> str:
    return f"{row.source_id}.{row.schema_name}.{row.table_name}"


def table_label(domain_id: str, table_name: str, alias: str | None) -> str:
    """A table as the logical model names it, as the entity form and Relationships show it:
    domain.table, the table by its alias where it has one (``naming.model_table_name``). Findings
    name tables this way, never by their physical address."""
    return f"{domain_id}.{model_table_name(table_name, alias)}"


def _ref_column(refs: Any) -> Any:
    """The join from a ref (its ``table_id`` and ``column_name``) to its column's own row, which a
    ref may outlive."""
    return (table_columns.c.table_id == refs.c.table_id) & (
        table_columns.c.column_name == refs.c.column_name
    )


def _column_label(row: Any) -> str:
    """``row``'s column as it is shown, domain.table.column: the table by :func:`table_label`, the
    column by its alias where it has one."""
    table = table_label(row.domain_id, row.table_name, row.alias)
    return f"{table}.{model_column_name(row.column_name, row.column_alias)}"


async def _table_labels(conn: "Connection", table_ids: "Iterable[int]") -> dict[int, str]:
    """:func:`table_label` of each of ``table_ids``."""
    rows = (
        await conn.execute_core(
            select(registered_tables.c.id, registered_tables.c.alias, *_TABLE_ADDRESS).where(
                registered_tables.c.id.in_(sorted(set(table_ids)))
            )
        )
    ).fetchall()
    return {r.id: table_label(r.domain_id, r.table_name, r.alias) for r in rows}


async def _labelled_columns(
    conn: "Connection", columns: "list[tuple[int, str, str]]"
) -> list[dict]:
    """``columns`` (table id, column, address) as ``{table_id, name}``, the name
    domain.table.column (:func:`table_label`), the column by its alias where it has one, in name
    order."""
    tables = {table_id for table_id, _, _ in columns}
    labels = await _table_labels(conn, tables)
    aliases = {
        (r.table_id, r.column_name): r.alias
        for r in (
            await conn.execute_core(
                select(
                    table_columns.c.table_id, table_columns.c.column_name, table_columns.c.alias
                ).where(table_columns.c.table_id.in_(sorted(tables)))
            )
        ).fetchall()
    }
    return sorted(
        (
            {
                "table_id": table_id,
                "name": f"{labels[table_id]}."
                f"{model_column_name(column, aliases.get((table_id, column)))}",
            }
            for table_id, column, _ in columns
        ),
        key=lambda c: c["name"],
    )


async def term_name(conn: "Connection", term_id: int) -> str:
    row = (
        await conn.execute_core(select(glossary_terms.c.name).where(glossary_terms.c.id == term_id))
    ).fetchone()
    if row is None:
        raise TermNotFound(f"term {term_id} not found")
    return row.name


async def _term_table_ids(conn: "Connection", term_id: int) -> set[int]:
    rows = (
        await conn.execute_core(
            select(registered_tables.c.id).where(registered_tables.c.class_term_id == term_id)
        )
    ).fetchall()
    return {r.id for r in rows}


async def _class_derived(conn: "Connection", table_id: int) -> bool:
    """Whether ``table_id``'s Class grounding is one the sync derived, not one a person made."""
    return bool(
        (
            await conn.execute_core(
                select(registered_tables.c.class_term_derived).where(
                    registered_tables.c.id == table_id
                )
            )
        ).scalar_one()
    )


async def _derived_here_only(conn: "Connection", table_id: int, term_id: int) -> bool:
    """Whether ``term_id`` is a draft Class the sync derived for ``table_id`` alone: it grounds no
    other table and holds no other table's ref. The table's own proposal (REQ-2141), not one a
    person declared nor its concept's Class it joined (:func:`_derive_class` joins only a Class
    grounding another table)."""
    derived = (
        await conn.execute_core(
            select(registered_tables.c.class_term_derived).where(registered_tables.c.id == table_id)
        )
    ).scalar_one()
    if not derived or await _term_table_ids(conn, term_id) != {table_id}:
        return False
    holders = {
        r.table_id
        for r in (
            await conn.execute_core(
                select(glossary_term_refs.c.table_id).where(glossary_term_refs.c.term_id == term_id)
            )
        ).fetchall()
    }
    return holders <= {table_id}


async def _non_key_refs(
    conn: "Connection", term_id: int, *, also_grounding: "Iterable[int]" = ()
) -> list[str]:
    """The column refs ``term_id`` holds that a Class may not (:func:`_non_key_columns`), as
    source.schema.table.column."""
    return [
        address
        for _, _, address in await _non_key_columns(conn, term_id, also_grounding=also_grounding)
    ]


async def _non_key_columns(
    conn: "Connection", term_id: int, *, also_grounding: "Iterable[int]" = ()
) -> list[tuple[int, str, str]]:
    """The column refs ``term_id`` holds that a Class may not (REQ-2141): every ref but the names
    it holds (:func:`_class_targets`, REQ-1387 amended 2026-12-01) and the key
    refs that target it -- its tables' primary keys (with ``also_grounding``, the tables it is
    about to ground) and the foreign keys referring to them. Each as its table id, its column and
    its source.schema.table.column address."""
    assume = dict.fromkeys(also_grounding, term_id)
    rows = await _without_soft_identifiers(conn, await _held_refs(conn, term_id))
    targets = {
        t: await _held_targets(conn, t, assume=assume)
        for t in dict.fromkeys(r.table_id for r in rows)
    }
    return _not_targeting(rows, targets, term_id)


async def _held_targets(
    conn: "Connection",
    table_id: int,
    *,
    assume: "dict[int, int] | None" = None,
    facts: _KeyFacts | None = None,
) -> dict[str, int]:
    """Where each column of ``table_id`` a Class may hold puts its ref: :func:`_class_targets`,
    and each column traced by lineage to a column grounded elsewhere on that column's term
    (:func:`lineage_terms`). REQ-2141 (amended 2026-12-08, DERIVED BY LINEAGE): a traced column
    adds its ref to the term its source column grounds, so it is that term's as its source is --
    view_slowest_pages.request_id carries access_log's key and is a ref to the access log Class,
    not a value column making it a Property. The same merge the table sync places refs by
    (:func:`sync_table_refs`)."""
    return {
        **await _class_targets(conn, table_id, assume=assume, facts=facts),
        **await lineage_terms(conn, table_id),
    }


async def _held_refs(conn: "Connection", term_id: int) -> list[Any]:
    """The column refs ``term_id`` holds, with their tables' addresses, in address order."""
    return list(
        (
            await conn.execute_core(
                select(
                    glossary_term_refs.c.table_id,
                    glossary_term_refs.c.column_name,
                    *_TABLE_ADDRESS[:3],
                )
                .join(registered_tables, glossary_term_refs.c.table_id == registered_tables.c.id)
                .where(glossary_term_refs.c.term_id == term_id)
                .order_by(*_TABLE_ADDRESS[:3], glossary_term_refs.c.column_name)
            )
        ).fetchall()
    )


def _not_targeting(
    rows: "list[Any]", targets: "Mapping[int, Mapping[str, int]]", term_id: int
) -> list[tuple[int, str, str]]:
    """Each of ``rows`` (held refs) whose column ``targets`` places on a term other than
    ``term_id``, as its table id, its column and its address."""
    return [
        (r.table_id, r.column_name, f"{_address(r)}.{r.column_name}")
        for r in rows
        if targets[r.table_id].get(r.column_name) != term_id
    ]


class _Asked(dict[int, int]):
    """An empty ``assume`` that records which tables :func:`_class_targets` asks it of: a run that
    never asked of a table is the same run with that table assumed (class_tables)."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: set[object] = set()

    def __bool__(self) -> bool:  # kept, not replaced by ``assume or {}``
        return True

    def __contains__(self, key: object) -> bool:  # object-ok: dict.__contains__ takes any key
        self.asked.add(key)
        return False


class _HeldReads:
    """:func:`_non_key_columns` over many terms or many tables in one pass, each table read once:
    what a table's columns target is the same whichever term asks, so it is kept, and made again
    only for a table assumed grounded that the kept run asked of. A list reading every Class of a
    model would otherwise read each table again for each Class holding a column of it."""

    def __init__(self, conn: "Connection") -> None:
        self._conn = conn
        self._refs: dict[int, list[Any]] = {}
        self._soft: dict[int, set[str]] = {}
        self._targets: dict[int, dict[str, int]] = {}
        self._asked: dict[int, set[object]] = {}

    async def _held(self, term_id: int) -> list[Any]:
        """The refs ``term_id`` holds but the soft identifiers (:func:`_soft_identifiers`): a Class
        may hold those whatever table they are in."""
        if term_id not in self._refs:
            rows = await _held_refs(self._conn, term_id)
            for table_id in {r.table_id for r in rows} - self._soft.keys():
                self._soft[table_id] = await _soft_identifiers(self._conn, table_id)
            self._refs[term_id] = [r for r in rows if r.column_name not in self._soft[r.table_id]]
        return self._refs[term_id]

    async def _targets_of(self, table_id: int, assume: "dict[int, int]") -> dict[str, int]:
        if table_id not in self._targets:
            recorder = _Asked()
            self._targets[table_id] = await _held_targets(self._conn, table_id, assume=recorder)
            self._asked[table_id] = recorder.asked
        if self._asked[table_id].isdisjoint(assume):
            return self._targets[table_id]
        return await _held_targets(self._conn, table_id, assume=assume)

    async def non_key(
        self, term_id: int, *, also_grounding: "Iterable[int]" = ()
    ) -> list[tuple[int, str, str]]:
        """:func:`_non_key_columns` of ``term_id``."""
        assume = dict.fromkeys(also_grounding, term_id)
        rows = await self._held(term_id)
        targets = {
            t: await self._targets_of(t, assume) for t in dict.fromkeys(r.table_id for r in rows)
        }
        return _not_targeting(rows, targets, term_id)


async def _term_table_addresses(conn: "Connection", term_id: int) -> list[str]:
    rows = (
        await conn.execute_core(
            select(*_TABLE_ADDRESS[:3])
            .where(registered_tables.c.class_term_id == term_id)
            .order_by(*_TABLE_ADDRESS[:3])
        )
    ).fetchall()
    return [_address(r) for r in rows]


async def _term_table_labels(conn: "Connection", term_id: int) -> list[dict]:
    """The tables ``term_id`` grounds, each ``{table_id, name}`` by :func:`table_label`, in name
    order."""
    rows = (
        await conn.execute_core(
            select(registered_tables.c.id, registered_tables.c.alias, *_TABLE_ADDRESS)
            .where(registered_tables.c.class_term_id == term_id)
            .order_by(registered_tables.c.domain_id, registered_tables.c.table_name)
        )
    ).fetchall()
    return [
        {"table_id": r.id, "name": table_label(r.domain_id, r.table_name, r.alias)} for r in rows
    ]


async def refuse_class_on_property_held(conn: "Connection", term_id: int) -> None:
    """TermIsProperty when ``term_id``, as grounded now, holds non-key column refs (REQ-2141)."""
    columns = await _non_key_refs(conn, term_id)
    if columns:
        raise TermIsProperty(await term_name(conn, term_id), columns)


async def refuse_class_on_property(conn: "Connection", term_id: int, table_id: int) -> None:
    """TermIsProperty when grounding ``table_id`` on ``term_id`` would leave it a Class holding
    non-key column refs (REQ-2141)."""
    columns = await _non_key_refs(conn, term_id, also_grounding=(table_id,))
    if columns:
        raise TermIsProperty(await term_name(conn, term_id), columns)


async def class_tables(conn: "Connection", term_id: int) -> list[dict]:
    """For each registered table, whether ``term_id`` can be its Class (REQ-2141 amended
    2026-12-05, "a term with row-reference columns can be grounded in a table"): ``keyed``, the
    table has a key, declared or inferred; ``blocking``, each column the term holds that does not
    refer to the table's rows (:func:`_non_key_columns`), as its ``table_id`` and
    ``column_name``. The term can be the table's Class when it is keyed and nothing blocks."""
    if not await term_exists(conn, term_id):
        raise TermNotFound(f"term {term_id} not found")
    tables = (
        await conn.execute_core(select(registered_tables.c.id).order_by(*_TABLE_ADDRESS[:3]))
    ).fetchall()
    reads = _HeldReads(conn)
    held = await reads.non_key(term_id)
    # table_key, the declared primary keys read once: a table declaring none has its inferred key.
    declared = {
        r.table_id
        for r in (
            await conn.execute_core(
                select(table_columns.c.table_id).where(table_columns.c.is_primary_key).distinct()
            )
        ).fetchall()
    }
    out = []
    for r in tables:
        keyed = r.id in declared or bool(await table_key(conn, r.id))
        blocking = await reads.non_key(term_id, also_grounding=(r.id,)) if keyed and held else []
        out.append(
            {
                "table_id": r.id,
                "keyed": keyed,
                "blocking": [{"table_id": t, "column_name": c} for t, c, _ in blocking],
            }
        )
    return out


async def refuse_property_on_class(conn: "Connection", term_id: int) -> None:
    """TermIsClass when ``term_id`` grounds tables: a non-key column ref is not a Class's
    (REQ-2141)."""
    tables = await _term_table_addresses(conn, term_id)
    if tables:
        raise TermIsClass(await term_name(conn, term_id), tables)


async def role_conflicts(conn: "Connection") -> dict:
    """What breaks the roles' exclusivity (REQ-2141), reported and never changed:

    - ``terms``: each Class holding column refs a Class may not -- refs other than its tables'
      primary keys and the key columns landing on it by name -- with its tables and those columns;
    - ``tables``: each keyed table with no Class term because its concept is already a Property
      holding non-key refs, with that term and its columns; for an adopted view, because its
      entity's term is (:func:`_adopted`).

    Tables and columns are named as the logical model names them (:func:`table_label`): each
    table ``{table_id, name}``, each column ``{table_id, name}`` named domain.table.column."""
    classes = (
        await conn.execute_core(
            select(glossary_terms.c.id, glossary_terms.c.name)
            .where(glossary_terms.c.id.in_(_class_term_ids()))
            .order_by(glossary_terms.c.name)
        )
    ).fetchall()
    reads = _HeldReads(conn)
    terms = []
    for r in classes:
        columns = await reads.non_key(r.id)
        if columns:
            terms.append(
                {
                    "term_id": r.id,
                    "term": r.name,
                    "tables": await _term_table_labels(conn, r.id),
                    "columns": await _labelled_columns(conn, columns),
                }
            )
    keyed = select(table_columns.c.table_id).where(table_columns.c.is_primary_key)
    ungrounded = (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.class_name,
                registered_tables.c.alias,
                registered_tables.c.view_sql,
                registered_tables.c.golden_record,
                *_TABLE_ADDRESS,
            )
            .where(registered_tables.c.id.in_(keyed))
            .where(registered_tables.c.class_term_id.is_(None))
            .order_by(*_TABLE_ADDRESS[:3])
        )
    ).fetchall()
    by_name = {
        r.name: r.id
        for r in (
            await conn.execute_core(select(glossary_terms.c.id, glossary_terms.c.name))
        ).fetchall()
    }
    tables = []
    for t in ungrounded:
        adopted = None if t.golden_record is None else await _adopted(conn, t.id)
        if adopted is None:
            concept = _concept(t)
            term_id = by_name.get(concept)
        else:
            term_id = adopted.class_term
            concept = None if term_id is None else await term_name(conn, term_id)
        if term_id is None:
            continue
        columns = await reads.non_key(term_id, also_grounding=(t.id,))
        if columns:
            tables.append(
                {
                    "table_id": t.id,
                    "table": table_label(t.domain_id, t.table_name, t.alias),
                    "domain_id": t.domain_id,
                    "concept": concept,
                    "term_id": term_id,
                    "columns": await _labelled_columns(conn, columns),
                }
            )
    return {"terms": terms, "tables": tables, "tags": await misplaced_tags(conn)}


async def misplaced_tags(conn: "Connection") -> list[dict]:
    """REQ-2145: each tag that flows to columns on a term that has stopped being a Property: it
    stays, and is reported. Any other tag on a term is the term's own, whatever its role."""
    from provisa.core.term_tags import FLOWING_TAGS

    tag_rows = (
        await conn.execute_core(
            select(tag_assignments.c.tag_id, glossary_terms.c.id, glossary_terms.c.name)
            .join(glossary_terms, glossary_terms.c.id == tag_assignments.c.term_id)
            .where(
                tag_assignments.c.object_type == "term",
                tag_assignments.c.base_tag_id.in_(FLOWING_TAGS),
            )
            .order_by(glossary_terms.c.name, tag_assignments.c.tag_id)
        )
    ).fetchall()
    tagged = []
    for r in tag_rows:
        role = await term_role(conn, r.id)
        if role != "property":
            tagged.append({"term_id": r.id, "term": r.name, "tag_id": r.tag_id, "role": role})
    return tagged


async def term_role(conn: "Connection", term_id: int) -> str:
    """The term's role (REQ-2141): ``class`` when it grounds tables, ``property`` when it holds
    column refs, ``concept`` when it does neither."""
    if await _term_table_ids(conn, term_id):
        return "class"
    held = (
        await conn.execute_core(select(func.count()).where(glossary_term_refs.c.term_id == term_id))
    ).scalar_one()
    return "property" if held else "concept"


async def term_tags(conn: "Connection", term_id: int) -> list[dict]:
    """The tags on the term (REQ-2145), each with its reason."""
    rows = (
        await conn.execute_core(
            select(tag_assignments.c.tag_id, tag_assignments.c.reason)
            .where(tag_assignments.c.object_type == "term", tag_assignments.c.term_id == term_id)
            .order_by(tag_assignments.c.tag_id)
        )
    ).fetchall()
    return [dict(r._mapping) for r in rows]


async def term_column_count(conn: "Connection", term_id: int) -> int:
    """How many columns the term holds."""
    return (
        await conn.execute_core(select(func.count()).where(glossary_term_refs.c.term_id == term_id))
    ).scalar_one()


async def foreign_identifiers(conn: "Connection", table_id: int) -> dict[str, int]:
    """Each foreign identifier of ``table_id`` -- a column referring to another table's rows by a
    declared relationship (:func:`_references`) -- with the table it refers to."""
    return await _references(conn, table_id)


async def is_key_column(conn: "Connection", table_id: int, column_name: str) -> bool:
    """Whether the column's ref is placed on a Class by derivation (REQ-2141): an identifier of
    its table (:func:`table_identifiers`, amended 2026-12-07) or a declared foreign key."""
    return column_name in await table_identifiers(conn, table_id) or column_name in (
        await _references(conn, table_id)
    )


async def term_exists(conn: "Connection", term_id: int) -> bool:
    return (
        await conn.execute_core(select(glossary_terms.c.id).where(glossary_terms.c.id == term_id))
    ).fetchone() is not None


async def term_tables(conn: "Connection", term_id: int) -> list[dict]:
    """The tables and views ``term_id`` grounds, by their address, each grounding edge named
    ``class`` (REQ-2141)."""
    if not await term_exists(conn, term_id):
        raise TermNotFound(f"term {term_id} not found")
    rows = (
        await conn.execute_core(
            select(
                registered_tables.c.id.label("table_id"), *_TABLE_ADDRESS, registered_tables.c.alias
            )
            .where(registered_tables.c.class_term_id == term_id)
            .order_by(*_TABLE_ADDRESS[:3])
        )
    ).fetchall()
    return [dict(r._mapping) | {"edge_kind": CLASS_EDGE} for r in rows]


async def table_relationships(conn: "Connection", term_id: int) -> list[dict]:
    """REQ-2281 (THE TABLES SAY HOW THEY CONNECT): the table relationships in service that a table
    ``term_id`` grounds takes part in, as the source, the target or the junction, each by its own
    name (its stored Cypher type, REQ-351). ``source`` and ``target``: each end's table and the term
    it grounds, if any. ``from``: the table whose rows state the relationship -- the junction, else
    the one holding the reference, on the many side."""
    source = registered_tables.alias("source_table")
    target = registered_tables.alias("target_table")
    via = registered_tables.alias("via_table")
    ends = {"source": source, "target": target, "via": via}
    fields = ("id", "table_name", "alias", "domain_id", "class_term_id")
    terms = {end: glossary_terms.alias(f"{end}_term") for end in ("source", "target")}
    rows = (
        await conn.execute_core(
            select(
                relationships.c.id,
                relationships.c.cypher_type,
                relationships.c.cardinality,
                *(t.c[f].label(f"{end}_{f}") for end, t in ends.items() for f in fields),
                *(t.c.name.label(f"{end}_term_name") for end, t in terms.items()),
            )
            .select_from(
                relationships.join(source, source.c.id == relationships.c.source_table_id)
                .join(target, target.c.id == relationships.c.target_table_id)
                .outerjoin(via, via.c.id == relationships.c.via_table_id)
                .outerjoin(terms["source"], terms["source"].c.id == source.c.class_term_id)
                .outerjoin(terms["target"], terms["target"].c.id == target.c.class_term_id)
            )
            .where(
                relationships.c.retired.is_(False),
                or_(*(t.c.class_term_id == term_id for t in ends.values())),
            )
            .order_by(relationships.c.cypher_type, relationships.c.id)
        )
    ).fetchall()

    def table(row: Any, end: str) -> dict:
        return {
            "table_id": row[f"{end}_id"],
            "table_name": row[f"{end}_table_name"],
            "alias": row[f"{end}_alias"],
            "domain_id": row[f"{end}_domain_id"],
        }

    def grounded(row: Any, end: str) -> dict:
        held = row[f"{end}_class_term_id"]
        return table(row, end) | {
            "term": None if held is None else {"id": held, "name": row[f"{end}_term_name"]}
        }

    out = []
    for r in (row._mapping for row in rows):
        junction = r["via_id"] is not None
        holder = "target" if r["cardinality"] == "one-to-many" else "source"
        out.append(
            {
                "id": r["id"],
                "name": r["cypher_type"],
                "source": grounded(r, "source"),
                "target": grounded(r, "target"),
                "from": table(r, "via" if junction else holder),
            }
        )
    return out


async def _keyed_table(conn: "Connection", table_id: int) -> str:
    """The address of ``table_id``, refused when it has no key, declared or inferred -- its rows
    are then not identifiable instances of a class."""
    table = (
        await conn.execute_core(select(*_TABLE_ADDRESS).where(registered_tables.c.id == table_id))
    ).fetchone()
    if table is None:
        raise TableNotFound(f"table {table_id} not found")
    await refuse_excluded_table(conn, table_id)  # REQ-2141 (amended 2026-12-08)
    address = f"{table.source_id}.{table.schema_name}.{table.table_name}"
    # REQ-2141 (amended 2026-12-02): a table declaring no primary key is keyed by its inferred key.
    if not await table_key(conn, table_id):
        raise TableHasNoPrimaryKey(address)
    return address


async def _home_key_refs(
    conn: "Connection",
    table_id: int,
    *,
    keep: "frozenset[int]" = frozenset(),
    gave_way: "frozenset[int]" = frozenset(),
) -> None:
    """A table's Class changed: its key refs, and the foreign keys of the tables referring to
    it, go where REQ-2141 puts them; the terms they leave are settled but for ``keep``.
    ``gave_way``: the Class the table had before, whose soft identifiers of it follow the
    table's new Class."""
    await rehome_keys(conn, {table_id}, keep=keep, gave_way=gave_way)


async def _name_grounding(conn: "Connection", term_id: int, table_id: int) -> None:
    """Name a table's grounding in a term by both model URIs (REQ-1524)."""
    from provisa.core.repositories.table import model_name

    named = await model_name(conn, table_id)
    assert named is not None  # grounded just now
    term = await term_name(conn, term_id)
    model_change.name(
        "ground",
        model_change.uri(model_uri.term_uri, term),
        "to",
        model_change.uri(model_uri.named_table_uri, named.domain_id, named.name),
    )


async def _release_refs(
    conn: "Connection", term_id: int, table_id: int, release: "Iterable[tuple[int, str]]"
) -> None:
    """REQ-2141 (amended 2026-12-07): each named column ref of ``term_id`` leaves it, held by no
    term, as the term becomes ``table_id``'s Class. Only a column that would block that grounding
    (:func:`_non_key_columns`) is released: one the term does not hold is refused, and a key -- a
    primary or declared foreign key of any table -- or a reference to the table's rows comes with
    its Class and is never released by hand (KeyColumnDerived)."""
    release = list(release)
    if not release:
        return
    held = {(r.table_id, r.column_name): r for r in await _held_refs(conn, term_id)}
    blocking = {
        (t, c) for t, c, _ in await _non_key_columns(conn, term_id, also_grounding=(table_id,))
    }
    for at in release:
        row = held.get(at)
        if row is None:
            raise ValueError(f"term {term_id} holds no column {at[1]!r} of table {at[0]}")
        if at not in blocking or await is_key_column(conn, *at):
            follows = (await _key_targets(conn, at[0])).get(at[1], term_id)
            raise KeyColumnDerived(at[1], _address(row), await term_name(conn, follows))
    for ref_table, column_name in release:
        await conn.execute_core(
            _delete(glossary_term_refs).where(
                (glossary_term_refs.c.table_id == ref_table)
                & (glossary_term_refs.c.column_name == column_name)
                & (glossary_term_refs.c.term_id == term_id)
            )
        )


async def ground_table(
    conn: "Connection",
    term_id: int,
    table_id: int,
    *,
    release: "Iterable[tuple[int, str]]" = (),
) -> None:
    """Make ``term_id`` the class term of ``table_id``.

    Refused by name: a table without a primary key, whose rows are not identifiable instances,
    a term holding column refs a Class may not (a Property, REQ-2141), and a table a curated
    class (or this term) already grounds -- a table has one class term. A table's draft gives
    way. The table's key refs, and the foreign keys referring to it, move onto the term.
    ``release``: the term's column refs, as (table id, column), that leave it with the grounding
    and are held by no term (REQ-2141 amended 2026-12-07), so a term holding attribute columns
    can be made the table's Class in one change.
    """
    if not await term_exists(conn, term_id):
        raise TermNotFound(f"term {term_id} not found")
    address = await _keyed_table(conn, table_id)
    await _release_refs(conn, term_id, table_id, release)
    await refuse_class_on_property(conn, term_id, table_id)
    held = (
        await conn.execute_core(
            select(glossary_terms.c.id, glossary_terms.c.name)
            .join(registered_tables, registered_tables.c.class_term_id == glossary_terms.c.id)
            .where(registered_tables.c.id == table_id)
        )
    ).fetchone()
    if held is not None and (held.id == term_id or held.id not in await draft_class_terms(conn)):
        raise TableAlreadyGrounded(address, held.id, held.name)
    if held is not None:
        # The table's draft gives way to the curated class (REQ-2141).
        await identity.refuse_term_change(conn, table_id)
    await conn.execute_core(
        update(registered_tables)
        .where(registered_tables.c.id == table_id)
        .values(class_term_id=term_id, class_term_derived=False)
    )
    await _home_key_refs(
        conn, table_id, gave_way=frozenset() if held is None else frozenset({held.id})
    )
    await _name_grounding(conn, term_id, table_id)  # REQ-1524


async def declare_class_term(conn: "Connection", table_id: int, term_id: int) -> None:
    """A configuration's statement of ``table_id``'s class term (REQ-2141): the declarative model
    is the source of truth, so it replaces whatever term grounded the table before, and loading
    the same configuration again changes nothing. Another term in its place is refused while a
    same-entity relationship stands on the one it has (identity.TableInIdentity)."""
    await _keyed_table(conn, table_id)  # refuses a table whose rows are not identifiable
    await refuse_class_on_property(conn, term_id, table_id)
    await _ground(conn, table_id, term_id)


async def declare_class_terms(conn: "Connection", groundings: "Mapping[int, int]") -> None:
    """A configuration's class terms (``groundings``: table id -> term id), settled together
    (REQ-2141 amended 2026-12-07, PROJECTIONS AND DEMO GROUNDING): each term is checked against
    every table it is or becomes grounded in, so no table's place in the file decides whether
    another's grounding is refused. A ref the term holds only because the table sync named the
    column for it (:func:`_sync_placed`), placed before the term was a Class, is placed again
    by the sync once it is one, as the sync places a column registered after the Class
    (:func:`_property_term`), when its table is not one the term grounds. Every other ref no
    grounded table targets is refused (TermIsProperty), as for one table: a value column of a
    table the term grounds, whatever it is named, makes the term a Property there."""
    by_term: dict[int, set[int]] = {}
    for table_id, term_id in groundings.items():
        await _keyed_table(conn, table_id)  # refuses a table whose rows are not identifiable
        by_term.setdefault(term_id, set()).add(table_id)
    resync: set[int] = set()
    for term_id, tables in by_term.items():
        blocking = await _non_key_columns(conn, term_id, also_grounding=tables)
        elsewhere = [(t, c) for t, c, _ in blocking if t not in tables]
        placed = await _sync_placed(conn, term_id, elsewhere) | await _lineage_placed(
            conn, elsewhere
        )
        refused = [address for t, c, address in blocking if (t, c) not in placed]
        if refused:
            raise TermIsProperty(await term_name(conn, term_id), refused)
        resync |= {t for t, _ in placed}
    for table_id, term_id in groundings.items():
        await _ground(conn, table_id, term_id)
    for table_id in sorted(resync):
        await resync_table_refs(conn, table_id)
    # A key grounded before its ref's term became a Class left that ref where a curated Property's
    # stay (rehome_keys): with every Class now standing, it goes to its own table's.
    misplaced = {t for term_id in by_term for t, _, _ in await _non_key_columns(conn, term_id)}
    if misplaced:
        await rehome_keys(conn, misplaced)
    for term_id in by_term:
        await refuse_class_on_property_held(conn, term_id)


async def _lineage_placed(
    conn: "Connection", columns: "list[tuple[int, str]]"
) -> set[tuple[int, str]]:
    """Of ``columns`` (table id, column), those traced by lineage to a column grounded elsewhere
    (:func:`lineage_terms`). REQ-2141 (amended 2026-12-08, DERIVED BY LINEAGE; amended 2026-12-09,
    "a view or copy registered before its source was grounded is resynced after the source
    syncs"): the sync placed such a ref on the term its source column grounded then; once the
    source's ref has moved (counties.county_fips onto "county" from the one-to-one target it was
    first a reference to), the sync places it again on the source's term."""
    by_table: dict[int, list[str]] = {}
    for t, c in columns:
        by_table.setdefault(t, []).append(c)
    out: set[tuple[int, str]] = set()
    for t, cols in by_table.items():
        traced = await lineage_terms(conn, t)
        out |= {(t, c) for c in cols if c in traced}
    return out


async def _sync_placed(
    conn: "Connection", term_id: int, columns: "list[tuple[int, str]]"
) -> set[tuple[int, str]]:
    """Of ``columns`` (table id, column) held by ``term_id``, those the table sync placed there by
    name (:func:`sync_table_refs`): the column's business name, in its table's context, normalizes
    to the term's name. A ref a person moved onto the term names something else."""
    if not columns:
        return set()
    name = await term_name(conn, term_id)
    tables = {
        r.id: _business(r)
        for r in (
            await conn.execute_core(
                select(
                    registered_tables.c.id,
                    registered_tables.c.alias,
                    registered_tables.c.table_name,
                    registered_tables.c.view_sql,
                ).where(registered_tables.c.id.in_({t for t, _ in columns}))
            )
        ).fetchall()
    }
    business = {
        (r.table_id, r.column_name): r.alias or r.column_name
        for r in (
            await conn.execute_core(
                select(
                    table_columns.c.table_id, table_columns.c.column_name, table_columns.c.alias
                ).where(table_columns.c.table_id.in_(set(tables)))
            )
        ).fetchall()
    }
    return {
        (t, c)
        for t, c in columns
        if normalize_term(business[(t, c)], table_context=tables[t]) == name
    }


async def _ground(conn: "Connection", table_id: int, term_id: int) -> None:
    """Make ``term_id`` ``table_id``'s declared class term, its refusals already passed."""
    held = await _class_term_of(conn, table_id)
    if held is not None and held != term_id:
        await identity.refuse_term_change(conn, table_id)
    await conn.execute_core(
        update(registered_tables)
        .where(registered_tables.c.id == table_id)
        .values(class_term_id=term_id, class_term_derived=False)
    )
    await _home_key_refs(
        conn,
        table_id,
        gave_way=frozenset({held}) if held is not None and held != term_id else frozenset(),
    )
    if held is not None and held != term_id:
        # A draft the configuration replaced keeps what else it holds, or goes (REQ-2141).
        await _settle_terms(conn, {held}, domains_before=await term_domains(conn))
    await _name_grounding(conn, term_id, table_id)  # REQ-1524


async def unground_table(conn: "Connection", term_id: int, table_id: int) -> bool:
    """Withdraw ``term_id`` as ``table_id``'s class term; False when it was not. Refused while a
    same-entity relationship stands on it (identity.TableInIdentity)."""
    await identity.refuse_term_change(conn, table_id)
    result = await conn.execute_core(
        update(registered_tables)
        .where(
            (registered_tables.c.class_term_id == term_id) & (registered_tables.c.id == table_id)
        )
        .values(class_term_id=None, class_term_derived=False)
    )
    ungrounded = (result.rowcount or 0) > 0
    if ungrounded:
        # REQ-2141: the table goes back to its draft class, as a sync would derive it.
        if await table_key(conn, table_id):
            await _derive_class(
                conn,
                table_id,
                await _concept_of(conn, table_id),
                await _table_domain(conn, table_id),
            )
        await _home_key_refs(conn, table_id, keep=frozenset({term_id}))
    return ungrounded


async def get_term_by_ref(conn: "Connection", table_id: int, column_name: str) -> dict | None:
    """The term one physical column resolves to — the hover-summary lookup (REQ-1387)."""
    row = (
        await conn.execute_core(
            select(glossary_term_refs.c.term_id).where(
                (glossary_term_refs.c.table_id == table_id)
                & (glossary_term_refs.c.column_name == column_name)
            )
        )
    ).fetchone()
    if row is None:
        return None
    return await get_term(conn, row.term_id)


async def column_queried_as(conn: "Connection", table_id: int, name: str) -> str | None:
    """The physical column a consumer queries as ``name``: the one whose SQL alias is ``name``, or,
    unaliased, whose column name is (REQ-2158, amended 2026-11-25). None when no column is."""
    if name in await computed_names(conn, table_id):  # REQ-2378: read by its own name
        return name
    unaliased = table_columns.c.alias.is_(None) | (table_columns.c.alias == "")
    return (
        await conn.execute_core(
            select(table_columns.c.column_name).where(
                (table_columns.c.table_id == table_id)
                & (
                    (table_columns.c.alias == name)
                    | ((table_columns.c.column_name == name) & unaliased)
                )
            )
        )
    ).scalar_one_or_none()


async def related_terms_for_tables(
    conn: "Connection", table_ids: "set[int]", *, domains: "frozenset[str] | None" = None
) -> list[dict]:
    """Terms tied to any column of ``table_ids``, plus abstract terms reachable from those via
    edges — the full transitive closure (REQ-1634 data product Related Terms panel).

    Traversal follows ``glossary_term_edges`` in both directions: a rooted term may name an
    abstract KIND_OF/PART_OF ancestor, or an abstract term may name a rooted one, and the
    relationship reads either way once curated. Only the directly-ref'd terms and the abstract
    terms found along the way are returned — a rooted term reached only transitively (e.g. a
    sibling under the same abstract parent) says nothing about this data product's own columns.

    ``domains`` applies the same REQ-1591 ``readable_term`` scoping ``list_terms`` uses, so a
    caller narrowed to a domain selection never sees a term outside it just by knowing a table id.
    """
    if not table_ids:
        return []
    direct_rows = (
        await conn.execute_core(
            select(glossary_term_refs.c.term_id)
            .where(glossary_term_refs.c.table_id.in_(table_ids))
            .distinct()
        )
    ).fetchall()
    direct_ids = {r.term_id for r in direct_rows}
    if not direct_ids:
        return []
    edge_rows = (
        await conn.execute_core(
            select(glossary_term_edges.c.from_term_id, glossary_term_edges.c.to_term_id).where(
                _CONFIRMED
            )
        )
    ).fetchall()
    adjacency: dict[int, set[int]] = {}
    for r in edge_rows:
        adjacency.setdefault(r.from_term_id, set()).add(r.to_term_id)
        adjacency.setdefault(r.to_term_id, set()).add(r.from_term_id)
    visited = set(direct_ids)
    queue = list(direct_ids)
    while queue:
        current = queue.pop()
        for neighbor in adjacency.get(current, ()):
            if neighbor not in visited:
                visited.add(neighbor)
                queue.append(neighbor)
    rows = (
        await conn.execute_core(select(glossary_terms).where(glossary_terms.c.id.in_(visited)))
    ).fetchall()
    scope = await term_domains(conn)
    graph = await _load_graph(conn)
    grounded = term_grounding(graph.terms.values(), graph.edges, _rooted(graph))
    return [
        dict(r._mapping)
        | {
            "status": term_status(r._mapping),  # REQ-1387
            "grounding": grounded[r.id],
            "domains": sorted(scope.get(r.id, set())),
            "is_abstract": not graph.terms[r.id]["rooted"],  # REQ-2141: derived
        }
        for r in rows
        if (r.id in direct_ids or _is_concept(graph.terms[r.id]))
        and readable_term(domains, scope.get(r.id, set()))
    ]


def hop_id(term_id: int) -> str:
    """An undefined term's anonymous identity on an agent surface (REQ-1387): distinct per term,
    carrying neither its name nor its definition."""
    return f"hop-{term_id}"


async def _binding_addresses(conn: "Connection") -> dict[int, list[str]]:
    """Every term's bindings as source.schema.table (a table it grounds) or
    source.schema.table.column (a column it holds), in order."""
    out: dict[int, list[str]] = {}
    for r in (
        await conn.execute_core(
            select(
                glossary_term_refs.c.term_id,
                glossary_term_refs.c.column_name,
                *_TABLE_ADDRESS,
            ).join(registered_tables, glossary_term_refs.c.table_id == registered_tables.c.id)
        )
    ).fetchall():
        out.setdefault(r.term_id, []).append(f"{_address(r)}.{r.column_name}")
    for r in (
        await conn.execute_core(
            select(registered_tables.c.class_term_id.label("term_id"), *_TABLE_ADDRESS).where(
                registered_tables.c.class_term_id.is_not(None)
            )
        )
    ).fetchall():
        out.setdefault(r.term_id, []).append(_address(r))
    return {tid: sorted(held) for tid, held in out.items()}


#: REQ-2385 (amended 2026-12-08): the term edge types that conduct no grounding -- every type but
#: the narrowing and equivalence ones ``core.glossary`` walks down to data.
NON_GROUNDING_EDGE_TYPES = tuple(
    t for t in TERM_EDGE_TYPES if t not in NARROWING_EDGE_TYPES + EQUIVALENCE_EDGE_TYPES
)


def _links_not_grounding(
    term_id: int,
    edges: "list[tuple[int, int, str]]",
    shown: "Collection[int]",
    names: "dict[int, str]",
    grounded: "dict[int, str]",
) -> list[dict]:
    """``term_id``'s confirmed links that conduct no grounding (REQ-2385, amended 2026-12-08),
    each with its type, its direction from ``term_id``, and the other term's id, name and
    grounding; an other end not in ``shown`` is left out."""
    links = []
    for a, b, rel_type in edges:
        if rel_type not in NON_GROUNDING_EDGE_TYPES or term_id not in (a, b) or a == b:
            continue
        other, direction = (b, "outgoing") if a == term_id else (a, "incoming")
        if other not in shown:
            continue
        links.append(
            {
                "type": rel_type,
                "direction": direction,
                "term_id": other,
                "name": names[other],
                "grounding": grounded[other],
            }
        )
    return sorted(links, key=lambda link: (link["type"], link["name"], link["term_id"]))


async def search_terms(
    conn: "Connection",
    query: str,
    *,
    limit: int = 25,
    domains: "frozenset[str] | None" = None,
    commands: "Mapping[str, dict] | None" = None,
) -> list[dict]:
    """Term lookup for the MCP surface (REQ-1387): match on name or definition, among the terms
    an agent may see by name (``core.glossary.agent_view``) -- an approved term on a path to data,
    or a defined draft term on a path to data that holds an approved term, marked draft.

    Each hit carries its status and grounding, its bindings, its experts, and its paths down to
    data: each step a named term ``{term_id, name, status}`` or an undefined term as an anonymous
    ``{hop}``, distinct per term, and the data end with its bindings. That is the route an agent
    follows to data and cites.

    ``domains`` narrows to the terms the caller's role may reach (REQ-1591), by the same ANY rule
    the admin list uses; ``None`` is an unlimited caller and narrows nothing.

    ``commands`` are the commands the caller may call, by registered name, each as a hit tells of
    it; a hit's ``commands`` are those its term is linked to (REQ-2178), and a link to any other is
    not told. An approved term linked to one of them is a hit though it reaches no data, with its
    own grounding and no path: term discovery answers approved terms whether or not they are
    grounded (REQ-1387, amended 2026-10-27, TWO KINDS OF SEARCH). ``None``: the caller calls none.
    """
    from provisa.core.glossary import agent_paths

    graph = await _load_graph(conn)
    rooted = _rooted(graph)
    view = agent_view(graph.terms.values(), graph.edges, rooted)
    callable_by_term: dict[int, list[dict]] = {}
    for link in await _command_links(conn):
        if commands is not None and link.command_name in commands:
            callable_by_term.setdefault(link.term_id, []).append(commands[link.command_name])
    # REQ-2178: the approved terms on no path to data that a command the caller may call carries out.
    carried_out = {
        tid
        for tid in callable_by_term
        if tid not in view.named and term_status(graph.terms[tid]) == "approved"
    }
    scope = await term_domains(conn)
    technical = await technical_domains(conn)  # REQ-1375 (amended 2026-12-08)
    readable = {
        tid
        for tid in {*view.named, *carried_out}
        if readable_term(domains, scope.get(tid, set()))
        # REQ-2141 (amended 2026-12-08): nor a term the ontology leaves out.
        and not term_excluded_from_ontology(scope.get(tid, set()), technical)
    }
    if not readable:
        return []
    pattern = f"%{query.lower()}%"
    # Only the terms the caller may read are matched, so ``limit`` counts those alone.
    rows = (
        await conn.execute_core(
            select(glossary_terms.c.id)
            .where(glossary_terms.c.id.in_(sorted(readable)))
            .where(
                glossary_terms.c.name.ilike(pattern) | glossary_terms.c.definition.ilike(pattern)
            )
            .order_by(glossary_terms.c.name)
            .limit(limit)
        )
    ).fetchall()
    grounded = term_grounding(graph.terms.values(), graph.edges, rooted)
    addresses = await _binding_addresses(conn)

    def step(tid: int) -> dict:
        node: dict[str, Any] = (
            {"term_id": tid, "name": graph.terms[tid]["name"], "status": view.named[tid]}
            if tid in view.named
            else {"hop": hop_id(tid)}
        )
        if tid in rooted:
            node["bindings"] = addresses.get(tid, [])
        return node

    # REQ-2385: a link's other end is shown only where it is a term an agent may see by name, in
    # the caller's read scope.
    shown = readable & set(view.named)
    names = {tid: node["name"] for tid, node in graph.terms.items()}
    out = []
    for r in rows:
        term = await get_term(conn, r.id)
        if term is None:
            continue
        out.append(
            {
                "id": r.id,
                "name": term["name"],
                "definition": term["definition"],
                "status": "approved" if r.id in carried_out else view.named[r.id],
                "grounding": grounded[r.id],
                "commands": callable_by_term.get(r.id, []),  # REQ-2178
                "refs": term["refs"],
                "bindings": addresses.get(r.id, []),
                "experts": term["experts"],
                "domains": term["domains"],
                "paths": [[step(tid) for tid in path] for path in agent_paths(view, rooted, r.id)],
                "links_not_grounding": _links_not_grounding(
                    r.id, graph.edges, shown, names, grounded
                ),
            }
        )
    return out


async def vocabulary_refs(  # REQ-2135, REQ-2141
    conn: "Connection",
) -> tuple[dict[int, str], dict[tuple[int, str], list[str]]]:
    """What the terms an agent may see by name ground, for SPARQL's vocabulary: each grounded
    table's class term by table id, and the terms of each (table id, column) a term reference
    names, in name order. A term no agent may see by name (REQ-1387, ``agent_view``) grounds
    nothing here."""
    live = set((await agent_visible(conn)).named)
    names = {
        r.id: r.name
        for r in (
            await conn.execute_core(select(glossary_terms.c.id, glossary_terms.c.name))
        ).fetchall()
        if r.id in live
    }
    table_terms = {
        r.id: names[r.class_term_id]
        for r in (
            await conn.execute_core(
                select(registered_tables.c.id, registered_tables.c.class_term_id)
            )
        ).fetchall()
        if r.class_term_id in names
    }
    column_terms: dict[tuple[int, str], list[str]] = {}
    for r in (
        await conn.execute_core(
            select(
                glossary_term_refs.c.table_id,
                glossary_term_refs.c.column_name,
                glossary_term_refs.c.term_id,
            )
        )
    ).fetchall():
        if r.term_id in names:
            column_terms.setdefault((r.table_id, r.column_name), []).append(names[r.term_id])
    return table_terms, {k: sorted(v) for k, v in column_terms.items()}


async def object_key_targets(  # REQ-2163
    conn: "Connection",
) -> tuple[set[str], dict[tuple[int, str], list[int]]]:
    """The terms the ontology states an owl:ObjectProperty, by name, and each (table id, column)
    one binds, with the tables it is a many-to-one key to whose rows a Class types: the tables
    whose instances its values name (REQ-2163, amended 2026-12-09: such a term is an object
    property everywhere). Read from ontology._axioms, so SPARQL's vocabulary and the axioms keep
    the one rule that makes a term an object property."""
    from sqlalchemy import text

    from provisa.sparql_query.vocabulary import OWL, RDF_TYPE

    found = await conn.execute_core(
        text(
            "SELECT DISTINCT subject_term_id, subject FROM _axioms_ontology "
            "WHERE predicate = :predicate AND object_iri = :kind"
        ).bindparams(predicate=RDF_TYPE, kind=f"{OWL}ObjectProperty")
    )
    names = {r.subject_term_id: r.subject for r in found.fetchall()}
    target = registered_tables.alias("target")
    rows = (
        await conn.execute_core(
            select(
                glossary_term_refs.c.table_id,
                glossary_term_refs.c.column_name,
                relationships.c.target_table_id,
            )
            .join(
                relationships,
                and_(
                    relationships.c.source_table_id == glossary_term_refs.c.table_id,
                    relationships.c.source_column == glossary_term_refs.c.column_name,
                ),
            )
            .join(target, target.c.id == relationships.c.target_table_id)
            .where(
                glossary_term_refs.c.term_id.in_(list(names)),
                relationships.c.cardinality == "many-to-one",
                relationships.c.via_table_id.is_(None),
                target.c.class_term_id.is_not(None),
            )
        )
    ).fetchall()
    targets: dict[tuple[int, str], set[int]] = {}
    for r in rows:
        targets.setdefault((r.table_id, r.column_name), set()).add(r.target_table_id)
    return set(names.values()), {k: sorted(v) for k, v in targets.items()}


# ---------------------------------------------------------------------------
# Stewardship (REQ-2144, A STEWARD SEES THE IMPACT OF EACH ACTION)
# ---------------------------------------------------------------------------

#: The actions whose impact a steward previews.
IMPACT_ACTIONS = ("approve", "retire", "bind")


class ImpactRefused(ValueError):
    """A preview refused by name: ``code`` (glossary.<code>) and its ``params``."""

    def __init__(self, code: str, message: str, **params: Any) -> None:
        super().__init__(message)
        self.code = code
        self.params = params


def _agent_tables(
    terms: "dict[int, dict]",
    edges: "list[tuple[int, int, str]]",
    binds: "list[tuple[int, int, str | None]]",
) -> set[int]:
    """The tables an agent has a path to: those bound to a term it sees, named or as a hop."""
    rooted = {b[0] for b in binds}
    seen = agent_view(terms.values(), edges, rooted).seen()
    return {table_id for term_id, table_id, _ in binds if term_id in seen}


async def impact(
    conn: "Connection",
    action: str,
    term_id: int,
    *,
    successor: "int | None" = None,
    table_id: "int | None" = None,
    column_name: "str | None" = None,
) -> dict:
    """What ``action`` on ``term_id`` would change, without changing it (REQ-2144): how many terms
    become grounded, grounded_pending or not_grounded, and how many tables agents gain or lose a
    path to. ``approve`` approves the term; ``retire`` retires it, its bindings going to
    ``successor``; ``bind`` binds it to ``table_id`` (a table it grounds) or to the column
    ``column_name`` of that table (moved onto it)."""
    if action not in IMPACT_ACTIONS:
        raise ImpactRefused(
            "impact_action", f"no preview for {action!r}; one of {', '.join(IMPACT_ACTIONS)}"
        )
    graph = await _load_graph(conn)
    if term_id not in graph.terms:
        raise TermNotFound(f"term {term_id} not found")
    binds = await bindings(conn)
    before_terms = {tid: dict(node) for tid, node in graph.terms.items()}
    after_terms = {tid: dict(node) for tid, node in graph.terms.items()}
    after_binds = list(binds)
    if action == "approve":
        after_terms[term_id]["approved"] = True
    elif action == "retire":
        after_terms[term_id].update(retired=True, approved=False, deprecation_asserted=False)
        if successor is not None:
            if successor not in graph.terms:
                raise TermNotFound(f"term {successor} not found")
            after_binds = [(successor if t == term_id else t, tb, c) for t, tb, c in binds]
    else:
        if table_id is None:
            raise ImpactRefused("impact_table_required", "binding names a table, or its column")
        if column_name is None:
            after_binds = [*binds, (term_id, table_id, None)]
        else:
            after_binds = [b for b in binds if (b[1], b[2]) != (table_id, column_name)]
            after_binds.append((term_id, table_id, column_name))
    edges = graph.edges
    before = term_grounding(before_terms.values(), edges, {b[0] for b in binds})
    after = term_grounding(after_terms.values(), edges, {b[0] for b in after_binds})
    changed = {tid: after[tid] for tid in after if after[tid] != before[tid]}
    tables_before = _agent_tables(before_terms, edges, binds)
    tables_after = _agent_tables(after_terms, edges, after_binds)

    def named(grounding_value: str) -> list[dict]:
        return sorted(
            (
                {"term_id": tid, "name": graph.terms[tid]["name"]}
                for tid, g in changed.items()
                if g == grounding_value
            ),
            key=lambda t: t["name"],
        )

    from provisa.core.glossary import GROUNDED_PENDING

    return {
        "action": action,
        "term_id": term_id,
        "term": graph.terms[term_id]["name"],
        "becomes_grounded": named(GROUNDED),
        "becomes_pending": named(GROUNDED_PENDING),
        "becomes_not_grounded": named(NOT_GROUNDED),
        "tables_gained": len(tables_after - tables_before),
        "tables_lost": len(tables_before - tables_after),
    }


async def stewardship_summary(conn: "Connection") -> dict:
    """The stewardship summary (REQ-2144): the terms agents can see, the grounded_pending terms
    each waiting on one approval (with the terms whose approval grounds them), and the approved
    terms that reach no data. Each as ``{term_id, name}``, by name."""
    graph = await _load_graph(conn)
    rooted = _rooted(graph)
    view = agent_view(graph.terms.values(), graph.edges, rooted)
    grounded = term_grounding(graph.terms.values(), graph.edges, rooted)
    waiting = approvals_that_ground(graph.terms.values(), graph.edges, rooted)

    def ref(tid: int) -> dict:
        return {"term_id": tid, "name": graph.terms[tid]["name"]}

    def by_name(items: "list[dict]") -> list[dict]:
        return sorted(items, key=lambda t: t["name"])

    return {
        "agent_visible": by_name(
            [ref(tid) | {"status": status} for tid, status in view.named.items()]
        ),
        "waiting_on_one_approval": by_name(
            [
                ref(tid) | {"approve": by_name([ref(d) for d in drafts])}
                for tid, drafts in waiting.items()
            ]
        ),
        "approved_not_grounded": by_name(
            [
                ref(tid)
                for tid, node in graph.terms.items()
                if term_status(node) == "approved" and grounded[tid] == NOT_GROUNDED
            ]
        ),
    }


#: REQ-2259: the edges the Glossary page draws, in its plain words -- KIND_OF is "a kind of" from
#: its tail and "kinds" from its head, RELATED_TO is "see also", SYNONYM_OF is "also called".
GLOSSARY_PAGE_EDGES = ("KIND_OF", "RELATED_TO", "SYNONYM_OF")


async def glossary_entries(conn: "Connection", domains: "frozenset[str] | None") -> dict:
    """The Glossary page's terms (REQ-2259): the approved terms readable in ``domains`` (REQ-1592's
    ``readable_term``), each with its name, definition, domains and when it last changed, and the
    edges of :data:`GLOSSARY_PAGE_EDGES` between two of them. A draft, deprecated or retired term
    is left out, and so is any edge reaching one, so nothing on the page names a term it does not
    show."""
    rows = (
        await conn.execute_core(
            select(
                glossary_terms.c.id,
                glossary_terms.c.name,
                glossary_terms.c.definition,
                glossary_terms.c.approved,
                glossary_terms.c.deprecated,
                glossary_terms.c.deprecation_asserted,
                glossary_terms.c.retired,
                glossary_terms.c.changed_at,
            ).order_by(glossary_terms.c.name)
        )
    ).fetchall()
    scope = await term_domains(conn)
    technical = await technical_domains(conn)  # REQ-1375 (amended 2026-12-08)
    terms = [
        {
            "id": r.id,
            "name": r.name,
            "definition": r.definition,
            "domains": sorted(scope.get(r.id, set())),
            "changed_at": r.changed_at.isoformat(),  # REQ-2259: the recent-change sort
        }
        for r in rows
        if term_status(r._mapping) == "approved"
        and readable_term(domains, scope.get(r.id, set()))
        # REQ-2141 (amended 2026-12-08): nor a term the ontology leaves out.
        and not term_excluded_from_ontology(scope.get(r.id, set()), technical)
    ]
    shown = {t["id"] for t in terms}
    edges = [
        {"from_term_id": f, "to_term_id": t, "rel_type": rel}
        for f, t, rel in await term_edges(conn)
        if rel in GLOSSARY_PAGE_EDGES and f in shown and t in shown
    ]
    return {"terms": terms, "edges": edges}
