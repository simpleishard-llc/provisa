# Copyright (c) 2026 Kenneth Stott
# Canary: e8c415a4-bd90-4e70-a4ba-bc4132e78376
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-828, REQ-1524: a schema is laid out through a handle scoped to that schema.

A handle's transactions SET LOCAL its own search_path, overriding the session SET a layout script
issues, so laying out an environment's schema through prod's handle laid it out in prod's.
"""

# Requirements: REQ-828, REQ-1524

from __future__ import annotations

from sqlalchemy import create_engine

from provisa.core.database import Database


def test_laying_out_scopes_the_same_engine_to_the_schema():
    engine = create_engine("sqlite://")
    prod = Database(engine, name="org", search_path="org_a", holds=None)
    layout = prod.laying_out("org_a_env_dev")
    assert layout.search_path == "org_a_env_dev"
    assert layout.engine is engine
    assert prod.search_path == "org_a"


async def test_init_schema_lays_out_through_a_handle_scoped_to_its_schema():
    from unittest.mock import AsyncMock, MagicMock

    from provisa.core.db import init_schema
    from tests.unit.test_org_isolation import _conn_with_advisory_lock

    scoped = MagicMock()
    scoped.engine = None
    scoped.acquire = MagicMock(
        return_value=AsyncMock(
            __aenter__=AsyncMock(return_value=_conn_with_advisory_lock()),
            __aexit__=AsyncMock(return_value=False),
        )
    )
    prod = MagicMock()
    prod.search_path = "org_a"
    prod.laying_out = MagicMock(return_value=scoped)
    await init_schema(prod, "SELECT 1", org_id="a", env="dev")
    prod.laying_out.assert_called_once_with("org_a_env_dev")
    prod.acquire.assert_not_called()
