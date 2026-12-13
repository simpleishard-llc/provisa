# Copyright (c) 2026 Kenneth Stott
# Canary: 5e1f8a3c-7b24-4d96-8c0f-2a6d9e4b1c75
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The compiled form of GraphQL text a surface synthesizes from its own request (REQ-1877).

REST and JSON:API build GraphQL text from a request's path and parameters and compile it. The
compiler writes every value of that text into the statement as a BOUND parameter (``$1``), so two
requests that differ only in their values — two ids, two pages — compile to the same statement
with different bound values. One plan is therefore kept per request SHAPE: the text with its
values taken out. A request of a kept shape binds its own values into the kept statement's
parameter list and skips the parse, the validation and the compile. Values are never written into
the statement, and no value is part of a key.

A request's filter and parameters travel as GraphQL variables beside the text (REQ-1986). Their
values are taken out the same way: the shape is the text's shape together with the variables'
skeleton — every value leaf replaced by its kind — and the values are the text's followed by the
variables', in the skeleton's (sorted) order.

The plan is kept through ``pgwire.governed_plan`` — the store, key discipline (generation,
role) and invalidation every surface keeps a governed plan with — under its own stage, anchored
to the schema object the text was validated against. Governance of the compiled SQL stays the
compiled stage's own kept plan (``_govern_and_route_compiled``), which is keyed on that one
parameterized statement.

What makes a value safe to take out of the shape:

- only a literal whose reading cannot depend on its content is a value: a 32-bit integer, a float,
  a string with no quote, backslash or newline. Anything else (a larger integer, which the schema's
  ``Int`` rejects; a string the compiler writes into the statement as a ``TIMESTAMP`` literal)
  stays in the shape verbatim, so it is validated and compiled for itself;
- a shape is kept as one plan only after it is PROVEN value-independent: the text is compiled a
  second time with a different value in every position, and the two results must be the same
  statement, with every value found in the parameter list exactly where the other compile has
  its own. A shape that fails the proof (a filter on a virtual column, which the compiler decides
  at compile time; a value an API source takes as a native argument) is kept per text instead —
  each distinct request text compiled for itself;
- one value can reach several conditions (a variable used twice): the compiler records each use it
  made of it (``params.recorded_uses``), and one use it read, to fold a comparison or to write the
  value itself, keeps the shape per text, though the others were bound;
- a string of decimal digits is probed with other decimal digits, and where the compiler binds the
  decimal it spells (a sized numeric's filter value, REQ-1961) the plan binds a request's own
  value as that decimal.
"""

# Requirements: REQ-1877, REQ-2404

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from itertools import count, islice
from typing import Any

from graphql import GraphQLError, GraphQLSchema

from provisa.compiler.params import recorded_uses
from provisa.compiler.parser import GraphQLValidationError, parse_query
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_types import CompilationContext, CompiledQuery
from provisa.compiler.sql_where import _ISO_DATE_RE, decimal_digits
from provisa.pgwire.governed_plan import PlanSlot, planned_now

_STAGE = "generated-graphql"
_INT32_MIN, _INT32_MAX = -(2**31), 2**31 - 1

# A string with nothing that needs escaping, or a number that is not part of a name.
_LITERAL = re.compile(
    r'"[^"\\\n]*"'
    r"|(?<![A-Za-z0-9_.\"])-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?(?![A-Za-z0-9_.\"])"
)
# Stands where a value was, in a shape: NUL (never in a shape otherwise) + the value's kind.
_MARK = "\x00"

Value = int | float | str


def _value_of(token: str) -> Value | None:
    """The value a literal token carries, or None when it stays in the shape."""
    if token.startswith('"'):
        content = token[1:-1]
        # The compiler writes an ISO date into the statement as a TIMESTAMP literal.
        return None if _ISO_DATE_RE.match(content) else content
    if "." in token or "e" in token or "E" in token:
        return float(token)
    number = int(token)
    return number if _INT32_MIN <= number <= _INT32_MAX else None


def _kind(value: Value) -> str:
    return "s" if isinstance(value, str) else "i" if isinstance(value, int) else "f"


def _literal(value: Value) -> str:
    return f'"{value}"' if isinstance(value, str) else repr(value)


def request_shape(gql_query: str) -> tuple[tuple[str, ...], list[Value]]:
    """Split synthesized text into its shape — the text between its values, each gap tagged with
    the kind of value that stood there — and the values, in order."""
    if _MARK in gql_query:
        return (gql_query,), []
    parts: list[str] = []
    values: list[Value] = []
    pending = ""
    last = 0
    for match in _LITERAL.finditer(gql_query):
        value = _value_of(match.group())
        if value is None:
            continue
        parts.append(pending + gql_query[last : match.start()])
        pending = _MARK + _kind(value)
        values.append(value)
        last = match.end()
    parts.append(pending + gql_query[last:])
    return tuple(parts), values


def _leaf_value(leaf: Any) -> Value | None:
    """The value a variable leaf carries, or None when it stays in the skeleton — as a literal's
    (``_value_of``), but a string's quotes no longer matter: it is never written into text."""
    if isinstance(leaf, bool) or not isinstance(leaf, (int, float, str)):
        return None
    if isinstance(leaf, str):
        return None if _ISO_DATE_RE.match(leaf) else leaf
    if isinstance(leaf, int):
        return leaf if _INT32_MIN <= leaf <= _INT32_MAX else None
    return leaf


def variables_shape(variables: Any) -> tuple[Any, list[Value]]:
    """The variables' skeleton — each value leaf replaced by its kind's mark — and the values, in
    the skeleton's order (an object's keys sorted)."""
    values: list[Value] = []

    def _walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {key: _walk(node[key]) for key in sorted(node)}
        if isinstance(node, list):
            return [_walk(item) for item in node]
        value = _leaf_value(node)
        if value is None:
            return node
        values.append(value)
        return _MARK + _kind(value)

    return _walk(variables), values


def _variables_with(skeleton: Any, values: list[Value]) -> Any:
    """The skeleton with ``values`` written back where values stood."""
    remaining = iter(values)

    def _walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {key: _walk(item) for key, item in node.items()}
        if isinstance(node, list):
            return [_walk(item) for item in node]
        if isinstance(node, str) and node.startswith(_MARK):
            return next(remaining)
        return node

    return _walk(skeleton)


def _text_with(shape: tuple[str, ...], values: list[Value]) -> str:
    """The shape's text with ``values`` written back where values stood."""
    out = [shape[0]]
    for part, value in zip(shape[1:], values):
        out.append(_literal(value))
        out.append(part[2:])  # past the mark and the kind
    return "".join(out)


def _candidates(value: Value) -> Iterator[Value]:
    """Values of ``value``'s kind, no two of them equal."""
    if isinstance(value, bool):  # before int, which a bool also is
        return iter((not value,))  # the only other one there is
    if isinstance(value, int):
        # Upward, so a row limit's other value is a row limit too, unless the schema's Int ends
        # near: at least 2**30 values of it lie ahead either way.
        step = 1 if value < 2**30 else -1
        return (value + step * k for k in count(1))
    if isinstance(value, float):
        # Counted from 1.5, not from the request's value: from 2**53 up, and at infinity, adding
        # one to a float leaves it as it is. These are exact, so distinct, for the first 2**52.
        return (k + 0.5 for k in count(1))
    if _digits(value) is not None:
        return (f"{k}.25" for k in count(1))
    return (f"zq{k}" for k in count())


def _other_values(values: list[Value], taken: list[Any]) -> list[Value] | None:
    """A value of the same kind for every position, different from the request's own, from each
    other, and from everything the compiled statements already bind. None when a kind has no such
    value left (a boolean whose other value is bound already).

    The search ends for every kind: a kind's candidates are distinct, so each used value rules out
    at most one of them, and one more candidate than there are used values is all that is read."""
    used: list[Any] = [*taken, *values]
    others: list[Value] = []
    for value in values:
        for candidate in islice(_candidates(value), len(used) + 1):
            bound_as: list[Any] = [candidate]
            if isinstance(candidate, str) and _digits(candidate) is not None:
                bound_as.append(_digits(candidate))
            if not any(_same(u, b) for u in used for b in bound_as):
                used.extend(bound_as)
                others.append(candidate)
                break
        else:
            return None
    return others


def _same(a: Any, b: Any) -> bool:
    return type(a) is type(b) and a == b


def _digits(value: str) -> Decimal | None:
    """The decimal a string's digits spell, or None for a string that spells none."""
    try:
        return decimal_digits(value)
    except ValueError:
        return None


def _as_bound(value: Value, as_decimal: bool) -> Any:  # noqa: ANN401 -- a value, or its Decimal
    """A request's value as its slot binds it: as the decimal its digits spell where the compiler
    bound one (REQ-1961). Raises ValueError, as the compiler does, for a string that spells none."""
    return decimal_digits(value) if as_decimal and isinstance(value, str) else value


#: (index in the parameter list, index in the values, whether the value is bound as its decimal)
Slots = tuple[tuple[int, int, bool], ...]


def _slots(
    own: list, other: list, values: list[Value], others: list[Value], seen: set[int]
) -> Slots | None:
    """Where each value sits in a parameter list, read off two compiles of one shape; None when
    the two lists do not differ exactly by the values."""
    if len(own) != len(other):
        return None
    slots: list[tuple[int, int, bool]] = []
    for j, (a, b) in enumerate(zip(own, other)):
        found = next(
            (
                (i, as_decimal)
                for i, probe in enumerate(others)
                for as_decimal in (False, True)
                if (not as_decimal or (isinstance(probe, str) and _digits(probe) is not None))
                and _same(b, _as_bound(probe, as_decimal))
            ),
            None,
        )
        if found is None:
            if not _same(a, b):
                return None
            continue
        i, as_decimal = found
        if not _same(a, _as_bound(values[i], as_decimal)):
            return None
        slots.append((j, i, as_decimal))
        seen.add(i)
    return tuple(slots)


@dataclass(frozen=True)
class _ShapePlan:
    """One shape's compiled statements and where a request's values are bound in them."""

    compiled: tuple[CompiledQuery, ...]
    slots: tuple[Slots, ...]

    def bound(self, values: list[Value]) -> list[CompiledQuery]:
        out = []
        for cq, slots in zip(self.compiled, self.slots):
            params = list(cq.params)
            for j, i, as_decimal in slots:
                params[j] = _as_bound(values[i], as_decimal)
            out.append(dataclasses.replace(cq, params=params))
        return out


@dataclass(frozen=True)
class _PerText:
    """Kept under a shape that is not value-independent: its requests are kept per text."""


def _shape_plan(
    compiled: tuple[CompiledQuery, ...],
    shape: tuple[str, ...],
    skeleton: Any,
    values: list[Value],
    schema: GraphQLSchema,
    ctx: CompilationContext,
) -> _ShapePlan | None:
    """The shape's plan, or None when the shape is not proven value-independent."""
    if not values:
        no_slots: tuple[Slots, ...] = ((),) * len(compiled)
        return _ShapePlan(compiled, no_slots)
    taken = [p for cq in compiled for p in cq.params]
    others = _other_values(values, taken)
    if others is None:
        return None  # nothing to prove it with
    in_text = len(shape) - 1
    text = _text_with(shape, others[:in_text])
    variables = _variables_with(skeleton, others[in_text:])
    with recorded_uses() as uses:
        try:
            twin = tuple(compile_query(parse_query(schema, text, ctx=ctx), ctx, variables))
        except (GraphQLValidationError, GraphQLError, ValueError):
            # The schema or the compiler reads this shape differently for another value.
            return None
    if any(_same(use.value, other) for use in uses.deciding() for other in others):
        return None  # the compiler read that value, though it may bind it at another place
    if len(twin) != len(compiled):
        return None
    seen: set[int] = set()
    all_slots: list[Slots] = []
    for cq, other in zip(compiled, twin):
        # Everything but the bound values must be identical: the statement, its columns, its
        # sources, the row limit applied after grouping, an API source's native arguments.
        if dataclasses.replace(other, params=cq.params) != cq:
            return None
        slots = _slots(cq.params, other.params, values, others, seen)
        if slots is None:
            return None
        all_slots.append(slots)
    if len(seen) != len(values):
        return None  # a value that reaches no parameter was consumed at compile time
    return _ShapePlan(compiled, tuple(all_slots))


def _copies(compiled: tuple[CompiledQuery, ...]) -> list[CompiledQuery]:
    return [dataclasses.replace(cq, params=list(cq.params)) for cq in compiled]


def compile_generated_graphql(  # REQ-1877, REQ-1986
    state: Any,
    role_id: str,
    schema: GraphQLSchema,
    ctx: CompilationContext,
    gql_query: str,
    variables: dict[str, Any] | None = None,
) -> list[CompiledQuery]:
    """Parse, validate and compile synthesized GraphQL text with its ``variables`` — or bind the
    request's values into the plan kept for its shape (see the module docstring).

    Raises what ``parse_query`` raises for text the schema rejects (``GraphQLValidationError``, or
    graphql-core's ``GraphQLError`` for a syntax error) — the only failures a caller may answer
    with a 400. A rejected or empty compilation is not kept. Each caller gets its own
    bound-value lists.
    """
    variables = variables or {}
    shape, text_values = request_shape(gql_query)
    skeleton, variable_values = variables_shape(variables)
    values = [*text_values, *variable_values]
    shape_key = (shape, json.dumps(skeleton, sort_keys=True))
    text_key = (gql_query, json.dumps(variables, sort_keys=True))
    shape_slot = PlanSlot(
        state, _STAGE, role_id, "shape", shape_key, ctx.exact_decimals, extra_anchors=(schema,)
    )
    text_slot = PlanSlot(
        state, _STAGE, role_id, "text", text_key, ctx.exact_decimals, extra_anchors=(schema,)
    )

    def compile_text() -> tuple[CompiledQuery, ...]:
        return tuple(compile_query(parse_query(schema, gql_query, ctx=ctx), ctx, variables))

    made: list[tuple[CompiledQuery, ...]] = []

    def plan_shape() -> tuple[_ShapePlan | _PerText, bool]:
        compiled = compile_text()
        made.append(compiled)
        if not compiled:
            return _PerText(), False
        plan = _shape_plan(compiled, shape, skeleton, values, schema, ctx)
        if plan is not None:
            return plan, True
        text_slot.keep(compiled)
        return _PerText(), True

    def plan_text() -> tuple[tuple[CompiledQuery, ...], bool]:
        compiled = compile_text()
        return compiled, bool(compiled)

    kept = planned_now(shape_slot, plan_shape)
    if made:
        return _copies(made[-1])
    if isinstance(kept, _ShapePlan):
        return kept.bound(values)
    return _copies(planned_now(text_slot, plan_text))
