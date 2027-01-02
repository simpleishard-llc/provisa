# Copyright (c) 2026 Kenneth Stott
# Canary: 6a1d2c4e-8f3b-4a7d-9c5e-2b0f4e8d1a73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 admin surface: entities found in text.

* the statistical entity types' setting -- each type a built-in text entity with its handling and
  the table-based entity it also resolves against; read by anyone reaching the Entities domain,
  changed by the org's administrators (``org_settings``);
* the scanner's status line, and a scan on demand (an Entities steward);
* the found ontology edges a caller may see, each promoted or excluded by an Entities steward, and
  drilled down to its rows through the link table's governance as the caller;
* the names the model found for the text entities, those offered for review approved or rejected
  by an Entities steward (an approval refreshes the text entity's hub).
"""

# Requirements: REQ-2282

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Request

from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin._platform_guard import has_right, require_org_settings
from provisa.api.admin.capabilities import allowed_domains_request
from provisa.api.admin.entities_router import (
    _input_judge,
    _is_steward,
    _refused_to,
    _require_reader,
    _require_steward,
)
from provisa.api.errors import ApiError
from provisa.entities.model import EntityRefused
from provisa.entities.text import decisions, found, type_entities
from provisa.entities.text.builtin import BY_ENTITY, TYPES
from provisa.entities.text.matcher import TextScanUnavailable
from provisa.entities.text.scanner import TextScanFailed
from provisa.entities.text.ner import (
    DEFAULT_BUDGET,
    DEFAULT_INTERVAL_MINUTES,
    HANDLINGS,
    PLACEMENTS,
    SETTINGS_KEY,
    SettingRefused,
    TextScanSettings,
    parse_settings,
)
from provisa.security.rights import Capability

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

router = APIRouter(prefix="/admin/entity-text", tags=["admin", "entities"])


async def _pool() -> "Database":
    from provisa.api.app import state

    assert state.model_db is not None
    return state.model_db


def _by(request: Request) -> str | None:
    return getattr(getattr(request.state, "identity", None), "user_id", None)


def _settings_view(settings: Any, names: list[str], can_edit: bool) -> dict:
    """Each type: its entity key (``text_<type>``), the entity in service whose rows its names are
    (none before a name is added), the model's labels it gathers, its handling and the entities it
    also resolves against; the entities it may resolve against."""
    return {
        "types": [
            {
                "type": t.key,
                "entity": t.entity,
                "own": settings.own.get(t.key),
                "labels": list(t.labels),
                "handling": settings.types[t.key].handling,
                "resolve_against": list(settings.types[t.key].resolve_against),
            }
            for t in TYPES
        ],
        "placement": settings.placement,
        "budget": settings.budget,
        "interval_minutes": settings.interval_minutes,
        "handlings": list(HANDLINGS),
        "placements": list(PLACEMENTS),
        "entities": names,
        "can_edit": can_edit,
    }


@router.get("/settings")
async def get_settings(request: Request) -> dict:
    from provisa.api._entity_text import load_settings
    from provisa.entities import store

    _require_reader(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        try:
            settings = await load_settings(c)
        except SettingRefused as exc:
            # The stored setting is not one the setting takes (it predates its shape): refused by
            # name, as a save of it would be.
            error = ApiError(409, exc.code, str(exc))
            error.params = dict(exc.params)
            raise error from exc
        names = [e["name"] for e in await store.list_entities(c)]
    return _settings_view(settings, names, has_right(request, Capability.ORG_SETTINGS.value))


@router.put("/settings")
async def put_settings(request: Request) -> dict:
    """Replace the org's setting: each type's handling and the entity it also resolves against,
    the placement and its budget, and the minutes between scans, which the running schedule
    takes at once. Refused by name when a part is not one the setting takes."""
    from provisa.api.model_reload import reschedule_text_scan
    from provisa.core.org_settings import write_org_overrides
    from provisa.core.request_context import active_env, require_current_org
    from provisa.entities import store

    require_active_org_id(request)
    require_org_settings(request)
    body = await request.json()
    types = {
        t["type"]: {"handling": t["handling"], "resolve_against": t.get("resolve_against") or []}
        for t in body.get("types") or []
    }
    placement = body.get("placement") or "server"
    block = {
        "types": types,
        "placement": placement,
        "budget": {placement: body.get("budget", DEFAULT_BUDGET[placement])},
        "interval_minutes": body.get("interval_minutes", DEFAULT_INTERVAL_MINUTES),
    }
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        names = [e["name"] for e in await store.list_entities(c)]
        own = await type_entities.in_service(c)
    try:
        settings = replace(parse_settings(block, names), own=own)
    except SettingRefused as exc:
        error = ApiError(400, exc.code, str(exc))
        error.params = dict(exc.params)
        raise error from exc
    await write_org_overrides(pool, {SETTINGS_KEY: block}, updated_by=_by(request) or "anonymous")
    await reschedule_text_scan(require_current_org(), active_env())
    return _settings_view(settings, names, True)


@router.get("/status")
async def get_status(request: Request) -> dict:
    from provisa.api import _entity_text

    _require_reader(request)
    return {**await _entity_text.status(), "can_scan": _is_steward(request)}


@router.post("/scan")
async def scan(request: Request) -> dict:
    """Scan one table's tagged text (or one column of it, or every tagged item) now, outside the
    budget; the status after."""
    from provisa.api import _entity_text

    _require_steward(request)
    body = await request.json() if await request.body() else {}
    try:
        line = await _entity_text.scan_now(body.get("table_id"), body.get("column_name"))
    except TextScanUnavailable as exc:
        raise ApiError(409, "entity_text.unavailable", str(exc)) from exc
    except TextScanFailed as exc:
        raise ApiError(500, "entity_text.scan_failed", str(exc)) from exc
    return {**await _entity_text.status(), "line": line, "can_scan": True}


def _target_judge(request: Request):
    """Whether the caller sees a found edge's table (``<id>``) or column (``<id>.<column>``)."""
    from provisa.api.app import state
    from provisa.security.rights import acting_claims, column_served

    identity = getattr(request.state, "identity", None)
    role_ids = [c.split(":", 1)[0] for c in acting_claims(identity)] if identity else []
    roles = [state.roles[r] for r in role_ids if r in state.roles]
    by_id = {t["id"]: t for t in state.tables}

    def sees(key: str) -> bool:
        table_id, _, column = key.partition(".")
        table = by_id.get(int(table_id))
        if table is None:
            return False
        return any(
            column_served(role, table["domain_id"], c, reaches=True)
            for c in table["columns"]
            if not column or c["column_name"] == column
            for role in roles
        )

    return sees


def _edge_view(edge: dict) -> dict:
    return {
        k: edge[k]
        for k in (
            "id",
            "source_domain",
            "source_table",
            "source_column",
            "section_id",
            "target_kind",
            "target_key",
            "entity",
            "score",
            "mentions",
            "curation_state",
            "reason",
        )
    }


@router.get("/edges")
async def list_edges(request: Request) -> dict:
    """The found and curated edges the caller may see: it reads the text and, for a table or
    column target, sees that table or column. REQ-2281 (amended 2026-12-14): its score and count are
    drawn from every row of the text, so it is shown only to a caller reading the text column whole;
    the others it could see are counted (``hidden_count``)."""
    from provisa.api._entity_admission import kept_reads
    from provisa.entities.text.governance import visible_edge

    _require_reader(request)
    allowed = allowed_domains_request(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        edges = await found.list_edges(cast("Connection", conn))
        reads = await kept_reads(cast("Connection", conn), request.state.role)
    sees_column = _input_judge(request)
    sees_target = _target_judge(request)
    seen = [
        e
        for e in edges
        if visible_edge(
            e,
            reads_domain=lambda d: allowed is None or d in allowed,
            sees_column=sees_column,
            sees_target=sees_target,
        )
    ]
    shown = [
        e for e in seen if reads.named(e["source_domain"], e["source_table"], [e["source_column"]])
    ]
    await reads.approved("FOUND EDGES")
    return {
        "can_decide": _is_steward(request),
        "edges": [_edge_view(e) for e in shown],
        "hidden_count": len(seen) - len(shown),
    }


async def _decide(request: Request, edge_id: int, curation_state: str) -> dict:
    _require_steward(request)
    body = await request.json() if await request.body() else {}
    pool = await _pool()
    async with pool.acquire() as conn:
        try:
            await found.decide_edge(
                cast("Connection", conn),
                edge_id,
                curation_state=curation_state,
                reason=body.get("reason"),
                by=_by(request),
            )
        except found.EdgeRefused as exc:
            status = 404 if exc.code == "entity_text.edge_not_found" else 400
            error = ApiError(status, exc.code, str(exc))
            error.params = dict(exc.params)
            raise error from exc
    return {"id": edge_id, "curation_state": curation_state}


@router.post("/edges/{edge_id}/promote")
async def promote_edge(request: Request, edge_id: int) -> dict:
    return await _decide(request, edge_id, found.CURATED)


@router.post("/edges/{edge_id}/exclude")
async def exclude_edge(request: Request, edge_id: int) -> dict:
    return await _decide(request, edge_id, found.EXCLUDED)


@router.get("/edges/{edge_id}/rows")
async def edge_rows(request: Request, edge_id: int) -> dict:
    """The link-table rows an edge was aggregated from, read through the link table's governance
    as the caller: a text it cannot read is not among them."""
    from sqlglot import exp

    from provisa.compiler.naming import domain_to_sql_name
    from provisa.entities.served import link_table
    from provisa.entities.text.mentions import mention_kind
    from provisa.entities.text.patterns import PatternKey
    from provisa.pgwire._pipeline import _execute_plan, _govern_and_route

    _require_reader(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        edge = await found.get_edge(cast("Connection", conn), edge_id)
    if edge is None:
        raise ApiError(404, "entity_text.edge_not_found", f"No found edge {edge_id}", id=edge_id)
    allowed = allowed_domains_request(request)
    if allowed is not None and edge["source_domain"] not in allowed:
        raise ApiError(404, "entity_text.edge_not_found", f"No found edge {edge_id}", id=edge_id)
    kind = mention_kind(PatternKey(edge["target_kind"], edge["target_key"], entity=edge["entity"]))
    sql = (
        exp.select("raw_value", "norm_value", "score")
        .from_(
            exp.table_(
                link_table(edge["source_domain"]).alias,
                db=domain_to_sql_name(edge["source_domain"]),
            )
        )
        .where(
            exp.and_(
                exp.EQ(this=exp.column("entity"), expression=exp.Literal.string(kind)),
                exp.EQ(
                    this=exp.column("hub_key"), expression=exp.Literal.string(edge["target_key"])
                ),
                exp.EQ(
                    this=exp.column("source_ref"),
                    expression=exp.Literal.string(
                        f"{edge['source_table']}.{edge['source_column']}"
                    ),
                ),
            )
        )
        .order_by("raw_value")
        .sql(dialect="postgres")
    )
    result = await _execute_plan(await _govern_and_route(sql, request.state.role))
    return {
        "rows": [
            {"text": raw, "matched": matched, "score": float(score)}
            for raw, matched, score in result.rows
        ]
    }


def _choices(settings: TextScanSettings) -> dict[str, dict]:
    """What a name of each type may be given to, by its text entity: the entities it resolves
    against, in order, and the decision a waiting name is expected to get, none where there is no
    settled answer (REQ-2282, amended 2026-12-26)."""
    out: dict[str, dict] = {}
    for t in TYPES:
        setting = settings.types[t.key]
        entity = settings.expected(setting)
        expected: dict[str, Any] | None = {"decision": decisions.KEEP}
        if settings.ambiguous(setting):
            expected = None
        elif entity is not None:
            expected = {"decision": decisions.ADD, "entities": [entity]}
        out[t.entity] = {
            "own": settings.own.get(t.key),
            "against": [{"entity": e, "open": e in settings.open} for e in setting.resolve_against],
            "expected": expected,
        }
    return out


async def _undecided(conn: "Connection", allowed: "frozenset[str] | None") -> list[dict]:
    """REQ-2282 (amended 2026-12-27, NAME ALREADY TAKEN): each type whose names wait because a term
    of its plain name exists, the terms of that name the caller reads that a steward may use, and
    the name a separate one would take."""
    from provisa.core.glossary import readable_term

    return [
        {
            "type": t.key,
            "entity": t.entity,
            "name": t.term_name,
            "separate": t.separate_name,
            "terms": [
                {
                    "term_id": c.term_id,
                    "name": c.name,
                    "domains": sorted(c.domains),
                    "is_entity": c.is_entity,
                    "open": c.open,
                }
                for c in await type_entities.candidates(conn, t)
                if readable_term(allowed, c.domains)
            ],
        }
        for t in await type_entities.undecided(conn)
    ]


@router.get("/found-values")
async def list_found_values(request: Request) -> dict:
    """The names the model found, by type: approved ones (marked found by the
    model) and those waiting for review, each with its count and examples. REQ-2281 (amended
    2026-12-14): a found name records no text it was found in, so they are shown only to a steward
    who reads every text column one may have come from (scanned now or at a build) whole, once the
    approval hook allows it; the others, and any whose text was not recorded, are counted
    (``hidden_count``)."""
    from provisa.api._entity_admission import kept_reads
    from provisa.api._entity_text import load_settings
    from provisa.entities.text.found import found_texts

    _require_reader(request)
    steward = _is_steward(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        rows = await found.found_values(c)
        reads = await kept_reads(c, request.state.role)
        texts = await found_texts(c) if steward and rows else []
        settings = await load_settings(c) if steward else None
        undecided = await _undecided(c, allowed_domains_request(request)) if steward else []
    shown = [r for r in rows if steward and reads.found_name(r, texts)]
    await reads.approved("FOUND VALUES")
    return {
        "can_decide": steward,
        "choices": {} if settings is None else _choices(settings),
        "undecided": undecided,
        "hidden_count": len(rows) - len(shown),
        "values": [
            {
                **{
                    k: r[k]
                    for k in (
                        "entity",
                        "norm_value",
                        "display_value",
                        "confidence",
                        "mentions",
                        "examples",
                        "approved",
                        "rejected",
                        "alias_of",
                        "resolved_to",
                        "found_by",
                    )
                },
            }
            for r in shown
        ],
    }


@router.post("/found-values/decide")
async def decide_found_values(request: Request) -> dict:
    """Decide the found names ``items``, all of them or, where one is refused, none (REQ-2282,
    amended 2026-12-26). ``decision``: ``keep`` (a row of its type's own entity), ``reject``,
    ``add`` (a row of each of ``entities``) or ``alias`` (of ``canonical``, a name of
    ``entity``)."""
    from provisa.api._entity_tables import after_grounding_change
    from provisa.api._entity_text import load_settings, terms_changed

    _require_steward(request)
    body = await request.json()
    names = [(str(i["entity"]), str(i["norm_value"])) for i in body["items"]]
    decision, by = body["decision"], _by(request)
    if decision not in decisions.DECISIONS or not names:
        raise ApiError(
            400,
            "entity_text.bad_decision",
            f"A decision is one of {', '.join(decisions.DECISIONS)}, on at least one name",
        )
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        held = await type_entities.in_service(c)
        try:
            async with conn.transaction():
                if decision in (decisions.KEEP, decisions.REJECT):
                    changed = await decisions.settle_as_type(
                        c, names, keep=decision == decisions.KEEP, by=by
                    )
                elif decision == decisions.ADD:
                    changed = await decisions.add_to(
                        c, await load_settings(c), names, [str(e) for e in body["entities"]], by=by
                    )
                else:
                    changed = await decisions.alias_of(
                        c,
                        await load_settings(c),
                        names,
                        str(body["entity"]),
                        str(body["canonical"]),
                        by=by,
                    )
        except decisions.NameNotFound as exc:
            raise ApiError(404, "entity_text.value_not_found", str(exc)) from exc
        except EntityRefused as exc:
            raise await _refused_to(request, c, exc) from exc
        made = held != await type_entities.in_service(c)
    # REQ-2282: a name kept or given is a hub row or an alias once the hubs are refreshed, and the
    # next scan links its mentions. The schema is rebuilt before an entity holds one, so its row is
    # judged by the texts it came from from the start (REQ-2281).
    await after_grounding_change(changed)
    if made:
        await terms_changed()
    return {"decided": len(names)}


@router.post("/types/choose")
async def choose_type_entity(request: Request) -> dict:
    """A steward's one choice for a type whose plain name another term holds (REQ-2282, amended
    2026-12-27, NAME ALREADY TAKEN): its names are rows of the existing term ``term_id``'s entity,
    or, with none given, of a separate one named for its origin. The names that waited follow the
    type's setting."""
    from provisa.api._entity_tables import after_grounding_change
    from provisa.api._entity_text import load_settings, terms_changed
    from provisa.core.glossary import readable_term

    _require_steward(request)
    body = await request.json()
    t = BY_ENTITY.get(str(body.get("entity")))
    term_id = body.get("term_id")
    if t is None or not (term_id is None or type(term_id) is int):
        raise ApiError(
            400,
            "entity_text.bad_choice",
            "A choice names a type of name found in text and the id of the term to use, or none",
        )
    allowed = allowed_domains_request(request)
    by = _by(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        readable = {
            x.term_id
            for x in await type_entities.candidates(c, t)
            if readable_term(allowed, x.domains)
        }
        try:
            if term_id is not None and term_id not in readable:
                raise type_entities.not_offered(t, term_id)
            async with conn.transaction():
                entity = await type_entities.choose(c, t, term_id, by=by)
                changed = await decisions.follow(c, await load_settings(c))
        except EntityRefused as exc:
            raise await _refused_to(request, c, exc) from exc
    await after_grounding_change({entity, *changed})
    await terms_changed()
    return {"entity": entity}
