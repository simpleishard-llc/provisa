# Copyright (c) 2026 Kenneth Stott
# Canary: c9a1e7d3-4b28-4f60-8e15-2a7c6f0b9d34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Column-level lineage GRAPH for a single SQL statement (REQ-1160).

Where :func:`provisa.lineage.columns.resolve_column_lineage` collapses each output column to its LEAF
source columns, this builds the full node+edge DAG — intermediate relations (CTEs, subqueries, joins)
preserved — from source inputs to final outputs. Each edge carries the transform that produces its
target, and that transform is NAMED/DEFINED, not left as an opaque SQL string: every operation in the
projection is matched against the union vocabulary of SQL operators/standard functions, engine
built-ins, and registered commands (REQ-1159), so a `lat,lng <- city, state` edge reads as the chain
`concat/|| (SQL op) -> geocode (command)`. A column transform's call (REQ-2131) stands for its output
columns, each a named step from the call's inputs. An inline command call at a leaf is a first-class node: its
declared input/output contract splices in as taint-closure edges, so the DAG stays continuous across
the opaque RPC boundary. Static — computed from the definition, no execution.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import cast

import sqlglot
from sqlglot import expressions as exp
from sqlglot.errors import SqlglotError
from sqlglot.lineage import lineage


@dataclass(frozen=True)
class TransformOp:  # REQ-1160
    """One named operation in a transform expression."""

    name: str  # e.g. "UPPER", "*", "geocode"
    kind: str  # "sql_function" | "operator" | "command" | "identity" | "constant"
    # REQ-1160: the op's literal (constant) arguments, so an edge reads as a formula — substring(1, 3),
    # *(2). Column operands are omitted (they are the incoming edge); only constants are shown.
    args: tuple[str, ...] = ()


@dataclass
class Node:  # REQ-1160
    """A column node in the lineage graph, keyed by ``relation.column`` (or just column for outputs)."""

    id: str
    column: str
    relation: str | None  # source/intermediate relation name; None for a bare output column
    kind: str  # "source" | "derived" | "command" | "native" | "job" | "external"
    # REQ-1161: True when this node's relation is materialized (an MV / CTAS snapshot). A cycle that
    # crosses a materialized node is a legal time-lagged feedback loop, not a design error.
    materialized: bool = False
    # REQ-2116: a native node's source object -- the source, and the schema and table it is read
    # from where the source has them (None for an API, a topic, a file or a function).
    source_id: str | None = None
    source_schema: str | None = None
    source_table: str | None = None
    # REQ-2229: what a reported job or a dataset outside the model is called.
    label: str | None = None
    # REQ-1161: a step of its statement's own (a CTE's or derived table's column, a set
    # operation's branch), which means nothing outside it (qualify_outputs keys it by its view).
    step: bool = False


#: REQ-2229: an edge's origin when the model's own definitions produced it.
DEFINITION = "definition"


@dataclass
class Edge:  # REQ-1160
    """A derivation edge: ``target`` is produced from ``source`` by ``transform``."""

    source: str  # upstream node id
    target: str  # downstream node id
    transform: str  # the raw projection expression (SQL)
    ops: tuple[TransformOp, ...]  # the named operations composing the transform
    origin: str = DEFINITION  # REQ-2229: where the edge came from


def _node_dict(n: Node) -> dict:
    out = {
        "id": n.id,
        "column": n.column,
        "relation": n.relation,
        "kind": n.kind,
        "materialized": n.materialized,
    }
    if n.kind == "native":
        out.update(
            source_id=n.source_id, source_schema=n.source_schema, source_table=n.source_table
        )
    if n.label is not None:
        out["label"] = n.label
    return out


@dataclass
class LineageGraph:  # REQ-1160
    nodes: dict[str, Node] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)  # final output column node ids

    def add_node(self, node: Node) -> None:
        # A node seen as both derived and source stays 'source' only if never produced by an edge;
        # last-writer with a real relation wins over a bare output placeholder.
        existing = self.nodes.get(node.id)
        if existing is None or (existing.relation is None and node.relation is not None):
            self.nodes[node.id] = node

    def add_edge(self, edge: Edge) -> None:
        self.edges.append(edge)

    def to_dict(self) -> dict:
        """Serialize to a render-ready graph JSON (nodes + edges + outputs) — the API/UI payload."""
        return {
            "nodes": [_node_dict(n) for n in self.nodes.values()],
            "edges": [
                {
                    "source": e.source,
                    "target": e.target,
                    "transform": e.transform,
                    "ops": [{"name": o.name, "kind": o.kind, "args": list(o.args)} for o in e.ops],
                    "origin": e.origin,
                }
                for e in self.edges
            ],
            "outputs": list(self.outputs),
        }


# --------------------------------------------------------------------------- #
# Transform naming — match ops against SQL / built-in / command vocabularies.  #
# --------------------------------------------------------------------------- #

# Binary/arith operator expression type -> its SQL symbol.
_OPERATORS: dict[type, str] = {
    exp.Add: "+",
    exp.Sub: "-",
    exp.Mul: "*",
    exp.Div: "/",
    exp.Mod: "%",
    exp.DPipe: "||",
    exp.EQ: "=",
    exp.NEQ: "<>",
    exp.GT: ">",
    exp.LT: "<",
    exp.GTE: ">=",
    exp.LTE: "<=",
    exp.And: "AND",
    exp.Or: "OR",
}


def name_transform(
    expression: exp.Expression | None, command_names: frozenset[str]
) -> tuple[str, tuple[TransformOp, ...]]:
    """Return (raw transform SQL, ordered named ops) for a projection expression (REQ-1160).

    A bare column reference is ``identity``; a literal is ``constant``; a function is a ``command``
    when its name is registered, else a ``sql_function``; arithmetic/logical operators are named by
    symbol. Ops are collected in encounter order so an expression reads as an operation chain."""
    if expression is None:
        return "", ()
    # Unwrap an aliasing wrapper (``expr AS name``) to name the producing expression itself.
    inner = expression.this if isinstance(expression, exp.Alias) else expression
    raw = inner.sql()
    ops: list[TransformOp] = []
    if isinstance(inner, exp.Column):
        ops.append(TransformOp(inner.name, "identity"))
        return raw, tuple(ops)
    if isinstance(inner, exp.Literal) or inner.find(exp.Column) is None:
        return raw, (TransformOp(raw, "constant"),)
    for sub in inner.walk():
        node = cast(exp.Expression, sub)
        if isinstance(node, exp.Anonymous):
            kind = "command" if node.name in command_names else "sql_function"
            ops.append(TransformOp(node.name, kind, _op_literals(cast(exp.Expression, node))))
        elif isinstance(node, exp.Func):
            ops.append(
                TransformOp(
                    _func_name(node), "sql_function", _op_literals(cast(exp.Expression, node))
                )
            )
        elif type(node) in _OPERATORS:
            ops.append(
                TransformOp(
                    _OPERATORS[type(node)], "operator", _op_literals(cast(exp.Expression, node))
                )
            )
    return raw, tuple(ops)


def _op_literals(node: exp.Expression) -> tuple[str, ...]:
    """The literal (constant) arguments directly on an op — the numbers/strings that parameterize it,
    e.g. ``substring(name, 1, 3)`` → ``('1', '3')``, ``amount * 2`` → ``('2',)``. Column operands are
    the incoming lineage edge, not shown here. Nested-expression literals belong to their own op."""
    lits: list[str] = []
    for arg in node.args.values():
        for item in arg if isinstance(arg, list) else [arg]:
            if isinstance(item, exp.Literal):
                lits.append(item.name)
    return tuple(lits)


def _func_name(node: exp.Func) -> str:
    try:
        names = node.sql_names()
        return names[0].upper() if names else node.key.upper()
    except (AttributeError, IndexError):
        return node.key.upper()


# --------------------------------------------------------------------------- #
# Graph construction.                                                          #
# --------------------------------------------------------------------------- #


def _output_columns(tree: exp.Expression) -> list[str]:
    """Named output columns of the top-level SELECT (skips ``*`` — unresolvable without a catalog)."""
    selects = list(getattr(tree, "selects", []) or [])
    cols: list[str] = []
    for proj in selects:
        name = proj.alias_or_name
        if name and name != "*":
            cols.append(_unquote(name))
    return cols


def _unquote(ident: str) -> str:
    """Strip identifier quoting from each dotted segment so a quoted reference and its bare form are
    ONE node: ``"inquiry_count"`` and ``inquiry_count`` must dedup within a dataset (REQ-1161)."""
    return ".".join(p.strip('"`') for p in ident.split("."))


def _node_for(sqlglot_node, command_names: frozenset[str]) -> Node:
    """Map a sqlglot lineage node to a graph Node.

    A base-table column is keyed by its REAL relation name (``orders.amount``), not the query alias
    (``o.amount``) — so the same physical column is one node across every statement that reads it, and
    a view's qualified output stitches to a downstream view's source reference (REQ-1161). CTE/derived
    columns keep their (stable, in-statement) name; a command call keeps its alias (statement-local,
    resolved by the splice). Identifier quoting is normalized away so quoted/bare forms are one node."""
    name = _unquote(sqlglot_node.name)
    source = sqlglot_node.source
    column = name.rsplit(".", 1)[-1]
    if isinstance(source, exp.Table):
        inner = source.this
        if isinstance(inner, exp.Anonymous) and inner.name in command_names:
            relation = name.rsplit(".", 1)[0] if "." in name else None
            return Node(id=name, column=column, relation=relation, kind="command")
        real = _unquote(source.name)  # the underlying table name, not the alias
        return Node(id=f"{real}.{column}", column=column, relation=real, kind="source")
    relation = name.rsplit(".", 1)[0] if "." in name else None
    return Node(id=name, column=column, relation=relation, kind="derived")


def build_column_graph(
    sql: str, *, dialect: str | None = "postgres", commands: dict[str, dict] | None = None
) -> LineageGraph:
    """Build the full column-level lineage DAG for ``sql`` (REQ-1160).

    One traversal per named output column via sqlglot's lineage, unioned into a single graph so shared
    intermediates (a CTE column feeding several outputs) become one node. When ``commands`` maps a
    command name to its registry dict (contract), every inline command call splices in as a first-class
    node: the taint closure (each declared output column ← ALL declared input columns) connects the
    command's output to the real source columns of its input relation, so the DAG stays continuous
    across the opaque boundary. Raises SqlglotError only if the SQL cannot be parsed; an individual
    unresolvable column is recorded as an output node with no upstream, never dropped silently."""
    commands = commands or {}
    command_names = frozenset(commands)
    tree = cast(exp.Expression, sqlglot.parse_one(sql, dialect=dialect))
    if _expand_column_transforms(tree, commands):
        # As written: a function's name kept, so the call still names its registered command.
        sql = tree.sql(dialect=dialect, normalize_functions=False)
    graph = LineageGraph()
    roots: list[tuple[str, object]] = []
    for out in _output_columns(tree):
        try:
            root = lineage(out, sql, schema={}, dialect=dialect)
        except (SqlglotError, KeyError, ValueError):
            graph.add_node(Node(id=out, column=out, relation=None, kind="derived"))
            graph.outputs.append(out)
            continue
        # The output is named by its column, never by its root: a top-level UNION's root is
        # named "UNION" for every column (REQ-1161).
        graph.outputs.append(out)
        roots.append((out, root))
    ids = _StepIds(roots, command_names, reserved=set(graph.outputs))
    for out, root in roots:
        _walk(root, graph, ids, Node(id=out, column=out, relation=None, kind="derived"))
    _splice_commands(tree, graph, commands)
    return graph


class _StepIds:
    """The node id of each step sqlglot's lineage returns for one statement (REQ-1161).

    A base-table column and a command output keep their global ids (:func:`_node_for`); an output
    is its column; an unresolved reference (sqlglot's placeholder) keeps its name. Every step a
    query of the statement produces -- a CTE's or a derived table's column, a set operation's
    branch, a scalar subquery's column -- is the statement's own, named by sqlglot's name for it
    (``cte.col``; a set operation's branch by its column's POSITION, ``0``, ``1``, ...). That name
    alone is no identity: every branch at one position has it, and a nested union's branch has its
    own parent's. A step is the same step when its name and its SQL both are -- one CTE column
    reached from two outputs -- so a name another step holds first is suffixed ``#2``, ``#3``, ..."""

    def __init__(self, roots, command_names: frozenset[str], reserved: set[str]) -> None:
        self.command_names = command_names
        self._by_key: dict[tuple[str, str], Node] = {}
        self._fixed: dict[int, Node] = {}
        self._taken = set(reserved)
        steps: list = []
        seen: set[int] = set()
        stack = [child for _, root in roots for child in root.downstream]
        while stack:
            step = stack.pop()
            if id(step) in seen:
                continue
            seen.add(id(step))
            node = _node_for(step, command_names)
            if isinstance(step.source, exp.Query):
                steps.append(step)
            else:  # a global id, taken before any step names itself
                self._fixed[id(step)] = node
                self._taken.add(node.id)
            stack.extend(step.downstream)
        for step in steps:
            self._by_key.setdefault(self._key(step), self._local(step))

    @staticmethod
    def _key(step) -> tuple[str, str]:
        return _unquote(step.name), step.source.sql()

    def _local(self, step) -> Node:
        name = _unquote(step.name)
        if name.isdigit():  # a set operation's branch: named by its column, read by no relation
            column = _unquote(step.expression.alias_or_name) or name
            relation = None
        else:
            column = name.rsplit(".", 1)[-1]
            relation = name.rsplit(".", 1)[0] if "." in name else None
        base = name if relation is not None else column
        step_id, n = base, 1
        while step_id in self._taken:
            n += 1
            step_id = f"{base}#{n}"
        self._taken.add(step_id)
        return Node(id=step_id, column=column, relation=relation, kind="derived", step=True)

    def node(self, step) -> Node:
        fixed = self._fixed.get(id(step))
        if fixed is not None:
            return fixed
        found = self._by_key[self._key(step)]
        return Node(
            id=found.id, column=found.column, relation=found.relation, kind=found.kind, step=True
        )


def _expand_column_transforms(tree: exp.Expression, commands: dict[str, dict]) -> bool:
    """REQ-2131: a select-list call of a registered column transform stands for the function's
    output columns, each a named step of the projection: the item becomes one per output column,
    each the call under that column's name, so each output's edges run from the call's inputs
    through the transform. Whether anything was expanded."""
    selects = list(getattr(tree, "selects", []) or [])
    expanded = False
    items: list[exp.Expression] = []
    for item in selects:
        command = commands.get(item.name) if isinstance(item, exp.Anonymous) else None
        if command is None or command.get("impl_kind") != "code_columns":
            items.append(item)
            continue
        expanded = True
        items.extend(
            exp.Alias(this=item.copy(), alias=exp.to_identifier(output["name"]))
            for output in command["output_columns"]
        )
    if expanded:
        tree.set("expressions", items)
    return expanded


def _splice_commands(tree: exp.Expression, graph: LineageGraph, commands: dict[str, dict]) -> None:
    """Connect each command-output node to its input relation's source columns (taint closure).

    For a call ``fn(<rel>) AS e``, ``e.<out>`` (already a ``command`` node) gains an upstream edge from
    every ``<rel>.<in>`` declared on the command's relation argument — the conservative, sound closure:
    an output derives from ALL declared inputs (REQ-1159). ``<rel>.<in>`` nodes are the true source
    leaves. A tight input contract keeps the closure tight; a wide one fans in visibly."""
    calls = _command_calls(tree, commands)
    for node in list(graph.nodes.values()):
        if node.kind != "command" or node.relation is None:
            continue
        call = calls.get(node.relation)
        if call is None:
            continue
        name, rel_ref, in_cols = call
        op = (TransformOp(name, "command"),)
        for in_col in in_cols:
            src_id = f"{rel_ref}.{in_col}" if rel_ref else in_col
            graph.add_node(Node(id=src_id, column=in_col, relation=rel_ref, kind="source"))
            graph.add_edge(Edge(source=src_id, target=node.id, transform=f"{name}(...)", ops=op))


def _command_calls(
    tree: exp.Expression, commands: dict[str, dict]
) -> dict[str, tuple[str, str | None, list[str]]]:
    """Map each command call's alias → (command name, input relation ref, declared input columns)."""
    out: dict[str, tuple[str, str | None, list[str]]] = {}
    for tbl in tree.find_all(exp.Table):
        inner = tbl.this
        if not (isinstance(inner, exp.Anonymous) and inner.name in commands):
            continue
        alias = tbl.args.get("alias")
        alias_name = alias.this.name if alias is not None and alias.this else None
        if alias_name is None:
            continue
        arg_values = [a.this if isinstance(a, exp.Literal) else a.sql() for a in inner.expressions]
        rel_ref, in_cols = _input_relation(commands[inner.name], arg_values)
        out[alias_name] = (inner.name, rel_ref, in_cols)
    return out


def _input_relation(command: dict, arg_values: list) -> tuple[str | None, list[str]]:
    """The (relation ref, declared input columns) of a command's relation argument (result_set/table_ref).

    The relation ref is the positional arg value; the columns are the arg's declared ``columns`` contract
    (REQ-1159). Returns (None, []) when the command declares no relation argument."""
    for i, arg in enumerate(command.get("arguments") or []):
        if arg.get("arg_kind") in ("result_set", "table_ref"):
            ref = str(arg_values[i]) if i < len(arg_values) else None
            cols = [c["name"] for c in (arg.get("columns") or [])]
            return ref, cols
    return None, []


#: REQ-1161: between a view's relation and one of its own steps' name (``<view>::x.col``).
STEP_SCOPE = "::"


def qualify_outputs(graph: LineageGraph, relation: str) -> None:
    """Re-key a graph's bare output columns to ``relation.column``, and its own steps to the view
    (REQ-1161).

    A single-statement graph's final outputs are bare column names; to stitch into the federation graph
    a VIEW's outputs must be addressable as ``<view_relation>.<column>`` — the same id a downstream
    view uses when it references this view as a source. A step of the statement's own -- a CTE's or
    a derived table's column, a set operation's branch -- means nothing outside it, so it is keyed
    ``<view_relation>::<step>`` (its relation likewise): two views' derived tables both aliased
    ``x`` are two relations, never one node the merge would join the views through. Base-table
    and command nodes keep their ids. Rewrites the nodes, their edges, and the outputs list in
    place."""
    rename: dict[str, str] = {}
    for out in graph.outputs:
        node = graph.nodes.get(out)
        if node is None:
            continue
        rename[out] = f"{relation}.{node.column}"
    outputs = set(graph.outputs)
    steps = {nid: node for nid, node in graph.nodes.items() if node.step and nid not in outputs}
    for nid, node in steps.items():
        rename[nid] = f"{relation}{STEP_SCOPE}{nid}"
        if node.relation is not None:
            node.relation = f"{relation}{STEP_SCOPE}{node.relation}"
    if not rename:
        return
    for old, new in rename.items():
        node = graph.nodes.pop(old)
        node.id = new
        if old in outputs:
            node.relation = relation
        graph.nodes[new] = node
    graph.edges = [
        Edge(rename.get(e.source, e.source), rename.get(e.target, e.target), e.transform, e.ops)
        for e in graph.edges
    ]
    graph.outputs = [rename.get(o, o) for o in graph.outputs]


def requalify_relations(graph: LineageGraph, bare_to_full: dict[str, str]) -> None:
    """Rename nodes whose bare relation matches a known full relation to that full relation (REQ-1161).

    sqlglot drops the schema on a table reference (``pet_store.test`` → relation ``test``), so a
    reference to a view — from a statement or from another view — is keyed by the bare table name and
    would NOT match that view's qualified output node ``<schema>.<table>.<column>``. Requalifying the
    reference to the full relation gives it the same id, so ``merge_graphs`` stitches the two instead
    of leaving a duplicate, disconnected bare-name node. Mutates ``graph`` in place."""
    rename: dict[str, str] = {}
    for node in list(graph.nodes.values()):
        # Only a relation the statement reads is one; a CTE or a derived table aliased ``x`` is
        # the statement's own, whatever registered table shares its name.
        if node.kind != "source":
            continue
        full = bare_to_full.get(node.relation) if node.relation is not None else None
        if full and node.relation != full:
            new_id = f"{full}.{node.column}"
            rename[node.id] = new_id
            node.id = new_id
            node.relation = full
    if not rename:
        return
    graph.nodes = {n.id: n for n in graph.nodes.values()}
    for e in graph.edges:
        e.source = rename.get(e.source, e.source)
        e.target = rename.get(e.target, e.target)
    graph.outputs = [rename.get(o, o) for o in graph.outputs]


def _walk(sqlglot_node, graph: LineageGraph, ids: _StepIds, node: Node) -> None:
    graph.add_node(node)
    for child in sqlglot_node.downstream:
        child_node = ids.node(child)
        graph.add_node(child_node)
        transform, ops = name_transform(sqlglot_node.expression, ids.command_names)
        graph.add_edge(Edge(source=child_node.id, target=node.id, transform=transform, ops=ops))
        _walk(child, graph, ids, child_node)
