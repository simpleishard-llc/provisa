# Copyright (c) 2026 Kenneth Stott
# Canary: 5e1f8a3c-7b24-4d96-8c0f-2a6d9e4b1c75
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The compiled form of GraphQL text, kept once per request shape (REQ-1877): the text a surface
synthesizes from its own request, and the document a GraphQL client sends with its variables
(``api.data.graphql_plan``).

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
  its own. A shape that fails the proof is proven again with each value alone: one that still
  fails (an enum's name, a filter on a virtual column, which the compiler decides at compile
  time; a value an API source takes as a native argument, a directive's) decides the plan and
  stays in the key, and the others are bound. One with no value to bind, or with too many to
  try, is kept per text — each distinct request text compiled for itself;
- a string of decimal digits is probed with other decimal digits, and where the compiler binds the
  decimal it spells (a sized numeric's filter value, REQ-1961) the plan binds a request's own
  value as that decimal.
"""

# Requirements: REQ-1877, REQ-2404

from __future__ import annotations

import dataclasses
import functools
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from graphql import GraphQLSchema

from provisa.compiler.parser import parse_query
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


def _other_values(values: list[Value], taken: list[Any]) -> list[Value]:
    """A value of the same kind for every position, different from the request's own, from each
    other, and from everything the compiled statements already bind."""
    used: list[Any] = [*taken, *values]

    def _unused(candidates: Any) -> Value:
        for candidate in candidates:
            bound_as = [candidate]
            if isinstance(candidate, str) and _digits(candidate) is not None:
                bound_as.append(_digits(candidate))
            if not any(_same(u, b) for u in used for b in bound_as):
                used.extend(bound_as)
                return candidate
        raise AssertionError("unreachable: the candidate sequence is unbounded")

    def _ints(start: int) -> Any:
        step = 1 if start < _INT32_MAX - len(used) - 1 else -1
        k = 1
        while True:
            yield start + step * k
            k += 1

    def _floats(start: float) -> Any:
        k = 1
        while True:
            yield start + k + 0.5
            k += 1

    def _strings() -> Any:
        k = 0
        while True:
            yield f"zq{k}"
            k += 1

    def _decimal_strings() -> Any:
        k = 1
        while True:
            yield f"{k}.25"
            k += 1

    others: list[Value] = []
    for value in values:
        if isinstance(value, str) and _digits(value) is not None:
            others.append(_unused(_decimal_strings()))
        elif isinstance(value, str):
            others.append(_unused(_strings()))
        elif isinstance(value, int):
            others.append(_unused(_ints(value)))
        else:
            others.append(_unused(_floats(value)))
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
    """One shape's compiled statements and where a request's values are bound in them. ``beside``:
    what the caller reads off the text beside its statements (the endpoint's directives)."""

    beside: Any
    compiled: tuple[CompiledQuery, ...]
    slots: tuple[Slots, ...]

    def bound(self, values: list[Value]) -> "Planned":
        out = []
        for cq, slots in zip(self.compiled, self.slots):
            params = list(cq.params)
            for j, i, as_decimal in slots:
                params[j] = _as_bound(values[i], as_decimal)
            out.append(dataclasses.replace(cq, params=params))
        return Planned(self.beside, tuple(out))


@dataclass(frozen=True)
class Planned:
    """A request's compiled statements, and what was read off its text beside them."""

    beside: Any
    compiled: tuple[CompiledQuery, ...]


@dataclass(frozen=True)
class _PerText:
    """Kept under a shape that is not value-independent: its requests are kept per text."""


@dataclass(frozen=True)
class _Keyed:
    """Kept under a shape some of whose values decide its plan: their positions. The shape is then
    one for each set of those values, and the rest are bound."""

    positions: tuple[int, ...]


#: A shape that fails its proof is proven again with each of its values alone, to find the ones
#: that decide it, up to this many: each costs a compile, once per shape and schema generation.
_PROVEN_ALONE = 8

#: Compiles a text with its variables: the statements and what is read off the text beside them.
Compile = Callable[[str, dict[str, Any]], Planned]


class GraphQLShape:
    """One request's GraphQL text and variables as its shape and its values (module docstring)."""

    def __init__(self, slot: Callable[..., PlanSlot], text: str, variables: dict[str, Any]) -> None:
        self._text = text
        self._variables = variables
        # A block string's lines are read without the space around them: what it says is not the
        # value between its quotes.
        self._shape, in_text = ((text,), []) if '"""' in text else request_shape(text)
        self._skeleton, in_variables = variables_shape(variables)
        self._in_text = len(in_text)
        self._values = [*in_text, *in_variables]
        self._key = (self._shape, json.dumps(self._skeleton, sort_keys=True))
        self._slot = slot
        self._of_shape = slot("shape", self._key)
        self._of_text = slot("text", (text, json.dumps(variables, sort_keys=True)))

    def _of_keyed(self, keyed: _Keyed) -> PlanSlot:
        held = json.dumps([self._values[i] for i in keyed.positions])
        return self._slot("keyed", self._key, keyed.positions, held)

    def cached(self) -> Planned | None:
        """The request's plan where one is kept, its values bound."""
        kept = self._of_shape.cached()
        if isinstance(kept, _Keyed):
            kept = self._of_keyed(kept).cached()
        if isinstance(kept, _ShapePlan):
            return kept.bound(self._values)
        return self._of_text.cached() if isinstance(kept, _PerText) else None

    def planned(self, own: Callable[[], Planned], compile_text: Compile) -> Planned:
        """The request's plan, kept for its shape. ``own`` compiles this request; ``compile_text``
        compiles another of its shape, for the proof. A compilation to nothing is not kept."""
        made: list[Planned] = []

        def mine() -> Planned:
            if not made:
                made.append(own())
            return made[0]

        def plan_shape() -> tuple[_ShapePlan | _PerText | _Keyed, bool]:
            compiled = mine()
            if not compiled.compiled:
                return _PerText(), False
            every = tuple(range(len(self._values)))
            plan = self._proven(compiled, every, compile_text)
            if plan is not None:
                return plan, True
            if 1 < len(every) <= _PROVEN_ALONE:
                free = [i for i in every if self._proven(compiled, (i,), compile_text) is not None]
                if free:
                    return _Keyed(tuple(i for i in every if i not in free)), True
            self._of_text.keep(compiled)
            return _PerText(), True

        def plan_keyed(keyed: _Keyed) -> tuple[_ShapePlan | _PerText, bool]:
            compiled = mine()
            if not compiled.compiled:
                return _PerText(), False
            free = tuple(i for i in range(len(self._values)) if i not in keyed.positions)
            plan = self._proven(compiled, free, compile_text)
            if plan is None:
                self._of_text.keep(compiled)
            return plan or _PerText(), True

        def plan_text() -> tuple[Planned, bool]:
            compiled = mine()
            return compiled, bool(compiled.compiled)

        kept = planned_now(self._of_shape, plan_shape)
        if isinstance(kept, _Keyed):
            keyed = kept
            kept = planned_now(self._of_keyed(keyed), lambda: plan_keyed(keyed))
        if made:
            return made[0]
        if isinstance(kept, _ShapePlan):
            return kept.bound(self._values)
        return planned_now(self._of_text, plan_text)

    def _proven(
        self, own: Planned, positions: tuple[int, ...], compile_text: Compile
    ) -> _ShapePlan | None:
        """The shape's plan with the values at ``positions`` bound, or None when it is not proven
        independent of them."""
        if not positions:
            return _ShapePlan(own.beside, own.compiled, ((),) * len(own.compiled))
        taken = [p for cq in own.compiled for p in cq.params]
        mine = [self._values[i] for i in positions]
        others = _other_values(mine, [*taken, *self._values])
        all_others = list(self._values)
        for i, other in zip(positions, others):
            all_others[i] = other
        text = _text_with(self._shape, all_others[: self._in_text]) if self._in_text else self._text
        variables = _variables_with(self._skeleton, all_others[self._in_text :])
        try:
            twin = compile_text(text, variables)
        except Exception:  # allow-ble: REQ-1877, the schema or the compiler reads this shape differently for another value: it is kept per text, and no request is refused for its proof
            return None
        if len(twin.compiled) != len(own.compiled) or twin.beside != own.beside:
            return None
        seen: set[int] = set()
        all_slots: list[Slots] = []
        for cq, other in zip(own.compiled, twin.compiled):
            # Everything but the bound values must be identical: the statement, its columns, its
            # sources, the row limit applied after grouping, an API source's native arguments.
            if dataclasses.replace(other, params=cq.params) != cq:
                return None
            slots = _slots(cq.params, other.params, mine, others, seen)
            if slots is None:
                return None
            all_slots.append(tuple((j, positions[i], as_decimal) for j, i, as_decimal in slots))
        if len(seen) != len(positions):
            return None  # a value that reaches no parameter was consumed at compile time
        return _ShapePlan(own.beside, own.compiled, tuple(all_slots))


def _copies(compiled: tuple[CompiledQuery, ...]) -> list[CompiledQuery]:
    return [dataclasses.replace(cq, params=list(cq.params)) for cq in compiled]


def compile_generated_graphql(  # REQ-1877, REQ-1986
    state: Any,
    role_id: str,
    schema: GraphQLSchema,
    ctx: CompilationContext,
    gql_query: str,
    variables: dict[str, Any] | None = None,
    *,
    row_ids: bool = True,
) -> list[CompiledQuery]:
    """Parse, validate and compile synthesized GraphQL text with its ``variables`` — or bind the
    request's values into the plan kept for its shape (see the module docstring).

    Raises what ``parse_query`` raises for text the schema rejects (``GraphQLValidationError``, or
    graphql-core's ``GraphQLError`` for a syntax error) — the only failures a caller may answer
    with a 400. A rejected or empty compilation is not kept. Each caller gets its own
    bound-value lists. ``row_ids`` is the compiler's own (REQ-2405).
    """
    given = variables or {}
    shape = GraphQLShape(
        functools.partial(PlanSlot, state, _STAGE, role_id, row_ids, extra_anchors=(schema,)),
        gql_query,
        given,
    )

    def compile_text(text: str, values: dict[str, Any]) -> Planned:
        return Planned(
            None,
            tuple(compile_query(parse_query(schema, text, ctx=ctx), ctx, values, row_ids=row_ids)),
        )

    return _copies(shape.planned(lambda: compile_text(gql_query, given), compile_text).compiled)
