# Copyright (c) 2026 Kenneth Stott
# Canary: 2d9a6e14-71cb-4f08-8e53-b0c4d7f2a916
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Why the rows of an entity's records belong to them, as a catalog is sent it (REQ-2375).

A catalog holds no record: it holds the materialized view a domain adopted an entity's golden
records as. That view is sent with the rules its records' source rows belong by, counted for each
source column. Each count is a governed read of the link tables as the role the catalog is
published as (REQ-2152), of the columns that role is served. A table or a column this catalog is
not sent is not named: the rule is told without its place."""

# Requirements: REQ-2375, REQ-2152, REQ-1385, REQ-392

from __future__ import annotations

import logging
from collections.abc import Collection
from typing import TYPE_CHECKING, Any, cast

from provisa.api.metadata_export.model import MatchRule, MetadataSnapshot, RecordRules

if TYPE_CHECKING:
    from provisa.api.metadata_export.model import TableAsset
    from provisa.core.database import Connection

logger = logging.getLogger(__name__)

#: What a catalog is told of a view whose rules could not be read: the failure's own words, which
#: may name a table it is not sent, are the publish's to report.
UNREAD = "the rules could not be read"


async def _registered(
    conn: "Connection",
) -> tuple[dict[tuple[str, ...], int], dict[tuple[str, ...], str]]:
    """Each registered table's id, and the entity whose golden records each materialized view made
    from one holds, by the address (source, schema, table) a snapshot table names it by."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables as rt

    rows = (
        await conn.execute_core(
            select(rt.c.id, rt.c.source_id, rt.c.schema_name, rt.c.table_name, rt.c.golden_record)
        )
    ).fetchall()
    return (
        {(r.source_id, r.schema_name, r.table_name): r.id for r in rows},
        {
            (r.source_id, r.schema_name, r.table_name): r.golden_record["entity"]
            for r in rows
            if r.golden_record is not None
        },
    )


async def entry_record_rules(
    state: Any, snapshot: MetadataSnapshot, role: str, domains: Collection[str]
) -> list[RecordRules]:
    """The rules of each published view holding an entity's golden records, as ``role`` reads
    them, over the rows of ``domains``, those the catalog serves: each fact goes to a catalog only
    with what it is about (REQ-2122). None for an entity with no link table in them that the role
    is served."""
    from provisa.api.engine_error_names import client_text
    from provisa.api.flight.catalog import role_visibility
    from provisa.entities import groundings

    assert state.model_db is not None  # the org's model store is bound with its runtime
    async with state.model_db.acquire() as acquired:
        conn = cast("Connection", acquired)
        ids, adopted = await _registered(conn)
        views = [
            (t, adopted[tuple(t.ref.parts)])
            for t in snapshot.tables
            if tuple(t.ref.parts) in adopted
        ]
        if not views:
            return []
        sources = {
            entity: await groundings.entity_sources(conn, entity)
            for entity in sorted({entity for _view, entity in views})
        }
    served = role_visibility(state, role)
    # Every table of ``snapshot`` is registered: ``for_role`` keeps none it cannot address.
    sent = {ids[tuple(t.ref.parts)]: t for t in snapshot.tables}
    out = []
    for view, entity in views:
        try:
            rules = await _entity_rules(
                state,
                role,
                entity,
                [s for s in sources[entity] if s["domain_id"] in domains],
                served,
                sent,
            )
        except PermissionError as exc:
            # REQ-392: a read the catalog's role is refused is this view's outcome, as a checker's
            # results table's is (dq_outcomes), not the publish's.
            out.append(RecordRules(view.ref, entity, unreadable=client_text(str(exc))))
            continue
        except Exception as exc:
            # REQ-2375: a source that does not answer costs the catalog this view's rules, never
            # the rest of its publish, which reports the failure (``publishing._publish_targets``).
            logger.exception("the record rules of %s could not be read as %s", entity, role)
            out.append(
                RecordRules(view.ref, entity, unreadable=UNREAD, failure=client_text(str(exc)))
            )
            continue
        if rules is not None:
            out.append(RecordRules(view.ref, entity, rules))
    return out


async def _entity_rules(
    state: Any,
    role: str,
    entity: str,
    sources: list[dict],
    served: dict[int, set[str]],
    sent: dict[int, "TableAsset"],
) -> tuple[MatchRule, ...] | None:
    """``entity``'s rules as ``role`` reads them, over the domains whose link table it is served;
    None for none."""
    from provisa.api.mcp.entity_tools import _built, _domain_table, _governed, _hub, _values
    from provisa.entities import record_rules
    from provisa.entities.served import HUB, LINKS, VALUES, link_table, served_ids

    views = served_ids(state.tables)
    built = await _built(state, LINKS)
    domains = {
        s["domain_id"]
        for s in sources
        if s["domain_id"] in built and views.get((LINKS, s["domain_id"])) in served
    }
    if not domains:
        return None
    named = all(views.get((kind, entity)) in served for kind in (HUB, VALUES))
    names = (_hub(entity), _values(entity)) if named else None
    rules: list[MatchRule] = []
    for domain_id in sorted(domains):
        columns: dict[str, set[str]] = {}
        placed: dict[str, set[int]] = {}
        for s in sources:
            if s["domain_id"] == domain_id and s["column_name"] in served.get(s["table_id"], ()):
                columns.setdefault(s["table_name"], set()).add(s["column_name"])
                placed.setdefault(s["table_name"], set()).add(s["table_id"])
        if not columns:
            continue
        sql = record_rules.rules_sql(_domain_table(link_table(domain_id)), names, entity, columns)
        rules += [
            _match_rule(dict(zip(record_rules.RULES_READ, row, strict=True)), placed, sent)
            for row in await _governed(sql, role)
        ]
    return tuple(rules)


def _match_rule(
    row: dict[str, Any], placed: dict[str, set[int]], sent: dict[int, "TableAsset"]
) -> MatchRule:
    """A counted rule as a catalog is sent it, without its place where the catalog is not sent the
    table or the column, or two tables of the name could be it, as a link names no schema."""
    from provisa.entities.build import RUNG_IDENTIFIER, RUNGS
    from provisa.entities.record_view import rule_of

    ids = placed[row["source_table"]]
    table = sent.get(next(iter(ids))) if len(ids) == 1 else None
    column = None
    if table is not None and row["decided_by"] is not None:
        column = next((c.ref for c in table.columns if c.name == row["decided_by"]), None)
        if column is None:
            table = None
    return MatchRule(
        table=table.ref if table is not None else None,
        column=column,
        rule=rule_of(row["rung"], aliased=bool(row["aliased"])),
        # Any other rule's space names a table or a column, which this catalog may not be sent.
        key_space=row["rung_key_space"] if row["rung"] == RUNGS[RUNG_IDENTIFIER] else None,
        rows=int(row["matched_rows"]),
        least_score=float(row["least"]),
        greatest_score=float(row["greatest"]),
    )
