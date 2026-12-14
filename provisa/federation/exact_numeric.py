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
reads as text, is cast to the numeric the same way.

The registered size may be one registration measured, and a value written later can have more
decimals than it keeps (REQ-826). A read never rounds one (REQ-1961, a value that is not the
registered type is refused): PostgreSQL says beside each value whether its cast changed it, and
DuckDB refuses a changed one, naming the column, where the statement computes on it. A row the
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

# The precision registration gives an unsized PostgreSQL numeric (introspect._NUMERIC_PRECISION).
_WIDE_PRECISION = 38
# PostgreSQL's numeric_value_out_of_range: the registered size does not hold the value.
_OUT_OF_RANGE = "22003"
# Source kinds DuckDB reads through its PostgreSQL reader.
_POSTGRES_KINDS = frozenset({"postgresql", "cockroachdb", "yugabytedb", "greenplum"})


@dataclass(frozen=True)
class WideTable:
    """A PostgreSQL-read table with a wide numeric: its registered columns in order, and the
    type each wide one is read as (``numeric(38,s)``)."""

    columns: tuple[str, ...]
    wide: dict[str, str]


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
    source holding a column registration sized from an unsized numeric, or typed by the sized
    numeric under its domain (which records a native type: ``introspect._domain_bases``)."""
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
            found[key] = WideTable(tuple(c["column_name"] for c in table["columns"]), wide)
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
        cast = exp.cast(column, exp.DataType.build(held.wide[name], dialect="postgres"))
        changed = exp.NEQ(this=column.copy(), expression=cast.copy())
        columns.append(exp.alias_(cast, exp.to_identifier(name, quoted=True)))
        columns.append(exp.alias_(changed, exp.to_identifier(_rounds(held, name), quoted=True)))
    source = exp.select(*columns).from_(exp.table_(table, db=schema, quoted=True))
    return source.sql(dialect="postgres")


def _kept(view: tuple[str, str, str], held: WideTable, name: str) -> exp.Expr:
    """Column ``name`` of the source's read: a wide one is refused where its cast changed it."""
    column = exp.column(name, quoted=True)
    if name not in held.wide:
        return column
    size = numeric_size(held.wide[name])
    assert size is not None  # wide_numeric_tables holds sized numerics alone
    refusal = (
        f"{MARK} {_OUT_OF_RANGE}: column {name!r} of {'.'.join(view)} holds a value with more "
        f"than {size[1]} decimals, which its registered type {held.wide[name]} would round: "
        f"register the column as numeric({_WIDE_PRECISION},s), s the most decimals a value of it "
        f"can have{END}"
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
        read_remote = exp.select(*(_kept(view, held, c) for c in names)).from_(sent)
        replacement = exp.Subquery(
            this=read_remote,
            alias=exp.TableAlias(this=exp.to_identifier(table.alias_or_name, quoted=True)),
        )
        table.replace(replacement)
    return physical
