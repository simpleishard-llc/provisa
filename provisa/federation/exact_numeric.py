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
"""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Callable
from typing import Any

from sqlglot import expressions as exp

from provisa.compiler.cte_utils import relation_named
from provisa.core.numeric_type import numeric_size

# The precision registration gives an unsized PostgreSQL numeric (introspect._NUMERIC_PRECISION).
_WIDE_PRECISION = 38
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


def _source_select(schema: str, table: str, held: WideTable, names: list[str]) -> str:
    """The PostgreSQL statement that reads ``names`` of ``schema.table``, each wide one cast
    there: built as a tree and written once, the text ``postgres_query`` sends the source."""
    columns = [
        exp.alias_(
            exp.cast(
                exp.column(c, quoted=True), exp.DataType.build(held.wide[c], dialect="postgres")
            ),
            exp.to_identifier(c, quoted=True),
        )
        if c in held.wide
        else exp.column(c, quoted=True)
        for c in names
    ]
    source = exp.select(*columns).from_(exp.table_(table, db=schema, quoted=True))
    return source.sql(dialect="postgres")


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
        names = [c for c in held.columns if read is None or c in read]
        query = exp.Anonymous(
            this="postgres_query",
            expressions=[
                exp.Literal.string(alias),
                exp.Literal.string(_source_select(schema, name, held, names)),
            ],
        )
        read_remote = exp.select(exp.Star()).from_(exp.Table(this=query))
        replacement = exp.Subquery(
            this=read_remote,
            alias=exp.TableAlias(this=exp.to_identifier(table.alias_or_name, quoted=True)),
        )
        table.replace(replacement)
    return physical
