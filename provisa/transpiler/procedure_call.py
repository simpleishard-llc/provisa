# Copyright (c) 2026 Kenneth Stott
# Canary: 3c4426e2-e8f6-4972-ad9d-75fe168f9ae9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The call of a stored procedure, in the form its source's dialect requires (REQ-205, amended
2026-11-19): CALL in PostgreSQL, MySQL, MariaDB and Db2, EXEC in SQL Server and Sybase, and a
procedure call in a block in Oracle. Never ``SELECT * FROM``.

The call is a tree written at the one render, each value a parameter the driver binds (REQ-913).
What an OUT parameter is given differs by source, and so does how its value comes back:

- PostgreSQL takes NULL in its place, and CALL answers the OUT values as one row.
- MySQL takes a session variable, read by a SELECT after the call on the same connection.
- SQL Server and Sybase take a variable the same batch declares and then selects.
- Oracle and Db2 take a bound variable of the driver's (:attr:`ProcedureCall.outputs`).
"""

# Requirements: REQ-205, REQ-913

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

import sqlglot.expressions as exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.errors import SqlglotError

from provisa.core.procedure import INOUT, OUT, ProcedureParameter, is_the_databases_own
import provisa.db2.dialect  # noqa: F401 -- the db2 dialect a call is written in
from provisa.transpiler import bind_style
from provisa.transpiler.bind_style import BindStyle, BoundStatement
from provisa.transpiler.sqlglot_nodes import ProcedureBatch, ProcedureInvocation
from provisa.transpiler.transpile import Lowered


class ProcedureCallRefused(ValueError):
    """A call of a procedure that cannot be written, said naming what is wrong."""


@dataclass(frozen=True)
class Output:
    """A parameter a driver binds a variable of its own for: where it stands among the call's
    values, its name, and its type as the source names it."""

    index: int
    name: str
    type: str


@dataclass(frozen=True)
class _Step:
    """One statement of a call and its values, ``$1`` first."""

    tree: exp.Expr
    values: tuple[object, ...] = ()


@dataclass(frozen=True)
class ProcedureCall:
    """One call of a procedure, for a driver to run on one connection (``call_procedure``)."""

    dialect: str
    procedure: exp.Table
    call: _Step
    before: tuple[_Step, ...] = ()
    #: Reads the OUT values when the call itself returned no result set.
    after: _Step | None = None
    outputs: tuple[Output, ...] = ()

    def _bound(self, step: _Step, style: BindStyle) -> BoundStatement:
        bound = Lowered(step.tree, self.dialect).bound(style, step.values)
        return replace(bound, of_a_role=True)  # REQ-2152: its body's names are the source's

    def statement(self, style: BindStyle) -> BoundStatement:
        """The call itself, written for a driver of ``style``."""
        return self._bound(self.call, style)

    def first(self, style: BindStyle) -> list[BoundStatement]:
        """What runs before the call, on its connection."""
        return [self._bound(step, style) for step in self.before]

    def last(self, style: BindStyle) -> BoundStatement | None:
        """What reads the OUT values after the call, on its connection; None: nothing does."""
        return None if self.after is None else self._bound(self.after, style)

    @property
    def name(self) -> str:
        """The procedure's qualified name, as its dialect writes it."""
        return Lowered(self.procedure, self.dialect).text()


def _parameter(number: int) -> exp.Parameter:
    return exp.Parameter(this=exp.Literal.number(number))


def _variable(number: int) -> exp.Var:
    """The ``@`` variable an OUT parameter is given: named by its place, never by its name."""
    return exp.var(f"@provisa_out{number}")


_IDENTIFIER = r'(?:"(?:[^"]|"")+"|[^\W\d][\w$#@]*)'
#: The whole of a type: a name, qualified or quoted, or words (``double precision``), then its size,
#: the words after that (``timestamp(3) with time zone``), and its array marks.
_TYPE = re.compile(
    rf"(?P<base>(?P<name>{_IDENTIFIER}(?:\.{_IDENTIFIER})*)(?P<words>(?: [A-Za-z]+)*))"
    r"(?P<size>\((?:max|\d+(?:, ?-?\d+)?)\)(?P<after>(?: [A-Za-z]+)*))?(?P<array>(?:\[\])*)",
    re.IGNORECASE,
)
#: The types whose names are words.
_WORDED = frozenset(
    {
        "bit varying",
        "character varying",
        "double precision",
        "time with time zone",
        "time without time zone",
        "timestamp with time zone",
        "timestamp without time zone",
    }
)
#: PostgreSQL's types that hold one character or bit when named bare, by the name that bounds
#: nothing: its catalog keeps no length of a procedure's parameter, which takes any.
_UNBOUNDED = {
    "character": "bpchar",
    "char": "bpchar",
    "bpchar": "bpchar",
    "bit": '"bit"',
    "bit varying": "varbit",
}


def _typed(parameter: ProcedureParameter, dialect: str) -> exp.DataType:
    """The parameter's type, read as a type: text that is not one, whole, is refused, not written."""
    text = parameter.type
    shape = _TYPE.fullmatch(text)
    words = "" if shape is None else shape["words"] + (shape["after"] or "")
    if shape is None or (words and (shape["name"] + words).lower() not in _WORDED):
        raise ProcedureCallRefused(f"parameter {parameter.name!r}: {text!r} is not a type")
    if dialect == "postgres" and shape["size"] is None and shape["base"].lower() in _UNBOUNDED:
        return _as_written(_UNBOUNDED[shape["base"].lower()] + shape["array"])
    try:
        return exp.DataType.build(text, dialect=dialect)
    except SqlglotError:
        # A type of the source's own (an enum, a domain), or one SQLGlot does not know.
        return _as_written(text)


def _as_written(name: str) -> exp.DataType:
    return exp.DataType(this=exp.DataType.Type.USERDEFINED, kind=name)


def _invocation(procedure: exp.Table, form: str, arguments: list[exp.Expr]) -> ProcedureInvocation:
    return ProcedureInvocation(this=procedure.copy(), expressions=arguments, form=form)


_Given = list[tuple[ProcedureParameter, object]]  # object-ok: an argument's value is any JSON


def _postgres(procedure: exp.Table, given: _Given) -> ProcedureCall:
    """Each argument cast to its parameter's type: PostgreSQL finds a procedure by its arguments'
    types, and the driver's choice for a value (a double for a numeric) may name none."""
    values: list[object] = []
    arguments: list[exp.Expr] = []
    for parameter, value in given:
        argument: exp.Expr = exp.Null()
        if parameter.takes_value:
            values.append(value)
            argument = _parameter(len(values))
        arguments.append(exp.Cast(this=argument, to=_typed(parameter, "postgres")))
    call = _Step(_invocation(procedure, "call", arguments), tuple(values))
    return ProcedureCall("postgres", procedure, call)


def _selected(given: _Given) -> exp.Select | None:
    """The OUT variables read as one row named by their parameters; None when there are none."""
    read = [
        exp.alias_(_variable(at), exp.to_identifier(p.name, quoted=True))
        for at, (p, _value) in enumerate(given, start=1)
        if p.gives_value
    ]
    return exp.Select(expressions=read) if read else None


def _mysql(procedure: exp.Table, given: _Given) -> ProcedureCall:
    before: list[_Step] = []
    values: list[object] = []
    arguments: list[exp.Expr] = []
    for at, (parameter, value) in enumerate(given, start=1):
        if not parameter.gives_value:
            values.append(value)
            arguments.append(_parameter(len(values)))
            continue
        arguments.append(_variable(at))
        if parameter.mode == INOUT:
            # An OUT one is set NULL by the server as the procedure begins.
            held = exp.EQ(this=_variable(at), expression=_parameter(1))
            before.append(_Step(exp.Set(expressions=[exp.SetItem(this=held)]), (value,)))
    read = _selected(given)
    return ProcedureCall(
        "mysql",
        procedure,
        _Step(_invocation(procedure, "call", arguments), tuple(values)),
        before=tuple(before),
        after=None if read is None else _Step(read),
    )


def _tsql(procedure: exp.Table, given: _Given) -> ProcedureCall:
    """One batch: the variables declared, the INOUT ones set, the procedure run, and the
    variables selected. A parameter of T-SQL's that gives a value takes one too."""
    declared: list[exp.Expr] = []
    held: list[exp.Expr] = []
    values: list[object] = []
    arguments: list[exp.Expr] = []
    for at, (parameter, value) in enumerate(given, start=1):
        if not parameter.gives_value:
            continue
        declared.append(exp.DeclareItem(this=[_variable(at)], kind=_typed(parameter, "tsql")))
        if parameter.mode == INOUT:
            values.append(value)
            held.append(exp.EQ(this=_variable(at), expression=_parameter(len(values))))
    for at, (parameter, value) in enumerate(given, start=1):
        if parameter.gives_value:
            arguments.append(exp.alias_(_variable(at), "OUTPUT"))
        else:
            values.append(value)
            arguments.append(_parameter(len(values)))
    run = _invocation(procedure, "exec", arguments)
    read = _selected(given)
    if read is None:
        return ProcedureCall("tsql", procedure, _Step(run, tuple(values)))
    batch = ProcedureBatch(
        this=run,
        declared=declared,
        held=exp.Select(expressions=held) if held else None,
        read=read,
    )
    return ProcedureCall("tsql", procedure, _Step(batch, tuple(values)))


def _driver_bound(dialect: str, form: str) -> Callable[[exp.Table, _Given], ProcedureCall]:
    """Every parameter bound, an OUT one to a variable of the driver's."""

    def build(procedure: exp.Table, given: _Given) -> ProcedureCall:
        arguments: list[exp.Expr] = [_parameter(at + 1) for at in range(len(given))]
        return ProcedureCall(
            dialect,
            procedure,
            _Step(_invocation(procedure, form, arguments), tuple(value for _p, value in given)),
            outputs=tuple(
                Output(at, p.name, p.type) for at, (p, _v) in enumerate(given) if p.gives_value
            ),
        )

    return build


#: The dialects a stored procedure is called in.
_BUILDERS: dict[str, Callable[[exp.Table, _Given], ProcedureCall]] = {
    "postgres": _postgres,
    "mysql": _mysql,
    "db2": _driver_bound("db2", "call"),
    "tsql": _tsql,
    "oracle": _driver_bound("oracle", "block"),
}
DIALECTS = frozenset(_BUILDERS)


def procedure_call(
    dialect: str,
    schema: str,
    name: str,
    parameters: tuple[ProcedureParameter, ...],
    given: Mapping[str, Any],
) -> ProcedureCall:
    """The call of ``schema.name`` in ``dialect`` with ``given``, its arguments by name. An INOUT
    parameter left out starts NULL; an IN one left out is refused."""
    if is_the_databases_own(dialect, schema):
        raise ProcedureCallRefused(
            f"procedure {schema}.{name} is the database's own, which no command calls"
        )
    build = _BUILDERS.get(dialect)
    if build is None:
        raise ProcedureCallRefused(
            f"a stored procedure is not called on a {dialect} source; it is on "
            f"{', '.join(sorted(DIALECTS))}"
        )
    unknown = sorted(set(given) - {p.name for p in parameters if p.takes_value})
    if unknown:
        raise ProcedureCallRefused(f"procedure {name!r} takes no argument {', '.join(unknown)}")
    placed: _Given = []
    for parameter in parameters:
        if parameter.mode == OUT:
            placed.append((parameter, None))
        elif parameter.name in given:
            placed.append((parameter, given[parameter.name]))
        elif parameter.mode == INOUT:
            placed.append((parameter, None))
        else:
            raise ProcedureCallRefused(f"procedure {name!r} needs argument {parameter.name!r}")
    table = exp.Table(
        this=exp.to_identifier(name, quoted=True), db=exp.to_identifier(schema, quoted=True)
    )
    return build(table, placed)


# -- the writers ------------------------------------------------------------------------------------


def _invocation_sql(self: Any, node: ProcedureInvocation) -> str:  # noqa: ANN401 -- the generator
    procedure = self.sql(node, "this")
    form = node.text("form")
    # REQ-913: writer -- a procedure's call, which SQLGlot reads only as a Command, written once at
    # emission around its name and argument nodes.
    if form == "exec":
        given = [
            f"{self.sql(a.this)} OUTPUT" if isinstance(a, exp.Alias) else self.sql(a)
            for a in node.expressions
        ]
        return " ".join(part for part in ("EXEC", procedure, ", ".join(given)) if part)
    given = [self.sql(argument) for argument in node.expressions]
    called = f"{procedure}({', '.join(given)})"
    # REQ-913: writer -- the same call, as the block Oracle runs it in or as CALL.
    return f"BEGIN {called}; END;" if form == "block" else f"CALL {called}"


def _batch_sql(self: Any, node: ProcedureBatch) -> str:  # noqa: ANN401 -- the generator
    declared = ", ".join(
        f"{self.sql(item.this[0])} {self.sql(item, 'kind')}" for item in node.args["declared"]
    )
    parts = (f"DECLARE {declared}", self.sql(node, "held"), self.sql(node, "this"))
    # REQ-913: writer -- a T-SQL batch of statement nodes, which SQLGlot has no node of. Its
    # statements are parted by a line break: Sybase takes no semicolon between them.
    return "\n".join(part for part in (*parts, self.sql(node, "read")) if part)


for _name in _BUILDERS:
    bind_style.register_writer(
        type(Dialect.get_or_raise(_name)), ProcedureInvocation, _invocation_sql
    )
bind_style.register_writer(type(Dialect.get_or_raise("tsql")), ProcedureBatch, _batch_sql)

__all__ = ["DIALECTS", "Output", "ProcedureCall", "ProcedureCallRefused", "procedure_call"]
