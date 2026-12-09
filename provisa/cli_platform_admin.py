# Copyright (c) 2026 Kenneth Stott
# Canary: 2bc0b4ed-2bbc-4f85-af7e-d1954916e36b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``provisa platform-admin grant <user>``: the host-side recovery of REQ-1299.

When the deployment's only platform_admin is unreachable, nobody can grant the role through the
product, because granting it requires holding it. Recovery runs at the infrastructure boundary
that already exists: an operator with access to the host runs this command, which connects to the
control plane the deployment's config names (its ``control_plane`` section, or
``PLATFORM_DATABASE_URL`` / ``TENANT_DATABASE_URL``) and makes the named user a member of the root
org holding platform_admin there. No API, no token: holding the host is the credential.
"""

# Requirements: REQ-1299, REQ-2291

from __future__ import annotations

import argparse
import asyncio
import json
import os


def _config_path(args: argparse.Namespace) -> str:
    """The config the deployment runs on: ``--config``, else ``$PROVISA_CONFIG``, else the
    install's own ``provisa.yaml`` (the rule ``provisa run`` follows, REQ-528)."""
    from provisa.cli import _install_config_path

    return args.config or os.environ.get("PROVISA_CONFIG") or str(_install_config_path())


async def grant_on_host(config_path: str, user_id: str) -> str:
    """Grant ``user_id`` platform_admin directly in the control plane ``config_path`` names.
    Returns the root org's id."""
    from provisa.core.config_loader import load_control_plane
    from provisa.core.control_plane import bring_up_platform
    from provisa.core.database import Database, create_engine_from_url
    from provisa.core.environments import PROD, org_schema
    from provisa.core.model_change import ModelPlane
    from provisa.core.platform_admins import grant_platform_admin
    from provisa.core.request_context import reset_current_org, set_current_org

    cp = load_control_plane(config_path)
    org_id = cp.resolved_org_id()
    platform_engine = create_engine_from_url(cp.resolved_platform_url(), pool_size=1)
    tenant_engine = create_engine_from_url(cp.resolved_tenant_url(), pool_size=1)
    try:
        # The deployment is already initialised: this only connects to its registry.
        admin_db = await bring_up_platform(platform_engine, org_id=org_id, initialise=False)
        root_db = Database(
            tenant_engine,
            name="org-model",
            search_path=org_schema(org_id, PROD),
            model=ModelPlane(org_id, PROD),
            holds="model",
        )
        token = set_current_org(org_id)
        try:
            await grant_platform_admin(admin_db, root_db, user_id, org_id)
        finally:
            reset_current_org(token)
    finally:
        platform_engine.dispose()
        tenant_engine.dispose()
    return org_id


def _cmd_grant(args: argparse.Namespace) -> int:
    org_id = asyncio.run(grant_on_host(_config_path(args), args.user_id))
    if getattr(args, "json", False):
        print(json.dumps({"user_id": args.user_id, "org_id": org_id, "role_id": "platform_admin"}))
    else:
        print(f"{args.user_id} now holds platform_admin in the root org {org_id!r}.")
    return 0


def register(sub) -> None:
    parser = sub.add_parser(
        "platform-admin", help="Recover the deployment's administration from the host"
    )
    actions = parser.add_subparsers(dest="platform_admin_command", required=True)
    grant = actions.add_parser(
        "grant",
        help="Grant platform_admin to a named user, directly in the control plane (run on the host)",
    )
    grant.add_argument("user_id", help="The user id to make a platform administrator")
    grant.add_argument(
        "--config",
        default=None,
        help="The deployment's config file, naming its control plane "
        "(default: $PROVISA_CONFIG, else the install's provisa.yaml)",
    )
    grant.set_defaults(func=_cmd_grant)
