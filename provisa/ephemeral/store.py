# Copyright (c) 2026 Kenneth Stott
# Canary: 0357c07d-dc9c-4fae-ab60-477afec15998
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A session's ephemeral graph in its temporary tables (REQ-2176).

- ``nodes(node_id, table)``: each ephemeral node and the anchor table holding its properties;
- ``node_labels(node_id, label)``: every label an ephemeral node carries, and every session tag
  on a model node (its node_id the model node's graph identity, ``Label|key``);
- ``rels(rel_id, type, from_id, to_id, table, graph)``: each ephemeral relationship, either end
  ephemeral or model, the table holding its properties, and the SPARQL named graph it is in
  (null for none: every Cypher relationship, and a SPARQL one of the default graph; REQ-2135);
- anchor tables: one per free label that anchors nodes (``node_id`` and a typed column per
  property), the default one for a node with no free label, and one per relationship type for
  its properties (``rel_id`` and its columns);
- model property tables: one per model type whose nodes the session gives a property the model
  does not declare (``node_id``, the model node's graph identity, and a typed column per property).

Each is a temporary table of the session (:mod:`provisa.pgwire.temp_exec`): its own schema of
the store, the session's caps, dropped when the session ends. Where the store writes a session's
tables in place (:mod:`provisa.federation.session_rows`), a write adds its rows to each table it
touches, a new column added and a bigint widened to a double in place, and a removal deletes rows
by their key; each table is indexed on its key when it is landed. A widening the store cannot make
in place (to JSON, a list's element), and every change on a store with no such face, lands the
table again whole, its columns grown and widened (:mod:`.types`).
"""

# Requirements: REQ-2176

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, fields, is_dataclass
from typing import Any, TypeGuard, get_args, get_origin, get_type_hints

from provisa.compiler.temp_tables import TempSession, TempTable
from provisa.ephemeral import types

NODES = "cypher__nodes"
NODE_LABELS = "cypher__node_labels"
RELS = "cypher__rels"
NODE_ID = "node_id"
REL_ID = "rel_id"

_TEXT = "text"
_FIXED: dict[str, list[tuple[str, str]]] = {
    NODES: [(NODE_ID, _TEXT), ("table", _TEXT)],
    NODE_LABELS: [(NODE_ID, _TEXT), ("label", _TEXT)],
    RELS: [
        (REL_ID, _TEXT),
        ("type", _TEXT),
        ("from_id", _TEXT),
        ("to_id", _TEXT),
        ("table", _TEXT),
        # REQ-2135 (amended 2026-11-23): a SPARQL named graph is a graph tag, this column on a
        # relationship (provisa.sparql_query.session_graph).
        ("graph", _TEXT),
    ],
}
#: The anchor table of a node that has no free label.
DEFAULT_ANCHOR = "cypher__anchor"


def fixed_columns(table: str) -> list[tuple[str, str]]:
    """The (name, session type) columns of a fixed table: nodes, node_labels or rels."""
    return list(_FIXED[table])


_CASE_MASK = re.compile(r"__[0-9a-f]+$")


def _caseless(name: str) -> str:
    """``name`` as a table name an engine that folds case (DuckDB; Trino, whose PostgreSQL catalog
    the session's store is read through) tells from every other and finds as written: a name
    in lower case alone (that does not end like a mask) as it is; any other lowered, with the
    hex mask of its upper-case letters' places -- T2 ``t2__1``, t2 ``t2``."""
    if name == name.lower() and not _CASE_MASK.search(name):
        return name
    mask = sum(1 << i for i, c in enumerate(name) if c != c.lower())
    return f"{name.lower()}__{mask:x}"


def anchor_table(label: str) -> str:
    """The anchor table a free label creates for the nodes it anchors: one per label, labels told
    apart by case (A and a)."""
    return f"cypher__anchor__{_caseless(label)}"


def anchor_of(g: "Graph", label: str) -> str:
    """The anchor table of ``label`` in the session's graph ``g``: the one it holds, else the one
    it would make (:func:`anchor_table`)."""
    return g.anchors.get(label) or anchor_table(label)


def rel_table(rel_type: str) -> str:
    """The table a relationship type's properties are held in: one per type, types told apart
    by case (T2 and t2)."""
    return f"cypher__rel__{_caseless(rel_type)}"


def props_table(type_name: str) -> str:
    """The table the session's properties of a model type's nodes are held in: one per type, keyed
    on the node's graph identity."""
    return f"cypher__props__{_caseless(type_name)}"


@dataclass(frozen=True)
class Resolved:
    """A label's session side (REQ-2176): the anchor tables its ephemeral nodes are in, their
    property columns merged (each name once, its types widened) with those the session holds for the
    label's model nodes (props_table), and the model types a session tag gives it to. The model side -- a tagged type's own columns -- is the role's, merged where
    a role reads it (read.overlay)."""

    anchors: tuple[str, ...]
    columns: tuple[tuple[str, str], ...]
    tagged: tuple[str, ...]


def widened_kind(a: str, b: str) -> str:
    """The one type two columns of one property read as: integers of several widths a bigint,
    integers and floats a double, else types.widened."""
    if a == b:
        return a
    if {a, b} <= {"bigint", "integer", "smallint", "double"}:
        return "double" if "double" in {a, b} else "bigint"
    return types.widened(a, b) or a


#: A column's zone when its date times were written in more than one: read as instants.
MIXED_ZONES = "\0mixed"


def _zone_name(value: Any) -> str | None:
    """The zone a date time was written in: its region (Europe/Stockholm) or its offset (+01:00);
    None for UTC or none."""
    import datetime as _dt

    if not isinstance(value, _dt.datetime) or value.tzinfo is None:
        return None
    key = getattr(value.tzinfo, "key", None)
    if key:
        return str(key)
    offset = value.utcoffset()
    if not offset:
        return None
    seconds = int(offset.total_seconds())
    sign = "-" if seconds < 0 else "+"
    hours, rest = divmod(abs(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    return f"{sign}{hours:02d}:{minutes:02d}" + (f":{secs:02d}" if secs else "")


def note_zones(g: "Graph", table: str, rows: list[dict[str, Any]]) -> None:
    """Record the zone of each date time with a zone ``rows`` write to ``table``: one per column,
    MIXED_ZONES once two differ (a UTC one among them)."""
    import datetime as _dt

    for row in rows:
        for name, value in row.items():
            if not isinstance(value, _dt.datetime) or value.tzinfo is None:
                continue
            zone = _zone_name(value) or ""
            held = g.zones.setdefault((table, name), zone)
            if held != zone:
                g.zones[(table, name)] = MIXED_ZONES


def column_zones(g: "Graph", tables: Sequence[str]) -> tuple[tuple[str, str], ...]:
    """Each column of ``tables`` whose date times were all written in one zone, with that zone:
    what a read gives them back in. A column of several zones (or of UTC) is read as instants."""
    found: dict[str, set[str]] = {}
    for (table, name), zone in g.zones.items():
        if table in tables:
            found.setdefault(name, set()).add(zone)
    return tuple(
        (name, next(iter(zones)))
        for name, zones in sorted(found.items())
        if len(zones) == 1 and next(iter(zones)) not in ("", MIXED_ZONES)
    )


def view_keys(g: "Graph") -> set[str]:
    """The labels (as the session holds them) with session matches: each label an ephemeral
    node carries or a tag gives, each label a session relationship's end is read by, each model
    type whose nodes the session holds a property of, and ``""`` when the session holds a node
    with no label."""
    keys = g.labels | g.model_props
    for _, source, target in g.rel_pairs:
        keys.update((source, target))
    keys.discard("")
    if "" in g.label_anchors:
        keys.add("")
    return keys


def model_props_tables(g: "Graph", key: str) -> list[str]:
    """The tables of the session's properties of the model nodes the label ``key`` reads: its own
    type's, and those of each type a session tag gives it to."""
    return [
        props_table(t) for t in sorted({key, *g.tag_types.get(key, set())}) if t in g.model_props
    ]


def _count(counts: dict, key: Any, by: int) -> None:
    left = counts.get(key, 0) + by
    if left:
        counts[key] = left
    else:
        counts.pop(key, None)


def resolve(session: TempSession) -> None:
    """Each label's Resolved, as the session's graph and tables now hold it."""
    g = graph(session)
    # A pair no relationship holds any more, between unlabeled nodes the session no longer has,
    # is no pair to read (its end would be no label the overlay maps).
    g.rel_pairs = {
        pair
        for pair in g.rel_pairs
        if pair in g.pair_counts or "" in g.label_anchors or "" not in pair[1:]
    }
    resolved: dict[str, Resolved] = {}
    for key in view_keys(g):
        anchors = g.label_anchors.get(key, set())
        tables = [*sorted(anchors), *model_props_tables(g, key)]
        held: dict[str, str] = {}
        for table in tables:
            # An anchor not landed yet holds no column (and no node).
            for name, kind in session.tables[table].columns if table in session.tables else ():
                if name == NODE_ID:
                    continue
                held[name] = widened_kind(held[name], kind) if name in held else kind
        resolved[key] = Resolved(
            tuple(sorted(anchors)), tuple(held.items()), tuple(sorted(g.tag_types.get(key, set())))
        )
    g.resolved = resolved


#: The prefix of an ephemeral node's id (Graph.new_id): ``e:1``, ``e:2``, ...
NODE_ID_PREFIX = "e"


def is_session_node_key(value: object) -> TypeGuard[str]:
    """Whether ``value`` is an ephemeral node's id (Graph.new_id), as a session node's ``_id``
    is: the session's own handle on it, which no statement wrote."""
    return isinstance(value, str) and value.startswith(f"{NODE_ID_PREFIX}:")


def session_node_number(key: str) -> int:
    """The integer id a graph client is given for the ephemeral node ``key`` (``e:7``): its number
    in the session, negated (-7), so it is no model node's registered id (REQ-394, REQ-2448)."""
    return -int(key.partition(":")[2])


@dataclass
class Graph:
    """What the session's graph holds, kept beside its tables so a statement is planned without
    reading them: the anchor tables by the label that created them, every label carried and
    every relationship type written."""

    anchors: dict[str, str] = field(default_factory=dict)
    labels: set[str] = field(default_factory=set)
    types: set[str] = field(default_factory=set)
    # A label -> the anchor tables holding ephemeral nodes that carry it.
    label_anchors: dict[str, set[str]] = field(default_factory=dict)
    # A label -> the model nodes (type names) a session tag gives it to.
    tag_types: dict[str, set[str]] = field(default_factory=dict)
    # Each (type, source label, target label) a session relationship was written between: an
    # ephemeral end by each label it carries ("" for none), a model end by its type name.
    rel_pairs: set[tuple[str, str, str]] = field(default_factory=set)
    # An ephemeral node's id -> the labels it carries (as node_labels holds them).
    node_keys: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # An ephemeral node's id -> its anchor table.
    node_anchors: dict[str, str] = field(default_factory=dict)
    # Each (table, column) of date times with a zone -> the zone every one of them was written
    # in (MIXED_ZONES when they differ): a timestamptz column holds the instant alone, and a read
    # gives it back in this zone (REQ-2176, J243).
    zones: dict[tuple[str, str], str] = field(default_factory=dict)
    # Each label with session matches -> its session side, resolved at write time (Resolved): what
    # the read overlay reads, computing nothing per statement.
    resolved: dict[str, "Resolved"] = field(default_factory=dict)
    # Counts kept at write time (REQ-2176), which a traversal starts from the more selective end
    # by: the nodes carrying each label ("" for none; a tag counts its model node), the
    # relationships of each type, and of each (type, source label, target label) as written.
    label_counts: dict[str, int] = field(default_factory=dict)
    type_counts: dict[str, int] = field(default_factory=dict)
    pair_counts: dict[tuple[str, str, str], int] = field(default_factory=dict)
    # A session relationship's id -> (its type, its ends' labels as written), which its removal
    # takes off the counts.
    rel_ends: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = field(default_factory=dict)
    last_id: int = 0
    # Each session index (CREATE INDEX, REQ-2176) by its name -> ("node", label, properties) on
    # the label's anchor table, or ("rel", type, properties) on the type's property table.
    indexes: dict[str, tuple[str, str, tuple[str, ...]]] = field(default_factory=dict)
    # Each database a client created (CREATE DATABASE over Bolt, provisa.bolt.databases): a name
    # for the home database, kept with the session and ended with it.
    databases: set[str] = field(default_factory=set)
    # Each model type (type name) whose nodes the session holds a property of, which the model
    # does not declare: its values are in the type's props_table.
    model_props: set[str] = field(default_factory=set)

    def new_id(self, prefix: str = NODE_ID_PREFIX) -> str:
        """A new node's or relationship's id, unique in the session."""
        self.last_id += 1
        return f"{prefix}:{self.last_id}"

    @property
    def empty(self) -> bool:
        return not (self.node_keys or self.labels or self.types or self.model_props)


def _to_json(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: _to_json(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, (set, frozenset)):
        return sorted((_to_json(v) for v in value), key=repr)
    if isinstance(value, tuple):
        return [_to_json(v) for v in value]
    if isinstance(value, dict):
        if all(isinstance(k, str) for k in value):
            return {k: _to_json(v) for k, v in value.items()}
        # A JSON object's keys are strings: a dict keyed otherwise (pair_counts' tuples) is
        # held as its [key, value] pairs.
        return [[_to_json(k), _to_json(v)] for k, v in value.items()]
    return value


def _from_json(value: Any, kind: Any) -> Any:
    origin, args = get_origin(kind), get_args(kind)
    if origin is set:
        return {_from_json(v, args[0]) for v in value}
    if origin is tuple:
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(_from_json(v, args[0]) for v in value)
        return tuple(_from_json(v, a) for v, a in zip(value, args, strict=True))
    if origin is dict:
        if args[0] is str:
            return {k: _from_json(v, args[1]) for k, v in value.items()}
        return {_from_json(k, args[0]): _from_json(v, args[1]) for k, v in value}
    if isinstance(kind, type) and is_dataclass(kind):
        hints = get_type_hints(kind)
        return kind(**{f.name: _from_json(value[f.name], hints[f.name]) for f in fields(kind)})
    if kind in (str, int):
        return kind(value)
    raise TypeError(f"Graph field type {kind!r} has no JSON form")


def graph_to_json(g: Graph) -> dict[str, Any]:
    """``g`` as JSON (REQ-2176: kept in the control plane between a session's statements)."""
    return {f.name: _to_json(getattr(g, f.name)) for f in fields(g)}


def graph_from_json(held: dict[str, Any]) -> Graph:
    """The Graph :func:`graph_to_json` gave ``held`` for."""
    hints = get_type_hints(Graph)
    # A field the graph was kept without (one added since) takes its default.
    return Graph(
        **{f.name: _from_json(held[f.name], hints[f.name]) for f in fields(Graph) if f.name in held}
    )


_KEY = "cypher"


def graph(session: TempSession) -> Graph:
    """The session's ephemeral graph, empty until a statement makes one."""
    held = session.extensions.get(_KEY)
    if held is None:
        held = session.extensions[_KEY] = Graph()
    return held


_WRITTEN = "cypher.written"


def written(session: TempSession) -> int:
    """How many writes of its rows or indexes the session has taken since it was bound: a statement
    that leaves it as it was wrote nothing in the session (REQ-2446)."""
    return session.extensions.get(_WRITTEN, 0)


def note_written(session: TempSession) -> None:
    session.extensions[_WRITTEN] = written(session) + 1


def load(session: TempSession, held: dict[str, Any]) -> None:
    """Make the session's graph the one :func:`graph_to_json` gave ``held`` for."""
    now, loaded = graph(session), graph_from_json(held)
    for f in fields(now):
        setattr(now, f.name, getattr(loaded, f.name))


# --- a statement that fails leaves the session as it was ------------------------------------------


@dataclass
class Journal:
    """What the running statement found in the session, noted before each write of it, so that the
    statement is undone when it fails (:func:`undo`)."""

    tables: dict[str, TempTable]
    graph: dict[str, Any]
    stored: bool
    # Each table the statement touched: the key of each row it touched -> the row (column ->
    # value) before it, None for one it added.
    rows: dict[str, dict[tuple, dict[str, Any] | None]] = field(default_factory=dict)
    # Each table whose every row it changed (a column retyped, the table landed again or dropped):
    # its columns' names and its rows before that.
    whole: dict[str, tuple[list[str], list[tuple]]] = field(default_factory=dict)
    # Each table it added a column to in place.
    grown: set[str] = field(default_factory=set)


_JOURNAL = "cypher.journal"


def _journal(session: TempSession) -> Journal | None:
    """The running statement's journal; None for a session no statement was begun in."""
    return session.extensions.get(_JOURNAL)


def begin(session: TempSession, held: dict[str, Any] | None = None) -> None:
    """A statement of the session begins: what it writes from here is undone if it fails.
    ``held``: the session's graph as JSON, where the caller has it."""
    session.extensions[_JOURNAL] = Journal(
        dict(session.tables),
        graph_to_json(graph(session)) if held is None else held,
        session.stored,
    )


def _row_key(table: str, columns: Sequence[tuple[str, str]], row: dict[str, Any]) -> tuple:
    # A key's empty text is NULL in a store that holds no empty text (Oracle).
    return tuple("" if row[k] is None else row[k] for k in key_of(table, columns))


def _note_added(
    session: TempSession,
    table: str,
    keys: tuple[tuple[str, str], ...],
    rows: list[dict[str, Any]],
) -> None:
    """Note that ``rows`` are about to be added to ``table``, or that it is about to be made."""
    journal = _journal(session)
    if journal is None:
        return
    noted = journal.rows.setdefault(table, {})
    if table in journal.tables and table not in journal.whole:
        for row in rows:
            noted.setdefault(_row_key(table, keys, row), None)


def _note_whole(session: TempSession, table: str, held_rows: list[tuple]) -> None:
    """Note every row ``table`` holds, about to be changed whole."""
    journal = _journal(session)
    if journal is not None and table in journal.tables and table not in journal.whole:
        journal.whole[table] = ([n for n, _ in session.tables[table].columns], held_rows)


def _notes_rows(session: TempSession, table: str) -> bool:
    """Whether a change of ``table``'s rows is still to be noted: it stood before the statement,
    and is not noted whole."""
    journal = _journal(session)
    return journal is not None and table in journal.tables and table not in journal.whole


async def _note_removed(
    state: Any,
    session: TempSession,
    table: str,
    key_columns: tuple[str, ...],
    keys: list[tuple],
    held: list[dict[str, Any]] | None,
) -> None:
    """Note the rows of ``table`` whose ``key_columns`` hold one of ``keys``, about to be removed:
    ``held`` where the caller read them."""
    from provisa.pgwire import temp_exec

    if not _notes_rows(session, table):
        return
    columns = session.tables[table].columns
    if held is None:
        names = tuple(n for n, _ in columns)
        first = list(dict.fromkeys(k[0] for k in keys))
        gone = set(keys)
        read = await temp_exec.keyed_rows(state, session, table, key_columns[0], first, names)
        rows = [dict(zip(names, r, strict=True)) for r in read]
        held = [r for r in rows if tuple("" if r[k] is None else r[k] for k in key_columns) in gone]
    journal = _journal(session)
    assert journal is not None
    noted = journal.rows.setdefault(table, {})
    for row in held:
        noted.setdefault(_row_key(table, columns, row), row)


async def clear(state: Any, session: TempSession) -> None:
    """Drop everything the session holds, by a statement of its own."""
    from provisa.pgwire import temp_exec

    for table in session.tables:
        if _notes_rows(session, table):
            _note_whole(session, table, await temp_exec.held_rows(state, session, table))
    journal = _journal(session)
    await temp_exec.end(session, state)
    if journal is not None:
        session.extensions[_JOURNAL] = journal


async def undo(state: Any, session: TempSession) -> None:
    """Leave the session as it was when its running statement began (:func:`begin`): its tables,
    their rows and indexes, and its graph. The generation only advances: a plan or an answer kept
    while the statement ran is of no later state."""
    from provisa.pgwire import temp_exec

    journal = _journal(session)
    if journal is None:
        return
    del session.extensions[_JOURNAL]
    indexes = dict(graph(session).indexes)
    touched = journal.rows.keys() | journal.whole.keys()
    ended = not journal.stored and (session.stored or bool(touched))
    if ended:
        # Its schema was the statement's own, one whose first landing failed included.
        session.stored = True
        await temp_exec.end(session, state)
    load(session, journal.graph)
    session.tables.clear()
    session.tables.update(journal.tables)
    if touched or indexes != graph(session).indexes:
        session.generation += 1
    if ended:
        return
    for table in sorted(touched):
        if table in journal.tables:
            await _put_back(state, session, table, journal)
    for table in sorted(touched - journal.tables.keys()):
        await temp_exec.drop(state, session, table)
    session.stored = journal.stored
    await _put_back_indexes(state, session, indexes)


async def _put_back(state: Any, session: TempSession, table: str, journal: Journal) -> None:
    """The session's ``table`` with the columns and rows it had before the statement: its changed
    rows alone where its shape is the same and the store writes them in place, else landed whole."""
    from provisa.pgwire import temp_exec

    columns = session.tables[table].columns
    names = [n for n, _ in columns]
    noted = journal.rows.get(table, {})
    before = [tuple(row[n] for n in names) for row in noted.values() if row is not None]
    writer = temp_exec.in_place(state)
    if writer is not None and table not in journal.whole and table not in journal.grown:
        await temp_exec.delete_keys(session, table, key_of(table, columns), list(noted), writer)
        if before:
            await temp_exec.append(state, session, table, before, writer)
        return
    if table in journal.whole:
        read, rows = journal.whole[table]
    else:
        # A column added in place stands after those before it.
        read, rows = names, await temp_exec.held_rows(state, session, table)
    held = [dict(zip(read, row)) for row in rows]
    kept = [
        tuple(row[n] for n in names) for row in held if _row_key(table, columns, row) not in noted
    ]
    await _reland(state, session, table, tuple(columns), [*kept, *before], [], writer)


async def _put_back_indexes(
    state: Any, session: TempSession, made: dict[str, tuple[str, str, tuple[str, ...]]]
) -> None:
    """Drop each session index of ``made``, those the statement left, the session did not hold
    before it, and make again each it dropped. A statement that left the session's indexes as
    it found them asks nothing of the store."""
    from provisa.pgwire import temp_exec

    g = graph(session)
    held, left = set(g.indexes.values()), set(made.values())
    if held == left:
        return
    writer = temp_exec.in_place(state)
    if writer is None:
        return
    for kind, of, props in left - held:
        table = index_table(g, kind, of)
        if table in session.tables:
            await temp_exec.drop_lookup_index(session, table, props, writer)
    for kind, of, _props in held - left:
        await build_indexes(session, index_table(g, kind, of), writer)


@dataclass
class Tag:
    """A session label on a model node: its graph identity and its model type name."""

    node_id: str
    type_name: str
    label: str


@dataclass
class NewNode:
    node_id: str
    anchor: str  # its anchor table
    labels: tuple[str, ...]
    properties: dict[str, Any]


@dataclass
class NewRel:
    rel_id: str
    rel_type: str
    from_id: str
    to_id: str
    properties: dict[str, Any]
    # The labels its ends are read by: an ephemeral end's labels ("" for none), a model end's
    # type name.
    from_labels: tuple[str, ...] = ()
    to_labels: tuple[str, ...] = ()
    # The SPARQL named graph it is in (REQ-2135); None for none.
    graph: str | None = None


@dataclass
class NewLabel:
    """A label given to an ephemeral node after it was made."""

    node_id: str
    label: str


@dataclass
class Writes:
    """What one statement adds to the session's graph."""

    nodes: list[NewNode] = field(default_factory=list)
    tags: list[Tag] = field(default_factory=list)
    rels: list[NewRel] = field(default_factory=list)
    labels: list[NewLabel] = field(default_factory=list)


def _engine(state: Any) -> str:
    return state.federation_engine.engine.name


#: The session table naming each IRI a SPARQL session object uses (REQ-2135, amended 2026-11-23;
#: provisa.sparql_query.session_graph): (iri, graph, kind, name).
SPARQL_IRIS = "sparql__iris"

#: Each fixed table's key: no two of its rows share it (an anchor's and a property table's key
#: is its first column, ``node_id`` or ``rel_id``).
_KEYS: dict[str, tuple[str, ...]] = {
    NODES: (NODE_ID,),
    NODE_LABELS: (NODE_ID, "label"),
    RELS: (REL_ID,),
    SPARQL_IRIS: ("iri", "graph", "kind"),
}


#: The columns a read looks a table's rows up by beyond its key (REQ-2176): a relationship by
#: either end or its type, a node's labels by the label. An anchor table is looked up by its key.
_LOOKUPS: dict[str, tuple[tuple[str, ...], ...]] = {
    RELS: (("from_id",), ("to_id",), ("type",)),
    NODE_LABELS: (("label", NODE_ID),),
}


def key_of(table: str, columns: Sequence[tuple[str, str]]) -> tuple[str, ...]:
    """The session table's key, as its index is made on it: a fixed table's own (``_KEYS``), else
    its first column -- of its ``columns`` (name, type)."""
    return _KEYS.get(table, (columns[0][0],))


def index_table(g: "Graph", kind: str, of: str) -> str:
    """The session table a session index of ``kind`` ("node" or "rel") on ``of`` (a label or a
    relationship type) is made on, in the session's graph ``g``."""
    return anchor_of(g, of) if kind == "node" else rel_table(of)


async def build_indexes(session: TempSession, table: str, writer: Any) -> None:
    """Make each session index on ``table`` whose columns it holds (a property no node has yet
    is no column, and its index is made once one has it)."""
    from provisa.pgwire import temp_exec

    if writer is None or table not in session.tables:
        return
    held = {name for name, _ in session.tables[table].columns}
    g = graph(session)
    for kind, of, props in g.indexes.values():
        if index_table(g, kind, of) == table and set(props) <= held:
            await temp_exec.lookup_index(session, table, props, writer)


async def _reland(
    state: Any,
    session: TempSession,
    table: str,
    keys: tuple[tuple[str, str], ...],
    held_rows: list[tuple],
    rows: list[dict[str, Any]],
    writer: Any,
) -> None:
    """Land the session's ``table`` again whole: its ``held_rows`` and ``rows``, its columns
    grown and widened; indexed on its key where the store indexes a session's tables."""
    from provisa.pgwire import temp_exec

    if table not in session.tables:
        _note_added(session, table, keys, [])
    held = session.tables[table].columns if table in session.tables else []
    columns, all_rows = types.relanded(held, keys, held_rows, rows, _engine(state))
    await temp_exec.reland(state, session, table, columns, all_rows)
    if writer is not None:
        await temp_exec.index(session, table, key_of(table, keys), writer)
        for looked_up in _LOOKUPS.get(table, ()):
            await temp_exec.lookup_index(session, table, looked_up, writer)
        await build_indexes(session, table, writer)


async def _add(
    state: Any,
    session: TempSession,
    table: str,
    keys: tuple[tuple[str, str], ...],
    rows: list[dict[str, Any]],
) -> None:
    """Add ``rows`` to the session's ``table``, its columns grown and widened: in place where
    the store writes a session's tables so and the change of columns is one it makes in place,
    else by landing the table again whole."""
    from provisa.pgwire import temp_exec

    note_written(session)
    _note_added(session, table, keys, rows)
    writer = temp_exec.in_place(state)
    if writer is None or table not in session.tables:
        held_rows = await temp_exec.held_rows(state, session, table)
        _note_whole(session, table, held_rows)
        await _reland(state, session, table, keys, held_rows, rows, writer)
        return
    held = session.tables[table].columns
    names = tuple(k for k, _ in keys)
    wanted = [
        *keys,
        *types.columns_for([c for c in held if c[0] not in names], names, rows, _engine(state)),
    ]
    changes = types.alteration(held, wanted)
    if changes is None:
        held_rows = await temp_exec.held_rows(state, session, table)
        _note_whole(session, table, held_rows)
        await _reland(state, session, table, keys, held_rows, rows, writer)
        return
    if any(change == "retype" for change, _, _ in changes) and _notes_rows(session, table):
        # A widened value is not narrowed back exactly.
        _note_whole(session, table, await temp_exec.held_rows(state, session, table))
    journal = _journal(session)
    if changes and journal is not None:
        journal.grown.add(table)
    await temp_exec.alter(session, table, changes, wanted, writer)
    converted = [tuple(types.as_type(r.get(k), kind, None) for k, kind in wanted) for r in rows]
    await temp_exec.append(state, session, table, converted, writer)
    if changes:
        await build_indexes(session, table, writer)


async def add_rows(
    state: Any, session: TempSession, table: str, keys: Sequence[tuple[str, str]], rows: list
) -> None:
    """Add ``rows`` (column -> value) to the session's ``table`` keyed on ``keys`` (name, session
    type), its columns grown and widened as every session table's are: a session table of a
    surface's own beside the graph's (REQ-2135's IRI names)."""
    await _add(state, session, table, tuple(keys), rows)


async def remove_rows(
    state: Any, session: TempSession, table: str, key_columns: tuple[str, ...], keys: list[tuple]
) -> None:
    """Remove the rows of the session's ``table`` whose ``key_columns`` hold one of ``keys``."""
    await _remove(state, session, table, key_columns, keys)


async def _remove(
    state: Any,
    session: TempSession,
    table: str,
    key_columns: tuple[str, ...],
    keys: list[tuple],
    held: list[dict[str, Any]] | None = None,
) -> None:
    """Remove the rows of the session's ``table`` whose ``key_columns`` hold one of ``keys``:
    deleted in place where the store writes a session's tables so, else the table landed again
    whole without them. ``held``: those rows, where the caller read them."""
    from provisa.pgwire import temp_exec

    if table not in session.tables or not keys:
        return
    note_written(session)
    writer = temp_exec.in_place(state)
    if writer is not None:
        await _note_removed(state, session, table, key_columns, keys, held)
        await temp_exec.delete_keys(session, table, key_columns, keys, writer)
        return
    columns = session.tables[table].columns
    at = [[c for c, _ in columns].index(k) for k in key_columns]
    gone = set(keys)
    held_rows = await temp_exec.held_rows(state, session, table)
    _note_whole(session, table, held_rows)
    kept = [r for r in held_rows if tuple(r[i] for i in at) not in gone]
    await temp_exec.reland(state, session, table, columns, kept)


def _refuse_bytes(values: Sequence[dict[str, Any]]) -> None:
    """Refuse, before anything is written, a property value of bytes: a session holds none, and
    its script (REQ-2446) could write none, Cypher having no literal of bytes."""
    for held in values:
        for prop, value in held.items():
            if _holds_bytes(value):
                from provisa.cypher.parser import CypherParseError

                raise CypherParseError(
                    f"{prop} cannot be set to bytes: a graph session holds no bytes, which no "
                    f"Cypher literal writes"
                )


def _holds_bytes(value: Any) -> bool:
    if isinstance(value, (bytes, bytearray)):
        return True
    if isinstance(value, dict):
        return any(_holds_bytes(v) for v in value.values())
    return isinstance(value, (list, tuple)) and any(_holds_bytes(v) for v in value)


async def write(state: Any, session: TempSession, writes: Writes) -> None:
    """Land ``writes``: each table they touch once, nodes before the labels and relationships
    that name them."""
    _refuse_bytes([n.properties for n in writes.nodes] + [r.properties for r in writes.rels])
    g = graph(session)
    by_anchor: dict[str, list[dict[str, Any]]] = {}
    for node in writes.nodes:
        by_anchor.setdefault(node.anchor, []).append({NODE_ID: node.node_id, **node.properties})
    for table, rows in by_anchor.items():
        note_zones(g, table, rows)
        await _add(state, session, table, ((NODE_ID, _TEXT),), rows)
    if writes.nodes:
        await _add(
            state,
            session,
            NODES,
            tuple(_FIXED[NODES]),
            [{NODE_ID: n.node_id, "table": n.anchor} for n in writes.nodes],
        )
    for node in writes.nodes:
        for label in node.labels or ("",):
            g.label_anchors.setdefault(label, set()).add(node.anchor)
            _count(g.label_counts, label, 1)
        g.node_keys[node.node_id] = node.labels or ("",)
        g.node_anchors[node.node_id] = node.anchor
    for tag in writes.tags:
        g.tag_types.setdefault(tag.label, set()).add(tag.type_name)
        _count(g.label_counts, tag.label, 1)
    for given in writes.labels:
        g.label_anchors.setdefault(given.label, set()).add(g.node_anchors[given.node_id])
        held = tuple(k for k in g.node_keys[given.node_id] if k)
        if not held:
            _count(g.label_counts, "", -1)  # an unlabeled node is one no longer
        g.node_keys[given.node_id] = (*held, given.label)
        _count(g.label_counts, given.label, 1)
    if writes.nodes and NODE_LABELS not in session.tables:
        # Every read reads node_labels: it stands from the session's first node on, whatever the
        # node's labels -- empty when it carries none.
        from provisa.pgwire import temp_exec

        await _reland(
            state,
            session,
            NODE_LABELS,
            tuple(_FIXED[NODE_LABELS]),
            [],
            [],
            temp_exec.in_place(state),
        )
    labels = [(n.node_id, label) for n in writes.nodes for label in n.labels]
    labels += [(t.node_id, t.label) for t in writes.tags]
    labels += [(given.node_id, given.label) for given in writes.labels]
    if labels:
        await _add(
            state,
            session,
            NODE_LABELS,
            tuple(_FIXED[NODE_LABELS]),
            [{NODE_ID: node_id, "label": label} for node_id, label in labels],
        )
        g.labels.update(label for _, label in labels)
    by_type: dict[str, list[dict[str, Any]]] = {}
    for rel in writes.rels:
        by_type.setdefault(rel.rel_type, []).append({REL_ID: rel.rel_id, **rel.properties})
    for rel_type, rows in by_type.items():
        note_zones(g, rel_table(rel_type), rows)
        await _add(state, session, rel_table(rel_type), ((REL_ID, _TEXT),), rows)
    if writes.rels:
        await _add(
            state,
            session,
            RELS,
            tuple(_FIXED[RELS]),
            [
                {
                    REL_ID: r.rel_id,
                    "type": r.rel_type,
                    "from_id": r.from_id,
                    "to_id": r.to_id,
                    "table": rel_table(r.rel_type),
                    "graph": r.graph,
                }
                for r in writes.rels
            ],
        )
        g.types.update(r.rel_type for r in writes.rels)
        g.rel_pairs.update(
            (r.rel_type, s, t) for r in writes.rels for s in r.from_labels for t in r.to_labels
        )
        for r in writes.rels:
            _count(g.type_counts, r.rel_type, 1)
            for s in r.from_labels:
                for t in r.to_labels:
                    _count(g.pair_counts, (r.rel_type, s, t), 1)
            g.rel_ends[r.rel_id] = (r.rel_type, r.from_labels, r.to_labels)
    resolve(session)


async def set_properties(
    state: Any,
    session: TempSession,
    nodes: dict[str, dict[str, Any]],
    rels: dict[str, dict[str, Any]],
    model_nodes: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> None:
    """Write each ephemeral node's (``nodes``: id -> property -> value) and session
    relationship's (``rels``) property values into its row of its anchor or its type's property
    table, and each model node's (``model_nodes``: (type name, graph identity) -> property ->
    value) into its row of its type's props_table; a value None clears the property (SET n.p = null, REMOVE n.p). A row is taken out and
    written again whole, its table's columns grown and widened as any write grows them."""
    from provisa.pgwire import temp_exec

    _refuse_bytes([*nodes.values(), *rels.values(), *(model_nodes or {}).values()])
    g = graph(session)
    by_table: dict[str, dict[str, dict[str, Any]]] = {}
    rel_tables: set[str] = set()
    for node_id, values in nodes.items():
        by_table.setdefault(g.node_anchors[node_id], {})[node_id] = values
    for rel_id, values in rels.items():
        table = rel_table(g.rel_ends[rel_id][0])
        rel_tables.add(table)
        by_table.setdefault(table, {})[rel_id] = values
    for (type_name, node_id), values in (model_nodes or {}).items():
        by_table.setdefault(props_table(type_name), {})[node_id] = values
    for table, updates in by_table.items():
        if table not in session.tables:
            # A table no property was ever written to stands only once one is.
            held: list[dict[str, Any]] = []
            key = REL_ID if table in rel_tables else NODE_ID
        else:
            columns = tuple(name for name, _ in session.tables[table].columns)
            key = columns[0]
            held = [
                dict(zip(columns, r, strict=True))
                for r in await temp_exec.keyed_rows(
                    state, session, table, key, list(updates), columns
                )
            ]
        found = {row[key] for row in held}
        rows = [{**row, **updates[row[key]]} for row in held]
        rows += [{key: k, **values} for k, values in updates.items() if k not in found]
        note_zones(g, table, list(updates.values()))
        await _remove(state, session, table, (key,), [(row[key],) for row in held], held)
        await _add(state, session, table, ((key, _TEXT),), rows)
    g.model_props.update(type_name for type_name, _ in model_nodes or {})
    resolve(session)


async def remove_model_props(
    state: Any, session: TempSession, nodes: list[tuple[str, str]]
) -> None:
    """Remove every property the session holds of the model nodes ``nodes`` ((type name, graph
    identity) each): a deleted row's, which a new row of its key does not take over."""
    by_table: dict[str, list[tuple]] = {}
    for type_name, node_id in nodes:
        by_table.setdefault(props_table(type_name), []).append((node_id,))
    for table, keys in by_table.items():
        await _remove(state, session, table, (NODE_ID,), keys)


async def held_labels(state: Any, session: TempSession) -> set[tuple[str, str]]:
    """Every (node id, label) row of node_labels: each ephemeral node's labels and each tag."""
    from provisa.pgwire import temp_exec

    if NODE_LABELS not in session.tables:
        return set()
    return {
        (str(n), str(label)) for n, label in await temp_exec.held_rows(state, session, NODE_LABELS)
    }


async def remove_labels(state: Any, session: TempSession, removed: set[tuple[str, str]]) -> None:
    """Delete the node_labels rows ``removed`` names. An ephemeral node left with no label is an
    unlabeled node; a node never moves table."""
    g = graph(session)
    await _remove(state, session, NODE_LABELS, (NODE_ID, "label"), sorted(removed))
    for node_id, label in removed:
        _count(g.label_counts, label, -1)
        if node_id not in g.node_keys:
            continue  # a tag on a model node
        left = tuple(k for k in g.node_keys[node_id] if k != label)
        g.node_keys[node_id] = left or ("",)
        if not left:
            g.label_anchors.setdefault("", set()).add(g.node_anchors[node_id])
            _count(g.label_counts, "", 1)
    resolve(session)


def _label_anchors(g: Graph) -> dict[str, set[str]]:
    """Each label's anchor tables, as the session's ephemeral nodes now hold them."""
    held: dict[str, set[str]] = {}
    for node_id, labels in g.node_keys.items():
        for label in labels:
            held.setdefault(label, set()).add(g.node_anchors[node_id])
    return held


async def delete_nodes(state: Any, session: TempSession, node_ids: list[str]) -> None:
    """Remove the ephemeral nodes ``node_ids``: their rows of their anchor tables, of nodes and
    of node_labels. The caller removes their relationships."""
    g = graph(session)
    by_anchor: dict[str, list[tuple]] = {}
    for node_id in node_ids:
        by_anchor.setdefault(g.node_anchors[node_id], []).append((node_id,))
    for table, keys in by_anchor.items():
        await _remove(state, session, table, (NODE_ID,), keys)
    keys = [(node_id,) for node_id in node_ids]
    await _remove(state, session, NODES, (NODE_ID,), keys)
    await _remove(state, session, NODE_LABELS, (NODE_ID,), keys)
    for node_id in node_ids:
        for label in g.node_keys[node_id]:
            _count(g.label_counts, label, -1)
        del g.node_keys[node_id]
        del g.node_anchors[node_id]
    # A label keeps only the anchors that still hold a node carrying it.
    g.label_anchors = _label_anchors(g)
    resolve(session)


async def delete_rels(state: Any, session: TempSession, rel_ids: list[str]) -> None:
    """Remove the ephemeral relationships ``rel_ids``: their rows of rels and of their types'
    property tables."""
    from provisa.pgwire import temp_exec

    if not rel_ids or RELS not in session.tables:
        return
    by_type: dict[str, list[tuple]] = {}
    for rel_id, rel_type in await temp_exec.keyed_rows(
        state, session, RELS, REL_ID, rel_ids, (REL_ID, "type")
    ):
        by_type.setdefault(str(rel_type), []).append((rel_id,))
    for rel_type, keys in by_type.items():
        await _remove(state, session, rel_table(rel_type), (REL_ID,), keys)
    await _remove(state, session, RELS, (REL_ID,), [(rel_id,) for rel_id in rel_ids])
    g = graph(session)
    for rel_id in rel_ids:
        rel_type, from_labels, to_labels = g.rel_ends.pop(rel_id)
        _count(g.type_counts, rel_type, -1)
        for s in from_labels:
            for t in to_labels:
                _count(g.pair_counts, (rel_type, s, t), -1)
