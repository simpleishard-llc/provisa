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

* :func:`resolve_entity` -- a value normalized by the entity's rules (its name rules, or an
  identifier kind's), its aliases and negative aliases applied, to the hub rows holding it among
  their values: exactly (score 1), or, given a threshold below 1, a name by similarity (one less
  the edit distance over the longer length, as the entity's fuzzy candidates are scored). An
  excluded or retired hub row is never a match. Each name match carries its explanation
  (REQ-2372): the band the two names agree in, the frequency used as u, m and the band's weight,
  from the weights of the domains the caller reaches.
* :func:`entity_references` -- a hub key's links and its text mentions (REQ-2282), each grouped by
  domain, table and column; those in domains the caller cannot read are a count, unless the
  entity's disclosure hides it. Beside them, each source row of the hub key with why it belongs
  (REQ-2375): the rule, the score and the values it was matched by, as the record view tells it.
  Where the caller's role is refused a read of that, or a source does not answer, the rest is
  answered and the reasons are said to be unread.
* :func:`entity_neighbors` -- a walk of the entity graph from a hub key. A path's confidence is
  the product of the edge scores along it; an edge in a domain the caller cannot read stops the
  walk there and is counted, never named, unless the entity's disclosure hides the count.
* :func:`list_entities`, :func:`describe_entity` -- the entities with their definitions, rules
  and relationship types.
* Writes are requests only, decided by the stewards: :func:`request_entity_exclusion` (an
  ``entity_exclusion`` request, decided by the entity stewards) and
  :func:`request_entity_grounding` (an ``entity_grounding`` request: a column grounded to the
  entity's term and its role confirmed, decided by the stewards of the column's domain).
"""

# Requirements: REQ-2281, REQ-2372

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

import sqlglot
from sqlglot import exp

from provisa.api.engine_error_names import client_text
from provisa.api.mcp.tools import require_role

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.entities.graph import EdgeType
    from provisa.entities.references import Link

logger = logging.getLogger(__name__)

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


def _hub(entity: str, alias: str | None = None) -> exp.Table:
    """Entity ``entity``'s hub, as a reader's query names it."""
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.entities.model import ENTITIES_DOMAIN_ID

    return exp.table_(entity, db=domain_to_sql_name(ENTITIES_DOMAIN_ID), alias=alias)


def _values(entity: str, alias: str | None = None) -> exp.Table:
    """Entity ``entity``'s values table (its hub rows' names and identifiers), as a reader's query
    names it."""
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.entities.model import ENTITIES_DOMAIN_ID
    from provisa.entities.served import VALUES_SUFFIX

    return exp.table_(
        f"{entity}{VALUES_SUFFIX}", db=domain_to_sql_name(ENTITIES_DOMAIN_ID), alias=alias
    )


def _domain_table(table: Any) -> exp.Table:
    """A domain's link or edge table (``served.link_table``, ``served.edge_table``), as a
    reader's query names it: by its domain's name (REQ-2281)."""
    from provisa.compiler.naming import domain_to_sql_name

    return exp.table_(table.alias, db=domain_to_sql_name(table.domain_id))


def _keys_in(column: str, keys: list[str]) -> exp.Expr:
    return exp.In(this=exp.column(column), expressions=[exp.Literal.string(k) for k in keys])


async def _built(state: Any, kind: str) -> set[str]:
    """The domains whose ``kind`` view (``served.LINKS`` or ``served.EDGES``) the schema serves,
    a registered entity view of the build's tables (REQ-2281, amended 2026-12-01), and whose
    stored table stands built."""
    from provisa.api._entity_tables import entity_store
    from provisa.entities.served import view_of

    store = entity_store(state, f"built {kind} views")
    out: set[str] = set()
    for row in state.tables:
        view = view_of(row)
        if view is not None and view.kind == kind and await store.exists(view):
            out.add(view.key)
    return out


async def hub_built(state: Any, entity: str) -> bool:
    """Whether ``entity``'s hub stands built: it does not between the entity's definition and its
    first build, when a read of the hub has no rows to answer from."""
    from provisa.entities.served import HUB

    return entity in await _built(state, HUB)


def _readable(allowed: frozenset[str] | None, domain_id: str) -> bool:
    return allowed is None or domain_id in allowed


def _type_row(t: "EdgeType") -> dict:
    """REQ-2281 rule 3: a type is a table relationship's name between two entities.
    Inverse names are retired."""
    return {
        "name": t.name,
        "from_entity": t.from_entity,
        "to_entity": t.to_entity,
        "hierarchical": t.hierarchical,
        "cypher_type": t.cypher_type,
    }


def _relationship_types(types: "list[EdgeType]", entity: str) -> list[dict]:
    return [_type_row(t) for t in types if entity in (t.from_entity, t.to_entity)]


async def _types_read(conn: "Connection", request: Any) -> "list[EdgeType]":
    """The relationship types whose edges the caller may read (``_entity_edges.readable``)."""
    from provisa.api._entity_edges import readable
    from provisa.api.admin.read_rights import reader_for_request
    from provisa.entities import mention_edges

    stated = readable(reader_for_request(request), await mention_edges.stating(conn))
    read = {(r["edge_type"], r["from_entity"], r["to_entity"]) for r in stated}
    return [
        t
        for t in await mention_edges.in_force(conn)
        if (t.name, t.from_entity, t.to_entity) in read
    ]


async def list_entities(state: Any, role: str, request: Any) -> dict:
    """The entities the caller may read, each with its term, definition, normalization rules, the
    groundings feeding it that it may name (others counted) and its relationship types."""
    require_role(role, state)
    from provisa.api.admin import entities_router

    listed = await entities_router.list_entities(request)
    async with state.model_db.acquire() as conn:
        types = await _types_read(cast("Connection", conn), request)
    keep = (
        "name",
        "term_id",
        "definition",
        "normalization",
        "canonical",
        "closed",
        "disclosure",
        "survivorship",
        "fuzzy_threshold",
        "sources",
        "hidden_sources",
        # REQ-2281 (amended 2026-12-27): the names found in text of this type are a source too.
        "text_type",
    )
    return {
        "entities": [
            {**{k: e[k] for k in keep}, "relationship_types": _relationship_types(types, e["name"])}
            for e in listed["entities"]
        ]
    }


async def describe_entity(state: Any, role: str, request: Any, entity: str) -> dict:
    """One entity: its definition, rules, aliases, exclusions, its term's groundings with their
    roles and relationship types, as the Entities page shows them to the caller."""
    require_role(role, state)
    from provisa.api.admin import entities_router

    found = await entities_router.get_entity(request, entity)
    async with state.model_db.acquire() as conn:
        types = await _types_read(cast("Connection", conn), request)
    out = {k: v for k, v in found.items() if k not in ("scan", "can_edit", "created_at")}
    out["relationship_types"] = _relationship_types(types, entity)
    return out


def _score_bound(min_score: float | None) -> float | None:
    if min_score is None:
        return None
    if isinstance(min_score, bool) or not 0.0 < float(min_score) <= 1.0:
        raise ValueError(f"min_score is a number above 0 and at most 1, not {min_score!r}")
    return float(min_score)


def _live(hub: str) -> exp.Expr:
    """A hub row that may be a match: neither excluded nor retired."""
    return exp.and_(
        exp.EQ(this=exp.column("excluded", table=hub), expression=exp.false()),
        exp.EQ(this=exp.column("retired", table=hub), expression=exp.false()),
    )


def _held(role: str, kind: str | None) -> exp.Expr:
    """A values-table row of ``role`` (an identifier in its ``kind``)."""
    held: exp.Expr = exp.EQ(this=exp.column("role", table="v"), expression=exp.Literal.string(role))
    if kind is not None:
        held = exp.and_(
            held,
            exp.EQ(this=exp.column("key_space", table="v"), expression=exp.Literal.string(kind)),
        )
    return held


def _resolve_sql(entity: str, normalized: str, kind: str | None, min_score: float | None) -> str:
    """The governed read of the hub rows holding ``normalized`` among their values: a name (an
    identifier of ``kind``) exactly, or (``min_score`` below 1) a name by similarity at least
    ``min_score``, each hub row at its best with the name it matched (REQ-2372). Excluded and
    retired rows are never matches."""
    value = exp.Literal.string(normalized)
    cols = [exp.column("hub_key", table="h"), exp.column("display_name", table="h")]
    joined = (
        exp.select()
        .from_(_hub(entity, "h"))
        .join(
            _values(entity, "v"),
            on=exp.EQ(
                this=exp.column("hub_key", table="v"), expression=exp.column("hub_key", table="h")
            ),
        )
    )
    held = _held("identifier" if kind is not None else "name", kind)
    if min_score is None or min_score == 1.0:
        return (
            joined.select(*cols, exp.alias_(exp.Literal.number(1.0), "score"))
            .where(
                exp.and_(
                    _live("h"), held, exp.EQ(this=exp.column("value", table="v"), expression=value)
                )
            )
            .distinct()
            .order_by(exp.column("hub_key"))
            .sql(dialect="postgres")
        )
    # The similarity an entity's fuzzy candidates are scored by (entities.weights).
    from provisa.entities.weights import similarity_expr

    sim = similarity_expr(exp.column("value", table="v"), value)
    scored = joined.select(
        *cols,
        exp.alias_(sim, "score"),
        exp.column("value", table="v"),
    ).where(exp.and_(_live("h"), held))
    # Each hub row's best is ranked by its computed score, never by the similarity expression:
    # an engine guards its division (PostgreSQL's division by zero), and a guard that can raise
    # is volatile, which DuckDB refuses in a window's ORDER BY.
    best = sqlglot.parse_one(
        "ROW_NUMBER() OVER (PARTITION BY hub_key ORDER BY score DESC, value)", dialect="postgres"
    )
    ranked = exp.select("hub_key", "display_name", "score", "value", exp.alias_(best, "rn")).from_(
        scored.subquery("s")
    )
    return (
        exp.select("hub_key", "display_name", "score", "value")
        .from_(ranked.subquery("r"))
        .where(
            exp.and_(
                exp.EQ(this=exp.column("rn"), expression=exp.Literal.number(1)),
                exp.GTE(this=exp.column("score"), expression=exp.Literal.number(min_score)),
            )
        )
        .order_by(exp.Ordered(this=exp.column("score"), desc=True), exp.column("hub_key"))
        .sql(dialect="postgres")
    )


async def _explanations(
    request: Any, conn: "Connection", role: str, entity: str, value: str, matched: list[str]
) -> dict[str, dict | None]:
    """REQ-2372: each matched name's explanation against ``value``, from the weights of the
    entity's domains the caller reaches whose names ``role`` reads as they are; None for a name
    none of them holds (a name found only in scanned text, or held only where the caller cannot
    read it)."""
    from provisa.api import _entity_tables
    from provisa.api._entity_admission import WEIGHED, kept_reads
    from provisa.api.admin.capabilities import allowed_domains_request
    from provisa.entities import groundings
    from provisa.entities.weights import explain

    if not matched:
        return {}
    allowed = allowed_domains_request(request)
    reads = await kept_reads(conn, role)
    # A name's weight is counted over every domain feeding the entity.
    domains: list[str] = sorted(
        {
            s["domain_id"]
            for s in await groundings.entity_sources(conn, entity)
            if _readable(allowed, s["domain_id"])
        }
        if reads.entity(entity, WEIGHED)
        else []
    )
    await reads.approved("ENTITY NAME WEIGHTS")
    held = await _entity_tables.name_weights(entity, domains, matched)
    return {n: explain(value, n, held[n]) if n in held else None for n in matched}


async def resolve_entity(
    state: Any,
    role: str,
    request: Any,
    entity: str,
    value: str,
    min_score: float | None = None,
    kind: str | None = None,
) -> dict:
    """The hub keys ``value`` resolves to in entity ``entity``, with scores: a name normalized by
    the entity's name rules, its negative aliases matching nothing and its aliases mapped to the
    names they stand for; or, with ``kind``, an identifier of that kind normalized by its rules.
    ``min_score`` None (or 1): the exact match alone; below 1 a name also matches by similarity.
    Each name match names the hub row's name it matched and its explanation (REQ-2372)."""
    require_role(role, state)
    from provisa.api import _entity_tables
    from provisa.api._entity_admission import built_as_told
    from provisa.api.admin.entities_router import _require_reader
    from provisa.entities import store
    from provisa.entities.model import EntityRefused
    from provisa.entities.runner import FuzzyMatchUnavailable

    _require_reader(request)
    bound = _score_bound(min_score)
    fuzzy = bound is not None and bound < 1.0
    if fuzzy and kind is not None:
        raise ValueError("An identifier matches exactly: omit min_score with kind")
    async with state.model_db.acquire() as conn:
        c = cast("Connection", conn)
        try:
            # REQ-2281 (amended 2026-12-14): its aliases fold a value for a role shown them alone.
            built = await built_as_told(c, role, entity)
            folded = await store._normalized(c, list(built.name_rules), value)
            normalized = (
                folded
                if kind is None
                else await store._normalized(c, list(built.rules_for("identifier", kind)), value)
            )
        except EntityRefused as exc:
            raise _refused(exc) from exc
    answer: dict[str, Any] = {"entity": entity, "value": value, "normalized": normalized}
    if kind is not None:
        answer["kind"] = kind
    # A negative alias is matched as a name folds it, for a name or an identifier (entities.build).
    if folded in built.negative_aliases:
        return {**answer, "negative_alias": True, "matches": []}
    key_value = normalized if kind is not None else built.aliases.get(normalized, normalized)
    if fuzzy and not _entity_tables.entity_store(state, f"resolve {entity}").matches_fuzzy:
        raise FuzzyMatchUnavailable(entity)
    rows = await _governed(_resolve_sql(entity, key_value, kind, bound), role)
    if not rows and key_value != normalized:
        # REQ-2281 (amended 2026-12-14): the name an alias stands for is shown only to a role
        # reading every source it may be of; the value itself to one reading its own column.
        key_value = normalized
        rows = await _governed(_resolve_sql(entity, key_value, kind, bound), role)
    # An exact read matched the value itself; a similarity read names the value it matched.
    matched = [(k, dn, sc, r[0] if fuzzy else key_value) for k, dn, sc, *r in rows]
    matches = [{"hub_key": k, "display_name": dn, "score": float(sc)} for k, dn, sc, _n in matched]
    if kind is None:
        async with state.model_db.acquire() as conn:
            told = await _explanations(
                request,
                cast("Connection", conn),
                role,
                entity,
                key_value,
                [n for *_r, n in matched],
            )
        for match, (*_r, n) in zip(matches, matched, strict=True):
            match["matched"] = n
            match["explanation"] = told[n]
    return {**answer, "matches": matches}


def _link_sql(entity: str, domain_id: str, hub_key: str) -> str:
    """The governed read of ``hub_key``'s links of ``entity`` in ``domain_id``'s link table."""
    from provisa.entities.references import link_read_sql

    select = sqlglot.parse_one(link_read_sql(entity, domain_id), dialect="postgres")
    assert isinstance(select, exp.Select)
    return select.where(
        exp.EQ(this=exp.column("hub_key"), expression=exp.Literal.string(hub_key))
    ).sql(dialect="postgres")


def _mention_kind(entity: str) -> str:
    """The ``entity`` column of a text mention of entity ``entity`` (REQ-2282)."""
    from provisa.entities.text.mentions import TEXT_PREFIX

    return f"{TEXT_PREFIX}entity:{entity}"


#: The link-table columns a text mention is read from: the text column it was found in, the text,
#: the words that matched and its score.
_MENTION_READ = ("source_table", "source_column", "raw_value", "norm_value", "score")


def _mention_sql(entity: str, domain_id: str, hub_key: str) -> str:
    """The governed read of ``hub_key``'s text mentions in ``domain_id``'s link table (REQ-2282):
    the link table's governance from the text's own inputs applies to them as to its links."""
    from provisa.entities.served import link_table

    return (
        exp.select(*(exp.column(c) for c in _MENTION_READ))
        .from_(_domain_table(link_table(domain_id)))
        .where(
            exp.and_(
                exp.EQ(
                    this=exp.column("entity"), expression=exp.Literal.string(_mention_kind(entity))
                ),
                exp.EQ(this=exp.column("hub_key"), expression=exp.Literal.string(hub_key)),
            )
        )
        .order_by(exp.column("source_table"), exp.column("raw_value"))
        .sql(dialect="postgres")
    )


async def mentions_read(
    state: Any, role: str, request: Any, entity: str, hub_key: str
) -> list[tuple[str, str, str, str, str, float]]:
    """Each mention of ``hub_key`` in the scanned texts the caller may read (REQ-2282): its text's
    domain, table and column, the text, the words that matched and the score. A mention stands in
    the link table of its text's domain, whose governance is the text's own."""
    from provisa.api.admin.capabilities import allowed_domains_request
    from provisa.api.admin.entities_router import _input_judge
    from provisa.entities.served import LINKS

    allowed = allowed_domains_request(request)
    sees = _input_judge(request)
    return [
        (domain_id, table, column, text, matched, float(score))
        for domain_id in sorted(await _built(state, LINKS))
        if _readable(allowed, domain_id)
        for table, column, text, matched, score in await _governed(
            _mention_sql(entity, domain_id, hub_key), role
        )
        if sees(domain_id, table, column)
    ]


async def _hidden_links(state: Any, entity: str, hub_key: str, domains: list[str]) -> int:
    """How many of ``hub_key``'s references (its links and its text mentions) stand in the link
    tables of ``domains``, read as the system: only the count leaves here."""
    from provisa.api._entity_tables import entity_store
    from provisa.entities.references import reference_links
    from provisa.entities.served import link_table
    from provisa.entities.sql_tree import and_all, col, count, eq, lit, or_all, paren, select

    writer = entity_store(state, f"references of {entity}")
    hidden = 0
    for domain_id in domains:
        table = link_table(domain_id)
        if not await writer.exists(table):
            continue
        of_entity = paren(and_all([eq(col("entity"), lit(entity)), reference_links()]))
        mention = eq(col("entity"), lit(_mention_kind(entity)))
        [(found,)] = await writer.read(
            select(
                [count()],
                writer.node(table),
                where=and_all(
                    [eq(col("hub_key"), lit(hub_key)), paren(or_all([of_entity, mention]))]
                ),
            )
        )
        hidden += int(found)
    return hidden


def _grouped(found: "dict[str, dict[str, dict[str, list]]]", row) -> dict:
    return {
        domain: {
            table: {column: [row(x) for x in items] for column, items in by_column.items()}
            for table, by_column in by_table.items()
        }
        for domain, by_table in found.items()
    }


#: REQ-2375: what a caller is told where its role's read of why the rows belong failed. It names
#: nothing: a refusal's own words name the column that is hidden, a source's the table.
ROWS_UNREAD = "Why the source rows belong could not be read."


def _spelling(held: dict) -> dict:
    """A spelling of a record's values as the tool tells it."""
    told = ("domain_id", "table_name", "column_name", "value", "rows", "equals")
    return {k: held[k] for k in told}


async def _why(request: Any, role: str, entity: str, hub_key: str) -> dict:
    """Why each source row of ``hub_key`` that ``role`` may read belongs (REQ-2375): ``rows``, and
    the ``spellings`` their ``evidence`` names by place; ``rows_unread`` says they are not told."""
    from provisa.api.admin import entity_record_router

    try:
        rows, spelled = await entity_record_router.why_rows(request, role, entity, hub_key)
    except Exception:
        # REQ-2375: the reasons are read of the values and source tables, which the references are
        # not. A mask, a hidden column or a source that does not answer costs the reasons, said to
        # be unread, and never the references the role may read.
        logger.exception("why the rows of a %s record belong could not be read as %s", entity, role)
        return {"rows": None, "spellings": None, "rows_unread": ROWS_UNREAD}
    return {
        "rows": [_why_row(r) for r in rows],
        "spellings": [_spelling(s) for s in spelled],
        "rows_unread": None,
    }


def _why_row(row: dict) -> dict:
    """A source row of a record as the tool tells it: where it is, its key, and why it belongs."""
    from provisa.api.admin import entity_record_router

    why = row["evidence"]
    alias, reference = why["alias"], why["reference"]
    return {
        "domain_id": row["domain_id"],
        "table_name": row["table_name"],
        "key": None if row["key"] is None else {k["column_name"]: k["value"] for k in row["key"]},
        "rule": why["rule"],
        # The record view tells a crosswalk beside the match; here its space says it.
        "key_space": why["key_space"]
        if reference is None
        else entity_record_router.crosswalk_space(reference),
        "score": why["score"],
        "evidence": why["values"],
        "alias_of": None if alias is None else alias["canonical"],
        "master_id": None if reference is None else reference["master_id"],
    }


async def entity_references(state: Any, role: str, request: Any, entity: str, hub_key: str) -> dict:
    """Hub key ``hub_key``'s references the caller may see, and its text mentions (REQ-2282),
    each grouped by domain, table and column: a link with its raw value and score, a mention with
    its text, the words that matched and its score. Those in domains it cannot read are a count
    (``hidden_count``), None when the entity's disclosure hides even that. ``rows``: each source
    row of the hub key the caller may read, with the rule, evidence and score it belongs by
    (REQ-2375, :func:`_why`)."""
    require_role(role, state)
    from provisa.api.admin import entity_record_router
    from provisa.api.admin.capabilities import allowed_domains_request
    from provisa.api.admin.entities_router import _input_judge, _require_reader
    from provisa.api.errors import ApiError
    from provisa.entities import groundings, store
    from provisa.entities.references import link_of, references
    from provisa.entities.served import LINKS

    _require_reader(request)
    allowed = allowed_domains_request(request)
    async with state.model_db.acquire() as conn:
        found = await store.get_entity(cast("Connection", conn), entity)
        if found is None:
            raise ApiError(404, "entity.not_found", f"No entity {entity!r}", name=entity)
        sources = await groundings.entity_sources(cast("Connection", conn), entity)
    space_told = entity_record_router.spaces_told(request, role, sources)
    # Every built link table: a value link stands in a grounding's domain, a mention in the domain
    # of the text it was found in.
    domains = sorted(await _built(state, LINKS))
    readable = [d for d in domains if _readable(allowed, d)]
    sees = _input_judge(request)
    links: list[Link] = []
    for domain_id in readable:
        rows = await _governed(_link_sql(entity, domain_id, hub_key), role)
        links.extend(link_of(domain_id, row) for row in rows)
    mentions: dict[str, dict[str, dict[str, list[dict]]]] = {}
    for domain_id, table, column, text, matched, score in await mentions_read(
        state, role, request, entity, hub_key
    ):
        mentions.setdefault(domain_id, {}).setdefault(table, {}).setdefault(column, []).append(
            {"text": text, "matched": matched, "score": score}
        )
    seen = references(
        links, reads_domain=lambda _d: True, sees_column=sees, disclosure=found["disclosure"]
    )
    disclosed = found["disclosure"] == "count"
    hidden = (
        await _hidden_links(state, entity, hub_key, [d for d in domains if d not in readable])
        if disclosed
        else None
    )
    return {
        "entity": entity,
        "hub_key": hub_key,
        "references": _grouped(
            seen.grouped,
            lambda lk: {
                "raw_value": lk.raw_value,
                "score": lk.score,
                "rung": lk.rung,
                # A space may name a table or a column: told to a caller served it.
                "rung_key_space": space_told(lk.rung, lk.rung_key_space),
            },
        ),
        **await _why(request, role, entity, hub_key),
        "mentions": mentions,
        "hidden_count": hidden,
    }


@dataclass(frozen=True)
class _Step:
    """One edge walked: from ``from_key`` to ``to_key`` as ``rel`` (the type's name), along the
    edge's direction (``out``) or against it (``in``: REQ-2281 rule 3, one name read both ways)."""

    from_key: str
    rel: str
    to_key: str
    score: float
    domain_id: str
    source_table: str
    direction: str = "out"

    def row(self) -> dict:
        return {
            "from_key": self.from_key,
            "rel": self.rel,
            "direction": self.direction,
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
) -> "tuple[dict[str, list[EdgeType]], set[tuple[str, bool]]]":
    """The types by name (one name may type several pairs of entities, REQ-2281 rule 3), and the
    (type, backward) directions a walk follows: both ways of every type, or both ways of the one
    ``rel_type`` names."""
    from provisa.entities.model import EntityRefused

    by_name: dict[str, list[EdgeType]] = {}
    for t in types:
        by_name.setdefault(t.name, []).append(t)
    if rel_type is None:
        return by_name, {(n, back) for n in by_name for back in (False, True)}
    if rel_type in by_name:
        return by_name, {(rel_type, False), (rel_type, True)}
    raise _refused(
        EntityRefused(
            f"{rel_type!r} is no relationship type entity edges are served under",
            "entity.edge_type_not_found",
            name=rel_type,
        )
    )


def _edge_sql(domain_id: str, keys: list[str], type_names: list[str]) -> str:
    from provisa.entities.served import edge_table

    return (
        exp.select("from_key", "type", "to_key", "score", "source_table")
        .from_(_domain_table(edge_table(domain_id)))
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
    from provisa.entities.sql_tree import and_all, col, in_values, lit, or_all, paren, select

    writer = entity_store(state, "entity graph walk")
    out: set[tuple[str, str, str, str]] = set()

    def listed(values: list[str]) -> list[exp.Expr]:
        return [lit(v) for v in values]

    for domain_id in domains:
        table = edge_table(domain_id)
        if not await writer.exists(table):
            continue
        touching = or_all(
            [in_values(col("from_key"), listed(keys)), in_values(col("to_key"), listed(keys))]
        )
        rows = await writer.read(
            select(
                [col("from_key"), col("type"), col("to_key")],
                writer.node(table),
                where=and_all([paren(touching), in_values(col("type"), listed(type_names))]),
            )
        )
        out.update((domain_id, str(f), str(t), str(k)) for f, t, k in rows)
    return out


def _steps_from(
    node: str,
    entity: str,
    edges: list[tuple[str, str, str, str, float, str]],
    by_name: "dict[str, list[EdgeType]]",
    directions: set[tuple[str, bool]],
) -> list[tuple[str, _Step]]:
    """The edges of ``edges`` that leave hub row ``node`` of ``entity`` in a walked direction, each
    with the entity of the row it reaches."""
    out: list[tuple[str, _Step]] = []
    for domain_id, f, type_name, t, score, table in edges:
        for edge_type in by_name.get(type_name, ()):
            if f == node and (type_name, False) in directions and edge_type.from_entity == entity:
                out.append(
                    (edge_type.to_entity, _Step(node, type_name, t, score, domain_id, table))
                )
            if t == node and (type_name, True) in directions and edge_type.to_entity == entity:
                out.append(
                    (
                        edge_type.from_entity,
                        _Step(node, type_name, f, score, domain_id, table, "in"),
                    )
                )
    return out


async def _reached_entities(role: str, steps: list[tuple[str, _Step]]) -> list[tuple[str, _Step]]:
    """``steps`` with each reached row under the one entity whose hub holds it: one name may type
    edges from an entity to several others (REQ-2281 rule 3; a document's MENTIONS, rule 13), and
    an edge names its ends by hub key alone. A row no such hub holds for the caller is dropped."""
    candidates: dict[str, set[str]] = {}
    for entity, step in steps:
        candidates.setdefault(step.to_key, set()).add(entity)
    by_entity: dict[str, list[str]] = {}
    for key, entities in candidates.items():
        if len(entities) > 1:
            for entity in entities:
                by_entity.setdefault(entity, []).append(key)
    held: set[tuple[str, str]] = set()
    for entity, keys in sorted(by_entity.items()):
        sql = (
            exp.select("hub_key")
            .from_(_hub(entity))
            .where(_keys_in("hub_key", sorted(keys)))
            .sql(dialect="postgres")
        )
        held |= {(entity, str(r[0])) for r in await _governed(sql, role)}
    return [
        (entity, step)
        for entity, step in steps
        if len(candidates[step.to_key]) == 1 or (entity, step.to_key) in held
    ]


async def _display_names(role: str, reached: dict[str, _Reached]) -> dict[str, str | None]:
    """Each reached hub row's display name, read from its entity's hub as the caller."""
    by_entity: dict[str, list[str]] = {}
    for key, node in reached.items():
        by_entity.setdefault(node.entity, []).append(key)
    out: dict[str, str | None] = {}
    for entity, keys in sorted(by_entity.items()):
        sql = (
            exp.select("hub_key", "display_name")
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
    its name, both ways (REQ-2281 rule 3). Edges in domains the caller cannot read
    stop the walk and are counted in ``hidden_edges``: None when the entity's disclosure hides
    even that count."""
    require_role(role, state)
    from provisa.api.admin.capabilities import allowed_domains_request
    from provisa.api.admin.entities_router import _require_reader
    from provisa.api.errors import ApiError
    from provisa.entities import mention_edges, store
    from provisa.entities.served import EDGES

    _require_reader(request)
    if isinstance(depth, bool) or int(depth) < 1:
        raise ValueError(f"depth is a whole number of at least 1, not {depth!r}")
    bound = _score_bound(min_score)
    allowed = allowed_domains_request(request)
    async with state.model_db.acquire() as conn:
        c = cast("Connection", conn)
        described = await store.get_entity(c, entity)
        if described is None:
            raise ApiError(404, "entity.not_found", f"No entity {entity!r}", name=entity)
        types = await mention_edges.in_force(c)
    disclosed = described["disclosure"] == "count"
    by_name, directions = _walked_types(types, rel_type)
    type_names = sorted({name for name, _ in directions})
    domains = sorted(await _built(state, EDGES))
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
        if disclosed:
            hidden |= await _hidden_edges(state, hidden_domains, keys, type_names)
        found: dict[str, _Reached] = {}
        for node in keys:
            here = reached[node]
            steps = _steps_from(node, here.entity, edges, by_name, directions)
            for to_entity, step in await _reached_entities(role, steps):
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
    names = await _display_names(role, reached) if reached else {}
    return {
        "entity": entity,
        "hub_key": hub_key,
        "neighbors": [
            {
                "entity": node.entity,
                "hub_key": key,
                "display_name": names.get(key),
                "depth": node.depth,
                "confidence": node.confidence,
                "path": [step.row() for step in node.path],
            }
            for key, node in sorted(reached.items(), key=lambda kv: (kv[1].depth, kv[0]))
        ],
        "hidden_edges": len(hidden) if disclosed else None,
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
        "message": client_text(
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
    grounding_role: str | None = None,
    key_space: str | None = None,
    separator: str | None = None,
    requested_by: str,
) -> dict:
    """Ask the stewards of a column's domain to make the column a source of entity ``entity``: an
    ``entity_grounding`` request, as the Entities page raises it, whose approval grounds the column
    to the entity's term (where it is grounded to a term the entity does not span) and confirms
    its role (``grounding_role``, with its key space and an alias's separator). Never grounds it. The
    caller reaches the column's domain; refusals the approval would meet are given now, by name."""
    require_role(role, state)
    from provisa.api.admin.capabilities import require_domain_request
    from provisa.api.admin.domain_guard import table_domain
    from provisa.api.admin.request_queue import deciding_right, raise_request
    from provisa.api.errors import ApiError
    from provisa.api.mcp.tools import _refuse_table_outside_selection
    from provisa.entities import groundings, store
    from provisa.entities.model import EntityRefused

    why = _reason(reason)
    payload: dict[str, Any] = {"table_id": int(table_id), "column_name": column}
    async with state.model_db.acquire() as conn:
        c = cast("Connection", conn)
        found = await store.get_entity(c, entity)
        if found is None:
            raise ApiError(404, "entity.not_found", f"No entity {entity!r}", name=entity)
        await _refuse_table_outside_selection(c, table_id)
        domain = await table_domain(c, table_id)
        require_domain_request(request, domain)
        try:
            if grounding_role is not None:
                groundings.check_role(grounding_role, key_space, separator)
            term_id = await groundings._grounded_term(c, table_id, column)
            if term_id is None:
                raise EntityRefused(
                    f"Column {column!r} of table {table_id} is grounded to no term",
                    "entity.not_grounded",
                    tableId=table_id,
                    column=column,
                )
            spanned = {
                (g["table_id"], g["column_name"])
                for g in await groundings.entity_groundings_of(c, found["term_id"])
            }
            if (int(table_id), column) not in spanned:
                await groundings.refuse_last_grounding(c, table_id, column)
                payload["to_term_id"] = found["term_id"]
            elif grounding_role is None:
                raise EntityRefused(
                    f"Column {column!r} of table {table_id} is grounded to entity {entity!r}'s "
                    "term already: name the role to confirm",
                    "entity.already_grounded",
                    entity=entity,
                    column=column,
                )
        except EntityRefused as exc:
            raise _refused(exc) from exc
        if grounding_role is not None:
            payload.update(
                role=grounding_role,
                key_space=key_space,
                separator=separator,
            )
        payload["reason"] = why
        request_id = await raise_request(
            c, groundings.REQUEST_TYPE, payload, requested_by, state=state
        )
    return {
        "request_id": request_id,
        "status": "pending",
        "message": client_text(
            f"Queued as request #{request_id}: a holder of "
            f"{deciding_right(groundings.REQUEST_TYPE)!r} in domain {domain!r} decides it on the "
            "Requests page."
        ),
    }
