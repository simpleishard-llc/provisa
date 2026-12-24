# Copyright (c) 2026 Kenneth Stott
# Canary: 32b23b97-6a02-4e1b-925e-ed573ff6d163
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Cypher graph-tools routes: relationship imputation + Neo4j export (REQ-392).

POST /data/impute-relationships and /data/neo4j-export. Registered on the
shared cypher_router APIRouter. Extracted from cypher_router.py.
"""

# complexity-gate: allow-magic=4 reason="Neo4j-export/impute routes relocated verbatim from cypher_router.py; the literals are compound-label split arities (Domain:Table -> 2 parts) and export batch sizes"

from __future__ import annotations

import logging

from typing import Any

from fastapi import Request

from fastapi.responses import JSONResponse  # noqa: F401

from pydantic import BaseModel

from sqlalchemy import select

from provisa.api.engine_error_names import client_text
from provisa.core.schema_org import node_ids
from provisa.api.rest.cypher_router import cypher_error, router
from provisa.api.rest.cypher_exec import (  # noqa: F401
    _build_label_map,
    _execute_call_body,
    _resolve_role_id,
)

log = logging.getLogger(__name__)


class ImputeRequest(BaseModel):
    nodes: list[dict]  # [{label: str, id: str}, ...]


@router.post("/data/impute-relationships")
async def impute_relationships(
    request: Request, body: ImputeRequest
) -> JSONResponse:  # REQ-345, REQ-351
    """Generate and execute all relationship queries for a set of visible graph nodes.

    Accepts the visible node set, uses label_map to determine pk columns and known
    schema relationships, executes one query per relationship pair, and returns
    merged nodes+edges in the standard cypher response format.
    """
    from provisa.api.app import state
    from provisa.gql.assembler import assemble_rows, to_serializable
    from provisa.cypher.parser import parse_cypher

    role_id = _resolve_role_id(request, state)
    ctx = state.contexts.get(role_id)
    if ctx is None:
        return cypher_error(
            503, "data.no_schema_for_role", f"No schema for role '{role_id}'", role_id=role_id
        )

    label_map = _build_label_map(ctx, role_id, state)
    nm_by_label = {nm.label: nm for nm in label_map.nodes.values()}

    # Collect stable node ids per label from request
    int_ids: list[int] = []
    id_to_label: dict[int, str] = {}
    for node in body.nodes:
        lbl = str(node.get("label", ""))
        nid = node.get("id")
        if lbl and nid is not None:
            try:
                i = int(nid)
                int_ids.append(i)
                id_to_label[i] = lbl
            except (ValueError, TypeError):
                pass

    # The label each stable id is registered under.
    by_label: dict[str, list[int]] = {}
    if int_ids and state.model_db:
        async with state.model_db.acquire() as _pg_conn:
            _pg_result = await _pg_conn.execute_core(
                select(node_ids.c.id, node_ids.c.label).where(node_ids.c.id.in_(int_ids))
            )
            _pg_rows = [dict(r._mapping) for r in _pg_result.fetchall()]
        for _r in _pg_rows:
            if _r["label"] in nm_by_label:
                by_label.setdefault(_r["label"], []).append(_r["id"])

    visible_labels = set(by_label.keys())

    # Build queries for every relationship pair where both endpoints are visible
    queries: list[tuple[str, str]] = []  # (relationship type, its statement)
    for rel in label_map.relationships.values():
        src_label = label_map.nodes[rel.source_label].label
        tgt_label = label_map.nodes[rel.target_label].label
        if src_label not in visible_labels or tgt_label not in visible_labels:
            continue
        src_ids = ", ".join(str(i) for i in by_label[src_label])
        tgt_ids = ", ".join(str(i) for i in by_label[tgt_label])
        queries.append(
            (
                rel.rel_type,
                f"MATCH (a:{src_label})-[r:{rel.rel_type}]->(b:{tgt_label})"
                f" WHERE id(a) IN [{src_ids}] AND id(b) IN [{tgt_ids}]"
                f" RETURN a, r, b",
            )
        )

    if not queries:
        return JSONResponse(content={"columns": [], "rows": [], "unread": []})

    all_nodes: dict[str, Any] = {}
    all_edges: dict[str, Any] = {}
    # REQ-392: a relationship whose read could not be made is its own entry, with its reason --
    # never a failure of every relationship, and never left out unsaid.
    unread: list[dict[str, Any]] = []
    for rel_type, cypher_query in queries:
        try:
            ast = parse_cypher(cypher_query)
            rows, graph_vars = await _execute_call_body(ast, label_map, {}, state, ctx, role_id)
            assembled = assemble_rows(rows, graph_vars)
        except Exception as exc:  # allow-ble: any failure of one relationship's read is said below
            log.warning("impute-relationships: %s not read: %s", cypher_query, exc)
            unread.append({"type": rel_type, "error": client_text(str(exc))})
            continue
        for row in assembled:
            for val in row.values():
                ser = to_serializable(val)
                if isinstance(ser, dict):
                    if "identity" in ser:
                        all_edges[ser["identity"]] = ser
                    elif "label" in ser:
                        key = f"{ser['label']}:{ser['id']}"
                        all_nodes[key] = ser

    from provisa.gql.assembler import register_node_ids, register_rel_ids

    serializable_merged = [{"node": r} for r in list(all_nodes.values()) + list(all_edges.values())]
    await register_node_ids(serializable_merged, state.model_db)
    await register_rel_ids(serializable_merged, state.model_db)
    return JSONResponse(
        content={"columns": ["node"], "rows": serializable_merged, "unread": unread}
    )


class Neo4jExportRequest(BaseModel):
    url: str
    username: str
    password: str
    database: str = "neo4j"
    nodes: list[dict]
    edges: list[dict]


def _neo4j_cypher_literal(v: Any) -> str:
    """Render a Python value as a Cypher literal."""
    import json as _json

    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return _json.dumps(v)
    return _json.dumps(_json.dumps(v))


@router.post("/data/neo4j-export")
async def neo4j_export(body: Neo4jExportRequest) -> JSONResponse:
    """Forward graph nodes/edges to a Neo4j server via its HTTP transactional API."""
    import base64 as _base64
    import httpx as _httpx

    statements: list[str] = []
    # The labels an edge's MATCH looks nodes up by: each lookup is on _provisa_id, which without an
    # index is a scan of the label per edge (a graph of a few thousand edges ran past the request).
    matched_labels: set[str] = set()

    for n in body.nodes:
        table_label = n.get("tableLabel", "")
        full_label = n.get("label", "")
        # Domain-union nodes omit tableLabel; reconstruct from compound label "Domain:Table"
        parts = full_label.split(":", 1) if ":" in full_label else [full_label]
        effective_table = table_label or (parts[1] if len(parts) == 2 else full_label) or "Node"
        effective_domain = parts[0] if len(parts) == 2 else ""
        node_id = n.get("id")
        props: dict = n.get("properties", {})
        set_parts = ", ".join(f"{k}: {_neo4j_cypher_literal(v)}" for k, v in props.items())
        set_str = f" SET n += {{{set_parts}}}" if set_parts else ""
        label_str = (
            f"`{effective_table}`:`{effective_domain}`"
            if effective_domain and effective_domain != effective_table
            else f"`{effective_table}`"
        )
        statements.append(f"MERGE (n:{label_str} {{_provisa_id: {node_id}}}){set_str}")

    for e in body.edges:
        start = e.get("start")
        end = e.get("end")
        rel_type = e.get("type", "REL")
        src_label = e.get("startNodeLabel", "Node")
        tgt_label = e.get("endNodeLabel", "Node")
        matched_labels.update((src_label, tgt_label))
        statements.append(
            f"MATCH (a:`{src_label}` {{_provisa_id: {start}}}), "
            f"(b:`{tgt_label}` {{_provisa_id: {end}}}) "
            f"MERGE (a)-[:`{rel_type}`]->(b)"
        )

    http_url = body.url.rstrip("/") + f"/db/{body.database}/tx/commit"
    token = _base64.b64encode(f"{body.username}:{body.password}".encode()).decode()

    from provisa.core.limits import request_timeout_for

    from provisa.security import sandbox_egress

    errors: list[str] = []
    try:
        # REQ-2006: a held org exports to public destinations only, each request checked.
        async with _httpx.AsyncClient(event_hooks=sandbox_egress.endpoint_event_hooks()) as client:
            if matched_labels:
                # Schema changes are their own transaction: the lookups' index is made first, and
                # said if it could not be (the export still runs, slower).
                indexed = await client.post(
                    http_url,
                    json={
                        "statements": [
                            {
                                "statement": f"CREATE INDEX IF NOT EXISTS FOR (n:`{label}`) "
                                "ON (n._provisa_id)"
                            }
                            for label in sorted(matched_labels)
                        ]
                    },
                    headers={
                        "Authorization": f"Basic {token}",
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                    },
                    timeout=request_timeout_for("cypher_http"),  # REQ-1905
                )
                if indexed.status_code // 100 == 2:
                    errors.extend(
                        f"index on _provisa_id: {err.get('message', str(err))}"
                        for err in indexed.json().get("errors", [])
                    )
            resp = await client.post(
                http_url,
                json={"statements": [{"statement": s} for s in statements]},
                headers={
                    "Authorization": f"Basic {token}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                timeout=request_timeout_for("cypher_http"),  # REQ-1905
            )
    except _httpx.ConnectError as exc:
        return cypher_error(
            502, "cypher.neo4j_unreachable", f"Cannot connect to Neo4j: {exc}", error=str(exc)
        )
    except _httpx.TimeoutException:
        return cypher_error(504, "cypher.neo4j_timed_out", "Neo4j request timed out")

    if resp.status_code == 401:
        return cypher_error(401, "cypher.neo4j_auth_failed", "Neo4j authentication failed")
    if resp.status_code // 100 != 2:
        return cypher_error(
            resp.status_code,
            "cypher.neo4j_refused",
            f"Neo4j HTTP {resp.status_code}: {resp.text[:200]}",
            http_status=resp.status_code,
            error=resp.text[:200],
        )

    data = resp.json()
    for err in data.get("errors", []):
        errors.append(err.get("message", str(err)))

    return _import_answer(len(statements), errors)


def _import_answer(statements: int, errors: list[str]) -> JSONResponse:
    """How many of ``statements`` were imported, and why each other one was not: told as a client
    is told an error's text, in this 200 (REQ-2087)."""
    from provisa.api.engine_error_names import client_value

    return JSONResponse(
        content={"imported": statements - len(errors), "errors": client_value(errors)}
    )
