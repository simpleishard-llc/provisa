# Copyright (c) 2026 Kenneth Stott
# Canary: 5b1fa2cb-5827-499e-b3f5-2c2111d73f56
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Exact reads of a PostgreSQL numeric on DuckDB (REQ-2167).

DuckDB's PostgreSQL reader takes a numeric with no precision as a double, so its value is rounded
before anything Provisa writes can cast it. Registration records such a column as
``numeric(38, s)``, ``s`` the largest scale of its values (``introspect._sized_numeric``). On
DuckDB, a statement reading one is given the table through ``postgres_query``: PostgreSQL itself
casts the column to ``numeric(38, s)``, which DuckDB holds exactly as ``DECIMAL(38, s)``. Only
the columns the statement names are read, as the attached scan reads them. PostgreSQL filters are
already applied in DuckDB on this route (``duckdb_extensions``: filter pushdown is off), so
nothing is read that the scan would not have read. A domain over a sized numeric, which DuckDB
reads as text, is cast to the numeric the same way, and so is a column a person gave another
size than the measured one (``numeric(20,5)``): it records that size as its native type.

The registered size may be one registration measured, and a value written later can have more
decimals than it keeps (REQ-826). A read never rounds one (REQ-1961, a value that is not the
registered type is refused): PostgreSQL says beside each value whether the registered size
holds it -- too many decimals would be rounded, too many digits before the point refused by
PostgreSQL's own error -- and casts only one it holds; DuckDB refuses one it does not, naming the
column and the table, where the statement computes on it. A row the
statement filters out by another column first, and a statement that does not read the column,
are answered.
"""

# Requirements: REQ-826, REQ-1961, REQ-2167

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Callable
from typing import Any

from sqlglot import expressions as exp

from provisa.compiler.cte_utils import relation_named
from provisa.core.numeric_type import numeric_size
from provisa.core.pg_error import END, MARK
from provisa.core.repositories.table import qualified_name

# The precision registration gives an unsized PostgreSQL numeric (introspect._NUMERIC_PRECISION).
_WIDE_PRECISION = 38
# PostgreSQL's numeric_value_out_of_range: the registered size does not hold the value.
_OUT_OF_RANGE = "22003"
# Source kinds DuckDB reads through its PostgreSQL reader.
_POSTGRES_KINDS = frozenset({"postgresql", "cockroachdb", "yugabytedb", "greenplum"})


@dataclass(frozen=True)
class WideTable:
    """A PostgreSQL-read table with a wide numeric: its registered columns in order, the type
    each wide one is read as (``numeric(p,s)``), and the table's registered name
    (``source.schema.table``), which a refusal names."""

    columns: tuple[str, ...]
    wide: dict[str, str]
    name: str


Addressed = dict[tuple[str, str, str], WideTable]


# The last build's tables read: (the build's table list, what it holds). One lookup per build.
_BUILT: list[tuple[Any, Addressed]] = []


def wide_tables_of_build(state: Any) -> Addressed:
    """:func:`wide_numeric_tables` of the current build, worked out once per build."""
    tables = state.schema_build_cache.get("tables", [])
    for built, found in _BUILT:
        if built is tables:
            return found
    found = wide_numeric_tables(state)
    _BUILT[:] = [(tables, found)]
    return found


def wide_numeric_tables(state: Any) -> Addressed:
    """``(catalog, schema, table) -> WideTable`` for every registered table of a PostgreSQL-read
    source holding a column registration sized from an unsized numeric, a size a person declared
    over one, or the sized numeric under its domain: each records a native type
    (``introspect._domain_bases``, ``ir_types.declared_numeric_native``)."""
    found: Addressed = {}
    for table in state.schema_build_cache.get("tables", []):
        if state.source_types.get(table["source_id"]) not in _POSTGRES_KINDS:
            continue
        wide = {
            c["column_name"]: c["data_type"]
            for c in table["columns"]
            if (size := numeric_size(c["data_type"])) is not None
            and (size[0] == _WIDE_PRECISION or c.get("native_type") is not None)
        }
        if wide:
            key = (state.catalog_for(table["source_id"]), table["schema_name"], table["table_name"])
            found[key] = WideTable(
                tuple(c["column_name"] for c in table["columns"]), wide, qualified_name(table)
            )
    return found


def _columns_read(tree: exp.Expr, table: exp.Table) -> set[str] | None:  # pyright: ignore[reportPrivateImportUsage]
    """The columns ``tree`` reads of ``table``, or None when it may read every one (a star of
    it, or a column it does not qualify, which may be any table's). A qualifier names the relation
    of the nearest statement that reads one by it: every governed relation reads its table by the
    same name (REQ-039)."""
    read: set[str] = set()
    for star in tree.find_all(exp.Star):
        if not isinstance(star.parent, exp.Column) or not star.parent.table:
            return None
    for column in tree.find_all(exp.Column):
        if not column.table:
            return None
        if relation_named(column) is table:
            if isinstance(column.this, exp.Star):
                return None
            read.add(column.name)
    return read


def _rounds(held: WideTable, column: str) -> str:
    """The name the source's read gives the flag of wide ``column``: whether its cast changed the
    value. By position, so it is short enough for any identifier, and never a column's name."""
    name = f"provisa_rounds_{held.columns.index(column)}"
    while name in held.columns:
        name += "_"
    return name


def _source_select(schema: str, table: str, held: WideTable, names: list[str]) -> str:
    """The PostgreSQL statement that reads ``names`` of ``schema.table``, each wide one cast
    there, with a flag beside it (:func:`_rounds`): built as a tree and written once, the text
    ``postgres_query`` sends the source."""
    columns: list[exp.Expr] = []
    for name in names:
        column = exp.column(name, quoted=True)
        if name not in held.wide:
            columns.append(column)
            continue
        changed = _not_held(column, held.wide[name])
        # Cast only a value the size holds: PostgreSQL refuses one with too many digits before
        # the point by its own error, which would name neither the column nor what to do. The
        # cast is outside the CASE, whose result would otherwise be a numeric with no size, which
        # DuckDB's reader takes as a double.
        held_value = exp.case().when(changed.copy(), exp.null()).else_(column.copy())
        kept = exp.cast(held_value, exp.DataType.build(held.wide[name], dialect="postgres"))
        columns.append(exp.alias_(kept, exp.to_identifier(name, quoted=True)))
        columns.append(exp.alias_(changed, exp.to_identifier(_rounds(held, name), quoted=True)))
    source = exp.select(*columns).from_(exp.table_(table, db=schema, quoted=True))
    return source.sql(dialect="postgres")


def _not_held(column: exp.Expr, data_type: str) -> exp.Expr:
    """Whether the value of ``column`` is not one ``numeric(p,s)`` holds as it is: it has more
    than ``s`` decimals, which a cast would round, or ``p - s`` digits or more before the point,
    which a cast refuses. Null for a null value."""
    size = numeric_size(data_type)
    assert size is not None  # wide_numeric_tables holds sized numerics alone
    precision, scale = size
    rounded = exp.Round(this=column.copy(), decimals=exp.Literal.number(scale))
    bound = exp.Literal.number("1" + "0" * (precision - scale))
    return exp.or_(
        exp.NEQ(this=column.copy(), expression=rounded.copy()),
        exp.GTE(this=exp.Abs(this=rounded), expression=bound),
    )


def _kept(held: WideTable, name: str) -> exp.Expr:
    """Column ``name`` of the source's read: a wide one is refused where its cast changed it."""
    column = exp.column(name, quoted=True)
    if name not in held.wide:
        return column
    refusal = (
        f"{MARK} {_OUT_OF_RANGE}: column {name!r} of {held.name} holds a value its registered "
        f"type {held.wide[name]} does not hold: register the column as numeric(p,s), s the most "
        f"decimals and p - s the most digits before the point a value of it can have{END}"
    )
    refused = exp.Anonymous(this="error", expressions=[exp.Literal.string(refusal)])
    value = exp.case().when(exp.column(_rounds(held, name), quoted=True), refused).else_(column)
    return exp.alias_(value, exp.to_identifier(name, quoted=True))


class NotAttached(RuntimeError):
    """A table holding a wide numeric whose remote the engine has not attached."""


def exact_numeric_reads(
    physical: exp.Expr,
    wide: Addressed,
    remote_of: Callable[[tuple[str, str, str]], tuple[str, str, str] | None],
) -> exp.Expr:
    """The DuckDB physical tree with each table holding a wide numeric read through
    ``postgres_query`` on the remote it stands for (``remote_of``: a view's raw attach alias and
    remote address), changed in place."""
    targets = [
        t
        for t in physical.find_all(exp.Table)
        if (t.catalog, t.db, t.name) in wide and isinstance(t.this, exp.Identifier)
    ]
    for table in targets:
        view = (table.catalog, table.db, table.name)
        held = wide[view]
        remote = remote_of(view)
        if remote is None:
            raise NotAttached(f"{'.'.join(view)} holds an exact numeric but is not attached")
        alias, schema, name = remote
        read = _columns_read(physical, table)
        # A statement that reads no column (SELECT 1) still needs the rows, and a SELECT a column.
        names = [c for c in held.columns if read is None or c in read] or [held.columns[0]]
        query = exp.Anonymous(
            this="postgres_query",
            expressions=[
                exp.Literal.string(alias),
                exp.Literal.string(_source_select(schema, name, held, names)),
            ],
        )
        # The star binds the source's columns in the order it sends them. postgres_query reads them
        # as if in that order even where a statement names all of them in another (postgres_scanner
        # 2.0.0: a numeric's bytes were taken as the flag), so nothing names them directly.
        sent = exp.select(exp.Star()).from_(exp.Table(this=query)).subquery("sent")
        read_remote = exp.select(*(_kept(held, c) for c in names)).from_(sent)
        replacement = exp.Subquery(
            this=read_remote,
            alias=exp.TableAlias(this=exp.to_identifier(table.alias_or_name, quoted=True)),
        )
        table.replace(replacement)
    return physical
