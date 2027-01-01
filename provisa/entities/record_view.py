# Copyright (c) 2026 Kenneth Stott
# Canary: 3e0b7a94-61fd-4c25-9d7e-80c2f5a1b6d3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2450 (amended 2026-12-23): the statements an entity's record view is read by, and the shapes
its rows are given.

A record is a hub row, the values kept for it (its golden record) and the source rows matched to
it. Each is read by its own statement of one table, so the reader's role is applied to each by the
governed pipeline and no join has to be approved. A source row is told by its links' ``row_key``,
the random key the org holds for its locator (REQ-2394): :func:`source_rows_sql` reads the rows
holding the links' own values, and :func:`row_key` makes each one's locator, by which the server
looks up its key (``hub_keys.of_rows``) to tell which of them the links name. No source is asked to
hash, and a locator is a digest of values, so it is in no answer."""

# Requirements: REQ-2450, REQ-2281, REQ-2375, REQ-2394

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlglot import exp

from provisa.entities.build import (
    HUB_COLUMNS,
    RUNG_IDENTIFIER,
    RUNG_KEY,
    RUNG_LOCATOR,
    RUNG_NAME,
    RUNG_UNRESOLVED,
    RUNGS,
    alias_side,
)
from provisa.entities.model import KEY_ROLE, SOURCE_ROLE

#: How a link that made its row part of the record matched. A candidate, a fuzzy and an unmatched
#: link propose a row, which is not one of the record's.
MEMBER_MATCHES = ("exact", "name")

HUB_READ: tuple[str, ...] = tuple(name for name, _ in HUB_COLUMNS)
VALUES_READ: tuple[str, ...] = ("role", "key_space", "value", "source_ref", "reason")
#: What the values table holds beside a record's own values: its broader entities' hub rows.
_BROADER = "broader"
LINK_READ: tuple[str, ...] = (
    "row_key",
    "source_ref",
    "source_table",
    "source_column",
    "role",
    "key_space",
    "raw_value",
    "norm_value",
    "score",
    "rung",
    "rung_key_space",
)


def _text(value: str) -> exp.Expr:
    return exp.Literal.string(value)


def _is(column: str, value: str) -> exp.Expr:
    return exp.EQ(this=exp.column(column), expression=_text(value))


def _read(table: exp.Table, columns: Iterable[str], *where: exp.Expr) -> exp.Select:
    return exp.select(*(exp.column(c) for c in columns)).from_(table).where(exp.and_(*where))


def hub_sql(hub: exp.Table, hub_key: str) -> str:
    """The governed read of the hub row ``hub_key``."""
    return _read(hub, HUB_READ, _is("hub_key", hub_key)).sql(dialect="postgres")


def values_sql(values: exp.Table, hub_key: str) -> str:
    """The governed read of the values kept for ``hub_key``."""
    return (
        _read(
            values,
            VALUES_READ,
            _is("hub_key", hub_key),
            exp.NEQ(this=exp.column("role"), expression=_text(_BROADER)),
        )
        .order_by(*(exp.column(c) for c in VALUES_READ[:4]))
        .sql(dialect="postgres")
    )


def _members(entity: str) -> exp.Expr:
    """The links of ``entity`` whose rows are part of a record."""
    return exp.and_(
        _is("entity", entity),
        exp.In(this=exp.column("match"), expressions=[_text(m) for m in MEMBER_MATCHES]),
    )


def links_sql(links: exp.Table, entity: str, hub_key: str) -> str:
    """The governed read of the links of ``hub_key``'s own rows in one domain's link table."""
    return (
        _read(links, LINK_READ, _members(entity), _is("hub_key", hub_key))
        .order_by(*(exp.column(c) for c in ("source_table", "row_key", "source_column")))
        .sql(dialect="postgres")
    )


def records_sql(hub: exp.Table) -> str:
    """The governed count of an entity's records: its hub rows neither retired nor excluded."""
    return (
        exp.select(exp.Count(this=exp.Star()))
        .from_(hub)
        .where(
            exp.and_(
                *(
                    exp.EQ(this=exp.column(c), expression=exp.false())
                    for c in ("retired", "excluded")
                )
            )
        )
        .sql(dialect="postgres")
    )


def rows_count_sql(links: exp.Table, entity: str) -> str:
    """The governed count of the source rows that went into ``entity``'s records, of one domain."""
    return (
        exp.select(exp.Count(this=exp.Distinct(expressions=[exp.column("row_key")])))
        .from_(links)
        .where(_members(entity))
        .sql(dialect="postgres")
    )


@dataclass(frozen=True)
class RowLink:
    """A value of a source row, as its domain's link table holds it (:data:`LINK_READ`)."""

    row_key: str
    source_ref: str
    source_table: str
    source_column: str
    role: str
    key_space: str | None
    raw_value: str
    norm_value: str
    score: float
    rung: str
    rung_key_space: str | None


@dataclass(frozen=True)
class SourceTable:
    """A source table as its reader names it: the relation, the name each registered column it is
    served is read by, and which of its columns hold text."""

    relation: str
    exposed: Mapping[str, str]
    text: frozenset[str]

    def ref(self) -> exp.Table:
        return exp.to_table(self.relation, dialect="postgres")


def _as_text(table: SourceTable, column: str) -> exp.Expr:
    """``column`` as the build reads it, as text; a text column is named alone, so its source may
    look the value up by an index."""
    named = exp.column(table.exposed[column], quoted=True)
    if column in table.text:
        return named
    return exp.Cast(this=named, to=exp.DataType.build("text", dialect="postgres"))


def source_rows_sql(
    table: SourceTable, rows: Iterable[Sequence[RowLink]], columns: Sequence[str]
) -> str | None:
    """The governed read of ``columns``, each as text, of the rows of ``table`` holding the linked
    values of one of ``rows``. None: the reader is served no linked column, so no row can be
    asked for."""
    asked: dict[str, exp.Expr] = {}
    # Rows linked by one column are asked for as one list of its values: a record of many spellings
    # is read by one test, not by one for each.
    alone: dict[str, set[str]] = {}
    for links in rows:
        held = {k.source_column: k.raw_value for k in links if k.source_column in table.exposed}
        if len(held) == 1:
            [(column, value)] = held.items()
            alone.setdefault(column, set()).add(value)
        elif held:
            test = exp.and_(
                *(
                    exp.EQ(this=_as_text(table, c), expression=_text(v))
                    for c, v in sorted(held.items())
                )
            )
            asked[test.sql(dialect="postgres")] = test
    tests = [
        exp.In(this=_as_text(table, c), expressions=[_text(v) for v in sorted(values)])
        for c, values in sorted(alone.items())
    ] + list(asked.values())
    if not tests or not columns:
        return None
    return (
        exp.select(
            *(exp.alias_(_as_text(table, c), f"c{i}") for i, c in enumerate(columns)),
        )
        .from_(table.ref())
        .where(exp.or_(*tests))
        .sql(dialect="postgres")
    )


def row_key(entity: str, table: str, key: Mapping[str, str | None]) -> str:
    """The locator of the row of ``table`` whose key columns hold ``key``, as the build hashes it
    (``sql_tree.row_key_expr``): the columns by name, an empty one as no text. What the org holds
    the row's random key against, never told to a reader."""
    parts = "␟".join(key[c] or "" for c in sorted(key))
    return hashlib.md5(f"{entity}|{table}|{parts}".encode(), usedforsecurity=False).hexdigest()


def _names_table(entity: str, source_id: str, name: str) -> exp.Expr:
    """The rows of an MDM crosswalk table naming a row of one table for ``entity``."""
    said = (("entity", entity), ("source", source_id), ("table", name))
    return exp.and_(
        *(exp.EQ(this=exp.column(c, quoted=True), expression=_text(v)) for c, v in said)
    )


def crosswalk_columns_sql(marked: exp.Table, entity: str, source_id: str, name: str) -> str:
    """The governed read of each set of columns the rows of the MDM crosswalk table ``marked``
    name rows of table ``name`` of ``source_id`` by."""
    return (
        exp.select(exp.column("columns", quoted=True))
        .distinct()
        .from_(marked)
        .where(_names_table(entity, source_id, name))
        .sql(dialect="postgres")
    )


def _runs(held: Iterable[tuple[str, str]]) -> list[str]:
    """A run of characters each value's JSON text holds however it is written (a number's zeros,
    a UUID's or a boolean's case, a timestamp's ``T``, a string's escapes), so an index or a scan
    leaves the other rows out. ``crosswalk.names_row`` decides."""
    out: list[str] = []
    for kind, text in held:
        plain = re.findall("[0-9A-Za-z]+" if kind == "text" else "[1-9][0-9]*[1-9]|[1-9]", text)
        out += [max(plain, key=len)] if plain else []
    return out


def crosswalk_rows_sql(
    marked: exp.Table,
    entity: str,
    source_id: str,
    name: str,
    columns: str,
    held: Iterable[tuple[str, str]],
) -> str:
    """The governed read of the master id and keys of the crosswalk rows that may name, by
    ``columns`` (as they write them), the row holding ``held`` (each column's kind and text)."""
    return (
        exp.select(*(exp.column(c, quoted=True) for c in ("master_id", "keys")))
        .from_(marked)
        .where(
            exp.and_(
                _names_table(entity, source_id, name),
                exp.EQ(this=exp.column("columns", quoted=True), expression=_text(columns)),
                *(
                    exp.Like(this=exp.column("keys", quoted=True), expression=_text(f"%{r}%"))
                    for r in _runs(held)
                ),
            )
        )
        .order_by(exp.column("master_id", quoted=True))
        .sql(dialect="postgres")
    )


@dataclass(frozen=True)
class Matched:
    """A name a source row was matched as through an alias: the column holding the alias, the name
    it stands for, and what says so (``build.alias_side``)."""

    own: str
    canonical: str
    said_by: str


def matched_names(values: Iterable[Mapping[str, Any]]) -> list[Matched]:
    """The names among a record's ``values`` (:data:`VALUES_READ` rows) that an alias matched."""
    out = []
    for v in values:
        by = alias_side(v["source_ref"]) if v["role"] == "name" else None
        if by is not None:
            out.append(Matched(own_side(v["source_ref"]), v["value"], by))
    return out


def own_side(source_ref: str) -> str:
    """The column a value was read from: of a name matched through an alias, the one holding the
    alias."""
    by = alias_side(source_ref)
    return source_ref if by is None else source_ref[: -len(f" matched by {by}")]


#: REQ-2375: the rule a row belongs to its record by, for each rung that makes one a member. A
#: crosswalk is an identity relationship (``build.RUNG_LOCATOR``). A row no rung resolved is the
#: one row of its record, which its key, a surrogate, was made for.
RULES: dict[str, str] = {
    RUNGS[RUNG_LOCATOR]: "identity_relationship",
    RUNGS[RUNG_IDENTIFIER]: "identifier",
    RUNGS[RUNG_KEY]: "key",
    RUNGS[RUNG_NAME]: "name",
    RUNG_UNRESOLVED: "surrogate",
}
#: The rule of a row matched by a name its own stands for.
ALIAS_RULE = "alias"


def rule_of(rung: str, *, aliased: bool) -> str:
    """The rule (:data:`RULES`) a row resolved by ``rung`` belongs to its record by."""
    return ALIAS_RULE if aliased and rung == RUNGS[RUNG_NAME] else RULES[rung]


def decides(link: RowLink) -> bool:
    """Whether ``link`` holds a value of the rung that resolved its row: an identifier of the kind,
    a name or its authoritative key. None does for a row locator, whose values no link holds, or
    for a row no rung resolved."""
    if link.rung == RUNGS[RUNG_IDENTIFIER]:
        return link.role == "identifier" and link.key_space == link.rung_key_space
    return (link.rung, link.role) in ((RUNGS[RUNG_NAME], "name"), (RUNGS[RUNG_KEY], KEY_ROLE))


@dataclass(frozen=True)
class Evidence:
    """REQ-2375: a value a source row holds that rows are matched by: the row's key, the column
    holding it (by table id and name), the value as its reader reads it, what it is compared as
    (its role, its key space and its normalized value) and whether the row belongs to its record
    by it. ``compared_as`` is None for a value the reader reads masked: two masked values read
    alike, so it is never said to equal another's."""

    row: str
    table_id: int
    column: str
    value: str
    compared_as: tuple[str, str | None, str] | None
    decides: bool


@dataclass(frozen=True)
class Spelling:
    """REQ-2375: a value as one column (by table id and name) of a record's rows spells it, how many
    of the rows spell it so, and the number its equals share (None: the reader reads it masked, so
    it is said to equal nothing)."""

    table_id: int
    column: str
    value: str
    rows: int
    equals: int | None


def spellings(held: Sequence[Evidence]) -> tuple[list[Spelling], dict[str, list[int]]]:
    """Each spelling of the values of ``held``, a record's, that a row belongs by or that equal one,
    once however many rows hold it; and by row, the places in that list of those it belongs by.
    So what is told grows with the rows: a row's equals are the spellings of its value's number
    that a row other than it holds."""
    decided = {e.compared_as for e in held if e.decides}
    found: dict[tuple | None, dict[tuple[int, str, str], set[str]]] = {}
    for e in held:
        if e.decides or (e.compared_as is not None and e.compared_as in decided):
            at = found.setdefault(e.compared_as, {})
            at.setdefault((e.table_id, e.column, e.value), set()).add(e.row)
    listed: list[Spelling] = []
    by_row: dict[str, list[int]] = {}
    decides_by = {(e.row, e.compared_as, e.table_id, e.column, e.value) for e in held if e.decides}
    for number, (compared_as, places) in enumerate(found.items()):
        for place, rows in sorted(places.items()):
            for row in rows:
                if (row, compared_as, *place) in decides_by:
                    by_row.setdefault(row, []).append(len(listed))
            listed.append(Spelling(*place, len(rows), None if compared_as is None else number))
    return listed, by_row


def golden_values(hub: Mapping[str, Any], values: Iterable[Mapping[str, Any]]) -> list[dict]:
    """The golden record's values: its name, its other names, then its authoritative key, its
    identifiers and its attributes, each with the golden column it is kept as, the ``source_ref``
    of each column it was read from and the rule that kept it. A name the reader may not read is
    not among them (``governance.with_held_masks`` serves it as NULL)."""
    from provisa.entities.golden import value_column

    out: list[dict] = []
    if hub["display_name"] is not None:
        out.append(
            {
                "role": "name",
                "label": None,
                "column": "display_name",
                "value": hub["display_name"],
                "reason": hub["display_reason"],
                "refs": [] if hub["display_source"] is None else [hub["display_source"]],
            }
        )
    names: dict[str, set[str]] = {}
    kept: list[dict] = []
    for v in values:
        if v["role"] == "name":
            if v["value"] != hub["norm_name"]:
                names.setdefault(v["value"], set()).add(own_side(v["source_ref"]))
            continue
        if v["role"] == SOURCE_ROLE:  # the record's source rows are listed beside its values
            continue
        kept.append(
            {
                "role": v["role"],
                "label": None if v["role"] == KEY_ROLE else v["key_space"],
                "column": value_column(v["role"], v["key_space"]),
                "value": v["value"],
                "reason": v["reason"],
                "refs": [v["source_ref"]],
            }
        )
    out.extend(
        {
            "role": "alias",
            "label": None,
            "column": "aliases",
            "value": name,
            "reason": None,
            "refs": sorted(refs),
        }
        for name, refs in sorted(names.items())
    )
    order = {KEY_ROLE: 0, "identifier": 1}
    return [*out, *sorted(kept, key=lambda k: (order.get(k["role"], 2), k["column"]))]
