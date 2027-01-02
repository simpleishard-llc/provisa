# Copyright (c) 2026 Kenneth Stott
# Canary: 0c9c6e29-eb9b-4bcb-98d1-340478fe3acf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The right a person is asked for a freshness contract or a trigger they store (REQ-858, REQ-1003).

The command is called as the contract's role, so storing it is acting as that role, as storing a
trigger that runs as a role is. ``freshness_contract.require_right`` and
``scheduled_trigger.ask_for_roles`` decide when it is asked; these are what they ask: of the caller
of a request that saves or applies a model in the environment serving it, and of one whose request
loads a model into an environment.
"""

# Requirements: REQ-858, REQ-1003

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from provisa.api.errors import ApiError

if TYPE_CHECKING:
    from fastapi import Request

    from provisa.api.admin.env_rights import EnvRights
    from provisa.core.database import Connection
    from provisa.core.freshness_contract import ContractRight, RunsAsRole


def request_contract_right(request: "Request") -> "ContractRight":
    """The right of ``request``'s caller where the request is served."""
    from provisa.api.admin.capabilities import require_trigger_role

    def _ask(_name: str, role: str, _what: "RunsAsRole" = "command", /) -> None:
        require_trigger_role(request, role)

    return _ask


@asynccontextmanager
async def saving_a_command(request: "Request", conn: "Connection") -> AsyncGenerator[None]:
    """The block saves a command or a webhook for ``request``'s caller, in one transaction: a
    trigger that calls it, itself or through the commands it calls, runs what is saved as the
    trigger's role, so the caller is asked for that role as storing the trigger asks. Refused,
    nothing of the block is kept."""
    from provisa.core.repositories import scheduled_trigger as trigger_repo

    async with conn.transaction():
        held = await trigger_repo.run_as_role(conn)
        yield
        await trigger_repo.ask_for_roles(conn, held, request_contract_right(request))


def contract_load_right(held: "EnvRights") -> "ContractRight":
    """The right of a caller who loads a model into an environment; ``held`` is what they hold in
    the environment the load changes. Refused naming the command or the trigger, and its role."""
    from provisa.api.admin._platform_guard import is_unsecured
    from provisa.api.admin.capabilities import _resolved_capabilities
    from provisa.security.rights import can_act_cross_org, role_ids_from_claims

    def _ask(name: str, role: str, what: "RunsAsRole" = "command", /) -> None:
        identity = held.identity
        if is_unsecured(identity):
            return
        if identity is not None and (
            role in role_ids_from_claims(identity.roles)
            or can_act_cross_org(_resolved_capabilities(identity, held))
        ):
            return
        if what == "trigger":  # as the form that makes one refuses it
            raise ApiError(
                403,
                "auth.role_not_assigned",
                f"trigger {name!r} runs as role {role!r}, which is not assigned to you",
                role_id=role,
            )
        reason = f"command {name!r} is called as role {role!r}, which is not assigned to you"
        raise ApiError(403, "actions.freshness_contract_unkept", reason, name=name, reason=reason)

    return _ask
