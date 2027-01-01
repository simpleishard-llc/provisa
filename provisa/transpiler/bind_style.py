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

A kept statement is written once (:func:`written_once`) and each request's values are bound into it
by the compiled binder (``provisa._encoders.bind``, REQ-2404): in the driver's order beside the
text, or, in a style that writes them, each as its literal in the text.
"""

# Requirements: REQ-913, REQ-2404

from __future__ import annotations

import functools
import re
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, cast

import sqlglot.expressions as exp
import sqlglot.generator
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

from provisa._encoders import bind as binder  # pyright: ignore[reportMissingModuleSource]
from provisa.compiler.params import ParametersDoNotFit
from provisa.transpiler.sqlglot_nodes import (  # noqa: F401 -- REQ-2242
    BareIdentifier,
    ExecuteImmediate,
    Explained,
    FactoredAlias,
    Form,
    ResultProperty,
    Statement,
)


@dataclass(frozen=True)
class BindStyle:
    """How a driver takes a statement's values.

    ``placeholder(n, value)`` is the text a parameter is written as: ``n`` is the parameter's
    number for a named style and its occurrence (1-based) for a positional one. A style whose
    driver formats the statement (pyformat, format) doubles every literal ``%``; SQLAlchemy's
    ``text()`` reads ``:name`` inside quotes too, so its style writes a quoted colon ``\\:``.
    ``literal`` is set for a style whose values are written into the statement as literals by the
    :func:`execute_immediate` wrapper instead of being sent beside it. ``as_list`` is set for a
    style that writes a parameter by its number but takes the values as a list (DuckDB's ``$N``);
    ``key`` names the value of parameter ``n`` for a style that takes them by name. ``inline``
    is set for a driver with no way to send values beside a statement (pyexasol): each value is
    written into the statement as a literal node of the dialect, and none is sent. ``own`` is set
    for an engine runtime that binds a parameter as its dialect writes it (``$1`` in DuckDB and
    PostgreSQL): each parameter is written by the dialect's own generator, the values a list.
    ``tree`` is set for a driver that reads the statement as a tree (``TREE``): the statement it
    gets carries a copy of the written tree (:attr:`BoundStatement.tree`) beside its values.
    ``by_value`` is set for a style whose placeholder is written from its value (ClickHouse's
    ``{pN:Type}``, the type named for the value). ``compiled`` is set for a style that writes its
    values where the compiled binder writes a plain one (None, a bool, a number, text) as the
    style does; the style's own writer is asked for the rest, and for all of them when it is not.
    ``nested_inline`` is set for a positional style whose driver does not deliver what a list or a
    map holds (Databricks): that value is written into the statement as a literal of the dialect,
    and every other one is sent.

    The escapes are written only into a statement written with values: a driver runs a statement
    with none as its text, unformatted (:meth:`BoundStatement.args`)."""

    name: str
    positional: bool
    placeholder: Callable[[int, object], str] = field(compare=False)
    percent_escaped: bool = False
    colons_escaped: bool = False
    literal: Callable[[object], str] | None = field(default=None, compare=False)
    as_list: bool = False
    key: Callable[[int], str] = field(default=lambda n: f"p{n}", compare=False)
    inline: bool = False
    own: bool = False
    tree: bool = False
    by_value: bool = False
    compiled: bool = field(default=False, compare=False)
    nested_inline: bool = False

    @property
    def writes_values(self) -> bool:
        """Whether a statement's text depends on its values, not only on how many there are: a
        value written as a literal (``inline``, ``literal``) or a placeholder written from its
        value (``by_value``). Every other style's statement is written once for its tree and
        count of values (:func:`written_once`)."""
        return self.inline or self.literal is not None or self.by_value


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


def _dollar(n: int, _value: object) -> str:  # object-ok: any bound value
    return f"${n}"


#: psycopg and PyAthena: ``%(pN)s`` by name, a literal ``%`` doubled.
PYFORMAT = BindStyle("pyformat", positional=False, placeholder=_pyformat, percent_escaped=True)
#: clickhouse-connect's client-side ``%(pN)s`` by name: it formats the statement with Python's
#: ``%`` when values are given, so a literal ``%`` is doubled (``LIKE 'a%'``).
CLICKHOUSE_CONNECT = BindStyle(
    "clickhouse_connect", positional=False, placeholder=_pyformat, percent_escaped=True
)
#: SQLAlchemy ``text()``: ``:pN`` by name, a colon inside quotes written ``\\:``.
NAMED = BindStyle("named", positional=False, placeholder=_colon_named, colons_escaped=True)
#: The Trino client, pyodbc (SQL Server): ``?`` by occurrence.
QMARK = BindStyle("qmark", positional=True, placeholder=_qmark)
#: The Databricks SQL connector: ``?`` by occurrence, a list or a map written as a literal. The
#: connector opens its session at a protocol version whose server reads no items of a nested
#: parameter: a list sent beside the statement arrives empty, with no error.
DATABRICKS = BindStyle("databricks", positional=True, placeholder=_qmark, nested_inline=True)
#: MySQL drivers: ``%s`` by occurrence, a literal ``%`` doubled.
FORMAT = BindStyle("format", positional=True, placeholder=_format, percent_escaped=True)
#: python-oracledb: ``:k`` for the k-th occurrence.
NUMERIC = BindStyle("numeric", positional=True, placeholder=_numeric)
#: DuckDB: ``$N`` by number, the values a list (``$1`` the first).
DOLLAR = BindStyle("dollar", positional=False, placeholder=_dollar, as_list=True)
#: Neo4j's HTTP API: Cypher's own ``$N`` by number, each value named by its number.
CYPHER = BindStyle("cypher", positional=False, placeholder=_dollar, key=str)


def _at_named(n: int, _value: object) -> str:  # object-ok: any bound value
    return f"@p{n}"


#: BigQuery query parameters: ``@pN`` by name, each sent typed as a ScalarQueryParameter.
BIGQUERY = BindStyle("bigquery", positional=False, placeholder=_at_named)
#: pyexasol, which sends no values beside a statement: each value written as a literal.
INLINE = BindStyle("inline", positional=False, placeholder=_dollar, inline=True, compiled=True)
#: A native engine runtime (``NativeEngineBackend``): each parameter as the engine's dialect
#: writes it, the values a list (``$1`` the first).
DIALECT = BindStyle("dialect", positional=False, placeholder=_dollar, as_list=True, own=True)
#: A driver that reads the statement as a tree (Qdrant): the statement's tree, each parameter a
#: ``$N`` node, the values a list (``$1`` the first). Its text is the PostgreSQL ``$N`` render,
#: for the trace and the span.
TREE = BindStyle("tree", positional=False, placeholder=_dollar, as_list=True, tree=True)


@functools.cache
def clickhouse_typed(type_of: Callable[[object], str], *, compiled: bool = False) -> BindStyle:
    """ClickHouse server-side parameters: ``{pN:Type}`` by name, ``Type`` the ClickHouse type
    ``type_of`` names for the value (the driver's own type mapping). ``compiled`` says the mapping
    is the one the compiled binder has (``clickhouse_runtime``'s)."""

    def typed(n: int, value: object) -> str:  # object-ok: any bound value
        return f"{{p{n}:{type_of(value)}}}"

    return BindStyle(
        "clickhouse", positional=False, placeholder=typed, by_value=True, compiled=compiled
    )


@functools.cache
def trino_execute_immediate(
    literal: Callable[[object], str], *, compiled: bool = False
) -> BindStyle:
    """Trino over Flight: ``?`` by occurrence inside ``EXECUTE IMMEDIATE '...' USING``, each
    value written as the literal ``literal`` gives it (the Trino client's own rendering), so the
    statement carries its values. Used with the :func:`execute_immediate` wrapper. ``compiled``
    says ``literal`` is the writer the compiled binder has (``trino_flight.render_param``)."""
    return BindStyle(
        "execute_immediate",
        positional=True,
        placeholder=_qmark,
        literal=literal,
        compiled=compiled,
    )


@dataclass(frozen=True)
class BoundStatement:
    """A statement written for a driver: its text, and its values in the order the driver binds
    them (by occurrence for a positional style; ``p1`` to ``pN`` for a named one). ``style`` is
    None for a statement with no values."""

    text: str
    values: tuple[object, ...]
    style: BindStyle | None
    #: Writes the statement again from its tree with a tree wrapper applied first (the Oracle
    #: Arrow cast select, which a driver chooses only once it has described the statement); None
    #: for a statement a driver composes itself (its own catalog read, with its values).
    rerender: Callable[[Callable[[exp.Expr], exp.Expr]], BoundStatement] | None = field(
        default=None, compare=False, repr=False
    )
    #: For a ``TREE`` style: a copy of the statement's tree as written, each parameter an
    #: ``exp.Parameter`` ``$N`` node whose value is ``values[N-1]``. The copy is this statement's
    #: own, shared with no plan; None for every other style.
    tree: exp.Expr | None = field(default=None, compare=False, repr=False)
    #: The lowered tree :attr:`text` is the render of (``transpile.Lowered.bound``), for an engine
    #: runtime that reads the statement as a tree before it runs it (``NativeEngineBackend``,
    #: REQ-913). Shared and read-only: a runtime that changes the statement changes a copy,
    #: through :meth:`wrapped`, and runs that render instead. None for a statement a driver
    #: composes itself.
    lowered: exp.Expr | None = field(default=None, compare=False, repr=False)
    #: What the role the statement runs for is served (its ``CompilationContext``), whose names an
    #: error of the statement is told in (``security.source_errors``, REQ-2152); None for a
    #: statement of Provisa's own.
    served: Any = field(default=None, compare=False, repr=False)
    #: The statement is a role's, and what the role is served is not at hand where it is written:
    #: an error of it tells no name of the source's.
    of_a_role: bool = field(default=False, compare=False, repr=False)

    @property
    def writes(self) -> bool:
        """Whether the statement changes the database, read from its tree (:attr:`lowered`,
        REQ-913): anything but a query that leads with no CTE that writes, an EXPLAIN, a PRAGMA, a DESCRIBE, a SHOW or an ANALYZE
        (the optimizer's statistics, no row). A statement a driver composed itself has no tree
        and is refused: it never reaches a decision made from one. An EXPLAIN written around a
        statement (:class:`Explained`) reads, unless it runs the statement (EXPLAIN ANALYZE): then
        it writes what the statement writes."""
        tree = self.lowered
        if tree is None:
            raise TypeError("a statement a driver composed itself has no tree to read")
        while isinstance(tree, Explained):
            if not tree.args["analyze"]:
                return False
            tree = tree.this.this  # the explained Statement's own tree
        if isinstance(tree, exp.Command):
            return tree.name.upper() not in ("EXPLAIN", "ANALYZE")
        led = tree.args.get("with_")
        if led is not None and any(isinstance(c.this, exp.DML) for c in led.expressions):
            return True  # a write whose returned rows a query reads (stage2._read_returned)
        return not isinstance(tree, (exp.Query, exp.Pragma, exp.Describe, exp.Show, exp.Analyze))

    def wrapped(self, wrap: Callable[[exp.Expr], exp.Expr]) -> BoundStatement:
        """The statement written again from its tree inside ``wrap`` (a tree wrapper of this
        module), its values bound as before."""
        if self.rerender is None:
            raise TypeError(
                "a statement a driver composed itself has no tree to wrap; it is run as written"
            )
        return replace(self.rerender(wrap), served=self.served, of_a_role=self.of_a_role)

    @property
    def parameters(self) -> list[object] | dict[str, object]:
        """The values as the driver takes them: a list for a positional style (or one taking
        them as a list), ``{"pN": value}`` for a named one."""
        style = self.style
        if style is None:
            raise TypeError("a statement with no values has no parameters to send")
        if style.positional or style.as_list:
            return list(self.values)
        return {style.key(n): value for n, value in enumerate(self.values, start=1)}

    def read_tree(self, style: BindStyle) -> tuple[exp.Expr, list[object] | None]:
        """What a driver of a ``TREE`` style reads: the statement's tree and its values as a list
        (None when it has none). A statement written in another style has no tree and is
        refused."""
        if self.tree is None or (self.values and self.style != style):
            raise TypeError(
                f"a statement written for {self.style.name if self.style else 'no'} binding "
                f"was sent to a {style.name} driver"
            )
        return self.tree, (list(self.values) if self.values else None)

    def args(self, style: BindStyle) -> tuple[str] | tuple[str, list[object] | dict[str, object]]:
        """The arguments a driver of ``style`` runs the statement with: its text alone when it
        has no values (run unformatted), else its text and :attr:`parameters`. A statement
        written in another style is refused: its placeholders are not the driver's."""
        if not self.values:
            return (self.text,)
        if self.style != style:
            raise TypeError(
                f"a statement written for {self.style.name if self.style else 'no'} binding "
                f"was sent to a {style.name} driver"
            )
        return (self.text, self.parameters)


# -- writer nodes -------------------------------------------------------------------------------


def _bare_column(name: str) -> exp.Column:
    return exp.Column(this=BareIdentifier(this=name))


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


def explained(tree: exp.Expr, prefix: str, *, analyze: bool) -> Explained:
    """``tree`` run as the engine's EXPLAIN of it, ``prefix`` the dialect's EXPLAIN
    (``explain.explain_prefix``) and ``analyze`` whether that EXPLAIN runs the statement: the
    EXPLAIN ``explain.wrap_explain`` writes."""
    return Explained(this=Statement(this=tree), prefix=prefix, analyze=analyze)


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


#: The values that hold others, which a ``nested_inline`` style writes into the statement.
_NESTED = (list, tuple, dict)


def _lists(value: object) -> object:  # object-ok: any bound value
    """``value`` with each tuple in it a list: SQLGlot writes a tuple as a row, not an array."""
    if isinstance(value, (list, tuple)):
        return [_lists(item) for item in value]
    if isinstance(value, dict):
        return {key: _lists(item) for key, item in value.items()}
    return value


class _Binding:
    """One render's binding: the style, the values, and the positional writes so far."""

    def __init__(
        self, style: BindStyle, values: Sequence[object], dialect: str, *, owned: bool
    ) -> None:
        self.style = style
        self.values = tuple(values)
        self.dialect = dialect
        #: Whether the tree written is the render's own (a root, written in place by
        #: :func:`bound_text`): a statement wrapped in it is then written in place too.
        self.owned = owned
        self.written: list[object] = []  # positional: each write's value, by write
        self.inlined = False  # whether a nested value was written into the text (nested_inline)
        self.numbered = False
        self.bare = 0
        # A statement with no values is run as its text, unformatted (BoundStatement.args).
        self.percent = style.percent_escaped and bool(self.values)
        self.colons = style.colons_escaped and bool(self.values)

    def write(self, number: int, generator: Generator) -> str:
        if not 1 <= number <= len(self.values):
            raise ParametersDoNotFit(
                f"placeholder ${number} has no value ({len(self.values)} value(s) were sent)"
            )
        value = self.values[number - 1]
        if self.style.inline:
            # The value as a literal node of the dialect, written by its generator.
            return generator.sql(exp.convert(value))
        if self.style.nested_inline and isinstance(value, _NESTED):
            self.inlined = True
            return generator.sql(exp.convert(_lists(value)))
        if not self.style.positional:
            return self.style.placeholder(number, value)
        self.written.append(value)
        return f"{_MARK_OPEN}{len(self.written) - 1}{_MARK_CLOSE}"

    def parameter(self, node: exp.Parameter, generator: Generator) -> str:
        number = node.this
        if not (isinstance(number, exp.Literal) and number.is_int):
            raise ParametersDoNotFit(f"parameter {node.sql(dialect='postgres')} has no number")
        self.numbered = True
        self._unmixed()
        if self.style.own:
            return self._own(int(number.this), node, generator)
        return self.write(int(number.this), generator)

    def _own(self, number: int, node: exp.Expr, generator: Generator) -> str:
        """``node`` as the dialect's own generator writes it, its value checked to be given."""
        if not 1 <= number <= len(self.values):
            raise ParametersDoNotFit(
                f"placeholder ${number} has no value ({len(self.values)} value(s) were sent)"
            )
        base = type(generator).__bases__[0]
        handler = base.TRANSFORMS.get(type(node)) or getattr(base, f"{node.key}_sql")
        return handler(generator, node)

    def placeholder(self, node: exp.Placeholder, generator: Generator) -> str:
        name = node.this
        if isinstance(name, str) and name:
            if not name.isdigit():
                raise ParametersDoNotFit(f"placeholder :{name} has no number")
            self.numbered = True
            self._unmixed()
            if self.style.own:
                return self._own(int(name), node, generator)
            return self.write(int(name), generator)
        # A bare ``?`` takes the next value, as a positional driver binds it.
        self.bare += 1
        self._unmixed()
        if self.style.own:
            return self._own(self.bare, node, generator)
        return self.write(self.bare, generator)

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
    if binding.percent and isinstance(node, _PERCENT_LEAVES):
        # The driver formats the statement, so the leaf's own % is written as its escape, %%.
        text = text.replace("%", "%%")
    quoted = not isinstance(node, exp.Identifier) or node.quoted
    is_text = not isinstance(node, exp.Literal) or node.is_string
    if binding.colons and isinstance(node, _COLON_LEAVES) and quoted and is_text:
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
    binding: _Binding = self.binding
    if not binding.owned:
        return _statement_text(self, node.this, copy=True)
    # The wrapped statement is the render's own, as its wrapper is: written in place, as a root
    # (SQLGlot writes a statement with a parent differently), then put back in its wrapper, with
    # no copy taken and thrown away (docs/perf/ast-copy-profile.md, finding 4).
    inner = node.this.pop()
    try:
        return _statement_text(self, inner, copy=False)
    finally:
        node.set("this", inner)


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


def _explained_sql(self: Any, node: Explained) -> str:  # noqa: ANN401
    # REQ-913: writer -- the dialect's EXPLAIN prefix (explain.explain_prefix), which SQLGlot
    # cannot write for every engine, written once at emission ahead of its statement.
    return node.text("prefix") + self.sql(node, "this")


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
        exp.Parameter: lambda self, e: self.binding.parameter(e, self),
        exp.Placeholder: lambda self, e: self.binding.placeholder(e, self),
        Statement: _statement_sql,
        Form: _form_sql,
        FactoredAlias: _factored_alias_sql,
        BareIdentifier: lambda _self, e: e.name,
        ResultProperty: _result_property_sql,
        ExecuteImmediate: _execute_immediate_sql,
        Explained: _explained_sql,
    }
    attributes: dict[str, Any] = {
        "TRANSFORMS": transforms,
        "PROPERTIES_LOCATION": {
            **base.PROPERTIES_LOCATION,
            ResultProperty: base.PROPERTIES_LOCATION[exp.Property],
        },
    }
    if percent:
        # MOD_OPERATOR is escaped on each generator (_generator), not here: sqlglot's compiled
        # build holds it per instance, and a class attribute of a subclass does not reach it.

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


def register_writer(
    dialect: type[Dialect], node: type[exp.Expr], writer: Callable[..., str]
) -> None:
    """``node`` written by ``writer`` in ``dialect``. SQLGlot builds a generator class's dispatch
    once, from its TRANSFORMS, the first time the class writes (``_DISPATCH_CACHE``), and
    :func:`_generator_class` copies TRANSFORMS once per bound class: a writer set on TRANSFORMS
    after either was built is never called. Both are dropped here, for the generator and every
    class derived from it, and built again with the writer on their next write."""
    generator = dialect.generator_class
    generator.TRANSFORMS[node] = writer
    cache = sqlglot.generator._DISPATCH_CACHE  # pyright: ignore[reportPrivateUsage]
    for built in [cls for cls in cache if issubclass(cls, generator)]:
        del cache[built]
    _generator_class.cache_clear()
    _quoting.cache_clear()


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
    return _generator_of(binding, identify, *_writer_of(binding.dialect, tree))


def _generator_of(
    binding: _Binding,
    identify: Any,  # noqa: ANN401
    base: type[Generator],
    dialect: Dialect,
) -> Generator:
    cls = _generator_class(base, binding.percent, binding.colons)
    generator = cls(dialect=dialect, identify=identify)
    generator.binding = binding  # type: ignore[attr-defined]
    if binding.percent:
        # A pyformat driver reads % as its marker: the modulo operator is written %%. Set on the
        # generator, as sqlglot's compiled build holds MOD_OPERATOR per instance (REQ-2242).
        escaped = generator.MOD_OPERATOR.replace("%", "%%")
        generator.MOD_OPERATOR = escaped  # pyright: ignore[reportAttributeAccessIssue] -- sqlglot types it as its literal default
    return generator


def bound_text(
    tree: exp.Expr, dialect: str, identify: bool, style: BindStyle, values: Sequence[object]
) -> BoundStatement:
    """``tree`` written in ``dialect`` with its parameters in ``style``: the one render's bound
    form (``transpile._written``). The tree is the caller's and is written in place unless it
    still has a parent."""
    # A tree-reading driver's copy, taken before the render writes the tree in place.
    copy = tree.copy() if style.tree else None
    owned = tree.parent is None
    binding = _Binding(style, values, dialect, owned=owned)
    holder = _generator(binding, identify, tree)
    text = _statement_text(holder, tree, copy=not owned)
    if style.positional:
        text, ordered = binding.resolved(text, 0)
        if values and not ordered and style.literal is None and not binding.inlined:
            # Values with no placeholder to bind them to: the driver would run the statement with
            # none bound.
            raise ParametersDoNotFit(
                f"{len(values)} value(s) given, but the statement has no placeholder"
            )
        return BoundStatement(text, tuple(ordered), style if ordered else None)
    if style.inline:
        return BoundStatement(text, (), None)  # the values are written into the text
    kept = None if copy is None else _parameter_nodes(copy)
    return BoundStatement(text, binding.values, style if binding.values else None, tree=kept)


# -- a kept statement ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _NestedInline:
    """A statement of a ``nested_inline`` style cut at its placeholders, and the dialect's
    writer of a literal."""

    pieces: tuple[str, ...]
    placeholder: str
    literal: Callable[[object], str]

    def written(self, ordered: Sequence[object]) -> tuple[str, tuple[object, ...]]:
        """The text with each nested value of ``ordered`` (one per placeholder) written into it,
        and the values left to send."""
        nested = [isinstance(value, _NESTED) for value in ordered]
        put = [
            self.literal(_lists(value)) if within else self.placeholder
            for value, within in zip(ordered, nested)
        ]
        # REQ-913: writer -- the one render's text, each value at the place that render marked.
        text = self.pieces[0] + "".join(
            here + after for here, after in zip(put, self.pieces[1:], strict=True)
        )
        return text, tuple(v for v, within in zip(ordered, nested) if not within)


@dataclass(frozen=True)
class Written:
    """A statement written once for a style and a count of values: each request's values are bound
    into it (:meth:`bind`) without writing it again (REQ-913, REQ-1877). ``compiled`` holds its
    text, the order a positional style binds in and, for a style that writes its values
    (:attr:`BindStyle.writes_values`), where each is written (REQ-2404)."""

    style: BindStyle
    compiled: binder.Written
    #: For a ``TREE`` style, the tree :attr:`BoundStatement.tree` is each statement's copy of.
    tree: exp.Expr | None = None
    #: For a ``nested_inline`` style, the statement with a value written into it.
    nested: _NestedInline | None = None

    def bind(
        self,
        values: Sequence[object],  # object-ok: any bound value
        *,
        rerender: Callable[[Callable[[exp.Expr], exp.Expr]], BoundStatement] | None = None,
        lowered: exp.Expr | None = None,
    ) -> BoundStatement:
        """The statement with ``values`` (as many as it was written for, ``$1`` first) bound, as
        :func:`bound_text` writes it with them, and the tree it was written from
        (:attr:`BoundStatement.lowered`) with what writes it again."""
        text, sent = self.compiled.bind(tuple(values))
        if self.nested is not None and any(isinstance(value, _NESTED) for value in sent):
            text, sent = self.nested.written(sent)
        tree = None if self.tree is None else self.tree.copy()
        return BoundStatement(text, sent, self.style if sent else None, rerender, tree, lowered)


def written_once(
    tree: exp.Expr, dialect: str, identify: bool, style: BindStyle, count: int
) -> Written:
    """``tree`` written in ``dialect`` for ``style`` and ``count`` values, the values left to
    bind (:meth:`Written.bind`). Its text is a function of the tree and the count alone, but for
    the literals of a style that writes its values, so it is written with each value standing for
    its own index. The tree is the caller's and is written in place, as :func:`bound_text` writes
    it."""
    if style.writes_values:
        return _written_with_holes(tree, dialect, identify, style, count)
    if style.nested_inline:
        return _written_for_nested(tree, dialect, identify, style, count)
    bound = bound_text(tree, dialect, identify, style, range(count))
    compiled = binder.Written([bound.text], [], style.name, count, order=_order(style, bound))
    return Written(style, compiled, bound.tree)


def _order(style: BindStyle, bound: BoundStatement) -> list[int] | None:
    """The index of the value each placeholder binds, of a positional statement written with the
    indices as its values."""
    return list(cast("tuple[int, ...]", bound.values)) if style.positional else None


def _literal_writer(
    tree: exp.Expr, dialect: str, identify: bool, style: BindStyle
) -> Callable[[object], str]:
    """What writes a value as a literal of ``dialect``, as the render of ``tree`` writes it."""
    writer, instance = _writer_of(dialect, tree)

    def literal(value: object) -> str:  # object-ok: any bound value
        binding = _Binding(style, (), dialect, owned=True)
        return _generator_of(binding, identify, writer, instance).sql(exp.convert(value))

    return literal


def _cut_at_marks(text: str, drawn: str, dialect: str) -> tuple[list[str], list[int]]:
    """``text`` cut at its marks (``\ue002<drawn>.<index>\ue003``): the pieces around them, and the
    index each names."""
    # REQ-913: writer -- where a value goes in the text, marked by the one render itself.
    cut = re.split(f"\ue002{drawn}\\.(\\d+)\ue003", text)
    pieces, marked = cut[::2], [int(index) for index in cut[1::2]]
    if any(drawn in piece.lower() for piece in pieces):
        raise RuntimeError(f"the {dialect} writer changed a value's text; it cannot be bound apart")
    return pieces, marked


def _written_for_nested(
    tree: exp.Expr, dialect: str, identify: bool, style: BindStyle, count: int
) -> Written:
    """:func:`written_once` for a ``nested_inline`` style: its text with every value sent, and the
    same text cut at its placeholders for a request that has a nested one."""
    drawn = secrets.token_hex(8)
    literal = _literal_writer(tree, dialect, identify, style)
    marked = replace(style, placeholder=lambda _k, index: f"\ue002{drawn}.{index}\ue003")
    bound = bound_text(tree, dialect, identify, marked, range(count))
    pieces, order = _cut_at_marks(bound.text, drawn, dialect)
    placeholder = style.placeholder(1, None)
    compiled = binder.Written([placeholder.join(pieces)], [], style.name, count, order=order)
    return Written(style, compiled, nested=_NestedInline(tuple(pieces), placeholder, literal))


def _written_with_holes(
    tree: exp.Expr, dialect: str, identify: bool, style: BindStyle, count: int
) -> Written:
    """:func:`written_once` for a style that writes its values: each is written as a mark naming
    its index, and the text is cut at the marks. A mark carries a number drawn for this one
    write, so no text of the statement is read as one."""
    drawn = secrets.token_hex(8)

    def mark(index: object) -> str:
        return f"\ue002{drawn}.{index}\ue003"

    marked = replace(
        style,
        inline=False,
        placeholder=style.placeholder if style.positional else lambda n, _value: mark(n - 1),
        literal=None if style.literal is None else mark,
    )
    writer, instance = _writer_of(dialect, tree)
    said = _literal_writer(tree, dialect, identify, style)
    bound = bound_text(tree, dialect, identify, marked, range(count))
    pieces, holes = _cut_at_marks(bound.text, drawn, dialect)

    def inline(_n: int, value: object) -> str:  # object-ok: any bound value
        return said(value)

    def literal(_n: int, value: object) -> str:  # object-ok: any bound value
        return cast("Callable[[object], str]", style.literal)(value)

    write = inline if style.inline else style.placeholder if style.by_value else literal
    compiled = binder.Written(
        pieces,
        holes,
        style.name,
        count,
        order=_order(style, bound),
        quoting=_quoting(writer, type(instance)) if style.inline else None,
        compiled=style.compiled,
        write=write,
    )
    return Written(style, compiled)


@functools.cache
def _quoting(
    writer: type[Generator], dialect: type[Dialect]
) -> tuple[tuple[str, str, str, str, str], list[tuple[str, str]]]:
    """How ``writer`` writes a literal, for the compiled binder: NULL, TRUE, FALSE, what opens and
    closes a string, and each character written as other than itself inside one."""
    instance = dialect()
    generator = writer(dialect=instance)

    def said(value: object) -> str:  # object-ok: a plain value
        return generator.sql(exp.convert(value))

    opens, closes = instance.QUOTE_START, instance.QUOTE_END
    inside = {c: said(c)[len(opens) : -len(closes)] for c in map(chr, range(128))}
    escapes = [(c, written) for c, written in inside.items() if written != c]
    return (said(None), said(True), said(False), opens, closes), escapes


def _parameter_nodes(tree: exp.Expr) -> exp.Expr:
    """``tree`` (a copy, changed in place) with each numbered placeholder ``:N`` written as the
    ``$N`` parameter node of its value. The render of the same statement (:class:`_Binding`) has
    already refused a placeholder with no number or no value. A bare ``?`` is numbered by where the
    render writes it, which the tree's own order does not give, so it is refused."""
    for node in list(tree.find_all(exp.Placeholder)):
        name = node.this
        if not (isinstance(name, str) and name):
            raise ParametersDoNotFit(
                "a tree-reading driver takes numbered parameters; the statement holds a bare ?"
            )
        replacement = exp.Parameter(this=exp.Literal.number(int(name)))
        if node is tree:
            return replacement
        node.replace(replacement)
    return tree
