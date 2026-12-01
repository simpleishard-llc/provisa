# Copyright (c) 2026 Kenneth Stott
# Canary: 1183eed4-56f3-427f-a488-6012fbdc905d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The hasuramigration demo runs the Hasura app's own queries unchanged (REQ-627, 2026-11-29).

The demo's docker-compose.yml brings up its store database (db/init.sql) on a port of this test's
own, under a compose project of its own, and a real Provisa server (DuckDB engine, its own control
plane) loads the demo's config.yaml as it ships. The app's queries as it sent them to Hasura
(hasura/app-queries) are posted as their files hold them: SupportOrder as support (orders_by_pk,
total_cents, the customer's custom names), MyOrders as ana (her own orders alone), and the
aggregate Hasura served the support role. The Salesforce half of the demo is the bundle build's.
"""

# Requirements: REQ-627, REQ-194

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from provisa.core.demo_bundles import store_namespaces
from tests.integration.serving_wait import await_tables_serving

pytestmark = [pytest.mark.integration]

_DEMO = Path(__file__).resolve().parents[2] / "demo" / "named" / "hasuramigration"
_APP = _DEMO / "hasura" / "app-queries"
_ADMIN = "org_admin"


class HasuraMigrationStack:
    """The demo's compose stack, on a leased port."""

    def __init__(self) -> None:
        from provisa.core.port_lease import lease_ports

        (self.pg_port,) = lease_ports(1)
        self.project = f"hasuramigration-demo-{os.getpid()}"

    @property
    def env(self) -> dict[str, str]:
        return {"HASURAMIGRATION_PG_PORT": str(self.pg_port), **store_namespaces(_DEMO)}

    def _compose(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                "docker",
                "compose",
                "-p",
                self.project,
                "-f",
                str(_DEMO / "docker-compose.yml"),
                *args,
            ],
            env={**os.environ, **self.env},
            capture_output=True,
            text=True,
            check=check,
            timeout=900,
        )

    def up(self) -> None:
        try:
            self._compose("up", "-d", "--wait")
        except subprocess.CalledProcessError as exc:
            logs = self._compose("logs", "--no-color", check=False).stdout
            raise AssertionError(
                f"the hasuramigration stack did not come up: {exc.stderr}\n{logs[-4000:]}"
            ) from exc

    def down(self) -> None:
        self._compose("down", "-v", "--remove-orphans", check=False)


@pytest.fixture(scope="module")
def stack():
    built = HasuraMigrationStack()
    built.up()
    try:
        yield built
    finally:
        built.down()


@pytest.fixture(scope="module")
def server(stack, tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    home = tmp_path_factory.mktemp("hasuramigration_demo")
    srv = IsolatedServer(
        "hasuramigration_demo",
        engine="duckdb",
        config=str(_DEMO / "config.yaml"),
        control_plane="own",
        materialize_store_url=f"duckdb:///{home / 'store.duckdb'}",
        env={**stack.env, "PROVISA_DATA_DIR": str(home / "provisa")},
    )
    srv.start(timeout=600)
    try:
        await_tables_serving(
            srv,
            _ADMIN,
            [f'"store"."{t}"' for t in ("customers", "orders", "order_items", "catalog")],
            timeout=600,
        )
        yield srv
    finally:
        srv.stop_process()


def _graphql(server, query: str, role: str, variables: dict | None = None) -> dict[str, Any]:
    resp = httpx.post(
        f"{server.base_url}/data/graphql",
        json={"query": query, **({"variables": variables} if variables else {})},
        headers={"X-Provisa-Role": role},
        timeout=300,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert not body.get("errors"), body
    return body["data"]


def test_support_runs_the_apps_support_order_query_unchanged(server):
    text = (_APP / "support-order.graphql").read_text()
    order = _graphql(server, text, "support")["orders_by_pk"]
    assert (order["id"], order["status"], order["total_cents"]) == (5, "shipped", 169000)
    assert order["customer"] == {
        "givenName": "Ana",
        "familyName": "Ruiz",
        "email": "ana.ruiz@grandhotels.example",
    }
    assert len(order["items"]) == 3 and all(i["product"]["name"] for i in order["items"])
    # The screen passes the order it opens.
    other = _graphql(server, text, "support", {"id": 3})["orders_by_pk"]
    assert other["id"] == 3


def test_support_order_of_a_missing_order_is_null(server):
    text = (_APP / "support-order.graphql").read_text()
    assert _graphql(server, text, "support", {"id": 999999})["orders_by_pk"] is None


def test_ana_runs_the_apps_order_history_query_unchanged(server):
    orders = _graphql(server, (_APP / "my-orders.graphql").read_text(), "ana")["orders"]
    assert sorted(o["id"] for o in orders) == [5, 10, 12, 23]
    placed = [o["placed_at"] for o in orders]
    assert placed == sorted(placed, reverse=True)
    assert all(o["items"] and o["items"][0]["product"]["sku"] for o in orders)


def test_support_reads_the_orders_aggregate_hasura_served(server):
    data = _graphql(server, "{ orders_aggregate { aggregate { count } } }", "support")
    assert data["orders_aggregate"]["aggregate"]["count"] >= 40


@pytest.mark.parametrize(
    ("example", "role"),
    [("1-my-orders", "ana"), ("2-my-profile", "ana"), ("3-support-order", "support")],
)
def test_the_demos_hasura_examples_answer_as_their_role(server, example, role):
    data = _graphql(server, (_DEMO / "queries" / f"{example}.graphql").read_text(), role)
    [answer] = data.values()
    assert answer, example
