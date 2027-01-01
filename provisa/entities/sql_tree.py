# Copyright (c) 2026 Kenneth Stott
# Canary: 9c3e71a4-5b2d-4f86-a0e9-d41f7b28c635
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: the nodes the entity builders build their statements from, as SQLGlot trees handed to
the engine seam (``EntityStore.run``/``read``) with no text read.

Each builder makes the node its PostgreSQL text form reads as: an identifier quoted where the text
quoted it, a chain of ``||``, ``AND``, ``OR`` or ``UNION ALL`` nested as the parser nests it (to
the left), a function as the PostgreSQL parser builds it (:func:`func`)."""

# Requirements: REQ-913, REQ-2281

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence

from sqlglot import exp

from provisa.entities.model import Entity
from provisa.entities.normalize import effective_rules, normalize_expr

#: The SQL types the entity store's columns are declared as, by their PostgreSQL spelling.
TYPES: dict[str, exp.DType] = {
    "TEXT": exp.DType.TEXT,
    "DOUBLE PRECISION": exp.DType.DOUBLE,
    "TIMESTAMP": exp.DType.TIMESTAMP,
    "BOOLEAN": exp.DType.BOOLEAN,
    "INTEGER": exp.DType.INT,
    "BIGINT": exp.DType.BIGINT,
}


def func(name: str, *args: exp.Expr) -> exp.Expr:
    """``name(args)`` as the PostgreSQL parser builds the call: no text is read."""
    return exp.func(name, *args, dialect="postgres")


def lit(value: str) -> exp.Literal:
    return exp.Literal.string(value)


def num(value: float) -> exp.Expr:
    return exp.Literal.number(value)


def boolean(value: bool) -> exp.Boolean:
    return exp.Boolean(this=value)


def col(name: str, table: str | None = None, *, quoted: bool = False) -> exp.Column:
    """Column ``name`` (of ``table``), quoted where the statement's text quoted it."""
    return exp.Column(
        this=exp.to_identifier(name, quoted=quoted),
        table=None if table is None else exp.to_identifier(table),
    )


def col_of(table: exp.Table, name: str) -> exp.Column:
    """Column ``name`` qualified by the whole of table node ``table`` (its catalog, schema and
    name), as the parser reads ``<table ref>.name``."""
    out = exp.Column(this=exp.to_identifier(name), table=table.args["this"].copy())
    for part in ("db", "catalog"):
        held = table.args.get(part)
        if held is not None:
            out.set(part, held.copy())
    return out


def c(ref: str) -> exp.Column:
    """Column ``ref``: ``name``, ``alias.name`` or ``alias.*``, as the parser reads that name."""
    table, _, name = ref.rpartition(".")
    this: exp.Expr = exp.Star() if name == "*" else exp.to_identifier(name)
    return exp.Column(this=this, table=exp.to_identifier(table) if table else None)


def typed(kind: str) -> exp.DataType:
    return exp.DataType(this=TYPES[kind])


def cast(value: exp.Expr, kind: str) -> exp.Cast:
    return exp.Cast(this=value, to=typed(kind))


def null_of(kind: str) -> exp.Cast:
    return cast(exp.Null(), kind)


def aliased(value: exp.Expr, name: str) -> exp.Alias:
    return exp.Alias(this=value, alias=exp.to_identifier(name))


def _left(parts: Sequence[exp.Expr], node: Callable[[exp.Expr, exp.Expr], exp.Expr]) -> exp.Expr:
    """``parts`` chained by ``node``, nested to the left as the parser nests a chain."""
    out = parts[0]
    for part in parts[1:]:
        out = node(out, part)
    return out


def concat(parts: Sequence[exp.Expr]) -> exp.Expr:
    """``a || b || ...``."""
    return _left(parts, lambda a, b: exp.DPipe(this=a, expression=b, safe=True))


def and_all(parts: Sequence[exp.Expr]) -> exp.Expr:
    return _left(parts, lambda a, b: exp.And(this=a, expression=b))


def or_all(parts: Sequence[exp.Expr]) -> exp.Expr:
    return _left(parts, lambda a, b: exp.Or(this=a, expression=b))


def eq(left: exp.Expr, right: exp.Expr) -> exp.EQ:
    return exp.EQ(this=left, expression=right)


def neq(left: exp.Expr, right: exp.Expr) -> exp.NEQ:
    return exp.NEQ(this=left, expression=right)


def lt(left: exp.Expr, right: exp.Expr) -> exp.LT:
    return exp.LT(this=left, expression=right)


def lte(left: exp.Expr, right: exp.Expr) -> exp.LTE:
    return exp.LTE(this=left, expression=right)


def gt(left: exp.Expr, right: exp.Expr) -> exp.GT:
    return exp.GT(this=left, expression=right)


def gte(left: exp.Expr, right: exp.Expr) -> exp.GTE:
    return exp.GTE(this=left, expression=right)


def not_(value: exp.Expr) -> exp.Not:
    return exp.Not(this=value)


def paren(value: exp.Expr) -> exp.Paren:
    return exp.Paren(this=value)


def div(left: exp.Expr, right: exp.Expr) -> exp.Div:
    """``left / right`` as the PostgreSQL parser reads it: a typed division."""
    return exp.Div(this=left, expression=right, typed=True, safe=False)


def is_not_null(value: exp.Expr) -> exp.Is:
    return exp.Is(this=value, expression=exp.Null(), negate=True)


def is_null(value: exp.Expr) -> exp.Is:
    return exp.Is(this=value, expression=exp.Null())


def like(value: exp.Expr, pattern: str, *, negate: bool = False) -> exp.Like:
    out = exp.Like(this=value, expression=lit(pattern))
    if negate:
        out.set("negate", True)
    return out


def exists(query: exp.Query) -> exp.Exists:
    return exp.Exists(this=query)


def in_query(value: exp.Expr, query: exp.Query) -> exp.In:
    """``value IN (query)``."""
    return exp.In(this=value, query=exp.Subquery(this=query))


def in_values(value: exp.Expr, values: Sequence[exp.Expr]) -> exp.In:
    return exp.In(this=value, expressions=list(values))


def case(
    whens: Sequence[tuple[exp.Expr, exp.Expr]],
    default: exp.Expr | None = None,
    this: exp.Expr | None = None,
) -> exp.Case:
    """``CASE [this] WHEN w THEN t ... [ELSE default] END``."""
    out = exp.Case(ifs=[exp.If(this=w, true=t) for w, t in whens])
    if this is not None:
        out.set("this", this)
    if default is not None:
        out.set("default", default)
    return out


def count(value: exp.Expr | None = None, *, distinct: bool = False) -> exp.Count:
    """``COUNT(*)``, ``COUNT(value)`` or ``COUNT(DISTINCT value)``."""
    if value is None:
        return exp.Count(this=exp.Star(), big_int=True)
    if distinct:
        value = exp.Distinct(expressions=[value])
    return exp.Count(this=value, big_int=True)


def asc(value: exp.Expr) -> exp.Ordered:
    """``value`` ascending, as PostgreSQL orders it (nulls last)."""
    return exp.Ordered(this=value, nulls_first=False)


def desc(value: exp.Expr, *, nulls_last: bool = False) -> exp.Ordered:
    """``value DESC`` (nulls first, as PostgreSQL orders it) or ``value DESC NULLS LAST``."""
    return exp.Ordered(this=value, desc=True, nulls_first=not nulls_last)


def over(
    fn: exp.Expr, partition: Sequence[exp.Expr] = (), order: Sequence[exp.Ordered] = ()
) -> exp.Window:
    """``fn OVER (PARTITION BY partition ORDER BY order)``."""
    out = exp.Window(this=fn, over="OVER")
    if partition:
        out.set("partition_by", list(partition))
    if order:
        out.set("order", exp.Order(expressions=list(order)))
    return out


def row_number(partition: Sequence[exp.Expr], order: Sequence[exp.Ordered]) -> exp.Window:
    return over(exp.RowNumber(), partition, order)


def string_agg(value: exp.Expr, separator: str, order: Sequence[exp.Ordered]) -> exp.GroupConcat:
    """``STRING_AGG(value, separator ORDER BY order)``."""
    return exp.GroupConcat(
        this=exp.Order(this=value, expressions=list(order)), separator=lit(separator)
    )


def in_list(value: exp.Expr, values: Iterable[str]) -> exp.In:
    """``value IN (...)`` of ``values``' literals, sorted."""
    return exp.In(this=value, expressions=[lit(v) for v in sorted(values)])


def _set(selects: Sequence[exp.Query], *, distinct: bool) -> exp.Query:
    out = selects[0]
    for query in selects[1:]:
        out = exp.Union(this=out, expression=query, distinct=distinct)
    return out


def union_all(selects: Sequence[exp.Query]) -> exp.Query:
    """``a UNION ALL b UNION ALL ...``, nested to the left."""
    return _set(selects, distinct=False)


def union(selects: Sequence[exp.Query]) -> exp.Query:
    """``a UNION b UNION ...``, nested to the left."""
    return _set(selects, distinct=True)


def derived(query: exp.Query, alias: str) -> exp.Subquery:
    """``(query) alias``."""
    return exp.Subquery(this=query, alias=exp.TableAlias(this=exp.to_identifier(alias)))


def select(
    columns: Sequence[exp.Expr],
    source: exp.Expr,
    *,
    where: exp.Expr | None = None,
    distinct: bool = False,
    joins: Sequence[tuple[exp.Expr, exp.Expr]] = (),
) -> exp.Select:
    """``SELECT [DISTINCT] columns FROM source [JOIN j ON c ...] [WHERE where]``."""
    statement = exp.Select(expressions=list(columns), from_=exp.From(this=source))
    if distinct:
        statement.set("distinct", exp.Distinct())
    if joins:
        statement.set("joins", [exp.Join(this=j, on=on) for j, on in joins])
    if where is not None:
        statement.set("where", exp.Where(this=where))
    return statement


def table_as(table: exp.Table, alias: str) -> exp.Table:
    """``table alias``."""
    out = table.copy()
    out.set("alias", exp.TableAlias(this=exp.to_identifier(alias)))
    return out


def join(
    source: exp.Expr,
    on: exp.Expr | None = None,
    *,
    side: str | None = None,
    kind: str | None = None,
) -> exp.Join:
    """``[side] JOIN source ON on``, or ``CROSS JOIN source`` (``kind``)."""
    out = exp.Join(this=source)
    if on is not None:
        out.set("on", on)
    if side is not None:
        out.set("side", side)
    if kind is not None:
        out.set("kind", kind)
    return out


def query(
    columns: Sequence[exp.Expr],
    source: exp.Expr | None = None,
    *,
    joins: Sequence[exp.Join] = (),
    where: exp.Expr | None = None,
    group: Sequence[exp.Expr] = (),
    having: exp.Expr | None = None,
    distinct: bool = False,
) -> exp.Select:
    """``SELECT [DISTINCT] columns [FROM source joins] [WHERE] [GROUP BY] [HAVING]``."""
    statement = exp.Select(expressions=list(columns))
    if source is not None:
        statement.set("from_", exp.From(this=source))
    if distinct:
        statement.set("distinct", exp.Distinct())
    if joins:
        statement.set("joins", list(joins))
    if where is not None:
        statement.set("where", exp.Where(this=where))
    if group:
        statement.set("group", exp.Group(expressions=list(group)))
    if having is not None:
        statement.set("having", exp.Having(this=having))
    return statement


def ordered(statement: exp.Select, columns: Sequence[exp.Expr]) -> exp.Select:
    """``statement ORDER BY columns``, each ascending."""
    statement.set("order", exp.Order(expressions=[asc(c) for c in columns]))
    return statement


def create_as(table: exp.Table, statement: exp.Query) -> exp.Create:
    """``CREATE TABLE table AS statement``."""
    return exp.Create(this=table, kind="TABLE", expression=statement)


def drop(table: exp.Table, *, if_exists: bool = True) -> exp.Drop:
    """``DROP TABLE [IF EXISTS] table``."""
    return exp.Drop(tables=[table], kind="TABLE", exists=if_exists)


def names(columns: Iterable[tuple[str, str]]) -> list[exp.Column]:
    return [col(name) for name, _ in columns]


def create_table(table: exp.Table, columns: Iterable[tuple[str, str]]) -> exp.Create:
    """``CREATE TABLE IF NOT EXISTS table (name TYPE, ...)``."""
    defs = [exp.ColumnDef(this=exp.to_identifier(n), kind=typed(k)) for n, k in columns]
    return exp.Create(this=exp.Schema(this=table, expressions=defs), kind="TABLE", exists=True)


def add_column(table: exp.Table, name: str, kind: str) -> exp.Alter:
    """``ALTER TABLE table ADD COLUMN IF NOT EXISTS name TYPE``."""
    added = exp.ColumnDef(this=exp.to_identifier(name), kind=typed(kind), exists=True)
    return exp.Alter(this=table, kind="TABLE", actions=[added])


def delete(table: exp.Table, where: exp.Expr | None = None) -> exp.Delete:
    statement = exp.Delete(this=table)
    if where is not None:
        statement.set("where", exp.Where(this=where))
    return statement


def update(
    table: exp.Table, sets: Sequence[tuple[str, exp.Expr]], where: exp.Expr | None = None
) -> exp.Update:
    """``UPDATE table SET name = value, ... [WHERE where]``."""
    statement = exp.Update(this=table, expressions=[eq(col(n), v) for n, v in sets])
    if where is not None:
        statement.set("where", exp.Where(this=where))
    return statement


def insert(table: exp.Table, columns: Iterable[tuple[str, str]], query: exp.Query) -> exp.Insert:
    """``INSERT INTO table (names) query``."""
    listed = [exp.to_identifier(n) for n, _ in columns]
    return exp.Insert(this=exp.Schema(this=table, expressions=listed), expression=query)


def insert_values(
    table: exp.Table, columns: Iterable[tuple[str, str]], rows: Sequence[Sequence[exp.Expr]]
) -> exp.Insert:
    """``INSERT INTO table (names) VALUES (row), ...``."""
    listed = [exp.to_identifier(n) for n, _ in columns]
    values = exp.Values(expressions=[exp.Tuple(expressions=list(r)) for r in rows])
    return exp.Insert(this=exp.Schema(this=table, expressions=listed), expression=values)


def quoted_col(name: str) -> exp.Column:
    return col(name, quoted=True)


def row_key_expr(
    entity_name: str,
    table_name: str,
    columns: Iterable[str],
    name_of: Callable[[str], exp.Expr] = quoted_col,
) -> exp.Expr:
    """The locator of a source row of ``table_name``: the entity, the table and the row's key
    ``columns`` (each as ``name_of`` names it) as text, hashed (REQ-2281 amended 2026-12-02). A
    grounded edge source reads its rows by the same key, and a foreign key holding a row's
    single-column key locates that row by it (:mod:`provisa.entities.graph`). A digest of values, so
    it is written to no table a reader is served: a link holds the row's random key instead
    (REQ-2394, ``build.ROW_KEY_COLUMNS``)."""
    parts: list[exp.Expr] = []
    for c in sorted(set(columns)):
        if parts:
            parts.append(lit("␟"))
        parts.append(func("coalesce", cast(name_of(c), "TEXT"), lit("")))
    return func("md5", concat([lit(f"{entity_name}|{table_name}|"), *parts]))


def value_expr(
    entity: Entity,
    role: str,
    key_space: str | None,
    column_rules: Iterable[str],
    raw: exp.Expr,
) -> exp.Expr:
    """``raw``'s normalized value as a value of ``role`` (of kind ``key_space``) compares it: its
    own (REQ-2281 amended 2026-12-14); a build matches an alias as the name it stands for
    (:func:`matched_name`)."""
    return normalize_expr(raw, effective_rules(entity.rules_for(role, key_space), column_rules))


def matched_name(entity: Entity, name: exp.Expr) -> exp.Expr:
    """The name ``name``, a name of ``entity`` normalized, is matched as: the one a steward's alias
    says it stands for, else itself."""
    if not entity.aliases:
        return name
    whens = [
        exp.If(this=lit(alias), true=lit(canonical))
        for alias, canonical in sorted(entity.aliases.items())
    ]
    return exp.Case(this=name, ifs=whens, default=name.copy())
