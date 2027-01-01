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

import dataclasses
import re
from dataclasses import dataclass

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


def _given_items(node: exp.Expr) -> bool:
    """Whether ``node`` is json_items of the JSON text a client's maps are bound as (REQ-347)."""
    if not (
        isinstance(node, exp.Anonymous)
        and node.name.lower() == "json_items"
        and len(node.expressions) == 1
    ):
        return False
    (parsed,) = node.expressions
    if isinstance(parsed, exp.Anonymous) and parsed.name.upper() == "JSON_PARSE":
        held = parsed.expressions[0] if len(parsed.expressions) == 1 else None
    elif isinstance(parsed, exp.ParseJSON):
        held = parsed.this
    else:
        return False
    return isinstance(held, (exp.Parameter, exp.Placeholder))


@dataclass(frozen=True)
class _Scope:
    """What a column of a read over a client's maps names: ``items``, the columns their UNNEST
    names; ``ctes``, each WITH's columns -> their expressions; ``named``, the select's own."""

    items: frozenset[str]
    ctes: dict[str, dict[str, exp.Expr]]
    named: dict[str, exp.Expr]


def _json_typed(node: exp.Expr, scope: _Scope) -> bool:
    """Whether ``node`` is a json value: a key read as JSON, a cast to it, an item of a client's
    maps, or a column of one."""
    while isinstance(node, (exp.Paren, exp.Alias)):
        node = node.this
    if isinstance(node, exp.JSONExtract) or (
        isinstance(node, exp.Anonymous) and node.name.upper() == "JSON_EXTRACT"
    ):
        return True
    if isinstance(node, exp.Cast):
        return node.to.is_type(exp.DataType.Type.JSON)
    if isinstance(node, exp.Case):
        branches = [i.args.get("true") for i in node.args.get("ifs") or []]
        branches.append(node.args.get("default"))
        return any(b is not None and _json_typed(b, scope) for b in branches)
    if not isinstance(node, exp.Column):
        return False
    if node.name in scope.items:
        return True
    held = _columns_of(node, scope) if node.table else scope.named
    of = held.get(node.name)
    return of is not None and _json_typed(of, dataclasses.replace(scope, named={}))


def _columns_of(column: exp.Column, scope: _Scope) -> dict[str, exp.Expr]:
    """The columns of the relation ``column`` names -> their expressions: a derived table its own
    SELECT reads (a GROUP BY's rows, provisa.transpiler.distinct_rows) or a WITH."""
    select = column.find_ancestor(exp.Select)
    if select is not None:
        for source in (select.args.get("from_"), *(select.args.get("joins") or [])):
            read = source.this if source is not None else None
            if (
                isinstance(read, exp.Subquery)
                and read.alias == column.table
                and isinstance(read.this, exp.Select)
            ):
                return _named(read.this)
    return scope.ctes.get(column.table, {})


def _named(select: exp.Select) -> dict[str, exp.Expr]:
    return {e.alias: e.this for e in select.expressions if isinstance(e, exp.Alias)}


def _compared_json(tree: exp.Expr, scope: _Scope) -> bool:
    """Whether ``tree`` groups, deduplicates or orders by a json value."""
    for select in tree.find_all(exp.Select):
        local = dataclasses.replace(scope, named=_named(select))
        group = select.args.get("group")
        if group is not None and any(_json_typed(g, local) for g in group.expressions):
            return True
        order = select.args.get("order")
        if order is not None and any(_json_typed(o.this, local) for o in order.expressions):
            return True
        if select.args.get("distinct") is not None and any(
            _json_typed(e, local) for e in select.expressions
        ):
            return True
        for distinct in select.find_all(exp.Distinct):
            if distinct.parent is not select and any(
                _json_typed(e, local) for e in distinct.expressions
            ):
                return True
    return False


#: The aggregates PostgreSQL answers of integers as its numeric.
_NUMERIC_AGGREGATES: tuple[type, ...] = (
    exp.Sum,
    exp.Avg,
    exp.Stddev,
    exp.StddevPop,
    exp.StddevSamp,
    exp.Variance,
    exp.VariancePop,
    exp.PercentileCont,
    exp.PercentileDisc,
)


def _postgres_reads_given_maps(tree: exp.Expr) -> bool:
    """Whether ``tree`` is a read over a client's maps (REQ-347) a PostgreSQL source's own SQL
    answers (transpile.postgres_list_functions writes json_items and json_kind): it unwinds them,
    never groups, deduplicates or orders by a json value, which PostgreSQL's json has no equality
    or order for, and computes no sum or average, which PostgreSQL answers of integers as its
    numeric, no Cypher number."""
    unnested = [u for u in tree.find_all(exp.Unnest) if any(map(_given_items, u.expressions))]
    if not unnested or tree.find(*_NUMERIC_AGGREGATES) is not None:
        return False
    items = frozenset(
        c.name
        for u in unnested
        if isinstance(u.args.get("alias"), exp.TableAlias)
        for c in u.args["alias"].columns
    )
    ctes = {
        cte.alias: _named(cte.this)
        for cte in tree.find_all(exp.CTE)
        if isinstance(cte.this, exp.Select)
    }
    scope = _Scope(items, ctes, {})
    return not (
        _compared_json(tree, scope) or _unions_json(tree, scope) or _json_mixed(tree, scope)
    )


#: The functions a json value is read by: its key, its kind, its items.
_JSON_READERS = frozenset({"JSON_EXTRACT", "JSON_EXTRACT_SCALAR", "JSON_KIND", "JSON_ITEMS"})


def _json_core(node: exp.Expr, scope: _Scope) -> bool:
    """Whether ``node`` itself, no bracket or name around it, is a json value."""
    return not isinstance(node, (exp.Paren, exp.Alias)) and _json_typed(node, scope)


def _read_as_json(node: exp.Expr, scope: _Scope) -> bool:
    """Whether the json value ``node`` is where PostgreSQL takes one: answered as it is, read by
    a key or its kind, cast, tested for null, collected, or a branch of a choice of json values."""
    parent = node.parent
    while isinstance(parent, exp.Paren):
        node, parent = parent, parent.parent
    if isinstance(parent, exp.Alias):
        node, parent = parent, parent.parent
    if isinstance(parent, exp.Select):
        return node in parent.expressions
    if isinstance(parent, (exp.JSONExtract, exp.JSONExtractScalar, exp.Cast, exp.Is)):
        return node is parent.this
    if isinstance(parent, exp.ArrayAgg):
        return node is parent.this
    if isinstance(parent, exp.Anonymous) and parent.name.upper() in _JSON_READERS:
        return bool(parent.expressions) and node is parent.expressions[0]
    choice = parent.parent if isinstance(parent, exp.If) else parent
    if isinstance(choice, exp.Case) and node is not getattr(parent, "this", None):
        branches = [i.args.get("true") for i in choice.args.get("ifs") or []]
        branches.append(choice.args.get("default"))
        return all(b is None or isinstance(b, exp.Null) or _json_typed(b, scope) for b in branches)
    return False


def _json_mixed(tree: exp.Expr, scope: _Scope) -> bool:
    """Whether a json value of ``tree`` is used where PostgreSQL takes none: compared, listed,
    or beside a value of another type (coalesce(row.mix, 0), [row.mix, 5])."""
    for node in tree.walk():
        select = node.find_ancestor(exp.Select)
        local = scope if select is None else dataclasses.replace(scope, named=_named(select))
        if _json_core(node, local) and not _read_as_json(node, local):
            return True
    return False


def _unions_json(tree: exp.Expr, scope: _Scope) -> bool:
    """Whether a UNION of ``tree`` has a branch answering a json value: PostgreSQL unions json
    with no other type, and deduplicates it by no equality."""
    for union in tree.find_all(exp.Union):
        for side in (union.this, union.expression):
            if isinstance(side, exp.Select) and any(
                _json_typed(e, dataclasses.replace(scope, named=_named(side)))
                for e in side.expressions
            ):
                return True
    return False


def uncomputable(said: str, tree: exp.Expr, dialect: str) -> str | None:
    """The first engine function the statement ``tree`` (``said`` its PostgreSQL-dialect text)
    calls that a source of ``dialect`` does not compute, or None. A lambda, which only those
    functions take, counts."""
    if dialect in COMPUTED_BY or not _MENTIONED.search(
        said
    ):  # REQ-913: walk-test, decides the walk
        return None
    given = dialect == "postgres" and _postgres_reads_given_maps(tree)
    for node in tree.walk():
        typed = _TYPED.get(type(node))
        if typed is not None:
            return typed
        if isinstance(node, exp.Anonymous) and node.name.lower() in _NAMED:
            admitted = node.name.lower() == "json_kind" or _given_items(node)
            if not (given and admitted):
                return node.name.lower()
        if isinstance(node, exp.Lambda):
            return "a lambda"
    return None
