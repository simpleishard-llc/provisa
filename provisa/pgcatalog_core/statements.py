# Copyright (c) 2026 Kenneth Stott
# Canary: 5ebaad51-f16f-4e61-9e84-1a97efc09f79
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A client's statement on PostgreSQL's catalog (REQ-532): whether it reads a catalog relation,
and the statement addressed to the tables a host keeps its catalog in.

The relations are PostgreSQL 17's (:data:`pg17.RELATIONS`): a name a statement qualifies is the
relation of that schema; a bare name is pg_catalog's first, then information_schema's, as
PostgreSQL's search path has them; a common table expression of the statement's own hides a bare
catalog name. Where a relation is kept is the host's: :func:`address` hands each relation a
statement reads to the host's ``place``.
"""

# Requirements: REQ-532
from __future__ import annotations

from collections.abc import Callable

import sqlglot
import sqlglot.expressions as exp

from provisa.pgcatalog_core.pg17 import RELATIONS
from provisa.pgcatalog_core.pg_text import PostgresText

PG_CATALOG = "pg_catalog"
INFORMATION_SCHEMA = "information_schema"
#: The schemas a client names a catalog in.
CATALOG_SCHEMAS = frozenset(schema for schema, _ in RELATIONS)
#: Every catalog relation's name, in either schema.
CATALOG_NAMES = frozenset(name for _, name in RELATIONS)

#: Where a host keeps a relation: the node the statement reads in its place, given the relation
#: and the alias the statement's columns qualify it by; None where the host keeps no such table.
Place = Callable[[tuple[str, str], exp.TableAlias], exp.Expr | None]


def parse(sql: str) -> exp.Expr:
    """A client's statement, read as PostgreSQL writes it."""
    return sqlglot.parse_one(sql, read=PostgresText)


def relation_of(db: str, name: str) -> tuple[str, str] | None:
    """The catalog relation a statement's ``db.name`` addresses: a bare name is pg_catalog's
    first, PostgreSQL's search path having it first."""
    if db:
        return (db, name) if (db, name) in RELATIONS else None
    for schema in (PG_CATALOG, INFORMATION_SCHEMA):
        if (schema, name) in RELATIONS:
            return schema, name
    return None


def cte_names(tree: exp.Expr) -> frozenset[str]:
    """The names of the statement's own common table expressions."""
    return frozenset(c.alias.lower() for c in tree.find_all(exp.CTE))


def table_relation(table: exp.Table, ctes: frozenset[str]) -> tuple[str, str] | None:
    """The catalog relation ``table`` names; None for any other table, and for a bare name one of
    ``ctes`` holds."""
    db = (table.db or "").lower()
    name = (table.name or "").lower()
    if not db and name in ctes:
        return None
    return relation_of(db, name)


def reads_catalog(tree: exp.Expr) -> bool:
    """Whether the statement reads a catalog relation: a table of a catalog schema, or a bare name
    of a catalog relation."""
    for table in tree.find_all(exp.Table):
        db = (table.db or "").lower()
        if db in CATALOG_SCHEMAS:
            return True
        if not db and (table.name or "").lower() in CATALOG_NAMES:
            return True
    return False


def addressed(table: exp.Table, ctes: frozenset[str], place: Place) -> exp.Expr:
    """``table`` as the host keeps the relation it names; the table itself where it names none
    or the host keeps none. The statement's own name still qualifies its columns
    (``pg_class.oid``)."""
    relation = table_relation(table, ctes)
    if relation is None:
        return table
    alias = table.args.get("alias") or exp.TableAlias(
        this=exp.to_identifier((table.name or "").lower())
    )
    kept = place(relation, alias)
    return table if kept is None else kept


def qualified_call(node: exp.Expr, schemas: frozenset[str] = CATALOG_SCHEMAS) -> exp.Func | None:
    """The function a call qualified by one of ``schemas`` calls (``pg_catalog.format_type(...)``,
    ``information_schema._pg_expandarray(...)``); None for any other node."""
    if (
        isinstance(node, exp.Dot)
        and isinstance(node.this, (exp.Column, exp.Identifier))
        and node.this.name.lower() in schemas
        and isinstance(node.expression, exp.Func)
    ):
        return node.expression
    return None


def call_arguments(node: exp.Func) -> list[exp.Expr]:
    """A function call's arguments, in order, whatever node sqlglot made of it."""
    out: list[exp.Expr] = []
    for key in node.arg_types:
        value = node.args.get(key)
        if isinstance(value, list):
            out.extend(value)
        elif isinstance(value, exp.Expr):
            out.append(value)
    return out


def function_name(node: exp.Func) -> str:
    """The name a call names its function by, lower case."""
    return (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()


def address(tree: exp.Expr, place: Place) -> exp.Expr:
    """``tree`` with each catalog relation it reads as the host keeps it (:func:`addressed`) and
    each column it qualifies by a catalog schema (``pg_catalog.pg_class.oid``) qualified by its
    table alone."""
    ctes = cte_names(tree)
    tree = tree.copy()
    for table in list(tree.find_all(exp.Table)):
        if not isinstance(table.this, (exp.Identifier, str)):
            continue
        kept = addressed(table, ctes, place)
        if kept is not table:
            # The joins the parser hangs on the first item of a parenthesised join.
            joins = table.args.get("joins")
            table.set("joins", None)
            table.replace(kept)
            kept.set("joins", joins)

    def _qualified(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column):
            qualifier = node.args.get("db")
            if qualifier is not None and qualifier.name.lower() in CATALOG_SCHEMAS:
                return exp.column(node.name, table=node.table)
        return node

    return tree.transform(_qualified, copy=False)
