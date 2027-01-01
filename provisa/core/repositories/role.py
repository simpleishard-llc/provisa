# Copyright (c) 2026 Kenneth Stott
# Canary: 9de76f14-e675-473d-9e5b-d3c74e7168d5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Role repository — CRUD for roles, via SQLAlchemy Core (dialect-portable)."""

# Requirements: REQ-042, REQ-059, REQ-060, REQ-215

from provisa.core import model_change, model_uri
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete as _delete, insert as _insert, select, update as _update

from provisa.core.models import Role
from provisa.core.repositories.consequences import Change, admit_delete, assess
from provisa.core.repositories.integrity import Dependent, ObjectRef, remove_parts
from provisa.core.schema_org import roles

if TYPE_CHECKING:
    from provisa.core.database import Connection


#: REQ-1919: the stored settings the admin's role form does not carry; an edit through the form
#: keeps each as the store holds it.
KEPT_ON_FORM_EDIT: tuple[str, ...] = ("max_rows", "relationship_guard")


class ReservedRoleRedefined(Exception):
    """REQ-2155 (and REQ-1349/REQ-1297 before it): a config file (or the admin surface) tried to
    define a standard role. Standard roles are Provisa's (``provisa.core.db.STANDARD_ROLES``), never a
    config file's -- a config that overrode org_admin once silently stripped an administrator of
    rights. The write is refused by name rather than dropped silently, so a config that declares
    one fails to load instead of loading with the declaration quietly ignored."""

    code = "config.reserved_role_redefined"

    def __init__(self, role_id: str) -> None:
        self.role_id = role_id
        super().__init__(
            f"Role {role_id!r} is a standard role and cannot be defined by a config file or the "
            "admin surface; declare a role of your own that inherits from it."
        )


class RoleDeleteRefused(Exception):
    """A role that may not be deleted, and why. ``reason`` is ``"system"`` (a role the
    deployment defines) or ``"dependents"`` (other objects refer to it; ``dependents`` lists
    them: whoever holds it, the roles that inherit from it, every grant that names it)."""

    def __init__(
        self, role_id: str, reason: str, dependents: "list[Dependent] | None" = None
    ) -> None:
        self.role_id = role_id
        self.reason = reason
        self.dependents = dependents or []
        # What a refusal says before naming its dependents (REQ-2152: the API layer names only
        # those its caller may read).
        self.lead = f"Role {role_id!r} is still referred to by"
        if reason == "dependents":
            named = ", ".join(f"{d.ref.kind} {d.ref.id}" for d in self.dependents)
            message = f"Role {role_id!r} is still referred to by: {named}"
        else:
            message = f"Role {role_id!r} is a system role and cannot be deleted"
        super().__init__(message)


async def upsert(  # REQ-042, REQ-059, REQ-060, REQ-1174, REQ-1919
    conn: "Connection", role: Role, *, org_id: str | None
) -> None:
    """Create the role, or replace its definition.

    ``org_id`` is the org an administrator created it in (tenancy); it is recorded at
    creation and never changed, and is None for a role no administrator of an org created.
    """
    model_change.name("upsert", model_change.uri(model_uri.role_uri, role.id))  # REQ-1524
    from provisa.core.db import STANDARD_ROLES

    if role.id in STANDARD_ROLES:
        # REQ-2155: a standard role's definition is Provisa's, asserted on every init_schema
        # (db.assert_standard_roles); an organisation extends one with a child role. REQ-1349: the
        # shipped install config once redefined org_admin without org_settings/observability, and
        # the config load overwrote the seed's rights wholesale. Refused LOUDLY, by name: returning
        # silently would load a config as if a declaration it carries had been honoured.
        raise ReservedRoleRedefined(role.id)
    await require_residency_grant_saved(conn, role.id, role.capabilities, role.residency_values)
    stored = await get(conn, role.id)
    await conn.upsert(
        roles,
        {
            "id": role.id,
            "description": role.description,  # REQ-2080
            "capabilities": role.capabilities,  # JSON column — list passes through
            "domain_access": role.domain_access,
            "residency_values": role.residency_values,  # REQ-1921
            "session_vars": role.session_vars,  # REQ-1682
            # REQ-1174: per-role rate + query-complexity limits; None = unlimited (column NULL).
            "rate_limit": role.rate_limit.model_dump() if role.rate_limit is not None else None,
            "parents": role.parents,  # REQ-2155
            "max_rows": role.max_rows,  # REQ-005, REQ-1919
            "relationship_guard": role.relationship_guard,  # REQ-1919
            "inactivity_days": role.inactivity_days,  # auth.role_grants
            "default_entitlements": _default_entitlements(role, stored),  # REQ-2219
            "org_id": org_id,
        },
        index_elements=["id"],
        update_columns=[
            "description",
            "capabilities",
            "domain_access",
            "residency_values",
            "session_vars",
            "rate_limit",
            "parents",
            "max_rows",
            "relationship_guard",
            "inactivity_days",
            "default_entitlements",
        ],
    )


async def create(conn: "Connection", row: dict[str, Any]) -> None:  # REQ-042, REQ-1919
    """Create role ``row["id"]`` from the admin's role form: ``row`` is already checked (its
    parents, its definition, the reach it hands out) and the id is free."""
    model_change.name("create", model_change.uri(model_uri.role_uri, row["id"]))  # REQ-1524
    await conn.execute_core(_insert(roles).values(**row))


async def update_definition(
    conn: "Connection", role_id: str, values: dict[str, Any]
) -> None:  # REQ-042, REQ-1919
    """Set the admin role form's ``values`` on role ``role_id``; what the form does not carry
    (:data:`KEPT_ON_FORM_EDIT`) is kept as stored."""
    model_change.name("update", model_change.uri(model_uri.role_uri, role_id))  # REQ-1524
    await conn.execute_core(_update(roles).where(roles.c.id == role_id).values(**values))


async def list_default_entitlements(conn: "Connection") -> list[tuple[str, dict | None]]:
    """Each role's id with the lists it gives whoever holds it with no list of their own
    (REQ-2219)."""
    rows = await conn.execute_core(select(roles.c.id, roles.c.default_entitlements))
    return [(role_id, defaults) for role_id, defaults in rows.fetchall()]


async def set_default_entitlements(
    conn: "Connection", role_id: str, defaults: dict[str, list[str]]
) -> None:  # REQ-2219, REQ-2465, REQ-1919
    """Set the lists role ``role_id`` gives whoever holds it with no list of their own. The save
    passes the consequences gate (REQ-1969) as every save of a role does; it neither deletes the
    role nor drops a column."""
    assessment = await assess(conn, Change(ObjectRef("role", role_id)))
    if not assessment.passes(None):
        raise RuntimeError(
            f"role {role_id}: the consequences gate did not pass setting its default lists "
            f"({assessment.verdict.value})"
        )
    model_change.name("update", model_change.uri(model_uri.role_uri, role_id))  # REQ-1524
    await conn.execute_core(
        _update(roles).where(roles.c.id == role_id).values(default_entitlements=defaults)
    )


def _default_entitlements(role: Role, stored: dict | None) -> dict[str, list[str]]:
    """What a holder of ``role`` gets with no list (REQ-2219). Stated by the save, that; left out,
    a role's domains setting writes them, each kind scoped to those domains, and a save that
    did not change the domains keeps what is stored, so a narrowing survives."""
    if role.default_entitlements is not None:
        return role.default_entitlements
    if stored is not None and stored.get("default_entitlements") is not None:
        if stored["domain_access"] == role.domain_access:
            return stored["default_entitlements"]
    return {"domains": list(role.domain_access)}


async def require_residency_grant_saved(
    conn: "Connection", role_id: str, capabilities: list[str], values: list[str]
) -> None:
    """The save refuses what the load refuses (REQ-1921, ``regions.require_residency_grant``):
    data_residency only where the platform declares regions, naming only the org's regions and
    "no region"."""
    from provisa.core import process_region
    from provisa.core.regions import DEFAULT_REGION, require_residency_grant
    from provisa.core.repositories.region import list_regions

    selected = (
        None
        if process_region.region() == DEFAULT_REGION
        else [r.id for r in await list_regions(conn)]
    )
    require_residency_grant(role_id, capabilities, values, selected)


async def get(conn: "Connection", role_id: str) -> dict | None:  # REQ-042, REQ-215
    result = await conn.execute_core(select(roles).where(roles.c.id == role_id))
    row = result.fetchone()
    return dict(row._mapping) if row is not None else None


async def list_all(conn: "Connection") -> list[dict]:  # REQ-042, REQ-059
    result = await conn.execute_core(select(roles).order_by(roles.c.id))
    return [dict(r._mapping) for r in result.fetchall()]


async def delete(conn: "Connection", role_id: str) -> bool:  # REQ-042, REQ-1677, REQ-1918
    """Delete one role: THE delete, for every surface. False when there is no such role.

    Refused (:class:`RoleDeleteRefused`) for a role the deployment seeds
    (``provisa.core.db.SEEDED_ROLE_IDS``) and while anything depends on it (REQ-1918): a user
    who holds it, a role that inherits from it, a grant or ownership that names it. Its row
    filters go with it. One transaction; no database cascade is relied on.
    """
    model_change.name("delete", model_change.uri(model_uri.role_uri, role_id))  # REQ-1524
    ref = ObjectRef("role", role_id)
    async with conn.transaction():
        row = await get(conn, role_id)
        if row is None:
            return False
        from provisa.core.db import SEEDED_ROLE_IDS

        if role_id in SEEDED_ROLE_IDS:
            raise RoleDeleteRefused(role_id, "system")
        await admit_delete(
            conn, ref, lambda blocking: RoleDeleteRefused(role_id, "dependents", blocking)
        )
        await discard(conn, role_id)
    return True


async def discard(conn: "Connection", role_id: str) -> None:
    """Remove a role's parts and its row WITHOUT asking the guard: for a caller that has
    already established it may go."""
    await remove_parts(conn, ObjectRef("role", role_id))
    await conn.execute_core(_delete(roles).where(roles.c.id == role_id))
