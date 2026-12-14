# Copyright (c) 2026 Kenneth Stott
# Canary: 97991021-7f9d-424b-932b-9e110f5980ef
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A source pointed at another database through one worker, where the workers share one engine
(REQ-1914, REQ-2404): each worker reads it there once it serves the model read with it.

Two workers on a PostgreSQL engine of the test's own. Each reloads a changed model
:data:`_INTERVAL_S` after it is stored, long after it knows that the source changed, so what a
worker answers meanwhile is seen."""

# Requirements: REQ-1914, REQ-2404

from __future__ import annotations

import json
import os
import time

import pytest
import sqlalchemy as sa

from tests import source_login
from tests.embedded_pg import start_local_postgres
from tests.integration.cross_worker_evidence import Worker, one_connection_per_worker
from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_WORKERS = 2
_INTERVAL_S = 12.0
_ORDERS = "/* @provisa route=engine */ SELECT region FROM sales.orders ORDER BY region"


@pytest.fixture(scope="module")
def engine():
    store = start_local_postgres(fdws=True)
    try:
        yield store
    finally:
        store.stop()


@pytest.fixture(scope="module")
def launch(engine):
    """The launch, and the database its source is pointed at: the same tables, other rows."""
    boot = WorkerBoot(
        _WORKERS,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        engine="pg",
        env={
            "PROVISA_CONFIG_RELOAD_INTERVAL": str(_INTERVAL_S),
            "PROVISA_ENGINE_URL": engine.dsn(),
            "PROVISA_MATERIALIZE_URL": engine.dsn(),
        },
    )
    other = WorkerBoot(1, pg_host=_PG_HOST, pg_port=_PG_PORT)
    try:
        boot.create_database()
        other.create_database()
        held = sa.create_engine(other.url, isolation_level="AUTOCOMMIT")
        with held.connect() as conn:
            conn.execute(sa.text("UPDATE public.orders SET region = region || '-2'"))
        held.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot, other.database
    finally:
        boot.cleanup()
        other.cleanup()


def _read(worker: Worker) -> tuple[int, dict | list]:
    response, body = worker._post(
        "/data/sql", {"sql": _ORDERS, "role": "analyst"}, {"x-provisa-role": "analyst"}
    )
    return response.status, body


def _model(worker: Worker) -> dict:
    worker.conn.request("GET", "/health")
    return json.loads(worker.conn.getresponse().read())["config"]["model"]


def test_a_source_pointed_elsewhere_is_read_there_with_the_model_read_with_it(launch):
    boot, elsewhere = launch
    workers = one_connection_per_worker(boot.ports["http"], _WORKERS)
    assert len(workers) == _WORKERS
    author, other = workers
    for worker in workers:
        status, body = _read(worker)
        assert status == 200 and "east" in json.dumps(body), body
        assert "east-2" not in json.dumps(body)

    saved = author.admin(
        'mutation { updateSource(input: {id: "sales-pg", type: "postgresql", '
        f'host: "{_PG_HOST}", port: {_PG_PORT}, database: "{elsewhere}", '
        f'username: "{source_login.USER}", password: "{source_login.password()}"}}) '
        "{ success message } }"
    )
    assert saved["data"]["updateSource"]["success"], saved
    stored = _model(author)["stored"]

    waited = 0
    ends = time.monotonic() + _INTERVAL_S + 60
    while time.monotonic() < ends:
        assert other.schema_version()[0] == other.boot_id, "connection moved to another worker"
        status, body = _read(other)
        answered = json.dumps(body)
        if status == 200:
            # Its model is at least the one stored with the change, and so is what it reads.
            assert _model(other)["loaded"] >= stored, (answered, _model(other), stored)
            assert "east-2" in answered, answered
            break
        assert status == 503, (status, answered)
        assert "source_being_rebuilt" in answered, answered
        waited += 1
        time.sleep(0.25)
    else:
        raise AssertionError(f"not read after {_INTERVAL_S + 60}s: {answered}")
    print(f"\nanswered after {waited} refusals")
    status, body = _read(author)
    assert status == 200 and "east-2" in json.dumps(body), body
    for worker in workers:
        worker.conn.close()
