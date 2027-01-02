# Copyright (c) 2026 Kenneth Stott
# Canary: f0c16aa9-3937-4bd6-9bf1-a9b79300dc3c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Shared types for the Cypher→SQL translator: the graph-variable kind enum and
translator exceptions. Leaf module imported by translator and its mixins to
break the mixin↔translator import cycle."""

from __future__ import annotations

import difflib
from enum import Enum
from typing import Any, TypedDict

from provisa.core.domain_policy import trusted_mark


class GraphVarKind(str, Enum):
    NODE = "NODE"
    EDGE = "EDGE"
    PATH = "PATH"
    PASSTHROUGH = "PASSTHROUGH"  # pre-built JSON from rel/node union subquery
    # A column of a UNION that is a path in one part and another kind in another: what each value
    # is, its JSON says.
    ELEMENT = "ELEMENT"
    MAP = "MAP"  # a map property: a declared object column, returned as a map (REQ-1991)
    # A list literal of values of several types ([1, 'a', true]): each value JSON-encoded, so the
    # list is one engine type; the answer decodes them. REQ-345: a list of map literals likewise,
    # each map its JSON.
    JSON_LIST = "JSON_LIST"
    # One value read from such a list ([1, 'a'][0]): its JSON; the answer decodes it. REQ-345: a
    # map literal returned, answered as its JSON (translator._answer_maps).
    JSON_VALUE = "JSON_VALUE"
    DURATION = "DURATION"  # REQ-2173: a duration's [months, days, microseconds]
    DURATION_LIST = "DURATION_LIST"  # REQ-2173: each item's [months, days, microseconds]
    ZONED = "ZONED"  # REQ-2173: a date time's [microseconds since the epoch, the zone it names]
    POINT = "POINT"  # a point's [srid, x, y(, z)] (spatial.py)
    # REQ-2135: 1 when a path bounded by the depth limit was cut there; the transport takes the
    # column off the rows and reports it beside them.
    CUT = "CUT"
    # REQ-2135: an RDF term, one JSON value (provisa.gql.terms); a subject's IRI is built from it
    # outside SQL (provisa.gql.iri).
    TERM = "TERM"
    # properties(n) or properties(r): its JSON object; the answer is the map of the properties
    # it holds set (a null property is no property, openCypher).
    PROPERTIES = "PROPERTIES"


# The column a statement carries when one of its paths is bounded by the depth limit.
CUT_COLUMN = "__cut"


#: Meta key on a lowered variable whose property the Cypher statement writes itself
#: (expr_ast.Property.written).
WRITTEN = "provisa_written"

#: Meta key on a UNION part's query: the kinds of its own graph variables. One column may be a node
#: in one part and a relationship in another, each built as what it is there (graph_rewriter).
PART_KINDS = "provisa_part_kinds"


class PathDepthExceeded(RuntimeError):
    """REQ-348: a Cypher variable-length walk reached the maximum depth (graph.depth_limit) and
    could still go on. The statement fails by name rather than answer with the walk cut short."""

    code = "cypher.path_depth_exceeded"

    def __init__(self, limit: int) -> None:
        super().__init__(f"variable-length path exceeded the maximum depth {limit}")
        self.params = {"limit": limit}


# REQ-2168: the table function a composed ``CALL ns.name(args) YIELD …`` is translated to, its
# arguments the Cypher name, the yields and the call's argument values (each as JSON). The Cypher
# surface resolves the name through the role's Cypher command bindings and puts the command's rows
# in its place before the statement is governed.
CALL_MARKER = "__provisa_command_call"

#: REQ-2448: a call given nodes the statement matched has a fourth argument, where each stands in
#: its argument values, and its rows a column of this name and the node's place among them: the
#: graph identity of the node they are for, which the statement joins them by.
CALL_NODE = "__call_node"


class GivenNode(TypedDict):
    """A node the statement matched, as a call's argument: where it stands in the argument values
    (the keys and positions that lead to it), and whether it is a list of nodes, whose column is
    then their JSON."""

    at: list[Any]
    listed: bool


#: REQ-2448: the function answering the node an integer id is. The Cypher surface puts the nodes,
#: read as the role, in its place before the statement is governed.
AS_NODE = "gds.util.asNode"
#: Its list form: the nodes a list of ids is, those that are nodes, in the list's order.
AS_NODES = "gds.util.asNodes"
#: The same with null in the place of an id that is no node: what ``[i IN ids |
#: gds.util.asNode(i).name]`` reads its items from. No function of Cypher's.
AS_NODE_ITEMS = "provisa.asNodeItems"

#: ``id(n)`` in a translated statement (REQ-394): the number of the node whose graph identity
#: (``Label|key``) is its argument. The numbers are the control plane's (``node_ids``), so it is
#: put in place before the statement is governed (``graph_analytics.node_numbers``).
NODE_NUMBER = "__provisa_node_number"

#: The meta key by which a translated write whose WHERE reads a list carries the identity of the
#: rows it writes (``cypher.write_translator``): its engine reads no lambda, so
#: ``graph_analytics.node_numbers.put_in_write`` reads the rows that WHERE is true of as the role,
#: and the write is of those by their keys.
ROW_IDENTITY = trusted_mark("provisa_row_identity")  # REQ-039: keyed

#: A node's graph identity as text, which the statements the graph session's own writes make find
#: a node again by (``ephemeral.then``). No function of Cypher's.
NODE_IDENTITY = "provisa.nodeIdentity"

#: The key column of a node read by one label, which those statements join a session's own node by:
#: its id in the session. No function of Cypher's.
NODE_KEY = "provisa.nodeKey"

#: The functions that name a node by its id, lowercased.
NODE_ID_FUNCTIONS = frozenset({"id", "elementid", NODE_IDENTITY.lower(), NODE_KEY.lower()})


class CypherTranslateError(Exception):
    pass


class CypherMistake(CypherTranslateError):
    """REQ-778: a mistake in the user's statement, refused at translation in the user's own terms
    -- the clause or expression, what is wrong, and the fix -- before any engine runs it. ``code``
    and ``params`` let a client word it in the reader's language (serverErrors catalog)."""

    def __init__(self, code: str, message: str, **params: Any) -> None:
        self.code = code
        self.params = params
        super().__init__(message)


class UnregisteredRelationshipType(CypherMistake):
    """A Cypher statement names a relationship type the model does not register (REQ-603): a
    traversal exists only along a registered relationship, so the statement is refused -- on
    every surface that carries Cypher, since every one of them translates it here. Naming a type
    that does not exist is the user's mistake (REQ-778): the message offers the registered types
    nearest the first one named, as the nearest, not as every one there is."""

    def __init__(self, types: list[str], registered: set[str]) -> None:
        self.types = types
        named = ", ".join(f":{t}" for t in types)
        if not registered:
            super().__init__(
                "cypher.no_relationship_types",
                f"There is no relationship type {named}: this role can traverse no relationship.",
                types=named,
            )
            return
        near = ", ".join(
            f":{t}"
            for t in difflib.get_close_matches(types[0], sorted(registered), n=3, cutoff=0.0)
        )
        super().__init__(
            "cypher.unknown_relationship_type",
            f"There is no relationship type {named}. Nearest registered types: {near}.",
            types=named,
            suggestions=near,
        )


class CypherCrossSourceError(CypherTranslateError):
    """Raised when a Cypher query spans multiple incompatible data sources."""

    pass


#: The column a domain union's arm carries a node returned bare in: one JSON value, its id, its
#: label and its own type's properties (each as text, as a property column is).
NODE_COLUMN = "__node"


def of_union_row(name: str) -> bool:
    """Whether ``name`` is a column a union of labels has beside its nodes' properties (its nodes'
    identities, labels, values and keys), however an engine reads a name's case: no property a
    statement reads is one."""
    name = name.lower()
    return name in ("__id", "__label", NODE_COLUMN) or name.startswith("__key")


#: The identity kind of a node of a union of labels' rows (ExprContext.resolve_graph_identity):
#: compared with another node by its graph identity, whatever table each is read from.
UNION_NODE = ("node", "__union__")


def map_key_column(alias: str, place: int) -> str:
    """The column a WITH carries a map literal's key in: by the key's place in the map (#287)."""
    return f"{alias}.#{place}"
