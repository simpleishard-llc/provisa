# Copyright (c) 2026 Kenneth Stott
# Canary: 5e9f2a41-7c8d-4b3e-a6f0-2d1c8b4e9a55
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Business-glossary admin surface (REQ-1387): term curation over the derived vocabulary.

Terms themselves are lifecycle-managed by the semantic layer (the table repository
creates/links and removes/deprecates them); this router carries the human curation —
rename, definition, ref moves, experts, abstract terms and their typed edges — and
queues a metadata publish after every mutation because the term graph exports.
"""

# Requirements: REQ-1387, REQ-1590, REQ-1591, REQ-2130

import asyncio
import json
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

from provisa.core.repositories.identity import TableInIdentity
from typing import TYPE_CHECKING, Annotated, Any, cast

from fastapi import APIRouter, Query, Request

from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin._platform_guard import _require_right, is_unsecured_user
from provisa.api.admin.column_rules_router import rebuild_if, term_ref_ruled
from provisa.api.admin.entities_router import _is_steward as _is_entity_steward
from provisa.api.admin.entities_router import _servable as _entity_model_servable
from provisa.api.admin.entities_router import _unservable as _entity_model_unservable
from provisa.api.errors import ApiError
from provisa.compiler.context import ModelNotServable
from provisa.core import relationship_consistency
from provisa.core.glossary import NARROWING_EDGE_TYPES, TERM_EDGE_MEANINGS
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import metric as metric_repo
from provisa.entities.groundings import entity_of_term
from provisa.entities.store import get_entity
from provisa.entities.text.builtin import definition_generated
from provisa.discovery.analyzer import read_answer_list
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from collections.abc import Iterable
    from collections.abc import Set as AbstractSet

    from provisa.api.admin.definition_context import BoundColumn
    from provisa.api.admin.read_rights import DependentsReader
    from provisa.llm.client import Completion
    from datetime import date as _date

    from provisa.core.class_attributes import PropertyClass, RelatedClass
    from provisa.core.database import Connection, Database

# REQ-2253: the navbar filter's selection, as repeated ``domains=`` parameters (see _view_scope).
# Annotated so a handler awaited directly defaults to None, not to the Query marker.
SelectedDomains = Annotated[list[str] | None, Query()]

router = APIRouter(prefix="/admin/glossary", tags=["admin", "glossary"])


async def _pool() -> "Database":
    from provisa.api.app import state

    assert state.model_db is not None
    return state.model_db


async def _notify(org_id: str, reason: str) -> None:
    from provisa.api.metadata_export.publishing import notify_model_changed

    await notify_model_changed(org_id, reason=reason)


async def embed_terms(org_id: str) -> None:
    """After a save that changed a term's service state, name or definition: its embedding is
    brought up to date in the background (REQ-2185, TERMS ARE EMBEDDED AS THEY CHANGE)."""
    from provisa.api.admin.reference_library_router import embed_terms as embed

    await embed(org_id)


def _refuse_status_fields(body: dict) -> None:
    """REQ-2144: a term's status changes only through deprecate, retire and restore, each with
    what it requires (a reason, and a date or a successor)."""
    if "retired" in body or "status" in body:
        raise ApiError(
            400,
            "glossary.status_by_action",
            "a term is retired, deprecated or restored through its own action, with a reason",
        )


def _refuse_abstract(body: dict) -> None:
    """REQ-2141: whether a term is abstract (a Concept) follows from what it grounds."""
    if "is_abstract" in body:
        raise ApiError(
            400,
            "glossary.abstract_is_derived",
            "abstract is derived from grounding: a term with no column refs and no grounded "
            "tables is a Concept",
        )


def _text(raw: Any) -> str:
    if not isinstance(raw, str):
        raise TypeError(f"{raw!r} is not text")
    return raw


def _id(raw: Any) -> int:
    """An id as a number or its digits; ``int`` alone would take ``true`` as 1 and 1.5 as 1."""
    if isinstance(raw, bool) or not isinstance(raw, (int, str)):
        raise TypeError(f"{raw!r} is not an id")
    return int(raw)


def _list_field[T](raw: Any, field: str, of: str, read: Callable[[Any], T]) -> list[T]:
    """The entries of a request field that takes a list, each read by ``read``. An absent or null
    field names nothing; anything else that is not a list of ``of`` is refused by name."""
    if raw is None:
        return []
    refused = ApiError(400, "glossary.invalid", f"{field} must be a list of {of}")
    if not isinstance(raw, list):
        raise refused
    try:
        return [read(entry) for entry in raw]
    except (TypeError, ValueError, KeyError) as exc:
        raise refused from exc


def _confirmed_tag_loss(body: dict) -> list[str]:
    """REQ-2145: the tags a request confirms its move takes off columns."""
    return _list_field(body.get("confirm_tag_loss"), "confirm_tag_loss", "tag ids", _text)


def _require_glossary_read(request: Request) -> None:
    """REQ-1590: may this caller SEE the glossary?

    Its own right, not ``org_settings``: looking a term up to understand a column is not
    administering the org, and gating the surface on org settings shut every non-admin out of
    the vocabulary the model is described in.
    """
    _require_right(request, Capability.GLOSSARY_READ.value)


def _require_glossary_rw(request: Request) -> None:
    """REQ-1590: may this caller CURATE the glossary?

    Rename, definitions, ref moves, edges, experts, and the generation endpoints that persist.
    Granted alongside ``glossary_read`` — the page a curator works in is gated on read.
    """
    _require_right(request, Capability.GLOSSARY_RW.value)


def _holds_glossary_rw(request: Request) -> bool:
    """The non-raising form of :func:`_require_glossary_rw`, for a detail that says whether its
    term may be changed (REQ-1327: edit and delete are offered only where the server accepts them)."""
    from provisa.api.admin._platform_guard import has_right

    return has_right(request, Capability.GLOSSARY_RW.value)


def _authority(request: Request) -> frozenset[str] | None:
    """The domains this caller may reach, ``None`` for unlimited (REQ-1591)."""
    from provisa.api.admin.capabilities import allowed_domains_request

    return allowed_domains_request(request)


def _curate_authority(request: Request) -> frozenset[str] | None:
    """The domains this caller may CURATE in — where a role of theirs carries ``glossary_rw``.

    REQ-1592: narrower than :func:`_authority`, which unions domain_access over every role the
    caller holds regardless of which right came from where. Curation is the act being authorized,
    so it is curation's own scope that bounds it; otherwise a read-only role scoped to finance
    lends its domain to a ``glossary_rw`` role scoped to sales.
    """
    from provisa.api.admin.capabilities import allowed_domains_for_capability_request

    return allowed_domains_for_capability_request(request, Capability.GLOSSARY_RW.value)


def _is_org_curator(request: Request) -> bool:
    """Whether this caller holds ``org_glossary_rw`` — the override (REQ-1592).

    It is asked rather than required, because it does not admit anyone to the surface: it is what
    lets a curator past the two rules that would otherwise strand a term — the enterprise ``*``
    scope, which belongs to no domain, and a term whose authors have all departed.
    """
    from provisa.api.admin.capabilities import has_capability_request

    return has_capability_request(request, Capability.ORG_GLOSSARY_RW.value)


def _caller_id(request: Request) -> str | None:
    """The acting user id, or ``None`` when no authenticated identity resolved (dev / no-auth)."""
    identity = getattr(request.state, "identity", None)
    user_id = getattr(identity, "user_id", None)
    return None if user_id is None or is_unsecured_user(user_id) else str(user_id)


def _view_scope(request: Request, selected: "list[str] | None") -> frozenset[str] | None:
    """The caller's authority INTERSECTED with the domains the navbar filter has selected.

    REQ-1591: the filter is a view preference and never widens authority, so a selection is
    intersected in, and an unlimited role narrowed by a selection sees only the selection. An
    absent parameter leaves authority alone — the UI sends none when every domain is checked.

    Repeated ``domains=`` parameters rather than one comma-joined string, because the no-domain
    domain's id IS the empty string (``schema.sql`` seeds it): joined, a selection of it and an
    empty selection are the same text, and the filter would silently mean the opposite of what
    was clicked.
    """
    allowed = _authority(request)
    if selected is None:
        return allowed
    chosen = frozenset(selected)
    return chosen if allowed is None else chosen & allowed


def _require_domain(request: Request, domain_id: str) -> None:
    """Refuse a TABLE's domain the caller may not act in (REQ-1591).

    Routed through :func:`_authority` rather than calling ``require_domain_request`` directly so
    this router asks its domain question in exactly one place — the table gate and the term gate
    then cannot disagree about who the caller is.
    """
    allowed = _authority(request)
    if allowed is not None and domain_id not in allowed:
        raise ApiError(403, "auth.domain_denied", f"No access to domain {domain_id!r}")


async def _require_term_readable(conn: "Connection", term_id: int, request: Request) -> None:
    """Refuse a term the caller's domains do not reach — ANY of its domains suffices (REQ-1591).

    A term is prose about a concept, so a term spanning two domains is readable by either domain's
    people; and an enterprise-wide term (``*``) is the org's shared vocabulary and is readable by
    every holder of ``glossary_read`` (REQ-1592). Curating is a stricter question, asked separately
    by :func:`_require_term_curatable`.
    """
    from provisa.core.glossary import readable_term

    allowed = _authority(request)
    if allowed is None:
        return
    scope = (await glossary_repo.term_domains(conn)).get(term_id, set())
    if not readable_term(allowed, scope):
        raise ApiError(403, "auth.domain_denied", f"term {term_id} is outside your domains")


async def _require_term_curatable(conn: "Connection", term_id: int, request: Request) -> None:
    """Refuse a term this caller may not change (:func:`_curation_refusal`)."""
    refusal = await _curation_refusal(conn, term_id, request)
    if refusal is not None:
        raise refusal


async def _curation_refusal(
    conn: "Connection",
    term_id: int,
    request: Request,
    *,
    unscoped_as: "AbstractSet[str]" = frozenset(),
) -> ApiError | None:
    """May this caller CHANGE this term? (REQ-1592) The refusal when not, else ``None``.

    Three ways in, in this order:

    1. ``org_glossary_rw`` — the org's glossary owner, past every rule below.
    2. The caller is one of the term's AUTHORS. Claiming authorship is claiming the definition,
       so an author keeps their term wherever it is scoped.
    3. The term is UNCLAIMED (no authors), is not enterprise-wide, and one of the caller's
       ``glossary_rw`` domains is among its domains.

    Rule 3 is the old REQ-1591 gate, now bounded twice over. It stops at ``*`` because an
    enterprise-wide term belongs to no domain in particular, and the ANY rule would otherwise hand
    the org's shared vocabulary to whoever holds the narrowest domain it touches — declaring a term
    broadly would make it LEAST protected, which inverts the intent. And it stops at authorship
    because once someone has put their name to a definition, editing it over their head is an act
    for the glossary's owner, not for a passer-by who happens to share a domain.

    A term whose authors have all left the org is frozen to everyone but ``org_glossary_rw``. That
    is the intended cost of rule 2 and the reason the override exists.

    ``unscoped_as`` is the scope a term of no domain is judged by: the one it had before the act
    being asked about took its last.
    """
    from provisa.core.glossary import ENTERPRISE_DOMAIN, within_domains

    if _is_org_curator(request):
        return None
    authors = await glossary_repo.term_authors(conn, term_id)
    if authors:
        caller = _caller_id(request)
        if caller is not None and caller in authors:
            return None
        return ApiError(
            403,
            "glossary.term_claimed",
            f"term {term_id} is authored by {', '.join(sorted(authors))}",
        )
    scope = (await glossary_repo.term_domains(conn)).get(term_id, set()) or unscoped_as
    if ENTERPRISE_DOMAIN in scope:
        return ApiError(
            403,
            "auth.domain_denied",
            f"term {term_id} is enterprise-wide; org_glossary_rw is required to change it",
        )
    allowed = _curate_authority(request)
    if not within_domains(allowed, scope):
        return ApiError(403, "auth.domain_denied", f"term {term_id} is outside your domains")
    return None


def _declared_domains(request: Request, raw: "Any", *, current: "set[str]") -> set[str]:
    """Validate the domains an abstract term is being declared in (REQ-1591, REQ-1592).

    An abstract term holds no refs, so nothing derives its scope and the declaration is the whole
    answer. In multi-domain mode at least one is required — an unscoped term is reachable by every
    glossary-rights holder, which would otherwise be a way to mint a term outside the gate. In
    single-domain mode a domain gates nothing and the empty declaration is the correct one.

    REQ-1592 adds the enterprise scope and tightens who may name a domain:

    * ``*`` is EXCLUSIVE. ``["*", "sales"]`` is a contradiction — enterprise-wide and also sales —
      and is refused rather than silently reduced to one of the two readings.
    * Declaring ``*``, or taking it away, takes ``org_glossary_rw``. Both directions, because the
      protection is worth nothing if any curator can lift it by rescoping the term into their own
      domain first and editing it afterwards.
    * Every ordinary domain named must be one the caller holds ``glossary_rw`` in, not merely one
      some role of theirs can reach. Declaring a term into a domain you cannot curate is how a
      member would widen their own scope by hand.

    ``current`` is the term's existing declared scope — empty for a create.

    ``raw`` is a value straight out of the request's JSON body, hence ``Any``: its type is what
    the client sent, which is exactly what this function exists to check.
    """
    from provisa.core import domain_policy
    from provisa.core.glossary import ENTERPRISE_DOMAIN

    declared = set(_list_field(raw, "domains", "domain ids", _text))
    if ENTERPRISE_DOMAIN in declared and len(declared) > 1:
        raise ApiError(
            400,
            "glossary.invalid",
            f"{ENTERPRISE_DOMAIN!r} is the whole org and cannot be combined with a domain",
        )
    crossing_enterprise = (ENTERPRISE_DOMAIN in declared) != (ENTERPRISE_DOMAIN in current)
    if crossing_enterprise and not _is_org_curator(request):
        raise ApiError(
            403,
            "auth.missing_capability",
            "org_glossary_rw is required to make a term enterprise-wide or to narrow one",
        )
    if domain_policy.single_domain():
        return declared
    if not declared:
        raise ApiError(400, "glossary.invalid", "at least one domain is required")
    if ENTERPRISE_DOMAIN in declared or _is_org_curator(request):
        # REQ-1592: the override is org-wide, so it covers WHERE a term may be placed as well as
        # WHICH terms may be changed. Without this the org's glossary owner could take a term out
        # of enterprise scope but not put it anywhere — the one move the override exists to allow.
        return declared
    allowed = _curate_authority(request)
    if allowed is not None:
        outside = sorted(declared - allowed)
        if outside:
            raise ApiError(403, "auth.domain_denied", f"No access to domain {outside[0]!r}")
    return declared


@router.get("/terms")
async def list_terms(
    request: Request,
    q: str | None = None,
    include_deprecated: bool = True,
    domains: "list[str] | None" = Query(None),
) -> list[dict]:
    _require_glossary_read(request)
    require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        terms = await glossary_repo.list_terms(
            _conn,
            q=q,
            include_deprecated=include_deprecated,
            domains=_view_scope(request, domains),
        )
        served = await counted_as_served(_conn, request, terms)
        return [_with_class_refusal(t) for t in await _with_list_columns(_conn, request, served)]


async def _with_list_columns(conn: "Connection", request: Any, terms: list[dict]) -> list[dict]:
    """REQ-2277 (amended 2026-12-23): ``terms`` with what the Ontology page's list shows of each
    beside its own fields, read in the list's one request: ``grounded_to``, the first table or
    column it is grounded to that its caller is served (REQ-2152; null when there is none), and
    ``relationships``, how many it is on."""
    from provisa.api.admin.read_rights import reader_for_request

    reader = reader_for_request(request)
    grounded_to: dict[int, dict] = {}
    for binding in await glossary_repo.named_bindings(conn):
        term_id = binding.pop("term_id")
        if term_id not in grounded_to and reader.column(
            binding["table_id"], binding["column_name"]
        ):
            grounded_to[term_id] = binding
    relationships = await glossary_repo.relationship_counts(conn)
    return [
        t
        | {
            "grounded_to": grounded_to.get(t["id"]),
            "relationships": relationships.get(t["id"], 0),
        }
        for t in terms
    ]


async def counted_as_served(conn: "Connection", request: Any, terms: list[dict]) -> list[dict]:
    """``terms`` with their counts of the columns and tables the caller is served (REQ-2152)."""
    from provisa.api.admin.read_rights import reader_for_request

    reader = reader_for_request(request)
    refs: dict[int, int] = {}
    grounded: dict[int, int] = {}
    for term_id, table_id, column in await glossary_repo.bindings(conn):
        if reader.column(table_id, column):
            counted = refs if column is not None else grounded
            counted[term_id] = counted.get(term_id, 0) + 1
    return [
        {**t, "ref_count": refs.get(t["id"], 0), "table_count": grounded.get(t["id"], 0)}
        for t in terms
    ]


def _with_class_refusal(term: dict) -> dict:
    """REQ-2163: why the last build could not offer the term's Class table, when it could not."""
    from provisa.api.app import state

    return term | {"class_refused": state.refused_classes.get(term["id"])}


@router.get("/terms/{term_id}")
async def get_term(request: Request, term_id: int) -> dict:
    from provisa.api.admin.read_rights import reader_for_request

    _require_glossary_read(request)
    require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        # REQ-2281 rule 2: the term edge list shows what the table relationships' kinds propose,
        # current with the model, for a steward to confirm.
        await glossary_repo.propose_term_edges(_conn)
        # REQ-2281 rule 8: the uncovered counts beside it, read after the proposals are written.
        model = await relationship_consistency.load_model(_conn)
        names = await relationship_consistency.term_names(_conn)
        term = await glossary_repo.get_term(_conn, term_id)
        if term is None:
            raise ApiError(404, "glossary.term_not_found", f"term {term_id} not found")
        await _require_term_readable(_conn, term_id, request)
        # REQ-2281 (THE TABLES SAY HOW THEY CONNECT): what its tables' relationships say.
        table_relationships = await glossary_repo.table_relationships(_conn, term_id)
        scopes = await glossary_repo.term_domains(_conn)
        # REQ-1327: whether every curation route would accept this caller on this term, so the UI
        # offers edit and delete only where they would succeed.
        term["curatable"] = (
            _holds_glossary_rw(request) and await _curation_refusal(_conn, term_id, request) is None
        )
        # REQ-2281 (amended 2026-12-01): the entity the term is (Open entity), and whether the
        # caller may make it one (Make an entity: table registration in the Entities domain).
        term["entity"] = await entity_of_term(_conn, term_id)
        # REQ-2282 (amended 2026-12-27): its definition is the one generated for the names found in
        # text it was made for, until a steward edits it.
        term["definition_generated"] = term["entity"] is not None and definition_generated(
            await get_entity(_conn, term["entity"])
        )
        term["can_make_entity"] = _is_entity_steward(request)
        metrics = await metric_repo.list_all(_conn)
        reader = reader_for_request(request)
        term = await _term_as_served(_conn, term, metrics, reader)
    # REQ-2243 (amended 2026-12-19, MEASURED BY): the metrics that name the term, as its caller
    # may read metrics. The link is the metric's own; the term holds no metric field.
    term["measured_by"] = [
        {"name": m["name"], "description": m["description"]}
        for m in metrics
        if m["term_id"] == term_id and reader.metric(m)
    ]
    term["uncovered"] = _uncovered_rows(term_id, model, names, reader)
    term["table_relationships"] = _table_relationships_read(table_relationships, scopes, reader)
    return _with_class_refusal(term)


async def _term_as_served(
    conn: "Connection", term: dict, metrics: list[dict], reader: "DependentsReader"
) -> dict:
    """``term`` (``glossary_repo.get_term``) naming and counting only what its caller is told of
    (REQ-2152): the columns it is bound to and the tables it grounds, as the caller is served
    them; of ``metrics``, those grounding it that the caller may read (REQ-1387, amended
    2026-12-19); and, of the commands its role may call, the output columns it is the meaning of
    (REQ-1159) and the ones that carry it out (REQ-2178). One step for the term's detail and a
    column's term, so the two tell the same."""
    refs = [r for r in term["refs"] if reader.column(r["table_id"], r["column_name"])]
    grounds = await glossary_repo.term_tables(conn, term["id"])
    readable = {m["name"] for m in metrics if reader.metric(m)}
    return term | {
        "refs": refs,
        "ref_count": len(refs),
        "table_count": sum(1 for t in grounds if reader.column(t["table_id"], None)),
        "grounding_metrics": [name for name in term["grounding_metrics"] if name in readable],
        "command_refs": [r for r in term["command_refs"] if reader.command(r["command_name"])],
        "commands": [name for name in term["commands"] if reader.command(name)],
    }


def _table_relationships_read(
    rows: list[dict], scopes: dict[int, set[str]], reader: "DependentsReader"
) -> list[dict]:
    """REQ-2281 (THE TABLES SAY HOW THEY CONNECT): the ``rows`` (``glossary_repo.
    table_relationships``) whose every table the caller reads, both ends and the junction; an end
    grounding a term the caller does not read is named by its table alone."""

    def end(e: dict) -> dict:
        term = e["term"]
        shown = term is not None and reader.term(scopes.get(term["id"], set()))
        return e | {"term": term if shown else None}

    return [
        r | {"source": end(r["source"]), "target": end(r["target"])}
        for r in rows
        if all(reader.column(r[t]["table_id"], None) for t in ("source", "target", "from"))
    ]


def _uncovered_rows(
    term_id: int,
    model: "relationship_consistency.Model",
    names: dict[int, str],
    reader: "DependentsReader",
) -> list[dict]:
    """REQ-2281 rule 8: per other term, the live count of uncovered table relationships between
    the two, rolled up from narrower terms, with the ones whose tables the caller reads."""
    rc = relationship_consistency
    tables = {str(r["id"]): (r["source_table_id"], r["target_table_id"]) for r in model.rels}
    rows = []
    for other, ids in rc.term_counts(term_id, model, rc.uncovered(model)).items():
        shown = [i for i in ids if all(reader.column(t, None) for t in tables[i])]
        rows.append(
            {"term_id": other, "name": names[other], "count": len(ids), "relationships": shown}
        )
    return rows


def _name_taken(exc: "glossary_repo.TermNameTaken") -> ApiError:
    """A name already held in one of the term's domains (REQ-1591): 409, naming the domain."""
    if exc.domain:
        return ApiError(409, exc.code, str(exc), name=exc.name, domain=exc.domain)
    return ApiError(409, exc.code, str(exc), name=exc.name)


@router.post("/terms")
async def create_abstract_term(request: Request) -> dict:
    """Create a term with no physical refs -- a Concept until it grounds something."""
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    body = await request.json()
    _refuse_abstract(body)
    domains = _declared_domains(request, body.get("domains"), current=set())
    pool = await _pool()
    async with pool.acquire() as conn:
        try:
            term_id = await glossary_repo.create_abstract_term(
                cast("Connection", conn),
                str(body.get("name", "")),
                definition=body.get("definition"),
                domains=domains,
            )
        except glossary_repo.TermNameTaken as exc:  # REQ-1591
            raise _name_taken(exc) from exc
        except ValueError as exc:
            raise ApiError(400, "glossary.invalid", str(exc)) from exc
    await _notify(org_id, "ontology term created")
    await embed_terms(org_id)
    return {"id": term_id}


@router.patch("/terms/{term_id}")
async def update_term(request: Request, term_id: int) -> dict:
    """Rename, set the definition or the calculation method, or flip the export_excluded /
    retired flags."""
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    body = await request.json()
    _refuse_abstract(body)
    _refuse_status_fields(body)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _require_term_curatable(_conn, term_id, request)
        found = False
        try:
            if "domains" in body:
                # REQ-1591: DECLARED domains, so only a Concept takes them (REQ-2141: no column refs
                # and no tables). A Property's or a Class's domains are its refs' or its tables' —
                # writing rows for one would be a second answer that drifts the moment a column
                # moves; the way to rescope it is to move the refs.
                existing = await glossary_repo.get_term(_conn, term_id)
                if existing is None:
                    raise ApiError(404, "glossary.term_not_found", f"term {term_id} not found")
                if not existing["is_abstract"]:
                    raise ApiError(
                        400,
                        "glossary.invalid",
                        "a term grounded in columns or tables takes its domains from them; only a "
                        "Concept's domains can be set",
                    )
                # REQ-1592: the term's CURRENT scope decides whether this write crosses the
                # enterprise boundary in either direction, so it is passed rather than re-read.
                declared = _declared_domains(
                    request, body["domains"], current=set(existing["domains"])
                )
                # REQ-1591: a domain the Concept joins may not already hold a term of its name.
                await glossary_repo.refuse_name_taken(
                    _conn,
                    # REQ-1844: names are stored lowercase, as rename_term stores this one
                    str(body.get("name", existing["name"])).strip().lower(),
                    declared,
                    other_than=term_id,
                )
                await glossary_repo.set_declared_domains(_conn, term_id, declared)
                found = True
            if "name" in body:
                found = await glossary_repo.rename_term(_conn, term_id, str(body["name"]))
            if "definition" in body:
                found = await glossary_repo.set_definition(_conn, term_id, body["definition"])
            if "calculation_method" in body:  # REQ-2243
                found = await glossary_repo.set_calculation_method(
                    _conn, term_id, body["calculation_method"]
                )
            if "export_excluded" in body:
                found = await glossary_repo.set_export_excluded(
                    _conn, term_id, bool(body["export_excluded"])
                )
        except glossary_repo.TermIsTagged as exc:  # REQ-2145
            raise ApiError(
                409, exc.code, str(exc), term=exc.term, tags=", ".join(exc.tags)
            ) from exc
        except glossary_repo.TermNameTaken as exc:  # REQ-1591
            raise _name_taken(exc) from exc
        except glossary_repo.TermIsEntity as exc:  # REQ-2281
            raise ApiError(409, exc.code, str(exc), term=exc.term, entity=exc.entity) from exc
        except ValueError as exc:
            raise ApiError(400, "glossary.invalid", str(exc)) from exc
    if not found:
        raise ApiError(404, "glossary.term_not_found", f"term {term_id} not found")
    await _notify(org_id, "ontology term updated")
    if "name" in body or "definition" in body:
        await embed_terms(org_id)
    return {"ok": True}


@router.delete("/terms/{term_id}")
async def delete_term(request: Request, term_id: int) -> dict:
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _require_term_curatable(_conn, term_id, request)
        try:
            deleted = await glossary_repo.delete_term(_conn, term_id)
        except glossary_repo.TermDeleteRefused as refused:
            from provisa.api.admin.read_rights import reader_for_request, refusal

            # REQ-1918: the term's physical refs block it; each table it is rooted in that the
            # caller may read is named (REQ-2152). The message names none of them.
            _said, named = await refusal(_conn, reader_for_request(request), refused)
            raise ApiError(
                400,
                "glossary.invalid",
                str(refused),
                dependents=named,
            ) from refused
    if not deleted:
        raise ApiError(404, "glossary.term_not_found", f"term {term_id} not found")
    await _notify(org_id, "ontology term deleted")
    await embed_terms(org_id)
    return {"ok": True}


def _require_table_registration(request: Request) -> None:
    _require_right(request, Capability.TABLE_REGISTRATION.value)


@router.get("/ref")
async def term_for_ref(
    request: Request,
    table_id: int,
    column_name: str | None = None,
    query_name: str | None = None,
) -> dict:
    """The glossary summary for one column — the hover popup's lookup.

    The column is named either by its physical ``column_name`` (the Tables surface) or by the
    ``query_name`` its consumers query it by, its SQL alias where one is set (a data product's
    consumer view, REQ-2158 amended 2026-11-25). Exactly one is given.

    Gated on table_registration rather than org_settings: it serves the Tables surface
    read-only. What the term names beyond that column is narrowed to what the caller is served, as
    the term's detail is (REQ-2152).
    """
    from provisa.api.admin.read_rights import reader_for_request

    if (column_name is None) == (query_name is None):
        raise ApiError(400, "glossary.invalid", "give exactly one of column_name and query_name")
    _require_table_registration(request)
    require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        # REQ-1591: the column's own table decides this one — the caller is asking about a column
        # it can already see on the Tables surface, and that surface is gated by the table's domain.
        from provisa.api.admin.domain_guard import table_domain

        _require_domain(request, await table_domain(_conn, table_id))
        physical = (
            column_name
            if query_name is None
            else await glossary_repo.column_queried_as(_conn, table_id, query_name)
        )
        term = (
            None
            if physical is None
            else await glossary_repo.get_term_by_ref(_conn, table_id, physical)
        )
        # REQ-2152: a column the caller is not served is answered as one no term is bound to.
        reader = reader_for_request(request)
        if term is None or not reader.column(table_id, physical):
            raise ApiError(404, "glossary.ref_not_found", "no term for that column")
        return await _term_as_served(_conn, term, await metric_repo.list_all(_conn), reader)


@router.get("/related-to-tables")
async def related_terms_for_tables(
    request: Request, table_id: "list[int]" = Query(...)
) -> list[dict]:
    """Related Terms for a data product (REQ-1634): terms tied to any of ``table_id``'s columns,
    plus the full transitive closure of abstract terms reachable from those via edges.

    Gated on glossary_read like the rest of this router's read surface — the caller is looking up
    vocabulary for tables its own domain access already exposes on the Data Products page, and
    the result is scoped again here to the caller's readable domains (REQ-1591/1592).
    """
    _require_glossary_read(request)
    require_active_org_id(request)
    from provisa.api.admin.read_rights import reader_for_request

    # REQ-2152: the terms of the tables the caller is served a column of.
    reader = reader_for_request(request)
    served = {t for t in table_id if reader.column(t, None)}
    pool = await _pool()
    async with pool.acquire() as conn:
        return await glossary_repo.related_terms_for_tables(
            cast("Connection", conn), served, domains=_authority(request)
        )


def _bound_column_line(c: "BoundColumn") -> str:
    parts = [f"- {c.table}.{c.column} ({c.data_type})"]
    if c.description:
        parts.append(f"column description: {c.description}")
    parts.append(
        f"table {c.table}: {c.table_description}" if c.table_description else f"table {c.table}"
    )
    if c.samples:
        parts.append("sample values: " + ", ".join(c.samples))
    return "; ".join(parts)


def definition_prompt(
    term: dict, columns: "list[BoundColumn]", related: list[dict], definitions: dict[int, str]
) -> str:
    """The definition assistant's prompt for ``term`` (REQ-1387, amended 2026-11-18): each bound
    column with its description, type, table and sample values, and each related term with its
    definition where it has one. ``columns`` and ``related`` are already narrowed to the selected
    domains (REQ-2253, :func:`definition_prompt_for`)."""
    kind = "an abstract business concept" if term["is_abstract"] else "a business term"
    lines = [
        f"You are a data catalog assistant. Write a concise one-to-two sentence business "
        f"definition for {kind} named '{term['name']}' in an enterprise data ontology. "
        f"Define the business concept itself, in plain business language a non-technical "
        f"reader would use — never describe it as 'this field', 'this column', or any other "
        f"database-schema wording, even when physical columns are listed below for context."
    ]
    if columns:
        lines.append(
            "Column and table descriptions are often written for engineers: use them only to "
            "understand what the data means. Do not copy their wording, column or table names, "
            "codes, data types, key or nullability notes, or abbreviations."
        )
        lines.append("It is bound to these physical columns:")
        lines.extend(_bound_column_line(c) for c in columns)
    if related:
        lines.append("Related terms:")
        for e in related:
            said = definitions.get(e["term_id"])
            lines.append(f"- {e['rel_type']} {e['name']}" + (f": {said}" if said else ""))
    lines.append("Respond with only the definition text, no preamble.")
    return "\n".join(lines)


async def definition_prompt_for(
    conn: "Connection",
    request: Request,
    term: dict,
    scope: "frozenset[str] | None",
    term_scope: "dict[int, set[str]]",
) -> tuple[str, tuple[str, ...]]:
    """``term``'s definition prompt (REQ-2253), and the names of the bound tables that gave no
    samples: only the physical columns of tables in ``scope`` and only the related terms readable
    in ``scope`` ride along, so nothing of a domain the curator has filtered out is sent to the
    model. ``None`` is no narrowing. The columns' sample values are read as the curator; a table
    the curator cannot read gives none (REQ-1387, :mod:`provisa.api.admin.definition_context`)."""
    from provisa.api.admin.capabilities import acting_role_of_request
    from provisa.api.admin.definition_context import bound_columns, term_definitions
    from provisa.api.app import state
    from provisa.core.glossary import readable_term

    refs = [r for r in term["refs"] if scope is None or r["domain_id"] in scope]
    related = [
        e
        for e in term["edges_out"] + term["edges_in"]
        if readable_term(scope, frozenset(term_scope.get(e["term_id"], set())))
    ]
    context = await bound_columns(state, conn, acting_role_of_request(request), refs)
    definitions = await term_definitions(conn, [e["term_id"] for e in related])
    return (
        definition_prompt(term, context.columns, related, definitions),
        context.tables_without_samples,
    )


@router.post("/terms/{term_id}/definition/generate")
async def generate_definition(
    request: Request, term_id: int, domains: SelectedDomains = None
) -> dict:
    """Draft a definition for the term with the org's AI model.

    Generation only — nothing persists until the user saves the draft through the
    PATCH endpoint, so a bad draft costs nothing. ``domains`` is the navbar filter's selection
    (REQ-2253): the term's columns and related terms outside it are not sent.
    ``tables_without_samples`` names the bound tables the curator could not read (REQ-1387).
    """
    _require_glossary_rw(request)
    require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        term = await glossary_repo.get_term(_conn, term_id)
        if term is None:
            raise ApiError(404, "glossary.term_not_found", f"term {term_id} not found")
        await _require_term_curatable(_conn, term_id, request)
        term_scope = await glossary_repo.term_domains(_conn)
        prompt, unsampled = await definition_prompt_for(
            _conn, request, term, _view_scope(request, domains), term_scope
        )
    from provisa.api.admin.schema_helpers import _call_llm

    definition = await _call_llm(prompt, "glossary_definition", max_tokens=256)
    return {"definition": definition, "tables_without_samples": list(unsampled)}


@router.post("/definitions/generate")
async def generate_all_definitions(request: Request, domains: SelectedDomains = None) -> dict:
    """Draft-and-save definitions for every term that has none.

    Bulk generation persists directly — unlike the per-term draft there is no editor
    holding the result — but only ever fills EMPTY definitions; human text is never
    overwritten. One publish notification covers the batch. ``domains`` is the navbar filter's
    selection (REQ-2253): only its terms are defined, from its columns and related terms only.
    A bound table the curator cannot read gives no samples and the run continues past it;
    ``tables_without_samples`` names every such table (REQ-1387).
    """
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    from provisa.api.admin.schema_helpers import _call_llm

    scope = _view_scope(request, domains)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        # REQ-1591: the bulk fill writes definitions, so it may only reach the terms this caller
        # may curate — narrowed here rather than skipped per-term, so the count it reports is the
        # count of what it was allowed to touch. REQ-2253: and only those of the selected domains.
        terms = await glossary_repo.list_terms(_conn, domains=scope)
        term_scope = await glossary_repo.term_domains(_conn)
        generated = 0
        unsampled: set[str] = set()
        for summary in terms:
            if summary["definition"]:
                continue
            term = await glossary_repo.get_term(_conn, summary["id"])
            if term is None:
                continue
            prompt, unread = await definition_prompt_for(_conn, request, term, scope, term_scope)
            unsampled.update(unread)
            definition = await _call_llm(prompt, "glossary_definition", max_tokens=256)
            if definition.strip():
                await glossary_repo.set_definition(_conn, term["id"], definition.strip())
                generated += 1
    if generated:
        await _notify(org_id, "ontology definitions generated")
    return {"generated": generated, "tables_without_samples": sorted(unsampled)}


# REQ-1387 (THE SHAPES THAT RESOLVE A RELATED PAIR): the one-term shapes that turn a RELATED_TO
# pair into grounding edges, tightest first. The broader the new term, the less its grounding tells
# a reader, so the order is part of the guidance and the response keeps it whatever the model sent.
RESOLVE_SHAPES = (
    "component_type",
    "specialisation",
    "common_whole",
    "common_genus",
    "common_enumeration",
)


def _term_role(term: dict) -> str:
    # As the UI's termRole: a term grounding a table is a Class, one holding columns a Property,
    # one holding neither a Concept (REQ-2141).
    if term.get("table_count"):
        return "class"
    return "property" if term.get("ref_count") else "concept"


def relationship_prompt(terms: list[dict], already: list[dict] | None = None) -> str:
    """The relationship assistant's prompt (REQ-1387, RELATED_TO IS THE LAST RESORT).

    It carries each grounding type's test, prefers KIND_OF, PART_OF and VALID_VALUE_OF wherever
    one fits, links a concept to its property-role terms with PART_OF, and proposes RELATED_TO only
    when none fits, with the one-term shapes that would resolve the pair. It never asks for a new
    term: candidate names come back as suggestions for the curator.

    ``already`` names the relationships an earlier answer that stopped at its output limit
    proposed (:func:`gather_relationships`): the model is asked for the rest only.
    """
    rest = ""
    if already:
        rest = (
            "These relationships are already proposed; do not repeat them, and give only further "
            "ones (an empty array when there are none):\n"
            + "\n".join(
                json.dumps({k: p[k] for k in ("from", "to", "rel_type")}, ensure_ascii=False)
                for p in already
            )
            + "\n\n"
        )
    other_types = ", ".join(
        f"{name} ({meaning})"
        for name, meaning in TERM_EDGE_MEANINGS.items()
        if name not in (*NARROWING_EDGE_TYPES, "RELATED_TO")
    )
    term_lines = "\n".join(
        f"- {t['name']} [{_term_role(t)}]" + (f": {t['definition']}" if t["definition"] else "")
        for t in terms
    )
    return (
        "You are a data catalog assistant. Given this ontology term list, propose semantic "
        "relationships between terms. Each term is marked with its role: [class] grounds tables, "
        "[property] holds columns, [concept] holds no data and reaches it only through its "
        "relationships.\n\n"
        "Grounding types. These connect a term to data, so prefer them wherever one fits. "
        "Apply each test with the from term as X and the to term as Y:\n"
        f"- KIND_OF: {TERM_EDGE_MEANINGS['KIND_OF']}.\n"
        f"- PART_OF: {TERM_EDGE_MEANINGS['PART_OF']}. A property that describes a concept is PART_OF that concept "
        "(shift start PART_OF shift coverage), never RELATED_TO it.\n"
        f"- VALID_VALUE_OF: {TERM_EDGE_MEANINGS['VALID_VALUE_OF']}.\n\n"
        f"Other types, each only when its own meaning holds: {other_types}.\n\n"
        f"RELATED_TO is the last resort: {TERM_EDGE_MEANINGS['RELATED_TO']} "
        "(cake and candles). It does not ground. Propose it only "
        "when two terms clearly go together and no type above fits. For every RELATED_TO, add a "
        '"resolve" object: the pair may want resolving by one new term, and you name candidates '
        "for it in each shape that fits, tightest first:\n"
        + _SHAPE_TEMPLATES
        + "Each value is a list of candidate names for the new term; leave out a shape that does "
        "not fit. Never propose an edge to or from a term that is not in the list below: the new "
        "term is the user's choice to add, not yours.\n\n"
        "Only propose relationships you are confident in; fewer, correct edges beat many "
        "speculative ones.\n\n"
        f"Terms:\n{term_lines}\n\n"
        + rest
        + 'Respond with only a JSON array like [{"from": "term name", "to": "term name", '
        '"rel_type": "PART_OF"}, {"from": "term name", "to": "term name", "rel_type": '
        '"RELATED_TO", "resolve": {"component_type": ["candidate"], "common_whole": '
        '["candidate"]}}] — no prose, no code fences.'
    )


#: The bulk relationship suggestion's output limit, in tokens, per request (REQ-1387).
RELATIONSHIP_MAX_TOKENS = 2048

#: The bulk relationship suggestion, as a failure names it.
_SUGGESTION = "the ontology relationship suggestion"


@dataclass(frozen=True)
class Gathered:
    """The relationships the model proposed across its answers (:func:`gather_relationships`).
    ``unanswered`` says, in plain words, why the rest could not be asked for; None when the last
    answer was complete."""

    proposals: list[dict]
    unanswered: str | None


def _proposal_key(raw: Any) -> tuple[str, str, str] | None:
    if not isinstance(raw, dict):
        return None
    a, b, rel_type = raw.get("from"), raw.get("to"), raw.get("rel_type")
    if isinstance(a, str) and isinstance(b, str) and isinstance(rel_type, str):
        return a, b, rel_type
    return None


async def gather_relationships(
    terms: list[dict], ask: Callable[[str], Awaitable["Completion"]], max_tokens: int
) -> Gathered:
    """Ask the model for the glossary's relationships until an answer is complete (REQ-1387).

    One answer can stop at its output limit (``max_tokens``) with its list unclosed: its complete
    relationships are kept (:func:`provisa.discovery.analyzer.read_answer_list`, discovery's own
    reader) and the model is asked again for the rest, told what it already proposed. Every
    answer that stops at its limit adds at least one relationship, or asking ends: what is left is
    named in :attr:`Gathered.unanswered`. An answer read as no list, or one that stops before a
    first relationship is complete, fails by name (``ApiError`` 502), never as a parser error.
    """
    proposals: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    while True:
        answer = await ask(relationship_prompt(terms, proposals))
        read = read_answer_list(answer.text, answer.cut_off)
        new: list[dict] = []
        for raw in read.items or []:
            key = _proposal_key(raw)
            if key is not None and key not in seen:
                seen.add(key)
                new.append(raw)
        proposals.extend(new)
        if read.items is not None and not answer.cut_off:
            return Gathered(proposals, None)
        if read.items is not None and new:
            continue
        what = f"the rest of {_SUGGESTION}" if proposals else _SUGGESTION
        why = (
            f"stopped at its limit of {max_tokens} output tokens before a further relationship "
            "was complete"
            if answer.cut_off
            else "was not a list of relationships"
        )
        message = f"The model's answer to {what} {why}."
        if not proposals:
            raise ApiError(502, "glossary.generation_unparseable", message)
        return Gathered(proposals, message)


def resolve_shapes(
    raw: object,  # object-ok: the model's untrusted JSON, narrowed below
) -> list[dict]:
    """A RELATED_TO proposal's resolving shapes, tightest first, each with its candidate names.

    The model's ``resolve`` is untrusted: an unknown shape, a non-list or a blank name is dropped,
    and the order is RESOLVE_SHAPES's, never the model's.
    """
    if not isinstance(raw, dict):
        return []
    shapes = []
    for shape in RESOLVE_SHAPES:
        names = raw.get(shape)
        if not isinstance(names, list):
            continue
        candidates = [n.strip() for n in names if isinstance(n, str) and n.strip()]
        if candidates:
            shapes.append({"shape": shape, "candidates": candidates})
    return shapes


_SHAPE_TEMPLATES = (
    '- "component_type": X KIND_OF new, new PART_OF Y (candles KIND_OF cake decoration, '
    "cake decoration PART_OF cake).\n"
    '- "specialisation": X PART_OF new, new KIND_OF Y (candles PART_OF birthday cake, '
    "birthday cake KIND_OF cake).\n"
    '- "common_whole": X and Y both PART_OF new (cake and candles PART_OF party).\n'
    '- "common_genus": X and Y both KIND_OF new (cake and candles KIND_OF party supplies).\n'
    '- "common_enumeration": X and Y both VALID_VALUE_OF new (cake and candles VALID_VALUE_OF '
    "party item type).\n"
)


def resolve_prompt(x: dict, y: dict) -> str:
    """The prompt naming candidates for the term that would resolve one RELATED_TO pair (REQ-1387,
    CHOOSING RELATED_TO OPENS THE ALTERNATIVES): the same shapes, in the same order, as the bulk
    assistant's note."""

    def line(t: dict) -> str:
        return f"{t['name']} [{_term_role(t)}]" + (
            f": {t['definition']}" if t["definition"] else ""
        )

    return (
        "You are a data catalog assistant. A curator is about to link two ontology terms with "
        "RELATED_TO, which does not ground: the term still cannot reach data through it. One new "
        "term between them would turn the pair into grounding edges. For each shape below, name "
        "the new term that would fit, as short business vocabulary:\n"
        + _SHAPE_TEMPLATES
        + f"\nX: {line(x)}\nY: {line(y)}\n\n"
        "Give up to three candidate names per shape, the best first, and leave out a shape that "
        "does not fit. A candidate is a suggestion for the curator, never an existing term's "
        "name.\n\n"
        'Respond with only a JSON object like {"component_type": ["candidate"], '
        '"common_whole": ["candidate"]} — no prose, no code fences.'
    )


@router.post("/relationships/resolve")
async def suggest_resolving_terms(request: Request) -> dict:
    """Candidate names for the term that would resolve one RELATED_TO pair, shape by shape.

    Nothing is written: the curator starts a shape, which opens the new-term form, or adds the
    RELATED_TO anyway.
    """
    _require_glossary_rw(request)
    from provisa.api.admin.schema_helpers import _call_llm

    body = await request.json()
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        pair = []
        for key in ("from_term_id", "to_term_id"):
            term = await glossary_repo.get_term(_conn, int(body[key]))
            if term is None:
                raise ApiError(404, "glossary.term_not_found", f"term {body[key]} not found")
            await _require_term_readable(_conn, term["id"], request)
            pair.append(term)
    raw = await _call_llm(
        resolve_prompt(pair[0], pair[1]), "glossary_relationships", max_tokens=512
    )
    raw = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
    try:
        proposed = json.loads(raw)
    except ValueError:
        proposed = None
    if not isinstance(proposed, dict):
        raise ApiError(
            502,
            "glossary.generation_unparseable",
            f"The model's answer naming terms to resolve {pair[0]['name']} RELATED_TO "
            f"{pair[1]['name']} was not an object of candidate names.",
        )
    return {"resolve": resolve_shapes(proposed)}


@router.post("/relationships/generate")
async def generate_relationships(request: Request, domains: SelectedDomains = None) -> dict:
    """Suggest-and-save typed edges (KIND_OF/PART_OF/...) across the selected domains' terms.

    The org's AI model reads the term list of the navbar filter's selection (``domains``,
    REQ-2253; absent is every domain the caller reaches) and proposes edges within the closed
    rel-type set; anything malformed — a term outside that list, self-edge, free-form type — is
    dropped, existing edges upsert idempotently, and one notification covers the batch.
    """
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    from provisa.api.admin.schema_helpers import _call_llm_detailed
    from provisa.core.glossary import TERM_EDGE_TYPES

    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        terms = await glossary_repo.list_terms(
            _conn, include_deprecated=False, domains=_view_scope(request, domains)
        )  # REQ-1591, REQ-2253: propose edges only within the caller's selected domains
    if len(terms) < 2:
        return {"added": 0, "review": []}
    by_name = {t["name"]: t["id"] for t in terms}

    async def ask(prompt: str) -> "Completion":
        return await _call_llm_detailed(
            prompt, "glossary_relationships", max_tokens=RELATIONSHIP_MAX_TOKENS
        )

    gathered = await gather_relationships(terms, ask, RELATIONSHIP_MAX_TOKENS)
    proposals: list = gathered.proposals
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)

        # Optional: when a Jev key is configured, drop proposals Jev scores as implausible
        # instead of relying only on the generating model's "only propose relationships
        # you are confident in" instruction, which carries no actual score (REQ-1789).
        from provisa.core.org_secrets import JEV, org_ai_key_or_none

        jev_key = await org_ai_key_or_none(pool, JEV)
        if jev_key:
            from provisa.jev.decisions import refine_glossary_edges

            terms_by_name = {t["name"]: t for t in terms}
            proposals = await refine_glossary_edges(
                proposals, terms_by_name, jev_key, min_confidence=0.6
            )

        added = 0
        # REQ-1387 (RELATED_TO HOLDS THE PLACE): each RELATED_TO the model adds comes back with the
        # one-term shapes that would resolve it. They are offered to the curator, never applied:
        # the assistant adds edges between existing terms only.
        review: list[dict] = []
        for p in proposals:
            if not isinstance(p, dict):
                continue
            from_id = by_name.get(p.get("from"))
            to_id = by_name.get(p.get("to"))
            rel_type = p.get("rel_type")
            if from_id is None or to_id is None or from_id == to_id:
                continue
            if rel_type not in TERM_EDGE_TYPES:
                continue
            await glossary_repo.add_edge(_conn, from_id, to_id, rel_type)
            added += 1
            if rel_type == "RELATED_TO":
                review.append(
                    {
                        "from_term_id": from_id,
                        "from": p["from"],
                        "to_term_id": to_id,
                        "to": p["to"],
                        "resolve": resolve_shapes(p.get("resolve")),
                    }
                )
    if added:
        await _notify(org_id, "ontology relationships generated")
    if gathered.unanswered is not None:
        # The relationships already read are saved above; the rest is reported by name.
        raise ApiError(
            502,
            "glossary.generation_incomplete",
            f"{added} relationships were added. {gathered.unanswered}",
        )
    return {"added": added, "review": review}


@router.post("/refs/move")
async def move_ref(request: Request) -> dict:
    """Move one physical ref to another term (consolidation)."""
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    body = await request.json()
    confirmed = _confirmed_tag_loss(body)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        # REQ-1591: three checks, because a move touches three things — the table the ref belongs
        # to, the term losing it, and the term gaining it. The table's domain is the one that
        # decides whether this caller may re-point that column at all; the two terms are gated by
        # the same ANY rule every other curation act uses.
        from provisa.api.admin.domain_guard import table_domain

        domain = await table_domain(_conn, int(body["table_id"]))
        _require_domain(request, domain)
        losing = await glossary_repo.get_term_by_ref(
            _conn, int(body["table_id"]), str(body["column_name"])
        )
        from provisa.api.admin.read_rights import reader_for_request

        # REQ-2152: a ref on a column the caller is not served is answered as missing.
        served = reader_for_request(request).column(int(body["table_id"]), str(body["column_name"]))
        if losing is None or not served:
            raise ApiError(404, "glossary.ref_not_found", "physical ref not found")
        await _require_term_curatable(_conn, losing["id"], request)
        await _require_term_curatable(_conn, int(body["to_term_id"]), request)
        entity_moves = await _entity_grounding_gate(_conn, request, body, domain, losing["id"])
        if isinstance(entity_moves, int):
            return {"ok": True, "requested": entity_moves}
        from provisa.core.term_tags import (
            TagLossRefused,
            TermTagRefused,
            inherited_snapshot,
            tag_changes_of_moves,
        )

        try:
            # REQ-2145: a move that takes a tag off the column, inherited from the term it leaves,
            # is undone unless each lost tag is confirmed or carried to the term it moves to.
            async with _conn.transaction():
                table_ids = {int(body["table_id"])}
                tags_before = await inherited_snapshot(_conn, table_ids)
                moved = await glossary_repo.move_ref(
                    _conn,
                    int(body["table_id"]),
                    str(body["column_name"]),
                    int(body["to_term_id"]),
                )
                changes = await tag_changes_of_moves(
                    _conn,
                    tags_before,
                    table_ids,
                    confirm_tag_loss=confirmed,
                    carry_tags=bool(body.get("carry_tags")),
                )
                # REQ-2281: a move that changes what an entity is grounded on is judged by the
                # schema build's own refusals before it is committed.
                if entity_moves:
                    await _entity_model_servable(_conn)
        except ModelNotServable as exc:
            raise _entity_model_unservable(exc) from exc
        except TagLossRefused as exc:
            raise ApiError(409, exc.code, str(exc), columns=exc.columns) from exc
        except TermTagRefused as exc:
            raise ApiError(409, exc.code, str(exc), **exc.params) from exc
        except glossary_repo.TableExcludedFromOntology as exc:  # REQ-2141 (amended 2026-12-08)
            raise ApiError(400, exc.code, str(exc), table=exc.table, domain=exc.domain) from exc
        except glossary_repo.TermIsClass as exc:
            from provisa.api.admin.read_rights import reader_for_request, told_glossary_refusal

            # REQ-2152: only the tables the caller reads are named.
            said, tables = await told_glossary_refusal(_conn, reader_for_request(request), exc)
            raise ApiError(
                409, "glossary.term_is_class", said, term=exc.term, tables=tables
            ) from exc
        except glossary_repo.KeyColumnDerived as exc:
            raise ApiError(
                409,
                "glossary.key_column_derived",
                str(exc),
                # "class" is a keyword, so the param is passed by mapping
                **cast(
                    "dict[str, Any]", {"column": exc.column, "table": exc.table, "class": exc.cls}
                ),
            ) from exc
        except ValueError as exc:
            raise ApiError(400, "glossary.invalid", str(exc)) from exc
        ruled = await term_ref_ruled(_conn)  # REQ-2278
    if moved is None:
        raise ApiError(404, "glossary.ref_not_found", "physical ref not found")
    await rebuild_if(ruled)
    from provisa.api import _entity_tables

    await _entity_tables.after_grounding_change(entity_moves)  # REQ-2281
    await _notify(org_id, "ontology ref moved")
    # Moving a term's last ref retires it, so the losing term may no longer exist. Report that
    # here: the admin UI has it open and would otherwise re-read it and surface a bare 404.
    return {"ok": True, **moved, "tag_changes": changes}  # REQ-2145


@router.post("/refs/draft-from-description")
async def draft_term_from_description(request: Request) -> dict:
    """REQ-1387 (amended 2026-12-07, COVERAGE STATES): Context Health's one action on a described,
    uncovered column: {table_id, column_name} grounds it in a new draft Property term whose
    definition is the column's description, left a draft for a steward to confirm. Returns the
    term's ``id`` and ``name``."""
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    body = await request.json()
    table_id = int(body["table_id"])
    column_name = str(body["column_name"])
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        from provisa.api.admin.domain_guard import table_domain
        from provisa.api.admin.read_rights import reader_for_request

        # REQ-1591: the column's table's domain decides whether the caller may ground it.
        _require_domain(request, await table_domain(_conn, table_id))
        # REQ-2152: a column the caller is not served is answered as missing.
        if not reader_for_request(request).column(table_id, column_name):
            raise ApiError(404, "glossary.column_not_found", "column not found")
        try:
            async with _conn.transaction():
                drafted = await glossary_repo.draft_term_from_description(
                    _conn, table_id, column_name
                )
                # REQ-1592: the new term is curated in the column's domain; refused, it is undone.
                await _require_term_curatable(_conn, drafted["id"], request)
        except LookupError as exc:
            raise ApiError(404, "glossary.column_not_found", str(exc)) from exc
        except glossary_repo.TermNameTaken as exc:  # REQ-1591
            raise _name_taken(exc) from exc
        except glossary_repo.TableExcludedFromOntology as exc:  # REQ-2141 (amended 2026-12-08)
            raise ApiError(400, exc.code, str(exc), table=exc.table, domain=exc.domain) from exc
        except glossary_repo.ColumnNotDraftable as exc:
            raise ApiError(409, exc.code, str(exc), column=column_name) from exc
        ruled = await term_ref_ruled(_conn)  # REQ-2278
    await rebuild_if(ruled)
    await _notify(org_id, "ontology term drafted from a column description")
    await embed_terms(org_id)
    return drafted


async def _entity_grounding_gate(
    conn: "Connection", request: Request, body: dict, domain: str, losing_term_id: int
) -> "set[str] | int":
    """REQ-2281 (amended 2026-12-01): a column grounded to an entity's term (or a term that is a
    kind of one) is a source of that entity, which needs the right to create relationships in the
    column's domain; without it the move is raised as a request to that domain's stewards (its
    id returned). A column that is the last name or identifier grounding of an entity's term is
    refused, naming the entity. Otherwise the entities the move touches."""
    from provisa.api.admin.capabilities import right_domain_refusal
    from provisa.api.admin.request_queue import raise_request
    from provisa.api.app import state
    from provisa.entities import groundings as entity_groundings
    from provisa.entities.model import EntityRefused

    table_id, column = int(body["table_id"]), str(body["column_name"])
    to_term_id = int(body["to_term_id"])
    if to_term_id == losing_term_id:
        return set()
    try:
        await entity_groundings.refuse_last_grounding(conn, table_id, column)
    except EntityRefused as exc:
        error = ApiError(409, exc.code, str(exc))
        error.params = dict(exc.params)
        raise error from exc
    fed_to = set(await entity_groundings.entities_fed_by_term(conn, to_term_id))
    if (
        fed_to
        and right_domain_refusal(
            getattr(request.state, "identity", None),
            state,
            entity_groundings.GROUNDING_RIGHT,
            {domain},
        )
        is not None
    ):
        return await raise_request(
            conn,
            entity_groundings.REQUEST_TYPE,
            {"table_id": table_id, "column_name": column, "to_term_id": to_term_id},
            _caller_id(request),
            state=state,
        )
    return fed_to | set(await entity_groundings.entities_fed_by_term(conn, losing_term_id))


# REQ-1159 (amended 2026-11-25): a command's output column means a term as a table column does.


async def _readable_command(request: Request, conn: "Connection", name: str) -> Any:
    """The command, in a domain the caller acts in and one it reads; else answered as missing."""
    from provisa.api.admin.command_columns import command_output
    from provisa.api.admin.read_rights import reader_for_request

    command = await command_output(conn, name)
    if not reader_for_request(request).command(name):
        raise ApiError(404, "actions.command_not_found", f"No command {name!r}", command=name)
    _require_domain(request, command.domain_id)
    return command


@router.get("/commands/{name}/terms")
async def command_column_terms(request: Request, name: str) -> dict:
    """The term each of the command's output columns means, by column, and the terms it carries out
    that its caller reads (REQ-2178)."""
    from provisa.api.admin.read_rights import reader_for_request

    _require_glossary_read(request)
    require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _readable_command(request, _conn, name)
        reader = reader_for_request(request)
        return {
            "terms": await glossary_repo.command_column_terms(_conn, name),
            "carries_out": [
                {"id": t["id"], "name": t["name"]}
                for t in await glossary_repo.terms_of_command(_conn, name)
                if reader.term(t["domains"])
            ],
        }


@router.put("/terms/{term_id}/commands/{name}")
async def link_term_command(request: Request, term_id: int, name: str) -> dict:
    """Link the term to a command that carries it out (REQ-2178); the link grounds nothing."""
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _readable_command(request, _conn, name)
        await _require_term_curatable(_conn, term_id, request)
        try:
            await glossary_repo.link_command(_conn, term_id, name)
        except glossary_repo.TermNotFound as exc:
            raise ApiError(404, "glossary.term_not_found", str(exc)) from exc
    await _notify(org_id, "ontology term linked to a command")
    return {"ok": True}


@router.delete("/terms/{term_id}/commands/{name}")
async def unlink_term_command(request: Request, term_id: int, name: str) -> dict:
    """Take the link to a command off the term (REQ-2178)."""
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _readable_command(request, _conn, name)
        await _require_term_curatable(_conn, term_id, request)
        if not await glossary_repo.unlink_command(_conn, term_id, name):
            raise ApiError(
                404, "glossary.ref_not_found", f"the term is not linked to the command {name!r}"
            )
    await _notify(org_id, "ontology term unlinked from a command")
    return {"ok": True}


@asynccontextmanager
async def _leaves_command_column(
    conn: "Connection", term_id: int, request: Request
) -> AsyncGenerator[None]:
    """Around the write that takes ``term_id`` off a command's output column: the caller must be
    one who may change the term (REQ-1593), or the write is undone.

    Asked once the column has let the term go, as putting it on is asked before it holds it: the
    command's domain stands in place of the term's own while it does. A term left with no domain
    had none but the command's, and is judged by what it had."""
    held = (await glossary_repo.term_domains(conn)).get(term_id, set())
    async with conn.transaction():
        yield
        refusal = await _curation_refusal(conn, term_id, request, unscoped_as=held)
        if refusal is not None:
            raise refusal


@router.put("/commands/{name}/columns/{column}/term")
async def ground_command_column(request: Request, name: str, column: str) -> dict:
    """Make a term the meaning of one of the command's output columns."""
    from provisa.api.admin.command_columns import require_output_column

    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    body = await request.json()
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        require_output_column(await _readable_command(request, _conn, name), column)
        term_id = int(body["term_id"])
        await _require_term_curatable(_conn, term_id, request)
        try:
            held = (await glossary_repo.command_column_terms(_conn, name)).get(column)
            if held is None or held["id"] == term_id:
                await glossary_repo.ground_command_column(_conn, term_id, name, column)
            else:
                async with _leaves_command_column(_conn, held["id"], request):
                    await glossary_repo.ground_command_column(_conn, term_id, name, column)
        except glossary_repo.TermIsClass as exc:
            from provisa.api.admin.read_rights import reader_for_request, told_glossary_refusal

            said, tables = await told_glossary_refusal(_conn, reader_for_request(request), exc)
            raise ApiError(
                409, "glossary.term_is_class", said, term=exc.term, tables=tables
            ) from exc
        ruled = await term_ref_ruled(_conn)  # REQ-2278
    await rebuild_if(ruled)
    await _notify(org_id, "ontology command column grounded")
    return {"ok": True}


@router.delete("/commands/{name}/columns/{column}/term")
async def unground_command_column(request: Request, name: str, column: str) -> dict:
    """Take the term off one of the command's output columns."""
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _readable_command(request, _conn, name)
        held = (await glossary_repo.command_column_terms(_conn, name)).get(column)
        if held is None:
            raise ApiError(404, "glossary.ref_not_found", "no term for that column")
        async with _leaves_command_column(_conn, held["id"], request):
            await glossary_repo.unground_command_column(_conn, name, column)
        ruled = await term_ref_ruled(_conn)  # REQ-2278
    await rebuild_if(ruled)
    await _notify(org_id, "ontology command column ungrounded")
    return {"ok": True}


@router.post("/terms/{term_id}/edges")
async def add_edge(request: Request, term_id: int) -> dict:
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    body = await request.json()
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _require_term_curatable(_conn, term_id, request)
        await _require_term_curatable(_conn, int(body["to_term_id"]), request)
        try:
            await glossary_repo.add_edge(
                _conn,
                term_id,
                int(body["to_term_id"]),
                str(body["rel_type"]),
            )
        except ValueError as exc:
            raise ApiError(400, "glossary.invalid", str(exc)) from exc
    await _notify(org_id, "ontology edge added")
    return {"ok": True}


_EdgeMove = Callable[["Connection", int, int, str], Awaitable[bool]]


async def _move_edge(
    request: Request, term_id: int, move: _EdgeMove, missing: str, notice: str
) -> dict:
    """Run one steward act on a term edge's status (``move``: confirm, reject or restore); the
    route has gated the caller on glossary_rw."""
    org_id = require_active_org_id(request)
    body = await request.json()
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _require_term_curatable(_conn, term_id, request)
        changed = await move(_conn, term_id, int(body["to_term_id"]), str(body["rel_type"]))
    if not changed:
        raise ApiError(404, "glossary.edge_not_found", missing)
    await _notify(org_id, notice)
    return {"ok": True}


@router.post("/terms/{term_id}/edges/confirm")
async def confirm_edge(request: Request, term_id: int) -> dict:
    """REQ-2281 rule 2 (amended 2026-12-03): confirm a term edge a table relationship's kind
    proposed, its type as proposed (a steward never picks it)."""
    _require_glossary_rw(request)
    return await _move_edge(
        request,
        term_id,
        glossary_repo.confirm_edge,
        "no proposed edge to confirm",
        "ontology edge confirmed",
    )


@router.post("/terms/{term_id}/edges/reject")
async def reject_edge(request: Request, term_id: int) -> dict:
    """REQ-2281 rule 2: reject a term edge a table relationship's kind proposed. It stays rejected,
    so the kind never proposes it again, and is read only on the term's rejected list."""
    _require_glossary_rw(request)
    return await _move_edge(
        request,
        term_id,
        glossary_repo.reject_edge,
        "no proposed edge to reject",
        "ontology edge rejected",
    )


@router.post("/terms/{term_id}/edges/restore")
async def restore_edge(request: Request, term_id: int) -> dict:
    """REQ-2281 rule 2: restore a rejected term edge to a proposal."""
    _require_glossary_rw(request)
    return await _move_edge(
        request,
        term_id,
        glossary_repo.restore_edge,
        "no rejected edge to restore",
        "ontology edge restored",
    )


@router.patch("/terms/{term_id}/edges")
async def retype_edge(request: Request, term_id: int) -> dict:
    """Correct an existing relationship's type in place.

    The type is part of the edge's identity, so this is its own endpoint rather than a
    field on the add: retyping is one curation act on one statement, and the UI would
    otherwise have to delete and re-add, which is two publishes and a window where the
    relationship does not exist.
    """
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    body = await request.json()
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _require_term_curatable(_conn, term_id, request)
        try:
            changed = await glossary_repo.retype_edge(
                _conn,
                term_id,
                int(body["to_term_id"]),
                str(body["rel_type"]),
                str(body["new_rel_type"]),
            )
        except ValueError as exc:
            raise ApiError(400, "glossary.invalid", str(exc)) from exc
    if not changed:
        raise ApiError(404, "glossary.edge_not_found", "edge not found")
    await _notify(org_id, "ontology edge retyped")
    return {"ok": True}


@router.delete("/terms/{term_id}/edges")
async def remove_edge(request: Request, term_id: int, to_term_id: int, rel_type: str) -> dict:
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _require_term_curatable(_conn, term_id, request)
        removed = await glossary_repo.remove_edge(_conn, term_id, to_term_id, rel_type)
    if not removed:
        raise ApiError(404, "glossary.edge_not_found", "edge not found")
    await _notify(org_id, "ontology edge removed")
    return {"ok": True}


@router.post("/terms/{term_id}/experts")
async def add_expert(request: Request, term_id: int) -> dict:
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    body = await request.json()
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _require_term_curatable(_conn, term_id, request)
        try:
            await glossary_repo.add_expert(
                _conn,
                term_id,
                str(body["user_id"]),
                kind=str(body.get("kind", "expert")),
            )
        except ValueError as exc:
            raise ApiError(400, "glossary.invalid", str(exc)) from exc
    await _notify(org_id, "ontology expert added")
    return {"ok": True}


@router.get("/people")
async def attributable_people(request: Request) -> list[dict]:
    """REQ-1592: the people a term can be attributed to -- the picker's roster.

    An author or expert is chosen from the org's members, never typed, so a curator has to be able
    to read who they are. Not through the team page's ``/orgs/{id}/members``: that is user
    management (who administers the org, how each signed in), a right a curator need not hold --
    the sandbox's visitor curates and is withheld it (REQ-1608). This answers only who each
    person is, which is all a picker labels them by.

    In the shared "Try it Out" org every visitor is a curator, so the roster there would show each
    visitor every other visitor's name and email: it lists only the caller. Real orgs and
    per-visitor demo sandboxes list the whole roster.
    """
    from provisa.api.app import state
    from provisa.api.sandbox_org import SANDBOX_ORG_ID
    from provisa.core.org_membership import org_roster

    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    assert state.admin_db is not None
    rows = await org_roster(state.admin_db, org_id)
    if org_id == SANDBOX_ORG_ID:
        caller = _caller_id(request)
        rows = [r for r in rows if r["user_id"] == caller]
    return [
        {"user_id": r["user_id"], "email": r["email"], "display_name": r["display_name"]}
        for r in rows
    ]


@router.delete("/terms/{term_id}/experts/{user_id}")
async def remove_expert(request: Request, term_id: int, user_id: str) -> dict:
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _require_term_curatable(_conn, term_id, request)
        removed = await glossary_repo.remove_expert(_conn, term_id, user_id)
    if not removed:
        raise ApiError(404, "glossary.expert_not_found", "expert not found")
    await _notify(org_id, "ontology expert removed")
    return {"ok": True}


# ---------------------------------------------------------------------------
# Class grounding: a term names what a whole table's rows are (REQ-2130)
# ---------------------------------------------------------------------------


async def _require_table_groundable(
    conn: "Connection", term_id: int, table_id: int, request: Request
) -> None:
    """The curation gates a grounding passes, the column-ref move's: the table's domain decides
    whether the caller may touch that table at all, and the term is gated by the curation rule."""
    from provisa.api.admin.domain_guard import DomainLookupError, table_domain

    from provisa.api.admin.read_rights import reader_for_request

    if not await glossary_repo.term_exists(conn, term_id):
        raise ApiError(404, "glossary.term_not_found", f"term {term_id} not found")
    try:
        domain = await table_domain(conn, table_id)
    except DomainLookupError as exc:
        raise ApiError(404, "glossary.table_not_found", f"table {table_id} not found") from exc
    # REQ-2152: a table the caller is served no column of is answered as one that does not exist.
    if not reader_for_request(request).column(table_id, None):
        raise ApiError(404, "glossary.table_not_found", f"table {table_id} not found")
    _require_domain(request, domain)
    await _require_term_curatable(conn, term_id, request)


async def _require_releasable(
    conn: "Connection", release: "list[tuple[int, str]]", request: Request
) -> None:
    """Each column a grounding releases (REQ-2141 amended 2026-12-07) passes the ref move's gates:
    its table's domain is the caller's to curate, and a column the caller is not served is
    answered as missing (REQ-2152)."""
    from provisa.api.admin.domain_guard import DomainLookupError, table_domain
    from provisa.api.admin.read_rights import reader_for_request

    reader = reader_for_request(request)
    for table_id, column_name in release:
        try:
            domain = await table_domain(conn, table_id)
        except DomainLookupError as exc:
            raise ApiError(404, "glossary.ref_not_found", "physical ref not found") from exc
        if not reader.column(table_id, column_name):
            raise ApiError(404, "glossary.ref_not_found", "physical ref not found")
        _require_domain(request, domain)


async def ground_term_table(
    conn: "Connection",
    term_id: int,
    table_id: int,
    request: Request,
    *,
    release: "list[tuple[int, str]] | None" = None,
    resolve: "dict[str, Any] | None" = None,
) -> None:
    """Gate and ground, shared by the route and the MCP tool. ``release``: the term's columns that
    leave it with the grounding, held by no term (REQ-2141 amended 2026-12-07). A release that
    takes a restricting tag off a column is undone unless ``resolve`` confirms each lost tag
    (``confirm_tag_loss``), as a ref move is (REQ-2145)."""
    await _require_table_groundable(conn, term_id, table_id, request)
    released = release or []
    await _require_releasable(conn, released, request)
    from provisa.core.term_tags import (
        TagLossRefused,
        TermTagRefused,
        inherited_snapshot,
        tag_changes_of_moves,
    )

    told = resolve or {}
    confirmed = _confirmed_tag_loss(told)
    try:
        async with conn.transaction():
            table_ids = {t for t, _ in released}
            tags_before = await inherited_snapshot(conn, table_ids) if released else {}
            await glossary_repo.ground_table(conn, term_id, table_id, release=released)
            if released:
                await tag_changes_of_moves(
                    conn,
                    tags_before,
                    table_ids,
                    confirm_tag_loss=confirmed,
                    carry_tags=bool(told.get("carry_tags")),
                )
    except TagLossRefused as exc:
        raise ApiError(409, exc.code, str(exc), columns=exc.columns) from exc
    except TermTagRefused as exc:
        raise ApiError(409, exc.code, str(exc), **exc.params) from exc
    except glossary_repo.KeyColumnDerived as exc:
        raise ApiError(
            409,
            "glossary.key_column_derived",
            str(exc),
            # "class" is a keyword, so the param is passed by mapping
            **cast("dict[str, Any]", {"column": exc.column, "table": exc.table, "class": exc.cls}),
        ) from exc
    except glossary_repo.TableHasNoPrimaryKey as exc:
        raise ApiError(400, "glossary.table_no_primary_key", str(exc), table=exc.table) from exc
    except glossary_repo.TableExcludedFromOntology as exc:  # REQ-2141 (amended 2026-12-08)
        raise ApiError(400, exc.code, str(exc), table=exc.table, domain=exc.domain) from exc
    except glossary_repo.TermIsProperty as exc:
        from provisa.api.admin.read_rights import reader_for_request, told_glossary_refusal

        # REQ-2152: only the columns the caller reads are named.
        said, columns = await told_glossary_refusal(conn, reader_for_request(request), exc)
        raise ApiError(
            409,
            "glossary.term_is_property",
            said,
            term=exc.term,
            columns=columns,
        ) from exc
    except glossary_repo.TableAlreadyGrounded as exc:
        raise ApiError(
            409,
            "glossary.table_already_grounded",
            str(exc),
            table=exc.table,
            term_id=exc.term_id,
            term_name=exc.term_name,
        ) from exc
    except ValueError as exc:
        # A released column the term does not hold (glossary_repo._release_refs).
        raise ApiError(400, "glossary.invalid", str(exc)) from exc


async def unground_term_table(
    conn: "Connection", term_id: int, table_id: int, request: Request
) -> None:
    """Gate and unground, shared by the route and the MCP tool."""
    await _require_table_groundable(conn, term_id, table_id, request)
    try:
        ungrounded = await glossary_repo.unground_table(conn, term_id, table_id)
    except TableInIdentity as exc:
        raise ApiError(
            409,
            "glossary.table_in_identity",
            str(exc),
            table=exc.table,
            relationship=exc.relationship,
        ) from exc
    if not ungrounded:
        raise ApiError(
            404, "glossary.table_ref_not_found", f"term {term_id} does not ground table {table_id}"
        )


# ---------------------------------------------------------------------------
# Status (REQ-2144): deprecate, retire, restore -- each a curation act with its reason
# ---------------------------------------------------------------------------


_DONE = {
    "approve": "approved",
    "deprecate": "deprecated",
    "retire": "retired",
    "restore": "restored",
}


def _status_refused(exc: "glossary_repo.StatusRefused") -> ApiError:
    return ApiError(400, f"glossary.{exc.code}", str(exc), **exc.params)


def _iso_date(raw: Any) -> "_date | None":
    import datetime

    if raw is None:
        return None
    try:
        return datetime.date.fromisoformat(str(raw))
    except ValueError as exc:
        raise ApiError(
            400,
            "glossary.retire_on_invalid",
            f"retire_on {raw!r} is not an ISO date",
            retire_on=raw,
        ) from exc


async def change_status(
    conn: "Connection", term_id: int, action: str, body: dict, request: Request
) -> list[dict]:
    """Gate and apply one status action, shared by the routes and the MCP tools. A retirement's
    move of the term's columns and tables to its successor goes through the tag move check
    (REQ-2145, term_tags): its summary of what each moved column's tags did is returned."""
    from datetime import date

    from provisa.core.term_tags import (
        TagLossRefused,
        TermTagRefused,
        inherited_snapshot,
        tag_changes_of_moves,
    )

    await _require_term_curatable(conn, term_id, request)
    by = _caller_id(request)
    changes: list[dict] = []
    try:
        if action == "approve":
            await glossary_repo.approve_term(conn, term_id, by=by)
        elif action == "deprecate":
            await glossary_repo.deprecate_term(
                conn,
                term_id,
                reason=body.get("reason"),
                retire_on=_iso_date(body.get("retire_on")),
                by=by,
                today=date.today(),
            )
        elif action == "retire":
            successor = body.get("successor")
            confirmed = _confirmed_tag_loss(body)
            async with conn.transaction():
                tags_before = await inherited_snapshot(conn)
                await glossary_repo.retire_term(
                    conn,
                    term_id,
                    reason=body.get("reason"),
                    successor=None if successor is None else int(successor),
                    by=by,
                )
                changes = await tag_changes_of_moves(
                    conn,
                    tags_before,
                    confirm_tag_loss=confirmed,
                    carry_tags=bool(body.get("carry_tags")),
                )
        else:
            assert action == "restore"
            await glossary_repo.restore_term(conn, term_id, by=by)
    except glossary_repo.StatusRefused as exc:
        raise _status_refused(exc) from exc
    except glossary_repo.TermNotFound as exc:
        raise ApiError(404, "glossary.term_not_found", str(exc)) from exc
    except TagLossRefused as exc:
        raise ApiError(409, exc.code, str(exc), columns=exc.columns) from exc
    except TermTagRefused as exc:
        raise ApiError(409, exc.code, str(exc), **exc.params) from exc
    return changes


async def _status_route(request: Request, term_id: int, action: str) -> dict:
    org_id = require_active_org_id(request)
    body = await request.json() if action not in ("restore", "approve") else {}
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        if not await glossary_repo.term_exists(_conn, term_id):
            raise ApiError(404, "glossary.term_not_found", f"term {term_id} not found")
        changes = await change_status(_conn, term_id, action, body, request)
        status = (await glossary_repo.term_statuses(_conn))[term_id]
    await _notify(org_id, f"ontology term {_DONE[action]}")
    await embed_terms(org_id)
    return {"ok": True, "term_id": term_id, "status": status, "tag_changes": changes}


@router.post("/terms/{term_id}/approve")
async def approve_term(request: Request, term_id: int) -> dict:
    """Approve a draft term (REQ-1387): it needs a definition. With an ``Idempotency-Key``, a
    repeat is answered with the first result (REQ-2216)."""
    from provisa.api.idempotency import once

    _require_glossary_rw(request)
    return await once(await _pool(), request, lambda: _status_route(request, term_id, "approve"))


@router.get("/approvable")
async def list_approvable(request: Request) -> list[dict]:
    """The defined, grounded draft terms the caller may curate, which a steward approves together
    (REQ-2144): ``[{term_id, name}]``, by name."""
    _require_glossary_rw(request)
    require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        out = [
            {"term_id": tid, "name": await glossary_repo.term_name(_conn, tid)}
            for tid in await glossary_repo.bulk_approvable(_conn)
            if await _curation_refusal(_conn, tid, request) is None
        ]
    return sorted(out, key=lambda t: t["name"])


@router.post("/approve")
async def bulk_approve(request: Request) -> dict:
    """Approve defined, grounded draft terms together (REQ-2144): {term_ids}. One that is not
    such a term, or not the caller's to curate, refuses the whole batch."""
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    body = await request.json()
    term_ids = _list_field(body.get("term_ids"), "term_ids", "term ids", _id)
    if not term_ids:
        raise ApiError(400, "glossary.term_ids_required", "name the terms to approve")
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        for tid in term_ids:
            await _require_term_curatable(_conn, tid, request)
        try:
            approved = await glossary_repo.bulk_approve(_conn, term_ids, by=_caller_id(request))
        except glossary_repo.StatusRefused as exc:
            raise _status_refused(exc) from exc
    await _notify(org_id, "ontology terms approved")
    await embed_terms(org_id)
    return {"ok": True, "approved": approved}


@router.get("/terms/{term_id}/impact")
async def preview_impact(
    request: Request,
    term_id: int,
    action: str,
    successor: int | None = None,
    table_id: int | None = None,
    column_name: str | None = None,
) -> dict:
    """What approving, retiring or binding a term would change, changing nothing (REQ-2144):
    the terms becoming grounded, pending or not grounded, and the tables agents gain or lose a
    path to."""
    _require_glossary_read(request)
    require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _require_term_readable(_conn, term_id, request)
        try:
            found = await glossary_repo.impact(
                _conn,
                action,
                term_id,
                successor=successor,
                table_id=table_id,
                column_name=column_name,
            )
        except glossary_repo.ImpactRefused as exc:
            raise ApiError(400, f"glossary.{exc.code}", str(exc), **exc.params) from exc
        except glossary_repo.TermNotFound as exc:
            raise ApiError(404, "glossary.term_not_found", str(exc)) from exc
        return await _named_readable(_conn, request, found)


async def _named_readable(
    conn: "Connection", request: Request, found: dict, *, in_health: bool = False
) -> dict:
    """``found`` with each list of ``{term_id, name}`` narrowed to the terms the caller reads; a
    count stays a count. ``in_health``: Context Health's read, which also leaves out a term of the
    system domains only (REQ-1387, amended 2026-12-15: provisa.core.health_scope)."""
    scopes = await glossary_repo.term_domains(conn)
    allowed = _authority(request)

    from provisa.core.glossary import readable_term
    from provisa.core.health_scope import health_scope

    def kept(term_id: int) -> bool:
        scope = scopes.get(term_id, set())
        return readable_term(allowed, scope) and (not in_health or health_scope(scope))

    def keep(items: list) -> list:
        return [i for i in items if kept(i["term_id"])]

    return {k: keep(v) if isinstance(v, list) else v for k, v in found.items()}


@router.get("/stewardship")
async def stewardship(request: Request) -> dict:
    """The stewardship summary (REQ-2144): the terms agents can see, the grounded_pending terms
    each waiting on one approval, and the approved terms that reach no data -- each narrowed to
    the terms the caller reads. Context Health's summary: no term of the system domains only
    (REQ-1387, amended 2026-12-15)."""
    _require_glossary_read(request)
    require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        return await _named_readable(
            _conn, request, await glossary_repo.stewardship_summary(_conn), in_health=True
        )


@router.get("/entries")
async def glossary_entries(request: Request) -> dict:
    """The Glossary page (REQ-2259): the approved terms the caller reads, with their names,
    definitions, domains and when each last changed (an ISO time, the recent-change sort), and the
    a-kind-of, see-also and also-called edges between them. No
    grounding, provenance, tags or status: the page shows none of them."""
    _require_glossary_read(request)
    require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        return await glossary_repo.glossary_entries(
            cast("Connection", conn), _view_scope(request, None)
        )


async def _term_ids_by_name(conn: "Connection") -> dict[str, int]:
    from sqlalchemy import select

    from provisa.core.schema_org import glossary_terms as gt

    rows = (await conn.execute_core(select(gt.c.id, gt.c.name))).fetchall()
    return {r.name: r.id for r in rows}


@router.get("/drift")
async def ontology_drift(
    request: Request, domains: Annotated[list[str] | None, Query()] = None
) -> dict:
    """The Ontology quality report's drift (REQ-1386): the terms that lost or gained grounding
    since the previous period, computed from the environment's repository. Narrowed to the terms
    the caller reads, counts included. A term that no longer exists has no domains to read it by:
    only a caller limited to no domains is told of it. REQ-2259 (amended 2026-12-04): and to the
    terms of the navbar's selected ``domains``; a term that no longer exists has none to be
    selected by, so it is told only with no narrowing. REQ-1387 (amended 2026-12-15): never a
    term of the system domains only (provisa.core.health_scope)."""
    from provisa.api.admin.view_domains import in_view, selection
    from provisa.core.health_scope import health_scope

    from provisa.core import term_drift
    from provisa.core.environments import PROD
    from provisa.core.glossary import readable_term
    from provisa.core.request_context import current_env

    _require_glossary_read(request)
    org_id = require_active_org_id(request)
    env = current_env.get() or PROD
    found = await asyncio.to_thread(term_drift.drift, org_id, env)
    if not found["has_history"]:
        return found
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        ids = await _term_ids_by_name(_conn)
        scopes = await glossary_repo.term_domains(_conn)
    allowed = _authority(request)
    selected = selection(domains)

    def told(name: str) -> bool:
        if name not in ids:
            return allowed is None and selected is None
        scope = scopes.get(ids[name], set())
        return health_scope(scope) and readable_term(allowed, scope) and in_view(selected, scope)

    rows = [{**t, "term_id": ids.get(t["name"])} for t in found["terms"] if told(t["name"])]
    return {**found, "terms": rows, "counts": term_drift.counted(rows)}


@router.post("/terms/{term_id}/deprecate")
async def deprecate_term(request: Request, term_id: int) -> dict:
    """Deprecate an approved term: {reason, retire_on?}, retired on retire_on."""
    _require_glossary_rw(request)
    return await _status_route(request, term_id, "deprecate")


@router.post("/terms/{term_id}/retire")
async def retire_term(request: Request, term_id: int) -> dict:
    """Retire a term: {reason, successor?, confirm_tag_loss?, carry_tags?}. Its columns and
    tables move to the successor (required when it has any), which gets the REPLACES edge."""
    _require_glossary_rw(request)
    return await _status_route(request, term_id, "retire")


@router.post("/terms/{term_id}/restore")
async def restore_term(request: Request, term_id: int) -> dict:
    """Clear a retirement or a curator's deprecation."""
    _require_glossary_rw(request)
    return await _status_route(request, term_id, "restore")


@router.get("/terms/{term_id}/applied-history")
async def applied_history(request: Request, term_id: int) -> dict:
    """A retired term's column and table refs as of the model-store commit before its
    retirement (REQ-2144), read from the environment's repository. A term whose history holds no
    retirement is a normal case, answered with the same shape emptied: ``retired_in`` and ``as_of``
    null, ``columns`` and ``tables`` empty."""
    from provisa.core.environments import PROD
    from provisa.core.request_context import current_env
    from provisa.core.term_history import applied_history as read_history

    _require_glossary_read(request)
    org_id = require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _require_term_readable(_conn, term_id, request)
        term = await glossary_repo.get_term(_conn, term_id)
    if term is None:
        raise ApiError(404, "glossary.term_not_found", f"term {term_id} not found")
    history = read_history(org_id, current_env.get() or PROD, term_id, term["name"])
    if history is None:
        return {"retired_in": None, "as_of": None, "columns": [], "tables": []}
    return await _history_as_read(request, history)


async def _history_as_read(request: Request, history: dict) -> dict:
    """``history`` with only the refs its caller reads (REQ-2152): a table path is told when the
    table it names now is one the caller is served a column of, a column ref when the caller is
    served that column. A path naming no table now cannot be told of, and is left out."""
    from sqlalchemy import select

    from provisa.api.admin.read_rights import reader_for_request
    from provisa.core.env_files import table_path
    from provisa.core.schema_org import registered_tables as rt

    reader = reader_for_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        rows = (
            await conn.execute_core(select(rt.c.id, rt.c.domain_id, rt.c.table_name, rt.c.alias))
        ).fetchall()
    by_path = {table_path(r.domain_id, r.alias or r.table_name): r.id for r in rows}
    return {
        **history,
        "columns": [
            c
            for c in history["columns"]
            if c["table"] in by_path and reader.column(by_path[c["table"]], c["column"])
        ],
        "tables": [
            t for t in history["tables"] if t in by_path and reader.column(by_path[t], None)
        ],
    }


@router.get("/findings")
async def list_findings(request: Request) -> list[dict]:
    """What a curator should look at, for the caller's domains (REQ-2146): each term with its
    findings, ``[{kind, message, params}]``. It reports; it changes nothing."""
    from provisa.core.glossary import readable_term
    from provisa.core.glossary_findings import findings

    _require_glossary_read(request)
    require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        return await term_findings(_conn, _authority(request), findings, readable_term)


async def term_findings(
    conn: "Connection", allowed: Any, findings: Any, readable: Any
) -> list[dict]:
    """The findings of the terms ``allowed`` reads, with their names, by name -- shared by the
    route and the MCP tool."""
    from sqlalchemy import select

    from provisa.core.schema_org import glossary_terms

    found = await findings(conn)
    if not found:
        return []
    scopes = await glossary_repo.term_domains(conn)
    names = {
        r.id: r.name
        for r in (
            await conn.execute_core(
                select(glossary_terms.c.id, glossary_terms.c.name).where(
                    glossary_terms.c.id.in_(sorted(found))
                )
            )
        ).fetchall()
    }
    return sorted(
        (
            {"term_id": term_id, "term": names[term_id], "findings": items}
            for term_id, items in found.items()
            if allowed is None or readable(allowed, scopes.get(term_id, set()))
        ),
        key=lambda t: t["term"],
    )


@router.get("/terms/{term_id}/tables")
async def list_term_tables(request: Request, term_id: int) -> list[dict]:
    _require_glossary_read(request)
    require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _require_term_readable(_conn, term_id, request)
        try:
            grounds = await glossary_repo.term_tables(_conn, term_id)
        except glossary_repo.TermNotFound as exc:
            raise ApiError(404, "glossary.term_not_found", str(exc)) from exc
    from provisa.api.admin.read_rights import reader_for_request

    # REQ-2152: only the tables the caller is served a column of.
    reader = reader_for_request(request)
    return [t for t in grounds if reader.column(t["table_id"], None)]


@router.get("/terms/{term_id}/class-tables")
async def list_class_tables(request: Request, term_id: int) -> list[dict]:
    """For each table the caller is served, whether the term can be its Class and the columns
    that block it (REQ-2141 amended 2026-12-05): the term editor offers Grounded in tables on the
    rule the grounding itself is refused by. ``groundable`` is the answer; ``blocking`` names only
    the columns the caller reads (REQ-2152), and ``unread`` counts the others."""
    _require_glossary_read(request)
    require_active_org_id(request)
    from provisa.api.admin.read_rights import reader_for_request

    reader = reader_for_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _require_term_readable(_conn, term_id, request)
        try:
            found = await glossary_repo.class_tables(_conn, term_id)
        except glossary_repo.TermNotFound as exc:
            raise ApiError(404, "glossary.term_not_found", str(exc)) from exc
    out = []
    for t in found:
        if not reader.column(t["table_id"], None):
            continue
        told = [c for c in t["blocking"] if reader.column(c["table_id"], c["column_name"])]
        out.append(
            {
                "table_id": t["table_id"],
                "keyed": t["keyed"],
                "groundable": t["keyed"] and not t["blocking"],
                "blocking": told,
                "unread": len(t["blocking"]) - len(told),
            }
        )
    return out


@router.get("/terms/{term_id}/class-properties")
async def class_properties(request: Request, term_id: int) -> dict:
    """REQ-2141 (amended 2026-12-07, CLASSES AND PROPERTIES SHOWN): what a term's card and its page
    list. ``classes``: the Classes a Property is a Property of. ``properties``: a Class's Properties,
    each the Property term naming it (``term_id``) or, where none does, its column. ``refers_to`` and
    ``referred_to_by``: the Classes related to it. Whole lists, of what the caller reads (REQ-2152):
    a column it is not served lists nothing, a Class it does not read is left out, and a Property
    term it does not read is named by its column."""
    _require_glossary_read(request)
    require_active_org_id(request)
    from provisa.api.admin.read_rights import reader_for_request
    from provisa.core.class_attributes import (
        class_attribute_columns,
        property_classes,
        related_classes,
    )

    reader = reader_for_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        if not await glossary_repo.term_exists(_conn, term_id):
            raise ApiError(404, "glossary.term_not_found", f"term {term_id} not found")
        await _require_term_readable(_conn, term_id, request)
        scopes = await glossary_repo.term_domains(_conn)
        attributes = await class_attribute_columns(_conn, term_id)
        classes = await property_classes(_conn, term_id)
        related = await related_classes(_conn, term_id)

    def reads(term: int) -> bool:
        return reader.term(scopes.get(term, set()))

    properties: dict[object, dict] = {}
    for a in attributes:
        if not reader.column(a.table_id, a.column_name):
            continue
        named = a.property_term_id is not None and reads(a.property_term_id)
        # One Property over several of the Class's tables is one entry.
        properties.setdefault(
            a.property_term_id if named else (a.table_id, a.column_name),
            {
                "term_id": a.property_term_id if named else None,
                "name": a.property_term if named else None,
                "table_id": a.table_id,
                "table_name": a.table_name,
                "alias": a.table_alias,
                "domain_id": a.domain_id,
                "column_name": a.column_name,
                "column_alias": a.column_alias,
            },
        )

    def once(found: "Iterable[PropertyClass | RelatedClass]") -> list[dict]:
        return [
            {"term_id": i, "name": n}
            for i, n in dict.fromkeys(
                (c.term_id, c.name)
                for c in found
                if reads(c.term_id) and reader.column(c.table_id, c.column_name)
            )
        ]

    shown = [r for r in related if reader.column(r.target_table_id, None)]
    return {
        "classes": once(classes),
        "properties": list(properties.values()),
        "refers_to": once(r for r in shown if r.direction == "refers_to"),
        "referred_to_by": once(r for r in shown if r.direction == "referred_to_by"),
    }


@router.post("/terms/{term_id}/tables")
async def add_term_table(request: Request, term_id: int) -> dict:
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    body = await request.json()
    table_id = int(body["table_id"])
    # REQ-2141 (amended 2026-12-07): the term's columns the grounding releases, if any.
    release = _list_field(
        body.get("release"),
        "release",
        "{table_id, column_name} columns",
        lambda r: (_id(r["table_id"]), _text(r["column_name"])),
    )
    resolve = {k: body[k] for k in ("confirm_tag_loss", "carry_tags") if k in body}
    pool = await _pool()
    async with pool.acquire() as conn:
        await ground_term_table(
            cast("Connection", conn), term_id, table_id, request, release=release, resolve=resolve
        )
    await _notify(org_id, "ontology table grounded")
    return {"ok": True, "term_id": term_id, "table_id": table_id}


@router.delete("/terms/{term_id}/tables/{table_id}")
async def remove_term_table(request: Request, term_id: int, table_id: int) -> dict:
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        await unground_term_table(cast("Connection", conn), term_id, table_id, request)
    await _notify(org_id, "ontology table ungrounded")
    return {"ok": True}


# ---------------------------------------------------------------------------
# Value refs (REQ-2385, amended 2026-12-08): a term bound to one value of a column
# ---------------------------------------------------------------------------


async def _require_value_bindable(
    conn: "Connection", term_id: int, table_id: int, column_name: str, request: Request
) -> None:
    """The column-ref move's gates: the column's table's domain is the caller's to curate, a
    column the caller is not served is answered as missing (REQ-2152), and the term is gated by
    the curation rule."""
    from provisa.api.admin.domain_guard import DomainLookupError, table_domain
    from provisa.api.admin.read_rights import reader_for_request

    if not await glossary_repo.term_exists(conn, term_id):
        raise ApiError(404, "glossary.term_not_found", f"term {term_id} not found")
    try:
        domain = await table_domain(conn, table_id)
    except DomainLookupError as exc:
        raise ApiError(404, "glossary.ref_not_found", "physical ref not found") from exc
    if not reader_for_request(request).column(table_id, column_name):
        raise ApiError(404, "glossary.ref_not_found", "physical ref not found")
    _require_domain(request, domain)
    await _require_term_curatable(conn, term_id, request)


@router.get("/terms/{term_id}/values")
async def list_term_values(request: Request, term_id: int) -> list[dict]:
    """The column values the term is bound to (REQ-2385), those of columns the caller is served."""
    _require_glossary_read(request)
    require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _require_term_readable(_conn, term_id, request)
        values = await glossary_repo.term_value_refs(_conn, term_id)
    from provisa.api.admin.read_rights import reader_for_request

    reader = reader_for_request(request)  # REQ-2152
    return [v for v in values if reader.column(v["table_id"], v["column_name"])]


@router.post("/terms/{term_id}/values")
async def bind_term_value(request: Request, term_id: int) -> dict:
    """Bind the term to one value of a column (REQ-2385): accepted only while the whole column is
    bound to a term this one is VALID_VALUE_OF, and one term per column value."""
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    body = await request.json()
    table_id = int(body["table_id"])
    column_name = str(body["column_name"])
    value = str(body["value"])
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _require_value_bindable(_conn, term_id, table_id, column_name, request)
        try:
            await glossary_repo.bind_value(_conn, term_id, table_id, column_name, value)
        except glossary_repo.ValueColumnNotBound as exc:
            raise ApiError(
                409,
                "glossary.value_column_not_bound",
                str(exc),
                table=exc.table,
                column=exc.column,
            ) from exc
        except glossary_repo.NotValidValueOf as exc:
            raise ApiError(
                409,
                "glossary.not_valid_value_of",
                str(exc),
                term=exc.term,
                column_term=exc.column_term,
                column=exc.column,
            ) from exc
        except glossary_repo.ValueAlreadyBound as exc:
            raise ApiError(
                409,
                "glossary.value_already_bound",
                str(exc),
                column=exc.column,
                value=exc.value,
                term_id=exc.term_id,
                term_name=exc.term_name,
            ) from exc
    await _notify(org_id, "ontology value bound")
    return {
        "ok": True,
        "term_id": term_id,
        "table_id": table_id,
        "column_name": column_name,
        "value": value,
    }


@router.delete("/terms/{term_id}/values")
async def unbind_term_value(
    request: Request,
    term_id: int,
    table_id: Annotated[int, Query()],
    column_name: Annotated[str, Query()],
    value: Annotated[str, Query()],
) -> dict:
    """Take the term off one value of a column (REQ-2385)."""
    _require_glossary_rw(request)
    org_id = require_active_org_id(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        _conn = cast("Connection", conn)
        await _require_value_bindable(_conn, term_id, table_id, column_name, request)
        if not await glossary_repo.unbind_value(_conn, term_id, table_id, column_name, value):
            raise ApiError(
                404,
                "glossary.value_ref_not_found",
                f"term {term_id} is not bound to {value!r} of column {column_name}",
            )
    await _notify(org_id, "ontology value unbound")
    return {"ok": True}


async def tag_term(  # REQ-2145
    conn: "Connection", request: Request, term_id: int, tag_id: str, reason: str | None
) -> int:
    """Put tag ``tag_id`` on term ``term_id`` for a caller who may curate the term and assign the
    tag: a sensitive tag needs sensitive_data in the domains of the columns the term holds. Refused
    unless the term is defined, in service and a Property. Returns how many columns the tag now
    covers through it."""
    from provisa.api.admin.capabilities import (
        require_capability_request,
        require_right_in_domains_request,
    )
    from provisa.api.admin.schema_mutation import store_tag_assignment
    from provisa.core.models import TagAssignment
    from provisa.core.repositories import tag as tag_repo
    from provisa.core.term_tags import FLOWING_TAGS, TermTagRefused, refuse_term_tag
    from provisa.security.sensitive import SENSITIVE_DATA

    await _require_term_curatable(conn, term_id, request)
    tag_row = await tag_repo.get(conn, tag_id)
    if tag_row is None:
        raise ApiError(404, "schema.tag_not_found", f"Tag {tag_id!r} not found", tag=tag_id)
    # A sensitive tag hides the term's columns only when it flows to them (REQ-2145).
    if tag_row["sensitive"] and tag_row["id"] in FLOWING_TAGS:
        domains = (await glossary_repo.term_domains(conn)).get(term_id, set())
        require_right_in_domains_request(request, SENSITIVE_DATA, domains)
    else:
        require_capability_request(request, Capability.TABLE_REGISTRATION.value)
    try:
        await refuse_term_tag(conn, term_id, tag_id)
    except TermTagRefused as refused:
        raise ApiError(409, refused.code, str(refused), **refused.params) from refused
    model = TagAssignment(
        tag_id=tag_id,
        object_type="term",
        term_id=term_id,
        reason=(reason or "").strip() or None,
    )
    refused = await store_tag_assignment(conn, model, tag_row)
    if refused is not None:
        raise ApiError(400, refused.code or "schema.tag_refused", refused.message)
    return await glossary_repo.term_column_count(conn, term_id)


async def untag_term(  # REQ-2145
    conn: "Connection", request: Request, term_id: int, tag_id: str
) -> bool:
    """Take tag ``tag_id`` off term ``term_id``, under the rights :func:`tag_term` asks."""
    from provisa.api.admin.capabilities import (
        require_capability_request,
        require_right_in_domains_request,
    )
    from provisa.core.repositories import tag as tag_repo
    from provisa.security.sensitive import SENSITIVE_DATA

    await _require_term_curatable(conn, term_id, request)
    tag_row = await tag_repo.get(conn, tag_id)
    if tag_row is not None and tag_row["sensitive"]:
        domains = (await glossary_repo.term_domains(conn)).get(term_id, set())
        require_right_in_domains_request(request, SENSITIVE_DATA, domains)
    else:
        require_capability_request(request, Capability.TABLE_REGISTRATION.value)
    return await tag_repo.unassign(conn, tag_id, f"term:{term_id}")
