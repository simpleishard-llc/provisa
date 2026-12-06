# Copyright (c) 2026 Kenneth Stott
# Canary: 7f2c1e08-9a4d-4b6e-8c1f-2d3a6b5e9c74
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Predicate + projection pushdown translation for the airport service (REQ-1120).

The DuckDB airport extension delivers pushdown through the ``endpoints`` DoAction
``parameters`` map (verified against airport-go v0.2.1 flight/doaction_metadata.go):

  * ``column_ids``  — list[uint] of column indices into the table's FULL Arrow
    schema (the value ``2**64-1`` denotes the rowid pseudo-column, which the
    governed catalog does not advertise, so it is dropped).
  * ``json_filters`` — a JSON string holding DuckDB's serialized bound-expression
    tree: ``{"filters": [expr, ...], "column_binding_names_by_index": [name, ...]}``.
    The top-level ``filters`` are implicitly AND-ed. Expression shapes mirror
    airport-go filter/parse.go + filter/duckdb.go.

The server carries both, as DuckDB sent them, in the DoGet ticket (Provisa owns both ends).
DoGet translates them here into the scan statement: a tree whose projection is the requested
columns and whose WHERE is the filter, each DuckDB constant a ``$N`` parameter with its value
bound beside it (REQ-913: no value is written into the statement's text). The governed pipeline
then applies them at the SOURCE (they become part of the semantic statement that
``_govern_and_route`` compiles, its values bound), with RLS/masking layered on top — so the
source filters, not just the DuckDB client.

Translation is deliberately conservative: any expression this module cannot translate
is dropped from the pushed-down predicate (returns ``None`` for that branch). That
is safe because the airport protocol treats pushdown as a hint and DuckDB re-applies
the full predicate client-side; a dropped branch only forgoes an optimization, it
never changes results. An untranslatable branch is NEVER emitted as a partial/incorrect
predicate.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import sqlglot.expressions as exp

# airport-go: column_ids uses all-bits-set uint64 for the rowid pseudo-column.
_ROWID_SENTINEL = 2**64 - 1

_Build = Callable[[exp.Expr, exp.Expr], exp.Expr]

_COMPARE_OPS: dict[str, _Build] = {
    "COMPARE_EQUAL": lambda a, b: exp.EQ(this=a, expression=b),
    "COMPARE_NOTEQUAL": lambda a, b: exp.NEQ(this=a, expression=b),
    "COMPARE_LESSTHAN": lambda a, b: exp.LT(this=a, expression=b),
    "COMPARE_GREATERTHAN": lambda a, b: exp.GT(this=a, expression=b),
    "COMPARE_LESSTHANOREQUALTO": lambda a, b: exp.LTE(this=a, expression=b),
    "COMPARE_GREATERTHANOREQUALTO": lambda a, b: exp.GTE(this=a, expression=b),
    "COMPARE_DISTINCT_FROM": lambda a, b: exp.NullSafeNEQ(this=a, expression=b),
    "COMPARE_NOT_DISTINCT_FROM": lambda a, b: exp.NullSafeEQ(this=a, expression=b),
}

# DuckDB operator-function names → predicate (filter/duckdb.go encodeOperatorFunction).
_OP_FUNCS: dict[str, _Build] = {
    "~~": lambda a, b: exp.Like(this=a, expression=b),
    "!~~": lambda a, b: exp.Not(this=exp.Like(this=a, expression=b)),
    "~~*": lambda a, b: exp.ILike(this=a, expression=b),
    "!~~*": lambda a, b: exp.Not(this=exp.ILike(this=a, expression=b)),
}


class _Values:
    """The values of a scan statement's ``$N`` parameters, ``$1`` first."""

    def __init__(self) -> None:
        self.values: list[object] = []  # object-ok: a DuckDB constant's value

    def parameter(self, value: object) -> exp.Expr:  # object-ok: a DuckDB constant's value
        self.values.append(value)
        return exp.Parameter(this=exp.Literal.number(len(self.values)))


def resolve_projection(column_ids: list[Any] | None, full_columns: list[str]) -> list[str] | None:
    """Map airport ``column_ids`` (indices into the full schema) to column names.

    Returns the projected column names in request order, or ``None`` when no
    projection is requested (all columns). The rowid sentinel is dropped — the
    governed catalog exposes no rowid pseudo-column.
    """
    if not column_ids:
        return None
    out: list[str] = []
    for raw in column_ids:
        idx = int(raw)
        if idx == _ROWID_SENTINEL:
            continue
        if 0 <= idx < len(full_columns):
            out.append(full_columns[idx])
    # An empty projection (e.g. COUNT(*) selecting only rowid) still needs one column
    # for a valid SELECT; all columns are read rather than none.
    return out or None


def scan_statement(
    schema: str,
    table: str,
    columns: list[str] | None,
    json_filters: str | None,
    bindings: list[str],
) -> tuple[str, list[object]]:  # object-ok: the statement's bound values
    """The governed scan of ``schema.table`` with the pushed-down projection and filter
    (REQ-1120): its PostgreSQL text, written once from its tree, and the values of its ``$N``
    parameters (REQ-913). ``columns`` None reads every column; ``bindings`` resolves the filter's
    column references when DuckDB's payload omits ``column_binding_names_by_index``."""
    values = _Values()
    projection: list[exp.Expr] = (
        [exp.column(c, quoted=True) for c in columns] if columns else [exp.Star()]
    )
    tree = exp.select(*projection).from_(exp.table_(table, db=schema, quoted=True))
    predicate = translate_filters(json_filters, bindings, values)
    if predicate is not None:
        tree = tree.where(predicate)
    return tree.sql(dialect="postgres"), values.values


def translate_filters(
    json_filters: str | bytes | None, columns: list[str], values: _Values
) -> exp.Expr | None:
    """Translate DuckDB ``json_filters`` into a predicate tree, each constant a parameter whose
    value is put in ``values``.

    ``columns`` resolves column-ref binding indices when the payload omits
    ``column_binding_names_by_index``. Returns ``None`` when nothing translates.
    """
    if not json_filters:
        return None
    if isinstance(json_filters, bytes):
        json_filters = json_filters.decode("utf-8")
    try:
        payload = json.loads(json_filters)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    bindings = payload.get("column_binding_names_by_index") or columns
    filters = payload.get("filters")
    if not isinstance(filters, list):
        return None
    parts = [p for p in (_encode(expr, bindings, values) for expr in filters) if p is not None]
    if not parts:
        return None
    return exp.and_(*parts, wrap=True) if len(parts) > 1 else parts[0]


def _encode(expr: Any, bindings: list[str], values: _Values) -> exp.Expr | None:
    if not isinstance(expr, dict):
        return None
    cls = expr.get("expression_class")
    if cls == "BOUND_COMPARISON":
        return _encode_comparison(expr, bindings, values)
    if cls == "BOUND_CONJUNCTION":
        return _encode_conjunction(expr, bindings, values)
    if cls == "BOUND_CONSTANT":
        return _encode_constant(expr, values)
    if cls == "BOUND_COLUMN_REF":
        return _encode_column_ref(expr, bindings)
    if cls == "BOUND_OPERATOR":
        return _encode_operator(expr, bindings, values)
    if cls == "BOUND_BETWEEN":
        return _encode_between(expr, bindings, values)
    if cls == "BOUND_FUNCTION":
        return _encode_function(expr, bindings, values)
    return None  # unsupported → drop (DuckDB re-applies client-side)


def _encode_all(children: list[Any], bindings: list[str], values: _Values) -> list[exp.Expr] | None:
    """Every child translated, or None when any is not (its values are then left unused, which
    the statement never reads: a dropped branch's parameters are dropped with it)."""
    trial = _Values()
    trial.values = list(values.values)
    out: list[exp.Expr] = []
    for child in children:
        encoded = _encode(child, bindings, trial)
        if encoded is None:
            return None
        out.append(encoded)
    values.values[:] = trial.values
    return out


def _encode_comparison(expr: dict, bindings: list[str], values: _Values) -> exp.Expr | None:
    build = _COMPARE_OPS.get(expr.get("type", ""))
    if build is None:
        return None
    sides = _encode_all([expr.get("left"), expr.get("right")], bindings, values)
    if sides is None:
        return None
    return build(sides[0], sides[1])


def _encode_conjunction(expr: dict, bindings: list[str], values: _Values) -> exp.Expr | None:
    children = expr.get("children")
    if not isinstance(children, list):
        return None
    is_or = expr.get("type") == "CONJUNCTION_OR"
    if is_or:
        # For OR, a dropped child would broaden the predicate incorrectly — bail entirely.
        encoded = _encode_all(children, bindings, values)
        if not encoded:
            return None
    else:
        # For AND, a dropped child only narrows less: the rest are pushed.
        encoded = []
        for child in children:
            one = _encode_all([child], bindings, values)
            if one is not None:
                encoded.append(one[0])
        if not encoded:
            return None
    if len(encoded) == 1:
        return encoded[0]
    if is_or:
        return exp.Paren(this=exp.or_(*encoded, wrap=True))
    return exp.Paren(this=exp.and_(*encoded, wrap=True))


def _encode_operator(expr: dict, bindings: list[str], values: _Values) -> exp.Expr | None:
    children = expr.get("children")
    if not isinstance(children, list) or not children:
        return None
    otype = expr.get("type")
    if otype in ("OPERATOR_IS_NULL", "OPERATOR_IS_NOT_NULL", "OPERATOR_NOT"):
        encoded = _encode_all(children[:1], bindings, values)
        if encoded is None:
            return None
        first = encoded[0]
        if otype == "OPERATOR_IS_NULL":
            return exp.Is(this=first, expression=exp.Null())
        if otype == "OPERATOR_IS_NOT_NULL":
            return exp.Not(this=exp.Is(this=first, expression=exp.Null()))
        return exp.Not(this=exp.Paren(this=first))
    if otype in ("COMPARE_IN", "COMPARE_NOT_IN"):
        if len(children) < 2:
            return None
        encoded = _encode_all(children, bindings, values)
        if encoded is None:
            return None
        found = exp.In(this=encoded[0], expressions=encoded[1:])
        return exp.Not(this=found) if otype == "COMPARE_NOT_IN" else found
    return None


def _encode_between(expr: dict, bindings: list[str], values: _Values) -> exp.Expr | None:
    parts = _encode_all([expr.get("input"), expr.get("lower"), expr.get("upper")], bindings, values)
    if parts is None:
        return None
    return exp.Between(this=parts[0], low=parts[1], high=parts[2])


def _encode_function(expr: dict, bindings: list[str], values: _Values) -> exp.Expr | None:
    build = _OP_FUNCS.get(expr.get("name", ""))
    children = expr.get("children")
    if build is None or not isinstance(children, list) or len(children) != 2:
        return None  # arbitrary functions are not safely pushable to a semantic layer
    args = _encode_all(children, bindings, values)
    if args is None:
        return None
    return build(args[0], args[1])


def _encode_column_ref(expr: dict, bindings: list[str]) -> exp.Expr | None:
    binding = expr.get("binding") or {}
    idx = binding.get("column_index")
    if not isinstance(idx, int) or idx < 0 or idx >= len(bindings):
        return None
    return exp.column(bindings[idx], quoted=True)


def _encode_constant(expr: dict, values: _Values) -> exp.Expr | None:
    value = expr.get("value")
    # DuckDB constants: {"is_null": bool, "value": <scalar>, "type": {...}}.
    if isinstance(value, dict):
        if value.get("is_null"):
            return exp.Null()
        value = value.get("value")
    if value is None:
        return exp.Null()
    if isinstance(value, (bool, int, float, str)):
        return values.parameter(value)
    # A constant kind this pushdown does not carry keeps the predicate in DuckDB.
    return None
