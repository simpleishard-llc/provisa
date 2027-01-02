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

The table is held for the reads the engine runs (REQ-236), so it is read joined to a table of another
source, over HTTP SQL and Cypher: a GraphQL read the engine runs is kept compiled and is of the
sources' current rows (REQ-2404). It is changed at its source outside Provisa first: a worker that then still answers the old
rows is answering from memory, so what it answers after the write is not its source read each time.
"""

# Requirements: REQ-231, REQ-236, REQ-2404

from __future__ import annotations

import os
import sqlite3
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
_CYPHER = "MATCH (o:Orders)-[]->(l:Labels) RETURN o.id AS id, o.region AS region, l.name AS name"
_JOINED = "{ s__orders { id region label { name } } }"
_DIRECT = "{ s__orders { id region } }"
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
    labels = {
        "source_id": "labels-db",
        "domain_id": "sales",
        "schema": "labels",
        "table": "labels",
        "columns": [
            {
                "name": "id",
                "data_type": "integer",
                "visible_to": ["org_admin"],
                "is_primary_key": True,
            },
            {"name": "name", "data_type": "varchar", "visible_to": ["org_admin"]},
        ],
    }
    boot = WorkerBoot(
        2,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        env=env,
        extra_config={
            "tables": [orders, labels],
            "relationships": [
                {
                    "id": "orders-labels",
                    "source_table_id": "orders",
                    "target_table_id": "labels",
                    "source_column": "id",
                    "target_column": "id",
                    "cardinality": "many-to-one",
                    "graphql_alias": "label",
                }
            ],
            **config,
        },
    )
    path = os.path.join(boot.data_dir, "labels.db")
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE labels (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO labels VALUES (1, 'one'), (2, 'two')")
    conn.close()
    boot._extra_config["sources"] = [
        *_config(_PG_HOST, _PG_PORT, boot.database)["sources"],
        {"id": "labels-db", "type": "sqlite", "path": path},
    ]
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
    resp, body = worker._post(
        "/data/cypher", {"query": _CYPHER, "variables": {}}, {"x-provisa-role": "org_admin"}
    )
    assert resp.status == 200, body
    return {row["id"]: row["region"] for row in body["rows"]}


def _regions_by_graphql(worker: Worker, query: str) -> dict[int, str]:
    body = worker.data(query, role="org_admin")
    assert "errors" not in body and "data" in body, body
    return {row["id"]: row["region"] for row in body["data"]["s__orders"]}


def _regions_by_sql(worker: Worker) -> dict[int, str]:
    resp, body = worker._post(
        "/data/sql",
        {
            "sql": "SELECT o.id, o.region, l.name FROM sales.orders o "
            "JOIN sales.labels l ON l.id = o.id"
        },
        {"x-provisa-role": "org_admin"},
    )
    assert resp.status == 200, body
    return {row["id"]: row["region"] for row in body["data"]["sql"]}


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


def _both(workers: list[Worker]) -> list[tuple[Worker, Worker]]:
    one, other = workers
    return [(one, other), (other, one)]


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
        # Each worker in turn is the one that writes, and is read in each language: the first read
        # after a write is the one that finds the rows stale.
        turns = [(w, r, read) for read in (_regions, _regions_by_sql) for w, r in _both(workers)]
        for turn, (writer, reader, read) in enumerate(turns):
            for worker in workers:
                _until_hot(worker)
            before = read(reader)
            _at_the_source(boot, f"outside-{turn}")
            assert read(reader) == before, "the reader does not answer from its hot rows"
            _write(writer, f"written-{turn}")
            assert read(reader)[1] == f"written-{turn}"
            assert read(writer)[1] == f"written-{turn}"


@pytest.mark.parametrize("store", _STORES)
def test_a_read_of_the_table_alone_is_of_its_source_while_it_is_held(store):
    """REQ-236: held for the engine's joins, it is read from its source by a statement that goes
    straight there, and by a GraphQL join, whose compiled route the rows held would cost."""
    with _booted(store) as boot, _each_worker(boot) as (worker, _other):
        _until_hot(worker)
        before = _regions(worker)
        _at_the_source(boot, "outside")
        assert _regions(worker) == before, "the join does not answer from the rows held"
        for query in (_DIRECT, _JOINED):
            assert _regions_by_graphql(worker, query)[1] == "outside"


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
