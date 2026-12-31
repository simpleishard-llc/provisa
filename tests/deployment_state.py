# Copyright (c) 2026 Kenneth Stott
# Canary: e1c94f27-0b6d-4f85-a3d2-7c58e0b9164a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The app state the health report reads, over a test's own control plane (tests/pg_control_plane.py)."""

from __future__ import annotations

from types import SimpleNamespace

from provisa.core.database import Database
from provisa.core.environments import org_schema
from provisa.core.request_context import current_org
from tests.pg_control_plane import ORG


class DeploymentState:
    """What the report reads of the app's state, over the engines given: the tenant plane's (the
    model, and the state store unless ``state_engine`` keeps it) and the platform plane's."""

    org_id = ORG
    multitenancy = False

    def __init__(self, tenant_engine, platform_engine, state_engine=None):
        schema = org_schema(ORG)
        self.tenant_engine, self.platform_engine = tenant_engine, platform_engine
        self.model_db = Database(tenant_engine, "org-model", search_path=schema, holds="model")
        self.tenant_db = Database(
            state_engine or tenant_engine, "org-state", search_path=schema, holds="state"
        )
        self.platform_model_db = self.model_db
        self.admin_db = Database(platform_engine, "platform", holds="platform_admin")
        self.platform_state_db = Database(platform_engine, "state", holds="platform_state")
        self.runtime = SimpleNamespace(
            model_db=self.model_db,
            tenant_db=self.tenant_db,
            model_stamp=3,
            settings_stamp=4,
            replica_stamp=5,
        )

    def _active_runtime(self):
        # The probe asks for no org: what it reads is the deployment's own, bound by name.
        assert current_org.get(None) == ORG
        return self.runtime
