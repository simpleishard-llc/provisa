# Copyright (c) 2026 Kenneth Stott
# Canary: 8d41f6a2-7c3e-49b5-9e08-b5a7d2c90e63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-03, ONE-TO-ONE IS CHECKED and ONE-TO-ONE CHECK IS INCREMENTAL): a
build checks each relationship that feeds an entity's attributes against the data, and a table
whose data breaks one contributes no attributes.

* A confirmed one-to-one identity relationship between two of the entity's source tables: a value
  either end holds more than once breaks it, for the table holding it.
* A lookup: a key value the lookup table holds more than once, or a referencing value it does not
  hold, has no one referenced row (REQ-2371), so the lookup table contributes none through it.

INCREMENTAL. A check that last found nothing reads only the keys changed since: the rows whose
watermark column (REQ-260) is at or after the greatest value read then, and those it does not
date. Everything is read (a full check) on the first build, where the table declares no watermark
column, where the last check found something (which rows mended it is not known), and once the last
full check is older than the org's check interval (``relationships.check_interval``) -- the
schedule, which also finds what a watermark cannot show: a row deleted, or changed undated.

No offending value is kept or shown here: what breaks a relationship is listed by Context Health
(:mod:`provisa.core.relationship_checks`), under its reader's rights."""

# Requirements: REQ-2281, REQ-2371, REQ-260

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from provisa.entities.sql_tree import (
    and_all,
    cast,
    col,
    count,
    derived,
    eq,
    exists,
    func,
    gt,
    gte,
    in_query,
    is_not_null,
    is_null,
    lit,
    not_,
    num,
    or_all,
    paren,
    query,
    quoted_col,
    select,
    table_as,
)

if TYPE_CHECKING:
    from provisa.entities.plans import EntityPlan

#: Runs a statement over the source tables on the serving engine, as the system.
Read = Callable[[exp.Expr], Awaitable[list[tuple]]]


@dataclass(frozen=True)
class AttributeCheck:
    """One check of relationship ``relationship``: that ``column`` of ``table`` holds no value
    twice, or (``held_in``: a table and its column) holds only values held there. ``dating_column``
    dates ``table``'s rows. A check that fails withholds the attributes of source table
    ``withholds`` (``lookup`` None), or those the lookup relationship ``lookup`` feeds."""

    relationship: str
    table_name: str
    table: exp.Table
    column: str
    dating_column: str | None
    withholds: str
    lookup: str | None = None
    held_in: tuple[exp.Table, str] | None = None

    @property
    def key(self) -> tuple[str, str, str, bool]:
        return (self.relationship, self.table_name, self.column, self.held_in is None)


@dataclass(frozen=True)
class CheckState:
    """What a check last found: whether nothing broke it, the greatest watermark it read (None:
    none that bounds a later read), and when it last read everything."""

    clean: bool
    mark: Any
    full_at: datetime


def _mark(value: Any) -> exp.Expr | None:
    """A watermark value as the literal its column is compared with; None where it is of a type no
    literal orders, so it bounds no read and the next check is a full one."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, datetime):
        kind = "TIMESTAMP" if value.tzinfo is None else "TIMESTAMPTZ"
        return cast(lit(value.isoformat(sep=" ")), kind)
    if isinstance(value, date):
        return cast(lit(value.isoformat()), "DATE")
    if isinstance(value, (int, float, Decimal)):
        return num(value)  # pyright: ignore[reportArgumentType]  (a Decimal's text is a number)
    return lit(value) if isinstance(value, str) else None


def _changed(check: AttributeCheck, since: exp.Expr, alias: str) -> exp.Expr:
    assert check.dating_column is not None
    dated = col(check.dating_column, alias, quoted=True)
    return paren(or_all([gte(dated, since), is_null(dated.copy())]))


def broken_sql(check: AttributeCheck, since: exp.Expr | None) -> exp.Select:
    """How many values break ``check``: of every key, or (``since``, a watermark) of those a row
    changed since holds."""
    value = col(check.column, "t", quoted=True)
    held: list[exp.Expr] = [is_not_null(value)]
    table = table_as(check.table, "t")
    if check.held_in is not None:
        other, key = check.held_in
        if since is not None:
            held.append(_changed(check, since, "t"))
        there = query(
            [num(1)],
            table_as(other, "o"),
            where=eq(
                cast(col(key, "o", quoted=True), "TEXT"),
                cast(value.copy(), "TEXT"),
            ),
        )
        return select([count()], table, where=and_all([*held, not_(exists(there))]))
    if since is not None:
        changed = select(
            [col(check.column, "c", quoted=True)],
            table_as(check.table, "c"),
            where=_changed(check, since, "c"),
        )
        held.append(in_query(value.copy(), changed))
    repeated = query(
        [value.copy()],
        table,
        where=and_all(held),
        group=[value.copy()],
        having=gt(count(), num(1)),
    )
    return select([count()], derived(repeated, "b"))


async def _run(
    check: AttributeCheck, last: CheckState | None, read: Read, now: datetime, full_every: int
) -> CheckState:
    """``check`` run now: over the keys changed since ``last`` where that is enough, else in
    full."""
    mark: Any = None
    if check.dating_column is not None:
        # Read first: a row written while the check runs is read again by the next one.
        [(mark,)] = await read(
            select([func("max", quoted_col(check.dating_column))], check.table.copy())
        )
    since = None
    if last is not None and last.clean and (now - last.full_at).total_seconds() < full_every:
        since = _mark(last.mark)
    [(broken,)] = await read(broken_sql(check, since))
    full_at = now if since is None or last is None else last.full_at
    return CheckState(int(broken) == 0, mark, full_at)


async def checked(
    plan: "EntityPlan",
    states: dict[tuple, CheckState],
    read: Read,
    *,
    now: datetime,
    full_every: int,
) -> "EntityPlan":
    """``plan`` less the attributes of each table its data checks withhold. ``states`` is what each
    check last found, brought up to date."""
    tables: set[str] = set()
    lookups: set[str] = set()
    for check in plan.checks:
        key = (plan.entity.name, *check.key)
        states[key] = await _run(check, states.get(key), read, now, full_every)
        if not states[key].clean:
            if check.lookup is None:
                tables.add(check.withholds)
            else:
                lookups.add(check.lookup)
    if not tables and not lookups:
        return plan
    return dataclasses.replace(
        plan,
        grounded=[g for g in plan.grounded if not _withheld(g.grounding, tables, lookups)],
    )


def _withheld(grounding: Any, tables: set[str], lookups: set[str]) -> bool:
    if grounding.role != "attribute":
        return False
    if grounding.lookup is not None and grounding.lookup.relationship in lookups:
        return True
    return grounding.table_name in tables


def identity_pairs(
    rels: Iterable[dict], held: set[int]
) -> list[tuple[str, tuple[int, str], tuple[int, str]]]:
    """The confirmed one-to-one identity relationships of ``rels`` between two different tables of
    ``held`` (an entity's source tables), each with its two columns."""
    from provisa.core.models import Cardinality

    out = []
    for rel in rels:
        a = (rel["source_table_id"], rel["source_column"])
        b = (rel["target_table_id"], rel["target_column"])
        if (
            rel["relation_kind_confirmed"]
            and Cardinality(rel["cardinality"]) is Cardinality.one_to_one
            and a[0] != b[0]
            and {a[0], b[0]} <= held
            and not any("," in c for _, c in (a, b))
        ):
            out.append((rel["id"], a, b))
    return out
