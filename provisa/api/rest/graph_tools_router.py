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

POST /data/impute-relationships, /data/neo4j-export and /data/neo4j-export/script. Registered on the
shared cypher_router APIRouter. Extracted from cypher_router.py.
"""

# complexity-gate: allow-magic=4 reason="Neo4j-export/impute routes relocated verbatim from cypher_router.py; the literals are compound-label split arities (Domain:Table -> 2 parts) and export batch sizes"

from __future__ import annotations

import logging

from dataclasses import asdict
from typing import Any

from fastapi import Request

from pydantic import BaseModel

from sqlalchemy import select

from provisa.api.engine_error_names import client_text
from provisa.core.schema_org import node_ids
from provisa.api.json_response import AppJSONResponse as JSONResponse, loads
from provisa.api.rest import cypher_router
from provisa.api.rest.cypher_router import cypher_error, router
from provisa.api.rest.neo4j_statements import (
    ExportedEdge,
    ExportedNode,
    ModelTypes,
    Statements,
    statements,
)
from provisa.api.rest.cypher_exec import (  # noqa: F401
    _build_label_map,
    _execute_call_body,
    _resolve_role_id,
)

log = logging.getLogger(__name__)


class ImputeRequest(BaseModel):
    nodes: list[dict]  # [{label: str, id: str}, ...]


async def imputed_reads(
    ids: list[int], label_map: Any, state: Any, returning: str
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:  # REQ-345, REQ-351, REQ-2176
    """The reads that find every relationship among the nodes ``ids``, each as its relationship
    type and its statement, returning ``returning`` of ``(a)-[r]->(b)``: the model's (``label_map``,
    the role's own), one for each relationship whose two labels are among the nodes; and those of
    the graph session bound now (:func:`_session_reads`). A type the model holds too is read by
    both: each relationship is known by its ``identity``."""
    from provisa.compiler import temp_tables

    if not ids or state.model_db is None:
        return [], []
    async with state.model_db.acquire() as conn:
        found = await conn.execute_core(
            select(node_ids.c.id, node_ids.c.label).where(node_ids.c.id.in_(ids))
        )
        held = [dict(r._mapping) for r in found.fetchall()]
    labels = {nm.label for nm in label_map.nodes.values()}
    # The label each stable id is registered under.
    by_label: dict[str, list[int]] = {}
    for row in held:
        if row["label"] in labels:
            by_label.setdefault(row["label"], []).append(row["id"])

    model: list[tuple[str, str]] = []
    for rel in label_map.relationships.values():
        src = label_map.nodes[rel.source_label].label
        tgt = label_map.nodes[rel.target_label].label
        if src in by_label and tgt in by_label:
            statement = _among(rel.rel_type, f":{src}", by_label[src], f":{tgt}", by_label[tgt])
            model.append((rel.rel_type, f"{statement} RETURN {returning}"))
    session = temp_tables.current()
    own = [] if session is None else _session_reads(ids, by_label, label_map, session)
    return model, [(rel_type, f"{statement} RETURN {returning}") for rel_type, statement in own]


def _among(rel_type: str, source: str, sources: list[int], target: str, targets: list[int]) -> str:
    """The pattern of the relationships of ``rel_type`` from a node of ``sources`` to one of
    ``targets``, each end with the label it is named by (``:Label``, or none)."""
    return (
        f"MATCH (a{source})-[r:{rel_type}]->(b{target})"
        f" WHERE id(a) IN [{', '.join(map(str, sources))}]"
        f" AND id(b) IN [{', '.join(map(str, targets))}]"
    )


def _session_reads(
    ids: list[int], by_label: dict[str, list[int]], label_map: Any, session: Any
) -> list[tuple[str, str]]:  # REQ-2176
    """Each type of relationship ``session`` holds and the pattern of those among the nodes shown,
    one for each two kinds of node it was written between. A node is named as a MATCH may name it
    whatever else the type relates: one of the session's by a label it carries now, a model row by
    its own (``by_label``) -- a hop of no label reads every table the type reaches at once, which
    the relationship guard refuses (REQ-603)."""
    from provisa.ephemeral import store
    from provisa.graph_analytics.projection import quoted

    graph = store.graph(session)
    # Each kind of node shown: its label as the session holds it and as a statement names it, its
    # ids, and the anchor tables of the session's.
    kinds: list[tuple[str, str, list[int], set[str]]] = [
        (key, f":{nm.label}", by_label[nm.label], set())
        for key, nm in label_map.nodes.items()
        if nm.label in by_label
    ]
    of_session: dict[str, list[int]] = {}
    for i in ids:
        carried = graph.node_keys.get(f"{store.NODE_ID_PREFIX}:{-i}") if i < 0 else None
        if carried is not None:
            # A label a model row is tagged with too names that row's table beside the node.
            own = [label for label in carried if label not in graph.tag_types]
            of_session.setdefault((own or carried)[0], []).append(i)
    for label, numbers in of_session.items():
        named = f":{quoted(label)}" if label else ""
        kinds.append((label, named, numbers, graph.label_anchors[label]))

    def written_as(key: str, anchors: set[str], end: str) -> bool:
        # A relationship is held by the labels its ends had when it was written; a node of the
        # session given or left another since is in the same anchor table.
        return key == end or bool(anchors & graph.label_anchors.get(end, set()))

    # The labels each relationship held now was written between.
    written = {
        (rel_type, start, end)
        for rel_type, starts, ends in graph.rel_ends.values()
        for start in starts
        for end in ends
    }
    return [
        (rel_type, _among(quoted(rel_type), source, sources, target, targets))
        for rel_type in sorted({t for t, *_ in written})
        for a, source, sources, a_anchors in kinds
        for b, target, targets, b_anchors in kinds
        if any(
            t == rel_type and written_as(a, a_anchors, s) and written_as(b, b_anchors, e)
            for t, s, e in written
        )
    ]


def _as_shown(value: dict[str, Any], shown: dict[int, list[str]]) -> dict[str, Any]:
    """``value`` (a node or a relationship) with each node by a label the client shows it under:
    it holds a node by its label and id, and a node may be read by another of its labels."""
    if "identity" in value:
        ends = {end: _as_shown(value[end], shown) for end in ("startNode", "endNode")}
        return {**value, **ends}
    labels = shown.get(value["id"])
    if labels is None or value["label"] in labels:
        return value
    return {**value, "label": labels[0]}


@router.post("/data/impute-relationships")
async def impute_relationships(
    request: Request, body: ImputeRequest
) -> JSONResponse:  # REQ-345, REQ-351, REQ-2176
    """Every relationship among a set of visible graph nodes, the model's and those the caller's
    graph session holds, as merged nodes+edges in the standard cypher response format
    (:func:`imputed_reads`)."""
    from provisa.api.rest import cypher_session

    def failed(answer: JSONResponse) -> bool:
        # A relationship not read is said in its answer (REQ-392), not raised.
        return answer.status_code != 200 or bool(loads(bytes(answer.body))["unread"])

    return await cypher_session.read(request, lambda _held: _imputed(request, body), failed)


async def _imputed(request: Request, body: ImputeRequest) -> JSONResponse:
    from provisa.api.app import state
    from provisa.gql.assembler import (
        assemble_rows,
        register_node_ids,
        register_rel_ids,
        to_serializable,
    )
    from provisa.cypher.parser import parse_cypher

    role_id = _resolve_role_id(request, state)
    ctx = state.contexts.get(role_id)
    if ctx is None:
        return cypher_error(
            503, "data.no_schema_for_role", f"No schema for role '{role_id}'", role_id=role_id
        )

    label_map = _build_label_map(ctx, role_id, state)

    # Each node's stable id, and the labels it is shown under (a session's node may have none).
    shown: dict[int, list[str]] = {}
    for node in body.nodes:
        try:
            i = int(node["id"])
        except (KeyError, ValueError, TypeError):
            continue  # an element that is no numbered node: nothing is related to it
        shown.setdefault(i, []).append(str(node.get("label", "")))

    model, own = await imputed_reads(list(shown), label_map, state, "a, r, b")
    if not model and not own:
        return JSONResponse(content={"columns": [], "rows": [], "unread": []})

    async def read_model(statement: str) -> list[dict]:
        rows, graph_vars = await _execute_call_body(
            parse_cypher(statement), label_map, {}, state, ctx, role_id
        )
        read = [
            {k: to_serializable(v) for k, v in row.items()}
            for row in assemble_rows(rows, graph_vars)
        ]
        await register_node_ids(read, state.model_db)
        await register_rel_ids(read, state.model_db)
        return read

    async def read_own(statement: str) -> list[dict]:
        # The route a MATCH in the session takes: its rights, its masks, its answer.
        answer = await cypher_router._answer(
            cypher_router.CypherRequest(query=statement), request, None
        )
        content = loads(bytes(answer.body))
        if answer.status_code != 200:
            raise ValueError(content["detail"])
        return content["rows"]

    elements: dict[Any, dict] = {}
    # REQ-392: a relationship whose read could not be made is its own entry, with its reason --
    # never a failure of every relationship, and never left out unsaid.
    unread: list[dict[str, Any]] = []
    for reads, read in ((model, read_model), (own, read_own)):
        for rel_type, statement in reads:
            try:
                rows = await read(statement)
            except (
                Exception
            ) as exc:  # allow-ble: any failure of one relationship's read is said below
                log.warning("impute-relationships: %s not read: %s", statement, exc)
                said = {"type": rel_type, "error": client_text(str(exc))}
                if said not in unread:  # a type read by several statements, refused as one
                    unread.append(said)
                continue
            for value in (v for row in rows for v in row.values() if isinstance(v, dict)):
                if "identity" in value:
                    elements.setdefault(("edge", value["identity"]), _as_shown(value, shown))
                elif "label" in value:
                    node = _as_shown(value, shown)
                    elements.setdefault(("node", node["label"], node["id"]), node)
    merged = sorted(elements.values(), key=lambda v: "identity" in v)  # nodes, then edges
    return JSONResponse(
        content={"columns": ["node"], "rows": [{"node": v} for v in merged], "unread": unread}
    )


class Neo4jGraph(BaseModel):
    nodes: list[ExportedNode]
    edges: list[ExportedEdge]


class Neo4jExportRequest(Neo4jGraph):
    url: str
    username: str
    password: str
    database: str = "neo4j"


async def _model_types(request: Request) -> ModelTypes | JSONResponse:  # REQ-715
    """The registered types of the caller's graph: its model's and its graph session's. The
    refusal, where its role has no model."""
    from provisa.api.app import state
    from provisa.api.rest import cypher_session
    from provisa.compiler import temp_tables
    from provisa.ephemeral import seam

    role_id = _resolve_role_id(request, state)
    ctx = state.contexts.get(role_id)
    if ctx is None:
        return cypher_error(
            503, "data.no_schema_for_role", f"No schema for role '{role_id}'", role_id=role_id
        )

    async def types(_held: Any) -> ModelTypes:
        model = _build_label_map(ctx, role_id, state)
        return ModelTypes.of(seam.label_map(model, temp_tables.current()))

    return await cypher_session.read(request, types)


def _kept_as_text(written: Statements) -> list[dict[str, str]]:
    return [asdict(k) for k in written.kept]


@router.post("/data/neo4j-export/script")
async def neo4j_export_script(request: Request, body: Neo4jGraph) -> JSONResponse:  # REQ-713
    """The graph as a Cypher script: the statements ``/data/neo4j-export`` sends, for the user to
    run. ``kept_as_text`` names what the script writes as text."""
    types = await _model_types(request)
    if isinstance(types, JSONResponse):
        return types
    written = statements(body.nodes, body.edges, types)
    return JSONResponse(
        content={"script": written.script(), "kept_as_text": _kept_as_text(written)}
    )


@router.post("/data/neo4j-export")
async def neo4j_export(request: Request, body: Neo4jExportRequest) -> JSONResponse:  # REQ-713
    """Forward graph nodes/edges to a Neo4j server via its HTTP transactional API."""
    types = await _model_types(request)
    if isinstance(types, JSONResponse):
        return types
    return await send_to_neo4j(body, types)


async def send_to_neo4j(body: Neo4jExportRequest, types: ModelTypes) -> JSONResponse:
    """``body``'s graph written to the server it names, its properties of ``types``."""
    import base64 as _base64
    import httpx as _httpx

    written = statements(body.nodes, body.edges, types)

    http_url = body.url.rstrip("/") + f"/db/{body.database}/tx/commit"
    token = _base64.b64encode(f"{body.username}:{body.password}".encode()).decode()

    from provisa.core.limits import request_timeout_for

    from provisa.security import sandbox_egress

    errors: list[str] = []
    try:
        # REQ-2006: a held org exports to public destinations only, each request checked.
        async with _httpx.AsyncClient(event_hooks=sandbox_egress.endpoint_event_hooks()) as client:
            if written.indexes:
                # Schema changes are their own transaction: the lookups' index is made first, and
                # said if it could not be (the export still runs, slower).
                indexed = await client.post(
                    http_url,
                    json={
                        "statements": [{"statement": statement} for statement in written.indexes]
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
                json={"statements": [{"statement": s} for s in written.data]},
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

    return _import_answer(len(written.data), errors, _kept_as_text(written))


def _import_answer(
    statements: int, errors: list[str], kept_as_text: list[dict[str, str]]
) -> JSONResponse:
    """How many of ``statements`` were imported, and why each other one was not: told
    as a client is told an error's text, in this 200 (REQ-2087); and what was written as
    text."""
    from provisa.api.engine_error_names import client_value

    return JSONResponse(
        content={
            "imported": statements - len(errors),
            "errors": client_value(errors),
            "kept_as_text": kept_as_text,
        }
    )
