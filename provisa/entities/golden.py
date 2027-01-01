# Copyright (c) 2026 Kenneth Stott
# Canary: 20a978c5-c6d9-4053-8f25-3cc3c69d8289
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-25, THE GOLDEN RECORD IS SERVED): the record view of an entity, the
pivot of its values table: served in the Entities domain as ``<entity>__golden``
(``views.golden_declared``), and materialized by a domain that adopts it as golden records
(amended 2026-12-03, GOLDEN RECORDS ARE A CHOSEN MATERIALIZED VIEW).

One row per hub row in service (neither retired nor excluded): its key, display name, aliases (the
normalized names its source records carry), its sources (amended 2026-12-28, THE GOLDEN RECORD NAMES
ITS SOURCES: the tables with a row matched to it, as far as the reader reads them; an adopted view
stores them all), its identifier of each kind and the surviving value of
each attribute. It reads the entity's hub and values table in the Entities domain, as any reader's
query names them, so either is an ordinary view, governed by what the reader reads of them. Every value is text, as the values table holds it.
"""

# Requirements: REQ-2281

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlglot import exp

from provisa.entities.model import (
    ATTRIBUTE_ROLE,
    ENTITIES_DOMAIN_ID,
    KEY_ROLE,
    SOURCE_ROLE,
    EntityRefused,
)

#: What joins a record's aliases in their one column.
ALIAS_SEPARATOR = "; "
#: What joins the names of its source tables in theirs.
SOURCE_SEPARATOR = ", "

_KEY = "hub_key"
_FIXED: tuple[str, ...] = (_KEY, "display_name", "aliases", "sources")


@dataclass(frozen=True)
class RecordColumn:
    """A column of the record view drawn from the values table's rows of ``role`` in ``key_space``
    (an identifier's kind, an attribute's name; None for a keyed entity's authoritative key)."""

    name: str
    role: str
    key_space: str | None


def _column_name(key_space: str) -> str:
    """The column of an identifier kind or an attribute: its name in lower case, its words joined
    by underscores."""
    return re.sub(r"\W+", "_", key_space.lower())


def value_column(role: str, key_space: str | None) -> str:
    """The golden record column a value of ``role`` in ``key_space`` is kept as."""
    if role == KEY_ROLE:
        return "authoritative_key"
    assert key_space is not None  # an identifier has its kind, an attribute its name
    return _column_name(key_space)


def record_columns(entity: str, sources: Iterable[Mapping[str, Any]]) -> list[RecordColumn]:
    """The entity's identifiers by kind, then its attributes by name, from its ``sources``
    (``groundings.entity_sources`` rows). Two that would take one column name, or the name of a
    fixed column, are refused by name."""
    listed = list(sources)
    out: list[RecordColumn] = []
    if any(s["role"] == KEY_ROLE for s in listed):
        out.append(RecordColumn(value_column(KEY_ROLE, None), KEY_ROLE, None))
    for role in ("identifier", ATTRIBUTE_ROLE):
        for space in sorted({str(s["key_space"]) for s in listed if s["role"] == role}):
            out.append(RecordColumn(value_column(role, space), role, space))
    taken = set(_FIXED)
    for column in out:
        if column.name in taken:
            raise EntityRefused(
                f"Entity {entity!r} has two values that would both be the golden record column "
                f"{column.name!r}; rename the attribute's term",
                "entity.golden_column_taken",
                entity=entity,
                column=column.name,
            )
        taken.add(column.name)
    return out


def column_names(columns: Iterable[RecordColumn]) -> list[str]:
    """The record view's output columns, in order."""
    return [*_FIXED, *(c.name for c in columns)]


def _table(name: str) -> exp.Table:
    """A table of the Entities domain, as the model's SQL names it."""
    from provisa.compiler.naming import apply_sql_name, domain_to_sql_name

    return exp.table_(apply_sql_name(name), db=domain_to_sql_name(ENTITIES_DOMAIN_ID), quoted=True)


def _held(role: str, key_space: str | None) -> exp.Expression:
    """The values row's value where it is of ``role`` in ``key_space``, else NULL."""
    is_role = exp.column("role").eq(exp.Literal.string(role))
    if key_space is not None:
        is_role = exp.and_(is_role, exp.column("key_space").eq(exp.Literal.string(key_space)))
    return exp.Case().when(is_role, exp.column("value"))


def record_sql(entity: str, columns: Iterable[RecordColumn]) -> str:
    """The record view of ``entity``: its hub rows in service beside their values, folded to one
    row per hub key."""
    from provisa.entities.served import VALUES_SUFFIX

    listed = list(columns)

    def joined(role: str, separator: str) -> exp.GroupConcat:
        return exp.GroupConcat(
            this=exp.Order(
                this=_held(role, None), expressions=[exp.Ordered(this=exp.column("value"))]
            ),
            separator=exp.Literal.string(separator),
        )

    folded = (
        exp.select(
            exp.column(_KEY),
            exp.alias_(joined("name", ALIAS_SEPARATOR), "aliases"),
            exp.alias_(joined(SOURCE_ROLE, SOURCE_SEPARATOR), "sources"),
            *(
                exp.alias_(exp.Max(this=_held(c.role, c.key_space)), c.name, quoted=True)
                for c in listed
            ),
        )
        # REQ-2281 (amended 2026-12-14): a name is held once per column it was read from, so
        # each value is folded once.
        .from_(
            exp.select(_KEY, "role", "key_space", "value")
            .distinct()
            .from_(_table(f"{entity}{VALUES_SUFFIX}"))
            .subquery("d")
        )
        .group_by(exp.column(_KEY))
    )
    return (
        exp.select(
            exp.column(_KEY, table="h"),
            exp.column("display_name", table="h"),
            exp.column("aliases", table="v"),
            exp.column("sources", table="v"),
            *(exp.column(c.name, table="v", quoted=True) for c in listed),
        )
        .from_(exp.alias_(_table(entity), "h", table=True))
        .join(
            folded.subquery("v"),
            on=exp.column(_KEY, table="v").eq(exp.column(_KEY, table="h")),
            join_type="left",
        )
        .where(
            exp.column("retired", table="h").eq(exp.false()),
            exp.column("excluded", table="h").eq(exp.false()),
        )
        .sql(dialect="postgres")
    )
