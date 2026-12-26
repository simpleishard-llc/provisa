# Copyright (c) 2026 Kenneth Stott
# Canary: c52057d7-f5ad-4a87-8ef0-0493ad93e238
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Library page's API (REQ-2185, A TOP-LEVEL LIBRARY; ADD NOW, INDEX IN THE BACKGROUND).

Everyone browses what they may read: the list and a document's detail and citations ask
``glossary_read`` and show only documents in the caller's domains. Changing the library is curated
with the glossary -- term finding adds its documents as proposed -- so it asks the glossary's
curation right, ``glossary_rw`` (REQ-1327: each surface its own right): adding by file or URL,
keeping or discarding a proposed one, changing its domains, refreshing a URL document, uploading a
new version of a file document, removing one and retrying a failed one. A term's panel reads the
documents the term cites, and a curator who may change the term adds and removes them there.

Adding is one step: the document exists at once, and a background job reads and indexes it and then
looks for its terms. Its index status (indexing with progress, ready, failed with the reason) is
a property of the document. A file travels as base64 in a JSON body, as every admin upload does
(import_router.py).

The glossary's in-service terms are embedded as they change (TERMS ARE EMBEDDED AS THEY CHANGE):
every save that brings a term into service, renames it, redefines it or takes it out of service
calls :func:`embed_terms`, which brings the org's term embeddings up to date in the background.
"""

# Requirements: REQ-2185

from __future__ import annotations

import asyncio
import base64
import binascii
from collections.abc import AsyncIterator, Collection, Coroutine
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Query, Request

from provisa.api.admin._secret_hosts import require_saved_for
from provisa.core.secret_hosts import sending_to
from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin.capabilities import (
    acting_role_of_request,
    allowed_domains_for_capability_request,
    allowed_domains_request,
    require_capability_request,
    require_right_in_domains_request,
)
from provisa.api.errors import ApiError
from provisa.core.connection_loop import spawn_background
from provisa.reference_library import (
    citations,
    domain_tables,
    extract,
    folders,
    library,
    readers,
    store,
)
from provisa.reference_library import terms
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

router = APIRouter(prefix="/admin/reference-library", tags=["admin", "reference-library"])


def _pool() -> Database:
    from provisa.api.app import state

    if state.model_db is None:
        raise ApiError(503, "reference_library.database_not_connected", "Database not connected")
    return state.model_db


def _guard(request: Request) -> str:
    require_capability_request(request, Capability.GLOSSARY_RW.value)
    return require_active_org_id(request)


def _read_scope(request: Request) -> frozenset[str] | None:
    """The domains whose documents this caller may read, ``None`` for every domain."""
    require_capability_request(request, Capability.GLOSSARY_READ.value)
    require_active_org_id(request)
    return allowed_domains_request(request)


def _may_read(scope: frozenset[str] | None, domains: Collection[str]) -> bool:
    from provisa.reference_library.retrieve import readable

    return readable(scope, frozenset(domains))


async def _readable_terms(
    conn: Connection, scope: frozenset[str] | None, term_ids: Collection[int]
) -> set[int]:
    """Those of ``term_ids`` a caller reading ``scope`` may read."""
    from provisa.core.glossary import readable_term
    from provisa.core.repositories.glossary import term_domains

    held = await term_domains(conn)
    return {t for t in term_ids if readable_term(scope, frozenset(held.get(t, set())))}


def _org_of(request: Request) -> str:
    return require_active_org_id(request)


def _acting_role(request: Request) -> str:
    return acting_role_of_request(request)


def _launch(work: Coroutine[Any, Any, None]) -> None:
    """Run a document's job on a background worker: it outlives its request
    (provisa.core.connection_loop)."""
    spawn_background(work, name="library-index")


def _refused(exc: library.LibraryRefused) -> ApiError:
    params: dict[str, Any] = {}
    if isinstance(exc, library.AlreadyInLibrary):
        params["document_id"] = exc.document_id
    elif isinstance(exc, folders.CollectionNotFound):
        params["collection"] = exc.collection_id
    elif isinstance(exc, folders.ScanRunning):
        params["title"] = exc.title
    elif isinstance(exc, folders.CollectionInUse):
        params["collection"] = exc.collection_id
        params["names"] = exc.names
    elif isinstance(exc, library.SourceChanged):
        params["address"] = exc.address
    elif isinstance(exc, library.NotEditable):
        params["reason"] = str(exc)
    return ApiError(exc.status, exc.code, str(exc), **params)


async def _embedder() -> library.Embedder:
    from provisa.api.app import state
    from provisa.reference_library.retrieve import org_embedder

    try:
        return await org_embedder(state)
    except ValueError as exc:
        raise ApiError(409, "reference_library.no_vector_model", str(exc)) from None


async def _current_model() -> str | None:
    """The org's vector model; None when the org has none enabled (nothing is then compared)."""
    try:
        return (await _embedder()).model
    except ApiError as exc:
        if exc.code == "reference_library.no_vector_model":
            return None
        raise


def _iso(value: Any) -> str | None:
    return None if value is None else value.isoformat()


def _document(d: store.DocumentRow) -> dict[str, Any]:
    return {
        "index_status": d.index_status,
        "index_error": d.index_error,
        "index_step": d.index_step,
        "index_done": d.index_done,
        "index_total": d.index_total,
        "terms_note": d.terms_note,
        "id": d.id,
        "title": d.title,
        "source_kind": d.source_kind,
        "source": d.source,
        "media_type": d.media_type,
        "status": d.status,
        "domains": list(d.domains),
        "passages": d.passages,
        "added_by": d.added_by,
        "added_at": _iso(d.added_at),
        "refreshed_at": _iso(d.refreshed_at),
        "replaced_at": _iso(d.replaced_at),
        "collection_id": d.collection_id,
        "member_path": d.member_path,
        "authored": d.authored,
    }


async def _domains(conn: Connection, raw: Any) -> list[str]:
    from provisa.core.repositories import domain as domain_repo

    known = {d["id"] for d in await domain_repo.list_all(conn)}
    return library.check_domains(raw, known)


#: REQ-2282: a document's change writes the documents and sections tables of each domain it
#: relates to, so it needs the table registration right there.
_WRITE_RIGHT = Capability.TABLE_REGISTRATION.value


def _require_writes(request: Request, domains: Collection[str]) -> None:
    """REQ-2282: refuse a change to a document unless the caller holds the table registration
    right in each domain it writes, naming the first domain it does not (a whole-org document
    writes every domain). A person without it relates a document there by a request to that
    domain's stewards."""
    require_right_in_domains_request(request, _WRITE_RIGHT, domains)


async def _held_domains(conn: Connection, document_id: int) -> set[str]:
    """The document's domains now; refused naming it when there is no such document."""
    if await store.document(conn, document_id) is None:
        raise library.DocumentNotFound(document_id)
    return await domain_tables.document_domains(conn, document_id)


#: REQ-2282: the request a person raises for a document's new domain set where they lack the
#: table registration right in a domain added or removed; the org admins decide it
#: (request_queue.DECIDING_RIGHT), and its approval applies the edit to the same document.
DOMAINS_REQUEST = "document_domains"


@router.post("/documents/{document_id}/domain-request")
async def request_domains(document_id: int, body: dict, request: Request) -> dict:
    """REQ-2282: ask the org admins to set the document's domains to ``domains``: an ordinary
    request (request_queue), whose approval applies the edit keeping the document's id,
    citations, tags and groundings."""
    from provisa.api.admin.request_queue import raise_request
    from provisa.api.app import state

    _guard(request)
    try:
        async with _pool().acquire() as conn:
            before = await _held_domains(conn, document_id)
            after = await _domains(conn, body.get("domains"))
            if set(after) == before:
                raise library.LibraryRefused("the document already has these domains")
            rid = await raise_request(
                conn,
                DOMAINS_REQUEST,
                {"document_id": document_id, "domains": after, "before": sorted(before)},
                _user_id(request),
                state=state,
            )
    except library.LibraryRefused as exc:
        raise _refused(exc) from None
    return {"id": rid, "status": "pending"}


async def carry_out_domains_request(payload: dict) -> Any:
    """REQ-2282: apply an approved ``document_domains`` request: the document keeps its id and
    takes the domains the request names, and its rows in its domains' tables are refreshed."""
    from provisa.api.admin.types import MutationResult

    document_id = int(payload["document_id"])
    try:
        async with _pool().acquire() as conn:
            before = await _held_domains(conn, document_id)
            async with conn.transaction():
                await library.set_domains(
                    conn, document_id, await _domains(conn, payload["domains"])
                )
    except library.LibraryRefused as exc:
        return MutationResult(success=False, message=str(exc), code=exc.code)
    await domain_tables.refresh_document(document_id, before)
    return MutationResult(
        success=True,
        message=f"document {document_id}'s domains set",
        code="reference_library.domains_set",
        params={"document": str(document_id)},
    )


@router.get("/writable-domains")
async def writable_domains(request: Request) -> dict:
    """REQ-2282: the domains the caller may relate a document to -- those where it holds the
    table registration right -- which the library's domain picker offers; ``whole_org`` when the
    right reaches every domain, so a whole-org document is offered too."""
    from provisa.api.admin.capabilities import has_capability_request
    from provisa.core.repositories import domain as domain_repo

    _guard(request)
    if not has_capability_request(request, _WRITE_RIGHT):
        return {"domains": [], "whole_org": False}
    async with _pool().acquire() as conn:
        known = sorted(d["id"] for d in await domain_repo.list_all(conn))
    allowed = allowed_domains_for_capability_request(request, _WRITE_RIGHT)
    if allowed is None:
        return {"domains": known, "whole_org": True}
    return {"domains": [d for d in known if d in allowed], "whole_org": False}


def _file(body: dict) -> library.Content:
    encoded = body.get("content_b64")
    if not isinstance(encoded, str) or not encoded:
        raise library.LibraryRefused("a file document's content is sent as content_b64")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise library.LibraryRefused("content_b64 is not base64") from None
    return library.file_content(body.get("file_name"), data)


def _user_id(request: Request) -> str | None:
    identity = getattr(request.state, "identity", None)
    return getattr(identity, "user_id", None) if identity is not None else None


@router.get("/documents")
async def list_documents(request: Request) -> dict:
    scope = _read_scope(request)
    async with _pool().acquire() as conn:
        return {
            "documents": [
                _document(d) for d in await store.documents(conn) if _may_read(scope, d.domains)
            ],
        }


async def _read_document(
    conn: Connection, document_id: int, scope: frozenset[str] | None
) -> store.DocumentRow:
    """The document, if this caller may read it: one they may not is one that is not there."""
    found = await store.document(conn, document_id)
    if found is None or not _may_read(scope, found.domains):
        raise _refused(library.DocumentNotFound(document_id))
    return found


async def _mount_file(
    conn: Connection, found: store.DocumentRow, org_id: str | None
) -> tuple[readers.Mount, str]:
    """REQ-2185 (amended 2026-12-19): the folder a document's Markdown file is edited on, and its
    path there; refused naming why for a document that is not one (library.NotEditable)."""
    path = library.require_mount_markdown(found)
    assert found.collection_id is not None
    held = await folders.collection(conn, found.collection_id)
    if held.source_kind != folders.FOLDER:
        raise library.NotEditable(
            f"{held.title!r} is a GitHub repository, read through GitHub's API: its files are "
            f"not written back"
        )
    return await _folder(conn, held, org_id), path


#: What keeps a mount's file from being written back, said as its read-only reason: a refusal
#: of the library or of the reader (both ValueErrors), a folder's source or sign-in that cannot be
#: opened (ValueError), the egress rule or the org's folder (PermissionError).
_UNWRITABLE = (ValueError, PermissionError)


async def _read_only_reason(
    conn: Connection, found: store.DocumentRow, org_id: str | None
) -> str | None:
    """Why the document's text is not edited in its editor, or None when it is (REQ-2185): a
    written document is; a folder's Markdown file is where its mount is written to."""
    if found.authored:
        return None
    try:
        mount, path = await _mount_file(conn, found, org_id)
    except _UNWRITABLE as exc:
        return str(exc)
    return await asyncio.to_thread(mount.read_only_reason, path)  # a drive asks its API


@router.get("/documents/{document_id}")
async def get_document(document_id: int, request: Request) -> dict:
    scope = _read_scope(request)
    org_id = _org_of(request)
    async with _pool().acquire() as conn:
        found = await _read_document(conn, document_id, scope)
        passages = await store.passages(conn, document_id)
        # REQ-2185 (amended 2026-12-18): a written document's Markdown, for its editor.
        markdown = await store.markdown(conn, document_id) if found.authored else None
        reason = await _read_only_reason(conn, found, org_id)
        reading = await store.reading(conn, document_id)
    return {
        **_document(found),
        "markdown": markdown,
        # REQ-2389 (amended 2026-12-19): how a PDF's structure was read.
        "reading": _reading(reading),
        # REQ-2185 (amended 2026-12-19): whether its editor saves it, and why not.
        "editable": reason is None,
        "read_only_reason": reason,
        "passage_list": [
            {
                "ordinal": p.ordinal,
                "section": p.section,
                "heading_path": p.heading_path,
                "page": p.page,
                "parent": p.parent_ordinal,
                "continues": p.continues,
                "text": p.text,
            }
            for p in passages
        ],
    }


@router.get("/documents/{document_id}/cited-by")
async def cited_by(
    document_id: int,
    request: Request,
    section_heading: str | None = None,
    section_page: int | None = None,
) -> dict:
    """What cites the document, among what the caller may read: each citation with its state, a
    quote the document no longer holds flagged as drifted. REQ-2208: and the tags whose definition
    cites it and the tag assignments that cite it, each citation current, drifted or broken; with
    ``section_heading`` or ``section_page``, only what cites that section of it."""
    scope = _read_scope(request)
    async with _pool().acquire() as conn:
        await _read_document(conn, document_id, scope)
        citing = await terms.cited_by(conn, document_id)
        readable = await _readable_terms(conn, scope, {c.term_id for c in citing})
        by_tags = await _cited_by_tags(conn, request, document_id, section_heading, section_page)
    shown = [c for c in citing if c.term_id in readable]
    return {
        "terms": [asdict(c) for c in shown],
        "drifted": sum(c.state == terms.DRIFTED for c in shown),
        **by_tags,
    }


@router.get("/documents/{document_id}/terms")
async def document_terms(document_id: int, request: Request) -> dict:
    """What came of the document's last search for terms (REQ-2185, amended 2026-12-24): looking,
    found and how many wait for review, or why it failed or was not run; and the terms the last
    finished search found, each with its state. Only the scans, and only the ontology terms, the
    caller may read."""
    from provisa.api.engine_error_names import client_value
    from provisa.core.glossary import readable_term
    from provisa.term_finding import queue

    scope = _read_scope(request)
    async with _pool().acquire() as conn:
        found = await _read_document(conn, document_id, scope)
        scans = [
            s
            for s in await queue.scans(conn, document_id=document_id)
            if readable_term(scope, frozenset(s.domains))
        ]
        finished = next((s for s in scans if s.status == queue.DONE), None)
        drafts = [] if finished is None else await queue.drafts(conn, finished.id)
        named = {t for t in map(queue.term_of, drafts) if t is not None}
        names = await queue.term_names(conn, await _readable_terms(conn, scope, named))
    came = queue.outcome(found.terms_note, scans[0] if scans else None, drafts, names)
    return {**asdict(came), "reason": client_value(came.reason)}


def _citation(c: citations.Citation) -> dict:
    return {
        "section_heading": c.section_heading,
        "heading_path": c.heading_path,
        "section_page": c.section_page,
        "text_sha256": c.text_sha256,
        "cited_by": c.cited_by,
        "cited_at": c.cited_at.isoformat(),
        "state": c.state,
        "needs_review": c.needs_review,
    }


async def _cited_by_tags(
    conn: Connection,
    request: Request,
    document_id: int,
    section_heading: str | None,
    section_page: int | None,
) -> dict:  # REQ-2208
    """The tags whose definition cites the document (or the section), and the tag assignments
    citing it that the caller may read, through the tag assignments' one read gate."""
    from provisa.api.admin.schema_query import readable_tag_assignments
    from provisa.core.repositories import tag as tag_repo

    found = await citations.citing(conn, document_id, section_heading, section_page)
    by_assignment = {
        (c.tag_id, c.object_key) for c in found if c.citer_kind == citations.TAG_ASSIGNMENT
    }
    held = [
        *await tag_repo.list_assignments(conn),
        *await tag_repo.list_library_assignments(conn),
    ]
    rows = [r for r in held if (r["base_tag_id"], r["object_key"]) in by_assignment]
    if rows:
        rows = await readable_tag_assignments(request, conn, rows)
    names = await _object_names(conn, rows)
    assignments = []
    for r in rows:
        for c in found:
            if (c.citer_kind, c.tag_id, c.object_key) == (
                citations.TAG_ASSIGNMENT,
                r["base_tag_id"],
                r["object_key"],
            ):
                assignments.append(
                    {
                        "tag_id": r["tag_id"],
                        "object_type": r["object_type"],
                        "object_key": r["object_key"],
                        "object_name": names[r["object_key"]],
                        # A row rule as a configuration names it (RowRuleRef): its role and its
                        # target; None on every other object.
                        "rls_rule": r["rls_rule"],
                        **_citation(c),
                    }
                )
    return {
        "tags": [
            {"tag_id": c.tag_id, **_citation(c)} for c in found if c.citer_kind == citations.TAG
        ],
        "tag_assignments": assignments,
    }


async def _object_names(conn: Connection, rows: list[dict]) -> dict[str, str]:  # REQ-2208
    """Each tagged object of ``rows`` by the name a user knows it by, keyed by its object key: a
    table as a statement names it (its domain's SQL name, then its virtual name), a column as its
    table's name then the column, a document or a section by the document's title (the section's
    heading or page is in its key), a command's output column as the command then the column, a
    term by its name, a row rule by its target (its role is on the answer's ``rls_rule``). Every
    other object's key already carries its name."""
    from sqlalchemy import select

    from provisa.compiler.naming import domain_to_sql_name
    from provisa.core.schema_org import reference_documents, registered_tables

    table_ids = {r["table_id"] for r in rows if r["object_type"] in ("table", "column")}
    document_ids = {r["document_id"] for r in rows if r["object_type"] in ("document", "section")}
    tables = {
        t.id: t
        for t in (
            await conn.execute_core(
                select(
                    registered_tables.c.id,
                    registered_tables.c.domain_id,
                    registered_tables.c.alias,
                    registered_tables.c.table_name,
                ).where(registered_tables.c.id.in_(sorted(table_ids)))
            )
        ).fetchall()
    }
    titles = {
        d.id: d.title
        for d in (
            await conn.execute_core(
                select(reference_documents.c.id, reference_documents.c.title).where(
                    reference_documents.c.id.in_(sorted(document_ids))
                )
            )
        ).fetchall()
    }

    def table_name(table_id: int) -> str:
        t = tables[table_id]
        # A table's virtual name is its alias when set, otherwise its table name (REQ-014).
        return f"{domain_to_sql_name(t.domain_id)}.{t.alias or t.table_name}"

    def rule_target(ref: dict) -> str:
        # A rule's target as RLSRule's description names it: its table, else its domain, its
        # action or its tag (RowRuleRef carries only the ones set).
        return next(ref[k] for k in ("table_id", "domain_id", "action_name", "tag_id") if k in ref)

    def name(r: dict) -> str:
        kind = r["object_type"]
        if kind == "table":
            return table_name(r["table_id"])
        if kind == "column":
            return f"{table_name(r['table_id'])}.{r['column_name']}"
        if kind in ("document", "section"):
            return titles[r["document_id"]]
        if kind == "command_column":  # REQ-1159
            return f"{r['command_name']}.{r['column_name']}"
        if kind == "term":
            return r["term"]
        if kind == "rls_rule":
            return rule_target(r["rls_rule"])
        return r["object_key"].partition(":")[2]

    return {r["object_key"]: name(r) for r in rows}


def reviews_due(cited: dict) -> int:  # REQ-2259, REQ-2208
    """How many review items a document's citations hold (``cited_by``'s answer): each term
    citation whose words the document no longer holds, and each tag or tag assignment citation
    whose section changed or is gone."""
    return int(cited["drifted"]) + sum(
        bool(c["needs_review"]) for c in [*cited["tags"], *cited["tag_assignments"]]
    )


@router.get("/reviews-due")
async def documents_reviews_due(
    request: Request, domains: Annotated[list[str] | None, Query()] = None
) -> dict:  # REQ-2259, REQ-2208
    """Context Health's documents card: each document the caller reads whose citations hold a
    review item (:func:`reviews_due`), with how many, among the citations the caller reads.
    REQ-2259 (amended 2026-12-04): only the documents of the navbar's selected ``domains``, a
    whole-org (``*``) document under every selection. REQ-1387 (amended 2026-12-15): never a
    document of the system domains only (provisa.core.health_scope)."""
    from provisa.api.admin.view_domains import in_view, selection
    from provisa.core.health_scope import health_scope

    scope = _read_scope(request)
    selected = selection(domains)
    async with _pool().acquire() as conn:
        readable = [
            d
            for d in await store.documents(conn)
            if health_scope(d.domains)
            and _may_read(scope, d.domains)
            and in_view(selected, d.domains)
        ]
    due = []
    for d in readable:
        count = reviews_due(await cited_by(d.id, request))
        if count:
            due.append({"id": d.id, "title": d.title, "reviews": count})
    return {"documents": due}


# -- a term's documents -------------------------------------------------------------------------


async def _held_term(conn: Connection, term_id: int, request: Request) -> None:
    """The term, if this caller may read it: one outside their domains is refused, one that is
    not there is not found (the glossary's own gate, glossary_router.get_term)."""
    from provisa.api.admin import glossary_router as glossary
    from provisa.core.repositories import glossary as glossary_repo

    if await glossary_repo.get_term(conn, term_id) is None:
        raise ApiError(404, "glossary.term_not_found", f"term {term_id} not found")
    await glossary._require_term_readable(conn, term_id, request)


async def _curatable_term(conn: Connection, term_id: int, request: Request) -> None:
    """The term, if this caller may change it: the curation right the review queue asks
    (glossary_rw), and the term's own curation gate (glossary_router._curation_refusal)."""
    from provisa.api.admin import glossary_router as glossary

    await _held_term(conn, term_id, request)
    refusal = await glossary._curation_refusal(conn, term_id, request)
    if refusal is not None:
        raise refusal


def _term_citation(c: terms.TermCitation) -> dict:
    return {
        "key": c.key,
        "origin": c.origin,
        "status": c.status,
        "document_id": c.document_id,
        "document_title": c.document_title,
        "section_heading": c.section_heading,
        "heading_path": c.heading_path,
        "section_page": c.section_page,
        "state": c.state,
        "needs_review": c.state != citations.CURRENT,
        "quote": c.quote,
        "ordinal": c.ordinal,
        "draft_id": c.draft_id,
        "cite_key": c.cite_key,
        "cited_by": c.cited_by,
    }


@router.get("/terms/{term_id}/citations")
async def term_citations(term_id: int, request: Request) -> dict:  # REQ-2208, REQ-2179
    """The library documents the term cites, among those the caller may read: the passages its
    accepted drafts were found in, the sections picked for it, and the passages of drafts awaiting
    review that propose merging into it (``proposed``), each with its state. A scan's citation is
    shown only where its scan is readable too, as the review queue shows it."""
    from provisa.core.glossary import readable_term

    scope = _read_scope(request)
    async with _pool().acquire() as conn:
        await _held_term(conn, term_id, request)
        found = await terms.term_citations(conn, term_id)
        readable = {d.id for d in await store.documents(conn) if _may_read(scope, d.domains)}
    shown = [
        c
        for c in found
        if (c.document_id is None or c.document_id in readable)
        and (c.origin != terms.SCAN or readable_term(scope, frozenset(c.domains)))
    ]
    return {"citations": [_term_citation(c) for c in shown]}


def _defining_section(c: citations.Citation) -> dict:
    return {
        "key": citations.citation_key(c),
        "document_id": c.document_id,
        "document_title": c.document_title,
        **_citation(c),
    }


@router.get("/terms/{term_id}/defined")
async def term_defining_sections(term_id: int, request: Request) -> dict:  # REQ-2179, REQ-2208
    """The library sections that define the term, among the documents the caller may read: the
    citations of its Defined tag (amended 2026-12-16), each with its state. A cited document that
    was removed is shown too, its citation broken."""
    from provisa.term_finding import defined

    scope = _read_scope(request)
    async with _pool().acquire() as conn:
        await _held_term(conn, term_id, request)
        found = await defined.defining_sections(conn, term_id)
        readable = {d.id for d in await store.documents(conn) if _may_read(scope, d.domains)}
    shown = [c for c in found if c.document_id is None or c.document_id in readable]
    return {"sections": [_defining_section(c) for c in shown]}


def _place(body: dict) -> citations.Place:
    """The document, and the section of it by heading or by page, a body names."""
    document_id = body.get("document_id")
    heading = body.get("section_heading")
    page = body.get("section_page")
    if not isinstance(document_id, int) or isinstance(document_id, bool):
        raise ApiError(400, citations.CitationRefused.code, "document_id is a document's id")
    if heading is not None and not isinstance(heading, str):
        raise ApiError(400, citations.CitationRefused.code, "section_heading is text")
    if page is not None and (not isinstance(page, int) or isinstance(page, bool)):
        raise ApiError(400, citations.CitationRefused.code, "section_page is a page number")
    if heading is not None and page is not None:
        raise ApiError(
            400,
            citations.CitationRefused.code,
            "a section is named by its heading or, when it has none, by its page",
        )
    return citations.Place(document_id, heading, page)


@router.post("/terms/{term_id}/citations")
async def cite_for_term(term_id: int, body: dict, request: Request) -> dict:  # REQ-2208
    """The term cites a library document, or a section of it, the caller may read; citing it
    again records its text as it reads now, which confirms a drifted citation. Asks the curation
    right of the review queue and the term's own curation gate."""
    scope = _read_scope(request)
    _guard(request)
    place = _place(body)
    try:
        async with _pool().acquire() as conn:
            async with conn.transaction():
                await _curatable_term(conn, term_id, request)
                await _read_document(conn, place.document_id, scope)
                await citations.cite(
                    conn,
                    citations.TERM,
                    None,
                    citations.term_key(term_id),
                    place,
                    _user_id(request),
                )
            found = await terms.term_citations(conn, term_id)
    except library.LibraryRefused as exc:
        raise _refused(exc) from None
    [cited] = [c for c in found if c.origin == terms.PICKED and c.cite_key == place.key()]
    return _term_citation(cited)


@router.delete("/terms/{term_id}/citations")
async def uncite_for_term(  # REQ-2208, REQ-2179
    term_id: int,
    request: Request,
    cite_key: str | None = None,
    draft_id: int | None = None,
    quote: str | None = None,
) -> dict:
    """Take a citation off the term: a picked one by its ``cite_key``, or a scan's by its
    ``draft_id`` and ``quote`` (the passage leaves the term's accepted draft). A draft awaiting
    review is rejected through the review queue, not here."""
    _read_scope(request)
    _guard(request)
    if (cite_key is None) == (draft_id is None) or (draft_id is not None and quote is None):
        raise ApiError(
            400,
            citations.CitationRefused.code,
            "name a picked citation by cite_key, or a scan's by draft_id and quote",
        )
    async with _pool().acquire() as conn:
        async with conn.transaction():
            await _curatable_term(conn, term_id, request)
            if cite_key is not None:
                gone = await citations.uncite_key(
                    conn, citations.TERM, None, citations.term_key(term_id), cite_key
                )
            else:
                assert draft_id is not None and quote is not None
                gone = await terms.drop_passage(conn, term_id, draft_id, quote)
    if not gone:
        raise ApiError(
            404, "reference_library.citation_not_found", f"term {term_id} cites no such place"
        )
    return {"removed": True}


async def run_index(
    pool: Database, document_id: int, org_id: str, role: str, started_by: str | None
) -> None:
    """A document's background job: read it, index it and, once it is ready, look for its terms."""
    from provisa.api.admin import term_finding_router as finding

    document = await library.index_pending(pool, document_id, org_id)
    if document is not None:
        # REQ-2282: its sections are read now, so its domains' tables take its rows.
        async with pool.acquire() as conn:
            held = await domain_tables.document_domains(conn, document_id)
        await domain_tables.refresh_document(document_id, held)
        await finding.find_terms_in(pool, document, role, started_by)


def _launch_id() -> str:
    from provisa.api.admin import term_finding_router as finding

    return finding.this_launch()


@router.post("/documents")
async def add_document(body: dict, request: Request) -> dict:
    """Add a document by ``url``, by ``file_name`` with ``content_b64``, or written here as
    ``markdown`` with its ``title`` (REQ-2185, amended 2026-12-18: kept as its text and read as
    the file ``<title>.md``); an admin's document is kept. It exists at once, indexing; a
    background job reads it and looks for its terms."""
    org_id = _guard(request)
    pool = _pool()
    try:
        given = [k for k in ("url", "content_b64", "markdown") if body.get(k) is not None]
        if len(given) > 1:
            raise library.LibraryRefused(
                "a document is added by a URL, a file or its Markdown, one of them"
            )
        markdown = body.get("markdown")
        async with pool.acquire() as conn:
            domains = await _domains(conn, body.get("domains"))
            _require_writes(request, domains)
            if body.get("url") is not None:
                kind, source, content = store.URL, library.check_url(body["url"]), None
            elif markdown is not None:
                content = library.written_content(
                    library.written_title(body.get("title")), markdown
                )
                kind, source = store.FILE, content.name
            else:
                content = _file(body)
                kind, source = store.FILE, content.name
            document_id = await library.add_pending(
                conn,
                source_kind=kind,
                source=source,
                content=content,
                domains=domains,
                status=store.KEPT,
                added_by=_user_id(request),
                launch=_launch_id(),
                title=body.get("title"),
                markdown=markdown,
            )
            found = await store.document(conn, document_id)
    except library.LibraryRefused as exc:
        raise _refused(exc) from None
    assert found is not None
    _launch(run_index(pool, document_id, org_id, _acting_role(request), _user_id(request)))
    return _document(found)


async def run_find_terms(
    pool: Database, document: store.DocumentRow, role: str, started_by: str | None
) -> None:
    """A written document saved again: look for its terms in its new text, in the background, as
    once an uploaded one is indexed (REQ-2185, amended 2026-12-18)."""
    from provisa.api.admin import term_finding_router as finding

    await finding.find_terms_in(pool, document, role, started_by)


@router.get("/documents/{document_id}/markdown")
async def open_markdown(document_id: int, request: Request) -> dict:
    """The Markdown a document's editor opens (REQ-2185): a written document's text; a folder's
    Markdown file as its mount holds it now, with the ``stamp`` its save is compared with
    (amended 2026-12-19). A document that is not edited here gives its ``reason``."""
    scope = _read_scope(request)
    org_id = _org_of(request)

    def closed(reason: str) -> dict:
        return {"editable": False, "reason": reason, "markdown": None, "stamp": None}

    async with _pool().acquire() as conn:
        found = await _read_document(conn, document_id, scope)
        if found.authored:
            text = await store.markdown(conn, document_id)
            return {"editable": True, "reason": None, "markdown": text, "stamp": None}
        try:
            mount, path = await _mount_file(conn, found, org_id)
        except _UNWRITABLE as exc:
            return closed(str(exc))
    reason = await asyncio.to_thread(mount.read_only_reason, path)  # a drive asks its API
    if reason is not None:
        return closed(reason)
    try:
        opened = await mount.open_file(path)
        text = extract.markdown_text(opened.data, path)
    except (readers.ReadRefused, extract.UnreadableDocument) as exc:
        return closed(str(exc))
    return {"editable": True, "reason": None, "markdown": text, "stamp": opened.stamp}


def _stamp(body: dict) -> str:
    stamp = body.get("stamp")
    if not isinstance(stamp, str) or not stamp:
        raise library.LibraryRefused(
            "a folder's file is saved with the stamp its editor opened it at (GET .../markdown)"
        )
    return stamp


@router.put("/documents/{document_id}/markdown")
async def edit_markdown(document_id: int, body: dict, request: Request) -> dict:
    """Save a document's edited ``markdown``: it is indexed again at once, and its terms are looked
    for in the background (REQ-2185, amended 2026-12-18). A document written in Provisa keeps its
    text; a folder's Markdown file (amended 2026-12-19) is written back to its address through
    its mount's transport, sign-in and egress rule, if the file is still as it was when its editor
    opened it at ``stamp`` -- else the save is refused naming the conflict and nothing is written.
    An uploaded or fetched document is not edited in place."""
    org_id = _guard(request)
    pool = _pool()
    stamp: str | None = None
    try:
        async with pool.acquire() as conn:
            held = await _held_domains(conn, document_id)
            _require_writes(request, held)
            document = await store.document(conn, document_id)
            assert document is not None
            if document.authored:
                await library.rewrite(conn, document_id, body.get("markdown"), model_db=pool)
            else:
                mount, path = await _mount_file(conn, document, org_id)
                edit = await library.prepare_mount_edit(
                    conn, document_id, body.get("markdown"), model_db=pool
                )
                written = await mount.write_back(path, edit.content.data, _stamp(body))
                await library.finish_mount_edit(conn, edit, written.version)
                stamp = written.stamp
            found = await store.document(conn, document_id)
    except library.LibraryRefused as exc:
        raise _refused(exc) from None
    except readers.ReadRefused as exc:
        raise _refused(library.LibraryRefused(str(exc))) from None
    except PermissionError as exc:  # the folder's source refused by the egress rule (_folder)
        raise _refused(library.NotEditable(str(exc))) from None
    assert found is not None
    await domain_tables.refresh_document(document_id, held)  # REQ-2282
    _launch(run_find_terms(pool, found, _acting_role(request), _user_id(request)))
    return {**_document(found), "stamp": stamp}


@router.post("/documents/{document_id}/retry")
async def retry_document(document_id: int, request: Request) -> dict:
    """Run a failed document's job again; a file is read from the bytes held for it."""
    org_id = _guard(request)
    pool = _pool()
    try:
        async with pool.acquire() as conn:
            _require_writes(request, await _held_domains(conn, document_id))
            await library.retry(conn, document_id, _launch_id())
            found = await store.document(conn, document_id)
    except library.LibraryRefused as exc:
        raise _refused(exc) from None
    assert found is not None
    _launch(run_index(pool, document_id, org_id, _acting_role(request), _user_id(request)))
    return _document(found)


def _reading(reading: store.Reading | None) -> dict[str, Any] | None:
    """How a PDF's structure was read (REQ-2389, amended 2026-12-19): ``structure`` (declared,
    numbered, visual, profile or position), its reading profile as kept, with who decided it,
    and whether a steward may correct it (a PDF the rules found no structure in). None for a
    document of any other format."""
    if reading is None or reading.structure is None:
        return None
    return {
        "structure": reading.structure,
        "profile": reading.profile,
        "correctable": reading.lines is not None,
    }


@router.put("/documents/{document_id}/reading-profile")
async def correct_reading_profile(document_id: int, body: dict, request: Request) -> dict:
    """REQ-2389 (amended 2026-12-19): a steward's correction of a PDF's reading profile
    (``profile``: its table of contents' and index's pages and each heading level's style). Its
    sections are found again by it, and it replaces the profile until the file changes."""
    _guard(request)
    by = getattr(getattr(request.state, "identity", None), "user_id", None)
    try:
        async with _pool().acquire() as conn:
            held = await _held_domains(conn, document_id)
            _require_writes(request, held)
            reading = await library.correct_reading(conn, document_id, body.get("profile"), by)
    except library.LibraryRefused as exc:
        raise _refused(exc) from None
    await domain_tables.refresh_document(document_id, held)  # REQ-2282
    return {"reading": _reading(reading)}


@router.patch("/documents/{document_id}")
async def change_document(document_id: int, body: dict, request: Request) -> dict:
    """Change a document's ``title`` or ``domains``, or keep a proposed one (``status: kept``)."""
    _guard(request)
    unknown = sorted(set(body) - {"title", "domains", "status"})
    try:
        if unknown:
            raise library.LibraryRefused(f"a document's {unknown[0]!r} is not changed here")
        if "status" in body and body["status"] != store.KEPT:
            raise library.LibraryRefused(
                "a proposed document is kept here; discarding it removes it"
            )
        async with _pool().acquire() as conn:
            before = await _held_domains(conn, document_id)
            after = set(await _domains(conn, body["domains"])) if "domains" in body else before
            # REQ-2282: moving a document or widening its domains is this edit of its domain
            # set, and needs the right in each domain added or removed, not in one it stays in;
            # changing the document itself (its title, keeping it) needs it in each of its
            # domains.
            changed = before ^ after
            if "title" in body or "status" in body:
                changed |= before
            _require_writes(request, changed)
            async with conn.transaction():
                if "title" in body:
                    await library.rename(conn, document_id, body["title"])
                if "domains" in body:
                    await library.set_domains(
                        conn, document_id, await _domains(conn, body["domains"])
                    )
                if "status" in body:
                    await library.keep(conn, document_id)
            found = await store.document(conn, document_id)
            if found is None:
                raise library.DocumentNotFound(document_id)
    except library.LibraryRefused as exc:
        raise _refused(exc) from None
    await domain_tables.refresh_document(document_id, before)  # REQ-2282
    return _document(found)


@router.post("/documents/{document_id}/refresh")
async def refresh_document(document_id: int, request: Request) -> dict:
    """Fetch a URL document again and replace its content."""
    org_id = _guard(request)
    try:
        pool = _pool()
        async with pool.acquire() as conn:
            held = await _held_domains(conn, document_id)
            _require_writes(request, held)
            await library.refresh(conn, document_id, org_id, model_db=pool)
            found = await store.document(conn, document_id)
    except library.LibraryRefused as exc:
        raise _refused(exc) from None
    assert found is not None
    await domain_tables.refresh_document(document_id, held)  # REQ-2282
    return _document(found)


@router.post("/documents/{document_id}/version")
async def upload_version(document_id: int, body: dict, request: Request) -> dict:
    """Replace a file document's content with an uploaded file (``file_name``, ``content_b64``)."""
    _guard(request)
    try:
        content = _file(body)
        pool = _pool()
        async with pool.acquire() as conn:
            held = await _held_domains(conn, document_id)
            _require_writes(request, held)
            await library.new_version(conn, document_id, content, model_db=pool)
            found = await store.document(conn, document_id)
    except library.LibraryRefused as exc:
        raise _refused(exc) from None
    assert found is not None
    await domain_tables.refresh_document(document_id, held)  # REQ-2282
    return _document(found)


@router.delete("/documents/{document_id}")
async def remove_document(document_id: int, request: Request) -> dict:
    """Remove a document, or discard a proposed one."""
    _guard(request)
    try:
        async with _pool().acquire() as conn:
            held = await _held_domains(conn, document_id)
            _require_writes(request, held)
            await library.remove(conn, document_id)
    except library.LibraryRefused as exc:
        raise _refused(exc) from None
    await domain_tables.refresh_document(document_id, held)  # REQ-2282
    return {"removed": document_id}


async def embed_terms(org_id: str) -> None:
    """Bring the embeddings of ``org_id``'s in-service glossary terms up to date in the background
    of a save (REQ-2185, TERMS ARE EMBEDDED AS THEY CHANGE): a term that entered service or whose
    name or definition changed is embedded by the org's vector model, and a term that left service
    loses its embedding (terms.refresh). Every path that changes a term's service state, name or
    definition calls this, after its save. An org with no vector model schedules nothing. The work
    runs on a background worker (connection_loop.spawn_background), which logs a failure with its
    traceback under its name; the save it follows has already been answered."""
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org(org_id)
    try:
        if await _current_model() is None:
            return
        spawn_background(_embed_terms(_pool()), name=f"glossary term embeddings of {org_id}")
    finally:
        reset_current_org(token)


async def _embed_terms(pool: Database) -> None:
    embedder = await _embedder()
    async with pool.acquire() as conn:
        await terms.refresh(conn, await terms.in_service(conn), embedder)


# -- folders and GitHub repositories (REQ-2389) -------------------------------------------------


def _collection(c: folders.CollectionRow) -> dict[str, Any]:
    return {
        "id": c.id,
        "title": c.title,
        "source_kind": c.source_kind,
        "source_id": c.source_id,
        "root": c.root,
        "ref": c.ref,
        "token": c.token,
        "glob": c.glob,
        "exclude_dirs": list(c.exclude_dirs),
        "domains": list(c.domains),
        "last_commit": c.last_commit,
        "added_by": c.added_by,
        "added_at": _iso(c.added_at),
        "scan_status": c.scan_status,
        "scan_error": c.scan_error,
        "scanned_at": _iso(c.scanned_at),
        "scan_report": c.scan_report,
        "uri": c.uri,
        "depth": c.depth,
        "follow_schemes": list(c.follow_schemes),
        "follow_hosts": list(c.follow_hosts),
        "sign_in": c.sign_in,
        "documents": c.documents,
    }


async def _folder(
    conn: Connection, held: folders.CollectionRow, org_id: str | None
) -> readers.Mount:
    """A folder as it is reached, a crawl whose links are followed by its rule (REQ-2389): a
    files source's folder through the source's path, its secrets resolved and an org token placed
    in the org's folder, held to the org's egress rule, and opened with the source's own sign-in
    (the files source crawler's opener, REQ-2280, REQ-2006); a crawl's URI (amended 2026-12-18)
    the same way with no source, with its own sign-in. A linked file is opened with the same
    sign-in for its own address. The same folder writes a document's Markdown file back
    (readers.Mount, REQ-2185 amended 2026-12-19)."""
    from provisa.core import org_files
    from provisa.core.repositories import source as source_repo
    from provisa.core.secrets import resolve_secrets
    from provisa.file_source.cloud_drive import drive_storage_options
    from provisa.security import sandbox_egress

    if held.uri is not None:
        signs_in: dict[str, Any] = {"id": held.title, **(held.sign_in or {})}
        start = held.uri
        if readers.scheme_of(start) == readers.FILE:
            root = org_files.resolve_path(start.split("://", 1)[1], org_id)
        else:
            sandbox_egress.require_source_allowed({"path": start}, org_id)
            root = start
    else:
        assert held.source_id is not None, "a folder names its files source or its URI"
        source = await source_repo.get(conn, held.source_id)
        if source is None or source["type"] not in ("files", "csv", "parquet"):
            raise library.LibraryRefused(
                f"a folder is read through a files source; the org has no files source "
                f"{held.source_id!r}"
            )
        sandbox_egress.require_source_allowed(source)
        signs_in = dict(source)
        root = readers.folder_root(
            org_files.resolve_path(resolve_secrets(source["path"] or "")), held.root
        )
        start = root if "://" in root else f"{readers.FILE}://{root}"

    def storage(address: str) -> Any:
        return drive_storage_options({**signs_in, "path": address})

    return readers.Mount(
        root,
        storage(root),
        readers.Selection(held.glob, held.exclude_dirs),
        held.follow(start),
        storage,
        org_id,
    )


@asynccontextmanager
async def _reader(
    pool: Database, held: folders.CollectionRow, org_id: str | None
) -> AsyncIterator[readers.Reader]:
    """The folder or repository ``held`` names, open for a scan."""
    if held.source_kind == folders.FOLDER:
        async with pool.acquire() as conn:
            folder = await _folder(conn, held, org_id)
        yield folder
        return
    from provisa.core.secrets import resolve_secrets

    with sending_to("github", url=held.root):  # REQ-2457
        token = None if held.token is None else resolve_secrets(held.token)
    async with readers.github_client(token, org_id) as client:
        yield readers.Repository(
            readers.repository_address(held.root),
            held.ref,
            client,
            readers.Selection(held.glob, held.exclude_dirs),
        )


async def run_scan(
    pool: Database, collection_id: int, org_id: str, role: str, started_by: str | None
) -> None:
    """A folder's or repository's background scan; then its changed documents' rows in their
    domains' tables (REQ-2282) and the terms of each document it added, as an added document's."""
    from provisa.api.admin import term_finding_router as finding

    async with pool.acquire() as conn:
        held = await folders.collection(conn, collection_id)
    try:
        async with _reader(pool, held, org_id) as reader:
            done = await folders.scan(pool, collection_id, reader)
    except (library.LibraryRefused, readers.ReadRefused, PermissionError, ValueError) as exc:
        # The folder could not be opened: its source is gone or refused. Written on it, for a
        # rescan once that is put right.
        async with pool.acquire() as conn:
            await folders.fail(conn, collection_id, str(exc))
        return
    if done is None:
        return
    for document_id in [*done.added, *done.changed]:
        async with pool.acquire() as conn:
            held_domains = await domain_tables.document_domains(conn, document_id)
        await domain_tables.refresh_document(document_id, held_domains)
    for document_id, before in done.retired:
        await domain_tables.refresh_document(document_id, before)
    for document_id in done.added:
        async with pool.acquire() as conn:
            document = await store.document(conn, document_id)
        if document is not None:
            await finding.find_terms_in(pool, document, role, started_by)


@router.get("/collections")
async def list_collections(request: Request) -> dict:
    """The folders and repositories the caller may read, and what a new one is read with when
    its glob and excluded directories are left as they are."""
    scope = _read_scope(request)
    async with _pool().acquire() as conn:
        return {
            "collections": [
                _collection(c)
                for c in await folders.collections(conn)
                if _may_read(scope, c.domains)
            ],
            "defaults": {
                "glob": readers.DEFAULT_GLOB,
                "exclude_dirs": list(readers.DEFAULT_EXCLUDED_DIRS),
            },
        }


async def _read_collection(
    conn: Connection, collection_id: int, scope: frozenset[str] | None
) -> folders.CollectionRow:
    """The collection, if this caller may read it: one they may not is one that is not there."""
    try:
        found = await folders.collection(conn, collection_id)
    except folders.CollectionNotFound as exc:
        raise _refused(exc) from None
    if not _may_read(scope, found.domains):
        raise _refused(folders.CollectionNotFound(collection_id))
    return found


@router.get("/collections/{collection_id}")
async def get_collection(collection_id: int, request: Request) -> dict:
    """A folder or repository with its documents the caller may read."""
    scope = _read_scope(request)
    async with _pool().acquire() as conn:
        found = await _read_collection(conn, collection_id, scope)
        documents = await store.documents(conn, collection_id=collection_id)
    return {
        **_collection(found),
        "document_list": [_document(d) for d in documents if _may_read(scope, d.domains)],
    }


#: What every folder and repository is added with.
_COMMON_FIELDS = frozenset({"kind", "title", "glob", "exclude_dirs", "domains"})
#: What a folder's crawl is added with (REQ-2389): how deep its links are followed, and where.
_CRAWL_FIELDS = frozenset({"depth", "follow_schemes", "follow_hosts"})


async def _new_collection(conn: Connection, body: dict) -> dict[str, Any]:
    """The checked fields of a folder or repository to add."""
    kind = body.get("kind")
    common = {
        "glob": folders.check_glob(body.get("glob")),
        "exclude_dirs": folders.check_exclude_dirs(body.get("exclude_dirs")),
        "domains": await _domains(conn, body.get("domains")),
    }
    given = body.get("title")
    if given is not None and (not isinstance(given, str) or not given.strip()):
        raise library.LibraryRefused("a folder's title is text")
    if kind == folders.FOLDER:
        crawl = {
            "depth": folders.check_depth(body.get("depth")),
            "follow_schemes": folders.check_follow_schemes(body.get("follow_schemes")),
            "follow_hosts": folders.check_follow_hosts(body.get("follow_hosts")),
        }
        if body.get("uri") is not None:
            # REQ-2389 (amended 2026-12-18): a crawl's URI, read with no files source.
            unknown = sorted(set(body) - _COMMON_FIELDS - _CRAWL_FIELDS - {"uri", "sign_in"})
            uri = folders.check_uri(body.get("uri"))
            title = given or uri
            fields = {
                "source_id": None,
                "root": uri,
                "ref": None,
                "token": None,
                "sign_in": folders.check_sign_in(body.get("sign_in")),
                **crawl,
            }
        else:
            unknown = sorted(set(body) - _COMMON_FIELDS - _CRAWL_FIELDS - {"source_id", "root"})
            source_id = body.get("source_id")
            if not isinstance(source_id, str) or not source_id:
                raise library.LibraryRefused(
                    "a folder names the URI it crawls or the files source it is read through"
                )
            root = folders.check_root(body.get("root"))
            title = given or f"{source_id}/{root}".rstrip("/")
            fields = {"source_id": source_id, "root": root, "ref": None, "token": None, **crawl}
    elif kind == folders.GITHUB:
        unknown = sorted(set(body) - _COMMON_FIELDS - {"repository", "ref", "token"})
        address = folders.check_repository(body.get("repository"))
        title = given or f"{address.owner}/{address.name}"
        fields = {
            "source_id": None,
            "root": address.web,
            "ref": folders.check_ref(body.get("ref")),
            "token": folders.check_token(body.get("token")),
        }
    else:
        raise library.LibraryRefused("a collection's kind is folder or github")
    if unknown:
        raise library.LibraryRefused(f"a {kind}'s {unknown[0]!r} is not set here")
    return {"title": title.strip(), "source_kind": kind, **fields, **common}


@router.post("/collections")
async def add_collection(body: dict, request: Request) -> dict:
    """Add a folder (``kind: folder``, a ``uri`` with its ``sign_in``, or a ``source_id`` and its
    ``root``; a ``depth``, ``follow_schemes`` and ``follow_hosts`` for the links followed) or a
    GitHub repository (``kind: github``, ``repository``, ``ref``, ``token``), each with a
    ``glob``, ``exclude_dirs`` and ``domains``. It exists at once, scanning; each file it holds,
    and each document its links reach, becomes a document."""
    org_id = _guard(request)
    pool = _pool()
    try:
        async with pool.acquire() as conn:
            fields = await _new_collection(conn, body)
            _require_writes(request, fields["domains"])
            # REQ-2457: a repository's token, or the sign-in a crawl opens its address with.
            if fields["source_kind"] == folders.GITHUB:
                sent = {"url": fields["root"], "token": fields["token"]}
                await require_saved_for(request, "github", sent)
            elif fields.get("sign_in") is not None:
                await require_saved_for(
                    request, "files", {"path": fields["root"], **fields["sign_in"]}
                )
            collection_id = await folders.add(
                conn, **fields, added_by=_user_id(request), launch=_launch_id()
            )
            found = await folders.collection(conn, collection_id)
    except library.LibraryRefused as exc:
        raise _refused(exc) from None
    _launch(run_scan(pool, collection_id, org_id, _acting_role(request), _user_id(request)))
    return _collection(found)


@router.post("/collections/{collection_id}/rescan")
async def rescan_collection(collection_id: int, request: Request) -> dict:
    """Scan the folder or repository again: new files added, changed ones re-indexed, missing
    ones retired; a repository reads only the files changed since the last commit read."""
    org_id = _guard(request)
    pool = _pool()
    try:
        async with pool.acquire() as conn:
            held = await folders.collection(conn, collection_id)
            _require_writes(request, held.domains)
            await folders.begin_rescan(conn, collection_id, _launch_id())
            found = await folders.collection(conn, collection_id)
    except library.LibraryRefused as exc:
        raise _refused(exc) from None
    _launch(run_scan(pool, collection_id, org_id, _acting_role(request), _user_id(request)))
    return _collection(found)


@router.delete("/collections/{collection_id}")
async def remove_collection(collection_id: int, request: Request) -> dict:
    """Remove the folder or repository and every document of it."""
    _guard(request)
    try:
        async with _pool().acquire() as conn:
            held = await folders.collection(conn, collection_id)
            _require_writes(request, held.domains)
            before = {
                d.id: d.domains for d in await store.documents(conn, collection_id=collection_id)
            }
            await folders.remove(conn, collection_id)
    except library.LibraryRefused as exc:
        raise _refused(exc) from None
    for document_id, domains in before.items():
        await domain_tables.refresh_document(document_id, domains)  # REQ-2282
    return {"removed": collection_id, "documents": sorted(before)}
