# Copyright (c) 2026 Kenneth Stott
# Canary: 9f4c4fe3-e9d4-4fc2-b0e2-47a9711f71f4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The named demo ``realcustomers`` works as shipped: its three systems are read live, its tour
answers what its words say, and its setup resolves the CRM's and billing's records into customers
that are queried by entity from SQL, Cypher and GraphQL.

Its own docker-compose.yml brings the three databases (crm, billing, support) up on a port of this
test's own. A real Provisa server (DuckDB engine, its own control plane and materialize store) loads
the demo's config.yaml as is. scripts/run_demo_setup.py runs the demo's setup.yaml against it, as
start-ui-install.sh does: the customer and document entities, declared on their terms in
config.yaml, are built by build_entities.py. Then:

* each tour statement, its Cypher and its example query answer rows, and the records answer shows
  the same company more than once;
* the customer hub holds fewer customers than the CRM holds records: Northwind Traders and
  Northwind Traders Inc. are one customer, and each billing account is the customer its CRM record
  is (its customer_id an attribute, one row with its CRM record through the identity relationship
  IS_CUSTOMER; there is no surrogate role);
* the customers are queried by entity: in SQL through the hub and the CRM's link table, in Cypher by
  the entity's label, and in GraphQL by the hub's root field.

Lands on the TEST instance only: the demo's stores on leased ports under a compose project of this
test's own, and one server over a control plane the harness creates."""

# Requirements: REQ-1858, REQ-2281, REQ-2371

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from provisa.core.demo_bundles import store_namespaces

pytestmark = [pytest.mark.integration]

_REPO = Path(__file__).resolve().parents[2]
_DEMO = _REPO / "demo" / "named" / "realcustomers"
_TOUR = yaml.safe_load((_DEMO / "tour.yaml").read_text())["steps"]
_ROLE = "org_admin"
#: The CRM's records (db/10-crm.sql).
_CRM_RECORDS = 16

#: Each real customer with what the three systems hold for it, queried by entity: the hub row, the
#: CRM records its name links, and their accounts and open tickets.
BY_ENTITY_SQL = (
    "SELECT h.hub_key, h.display_name, COUNT(DISTINCT c.customer_id) AS crm_records, "
    "COUNT(DISTINCT a.account_id) AS accounts, "
    "COUNT(DISTINCT CASE WHEN t.status = 'open' THEN t.ticket_id END) AS open_tickets "
    "FROM entities.customer AS h "
    "JOIN crm.crm_entity_links AS l ON l.hub_key = h.hub_key "
    "AND l.source_ref = 'customers.customer_name' "
    "JOIN crm.customers AS c ON c.customer_name = l.raw_value "
    "JOIN billing.accounts AS a ON a.customer_id = c.customer_id "
    "LEFT JOIN support.tickets AS t ON t.customer_id = c.customer_id "
    "GROUP BY h.hub_key, h.display_name"
)
#: The customers by entity, in Cypher: each hub row is a node labelled by its entity.
BY_ENTITY_CYPHER = "MATCH (c:Customer) RETURN c.display_name AS name ORDER BY name"


class Stores:
    """The demo's three databases, on a leased port."""

    def __init__(self) -> None:
        from provisa.core.port_lease import lease_ports

        (self.port,) = lease_ports(1)
        self.project = f"realcustomers-demo-{os.getpid()}"

    @property
    def env(self) -> dict[str, str]:
        return {"REALCUSTOMERS_PG_PORT": str(self.port), **store_namespaces(_DEMO)}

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
            env={**os.environ, **self.env, "PROVISA_NAMED_DEMO_DIR": str(self.home)},
            capture_output=True,
            text=True,
            check=check,
            timeout=900,
        )

    def up(self, home: Path) -> None:
        self.home = home
        (home / "data").mkdir(parents=True, exist_ok=True)
        try:
            self._compose("up", "-d", "--build", "--wait", "postgres")
            self._compose("up", "--exit-code-from", "seeder", "seeder")
        except subprocess.CalledProcessError as exc:
            logs = self._compose("logs", "--no-color", check=False).stdout
            raise AssertionError(
                f"the stores did not come up: {exc.stderr}\n{logs[-4000:]}"
            ) from exc

    def down(self) -> None:
        self._compose("down", "-v", "--remove-orphans", check=False)


@pytest.fixture(scope="module")
def stores(tmp_path_factory):
    built = Stores()
    built.up(tmp_path_factory.mktemp("realcustomers_stores"))
    try:
        yield built
    finally:
        built.down()


@pytest.fixture(scope="module")
def server(stores, tmp_path_factory):
    from tests.integration.isolated_server import IsolatedServer

    home = tmp_path_factory.mktemp("realcustomers_demo")
    srv = IsolatedServer(
        "realcustomers_demo",
        engine="duckdb",
        config=str(_DEMO / "config.yaml"),
        control_plane="own",
        materialize_store_url=f"duckdb:///{home / 'store.duckdb'}",
        await_flight=True,
        env={**stores.env, "PROVISA_DATA_DIR": str(home / "provisa")},
    )
    srv.start(timeout=400)
    try:
        yield srv
    except BaseException:
        print(srv.dump_stderr_debug()[-6000:])
        raise
    finally:
        srv.stop_process()


@pytest.fixture(scope="module")
def set_up(server):
    done = subprocess.run(
        [
            sys.executable,
            str(_REPO / "scripts" / "run_demo_setup.py"),
            str(_DEMO),
            "--url",
            server.base_url,
            "--flight",
            f"grpc://127.0.0.1:{server.flight_port}",
        ],
        capture_output=True,
        text=True,
        timeout=1800,
    )
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}"
    return server


def _post(server, path: str, body: dict) -> httpx.Response:
    return httpx.post(
        f"{server.base_url}{path}", json=body, headers={"X-Provisa-Role": _ROLE}, timeout=900
    )


def _sql(server, sql: str) -> list[dict[str, Any]]:
    resp = _post(server, "/data/sql", {"sql": sql})
    assert resp.status_code == 200, f"{sql}: HTTP {resp.status_code}: {resp.text}"
    return resp.json()["data"]["sql"]


def _cypher(server, query: str) -> list[Any]:
    resp = _post(server, "/data/cypher", {"query": query})
    assert resp.status_code == 200, f"{query}: HTTP {resp.status_code}: {resp.text}"
    return resp.json()["rows"]


def test_the_three_systems_are_read_live(server):
    (crm,) = _sql(server, 'SELECT COUNT(*) AS n FROM "crm"."customers"')
    (billing,) = _sql(server, 'SELECT COUNT(*) AS n FROM "billing"."accounts"')
    (support,) = _sql(server, 'SELECT COUNT(*) AS n FROM "support"."documents"')
    assert (crm["n"], billing["n"], support["n"]) == (_CRM_RECORDS, _CRM_RECORDS, 6)


@pytest.mark.parametrize(
    "step", [s for s in _TOUR if {"sql", "cypher"} & set(s)], ids=lambda s: s["key"]
)
def test_each_tour_statement_answers_rows(set_up, step):
    if "sql" in step:
        assert _sql(set_up, step["sql"]), step["key"]
        return
    assert _cypher(set_up, step["cypher"]), step["key"]


def test_the_example_query_answers(server):
    query = (_DEMO / "queries" / "1-billed-by-product.graphql").read_text()
    resp = _post(server, "/data/graphql", {"query": query})
    assert resp.status_code == 200 and "errors" not in resp.json(), resp.text
    assert resp.json()["data"]["b__viewBilledByProduct"]


def test_the_records_show_the_same_company_more_than_once(server):
    rows = _sql(server, 'SELECT customer_name FROM "crm"."view_customer_records"')
    names = {r["customer_name"] for r in rows}
    assert {"Northwind Traders", "Northwind Traders Inc."} <= names
    assert {"Contoso Ltd", "Contoso Limited"} <= names
    assert len(rows) == _CRM_RECORDS


def _hub_of(server, customer_name: str) -> str:
    (row,) = _sql(
        server,
        "SELECT hub_key FROM crm.crm_entity_links "
        f"WHERE source_ref = 'customers.customer_name' AND raw_value = '{customer_name}'",
    )
    return row["hub_key"]


def test_the_hub_holds_fewer_customers_than_the_crm_holds_records(set_up):
    hub = _sql(set_up, "SELECT hub_key FROM entities.customer WHERE NOT retired")
    assert 0 < len(hub) < _CRM_RECORDS, hub
    assert _hub_of(set_up, "Northwind Traders") == _hub_of(set_up, "Northwind Traders Inc.")
    assert _hub_of(set_up, "Contoso Ltd") == _hub_of(set_up, "Contoso Limited")


def test_each_billing_account_is_the_customer_its_crm_record_is(set_up):
    """billing.accounts.customer_id is an attribute of the customer: through the identity
    relationship IS_CUSTOMER its row is the hub row its CRM record's name links to."""
    crm = _sql(
        set_up,
        "SELECT c.customer_id, l.hub_key FROM crm.customers AS c "
        "JOIN crm.crm_entity_links AS l ON l.raw_value = c.customer_name "
        "AND l.source_ref = 'customers.customer_name'",
    )
    billing = _sql(
        set_up,
        "SELECT raw_value, hub_key FROM billing.billing_entity_links "
        "WHERE source_ref = 'accounts.customer_id'",
    )
    by_record = {str(r["customer_id"]): r["hub_key"] for r in crm}
    by_account = {r["raw_value"]: r["hub_key"] for r in billing}
    assert len(by_record) == _CRM_RECORDS, crm
    assert by_account == by_record, (by_account, by_record)


def test_the_customers_are_queried_by_entity_in_sql(set_up):
    rows = _sql(set_up, BY_ENTITY_SQL)
    assert sum(r["crm_records"] for r in rows) == _CRM_RECORDS, rows
    northwind = [r for r in rows if r["hub_key"] == _hub_of(set_up, "Northwind Traders")]
    assert [(r["crm_records"], r["accounts"], r["open_tickets"]) for r in northwind] == [(2, 2, 1)]


def test_the_customers_are_queried_by_entity_in_cypher(set_up):
    hub = _sql(set_up, "SELECT hub_key FROM entities.customer WHERE NOT retired")
    assert len(_cypher(set_up, BY_ENTITY_CYPHER)) == len(hub)


def test_the_customers_are_queried_by_entity_in_graphql(set_up):
    resp = _post(
        set_up, "/data/graphql", {"query": "{ __schema { queryType { fields { name } } } }"}
    )
    assert resp.status_code == 200 and "errors" not in resp.json(), resp.text
    fields = [
        f["name"]
        for f in resp.json()["data"]["__schema"]["queryType"]["fields"]
        if re.fullmatch(r"[a-z]+__customer", f["name"])
    ]
    assert len(fields) == 1, fields
    resp = _post(set_up, "/data/graphql", {"query": f"{{ {fields[0]} {{ hubKey displayName }} }}"})
    assert resp.status_code == 200 and "errors" not in resp.json(), resp.text
    hub = _sql(set_up, "SELECT hub_key FROM entities.customer WHERE NOT retired")
    assert len(resp.json()["data"][fields[0]]) == len(hub)


def test_the_documents_are_an_entity_of_their_own(set_up):
    hub = _sql(set_up, "SELECT display_name FROM entities.document")
    assert len(hub) == 6, hub
