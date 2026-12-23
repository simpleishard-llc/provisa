# Copyright (c) 2026 Kenneth Stott
# Canary: ba521d03-0b9e-4709-967e-477cf8ce82cb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The control-plane connections the sandbox tier's processes hold (REQ-2006).

Every demo template and every visitor sandbox runs in a process of its own (provisa/
sandbox_supervisor.py), and each opens connections to the deployment's control-plane PostgreSQL
server. Their sum must stay under the server's ``max_connections``: past it every new connection,
a child's startup included, is refused (``FATAL: sorry, too many clients already``).

So the tier is given a fixed total (:data:`BUDGET_ENV`, set by the deployment beside the server's
limit), and the supervisor divides it over the most children it runs: each child gets
:func:`child_pool` connections for each of its pooled handles on the server, handed to it in
:data:`CHILD_POOL_ENV`. That share is the most a handle opens: it keeps :data:`CHILD_POOL_STEADY`
connections and opens the rest as overflow, closed again when returned. So what a child can hold is
:func:`child_connections` of it, pool and overflow counted, and the children together never hold
more than the total; an idle child holds :func:`idle_child_connections`.

A pool smaller than what runs in a child at once is refused by name (:data:`CHILD_POOL_FLOOR`):
on cloud a share of 2 left a retail open waiting on a connection the graph-session sweep held,
and the open answered 500 when the pool's wait ran out.
"""

# Requirements: REQ-2006

from __future__ import annotations

import os

#: The connections the sandbox tier's children may hold on the control-plane server together:
#: set by the deployment (packaging/linux/first-launch.sh) under the server's limit, with room
#: left for every other process that connects there.
BUDGET_ENV = "PROVISA_SANDBOX_PG_CONNECTIONS"

#: The connections a child may hold in each pooled handle on the server, set by the supervisor on
#: each child it starts.
CHILD_POOL_ENV = "PROVISA_SANDBOX_CHILD_PG_POOL"

#: A child's pooled handles on the control-plane server, each sized to the child's pool: the
#: tenant plane's engine, the platform plane's engine, and the engine's live attach of the control
#: plane (the ``provisa_admin`` catalog, DuckDB's postgres extension pool).
CHILD_POOLS = 3

#: The sessions a child holds on the server outside its pools, each one connection of its own:
#: the graph-session cache's LISTEN, the scheduler claims (the deployment's and its region's), the
#: replica delta writers' claim, the boot lock while it boots, and a replica build's claim (the
#: host's build slots, ``replication.builds_per_node``, are fewer than the children).
CHILD_SESSIONS = 6

#: What checks a connection out of one of a child's pooled handles at the same moment, each user
#: with the most it holds at once. A user past the pool waits for a connection, and gives up after
#: the pool's wait (provisa/core/database.py): a pool under the sum leaves an open waiting on
#: connections the others hold.
CHILD_POOL_USERS: dict[str, int] = {
    # An open or a build (demo_sandbox: a sandbox's preparation in its template's process, its
    # finish in its own, a template's own build): the connection it holds through a stage, and
    # one of the same engine checked out under it (as org_registry_view's column reconcile is).
    "open": 2,
    # The process's background loops on the control plane, each holding one while it works
    # (app_startup): MV reclamation, replica hot evaluation, the temporary-table keeper, the
    # graph-session sweep, the term-scan watch.
    "loops": 5,
    # The tier's housekeeping pass (demo_sandbox.housekeep), run in a template's process.
    "housekeep": 1,
    # A request served meanwhile (the visitor's UI, the tour's warm-up), and one checked out
    # under it.
    "requests": 2,
}

#: The least pool a child's handle is given: every user above at once.
CHILD_POOL_FLOOR = sum(CHILD_POOL_USERS.values())

#: The connections a child's handle keeps between uses (SQLAlchemy's ``pool_size``): an idle child's
#: users are its background loops, each taking one for a moment in turn. The rest of the handle's
#: pool is overflow (``max_overflow``), opened when users meet and closed when returned, so the
#: tier's idle children hold this, not their whole share (sandbox-control-db-load: 31 idle
#: templates held 1,116 of the control plane's connections).
CHILD_POOL_STEADY = 2

#: How long the engine's live attach of the control plane keeps a returned connection open unused.
#: DuckDB's postgres pool keeps no steady few: it holds every connection a burst opened, up to its
#: cap, until its reaper closes the idle ones (measured: a burst of 10 reads left 10 connections
#: open, closed only 60-90 s later at the extension's defaults). The analogue of the other handles'
#: overflow, closed when returned, is the shortest idle the reaper honours: it sweeps at most once
#: a second, so an idle child's attach holds none of its share within about two seconds.
CHILD_ATTACH_IDLE_MS = 1000


def least_budget(children: int) -> int:
    """The least :data:`BUDGET_ENV` that gives each of ``children`` children the floor's pools."""
    return children * child_connections(CHILD_POOL_FLOOR)


def child_pool(budget: int, children: int) -> int:
    """The connections each pooled handle of a child gets when ``children`` children share
    ``budget``. Refused when the share is below :data:`CHILD_POOL_FLOOR` a handle: such a tier
    starts, and its opens time out waiting on a connection."""
    share = budget // children
    pool = (share - CHILD_SESSIONS) // CHILD_POOLS
    if pool < CHILD_POOL_FLOOR:
        raise ValueError(
            f"{BUDGET_ENV}={budget} gives each of {children} sandbox processes {share} "
            f"control-plane connections, a pool of {max(pool, 0)}; each needs at least "
            f"{child_connections(CHILD_POOL_FLOOR)} ({CHILD_SESSIONS} sessions and {CHILD_POOLS} "
            f"pools of {CHILD_POOL_FLOOR}: {_users()}), so set it to {least_budget(children)} "
            "or more, or run fewer processes"
        )
    return pool


def _users() -> str:
    return ", ".join(f"{name} {count}" for name, count in CHILD_POOL_USERS.items())


def child_connections(pool: int) -> int:
    """The most connections a child given ``pool`` holds on the control-plane server: each handle's
    steady connections and its overflow, and the sessions."""
    return CHILD_POOLS * (CHILD_POOL_STEADY + child_overflow(pool)) + CHILD_SESSIONS


def child_overflow(pool: int) -> int:
    """The connections a handle given ``pool`` opens past :data:`CHILD_POOL_STEADY` when its users
    meet (SQLAlchemy's ``max_overflow``)."""
    return pool - CHILD_POOL_STEADY


#: How long a child's plane engines keep a connection past :data:`CHILD_POOL_STEADY` unused: none.
#: Every other pool keeps one for ``POOL_IDLE_S`` (REQ-1895); a child's are closed when returned,
#: so the tier's idle children hold their steady few, not their whole share.
CHILD_POOL_IDLE_S = 0.0


def plane_idle_s() -> float:
    """How long this process's control-plane engines keep a connection past their least unused:
    :data:`CHILD_POOL_IDLE_S` in a sandbox child, the rule every pool follows elsewhere."""
    from provisa.core.sync_pool import POOL_IDLE_S

    return POOL_IDLE_S if this_child_pool() is None else CHILD_POOL_IDLE_S


def idle_child_connections() -> int:
    """The connections an idle child holds on the control-plane server: each handle's steady ones
    and the sessions."""
    return CHILD_POOLS * CHILD_POOL_STEADY + CHILD_SESSIONS


def this_child_pool() -> int | None:
    """This process's pool when it is a sandbox child (``PROVISA_SANDBOX_ORG``), as its supervisor
    set it; None for any other process. A child started without one is refused: its pools would
    be the config's, sized for a process that is alone on the server."""
    if os.environ.get("PROVISA_SANDBOX_ORG") is None:
        return None
    raw = os.environ.get(CHILD_POOL_ENV)
    if raw is None:
        raise RuntimeError(
            f"{CHILD_POOL_ENV} is not set on a sandbox process: its supervisor sets it on every "
            "child it starts"
        )
    pool = int(raw)
    if pool < CHILD_POOL_FLOOR:
        raise ValueError(
            f"{CHILD_POOL_ENV}={pool} is below the {CHILD_POOL_FLOOR} connections a sandbox "
            f"process's pool needs ({_users()})"
        )
    return pool
