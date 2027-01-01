# Copyright (c) 2026 Kenneth Stott
# Canary: 35185fb4-df8a-43c7-b21e-69d8df4a6aa2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The graph IR printed as Cypher text (REQ-2136, REQ-2135): what Open as query shows for a read
the IR holds, and what the Cypher front end reads back to the same statement.

It prints the constructs a GraphQL read lowers to (provisa.graphql_front): MATCH and OPTIONAL
MATCH of node and one-hop relationship patterns with their WHERE, RETURN items, maps, CASE,
function calls (aggregates among them), COLLECT subqueries with their own ORDER BY, SKIP and
LIMIT, and the statement's. It prints too the conditions a write's leading MATCHes are read with
apart (cypher.write_translator._reads_apart): arithmetic, XOR, a sign, an index and a slice,
quantifiers, list comprehensions and reduce. Anything else is refused by name (CypherPrintRefused), never printed
approximately.
"""

# Requirements: REQ-2136, REQ-2135

from __future__ import annotations

import re

from provisa.gql.expr_ast import (
    Binary,
    Case,
    CypherExpr,
    FunctionCall,
    Index,
    IsNull,
    ListComprehension,
    ListLiteral,
    Literal,
    MapLiteral,
    MapProjection,
    Parameter,
    Paren,
    Property,
    Quantifier,
    Reduce,
    Slice,
    SubqueryExpr,
    Unary,
    Variable,
)
from provisa.gql.ir import CypherAST, MatchStep, NodePattern, PathPattern, RelPattern

_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_OPERATORS = {
    "=",
    "<>",
    "<",
    "<=",
    ">",
    ">=",
    "AND",
    "OR",
    "XOR",
    "IN",
    "CONTAINS",
    "STARTS WITH",
    "ENDS WITH",
    "=~",
}


class CypherPrintRefused(ValueError):
    """The statement holds a construct the printer has no Cypher text for; the message names it."""


def _name(name: str) -> str:
    return name if _NAME.match(name) else "`" + name.replace("`", "``") + "`"


def _string(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


#: How tightly each operator binds: a child binding less tightly than its parent is parenthesised.
_PRECEDENCE = {"OR": 1, "XOR": 2, "AND": 3, "NOT": 4}
#: A comparison, and IS NULL.
_COMPARISON = 5
#: Arithmetic binds more tightly than a comparison; ``^`` and a sign most tightly of all.
_ARITHMETIC = {"+": 6, "-": 6, "*": 7, "/": 7, "%": 7, "^": 8}
_SIGN = 9
_ATOM = 10
#: A function's name, a namespace's (``date.truncate``) included.
_FUNCTION = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")


def _precedence(e: CypherExpr) -> int:
    if isinstance(e, Binary):
        return _ARITHMETIC.get(e.op, _PRECEDENCE.get(e.op.upper(), _COMPARISON))
    if isinstance(e, Unary) and e.op.upper() == "NOT":
        return _PRECEDENCE["NOT"]
    if isinstance(e, Unary) and e.op in ("-", "+"):
        return _SIGN
    if isinstance(e, IsNull):
        return _COMPARISON
    return _ATOM


def _operand(e: CypherExpr, parent: int, *, strict: bool = False) -> str:
    """``e`` as an operand of an operator of precedence ``parent``: parenthesised when it binds
    less tightly (or as tightly, for an operand where that would regroup it)."""
    text = expression(e)
    p = _precedence(e)
    return f"({text})" if p < parent or (strict and p == parent) else text


def expression(e: CypherExpr) -> str:
    if isinstance(e, Variable):
        return _name(e.name)
    if isinstance(e, Parameter):
        return f"${e.name}"
    if isinstance(e, Property) and isinstance(e.obj, Variable):
        return f"{_name(e.obj.name)}.{_name(e.name)}"
    if isinstance(e, Property):
        return f"{_operand(e.obj, _ATOM)}.{_name(e.name)}"
    if isinstance(e, Index):
        return f"{_operand(e.obj, _ATOM)}[{expression(e.index)}]"
    if isinstance(e, Slice):
        start = "" if e.start is None else expression(e.start)
        stop = "" if e.stop is None else expression(e.stop)
        return f"{_operand(e.obj, _ATOM)}[{start}..{stop}]"
    if isinstance(e, Literal):
        if e.kind == "string":
            return _string(str(e.value))
        if e.kind == "boolean":
            return "true" if e.value else "false"
        if e.kind == "null":
            return "NULL"
        if (
            e.kind == "number"
            and isinstance(e.value, (int, float))
            and not isinstance(e.value, bool)
        ):
            return repr(e.value)
        raise CypherPrintRefused(f"the literal {e.value!r}")
    if isinstance(e, ListLiteral):
        return "[" + ", ".join(expression(i) for i in e.items) + "]"
    if isinstance(e, MapLiteral):
        return "{" + ", ".join(f"{_name(k)}: {expression(v)}" for k, v in e.entries) + "}"
    if isinstance(e, MapProjection) and not e.all_props:
        selectors = [f".{_name(p)}" for p in e.properties]
        selectors += [f"{_name(k)}: {expression(v)}" for k, v in e.literal_entries]
        return f"{_name(e.var)}{{{', '.join(selectors)}}}"
    if isinstance(e, Binary) and (e.op.upper() in _OPERATORS or e.op in _ARITHMETIC):
        op = e.op.upper()
        p = _precedence(e)
        # AND, OR, XOR and left-associative arithmetic associate to the left; a comparison of a
        # comparison, and a power of a power, are grouped as written.
        strict = op not in ("AND", "OR", "XOR", "+", "-", "*", "/", "%")
        return f"{_operand(e.left, p, strict=strict)} {op} {_operand(e.right, p, strict=True)}"
    if isinstance(e, Paren):
        return f"({expression(e.inner)})"
    if isinstance(e, Unary) and e.op.upper() == "NOT":
        return f"NOT {_operand(e.operand, _PRECEDENCE['NOT'])}"
    if isinstance(e, Unary) and e.op in ("-", "+"):
        return f"{e.op}{_operand(e.operand, _SIGN, strict=True)}"
    if isinstance(e, Quantifier) and e.kind.upper() in ("ALL", "ANY", "NONE", "SINGLE"):
        where = "" if e.predicate is None else f" WHERE {expression(e.predicate)}"
        return f"{e.kind.lower()}({_name(e.var)} IN {expression(e.source)}{where})"
    if isinstance(e, ListComprehension):
        where = "" if e.predicate is None else f" WHERE {expression(e.predicate)}"
        project = "" if e.projection is None else f" | {expression(e.projection)}"
        return f"[{_name(e.var)} IN {expression(e.source)}{where}{project}]"
    if isinstance(e, Reduce):
        return (
            f"reduce({_name(e.accumulator)} = {expression(e.init)}, {_name(e.var)} IN "
            f"{expression(e.source)} | {expression(e.step)})"
        )
    if isinstance(e, IsNull):
        return f"{_operand(e.operand, _COMPARISON + 1)} IS {'NOT ' if e.negated else ''}NULL"
    if isinstance(e, Case):
        subject = "" if e.subject is None else f"{expression(e.subject)} "
        whens = " ".join(f"WHEN {expression(c)} THEN {expression(r)}" for c, r in e.whens)
        default = "" if e.default is None else f" ELSE {expression(e.default)}"
        return f"CASE {subject}{whens}{default} END"
    if isinstance(e, FunctionCall) and _FUNCTION.match(e.name):
        if e.star:
            return f"{e.name}(*)"
        args = ", ".join(expression(a) for a in e.args)
        return f"{e.name}({'DISTINCT ' if e.distinct else ''}{args})"
    if isinstance(e, SubqueryExpr) and e.kind == "COLLECT":
        return "COLLECT { " + " ".join(statement_lines(e.body)) + " }"
    if isinstance(e, SubqueryExpr) and e.kind == "EXISTS" and e.body.return_clause is None:
        # A pattern and its condition: whether any row matches.
        return "EXISTS { " + " ".join(_pipeline_lines(e.body)) + " }"
    raise CypherPrintRefused(f"{type(e).__name__} has no Cypher text here")


def _node(n: NodePattern) -> str:
    if n.properties or n.property_text:
        raise CypherPrintRefused("an inline property map on a node")
    labels = "".join(f":{_name(label)}" for label in n.labels)
    return f"({_name(n.variable or '')}{labels})"


def _rel(r: RelPattern) -> str:
    if r.path is not None or r.variable_length or r.properties or r.property_text:
        raise CypherPrintRefused("a path or a relationship with properties")
    body = f"[{_name(r.variable) if r.variable else ''}{''.join(':' + _name(t) for t in r.types[:1])}{''.join('|' + _name(t) for t in r.types[1:])}]"
    if r.direction == "right":
        return f"-{body}->"
    if r.direction == "left":
        return f"<-{body}-"
    return f"-{body}-"


def _pattern(p: object) -> str:
    if not isinstance(p, PathPattern):
        raise CypherPrintRefused(f"the pattern {type(p).__name__}")
    out = _node(p.nodes[0])
    for rel, node in zip(p.rels, p.nodes[1:], strict=True):
        out += _rel(rel) + _node(node)
    return out


def _pipeline_lines(ast: CypherAST) -> list[str]:
    """``ast``'s MATCH clauses and their WHERE, a clause a line."""
    if ast.union_parts or ast.call_subqueries or ast.construct is not None:
        raise CypherPrintRefused("UNION, CALL or CONSTRUCT")
    lines: list[str] = []
    for step in ast.pipeline:
        if not isinstance(step, MatchStep):
            raise CypherPrintRefused(type(step).__name__)
        for m in step.matches:
            if m.variable is not None:
                raise CypherPrintRefused("a path variable")
            lines.append(f"{'OPTIONAL MATCH' if m.optional else 'MATCH'} {_pattern(m.pattern)}")
        if step.where is not None:
            lines.append(f"WHERE {expression(step.where.expression)}")
    return lines


def statement_lines(ast: CypherAST) -> list[str]:
    """``ast`` as Cypher text, a clause a line."""
    lines = _pipeline_lines(ast)
    ret = ast.return_clause
    if ret is None or ret.group_by is not None or ret.having is not None:
        raise CypherPrintRefused("a statement with no RETURN, or one grouped by keys")
    items = ", ".join(
        expression(i.expression) + (f" AS {_name(i.alias)}" if i.alias else "") for i in ret.items
    )
    lines.append(f"RETURN {'DISTINCT ' if ret.distinct else ''}{items}")
    if ast.order_by:
        if any(o.null_leads != o.descending for o in ast.order_by):
            raise CypherPrintRefused("an ORDER BY with its nulls placed other than Cypher's")
        lines.append(
            "ORDER BY "
            + ", ".join(f"{expression(o.expression)} {o.direction}" for o in ast.order_by)
        )
    for clause, count in (("SKIP", ast.skip), ("LIMIT", ast.limit)):
        if count is not None:
            # A count written, or the expression giving it ($n).
            lines.append(f"{clause} {count if isinstance(count, int) else expression(count)}")
    return lines


def print_cypher(ast: CypherAST) -> str:
    """``ast`` as Cypher text, or :class:`CypherPrintRefused`."""
    return "\n".join(statement_lines(ast))
