# Copyright (c) 2026 Kenneth Stott
# Canary: 7be0d4f2-916a-4c5b-b37e-08f5c2a9d613
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The people Polly's tests help: one every action is open to, and the seeded roles as their
rights are seeded (``STANDARD_ROLE_RIGHTS``)."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from provisa.api.mcp import admin_rights, chat
from provisa.api.mcp.polly_person import Person
from provisa.core.db import STANDARD_ROLE_RIGHTS
from provisa.security import can_do
from provisa.security.rights import Capability


def everyone_may() -> Person:
    rights = frozenset(c.value for c in Capability)
    return Person(
        roles=(("org_admin", "Runs the organization."),),
        rights=rights,
        reach=tuple((r, None) for r in sorted(can_do.SAID) if can_do.SAID[r].by_domain),
        queries=admin_rights.fields_of("query", rights),
        mutations=admin_rights.fields_of("mutation", rights),
        routes=frozenset({("GET", "/admin/settings")}),
    )


def whole_prompt(route: str | None = None) -> str:
    """The system prompt of ``everyone_may``."""
    person = everyone_may()
    return chat._system_prompt(route, person=person, tools=chat._tools_for(person, hosted=True))


# The application a request of these tests came to: it has no admin routes.
APP = FastAPI()


def standard_role(role: str, **changes: Any) -> dict:
    """The seeded ``role`` as the loaded registry holds it."""
    return {
        "id": role,
        "description": f"The {role} role.",
        "capabilities": sorted(STANDARD_ROLE_RIGHTS[role]),
        "domain_access": ["*"],
        **changes,
    }
