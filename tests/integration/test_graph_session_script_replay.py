# Copyright (c) 2026 Kenneth Stott
# Canary: 88b78e52-625b-4d80-a888-565c2b2ff515
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a graph session's script replays the durations and points a statement was given
inside a list of maps or a map (REQ-2446), on one real server.

A Bolt client gives a duration and a point in ``UNWIND $rows`` and in ``SET n += $map``. The
script written of those statements (GET /data/cypher/session/script) holds them as literals;
the session cleared and the script run again, each value is held as the first run held it, and
as the same values given alone are held: a duration as the duration it was given."""

# Requirements: REQ-2446, REQ-2176

from __future__ import annotations

import os
from typing import Any

import httpx
import pytest

from provisa.cypher.parser import split_cypher_statements
from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ROLE = "org_admin"
_READ = "MATCH (n:{label}) RETURN n.d AS d, n.p AS p"


@pytest.fixture(scope="module")
def server():
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [
                {
                    "source_id": "sales-pg",
                    "domain_id": "sales",
                    "schema": "public",
                    "table": "orders",
                    "columns": [
                        {
                            "name": name,
                            "data_type": data_type,
                            "visible_to": [_ROLE],
                            "is_primary_key": name == "id",
                        }
                        for name, data_type in (("id", "integer"), ("region", "varchar"))
                    ],
                }
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _http(boot, method: str, path: str) -> httpx.Response:
    resp = httpx.request(
        method,
        f"http://127.0.0.1:{boot.ports['http']}{path}",
        headers={"X-Provisa-Role": _ROLE},
        timeout=120.0,
    )
    assert resp.status_code == 200, resp.text
    return resp


def _bolt(boot, statement: str, **params: Any) -> list[dict]:
    from neo4j import GraphDatabase

    driver = GraphDatabase.driver(f"bolt://127.0.0.1:{boot.ports['bolt']}", auth=(_ROLE, ""))
    try:
        with driver.session() as session:
            return [dict(r) for r in session.run(statement, params)]  # type: ignore[arg-type]
    finally:
        driver.close()


_LABELS = ("Direct", "FromRows", "FromMap")


def _held(boot) -> dict[str, list[dict]]:
    return {label: _bolt(boot, _READ.format(label=label)) for label in _LABELS}


def test_a_duration_and_a_point_in_rows_and_a_map_replay_as_they_were_given(server):
    from neo4j.spatial import CartesianPoint
    from neo4j.time import Duration

    duration = Duration(months=14, days=-3, seconds=4, nanoseconds=500_000_000)
    point = CartesianPoint((1.5, -2.0))
    _http(server, "DELETE", "/data/cypher/session")
    _bolt(server, "CREATE (:Direct {d: $d, p: $p})", d=duration, p=point)
    _bolt(
        server,
        "UNWIND $rows AS row CREATE (:FromRows {d: row.d, p: row.p})",
        rows=[{"d": duration, "p": point}],
    )
    _bolt(server, "CREATE (n:FromMap) SET n += $map", map={"d": duration, "p": point})
    held = _held(server)
    # Given in a list of maps or a map, each is held as the same value given alone is.
    assert held["FromRows"] == held["FromMap"] == held["Direct"]
    assert held["Direct"][0]["d"] == duration

    text = _http(server, "GET", "/data/cypher/session/script").text
    assert "$rows" not in text and "$map" not in text
    _http(server, "DELETE", "/data/cypher/session")
    assert _http(server, "GET", "/data/cypher/session").json()["empty"]
    for statement in split_cypher_statements(text):
        _bolt(server, statement)

    replayed = _held(server)
    assert replayed == held
    for rows in replayed.values():
        assert isinstance(rows[0]["d"], Duration)
