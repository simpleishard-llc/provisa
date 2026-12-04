# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0e7d2c-9a41-4f63-b8e2-3c7f10d6a958
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A driver's bind style applied on the statement tree at the one render (REQ-913).

The transpiler writes a statement once (``transpile._written``). Given the target driver's
:class:`BindStyle`, that render writes each parameter node (``exp.Parameter`` ``$N``, or an
``exp.Placeholder``) in the driver's form and hands back a :class:`BoundStatement`: the text and
the values in the order the driver binds them. A named style (``%(pN)s``, ``:pN``, ``{pN:Type}``)
binds by number; a positional one (``?``, ``%s``, ``:k``) binds by occurrence in the written text,
a repeated or out-of-order ``$N`` repeating or moving its value.

The wrappers a driver runs a statement in are tree wrappers applied before that render:
:func:`factored_select` (the Oracle Arrow cast select and the zoned select), :func:`trino_ctas`
(the CTAS result redirect) and :func:`execute_immediate` (Trino's ``EXECUTE IMMEDIATE ... USING``).
Each writes what the driver's text form wrote. Their writer nodes are written only by this
module's generator (:func:`bound_text`).
"""

# Requirements: REQ-913

from __future__ import annotations

import functools
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar

import sqlglot.expressions as exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.dialects.hive import Hive
from sqlglot.dialects.trino import Trino
from sqlglot.generator import Generator
from sqlglot.generators.athena import (  # pyright: ignore[reportPrivateUsage]
    AthenaGenerator,
    AthenaTrinoGenerator,
    _generate_as_hive,
    _HiveGenerator,
)

from provisa.compiler.params import ParametersDoNotFit


@dataclass(frozen=True)
class BindStyle:
    """How a driver takes a statement's values.

    ``placeholder(n, value)`` is the text a parameter is written as: ``n`` is the parameter's
    number for a named style and its occurrence (1-based) for a positional one. A style whose
    driver formats the statement (pyformat, format) doubles every literal ``%``; SQLAlchemy's
    ``text()`` reads ``:name`` inside quotes too, so its style writes a quoted colon ``\\:``.
    ``literal`` is set for a style whose values are written into the statement as literals by the
    :func:`execute_immediate` wrapper instead of being sent beside it."""

    name: str
    positional: bool
    placeholder: Callable[[int, object], str] = field(compare=False)
    percent_escaped: bool = False
    colons_escaped: bool = False
    literal: Callable[[object], str] | None = field(default=None, compare=False)


def _pyformat(n: int, _value: object) -> str:  # object-ok: any bound value
    return f"%(p{n})s"


def _colon_named(n: int, _value: object) -> str:  # object-ok: any bound value
    return f":p{n}"


def _qmark(_k: int, _value: object) -> str:  # object-ok: any bound value
    return "?"


def _format(_k: int, _value: object) -> str:  # object-ok: any bound value
    return "%s"


def _numeric(k: int, _value: object) -> str:  # object-ok: any bound value
    return f":{k}"


#: psycopg and PyAthena: ``%(pN)s`` by name, a literal ``%`` doubled.
PYFORMAT = BindStyle("pyformat", positional=False, placeholder=_pyformat, percent_escaped=True)
#: clickhouse-connect's client-side ``%(pN)s`` by name, as the ClickHouse driver writes it today
#: (no ``%`` doubled).
CLICKHOUSE_CONNECT = BindStyle("clickhouse_connect", positional=False, placeholder=_pyformat)
#: SQLAlchemy ``text()``: ``:pN`` by name, a colon inside quotes written ``\\:``.
NAMED = BindStyle("named", positional=False, placeholder=_colon_named, colons_escaped=True)
#: The Trino client, pyodbc (SQL Server): ``?`` by occurrence.
QMARK = BindStyle("qmark", positional=True, placeholder=_qmark)
#: MySQL drivers: ``%s`` by occurrence, a literal ``%`` doubled.
FORMAT = BindStyle("format", positional=True, placeholder=_format, percent_escaped=True)
#: python-oracledb: ``:k`` for the k-th occurrence.
NUMERIC = BindStyle("numeric", positional=True, placeholder=_numeric)


@functools.cache
def clickhouse_typed(type_of: Callable[[object], str]) -> BindStyle:
    """ClickHouse server-side parameters: ``{pN:Type}`` by name, ``Type`` the ClickHouse type
    ``type_of`` names for the value (the driver's own type mapping)."""

    def typed(n: int, value: object) -> str:  # object-ok: any bound value
        return f"{{p{n}:{type_of(value)}}}"

    return BindStyle("clickhouse", positional=False, placeholder=typed)


@functools.cache
def trino_execute_immediate(literal: Callable[[object], str]) -> BindStyle:
    """Trino over Flight: ``?`` by occurrence inside ``EXECUTE IMMEDIATE '...' USING``, each
    value written as the literal ``literal`` gives it (the Trino client's own rendering), so the
    statement carries its values. Used with the :func:`execute_immediate` wrapper."""
    return BindStyle("execute_immediate", positional=True, placeholder=_qmark, literal=literal)


@dataclass(frozen=True)
class BoundStatement:
    """A statement written for a driver: its text, and its values in the order the driver binds
    them (by occurrence for a positional style; ``p1`` to ``pN`` for a named one)."""

    text: str
    values: tuple[object, ...]
    style: BindStyle

    @property
    def parameters(self) -> list[object] | dict[str, object]:
        """The values as the driver takes them: a list for a positional style, ``{"pN": value}``
        for a named one."""
        if self.style.positional:
            return list(self.values)
        return {f"p{n}": value for n, value in enumerate(self.values, start=1)}


# -- writer nodes -------------------------------------------------------------------------------


class Statement(exp.Expression):
    """A whole statement inside a wrapper, written as it is written at the root (its own
    preprocessing, and on Trino its routine definitions ahead of it)."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True}


class Form(exp.Expression):
    """A column read through a form authored over ``{col}`` (a driver's in-database cast,
    ``ir_types.landing_form``): ``form`` is the text, ``this`` the column node it is written
    around."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True, "form": True}


class FactoredAlias(exp.TableAlias):
    """A subquery factoring's name and column list, written ``name (c0, c1)`` as the drivers'
    factored selects write it."""


class BareIdentifier(exp.Identifier):
    """A name a driver's wrapper writes as it is, never quoted (the factored selects' relation
    and column names), whatever the statement's own identifiers are written as."""


def _bare_column(name: str) -> exp.Column:
    return exp.Column(this=BareIdentifier(this=name))


class ResultProperty(exp.Property):
    """A Trino table property written ``name = value``, as the CTAS redirect writes it."""


class ExecuteImmediate(exp.Expression):
    """Trino's ``EXECUTE IMMEDIATE '<statement>' USING <values>``: ``this`` is the statement
    (:class:`Statement`), its parameters written ``?`` and its values as literals."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True}


# -- wrappers -----------------------------------------------------------------------------------

#: The column names a factored select gives the wrapped statement's columns.
_FACTORED_COLUMN = "c{}"
#: The zoned select's cast: a TIMESTAMP WITH TIME ZONE as its instant in the session's zone.
ZONED_FORM = "CAST({col} AS TIMESTAMP WITH LOCAL TIME ZONE)"
#: The relation the zoned select reads the wrapped statement from (``zoned._ZONED_FROM``).
ZONED_RELATION = "provisa_zoned"
#: The relation the Oracle Arrow cast select reads it from (``oracle_arrow._CAST_FROM``).
CAST_RELATION = "provisa_read"


def factored_select(tree: exp.Expr, relation: str, forms: Sequence[str | None]) -> exp.Expr:
    """``tree`` read through a subquery factoring named ``relation`` whose columns are ``c0``,
    ``c1`` ..., each column read through its form over ``{col}`` (None: as it is) and named as
    in the factoring; ``tree`` itself when no column has a form."""
    if not any(forms):
        return tree
    names = [_FACTORED_COLUMN.format(i) for i in range(len(forms))]
    items: list[exp.Expr] = [
        _bare_column(name)
        if form is None
        else exp.alias_(Form(this=_bare_column(name), form=form), BareIdentifier(this=name))
        for name, form in zip(names, forms)
    ]
    alias = FactoredAlias(
        this=BareIdentifier(this=relation), columns=[BareIdentifier(this=n) for n in names]
    )
    cte = exp.CTE(this=Statement(this=tree), alias=alias)
    source = exp.Table(this=BareIdentifier(this=relation))
    select = exp.Select(expressions=items).from_(source, copy=False)
    select.set("with_", exp.With(expressions=[cte]))
    return select


def oracle_cast_select(tree: exp.Expr, forms: Sequence[str | None]) -> exp.Expr:
    """The Oracle Arrow read's cast select (``oracle_arrow._cast_select``): each column with a
    form cast in the database."""
    return factored_select(tree, CAST_RELATION, forms)


def zoned_select(tree: exp.Expr, zoned: Sequence[bool]) -> exp.Expr:
    """The zoned select (``zoned._zoned_select``): each zoned column cast to TIMESTAMP WITH
    LOCAL TIME ZONE in the database."""
    return factored_select(tree, ZONED_RELATION, [ZONED_FORM if z else None for z in zoned])


def trino_ctas(tree: exp.Expr, table: exp.Table, file_format: str, location: str) -> exp.Create:
    """The CTAS result redirect (``trino_write.execute_ctas_redirect``): ``tree``'s rows written
    to ``table`` in ``file_format`` at ``location``."""
    properties = exp.Properties(
        expressions=[
            ResultProperty(this=exp.var("format"), value=exp.Literal.string(file_format)),
            ResultProperty(this=exp.var("location"), value=exp.Literal.string(location)),
        ]
    )
    return exp.Create(
        this=table, kind="TABLE", properties=properties, expression=Statement(this=tree)
    )


def execute_immediate(tree: exp.Expr) -> ExecuteImmediate:
    """``tree`` run as Trino's ``EXECUTE IMMEDIATE`` with its values as literals
    (``trino_flight.bound_statement``); written with :func:`trino_execute_immediate`'s style.
    A statement written with no values is written as itself."""
    return ExecuteImmediate(this=Statement(this=tree))


# -- the bound render ---------------------------------------------------------------------------

# A positional parameter is written first as a marker naming its write: the generator writes a
# node's children in an order of its own (a WITH clause after the body it heads), so the order the
# values bind in is read from the written text. The marker's characters are private-use code
# points; a statement whose own text holds a marker is refused by the count check in _resolved.
_MARK_OPEN, _MARK_CLOSE = "", ""
_MARK = re.compile(f"{_MARK_OPEN}(\\d+){_MARK_CLOSE}")

#: The nodes whose own text a ``%`` or a quoted colon can sit in.
_PERCENT_LEAVES = (
    exp.Literal,
    exp.Identifier,
    exp.Var,
    exp.RawString,
    exp.National,
    exp.ByteString,
    exp.HexString,
)
_COLON_LEAVES = (exp.Literal, exp.Identifier, exp.RawString, exp.National)


class _Binding:
    """One render's binding: the style, the values, and the positional writes so far."""

    def __init__(self, style: BindStyle, values: Sequence[object], dialect: str) -> None:
        self.style = style
        self.values = tuple(values)
        self.dialect = dialect
        self.written: list[object] = []  # positional: each write's value, by write
        self.numbered = False
        self.bare = 0

    def write(self, number: int) -> str:
        if not 1 <= number <= len(self.values):
            raise ParametersDoNotFit(
                f"placeholder ${number} has no value ({len(self.values)} value(s) were sent)"
            )
        value = self.values[number - 1]
        if not self.style.positional:
            return self.style.placeholder(number, value)
        self.written.append(value)
        return f"{_MARK_OPEN}{len(self.written) - 1}{_MARK_CLOSE}"

    def parameter(self, node: exp.Parameter) -> str:
        number = node.this
        if not (isinstance(number, exp.Literal) and number.is_int):
            raise ParametersDoNotFit(f"parameter {node.sql(dialect='postgres')} has no number")
        self.numbered = True
        self._unmixed()
        return self.write(int(number.this))

    def placeholder(self, node: exp.Placeholder) -> str:
        name = node.this
        if isinstance(name, str) and name:
            if not name.isdigit():
                raise ParametersDoNotFit(f"placeholder :{name} has no number")
            self.numbered = True
            self._unmixed()
            return self.write(int(name))
        # A bare ``?`` takes the next value, as a positional driver binds it.
        self.bare += 1
        self._unmixed()
        return self.write(self.bare)

    def _unmixed(self) -> None:
        if self.numbered and self.bare:
            raise ParametersDoNotFit("the statement mixes numbered and bare ? placeholders")

    def resolved(self, text: str, first: int) -> tuple[str, list[object]]:
        """``text`` with the positional markers of the writes from ``first`` on written in the
        style's form, numbered by occurrence, and their values in that order."""
        ordered: list[object] = []
        seen: set[int] = set()

        def put(found: re.Match[str]) -> str:
            at = int(found[1])
            if at < first or at >= len(self.written) or at in seen:
                raise ParametersDoNotFit("the statement's own text holds a parameter marker")
            seen.add(at)
            ordered.append(self.written[at])
            return self.style.placeholder(len(ordered), self.written[at])

        # REQ-913: writer -- a positional driver's placeholder, written once at final emission in
        # the order the text holds it; SQLGlot's generator writes children out of text order.
        out = _MARK.sub(put, text)
        if len(seen) != len(self.written) - first:
            raise ParametersDoNotFit("the statement's own text holds a parameter marker")
        return out, ordered


def _escaped(text: str, binding: _Binding, node: exp.Expr) -> str:
    style = binding.style
    if style.percent_escaped and isinstance(node, _PERCENT_LEAVES):
        # The driver formats the statement, so the leaf's own % is written as its escape, %%.
        text = text.replace("%", "%%")
    quoted = not isinstance(node, exp.Identifier) or node.quoted
    is_text = not isinstance(node, exp.Literal) or node.is_string
    if style.colons_escaped and isinstance(node, _COLON_LEAVES) and quoted and is_text:
        # SQLAlchemy text() reads :name inside quotes as a bind; \: is its literal colon.
        text = text.replace(":", "\\:")
    return text


def _leaf_writer(base: type[Generator], cls: type[exp.Expr]) -> Callable[..., str]:
    handler = base.TRANSFORMS.get(cls) or getattr(base, f"{cls.key}_sql")

    def written(self: Any, node: exp.Expr) -> str:  # noqa: ANN401 — the bound generator
        return _escaped(handler(self, node), self.binding, node)

    return written


def _statement_text(self: Any, node: exp.Expr, copy: bool) -> str:  # noqa: ANN401
    """``node`` written as a whole statement by a generator of the same binding: on Trino its
    routine definitions ahead of it, unless it holds a wrapped statement that writes them or is
    headed by the writer node that does (``pg_forms_geometric.RoutinesHead``)."""
    from provisa.transpiler import pg_forms_geometric

    binding: _Binding = self.binding
    text = _generator(binding, self.identify, node).generate(node, copy=copy)
    headed = isinstance(node, pg_forms_geometric.RoutinesHead)
    if binding.dialect == "trino" and not headed and node.find(Statement) is None:
        # REQ-913: writer -- a Trino routine definition, which SQLGlot cannot parse or write, is
        # written once at emission ahead of the statement (pg_forms_geometric.routines_head).
        text = pg_forms_geometric.routines_head(node) + text
    return text


def _statement_sql(self: Any, node: Statement) -> str:  # noqa: ANN401
    return _statement_text(self, node.this, copy=True)


def _form_sql(self: Any, node: Form) -> str:  # noqa: ANN401
    # REQ-913: writer -- a driver's in-database read form authored over {col} (CAST to Oracle's
    # TIMESTAMP WITH LOCAL TIME ZONE, JSON_SERIALIZE ... RETURNING), which SQLGlot cannot write
    # as authored; its column is the node's own.
    return node.text("form").format(col=self.sql(node, "this"))


def _factored_alias_sql(self: Any, node: FactoredAlias) -> str:  # noqa: ANN401
    columns = self.expressions(node, key="columns", flat=True)
    return f"{self.sql(node, 'this')} ({columns})"


def _result_property_sql(self: Any, node: ResultProperty) -> str:  # noqa: ANN401
    return f"{self.property_name(node)} = {self.sql(node, 'value')}"


def _execute_immediate_sql(self: Any, node: ExecuteImmediate) -> str:  # noqa: ANN401
    binding: _Binding = self.binding
    literal = binding.style.literal
    if literal is None:
        raise TypeError(
            f"EXECUTE IMMEDIATE writes its values as literals; {binding.style.name} has none"
        )
    first = len(binding.written)
    inner, ordered = binding.resolved(self.sql(node, "this"), first)
    if not ordered:
        return inner
    # The values are written into the statement, so none is sent beside it.
    del binding.written[first:]
    using = ",".join(literal(value) for value in ordered)
    # REQ-913: writer -- Trino's EXECUTE IMMEDIATE ... USING, which SQLGlot cannot write, written
    # once at emission around its statement, as the Trino client binds the values.
    return f"EXECUTE IMMEDIATE {self.sql(exp.Literal.string(inner))} USING {using}"


@functools.cache
def _generator_class(base: type[Generator], percent: bool, colons: bool) -> type[Generator]:
    leaves = set(_PERCENT_LEAVES if percent else ()) | set(_COLON_LEAVES if colons else ())
    transforms: dict[type[exp.Expr], Callable[..., str]] = {
        **base.TRANSFORMS,
        **{cls: _leaf_writer(base, cls) for cls in leaves},
        exp.Parameter: lambda self, e: self.binding.parameter(e),
        exp.Placeholder: lambda self, e: self.binding.placeholder(e),
        Statement: _statement_sql,
        Form: _form_sql,
        FactoredAlias: _factored_alias_sql,
        BareIdentifier: lambda _self, e: e.name,
        ResultProperty: _result_property_sql,
        ExecuteImmediate: _execute_immediate_sql,
    }
    attributes: dict[str, Any] = {
        "TRANSFORMS": transforms,
        "PROPERTIES_LOCATION": {
            **base.PROPERTIES_LOCATION,
            ResultProperty: base.PROPERTIES_LOCATION[exp.Property],
        },
    }
    if percent:
        attributes["MOD_OPERATOR"] = base.MOD_OPERATOR.replace("%", "%%")

        def maybe_comment(
            self: Any,  # noqa: ANN401
            sql: str,
            expression: exp.Expr | None = None,
            comments: list[str] | None = None,
            separated: bool = False,
        ) -> str:
            said = (expression.comments if expression else None) if comments is None else comments
            escaped = [c.replace("%", "%%") for c in said] if said else comments
            return base.maybe_comment(self, sql, expression, escaped, separated)

        attributes["maybe_comment"] = maybe_comment
    return type(f"Bound{base.__name__}", (base,), attributes)


def _writer_of(name: str, tree: exp.Expr) -> tuple[type[Generator], Dialect]:
    """The generator class and dialect SQLGlot writes ``tree`` in ``name`` with."""
    dialect = Dialect.get_or_raise(name)
    base = dialect.generator_class
    if issubclass(base, AthenaGenerator):
        # SQLGlot's Athena generator hands each statement to a Hive or a Trino generator of its
        # own (AthenaGenerator.generate); the bound render writes it with the same one.
        if _generate_as_hive(tree):
            return _HiveGenerator, Hive()
        return AthenaTrinoGenerator, Trino()
    return base, dialect


def _generator(binding: _Binding, identify: Any, tree: exp.Expr) -> Generator:  # noqa: ANN401
    base, dialect = _writer_of(binding.dialect, tree)
    cls = _generator_class(base, binding.style.percent_escaped, binding.style.colons_escaped)
    generator = cls(dialect=dialect, identify=identify)
    generator.binding = binding  # type: ignore[attr-defined]
    return generator


def bound_text(
    tree: exp.Expr, dialect: str, identify: bool, style: BindStyle, values: Sequence[object]
) -> BoundStatement:
    """``tree`` written in ``dialect`` with its parameters in ``style``: the one render's bound
    form (``transpile._written``). The tree is the caller's and is written in place unless it
    still has a parent."""
    binding = _Binding(style, values, dialect)
    holder = _generator(binding, identify, tree)
    text = _statement_text(holder, tree, copy=tree.parent is not None)
    if style.positional:
        text, ordered = binding.resolved(text, 0)
        if values and not ordered and style.literal is None:
            # Values with no placeholder to bind them to: the driver would run the statement with
            # none bound.
            raise ParametersDoNotFit(
                f"{len(values)} value(s) given, but the statement has no placeholder"
            )
        return BoundStatement(text, tuple(ordered), style)
    return BoundStatement(text, binding.values, style)
