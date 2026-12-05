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
the engine seam (``EntityStore.run_tree``/``read_tree``) with no text read.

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
}


def func(name: str, *args: exp.Expr) -> exp.Expr:
    """``name(args)`` as the PostgreSQL parser builds the call: no text is read."""
    return exp.func(name, *args, dialect="postgres")


def lit(value: str) -> exp.Literal:
    return exp.Literal.string(value)


def col(name: str, table: str | None = None, *, quoted: bool = False) -> exp.Column:
    """Column ``name`` (of ``table``), quoted where the statement's text quoted it."""
    return exp.Column(
        this=exp.to_identifier(name, quoted=quoted),
        table=None if table is None else exp.to_identifier(table),
    )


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


def names(columns: Iterable[tuple[str, str]]) -> list[exp.Column]:
    return [col(name) for name, _ in columns]


def create_table(table: exp.Table, columns: Iterable[tuple[str, str]]) -> exp.Create:
    """``CREATE TABLE IF NOT EXISTS table (name TYPE, ...)``."""
    defs = [exp.ColumnDef(this=exp.to_identifier(n), kind=typed(k)) for n, k in columns]
    return exp.Create(this=exp.Schema(this=table, expressions=defs), kind="TABLE", exists=True)


def delete(table: exp.Table, where: exp.Expr | None = None) -> exp.Delete:
    statement = exp.Delete(this=table)
    if where is not None:
        statement.set("where", exp.Where(this=where))
    return statement


def insert(table: exp.Table, columns: Iterable[tuple[str, str]], query: exp.Query) -> exp.Insert:
    """``INSERT INTO table (names) query``."""
    listed = [exp.to_identifier(n) for n, _ in columns]
    return exp.Insert(this=exp.Schema(this=table, expressions=listed), expression=query)


def quoted_col(name: str) -> exp.Column:
    return col(name, quoted=True)


def row_key_expr(
    entity_name: str,
    table_name: str,
    columns: Iterable[str],
    name_of: Callable[[str], exp.Expr] = quoted_col,
) -> exp.Expr:
    """The key of a source row of ``table_name``: the entity, the table and the row's key
    ``columns`` (each as ``name_of`` names it) as text, hashed (REQ-2281 amended 2026-12-02). A
    grounded edge source reads its rows by the same key, and a foreign key holding a row's
    single-column key locates that row by it (:mod:`provisa.entities.graph`)."""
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
    """``raw``'s normalized value as a value of ``role`` (of kind
    ``key_space``) compares it; an alias of a name is matched as the name it stands for."""
    rules = effective_rules(entity.rules_for(role, key_space), column_rules)
    normalized = normalize_expr(raw, rules)
    if role != "name" or not entity.aliases:
        return normalized
    whens = [
        exp.If(this=lit(alias), true=lit(canonical))
        for alias, canonical in sorted(entity.aliases.items())
    ]
    return exp.Case(this=normalized, ifs=whens, default=normalized.copy())
