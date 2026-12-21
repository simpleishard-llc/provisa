# Copyright (c) 2026 Kenneth Stott
# Canary: d3cdfb05-e61a-4e14-8959-eadd0478cfb0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An edited source's pool is reopened from the stored source, as a restart opens it (REQ-053).

updateSource reopened the pool with its own list of arguments, which left out use_pgbouncer and
pgbouncer_port: an edited PgBouncer source dialled PostgreSQL directly until its pool was next
rebuilt. The edit now opens the pool through the one call the boot makes, so every connection
field of the stored Source reaches it."""

# Requirements: REQ-053, REQ-1882

from __future__ import annotations

import contextlib
import inspect
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock, patch

import pytest
from sqlalchemy import update

from provisa.api.admin.types import SourceInput
from provisa.core.schema_org import sources
from provisa.executor.pool import SourcePool
from tests.unit.test_landing_ttl_admin import _db, _mutation

#: Every connection setting the form does not carry, at a value no default has.
_STORED = {"use_pgbouncer": True, "pgbouncer_port": 6433, "pool_min": 2, "pool_max": 7}


class _Pools:
    def __init__(self) -> None:
        self.added: list[dict] = []

    async def remove(self, source_id: str) -> None:
        return None

    async def add(self, **kwargs) -> None:
        self.added.append(kwargs)


@contextlib.asynccontextmanager
async def _bound():
    yield


async def _edited(control_plane) -> tuple[list[dict], dict]:
    """Edit source ``s`` (a PgBouncer source) through the form; the pool calls made, and its row."""
    import provisa.api.app as app_mod
    from provisa.core.repositories import source as source_repo

    pools = _Pools()
    async with _db(control_plane, source_type="postgresql", source_ttl=60) as db:
        async with db.acquire() as conn:
            await conn.execute_core(update(sources).where(sources.c.id == "s").values(**_STORED))
        m, p = _mutation(db)
        with (
            p,
            patch("provisa.api.admin.capabilities.require_capability", return_value=None),
            patch("provisa.core.secrets_store.bound_to_request_org", _bound),
            patch.object(type(app_mod.state), "source_pools", PropertyMock(return_value=pools)),
        ):
            result = await m.update_source(
                MagicMock(),
                SourceInput(
                    id="s",
                    type="postgresql",
                    host="h2",
                    port=5433,
                    database="d2",
                    username="u2",
                    password="pw",
                    change_signal="ttl",
                    cache_ttl=60,
                ),
            )
        assert result.success is True, result.message
        async with db.acquire() as conn:
            row = await source_repo.get(conn, "s")
    assert row is not None
    return pools.added, dict(row)


@pytest.mark.asyncio
async def test_an_edited_pgbouncer_source_still_dials_pgbouncer(control_plane):
    added, _row = await _edited(control_plane)
    assert len(added) == 1
    assert added[0]["use_pgbouncer"] is True
    assert added[0]["pgbouncer_port"] == 6433
    assert (added[0]["min_size"], added[0]["max_size"]) == (2, 7)


@pytest.mark.asyncio
async def test_every_connection_field_reaches_the_reopened_pool(control_plane):
    """The edit passes every argument SourcePool.add takes, with the values a restart passes for
    the same stored source."""
    from provisa.api.app_loaders import open_source_pool
    from provisa.core.repositories.source import source_from_row

    added, row = await _edited(control_plane)
    params = set(inspect.signature(SourcePool.add).parameters) - {"self"}
    assert set(added[0]) == params

    restarted = _Pools()
    fake_state = SimpleNamespace(source_pools=restarted, source_dsns={})
    with patch("provisa.core.secrets_store.bound_to_request_org", _bound):
        await open_source_pool(fake_state, source_from_row(row), made_at=added[0]["made_at"])
    assert restarted.added == added
