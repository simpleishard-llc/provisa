# Copyright (c) 2026 Kenneth Stott
# Canary: e63855ba-3185-4f0a-8126-b049c909bdfa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Trino catalog follows the newest saved source rows, whichever worker makes it (REQ-1914).

Two processes share one coordinator and one control plane. Each makes the source's catalog from
the rows it read; the control plane records what the catalog was made from
(``attach_record``). A worker holding older rows leaves the catalog another made from newer ones,
and a worker holding newer rows makes again one made from older ones. Which database the catalog
reads is told by its schemas: the control plane's database holds the org's schema, the
``postgres`` database does not."""

# Requirements: REQ-1914

from __future__ import annotations

import os
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.core.models import Source, SourceType

pytestmark = [pytest.mark.integration, pytest.mark.requires_trino]


class _Worker(SimpleNamespace):
    """A process's state: its runtime reads the environment's control plane."""

    def _active_runtime(self) -> Any:
        return self.runtime


def _process(db: Any, coordinator: Any):
    """A process on the coordinator: its own backend and runtime, nothing remembered."""
    from provisa.api.org_runtime import OrgRuntime
    from provisa.federation.engine import build_trino_engine

    backend = build_trino_engine().backend

    @contextmanager
    def provisioning(_state: Any):
        yield coordinator

    backend._provisioning_conn = provisioning
    runtime = OrgRuntime(org_id="default")
    runtime.model_db = db
    return backend, _Worker(runtime=runtime)


def _shop(database: str) -> Source:
    # The coordinator reaches the session's PostgreSQL on the stack's network.
    return Source(
        id="shop",
        type=SourceType.postgresql,
        host="postgres",
        port=5432,
        database=database,
        username=os.environ["PG_USER"],
        password=os.environ["PG_PASSWORD"],
    )


def _schemas(coordinator: Any, catalog: str) -> set[str]:
    cur = coordinator.cursor()
    cur.execute(f"SHOW SCHEMAS FROM {catalog}")
    return {row[0] for row in cur.fetchall()}


@pytest.fixture
def catalog(control_plane, trino_conn):
    name = f"shop_{os.getpid()}"
    yield name
    cur = trino_conn.cursor()
    cur.execute(f"DROP CATALOG IF EXISTS {name}")
    cur.fetchall()


def test_a_slower_worker_never_points_the_catalog_back(control_plane, trino_conn, catalog):
    from provisa.core.environments import org_schema

    plane = control_plane.org()
    saver, saving = _process(plane, trino_conn)
    slower, behind = _process(plane, trino_conn)
    saver.register_source(saving, _shop(control_plane.name), "", catalog, made_at=7)
    slower.register_source(behind, _shop("postgres"), "", catalog, made_at=5)
    assert org_schema("default") in _schemas(trino_conn, catalog)


def test_a_worker_that_meets_a_catalog_made_before_the_change_makes_it_again(
    control_plane, trino_conn, catalog
):
    from provisa.core.environments import org_schema

    plane = control_plane.org()
    first, booted = _process(plane, trino_conn)
    other, reading = _process(plane, trino_conn)
    first.register_source(booted, _shop("postgres"), "", catalog, made_at=5)
    assert org_schema("default") not in _schemas(trino_conn, catalog)
    other.register_source(reading, _shop(control_plane.name), "", catalog, made_at=7)
    assert org_schema("default") in _schemas(trino_conn, catalog)
