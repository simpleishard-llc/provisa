# Copyright (c) 2026 Kenneth Stott
# Canary: 387162b4-22f8-402f-b53d-b01c086fcfc8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a caller's statement names of one source alone: a command called in an expression, which is
a function of the command's source, and a type a source defines (REQ-870, REQ-1156).

Sent on as it is written, ``twice(x)`` is whatever function of that name the database that runs the
statement holds, and the one of them that fits ``x`` best. So each call is written as the one
function its command registers -- by its schema, each argument cast to the type that function is
declared with -- and the statement runs on the command's own source or not at all.

A cast to a source's type may run a function of the source: a domain's check, a composite's cast.
An enum's own input runs none, so a cast to an enum is served, of text alone, and only where the
source that declares the enum runs the statement."""

# Requirements: REQ-870, REQ-1156, REQ-1928

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

import sqlglot
import sqlglot.expressions as exp
from sqlglot.errors import SqlglotError

from provisa.compiler import shipped_functions as shipped
from provisa.compiler.called_functions import (
    Commands,
    Written,
    called_in_its_source,
    names_written_by,
    read_as_relation,
    unknown_type,
    written,
)
from provisa.compiler.rls import returns_rows
from provisa.compiler.sql_validator import ValidationViolation
from provisa.core.ir_types import is_ir_type
from provisa.transpiler.pg_forms_enum import SOURCE_CAST
from provisa.transpiler.server_functions import postgres_names_type

#: A type as a statement names it: its schema, None where it says none, and its name.
type Named = tuple[str | None, str]

#: The types an engine ships, by its dialect.
_SHIPPED_TYPES = {"duckdb": shipped.DUCKDB_TYPES, "clickhouse": shipped.CLICKHOUSE_TYPES}

#: The types of the extensions PostgreSQL ships with, whose casts are the extension's own.
_EXTENSION_TYPES = frozenset({"citext", "hstore", "ltree"})


@dataclass(frozen=True)
class Function:
    """A function a command registers: the source that holds it, its schema and its name."""

    source: str
    schema: str
    name: str


@dataclass(frozen=True)
class OfSources:
    """What a statement names of its sources: the functions of its commands, and the types no
    engine and no PostgreSQL ships."""

    functions: frozenset[Function] = frozenset()
    types: frozenset[Named] = frozenset()

    def __bool__(self) -> bool:
        return bool(self.functions or self.types)


@dataclass(frozen=True)
class Signature:
    """A function as its source's catalog declares it: what it takes, in order, by name (None for
    an argument with none) and type (None for one PostgreSQL settles by the value it is given),
    how many of the last have a default, and whether the last takes any number of values.
    ``both_ways``: whether a type is one that a written cast to it may run a function of the
    source's for a value of a type it is itself given for (:func:`given_as`)."""

    names: tuple[str | None, ...]
    types: tuple[str | None, ...]
    defaults: int = 0
    variadic: bool = False
    both_ways: tuple[bool, ...] = ()

    def takes(self, given: int) -> bool:
        if self.variadic:
            return given >= len(self.types) - 1 - self.defaults
        return len(self.types) - self.defaults <= given <= len(self.types)


def source_calls(tree: exp.Expr, commands: Commands) -> list[tuple[exp.Expr, list[dict]]]:
    """Each call in an expression of ``tree`` that is sent on to a source as the function a command
    registers, and the commands it may be. ``tree`` is judged (``refused_calls``): its role may use
    one of them."""
    found = []
    for call in tree.find_all(exp.Func):
        if read_as_relation(call):
            continue
        for name in names_written_by(call):
            of = [
                c
                for c in commands.named(name)
                if called_in_its_source(name, c) and any(c is u for u in commands.usable)
            ]
            if of:
                found.append((call, of))
                break
    return found


#: An argument given by its name: ``a => 1``, and PostgreSQL's older ``a := 1``.
_BY_NAME = (exp.Kwarg, exp.PropertyEQ)


def arguments(call: exp.Expr) -> list[exp.Expr]:
    """What ``call`` is given, in the order it is written to PostgreSQL."""
    if isinstance(call, exp.Anonymous):
        return list(call.expressions)
    given: list[exp.Expr] = []
    for key in call.arg_types:
        held = call.args.get(key)
        given += [
            a for a in (held if isinstance(held, list) else [held]) if isinstance(a, exp.Expr)
        ]
    return given


def _named_argument(argument: exp.Expr) -> str:
    """The name ``argument`` is given by, as PostgreSQL folds it."""
    name = argument.this
    return name.name if name.args.get("quoted") else name.name.lower()


def _type(said: str) -> exp.DataType:
    """The type PostgreSQL's catalog spells ``said``."""
    # REQ-913: template -- a type's name alone, as the catalog or the parser wrote it.
    return sqlglot.parse_one(f"CAST(NULL AS {said})", read="postgres").args["to"]


def of_type(value: exp.Expr, said: str | None) -> exp.Expr:
    """``value`` as one of the type the catalog spells ``said``; as it is where none is told."""
    return value if said is None else exp.Cast(this=value, to=_type(said))


def _is_row(value: exp.Expr) -> bool:
    """Whether ``value`` is a row written by its fields, ``ROW(1, 2)`` or ``(1, 2)``."""
    return isinstance(value, exp.Tuple) or (
        isinstance(value, exp.Anonymous) and value.name.lower() == "row"
    )


def _may_return_rows(node: exp.Expr) -> bool:
    """Whether ``node`` calls a function that returns rows, or a command's, which may."""
    return returns_rows(node) or (
        isinstance(node, exp.Anonymous) and isinstance(node.parent, exp.Dot)
    )


def _of_one_type(array: exp.Expr, said: str) -> exp.Expr:
    """``array`` where it is of the array type ``said``, and refused where it is of another: the
    larger of it and an empty one, which are to be of one type."""
    empty = of_type(exp.Literal.string("{}"), said)
    return exp.Anonymous(this="array_larger", expressions=[array, empty])


def given_as(value: exp.Expr, said: str | None, both_ways: bool = False) -> exp.Expr:
    """``value`` as one of the type the catalog spells ``said``, where PostgreSQL gives it for one
    unasked, as it does a function's argument; refused by it where only a written cast would, which
    may run a function of the source's. The branches of a CASE are brought to one type so, and it
    is planned as ``value`` alone. Where they are brought to the other's, the cast around it is
    PostgreSQL's own (bigint to integer), or, ``both_ways``, may not be: the comparison, never run,
    is then of arrays of one type or refused."""
    if said is None:
        return value
    untold = exp.Cast(this=exp.Null(), to=_type(said))
    if any(_may_return_rows(node) for node in value.walk()):
        # No CASE holds a function that returns rows; the elements of an array are brought to one
        # type too, and two arrays joined are.
        if said.endswith("[]"):
            joined = exp.Paren(this=exp.DPipe(this=value, expression=untold))
            return of_type(_of_one_type(joined, said) if both_ways else joined, said)
        held: exp.Expr = exp.Array(expressions=[value, untold])
        if both_ways:
            held = _of_one_type(held, f"{said}[]")
        first = exp.Literal.number(0)  # as sqlglot counts
        return of_type(exp.Bracket(this=exp.Paren(this=held), expressions=[first]), said)
    one = exp.Case(ifs=[exp.If(this=exp.true(), true=value)], default=untold)
    if not both_ways:
        return of_type(one, said)
    same = exp.EQ(
        this=exp.Cast(this=exp.Null(), to=_type(f"{said}[]")),
        expression=exp.Array(expressions=[one.copy()]),
    )
    return exp.Case(ifs=[exp.If(this=same, true=exp.Null())], default=one)


def write_as(
    call: exp.Expr, function: Function, signature: Signature | None, alone: bool = False
) -> None:
    """``call``, in place, as the call of ``function`` alone: by its schema, each argument of the
    type ``signature`` declares, so that no other function of its name fits better. None: its
    source holds one function of a name at most. ``alone``: so it does here, and a row written by
    its fields, which no CASE brings to a type, is given to it as it is."""
    given = []
    for at, argument in enumerate(arguments(call)):
        named = isinstance(argument, _BY_NAME)
        value = argument.expression if named else argument
        said, both_ways = None, False
        if signature is not None and not (signature.variadic and at >= len(signature.types) - 1):
            at = signature.names.index(_named_argument(argument)) if named else at
            said = None if alone and _is_row(value) else signature.types[at]
            both_ways = signature.both_ways[at]
        cast = given_as(value.copy(), said, both_ways)
        if named:
            cast = type(argument)(this=argument.this.copy(), expression=cast)
        given.append(cast)
    bound = exp.Anonymous(this=exp.to_identifier(function.name, quoted=True), expressions=given)
    held = call.parent
    if isinstance(held, exp.Dot) and held.expression is call:
        call = held
    call.replace(exp.Dot(this=exp.to_identifier(function.schema, quoted=True), expression=bound))


def fits(call: exp.Expr, signature: Signature) -> bool:
    """Whether ``signature`` takes what ``call`` is given: as many, by names it has."""
    given = arguments(call)
    by_name = [_named_argument(a) for a in given if isinstance(a, _BY_NAME)]
    return signature.takes(len(given)) and all(name in signature.names for name in by_name)


def _name(kind: exp.Expr | None) -> Named | None:
    """The type ``kind`` names; None for one built by its text, which says no more."""
    parts = list(kind.flatten()) if isinstance(kind, exp.Dot) else [kind]
    if not all(isinstance(part, exp.Identifier) for part in parts):
        return None
    # As PostgreSQL folds it.
    names = [p.name if p.args.get("quoted") else p.name.lower() for p in parts if p is not None]
    return (".".join(names[:-1]) or None), names[-1]


def _marked(call: exp.Expr) -> bool:
    """Whether ``call`` is the mark pgwire writes a cast to a source's enum as."""
    return isinstance(call, exp.Anonymous) and call.name.lower() == SOURCE_CAST


def _type_marked(call: exp.Expr) -> exp.DataType:
    return _type(call.expressions[1].this)


def _a_sources(data_type: exp.DataType) -> bool:
    """Whether ``data_type`` is one only a database defines."""
    if postgres_names_type(data_type):
        return False
    named = _name(data_type.args.get("kind"))
    if named is None or named[0] is not None:
        return True
    return named[1] not in _EXTENSION_TYPES and not is_ir_type(named[1])


def types_named(tree: exp.Expr) -> Iterator[tuple[exp.Expr, Named]]:
    """Each type of a database's own ``tree`` names, and the node that names it, the type pgwire
    marked among them."""
    for node in tree.find_all(exp.DataType, exp.Anonymous):
        if isinstance(node, exp.DataType):
            held = [node]
        elif _marked(node):
            held = list(_type_marked(node).find_all(exp.DataType))
        else:
            continue
        for data_type in held:
            if _a_sources(data_type):
                kind = data_type.args.get("kind")
                yield node, _name(kind) or (None, str(kind))


def _engine_reads(named: Named, dialect: str) -> bool:
    """Whether the engine of ``dialect``, PostgreSQL aside, ships the type ``named``, or sqlglot
    writes one of its own for it."""
    if named[0] is not None or dialect == "postgres":
        return False
    if named[1].lower() in _SHIPPED_TYPES.get(dialect, ()):
        return True
    try:
        built = exp.DataType.build(named[1], dialect=dialect)
    except (ValueError, SqlglotError):
        return False  # the reader knows no such type
    return built.this != exp.DataType.Type.USERDEFINED


def refused_types(
    tree: exp.Expr,
    casts: Sequence[exp.Expr],
    dialect: Callable[[], str],
    enum: Callable[[Named], Any],
) -> list[ValidationViolation]:
    """V009 for each type the statement ``tree`` names that is none of PostgreSQL's, the engine's
    (``dialect``), Provisa's, or an enum a source declares (``enum``). ``casts``: the types that
    are a registered table's row, V006's to refuse."""
    rows = {id(node) for node in casts}
    refused: dict[Named, ValidationViolation] = {}
    for node, named in types_named(tree):
        if id(node) in rows or enum(named) is not None or _engine_reads(named, dialect()):
            continue
        refused.setdefault(named, unknown_type(named[1]))
    return [*refused.values()]


def write_enums(tree: exp.Expr, enum: Callable[[Named], Any]) -> bool:
    """Each cast in ``tree`` to a source's enum, in place, as one of text to the enum by its
    schema: the enum's own input, which runs no function a cast to it from another type may.
    Whether it wrote one."""
    casts = [
        c for c in tree.find_all(exp.Cast, exp.Anonymous) if isinstance(c, exp.Cast) or _marked(c)
    ]
    wrote = False
    for cast in reversed(casts):  # inside out: each holds what it casts as written by then
        to = cast.to.copy() if isinstance(cast, exp.Cast) else _type_marked(cast)
        held = [(t, _name(t.args.get("kind"))) for t in to.find_all(exp.DataType) if _a_sources(t)]
        enums = [(t, enum(named)) for t, named in held if named is not None]
        enums = [(t, found) for t, found in enums if found is not None]
        if not enums:
            continue
        wrote = True
        for of, found in enums:
            kind = exp.Dot(
                this=exp.to_identifier(found.schema, quoted=True),
                expression=exp.to_identifier(found.name, quoted=True),
            )
            of.set("kind", kind)
        value = cast.this if isinstance(cast, exp.Cast) else cast.expressions[0]
        if not isinstance(value, (exp.Literal, exp.Null, exp.Parameter, exp.Placeholder)):
            text = "TEXT[]" if to.this == exp.DataType.Type.ARRAY else "TEXT"
            value.replace(exp.Cast(this=value.copy(), to=_type(text)))
        if isinstance(cast, exp.Cast):
            cast.set("to", to)
        else:
            cast.expressions[1].replace(exp.Literal.string(to.sql(dialect="postgres")))
    return wrote


def refused_where_it_runs(
    tree: exp.Expr,
    of: OfSources,
    source: str | None,
    holds: Callable[[Named], bool],
) -> list[ValidationViolation]:
    """V009 for each of ``of`` the governed statement ``tree`` still holds and that the place it is
    routed to does not: ``source``, None for the engine. ``holds``: whether a type is an enum of
    that source, or the engine's to answer."""
    refused: dict[str, ValidationViolation] = {}
    called = {
        (w.schema.name, w.name)
        for call in tree.find_all(exp.Anonymous)
        if (w := written(call)).schema is not None
    }
    for function in of.functions:
        if (function.schema, function.name) in called and function.source != source:
            refused[function.name] = ValidationViolation(
                "V009",
                f"command {function.name!r} is a function of its source, called in an expression "
                "only by a statement that source answers alone: read it in FROM "
                f"(SELECT * FROM {function.name}(...))",
            )
    if of.types:
        for _, named in types_named(tree):
            if named in of.types and not holds(named):
                refused.setdefault(f"type {named[1]}", unknown_type(named[1]))
    return [*refused.values()]


__all__ = [
    "Function",
    "OfSources",
    "Signature",
    "Written",
    "arguments",
    "fits",
    "refused_types",
    "refused_where_it_runs",
    "source_calls",
    "types_named",
    "write_as",
    "write_enums",
]
