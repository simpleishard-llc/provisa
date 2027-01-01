# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 2f6d0b83-9a17-4c5e-b3f2-71c8e4a59d06
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The row types of registered tables, which no statement a role writes may name (REQ-039).

PostgreSQL gives every table a type of its name, whose fields are the table's columns as the source
holds them, not those a role is served. A type is sent to the source as it was written, so it is
read here by the names the source knows a table by -- its schema and stored name -- and not by those
the model serves it under."""

# Requirements: REQ-039, REQ-913

from __future__ import annotations

import functools
from collections.abc import Iterator

import sqlglot.expressions as exp

from provisa.compiler.sql_rewrite import context_derived
from provisa.compiler.sql_types import CompilationContext
from provisa.transpiler.node_names import pg_type_name

#: The names PostgreSQL's grammar gives a type of its own that its catalog does not hold.
_GRAMMAR_TYPES = frozenset({"dec", "decimal", "float", "int", "nchar"})

#: A type's schema, None for a name written alone, and its name, both in lower case.
_Named = tuple[str | None, str]


@functools.cache
def _postgres_types() -> frozenset[str]:
    """The names a bare type is PostgreSQL's own under: its catalog is searched before any other
    schema."""
    from provisa.pgcatalog_core.pg17 import TYPES  # noqa: PLC0415

    return _GRAMMAR_TYPES | {name for entry in TYPES.values() for name in (entry[1], entry[-1])}


def _stored_tables(ctx: CompilationContext) -> frozenset[_Named]:
    """Each registered table, served to the role or not, by its schema and stored name, and by the
    name alone."""
    stored = {(t.schema, name) for t in ctx.registry for name in (t.table, t.physical)}
    stored |= {
        (meta.schema_name, name)
        for meta in ctx.tables.values()
        for name in (meta.table_name, meta.original_table_name)
        if name  # original_table_name is empty where the stored name is table_name
    }
    lowered = {(schema.lower(), name.lower()) for schema, name in stored}
    return frozenset(lowered | {(None, name) for _, name in lowered})


def _parts(named: exp.Expr) -> list[exp.Expr]:
    return list(named.flatten()) if isinstance(named, exp.Dot) else [named]


def _by_parts(parts: list[exp.Expr]) -> _Named:
    names = [part.name.lower() for part in parts]
    return (names[-2] if len(names) > 1 else None), names[-1]


def _types_named(tree: exp.Expr) -> Iterator[tuple[exp.Expr, _Named]]:
    """Each type ``tree`` names, wherever it stands: a cast, a record's column list, a RETURNING,
    the element of an array. And each call of one argument whose name is an array type's
    (``_people('{}')``), which PostgreSQL reads as a cast to it."""
    for node in tree.find_all(exp.DataType, exp.Anonymous):
        if isinstance(node, exp.Anonymous):
            if len(node.expressions) == 1 and node.name.startswith("_"):
                call: exp.Expr = node
                if isinstance(node.parent, exp.Dot) and node.arg_key == "expression":
                    call = node.parent  # with its schema
                yield call, _by_parts(_parts(call))
        elif node.this == exp.DataType.Type.ARRAY:
            continue  # its element is a type of its own
        elif isinstance(node, exp.IntervalSpan):
            continue  # an interval's fields (``interval day to hour``), held as a DataType; no type
        elif isinstance(kind := node.args.get("kind"), exp.Expr):
            yield node, _by_parts(_parts(kind))
        else:
            yield node, (None, pg_type_name(node))


def row_types_named(tree: exp.Expr, ctx: CompilationContext) -> list[exp.Expr]:  # REQ-039
    """Each place ``tree`` names the row type of a registered table, or the type of its arrays,
    which PostgreSQL names as the table with ``_`` before it."""
    stored: frozenset[_Named] = context_derived(ctx, "stored_tables", _stored_tables)
    found = []
    for node, (schema, name) in _types_named(tree):
        if schema is None and name in _postgres_types():
            continue
        if (schema, name) in stored or (schema, name.removeprefix("_")) in stored:
            found.append(node)
    return found
