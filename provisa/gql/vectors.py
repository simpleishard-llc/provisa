# Copyright (c) 2026 Kenneth Stott
# Canary: b6d04f2a-7c15-4e93-a8b1-90e2f7d35c68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Neo4j's vector.similarity.cosine(a, b) and vector.similarity.euclidean(a, b) of two lists of
numbers: a score of 0 to 1, computed by the engine with its list functions. The score is a
32-bit float's, as Neo4j's is."""

# Requirements: REQ-2167

from __future__ import annotations

from collections.abc import Callable

from sqlglot import exp

COSINE = "vector.similarity.cosine"
EUCLIDEAN = "vector.similarity.euclidean"
FUNCTIONS = frozenset({COSINE, EUCLIDEAN})


def _call(name: str, *args: exp.Expression) -> exp.Anonymous:
    return exp.Anonymous(this=name, expressions=list(args))


def _double(value: exp.Expression) -> exp.Expression:
    return exp.Cast(this=value, to=exp.DataType.build("DOUBLE"))


def _number(value: int) -> exp.Expression:
    return exp.Literal.number(value)


def json_numbers(items: exp.Expression) -> exp.Expression:
    """``items``, a list of JSON values, as the numbers they are."""
    text = _call("JSON_EXTRACT_SCALAR", exp.column("_item"), exp.Literal.string("$"))
    each = exp.Lambda(this=_double(exp.Paren(this=text)), expressions=[exp.to_identifier("_item")])
    return _call("transform", items, each)


def _sum(
    a: exp.Expression,
    b: exp.Expression,
    term: Callable[[exp.Expression, exp.Expression], exp.Expression],
) -> exp.Expression:
    """The sum of ``term`` of each pair of items of ``a`` and ``b``; null where an item is null."""

    def item(of: exp.Expression) -> exp.Expression:
        return _double(_call("element_at", of.copy(), exp.column("_i")))

    places = _call("sequence", _number(1), _call("cardinality", a.copy()))
    terms = _call(
        "transform",
        places,
        exp.Lambda(this=term(item(a), item(b)), expressions=[exp.to_identifier("_i")]),
    )
    added = exp.Add(this=exp.column("_sum"), expression=exp.column("_term"))
    return _call(
        "reduce",
        terms,
        _double(_number(0)),
        exp.Lambda(this=added, expressions=[exp.to_identifier("_sum"), exp.to_identifier("_term")]),
        exp.Lambda(this=exp.column("_sum"), expressions=[exp.to_identifier("_sum")]),
    )


def _product(x: exp.Expression, y: exp.Expression) -> exp.Expression:
    return exp.Mul(this=x, expression=y)


def _square_apart(x: exp.Expression, y: exp.Expression) -> exp.Expression:
    apart = exp.Paren(this=exp.Sub(this=x, expression=y))
    return exp.Mul(this=apart, expression=apart.copy())


def _score(value: exp.Expression) -> exp.Expression:
    return _double(exp.Cast(this=value, to=exp.DataType.build("REAL")))


def similarity(name: str, a: exp.Expression, b: exp.Expression) -> exp.Expression:
    """The score of ``a`` and ``b``: (1 + their cosine) / 2, or 1 / (1 + the square of the
    distance between them). Null where either is null; refused, by the row that holds them, where
    they are of different lengths, or one is empty, holds a null or, for the cosine, has no
    direction."""

    def refused(reason: str) -> exp.Expression:
        message = f"Invalid input for '{name}()': {reason}"
        return _call("type_refused", exp.Literal.string(message))

    def size(of: exp.Expression) -> exp.Expression:
        return _call("cardinality", of.copy())

    if name == COSINE:
        measure = exp.Mul(
            this=_call("SQRT", _sum(a, a, _product)), expression=_call("SQRT", _sum(b, b, _product))
        )
        cosine = exp.Div(this=_sum(a, b, _product), expression=exp.Paren(this=measure.copy()))
        half = exp.Div(
            this=exp.Paren(this=exp.Add(this=_number(1), expression=cosine)), expression=_number(2)
        )
        # Rounding takes the cosine of two parallel vectors past 1.
        value = _call("LEAST", _double(_number(1)), _call("GREATEST", _double(_number(0)), half))
        valid: exp.Expression = exp.GT(this=measure, expression=_number(0))
    else:
        measure = _sum(a, b, _square_apart)
        value = exp.Div(
            this=_double(_number(1)),
            expression=exp.Paren(this=exp.Add(this=_number(1), expression=measure.copy())),
        )
        valid = exp.GTE(this=measure, expression=_number(0))
    absent = [exp.Is(this=of.copy(), expression=exp.Null()) for of in (a, b)]
    empty = [exp.EQ(this=size(of), expression=_number(0)) for of in (a, b)]
    invalid = "a list is not a valid vector for this similarity function"
    return exp.Case(
        ifs=[
            exp.If(this=exp.or_(*absent), true=exp.Null()),
            exp.If(this=exp.or_(*empty), true=refused(invalid)),
            exp.If(
                this=exp.NEQ(this=size(a), expression=size(b)),
                true=refused("the lists do not have the same number of dimensions"),
            ),
            exp.If(this=valid, true=_score(value)),
            # Neither valid nor any of the above: every row that reaches it holds two lists.
            exp.If(this=exp.GT(this=size(a), expression=_number(0)), true=refused(invalid)),
        ]
    )
