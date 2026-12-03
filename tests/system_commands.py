# Copyright (c) 2026 Kenneth Stott
# Canary: 5619e51e-fd07-4d8d-98d9-132ea8550838
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A unit test's state holding the system commands behind the MCP tools (REQ-1008), granted to its
roles as the real build grants them: each command granted to viewer, widened to the roles
inheriting it, and each role reaching the meta domain its catalog_read opens."""

from __future__ import annotations

from typing import Any

from provisa.core.command_bindings import SYSTEM_NAMESPACE


def grant_system_commands(state: Any, *roles: str) -> Any:
    """Give ``state`` the shipped ``provisa.<name>`` commands, granted to ``roles``, each of which
    reaches meta. Returns ``state``."""
    from provisa.core.builtin_commands import declared

    functions = dict(getattr(state, "tracked_functions", None) or {})
    for fn in declared():
        if fn["name"].startswith(SYSTEM_NAMESPACE):
            fn["visible_to"] = list(roles)
            functions[fn["name"]] = fn
    state.tracked_functions = functions
    if getattr(state, "undefined_commands", None) is None:
        state.undefined_commands = {}
    for name in roles:
        role = state.roles[name]
        role.setdefault("id", name)
        access = list(role.get("domain_access") or [])
        if "meta" not in access:
            role["domain_access"] = [*access, "meta"]
    return state


def catalog_hit(schema: str, table: str) -> dict:
    """One table ``provisa.search_catalog`` finds, as its implementation answers it."""
    return {
        "schema": schema,
        "table": table,
        "breadcrumb": f"{schema} > {table}",
        "matched_on": {"level": "table", "column": None},
        "score": 1.0,
        "branch": {"columns": [], "foreign_keys": []},
    }
