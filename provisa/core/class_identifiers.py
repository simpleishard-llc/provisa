# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 3f8c1e52-7a94-4d06-b2e1-95c0d4a7e613
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2141 (amended 2026-12-07, "name is an identifier"): the one rule for a table's identifiers,
the columns its Class holds beside the references to it.

- A key: the primary key, an alternate key (``is_alternate_key``) or the column of a
  single-column declared unique constraint (REQ-1093).
- An identifier: a column carrying the ``identifier`` tag, a soft identifier (KEYS AND
  IDENTIFIERS, 2026-12-05). The tag is the judgment; removing it makes the column an ordinary
  column again. A soft identifier is not a key: it changes no primary key, uniqueness or row IRI.
- A projected key (amended 2026-12-07, PROJECTIONS AND DEMO GROUNDING): a view's column that is a
  key column of the one table the view reads, projected unchanged (dim_pet.id from pets.id), is a
  key of the view, derived from the view's lineage (:func:`projected_keys`).

Each follows its table's Class. The UI states the same rule as ``tableIdentifiers``
(provisa-ui/src/components/admin/tableIdentifiers.ts).
"""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING, Literal

from sqlalchemy import select
from sqlglot import exp, parse_one

from provisa.compiler.naming import apply_sql_name, domain_to_sql_name
from provisa.core.models import base_tag_id
from provisa.core.schema_org import registered_tables, table_columns, tag_assignments
from provisa.lineage.columns import resolve_column_lineage

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy import Row

    from provisa.core.database import Connection

#: The system tag whose assignment to a column makes it a soft identifier of its table's Class.
IDENTIFIER_TAG = "identifier"

Kind = Literal["key", "identifier"]


def identifier_kinds(
    *,
    primary: "Iterable[str]",
    alternate: "Iterable[str]",
    unique_constraints: "Iterable[dict]",
    tagged: "Iterable[str]",
) -> dict[str, Kind]:
    """Each identifier column with its kind: ``key`` for a primary key, an alternate key or a
    single-column unique constraint's column; ``identifier`` for a column tagged identifier that
    is no key. ``unique_constraints`` as stored, UniqueConstraint.model_dump() ({name, columns})."""
    out: dict[str, Kind] = dict.fromkeys(tagged, "identifier")
    out.update(dict.fromkeys(primary, "key"))
    out.update(dict.fromkeys(alternate, "key"))
    out.update({u["columns"][0]: "key" for u in unique_constraints if len(u["columns"]) == 1})
    return out


#: The dialect a registered view's definition is written in (as provisa.mv.bitemporal_inherit
#: reads it).
_VIEW_DIALECT = "postgres"


@functools.lru_cache(maxsize=1024)
def unchanged_projections(view_sql: str) -> tuple[tuple[str, str, str, str], ...]:
    """Each output column of ``view_sql`` that is a column of the one table it reads, projected
    unchanged, as (output, the table's schema qualifier as written -- empty when bare --, the
    table's name, the column's name), from the view's lineage (:func:`resolve_column_lineage`).
    Only a SELECT reading exactly one table, with no join, CTE or subquery, keeps its input's
    rows one for one, so only its outputs can carry a key; any other definition has none."""
    tree = parse_one(view_sql, read=_VIEW_DIALECT)
    if not isinstance(tree, exp.Select) or tree.args.get("with") or tree.find(exp.Join):
        return ()
    tables = list(tree.find_all(exp.Table))
    if len(tables) != 1 or tree.find(exp.Subquery) is not None:
        return ()
    [table] = tables
    out = []
    for d in resolve_column_lineage(tree, _VIEW_DIALECT):
        if len(d.sources) != 1:
            continue
        if not isinstance(parse_one(d.transform, read=_VIEW_DIALECT).unalias(), exp.Column):
            continue  # computed: not the input's value unchanged
        source = parse_one(d.sources[0], read=_VIEW_DIALECT)
        assert isinstance(source, exp.Column), d.sources  # a lineage leaf names a column
        out.append((d.output, table.db, table.name, source.name))
    return tuple(out)


async def _tables_read(
    conn: "Connection", reads: dict[int, tuple[str, str]]
) -> dict[int, int | None]:
    """Per view of ``reads``, the registered table its definition reads as (domain SQL name, SQL
    name), as a statement names it. None when no registered table, or more than one, has that
    name."""
    named: dict[tuple[str, str], list[int]] = {}
    for r in (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.domain_id,
                registered_tables.c.table_name,
                registered_tables.c.alias,
            ).where(registered_tables.c.retired.is_(False))
        )
    ).fetchall():
        name = (domain_to_sql_name(r.domain_id), apply_sql_name(r.alias or r.table_name))
        named.setdefault(name, []).append(r.id)
    found = {view_id: named.get(name, []) for view_id, name in reads.items()}
    return {view_id: ids[0] if len(ids) == 1 else None for view_id, ids in found.items()}


async def _columns_of(conn: "Connection", table_ids: "Iterable[int]") -> "dict[int, list[Row]]":
    """The stored columns of each of ``table_ids``, with their aliases and declared keys."""
    out: dict[int, list[Row]] = {table_id: [] for table_id in table_ids}
    for r in (
        await conn.execute_core(
            select(
                table_columns.c.table_id,
                table_columns.c.column_name,
                table_columns.c.alias,
                table_columns.c.is_primary_key,
                table_columns.c.is_alternate_key,
            ).where(table_columns.c.table_id.in_(list(out)))
        )
    ).fetchall():
        out[r.table_id].append(r)
    return out


def _physical_column(columns: "list[Row]", name: str) -> str | None:
    """The physical column among a table's ``columns`` a statement names ``name`` (its alias, else
    its SQL name)."""
    found = [r.column_name for r in columns if (r.alias or apply_sql_name(r.column_name)) == name]
    return found[0] if len(found) == 1 else None


async def projected_keys(conn: "Connection", table_id: int) -> dict[str, tuple[int, str]]:
    """The projected keys of one table (:func:`projected_keys_of`)."""
    return (await projected_keys_of(conn, [table_id]))[table_id]


async def projected_keys_of(
    conn: "Connection", table_ids: list[int]
) -> dict[int, dict[str, tuple[int, str]]]:
    """REQ-2141 (amended 2026-12-07, PROJECTIONS AND DEMO GROUNDING): per table of ``table_ids``,
    each column of the view that projects a key column (:func:`table_identifiers`, kind ``key``)
    of the table it reads unchanged, with that table and column: dim_pet.id is pets.id, so it is a
    key of dim_pet. Empty for a table with no definition, or whose definition does not keep its
    input's rows one for one (:func:`unchanged_projections`). The views are read together, one
    round of statements for each level of views over views."""
    out: dict[int, dict[str, tuple[int, str]]] = {table_id: {} for table_id in table_ids}
    if not table_ids:
        return out
    asked = {
        r.id: r
        for r in (
            await conn.execute_core(
                select(
                    registered_tables.c.id,
                    registered_tables.c.view_sql,
                    registered_tables.c.domain_id,
                ).where(registered_tables.c.id.in_(table_ids))
            )
        ).fetchall()
    }
    # A table that is not registered has no row here: refused, never read as one with no keys.
    views = {table_id: asked[table_id] for table_id in out if asked[table_id].view_sql}
    if not views:
        return out
    own = await _columns_of(conn, views)
    projected: dict[int, list[tuple[str, str, str, str]]] = {}
    reads: dict[int, tuple[str, str]] = {}
    for view_id, view in views.items():
        names = {c.column_name for c in own[view_id]}
        kept = [p for p in unchanged_projections(view.view_sql) if p[0] in names]
        if kept:
            projected[view_id] = kept
            [(db, name)] = {(p[1], p[2]) for p in kept}  # one table read (unchanged_projections)
            # A bare name is a table of the view's own domain.
            reads[view_id] = (db or domain_to_sql_name(view.domain_id), name)
    if not reads:
        return out
    read = {
        view_id: source
        for view_id, source in (await _tables_read(conn, reads)).items()
        if source is not None and source != view_id
    }
    if not read:
        return out
    sources = sorted(set(read.values()))
    columns = await _columns_of(conn, sources)
    kinds = await table_identifiers_of(conn, sources)
    for view_id, source in read.items():
        physical = {
            output: _physical_column(columns[source], column)
            for output, *_, column in projected[view_id]
        }
        primary = {c.column_name for c in columns[source] if c.is_primary_key}
        # A part of a composite primary key is a key of the view only with the rest of it.
        whole = primary <= set(physical.values())
        out[view_id] = {
            output: (source, column)
            for output, column in physical.items()
            if column is not None
            and kinds[source].get(column) == "key"
            and (column not in primary or whole)
        }
    return out


async def table_identifiers(conn: "Connection", table_id: int) -> dict[str, Kind]:
    """The identifier columns of one table with their kinds (:func:`table_identifiers_of`)."""
    return (await table_identifiers_of(conn, [table_id]))[table_id]


async def table_identifiers_of(
    conn: "Connection", table_ids: list[int]
) -> dict[int, dict[str, Kind]]:
    """The identifier columns of each of ``table_ids`` with their kinds
    (:func:`identifier_kinds`), a view's projected keys (:func:`projected_keys_of`) among its
    keys."""
    columns = await _columns_of(conn, table_ids)
    uniques = {
        r.id: r.unique_constraints
        for r in (
            await conn.execute_core(
                select(registered_tables.c.id, registered_tables.c.unique_constraints).where(
                    registered_tables.c.id.in_(table_ids)
                )
            )
        ).fetchall()
    }
    tagged: dict[int, list[str]] = {}
    for r in (
        await conn.execute_core(
            select(tag_assignments.c.table_id, tag_assignments.c.column_name).where(
                tag_assignments.c.table_id.in_(table_ids)
                & (tag_assignments.c.object_type == "column")
                & (tag_assignments.c.base_tag_id == IDENTIFIER_TAG)
            )
        )
    ).fetchall():
        tagged.setdefault(r.table_id, []).append(r.column_name)
    projected = await projected_keys_of(conn, table_ids)
    return {
        table_id: identifier_kinds(
            primary=[c.column_name for c in columns[table_id] if c.is_primary_key],
            alternate=[
                *(c.column_name for c in columns[table_id] if c.is_alternate_key),
                *projected[table_id],
            ],
            unique_constraints=uniques[table_id],
            tagged=tagged.get(table_id, []),
        )
        for table_id in table_ids
    }


def moves_identifiers(tag_id: str, object_type: str) -> bool:
    """Whether assigning ``tag_id`` to an object of ``object_type`` changes a table's
    identifiers, so its refs follow at once."""
    return object_type == "column" and base_tag_id(tag_id) == IDENTIFIER_TAG
