# Copyright (c) 2026 Kenneth Stott
# Canary: f5ab0dc8-cc57-43fb-a645-f531de1387a2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Trino catalog carries what its source's rows were when it was made (REQ-1914).

The catalog is every worker's and its properties cannot be read back, so the control plane records
the ``model`` stamp the rows it was made from are no older than, and the mark of their connection.
Each process here is a backend of its own over one coordinator, which a stand-in plays: it keeps
the catalogs and the statements it was sent. The control plane is a real one."""

# Requirements: REQ-1914

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.core.models import Source, SourceType


class _Coordinator:
    """The catalogs a Trino coordinator holds, and each statement that made or dropped one."""

    def __init__(self) -> None:
        self.catalogs: dict[str, str] = {}
        self.made: list[str] = []

    def cursor(self) -> "_Cursor":
        return _Cursor(self)


class _Cursor:
    def __init__(self, coordinator: _Coordinator) -> None:
        self._at = coordinator
        self._rows: list[tuple] = []

    def execute(self, sql: str) -> None:
        words = sql.split()
        if sql == "SHOW CATALOGS":
            self._rows = [(name,) for name in self._at.catalogs]
        elif words[:2] == ["DROP", "CATALOG"]:
            self._at.catalogs.pop(words[-1], None)
            self._at.made.append(f"drop {words[-1]}")
        elif words[:2] == ["CREATE", "CATALOG"]:
            # The database the catalog reads: a test host may be named otherwise where it runs.
            place = sql.split("jdbc:postgresql://", 1)[1].split("/", 1)[1].split("?", 1)[0]
            self._at.catalogs[words[2]] = place
            self._at.made.append(f"create {words[2]} at {place}")
        else:
            raise AssertionError(f"not a statement this coordinator takes: {sql}")

    def fetchall(self) -> list[tuple]:
        rows, self._rows = self._rows, []
        return rows


class _Worker(SimpleNamespace):
    """A process's state: its runtime reads the environment's control plane."""

    def _active_runtime(self) -> Any:
        return self.runtime


def _process(db: Any, coordinator: _Coordinator):
    """A process starting on the coordinator: its own backend and runtime, nothing remembered."""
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
    return Source(
        id="shop", type=SourceType.postgresql, host="h", port=5432, database=database, username="u"
    )


@pytest.fixture
def plane(control_plane) -> Any:
    return control_plane.org()


def test_a_slower_worker_never_points_the_catalog_back(plane):
    """The source moved from lyon to riga at stamp 7. The worker that saved it made the catalog;
    one still holding the rows of stamp 5 makes it after: riga stands."""
    coordinator = _Coordinator()
    saver, saving = _process(plane, coordinator)
    slower, behind = _process(plane, coordinator)
    saver.register_source(saving, _shop("riga"), "pw", "shop", made_at=7)
    slower.register_source(behind, _shop("lyon"), "pw", "shop", made_at=5)
    assert coordinator.catalogs == {"shop": "riga"}
    assert coordinator.made == ["drop shop", "create shop at riga"]


def test_a_worker_that_meets_a_catalog_made_before_the_change_makes_it_again(plane):
    """The worker that saved the move to riga died before it made the catalog: another makes it
    from the rows it reads, whoever made the one standing."""
    coordinator = _Coordinator()
    first, booted = _process(plane, coordinator)
    first.register_source(booted, _shop("lyon"), "pw", "shop", made_at=5)
    other, reading = _process(plane, coordinator)
    other.register_source(reading, _shop("riga"), "pw", "shop", made_at=7)
    assert coordinator.catalogs == {"shop": "riga"}


def test_a_catalog_of_the_same_connection_is_not_made_again(plane):
    """Each worker that takes the change up asks: the second finds it made, and no read of the
    catalog between them is cut off."""
    coordinator = _Coordinator()
    one, first = _process(plane, coordinator)
    two, second = _process(plane, coordinator)
    one.register_source(first, _shop("riga"), "pw", "shop", made_at=7)
    two.register_source(second, _shop("riga"), "pw", "shop", made_at=8)
    assert coordinator.made == ["drop shop", "create shop at riga"]


def test_another_credential_behind_the_same_reference_makes_it_again(plane, monkeypatch):
    coordinator = _Coordinator()
    backend, worker = _process(plane, coordinator)
    shop = _shop("riga").model_copy(update={"password": "${env:SHOP_PASSWORD}"})
    monkeypatch.setenv("SHOP_PASSWORD", "old")
    backend.register_source(worker, shop, "old", "shop", made_at=7)
    monkeypatch.setenv("SHOP_PASSWORD", "rotated")
    backend.register_source(worker, shop, "rotated", "shop", made_at=7)
    assert coordinator.made.count("create shop at riga") == 2


def test_a_catalog_the_coordinator_lost_is_made_again(plane):
    """A coordinator started anew holds no catalog its record says was made."""
    coordinator = _Coordinator()
    backend, worker = _process(plane, coordinator)
    backend.register_source(worker, _shop("riga"), "pw", "shop", made_at=7)
    coordinator.catalogs.clear()
    backend.register_source(worker, _shop("riga"), "pw", "shop", made_at=7)
    assert coordinator.catalogs == {"shop": "riga"}


def test_a_dropped_catalog_leaves_no_record(plane):
    coordinator = _Coordinator()
    backend, worker = _process(plane, coordinator)
    backend.register_source(worker, _shop("riga"), "pw", "shop", made_at=7)
    backend.drop_source(worker, "shop", "shop")
    backend.register_source(worker, _shop("riga"), "pw", "shop", made_at=7)
    assert coordinator.catalogs == {"shop": "riga"}
    assert coordinator.made[-1] == "create shop at riga"
