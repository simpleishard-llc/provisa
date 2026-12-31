# Copyright (c) 2026 Kenneth Stott
# Canary: 8a4e1c97-3f52-4b6d-9e08-d7c1a2f5b340
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a worker reports about its own health — the report ``GET /health`` answers with, for the
surfaces that are not HTTP (Arrow Flight's ``healthcheck`` action).

The shape is ``/health``'s: ``status``, the ``dependencies`` it reaches (``postgres``), the
launch's ``workers`` roll call (ready / expected, REQ-1900) and the ``config`` stamps this worker
has loaded beside the ones stored (REQ-1914), and the deployment's standing ``warnings`` (REQ-2291:
the single platform administrator; REQ-2410: this worker's audit store not taking records).

The probe answers fast and says why: it makes one read of each control-plane
database (:func:`_stored`), and waits for a free connection of a pool only ``_PROBE_WAIT_S`` (:func:`provisa.core.database.checkout_wait`). A pool with
none free is the dependency's state, ``busy``; any dependency not ``ok`` makes the report
``degraded``, and what needed a connection is reported as not read (None), never as read."""

# Requirements: REQ-1900, REQ-1914, REQ-2291, REQ-2410

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from sqlalchemy import (
    URL,
    Engine,
    Select,
    Table,
    TableClause,
    column,
    func,
    literal,
    select,
    table as sql_table,
)
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError

from provisa.audit.alerts import audit_warnings
from provisa.core.database import (
    Capabilities,
    Connection,
    Database,
    PoolBusy,
    bounded_connection,
    checkout_wait,
    has_free_connection,
)

#: How long the probe waits for a free connection of each control-plane pool.
_PROBE_WAIT_S = 1.0


async def health_report(state: Any) -> dict[str, Any]:
    """The health of the worker answering, in the shape of ``GET /health``."""
    from provisa.core.request_context import reset_current_org, set_current_org

    # The probe asks for no org (it needs no credential): what it reports -- the state store and
    # the config stamps -- are the deployment's own org's, so the whole report is bound to that
    # org by name rather than reached through an unbound read (REQ-1266).
    token = set_current_org(state.org_id)
    try:
        with checkout_wait(_PROBE_WAIT_S):
            return await _deployment_health(state)
    finally:
        reset_current_org(token)


@dataclass(frozen=True, eq=False)
class _Read:
    """What the report reads through one pool, each a scalar by its name."""

    engine: Engine
    values: dict[str, Select[Any]]


async def _deployment_health(state: Any) -> dict[str, Any]:
    from provisa.api import model_reload
    from provisa.core.boot_lock import expected_workers, launch_id
    from provisa.core.platform_admins import all_holders, single_platform_admin_warning

    launch = launch_id()
    pg_status, read = await _stored(state, launch)
    ready = 1 if launch is None else read.get("ready")
    # REQ-1916: the nodes now in the cluster, each with its mode (and region, when the platform
    # declares regions), so an operator sees whether any node does coordinator work.
    nodes = read.get("nodes")
    config = warnings = None
    if pg_status == "ok" and {"model_stamps", "platform_stamps"} <= read.keys():
        config = model_reload.health(
            state._active_runtime(),
            read["model_stamps"],
            read["state_stamps"],
            read["platform_stamps"],
        )
        # An aggregate over no row is NULL: nobody is assigned the role.
        holders = all_holders(read["granted"] or (), read["claimant"])
        # REQ-2291: the deployment's standing warnings, which the admin overview shows.
        warning = single_platform_admin_warning(holders)
        warnings = [] if warning is None else [warning]
    # REQ-2410: this worker's own, so said while the control plane, which it reports on, is down.
    audit = audit_warnings()
    if pg_status == "ok" and (ready is None or nodes is None or config is None):
        pg_status = "busy"
    return {
        "status": "ok" if pg_status == "ok" else "degraded",
        "dependencies": {"postgres": pg_status},
        "workers": {"ready": ready, "expected": expected_workers()},
        "config": config,
        "nodes": None if nodes is None else [_node_view(n) for n in nodes],
        # None: the deployment's could not be read and there is nothing else to say.
        "warnings": [*audit, *(warnings or [])] if audit else warnings,
    }


async def _stored(state: Any, launch: str | None) -> tuple[str, dict[str, Any]]:
    """The state of the org's control plane (``ok``, ``busy``, ``unavailable``) and what the
    report reads, by name, less what no connection was free for.

    One statement for each database, whichever pools reach it: after a round trip the probe waits
    its turn for the interpreter while another request compiles, so it makes no more of them than
    there are databases. Each pool is asked for a free connection all the same, since one with
    none is what the report is to say."""
    from provisa.core import schema_admin
    from provisa.core.boot_lock import ready_workers
    from provisa.core.config_stamp import as_one_value
    from provisa.core.platform_admins import bootstrap_claimant

    assert state.platform_state_db is not None  # brought up with the control planes at boot
    platform = state.platform_state_db.engine
    values = {
        "platform_stamps": as_one_value(schema_admin.config_stamp),
        "claimant": bootstrap_claimant(),
    }
    if launch is not None:
        values["ready"] = ready_workers(launch)
    reads = [_Read(platform, values)]
    of_state = None
    if state.tenant_db is not None:
        of_state, of_model = _org_reads(state.tenant_db, state.platform_model_db)
        # The org's state store first: what is said of the control plane is whether it answers.
        # The platform's last: its pool makes the read it is part of (_read_in_one).
        reads = [of_state, of_model, *reads]
    free = {e for e in dict.fromkeys(read.engine for read in reads) if has_free_connection(e)}
    by_database: dict[URL, list[_Read]] = {}
    for read in reads:
        if read.engine in free:
            by_database.setdefault(read.engine.url, []).append(read)
    if of_state is None:
        status = "unavailable"
    else:
        status = "ok" if of_state.engine in free else "busy"
    answers: dict[str, Any] = {}
    for parts in by_database.values():
        reads_platform = parts[-1].engine is platform
        if status != "ok" and not reads_platform:
            continue  # what the org's model holds is reported only while its state store answers
        try:
            answers |= await _read_in_one(parts, with_nodes=reads_platform)
        except PoolBusy:  # its last free connection was taken since
            if of_state in parts:
                status = "busy"
        except ProgrammingError:
            raise  # it answers, and lacks what every control plane has
        except (SQLAlchemyError, OSError, asyncio.TimeoutError):
            if of_state not in parts or reads_platform:
                raise  # the platform plane is what the rest of the report is read from
            # The state store cannot be reached: that IS the report, as on /health.
            status = "unavailable"
    return status, answers


def _org_reads(tenant_db: Database, model_db: Database | None) -> tuple[_Read, _Read]:
    """What is read of the deployment org's state store, and of its model store."""
    from provisa.core import schema_org
    from provisa.core.config_stamp import as_one_value
    from provisa.core.platform_admins import granted

    assert model_db is not None, "the deployment org's model store holds the platform grants"
    state_stamps = _in_schema(schema_org.config_stamp, tenant_db.search_path)
    model_stamps = _in_schema(schema_org.config_stamp, model_db.search_path)
    grants = granted(_in_schema(schema_org.user_role_assignments, model_db.search_path)).subquery()
    return (
        _Read(tenant_db.engine, {"state_stamps": as_one_value(state_stamps)}),
        _Read(
            model_db.engine,
            {
                "model_stamps": as_one_value(model_stamps),
                "granted": select(func.array_agg(grants.c.user_id)),
            },
        ),
    )


async def _read_in_one(parts: list[_Read], *, with_nodes: bool) -> dict[str, Any]:
    """What ``parts``, all of one database, read, and the cluster's nodes, in one statement: sent
    alone, on a connection whose search path is the role's own. An org's tables are addressed in
    their schema and the platform's are not, so it is the last part's connection, the platform's
    where it is among them."""
    from provisa.core.platform_state import nodes

    engine = parts[-1].engine
    values = {name: read for part in parts for name, read in part.values.items()}
    statement = select(*(read.scalar_subquery().label(name) for name, read in values.items()))
    if with_nodes:
        # The nodes are the rows, each beside the values; with no node, one row holds the values.
        one = select(literal(1).label("one")).subquery()
        statement = (
            statement.add_columns(*nodes.cluster_nodes.c)
            .select_from(one.outerjoin(nodes.cluster_nodes, nodes.beating()))
            .order_by(*nodes.OLDEST_FIRST)
        )
    with bounded_connection(engine) as sc:
        conn = Connection(sc, Capabilities.for_dialect(engine.dialect.name))
        rows = (await conn.read_alone(statement)).fetchall()
    answers = {name: rows[0]._mapping[name] for name in values}
    if with_nodes:
        key = nodes.cluster_nodes.c.node_id
        answers["nodes"] = nodes.listed(row for row in rows if row._mapping[key] is not None)
    return answers


def _in_schema(table: Table, schema: str | None) -> TableClause:
    """``table`` as a statement addresses it in ``schema`` on a connection scoped to none."""
    return sql_table(table.name, *(column(c.name, c.type) for c in table.c), schema=schema)


def _node_view(node: dict[str, Any]) -> dict[str, Any]:
    """A node as the health report shows it: timestamps as ISO text."""
    return {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in node.items()}
