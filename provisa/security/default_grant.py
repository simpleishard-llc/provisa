# Copyright (c) 2026 Kenneth Stott
# Canary: 591a783d-3e41-4cc4-96e6-2f3f00576d2f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The read a registration grants (REQ-2154, REQ-2365): to a column registered with no grant named,
the role the registrant acts as and the org's default read roles, written into its grant list where
they can be seen and changed; a grant list named is used as given. Registration never grants write.
The default read roles are an org setting (``columns.default_read_roles``), Viewer unless the org
set another list; a grant to Viewer reaches every role built on it
(security.inheritance.expand_grants). The setting is read when a column is registered and never
rewrites a column already stored."""

# Requirements: REQ-2154, REQ-2155, REQ-2365

from __future__ import annotations

from typing import Any

from provisa.core.request_context import acting_org_overrides
from provisa.security.meta_role import META_PREFIX
from provisa.security.rights import VIEWER_ROLE

#: The org settings block and field holding the default read roles (REQ-2365).
SETTINGS_BLOCK = "columns"
DEFAULT_READ_ROLES = "default_read_roles"


def default_read_roles() -> list[str]:
    """The acting org's default read roles (REQ-2365): the roles a new column's grant list starts
    with, beside the registering role."""
    own = (acting_org_overrides().get(SETTINGS_BLOCK) or {}).get(DEFAULT_READ_ROLES)
    # REQ-2365: the setting's default is Viewer; an org that stored no list has that default.
    return [VIEWER_ROLE] if own is None else list(own)


def acting_members(acting_role: str) -> list[str]:
    """The roles ``acting_role`` stands for: itself, or the members of a set of roles acting
    together (a meta-role), which is not a grantee."""
    if acting_role.startswith(META_PREFIX):
        return acting_role[len(META_PREFIX) :].split("+")
    return [acting_role]


def default_read_grant(acting_role: str) -> list[str]:
    """The grant list a registration writes for acting_role: that role (or its members) and the
    org's default read roles."""
    return sorted({*acting_members(acting_role), *default_read_roles()})


def with_read_grant(table: Any, acting_role: str) -> Any:
    """``table`` (a Table model being registered) with each column registered with no grant named
    granted the registrant's role and the org's default read roles; a column whose registration
    names a grant list keeps exactly that list (REQ-2154, amended 2026-11-10), as a metric, a
    command and an MCP tool do."""
    grant = default_read_grant(acting_role)
    return table.model_copy(
        update={
            "columns": [
                c.model_copy(update={"visible_to": list(c.visible_to) if c.visible_to else grant})
                for c in table.columns
            ]
        }
    )
