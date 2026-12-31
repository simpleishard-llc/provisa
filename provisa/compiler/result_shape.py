# Copyright (c) 2026 Kenneth Stott
# Canary: 6e2b9d47-1c5a-4f83-b7e0-8a4d3c9f2e16
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A governed statement's result shape — column names and types — derived from registered metadata.

The statement is governed once, and its columns are typed from what the registry already holds —
the same per-table column types the catalog advertises (``state.schema_build_cache["column_types"]``)
— plus SQLGlot's type annotation for computed expressions. No statement is sent to a source or an
engine.

Two readers: pgwire's Describe(Statement) answers from it (REQ-589, amended 2026-10-01), and its
Execute encodes rows as the types described, so the two agree by construction; and the governed
plan carries it for every surface that types a result (REQ-1961), which is why it lives with the
compiler and not with one surface.

A projected column whose type cannot be derived is an error naming the column; nothing probes for
it.
"""

# Requirements: REQ-589, REQ-1961

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any, cast

import sqlglot.expressions as exp
from sqlglot.errors import SqlglotError
from sqlglot.tokens import TokenType

from provisa.core.ir_types import base_type
from provisa.pgcatalog_core.pg_text import pg_tokens
from provisa.transpiler.node_names import pg_type_name
from provisa.transpiler.pg_syntax import CALLED_AS
from provisa.transpiler.pg_money import money_type, statement_columns

# Dialects a registered type string may be spelled in: the registry stores what the bound engine or
# the source reported, or what the config declared.
_TYPE_DIALECTS = ("postgres", "duckdb", "trino", "clickhouse")

_UNDETERMINED = (exp.DataType.Type.UNKNOWN, exp.DataType.Type.NULL)

# Postgres names an unaliased cast after its target type's catalog name.
_PG_TYPNAME = {
    exp.DataType.Type.INT: "int4",
    exp.DataType.Type.BIGINT: "int8",
    exp.DataType.Type.SMALLINT: "int2",
    exp.DataType.Type.DOUBLE: "float8",
    exp.DataType.Type.FLOAT: "float4",
    exp.DataType.Type.DECIMAL: "numeric",
    exp.DataType.Type.BOOLEAN: "bool",
    exp.DataType.Type.TIMESTAMPTZ: "timestamptz",
    exp.DataType.Type.VARCHAR: "varchar",
    exp.DataType.Type.CHAR: "bpchar",
}


#: The function PostgreSQL reads each side of a TRIM as.
_TRIMS = {"BOTH": "btrim", "LEADING": "ltrim", "TRAILING": "rtrim"}


class RegisteredType(str):
    """A result column's type that IS a registered column's type — the column is projected as
    itself (bare, aliased, or through a star), so what the model declares for it holds for the
    result column too. A type derived for a computed expression is a plain ``str``: an
    annotation of the expression, not a declaration (SQLGlot's decimal arithmetic, for one,
    does not follow any engine's — ``amount * amount`` over a two-digit scale is four digits
    on the engine and two in the annotation).

    ``native`` is the source's own type the column records as a hidden attribute, or None
    (REQ-1965, REQ-1961): a surface that describes a column by its source's type -- pgwire, a
    varchar(20) column registered as text -- reads it there."""

    __slots__ = ()
    native: str | None = None


class _NativelyRecorded(RegisteredType):
    """A :class:`RegisteredType` whose column records its native type (``native``)."""

    def __new__(cls, registered: str, native: str | None = None) -> "_NativelyRecorded":
        made = super().__new__(cls, registered)
        made.native = native
        return made


def registered_type(registered: str, native: str | None) -> RegisteredType:
    """A registered column's result type, carrying the native type the column records."""
    return RegisteredType(registered) if native is None else _NativelyRecorded(registered, native)


class StatedType(str):
    """A result column's type that the STATEMENT states: the projection is an explicit
    ``CAST(... AS type)``. Unlike the annotation of any other expression it is a declaration —
    the engine returns that type — so a read may hold the column to it (a computed decimal cast
    to ``numeric(p,s)`` is read exact at that size)."""

    __slots__ = ()


class Underived(str):
    """In a READ's shape (``derive_result_shape(..., each=True)``), the place of a result column
    whose type cannot be derived from registered metadata; its text is why. The columns beside
    it keep their types. No reader types a column by it."""

    __slots__ = ()


class UnderivableColumn(ValueError):
    """A result column's type cannot be derived from registered metadata."""


def _registered_type(raw: str) -> exp.DataType | None:
    """A registered type string as a SQLGlot type, or None when no dialect parses it (the column
    still describes by its registered spelling; only expressions over it cannot be typed)."""
    for dialect in _TYPE_DIALECTS:
        try:
            return exp.DataType.build(raw, dialect=dialect)
        except (SqlglotError, ValueError):
            continue
    return None


def table_columns(table_id: int, ctx: Any, column_types: dict) -> dict[str, str]:
    """exposed column name -> registered type for one table, as the role sees it — the same
    selection and naming the pgwire catalog publishes (``catalog_populate._build_catalog_index``)."""
    from provisa.compiler.naming import apply_sql_name

    exposed_names = ctx.physical_to_sql
    table = next((t for t in ctx.tables.values() if t.table_id == table_id), None)
    nested = (
        ctx.nested_columns.get((table.schema_name.lower(), table.table_name.lower()), {})
        if table is not None
        else {}
    )
    out: dict[str, str] = {}
    for col in column_types.get(table_id, []):
        physical = col.column_name
        if exposed_names and (table_id, physical) not in exposed_names:
            continue  # not visible to this role
        if (table_id, physical) in ctx.columns_outside_relation:
            continue  # registered, but the relation a statement reads does not hold it
        out[exposed_names.get((table_id, physical)) or apply_sql_name(physical)] = registered_type(
            # REQ-2171: a subtyped column is described as its subtype
            col.subtype or _described_type(col.data_type, nested.get(physical.lower())),
            col.native_type,
        )
    for virtual in ctx.virtual_columns.get(table_id, {}):
        out[virtual] = RegisteredType("varchar")
    return out


def _described_type(data_type: str, nested: Any) -> str:
    """A column's described type: its registered type, except that a column natively an array of
    one primitive type at any depth (REQ-1965, amended 2026-11-11, TYPED ARRAYS ARE AN IR TYPE)
    is that array (``integer[]``, ``integer[][]``) -- the list GraphQL types it as, and the array
    PostgreSQL itself describes."""
    from provisa.core.ir_arrays import column_array_type

    typed = (
        column_array_type(nested.array_depth, nested.element_type) if nested is not None else None
    )
    return typed.name if typed is not None else data_type


def _resolve_table(tbl: exp.Table, table_map: dict[str, int]) -> int | None:
    from provisa.compiler.naming import table_id_of

    return table_id_of(tbl, table_map)


def _lookup(columns: dict[str, str], name: str) -> str | None:
    if name in columns:
        return columns[name]
    lowered = name.lower()
    for col, col_type in columns.items():
        if col.lower() == lowered:
            return col_type
    return None


def _pg_column_name(node: exp.Expr) -> str:
    """The name Postgres gives an unaliased result column (its FigureColname rule)."""
    return _figured(node)[0]


def _cast_type_name(target: exp.DataType) -> str:
    """The last part of a cast's type name, as FigureColname names a cast: pg_catalog.regclass is
    regclass, bit(3) is bit, char(2) is bpchar, and an array's is that of its elements."""
    while target.this == exp.DataType.Type.ARRAY and target.expressions:
        target = target.expressions[0]
    kind = target.args.get("kind")
    if isinstance(kind, exp.Dot):
        return kind.expression.name.lower()
    return _PG_TYPNAME.get(target.this, pg_type_name(target))


def _figured(node: exp.Expr) -> tuple[str, int]:
    """FigureColnameInternal: a name and its strength. A cast names a column by its type only over
    a name of strength 1 or less (a constant's, a CASE's); a column or a call names it through
    every cast around it."""
    if isinstance(node, exp.Column):
        return node.name, 2
    if isinstance(node, exp.Cast):
        inner, strength = _figured(node.this)
        if strength > 1:
            return inner, strength
        return _cast_type_name(node.to), 1
    if isinstance(
        node, (exp.Paren, exp.Window, exp.Filter, exp.WithinGroup, exp.Collate, exp.Bracket)
    ):
        # A window's, a FILTER's or a WITHIN GROUP's call: the function's own name. A COLLATE's
        # or a subscript's value: its own.
        return _figured(node.this)
    if isinstance(node, exp.Tuple):
        return "row", 2
    if isinstance(node, exp.AtTimeZone):
        return "timezone", 2  # the function PostgreSQL reads it as, as it does a TRIM
    if isinstance(node, exp.Trim):
        return _TRIMS[(node.text("position") or "BOTH").upper()], 2
    if isinstance(node, exp.Interval):
        return "interval", 1  # a constant's cast
    if isinstance(node, exp.Subquery):
        return _sublink_name(node.this), 2
    if isinstance(node, exp.Exists):
        return "exists", 2
    if (
        isinstance(node, exp.Array)
        and node.expressions
        and isinstance(node.expressions[0], exp.Query)
    ):
        return "array", 2  # ARRAY(SELECT ...)
    if isinstance(node, exp.Dot) and isinstance(node.expression, exp.Func):
        return _figured(node.expression)  # pg_catalog.f(): the function's own name
    if isinstance(node, exp.Dot) and isinstance(node.expression, exp.Identifier):
        return node.expression.name, 2  # a field: (row).field
    if isinstance(node, exp.Anonymous):
        return node.name.lower(), 2
    if isinstance(node, exp.Case):
        default = node.args.get("default")
        name, strength = _figured(default) if default is not None else ("?column?", 0)
        return (name, strength) if strength > 1 else ("case", 1)
    if isinstance(node, exp.Func):
        return _pg_function_name(node)
    return "?column?", 0


def _sublink_name(query: exp.Expr) -> str:
    """A scalar subquery's name, as FigureColname names an EXPR sublink: its single output column's
    name, the inner alias or the name PostgreSQL figures for the unaliased item (REQ-2204). A set
    operation's output names are its leftmost select's."""
    if isinstance(query, exp.Subquery):
        return _sublink_name(query.this)
    if isinstance(query, exp.Values):
        return "column1"
    (item,) = cast(exp.Query, query).selects
    if isinstance(item, exp.Alias):
        return item.alias
    return _figured(item)[0]


#: An argument the probe keeps as written, since it decides how the call is spelled rather than
#: standing for a value: a type (CAST's), a keyword (date_trunc's unit) or a JSON path (``->>``
#: or json_extract_path_text by the path's shape).
_PROBE_KEEPS = (exp.DataType, exp.Var, exp.JSONPath)

#: Tokens whose text is not their spelling (a quoted name or a string loses its quotes): never a
#: call's name.
_QUOTED_TOKENS = frozenset(
    {
        TokenType.IDENTIFIER,
        TokenType.STRING,
        TokenType.NATIONAL_STRING,
        TokenType.RAW_STRING,
        TokenType.BIT_STRING,
        TokenType.HEX_STRING,
        TokenType.BYTE_STRING,
        TokenType.HEREDOC_STRING,
        TokenType.UNICODE_STRING,
    }
)


class UnnamedCall(LookupError):
    """A call of a class sqlglot cannot write as PostgreSQL, so it has no PostgreSQL name."""


_ProbeArgs = tuple[tuple[str, Any], ...]


def _probe_arg(key: str, value: object, index: int) -> object:
    """One argument of a call's probe: a value becomes a quoted placeholder column (a name no
    call's name can start with), a spelling-deciding argument (:data:`_PROBE_KEEPS`) and a flag
    (LPAD's ``is_left``) stay."""
    if isinstance(value, _PROBE_KEEPS):
        return value.copy()
    if isinstance(value, exp.Expr):
        return exp.column(exp.to_identifier(f"{key}{index}", quoted=True))
    return value


def _probe_args(node: exp.Func) -> _ProbeArgs:
    """The arguments of ``node``'s probe, in a hashable form: what decides the spelling (the call's
    class, which arguments it has, how many in a list, its types, keywords and flags) and none of
    its values."""
    out: list[tuple[str, Any]] = []
    for key, value in node.args.items():
        if isinstance(value, list):
            out.append((key, tuple(_probe_arg(key, v, i) for i, v in enumerate(value))))
        elif value is not None:
            out.append((key, _probe_arg(key, value, 0)))
    return tuple(out)


@functools.lru_cache(maxsize=4096)
def _pg_spelled_name(cls: type[exp.Func], args: _ProbeArgs) -> tuple[str, int]:
    """The name PostgreSQL gives a call of ``cls`` with these probe arguments: the probe -- the
    call alone over placeholder columns -- written as PostgreSQL writes it, named by its first
    token when that token is a word followed by the call's ``(`` or an ARRAY's ``[``, or standing
    alone (CURRENT_DATE). Anything else is written as an operator or an expression (``"this0" @>
    "expression0"``, ``CASE WHEN ...``) and named as PostgreSQL names an operator, ?column?. A probe
    sqlglot cannot build or write raises, naming the class."""
    try:
        probe = cls(**{key: list(v) if isinstance(v, tuple) else v for key, v in args})
        tokens = pg_tokens(probe.sql(dialect="postgres"))
    except Exception as err:  # re-raised naming the class: sqlglot fails a write many ways
        raise UnnamedCall(
            f"cannot name a {cls.__name__} call as PostgreSQL spells it: {err}"
        ) from err
    if not tokens:
        raise UnnamedCall(f"a {cls.__name__} call writes no PostgreSQL text to name it by")
    head = tokens[0]
    if (
        head.token_type in _QUOTED_TOKENS
        or not (head.text.isascii() and head.text.isidentifier())
        or (
            len(tokens) > 1 and tokens[1].token_type not in (TokenType.L_PAREN, TokenType.L_BRACKET)
        )
    ):
        return "?column?", 0
    return head.text.lower(), 2


def _pg_function_name(node: exp.Func) -> tuple[str, int]:
    """A parsed call named as PostgreSQL spells it, not by sqlglot's node for it (REQ-2204):
    string_agg parses as GroupConcat, bool_and as LogicalAnd, date_trunc as TimestampTrunc. A call
    PostgreSQL writes as an operator is named as PostgreSQL names an operator, ?column?
    (``ARRAY[1] @> ARRAY[2]``, ``lower(a) ~ b``). The name is read from the call's probe
    (:func:`_pg_spelled_name`, once per class and argument shape), never from the statement's
    text (REQ-913); of a call sqlglot reads as another's node, it is the one the parse kept
    (``pg_syntax.CALLED_AS``)."""
    if (called := node.meta.get(CALLED_AS)) is not None:
        return called, 2
    return _pg_spelled_name(type(node), _probe_args(node))


def name_as_postgres(tree: exp.Query) -> None:
    """Alias, in place, each unaliased result column of a computed value of ``tree`` by the name
    PostgreSQL gives it (an engine names ``SELECT 1`` 1, where PostgreSQL names it ?column?; a
    column keeps the name it has on every engine), so whatever the statement is rewritten or transpiled to, its columns keep
    the names of the statement as written (REQ-2204: string_agg stays string_agg where an engine
    calls it listagg or group_concat)."""
    for select in list(tree.selects):
        if isinstance(select, (exp.Alias, exp.Column, exp.Star)):
            continue
        select.replace(exp.alias_(select.copy(), _pg_column_name(select), quoted=True))


def _untyped_is_text(node: exp.Expr) -> bool:
    """Postgres resolves an unknown-typed literal — a bare NULL, or a parameter with no cast — as
    text in a result column."""
    return isinstance(node, (exp.Null, exp.Placeholder, exp.Parameter))


def derive_result_shape(  # REQ-913
    governed: exp.Expr,
    table_map: dict[str, int],
    ctx: Any,
    column_types: dict,
    *,
    each: bool = False,
) -> list[tuple[str, str]]:
    """(column name, type) for every result column of ``governed`` (the governed semantic
    statement, read and never changed), in order. An empty list is a statement that returns no rows (a write without RETURNING).

    ``table_map`` is the governance context's name -> table id resolution, ``ctx`` the role's
    compilation context and ``column_types`` the registry's per-table column types.

    A column whose type cannot be derived raises :class:`UnderivableColumn` — a description of
    the result must be whole (pgwire's Describe). With ``each``, that one column is
    :class:`Underived` and every other column keeps its type (REQ-1961: a read types each
    registered column by the model, whatever stands beside it); a statement that cannot be
    described at all still raises."""
    tree = governed
    if isinstance(tree, exp.TruncateTable):
        return []  # REQ-1942: a TRUNCATE returns no rows
    if isinstance(tree, (exp.Insert, exp.Update, exp.Delete, exp.Merge)):
        return _returning_shape(tree, table_map, ctx, column_types)
    if not isinstance(tree, exp.Query):
        raise UnderivableColumn(
            f"cannot describe a {type(tree).__name__} statement from registered metadata"
        )
    fast = _single_table_shape(tree, table_map, ctx, column_types)
    if fast is not None:
        return fast
    return _annotated_shape(tree, table_map, ctx, column_types, each=each)


def _returning_shape(
    tree: exp.Expr, table_map: dict[str, int], ctx: Any, column_types: dict
) -> list[tuple[str, str]]:
    returning = tree.args.get("returning")
    if returning is None:
        return []
    target = tree.find(exp.Table)
    table_id = _resolve_table(target, table_map) if target is not None else None
    if table_id is None:
        raise UnderivableColumn("cannot describe RETURNING: its target is not a registered table")
    columns = table_columns(table_id, ctx, column_types)
    shape = _plain_projection_shape(returning.expressions, columns)
    if shape is None:
        raise UnderivableColumn(
            "cannot describe RETURNING: only the target table's columns can be typed from "
            f"registered metadata, got {returning.sql(dialect='postgres')!r}"
        )
    return shape


def _plain_projection_shape(
    projections: list[exp.Expr], columns: dict[str, str]
) -> list[tuple[str, str]] | None:
    """The shape when every projection is a column of one table (or ``*``); else None."""
    shape: list[tuple[str, str]] = []
    for sel in projections:
        inner = sel.unalias() if isinstance(sel, exp.Alias) else sel
        if isinstance(inner, exp.Star):
            shape.extend(columns.items())
            continue
        if not isinstance(inner, exp.Column) or isinstance(inner.this, exp.Star):
            return None
        col_type = _lookup(columns, inner.name)
        if col_type is None:
            return None
        shape.append((sel.alias_or_name, col_type))
    return shape


def _single_table_shape(
    tree: exp.Query, table_map: dict[str, int], ctx: Any, column_types: dict
) -> list[tuple[str, str]] | None:
    """The common statement — columns of ONE registered table, any WHERE/ORDER/LIMIT — typed by
    direct registry lookup, with no qualification or annotation pass. None when it does not apply."""
    if not isinstance(tree, exp.Select) or tree.args.get("with_") or tree.args.get("joins"):
        return None
    from provisa.compiler.governed_relation import read_through

    source = tree.args.get("from_")
    if source is None:
        return None
    relation = read_through(source.this)  # REQ-039: the governed relation of one table
    table = relation.table if relation is not None else source.this
    if not isinstance(table, exp.Table):
        return None
    table_id = _resolve_table(table, table_map)
    if table_id is None:
        return None
    columns = table_columns(table_id, ctx, column_types)
    if relation is not None:
        served = _served_columns(relation, columns)
        if served is None:
            return None
        columns = served
    return _plain_projection_shape(tree.expressions, columns)


def _served_columns(relation: Any, columns: dict[str, str]) -> dict[str, str] | None:
    """The registered type of each column a governed relation serves, by the name it exposes it
    under -- a masked column by its declared type, as a mask keeps it (REQ-2131); None when it
    serves a computed one, which only annotation types -- every column it serves is in the result
    (REQ-2270: a ``*`` over it includes its masked columns)."""
    from provisa.security.masking import is_mask

    served: dict[str, str] = {}
    for name, value in relation.columns.items():
        physical = relation.column(name)
        if physical is None:
            if not is_mask(value):
                return None  # computed: typed by annotation
            read = value.find(exp.Column)  # a constant or complete mask reads no column
            physical = read.name if read is not None else name
        col_type = _lookup(columns, physical) or _lookup(columns, name)
        if col_type is None:
            return None
        served[name] = col_type
    return served


def registered_money(
    registered: dict[tuple[str, str], dict[str, str]],
) -> Callable[[exp.Table, str], str | None]:
    """What a registered table's column is to money's operators (REQ-2171)."""

    def typed(table: exp.Table, name: str) -> str | None:
        columns = registered.get((table.db, table.name))
        return "money" if columns is not None and _lookup(columns, name) == "money" else None

    return typed


def typed_statement(
    tree: exp.Query, table_map: dict[str, int], ctx: Any, column_types: dict
) -> tuple[exp.Query, dict[tuple[str, str], dict[str, str]]]:
    """``tree`` qualified and its types annotated from the registry, and the registered columns of
    each table it reads, by the synthetic schema each is given. ``tree`` is changed in place."""
    from sqlglot.optimizer.annotate_types import annotate_types
    from sqlglot.optimizer.qualify import qualify
    from sqlglot.schema import MappingSchema

    # Each registered table reference gets a synthetic schema of its own, so the SQLGlot schema has
    # one uniform depth whether the statement qualified the table or not.
    registered: dict[tuple[str, str], dict[str, str]] = {}
    for tbl in tree.find_all(exp.Table):
        table_id = _resolve_table(tbl, table_map)
        if table_id is None:
            continue
        columns = table_columns(table_id, ctx, column_types)
        if not columns:
            # No column of it is known (none registered, or none this role sees): there is
            # nothing to type its columns by, so they are left untyped, as an unregistered
            # table's are -- a SQLGlot schema refuses a table with no columns.
            continue
        db = f"_t{table_id}"
        tbl.set("catalog", None)
        tbl.set("db", exp.to_identifier(db))
        registered[(db, tbl.name)] = columns

    nested: dict[str, Any] = {}
    for (db, name), columns in registered.items():
        nested.setdefault(db, {})[name] = {
            # REQ-2171: an expression over a subtyped column is typed by its base
            col: _registered_type(base_type(raw)) or exp.DataType.build("unknown")
            for col, raw in columns.items()
        }
    schema = MappingSchema(nested, dialect="postgres")
    try:
        qualified = qualify(
            tree,
            schema=schema,
            dialect="postgres",
            validate_qualify_columns=False,
            quote_identifiers=False,
            identify=False,
        )
        annotated = annotate_types(qualified, schema=schema, dialect="postgres")
    except SqlglotError as exc:
        raise UnderivableColumn(
            f"cannot describe the statement's result columns from registered metadata: {exc}"
        ) from exc
    return cast(exp.Query, annotated), registered


#: The named query a stored view's build is, as written, where its columns are named around it
#: (``mv.item_names``, REQ-2131).
NAMED_AROUND = "__provisa_named"


def _as_written(scope: Any, item: exp.Expr) -> tuple[Any, exp.Expr]:
    """``item`` of the statement ``scope`` is of, and its scope: as the query it is named around
    has it, where it is a column of :data:`NAMED_AROUND`, else as it is."""
    from sqlglot.optimizer.scope import Scope

    if not isinstance(item, exp.Column) or not isinstance(scope, Scope):
        return scope, item
    source = scope.sources.get(item.table)
    if not isinstance(source, Scope) or not isinstance(source.expression, exp.Select):
        return scope, item
    named = source.expression.parent
    if not isinstance(named, exp.CTE) or named.alias != NAMED_AROUND:
        return scope, item
    said = named.alias_column_names or [s.alias_or_name for s in source.expression.selects]
    return source, source.expression.selects[said.index(item.name)].unalias()


def _column_source(scope: Any, column: exp.Column) -> tuple[Any, str]:
    """The relation ``column`` reads and its name there, read through every derived table that
    passes the column on unchanged (REQ-039: a governed relation serves a column as it is under
    its exposed name), so the registered column under it types it."""
    from sqlglot.optimizer.scope import Scope

    from provisa.compiler.governed_relation import read_through

    source = scope.sources.get(column.table)
    name = column.name
    while (
        isinstance(source, Scope)
        and isinstance(source.expression, exp.Select)
        and read_through(source.expression.parent) is not None
    ):
        passed = next(
            (
                s
                for s in source.expression.selects
                if s.alias_or_name == name
                and isinstance(s.unalias(), exp.Column)
                and not isinstance(s.unalias().this, exp.Star)
            ),
            None,
        )
        if passed is None:
            return None, name
        inner = cast(exp.Column, passed.unalias())
        name = inner.name
        source, scope = source.sources.get(inner.table), source
    return source, name


def _annotated_shape(
    tree: exp.Query, table_map: dict[str, int], ctx: Any, column_types: dict, *, each: bool = False
) -> list[tuple[str, str]]:
    from sqlglot.optimizer.scope import build_scope

    tree = tree.copy()
    original = list(tree.selects)
    annotated, registered = typed_statement(tree, table_map, ctx, column_types)
    root = build_scope(annotated)
    money_of = statement_columns(annotated, registered_money(registered))
    selects = list(annotated.selects)
    # Positions line up with the statement's own projections unless a star was expanded.
    aligned = original if len(original) == len(selects) else None
    shape: list[tuple[str, str]] = []
    for i, sel in enumerate(selects):
        at, inner = _as_written(root, sel.unalias() if isinstance(sel, exp.Alias) else sel)
        written = aligned[i] if aligned is not None else sel
        name = written.alias if isinstance(written, exp.Alias) else None
        if not name:
            name = (
                _pg_column_name(written.unalias() if isinstance(written, exp.Alias) else written)
                if aligned is not None
                else sel.alias_or_name
            )

        col_type: str | None = None
        if isinstance(inner, exp.Column) and at is not None:
            source, column = _column_source(at, inner)
            if isinstance(source, exp.Table):
                columns = registered.get((source.db, source.name))
                if columns is not None:
                    col_type = _lookup(columns, column)  # the registry's own spelling
        if col_type is None:
            col_type = money_type(inner, money_of)  # REQ-2171: its operators' result, not its base
        if col_type is None:
            derived = sel.type
            if derived is not None and derived.this not in _UNDETERMINED:
                col_type = derived.sql(dialect="postgres")
                if isinstance(inner, exp.Cast):
                    col_type = StatedType(col_type)
            elif _untyped_is_text(inner):
                col_type = "text"
        if col_type is None:
            why = (
                f"cannot describe result column {name!r}: the type of "
                f"{inner.sql(dialect='postgres')} cannot be derived from registered metadata — "
                "CAST the expression to state its type"
            )
            if not each:
                raise UnderivableColumn(why)
            col_type = Underived(why)
        shape.append((name, col_type))
    return shape
