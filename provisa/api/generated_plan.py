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
variables', in the skeleton's order. The variables themselves are taken by name, whatever order
they came in; an object in one keeps its keys' order, which the compiler reads (an ``order_by``'s
columns).

The plan is kept through ``pgwire.governed_plan`` — the store, key discipline (generation,
role) and invalidation every surface keeps a governed plan with — under its own stage, anchored
to the schema object the text was validated against. Governance of the compiled SQL stays the
compiled stage's own kept plan (``_govern_and_route_compiled``), which is keyed on that one
parameterized statement.

What makes a value safe to take out of the shape:

- only a literal whose reading cannot depend on its content is a value: a 32-bit integer, a float,
  a string with no quote, backslash or newline. Anything else (a larger integer, which the schema's
  ``Int`` rejects; ``007``, which GraphQL's grammar rejects) stays in the shape verbatim, so it is
  validated and compiled for itself. An ISO date or timestamp is a value of its own kind (REQ-1877,
  amended 2026-12-14): compared with a column of a registered type it is bound as that type; one the
  compiler writes into the statement as a ``TIMESTAMP`` literal (text compared with a column of no
  registered type) fails the proof below and stays in the key;
- a shape is kept as one plan only after it is PROVEN value-independent: the text is compiled a
  second time with a different value in every position, and the two results must be the same
  statement, with every value found in the parameter list exactly where the other compile has
  its own. A shape that fails the proof is proven again with each value alone: one that still
  fails (an enum's name, a filter on a virtual column, which the compiler decides at compile
  time; a value an API source takes as a native argument, a directive's) decides the plan and
  stays in the key, and the others are bound. One with no value to bind, or with too many to
  try, is kept per text — each distinct request text compiled for itself;
- one value can reach several conditions (a variable used twice): the compiler records each use it
  made of it (``params.recorded_uses``), and one use it read, to fold a comparison or to write the
  value itself, makes the value one that decides the plan, though the others were bound;
- a value is bound by the step the compiler bound the first one by (``CompiledQuery.value_reads``):
  a sized numeric's filter value as the decimal its digits spell (REQ-1961), a timestamp's as
  every engine's cast reads it, a nested limit or offset refused below zero. A value the step
  refuses is refused as its own compile refuses it.
"""

# Requirements: REQ-1877, REQ-2404

from __future__ import annotations

import dataclasses
import functools
import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from decimal import Decimal
from itertools import count, islice
from typing import Any

from graphql import GraphQLError, GraphQLSchema

from provisa.compiler.params import ValueRead, recorded_uses
from provisa.compiler.conditional_selection import selected
from provisa.compiler.parser import (
    GraphQLValidationError,
    coerce_variable_defaults,
    parse_query,
)
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_types import CompilationContext, CompiledQuery
from provisa.compiler.sql_where import _ISO_DATE_RE, decimal_digits
from provisa.pgwire.governed_plan import PlanSlot, planned_now

_STAGE = "generated-graphql"
_INT32_MIN, _INT32_MAX = -(2**31), 2**31 - 1

# A string with nothing that needs escaping and nothing GraphQL's grammar refuses in one, or a
# number as that grammar writes one, that is not part of a name.
_LITERAL = re.compile(
    r'"[^"\\\x00-\x08\x0a-\x1f\ud800-\udfff]*"'
    r"|(?<![A-Za-z0-9_.\"])-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?(?![A-Za-z0-9_.\"])"
)
# Stands where a value was, in a shape: NUL (never in a shape otherwise) + the value's kind.
_MARK = "\x00"

Value = int | float | str


def _value_of(token: str) -> Value | None:
    """The value a literal token carries, or None when it stays in the shape."""
    if token.startswith('"'):
        return token[1:-1]
    if "." in token or "e" in token or "E" in token:
        return float(token)
    number = int(token)
    return number if _INT32_MIN <= number <= _INT32_MAX else None


def _kind(value: Value) -> str:
    """``d`` an ISO date or timestamp, which the compiler may write into a statement where it binds
    other text; ``s`` other text; ``i`` and ``f`` a whole and a fractional number."""
    if isinstance(value, str):
        return "d" if _ISO_DATE_RE.match(value) else "s"
    return "i" if isinstance(value, int) else "f"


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
        return leaf
    if isinstance(leaf, int):
        return leaf if _INT32_MIN <= leaf <= _INT32_MAX else None
    return leaf


def variables_shape(variables: Any) -> tuple[Any, list[Value]]:
    """The variables' skeleton — each value leaf replaced by its kind's mark — and the values, in
    the skeleton's order: the variables by name, an object's keys as the request wrote them."""
    values: list[Value] = []

    def _walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {key: _walk(item) for key, item in node.items()}
        if isinstance(node, list):
            return [_walk(item) for item in node]
        value = _leaf_value(node)
        if value is None:
            return node
        values.append(value)
        return _MARK + _kind(value)

    return _walk(_by_name(variables)), values


def _by_name(variables: dict[str, Any]) -> dict[str, Any]:
    """``variables`` in their names' order: the query takes each by its name."""
    return {name: variables[name] for name in sorted(variables)}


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
    if _ISO_DATE_RE.match(value):
        # The same form in another leap year: a date of its kind, read as its kind is.
        return (f"{2000 + 4 * k:04d}{value[4:]}" for k in range(1, 2000))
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


def _bound(value: Value, read: ValueRead | None) -> Any:  # noqa: ANN401 -- any bound value
    """A request's value as its slot binds it. Raises ValueError, as the compiler does, for one
    the slot's ``read`` refuses."""
    return value if read is None else read(value)


def _binds(value: Value, read: ValueRead | None, bound: Any) -> bool:  # noqa: ANN401
    """Whether ``value`` in a slot of ``read`` is bound as ``bound``."""
    try:
        return _same(_bound(value, read), bound)
    except ValueError:
        return False  # a value of another slot, which this one does not take


#: (index in the parameter list, index in the values, how the value is read to be bound)
Slots = tuple[tuple[int, int, ValueRead | None], ...]


def _slots(
    own: CompiledQuery,
    other: CompiledQuery,
    values: list[Value],
    others: list[Value],
    seen: set[int],
) -> Slots | None:
    """Where each value sits in a statement's parameter list, read off two compiles of one shape;
    None when the two lists do not differ exactly by the values."""
    if len(own.params) != len(other.params):
        return None
    reads = dict(own.value_reads)
    slots: list[tuple[int, int, ValueRead | None]] = []
    for j, (a, b) in enumerate(zip(own.params, other.params)):
        read = reads.get(j)
        i = next((i for i, probe in enumerate(others) if _binds(probe, read, b)), None)
        if i is None:
            if not _same(a, b):
                return None
            continue
        if not _binds(values[i], read, a):
            return None
        slots.append((j, i, read))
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
            for j, i, read in slots:
                params[j] = _bound(values[i], read)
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
        self._key = (self._shape, json.dumps(self._skeleton))
        self._slot = slot
        self._of_shape = slot("shape", self._key)
        self._of_text = slot("text", (text, json.dumps(_by_name(variables))))

    def _of_keyed(self, keyed: _Keyed) -> PlanSlot:
        held = json.dumps([self._values[i] for i in keyed.positions])
        return self._slot("keyed", self._key, keyed.positions, held)

    def cached(self) -> Planned | None:
        """The request's plan where one is kept, its values bound. None for a value the plan
        refuses: :meth:`planned` refuses it, where a request with no plan is compiled."""
        kept = self._of_shape.cached()
        if isinstance(kept, _Keyed):
            kept = self._of_keyed(kept).cached()
        if isinstance(kept, _ShapePlan):
            try:
                return kept.bound(self._values)
            except ValueError:
                return None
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
        if others is None:
            return None  # nothing to prove it with
        all_others = list(self._values)
        for i, other in zip(positions, others):
            all_others[i] = other
        text = _text_with(self._shape, all_others[: self._in_text]) if self._in_text else self._text
        variables = _variables_with(self._skeleton, all_others[self._in_text :])
        with recorded_uses() as uses:
            try:
                twin = compile_text(text, variables)
            except (GraphQLValidationError, GraphQLError, ValueError):
                # REQ-1877: the schema or the compiler reads this shape differently for another
                # value: it is kept per text, and no request is refused for its proof. Anything
                # else, the request's own deadline included, is the request's failure.
                return None
        if any(_same(use.value, other) for use in uses.deciding() for other in others):
            return None  # the compiler read that value, though it may bind it at another place
        if len(twin.compiled) != len(own.compiled) or twin.beside != own.beside:
            return None
        seen: set[int] = set()
        all_slots: list[Slots] = []
        for cq, other in zip(own.compiled, twin.compiled):
            # Everything but the bound values must be identical: the statement, its columns, its
            # sources, the row limit applied after grouping, an API source's native arguments, how
            # each value is read.
            if dataclasses.replace(other, params=cq.params) != cq:
                return None
            slots = _slots(cq, other, mine, others, seen)
            if slots is None:
                return None
            all_slots.append(tuple((j, positions[i], read) for j, i, read in slots))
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
    # The caller read the schema and the context before these slots are made: both anchor what they
    # keep, so a plan of ones a rebuild has since replaced answers no later request.
    shape = GraphQLShape(
        functools.partial(
            PlanSlot,
            state,
            _STAGE,
            role_id,
            row_ids,
            ctx.exact_decimals,
            held=(schema, ctx),
            statement=gql_query,
        ),
        gql_query,
        given,
    )

    def compile_text(text: str, values: dict[str, Any]) -> Planned:
        document = parse_query(schema, text, ctx=ctx)
        document = selected(document, coerce_variable_defaults(document, values))
        return Planned(None, tuple(compile_query(document, ctx, values, row_ids=row_ids)))

    from provisa.audit.graphql import unoffered_writes_recorded

    with unoffered_writes_recorded(gql_query, role_id, ctx, state):  # REQ-1386
        planned = shape.planned(lambda: compile_text(gql_query, given), compile_text)
    return _copies(planned.compiled)
