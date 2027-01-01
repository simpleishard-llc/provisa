# Copyright (c) 2026 Kenneth Stott
# Canary: a2a70155-ec2e-4350-8cc4-9e52f065de41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Reading a bitemporal table that keeps every version as a row (REQ-2109).

A table maps three values to its columns: ``business_key``, ``valid_time`` and
``recorded_time``. When its business key is not its primary key, a correction is a new row with
the same key, so the table already holds every version and nothing is captured: a read of it is
a filter over it, put in at the semantic stage (:func:`provisa.mv.view_read.semantic_statement`)
where every surface's statement passes, so governance judges the table it reads and a statement
over one source still runs whole at that source.

* A plain read answers the latest version of each business key: the one recorded last.
* ``as_of`` X (a point) answers, of the versions whose valid time is at or before X, the latest
  of each key; a range ``[start, end)`` answers every version whose valid time falls in it.
* ``as_recorded`` Y leaves out every version recorded after Y first: what was known at Y.

A table whose business key is its primary key is updated in place; its versions are a log Provisa
keeps (REQ-2109, captured), not rows of the table, and it is not read here.
"""

# Requirements: REQ-2109

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext
    from provisa.mv.time_travel import Travel

#: The version number a read ranks each key's versions by; never a column of the answer.
_VERSION = "_provisa_version"


@dataclass(frozen=True)
class VersionedTable:
    """A table whose rows are its versions: what identifies a record, and its two times."""

    table_id: int
    business_key: tuple[str, ...]
    valid_time: str
    recorded_time: str


def versioned_tables(state: Any) -> dict[int, VersionedTable]:
    """Every registered table (not a view) mapping the three values whose business key is not its
    primary key, by table id."""
    return versioned_table_rows(getattr(state, "tables", None) or [])


def versioned_table_rows(tables: list[dict]) -> dict[int, VersionedTable]:
    """:func:`versioned_tables` of the registered table rows ``tables`` (as a build loads them)."""
    out: dict[int, VersionedTable] = {}
    for table in tables:
        key = table.get("business_key") or []
        if not key or table.get("view_sql"):
            continue
        primary = {c["column_name"] for c in table.get("columns") or [] if c.get("is_primary_key")}
        if primary == set(key):
            continue  # updated in place: its versions are a captured log
        out[table["id"]] = VersionedTable(
            table_id=table["id"],
            business_key=tuple(key),
            valid_time=table["valid_time"],
            recorded_time=table["recorded_time"],
        )
    return out


def version_read(
    table_node: exp.Table, table: VersionedTable, columns: list[str], as_of: str | None
) -> exp.Select:
    """The read of ``table_node`` (the table's semantic reference) answering ``columns``, under
    the request's time travel ``as_of`` (``AsOf.key``; None: current), as a tree (REQ-913). The
    business key and the two times are read inside to pick the versions, whether or not
    ``columns`` answers them, as a row rule reads a column its reader does not see."""
    from provisa.mv.bitemporal import AsOf

    point = AsOf.from_key(as_of) if as_of else None

    def col(name: str) -> exp.Column:
        return exp.column(name, quoted=True)

    valid, recorded = table.valid_time, table.recorded_time
    where: list[exp.Expr] = []
    if point is not None and point.recorded_node is not None:
        where.append(exp.LTE(this=col(recorded), expression=point.recorded_node))
    if point is not None and point.is_range:
        assert point.start_node is not None and point.end_node is not None  # a range has both
        where.append(exp.GTE(this=col(valid), expression=point.start_node))
        where.append(exp.LT(this=col(valid), expression=point.end_node))
    elif point is not None and point.start_node is not None:
        where.append(exp.LTE(this=col(valid), expression=point.start_node))
    answered = [col(c) for c in columns]
    if point is not None and point.is_range:
        # every version in the range
        return exp.select(*answered).from_(table_node.copy()).where(exp.and_(*where))
    rank = exp.Window(
        this=exp.RowNumber(),
        partition_by=[col(c) for c in table.business_key],
        order=exp.Order(expressions=[exp.Ordered(this=col(recorded), desc=True)]),
    )
    ranked = exp.select(
        *answered, exp.alias_(rank, exp.to_identifier(_VERSION, quoted=True))
    ).from_(table_node.copy())
    if where:
        ranked = ranked.where(exp.and_(*where))
    return (
        exp.select(*(col(c) for c in columns))
        .from_(ranked.subquery(exp.to_identifier("_provisa_ranked", quoted=True)))
        .where(exp.EQ(this=col(_VERSION), expression=exp.Literal.number(1)))
    )


def read_versions(
    tree: "exp.Expr", state: Any, gov: "GovernanceContext", travel: "Travel | str | None"
) -> bool:  # REQ-2109, REQ-913
    """The governed statement ``tree``, changed in place, with every reference to a bitemporal
    table replaced by its read at that reference's time (``travel``: per alias, else the request's;
    REQ-1163), in one pass: the read names the table itself, which stays the registered table
    governance judges. Whether a reference was read so (the tree changed).

    REQ-1893: one a rule governance applies reads is read at its versions in force, through a view
    too, over every column of the table: the rule reads it, not the reader."""
    from provisa.mv.time_travel import as_travel  # noqa: PLC0415

    travel = as_travel(travel)
    tables = versioned_tables(state)
    if not tables:
        return False
    from provisa.compiler.cte_utils import RULE_NAME_AS_JUDGED  # noqa: PLC0415
    from provisa.compiler.governed_relation import reads_now  # noqa: PLC0415
    from provisa.compiler.naming import table_id_of  # noqa: PLC0415
    from provisa.mv.view_read import expand_rule_views  # noqa: PLC0415

    rule_names = expand_rule_views(tree, state, gov, tables.keys())
    found = [
        (node, tables[tid])
        for node in tree.find_all(exp.Table)
        if (tid := table_id_of(node, rule_names if reads_now(node) else gov.table_map)) in tables
    ]
    from provisa.compiler.join_groups import put_in_place  # noqa: PLC0415

    for node, table in found:
        columns = _readable_columns(table, gov, whole=reads_now(node))
        alias = node.alias or node.name
        bare = node.copy()
        bare.set("alias", None)
        bare.set("joins", None)
        read = version_read(bare, table, columns, travel.read_at(node))
        if reads_now(node):
            for column in read.find_all(exp.Column):  # stored names, served to the reader or not
                column.meta[RULE_NAME_AS_JUDGED] = True
        put_in_place(
            node, exp.Subquery(this=read, alias=exp.TableAlias(this=exp.to_identifier(alias)))
        )
    return bool(found)


def _readable_columns(table: VersionedTable, gov: "GovernanceContext", *, whole: bool) -> list[str]:
    """The table's columns this reader may read: the read answers no column governance would
    refuse it. ``whole``: every column, for a rule's own read."""
    names = [name for name, _ in gov.all_columns.get(table.table_id, [])]
    visible = gov.visible_columns.get(table.table_id)
    return names if whole or visible is None else [n for n in names if n in visible]
