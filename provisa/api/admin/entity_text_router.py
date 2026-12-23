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

from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Request

from provisa.api.admin._guards import require_active_org_id
from provisa.api.admin._platform_guard import has_right, require_org_settings
from provisa.api.admin.capabilities import allowed_domains_request
from provisa.api.admin.entities_router import (
    _input_judge,
    _is_steward,
    _require_reader,
    _require_steward,
)
from provisa.api.errors import ApiError
from provisa.entities.text import found
from provisa.entities.text.builtin import TYPES
from provisa.entities.text.matcher import TextScanUnavailable
from provisa.entities.text.scanner import TextScanFailed
from provisa.entities.text.ner import (
    DEFAULT_BUDGET,
    HANDLINGS,
    PLACEMENTS,
    SETTINGS_KEY,
    SettingRefused,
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
    """Each type as its built-in text entity (``text_<type>``), the model's labels it gathers,
    its handling and the table-based entity it also resolves against; the table-based entities
    it may resolve against."""
    return {
        "types": [
            {
                "type": t.key,
                "entity": t.entity,
                "labels": list(t.labels),
                "handling": settings.types[t.key].handling,
                "resolve_against": settings.types[t.key].resolve_against,
            }
            for t in TYPES
        ],
        "placement": settings.placement,
        "budget": settings.budget,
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
    the placement and its budget. Refused by name when a part is not one the setting takes."""
    from provisa.core.org_settings import write_org_overrides
    from provisa.entities import store

    require_active_org_id(request)
    require_org_settings(request)
    body = await request.json()
    types = {
        t["type"]: {"handling": t["handling"], "resolve_against": t.get("resolve_against") or None}
        for t in body.get("types") or []
    }
    placement = body.get("placement") or "server"
    block = {
        "types": types,
        "placement": placement,
        "budget": {placement: body.get("budget", DEFAULT_BUDGET[placement])},
    }
    pool = await _pool()
    async with pool.acquire() as conn:
        names = [e["name"] for e in await store.list_entities(cast("Connection", conn))]
    try:
        settings = parse_settings(block, names)
    except SettingRefused as exc:
        error = ApiError(400, exc.code, str(exc))
        error.params = dict(exc.params)
        raise error from exc
    await write_org_overrides(pool, {SETTINGS_KEY: block}, updated_by=_by(request) or "anonymous")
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


@router.get("/found-values")
async def list_found_values(request: Request) -> dict:
    """The names the model found for the text entities: approved ones (marked found by the
    model) and those waiting for review, each with its count and examples. REQ-2281 (amended
    2026-12-14): a found name records no text it was found in, so they are shown only to a steward
    who reads every text column one may have come from (scanned now or at a build) whole, once the
    approval hook allows it; the others, and any whose text was not recorded, are counted
    (``hidden_count``)."""
    from provisa.api._entity_admission import kept_reads
    from provisa.entities.text.found import found_texts

    _require_reader(request)
    steward = _is_steward(request)
    pool = await _pool()
    async with pool.acquire() as conn:
        c = cast("Connection", conn)
        rows = await found.found_values(c)
        reads = await kept_reads(c, request.state.role)
        texts = await found_texts(c) if steward and rows else []
    shown = [r for r in rows if steward and reads.found_name(r, texts)]
    await reads.approved("FOUND VALUES")
    return {
        "can_decide": steward,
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
                        "found_by",
                    )
                },
            }
            for r in shown
        ],
    }


@router.post("/found-values/decide")
async def decide_found_value(request: Request) -> dict:
    _require_steward(request)
    body = await request.json()
    pool = await _pool()
    async with pool.acquire() as conn:
        done = await found.decide_value(
            cast("Connection", conn),
            str(body["entity"]),
            str(body["norm_value"]),
            approve=bool(body["approve"]),
            by=_by(request),
        )
    if not done:
        raise ApiError(
            404,
            "entity_text.value_not_found",
            f"No found value {body['norm_value']!r} of {body['entity']!r}",
        )
    if body["approve"]:
        # REQ-2282 (amended 2026-12-02): an approved name is a hub row of its text entity once the
        # hub is refreshed, and its mentions are linked by the next scan.
        from provisa.api._entity_tables import refresh_in_background

        refresh_in_background({str(body["entity"])})
    return {"entity": body["entity"], "norm_value": body["norm_value"], "approved": body["approve"]}
