# Copyright (c) 2026 Kenneth Stott
# Canary: d1fdca2c-da16-4351-b97c-179267eef6ea
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-01): the MCP server's entity tools.

Each runs as the caller and is governed as the same read through any other front door: the
Entities domain is reached as the Context > Entities page reaches it, and every hub, link and
edge row is read through the governed pipeline as the caller's role, so the rules, masks and
column visibility of those tables apply as to any query of the role's.

* :func:`resolve_entity` -- a value normalized by the entity's rules, its aliases and negative
  aliases applied, to the hub keys whose canonical value it matches: exactly (score 1), or, given
  a threshold below 1, by similarity (one less the edit distance over the longer length, as the
  entity's fuzzy candidates are scored). An excluded or retired hub row is never a match.
* :func:`entity_references` -- a hub key's links, grouped by domain, table and column; links in
  domains the caller cannot read are a count, unless the entity's disclosure hides it.
* :func:`entity_neighbors` -- a walk of the entity graph from a hub key. A path's confidence is
  the product of the edge scores along it; an edge in a domain the caller cannot read stops the
  walk there and is counted, never named.
* :func:`list_entities`, :func:`describe_entity` -- the entities with their definitions, rules
  and relationship types.
* Writes are requests only, decided by the stewards: :func:`request_entity_exclusion` (an
  ``entity_exclusion`` request, decided by the entity stewards) and
  :func:`request_entity_grounding` (the ``entity_tag`` request flow: a column grounded in the
  entity, decided by the stewards of the column's domain).
"""

# Requirements: REQ-2281

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

import sqlglot
from sqlglot import exp

from provisa.api.mcp.tools import require_role

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.entities.graph import EdgeType
    from provisa.entities.references import Link

#: The request type an entity exclusion is asked for with (``request_queue.DECIDING_RIGHT``).
EXCLUSION_REQUEST = "entity_exclusion"


def _refused(exc: Exception) -> Exception:
    """An entity refusal in the words and status the Entities page answers it with."""
    from provisa.api.admin.entities_router import _refused as as_api_error

    return as_api_error(exc)


async def _governed(sql: str, role: str) -> list[tuple]:
    """The rows ``sql`` reads through the governed pipeline as ``role``."""
    from provisa.pgwire._pipeline import _execute_plan, _govern_and_route

    result = await _execute_plan(await _govern_and_route(sql, role))
    return [tuple(row) for row in result.rows]


def _hub(entity: str) -> exp.Table:
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.entities.model import ENTITIES_DOMAIN_ID

    return exp.table_(entity, db=domain_to_sql_name(ENTITIES_DOMAIN_ID))


def _keys_in(column: str, keys: list[str]) -> exp.Expr:
    return exp.In(this=exp.column(column), expressions=[exp.Literal.string(k) for k in keys])


def _built(table_name: str) -> set[str]:
    """The domains whose ``table_name`` (link or edge table) stands built and served."""
    from provisa.api._entity_tables import _bound
    from provisa.entities.served import served

    return {t.domain_id for t in served(*_bound()) if t.table_name == table_name}


def _readable(allowed: frozenset[str] | None, domain_id: str) -> bool:
    return allowed is None or domain_id in allowed


def _type_row(t: "EdgeType") -> dict:
    from provisa.api.admin.entity_graph_router import _type_row as row

    return row(t)


def _relationship_types(types: "list[EdgeType]", entity: str) -> list[dict]:
    return [_type_row(t) for t in types if entity in (t.from_entity, t.to_entity)]


async def list_entities(state: Any, role: str, request: Any) -> dict:
    """The entities the caller may read, each with its definition, rules, the tagged columns it
    may name (others counted) and its relationship types."""
    require_role(role, state)
    from provisa.api.admin import entities_router
    from provisa.entities import graph_store

    listed = await entities_router.list_entities(request)
    async with state.model_db.acquire() as conn:
        types = await graph_store.list_types(cast("Connection", conn))
    keep = (
        "name",
        "definition",
        "rules",
        "disclosure",
        "survivorship",
        "fuzzy_threshold",
        "sources",
        "hidden_sources",
    )
    return {
        "entities": [
            {**{k: e[k] for k in keep}, "relationship_types": _relationship_types(types, e["name"])}
            for e in listed["entities"]
        ]
    }


async def describe_entity(state: Any, role: str, request: Any, entity: str) -> dict:
    """One entity: its definition, rules, aliases, exclusions, tagged columns and relationship
    types, as the Entities page shows them to the caller."""
    require_role(role, state)
    from provisa.api.admin import entities_router
    from provisa.entities import graph_store

    found = await entities_router.get_entity(request, entity)
    async with state.model_db.acquire() as conn:
        types = await graph_store.list_types(cast("Connection", conn))
    out = {k: v for k, v in found.items() if k not in ("scan", "can_edit", "created_at")}
    out["relationship_types"] = _relationship_types(types, entity)
    return out


def _score_bound(min_score: float | None) -> float | None:
    if min_score is None:
        return None
    if isinstance(min_score, bool) or not 0.0 < float(min_score) <= 1.0:
        raise ValueError(f"min_score is a number above 0 and at most 1, not {min_score!r}")
    return float(min_score)


def _resolve_sql(entity: str, normalized: str, min_score: float | None) -> str:
    """The governed read of the hub rows ``normalized`` matches: exactly, or (``min_score`` below
    1) by similarity at least ``min_score``. Excluded and retired rows are never matches."""
    value = exp.Literal.string(normalized)
    live = exp.and_(
        exp.EQ(this=exp.column("excluded"), expression=exp.false()),
        exp.EQ(this=exp.column("retired"), expression=exp.false()),
    )
    cols = [exp.column("hub_key"), exp.column("canonical_value"), exp.column("display_value")]
    if min_score is None or min_score == 1.0:
        return (
            exp.select(*cols, exp.alias_(exp.Literal.number(1.0), "score"))
            .from_(_hub(entity))
            .where(exp.and_(exp.EQ(this=exp.column("canonical_value"), expression=value), live))
            .order_by(exp.column("hub_key"))
            .sql(dialect="postgres")
        )
    # The similarity an entity's fuzzy candidates are scored by (entities.build).
    similarity = sqlglot.parse_one(
        "1.0 - CAST(levenshtein(canonical_value, {v}) AS DOUBLE PRECISION) "
        "/ GREATEST(length(canonical_value), length({v}))".format(v=value.sql(dialect="postgres")),
        dialect="postgres",
    )
    scored = exp.select(*cols, exp.alias_(similarity, "score")).from_(_hub(entity)).where(live)
    return (
        exp.select("hub_key", "canonical_value", "display_value", "score")
        .from_(scored.subquery("s"))
        .where(exp.GTE(this=exp.column("score"), expression=exp.Literal.number(min_score)))
        .order_by(exp.Ordered(this=exp.column("score"), desc=True), exp.column("hub_key"))
        .sql(dialect="postgres")
    )


async def resolve_entity(
    state: Any,
    role: str,
    request: Any,
    entity: str,
    value: str,
    min_score: float | None = None,
) -> dict:
    """The hub keys ``value`` resolves to in entity ``entity``, with scores: normalized by the
    entity's rules, its negative aliases matching nothing and its aliases mapped to their
    canonical values. ``min_score`` None (or 1): the exact match alone."""
    require_role(role, state)
    from provisa.api import _entity_tables
    from provisa.api.admin.entities_router import _require_reader
    from provisa.entities import store
    from provisa.entities.model import EntityRefused
    from provisa.entities.runner import FuzzyMatchUnavailable

    _require_reader(request)
    bound = _score_bound(min_score)
    async with state.model_db.acquire() as conn:
        c = cast("Connection", conn)
        try:
            built = await store.entity_for_build(c, entity)
            normalized = await store._normalized(c, list(built.rules), value)
        except EntityRefused as exc:
            raise _refused(exc) from exc
    answer: dict[str, Any] = {"entity": entity, "value": value, "normalized": normalized}
    if normalized in built.negative_aliases:
        return {**answer, "negative_alias": True, "matches": []}
    key_value = built.aliases.get(normalized, normalized)
    if bound is not None and bound < 1.0:
        if not _entity_tables.entity_store(state, f"resolve {entity}").matches_fuzzy:
            raise FuzzyMatchUnavailable(entity)
    rows = await _governed(_resolve_sql(entity, key_value, bound), role)
    return {
        **answer,
        "matches": [
            {"hub_key": k, "canonical_value": cv, "display_value": dv, "score": float(s)}
            for k, cv, dv, s in rows
        ],
    }


def _link_sql(entity: str, domain_id: str, hub_key: str) -> str:
    """The governed read of ``hub_key``'s links of ``entity`` in ``domain_id``'s link table."""
    from provisa.entities.references import link_read_sql

    select = sqlglot.parse_one(link_read_sql(entity, domain_id), dialect="postgres")
    assert isinstance(select, exp.Select)
    return select.where(
        exp.EQ(this=exp.column("hub_key"), expression=exp.Literal.string(hub_key))
    ).sql(dialect="postgres")


def _quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


async def _hidden_links(state: Any, entity: str, hub_key: str, domains: list[str]) -> int:
    """How many of ``hub_key``'s links stand in the link tables of ``domains``, read as the
    system: only the count leaves here."""
    from provisa.api._entity_tables import entity_store
    from provisa.entities.served import link_table

    writer = entity_store(state, f"references of {entity}")
    hidden = 0
    for domain_id in domains:
        table = link_table(domain_id)
        if not await writer.exists(table):
            continue
        [(count,)] = await writer.read(
            f"SELECT COUNT(*) FROM {writer.ref(table)} "
            f"WHERE entity = {_quote(entity)} AND hub_key = {_quote(hub_key)}"
        )
        hidden += int(count)
    return hidden


async def entity_references(state: Any, role: str, request: Any, entity: str, hub_key: str) -> dict:
    """Hub key ``hub_key``'s references the caller may see, grouped by domain, table and column,
    each with its raw value and score; references in domains it cannot read are a count
    (``hidden_count``), None when the entity's disclosure hides even that."""
    require_role(role, state)
    from provisa.api.admin.capabilities import allowed_domains_request
    from provisa.api.admin.entities_router import _input_judge, _require_reader
    from provisa.api.errors import ApiError
    from provisa.entities import store
    from provisa.entities.references import link_of, references
    from provisa.entities.served import LINK_TABLE

    _require_reader(request)
    allowed = allowed_domains_request(request)
    async with state.model_db.acquire() as conn:
        c = cast("Connection", conn)
        found = await store.get_entity(c, entity)
        if found is None:
            raise ApiError(404, "entity.not_found", f"No entity {entity!r}", name=entity)
        columns = await store.declared_columns(c, entity)
    domains = sorted({col["domain_id"] for col in columns} & _built(LINK_TABLE))
    readable = [d for d in domains if _readable(allowed, d)]
    links: list[Link] = []
    for domain_id in readable:
        rows = await _governed(_link_sql(entity, domain_id, hub_key), role)
        links.extend(link_of(domain_id, row) for row in rows)
    seen = references(
        links,
        reads_domain=lambda _d: True,
        sees_column=_input_judge(request),
        disclosure=found["disclosure"],
    )
    hidden = await _hidden_links(state, entity, hub_key, [d for d in domains if d not in readable])
    return {
        "entity": entity,
        "hub_key": hub_key,
        "references": {
            domain: {
                table: {
                    column: [{"raw_value": lk.raw_value, "score": lk.score} for lk in found_links]
                    for column, found_links in by_column.items()
                }
                for table, by_column in by_table.items()
            }
            for domain, by_table in seen.grouped.items()
        },
        "hidden_count": hidden if found["disclosure"] == "count" else None,
    }


@dataclass(frozen=True)
class _Step:
    """One edge walked: from ``from_key`` to ``to_key`` as ``rel`` (the type's name walked
    forward, its inverse name walked backward)."""

    from_key: str
    rel: str
    to_key: str
    score: float
    domain_id: str
    source_table: str

    def row(self) -> dict:
        return {
            "from_key": self.from_key,
            "rel": self.rel,
            "to_key": self.to_key,
            "score": self.score,
            "domain_id": self.domain_id,
            "source_table": self.source_table,
        }


@dataclass
class _Reached:
    entity: str
    depth: int
    confidence: float
    path: list[_Step] = field(default_factory=list)


def _walked_types(
    types: "list[EdgeType]", rel_type: str | None
) -> "tuple[dict[str, EdgeType], set[tuple[str, bool]]]":
    """The listed types by name, and the (type, backward) directions a walk follows: both ways of
    every type, or the one way ``rel_type`` names (a type's name forward, its inverse backward)."""
    from provisa.entities.model import EntityRefused

    by_name = {t.name: t for t in types}
    if rel_type is None:
        return by_name, {(t.name, back) for t in types for back in (False, True)}
    for t in types:
        if rel_type == t.name:
            return by_name, {(t.name, False)}
        if rel_type == t.inverse_name:
            return by_name, {(t.name, True)}
    raise _refused(
        EntityRefused(
            f"{rel_type!r} is no relationship type on the list",
            "entity.edge_type_not_found",
            name=rel_type,
        )
    )


def _edge_sql(domain_id: str, keys: list[str], type_names: list[str]) -> str:
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.entities.served import EDGE_TABLE

    return (
        exp.select("from_key", "type", "to_key", "score", "source_table")
        .from_(exp.table_(EDGE_TABLE, db=domain_to_sql_name(domain_id)))
        .where(
            exp.and_(
                exp.or_(_keys_in("from_key", keys), _keys_in("to_key", keys)),
                exp.In(
                    this=exp.column("type"),
                    expressions=[exp.Literal.string(n) for n in type_names],
                ),
            )
        )
        .order_by("type", "from_key", "to_key")
        .sql(dialect="postgres")
    )


async def _hidden_edges(
    state: Any, domains: list[str], keys: list[str], type_names: list[str]
) -> set[tuple[str, str, str, str]]:
    """The edges touching ``keys`` in the edge tables of ``domains``, read as the system: only
    how many there are leaves the walk."""
    from provisa.api._entity_tables import entity_store
    from provisa.entities.served import edge_table

    writer = entity_store(state, "entity graph walk")
    out: set[tuple[str, str, str, str]] = set()
    listed = ", ".join(_quote(k) for k in keys)
    names = ", ".join(_quote(n) for n in type_names)
    for domain_id in domains:
        table = edge_table(domain_id)
        if not await writer.exists(table):
            continue
        rows = await writer.read(
            f"SELECT from_key, type, to_key FROM {writer.ref(table)} "
            f"WHERE (from_key IN ({listed}) OR to_key IN ({listed})) AND type IN ({names})"
        )
        out.update((domain_id, str(f), str(t), str(k)) for f, t, k in rows)
    return out


def _steps_from(
    node: str,
    entity: str,
    edges: list[tuple[str, str, str, str, float, str]],
    by_name: "dict[str, EdgeType]",
    directions: set[tuple[str, bool]],
) -> list[tuple[str, _Step]]:
    """The edges of ``edges`` that leave hub row ``node`` of ``entity`` in a walked direction, each
    with the entity of the row it reaches."""
    out: list[tuple[str, _Step]] = []
    for domain_id, f, type_name, t, score, table in edges:
        edge_type = by_name[type_name]
        if f == node and (type_name, False) in directions and edge_type.from_entity == entity:
            out.append((edge_type.to_entity, _Step(node, type_name, t, score, domain_id, table)))
        if t == node and (type_name, True) in directions and edge_type.to_entity == entity:
            out.append(
                (
                    edge_type.from_entity,
                    _Step(node, edge_type.inverse_name, f, score, domain_id, table),
                )
            )
    return out


async def _canonical_values(role: str, reached: dict[str, _Reached]) -> dict[str, str | None]:
    """Each reached hub row's canonical value, read from its entity's hub as the caller."""
    by_entity: dict[str, list[str]] = {}
    for key, node in reached.items():
        by_entity.setdefault(node.entity, []).append(key)
    out: dict[str, str | None] = {}
    for entity, keys in sorted(by_entity.items()):
        sql = (
            exp.select("hub_key", "canonical_value")
            .from_(_hub(entity))
            .where(_keys_in("hub_key", sorted(keys)))
            .sql(dialect="postgres")
        )
        out.update({str(k): v for k, v in await _governed(sql, role)})
    return out


async def entity_neighbors(
    state: Any,
    role: str,
    request: Any,
    entity: str,
    hub_key: str,
    rel_type: str | None = None,
    depth: int = 1,
    min_score: float | None = None,
) -> dict:
    """The hub rows within ``depth`` edges of hub key ``hub_key`` of entity ``entity``, each at its
    shallowest depth along its most confident path there. A path's confidence is the product of
    its edge scores; one below ``min_score`` is not walked. ``rel_type``: walk one type only, by
    its name (forward) or its inverse name (backward). Edges in domains the caller cannot read
    stop the walk and are counted in ``hidden_edges``."""
    require_role(role, state)
    from provisa.api.admin.capabilities import allowed_domains_request
    from provisa.api.admin.entities_router import _require_reader
    from provisa.api.errors import ApiError
    from provisa.entities import graph_store, store
    from provisa.entities.served import EDGE_TABLE

    _require_reader(request)
    if isinstance(depth, bool) or int(depth) < 1:
        raise ValueError(f"depth is a whole number of at least 1, not {depth!r}")
    bound = _score_bound(min_score)
    allowed = allowed_domains_request(request)
    async with state.model_db.acquire() as conn:
        c = cast("Connection", conn)
        if await store.get_entity(c, entity) is None:
            raise ApiError(404, "entity.not_found", f"No entity {entity!r}", name=entity)
        types = await graph_store.list_types(c)
    by_name, directions = _walked_types(types, rel_type)
    type_names = sorted({name for name, _ in directions})
    domains = sorted(_built(EDGE_TABLE))
    readable = [d for d in domains if _readable(allowed, d)]
    hidden_domains = [d for d in domains if d not in readable]
    reached: dict[str, _Reached] = {hub_key: _Reached(entity, 0, 1.0)}
    frontier = [hub_key] if type_names else []
    hidden: set[tuple[str, str, str, str]] = set()
    for level in range(1, int(depth) + 1):
        if not frontier:
            break
        keys = sorted(frontier)
        edges: list[tuple[str, str, str, str, float, str]] = []
        for domain_id in readable:
            rows = await _governed(_edge_sql(domain_id, keys, type_names), role)
            edges.extend((domain_id, f, t, k, float(s), tbl) for f, t, k, s, tbl in rows)
        hidden |= await _hidden_edges(state, hidden_domains, keys, type_names)
        found: dict[str, _Reached] = {}
        for node in keys:
            here = reached[node]
            for to_entity, step in _steps_from(node, here.entity, edges, by_name, directions):
                if step.to_key in reached:
                    continue
                confidence = here.confidence * step.score
                if bound is not None and confidence < bound:
                    continue
                best = found.get(step.to_key)
                if best is None or confidence > best.confidence:
                    found[step.to_key] = _Reached(to_entity, level, confidence, [*here.path, step])
        reached.update(found)
        frontier = list(found)
    del reached[hub_key]
    values = await _canonical_values(role, reached) if reached else {}
    return {
        "entity": entity,
        "hub_key": hub_key,
        "neighbors": [
            {
                "entity": node.entity,
                "hub_key": key,
                "canonical_value": values.get(key),
                "depth": node.depth,
                "confidence": node.confidence,
                "path": [step.row() for step in node.path],
            }
            for key, node in sorted(reached.items(), key=lambda kv: (kv[1].depth, kv[0]))
        ],
        "hidden_edges": len(hidden),
    }


def _reason(reason: str | None) -> str:
    if reason is None or not reason.strip():
        raise ValueError("reason is required: say why this is asked for")
    return reason.strip()


async def request_entity_exclusion(
    state: Any,
    role: str,
    request: Any,
    entity: str,
    hub_key: str,
    reason: str,
    *,
    domain_id: str | None = None,
    table_name: str | None = None,
    column_name: str | None = None,
    raw_value: str | None = None,
    requested_by: str,
) -> dict:
    """Ask the entity's stewards to exclude a link (its domain, table, column and raw value to
    ``hub_key``) or, naming none of those, the whole hub row ``hub_key``. Never excludes it."""
    require_role(role, state)
    from provisa.api.admin.capabilities import require_domain_request
    from provisa.api.admin.entities_router import _require_reader
    from provisa.api.admin.request_queue import deciding_right, raise_request
    from provisa.api.errors import ApiError
    from provisa.entities import store

    _require_reader(request)
    place = (domain_id, table_name, column_name, raw_value)
    if any(p is not None for p in place) and any(p is None for p in place):
        raise ValueError(
            "A link is named by its domain_id, table_name, column_name and raw_value together; "
            "name none of them to exclude the whole hub row"
        )
    if domain_id is not None:
        require_domain_request(request, domain_id)
    payload = {
        "entity": entity,
        "hub_key": hub_key,
        "domain_id": domain_id,
        "table_name": table_name,
        "column_name": column_name,
        "raw_value": raw_value,
        "reason": _reason(reason),
    }
    async with state.model_db.acquire() as conn:
        c = cast("Connection", conn)
        if await store.get_entity(c, entity) is None:
            raise ApiError(404, "entity.not_found", f"No entity {entity!r}", name=entity)
        request_id = await raise_request(c, EXCLUSION_REQUEST, payload, requested_by, state=state)
    return {
        "request_id": request_id,
        "status": "pending",
        "message": (
            f"Queued as request #{request_id}: a holder of "
            f"{deciding_right(EXCLUSION_REQUEST)!r} in the Entities domain decides it on the "
            "Requests page."
        ),
    }


async def request_entity_grounding(
    state: Any,
    role: str,
    request: Any,
    entity: str,
    table_id: int,
    column: str,
    reason: str,
    *,
    requested_by: str,
) -> dict:
    """Ask the stewards of a column's domain to ground the column in entity ``entity``: an
    ``entity_tag`` request, whose approval tags the column ``entity:<name>``. Never tags it. The
    caller holds the ordinary tag right or the right to create relationships in that domain."""
    require_role(role, state)
    from provisa.api.admin.capabilities import right_domain_refusal
    from provisa.api.admin.domain_guard import table_domain
    from provisa.api.admin.entity_tag_gate import TAG_RIGHT
    from provisa.api.admin.request_queue import deciding_right, raise_request
    from provisa.api.admin.schema_common import request_payload
    from provisa.api.admin.types import TagAssignmentInput
    from provisa.api.errors import ApiError
    from provisa.api.mcp.tools import _refuse_table_outside_selection
    from provisa.entities import store
    from provisa.entities.declare import DECLARE_RIGHT, REQUEST_TYPE, refuse_non_varchar
    from provisa.entities.model import EntityRefused, entity_tag_id

    tag_id = entity_tag_id(entity)
    why = _reason(reason)
    async with state.model_db.acquire() as conn:
        c = cast("Connection", conn)
        if await store.get_entity(c, entity) is None:
            raise ApiError(404, "entity.not_found", f"No entity {entity!r}", name=entity)
        await _refuse_table_outside_selection(c, table_id)
        domain = await table_domain(c, table_id)
        identity = request.state.identity
        if right_domain_refusal(identity, state, (TAG_RIGHT, DECLARE_RIGHT), {domain}) is not None:
            raise ApiError(
                403,
                "entity.tag_request_needs_tag_right",
                f"Asking to ground a column in entity {entity!r} needs {TAG_RIGHT!r} or "
                f"{DECLARE_RIGHT!r} in domain {domain!r}",
                domain=domain,
                tag=tag_id,
            )
        try:
            await refuse_non_varchar(c, tag_id, table_id, column)
        except EntityRefused as exc:
            raise _refused(exc) from exc
        payload = request_payload(
            TagAssignmentInput(
                tag_id=tag_id,
                object_type="column",
                table_id=table_id,
                column_name=column,
                reason=why,
            )
        )
        request_id = await raise_request(c, REQUEST_TYPE, payload, requested_by, state=state)
    return {
        "request_id": request_id,
        "status": "pending",
        "message": (
            f"Queued as request #{request_id}: a holder of {deciding_right(REQUEST_TYPE)!r} in "
            f"domain {domain!r} decides it on the Requests page."
        ),
    }
