# Copyright (c) 2026 Kenneth Stott
# Canary: 2c6d8f31-7a49-4e05-b1d3-94e0a7c5f816
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration: a Pinot source read live through its built-in Rust code source (REQ-2491).

The ``test`` instance: an isolated server on the DuckDB engine, which has no Pinot connector of
its own, beside the stack's Pinot QuickStart container (its ``airlineStats`` sample table). The
Pinot source names the controller's published port and, in its ``pinot_broker_url`` hint, the
broker's. Each answer is compared with the broker's own answer to the same question, asked of it
directly: a filtered count past Pinot's default of ten rows, an ordered and limited read, and a
LIKE."""

# Requirements: REQ-2491

from __future__ import annotations

import os
import time

import httpx
import pytest
import yaml

from tests.integration.test_pinot_source_e2e import _TABLE, _wait_for_pinot_table

pytestmark = [pytest.mark.integration, pytest.mark.requires_pinot]

_ROLE = "org_admin"
_CONTROLLER_PORT = int(os.environ.get("PINOT_CONTROLLER_PORT", "9010"))
_BROKER = f"http://127.0.0.1:{os.environ.get('PINOT_BROKER_PORT', '8099')}"
#: The sample table's columns this test reads, as Pinot names them, and their types.
_COLUMNS = {"Carrier": "varchar", "Origin": "varchar", "FlightNum": "integer"}


def _config() -> dict:
    return {
        "federation_engine": "duckdb",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ROLE}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "flights", "description": "Flights"}],
        "roles": [],
        "sources": [
            {
                "id": "pinot_live",
                "type": "pinot",
                "host": "127.0.0.1",
                "port": _CONTROLLER_PORT,
                "federation_hints": {"pinot_broker_url": _BROKER},
                # Read on every query: no landing TTL (REQ-2267's attach rule).
                "cache_ttl": 0,
            }
        ],
        "tables": [
            {
                "source_id": "pinot_live",
                "domain_id": "flights",
                "schema": "default",
                "table": _TABLE,
                "columns": [
                    {"name": name, "data_type": data_type, "visible_to": [_ROLE]}
                    for name, data_type in _COLUMNS.items()
                ],
            }
        ],
    }


def _segments_online() -> bool:
    """Whether every segment of the sample table the controller assigns is ONLINE on its server:
    its external view is its ideal state (QuickStart loads the segments one by one, and a count
    taken while it does is of the segments loaded so far)."""
    controller = f"http://127.0.0.1:{_CONTROLLER_PORT}/tables/{_TABLE}"
    try:
        ideal = httpx.get(f"{controller}/idealstate", timeout=10).json().get("OFFLINE") or {}
        seen = httpx.get(f"{controller}/externalview", timeout=10).json().get("OFFLINE") or {}
    except (httpx.HTTPError, ValueError):
        return False
    return bool(ideal) and ideal == seen


def _count() -> int | None:
    """The broker's count of the sample table's rows; None while it cannot answer one."""
    response = httpx.post(
        f"{_BROKER}/query/sql", json={"sql": f"SELECT COUNT(*) FROM {_TABLE}"}, timeout=60
    )
    if response.status_code != 200:
        return None
    body = response.json()
    if body.get("exceptions") or "resultTable" not in body:
        return None
    return body["resultTable"]["rows"][0][0]


@pytest.fixture(autouse=True)
def _pinot_answers():
    """Each test's Pinot container answers for the whole sample table: the controller lists it,
    every one of its segments is online, and the broker counts the same rows twice running (it
    answers ``TableDoesNotExistError`` until it routes the table)."""
    _wait_for_pinot_table()
    deadline = time.monotonic() + 300
    last: int | None = None
    while True:
        counted = _count() if _segments_online() else None
        if counted and counted == last:
            return
        last = counted
        if time.monotonic() > deadline:
            raise RuntimeError(f"the Pinot sample table {_TABLE!r} never finished loading")
        time.sleep(5)


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    _wait_for_pinot_table()
    path = tmp_path_factory.mktemp("pinot_source_live") / "config.yaml"
    path.write_text(yaml.safe_dump(_config()))
    srv = IsolatedServer(
        "pinot_source_live", engine="duckdb", config=str(path), control_plane="own"
    )
    srv.start(timeout=300)
    try:
        yield srv
    finally:
        srv.stop_process()


def _sql(srv, sql: str) -> list[dict]:
    response = httpx.post(
        f"{srv.base_url}/data/sql",
        json={"sql": sql},
        headers={"X-Provisa-Role": _ROLE},
        timeout=srv.request_timeout + 120,
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["sql"]


def _broker(sql: str) -> list[list]:
    """The broker's own rows for ``sql``, asked of it directly."""
    response = httpx.post(f"{_BROKER}/query/sql", json={"sql": sql}, timeout=60)
    response.raise_for_status()
    body = response.json()
    assert not body.get("exceptions"), body
    return body["resultTable"]["rows"]


def test_a_filtered_count_past_ten_rows_is_the_brokers(server):
    """Pinot answers ten rows to a statement with no LIMIT; the count is of every row."""
    (wanted,) = _broker(f"SELECT COUNT(*) FROM {_TABLE} WHERE Carrier = 'DL'")
    assert wanted[0] > 10
    (got,) = _sql(server, "SELECT COUNT(*) AS n FROM airline_stats WHERE carrier = 'DL'")
    assert got["n"] == wanted[0]


def test_an_ordered_limited_read_is_the_brokers(server):
    wanted = _broker(
        f"SELECT FlightNum FROM {_TABLE} WHERE Carrier = 'DL' ORDER BY FlightNum DESC LIMIT 5"
    )
    got = _sql(
        server,
        "SELECT flight_num FROM airline_stats WHERE carrier = 'DL' "
        "ORDER BY flight_num DESC LIMIT 5",
    )
    assert [r["flight_num"] for r in got] == [r[0] for r in wanted]


def test_a_like_is_the_brokers(server):
    (wanted,) = _broker(f"SELECT COUNT(*) FROM {_TABLE} WHERE Origin LIKE 'S%'")
    (got,) = _sql(server, "SELECT COUNT(*) AS n FROM airline_stats WHERE origin LIKE 'S%'")
    assert got["n"] == wanted[0] > 0
