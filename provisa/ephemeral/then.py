# Copyright (c) 2026 Kenneth Stott
# Canary: 289fd9ea-dab1-4918-a99b-d3ede704cd2f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A write followed by reads in the same statement (REQ-2176): the write, then the rest as a
read over the session, which sees what it wrote.

``<head> <rest>``, where the head is the statement's leading clauses and its first write (a
CREATE -- several one after another are one --, a MERGE, a label SET or REMOVE, or a property
SET or REMOVE of session objects) and the rest is every clause after it (RETURN, WITH, MATCH,
another write). The head is done by its handler, which gives back, for each row it wrote, what
each variable the rest names is bound to: a node by its graph identity, a session relationship
by its id, any other value as it is. The rest then runs as one statement over those rows::

    UNWIND $__bound AS __b
    MATCH (n:L) WHERE provisa.nodeKey(n) = __b.n      -- a session node, by its id
    MATCH (m) WHERE provisa.nodeIdentity(m) = __b.m   -- a model node, by its identity
    MATCH ()-[r:T]->() WHERE r.__rel_id = __b.r  -- a session relationship, by its id
    MATCH (s:A)-[r:T]->(e:B) WHERE <s and e are __b's>  -- a foreign key's, by its ends
    [WITH n, r, __b.x AS x]                    -- a value, as it was
    <rest>

through the seam again, so a later write in it is done the same way and its own rest read after
it. The rows keep their number and order, so an aggregate, SKIP and LIMIT in the rest count what
the write gave. A statement whose head is the governed path's (a model CREATE, a governed MERGE)
is left to it whole.
"""

# Requirements: REQ-2176

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, fields, replace
from typing import Any

from provisa.cypher.parser import CypherParseError
from provisa.ephemeral import store
from provisa.gql.label_map import SESSION_REL_ID
from provisa.gql.translator_types import NODE_IDENTITY as IDENTITY, NODE_KEY

#: A variable's binding after a write: ("n", graph identity, labels) for a node, ("r", rel id,
#: type, ends) for a session relationship, ("m", ends, type) for a model relationship -- found again by
#: its two ends (key_ends) where a foreign key gives it, else not at all, ends None --, ("v",
#: value) for any other value; None for null.
Bound = tuple | None
#: The variables the rest names, each row's bindings of them; and each relationship a foreign key
#: gives that the write made or matched, by :data:`LINK` and its index in the pattern (a Link).
BoundRows = list[dict[str, Any]]
LINK = "__link"


@dataclass(frozen=True)
class Link:
    """A relationship between two rows whose tables a foreign key relates, named or not: both ends
    are found again along it, since two tables are read together only along a relationship the
    model registers (REQ-603)."""

    start: str | None
    rel: str | None
    end: str | None
    rel_type: str
    #: Its two rows (key_ends), and its id where it is the session's.
    ends: tuple[str, str, str, str]
    rel_id: str | None


#: The parameter the rest's rows are given in, and the variable each is unwound to.
PARAM = "__bound"
ROW = "__b"


class Found(list[dict[str, Any]]):
    """The rows a rest is given (:data:`PARAM`), as this module makes them: a client's own
    parameter of that name is never one. ``given``: the variables among them whose values are the
    client's (:func:`given_by`). ``judged``: whether the statement was judged whole before the
    write these are of (judge.Judge)."""

    def __init__(
        self, rows: list[dict[str, Any]], given: frozenset[str], judged: bool = False
    ) -> None:
        super().__init__(rows)
        self.given = given
        self.judged = judged


#: While the rest runs, a session relationship's id reads as this property (read.overlay), which
#: the rest finds it again by; it is taken out of the answer's values.
REL_ID = SESSION_REL_ID
_FLAG = "cypher.bound"
#: While the rest runs, the label the session's nodes with no label are read by (read.overlay):
#: a node the write gave no label is found again among them alone, never in a union of every
#: label the role reads.
UNLABELED = "__session_unlabeled"

_CLAUSES = frozenset(
    {
        "MATCH",
        "OPTIONAL",
        "UNWIND",
        "WITH",
        "RETURN",
        "CREATE",
        "MERGE",
        "SET",
        "REMOVE",
        "DELETE",
        "DETACH",
        "CALL",
        "FOREACH",
        "UNION",
    }
)


@dataclass(frozen=True)
class Answered:
    """A statement's answer when its write is followed by reads: the rest's columns and rows,
    and what every write in it did."""

    columns: list[str]
    rows: list[dict[str, Any]]
    counters: dict[str, int]


def counters(made: Any) -> dict[str, int]:
    """What a write's answer counts, by name."""
    if isinstance(made, Answered):
        return dict(made.counters)
    return {f.name: getattr(made, f.name) for f in fields(made)}


def _summed(*parts: dict[str, int]) -> dict[str, int]:
    out: dict[str, int] = {}
    for part in parts:
        for name, n in part.items():
            out[name] = out.get(name, 0) + n
    return out


@dataclass(frozen=True)
class Split:
    """A statement as its first write and the rest after it."""

    head: str
    rest: str
    #: The head's write: "create", "merge", "delete", "labels" or "props".
    kind: str
    #: The variables in scope after the head, in order.
    scope: tuple[str, ...]
    #: Those of them the rest writes a property of (written_later).
    propertied: frozenset[str] = frozenset()
    #: The clauses leading the head's write (the IR's steps).
    leading: tuple[Any, ...] = ()


def clause_starts(statement: str) -> list[int]:
    """Where each clause of the statement begins: a clause keyword outside a string, a bracket
    or a map, that is not part of the clause before it (OPTIONAL MATCH, DETACH DELETE, a MERGE's
    ON CREATE SET and ON MATCH SET) or a name (``n.set``, ``:Create``)."""
    from provisa.cypher.parser import _tokenize

    tokens, _ = _tokenize(statement)
    out: list[int] = []
    depth = 0
    for i, t in enumerate(tokens):
        if t.type not in ("STRING", "IDENT", "NUMBER") and t.value in ("(", "[", "{"):
            depth += 1
            continue
        if t.type not in ("STRING", "IDENT", "NUMBER") and t.value in (")", "]", "}"):
            depth -= 1
            continue
        quoted = t.end - t.pos != len(t.value)  # `CREATE` is a name
        if depth or t.type != "IDENT" or quoted or t.value.upper() not in _CLAUSES:
            continue
        before = [tokens[j].value.upper() for j in range(max(0, i - 2), i)]
        word = t.value.upper()
        if before and before[-1] in (".", ":", "AS"):
            continue
        if word == "MATCH" and before[-1:] == ["OPTIONAL"]:
            continue
        if word == "DELETE" and before[-1:] == ["DETACH"]:
            continue
        if word in ("CREATE", "MATCH") and before[-1:] == ["ON"]:
            continue
        if word == "SET" and len(before) == 2 and before[0] == "ON":
            continue
        out.append(t.pos)
    return out


def scope_of(steps: list[Any]) -> list[str]:
    """The variables in scope after ``steps`` (a statement's leading clauses), in order."""
    from provisa.gql.ir import MatchStep, ProcedureCall, UnwindClause, WithClause

    out: list[str] = []

    def add(name: str | None) -> None:
        if name and name not in out:
            out.append(name)

    for step in steps:
        if isinstance(step, MatchStep):
            for m in step.matches:
                for n in getattr(m.pattern, "nodes", []):
                    add(n.variable)
                for r in getattr(m.pattern, "rels", []):
                    add(r.variable)
                add(m.variable)
        elif isinstance(step, UnwindClause):
            add(step.variable)
        elif isinstance(step, WithClause):
            names = [item.alias or item.name for item in step.items]
            if "*" not in names:
                out = []
            for name in names:
                if name != "*":
                    add(name)
        elif isinstance(step, ProcedureCall):
            for _, var in step.yields:
                add(var)
    return out


def given_by(steps: Collection[Any], params: dict[str, Any]) -> frozenset[str]:
    """The variables in scope after ``steps`` whose values are the client's own: unwound from, or
    written of, literals, parameters and one another alone. A value read of a row is none, nor is
    one a call makes but ``range``'s."""
    from provisa.gql import expr_ast as e
    from provisa.gql.ir import MatchStep, UnwindClause, WithClause

    found = params.get(PARAM)
    of_rest = found.given if isinstance(found, Found) else frozenset()
    given: set[str] = set()

    def clients(expr: Any) -> bool:
        if isinstance(expr, e.Variable):
            return expr.name in given
        if isinstance(expr, e.Property):
            if (
                isinstance(expr.obj, e.Variable)
                and expr.obj.name == ROW
                and isinstance(found, Found)
            ):
                return expr.name in of_rest
            return clients(expr.obj)
        if isinstance(expr, e.Parameter):
            # A rest's rows hold what the statement read.
            return expr.name != PARAM or not isinstance(found, Found)
        if isinstance(expr, (e.Literal, e.TypedLiteral)):
            return True
        if isinstance(expr, e.Paren):
            return clients(expr.inner)
        if isinstance(expr, e.Unary):
            return clients(expr.operand)
        if isinstance(expr, e.Binary):
            return clients(expr.left) and clients(expr.right)
        if isinstance(expr, e.Index):
            return clients(expr.obj) and clients(expr.index)
        if isinstance(expr, e.ListLiteral):
            return all(map(clients, expr.items))
        if isinstance(expr, e.MapLiteral):
            return all(clients(value) for _, value in expr.entries)
        if isinstance(expr, e.FunctionCall):
            return expr.name.lower() == "range" and all(map(clients, expr.args))
        return False

    for step in steps:
        if isinstance(step, UnwindClause):
            (given.add if clients(step.expression) else given.discard)(step.variable)
        elif isinstance(step, MatchStep):
            given -= set(scope_of([step]))
        elif isinstance(step, WithClause):
            on = set(given) if any(item.name == "*" for item in step.items) else set()
            named = {i.alias or i.name: clients(i.expression) for i in step.items if i.name != "*"}
            given = (on - named.keys()) | {name for name, own in named.items() if own}
        else:
            given -= set(scope_of([step]))
    return frozenset(given)


def written_later(scope: Collection[str], steps: list[Any]) -> frozenset[str]:
    """Each variable of ``scope`` a clause of ``steps`` after it writes a property of, by its own
    name or one a WITH gives it."""
    from provisa.gql.expr_ast import Variable
    from provisa.gql.ir import MergeClause, RemoveClause, SetClause, WithClause

    named = {v: v for v in scope}  # each name it goes by -> the variable
    out: set[str] = set()
    for step in steps:
        if isinstance(step, WithClause):
            on = named if any(item.name == "*" for item in step.items) else {}
            for item in step.items:
                of = item.expression
                if isinstance(of, Variable) and of.name in named:
                    on = {**on, item.alias or of.name: named[of.name]}
            named = on
            continue
        items: list[Any] = []
        if isinstance(step, (SetClause, RemoveClause)):
            items = step.items
        elif isinstance(step, MergeClause):
            items = [*step.on_create, *step.on_match]
        out |= {named[i.variable] for i in items if not i.labels and i.variable in named}
    return frozenset(out)


def _paths(steps: list[Any]) -> set[str]:
    """The path variables ``steps`` bind (``p = (a)-->(b)``), which a rest cannot find again."""
    from provisa.gql.ir import MatchStep

    return {
        m.variable
        for step in steps
        if isinstance(step, MatchStep)
        for m in step.matches
        if m.variable
    }


def split_of(statement: str) -> Split | None:
    """The statement as its first write and the rest after it; None when it writes nothing or
    its first write ends it."""
    from provisa.cypher.parser import parse_cypher_statement, has_write_clause
    from provisa.ephemeral.props import prop_items
    from provisa.gql.ir import CreateClause, DeleteClause, MergeClause, RemoveClause, SetClause

    if not has_write_clause(statement):
        return None
    ast = parse_cypher_statement(statement)
    pipeline: list[Any] = list(ast.pipeline)  # its write clauses among its steps
    writes = [i for i, step in enumerate(pipeline) if any(step is w for w in ast.writes)]
    if not writes or ast.union_parts or ast.call_subqueries:
        return None
    at = writes[0]
    first: Any = pipeline[at]
    end = at
    if isinstance(first, CreateClause):
        while end + 1 < len(pipeline) and isinstance(pipeline[end + 1], CreateClause):
            end += 1
        kind = "create"
    elif isinstance(first, MergeClause):
        kind = "merge"
    elif isinstance(first, DeleteClause):
        kind = "delete"
    elif isinstance(first, (SetClause, RemoveClause)):
        items = first.items
        if all(i.property is None and not getattr(i, "value", None) for i in items):
            kind = "labels"
        elif prop_items(items) is not None:
            kind = "props"
        else:
            return None
    else:
        return None
    if end == len(pipeline) - 1 and ast.return_clause is None:
        return None
    last = pipeline[end].start
    later = [pos for pos in clause_starts(statement) if pos > last]
    if not later:
        return None
    rest_at = later[0]
    scope = scope_of(pipeline[:at])
    if kind in ("create", "merge"):
        patterns = (
            [path for c in pipeline[at : end + 1] for path in c.patterns]
            if kind == "create"
            else [pipeline[at].pattern]
        )
        for path in patterns:
            for n in path.nodes:
                if n.variable and n.variable not in scope:
                    scope.append(n.variable)
            for r in path.rels:
                if r.variable and r.variable not in scope:
                    scope.append(r.variable)
    paths = _paths(pipeline[:at]) & names_in(statement[rest_at:])
    if paths:
        raise CypherParseError(
            f"A read after a write finds its rows again by their nodes and relationships: the "
            f"path {', '.join(sorted(paths))} is neither; return it before the write"
        )
    rest = statement[rest_at:]
    if (
        isinstance(first, MergeClause)
        and first.path_variable is not None
        and first.path_variable in names_in(rest)
    ):
        # MERGE p = <pattern>: the path is found again by the elements it matched or made.
        rest = f"MATCH {first.path_variable} = {_path_text(first.pattern)} {rest}"
    later_props = written_later(scope, pipeline[end + 1 :])
    return Split(
        statement[:rest_at].rstrip(), rest, kind, tuple(scope), later_props, tuple(pipeline[:at])
    )


def _path_text(path: Any) -> str:
    """A write pattern every element of which is named, as a pattern of its names alone."""
    text = f"({_quoted(path.nodes[0].variable)})"
    for rel, node in zip(path.rels, path.nodes[1:], strict=True):
        body = f"[{_quoted(rel.variable)}]"
        arrow = (
            f"-{body}->"
            if rel.direction == "right"
            else f"<-{body}-"
            if rel.direction == "left"
            else f"-{body}-"
        )
        text += f"{arrow}({_quoted(node.variable)})"
    return text


_CARRY = re.compile(
    r"\s*WITH\s+((?:[A-Za-z_][A-Za-z0-9_]*\s*,\s*)*[A-Za-z_][A-Za-z0-9_]*)\s+"
    r"(?=(?:MATCH|OPTIONAL|UNWIND|CREATE|MERGE|SET|REMOVE|DELETE|DETACH|RETURN|WITH|CALL)\b)",
    re.I,
)
#: WITH * on its own: every variable in scope carried on, which finding them again already is.
_CARRY_ALL = re.compile(
    r"\s*WITH\s+\*\s+"
    r"(?=(?:MATCH|OPTIONAL|UNWIND|CREATE|MERGE|SET|REMOVE|DELETE|DETACH|RETURN|WITH|CALL)\b)",
    re.I,
)
_CARRY_WHERE = re.compile(
    r"\s*WITH\s+((?:[A-Za-z_][A-Za-z0-9_]*\s*,\s*)*[A-Za-z_][A-Za-z0-9_]*)\s+WHERE\b", re.I
)
_MODIFIERS = re.compile(r"\b(?:ORDER\s+BY|SKIP|LIMIT)\b", re.I)
_NAME = re.compile(r"`(?:[^`]|``)*`|(?<![\w.$])[A-Za-z_][A-Za-z0-9_]*")
_STRING = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")


def names_in(text: str) -> set[str]:
    """The names a clause's text holds outside its strings (a property key after ``.`` and a
    parameter after ``$`` are not names)."""
    return {
        m.group()[1:-1].replace("``", "`") if m.group().startswith("`") else m.group()
        for m in _NAME.finditer(_STRING.sub("''", text))
    }


def bound_value(value: Any, label_map: Any, graph: store.Graph) -> Bound:
    """What a value a read returned is bound to, for a rest to find it again."""
    from provisa.cypher.key_relationships import of_key_type
    from provisa.ephemeral.write import _identity
    from provisa.gql.assembler import Edge, Node

    if value is None:
        return None
    if isinstance(value, Edge):
        rel_id, rel_type = str(value.id), value.type
    elif isinstance(value, dict) and "type" in value and ("startNode" in value or "start" in value):
        rel_id, rel_type = str(value.get("identity", value.get("id"))), str(value["type"])
    elif isinstance(value, Node) or (
        isinstance(value, dict) and "label" in value and "properties" in value
    ):
        node_id, keys = _identity(value, label_map, graph)
        return ("n", node_id, keys)
    else:
        return ("v", value)
    if rel_id in graph.rel_ends and not of_key_type(label_map, rel_type):
        return ("r", rel_id, rel_type, None)
    if isinstance(value, Edge):
        start, end = value.start_node, value.end_node
    else:
        start, end = value["startNode"], value["endNode"]
    ends = (_identity(start, label_map, graph), _identity(end, label_map, graph))
    between = key_ends(label_map, rel_type, *ends)
    if rel_id in graph.rel_ends:
        return ("r", rel_id, rel_type, between)
    return ("m", between, rel_type)


def key_ends(
    label_map: Any,
    rel_type: str,
    start: tuple[str, tuple[str, ...]],
    end: tuple[str, tuple[str, ...]],
) -> tuple[str, str, str, str] | None:
    """What a foreign key's relationship between two rows (each its graph identity and the labels
    it is read by) is found again by: each end's label and identity. A key gives one between two
    rows; None for a junction's, which may hold several."""
    from provisa.cypher.key_relationships import by_key

    (start_id, (source, *_)), (end_id, (target, *_)) = start, end
    if not any(
        by_key(r) and (r.rel_type, r.source_label, r.target_label) == (rel_type, source, target)
        for r in label_map.relationships.values()
    ):
        return None
    return label_map.nodes[source].label, start_id, label_map.nodes[target].label, end_id


def _quoted(name: str) -> str:
    return (
        name
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
        else ("`" + name.replace("`", "``") + "`")
    )


def _links_of(rows: BoundRows, used: list[str]) -> dict[str, list[Link]]:
    """Each relationship of ``rows`` a foreign key relates the two tables of, one a row, by a name
    of its own: those the write made or matched (LINK), and any other the variables ``used`` name."""
    if not rows:
        return {}
    out = {n: [row[n] for row in rows if n in row] for n in rows[0] if n.startswith(LINK)}
    named = {held[0].rel for held in out.values()}
    for i, var in enumerate(used):
        bound = [row.get(var) for row in rows]
        if var in named or any(b is None or b[0] not in ("m", "r") for b in bound):
            continue
        held = []
        for b in bound:
            assert b is not None
            ends, rel_id = (b[1], None) if b[0] == "m" else (b[3], b[1])
            if ends is not None:
                held.append(Link(None, var, None, b[2], ends, rel_id))

        def end(at: int) -> str | None:
            """The node the rest names that is this end of it in every row."""
            for v in used:
                nodes = [row.get(v) for row in rows]
                if len(held) == len(rows) and all(
                    n is not None and n[:2] == ("n", k.ends[at])
                    for n, k in zip(nodes, held, strict=True)
                ):
                    return v
            return None

        out[f"{LINK}_{i}"] = [replace(k, start=end(1), end=end(3)) for k in held]
    return {
        name: held
        for name, held in out.items()
        if len(held) == len(rows) and len({(k.rel_type, k.ends[0], k.ends[2]) for k in held}) == 1
    }


def _links_read(links: dict[str, list[Link]], used: list[str]) -> tuple[dict[str, str], set[str]]:
    """The MATCH of each of ``links`` the rest finds its variables ``used`` again along, by the
    link's name, and the variables those find: one the rest names, or one whose two ends it
    names."""
    matches: dict[str, str] = {}
    linked: set[str] = set()
    for name, held in links.items():
        link = held[0]
        ends = [v for v in dict.fromkeys((link.start, link.end)) if v in used]
        if link.rel not in used and (len(ends) < 2 or linked.issuperset(ends)):
            continue
        source, _, target, _ = link.ends

        def node(var: str | None, label: str, other: str) -> str:
            if var in linked:
                return _quoted(var)
            return f"{_quoted(var if var in used else f'__{other}_{name}')}:{label}"

        start = node(link.start, source, "s")
        end = _quoted(link.end) if link.end and link.end == link.start else None
        end = end or node(link.end, target, "e")
        rel = _quoted(link.rel if link.rel in used else f"__r_{name}")
        where = f"{rel}.{REL_ID} = {ROW}.{name}r"
        kinds = {k.rel_id is None for k in held}
        if True in kinds:
            # The model's has no id: by its two rows, each condition of one end's columns.
            own = f"{rel}.{REL_ID} IS NULL"
            if len(kinds) > 1:
                own = f"coalesce({rel}.{REL_ID}, '') = {ROW}.{name}r"
            where = (
                f"{IDENTITY}({start.split(':')[0]}) = {ROW}.{name}s "
                f"AND {IDENTITY}({end.split(':')[0]}) = {ROW}.{name}e AND {own}"
            )
        matches[name] = f"MATCH ({start})-[{rel}:{_quoted(link.rel_type)}]->({end}) WHERE {where}"
        linked |= {v for v in (link.start, link.rel, link.end) if v in used}
    return matches, linked


def rest_read(
    split: Split, rows: BoundRows, graph: store.Graph
) -> tuple[str, list[dict[str, Any]]]:
    """The rest as one statement over the head's rows, and the rows it is given. A WITH that
    only carries variables on (``WITH a, b``) is what finding them again already is, and is
    dropped: a variable found again with no label is carried by no WITH (the compiler's)."""
    rest = split.rest
    scope = split.scope
    condition = None
    every = _CARRY_ALL.match(rest)
    if every is not None:
        rest = rest[every.end() :]
    carried_on = _CARRY.match(rest) or _CARRY_WHERE.match(rest)
    if carried_on is not None:
        names = {n.strip().strip("`") for n in carried_on.group(1).split(",")}
        after = rest[carried_on.end() :]
        if carried_on.re is _CARRY_WHERE:
            # WITH a WHERE <condition>: the condition is the rebinding's own, up to the next
            # clause, when the WITH orders and limits nothing.
            ends = [pos for pos in clause_starts(after) if pos > 0]
            text = after[: ends[0]] if ends else after
            if not ends or _MODIFIERS.search(_STRING.sub("''", text)):
                names = set()
            else:
                condition, after = text.strip(), after[ends[0] :]
        if names and names <= set(scope):
            rest = after
            scope = tuple(v for v in scope if v in names | names_in(condition or ""))
        else:
            condition = None
    used = [v for v in scope if v in names_in(rest) | names_in(condition or "")]
    matches: list[str] = []
    carried: list[str] = []  # WITH items
    found: list[str] = []  # the variables a MATCH finds again
    fields_of: dict[str, list[str]] = {}
    links = _links_of(rows, used)
    along, linked = _links_read(links, used)
    matches += along.values()
    found += [_quoted(v) for v in used if v in linked]
    for var in used:
        if var in linked:
            continue
        held = [row.get(var) for row in rows]
        kinds = {b[0] for b in held if b is not None}
        name = _quoted(var)
        field = f"{ROW}.{_quoted(var)}"
        if not kinds:
            carried.append(f"null AS {name}")
            fields_of[var] = []
            continue
        if None in held:
            raise CypherParseError(
                f"A read after a write finds {var} again in every row the write gave: it is "
                f"null in some and not in others"
            )
        if kinds == {"m", "r"}:
            # One type's, some rows' the model's and the others' the session's: a key set in one
            # row and kept in another (REQ-665, amended 2026-12-29).
            kinds = {"m"}
        if len(kinds) > 1:
            raise CypherParseError(
                f"{var} is bound to values of more than one kind before the read"
            )
        [kind] = kinds
        if kind == "v":
            carried.append(f"{field} AS {name}")
            fields_of[var] = [var]
        elif kind == "m":
            between = {
                (b[1][0], b[1][2], b[2]) if b[1] else None
                for b in held
                if b is not None and b[0] == "m"
            }
            own = any(b is not None and b[0] == "r" for b in held)
            if None in between:
                raise CypherParseError(
                    f"{var} is a model relationship: a read after a write finds a session's "
                    f"relationship again, or a foreign key's, not a junction's; return it before "
                    f"the write"
                )
            if len(between) > 1:
                raise CypherParseError(
                    f"{var} is bound to relationships between several labels before the read"
                )
            [(source, target, rel_type)] = [b for b in between if b is not None]
            start, end = _quoted(f"__s_{var}"), _quoted(f"__e_{var}")
            where = (
                f"{IDENTITY}({start}) = {field} "
                f"AND {IDENTITY}({end}) = {ROW}.{_quoted(var + '__t')} "
                f"AND {name}.{REL_ID} IS NULL"
            )
            ends = (f"{start}:{source}", f"{end}:{target}")
            if own:
                # The session's may be between other tables than the model's.
                where = f"(({where}) OR {name}.{REL_ID} = {field})"
                ends = (start, end)
            matches.append(
                f"MATCH ({ends[0]})-[{name}:{_quoted(rel_type)}]->({ends[1]}) WHERE {where}"
            )
            found.append(name)
            fields_of[var] = [var, var + "__t"]
        elif kind == "r":
            types = {b[2] for b in held if b is not None}
            if len(types) > 1:
                raise CypherParseError(
                    f"{var} is bound to relationships of several types before the read"
                )
            [rel_type] = types
            matches.append(
                f"MATCH ()-[{name}:{_quoted(rel_type)}]->() WHERE {name}.{REL_ID} = {field}"
            )
            found.append(name)
            fields_of[var] = [var]
        else:
            ids = [b[1] for b in held if b is not None]
            ephemeral = [i for i in ids if i in graph.node_keys]
            firsts = {graph.node_keys[i][0] for i in ephemeral}
            if len(ephemeral) == len(ids) and len(firsts) == 1:
                [label] = firsts
                matches.append(
                    f"MATCH ({name}:{_quoted(label or UNLABELED)}) WHERE {NODE_KEY}({name}) = {field}"
                )
                fields_of[var] = [var]
            else:
                # Read with no label, a node's id is ``Label|key`` -- a session node's label
                # whichever of its own its row is read by.
                tail = f"{ROW}.{_quoted(var + '__e')}"
                if not ephemeral:
                    where = f"{IDENTITY}({name}) = {field}"
                elif len(ephemeral) == len(ids):
                    where = f"{IDENTITY}({name}) ENDS WITH {tail}"
                else:
                    where = f"({IDENTITY}({name}) = {field} OR {IDENTITY}({name}) ENDS WITH {tail})"
                matches.append(f"MATCH ({name}) WHERE {where}")
                fields_of[var] = [var, var + "__e"]
            found.append(name)
    params: list[dict[str, Any]] = []
    for i, row in enumerate(rows):
        out: dict[str, Any] = {"__live": True, "__at": i}
        for name in along:
            link = links[name][i]
            _, out[f"{name}s"], _, out[f"{name}e"] = link.ends
            out[f"{name}r"] = "" if link.rel_id is None else link.rel_id
        for var, names in fields_of.items():
            if not names:
                continue  # null in every row: carried as null, never found again
            b = row[var]
            assert b is not None
            if b[0] == "v":
                out[var] = b[1]
            elif b[0] == "r":
                out[var] = b[1]
                out.update({n: "" for n in names if n != var})  # no model relationship's end
            elif b[0] == "m":
                _, out[var], _, out[var + "__t"] = b[1]
            elif len(names) == 1:
                out[var] = b[1]
            else:
                ephemeral = b[1] in graph.node_keys
                out[var] = "" if ephemeral else b[1]
                out[var + "__e"] = f"|{b[1]}" if ephemeral else None
                out[var + "__of"] = "" if ephemeral else b[2][0]
        params.append(out)
    lead = [f"UNWIND ${PARAM} AS {ROW}"]
    if not params:
        # No row: one that is no row, which no node or relationship is found again by.
        params.append(
            {
                "__live": False,
                "__at": 0,
                **{n: None if n.endswith("__e") else "" for ns in fields_of.values() for n in ns},
            }
        )
        if not matches:
            lead.append(f"WITH {ROW} WHERE {ROW}.__live")
    if condition is not None and not matches and not carried:
        lead.append(f"WITH {ROW} WHERE {condition}")
    elif condition is not None and not carried:
        matches[-1] += f" AND ({condition})"
    lead += matches
    if carried:
        lead.append("WITH " + ", ".join([*found, *carried]))
        if condition is not None:
            lead[-1] += f" WHERE {condition}"
    return " ".join([*lead, rest.strip()]), params


_FOUND = re.compile(
    rf"MATCH \((?P<name>[A-Za-z_][A-Za-z0-9_]*)\) WHERE {re.escape(IDENTITY)}\((?P=name)\) = "
    rf"{ROW}\.(?P=name)(?: |\Z)"
)


def found_again(prefix: str, params: dict[str, Any]) -> dict[str, tuple[str, str]] | None:
    """Where ``prefix`` is only the finding again of model rows, each by its own identity
    (:func:`rest_read`): each variable's table (type name) and the read that finds it, which
    answers the place of the row it is of as ``_at``. None for any other clauses, or a variable
    whose rows are of several tables."""
    from provisa.ephemeral.write import bound_as

    unwind = f"UNWIND ${PARAM} AS {ROW} "
    if not prefix.startswith(unwind) or not isinstance(params.get(PARAM), Found):
        return None  # a client's own statement, whatever it names its parameter, is no rest
    out: dict[str, tuple[str, str]] = {}
    at = len(unwind)
    while at < len(prefix):
        found = _FOUND.match(prefix, at)
        if found is None:
            return None
        at, var = found.end(), found["name"]
        tables = {row[f"{var}__of"] for row in params[PARAM] if row["__live"]}
        if len(tables) != 1:
            return None
        text = f"{unwind}{found.group().strip()} RETURN {ROW}.__at AS _at, {var} AS {bound_as(var)}"
        out[var] = (tables.pop(), text)
    return out


def _columns(statement: str) -> list[str]:
    """The columns a statement answers with, as its RETURN names them."""
    from provisa.cypher.parser import parse_cypher_statement

    ast = parse_cypher_statement(statement)
    if ast.return_clause is None:
        return []
    return [item.alias or item.name for item in ast.return_clause.items]


def _without_rel_ids(value: Any) -> Any:
    """``value`` with a session relationship's id property (REL_ID) taken out."""
    from provisa.gql.assembler import Edge, Path

    if isinstance(value, Edge):
        value.properties.pop(REL_ID, None)
    elif isinstance(value, Path):
        for edge in value.edges:
            edge.properties.pop(REL_ID, None)
    elif isinstance(value, dict):
        props = value.get("properties")
        if isinstance(props, dict):
            props.pop(REL_ID, None)
        for v in value.values():
            if isinstance(v, (dict, list)):
                _without_rel_ids(v)
    elif isinstance(value, list):
        for v in value:
            _without_rel_ids(v)
    return value


#: Does a statement's head and gives back what it wrote and each row's bindings of ``keep``.
Head = Callable[[str, tuple[str, ...]], Awaitable[tuple[Any, BoundRows] | None]]
Again = Callable[[str, dict[str, Any]], Awaitable[Any]]


def rel_ids_read(session: Any) -> bool:
    """Whether a session relationship's id is read as a property (REL_ID) now: only while a
    rest finds its relationships again."""
    return bool(session.extensions.get(_FLAG))


async def write_then_read(
    statement: str,
    params: dict[str, Any],
    session: Any,
    head: Callable[[Split], Awaitable[tuple[Any, BoundRows] | None]],
    again: Again,
    run_read: Callable[[str, dict[str, Any]], Awaitable[list[dict[str, Any]]]],
    run_write: Callable[[str, dict[str, Any]], Awaitable[None]],
    judged: Callable[[], bool],
) -> Answered | None:
    """Do ``statement`` when a write in it is followed by more: the head by ``head``, the rest
    over its rows through ``again`` (the seam: a later write), else ``run_read``. None when no
    write is followed by more, or the head is the governed path's. ``judged``: whether the
    statement was judged whole before the head's first write (judge.Judge)."""
    from provisa.cypher.parser import has_write_clause

    split = split_of(statement)
    if split is None:
        return None
    done = await head(split)
    if done is None:
        return None
    made, rows = done
    tail, bound = rest_read(split, rows, store.graph(session))
    values = {**params, PARAM: Found(bound, given_by(split.leading, params), judged())}
    held = session.extensions.get(_FLAG)
    session.extensions[_FLAG] = True
    try:
        later = await again(tail, values)
        if later is None and has_write_clause(tail):
            await run_write(tail, values)
            answer = Answered([], [], {})
        elif later is None:
            answer_rows = await run_read(tail, values)
            columns = list(answer_rows[0]) if answer_rows else _columns(tail)
            answer = Answered(columns, [_without_rel_ids(r) for r in answer_rows], {})
        elif isinstance(later, Answered):
            answer = Answered(
                later.columns, [_without_rel_ids(r) for r in later.rows], later.counters
            )
        else:
            answer = Answered([], [], counters(later))
    finally:
        if held is None:
            session.extensions.pop(_FLAG, None)
    return Answered(answer.columns, answer.rows, _summed(counters(made), answer.counters))
