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

* **One listing.** ``SHOW INDEXES`` and ``db.indexes()`` list every index the principal can use:
  the graph session's own and the built-in ones on its tables, marked so (REQ-2176,
  provisa.ephemeral.indexes), then the role's full-text indexes.
* **Node indexes.** A node label has one full-text index when the role may search any of its
  table's columns the model indexes for text (``provisa.search_text``'s columns: tagged
  ``natural_language``, read plainly by the role, its key read plainly; :func:`provisa.vector.
  text_runtime.searchable`). The index's properties are those columns, each by the property the
  node publishes it as. A masked column is not searched, so it is not among them.
* **Relationship indexes.** A relationship type stored in a junction table (REQ-1586) has one when
  the role may search any of the junction's columns that are the relationship's properties, and
  each column of the junction's declared key is one of its properties or one of its two ends (a
  one-column foreign key), so a row the search finds is read back as its relationship.
* **The name rule.** A node index is named ``<type name>_fulltext``: the label's type name (the
  label with its domain, joined by ``_``: ``SalesAnalytics_Orders``) and ``_fulltext``. A
  relationship index is named ``<TYPE>_rel_fulltext``. Each is the same for every role and every
  connection, and never changes while its label or type does not.
* **A query.** The query string is read as Lucene reads it (:mod:`provisa.bolt.lucene`) and mapped
  onto the text search: its words are the question, which ranks the index's rows by meaning and by
  keyword; its required and prohibited clauses keep and drop rows. Each row is read as a node or
  relationship by the role, through the one governed read (masks, row rules), and given its best
  score among the index's columns. Rows come best first; ``options`` ``skip`` and ``limit`` are
  honoured, and an option not honoured is refused by name. With no ``limit``, every row the role
  reads is ranked, up to the role's row cap as every read without a LIMIT is (REQ-005).
* **Errors.** An unknown index, one the role cannot search, an index of the other kind (a node
  index asked of relationships, or the reverse), a query Lucene cannot parse and a column of the
  index the search could not search (not ready, too slow, failed) are each Neo4j's
  ``ProcedureCallFailed``, worded as Neo4j words it: an answer is never partial.

The answers need not be Lucene's hits or scores: they keep Neo4j's contract (maintainer
2026-12-22, CONTRACT, NOT EQUIVALENCE).
"""

# Requirements: REQ-2167, REQ-2176, REQ-2282

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from provisa.bolt import lucene

if TYPE_CHECKING:
    from provisa.compiler.temp_tables import TempSession

QUERY_NODES = "db.index.fulltext.queryNodes"
QUERY_RELATIONSHIPS = "db.index.fulltext.queryRelationships"

NAME_SUFFIX = "_fulltext"
REL_NAME_SUFFIX = "_rel_fulltext"
INDEX_PROVIDER = "fulltext-1.0"
RANGE_PROVIDER = "range-1.0"
NODE = "NODE"
RELATIONSHIP = "RELATIONSHIP"
#: The options a query honours.
OPTIONS = ("skip", "limit")

#: SHOW INDEXES' columns: Neo4j 5's, then the session table an index is on (null for a full-text
#: one) and whether it is built in (REQ-2176).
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
    "table",
    "builtIn",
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
class KeyPart:
    """One column of an index's table key, as a row read back holds it: ``where`` is ``"r"`` (a
    property of the entity read), ``"a"`` or ``"b"`` (a property of the relationship's start or
    end node); ``prop`` the property; ``ir`` its type's IR name."""

    where: str
    prop: str
    ir: str


@dataclass(frozen=True)
class TextIndex:
    """One full-text index: its name, what it is on (``entity_type``, the label or relationship
    type), its properties, the text search's names of its table and columns, its table's key as
    a row read back holds it, and the pattern its rows are read by (``start``/``end``: a
    relationship's end labels, "" for a node)."""

    name: str
    entity_type: str
    label: str
    properties: tuple[str, ...]
    domain: str
    table: str
    columns: tuple[str, ...]
    key: tuple[KeyPart, ...] = field(default=())
    start: str = ""
    end: str = ""

    @property
    def table_ref(self) -> str:
        """The table as search_text's ``tables`` names it."""
        return f"{self.domain}.{self.table}"

    @property
    def variable(self) -> str:
        return "n" if self.entity_type == NODE else "r"

    @property
    def pattern(self) -> str:
        if self.entity_type == NODE:
            return f"(n:{self.label})"
        return f"(a:{self.start})-[r:{self.label}]->(b:{self.end})"


def index_name(type_name: str) -> str:
    """The full-text index name of the label whose type name is ``type_name``."""
    return f"{type_name}{NAME_SUFFIX}"


def relationship_index_name(rel_type: str) -> str:
    """The full-text index name of the relationship type ``rel_type``."""
    return f"{rel_type}{REL_NAME_SUFFIX}"


def _graph(state: Any, role_id: str) -> Any:
    from provisa.bolt.apoc_meta import _graph

    return _graph(state, role_id)


def _ir(types: tuple[tuple[str, str], ...], prop: str) -> str:
    from provisa.core.ir_types import to_ir

    return to_ir(dict(types).get(prop, "text"))


def _node_index(nm: Any, held: list[Any], key: list[str]) -> TextIndex:
    return TextIndex(
        name=index_name(nm.type_name),
        entity_type=NODE,
        label=nm.label,
        properties=tuple(nm.property_of(c.column.column) for c in held),
        domain=held[0].column.domain,
        table=held[0].column.table,
        columns=tuple(c.column.column for c in held),
        key=tuple(
            KeyPart("r", nm.property_of(c), _ir(nm.property_types, nm.property_of(c))) for c in key
        ),
    )


def _relationship_index(graph: Any, rm: Any, held: list[Any], key: list[str]) -> TextIndex | None:
    """The index of junction-backed relationship ``rm``, or None when a column of its junction's
    key is neither one of its properties nor one of its two one-column ends."""
    via = rm.via
    props = {col: prop for prop, col in via.attributes.items()}
    source, target = graph.nodes[rm.source_label], graph.nodes[rm.target_label]
    parts: list[KeyPart] = []
    for col in key:
        if col in props:
            parts.append(KeyPart("r", props[col], _ir(via.attribute_types, props[col])))
        elif via.source_columns == (col,):
            prop = source.property_of(rm.join_source_column)
            parts.append(KeyPart("a", prop, _ir(source.property_types, prop)))
        elif via.target_columns == (col,):
            prop = target.property_of(rm.join_target_column)
            parts.append(KeyPart("b", prop, _ir(target.property_types, prop)))
        else:
            return None
    return TextIndex(
        name=relationship_index_name(rm.rel_type),
        entity_type=RELATIONSHIP,
        label=rm.rel_type,
        properties=tuple(props[c.target.column_name] for c in held),
        domain=held[0].column.domain,
        table=held[0].column.table,
        columns=tuple(c.column.column for c in held),
        key=tuple(parts),
        start=source.label,
        end=target.label,
    )


async def text_indexes(state: Any, role_id: str) -> list[TextIndex]:
    """The full-text indexes ``role_id`` reads, by name."""
    from provisa.vector.text_runtime import declared_keys, searchable

    graph = _graph(state, role_id)
    columns, _ = await searchable(state, role_id)
    by_table: dict[int, list[Any]] = {}
    for c in columns:
        by_table.setdefault(c.target.table_id, []).append(c)
    async with state.model_db.acquire() as conn:
        keys = await declared_keys(conn, sorted(by_table))
    out: list[TextIndex] = []
    for nm in graph.nodes.values():
        if nm.traversal_only or nm.table_id not in by_table:
            continue
        held = [c for c in by_table[nm.table_id] if c.column.column in nm.properties.values()]
        if held:
            out.append(_node_index(nm, held, keys[nm.table_id]))
    # REQ-1586: a relationship stored in a junction table, the junction found by its type name.
    junctions = {m.type_name: m.table_id for m in state.contexts[role_id].tables.values()}
    by_type: dict[str, list[Any]] = {}
    for rm in graph.relationships.values():
        if rm.via is not None:
            by_type.setdefault(rm.rel_type, []).append(rm)
    for rel_type, rms in by_type.items():
        tables = {rm.via.type_name for rm in rms}
        if len(tables) != 1:  # a type over several junctions is no one table to search
            continue
        rm = rms[0]
        table_id = junctions.get(rm.via.type_name)
        if table_id is None or table_id not in by_table:
            continue
        held = [c for c in by_table[table_id] if c.target.column_name in rm.via.attributes.values()]
        if not held:
            continue
        index = _relationship_index(graph, rm, held, keys[table_id])
        if index is not None:
            out.append(index)
    return sorted(out, key=lambda i: i.name)


def _index_id(name: str) -> int:
    """A stable id for an index of ``name``, as SHOW INDEXES lists one."""
    import zlib

    return zlib.crc32(name.encode()) & 0x7FFFFFFF


def _shown_label(index: TextIndex) -> str:
    """The label or type an index is listed on: a node's table label (``Domain:Table`` is two
    labels; the index is on the table's)."""
    return index.label.split(":")[-1] if index.entity_type == NODE else index.label


def show_rows(indexes: list[TextIndex]) -> list[list[Any]]:
    """SHOW INDEXES' rows of ``indexes``."""
    return [
        [
            _index_id(i.name),
            i.name,
            "ONLINE",
            100.0,
            "FULLTEXT",
            i.entity_type,
            [_shown_label(i)],
            list(i.properties),
            INDEX_PROVIDER,
            None,
            None,
            0,
            None,
            False,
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
            i.entity_type,
            [_shown_label(i)],
            list(i.properties),
            INDEX_PROVIDER,
        ]
        for i in indexes
    ]


async def _session_indexes(session: TempSession | None, state: Any) -> list[dict[str, Any]]:
    """The graph session's own indexes and the built-in ones on its tables, as the session lists
    them (REQ-2176)."""
    from provisa.ephemeral.indexes import index_statement

    if session is None:
        return []
    return (await index_statement("SHOW INDEXES", None, session, state)).rows


def _session_show_rows(held: list[dict[str, Any]]) -> list[list[Any]]:
    """SHOW INDEXES' rows of the session's indexes ``held``."""
    return [
        [
            _index_id(i["name"]),
            i["name"],
            "ONLINE",
            100.0,
            i["type"],
            i["entityType"],
            i["labelsOrTypes"],
            i["properties"],
            RANGE_PROVIDER,
            None,
            None,
            0,
            i["table"],
            i["builtIn"],
        ]
        for i in held
    ]


def _session_db_indexes_rows(held: list[dict[str, Any]]) -> list[list[Any]]:
    """db.indexes()' rows of the session's indexes ``held``."""
    return [
        [
            _index_id(i["name"]),
            i["name"],
            "ONLINE",
            100.0,
            "UNIQUE" if i["builtIn"] and i["name"].startswith("key__") else "NONUNIQUE",
            i["type"],
            i["entityType"],
            i["labelsOrTypes"],
            i["properties"],
            RANGE_PROVIDER,
        ]
        for i in held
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
    # REQ-913: client-statement the client's index listing, read where it enters (Cypher, not SQL)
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
    statement: str, state: Any, role_id: str, *, session: TempSession | None = None
) -> tuple[list[str], list[list[Any]]] | None:
    """``statement``'s answer when it lists indexes, None for any other statement. ``SHOW [ALL]
    INDEXES`` and ``CALL db.indexes()`` list every index the principal can use: those of its graph
    ``session`` (REQ-2176), then the role's full-text ones. A kind asked for lists its own:
    ``FULLTEXT`` the full-text ones, ``RANGE`` or ``BTREE`` the session's, any other none."""
    # REQ-913: client-statement the client's index listing, read where it enters (Cypher, not SQL)
    shown = _SHOW_RE.match(statement)
    if shown is not None:
        kind = (shown.group("kind") or "ALL").upper()
        held = await _session_indexes(session, state) if kind in ("ALL", "RANGE", "BTREE") else []
        indexes = await text_indexes(state, role_id) if kind in ("ALL", "FULLTEXT") else []
        rows = _session_show_rows(held) + show_rows(indexes)
        return _yielded(statement, shown.group("more"), SHOW_COLUMNS, rows)
    # REQ-913: client-statement the client's index listing, read where it enters (Cypher, not SQL)
    called = _DB_INDEXES_RE.match(statement)
    if called is not None:
        rows = _session_db_indexes_rows(await _session_indexes(session, state))
        rows += db_indexes_rows(await text_indexes(state, role_id))
        return _yielded(statement, called.group("more"), DB_INDEXES_COLUMNS, rows)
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


_INTEGERS = frozenset({"smallint", "integer", "bigint"})
_TEXTS = frozenset({"text", "varchar", "char", "uuid"})


def _key_value(text: str, ir: str) -> Any:
    return int(text) if ir in _INTEGERS else text


def _read_statement(index: TextIndex, keys: list[list[str]]) -> tuple[str, dict]:
    """The governed read of the index's nodes or relationships whose keys are ``keys`` (each the
    key's values as text)."""
    params: dict[str, Any] = {}

    def side(part: KeyPart) -> str:
        # "r" is the entity read itself: a node's variable is n.
        ref = f"{index.variable if part.where == 'r' else part.where}.`{part.prop}`"
        return ref if part.ir in _INTEGERS | _TEXTS else f"toString({ref})"

    if len(index.key) == 1:
        (part,) = index.key
        params["keys"] = [_key_value(k[0], part.ir) for k in keys]
        where = f"{side(part)} IN $keys"
    else:
        ors = []
        for i, key in enumerate(keys):
            ands = []
            for j, part in enumerate(index.key):
                params[f"k{i}_{j}"] = _key_value(key[j], part.ir)
                ands.append(f"{side(part)} = $k{i}_{j}")
            ors.append("(" + " AND ".join(ands) + ")")
        where = " OR ".join(ors)
    return f"MATCH {index.pattern} WHERE {where} RETURN {index.variable}", params


class ReadLanded(RuntimeError):
    """A governed read answered by a landed result, not rows: a full-text answer is its rows."""


async def _run(cypher: str, params: dict, role_id: str) -> list[dict]:
    from provisa.bolt.session import _execute_cypher

    cols, rows, landed = await _execute_cypher(cypher, params, role_id, include_ops=False)
    if landed is not None:
        raise ReadLanded(f"the read {cypher!r} was landed, not answered with its rows")
    return [dict(zip(cols, r)) for r in rows]


def _row_key_of(index: TextIndex, read: dict) -> str:
    """The row key of an entity read back: its key's values, as the text search keys its row."""
    from provisa.vector.text_embedding import row_key

    holders = {
        "r": read.get("properties") or {},
        "a": (read.get("startNode") or {}).get("properties") or {},
        "b": (read.get("endNode") or {}).get("properties") or {},
    }
    return row_key([holders[p.where][p.prop] for p in index.key])


async def _entities(
    state: Any, role_id: str, index: TextIndex, row_keys: list[str]
) -> dict[str, dict]:
    """The nodes or relationships the role reads whose row keys are ``row_keys``, by row key,
    read ``text_search.KEYS_PER_READ`` keys at a time."""
    from provisa.vector.text_embedding import key_values
    from provisa.vector.text_search import KEYS_PER_READ

    out: dict[str, dict] = {}
    for at in range(0, len(row_keys), KEYS_PER_READ):
        keys = [key_values(k, len(index.key)) for k in row_keys[at : at + KEYS_PER_READ]]
        cypher, params = _read_statement(index, keys)
        for row in await _run(cypher, params, role_id):
            read = row[index.variable]
            out[_row_key_of(index, read)] = read
    return out


async def _every_row(state: Any, role_id: str, index: TextIndex) -> int:
    """How many rows a query with no limit ranks: every one of the index's the role reads, up to
    the role's row cap, as any read without a LIMIT (REQ-005)."""
    from provisa.compiler.stage2 import resolve_row_cap

    rows = await _run(f"MATCH {index.pattern} RETURN count({index.variable}) AS c", {}, role_id)
    count = int(rows[0]["c"])
    cap = resolve_row_cap(state.roles[role_id])
    return count if cap is None else min(count, cap)


def _index_named(procedure: str, name: Any, indexes: list[TextIndex], kind: str) -> TextIndex:
    """The index ``name`` of entity type ``kind`` among the role's; refused as Neo4j refuses a
    name that is none, and an index of the other kind."""
    found = next((i for i in indexes if i.name == name), None)
    if found is None:
        raise _no_such_index(procedure, str(name))
    if found.entity_type != kind:
        on, asked = (
            ("nodes", "relationships") if found.entity_type == NODE else ("relationships", "nodes")
        )
        raise FulltextCallFailed(
            procedure,
            f"java.lang.IllegalArgumentException: The '{name}' index is an index on {on}, so it "
            f"cannot be queried for {asked}.",
        )
    return found


def _document(read: dict, index: TextIndex) -> dict[str, str]:
    props = read.get("properties") or {}
    return {p: str(props[p]) for p in index.properties if props.get(p) is not None}


async def _ranked(
    state: Any, role_id: str, procedure: str, index: TextIndex, query: lucene.Group, wanted: int
) -> list[tuple[dict, float]]:
    """The index's rows the query keeps, best first: at least ``wanted`` of them where there are
    that many. A search asked for too few to fill ``wanted`` once the query's clauses have kept
    and dropped its rows is asked again for more (``text_search.WIDER`` times as many)."""
    from provisa.vector.text_runtime import search_as
    from provisa.vector.text_search import WIDER

    asked = lucene.question(query)
    if not asked:
        raise FulltextCallFailed(
            procedure,
            "org.apache.lucene.queryparser.classic.ParseException: the query names no word to "
            "search for",
        )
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
        reads = await _entities(state, role_id, index, list(best))
        kept = [
            (reads[key], score)
            for key, score in best.items()
            if key in reads and lucene.admits(query, _document(reads[key], index))
        ]
        if len(kept) >= wanted or len(found["hits"]) < k:
            kept.sort(key=lambda pair: -pair[1])
            return kept
        k *= WIDER


async def _query(
    procedure: str, kind: str, column: str, args: dict, state: Any, role_id: str
) -> list[dict]:
    index = _index_named(procedure, args.get("indexName"), await text_indexes(state, role_id), kind)
    query = _parsed(procedure, args.get("queryString"))
    skip, limit = _options(procedure, args.get("options"))
    if limit == 0:
        return []
    wanted = await _every_row(state, role_id, index) if limit is None else skip + limit
    if wanted == 0:
        return []
    ranked = await _ranked(state, role_id, procedure, index, query, wanted)
    window = ranked[skip:wanted] if limit is None else ranked[skip : skip + limit]
    return [{column: read, "score": float(score)} for read, score in window]


async def query_nodes(args: dict, state: Any, role_id: str) -> list[dict]:
    """``db.index.fulltext.queryNodes(indexName, queryString, options)``: one row per node the
    query finds (``node``, ``score``, a float), best first."""
    return await _query(QUERY_NODES, NODE, "node", args, state, role_id)


async def query_relationships(args: dict, state: Any, role_id: str) -> list[dict]:
    """``db.index.fulltext.queryRelationships(indexName, queryString, options)``: one row per
    relationship the query finds (``relationship``, ``score``, a float), best first."""
    return await _query(QUERY_RELATIONSHIPS, RELATIONSHIP, "relationship", args, state, role_id)
