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
* each billing account is the customer its CRM record is (its customer_id an attribute, one row
  with its CRM record through the identity relationship IS_CUSTOMER; there is no surrogate role),
  and that rung-1 match is final (REQ-2281, A HIGHER-CONFIDENCE MATCH IS FINAL): Northwind Traders
  and Northwind Traders Inc., each resolved with its own account, stay two customers, and so does
  the Contoso pair; no later name or probabilistic match merges them, so the hub holds as many
  customers as the CRM holds records;
* the customers are queried by entity: in SQL through the hub and the CRM's link table, in Cypher by
  the entity's label, and in GraphQL by the hub's root field;
* GLEIF's reference data (gleif/, a files source in the reference domain) grounds the LEI as a global
  identifier: a CRM record carrying an LEI joins GLEIF's record of the company exactly, score 1, though
  its name differs; a record with none joins GLEIF's record by its name; a record GLEIF does not hold
  stays the CRM's alone; and GLEIF's parents give the customers a CHILD_OF hierarchy Cypher walks.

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
BY_ENTITY_CYPHER = "MATCH (c:Customer) RETURN c.displayName AS name ORDER BY name"
#: HSBC Bank USA's GLEIF parents, walked up the customers' CHILD_OF hierarchy (gleif/gleif_parents.csv).
#: The demo names its fields by the default convention, so a hub row's display_name is displayName.
PARENT_CHAIN_CYPHER = (
    "MATCH (c:Customer)-[:CHILD_OF*1..6]->(p:Customer) "
    "WHERE c.displayName = 'HSBC BANK USA, NATIONAL ASSOCIATION' "
    "RETURN p.displayName AS parent"
)
#: HSBC Bank USA's direct and indirect parents in the extract, nearest first.
HSBC_PARENTS = [
    "HSBC USA INC.",
    "HSBC NORTH AMERICA HOLDINGS INC.",
    "HSBC OVERSEAS HOLDINGS (UK) LIMITED",
    "HSBC HOLDINGS PLC",
]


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
        # The GLEIF extract is read in place from the demo's own gleif/ (config.yaml's gleif source).
        env={
            **stores.env,
            "PROVISA_DATA_DIR": str(home / "provisa"),
            "PROVISA_NAMED_DEMO_DIR": str(_DEMO),
        },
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


def _step(key: str) -> dict[str, Any]:
    (step,) = [s for s in _TOUR if s["key"] == key]
    return step


def test_the_question_by_entity_names_each_customer_once(set_up):
    """The tour's answer page, the one the demo's card (card.png) shows: each customer by its
    authoritative name with its CRM record, its billing account and its open tickets."""
    rows = _sql(set_up, _step("realcustomersByEntity")["sql"])
    answered = [(r["customer"], r["crm_records"], r["accounts"], r["open_tickets"]) for r in rows]
    assert answered == [
        ("AW Cycles", 1, 1, 1),
        ("Adventure Works Cycles", 1, 1, 1),
        ("Adventure Works Europe GmbH", 1, 1, 1),
        ("Contoso Limited", 1, 1, 1),
        ("Contoso Ltd", 1, 1, 0),
        ("Contoso Pharmaceuticals", 1, 1, 1),
        ("Fourth Coffee", 1, 1, 1),
        ("Fourth Coffee Company", 1, 1, 1),
        ("HSBC BANK USA, NATIONAL ASSOCIATION", 1, 1, 1),
        ("NIKE, INC.", 1, 1, 0),
        ("Northwind Traders", 1, 1, 0),
        ("Northwind Traders Inc.", 1, 1, 1),
        ("STATE STREET CORPORATION", 1, 1, 0),
        ("Tailspin Toys", 1, 1, 0),
        ("WWI", 1, 1, 1),
        ("Wide World Importers", 1, 1, 0),
    ], answered


def test_the_lei_step_shows_how_each_record_joined_gleif(set_up):
    """What the step's words say: HSBC and Nike by LEI, score 1; State Street by its name; Tailspin
    Toys in no GLEIF extract."""
    rows = _sql(set_up, _step("realcustomersLeiAnswer")["sql"])
    assert len(rows) == _CRM_RECORDS, rows
    joined = {r["customer_name"]: (r["gleif_lei"], r["lei_match"], r["lei_score"]) for r in rows}
    assert joined["HSBC Bank USA, N.A."] == ("1IE8VN30JCEQV1H4R804", "exact", 1.0)
    assert joined["Nike, Inc."] == ("787RXPR0UX0O0XUXPZ81", "exact", 1.0)
    assert joined["State Street Corporation"] == ("549300ZFEEJ2IP5VME73", None, None)
    assert joined["Tailspin Toys"] == (None, None, None)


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


def test_a_record_resolved_at_rung_one_is_never_merged_by_name(set_up):
    """REQ-2281 (A HIGHER-CONFIDENCE MATCH IS FINAL): IS_CUSTOMER resolves each CRM record with its
    billing account at rung 1, so two records resolved apart stay two customers however alike their
    names: the hub holds as many customers as the CRM holds records."""
    # The hub also holds GLEIF's entities (reference data); these are the CRM's records' hub rows.
    hub = _sql(
        set_up,
        "SELECT DISTINCT hub_key FROM crm.crm_entity_links "
        "WHERE source_ref = 'customers.customer_name'",
    )
    assert len(hub) == _CRM_RECORDS, hub
    assert _hub_of(set_up, "Northwind Traders") != _hub_of(set_up, "Northwind Traders Inc.")
    assert _hub_of(set_up, "Contoso Ltd") != _hub_of(set_up, "Contoso Limited")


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
    assert [(r["crm_records"], r["accounts"], r["open_tickets"]) for r in northwind] == [(1, 1, 0)]
    northwind_inc = [r for r in rows if r["hub_key"] == _hub_of(set_up, "Northwind Traders Inc.")]
    assert [(r["crm_records"], r["accounts"], r["open_tickets"]) for r in northwind_inc] == [
        (1, 1, 1)
    ]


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


def _gleif_hub(server, lei: str) -> str:
    (row,) = _sql(
        server,
        "SELECT hub_key FROM reference.reference_entity_links "
        f"WHERE source_ref = 'gleif_entities.lei' AND raw_value = '{lei}'",
    )
    return row["hub_key"]


def test_the_gleif_extract_is_read_in_place(server):
    (entities,) = _sql(server, 'SELECT COUNT(*) AS n FROM "reference"."gleif_entities"')
    (parents,) = _sql(server, 'SELECT COUNT(*) AS n FROM "reference"."gleif_parents"')
    assert (entities["n"], parents["n"]) == (93, 90)


@pytest.mark.parametrize(
    ("customer_name", "lei"),
    [("HSBC Bank USA, N.A.", "1IE8VN30JCEQV1H4R804"), ("Nike, Inc.", "787RXPR0UX0O0XUXPZ81")],
)
def test_a_record_carrying_an_lei_joins_gleif_exactly(set_up, customer_name, lei):
    """The global-identifier rung: the CRM's LEI and GLEIF's are one key space, so the record is
    GLEIF's company, matched exactly with score 1, whatever its name."""
    assert _hub_of(set_up, customer_name) == _gleif_hub(set_up, lei)
    (link,) = _sql(
        set_up,
        "SELECT match, score FROM crm.crm_entity_links "
        f"WHERE source_ref = 'customers.lei' AND raw_value = '{lei}'",
    )
    assert (link["match"], link["score"]) == ("exact", 1.0)


def test_gleifs_legal_name_names_a_customer_it_holds(set_up):
    """GLEIF's legal name is the entity's first canonical source."""
    (row,) = _sql(
        set_up,
        "SELECT display_name FROM entities.customer "
        f"WHERE hub_key = '{_hub_of(set_up, 'HSBC Bank USA, N.A.')}'",
    )
    assert row["display_name"] == "HSBC BANK USA, NATIONAL ASSOCIATION"


def test_a_record_with_no_lei_joins_gleif_by_its_name(set_up):
    assert _hub_of(set_up, "State Street Corporation") == _gleif_hub(set_up, "549300ZFEEJ2IP5VME73")


def test_a_record_gleif_does_not_hold_stays_the_crms_alone(set_up):
    rows = _sql(
        set_up,
        "SELECT hub_key FROM reference.reference_entity_links "
        f"WHERE hub_key = '{_hub_of(set_up, 'Tailspin Toys')}'",
    )
    assert rows == []


def test_cypher_walks_the_gleif_parent_chain(set_up):
    rows = _cypher(set_up, PARENT_CHAIN_CYPHER)
    assert sorted(r["parent"] for r in rows) == sorted(HSBC_PARENTS), rows
