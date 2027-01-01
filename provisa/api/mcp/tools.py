# Copyright (c) 2026 Kenneth Stott
# Canary: 68162804-7347-4e29-a794-be8dc266ec09
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""MCP tool implementations (REQ-1008, phase 1).

Pure functions over an ``AppState``. The MCP server (server.py) is a thin
FastMCP wrapper that binds these to the shared app state. Kept separate so they
are unit-testable against a fake state with no protocol/transport in the way.

Governance invariant: run_sql / explain_sql route SQL exclusively through
``_govern_and_route`` (the pgwire choke point). No governance decision is made
here — this module only shapes catalog metadata and paginates results.
"""

from __future__ import annotations

import dataclasses
import json
import os
import types
from collections.abc import AsyncIterator, Callable, Collection, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from provisa.api.flight.catalog import CatalogTable, _build_catalog_tables_async
from provisa.kaggle.downloader import api_token as kaggle_api_token  # the operator's setting
from provisa.api.engine_error_names import client_text, client_value

if TYPE_CHECKING:
    from provisa.api.admin._metric_compile import MetricCheck


# Row ceiling for run_sql. An agent context must never absorb an unbounded
# result set, so every run_sql caps rows. An operator setting (``mcp.max_rows``, REQ-1913); the
# role's own governed row-cap (resolve_row_cap inside _govern_and_route) still applies on
# top of this — this is an additional transport-level ceiling, not a bypass.
def _max_rows() -> int:
    from provisa.core import settings_registry

    return settings_registry.value("mcp.max_rows")


def _page_size(limit: int | None) -> int:
    """The rows one page holds: ``limit`` held to the row ceiling (``_max_rows``), the ceiling
    itself when no limit was asked. A limit that holds no row is refused by name."""
    cap = _max_rows()
    page = cap if limit is None else min(int(limit), cap)
    if page <= 0:
        raise ValueError("limit must be a positive integer")
    return page


def capped_rows(
    rows: Sequence[Any],
    page: int,
    *,
    columns: list[str] | None = None,
    offset: int | None = None,
    shape: Callable[[Sequence[Any]], list] = list,
) -> dict:
    """The one row cap and summary every MCP row answer gives (run_sql, run_cypher, the chat's
    call_command): ``page`` rows from ``offset``, written by ``shape``, with their count, the
    total, and whether rows were left out. ``columns`` and ``offset`` are written only when given,
    in the place each answer has always had them."""
    start = 0 if offset is None else offset
    window = rows[start : start + page]
    answer: dict[str, Any] = {}
    if columns is not None:
        answer["columns"] = columns
    answer["rows"] = shape(window)
    answer["row_count"] = len(window)
    if offset is not None:
        answer["offset"] = offset
    answer["total_rows"] = len(rows)
    answer["truncated"] = (start + len(window)) < len(rows)
    return answer


def told_apart(names: Sequence[str]) -> list[str]:
    """``names``, one for each column of a result, no two alike: a row is written as an object by
    column name, and a join's ``SELECT *`` has two columns named ``id``. The first keeps its name;
    each later one is numbered (``id_2``), past any number a column of the result has as its name."""
    taken = set(names)
    seen: set[str] = set()
    out = []
    for name in names:
        written = name
        if name in seen:
            n = 2
            while f"{name}_{n}" in taken:
                n += 1
            written = f"{name}_{n}"
            taken.add(written)
        seen.add(name)
        out.append(written)
    return out


def require_role(role: str, state: Any) -> str:
    """Validate that a non-empty, known role was supplied.

    A role is REQUIRED on every tool call. There is no admin default and no
    silent fallback (CLAUDE.md): a missing role is a hard error, and an unknown
    role raises PermissionError exactly as the SQL pipeline would.
    """
    if not role or not str(role).strip():
        raise ValueError("role is required for every MCP tool call")
    role = str(role).strip()
    if role not in state.contexts:
        raise PermissionError(f"No schema for role {role!r}")
    return role


def _domain_descriptions(state: Any) -> dict[str, str]:
    """semantic schema name -> description from the loaded config domains (best-effort;
    a domain with no description legitimately yields "").

    Keyed by the semantic (SQL-queryable) schema name so it lines up with the semantic
    catalog, not the raw domain id.
    """
    from provisa.compiler.naming import domain_to_sql_name

    config = getattr(state, "config", None)
    domains = getattr(config, "domains", None) or []
    return {domain_to_sql_name(d.id): getattr(d, "description", "") or "" for d in domains}


def _meta_index(state: Any) -> dict[tuple[str, str], Any]:
    """(domain_id, registered table_name) -> TableMeta, unioned across every role context.

    Maps a raw catalog table to the TableMeta needed to derive its semantic (queryable)
    name. The registered name may equal the meta's post-alias ``table_name`` or its
    pre-alias ``original_table_name``, so both are indexed.
    """
    idx: dict[tuple[str, str], Any] = {}
    for ctx in getattr(state, "contexts", {}).values():
        for meta in getattr(ctx, "tables", {}).values():
            domain = getattr(meta, "domain_id", "")
            for name in (getattr(meta, "table_name", ""), getattr(meta, "original_table_name", "")):
                if name:
                    idx.setdefault((domain, name), meta)
    return idx


def _semantic_catalog(
    raw: list[CatalogTable], index: dict[tuple[str, str], Any]
) -> list[CatalogTable]:
    """Rewrite each raw catalog table's schema/table identifiers to the semantic names the
    SQL engine actually accepts — ``domain_to_sql_name`` + ``semantic_table_name``, the same
    naming authority the pgwire/JDBC path uses.

    Without this, raw domain ids (e.g. ``pet-store``) and domain-prefixed field names (e.g.
    ``ps__users``) reach an agent as if they were queryable, so its SQL plans but fails to
    execute ("schema doesn't exist"). Tables absent from every role context (no meta) fall
    back to ``apply_sql_name`` on the registered name — the best available semantic form.
    """
    from dataclasses import replace

    from provisa.compiler.naming import apply_sql_name, domain_to_sql_name
    from provisa.compiler.sql_rewrite import semantic_table_name

    out: list[CatalogTable] = []
    for t in raw:
        meta = index.get((t.domain_id, t.table_name))
        schema = domain_to_sql_name(t.domain_id)
        table = semantic_table_name(meta) if meta is not None else apply_sql_name(t.table_name)
        out.append(replace(t, domain_id=schema, table_name=table))
    return out


async def _catalog(state: Any, role: str | None) -> list[CatalogTable]:
    """The virtual catalog (schemas/tables/columns) via the Flight reference builder,
    with every schema/table identifier normalized to its semantic (SQL-queryable) name.

    ``role`` narrows it to what that role is served — the tables and columns of its compiled
    context, by the builder's own narrowing (``flight.catalog.role_visibility``) — so a tool
    never lists a name the role could not read. None is the whole catalog, for the search
    index, which is built once for every role and filtered per caller when it is searched.

    Calls the ASYNC builder directly, on the caller's own event loop — not the sync
    ``build_catalog_tables`` wrapper (used by the Arrow Flight server, whose RPC handlers run on
    plain threads with no event loop of their own, so it must spin one up). Routing through that
    wrapper here via ``asyncio.to_thread`` created a SECOND event loop and tried to use
    ``state.model_db``'s pool — bound to the main loop — from within it, which async DB drivers
    reject (a cross-event-loop connection reuse, not something the driver treats as safe to
    share). Every MCP tool that reaches here (list_schemas, list_tables, search_catalog) was
    failing on that mismatch."""
    if not state.model_db:
        return []
    from provisa.security.selected_domains import admits

    # REQ-2253: an AI-assisted call lists only the domains selected in the domain filter.
    raw = [t for t in await _build_catalog_tables_async(state, role) if admits(t.domain_id)]
    return _semantic_catalog(raw, _meta_index(state))


def _find_role_table(ctx: Any, schema: str, table: str) -> Any:
    """The TableMeta in ``ctx`` whose semantic (schema, table) names equal the given pair.

    Callers pass the semantic names the agent received from the catalog, so matching is
    done on the same semantic forms (``domain_to_sql_name`` / ``semantic_table_name``) —
    never on raw domain ids or domain-prefixed field names.
    """
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.compiler.sql_rewrite import semantic_table_name
    from provisa.security.selected_domains import admits

    for meta in getattr(ctx, "tables", {}).values():
        if domain_to_sql_name(getattr(meta, "domain_id", "")) != schema:
            continue
        if not admits(meta.domain_id):  # REQ-2253: outside the selected domains
            continue
        if semantic_table_name(meta) == table:
            return meta
    return None


async def _refuse_source_outside_selection(state: Any, source_id: str) -> None:
    """REQ-2253: under a selection in the domain filter, a source open to none of its domains is
    not read. A source naming no domains is open to every one (domain_guard)."""
    from provisa.security.selected_domains import admits_any, current, named

    if current() is None:
        return
    from provisa.core.repositories import source as source_repo

    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        row = await source_repo.get(conn, source_id)
    if row is None:
        raise ValueError(f"Source not found: {source_id}")
    if not admits_any(row["allowed_domains"] or ["*"]):
        raise PermissionError(f"Source {source_id!r} is open to none of {named()}")


async def _refuse_term_outside_selection(conn: Any, term_id: int) -> None:
    """REQ-2253: under a selection in the domain filter, a term of a domain outside it is not
    changed. A term absent from ``term_domains`` is unscoped: it holds no domain."""
    from provisa.security.selected_domains import current, refuse_object

    if current() is None:
        return
    from provisa.core.repositories import glossary as glossary_repo

    refuse_object(f"Term {term_id}", (await glossary_repo.term_domains(conn)).get(term_id, set()))


async def _term_as_written(conn: Any, term_id: int) -> dict:
    """What a glossary write left the term holding, read back by its id: what Polly reports, never
    what it meant to write. Two domains may each hold a term of one name (REQ-1591), so the other
    terms of its name come with their ids and domains, for Polly to say which one it changed."""
    from provisa.core.repositories import glossary as glossary_repo

    term = await glossary_repo.get_term(conn, term_id)
    if term is None:
        raise ValueError(f"ontology term {term_id} not found")
    named = await glossary_repo.terms_named(conn, term["name"])
    return {
        "id": term_id,
        "name": term["name"],
        "domains": term["domains"],
        "status": term["status"],
        "definition": term["definition"],
        "edges_out": term["edges_out"],
        "edges_in": term["edges_in"],
        "same_name": [
            {"id": other, "domains": sorted(domains)}
            for other, domains in sorted(named.items())
            if other != term_id
        ],
    }


async def _refuse_table_outside_selection(conn: Any, table_id: int) -> None:
    """REQ-2253: under a selection in the domain filter, a table outside it is not changed."""
    from provisa.security.selected_domains import current, refuse_object

    if current() is None:
        return
    from provisa.api.admin.domain_guard import table_domain

    refuse_object(f"Table {table_id}", {await table_domain(conn, table_id)})


async def list_native_tables(
    state: Any, role: str, source_id: str, schema_name: str = "public"
) -> list[dict]:  # REQ-1833, REQ-2114
    """Real table names introspected DIRECTLY from `source_id`'s own native schema — NOT the
    already-registered governed catalog list_tables/describe_table read, which is empty for a
    source that has no tables registered yet. Use this (and describe_native_table) for a source
    you just created (or any source not yet fully registered) before calling propose_table/
    register_table_now — those need an exact table_name and real columns, and search_catalog/
    list_tables/describe_table can only ever see what's ALREADY registered, so they are the wrong
    tool for a brand-new source and will always come back empty for it, no matter how you search.

    This is the SAME native-introspection path (native_tables/the engine-attach fallback) the
    admin UI's Register Table form calls before ever showing a table picker."""
    require_role(role, state)
    if not _role_has_capability(state, role, "table_registration"):
        raise PermissionError(f"role {role!r} does not hold table_registration")
    await _refuse_source_outside_selection(state, source_id)
    from provisa.api.admin.schema_query import offered_tables

    tables = await offered_tables(source_id, schema_name)
    return [{"name": t.name, "comment": t.comment} for t in tables]


async def describe_native_table(
    state: Any, role: str, source_id: str, schema_name: str, table_name: str
) -> list[dict]:  # REQ-1833, REQ-2114
    """Real columns (name, data_type, and the tags the source supplies for the column, which
    registering the table applies; a column's `supplied_tags` in the registration keeps only those
    it lists, REQ-1923) introspected DIRECTLY from one table of `source_id` — the
    SAME resolution register_table's own validation re-checks any proposed columns against
    (_ensure_source_column_types), so a columns list built from this call's real result will
    always be accepted, unlike a guessed one. Call list_native_tables first if the exact
    table_name isn't already known."""
    require_role(role, state)
    if not _role_has_capability(state, role, "table_registration"):
        raise PermissionError(f"role {role!r} does not hold table_registration")
    await _refuse_source_outside_selection(state, source_id)
    from provisa.api.admin.schema_query import resolve_available_columns_metadata

    cols = await resolve_available_columns_metadata(source_id, schema_name, table_name)
    return [
        {
            "name": c.name,
            "data_type": c.data_type,
            "comment": c.comment,
            "supplied_tags": c.supplied_tags,
        }
        for c in cols
    ]


async def list_glossary_terms(
    state: Any, role: str, request: Any, q: str | None = None, include_deprecated: bool = True
) -> list[dict]:  # REQ-1835
    """The org's ontology terms, optionally filtered by a search string. Each result carries
    `status`, set by people (draft, approved, deprecated or retired), and `grounding`, computed
    (grounded, grounded_pending or not_grounded)."""
    require_role(role, state)
    from provisa.api.admin.glossary_router import (
        _require_glossary_read,
        _view_scope,
        counted_as_served,
    )
    from provisa.core.repositories import glossary as glossary_repo

    _require_glossary_read(request)
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        terms = await glossary_repo.list_terms(
            conn, q=q, include_deprecated=include_deprecated, domains=_view_scope(request, None)
        )
        return await counted_as_served(conn, request, terms)


async def create_glossary_term(
    state: Any,
    role: str,
    request: Any,
    name: str,
    definition: str | None = None,
    domains: list[str] | None = None,
) -> dict:  # REQ-1835
    """Create a new concept: an ontology term naming no column or table yet. It starts a draft,
    which a steward approves once it has a definition; its grounding follows from its edges
    (add_glossary_term_edge) and bindings. If the deployment is multi-domain, at least one domain
    is required."""
    require_role(role, state)
    from provisa.api.admin.glossary_router import (
        _declared_domains,
        _notify,
        _require_glossary_rw,
        embed_terms,
    )
    from provisa.core.repositories import glossary as glossary_repo
    from provisa.api.admin._guards import require_active_org_id

    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        declared = _declared_domains(request, domains, current=set())
        from provisa.security.selected_domains import refuse_object

        refuse_object(f"Term {name!r}", declared)  # REQ-2253
        try:
            term_id = await glossary_repo.create_abstract_term(
                conn, name, definition=definition, domains=declared
            )
        except ValueError as exc:
            raise ValueError(str(exc)) from exc
        term = await _term_as_written(conn, term_id)
    await _notify(org_id, "ontology term created")
    await embed_terms(org_id)
    return {"id": term_id, "term": term}


async def update_glossary_term(
    state: Any,
    role: str,
    request: Any,
    term_id: int,
    name: str | None = None,
    definition: str | None = None,
    export_excluded: bool | None = None,
) -> dict:  # REQ-1835
    """Rename a term, change its definition, or exclude it from exports. Only the fields you
    pass are changed. To withdraw a term use retire_glossary_term, with a reason."""
    require_role(role, state)
    from provisa.api.admin.glossary_router import (
        _notify,
        _require_glossary_rw,
        _require_term_curatable,
        embed_terms,
    )
    from provisa.core.repositories import glossary as glossary_repo
    from provisa.api.admin._guards import require_active_org_id

    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    pool = state.model_db
    assert pool is not None
    found = False
    async with pool.acquire() as conn:
        await _require_term_curatable(conn, term_id, request)
        await _refuse_term_outside_selection(conn, term_id)
        try:
            if name is not None:
                found = await glossary_repo.rename_term(conn, term_id, name)
            if definition is not None:
                found = await glossary_repo.set_definition(conn, term_id, definition)
            if export_excluded is not None:
                found = await glossary_repo.set_export_excluded(conn, term_id, export_excluded)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc
        if not found:
            raise ValueError(f"ontology term {term_id} not found")
        term = await _term_as_written(conn, term_id)
    await _notify(org_id, "ontology term updated")
    if name is not None or definition is not None:
        await embed_terms(org_id)
    return {"ok": True, "term": term}


async def change_glossary_term_status(
    state: Any, role: str, request: Any, term_id: int, action: str, body: dict
) -> dict:  # REQ-2144
    """Approve, deprecate, retire or restore an ontology term -- the one status path the API has
    too."""
    require_role(role, state)
    from provisa.api.admin._guards import require_active_org_id
    from provisa.api.admin.glossary_router import (
        _notify,
        _require_glossary_rw,
        change_status,
        embed_terms,
    )
    from provisa.api.errors import ApiError
    from provisa.core.repositories import glossary as glossary_repo

    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        await _refuse_term_outside_selection(conn, term_id)
        try:
            changes = await change_status(conn, term_id, action, body, request)
        except ApiError as exc:
            if exc.status_code == 403:
                raise
            raise ValueError(exc.detail) from exc
        status = (await glossary_repo.term_statuses(conn))[term_id]
        term = await _term_as_written(conn, term_id)
    from provisa.api.admin.glossary_router import _DONE

    await _notify(org_id, f"ontology term {_DONE[action]}")
    await embed_terms(org_id)
    return {
        "ok": True,
        "term_id": term_id,
        "status": status,
        "tag_changes": changes,
        "term": term,
    }


async def list_glossary_findings(state: Any, role: str, request: Any) -> list[dict]:  # REQ-2146
    """What a curator should look at in the ontology: each term with its findings, each
    {kind, message, params} -- unlinked_tables, class_and_attribute, tag_wrong_kind,
    retirement_blocked, no_data, approved_not_grounded, path_pending. A plain draft term is not a
    finding."""
    require_role(role, state)
    from provisa.api.admin.glossary_router import _authority, _require_glossary_read, term_findings
    from provisa.core.glossary import readable_term
    from provisa.core.glossary_findings import findings

    _require_glossary_read(request)
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        return await term_findings(conn, _authority(request), findings, readable_term)


async def delete_glossary_term(
    state: Any, role: str, request: Any, term_id: int
) -> dict:  # REQ-1835
    """Permanently delete a ontology term. Irreversible — confirm with the user first, the same
    as any other irreversible action. A term that carries curator work (a definition, a
    relationship, or a named expert) should usually be retired via update_glossary_term instead
    of deleted, so a future column reusing its name doesn't silently get a blank term."""
    require_role(role, state)
    from provisa.api.admin.glossary_router import (
        _notify,
        _require_glossary_rw,
        _require_term_curatable,
        embed_terms,
    )
    from provisa.core.repositories import glossary as glossary_repo
    from provisa.api.admin._guards import require_active_org_id

    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        await _require_term_curatable(conn, term_id, request)
        await _refuse_term_outside_selection(conn, term_id)
        try:
            deleted = await glossary_repo.delete_term(conn, term_id)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc
    if not deleted:
        raise ValueError(f"ontology term {term_id} not found")
    await _notify(org_id, "ontology term deleted")
    await embed_terms(org_id)
    return {"ok": True}


async def add_glossary_term_edge(
    state: Any, role: str, request: Any, term_id: int, to_term_id: int, rel_type: str
) -> dict:  # REQ-1835
    """Connect two ontology terms with a typed relationship, one of
    :data:`provisa.core.glossary.TERM_EDGE_TYPES`. This is also how a draft (not-yet-grounded) term is finalized without
    waiting for a column to land on it: connect it to an already-live term and it becomes live
    through that edge."""
    require_role(role, state)
    from provisa.api.admin.glossary_router import (
        _notify,
        _require_glossary_rw,
        _require_term_curatable,
    )
    from provisa.core.repositories import glossary as glossary_repo
    from provisa.api.admin._guards import require_active_org_id

    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        await _require_term_curatable(conn, term_id, request)
        await _require_term_curatable(conn, to_term_id, request)
        await _refuse_term_outside_selection(conn, term_id)
        await _refuse_term_outside_selection(conn, to_term_id)
        try:
            await glossary_repo.add_edge(conn, term_id, to_term_id, rel_type)
        except ValueError as exc:
            raise ValueError(str(exc)) from exc
        term = await _term_as_written(conn, term_id)
    await _notify(org_id, "ontology edge added")
    return {"ok": True, "term": term}


async def remove_glossary_term_edge(
    state: Any, role: str, request: Any, term_id: int, to_term_id: int, rel_type: str
) -> dict:  # REQ-1835
    """Remove a relationship edge between two ontology terms."""
    require_role(role, state)
    from provisa.api.admin.glossary_router import (
        _notify,
        _require_glossary_rw,
        _require_term_curatable,
    )
    from provisa.core.repositories import glossary as glossary_repo
    from provisa.api.admin._guards import require_active_org_id

    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        await _require_term_curatable(conn, term_id, request)
        await _refuse_term_outside_selection(conn, term_id)
        await _refuse_term_outside_selection(conn, to_term_id)
        removed = await glossary_repo.remove_edge(conn, term_id, to_term_id, rel_type)
        if not removed:
            raise ValueError("edge not found")
        term = await _term_as_written(conn, term_id)
    await _notify(org_id, "ontology edge removed")
    return {"ok": True, "term": term}


async def ground_glossary_term_to_table(
    state: Any, role: str, request: Any, term_id: int, table_id: int
) -> dict:  # REQ-2130
    """Make an ontology term the class term of a registered table or view: the table's rows are
    instances of what the term names. The table must have a primary key, and a table has one class
    term -- one already grounded by another term is refused, naming that term."""
    require_role(role, state)
    from provisa.api.admin._guards import require_active_org_id
    from provisa.api.admin.glossary_router import _notify, _require_glossary_rw, ground_term_table
    from provisa.api.errors import ApiError

    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        await _refuse_term_outside_selection(conn, term_id)
        await _refuse_table_outside_selection(conn, table_id)
        try:
            await ground_term_table(conn, term_id, table_id, request)
        except ApiError as exc:
            if exc.status_code == 403:
                raise
            raise ValueError(exc.detail) from exc
    await _notify(org_id, "ontology table grounded")
    return {"ok": True, "term_id": term_id, "table_id": table_id}


async def unground_glossary_term_from_table(
    state: Any, role: str, request: Any, term_id: int, table_id: int
) -> dict:  # REQ-2130
    """Withdraw an ontology term as a table's class term."""
    require_role(role, state)
    from provisa.api.admin._guards import require_active_org_id
    from provisa.api.admin.glossary_router import _notify, _require_glossary_rw, unground_term_table
    from provisa.api.errors import ApiError

    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        await _refuse_term_outside_selection(conn, term_id)
        await _refuse_table_outside_selection(conn, table_id)
        try:
            await unground_term_table(conn, term_id, table_id, request)
        except ApiError as exc:
            if exc.status_code == 403:
                raise
            raise ValueError(exc.detail) from exc
    await _notify(org_id, "ontology table ungrounded")
    return {"ok": True}


async def tag_glossary_term(
    state: Any, role: str, request: Any, term_id: int, tag_id: str, reason: str | None = None
) -> dict:  # REQ-2145
    """Put a tag (pii) on an ontology term that is a Property: every column the term holds, now
    and later, carries it. Says how many columns it covers."""
    require_role(role, state)
    from provisa.api.admin._guards import require_active_org_id
    from provisa.api.admin.column_rules_router import keyed_by
    from provisa.api.admin.glossary_router import _notify, _require_glossary_rw, tag_term
    from provisa.api.admin.schema_mutation import _refresh_config_tags
    from provisa.api.errors import ApiError

    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        await _refuse_term_outside_selection(conn, term_id)
        try:
            covers = await tag_term(conn, request, term_id, tag_id, reason)
        except ApiError as exc:
            if exc.status_code == 403:
                raise
            raise ValueError(exc.detail) from exc
        # REQ-2278: the term's columns come under a column rule keyed on the tag at once.
        ruled = await keyed_by(conn, tags=(tag_id,))
    await _refresh_config_tags()
    if ruled:
        from provisa.api.app import _rebuild_schemas

        await _rebuild_schemas()
    await _notify(org_id, "ontology term tagged")
    return {"ok": True, "term_id": term_id, "tag_id": tag_id, "covers": covers}


async def untag_glossary_term(
    state: Any, role: str, request: Any, term_id: int, tag_id: str
) -> dict:  # REQ-2145
    """Take a tag off an ontology term: its columns no longer carry it through the term."""
    require_role(role, state)
    from provisa.api.admin._guards import require_active_org_id
    from provisa.api.admin.column_rules_router import keyed_by
    from provisa.api.admin.glossary_router import _notify, _require_glossary_rw, untag_term
    from provisa.api.admin.schema_mutation import _refresh_config_tags

    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        await _refuse_term_outside_selection(conn, term_id)
        removed = await untag_term(conn, request, term_id, tag_id)
        # REQ-2278: the term's columns are released from a column rule keyed on the tag at once.
        ruled = await keyed_by(conn, tags=(tag_id,))
    if not removed:
        raise ValueError(f"tag {tag_id!r} is not on term {term_id}")
    await _refresh_config_tags()
    if ruled:
        from provisa.api.app import _rebuild_schemas

        await _rebuild_schemas()
    await _notify(org_id, "ontology term untagged")
    return {"ok": True}


async def list_data_products(state: Any, role: str, request: Any) -> list[dict]:  # REQ-1855
    """The org's data products (id, domain, name, purpose, owner/team role, status, etc.), each
    with its members: ``table_ids`` and ``command_names`` (REQ-1634)."""
    require_role(role, state)
    from provisa.api.admin.capabilities import require_capability_request
    from provisa.core.repositories import data_product as data_product_repo

    require_capability_request(request, "data_product_read")
    pool = state.model_db
    assert pool is not None
    from provisa.security.selected_domains import admits

    async with pool.acquire() as conn:
        return [
            {
                **row,
                "table_ids": await data_product_repo.member_table_ids(conn, row["id"]),
                "command_names": await data_product_repo.member_command_names(conn, row["id"]),
            }
            for row in await data_product_repo.list_all(conn)
            if admits(row["domain_id"])  # REQ-2253: only the selected domains' products
        ]


async def set_data_product_members(  # REQ-1634
    state: Any,
    role: str,
    request: Any,
    id: str,
    table_ids: list[int],
    command_names: list[str],
) -> dict:
    """Make a data product's members exactly these tables (by id) and commands (by name). A table
    or command may be a member of any number of products, but only of products of its own domain;
    one of another domain is refused by name and nothing changes."""
    require_role(role, state)
    from provisa.api.admin.capabilities import (
        require_capability_request,
        require_right_in_domains_request,
    )
    from provisa.api.admin.schema_helpers import _rebuild_schemas
    from provisa.core.repositories import data_product as data_product_repo

    require_capability_request(request, "data_product_rw")
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        stored = await data_product_repo.get(conn, id)
        if stored is None:
            raise ValueError(f"Data product not found: {id}")
        require_right_in_domains_request(request, "data_product_rw", {stored["domain_id"]})
        from provisa.security.selected_domains import refuse_object

        refuse_object(f"Data product {id!r}", {stored["domain_id"]})  # REQ-2253
        for table_id in table_ids:
            await _refuse_table_outside_selection(conn, table_id)
        await data_product_repo.set_members(conn, id, table_ids=table_ids, commands=command_names)
    await _rebuild_schemas()
    from provisa.dq.scan import reschedule_org_checkers

    await reschedule_org_checkers()  # REQ-2158: a member's type check follows its membership
    return {"ok": True}


async def create_data_product(  # REQ-1855
    state: Any,
    role: str,
    request: Any,
    id: str,
    domain_id: str,
    name: str,
    owners: list[str] | None = None,
    owner_roles: list[str] | None = None,
    team_role: str | None = None,
    purpose: str = "",
    limitations: str = "",
    usage: str = "",
    version: str | None = None,
    support: str | None = None,
) -> dict:
    """Create or replace a data product by id (an id that already exists is overwritten in
    full — fetch it first with list_data_products if you mean to change only some fields).
    `domain_id` must be a real, existing domain; a product is not moved to another domain while it
    has members (take them out with set_data_product_members first). Its status is kept: a new
    product is a draft, and change_data_product_status changes it. `owners` names the people who
    own it, by user id, each holding a role with the data_product_owner capability; omitted, the
    owners it has are kept. `owner_roles` names roles holding that capability, every holder of
    each an owner; omitted, the roles it has are kept. Only an org admin (org_settings) or a
    current owner of the product changes either."""
    require_role(role, state)
    from provisa.core.models import DataProduct as DataProductModel
    from provisa.core.repositories import data_product as data_product_repo
    from provisa.core.repositories import domain as domain_repo

    from provisa.api.admin.capabilities import require_right_in_domains_request

    from provisa.api.admin.glossary_router import _caller_id

    creator = _caller_id(request)
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        # REQ-1944: the product's domain, and the one it is moved out of when it exists. REQ-2188:
        # the role's U rule, not this gate, says which products it edits (core.model_row_rules).
        stored = await data_product_repo.get(conn, id)
        require_right_in_domains_request(
            request,
            "data_product_rw",
            {domain_id} | ({stored["domain_id"]} if stored is not None else set()),
        )
        from provisa.security.selected_domains import refuse_object

        # REQ-2253: neither the domain it is saved in nor one it is moved out of is outside the
        # selection.
        refuse_object(
            f"Data product {id!r}",
            {domain_id} | ({stored["domain_id"]} if stored is not None else set()),
        )
        if await domain_repo.get(conn, domain_id) is None:
            raise ValueError(f"Domain not found: {domain_id}")
        if stored is not None and stored["domain_id"] != domain_id:
            # REQ-1634: a member joins only products of its own domain.
            await data_product_repo.require_members_in_domain(conn, id, domain_id)
        model = DataProductModel(
            id=id,
            domain_id=domain_id,
            name=name,
            team_role=team_role,
            purpose=purpose,
            limitations=limitations,
            usage=usage,
            version=version,
            # REQ-1634 STATUS: the lifecycle changes only by its actions; a save keeps it.
            **(
                {
                    "status": stored["status"],
                    "status_reason": stored["status_reason"],
                    "retire_on": stored["retire_on"],
                    "successor": stored["successor_id"],
                }
                if stored is not None
                else {}
            ),
            support=support,
            created_by=creator if stored is None else None,  # REQ-2219: set on insert only
        )
        from provisa.api.admin.capabilities import has_capability_request
        from provisa.entitlements.owners import Changer, reload_owner_rows, save_owner_field

        async with conn.transaction():
            await data_product_repo.upsert(conn, model)
            if stored is None and creator is not None:
                # REQ-2219: creating a product grants its creator read-write on it, as an
                # entitlement.
                from provisa.entitlements.store import record_product_creator

                await record_product_creator(conn, creator, role, domain_id, id)
            # REQ-2219 (amended 2026-11-23): the Owner field names people; saving writes or ends
            # their data_product_owner rows. A named person who cannot own refuses the save.
            # Amended 2026-11-23: roles too; only an org admin or a current owner changes it.
            changed = await save_owner_field(
                conn,
                id,
                domain_id,
                owners,
                roles=owner_roles,
                stored_domain_id=None if stored is None else stored["domain_id"],
                changer=Changer(creator, has_capability_request(request, "org_settings")),
                set_by=creator,
            )
        if changed:
            await reload_owner_rows(conn, state, changed)
    return {"id": id}


#: REQ-1634 STATUS: the actions a data product's status changes by.
DATA_PRODUCT_ACTIONS = ("publish", "deprecate", "retire", "restore")


async def change_data_product_status(
    state: Any, role: str, request: Any, id: str, action: str, body: dict
) -> dict:  # REQ-1634
    """Publish, deprecate, retire or restore a data product. ``body``: deprecate takes
    ``reason`` (required) and ``retire_on`` (ISO date, optional); retire takes ``reason`` and
    ``successor`` (the product its members move to, required when it has any)."""
    import datetime

    require_role(role, state)
    from provisa.api.admin.capabilities import (
        require_capability_request,
        require_right_in_domains_request,
    )
    from provisa.api.admin.glossary_router import _caller_id
    from provisa.core.repositories import data_product as data_product_repo

    if action not in DATA_PRODUCT_ACTIONS:
        raise ValueError(f"action is one of {', '.join(DATA_PRODUCT_ACTIONS)}, not {action!r}")
    require_capability_request(request, "data_product_rw")
    by = _caller_id(request)
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        stored = await data_product_repo.get(conn, id)
        if stored is None:
            raise ValueError(f"Data product not found: {id}")
        require_right_in_domains_request(request, "data_product_rw", {stored["domain_id"]})
        from provisa.security.selected_domains import refuse_object

        refuse_object(f"Data product {id!r}", {stored["domain_id"]})  # REQ-2253
        try:
            async with conn.transaction():
                if action == "publish":
                    await data_product_repo.publish(conn, id, by=by)
                elif action == "deprecate":
                    retire_on = body.get("retire_on")
                    await data_product_repo.deprecate(
                        conn,
                        id,
                        reason=body.get("reason"),
                        retire_on=datetime.date.fromisoformat(retire_on) if retire_on else None,
                        by=by,
                        today=datetime.date.today(),
                    )
                elif action == "retire":
                    await data_product_repo.retire(
                        conn, id, reason=body.get("reason"), successor=body.get("successor"), by=by
                    )
                else:
                    await data_product_repo.restore(conn, id, by=by)
        except data_product_repo.StatusRefused as refused:
            raise ValueError(str(refused)) from refused
        changed = await data_product_repo.get(conn, id)
        assert changed is not None  # a status action changes a product, never removes it
    return {"ok": True, "id": id, "status": changed["status"]}


async def list_data_product_findings(state: Any, role: str, request: Any) -> list[dict]:  # REQ-2146
    """What a curator should look at in the data products: each product with its findings, each
    {kind, code, message, params} -- no_members, member_deprecated, no_owner, no_support_contact,
    retirement_blocked, domain_steward_unset, no_description, successor_retired."""
    import datetime

    require_role(role, state)
    from provisa.api.admin.capabilities import require_capability_request
    from provisa.core import product_findings

    require_capability_request(request, "data_product_read")
    pool = state.model_db
    assert pool is not None
    from provisa.core.repositories import data_product as data_product_repo
    from provisa.security.selected_domains import admits

    async with pool.acquire() as conn:
        found = await product_findings.findings(
            conn, await product_findings.context(datetime.date.today())
        )
        domain_of = {row["id"]: row["domain_id"] for row in await data_product_repo.list_all(conn)}
    return [
        {"product_id": pid, "findings": items}
        for pid, items in sorted(found.items())
        if admits(domain_of[pid])  # REQ-2253: only the selected domains' products
    ]


async def delete_data_product(state: Any, role: str, request: Any, id: str) -> dict:  # REQ-1855
    """Delete a data product by id. Irreversible — always confirm with the user first
    (present_choice, mode='yes_no')."""
    require_role(role, state)
    from provisa.api.admin.capabilities import require_capability_request
    from provisa.core.repositories import data_product as data_product_repo

    require_capability_request(request, "data_product_rw")
    from provisa.api.admin.capabilities import require_right_in_domains_request

    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        stored = await data_product_repo.get(conn, id)
        if stored is not None:  # REQ-1944: an absent product is the not-found below
            require_right_in_domains_request(request, "data_product_rw", {stored["domain_id"]})
            from provisa.security.selected_domains import refuse_object

            refuse_object(f"Data product {id!r}", {stored["domain_id"]})  # REQ-2253
        from provisa.entitlements.owners import end_product_owners, reload_owner_rows

        ended: set[str] = set()
        async with conn.transaction():
            if stored is not None:
                # REQ-2219: no row is left naming a product that is gone.
                ended = await end_product_owners(conn, id, stored["domain_id"], set_by=None)
            deleted = await data_product_repo.delete(conn, id)
        if ended:
            await reload_owner_rows(conn, state, ended)
    if not deleted:
        raise ValueError(f"Data product not found: {id}")
    return {"ok": True}


async def _refuse_metric_outside_selection(conn: Any, name: str, expression: str | None) -> None:
    """REQ-2253: under a selection in the domain filter, a metric reading a table of a domain
    outside it -- as stored, or as ``expression`` would save it -- is not changed."""
    from provisa.security.selected_domains import current, refuse_object

    if current() is None:
        return
    from provisa.api.admin.domain_guard import expression_domains, metric_domains

    # A metric not stored reads nothing yet: the save creates it, the delete is its not-found.
    stored = await metric_domains(conn, name) or set()
    saved = set() if expression is None else await expression_domains(conn, name, expression)
    refuse_object(f"Metric {name!r}", stored | saved)


async def _require_may_edit_stored_metric(
    request: Any, conn: Any, name: str, expression: str | None
) -> None:
    """REQ-2342: replacing or retiring a stored metric is an org admin's, or an owner's who also
    holds the edit right (create_view) in every domain it reads -- as stored, and as
    ``expression`` would save it. A metric not stored is no edit: the save creates it, the
    delete is its not-found."""
    from provisa.api.admin.capabilities import (
        has_capability_request,
        require_right_in_domains_request,
    )
    from provisa.api.admin.domain_guard import expression_domains, metric_domains
    from provisa.api.admin.glossary_router import _caller_id
    from provisa.entitlements.owners import Changer, require_may_edit_metric

    stored = await metric_domains(conn, name)
    if stored is None:
        return
    changer = Changer(_caller_id(request), has_capability_request(request, "org_settings"))
    if not changer.org_admin:
        saved = set() if expression is None else await expression_domains(conn, name, expression)
        require_right_in_domains_request(request, "create_view", stored | saved)
    await require_may_edit_metric(conn, name, changer)


@asynccontextmanager
async def _metrics_compiled(
    request: Any, conn: Any, saved: Collection[str] = ()
) -> "AsyncIterator[MetricCheck]":
    """The transaction of a save of metrics, with the check it runs after its writes (REQ-2438).
    Refused, nothing of it is stored, and the caller is told only of the metrics it may read
    (REQ-2152)."""
    from provisa.api.admin._metric_compile import UNREAD, MetricCheck, told_refusal
    from provisa.api.admin.read_rights import reader_for_request
    from provisa.compiler.metric_expand import MetricNotCompiled

    try:
        async with conn.transaction():
            yield await MetricCheck.begin(conn)
    except MetricNotCompiled as refused:
        told = await told_refusal(conn, reader_for_request(request), refused, saved)
        raise (ValueError(UNREAD) if told is None else told) from None


async def upsert_metric(  # REQ-1856
    state: Any,
    role: str,
    request: Any,
    name: str,
    expression: str,
    datatype: str | None = None,
    description: str | None = None,
    ai_context: str | None = None,
    visible_to: list[str] | None = None,
    public: bool | None = None,
) -> dict:
    """Create or replace a governed metric by name (a name that already exists is overwritten
    in full). `expression` is an aggregate ANSI-SQL expression over semantic table.column
    references (e.g. "SUM(orders.amount) - SUM(orders.refunds)") — must parse under sqlglot and
    contain at least one aggregate function, or this raises. `ai_context` is definition text
    written for AI consumers (yourself and other agents) — fill it in with what the metric means
    and when to use it, not just a repeat of the expression. `visible_to` defaults to the acting
    role and the org's default read roles (Viewer unless the org set others) if omitted.
    `public` lists it in every domain, not only the domains it reads; omitted, a metric keeps
    what it is and a new one is not public.
    Replacing an existing metric is an org admin's, or one of its owners' who can edit every
    domain it reads."""
    require_role(role, state)
    from provisa.api.admin.capabilities import require_capability_request
    from provisa.core.models import Metric as MetricModel
    from provisa.core.repositories import metric as metric_repo

    require_capability_request(request, "create_view")  # REQ-1327: metric authoring
    from provisa.security.default_grant import default_read_grant as _default_read_grant

    model = MetricModel(
        name=name,
        expression=expression,
        datatype=datatype,
        description=description,
        ai_context=ai_context,
        # REQ-1317: one created with no roles named is read by the acting role and the org's
        # default read roles (REQ-2365).
        visible_to=list(visible_to) if visible_to else _default_read_grant(role),
    )
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        await _refuse_metric_outside_selection(conn, name, expression)
        await _require_may_edit_stored_metric(request, conn, name, expression)
        if public is None:  # REQ-2319
            stored = await metric_repo.get(conn, name)
            public = stored is not None and stored["public"]
        from provisa.api.admin._metric_views import regenerate_metric_views

        async with _metrics_compiled(request, conn, saved={name}) as compiled:
            await metric_repo.upsert(conn, model.model_copy(update={"public": public}))
            await compiled.require(conn, saved={name})  # REQ-2438: refused, nothing is stored
            regenerated = await regenerate_metric_views(
                conn, name, identity=getattr(request.state, "identity", None)
            )
    from provisa.api.admin.schema_helpers import _rebuild_schemas

    await _rebuild_schemas()
    return {"name": name, "regenerated_views": regenerated}


async def delete_metric(state: Any, role: str, request: Any, name: str) -> dict:  # REQ-1856
    """Delete a governed metric by name. Irreversible — always confirm with the user first
    (present_choice, mode='yes_no'). Only an org admin, or one of its owners who can edit every
    domain it reads, deletes one."""
    require_role(role, state)
    from provisa.api.admin.capabilities import require_capability_request
    from provisa.core.repositories import metric as metric_repo

    require_capability_request(request, "create_view")  # REQ-1327: metric authoring
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        await _refuse_metric_outside_selection(conn, name, None)
        await _require_may_edit_stored_metric(request, conn, name, None)
        async with _metrics_compiled(request, conn) as compiled:
            deleted = await metric_repo.delete(conn, name)
            await compiled.require(conn)  # REQ-2438: another metric composed of it
    if not deleted:
        raise ValueError(f"Metric not found: {name}")
    from provisa.api.admin.schema_helpers import _rebuild_schemas

    await _rebuild_schemas()
    return {"ok": True}


async def run_sql(
    state: Any,
    role: str,
    sql: str,
    limit: int | None = None,
    offset: int = 0,
    *,
    redirect: bool = False,
    redirect_format: str | None = None,
    params: list | None = None,
    live: bool = False,
    answered: Callable[[Any, Any], None] | None = None,
) -> dict:
    """Route SQL through _govern_and_route under ``role`` and execute it.

    ``answered``: told each statement's plan and result once it has run (``execute_sql_batch``):
    the count of the rows a write changed is on its result (REQ-2471).

    ``live`` (REQ-2471): read from the source itself, as a write is routed, never from a copy
    (``core.read_live``): a read that cannot be is refused (``ReadNotLive``).

    ``params``: the values of the statement's ``$N`` placeholders, bound apart from the text
    (``execute_sql_batch``); a channel post's resolved parameters (REQ-2411).

    A PermissionError from governance propagates to the caller (surfaced as an
    MCP tool error) — it is never swallowed into an empty result. Rows are
    capped/paged so the full result never lands in an agent's context.

    ``redirect`` forces a delivery to the results store (REQ-1194) in ``redirect_format``;
    the tool is a buffered transport, so REQ-1224's threshold also delivers a result over it
    when the operator has enabled it. A delivered result answers its handle and no rows.
    """
    from provisa.executor.redirect import delivery_from_request, parse_redirect_format
    from provisa.pgwire._pipeline import execute_sql_batch

    require_role(role, state)
    if offset < 0:
        raise ValueError("offset must be >= 0")
    page = _page_size(limit)

    # ONE pipeline: execute the (possibly multi-statement) batch statement-aware, governing+executing
    # each statement (last result returned) — a registered command per statement still routes through
    # the shared function hook (REQ-1156), and a multi-statement batch is never silently truncated.
    delivery = delivery_from_request(
        force_redirect=redirect,
        # A format that is no format is refused by name (ValueError), never defaulted.
        redirect_format=parse_redirect_format(redirect_format) if redirect_format else None,
        threshold=None,
        role=role,
    )
    # raises PermissionError / ValueError
    if live:
        from provisa.core.read_live import reading_live, refuse_a_copy

        def told(plan: Any, result: Any) -> None:
            refuse_a_copy(plan, result)
            assert answered is not None
            answered(plan, result)

        with reading_live():
            result = await execute_sql_batch(
                sql,
                role,
                state,
                deliver=delivery,
                buffered=True,
                params=params,
                answered=refuse_a_copy if answered is None else told,
            )
    else:
        result = await execute_sql_batch(
            sql, role, state, deliver=delivery, buffered=True, params=params, answered=answered
        )
    if result.redirect is not None:
        return {
            "columns": [],
            "rows": [],
            "row_count": 0,
            "offset": 0,
            "total_rows": result.redirect["row_count"],
            "truncated": False,
            "redirect": result.redirect,
        }

    from provisa.executor.money_typing import decimal_arrays, decimal_elements
    from provisa.executor.result import QueryResult
    from provisa.executor.serialize import result_records

    cols = told_apart(result.column_names)
    arrays = await decimal_arrays(result, result.result_shape)
    return capped_rows(
        result.rows,
        page,
        columns=cols,
        offset=offset,
        # Each value as every JSON surface writes it (REQ-1867), an array of decimals' elements as
        # a decimal is (REQ-2171).
        shape=lambda window: [
            {
                name: decimal_elements(v) if array else v
                for (name, v), array in zip(row.items(), arrays, strict=True)
            }
            for row in result_records(
                QueryResult(rows=list(window), column_names=cols, column_types=result.column_types)
            )
        ],
    )


def cytoscape_elements(rows: list) -> dict:
    """The graph a Cypher answer holds, as Cytoscape elements: every node and relationship found
    anywhere in its rows (bare, inside a path, a list or a map), once each.

    The ids are the graph page's own (GraphCanvas.tsx): a node is ``<label>:<id>``, a relationship
    its identity, an edge's ends the ids of its nodes. Properties are the ones the Cypher
    pipeline returned under the caller's role -- columns hidden from it are not in the answer, and
    masked ones carry the masked value -- so nothing is added here."""
    nodes: dict[str, dict] = {}
    edges: dict[str, dict] = {}

    def node_id(n: dict) -> str:
        return f"{n['label']}:{n['id']}"

    def add_node(n: dict) -> None:
        nodes.setdefault(
            node_id(n),
            {
                "data": {
                    "id": node_id(n),
                    "label": n["label"],
                    "tableLabel": n["tableLabel"],
                    "properties": n["properties"],
                }
            },
        )

    def walk(v: Any) -> None:
        if isinstance(v, dict):
            if "startNode" in v and "endNode" in v and "type" in v:
                add_node(v["startNode"])
                add_node(v["endNode"])
                data = {
                    "id": str(v["identity"]),
                    "source": node_id(v["startNode"]),
                    "target": node_id(v["endNode"]),
                    "label": v["type"],
                    "properties": v["properties"],
                }
                if "junctionTable" in v:
                    data["junctionTable"] = v["junctionTable"]
                edges.setdefault(data["id"], {"data": data})
            elif "label" in v and "properties" in v and "id" in v:
                add_node(v)
            else:
                for item in v.values():
                    walk(item)
        elif isinstance(v, list):
            for item in v:
                walk(item)

    walk(rows)
    return {"nodes": list(nodes.values()), "edges": list(edges.values())}


async def run_cypher(
    state: Any,
    role: str,
    cypher: str,
    params: dict | None = None,
    limit: int | None = None,
    *,
    principal: tuple[str, list[str]],
) -> dict:
    """Run Cypher under ``role`` through the pipeline every Cypher surface uses (the Bolt
    server's: parse, translate, govern, route, execute -- a write as a write) and answer its rows
    and the graph they hold as Cytoscape elements. Rows are capped like run_sql's; the elements
    are those of the rows returned. A PermissionError from governance propagates.

    REQ-2176: it runs in ``principal``'s graph session (its user id and the roles it holds), the
    one the Cypher page, Bolt and every other client of that principal run in."""
    from provisa.api import graph_session
    from provisa.bolt.session import _execute_cypher
    from provisa.cypher.parser import writes_in

    require_role(role, state)
    page = _page_size(limit)
    user_id, claims = principal
    async with graph_session.session_for(state, user_id, claims, writes=writes_in(cypher)):
        columns, rows, _redirect = await _execute_cypher(cypher, params or {}, role, roles=[role])
    answer = capped_rows(
        rows, page, columns=columns, shape=lambda window: [dict(zip(columns, r)) for r in window]
    )
    answer["elements"] = cytoscape_elements(answer["rows"])
    return answer


#: render_graph's renderer: provisa-ui/graph-render bundled (the image builds it there; in a
#: checkout, build that package and link this directory to it).
GRAPH_RENDERER = Path(__file__).resolve().parents[2] / "_graph_render" / "dist" / "render.mjs"
GRAPH_LAYOUTS = ("force", "hierarchy", "elk")
GRAPH_THEMES = ("light", "dark")


def render_graph(
    elements: dict,
    layout: str = "force",
    theme: str = "light",
    width: int = 800,
    height: int = 600,
) -> bytes:
    """The graph run_cypher returned, drawn as the UI's graph page draws it, as a PNG: the page's
    own Cytoscape stylesheet and layouts (force, hierarchy, or the ERD's elk) on the page's
    background for the theme. Drawn by Node (provisa-ui/graph-render), one process per call,
    within mcp.render_timeout_s."""
    if layout not in GRAPH_LAYOUTS:
        raise ValueError(f"layout must be one of {list(GRAPH_LAYOUTS)}, not {layout!r}")
    if theme not in GRAPH_THEMES:
        raise ValueError(f"theme must be one of {list(GRAPH_THEMES)}, not {theme!r}")
    for name, size in (("width", width), ("height", height)):
        if not 100 <= int(size) <= 4000:
            raise ValueError(f"{name} must be between 100 and 4000 pixels, not {size}")
    nodes, edges = elements.get("nodes"), elements.get("edges")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise ValueError(
            "elements must be {nodes: [...], edges: [...]}, as run_cypher returns them"
        )
    for el in [*nodes, *edges]:
        if (
            not isinstance(el, dict)
            or not isinstance(el.get("data"), dict)
            or "id" not in el["data"]
        ):
            raise ValueError("every element is {data: {id, ...}}")
    ids = {n["data"]["id"] for n in nodes}
    for e in edges:
        for end in ("source", "target"):
            if e["data"].get(end) not in ids:
                raise ValueError(f"edge {e['data']['id']!r} {end} names no node in elements")

    return _drawn_by_node(
        "render_graph",
        {
            "elements": {"nodes": nodes, "edges": edges},
            "layout": layout,
            "theme": theme,
            "width": int(width),
            "height": int(height),
        },
    )


def render_chart(rows: list[dict], category: str, measure: str) -> bytes:
    """``rows`` drawn as the UI's chart draws them (REQ-2478), as a PNG: a bar of ``measure`` for
    each row, named by its ``category``, by the renderer of :func:`render_graph`."""
    drawn = [{"category": r[category], "measure": r[measure]} for r in rows]
    for value in (r["measure"] for r in drawn):
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
            raise ValueError(f"a chart draws numbers, and the column {measure!r} holds {value!r}")
    chart = {"rows": drawn, "category": category, "measure": measure}
    return _drawn_by_node("the chart", {"chart": chart})


def _drawn_by_node(what: str, request: dict) -> bytes:
    """The PNG the renderer draws for ``request``. ``what`` names the drawing in its errors."""
    import shutil
    import subprocess

    from provisa.core import settings_registry

    node = shutil.which("node")
    if node is None:
        raise RuntimeError(f"{what} draws with Node, and `node` is not on this host's PATH")
    if not GRAPH_RENDERER.is_file():
        raise RuntimeError(
            f"{what}'s renderer is not built: {GRAPH_RENDERER} is missing "
            "(npm ci && npm run build in provisa-ui/graph-render)"
        )
    timeout = settings_registry.value("mcp.render_timeout_s")
    # On NixOS, nixpkgs' node is native and loads no FHS library path, so the prebuilt canvas
    # addon cannot find libuuid.so.1; nix-ld names the library set it gives FHS binaries in
    # NIX_LD_LIBRARY_PATH, and the renderer gets it as its LD_LIBRARY_PATH (maintainer
    # 2026-11-26). Elsewhere the variable is unset and node inherits this environment unchanged.
    nix_ld_path = os.environ.get("NIX_LD_LIBRARY_PATH")
    env = None if nix_ld_path is None else {**os.environ, "LD_LIBRARY_PATH": nix_ld_path}
    try:
        done = subprocess.run(  # noqa: S603 -- the host's node, our own bundled script
            [node, str(GRAPH_RENDERER)],
            input=json.dumps(request).encode(),
            capture_output=True,
            timeout=timeout,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{what} took longer than mcp.render_timeout_s ({timeout} s)") from exc
    if done.returncode != 0:
        raise RuntimeError(f"{what} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


async def explain_sql(state: Any, role: str, sql: str) -> dict:
    """Validate + govern the query WITHOUT executing, and report that it plans cleanly.

    Physical is an internal lowering artifact: the federated ``physical_sql``, the raw
    ``source_id`` (e.g. "pet-store-sqlite"), and the source ``dialect`` are NEVER returned —
    exposing them let an agent read a physical name and replay it, bypassing the semantic
    layer. This tool only confirms the SQL is valid and governed for the role (it raises
    PermissionError / ValueError otherwise); there is nothing physical to reveal.
    """
    from provisa.pgwire._pipeline import _govern_and_route

    require_role(role, state)
    await _govern_and_route(sql, role)  # raises PermissionError / ValueError; result discarded
    return {"ok": True}


def _role_domains(state: Any, role: str) -> set[str]:
    """The schema ids ``role`` may access, or ``{"*"}`` for full access.

    Sourced from the bound org's roles' ``domain_access`` — the same list the SQL pipeline
    enforces — and not ``state.config``, which holds the deployment org's: another org's role
    of that name is a different role, and one of no such name would reach nothing. A search
    hit outside these domains is dropped, so the agent never sees an entity it could not query.
    """
    stored = state.roles.get(role)
    if stored is None:
        return set()  # an unknown role reaches no domains (domain_access_for_claims)
    from provisa.security.rights import reaches_all_domains

    access = stored.get("domain_access")
    return {"*"} if reaches_all_domains(access) else set(access)


async def effective_config(state: Any) -> dict:
    """Deployment config with the acting org's overrides applied (REQ-1349).

    The SAME merge provisa/api/admin/ai_models_router.py's admin surface reads from
    (resolve_org_config) — vector_models, ai_models.mcp_chat, and ai_endpoints are all org-scoped
    settings an admin can change through the AI Models UI without a restart. Reading `state.config`
    (the static deployment object built once at startup) or the bare deployment file instead of
    this misses every org override entirely: an org that registers an embedding model or an MCP
    chat vendor through the UI would see none of it here. Falls back to `state.config` itself
    (not a disk re-read) when no model_db is bound — there is no org to layer overrides from, and
    a fresh read would ignore a config a caller (e.g. a test) built in memory rather than on disk.
    """
    model_db = getattr(state, "model_db", None)
    if model_db is None:
        config = getattr(state, "config", None)
        if config is None:
            return {}
        return config.model_dump() if hasattr(config, "model_dump") else vars(config)
    from provisa.core.org_settings import resolve_org_config

    return await resolve_org_config(model_db)


def _cfg_get(entry: Any, key: str, default: Any = None) -> Any:
    """Read `key` off a config entry that may be a plain dict (org_settings/deployment-YAML JSON)
    or an attribute-style object (a Pydantic model, or a test's SimpleNamespace)."""
    return entry.get(key, default) if isinstance(entry, dict) else getattr(entry, key, default)


async def enabled_embedding_model(state: Any) -> Any:
    """The org's embedding model -- the first enabled ``vector_models`` entry -- or None when none
    is registered: what a feature with an answer of its own without a model asks (``search_text``
    then searches by keyword, REQ-2282)."""
    from provisa.vector.registry import VectorModel

    cfg = await effective_config(state)
    for vm in cfg.get("vector_models") or []:
        if _cfg_get(vm, "enabled", True):
            return VectorModel.from_entry(
                vm if isinstance(vm, dict) else vars(vm)  # a pydantic model's fields are its vars
            )
    return None


async def resolve_embedding_model(state: Any, *, purpose: str = "catalog search") -> Any:
    """The org's embedding model (:func:`enabled_embedding_model`) for catalog search and the
    reference library (REQ-2185).

    No silent fallback (CLAUDE.md): with no enabled embedding model registered, ``purpose`` is
    unavailable and says so, rather than inventing a model.
    """
    model = await enabled_embedding_model(state)
    if model is not None:
        return model
    raise ValueError(
        f"{purpose} requires an enabled embedding model — register one in "
        "vector_models (admin → AI Models)"
    )


async def build_catalog_index(state: Any, provider: Any = None) -> int:
    """(Re)build the bound org's catalog search index over its full catalog.

    Cached on ``state.mcp_catalog_index``, which resolves to the org's runtime: orgs share a
    process, never an index. Kept on the governed model whose catalog it read
    (``GovernedModel.mcp_catalog_index``), never on one put in force while it was built: a rebuilt
    model's first search builds its own. A cold build is just the full case. ``provider`` is
    injectable for tests.
    """
    from provisa.api.governed_model import on_model_read_now
    from provisa.api.mcp.search import CatalogSearchIndex

    with on_model_read_now(state):
        model = await resolve_embedding_model(state)
        catalog = await _catalog(state, None)
        index = CatalogSearchIndex(model, provider)
        await index.build(catalog, _domain_descriptions(state))
        state.mcp_catalog_index = index
    return len(catalog)


async def _get_index(state: Any) -> Any:
    """The bound org's catalog index, built lazily on first use: of the model this search reads,
    whatever is put in force while it is built (``build_catalog_index``)."""
    from provisa.api.governed_model import on_model_read_now

    with on_model_read_now(state):
        index = getattr(state, "mcp_catalog_index", None)
        if index is None or not getattr(index, "built", False):
            await build_catalog_index(state)
            index = state.mcp_catalog_index
    return index


async def _jev_api_key(state: Any) -> str:
    from provisa.core.org_secrets import JEV, org_ai_key

    return await org_ai_key(getattr(state, "model_db", None), JEV)


async def jev_evaluate(state: Any, role: str, jev_state: Any, questions: list[dict]) -> dict:
    """Evaluate typed decision questions (noul/choice/score) via TypeSafe's Jev API.

    A System One model for fast, cheap, calibrated machine-native decisions — not text
    generation. Each question gets a typed answer, a probability distribution, and a
    confidence score the caller can branch on (see docs.typesafe.ai/confidence for
    confidence-routing: escalate low-confidence answers instead of trusting them blind).
    role is required for audit attribution (REQ-074) even though this call touches no
    governed data — consistent with every other MCP tool. The key is the acting org's own Jev key
    (Admin, AI Models), as provisa.core.org_secrets resolves every AI key.
    """
    from provisa.jev.client import evaluate

    require_role(role, state)
    return await evaluate(await _jev_api_key(state), jev_state, questions)


def _proposer(request: Any, requested_by: str | None) -> str:
    """The USER a proposal is recorded as made by, so that the rule that nobody decides their own
    request compares a user with a user. The in-app chat hands the authenticated request; the MCP
    server, which has no request, names the user itself (the remote caller's validated identity,
    or its stdio principal)."""
    if requested_by:
        return requested_by
    identity = getattr(getattr(request, "state", None), "identity", None)
    user_id = getattr(identity, "user_id", None)
    if not user_id:
        raise ValueError("a proposal needs the user who makes it: no identity on this call")
    return user_id


async def _queue_mcp_proposal(
    state: Any,
    role: str,
    request_type: str,
    reason: str,
    rebuilt_input: Any,
    request: Any,
    requested_by: str | None,
) -> dict:
    """Shared REQ-1792 tail: persist a pending creation request from an MCP-side proposal.

    Never creates the live entity itself — always lands in the same REQ-434 queue a low-privilege
    GraphQL caller falls back to, so a rights-holder must execute or reject it via the admin UI
    (Requests page) regardless of what capability the MCP credential itself carries."""

    from provisa.api.admin.request_queue import deciding_right, raise_request

    if not reason or not reason.strip():
        raise ValueError("reason is required — say why this was discovered/proposed")

    from provisa.api.admin.schema_common import request_payload

    proposer = _proposer(request, requested_by)
    payload = request_payload(rebuilt_input)
    payload["_proposed_reason"] = reason.strip()
    payload["_proposed_via"] = "mcp"
    payload["_proposed_role"] = role

    from provisa.api.admin.materialize_right import request_type_of

    request_type = request_type_of(request_type, payload)  # REQ-2516: a view's is its own type
    pool = state.model_db
    assert pool is not None
    async with pool.acquire() as conn:
        request_id = await raise_request(conn, request_type, payload, proposer, state=state)
    return {
        "request_id": request_id,
        "status": "pending",
        "message": (
            client_text(
                f"Queued as creation request #{request_id} — awaiting a user holding "
                f"{deciding_right(request_type)!r} to review and approve on the Requests page."
            )
        ),
    }


def _role_has_capability(state: Any, role: str, capability: str, *, request: Any = None) -> bool:
    """Whether the caller carries `capability` — through EITHER the single pinned `role` (already
    verified by AuthMiddleware, see provisa/api/mcp/status.py) OR, when `request` is given, the
    UNION of every role assignment the caller's real identity holds (REQ-1799 follow-up).

    The UI's "Role: All" means every role GRANTED to the user, unioned — not a literal role named
    "All" (there is no such role in the registry). Its single `x-provisa-role` header collapses to
    whichever assignment happens to be first (see AuthContext.tsx's `activeRoles[0]`), which can
    be a control-plane role like platform_admin even when the same person also holds org_admin.
    Checking only that one pinned role — as this function originally did — answered "does
    platform_admin hold source_registration" (correctly no, by REQ-1297) instead of "does this
    PERSON hold it through ANY of their roles" (the question REQ-1799 actually needs answered),
    so a person who genuinely holds org_admin never got the confirm_required shortcut while acting
    as "All". `request.state.assignments` (also AuthMiddleware-verified) is the real fix: it is
    the SAME list AuthContext.tsx's "All" unions client-side, checked here server-side instead of
    trusted from the client."""
    from provisa.security.rights import capabilities_for_claims

    assignments = getattr(getattr(request, "state", None), "assignments", None) if request else None
    role_ids = [a.role_id for a in assignments] if assignments else [role]
    return capability in capabilities_for_claims(role_ids, state.roles)


async def propose_source(
    state: Any,
    role: str,
    source: dict,
    reason: str,
    *,
    request: Any = None,
    requested_by: str | None = None,
) -> dict:  # REQ-1792, REQ-1799
    """Queue a discovered data source as a pending creation request for a human to approve —
    UNLESS `role` already carries `source_registration` and `request` (the real, authenticated
    HTTP request AuthMiddleware verified `role` against) is available, in which case this returns
    a `confirm_required` result instead of queuing (REQ-1799): the chat assistant must ask the
    user before calling create_source_now with the same source/reason, rather than silently
    creating a live source or leaving a redundant pending request nobody but this same user would
    approve.

    `source` is validated as a well-formed SourceInput (required fields: id, type) before it is
    queued or offered, so a malformed proposal fails fast rather than sitting in the queue as
    garbage a human has to puzzle out. See `_queue_mcp_proposal` for why the queued path never
    creates a live Source."""
    require_role(role, state)
    from provisa.api.admin.schema_common import _rebuild_source_input

    try:
        source_input = _rebuild_source_input(dict(source))
    except TypeError as exc:
        raise ValueError(f"malformed source proposal: {exc}") from exc

    if request is not None and _role_has_capability(
        state, role, "source_registration", request=request
    ):
        return {
            "status": "confirm_required",
            "capability": "source_registration",
            "source": source,
            "reason": reason,
            "message": (
                "Your role already holds source_registration. Ask the user whether to create "
                "this source now instead of queuing it for someone else to approve; if they say "
                "yes, call create_source_now with this same source and reason."
            ),
        }
    return await _queue_mcp_proposal(
        state,
        role,
        "source",
        reason,
        source_input,
        request,
        requested_by,
    )


def _registering_right(table_input: Any) -> str:
    """The right registering ``table_input`` asks: a view's is authoring views (REQ-1327)."""
    from provisa.api.admin.materialize_right import is_view

    return "create_view" if is_view(table_input) else "table_registration"


async def propose_table(
    state: Any,
    role: str,
    table: dict,
    reason: str,
    *,
    request: Any = None,
    requested_by: str | None = None,
) -> dict:  # REQ-1792, REQ-1799
    """Queue a table to register from an already-registered source, for a human to approve —
    UNLESS `role` already carries `table_registration` (a view: `create_view`) and `request` is available, in which case
    this returns a `confirm_required` result instead of queuing (REQ-1799) — see propose_source.

    `table` is a TableInput-shaped dict (required: source_id, domain_id, schema_name, table_name,
    columns — each column at minimum {"name", "visible_to"}). Column presets and unique constraints
    are optional. This proposes a PHYSICAL table registration, not a view: set `view_sql` in `table`
    only if you mean to propose a view instead — `register_table` (called at approval time, or by
    register_table_now) branches on that field the same way it does for a direct GraphQL caller."""
    require_role(role, state)
    from provisa.api.admin.schema_common import _rebuild_table_input

    try:
        table_input = _rebuild_table_input(dict(table))
    except TypeError as exc:
        raise ValueError(f"malformed table proposal: {exc}") from exc
    from provisa.security.selected_domains import refuse_object

    refuse_object(f"Table {table_input.table_name!r}", {table_input.domain_id})  # REQ-2465

    right = _registering_right(table_input)
    if request is not None and _role_has_capability(state, role, right, request=request):
        return {
            "status": "confirm_required",
            "capability": right,
            "table": table,
            "reason": reason,
            "message": client_text(
                f"Your role already holds {right}. Ask the user whether to register "
                "this table now instead of queuing it for someone else to approve; if they say "
                "yes, call register_table_now with this same table and reason."
            ),
        }
    return await _queue_mcp_proposal(
        state,
        role,
        "table",
        reason,
        table_input,
        request,
        requested_by,
    )


async def create_source_now(
    state: Any, role: str, source: dict, reason: str, *, request: Any
) -> dict:  # REQ-1799
    """Create a live Source directly, bypassing the REQ-434 review queue — only reachable after
    propose_source told the model to ask the user for confirmation first (REQ-1799); the model
    must never call this without that prior human confirmation in the SAME chat turn.

    Re-checks the capability itself (defense in depth: never trust that the caller only reaches
    this after propose_source's own check) against `role`, which AuthMiddleware already verified
    the real caller holds before this request reached any MCP tool. Executes through the EXACT
    same resolver a GraphQL caller with the capability would (`Mutation.create_source`), via a
    minimal Info shim wrapping the real `request` — so validation, secret handling, and engine
    provisioning behave identically to that path, not a second reimplementation of it."""
    require_role(role, state)
    if not _role_has_capability(state, role, "source_registration", request=request):
        raise PermissionError(f"role {role!r} does not hold source_registration")
    from provisa.api.admin.schema_common import _rebuild_source_input
    from provisa.api.admin.schema_mutation import Mutation

    try:
        source_input = _rebuild_source_input(dict(source))
    except TypeError as exc:
        raise ValueError(f"malformed source proposal: {exc}") from exc
    if not reason or not reason.strip():
        raise ValueError("reason is required — say why this is being created")

    info = types.SimpleNamespace(context={"request": request})
    # pyright mistypes strawberry.mutation-decorated methods' call signature (confirmed correct at
    # runtime via inspect.signature: (self, info, input) -> MutationResult).
    result = await Mutation().create_source(info, source_input)  # pyright: ignore[reportCallIssue]
    return {"success": result.success, "message": client_value(result.message), "code": result.code}


async def register_table_now(
    state: Any, role: str, table: dict, reason: str, *, request: Any
) -> dict:  # REQ-1799
    """Register a live Table/view directly, bypassing the REQ-434 review queue — only reachable
    after propose_table told the model to ask the user for confirmation first (REQ-1799); see
    create_source_now for the trust model and why the same GraphQL resolver is reused verbatim."""
    require_role(role, state)
    from provisa.api.admin.schema_common import _rebuild_table_input
    from provisa.api.admin.schema_mutation import Mutation

    try:
        table_input = _rebuild_table_input(dict(table))
    except TypeError as exc:
        raise ValueError(f"malformed table proposal: {exc}") from exc
    right = _registering_right(table_input)
    if not _role_has_capability(state, role, right, request=request):
        raise PermissionError(f"role {role!r} does not hold {right}")
    if not reason or not reason.strip():
        raise ValueError("reason is required — say why this is being created")

    info = types.SimpleNamespace(context={"request": request})
    # pyright mistypes strawberry.mutation-decorated methods' call signature — see create_source_now.
    result = await Mutation().register_table(info, table_input)  # pyright: ignore[reportCallIssue]
    answer = {
        "success": result.success,
        "message": client_value(result.message),
        "code": result.code,
    }
    if result.registered is not None:  # REQ-2282: what its text proposes; it is tagged by no tool
        from provisa.api.admin._text_proposal import registered_proposal

        answer["text_proposal"] = dataclasses.asdict(await registered_proposal(result.registered))
    return answer


async def search_govdata_subjects(state: Any, role: str, query: str) -> list[dict]:  # REQ-1798
    """Match a free-text topic against GovData's (askamerica) real schema/table catalog.

    This org's GovData/Kaggle sources are its subscription sources (REQ-1798) — the chat
    assistant checks these before web_search or propose_source for a topical data request. Scores
    schemas by keyword hits against their real descriptions and table names/descriptions (see
    provisa.govdata.subjects.search_catalog, built from the govdata engine's own schema YAML — not
    a guessed synonym list), and reports whether this tenant is already subscribed to each match's
    subject, so the model can distinguish "already available" from "would need a subscription
    first"."""
    require_role(role, state)
    from provisa.core.models import GovDataSubject
    from provisa.govdata.subjects import search_catalog

    subscribed: set[GovDataSubject] = set()
    for sub in getattr(state.config, "govdata_subscriptions", None) or []:
        subscribed.update(sub.subjects)
    already_all = GovDataSubject.all in subscribed

    results = []
    for hit in search_catalog(query)[:8]:
        subject = GovDataSubject(hit["subject"]) if hit["subject"] else None
        results.append(
            {
                "schema": hit["schema"],
                "subject": hit["subject"],
                "tables": hit["tables"],
                "subscribed": subject is not None and (already_all or subject in subscribed),
            }
        )
    return results


async def search_kaggle_datasets(state: Any, role: str, query: str) -> list[dict]:  # REQ-1798
    """Search Kaggle's public dataset catalog by keyword.

    This org's GovData/Kaggle sources are its subscription sources (REQ-1798) — check this
    (and search_govdata_subjects) before web_search or propose_source for a topical data request.
    The Kaggle API token is the operator setting "Kaggle API token" (``kaggle.api_token``): what
    the operator typed there -- the token, or a ``${secret:NAME}`` reference to a secret they
    created -- resolved by the one resolver (provisa.core.secrets). It is never taken as a tool
    argument (that would put a credential in chat history/logs), and the model neither chooses
    nor asks for a secret name.

    A ``${secret:...}`` reference resolves against whichever org's vault is BOUND to this context
    (provisa.core.secrets_store's ``bound_to_request_org``). The MCP chat request never
    establishes that binding on its own (unlike a GraphQL admin mutation), so this tool binds it
    explicitly."""
    require_role(role, state)
    from provisa.core.secrets_store import bound_to_request_org
    from provisa.kaggle.client import search_datasets

    async with bound_to_request_org():
        token = kaggle_api_token()
    results = await search_datasets(token, query=query)
    return [
        {
            "ref": d.get("ref"),
            "title": d.get("title"),
            "description": d.get("subtitle") or d.get("description", ""),
        }
        for d in results[:10]
    ]
