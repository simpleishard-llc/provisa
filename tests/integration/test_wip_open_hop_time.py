# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""WIP measurement, removed before this branch is done: how long an open hop takes org_admin over
HTTP in a graph session, alone, under UNION ALL and under UNION."""

# Requirements: REQ-2168

import os
import time

import httpx
import pytest

from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]


def test_times():
    boot = WorkerBoot(
        1,
        pg_host=os.environ.get("PG_HOST", "localhost"),
        pg_port=int(os.environ.get("PG_PORT", "5432")),
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    hop, wide = "MATCH (a:A)-[r:R]->(b:C) RETURN a, r, b", "MATCH (a)-[r]->(b) RETURN a, r, b"
    said = []
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        for query in (
            "CREATE (:A {x: 1})-[:R {w: 2, k: 'p'}]->(:C {x: 2}), (:A:B {x: 7})",
            wide,
            f"{hop} UNION ALL {wide}",
            f"{hop} UNION {wide}",
            wide,
        ):
            began = time.monotonic()
            answer = httpx.post(
                f"http://127.0.0.1:{boot.ports['http']}/data/cypher",
                json={"query": query},
                headers={"X-Provisa-Role": "org_admin"},
                timeout=120,
            )
            said.append((query, answer.status_code, round(time.monotonic() - began, 1)))
    finally:
        boot.cleanup()
    assert not said, said
