# Copyright (c) 2026 Kenneth Stott
# Canary: 7bf6cae6-0499-4de9-85eb-f6eb4e80099d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a mutation may be done TO: the domain gate (REQ-1530, REQ-1531).

``require_capability`` answers what KIND of act a member may perform. This module answers which
objects those acts may touch, for the mutations whose object carries a domain but does not hand one
to the gate directly:

- an object identified only by its id (a table id, a metric name) — its domain is looked up;
- a VIEW, which has no domain until it is registered into one, and whose SQL names the tables it
  reads — so both the domain registered into AND every table read must be within the caller's
  domains, or a member of one domain registers a view over another domain's data and the data
  arrives somewhere its owner does not govern.

Parsing FAILS CLOSED here, unlike the relationship gate: an authorization question about SQL nobody
can parse has no safe affirmative answer.
"""

# Requirements: REQ-1530, REQ-1531

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Iterable, Mapping

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from provisa.api.admin.capabilities import require_domain
from provisa.compiler.cte_utils import names_a_cte_in_scope

if TYPE_CHECKING:
    from strawberry.types.info import Info as StrawberryInfo

    from provisa.core.database import Connection
    from provisa.core.models import Metric


class DomainLookupError(LookupError):
    """The object a mutation names does not exist, so its domain cannot be established."""


async def table_domain(conn: "Connection", table_id: int) -> str:
    """The domain of a registered table. ``registered_tables.domain_id`` is NOT NULL, so a row that
    exists has one; a row that does not exist is a caller naming an object that is not there."""
    from provisa.core.repositories import table as table_repo

    row = await table_repo.get(conn, table_id)
    if row is None:
        raise DomainLookupError(f"no registered table with id {table_id}")
    return row["domain_id"]


async def table_domain_by_name(conn: "Connection", table_name: str) -> str | None:
    """The domain of a registered table named by its VIRTUAL name, or ``None`` if no such table.

    ``None`` rather than a raise because the callers that name a table this way (an RLS rule) have
    their own answer for an unregistered name, and it is not an authorization answer.
    """
    from provisa.core.repositories import table as table_repo

    row = await table_repo.find_by_table_name(conn, table_name)
    return None if row is None else row["domain_id"]


async def require_table_domain(info: "StrawberryInfo", conn: "Connection", table_id: int) -> None:
    """Gate an act on a table the caller named by id (REQ-1531)."""
    require_domain(info, await table_domain(conn, table_id))


async def relationship_domains(conn: "Connection", rel_id: str) -> set[str] | None:
    """The domains of the tables a relationship takes part in — its two ends, and the table it
    goes through when it has one — or ``None`` when there is no such relationship. A
    relationship belongs to each of them: removing it changes what each table's readers can
    traverse, so an act on it is an act in every one of those domains (REQ-1531)."""
    from provisa.core.repositories import relationship as rel_repo

    row = await rel_repo.get(conn, rel_id)
    if row is None:
        return None
    table_ids = [row["source_table_id"], row["target_table_id"], row["via_table_id"]]
    return {await table_domain(conn, table_id) for table_id in table_ids if table_id is not None}


def derived_metric_domains(  # REQ-1319, REQ-1531
    name: str,
    expression: str,
    from_fact: str | None,
    metrics: "Mapping[str, Metric]",
    table_domains: "Mapping[str, str]",
) -> set[str]:
    """A metric's domains, derived and never declared (REQ-1319, amended 2026-12-04): the domains
    of the tables it reads -- its fact, its expression's tables, and through each metric it
    references, that metric's (``metric_read_tables``). ``table_domains`` maps each registered
    table's name to its domain. The reserved ``metrics`` schema is only a metric's SQL address
    and never one of its domains. A name the model does not register contributes none, as in
    :func:`view_read_domains`: an unregistered table is refused where it is registered."""
    from provisa.compiler.metric_expand import metric_read_tables

    return {
        table_domains[table]
        for table in metric_read_tables(name, expression, from_fact, metrics)
        if table in table_domains
    }


async def _metric_registry(conn: "Connection") -> "dict[str, Metric]":
    """Every metric in service, by name, as the references a metric names resolve in."""
    from provisa.core.models import Metric
    from provisa.core.repositories import metric as metric_repo

    return {
        r["name"]: Metric(name=r["name"], expression=r["expression"], from_fact=r["from_fact"])
        for r in await metric_repo.list_all(conn)
    }


async def _table_domains(conn: "Connection", table_names: Iterable[str]) -> dict[str, str]:
    """The domain of each registered table among ``table_names``, by name."""
    from provisa.core.repositories import table as table_repo

    found: dict[str, str] = {}
    for table_name in table_names:
        table = await table_repo.find_by_table_name(conn, table_name)
        if table is not None:
            found[table_name] = table["domain_id"]
    return found


async def _domains_of(
    conn: "Connection",
    name: str,
    expression: str,
    from_fact: str | None,
    registry: "dict[str, Metric]",
) -> set[str]:
    from provisa.compiler.metric_expand import metric_read_tables

    tables = metric_read_tables(name, expression, from_fact, registry)
    return derived_metric_domains(
        name, expression, from_fact, registry, await _table_domains(conn, tables)
    )


async def metric_domains(conn: "Connection", name: str) -> set[str] | None:
    """A stored metric's derived domains (:func:`derived_metric_domains`), or ``None`` when there
    is no such metric. A metric has no domain of its own: it is an object of each domain the
    tables it reads sit in, so an act on it is an act in every one of them (REQ-1319, REQ-1531)."""
    from provisa.core.repositories import metric as metric_repo

    row = await metric_repo.get(conn, name)
    if row is None:
        return None
    registry = await _metric_registry(conn)
    return await _domains_of(conn, name, row["expression"], row["from_fact"], registry)


async def expression_domains(conn: "Connection", name: str, expression: str) -> set[str]:
    """The derived domains metric ``name`` would have saved with ``expression`` -- the question
    :func:`metric_domains` asks of a stored metric, asked of a definition about to be saved
    (REQ-1531). The saved definition replaces the stored one in the registry its references
    resolve in, so a reference back to ``name`` is the cycle it would make."""
    from provisa.core.models import Metric

    registry = await _metric_registry(conn)
    registry[name] = Metric(name=name, expression=expression)
    return await _domains_of(conn, name, expression, None, registry)


#: The domain_access value meaning "every domain". A source that names no domains is open to all
#: of them, so an act on it is an act in all of them.
_ALL_DOMAINS = "*"


async def tag_target_domains(conn: "Connection", assignment: Any) -> set[str]:
    """The domains a tag assignment's TARGET sits in: the assignment's own domain (REQ-1531).

    A table's, and the same for one of its columns. A relationship's is the domain of the table
    the edge STARTS at -- relationships are owned by direction. A command's is the domain it sits
    in (none, for a stored row that names none). A source belongs to every domain it is open to,
    and one that names none is open to all of them. A glossary term's are its columns' (REQ-2145).
    A row rule's are the domains it decides rows in, a metric's those its expression reads, and a
    role is in none (REQ-2208). Raises :class:`DomainLookupError` when the
    target does not exist.
    """
    from sqlalchemy import select

    from provisa.core.repositories import relationship as rel_repo
    from provisa.core.repositories import source as source_repo
    from provisa.core.schema_org import tracked_functions, tracked_webhooks

    kind = assignment.object_type
    if kind == "domain":  # REQ-1375 (amended 2026-12-08): the domain itself
        from provisa.core.schema_org import domains as domains_table

        found = await conn.execute_core(
            select(domains_table.c.id).where(domains_table.c.id == assignment.domain_id)
        )
        if found.fetchone() is None:
            raise DomainLookupError(f"no domain {assignment.domain_id!r}")
        return {assignment.domain_id}
    if kind in ("table", "column"):
        return {await table_domain(conn, assignment.table_id)}
    if kind == "relationship":
        row = await rel_repo.get(conn, assignment.relationship_id)
        if row is None:
            raise DomainLookupError(f"no relationship {assignment.relationship_id!r}")
        return {await table_domain(conn, row["source_table_id"])}
    if kind in ("command", "command_column"):  # REQ-1159: a command's column is in its domain
        found = False
        domains: set[str] = set()
        for table in (tracked_functions, tracked_webhooks):
            result = await conn.execute_core(
                select(table.c.domain_id).where(table.c.name == assignment.command_name)
            )
            for (domain_id,) in result.fetchall():
                found = True
                if domain_id:
                    domains.add(domain_id)
        if not found:
            raise DomainLookupError(f"no command {assignment.command_name!r}")
        return domains
    if kind == "source":
        row = await source_repo.get(conn, assignment.source_id)
        if row is None:
            raise DomainLookupError(f"no source {assignment.source_id!r}")
        return set(row["allowed_domains"] or [_ALL_DOMAINS])
    if kind == "term":  # REQ-2145: the domains of the columns the term holds
        from provisa.core.repositories import glossary as glossary_repo

        if not await glossary_repo.term_exists(conn, assignment.term_id):
            raise DomainLookupError(f"no term {assignment.term_id!r}")
        return (await glossary_repo.term_domains(conn)).get(assignment.term_id, set())
    if kind == "product":  # REQ-1634: the product's own domain
        from provisa.core.repositories import data_product as data_product_repo

        product = await data_product_repo.get(conn, assignment.product_id)
        if product is None:
            raise DomainLookupError(f"no data product {assignment.product_id!r}")
        return {product["domain_id"]}
    if kind in ("document", "section"):  # REQ-2208: the library document's domains
        return await library_target_domains(conn, assignment)
    if kind == "rls_rule":  # REQ-2208
        return await rule_domains(conn, assignment.rls_rule_id)
    if kind == "role":  # REQ-2208: a role is the organization's, in no domain
        from provisa.core.schema_org import roles

        found = await conn.execute_core(select(roles.c.id).where(roles.c.id == assignment.role_id))
        if found.fetchone() is None:
            raise DomainLookupError(f"no role {assignment.role_id!r}")
        return set()
    if kind == "metric":  # REQ-2208: the domains its expression reads (REQ-1531)
        metric_reads = await metric_domains(conn, assignment.metric_name)
        if metric_reads is None:
            raise DomainLookupError(f"no metric {assignment.metric_name!r}")
        return metric_reads
    if kind == "agent":  # REQ-2465: the domain it sits in
        from provisa.core.repositories import agent as agent_repo

        agent = await agent_repo.get(conn, assignment.agent_name)
        if agent is None:
            raise DomainLookupError(f"no agent {assignment.agent_name!r}")
        return {agent["domain_id"]}
    raise DomainLookupError(f"a {kind!r} tag assignment has no target this gate can place")


def tag_offered(
    tag_domains: Iterable[str], object_domains: Iterable[str], acting: Iterable[str] | None
) -> bool:  # REQ-2208
    """Whether a tag whose allowed domains are ``tag_domains`` is offered on, and may be put on, an
    object in ``object_domains`` (:func:`tag_target_domains`) by a caller acting in ``acting``
    (``None``: every domain, as ``allowed_domains_request`` answers it).

    A tag that names no domain is every domain's, as a source that names none is. An object is
    of the tag's domains when one of its domains is among them; a source open to every domain
    (``*``) is of all of them. An object in no domain (a role) is placed by its assigner instead:
    the tag is offered to someone acting in one of its domains, for that domain's own purposes."""
    allowed = {d for d in tag_domains if d}
    if not allowed or _ALL_DOMAINS in allowed:
        return True
    placed = set(object_domains)
    if placed:
        return _ALL_DOMAINS in placed or bool(placed & allowed)
    return acting is None or bool(set(acting) & allowed)


async def tag_assignments_outside(
    conn: "Connection", tag_id: str, tag_domains: Iterable[str]
) -> list[tuple[dict, set[str]]]:  # REQ-2208
    """The assignments of tag ``tag_id`` on objects outside ``tag_domains``, each with its object's
    domains: what narrowing the tag's domains leaves outside them. An assignment on an object in no
    domain is not among them: whether it is outside is its assigner's domain, which the assignment
    does not record."""
    import types

    from provisa.core.models import base_tag_id
    from provisa.core.repositories import tag as tag_repo

    allowed = list(tag_domains)
    base = base_tag_id(tag_id)
    rows = [
        *await tag_repo.list_assignments(conn),
        *await tag_repo.list_library_assignments(conn),
    ]
    outside: list[tuple[dict, set[str]]] = []
    for row in rows:
        if row["base_tag_id"] != base:
            continue
        target = types.SimpleNamespace(
            **{"document_id": None, "section_heading": None, "section_page": None, **row}
        )
        domains = await tag_target_domains(conn, target)
        if domains and not tag_offered(allowed, domains, None):
            outside.append((row, domains))
    return outside


async def library_target_domains(conn: "Connection", assignment: Any) -> set[str]:
    """The domains of the library document a document or section tag is on (REQ-2208): those it
    names, ``*`` for the whole org's. A section must be one the library read from the document:
    its heading, or for a section with none its page. Raises :class:`DomainLookupError` when the
    document or the section is not there."""
    from sqlalchemy import select

    from provisa.reference_library import store
    from provisa.core.schema_org import reference_passages as rp

    document = await store.document(conn, assignment.document_id)
    if document is None:
        raise DomainLookupError(f"no library document {assignment.document_id!r}")
    if assignment.object_type == "section":
        where = (
            rp.c.section == assignment.section_heading
            if assignment.section_heading is not None
            else rp.c.section.is_(None) & (rp.c.page == assignment.section_page)
        )
        found = (
            await conn.execute_core(
                select(rp.c.id).where((rp.c.document_id == document.id) & where).limit(1)
            )
        ).fetchone()
        if found is None:
            raise DomainLookupError(
                f"no section {assignment.section_heading or assignment.section_page!r} in "
                f"library document {document.id}"
            )
    return set(document.domains)


async def rule_domains(conn: "Connection", rule_id: int) -> set[str]:  # REQ-2208
    """The domains a row rule decides rows in, as saving it is gated: a table rule's table's, a
    domain rule's domain, an action rule's command's, and a tag rule's every table carrying the
    tag. Raises :class:`DomainLookupError` when there is no such rule."""
    from sqlalchemy import select

    from provisa.core.schema_org import (
        registered_tables,
        rls_rules,
        tag_assignments,
        tracked_functions,
        tracked_webhooks,
    )

    rule = (await conn.execute_core(select(rls_rules).where(rls_rules.c.id == rule_id))).fetchone()
    if rule is None:
        raise DomainLookupError(f"no row rule {rule_id!r}")
    if rule.table_id is not None:
        return {await table_domain(conn, rule.table_id)}
    if rule.domain_id is not None:
        return {rule.domain_id}
    if rule.action_name is not None:
        domains: set[str] = set()
        for table in (tracked_functions, tracked_webhooks):
            result = await conn.execute_core(
                select(table.c.domain_id).where(table.c.name == rule.action_name)
            )
            domains |= {d for (d,) in result.fetchall() if d}
        return domains
    result = await conn.execute_core(
        select(registered_tables.c.domain_id)
        .join(tag_assignments, tag_assignments.c.table_id == registered_tables.c.id)
        .where(
            tag_assignments.c.object_type == "table",
            tag_assignments.c.base_tag_id == rule.tag_id,
        )
    )
    return {d for (d,) in result.fetchall()}


def require_domains(info: "StrawberryInfo", domain_ids: Iterable[str]) -> None:
    """Gate an act that touches several domains: every one of them must be the caller's.

    An act reaching two domains is not half-permitted — a view reading a table it may not read is
    refused whichever other tables it also reads.
    """
    for domain_id in sorted(set(domain_ids)):
        require_domain(info, domain_id)


def referenced_table_names(view_sql: str, dialect: str | None = None) -> set[str]:
    """The names a view's SQL READS, a read of a CTE in its scope excluded — a CTE is defined in
    the statement rather than read from the model, so it names no governed object.

    Raises ``ValueError`` on unparseable SQL: the caller is asking whether this view may be
    registered, and "the tables are unknown" is a refusal, not an empty answer.
    """
    try:
        statement = sqlglot.parse_one(view_sql, dialect=dialect)
    except SqlglotError as e:
        raise ValueError(f"view SQL could not be parsed, so the tables it reads are unknown: {e}")
    if statement is None:
        raise ValueError("view SQL could not be parsed, so the tables it reads are unknown")
    return {t.name for t in statement.find_all(exp.Table) if t.name and not names_a_cte_in_scope(t)}


async def view_read_domains(
    conn: "Connection", view_sql: str, dialect: str | None = None
) -> set[str]:
    """The domains a view's SQL reads from.

    A name the model does not register is not governed by a domain and contributes none — it is
    rejected by registration itself, which is where an unknown table is that mutation's problem.
    """
    from provisa.core.repositories import table as table_repo

    domains: set[str] = set()
    for name in referenced_table_names(view_sql, dialect):
        row = await table_repo.find_by_table_name(conn, name)
        if row is not None:
            domains.add(row["domain_id"])
    return domains


async def require_view_within_domains(
    info: "StrawberryInfo",
    conn: "Connection",
    view_sql: str,
    dialect: str | None = None,
) -> None:
    """Both halves of the view gate (REQ-1531): every table the SQL reads is the caller's.

    The domain the view is REGISTERED INTO is gated by the registration itself; this is the half
    that would otherwise be missing, because free-hand SQL names its tables directly.
    """
    require_domains(info, await view_read_domains(conn, view_sql, dialect))


async def require_current_domain(info: "StrawberryInfo", conn: "Connection", model: Any) -> None:
    """Gate a save to an address that already holds an object in another domain (REQ-1531).

    Saving there moves the object out of its domain, which is an act in that domain as much as in
    the one it is saved into: the right the save itself asks (:func:`require_editor`) is checked in
    the stored domain too. A new address, or one whose object is already in the domain sent, has
    nothing more to check here.
    """
    from provisa.api.admin._hiding_guard import stored_table

    stored = await stored_table(conn, model)
    if stored is not None and stored["domain_id"] != model.domain_id:
        await require_editor(info, conn, model, stored["domain_id"])


async def stored_view(conn: "Connection", model: Any) -> bool:
    """Whether the object registered at the address ``model`` saves is a view, by its own row."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables as rt

    row = (
        await conn.execute_core(
            select(rt.c.view_sql).where(
                rt.c.source_id == model.source_id,
                rt.c.schema_name == model.schema_name,
                rt.c.table_name == model.table_name,
            )
        )
    ).fetchone()
    return row is not None and bool(row.view_sql)


async def require_editor(
    info: "StrawberryInfo", conn: "Connection", model: Any, domain_id: str
) -> None:
    """The right that edits the object registered where ``model`` saves, in ``domain_id``: its
    table's (``table_registration``) or, for a view, either that or the right to author views,
    which never asks for table registration (REQ-1327, amended 2026-11-14 item 1). What is stored
    decides which it is: a save that calls a table a view is a save of a table."""
    from provisa.api.admin.capabilities import has_capability, require_capability

    if not has_capability(info, "table_registration") and await stored_view(conn, model):
        require_capability(info, "create_view", domain_id=domain_id)
        return
    require_capability(info, "table_registration", domain_id=domain_id)


async def require_move_rules(  # REQ-1531
    info: "StrawberryInfo", conn: "Connection", model: Any
) -> dict | None:
    """A save moving a stored table to another domain checks its row rules again: a table-level
    rule lands in its table's domain, so the mover needs ``masking_config`` there, as writing the
    rule would (upsert_rls_rule). Returns the stored row when the save is a move, else None."""
    from sqlalchemy import select

    from provisa.api.admin._hiding_guard import stored_table
    from provisa.api.admin.capabilities import require_right_in_domains
    from provisa.core.schema_org import rls_rules

    stored = await stored_table(conn, model)
    if stored is None or stored["domain_id"] == model.domain_id:
        return None
    ruled = (
        await conn.execute_core(
            select(rls_rules.c.id).where(rls_rules.c.table_id == stored["id"]).limit(1)
        )
    ).fetchone()
    if ruled is not None:
        require_right_in_domains(info, "masking_config", {model.domain_id})
    return stored


async def review_moved_relationships(conn: "Connection", table_id: int) -> None:  # REQ-1531
    """After a table moves domain its relationships are checked again: an edge whose other end now
    sits in another domain is a cross-domain edge and lands needs_review, as one created that way
    does (_save_relationship)."""
    from sqlalchemy import or_, select
    from sqlalchemy.orm import aliased

    from provisa.core.schema_org import registered_tables, relationships

    src = aliased(registered_tables)
    tgt = aliased(registered_tables)
    crossing = (
        select(relationships.c.id)
        .join(src, src.c.id == relationships.c.source_table_id)
        .join(tgt, tgt.c.id == relationships.c.target_table_id)
        .where(
            or_(
                relationships.c.source_table_id == table_id,
                relationships.c.target_table_id == table_id,
            ),
            src.c.domain_id != tgt.c.domain_id,
        )
    )
    ids = [r.id for r in (await conn.execute_core(crossing)).fetchall()]
    if ids:
        from provisa.core.repositories import relationship as rel_repo

        await rel_repo.flag_for_review(conn, ids)
