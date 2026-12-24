# Copyright (c) 2026 Kenneth Stott
# Canary: 5fbfd273-6e4a-4073-b508-e4a56dea570b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A write on one worker is seen by the next read on the other, whose rows of the table are held
hot (REQ-231): two real worker processes, on a deployment with a shared Redis and on one without.

The table is changed at its source outside Provisa first: a worker that then still answers the old
rows is answering from memory, so what it answers after the write is not its source read each time.
"""

# Requirements: REQ-231, REQ-236

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
import sqlalchemy as sa

from provisa.core.port_lease import lease_ports
from tests.embedded_redis import start_local_redis
from tests.helpers import config_write_grants
from tests.integration.cross_worker_evidence import Worker, one_connection_per_worker
from tests.integration.worker_boot_harness import WorkerBoot, _config

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_READ = "{ s__orders { id region } }"
_HOT_WITHIN_S = 30.0
_STORES = ["shared-redis", "no-redis"]
_INTERVAL_S = 10


@contextmanager
def _booted(store: str, **config) -> Iterator[WorkerBoot]:
    """Two workers with ``orders`` writable, on one Redis they share or on none."""
    redis = None
    env = {}
    if store == "shared-redis":
        redis = start_local_redis(lease_ports(1)[0])
        env = {"PROVISA_REDIS_EMBEDDED": "0", "REDIS_URL": redis.url()}
    orders = _config(_PG_HOST, _PG_PORT, "unused")["tables"][0]
    orders["columns"][0]["is_primary_key"] = True
    orders["write_grants"] = config_write_grants(["org_admin"], ["id", "region"])
    boot = WorkerBoot(
        2, pg_host=_PG_HOST, pg_port=_PG_PORT, env=env, extra_config={"tables": [orders], **config}
    )
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()
        if redis is not None:
            redis.stop()


@contextmanager
def _each_worker(boot: WorkerBoot) -> Iterator[list[Worker]]:
    pinned = one_connection_per_worker(boot.ports["http"], 2)
    assert len(pinned) == 2
    try:
        yield pinned
    finally:
        for worker in pinned:
            worker.conn.close()


def _regions(worker: Worker) -> dict[int, str]:
    body = worker.data(_READ, role="org_admin")
    assert "errors" not in body and "data" in body, body
    return {row["id"]: row["region"] for row in body["data"]["s__orders"]}


def _until_hot(worker: Worker) -> None:
    """Read the table on ``worker`` until it holds it hot."""
    deadline = time.monotonic() + _HOT_WITHIN_S
    while time.monotonic() < deadline:
        _regions(worker)
        listed = worker.admin("{ hotTables { tableName kind } }")["data"]["hotTables"]
        if {"tableName": "orders", "kind": "hot"} in listed:
            return
        time.sleep(0.2)
    raise AssertionError(f"orders is not hot on {worker.boot_id} in {_HOT_WITHIN_S}s: {listed}")


def _write(worker: Worker, region: str) -> None:
    resp, body = worker._post(
        "/data/sql",
        {"sql": f"UPDATE sales.orders SET region = '{region}' WHERE id = 1"},
        {"x-provisa-role": "org_admin"},
    )
    assert resp.status == 200, body


def _at_the_source(launch: WorkerBoot, region: str) -> None:
    engine = sa.create_engine(launch.url)
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE public.orders SET region = :r WHERE id = 1"), {"r": region})
    engine.dispose()


@pytest.mark.parametrize("store", _STORES)
def test_the_next_read_on_every_worker_sees_a_write_made_on_one(store):
    with _booted(store) as boot, _each_worker(boot) as workers:
        # Each worker in turn is the one that writes; twice, so rows loaded again after a write are
        # found stale as the first ones were.
        for turn, (writer, reader) in enumerate([workers, workers[::-1]] * 2):
            for worker in workers:
                _until_hot(worker)
            before = _regions(reader)
            _at_the_source(boot, f"outside-{turn}")
            assert _regions(reader) == before, "the reader does not answer from its hot rows"
            _write(writer, f"written-{turn}")
            assert _regions(reader)[1] == f"written-{turn}"
            assert _regions(writer)[1] == f"written-{turn}"


@pytest.mark.parametrize("store", _STORES)
def test_a_change_at_the_source_shows_on_every_worker_after_the_interval(store):
    with (
        _booted(store, hot_tables={"refresh_interval": _INTERVAL_S}) as boot,
        _each_worker(boot) as workers,
    ):
        for worker in workers:
            _until_hot(worker)
        _at_the_source(boot, "outside")
        time.sleep(_INTERVAL_S + 5)  # the interval, and the reload it starts
        assert [_regions(worker)[1] for worker in workers] == ["outside"] * 2
