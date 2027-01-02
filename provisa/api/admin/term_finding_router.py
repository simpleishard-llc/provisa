# Copyright (c) 2026 Kenneth Stott
# Canary: 5a3f8c21-7b6e-4d09-91a4-e0c2d7b58f16
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Find terms in a document or a registered table: the glossary's API for it (REQ-2179,
REQ-2185, REQ-2202).

A steward picks a reference library document they may read, or gives a new one as a file or an
http(s) URL, which joins the library as a proposed document in the domains the steward is working
in (a document already in the library is not added again: the scan reads the library's copy).
The scan runs in the background with the org's AI model, held to the role's LLM budget, and its
candidates land as drafts in the review queue, where the steward edits, accepts, merges or
rejects each, or accepts several at once. A scan always ends: it finishes, or it stops saying why
-- refused at the start when its model cannot run, failed by a model call that stalls or a budget
that refuses, cancelled by a person, or given up on by :func:`keep` when its server restarted or it
stopped moving. A registered table that holds definitions or documentation is read as the
steward's acting role (term_finding_table.py): a table of terms and their definitions is queued at
once with no model call; a table of text is scanned as a document is. Either is a scan only, and
joins no library. Scanning a document again
is a new scan whose drafts show the candidates the glossary does not hold yet and those that
match or duplicate its terms and synonyms; nothing is re-reviewed automatically.

Curation's rules hold throughout (glossary_router.py): the queue takes ``glossary_rw``; a term is
added only in domains the caller curates; a draft merges only into a term the caller may change.
"""

# Requirements: REQ-2179, REQ-2185, REQ-2201, REQ-2202

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Annotated, Any, cast

from fastapi import APIRouter, Query, Request

from provisa.api.admin import glossary_router as glossary
from provisa.api.admin._guards import require_active_org_id
from provisa.api.errors import ApiError
from provisa.core.connection_loop import spawn_background
from provisa.core.repositories import glossary as glossary_repo
from provisa.llm.client import CALL_TIMEOUT_S
from provisa.reference_library import folders, library, store
from provisa.term_finding import model, queue, review, scan
from provisa.api.engine_error_names import client_value

if TYPE_CHECKING:
    from collections.abc import Coroutine

    from provisa.core.database import Connection, Database
    from provisa.term_finding.model import Held

log = logging.getLogger(__name__)

router = APIRouter(prefix="/admin/glossary/term-finding", tags=["admin", "glossary"])

#: How often scans left behind are looked for, in seconds; the first look is at startup.
KEEP_EVERY_S = 30
#: A running scan that has not moved on for this long has failed: a step is one model call, tried
#: on the model and on its fallback, and each is held to CALL_TIMEOUT_S.
STALLED_AFTER = timedelta(seconds=2 * CALL_TIMEOUT_S + 60)
#: This process, when it is not one of a launch's workers (provisa.core.boot_lock).
_PROCESS = uuid.uuid4().hex

RESTARTED = "the server restarted while the scan was running; scan the document again"
STOPPED = "the server stopped while the scan was running; scan the document again"
STALLED = (
    f"the scan made no progress for {STALLED_AFTER.total_seconds():g} seconds; "
    "scan the document again"
)
INDEX_RESTARTED = "the server restarted while the document was being indexed; retry it"
INDEX_STALLED = f"indexing made no progress for {STALLED_AFTER.total_seconds():g} seconds; retry it"
SCAN_RESTARTED = "the server restarted while the folder was being scanned; rescan it"
SCAN_STALLED = f"the scan made no progress for {STALLED_AFTER.total_seconds():g} seconds; rescan it"


def _pool() -> Database:
    from provisa.api.app import state

    if state.model_db is None:
        raise ApiError(503, "term_finding.database_not_connected", "Database not connected")
    return state.model_db


#: REQ-2253: the navbar filter's selection, as repeated ``domains=`` parameters (as the glossary's
#: AI assistants take it, glossary_router._view_scope). Absent is no selection.
Selected = Annotated[list[str] | None, Query()]


def _readable(scope: frozenset[str] | None, domains: Any) -> bool:
    """May a caller whose domains are ``scope`` (``None`` for unlimited) read what is in ``domains``."""
    from provisa.core.glossary import readable_term

    return readable_term(scope, frozenset(domains))


def _selection(request: Request, selected: list[str] | None) -> frozenset[str] | None:
    """REQ-2253: the domains a scan started with ``selected`` works within -- the caller's
    authority intersected with the selection -- or ``None`` when nothing is selected, which leaves
    the scan as it was: it matches against the whole glossary and reads what authority admits."""
    return None if selected is None else glossary._view_scope(request, selected)


def _outside_selection(what: str) -> ApiError:
    return ApiError(
        403,
        "term_finding.outside_selection",
        f"{what} is outside the domains selected in the domain filter",
    )


def _iso(value: Any) -> str | None:
    return None if value is None else value.isoformat()


def _document(d: store.DocumentRow) -> dict[str, Any]:
    return {
        "id": d.id,
        "title": d.title,
        "source_kind": d.source_kind,
        "source": d.source,
        "status": d.status,
        "domains": list(d.domains),
        "passages": d.passages,
        "added_at": _iso(d.added_at),
        "refreshed_at": _iso(d.refreshed_at),
        "replaced_at": _iso(d.replaced_at),
    }


def _scan(s: queue.ScanRow, counts: dict[str, int] | None = None) -> dict[str, Any]:
    return {
        "id": s.id,
        "document_id": s.document_id,
        "document_title": s.document_title,
        "document_source": s.document_source,
        # REQ-2185: a removed document's citations stay, marked as citing a removed document.
        "document_removed": s.document_id is None and s.source_table is None,
        # REQ-2202: a table's scan names its domain, table, id column and text column.
        "source_table": s.source_table,
        "domains": s.domains,
        "status": s.status,
        "error": client_value(s.error),
        "summary": s.summary,
        "started_by": s.started_by,
        "started_at": _iso(s.started_at),
        "finished_at": _iso(s.finished_at),
        "model": s.model,
        "step": s.step,
        "batch": s.batch,
        "batches": s.batches,
        "budget_limit": s.budget_limit,
        "counts": counts or {},
    }


def _refused(exc: library.LibraryRefused | review.ReviewRefused) -> ApiError:
    if isinstance(exc, library.LibraryRefused):
        params: dict[str, Any] = {}
        if isinstance(exc, library.AlreadyInLibrary):
            params["document_id"] = exc.document_id
        return ApiError(exc.status, exc.code, str(exc), **params)
    code = "term_finding.not_found" if exc.status == 404 else "term_finding.refused"
    return ApiError(exc.status, code, str(exc))


# -- choosing the document ----------------------------------------------------------------------


@router.get("/documents")
async def list_documents(request: Request, domains: Selected = None) -> dict:
    """The library documents the caller may read, proposed and kept, to pick one to scan; with a
    selection, only those of the selected domains (REQ-2253)."""
    glossary._require_glossary_rw(request)
    require_active_org_id(request)
    scope = glossary._view_scope(request, domains)
    async with _pool().acquire() as conn:
        found = await store.documents(conn)
    return {"documents": [_document(d) for d in found if _readable(scope, d.domains)]}


async def _library_domains(conn: Connection, declared: set[str]) -> list[str]:
    """The steward's working domains as a library document's. In a single-domain deployment a
    steward declares none and the document is the whole org's, which is the same thing there."""
    from provisa.core.repositories import domain as domain_repo

    known = {d["id"] for d in await domain_repo.list_all(conn)}
    return library.check_domains(sorted(declared) or [library.WHOLE_ORG], known)


async def _new_document(  # noqa: PLR0913 -- the model database ``conn`` is from, stated
    conn: Connection,
    model_db: Database,
    body: dict,
    domains: list[str],
    org_id: str,
    request: Request,
) -> int:
    """The document ``body`` gives by ``url`` or file, added to the library as proposed -- or the
    library's copy when it is already there. ``conn`` is from ``model_db``."""
    from provisa.api.admin import reference_library_router as library_api

    if body.get("url") is not None:
        url = library.check_url(body["url"])
        existing = await store.find_url(conn, url)
        if existing is not None:
            return existing
        kind, content = store.URL, await library.fetch(url, org_id)
    else:
        kind, content = store.FILE, library_api._file(body)
    try:
        return await library.add(
            conn,
            content,
            source_kind=kind,
            domains=domains,
            status=store.PROPOSED,
            added_by=glossary._caller_id(request),
            model_db=model_db,
        )
    except library.AlreadyInLibrary as exc:
        return exc.document_id


# -- scanning -----------------------------------------------------------------------------------


def this_launch() -> str:
    """The launch a scan starts in: a launch's workers, respawned ones included, share it."""
    from provisa.core.boot_lock import launch_id

    return launch_id() or _PROCESS


async def _model(request: Request) -> Held:
    from provisa.api.admin.capabilities import acting_role_of_request
    from provisa.api.app import state

    return await model.for_role(state, acting_role_of_request(request))


async def _match(
    conn: Connection, candidates: list[scan.Candidate], scope: frozenset[str] | None
) -> None:
    """Mark ``candidates`` with the glossary's terms and synonyms they duplicate or name again --
    with a selection (``scope``), only the terms of the selected domains, so no merge into a term
    outside them is proposed (REQ-2253)."""
    terms = [
        {"id": t["id"], "name": t["name"]}
        for t in await glossary_repo.list_terms(cast("Connection", conn), domains=scope)
    ]
    held = {t["id"] for t in terms}
    edges = await glossary_repo.term_edges(cast("Connection", conn))
    scan.match(
        candidates,
        terms,
        [(f, t) for f, t, rel in edges if rel == review.SYNONYM_OF and f in held and t in held],
    )


async def run_scan(
    pool: Database,
    scan_id: int,
    document_id: int | None,
    title: str,
    call: Held,
    *,
    rows: list[scan.Passage] | None = None,
    scope: frozenset[str] | None = None,
) -> None:
    """Scan the document -- or a table's ``rows``, already read as the steward (REQ-2202) -- and
    queue its candidates; a scan that cannot finish is marked failed,
    naming why. Each step is recorded on the scan's row, and a scan whose row has been ended (a
    person cancelled it, :func:`keep` gave up on it) stops there: the row is what every worker
    reads, and the worker running a scan need not be the one that was asked."""

    async def report(step: str, batch: int, batches: int) -> None:
        async with pool.acquire() as conn:
            moved_on = await queue.record_progress(
                conn,
                scan_id,
                step=step,
                batch=batch,
                batches=batches,
                budget_limit=call.limited_to,
            )
        if not moved_on:
            raise scan.ScanStopped

    try:
        if rows is None:
            async with pool.acquire() as conn:
                stored = await store.passages(conn, cast("int", document_id))
            read = [
                scan.Passage(p.ordinal, p.section, p.page, p.text, heading_path=p.heading_path)
                for p in stored
            ]
            result = await scan.run(title, read, call, report)
        else:
            result = await scan.run(title, rows, call, report, scan.TABLE)
        async with pool.acquire() as conn:
            await _match(conn, result.candidates, scope)
            summary = {
                "passages": result.passages,
                "mentions": result.mentions,
                "candidates": len(result.candidates),
                "calls": result.calls,
                "left_out": result.left_out.as_dict(),
            }
            async with conn.transaction():
                await queue.finish_scan(conn, scan_id, result.candidates, summary)
    except scan.ScanStopped:
        log.info("term-finding scan %s stopped: its row has ended", scan_id)
    except asyncio.CancelledError:  # the process is shutting down (shutdown_background)
        async with pool.acquire() as conn:
            await queue.fail_scan(conn, scan_id, STOPPED)
        raise
    except Exception as exc:  # the scan is marked failed with what stopped it, never left running
        log.exception("term-finding scan %s failed", scan_id)
        reason = str(exc) or type(exc).__name__
        if call.limited_to is not None:
            reason += f" (the role's LLM budget held a call to {call.limited_to} output tokens)"
        async with pool.acquire() as conn:
            await queue.fail_scan(conn, scan_id, reason)


def _launch(work: Coroutine[Any, Any, None]) -> None:
    """Run the scan on a background worker. A request's own loop stops when the request ends and
    cancels what is left on it (provisa.core.connection_loop), and a scan outlives its request."""
    spawn_background(work, name="term-finding-scan")


async def give_up_on_left_behind(pool: Database, launch: str) -> None:
    """Fail the scans no server is running any more: those of an earlier launch, and those that
    have stopped moving (a worker of this launch that died, whatever else nothing here foresaw)."""
    async with pool.acquire() as conn:
        restarted = await queue.fail_left_behind(conn, launch, RESTARTED)
        stalled = await queue.fail_stalled(conn, STALLED_AFTER, STALLED)
        # REQ-2185: a library document's background job is watched the same way.
        await store.fail_indexing_left_behind(conn, launch, INDEX_RESTARTED)
        await store.fail_indexing_stalled(conn, STALLED_AFTER, INDEX_STALLED)
        # REQ-2389: and so is a folder's or a repository's scan.
        await folders.fail_left_behind(conn, launch, SCAN_RESTARTED)
        await folders.fail_stalled(conn, STALLED_AFTER, SCAN_STALLED)
    if restarted or stalled:
        log.warning(
            "term-finding scans given up on: %d left by a restart, %d stalled", restarted, stalled
        )


async def find_terms_in(
    pool: Database, document: store.DocumentRow, role: str, started_by: str | None
) -> None:
    """Look for a newly indexed document's terms (REQ-2185, ADD NOW, INDEX IN THE BACKGROUND): a
    scan like a steward's, in the document's own domains. With no model named for term finding the
    document stays ready, and says why its terms were not looked for."""
    from provisa.api.app import state

    try:
        call = await model.for_role(state, role)
    except model.ModelRefused as exc:
        async with pool.acquire() as conn:
            await store.set_terms_note(conn, document.id, str(exc))
        return
    async with pool.acquire() as conn:
        scan_id = await queue.start_scan(
            conn,
            document_id=document.id,
            document_title=document.title,
            document_source=document.source,
            domains=sorted(document.domains),
            started_by=started_by,
            model=call.name,
            launch=this_launch(),
        )
    await run_scan(pool, scan_id, document.id, document.title, call)


async def _watch_once(state: Any) -> None:
    """One pass over every org environment this worker holds a runtime of and runs the jobs of.
    REQ-2006: the sandbox tier is a launch of its own, so every scan the deployment's API is
    running would be failed here as one a restart left behind."""
    from provisa.core.org_ids import runs_jobs_of
    from provisa.core.request_context import (
        reset_current_env,
        reset_current_org,
        set_current_env,
        set_current_org,
    )

    for runtime in state.org_registry.runtimes():
        if not runs_jobs_of(runtime.org_id):
            continue
        org, env = set_current_org(runtime.org_id), set_current_env(runtime.env)
        try:
            await give_up_on_left_behind(state.model_db, this_launch())
        except Exception:  # noqa: BLE001 -- the watch outlives a failed pass; it says so
            log.exception(
                "term-finding scan watch failed in %s/%s; it runs again",
                runtime.org_id,
                runtime.env,
            )
        finally:
            reset_current_env(env)
            reset_current_org(org)


async def keep(state: Any) -> None:
    """A worker's watch over the scans of every org environment it holds a runtime of. Runs until
    the worker stops, its first pass at startup; any worker's pass may end any scan. A pass is a
    call of its own: the watch holds no runtime while it waits, so a deleted org's is freed."""
    while True:
        await _watch_once(state)
        await asyncio.sleep(KEEP_EVERY_S)


def _no_rows(source: Any, column: str) -> ApiError:
    return ApiError(
        409,
        "term_finding.no_rows",
        f"{source.name} holds no row with text in {column!r} to scan",
        table=source.name,
    )


async def _import_terms(
    request: Request, source: Any, declared: set[str], scope: frozenset[str] | None
) -> dict[str, Any]:
    """Offer a table of terms and their definitions (REQ-2202, explicit): its rows read as the
    steward's acting role, each a term with its definition, matched against the glossary and
    queued for review at once. No model is asked, so none need be set and no budget is spent."""
    from provisa.api.admin import term_finding_table as table
    from provisa.api.admin.capabilities import acting_role_of_request
    from provisa.api.app import state

    candidates = scan.defined(await table.rows(state, source, acting_role_of_request(request)))
    if not candidates:
        raise _no_rows(source, source.term_column)
    async with _pool().acquire() as conn:
        await _match(conn, candidates, scope)
        async with conn.transaction():
            scan_id = await queue.start_scan(
                conn,
                document_id=None,
                document_title=source.name,
                document_source=source.name,
                domains=sorted(declared),
                started_by=glossary._caller_id(request),
                model=None,
                launch=this_launch(),
                source_table=source.as_dict(),
            )
            rows = sum(len(c.passages) for c in candidates)
            summary = {
                "passages": rows,
                "mentions": rows,
                "candidates": len(candidates),
                "calls": 0,
                "left_out": scan.LeftOut().as_dict(),
            }
            await queue.finish_scan(conn, scan_id, candidates, summary)
        done = await queue.scan(conn, scan_id)
        counts = (await queue.draft_counts(conn)).get(scan_id)
    assert done is not None
    return {"scan": _scan(done, counts)}


async def _start_table_scan(
    request: Request, source: Any, declared: set[str], call: Held, scope: frozenset[str] | None
) -> dict[str, Any]:
    """Scan a registered table (REQ-2202, inferred): its rows read as the steward's acting role,
    refused before the scan starts when the role's LLM budget has no room for them."""
    from provisa.api.admin import term_finding_table as table
    from provisa.api.admin.capabilities import acting_role_of_request
    from provisa.api.app import state

    rows = await table.read(state, source, acting_role_of_request(request))
    if not rows:
        raise _no_rows(source, source.text_column)
    try:
        await call.require_room(scan.reading_prompts(source.name, rows, scan.TABLE), source.name)
    except model.OverBudget as exc:
        raise ApiError(409, "term_finding.over_budget", str(exc)) from None
    pool = _pool()
    async with pool.acquire() as conn:
        scan_id = await queue.start_scan(
            conn,
            document_id=None,
            document_title=source.name,
            document_source=source.name,
            domains=sorted(declared),
            started_by=glossary._caller_id(request),
            model=call.name,
            launch=this_launch(),
            source_table=source.as_dict(),
        )
        started = await queue.scan(conn, scan_id)
    _launch(run_scan(pool, scan_id, None, source.name, call, rows=rows, scope=scope))
    assert started is not None
    return {"scan": _scan(started)}


@router.post("/scans")
async def start_scan(request: Request, domains: Selected = None) -> dict:
    """Scan a library document (``document_id``), a new one (``url``, or ``file_name`` with
    ``content_b64``) or a registered table (``table``: its ``domain``, ``table``, ``id_column``
    and ``text_column``), in the steward's working ``domains`` (the body's).

    REQ-2253: started with the filter's selection (the ``domains`` query parameters), the scan
    works only within it: its working domains, its document and its table are the selection's,
    and its candidates are matched only against the selection's terms."""
    glossary._require_glossary_rw(request)
    org_id = require_active_org_id(request)
    body = await request.json()
    given = [k for k in ("document_id", "url", "content_b64", "table") if body.get(k) is not None]
    if len(given) != 1:
        raise ApiError(
            400,
            "term_finding.one_document",
            "a scan reads one source: a library document, a URL, a file or a table",
        )
    declared = glossary._declared_domains(request, body.get("domains"), current=set())
    scope = _selection(request, domains)
    if scope is not None:
        from provisa.core.glossary import ENTERPRISE_DOMAIN

        # The enterprise scope is the org's shared vocabulary, read within every selection as the
        # glossary lists it (glossary_repo.list_terms, readable_term).
        outside = sorted(declared - scope - {ENTERPRISE_DOMAIN})
        if outside:
            raise _outside_selection(f"domain {outside[0]!r}")
    from provisa.api.admin import term_finding_table as table

    source = table.source_of(body["table"]) if given == ["table"] else None
    if source is not None and scope is not None and source.domain not in scope:
        raise _outside_selection(f"table {source.name!r}")
    if isinstance(source, table.TermsSource):
        return await _import_terms(request, source, declared, scope)
    pool = _pool()
    # Before anything is written: a scan that could not run adds no document to the library.
    try:
        call = await _model(request)
    except model.ModelRefused as exc:
        raise ApiError(409, "term_finding.no_model", str(exc)) from None
    if source is not None:
        return await _start_table_scan(request, source, declared, call, scope)
    try:
        async with pool.acquire() as conn:
            if body.get("document_id") is not None:
                document_id = body["document_id"]
                if not isinstance(document_id, int) or isinstance(document_id, bool):
                    raise library.LibraryRefused("document_id is a library document's id")
            else:
                document_id = await _new_document(
                    conn, pool, body, await _library_domains(conn, declared), org_id, request
                )
            document = await store.document(conn, document_id)
            if document is None:
                raise library.DocumentNotFound(document_id)
            if not _readable(glossary._authority(request), document.domains):
                raise ApiError(
                    403,
                    "auth.domain_denied",
                    f"{document.title!r} is in the reference library, outside your domains",
                )
            if scope is not None and not _readable(scope, document.domains):
                raise _outside_selection(repr(document.title))
            library.require_ready(document)
            scan_id = await queue.start_scan(
                conn,
                document_id=document.id,
                document_title=document.title,
                document_source=document.source,
                domains=sorted(declared),
                started_by=glossary._caller_id(request),
                model=call.name,
                launch=this_launch(),
            )
            started = await queue.scan(conn, scan_id)
    except (library.LibraryRefused, review.ReviewRefused) as exc:
        raise _refused(exc) from None
    _launch(run_scan(pool, scan_id, document.id, document.title, call, scope=scope))
    assert started is not None
    return {"scan": _scan(started), "document": _document(document)}


@router.post("/carried-scans")
async def load_carried_scans(request: Request) -> dict:
    """REQ-2201: load the scans the bundle of the demo this server was started as carries, as its
    hosted template loads them (a bundled demo's setup calls this in place of scanning)."""
    glossary._require_glossary_rw(request)
    require_active_org_id(request)
    from provisa.core.demo import started_demo_directory
    from provisa.term_finding.carry import load_bundle_scans

    async with _pool().acquire() as conn, conn.transaction():
        try:
            return {"loaded": await load_bundle_scans(conn, started_demo_directory())}
        except ValueError as exc:
            raise ApiError(409, "term_finding.carried_scans_refused", str(exc)) from exc


@router.get("/scans")
async def list_scans(
    request: Request,
    document_id: Annotated[int | None, Query()] = None,
    domains: Selected = None,
) -> dict:
    """The scans in the caller's domains (of ``document_id``), newest first, each with its
    drafts counted by status; with a selection, only those of the selected domains (REQ-2253)."""
    glossary._require_glossary_rw(request)
    require_active_org_id(request)
    scope = glossary._view_scope(request, domains)
    async with _pool().acquire() as conn:
        found = await queue.scans(conn, document_id=document_id)
        counts = await queue.draft_counts(conn)
    return {"scans": [_scan(s, counts.get(s.id)) for s in found if _readable(scope, s.domains)]}


async def _scan_held(conn: Connection, scan_id: int, request: Request) -> queue.ScanRow:
    found = await queue.scan(conn, scan_id)
    if found is None or not _readable(glossary._authority(request), found.domains):
        raise ApiError(404, "term_finding.not_found", f"there is no scan {scan_id}")
    return found


def _draft_view(d: queue.DraftRow, names: dict[int, str]) -> dict[str, Any]:
    """The draft as the queue shows it. ``names`` are the glossary terms the caller may read; a
    term outside them is shown as outside the caller's domains, never by name (REQ-1591)."""

    def term(term_id: int | None) -> dict[str, Any] | None:
        if term_id is None:
            return None
        if term_id not in names:
            return {"outside_domains": True}
        return {"term_id": term_id, "name": names[term_id]}

    return {
        "id": d.id,
        "scan_id": d.scan_id,
        "name": d.name,
        "category": d.category,
        "sense": d.sense,
        "definition": d.definition,
        "definition_kind": d.definition_kind,
        "proposal": d.proposal,
        "match": term(d.match_term_id),
        "match_kind": d.match_kind,
        "status": d.status,
        "term": term(d.term_id),
        "decided_by": d.decided_by,
        "decided_at": _iso(d.decided_at),
        "passages": d.payload["passages"],
        "variants": d.payload["variants"],
        "conflicts": d.payload["conflicts"],
        "homonyms": d.payload["homonyms"],
        "matches": [{**(term(m["term_id"]) or {}), "via": m["via"]} for m in d.payload["matches"]],
    }


async def _term_names(conn: Connection, request: Request) -> dict[int, str]:
    """The glossary terms the caller may read, by id."""
    return {
        t["id"]: t["name"]
        for t in await glossary_repo.list_terms(
            cast("Connection", conn), domains=glossary._authority(request)
        )
    }


@router.get("/scans/{scan_id}")
async def get_scan(scan_id: int, request: Request) -> dict:
    """The scan and its drafts, each with its source passages, variants, conflicting
    explanations and the glossary terms it matches."""
    glossary._require_glossary_rw(request)
    require_active_org_id(request)
    async with _pool().acquire() as conn:
        found = await _scan_held(conn, scan_id, request)
        drafts = await queue.drafts(conn, scan_id)
        names = await _term_names(conn, request)
        counts = (await queue.draft_counts(conn)).get(scan_id)
    return {"scan": _scan(found, counts), "drafts": [_draft_view(d, names) for d in drafts]}


@router.post("/scans/{scan_id}/cancel")
async def cancel_scan(scan_id: int, request: Request) -> dict:
    """End a running scan now, naming who did. It stops before its next model call; a call under
    way finishes, and is counted against the role's budget, with nothing queued from it."""
    glossary._require_glossary_rw(request)
    require_active_org_id(request)
    async with _pool().acquire() as conn:
        found = await _scan_held(conn, scan_id, request)
        who = glossary._caller_id(request)
        reason = f"cancelled by {who}" if who else "cancelled"
        if not await queue.fail_scan(conn, scan_id, reason):
            raise ApiError(
                409, "term_finding.refused", f"scan {found.id} has already ended: {found.status}"
            )
        ended = await queue.scan(conn, scan_id)
    assert ended is not None
    return {"scan": _scan(ended)}


# -- deciding on drafts -------------------------------------------------------------------------


async def _draft_held(
    conn: Connection, draft_id: int, request: Request
) -> tuple[queue.DraftRow, queue.ScanRow]:
    found = await review.held(conn, draft_id)
    return found, await _scan_held(conn, found.scan_id, request)


async def _require_curatable(conn: Connection, term_ids: Any, request: Request) -> None:
    for term_id in term_ids:
        refusal = await glossary._curation_refusal(cast("Connection", conn), term_id, request)
        if refusal is not None:
            raise refusal


async def _accept(conn: Connection, draft_id: int, request: Request) -> dict[str, Any]:
    found, held_scan = await _draft_held(conn, draft_id, request)
    domains = glossary._declared_domains(request, held_scan.domains, current=set())
    existing = await review.existing_terms(conn, review.kept_synonyms(found), domains)
    await _require_curatable(conn, existing.values(), request)
    term_id = await review.accept(conn, found, domains, glossary._caller_id(request))
    return {"id": draft_id, "status": queue.ACCEPTED, "term_id": term_id}


async def _merge(
    conn: Connection, draft_id: int, request: Request, target: Any, use_definition: Any
) -> dict[str, Any]:
    found, held_scan = await _draft_held(conn, draft_id, request)
    target_id = found.match_term_id if target is None else target
    if not isinstance(target_id, int) or isinstance(target_id, bool):
        raise review.ReviewRefused(
            f"draft {draft_id} ({found.name!r}) matches no glossary term: name the term to "
            "merge it into"
        )
    if not isinstance(use_definition, bool):
        raise review.ReviewRefused("use_definition is true or false")
    term = await glossary_repo.get_term(cast("Connection", conn), target_id)
    if term is None:
        raise review.ReviewRefused(f"the glossary holds no term {target_id}")
    domains = glossary._declared_domains(request, held_scan.domains, current=set())
    existing = await review.existing_terms(conn, review.merge_names(found, term["name"]), domains)
    await _require_curatable(conn, [target_id, *existing.values()], request)
    await review.merge(
        conn,
        found,
        target_id,
        use_definition=use_definition,
        domains=domains,
        by=glossary._caller_id(request),
    )
    return {"id": draft_id, "status": queue.MERGED, "term_id": target_id}


@router.patch("/drafts/{draft_id}")
async def edit_draft(draft_id: int, request: Request) -> dict:
    """Edit a draft's ``name``, ``definition`` or ``synonyms`` before deciding on it."""
    glossary._require_glossary_rw(request)
    require_active_org_id(request)
    body = await request.json()
    try:
        async with _pool().acquire() as conn:
            found, _ = await _draft_held(conn, draft_id, request)
            name, definition, payload = review.edited(found, body)
            await queue.edit(conn, draft_id, name=name, definition=definition, payload=payload)
            changed = await queue.draft(conn, draft_id)
            assert changed is not None
            return _draft_view(changed, await _term_names(conn, request))
    except review.ReviewRefused as exc:
        raise _refused(exc) from None


@router.post("/drafts/{draft_id}/accept")
async def accept_draft(draft_id: int, request: Request) -> dict:
    """Add the draft's term to the glossary, with the synonyms it keeps."""
    glossary._require_glossary_rw(request)
    org_id = require_active_org_id(request)
    try:
        async with _pool().acquire() as conn:
            async with conn.transaction():
                decided = await _accept(conn, draft_id, request)
    except (review.ReviewRefused, ValueError) as exc:
        raise _refused(_review_error(exc)) from None
    await glossary._notify(org_id, "ontology term accepted from a document")
    await glossary.embed_terms(org_id)
    return decided


@router.post("/drafts/{draft_id}/merge")
async def merge_draft(draft_id: int, request: Request) -> dict:
    """Merge the draft into a glossary term: the one it matches, or ``term_id``. Its name and kept
    synonyms become synonyms of the term; ``use_definition`` gives the term its definition."""
    glossary._require_glossary_rw(request)
    org_id = require_active_org_id(request)
    body = await request.json()
    try:
        async with _pool().acquire() as conn:
            async with conn.transaction():
                decided = await _merge(
                    conn,
                    draft_id,
                    request,
                    body.get("term_id"),
                    body.get("use_definition", False),
                )
    except (review.ReviewRefused, ValueError) as exc:
        raise _refused(_review_error(exc)) from None
    await glossary._notify(org_id, "ontology term merged from a document")
    await glossary.embed_terms(org_id)
    return decided


@router.post("/drafts/{draft_id}/reject")
async def reject_draft(draft_id: int, request: Request) -> dict:
    glossary._require_glossary_rw(request)
    require_active_org_id(request)
    try:
        async with _pool().acquire() as conn:
            found, _ = await _draft_held(conn, draft_id, request)
            await review.reject(conn, found, glossary._caller_id(request))
    except review.ReviewRefused as exc:
        raise _refused(exc) from None
    return {"id": draft_id, "status": queue.REJECTED}


def _review_error(exc: Exception) -> review.ReviewRefused:
    """A glossary refusal (provisa.core.repositories.glossary raises ValueError) as the review's."""
    return exc if isinstance(exc, review.ReviewRefused) else review.ReviewRefused(str(exc))


@router.post("/scans/{scan_id}/accept")
async def bulk_accept(scan_id: int, request: Request) -> dict:
    """Decide on several of the scan's drafts at once (``draft_ids``) as each proposes: a new term
    accepted, a match merged into the term it matches. Each is decided on its own; one that is
    refused is named with why, and the others stand."""
    glossary._require_glossary_rw(request)
    org_id = require_active_org_id(request)
    body = await request.json()
    ids = body.get("draft_ids")
    if not isinstance(ids, list) or not all(
        isinstance(i, int) and not isinstance(i, bool) for i in ids
    ):
        raise ApiError(400, "term_finding.refused", "draft_ids is a list of draft ids")
    decided: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    async with _pool().acquire() as conn:
        await _scan_held(conn, scan_id, request)
        for draft_id in ids:
            try:
                async with conn.transaction():
                    found = await review.held(conn, draft_id)
                    if found.scan_id != scan_id:
                        raise review.DraftNotFound(draft_id)
                    if found.proposal == queue.MERGE:
                        decided.append(await _merge(conn, draft_id, request, None, False))
                    else:
                        decided.append(await _accept(conn, draft_id, request))
            except (review.ReviewRefused, ValueError, ApiError) as exc:
                message = exc.detail if isinstance(exc, ApiError) else str(exc)
                refused.append({"id": draft_id, "message": client_value(message)})
    if decided:
        await glossary._notify(org_id, "ontology terms accepted from a document")
        await glossary.embed_terms(org_id)
    return {"decided": decided, "refused": refused}
