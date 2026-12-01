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
:data:`CHILD_POOL_ENV`. A child's handles are sized from it with no overflow, so what a child can
hold is :func:`child_connections` of it, and the children together never hold more than the total.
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


def child_pool(budget: int, children: int) -> int:
    """The connections each pooled handle of a child gets when ``children`` children share
    ``budget``. Refused when the share cannot give each handle one connection: such a tier would
    exhaust the server instead of starting."""
    share = budget // children
    pool = (share - CHILD_SESSIONS) // CHILD_POOLS
    if pool < 1:
        least = children * (CHILD_SESSIONS + CHILD_POOLS)
        raise ValueError(
            f"{BUDGET_ENV}={budget} gives each of {children} sandbox processes {share} "
            f"control-plane connections; each needs at least {CHILD_SESSIONS + CHILD_POOLS} "
            f"({CHILD_SESSIONS} sessions and {CHILD_POOLS} pools of one), so set it to {least} "
            "or more, or run fewer processes"
        )
    return pool


def child_connections(pool: int) -> int:
    """The most connections a child given ``pool`` holds on the control-plane server."""
    return CHILD_POOLS * pool + CHILD_SESSIONS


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
    if pool < 1:
        raise ValueError(f"{CHILD_POOL_ENV} must be 1 or more, got {pool}")
    return pool
