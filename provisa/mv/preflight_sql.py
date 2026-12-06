# Copyright (c) 2026 Kenneth Stott
# Canary: 3d7b0a52-6f19-4c8e-9a4b-2e5d1f0c7846
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Push a SQL-expressible preflight check down to the engine (REQ-1165).

A preflight check whose body is a single quantified row assertion over ONE input stream —

    def preflight(streams, ctx):
        if any(r["qty"] < 0 for r in streams["sales.orders"]):
            return ctx.abort("negative quantity")
        return ctx.ok()

— carries no cross-row state and reduces to one boolean predicate over a row of the named input.
Such a check is translated here to a governed-PostgreSQL WHERE fragment and evaluated ENGINE-SIDE
as a ``SELECT count(*)`` probe over THAT INPUT NODE (the REQ-1165 pushdown path, mirroring
``_probe_source_count`` in :mod:`provisa.mv.refresh`), so a billion-row input is never pulled
into Python to be gated.

:func:`translate` returns a :class:`SqlPreflight` for the supported shape and ``None`` for
everything else — an unsupported check falls back to the Python+Arrow streaming path. The
translated predicate MUST be semantically equal to the Python one (REQ-964): only pure,
order-independent constructs are accepted, and anything ambiguous is rejected (returns None),
never guessed.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from typing import Any

import sqlglot.expressions as exp

from provisa.compiler.sql_literals import literal_expr

from provisa.mv.preflight import CONTINUE, Decision, Verdict
from provisa.mv.preprocess import REQUIRED_FUNC, uses_services

# Python comparator AST node -> SQL operator (None-compares are special-cased in the visitor).
_CMP_OPS: dict[type[ast.cmpop], type[exp.Binary]] = {
    ast.Eq: exp.EQ,
    ast.NotEq: exp.NEQ,
    ast.Lt: exp.LT,
    ast.LtE: exp.LTE,
    ast.Gt: exp.GT,
    ast.GtE: exp.GTE,
}
_BIN_OPS: dict[type[ast.operator], type[exp.Binary]] = {
    ast.Add: exp.Add,
    ast.Sub: exp.Sub,
    ast.Mult: exp.Mul,
    ast.Div: exp.Div,
    ast.Mod: exp.Mod,
}


class _Untranslatable(Exception):
    """An AST node outside the SQL-expressible subset — the check falls back to streaming."""


def _quoted_from(node: str) -> exp.Table:
    """A dotted input-node name (``schema.table``) as a FROM target, each part quoted."""
    *qualifiers, name = node.split(".")
    ids = [exp.to_identifier(p, quoted=True) for p in qualifiers]
    return exp.Table(
        this=exp.to_identifier(name, quoted=True),
        db=ids[-1] if ids else None,
        catalog=ids[-2] if len(ids) > 1 else None,
    )


@dataclass(frozen=True)
class SqlPreflight:  # REQ-1165
    """A preflight check reduced to an engine-side count probe over ONE input node.

    ``input_node`` is the ``streams[...]`` key the quantifier iterates — the probe runs over THAT
    node's table, never a materialized row set. ``quantifier`` is ``"any"`` or ``"all"``;
    ``predicate_sql`` is the WHERE fragment for the per-row predicate P (governed PostgreSQL
    dialect); ``violation`` is the verdict returned when the quantifier fires and ``passing`` when
    it does not.
    """

    quantifier: str
    input_node: str
    predicate: exp.Expression
    violation: Verdict
    passing: Verdict

    @property
    def predicate_sql(self) -> str:
        """The per-row predicate P as the WHERE fragment it is (governed PostgreSQL)."""
        return self.predicate.sql(dialect="postgres")

    def count_sql(self) -> str:
        """:meth:`count_tree` written in PostgreSQL's SQL."""
        return self.count_tree().sql(dialect="postgres")

    def count_tree(self) -> exp.Select:
        """The probe query whose scalar count decides the verdict (see :func:`verdict_for`).

        ``any``: count input rows matching P (violation iff > 0). ``all``: count input rows
        VIOLATING P, i.e. matching ``NOT P`` (the ``all`` fires iff that count is 0 — vacuously true
        on an empty input, matching Python's ``all([])``)."""
        where = self.predicate.copy()
        if self.quantifier != "any":
            where = exp.Not(this=exp.Paren(this=where))
        table = _quoted_from(self.input_node)
        table.set("alias", exp.TableAlias(this=exp.to_identifier("_preflight")))
        count = exp.Count(this=exp.Star())
        return exp.select(count).from_(table).where(where)

    def verdict_for(self, count: int) -> Verdict:
        """Map the probe's scalar count to the verdict."""
        fired = count > 0 if self.quantifier == "any" else count == 0
        return self.violation if fired else self.passing


def _col_ref(node: ast.Subscript) -> exp.Column:
    """Translate ``r["col"]`` / ``r['col']`` to a quoted SQL identifier."""
    if not (isinstance(node.value, ast.Name)):
        raise _Untranslatable("subscript base is not the row variable")
    key = node.slice
    if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
        raise _Untranslatable("row subscript is not a string-literal column")
    return exp.Column(this=exp.to_identifier(key.value, quoted=True))


def _literal(
    value: Any,
) -> exp.Expression:  # ast.Constant.value — union incl. bytes/complex/Ellipsis
    """Translate a Python constant to a SQL literal node."""
    if value is None:
        return exp.Null()
    if isinstance(value, bool):
        return exp.Boolean(this=value)
    if isinstance(value, (int, float)):
        return exp.Literal.number(repr(value))
    if isinstance(value, str):
        return literal_expr(value)
    raise _Untranslatable(f"unsupported literal {value!r}")


class _PredicateTranslator(ast.NodeVisitor):
    """Translate a boolean/scalar expression over the row variable ``row_var`` to a SQL
    expression (REQ-913: a tree; each operation parenthesised, as Python groups it)."""

    def __init__(self, row_var: str) -> None:
        self.row_var = row_var

    def visit(self, node: ast.AST) -> exp.Expression:  # type: ignore[override]
        return super().visit(node)

    def generic_visit(self, node: ast.AST) -> exp.Expression:  # type: ignore[override]
        raise _Untranslatable(f"unsupported expression: {type(node).__name__}")

    def visit_BoolOp(self, node: ast.BoolOp) -> exp.Expression:
        joined = exp.And if isinstance(node.op, ast.And) else exp.Or
        values = [self.visit(v) for v in node.values]
        out = values[0]
        for value in values[1:]:
            out = joined(this=out, expression=value)
        return exp.Paren(this=out)

    def visit_UnaryOp(self, node: ast.UnaryOp) -> exp.Expression:
        if isinstance(node.op, ast.Not):
            return exp.Paren(this=exp.Not(this=self.visit(node.operand)))
        if isinstance(node.op, ast.USub):
            return exp.Paren(this=exp.Neg(this=self.visit(node.operand)))
        raise _Untranslatable("unsupported unary operator")

    def visit_BinOp(self, node: ast.BinOp) -> exp.Expression:
        op = _BIN_OPS.get(type(node.op))
        if op is None:
            raise _Untranslatable("unsupported arithmetic operator")
        left, right = self.visit(node.left), self.visit(node.right)
        # typed: the engine's own division of the operands, as the text "a / b" was written.
        built = (
            op(this=left, expression=right, typed=True)
            if op is exp.Div
            else op(this=left, expression=right)
        )
        return exp.Paren(this=built)

    def visit_Compare(self, node: ast.Compare) -> exp.Expression:
        if len(node.ops) != 1 or len(node.comparators) != 1:
            raise _Untranslatable("chained comparison not supported")
        left, op_node, right = node.left, node.ops[0], node.comparators[0]
        # NULL comparisons: SQL requires IS [NOT] NULL, never = NULL.
        right_is_none = isinstance(right, ast.Constant) and right.value is None
        if right_is_none and isinstance(op_node, ast.Eq):
            return exp.Paren(this=exp.Is(this=self.visit(left), expression=exp.Null()))
        if right_is_none and isinstance(op_node, ast.NotEq):
            is_null = exp.Is(this=self.visit(left), expression=exp.Null())
            return exp.Paren(this=exp.Not(this=is_null))
        sql_op = _CMP_OPS.get(type(op_node))
        if sql_op is None:
            raise _Untranslatable("unsupported comparison operator")
        return exp.Paren(this=sql_op(this=self.visit(left), expression=self.visit(right)))

    def visit_Subscript(self, node: ast.Subscript) -> exp.Expression:
        if isinstance(node.value, ast.Name) and node.value.id != self.row_var:
            raise _Untranslatable("subscript on a non-row variable")
        return _col_ref(node)

    def visit_Constant(self, node: ast.Constant) -> exp.Expression:
        return _literal(node.value)

    def visit_Name(self, node: ast.Name) -> exp.Expression:
        # A bare name that is not the row variable has no SQL meaning (a free variable / helper).
        raise _Untranslatable(f"bare name {node.id!r} is not translatable")


def _verdict_from_return(node: ast.expr | None) -> Verdict:
    """Translate a preflight ``return`` expression to a verdict (ctx.ok/abort/quarantine, bool, str)."""
    if node is None:
        return CONTINUE
    if isinstance(node, ast.Constant):
        if node.value is None or node.value is True:
            return CONTINUE
        if node.value is False:
            return Verdict(Decision.ABORT)
        if isinstance(node.value, str):
            return Verdict(Decision(node.value))
        raise _Untranslatable("non-verdict constant return")
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        method = node.func.attr
        reason = None
        if node.args:
            if len(node.args) != 1 or not (
                isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
            ):
                raise _Untranslatable("verdict reason is not a string literal")
            reason = node.args[0].value
        mapping = {
            "ok": Decision.CONTINUE,
            "continue_": Decision.CONTINUE,
            "abort": Decision.ABORT,
            "quarantine": Decision.QUARANTINE,
        }
        if method not in mapping:
            raise _Untranslatable(f"unknown ctx verdict method {method!r}")
        return Verdict(mapping[method], reason)
    raise _Untranslatable("unsupported return expression")


def _stream_key(iter_node: ast.expr, streams_var: str) -> str | None:
    """If ``iter_node`` is ``streams["schema.table"]`` over the hook's first param, return the
    string key (the input node); else None. Only a literal-string subscript is translatable — a
    computed key has no static input node to probe."""
    if not (isinstance(iter_node, ast.Subscript) and isinstance(iter_node.value, ast.Name)):
        return None
    if iter_node.value.id != streams_var:
        return None
    key = iter_node.slice
    if isinstance(key, ast.Constant) and isinstance(key.value, str):
        return key.value
    return None


def _quantified(
    test: ast.expr, streams_var: str, row_var_out: list[str]
) -> tuple[str, str, ast.expr] | None:
    """If ``test`` is ``any(P for r in streams["node"])`` / ``all(...)``, return
    (quantifier, input_node, P); else None."""
    if not (isinstance(test, ast.Call) and isinstance(test.func, ast.Name)):
        return None
    if test.func.id not in ("any", "all") or len(test.args) != 1:
        return None
    gen = test.args[0]
    if not (isinstance(gen, ast.GeneratorExp) and len(gen.generators) == 1):
        return None
    comp = gen.generators[0]
    if comp.ifs or comp.is_async:
        return None
    if not isinstance(comp.target, ast.Name):
        return None
    node = _stream_key(comp.iter, streams_var)
    if node is None:
        return None
    row_var_out.append(comp.target.id)
    return test.func.id, node, gen.elt


def translate(source: str) -> SqlPreflight | None:
    """Translate a preflight check to a :class:`SqlPreflight`, or ``None`` if not SQL-expressible.

    Recognizes exactly the single-assertion shape
    ``if any/all(P for r in streams["node"]): return <verdict>`` followed by a trailing
    ``return <verdict>``. Any other structure — cross-row state, helper calls, multiple branches,
    a computed stream key, an untranslatable predicate — returns ``None`` so the caller uses the
    Python+Arrow streaming path. Never guesses: an ambiguous construct is a None, not a wrong SQL.
    """
    if uses_services(source):
        return None  # REQ-1165: a check that calls Provisa's services runs on the Python path only
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    func = next(
        (s for s in tree.body if isinstance(s, ast.FunctionDef) and s.name == REQUIRED_FUNC),
        None,
    )
    # A translatable check is self-contained: exactly the guarded-assertion + trailing return, and
    # no sibling defs/consts (those signal a helper-driven check → streaming path).
    if func is None or len(tree.body) != 1 or len(func.body) != 2:
        return None
    # The hook's first parameter is the ``streams`` dict — the name the subscript must match.
    params = func.args.posonlyargs + func.args.args
    if not params:
        return None
    streams_var = params[0].arg
    guard, tail = func.body
    if not (isinstance(guard, ast.If) and isinstance(tail, ast.Return)):
        return None
    if guard.orelse or len(guard.body) != 1 or not isinstance(guard.body[0], ast.Return):
        return None
    row_var: list[str] = []
    quant = _quantified(guard.test, streams_var, row_var)
    if quant is None:
        return None
    quantifier, input_node, predicate = quant
    try:
        predicate_tree = _PredicateTranslator(row_var[0]).visit(predicate)
        violation = _verdict_from_return(guard.body[0].value)
        passing = _verdict_from_return(tail.value)
    except (_Untranslatable, ValueError):
        return None
    return SqlPreflight(quantifier, input_node, predicate_tree, violation, passing)
