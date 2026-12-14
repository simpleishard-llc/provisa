# Copyright (c) 2026 Kenneth Stott
# Canary: 1f0c7a52-6d3b-4e98-b1a4-7c25e90d8f36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2399: the first reads that opt into the response cache arrive together, on 64 connections
kept alive, before any answer of theirs is kept. Each of them that misses keeps its own answer in
the place of the last one's, and every request is answered whole on the connection it came on."""

# Requirements: REQ-2399, REQ-2404

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor

from tests.served_redis import ServedRedis
from tests.unit.test_http_graphql_adapter import (
    _TRIPS_COLUMNS,
    _connect,
    _launched,
    _send,
    postgres,  # noqa: F401 -- a fixture
)

_CONNECTIONS = 64
_REQUESTS_EACH = 12
_QUERY = (
    f"query($n: Int!) @cached {{ trips(order_by: {{id: asc}}, limit: $n) "
    f"{{ {' '.join(_TRIPS_COLUMNS)} }} }}"
)


def test_the_first_burst_of_cached_reads_is_answered_on_its_connections(postgres):  # noqa: F811
    store = ServedRedis()
    env = {"PROVISA_REDIS_EMBEDDED": "0", "REDIS_URL": store.url()}
    try:
        with _launched(postgres, "provisa_cached_burst", env=env) as boot:
            together = threading.Barrier(_CONNECTIONS)

            def client(number: int) -> list[str]:
                wrong = []
                sock = _connect(boot)
                together.wait()
                for at in range(_REQUESTS_EACH):
                    rows = (number + at) % 3 + 1
                    body = json.dumps({"query": _QUERY, "variables": {"n": rows}}).encode()
                    try:
                        answer = _send(
                            sock, "POST", "/data/graphql", body, {"X-Provisa-Role": "analyst"}
                        )
                    except (AssertionError, OSError) as exc:
                        wrong.append(f"request {at}: {type(exc).__name__}: {str(exc)[:200]}")
                        sock.close()
                        sock = _connect(boot)
                        continue
                    ids = [row["id"] for row in json.loads(answer.body)["data"]["trips"]]
                    if answer.status != 200 or ids != list(range(1, rows + 1)):
                        wrong.append(f"request {at}: {answer}")
                sock.close()
                return wrong

            with ThreadPoolExecutor(_CONNECTIONS) as clients:
                wrong = [w for each in clients.map(client, range(_CONNECTIONS)) for w in each]
    finally:
        store.stop()
    assert wrong == [], f"{len(wrong)} of {_CONNECTIONS * _REQUESTS_EACH} requests"
