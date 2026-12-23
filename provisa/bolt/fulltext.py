# Copyright (c) 2026 Kenneth Stott
# Canary: d84cadf0-78dc-43b8-920b-d60b3764d979
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Neo4j's full-text indexes, answered by Provisa's own text search (REQ-2167, amended
2026-12-22: Bloom and Linkurious).

A graph tool's search box (Bloom's, Linkurious's) lists the full-text indexes (``db.indexes``,
``SHOW INDEXES``) and searches through them with ``db.index.fulltext.queryNodes`` and
``db.index.fulltext.queryRelationships``. Here:

* **The indexes.** A node label has one full-text index when the role may search any of its
  table's columns the model indexes for text (``provisa.search_text``'s columns: tagged
  ``natural_language``, read plainly by the role, its key read plainly; :func:`provisa.vector.
  text_runtime.searchable`). The index's properties are those columns, each by the property the
  node publishes it as. A masked column is not searched, so it is not among them.
* **The name rule.** An index is named ``<type name>_fulltext``: the label's type name (the label
  with its domain, joined by ``_``: ``SalesAnalytics_Orders``) and ``_fulltext``. It is the same
  for every role and every connection, and never changes while the label does not.
* **Relationships.** A relationship type has no full-text index: the text search indexes tables,
  and a relationship is a join, so ``queryRelationships`` refuses every name, as Neo4j refuses a
  name that is no relationship full-text index.
* **A query.** The query string is read as Lucene reads it (:mod:`provisa.bolt.lucene`) and mapped
  onto the text search: its words are the question, which ranks the index's rows by meaning and by
  keyword; its required and prohibited clauses keep and drop rows. Each row is read as a node by
  the role, through the one governed read (masks, row rules), and given its best score among the
  index's columns. Rows come best first; ``options`` ``skip`` and ``limit`` are honoured. With no
  ``limit``, every row of the label the role reads is ranked, as Neo4j answers every hit.
* **Errors.** An unknown index, one the role cannot search, a node index asked of relationships and
  a query Lucene cannot parse are each Neo4j's ``ProcedureCallFailed``, worded as Neo4j words it.

The answers need not be Lucene's hits or scores: they keep Neo4j's contract (maintainer
2026-12-22, CONTRACT, NOT EQUIVALENCE).
"""

# Requirements: REQ-2167, REQ-2282

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from provisa.bolt import lucene

QUERY_NODES = "db.index.fulltext.queryNodes"
QUERY_RELATIONSHIPS = "db.index.fulltext.queryRelationships"

#: Each procedure's Neo4j signature, as SHOW PROCEDURES lists it.
SIGNATURES = {
    QUERY_NODES: (
        f"{QUERY_NODES}(indexName :: STRING, queryString :: STRING, options = {{}} :: MAP) :: "
        "(node :: NODE, score :: FLOAT)"
    ),
    QUERY_RELATIONSHIPS: (
        f"{QUERY_RELATIONSHIPS}(indexName :: STRING, queryString :: STRING, options = {{}} :: "
        "MAP) :: (relationship :: RELATIONSHIP, score :: FLOAT)"
    ),
}

NAME_SUFFIX = "_fulltext"
INDEX_PROVIDER = "fulltext-1.0"
#: The options a query honours.
OPTIONS = ("skip", "limit")

#: SHOW INDEXES' columns (Neo4j 5).
SHOW_COLUMNS = [
    "id",
    "name",
    "state",
    "populationPercent",
    "type",
    "entityType",
    "labelsOrTypes",
    "properties",
    "indexProvider",
    "owningConstraint",
    "lastRead",
    "readCount",
]
#: db.indexes()' columns (Neo4j 4).
DB_INDEXES_COLUMNS = [
    "id",
    "name",
    "state",
    "populationPercent",
    "uniqueness",
    "type",
    "entityType",
    "labelsOrTypes",
    "properties",
    "provider",
]

PROCEDURE_CALL_FAILED = "Neo.ClientError.Procedure.ProcedureCallFailed"


class FulltextCallFailed(ValueError):
    """A full-text procedure call Neo4j would fail, said as Neo4j says it."""

    code = PROCEDURE_CALL_FAILED

    def __init__(self, procedure: str, cause: str) -> None:
        super().__init__(f"Failed to invoke procedure `{procedure}`: Caused by: {cause}")


def _no_such_index(procedure: str, name: str) -> FulltextCallFailed:
    return FulltextCallFailed(
        procedure,
        f"java.lang.IllegalArgumentException: There is no such fulltext schema index: {name}",
    )


@dataclass(frozen=True)
class TextIndex:
    """One full-text index: its name, the label it is on, the node's type name (its key in the
    role's label map), its properties and the text search's names of its table and columns."""

    name: str
    label: str
    type_name: str
    properties: tuple[str, ...]
    domain: str
    table: str
    columns: tuple[str, ...]

    @property
    def table_ref(self) -> str:
        """The table as search_text's ``tables`` names it."""
        return f"{self.domain}.{self.table}"


def index_name(type_name: str) -> str:
    """The full-text index name of the label whose type name is ``type_name``."""
    return f"{type_name}{NAME_SUFFIX}"


def _graph(state: Any, role_id: str) -> Any:
    from provisa.bolt.apoc_meta import _graph

    return _graph(state, role_id)


async def text_indexes(state: Any, role_id: str) -> list[TextIndex]:
    """The full-text indexes ``role_id`` reads, by name."""
    from provisa.vector.text_runtime import searchable

    graph = _graph(state, role_id)
    columns, _ = await searchable(state, role_id)
    by_table: dict[int, list[Any]] = {}
    for c in columns:
        by_table.setdefault(c.target.table_id, []).append(c)
    out: list[TextIndex] = []
    for nm in graph.nodes.values():
        if nm.traversal_only or nm.table_id not in by_table:
            continue
        held = [c for c in by_table[nm.table_id] if c.column.column in nm.properties.values()]
        if not held:
            continue
        out.append(
            TextIndex(
                name=index_name(nm.type_name),
                label=nm.table_label,
                type_name=nm.type_name,
                properties=tuple(nm.property_of(c.column.column) for c in held),
                domain=held[0].column.domain,
                table=held[0].column.table,
                columns=tuple(c.column.column for c in held),
            )
        )
    return sorted(out, key=lambda i: i.name)


def _index_id(name: str) -> int:
    """A stable id for an index of ``name``, as SHOW INDEXES lists one."""
    import zlib

    return zlib.crc32(name.encode()) & 0x7FFFFFFF


def show_rows(indexes: list[TextIndex]) -> list[list[Any]]:
    """SHOW INDEXES' rows of ``indexes``."""
    return [
        [
            _index_id(i.name),
            i.name,
            "ONLINE",
            100.0,
            "FULLTEXT",
            "NODE",
            [i.label],
            list(i.properties),
            INDEX_PROVIDER,
            None,
            None,
            0,
        ]
        for i in indexes
    ]


def db_indexes_rows(indexes: list[TextIndex]) -> list[list[Any]]:
    """db.indexes()' rows of ``indexes``."""
    return [
        [
            _index_id(i.name),
            i.name,
            "ONLINE",
            100.0,
            "NONUNIQUE",
            "FULLTEXT",
            "NODE",
            [i.label],
            list(i.properties),
            INDEX_PROVIDER,
        ]
        for i in indexes
    ]


_SHOW_RE = re.compile(
    r"^\s*SHOW\s+(?:(?P<kind>[A-Za-z]+)\s+)?INDEX(?:ES)?\b(?P<more>.*?)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_YIELD_RE = re.compile(r"^\s*YIELD\s+(?P<items>.+)$", re.IGNORECASE | re.DOTALL)
_DB_INDEXES_RE = re.compile(
    r"^\s*CALL\s+db\.indexes\s*\(\s*\)\s*(?P<more>.*?)\s*;?\s*$", re.IGNORECASE | re.DOTALL
)
_NAME_RE = re.compile(r"^[A-Za-z_]\w*$")


def _yielded(
    statement: str, more: str, columns: list[str], rows: list[list[Any]]
) -> tuple[list[str], list[list[Any]]]:
    """``rows`` as a trailing ``YIELD *`` or ``YIELD col, ...`` keeps them; anything else after the
    listing is refused by name."""
    more = more.strip()
    if not more:
        return columns, rows
    m = _YIELD_RE.match(more)
    if m is None:
        raise ValueError(
            f"{statement.strip()!r}: only YIELD may follow an index listing; not {more!r}"
        )
    items = m.group("items").strip()
    if items == "*":
        return columns, rows
    names = [s.strip() for s in items.split(",")]
    for name in names:
        if not _NAME_RE.match(name) or name not in columns:
            raise ValueError(
                f"YIELD after an index listing names its columns ({', '.join(columns)}); "
                f"not {name!r}"
            )
    at = [columns.index(n) for n in names]
    return names, [[r[i] for i in at] for r in rows]


async def listing(
    statement: str, state: Any, role_id: str
) -> tuple[list[str], list[list[Any]]] | None:
    """``statement``'s answer when it lists indexes outside a graph session -- ``SHOW [ALL |
    FULLTEXT] INDEXES`` or ``CALL db.indexes()`` -- the role's full-text indexes; another kind of
    index listed (``SHOW RANGE INDEXES``) has none. None for any other statement."""
    shown = _SHOW_RE.match(statement)
    if shown is not None:
        kind = (shown.group("kind") or "ALL").upper()
        indexes = await text_indexes(state, role_id) if kind in ("ALL", "FULLTEXT") else []
        return _yielded(statement, shown.group("more"), SHOW_COLUMNS, show_rows(indexes))
    called = _DB_INDEXES_RE.match(statement)
    if called is not None:
        indexes = await text_indexes(state, role_id)
        return _yielded(
            statement, called.group("more"), DB_INDEXES_COLUMNS, db_indexes_rows(indexes)
        )
    return None


def _options(procedure: str, options: Any) -> tuple[int, int | None]:
    """The query's skip and limit (None: no limit); an option not honoured is refused by name."""
    if options is None:
        return 0, None
    if not isinstance(options, dict):
        raise FulltextCallFailed(
            procedure, f"java.lang.IllegalArgumentException: options must be a map, not {options!r}"
        )
    unknown = sorted(set(options) - set(OPTIONS))
    if unknown:
        raise FulltextCallFailed(
            procedure,
            f"java.lang.IllegalArgumentException: the option {unknown[0]!r} is not answered by "
            f"Provisa's text search (it honours {', '.join(OPTIONS)})",
        )
    out: dict[str, int | None] = {"skip": 0, "limit": None}
    for key in OPTIONS:
        if key not in options or options[key] is None:
            continue
        value = options[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise FulltextCallFailed(
                procedure,
                f"java.lang.IllegalArgumentException: the option {key!r} is a non-negative "
                f"integer, not {value!r}",
            )
        out[key] = value
    skip = out["skip"]
    assert skip is not None
    return skip, out["limit"]


def _parsed(procedure: str, query: Any) -> lucene.Group:
    if not isinstance(query, str):
        raise FulltextCallFailed(
            procedure, f"java.lang.IllegalArgumentException: queryString is text, not {query!r}"
        )
    try:
        return lucene.parse(query)
    except lucene.LuceneSyntaxError as exc:
        raise FulltextCallFailed(
            procedure, f"org.apache.lucene.queryparser.classic.ParseException: {exc}"
        ) from exc
    except lucene.LuceneUnsupported as exc:
        raise FulltextCallFailed(procedure, str(exc)) from exc


def _key_types(nm: Any, props: list[str]) -> list[str]:
    from provisa.core.ir_types import to_ir

    registered = dict(nm.property_types)
    return [to_ir(registered.get(p, "text")) for p in props]


_INTEGERS = frozenset({"smallint", "integer", "bigint"})
_TEXTS = frozenset({"text", "varchar", "char", "uuid"})


def _key_value(text: str, ir: str) -> Any:
    return int(text) if ir in _INTEGERS else text


def _read_statement(nm: Any, key_props: list[str], keys: list[list[str]]) -> tuple[str, dict]:
    """The governed read of the nodes whose keys are ``keys`` (each the key's values as text)."""
    types = _key_types(nm, key_props)
    params: dict[str, Any] = {}

    def side(prop: str, ir: str) -> str:
        return f"n.`{prop}`" if ir in _INTEGERS | _TEXTS else f"toString(n.`{prop}`)"

    if len(key_props) == 1:
        params["keys"] = [_key_value(k[0], types[0]) for k in keys]
        where = f"{side(key_props[0], types[0])} IN $keys"
    else:
        ors = []
        for i, key in enumerate(keys):
            ands = []
            for j, (prop, ir) in enumerate(zip(key_props, types)):
                params[f"k{i}_{j}"] = _key_value(key[j], ir)
                ands.append(f"{side(prop, ir)} = $k{i}_{j}")
            ors.append("(" + " AND ".join(ands) + ")")
        where = " OR ".join(ors)
    return f"MATCH (n:{nm.label}) WHERE {where} RETURN n", params


async def _key_props(state: Any, nm: Any) -> list[str]:
    """The node's properties its table's declared key is made of, in key order: the columns a hit's
    row key holds."""
    from provisa.vector.text_runtime import declared_keys

    async with state.model_db.acquire() as conn:
        keys = await declared_keys(conn, [nm.table_id])
    return [nm.property_of(c) for c in keys[nm.table_id]]


async def _run(cypher: str, params: dict, role_id: str) -> list[dict]:
    from provisa.bolt.session import _execute_cypher

    cols, rows, _ = await _execute_cypher(cypher, params, role_id, include_ops=False)
    return [dict(zip(cols, r)) for r in rows]


async def _nodes(
    state: Any, role_id: str, nm: Any, key_props: list[str], row_keys: list[str]
) -> dict[str, dict]:
    """The nodes the role reads whose row keys are ``row_keys``, by row key."""
    from provisa.vector.text_embedding import key_values, row_key

    if not row_keys:
        return {}
    keys = [key_values(k, len(key_props)) for k in row_keys]
    cypher, params = _read_statement(nm, key_props, keys)
    out: dict[str, dict] = {}
    for row in await _run(cypher, params, role_id):
        node = row["n"]
        props = node["properties"]
        out[row_key([props[p] for p in key_props])] = node
    return out


async def _row_count(role_id: str, nm: Any) -> int:
    rows = await _run(f"MATCH (n:{nm.label}) RETURN count(n) AS c", {}, role_id)
    return int(rows[0]["c"]) if rows else 0


def _index_named(procedure: str, name: Any, indexes: list[TextIndex]) -> TextIndex:
    """The node index ``name`` among the role's; refused as Neo4j refuses a name that is none."""
    found = next((i for i in indexes if i.name == name), None)
    if found is None:
        raise _no_such_index(procedure, str(name))
    return found


def _document(node: dict, index: TextIndex) -> dict[str, str]:
    props = node.get("properties") or {}
    return {p: str(props[p]) for p in index.properties if props.get(p) is not None}


async def _ranked(
    state: Any, role_id: str, index: TextIndex, query: lucene.Group, wanted: int
) -> list[tuple[dict, float]]:
    """The index's rows the query keeps, best first: at least ``wanted`` of them where there are
    that many. A search asked for too few to fill ``wanted`` once the query's clauses have kept
    and dropped its rows is asked again for more (``text_search.WIDER`` times as many)."""
    from provisa.vector.text_runtime import search_as
    from provisa.vector.text_search import WIDER

    procedure = QUERY_NODES
    asked = lucene.question(query)
    if not asked:
        raise FulltextCallFailed(
            procedure,
            "org.apache.lucene.queryparser.classic.ParseException: the query names no word to "
            "search for",
        )
    nm = _graph(state, role_id).nodes[index.type_name]
    key_props = await _key_props(state, nm)
    k = max(wanted, 1)
    while True:
        found = await search_as(state, role_id, asked, tables=frozenset({index.table_ref}), k=k)
        unsearched = [n for n in found["not_searched"] if n["column"] in index.columns]
        if unsearched:
            first = unsearched[0]
            raise FulltextCallFailed(
                procedure,
                f"the index {index.name}'s property {first['column']} was not searched: "
                f"{first['reason']}",
            )
        best: dict[str, float] = {}
        for hit in found["hits"]:
            key = str(hit["row_key"])
            best[key] = max(best.get(key, 0.0), float(hit["score"]))
        nodes = await _nodes(state, role_id, nm, key_props, list(best))
        kept = [
            (nodes[key], score)
            for key, score in best.items()
            if key in nodes and lucene.admits(query, _document(nodes[key], index))
        ]
        if len(kept) >= wanted or len(found["hits"]) < k:
            kept.sort(key=lambda pair: -pair[1])
            return kept
        k *= WIDER


async def query_nodes(args: dict, state: Any, role_id: str) -> list[dict]:
    """``db.index.fulltext.queryNodes(indexName, queryString, options)``: one row per node the
    query finds (``node``, ``score``, a float), best first."""
    procedure = QUERY_NODES
    index = _index_named(procedure, args.get("indexName"), await text_indexes(state, role_id))
    query = _parsed(procedure, args.get("queryString"))
    skip, limit = _options(procedure, args.get("options"))
    if limit == 0:
        return []
    if limit is None:
        wanted = await _row_count(role_id, _graph(state, role_id).nodes[index.type_name])
        if wanted == 0:
            return []
    else:
        wanted = skip + limit
    ranked = await _ranked(state, role_id, index, query, wanted)
    window = ranked[skip:] if limit is None else ranked[skip : skip + limit]
    return [{"node": node, "score": float(score)} for node, score in window]


async def query_relationships(args: dict, state: Any, role_id: str) -> list[dict]:
    """``db.index.fulltext.queryRelationships(indexName, queryString, options)``: no relationship
    type has a full-text index, so every name is refused as Neo4j refuses one: a node index's
    as an index on nodes, any other as no such index."""
    procedure = QUERY_RELATIONSHIPS
    name = args.get("indexName")
    if any(i.name == name for i in await text_indexes(state, role_id)):
        raise FulltextCallFailed(
            procedure,
            f"java.lang.IllegalArgumentException: The '{name}' index is an index on nodes, so "
            "it cannot be queried for relationships.",
        )
    raise _no_such_index(procedure, str(name))
