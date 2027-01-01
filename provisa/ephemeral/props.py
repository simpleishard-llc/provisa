# Copyright (c) 2026 Kenneth Stott
# Canary: b3f8b1a6-c0db-4298-b4b6-13ffd20e0f9e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SET and REMOVE of a property of the session's own nodes and relationships (REQ-2176).

``[MATCH ... | UNWIND ... | WITH ...] SET a.p = <expr>[, b = <map>, c += <map> ...]`` (or ``REMOVE
a.p, ...``) reads the objects it names and each value through the surface's own governed read, as
the session's role, then writes each value into the object's row of its anchor (or its type's
property table). ``SET v.p = e`` writes one property; ``SET v = e`` makes the object's properties
exactly the map ``e`` (a map, or a node's or relationship's properties), clearing every other;
``SET v += e`` writes each of the map's, keeping the rest. A null value clears the property;
REMOVE n.p clears it, exactly as SET n.p = null does, as Neo4j defines it; a null object (an
OPTIONAL MATCH's) is passed over. A map, or a list holding one, is no property value and is
refused by name, as Cypher refuses it.

On a model node, a property its table declares is a governed column: a SET of one is the governed
path's, unchanged, and a REMOVE of one is refused by name, as it is there. Any other property is
the session's (REQ-2448): held in the session beside the node (store.props_table), read back by
every statement of the session, never written to the source, and gone when the session ends. A
SET of both splits, as a CREATE of both does: each node's governed columns are written by its key
on the governed path, the rest is the session's. So is a SET of governed columns alone that reads
a property the session holds, which the governed path, writing at the source, does not see.
"""

# Requirements: REQ-2176, REQ-2448

from __future__ import annotations


from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from provisa.compiler.temp_tables import TempSession
from provisa.cypher import counters
from provisa.cypher.parser import CypherParseError
from provisa.ephemeral import read as session_read
from provisa.ephemeral import store
from provisa.ephemeral.write import Read, Write, bound_as

if TYPE_CHECKING:
    from provisa.ephemeral.judge import Judge


@dataclass(frozen=True)
class PropItem:
    """One item of a property SET or REMOVE: its variable, the property it writes (None for the
    whole map, ``v = e`` or ``v += e``), its value's expression as written (None for REMOVE), and
    whether a map is added to the properties held (``+=``) rather than replacing them."""

    variable: str
    property: str | None
    value: str | None
    merge: bool = False


@dataclass(frozen=True)
class PropClause:
    """A statement's leading clauses, its verb (SET or REMOVE), and its items."""

    prefix: str
    verb: str
    items: tuple[PropItem, ...]


@dataclass(frozen=True)
class Propertied:
    """What a property SET or REMOVE did, for its answer's counters."""

    properties_set: int


def prop_items(items: list[Any]) -> tuple[PropItem, ...] | None:
    """The IR's SET or REMOVE items as property items, or None when one of them is a label's."""
    out: list[PropItem] = []
    for item in items:
        if getattr(item, "labels", None):
            return None
        value = getattr(item, "value_text", None)
        if item.property is None and value is None:
            return None
        out.append(PropItem(item.variable, item.property, value, getattr(item, "merge", False)))
    return tuple(out)


def prop_clause(statement: str) -> PropClause | None:
    """The statement's property SET or REMOVE, or None when it is anything else: only one SET
    or REMOVE of property items alone, ending the statement, is one."""
    from provisa.cypher.parser import parse_cypher_statement, has_write_clause
    from provisa.gql.ir import RemoveClause, SetClause

    if not has_write_clause(statement):
        return None
    ast = parse_cypher_statement(statement)
    writes = ast.writes
    if len(writes) != 1 or ast.return_clause is not None or ast.pipeline[-1] is not writes[0]:
        return None
    [clause] = writes
    if not isinstance(clause, (SetClause, RemoveClause)):
        return None
    items = prop_items(clause.items)
    if items is None:
        return None
    verb = "SET" if isinstance(clause, SetClause) else "REMOVE"
    return PropClause(statement[: clause.start].strip(), verb, items)


def _names_unknown_label(statement: str, label_map: Any) -> bool:
    """Whether the statement's leading clauses match a label neither the model nor the session
    has: its read refuses it by name (REQ-778), as a read of it and a label SET of it are, rather
    than the governed path taking a form it does not write."""
    from provisa.cypher.parser import parse_cypher_statement
    from provisa.ephemeral.classify import resolve
    from provisa.gql.ir import MatchStep

    for step in parse_cypher_statement(statement).pipeline:
        if not isinstance(step, MatchStep):
            continue
        for m in step.matches:
            for node in getattr(m.pattern, "nodes", []):
                if node.labels and resolve(list(node.labels), label_map).free:
                    return True
    return False


def _governed_property(nm: Any, prop: str) -> bool:
    """Whether ``prop`` names a governed column of the model node ``nm``: one its label publishes,
    by its property, published or physical name in any case (an engine's column names have none),
    its key's built-in name, or a parameter its table is read by."""
    from provisa.gql.select_builder import NODE_KEY_PROPERTY

    names = {*nm.properties, *nm.properties.values(), *nm.physical_properties.values()}
    return (
        prop.lower() in {name.lower() for name in names}
        or prop == NODE_KEY_PROPERTY
        or nm.written_parameter(prop) is not None
    )


def _governed_item(nm: Any, item: PropItem, value: Any) -> bool:
    """Whether ``item`` (its value ``value``) writes a governed column of the model node ``nm``:
    a named one, one a map added to it holds, or every one, which ``v = <map>`` replaces."""
    if item.property is not None:
        return _governed_property(nm, item.property)
    if not item.merge:
        return True
    given = {} if value is None else _as_map(value, item.variable)
    return any(_governed_property(nm, prop) for prop in given)


def _governed_alone(clause: PropClause, label_map: Any) -> bool:
    """Whether the clause, in a session holding nothing, is the governed path's as written: every
    item writes a relationship (the model's: the session has none), or a governed column of the
    one model node its variable's labels name."""
    from provisa.cypher.parser import parse_cypher_statement
    from provisa.ephemeral.classify import resolve
    from provisa.gql.ir import MatchStep

    labels: dict[str, list[str]] = {}
    rels: set[str] = set()
    if clause.prefix:
        for step in parse_cypher_statement(f"{clause.prefix} RETURN 1 AS _one").pipeline:
            if not isinstance(step, MatchStep):
                continue
            for m in step.matches:
                for node in getattr(m.pattern, "nodes", []):
                    if node.variable and node.labels:
                        labels[node.variable] = list(node.labels)
                rels.update(r.variable for r in getattr(m.pattern, "rels", []) if r.variable)
    for item in clause.items:
        if item.variable in rels:
            continue
        if item.variable not in labels:
            return False
        models = resolve(labels[item.variable], label_map).models
        if len(models) != 1:
            return False
        nm = label_map.nodes[models[0]]
        if item.property is None:
            if item.merge:
                return False
        elif not _governed_property(nm, item.property):
            return False
    return True


def _reads_held(clause: PropClause, session: TempSession) -> bool:
    """Whether the clause's leading clauses or its values name a property the session holds of
    model nodes: the source has no such column, so the governed path would read it null."""
    from provisa.ephemeral.then import names_in

    held = {
        name
        for type_name in store.graph(session).model_props
        for table in [session.tables.get(store.props_table(type_name))]
        if table is not None
        for name, _ in table.columns
        if name != store.NODE_ID
    }
    # A dot parted from its property is a space to names_in, which passes over ``n.p`` alone.
    text = " ".join([clause.prefix, *(item.value for item in clause.items if item.value)])
    return bool(held & names_in(text.replace(".", " ")))


async def _write_governed(
    rows: dict[tuple[str, str], tuple[Any, dict[str, Any]]], governed_write: Write
) -> None:
    """Write each model node's governed columns (``rows``: (type name, graph identity) -> its
    mapping and properties as read, and property -> value) on the governed path, by its key."""
    from provisa.ephemeral.merge import _name
    from provisa.ephemeral.write import _model_identity

    writes: list[tuple[str, dict[str, Any]]] = []
    for (_, identity), ((nm, props), values) in sorted(rows.items(), key=lambda r: r[0]):
        key = [nm.property_of(c) for c in (nm.key_columns or (nm.id_column,))]
        if any(props.get(k) is None for k in key) or _model_identity(nm, props) != identity:
            raise CypherParseError(f"A SET of a {nm.label} reads it with its key, {', '.join(key)}")
        matched = ", ".join(f"{_name(k)}: $k{i}" for i, k in enumerate(key))
        items = ", ".join(f"n.{_name(p)} = $v{i}" for i, p in enumerate(values))
        bound = {f"k{i}": props[k] for i, k in enumerate(key)}
        bound |= {f"v{i}": v for i, v in enumerate(values.values())}
        writes.append((f"MATCH (n:{nm.label} {{{matched}}}) SET {items}", bound))
    for statement, bound in writes:
        await governed_write(statement, bound)


def _held_properties(value: Any) -> dict[str, Any]:
    """The properties a node or relationship a read returned holds now (its built-in ``_id`` and
    a relationship's read id aside)."""
    from provisa.ephemeral.then import REL_ID
    from provisa.gql.assembler import Edge, Node
    from provisa.gql.select_builder import NODE_KEY_PROPERTY

    if isinstance(value, (Node, Edge)):
        props = value.properties
    elif isinstance(value, dict) and isinstance(value.get("properties"), dict):
        props = value["properties"]
    else:
        return {}
    return {
        k: v for k, v in props.items() if k not in (NODE_KEY_PROPERTY, REL_ID) and v is not None
    }


def _as_map(value: Any, var: str) -> dict[str, Any]:
    """The map a ``SET v = e`` or ``SET v += e`` writes: a map itself, or a node's or
    relationship's properties."""
    from provisa.gql.assembler import Edge, Node

    if isinstance(value, (Node, Edge)) or (
        isinstance(value, dict) and "properties" in value and ("label" in value or "type" in value)
    ):
        return _held_properties(value)
    if isinstance(value, dict):
        return dict(value)
    raise CypherParseError(
        f"SET {var} = ... takes a map, a node or a relationship: "
        f"{type(value).__name__} is none of them"
    )


def _written_map(item: PropItem) -> list[tuple[str, str]] | None:
    """The entries of a map the item writes as a literal (``SET v += {k: e}``), each key with its
    expression as written; None for any other item. Each is read as a value of its own: read as
    one map, a date or a duration among them would be its text."""
    from provisa.ephemeral.pattern import create_of

    if item.property is not None or item.value is None or not item.value.startswith("{"):
        return None
    read = create_of(f"CREATE (_m {item.value})")
    assert read is not None, "a map literal is a node pattern's properties"
    return read.pattern.nodes[0].properties


def refuse_unstorable(prop: str, value: Any) -> None:
    """Refuse a property value Cypher does not store: a map, or a list holding a map or a list."""
    if isinstance(value, dict) or (
        isinstance(value, list) and any(isinstance(v, (dict, list)) for v in value)
    ):
        raise CypherParseError(
            f"{prop} cannot be set to {value!r}: a property's value is a number, a string, a "
            f"boolean, a temporal value, a point, or a list of one of them -- never a map, nor a "
            f"list holding a map or a list"
        )


async def write_props(
    statement: str,
    params: dict[str, Any],
    label_map: Any,
    session: TempSession,
    state: Any,
    read: Read,
    governed_write: Write,
    keep: tuple[str, ...] | None = None,
    judge: Judge | None = None,
) -> tuple[Propertied, list[dict[str, Any]]] | None:
    """Run ``statement`` when it is a property SET or REMOVE of the session's objects, or of
    properties the session holds of model nodes, or any after another write, and with ``keep`` (the variables a read after it
    names) give each row's bindings of them (then.Bound); None when it is anything else, or a SET
    of model nodes' governed columns alone (the governed path's). ``judge``: what judges the
    clauses after it before its first write."""
    from provisa.ephemeral.delete import _node_properties
    from provisa.ephemeral.then import bound_value, rel_ids_read

    clause = prop_clause(statement)
    if clause is None:
        return None
    # A SET after another write is over the rows that write gave, which only this reads: each
    # model node it writes a column of is then one governed SET, by its key.
    after_a_write = rel_ids_read(session)
    if (
        clause.verb == "SET"
        and not after_a_write
        and not session_read.involved(session)
        and not _names_unknown_label(statement, label_map)
        and _governed_alone(clause, label_map)
    ):
        return None  # no session object or property to write: the governed path's
    graph = store.graph(session)
    keep = keep or ()
    named = sorted({item.variable for item in clause.items})
    variables = sorted(set(named) | set(keep))
    returned = [f"{v} AS {bound_as(v)}" for v in variables]
    maps = {i: m for i, item in enumerate(clause.items) if (m := _written_map(item)) is not None}
    returned += [
        f"{item.value} AS _s{i}"
        for i, item in enumerate(clause.items)
        if item.value is not None and i not in maps
    ]
    returned += [f"{e} AS _s{i}_{j}" for i, m in maps.items() for j, (_, e) in enumerate(m)]
    answer = await read(f"{clause.prefix} RETURN {', '.join(returned)}".strip(), params)
    nodes: dict[str, dict[str, Any]] = {}
    rels: dict[str, dict[str, Any]] = {}
    held_of: dict[tuple[str, str], dict[str, Any]] = {}  # (type name, graph identity) -> values
    governed: dict[int, str] = {}  # each item writing a governed column -> its variable
    # Each model node given a governed column -> its mapping and properties, and the values.
    columns: dict[tuple[str, str], tuple[Any, dict[str, Any]]] = {}
    session_items: set[int] = set()
    written = 0
    for row in answer:
        objects = {var: bound_value(row[bound_as(var)], label_map, graph) for var in named}
        for i, item in enumerate(clause.items):
            var = item.variable
            held = objects[var]
            if held is None:
                continue  # a null object takes no property
            if i in maps:
                value = {k: row[f"_s{i}_{j}"] for j, (k, _) in enumerate(maps[i])}
            else:
                value = None if item.value is None else row[f"_s{i}"]
            if held[0] == "n" and held[1] in graph.node_keys:
                target = nodes.setdefault(held[1], {})
            elif held[0] == "r":
                target = rels.setdefault(held[1], {})
            elif held[0] == "n":
                [type_name] = held[2]
                nm = label_map.nodes[type_name]
                if _governed_item(nm, item, value):
                    governed[i] = var
                    if item.property is not None:
                        read_as = (nm, _node_properties(row[bound_as(var)]))
                        given_to = columns.setdefault((type_name, held[1]), (read_as, {}))
                        given_to[1][item.property] = value
                    continue
                target = held_of.setdefault((type_name, held[1]), {})
            else:
                raise CypherParseError(f"{var} is not a node or a relationship: no property is set")
            session_items.add(i)
            if item.property is not None:
                updates = {item.property: value}
            else:
                given = {} if value is None else _as_map(value, var)
                updates = dict(given)
                if not item.merge:
                    # SET v = e: every property e does not hold is cleared.
                    held_now = {**_held_properties(row[bound_as(var)]), **target}
                    updates = {k: None for k in held_now if k not in given} | updates
            for prop, v in updates.items():
                refuse_unstorable(prop, v)
            target.update(updates)
            written += len(updates)
    model = ", ".join(sorted(set(governed.values())))
    if governed and clause.verb == "REMOVE":
        raise CypherParseError(
            f"A REMOVE of a property is not written on a model node ({model}): "
            f"a property its table declares is a governed column, written only by SET"
        )
    by_name = all(clause.items[i].property is not None for i in governed)
    if (
        governed
        and not session_items
        and not (by_name and (after_a_write or _reads_held(clause, session)))
    ):
        return None
    bound_rows = [
        {var: bound_value(row[bound_as(var)], label_map, graph) for var in keep} for row in answer
    ]
    if governed:
        if nodes or rels or governed.keys() & session_items:
            raise CypherParseError(
                f"A SET writes {model} -- model nodes -- and the session's own "
                f"in one statement: write each in a statement of its own"
            )
        if not by_name:
            raise CypherParseError(
                f"A SET of a map writes governed columns of {model} beside the session's own "
                f"properties: name each governed column, n.key = value"
            )
        if judge is not None:
            await judge.rest(bound_rows)
        # The governed columns first: refused, nothing is written in the session.
        await _write_governed(columns, governed_write)
    if nodes or rels or held_of:
        await store.set_properties(state, session, nodes, rels, held_of)
    # Each property a SET writes or a REMOVE clears, as Neo4j's properties-set counts it.
    counters.count(properties_set=written)
    return Propertied(written), bound_rows
