# Copyright (c) 2026 Kenneth Stott
# Canary: e3ec1c4a-8515-4fb1-b866-57295b6c52a8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The functions a Cypher read is lowered to as the federation engine names them
(gql/expr_visitor): a map literal is MAP(keys, values), a list element element_at, a list
comprehension filter / transform, a quantifier any_match / all_match / none_match, reduce and a
slice. A source's own SQL computes them only where its dialect is the engine's, so a statement a
source would otherwise answer directly is answered by the engine -- as a similarity search is
(REQ-423) -- naming the function and the source (REQ-345)."""

from __future__ import annotations

import re

import sqlglot.expressions as exp

#: The source dialects whose own SQL computes every one of them: the engines' own.
COMPUTED_BY = frozenset({"trino", "presto", "athena"})

_TYPED: dict[type, str] = {
    exp.Map: "MAP",
    exp.ArrayFilter: "filter",
    exp.Transform: "transform",
    exp.Reduce: "reduce",
}
_NAMED = frozenset(
    {
        "element_at",
        "any_match",
        "all_match",
        "none_match",
        "slice",
        "filter",
        "transform",
        "reduce",
        "sequence",  # Cypher's range(start, end[, step])
        "json_size",  # size() of an item of a list of several types (expr_visitor)
        "json_order_key",  # its place in openCypher's order (expr_visitor)
        "json_list_compare",  # two JSON lists compared element by element (expr_visitor)
        "json_items",  # the items of a property held as JSON, an UNWIND's (translator)
        "json_kind",  # its kind: string, number, boolean, list, map or null (expr_visitor)
        "is_nan",  # a float comparison's NaN guard (expr_visitor)
        "range_step",  # a range's computed step, refused at 0 (expr_visitor)
        "type_refused",  # a value of a kind a function refuses: a TypeError (expr_visitor)
        "json_keys",  # keys() of a map the client gives (expr_visitor)
    }
)
#: A statement naming none of them is not parsed: the check is on every direct route.
_MENTIONED = re.compile(
    r"\b(map|element_at|filter|transform|any_match|all_match|none_match|reduce|slice|sequence"
    r"|json_size|json_order_key|json_kind|json_list_compare|json_items|is_nan|range_step|type_refused|json_keys)\s*\(",
    re.IGNORECASE,
)


def _written_for(node: exp.Expr, dialect: str) -> bool:
    """Whether ``node`` is a call ``dialect``'s own SQL is written with: json_items of the JSON text
    a client's maps are bound as (REQ-347), which PostgreSQL's is (transpile.postgres_list_functions),
    so a read of one PostgreSQL source over them is still sent to that source."""
    if dialect != "postgres" or not isinstance(node, exp.Anonymous) or len(node.expressions) != 1:
        return False
    (parsed,) = node.expressions
    if isinstance(parsed, exp.Anonymous) and parsed.name.upper() == "JSON_PARSE":
        parsed = parsed.expressions[0] if len(parsed.expressions) == 1 else None
    elif isinstance(parsed, exp.ParseJSON):
        parsed = parsed.this
    else:
        return False
    return node.name.lower() == "json_items" and isinstance(
        parsed, (exp.Parameter, exp.Placeholder)
    )


def uncomputable(said: str, tree: exp.Expr, dialect: str) -> str | None:
    """The first engine function the statement ``tree`` (``said`` its PostgreSQL-dialect text)
    calls that a source of ``dialect`` does not compute, or None. A lambda, which only those
    functions take, counts."""
    if dialect in COMPUTED_BY or not _MENTIONED.search(
        said
    ):  # REQ-913: walk-test, decides the walk
        return None
    for node in tree.walk():
        typed = _TYPED.get(type(node))
        if typed is not None:
            return typed
        if (
            isinstance(node, exp.Anonymous)
            and node.name.lower() in _NAMED
            and not _written_for(node, dialect)
        ):
            return node.name.lower()
        if isinstance(node, exp.Lambda):
            return "a lambda"
    return None
