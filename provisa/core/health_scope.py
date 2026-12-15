# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 7001aa27-991e-4a85-8af9-4669841e35cd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1387 (amended 2026-12-15, CONTEXT HEALTH NEVER INCLUDES THE SYSTEM DOMAINS): what Context
Health reads.

Context Health never counts, lists or links anything in a system domain (meta, ontology, ops:
:data:`provisa.security.rights.SYSTEM_DOMAINS`) or a derived or internal table (a table of a
built-in source, :data:`provisa.core.models.BUILT_IN_SOURCE_IDS`: ``__derived__``,
``provisa-admin``, ``provisa-otel``), on every card and whatever domains the caller can see.

The one rule is :func:`health_table`: a registered table is in Context Health when its domain is
not a system domain and its source is not built in. Every other form here is that rule applied: in
SQL to registered tables (:func:`health_tables`) and relationships (:func:`health_relationships`),
and in Python to rows already read (:func:`health_table`, :func:`health_relationship`). A
relationship is in it when every table it joins is; a term or document, which is scoped by domains
rather than held in a table, when it is not scoped to system domains only (:func:`health_scope`).
"""

# Requirements: REQ-1387

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from sqlalchemy import Table, select

from provisa.core.models import BUILT_IN_SOURCE_IDS
from provisa.core.schema_org import registered_tables, relationships
from provisa.security.rights import SYSTEM_DOMAINS

if TYPE_CHECKING:
    from collections.abc import Set as AbstractSet

    from sqlalchemy.sql.elements import ColumnElement

    from provisa.core.database import Connection


def health_table(domain_id: str | None, source_id: str | None) -> bool:
    """Whether a table of ``domain_id`` and ``source_id`` is in Context Health: not of a system
    domain, not of a built-in (derived or internal) source."""
    return domain_id not in SYSTEM_DOMAINS and source_id not in BUILT_IN_SOURCE_IDS


def health_tables(rt: Table = registered_tables) -> "ColumnElement[bool]":
    """:func:`health_table` over ``rt`` (registered tables, or an alias of it), as SQL."""
    return rt.c.domain_id.not_in(sorted(SYSTEM_DOMAINS)) & rt.c.source_id.not_in(
        sorted(BUILT_IN_SOURCE_IDS)
    )


def _health_table_ids():  # noqa: ANN202 - a SQLAlchemy scalar subquery
    return select(registered_tables.c.id).where(health_tables()).scalar_subquery()


def health_relationships(rel: Table = relationships) -> "ColumnElement[bool]":
    """A relationship of ``rel`` is in Context Health when every table it joins is: its source,
    its target and its via table, where it has them."""
    ids = _health_table_ids()
    return (
        rel.c.source_table_id.in_(ids)
        & (rel.c.target_table_id.is_(None) | rel.c.target_table_id.in_(ids))
        & (rel.c.via_table_id.is_(None) | rel.c.via_table_id.in_(ids))
    )


async def health_table_ids(conn: "Connection") -> frozenset[int]:
    """The ids of the registered tables in Context Health (:func:`health_tables`)."""
    rows = await conn.execute_core(select(registered_tables.c.id).where(health_tables()))
    return frozenset(r.id for r in rows.fetchall())


def health_relationship(rel: Mapping[str, Any], tables: "AbstractSet[int]") -> bool:
    """:func:`health_relationships` for a relationship row already read (``source_table_id``,
    ``target_table_id``, ``via_table_id``), ``tables`` being :func:`health_table_ids`."""
    return all(
        rel.get(end) is None or rel[end] in tables
        for end in ("source_table_id", "target_table_id", "via_table_id")
    )


def health_scope(domains: Iterable[str]) -> bool:
    """Whether a term or document scoped to ``domains`` is in Context Health: unless every one of
    them is a system domain. One of no domain, or of another domain besides, is."""
    held = set(domains)
    return not held or not held <= SYSTEM_DOMAINS
