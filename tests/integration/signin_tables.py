# Copyright (c) 2026 Kenneth Stott
# Canary: 701dc909-faeb-4011-b78a-28e9911b5863
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The tenant-plane tables every authenticated request reads or writes in the bound org.

AuthMiddleware._upsert_profile, on each sign-in: reads the caller's role assignments (roles,
user_role_assignments), mirrors the identity (user_directory, REQ-1439) and what the identity
provider said (user_idp_attributes, REQ-1383) and, when assignments come from the token's
claims, the role claims it carried (user_idp_roles, REQ-2219), and mirrors the token's entitlement
lists, attaches grants waiting on its email and records what the person's entitlements come to
(entitlements, entitlement_expiries, entitlement_pending, effective_entitlements, REQ-2219), then
rewrites who owns and stewards each object (object_owners, read from data_products, domains and
relationships with the names a model build stored, model_names; REQ-2219), the tables those foreign
keys reach among them (registered_tables, sources, glossary_terms). Account deletion clears the same copies of who the person was in
every org they belong to (REQ-1312), user_idp_roles among them. A test that lays out a partial tenant schema starts from this list, so a table the
sign-in path comes to need is added here once.

A sign-in saves the entitlement lists it read at the plane's ``build`` stamp (REQ-1914,
``governed_model.save_idp_lists``), so the plane holds ``config_stamp`` and its rows:
:func:`stamp_plane` puts them there as a laid-out org schema has them (``config_stamp.install``).
The triggers it creates also keep each object's version in ``object_versions`` (REQ-2307).
"""

from __future__ import annotations

from sqlalchemy import text

from provisa.core import config_stamp as stamps
from provisa.core.schema_org import (
    config_stamp,
    data_products,
    domains,
    effective_entitlements,
    entitlement_expiries,
    entitlement_pending,
    entitlements,
    glossary_terms,
    model_names,
    object_owners,
    object_versions,
    registered_tables,
    relationships,
    roles,
    sources,
    user_directory,
    user_idp_attributes,
    user_idp_roles,
    user_role_assignments,
)

SIGN_IN_TABLES = [
    # What a sign-in's save reads its stamp from, and what the stamp's triggers write.
    config_stamp,
    object_versions,
    roles,
    user_role_assignments,
    user_directory,
    user_idp_attributes,
    user_idp_roles,
    entitlements,
    entitlement_expiries,
    entitlement_pending,
    effective_entitlements,
    # write_object_owners (effective_store.write_person) and the tables their keys reach.
    sources,
    domains,
    glossary_terms,
    data_products,
    registered_tables,
    relationships,
    model_names,
    object_owners,
]


def stamp_plane(conn) -> None:
    """Seed the stamp rows of the tenant plane on ``conn``'s search path and create the triggers
    that advance them, on the tables of ``config_stamp.TENANT_TABLES`` the plane holds: what
    ``db`` lays out for an org schema (``config_stamp.install``), over a plane a test laid out in
    part. ``config_stamp`` and the tables are created first."""
    held = {
        row[0]
        for row in conn.execute(
            text("SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = current_schema()")
        )
    }
    stamps.install(
        conn,
        {table: kind for table, kind in stamps.TENANT_TABLES.items() if table in held},
        advanced=stamps.TENANT_ADVANCED,
    )
