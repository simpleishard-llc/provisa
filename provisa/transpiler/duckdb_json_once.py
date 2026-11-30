# Copyright (c) 2026 Kenneth Stott
# Canary: 2dfe34e2-06ff-43d7-9a1c-6b0747ef2974
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A JSON object nested in a JSON object, on DuckDB, written once: the whole tree a STRUCT, and
the outermost object alone a to_json of it.

DuckDB's JSON writer holds, for each JSON call in a statement, room for six times what the call
writes, for every row of a chunk, until the statement ends. A json_object nested in another is
written as text, then read and written again by the one around it: each level holds its whole
subtree once more. A graph element is built that way (a relationship holds its two nodes, each its
properties), and a statement returning a few of them held more than a demo sandbox's 256 MiB
(REQ-2006). As a STRUCT the inner levels are values the outer to_json writes; the text is the same,
written by the same writer: each member's value is the one json_object would have written."""

# Requirements: REQ-349, REQ-2006

from __future__ import annotations

import sqlglot.expressions as exp


def _pairs(node: exp.Expr) -> list[tuple[exp.Expr, exp.Expr]] | None:
    """A JSON object's (key, value) members, or None when ``node`` is no JSON object a STRUCT
    holds alike: one with an option (ABSENT ON NULL, a RETURNING type), or none."""
    if isinstance(node, exp.JSONObject):
        if any(
            node.args.get(o) for o in ("null_handling", "unique_keys", "return_type", "encoding")
        ):
            return None
        if not all(isinstance(kv, exp.JSONKeyValue) for kv in node.expressions):
            return None
        return [(kv.this, kv.expression) for kv in node.expressions]
    if isinstance(node, exp.Anonymous) and node.name.lower() == "json_object":
        args = node.expressions
        if len(args) % 2:
            return None
        return [(args[i], args[i + 1]) for i in range(0, len(args), 2)]
    return None


def _names(node: exp.Expr) -> list[str] | None:
    """A JSON object's member names, as a STRUCT holds them alike; None when ``node`` has no
    members or a key a STRUCT cannot hold as json_object does: one not a constant string, the
    empty name, or two names DuckDB's STRUCT holds as one (its names ignore case)."""
    pairs = _pairs(node)
    if not pairs:
        return None
    names = [k.name for k, _ in pairs if isinstance(k, exp.Literal) and k.is_string]
    if len(names) != len(pairs) or "" in names:
        return None
    if len({n.lower() for n in names}) != len(names):
        return None
    return names


def _as_struct(node: exp.Expr, names: list[str]) -> exp.Struct:
    """``node``, a JSON object of member ``names``, as the STRUCT to_json writes as its text."""
    pairs = _pairs(node) or []
    return exp.Struct(
        expressions=[
            exp.PropertyEQ(this=exp.to_identifier(name, quoted=True), expression=_member(value))
            for name, (_, value) in zip(names, pairs)
        ]
    )


def _member(value: exp.Expr) -> exp.Expr:
    """A member's value: a JSON object in place as its STRUCT, anything else as it was, the
    outermost JSON objects within it written once each."""
    names = _names(value)
    if names is not None:
        return _as_struct(value, names)
    return value.transform(_written_once, copy=False)


def _written_once(node: exp.Expr) -> exp.Expr:
    """``node`` as to_json of its STRUCT where it holds a JSON object as a member: a flat object
    is written once already, and stays json_object."""
    names = _names(node)
    if names is None or not any(_names(value) is not None for _, value in _pairs(node) or []):
        return node
    return exp.Anonymous(this="to_json", expressions=[_as_struct(node, names)])


def json_written_once(tree: exp.Expr) -> exp.Expr:
    """``tree`` (DuckDB's) with each outermost JSON object to_json of its STRUCT, every object
    nested in it in place as a STRUCT of its own. A member's value is already the JSON value its
    object writes (pg_forms_json.json_member), so the text is json_object's, key for key."""
    return tree.transform(_written_once, copy=False)
