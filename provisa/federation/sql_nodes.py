# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8b1d64-9c2e-4a57-b0d3-6e41a7c95f18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SQLGlot nodes for the statements federation writes to its engines and stores (REQ-913).

REQ-913 (amended 2026-12-02): Provisa's own statements to its stores and engines are built with
SQLGlot builders, and every name from configuration is an identifier node, so no configured name
is spliced into SQL text. These are the few node shapes the engine and store modules share; each
statement is rendered once, by its dialect's generator, where it is handed to the driver.
"""

from __future__ import annotations

import functools
from collections.abc import Iterable, Mapping, Sequence

import sqlglot.expressions as exp
from sqlglot.dialects.dialect import Dialect


def table(*parts: str | None) -> exp.Table:
    """A table named by its quoted ``parts`` (catalog, schema, table; a ``None`` part is
    omitted): ``table("c", "s", "t")`` is ``"c"."s"."t"`` in a double-quoting dialect."""
    names = [p for p in parts if p is not None]
    if not names or len(names) > 3:
        raise ValueError(f"a table is named by one to three parts, not {parts!r}")
    *rest, name = names
    db = rest[-1] if rest else None
    catalog = rest[0] if len(rest) == 2 else None
    return exp.table_(name, db=db, catalog=catalog, quoted=True)


def column(name: str, table_alias: str | None = None) -> exp.Column:
    """The quoted column ``name``, qualified by ``table_alias`` when given."""
    return exp.column(name, table=table_alias, quoted=True)


def columns(names: Iterable[str], table_alias: str | None = None) -> list[exp.Column]:
    return [column(n, table_alias) for n in names]


def row(names: Sequence[str]) -> exp.Tuple:
    """``("a", "b")``: the columns ``names`` as one row value."""
    return exp.Tuple(expressions=columns(names))


def placeholders(n: int) -> exp.Tuple:
    """``(?, ?, ...)``: ``n`` driver-bound values, spelled by the dialect (``%s`` for psycopg)."""
    return exp.Tuple(expressions=[exp.Placeholder() for _ in range(n)])


def decimal_type(precision: int, scale: int, *, big: bool = False) -> exp.DataType:
    """``DECIMAL(precision, scale)``, spelled by the dialect (``NUMERIC`` for BigQuery, a
    ``Nullable(Decimal(p, s))`` for ClickHouse). ``big`` is BigQuery's ``BIGNUMERIC``."""
    kind = exp.DataType.Type.BIGDECIMAL if big else exp.DataType.Type.DECIMAL
    size = [exp.DataTypeParam(this=exp.Literal.number(n)) for n in (precision, scale)]
    return exp.DataType(this=kind, expressions=size)


def schema(target: exp.Table, names: Sequence[str]) -> exp.Schema:
    """``target ("a", "b")``: an INSERT's target table with its column list."""
    return exp.Schema(this=target, expressions=[exp.to_identifier(n, quoted=True) for n in names])


def drop_table(target: exp.Table, *, cascade: bool = False) -> exp.Drop:
    """``DROP TABLE IF EXISTS target``."""
    return exp.Drop(tables=[target], kind="TABLE", exists=True, cascade=cascade)


def drop_view(target: exp.Table) -> exp.Drop:
    """``DROP VIEW IF EXISTS target``."""
    return exp.Drop(tables=[target], kind="VIEW", exists=True)


def create_schema(target: exp.Table) -> exp.Create:
    """``CREATE SCHEMA IF NOT EXISTS target`` (``target`` names the schema as its table part)."""
    return exp.Create(this=target, kind="SCHEMA", exists=True)


def create_view(target: exp.Table, query: exp.Query, *, replace: bool = False) -> exp.Create:
    """``CREATE [OR REPLACE] VIEW target AS query``."""
    return exp.Create(this=target, kind="VIEW", expression=query, replace=replace)


def select_all(source: exp.Expr) -> exp.Select:
    """``SELECT * FROM source``."""
    return exp.select(exp.Star()).from_(source)


def table_function(
    name: str, location: str, named: Mapping[str, object] | None = None
) -> exp.Anonymous:
    """``name('location', k := v, ...)``: a reader table function (DuckDB's ``read_parquet``,
    ``iceberg_scan``) over ``location``, with ``named`` as its named arguments."""
    arguments: list[exp.Expr] = [exp.Literal.string(location)]
    arguments += [
        exp.PropertyEQ(this=exp.to_identifier(key), expression=exp.convert(value))
        for key, value in (named or {}).items()
    ]
    return exp.Anonymous(this=name, expressions=arguments)


def insert_select(target: exp.Table, names: Sequence[str], source: exp.Expr) -> exp.Insert:
    """``INSERT INTO target (names) SELECT names FROM source``."""
    query = exp.select(*columns(names)).from_(source)
    return exp.Insert(this=schema(target, names), expression=query)


def keys_in(keys: Sequence[str], values: exp.Expr) -> exp.In:
    """``(k1, k2) IN values``: the rows whose key ``keys`` is one of ``values`` (a subquery or a
    list of rows)."""
    if isinstance(values, exp.Query):
        return exp.In(this=row(keys), query=exp.Subquery(this=values))
    return exp.In(this=row(keys), expressions=values.expressions)


def all_equal(pairs: Iterable[tuple[exp.Expr, exp.Expr]]) -> exp.Expr:
    """``a1 = b1 AND a2 = b2 ...``."""
    return exp.and_(*(exp.EQ(this=a, expression=b) for a, b in pairs))


def count_star() -> exp.Count:
    return exp.Count(this=exp.Star())


@functools.cache
def pyformat_dialect(name: str) -> Dialect:
    """``name``'s dialect whose generator writes a bare placeholder as ``%s``, the bind marker of a
    pyformat DBAPI driver (the Snowflake connector's default). A custom dialect generator is how
    SQLGlot writes a driver's own spelling (REQ-913, amended 2026-12-02)."""
    base = type(Dialect.get_or_raise(name))

    class Generator(base.Generator):  # type: ignore[name-defined,misc]
        def placeholder_sql(self, expression: exp.Placeholder) -> str:
            return "%s" if not expression.this else super().placeholder_sql(expression)

    return type(f"{base.__name__}Pyformat", (base,), {"Generator": Generator})()
