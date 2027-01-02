# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c7e3a-8b41-4f6e-a2d9-71c4be90f358
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Cypher a graph is written to a Neo4j server with: the one builder of the direct export's
statements and of the script a user downloads.

A node is known in Neo4j by its label and ``_provisa_id``, a relationship by its type, its two
ends and its own ``_provisa_id``, so a graph exported twice is written once, and two relationships
of one type between the same nodes stay two.

A property is written as the Neo4j type it is. The JSON a graph is answered in spells a date, a
time and a duration as text, so which text is one is read from the property's registered type
(:class:`ModelTypes`), never from how the text looks. A value Neo4j has no property type for (a
map, a list that holds one, a decimal's exact digits) is written as its text, and is named
(:class:`KeptAsText`)."""

# Requirements: REQ-713, REQ-714, REQ-715, REQ-716

from __future__ import annotations

import datetime
import json
import math
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

from provisa.core.ir_types import interval_parts
from provisa.graph_analytics.projection import quoted
from provisa.gql import temporal
from provisa.gql.translator_types import CypherTranslateError
from provisa.pgwire.cast_types import interval_of_text

#: The statements written at a time, to a script or to a server.
BATCH = 500

#: A property's registered type, by its name.
Types = Mapping[str, str]


class ExportedNode(BaseModel):
    """A node as a Cypher answer gives it. ``tableLabel`` is absent on one read through its
    domain; ``label`` then names its table (``Domain:Table``). ``labels``: what else it carries (a
    graph session's), which it is given and never found by."""

    id: int | str
    label: str = ""
    tableLabel: str = ""
    labels: list[str] = Field(default_factory=list)
    properties: dict[str, Any] = Field(default_factory=dict)


class ExportedEdge(BaseModel):
    """A relationship as a Cypher answer gives it. ``id`` is its own identity. Each end is a node
    by its ``id``, and by its ``tableLabel`` (``startNodeLabel``) and ``label`` (``startLabel``)."""

    id: int | str
    start: int | str
    end: int | str
    type: str
    startNodeLabel: str = ""
    endNodeLabel: str = ""
    startLabel: str = ""
    endLabel: str = ""
    properties: dict[str, Any] = Field(default_factory=dict)


@dataclass(frozen=True)
class ModelTypes:
    """The registered types of the graph's properties, as the exporting role's model holds them."""

    #: By a node's label, and by its table's label where one node alone has that.
    nodes: Mapping[str, Types] = field(default_factory=dict)
    #: By a relationship's type and its two ends' labels, spelled as in ``nodes``.
    edges: Mapping[tuple[str, str, str], Types] = field(default_factory=dict)

    @classmethod
    def of(cls, label_map: Any) -> ModelTypes:
        names: dict[str, set[str]] = {}
        nodes: dict[str, Types] = {}
        for key, nm in label_map.nodes.items():
            alone = len(label_map.nodes_by_table.get(nm.table_label, ())) == 1
            names[key] = {nm.label, nm.table_label} if alone else {nm.label}
            for name in names[key]:
                nodes[name] = dict(nm.property_types)
        edges: dict[tuple[str, str, str], dict[str, str]] = {}
        for rel in label_map.relationships.values():
            if rel.via is None:
                continue  # read from a foreign key: it has no properties
            for source in names[rel.source_label]:
                for target in names[rel.target_label]:
                    held = edges.setdefault((rel.rel_type, source, target), {})
                    held.update(dict(rel.via.attribute_types))
        return cls(nodes, edges)

    def of_node(self, node: ExportedNode) -> Types:
        return self.nodes.get(node.label or node.tableLabel, {})

    def of_edge(self, edge: ExportedEdge) -> Types:
        ends = (edge.startLabel or edge.startNodeLabel, edge.endLabel or edge.endNodeLabel)
        return self.edges.get((edge.type, *ends), {})


@dataclass(frozen=True)
class KeptAsText:
    """A property of a label or relationship type whose value Neo4j holds only as text."""

    on: str
    property: str
    reason: str


@dataclass(frozen=True)
class Literal:
    """A value as Cypher writes it; its ``kind``, which the members of a list Neo4j holds share;
    and why it is its text, where Neo4j has no type for it."""

    text: str
    kind: str
    kept: str | None = None


@dataclass(frozen=True)
class Statements:
    #: The indexes the relationships' ends are looked up by, a transaction of their own.
    indexes: list[str]
    #: The nodes, then the relationships.
    nodes: list[str]
    edges: list[str]
    kept: list[KeptAsText]

    @property
    def data(self) -> list[str]:
        return [*self.nodes, *self.edges]

    def script(self) -> str:
        """The statements as one Cypher script, saying first what it writes as text."""
        return "".join(self.script_parts())

    def script_parts(self) -> Iterator[str]:
        """:meth:`script`, some statements at a time."""
        said = [f"//   {json.dumps(f'{k.on}.{k.property}')}: {k.reason}" for k in self.kept]
        parts = [
            ("// Kept as text, since Neo4j has no property type for it", said),
            ("// Indexes", [f"{s};" for s in self.indexes]),
            ("// Nodes", [f"{s};" for s in self.nodes]),
            ("// Relationships", [f"{s};" for s in self.edges]),
        ]
        yield "// Provisa Neo4j export"
        for title, lines in parts:
            if lines:
                yield f"\n\n{title}"
            for at in range(0, len(lines), BATCH):
                yield "".join(f"\n{line}" for line in lines[at : at + BATCH])
        yield "\n"


# ------------------------------------------------------------------------------------- values

#: The whole numbers a Neo4j integer holds.
_INTEGERS = range(-(2**63), 2**63)
#: The whole numbers a float holds exactly.
_FLOAT_EXACT = range(-(2**53), 2**53 + 1)
_FLOATS = frozenset({"double", "double precision", "float", "float4", "float8", "real"})
_DECIMALS = frozenset({"numeric", "decimal", "money"})
#: A number that is none, as a JSON answer spells it (REQ-1908).
_NOT_FINITE = frozenset({"NaN", "Infinity", "-Infinity"})
#: A point's coordinates, by the id of its reference system.
_POINTS = {
    7203: ("x", "y"),
    9157: ("x", "y", "z"),
    4326: ("longitude", "latitude"),
    4979: ("longitude", "latitude", "height"),
}
_LIST = re.compile(r"list<(?P<a>.+)>|array\((?P<b>.+)\)|(?P<c>.+)\[\]", re.I)

_DATE = r"(?P<y>\d{4,9})-(?P<m>\d\d)-(?P<d>\d\d)"
_CLOCK = r"(?P<h>\d\d):(?P<mi>\d\d)(?::(?P<s>\d\d)(?:\.\d{1,9})?)?"
_ZONE = r"(?:Z|[+-]\d\d(?::?\d\d)?)(?:\[[\w/+-]+\])?"
_BC = r"(?P<bc> BC)?"
#: What Neo4j reads each kind from, as a JSON answer spells it.
_SPELLED = {
    temporal.DATE: re.compile(rf"{_DATE}{_BC}"),
    temporal.LOCALTIME: re.compile(_CLOCK),
    temporal.TIME: re.compile(rf"{_CLOCK}{_ZONE}"),
    temporal.LOCALDATETIME: re.compile(rf"{_DATE}[T ](?P<clock>{_CLOCK}){_BC}"),
    temporal.DATETIME: re.compile(rf"{_DATE}[T ](?P<clock>{_CLOCK}{_ZONE}){_BC}"),
}


def _text(value: str) -> str:
    """A string literal. Neo4j reads ``\\u`` as a character's code wherever it stands, after an
    escaped backslash too, so a text holding one is written in two parts."""
    parts = [json.dumps(p, ensure_ascii=False) for p in re.split(r"(?<=\\)(?=u)", value)]
    return parts[0] if len(parts) == 1 else f"({' + '.join(parts)})"


def _duration(text: str) -> tuple[int, int, int] | None:
    """The months, days and microseconds of a duration an answer spells: ISO-8601 where it is a
    value of its own, the engine's interval text (``1 day 01:30:00``) within a node's or a
    relationship's properties; None where it is neither."""
    try:
        return temporal.duration_of_text(text)
    except CypherTranslateError:
        pass  # not ISO-8601: read as the engine's text below
    try:
        return interval_parts(interval_of_text(text))
    except ValueError:
        return None


def _temporal(kind: str, text: str) -> str | None:
    """``text`` as Neo4j's ``kind``; None where it is not one Neo4j holds (``infinity``)."""
    if kind == temporal.DURATION:
        parts = _duration(text)
        return None if parts is None else f"duration({_text(temporal.iso_duration(*parts))})"
    found = _SPELLED[kind].fullmatch(text)
    if found is None:
        return None
    held = found.groupdict()
    try:
        if "h" in held:
            datetime.time(int(held["h"]), int(held["mi"]), int(held["s"] or 0))
        if "y" not in held:
            return f"{kind}({_text(text)})"
        year = 1 - int(held["y"]) if held["bc"] else int(held["y"])
        # The calendar repeats every 400 years, and Python's holds only the years 1 to 9999.
        datetime.date(2000 + year % 400, int(held["m"]), int(held["d"]))
    except ValueError:
        return None
    written = f"{year:04d}" if 0 <= year <= 9999 else f"{year:+05d}"
    clock = f"T{held['clock']}" if held.get("clock") else ""
    return f"{kind}({_text(f'{written}-{held["m"]}-{held["d"]}{clock}')})"


def _float(value: float) -> str:
    if not math.isfinite(value):
        return (
            f'toFloat("{"NaN" if math.isnan(value) else "Infinity" if value > 0 else "-Infinity"}")'
        )
    return repr(value).replace("e+", "e")  # Cypher's exponent has no plus sign


def _point(value: dict[str, Any]) -> str | None:
    """A point as a JSON answer writes it (``spatial.Point.as_map``); None for any other map."""
    srid = value.get("srid")
    names = _POINTS.get(srid) if type(srid) is int else None
    if names is None or value.keys() != {"srid", *names}:
        return None
    if any(type(value[n]) not in (int, float) for n in names):
        return None
    entries = ", ".join(f"{n}: {_float(float(value[n]))}" for n in names)
    return f"point({{srid: {srid}, {entries}}})"


def _list(value: list[Any], data_type: str | None) -> Literal:
    found = _LIST.fullmatch(data_type.strip()) if data_type else None
    of = next(t for t in found.groups() if t) if found else None
    items = [literal(v, of) for v in value]
    kinds = {i.kind for i in items}
    if kinds == {"integer", "float"} and all(
        v in _FLOAT_EXACT for v in value if isinstance(v, int)
    ):
        items = [literal(float(v) if isinstance(v, int) else v, of) for v in value]
        kinds = {"float"}
    kept = next((i.kept for i in items if i.kept), None)
    if "null" in kinds:
        reason = "a list with a null in it"
    elif "list" in kinds:
        reason = "a list of lists"
    elif "map" in kinds:
        reason = "a list of maps"
    elif len(kinds) > 1:
        reason = "a list of more than one type"
    else:
        # Each member is a text, or a value of one type: the list is held.
        return Literal(f"[{', '.join(i.text for i in items)}]", "list", kept)
    return Literal(_text(json.dumps(value, ensure_ascii=False)), "list", reason)


def literal(value: Any, data_type: str | None = None) -> Literal:
    """``value``, a property of the registered type ``data_type`` where that is known."""
    if value is None:
        return Literal("null", "null")
    if isinstance(value, bool):
        return Literal("true" if value else "false", "boolean")
    if isinstance(value, dict):
        point = _point(value)
        if point is not None:
            return Literal(point, "point")
        return Literal(_text(json.dumps(value, ensure_ascii=False)), "map", "a map")
    if isinstance(value, list):
        return _list(value, data_type)
    base = re.sub(r"\(.*\)", "", data_type or "").strip().lower()
    if isinstance(value, int):
        # A JSON client writes a float with no fraction as a whole number.
        if base in _FLOATS:
            return Literal(_float(float(value)), "float")
        if value in _INTEGERS:
            return Literal(str(value), "integer")
        return Literal(_text(str(value)), "string", "a whole number past 64 bits")
    if isinstance(value, float):
        return Literal(_float(value), "float")
    if base in _FLOATS | _DECIMALS and value in _NOT_FINITE:
        return Literal(f"toFloat({_text(value)})", "float")
    if base in _DECIMALS:
        return Literal(_text(value), "string", "a decimal's exact digits")
    kind = temporal.kind_of_type(data_type) if data_type else None
    if kind is None:
        return Literal(_text(value), "string")
    written = _temporal(kind, value)
    if written is None:
        return Literal(_text(value), "string", f"no {kind} Neo4j can hold")
    return Literal(written, kind)


# --------------------------------------------------------------------------------- statements


def _name(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def _table_and_domain(table_label: str, label: str) -> tuple[str, str]:
    """A node's table label and its domain's, each empty where it has none: a node read through
    its domain omits its table label, and one of a graph session may have no label at all."""
    domain, colon, table = label.partition(":")
    if not colon:
        return table_label or label, ""
    return table_label or table, domain


def _matched(variable: str, table: str, ident: int | str) -> str:
    named = f":{_name(table)}" if table else ""
    return f"({variable}{named} {{_provisa_id: {literal(ident).text}}})"


def statements(
    nodes: Iterable[ExportedNode],
    edges: Iterable[ExportedEdge],
    types: ModelTypes,
    *,
    many: bool = False,
) -> Statements:
    """What writes ``nodes`` and ``edges`` to Neo4j. ``many``: there may be more nodes than are
    drawn, so each one's own lookup is by an index too, as a relationship's ends are."""
    kept: dict[KeptAsText, None] = {}

    def set_clause(
        variable: str, on: str, properties: Mapping[str, Any], of: Types
    ) -> str:  # REQ-715
        written = []
        for name, value in properties.items():
            lit = literal(value, of.get(name))
            if lit.kept is not None:
                kept[KeptAsText(on, name, lit.kept)] = None
            written.append(f"{quoted(name)}: {lit.text}")
        return f" SET {variable} += {{{', '.join(written)}}}" if written else ""

    looked_up: set[str] = set()
    node_statements = []
    for n in nodes:  # REQ-714
        table, domain = _table_and_domain(n.tableLabel, n.label)
        if many:
            looked_up.add(table)
        labels = [name for name in dict.fromkeys((table, domain)) if name]
        named = "".join(f":{_name(name)}" for name in labels)
        given = "".join(f":{_name(name)}" for name in n.labels if name not in labels)
        node_statements.append(
            f"MERGE (n{named} {{_provisa_id: {literal(n.id).text}}})"
            + (f" SET n{given}" if given else "")
            + set_clause("n", n.label or table, n.properties, types.of_node(n))
        )

    edge_statements = []
    for e in edges:  # REQ-716
        source, _ = _table_and_domain(e.startNodeLabel, e.startLabel)
        target, _ = _table_and_domain(e.endNodeLabel, e.endLabel)
        looked_up |= {source, target}
        edge_statements.append(
            f"MATCH {_matched('a', source, e.start)}, {_matched('b', target, e.end)} "
            f"MERGE (a)-[r:{_name(e.type)} {{_provisa_id: {literal(e.id).text}}}]->(b)"
            + set_clause("r", e.type, e.properties, types.of_edge(e))
        )

    return Statements(
        # Without it each lookup is a scan of the label, one per relationship.
        indexes=[
            f"CREATE INDEX IF NOT EXISTS FOR (n:{_name(label)}) ON (n._provisa_id)"
            for label in sorted(looked_up - {""})
        ],
        nodes=node_statements,
        edges=edge_statements,
        kept=list(kept),
    )
