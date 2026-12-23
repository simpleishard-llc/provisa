# Copyright (c) 2026 Kenneth Stott
# Canary: 0a76d88a-430e-45c9-8c0c-a253456141cb
#
# This source code is licensed under the Business Source License 1.1
"""The data-quality checkers of a table (REQ-1443): every checker table whose contract scans it.
A contract names the dataset it scans (:func:`provisa.dq.contract.contract_dataset`, the one
parser), and a table is that dataset when its own pgwire name
(:func:`provisa.dq.contract.meta_dataset`) is the same, so the reverse of the checker's target is
read through the same function, never a second parser."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, literal, select, union_all

from provisa.dq.contract import CHECKERS, contract_dataset
from provisa.dq.results import DQ_WATERMARK_COLUMN, results_sa_table

#: A scan's outcome is its worst check's, in this order.
_SEVERITY = ("error", "fail", "warn", "pass", "skipped")


def scan_outcome(outcomes: list[str]) -> str:
    """One scan's outcome: its worst check's (an error over a failure, a failure over a
    warning...). A check outcome outside the checkers' envelope is refused by name."""
    unknown = sorted(set(outcomes) - set(_SEVERITY))
    if unknown:
        raise ValueError(f"scan outcome(s) {unknown} are none of {list(_SEVERITY)}")
    return min(outcomes, key=_SEVERITY.index)


async def last_scans(
    conn: Any, relations: dict[int, str]
) -> dict[int, tuple[str, datetime]]:  # REQ-1443
    """The outcome and time of the last scan in each checker table's result relation
    (``relations``, by table id), read in one statement; a checker is absent before its first
    scan (the relation is created empty when the table is registered)."""
    if not relations:
        return {}
    latest = []
    for table_id, relation in relations.items():
        results = results_sa_table(relation)
        stamp = results.c[DQ_WATERMARK_COLUMN]
        latest.append(
            select(
                literal(table_id).label("table_id"),
                results.c.outcome.label("outcome"),
                stamp.label("scan_time"),
            ).where(stamp == select(func.max(stamp)).scalar_subquery())
        )
    outcomes: dict[int, list[str]] = {}
    times: dict[int, datetime] = {}
    for r in (await conn.execute_core(union_all(*latest))).fetchall():
        outcomes.setdefault(r.table_id, []).append(r.outcome)
        times[r.table_id] = r.scan_time
    return {
        table_id: (scan_outcome(found), times[table_id]) for table_id, found in outcomes.items()
    }


async def checkers_of(conn: Any, dataset: str) -> list[dict[str, Any]]:
    """The checkers scanning one ``dataset`` (:func:`checkers_by_dataset`)."""
    return (await checkers_by_dataset(conn, [dataset]))[dataset]


async def checkers_by_dataset(conn: Any, datasets: list[str]) -> dict[str, list[dict[str, Any]]]:
    """Per dataset of ``datasets``, ``[{table_id, table_name, source_id, domain_id, outcome,
    scan_time}]`` of every checker table whose contract scans it, in table order; outcome and scan
    time are None before a checker's first scan. Two statements, however many datasets."""
    from provisa.core.schema_org import registered_tables as rt
    from provisa.core.schema_org import sources

    found = (
        await conn.execute_core(
            select(
                rt.c.id,
                rt.c.table_name,
                rt.c.alias,
                rt.c.source_id,
                rt.c.domain_id,
                rt.c.dq_contract,
                sources.c.type,
            )
            .join(sources, sources.c.id == rt.c.source_id)
            .where(sources.c.type.in_(sorted(CHECKERS)), rt.c.dq_contract.is_not(None))
            .order_by(rt.c.id)
        )
    ).fetchall()
    out: dict[str, list[dict[str, Any]]] = {dataset: [] for dataset in datasets}
    scanning = [(r, scanned) for r in found if (scanned := contract_dataset(r[5], r[6])) in out]
    scans = await last_scans(conn, {r[0]: r[1] for r, _ in scanning})
    for (table_id, _relation, alias, source_id, domain_id, *_), dataset in scanning:
        scan = scans.get(table_id)
        out[dataset].append(
            {
                "table_id": table_id,
                # The steward's name: registration keeps it as the alias of a checker table, whose
                # own name is its result relation's (provisa.dq.registration).
                "table_name": alias,
                "source_id": source_id,
                "domain_id": domain_id,
                "outcome": scan[0] if scan else None,
                "scan_time": scan[1] if scan else None,
            }
        )
    return out
