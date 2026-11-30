# Copyright (c) 2026 Kenneth Stott
# Canary: b61fb0e7-6b08-491a-a572-1fa217ed8765
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2192 (amended 2026-11-10, 2026-11-29 and 2026-11-30), REQ-1923: the SAP brand, an OData
source that adds only what SAP needs.

The service is a local SAP Gateway replaying what the S/4HANA Cloud sandbox answered
(tests/fixtures/sap_gateway): its $metadata with SAP's attributes, its sales orders, its catalog
service and the CSRF token round trip. The source is saved as the source form sends it (the
brand in its hints), through the admin save path; its code is read by the real Python reader and
served by a real host process.

What SAP fixes over the generic OData source, each checked here: the catalog service lists the
system's services; the sap-client setting goes on every request as a query parameter; SAP's auth
(the APIKey header, basic, OAuth client credentials); SAP's V2 attributes seed the capability
settings, the writes among them; and a write fetches a CSRF token first, always, and fetches a
new one when Gateway refuses an expired one.
"""

# Requirements: REQ-2192, REQ-1923, REQ-2100
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from provisa.codesource import source as code_source
from provisa.codesource import worker as w
from provisa.codesource.arrow_rows import row_schema, schema_text
from provisa.codesource.discovery import declared_columns
from tests.fixtures.sap_gateway.replay import Gateway, captured_orders

pytestmark = pytest.mark.unit

_KEY = "replay-api-key"
_SOURCE = "sap-src"


@pytest.fixture
def gateway(monkeypatch):
    monkeypatch.setenv("SAP_REPLAY_API_KEY", _KEY)
    found = Gateway(api_key=_KEY)
    yield found
    found.stop()


@pytest.fixture
def saving(tmp_path, monkeypatch):
    from provisa.api.app import state
    from provisa.core import org_files
    from provisa.core.models import GraphQLRemoteConfig

    monkeypatch.setattr(org_files, "data_dir", lambda: tmp_path / "data")
    (tmp_path / "data" / "orgs" / "acme" / "code" / "builtin").mkdir(parents=True)
    ctx = code_source.Context(
        cache_root=tmp_path / "cache", registries=[], egress=[], admin_db=None, org_id="acme"
    )

    async def _context(_state):
        return ctx

    monkeypatch.setattr(code_source, "context_for", _context)
    monkeypatch.setattr(code_source, "_prepared", {})
    monkeypatch.setattr(state, "config", SimpleNamespace(graphql_remote=GraphQLRemoteConfig()))
    audited = _vault(monkeypatch)
    yield SimpleNamespace(
        ctx=ctx, code=tmp_path / "data" / "orgs" / "acme" / "code" / "builtin", audited=audited
    )
    w.pool.stop_source(_SOURCE)


def _vault(monkeypatch) -> list:
    """The org ``acme``'s vault, which the host reads the credential from through Provisa's
    services at each call (REQ-2267): it stores nothing, so the ``${env:...}`` references resolve
    from the environment; each read is audited into the list returned."""
    from provisa.codesource import services
    from provisa.core import secrets_store

    audited: list = []

    async def decrypted(admin_db, org_id, owner_id):
        assert org_id == "acme", org_id
        return {}

    async def audit(grant, name, outcome):
        audited.append((grant.source_id, name, outcome))

    monkeypatch.setattr(secrets_store, "_decrypted", decrypted)
    monkeypatch.setattr(services, "_audit", audit)
    return audited


def _api_key_auth() -> dict:
    return {"type": "header", "header": "APIKey", "token": "${env:SAP_REPLAY_API_KEY}"}


def _form(gateway: Gateway, **mapping) -> SimpleNamespace:
    """What the SAP source form sends to createSource: an OData source whose hints name the brand,
    its service URL picked from the catalog, its system, client and auth in its mapping."""
    given = {
        "system_url": gateway.system,
        "sap_client": "100",
        "auth": _api_key_auth(),
        **mapping,
    }
    return SimpleNamespace(
        id=_SOURCE,
        type="odata",
        path=gateway.service_root,
        federation_hints_json=json.dumps({"brand": "sap"}),
        mapping_json=json.dumps(given),
    )


async def _saved(saving, monkeypatch, form: SimpleNamespace):
    from provisa.api.admin._code_source_registration import record_code
    from provisa.api.admin.schema_common import _preset_odata_brand_if_needed

    refusal = _preset_odata_brand_if_needed(form)
    assert refusal is None, refusal and refusal.message
    mapping = json.loads(form.mapping_json)
    (saving.code / _SOURCE).mkdir(exist_ok=True)
    refusal = await record_code(_SOURCE, "odata", mapping, form.path)
    assert refusal is None, refusal and refusal.message
    source = SimpleNamespace(id=_SOURCE, type=SimpleNamespace(value="odata"), mapping=mapping)

    async def _sources(_state):
        return [source]

    monkeypatch.setattr("provisa.federation.registry_view.registered_sources", _sources)
    ready = await code_source.prepare(_SOURCE, "odata", mapping, saving.ctx)
    return ready, mapping


def _rows(ready, name: str, context: dict) -> list[dict]:
    export = ready.manifest.export(name)
    full = {"filters": [], "order_by": [], "limit": None, "columns": [], "keys": None, **context}
    return [
        row
        for batch in ready.worker().rows(
            name,
            "table",
            [],
            [],
            schema=schema_text(row_schema(ready.manifest, export)),
            takes=export.takes,
            context=full,
        )
        for row in batch
    ]


def _code_table(manifest, name: str, table_id: int) -> dict:
    columns = [
        {**c, "column_name": c["name"]} for c in declared_columns(manifest, manifest.export(name))
    ]
    return {"id": table_id, "table_name": name, "source_id": _SOURCE, "columns": columns}


def _state(table: dict) -> SimpleNamespace:
    return SimpleNamespace(tables=[table], source_types={_SOURCE: "odata"})


# -- service discovery: the catalog service ----------------------------------------------------------


async def test_the_catalog_service_lists_the_systems_services(gateway):
    from provisa.api.admin import sap_source_admin as admin

    found = await admin.list_services(
        admin.SapServicesInput(
            system_url=gateway.system,
            sap_client="100",
            auth_type="header",
            header="APIKey",
            token="${env:SAP_REPLAY_API_KEY}",
        )
    )
    by_name = {s.name: s for s in found}
    # Four services over two of the catalog's pages, each with where its service is.
    assert sorted(by_name) == [
        "API_BUSINESS_PARTNER",
        "API_PRODUCT_SRV",
        "API_SALES_ORDER_SRV",
        "MD_BUSINESSPARTNER_SRV",
    ]
    orders = by_name["API_SALES_ORDER_SRV"]
    assert orders.url == gateway.service_root
    assert orders.title and orders.version == 1
    catalog = [r for r in gateway.requests if "CATALOGSERVICE" in r["path"]]
    assert len(catalog) == 2
    assert {r["options"].get("sap-client") for r in catalog} == {"100"}
    assert {r["headers"].get("APIKey") for r in catalog} == {_KEY}


async def test_a_catalog_the_system_refuses_fails_with_its_own_error(gateway):
    from provisa.api.admin import sap_source_admin as admin

    from provisa.odata_source.reader import ODataError

    with pytest.raises(ODataError, match="Logon failed"):
        await admin.list_services(
            admin.SapServicesInput(
                system_url=gateway.system, auth_type="header", header="APIKey", token="wrong"
            )
        )


# -- the save: the form's source ----------------------------------------------------------------


async def test_an_sap_source_registers_as_the_form_sends_it(saving, monkeypatch, gateway):
    ready, mapping = await _saved(saving, monkeypatch, _form(gateway))
    assert mapping["brand"] == "sap"
    assert mapping["code"] == {"kind": "builtin"}
    assert mapping["secrets"] == {"credential": "${env:SAP_REPLAY_API_KEY}"}
    tables = {e.name for e in ready.manifest.exports if e.kind == "table"}
    assert tables == {"A_SalesOrder", "A_SalesOrderItem", "A_SalesOrderPrecdgProcFlow"}
    orders = declared_columns(ready.manifest, ready.manifest.export("A_SalesOrder"))
    assert [c["name"] for c in orders if c["is_primary_key"]] == ["SalesOrder"]
    # The navigation property between the sets is a relationship candidate.
    assert any(
        r.source_table == "A_SalesOrder" and r.target_table == "A_SalesOrderItem"
        for r in ready.manifest.relationships
    )
    # Every request carried the client as a query parameter, and the API key.
    assert {r["options"].get("sap-client") for r in gateway.requests} == {"100"}
    assert {r["headers"].get("APIKey") for r in gateway.requests} == {_KEY}


@pytest.mark.parametrize("client", ["10", "1000", "abc"])
async def test_an_sap_client_that_is_not_three_digits_is_refused_by_name(gateway, client):
    from provisa.api.admin.schema_common import _preset_odata_brand_if_needed

    refusal = _preset_odata_brand_if_needed(_form(gateway, sap_client=client))
    assert refusal is not None
    assert "sap_client" in refusal.message and client in refusal.message


async def test_an_sap_auth_the_brand_does_not_take_is_refused_by_name(gateway):
    from provisa.api.admin.schema_common import _preset_odata_brand_if_needed

    refusal = _preset_odata_brand_if_needed(
        _form(gateway, auth={"type": "bearer", "token": "${env:SAP_REPLAY_API_KEY}"})
    )
    assert refusal is not None and "bearer" in refusal.message


async def test_sap_attributes_seed_the_capability_settings(saving, monkeypatch, gateway):
    _, mapping = await _saved(saving, monkeypatch, _form(gateway))
    orders = mapping["capabilities"]["A_SalesOrder"]
    assert orders["top"] and orders["skip"]
    assert "SalesOrder" in orders["filterable"] and "SoldToParty" in orders["filterable"]
    # sap:filterable="false" leaves a property out of the filterable columns.
    flow = mapping["capabilities"]["A_SalesOrderPrecdgProcFlow"]["filterable"]
    assert "SalesOrder" in flow and "OverallSDProcessStatus" not in flow
    # sap:creatable, sap:updatable and sap:deletable: silent is SAP's yes, "false" a no.
    assert mapping["writes"]["A_SalesOrder"] == {"insert": True, "update": True, "delete": True}
    assert mapping["writes"]["A_SalesOrderPrecdgProcFlow"] == {
        "insert": False,
        "update": False,
        "delete": False,
    }
    # A steward's setting prevails on the next save.
    kept = {**mapping["writes"], "A_SalesOrder": {"insert": True, "update": False, "delete": False}}
    form = _form(gateway, writes=kept, capabilities=mapping["capabilities"])
    _, again = await _saved(saving, monkeypatch, form)
    assert again["writes"]["A_SalesOrder"] == {"insert": True, "update": False, "delete": False}


# -- reads: filters and paging, with the client on every request ---------------------------------


async def test_a_filter_and_a_limit_are_sent_with_the_client(saving, monkeypatch, gateway):
    ready, _ = await _saved(saving, monkeypatch, _form(gateway))
    before = len(gateway.requests)
    rows = _rows(
        ready,
        "A_SalesOrder",
        {
            "filters": [{"column": "SoldToParty", "op": "eq", "value": "17100001"}],
            "limit": 3,
            "columns": ["SalesOrder", "SoldToParty", "TotalNetAmount", "CreationDate"],
        },
    )
    (sent,) = gateway.requests[before:]
    assert sent["options"]["$filter"] == "SoldToParty eq '17100001'"
    assert sent["options"]["$top"] == "3"
    assert sent["options"]["sap-client"] == "100"
    expected = [r for r in captured_orders() if r["SoldToParty"] == "17100001"][:3]
    assert [r["SalesOrder"] for r in rows] == [r["SalesOrder"] for r in expected]
    assert str(rows[0]["TotalNetAmount"]) == expected[0]["TotalNetAmount"]
    assert rows[0]["CreationDate"].year == 2016


async def test_a_read_over_gateways_pages_returns_every_row(saving, monkeypatch, gateway):
    ready, _ = await _saved(saving, monkeypatch, _form(gateway))
    gateway.page_size = 7
    before = len(gateway.requests)
    rows = _rows(ready, "A_SalesOrder", {"columns": ["SalesOrder"]})
    assert [r["SalesOrder"] for r in rows] == [r["SalesOrder"] for r in captured_orders()]
    pages = gateway.requests[before:]
    assert len(pages) == 3
    assert [p["options"].get("$skiptoken") for p in pages] == [None, "7", "14"]
    # Gateway's next link leaves the client out; each page is still asked for with it.
    assert {p["options"].get("sap-client") for p in pages} == {"100"}


# -- writes: the CSRF token, always fetched first ------------------------------------------------


async def test_an_insert_fetches_a_csrf_token_and_sends_it_with_the_write(
    saving, monkeypatch, gateway
):
    from sqlglot import parse_one

    from provisa.codesource import writes

    ready, _ = await _saved(saving, monkeypatch, _form(gateway))
    state = _state(_code_table(ready.manifest, "A_SalesOrder", 7))
    tree = parse_one(
        "INSERT INTO A_SalesOrder (SalesOrder, SalesOrderType, SoldToParty) "
        "VALUES ('9001', 'OR', '17100001')",
        read="postgres",
    )
    before = len(gateway.requests)
    write = await writes.plan(state, 7, tree, None)
    assert await writes.run(state, write, None) == 1
    fetch, post = gateway.requests[before:]
    assert fetch["method"] == "GET" and fetch["headers"].get("X-CSRF-Token") == "Fetch"
    assert fetch["options"].get("sap-client") == "100"
    assert post["method"] == "POST" and post["path"].endswith("/A_SalesOrder")
    assert post["headers"].get("X-CSRF-Token") not in (None, "Fetch")
    assert "SAP_SESSIONID_RPL_100=" in post["headers"].get("Cookie", "")
    assert post["options"].get("sap-client") == "100"
    assert json.loads(post["body"]) == {
        "SalesOrder": "9001",
        "SalesOrderType": "OR",
        "SoldToParty": "17100001",
    }
    assert any(r["SalesOrder"] == "9001" for r in gateway.rows["A_SalesOrder"])


async def test_a_write_whose_token_expired_fetches_a_new_one_and_is_sent_again(
    saving, monkeypatch, gateway
):
    from sqlglot import parse_one

    from provisa.codesource import writes

    ready, _ = await _saved(saving, monkeypatch, _form(gateway))
    state = _state(_code_table(ready.manifest, "A_SalesOrder", 7))
    tree = parse_one("INSERT INTO A_SalesOrder (SalesOrder) VALUES ('9002')", read="postgres")
    write = await writes.plan(state, 7, tree, None)
    # Gateway refuses the first token as an expired one would be refused.
    real = gateway._service_document

    def _expiring(lower):
        answered = real(lower)
        gateway.expire_tokens() if gateway.tokens_fetched == 1 else None
        return answered

    monkeypatch.setattr(gateway, "_service_document", _expiring)
    before = len(gateway.requests)
    assert await writes.run(state, write, None) == 1
    methods = [
        (r["method"], r["headers"].get("X-CSRF-Token") == "Fetch")
        for r in gateway.requests[before:]
    ]
    assert methods == [("GET", True), ("POST", False), ("GET", True), ("POST", False)]
    assert gateway.tokens_fetched == 2
    assert any(r["SalesOrder"] == "9002" for r in gateway.rows["A_SalesOrder"])


async def test_an_update_and_a_delete_name_the_row_by_its_key(saving, monkeypatch, gateway):
    from sqlglot import parse_one

    from provisa.codesource import writes

    ready, _ = await _saved(saving, monkeypatch, _form(gateway))
    state = _state(_code_table(ready.manifest, "A_SalesOrder", 7))
    update = await writes.plan(
        state,
        7,
        parse_one("UPDATE A_SalesOrder SET SalesOrderType = 'TA' WHERE SalesOrder = '1'"),
        None,
    )
    before = len(gateway.requests)
    # The key read answers the key and the SET value, as the pipeline's read of it would.
    assert await writes.run(state, update, [("1", "TA")]) == 1
    sent = gateway.requests[before:][-1]
    assert sent["method"] == "MERGE" and sent["path"].endswith("/A_SalesOrder('1')")
    assert json.loads(sent["body"]) == {"SalesOrderType": "TA"}
    assert (
        next(r for r in gateway.rows["A_SalesOrder"] if r["SalesOrder"] == "1")["SalesOrderType"]
        == "TA"
    )
    delete = await writes.plan(
        state, 7, parse_one("DELETE FROM A_SalesOrder WHERE SalesOrder = '2'"), None
    )
    assert await writes.run(state, delete, [("2",)]) == 1
    sent = gateway.requests[-1]
    assert sent["method"] == "DELETE" and sent["path"].endswith("/A_SalesOrder('2')")
    assert not any(r["SalesOrder"] == "2" for r in gateway.rows["A_SalesOrder"])


async def test_a_write_sap_marks_not_creatable_is_refused_by_name(saving, monkeypatch, gateway):
    from sqlglot import parse_one

    from provisa.codesource import writes
    from provisa.codesource.mutations import MutationRefused

    ready, _ = await _saved(saving, monkeypatch, _form(gateway))
    state = _state(_code_table(ready.manifest, "A_SalesOrderPrecdgProcFlow", 8))
    tree = parse_one(
        "INSERT INTO A_SalesOrderPrecdgProcFlow (SalesOrder) VALUES ('1')", read="postgres"
    )
    with pytest.raises(MutationRefused, match="A_SalesOrderPrecdgProcFlow"):
        await writes.plan(state, 8, tree, None)


async def test_a_write_gateway_refuses_fails_with_its_own_error(saving, monkeypatch, gateway):
    from sqlglot import parse_one

    from provisa.codesource import writes

    ready, _ = await _saved(saving, monkeypatch, _form(gateway))
    state = _state(_code_table(ready.manifest, "A_SalesOrder", 7))
    # The replay refuses an insert without the key, as Gateway refuses it.
    tree = parse_one("INSERT INTO A_SalesOrder (SoldToParty) VALUES ('17100001')", read="postgres")
    write = await writes.plan(state, 7, tree, None)
    with pytest.raises(Exception, match="The key of A_SalesOrder is not given"):
        await writes.run(state, write, None)


# -- SAP's other auth: basic, and OAuth client credentials -----------------------------------------


async def test_basic_auth_is_sent_on_every_request(saving, monkeypatch):
    monkeypatch.setenv("SAP_REPLAY_PASSWORD", "secret-pw")
    gateway = Gateway(basic=("COMM_USER", "secret-pw"))
    try:
        auth = {"type": "basic", "username": "COMM_USER", "password": "${env:SAP_REPLAY_PASSWORD}"}
        ready, _ = await _saved(saving, monkeypatch, _form(gateway, auth=auth))
        rows = _rows(ready, "A_SalesOrder", {"limit": 2, "columns": ["SalesOrder"]})
        assert len(rows) == 2
        assert all(
            r["headers"].get("Authorization", "").startswith("Basic ") for r in gateway.requests
        )
        # The password is read through Provisa's services, never handed to the host.
        assert saving.audited and set(saving.audited) == {(_SOURCE, "credential", "read")}
    finally:
        gateway.stop()


async def test_oauth_client_credentials_are_exchanged_for_a_token(saving, monkeypatch):
    monkeypatch.setenv("SAP_REPLAY_CLIENT_SECRET", "client-secret")
    gateway = Gateway(oauth=("sb-client", "client-secret"))
    try:
        auth = {
            "type": "oauth2_client_credentials",
            "token_url": gateway.token_url,
            "client_id": "sb-client",
            "client_secret": "${env:SAP_REPLAY_CLIENT_SECRET}",
        }
        ready, mapping = await _saved(saving, monkeypatch, _form(gateway, auth=auth))
        assert mapping["secrets"] == {"credential": "${env:SAP_REPLAY_CLIENT_SECRET}"}
        rows = _rows(ready, "A_SalesOrder", {"limit": 2, "columns": ["SalesOrder"]})
        assert len(rows) == 2
        grants = [r for r in gateway.requests if r["path"].endswith("/oauth/token")]
        assert grants
        served = [r for r in gateway.requests if not r["path"].endswith("/oauth/token")]
        assert all(r["headers"].get("Authorization", "").startswith("Bearer ") for r in served)
    finally:
        gateway.stop()


# -- Detect, from the SAP form ---------------------------------------------------------------------


async def test_detect_from_the_sap_form_sends_the_client_and_the_api_key(gateway):
    from provisa.api.admin import odata_source_admin as admin

    found = await admin.detect(
        admin.ODataSourceDetectInput(
            uri=gateway.service_root,
            brand="sap",
            sap_client="100",
            auth_type="header",
            header="APIKey",
            token="${env:SAP_REPLAY_API_KEY}",
        )
    )
    assert found.version == "2.0"
    assert {t.table for t in found.tables} >= {"A_SalesOrder"}
    assert {r["options"].get("sap-client") for r in gateway.requests} == {"100"}
    assert {r["headers"].get("APIKey") for r in gateway.requests} == {_KEY}


# -- the generic source keeps none of it ----------------------------------------------------------


async def test_a_generic_odata_source_of_the_same_service_is_read_only(
    saving, monkeypatch, gateway
):
    from provisa.api.admin._code_source_registration import record_code

    mapping = {"auth": _api_key_auth()}
    (saving.code / _SOURCE).mkdir(exist_ok=True)
    assert await record_code(_SOURCE, "odata", mapping, gateway.service_root) is None
    # No brand: no write is offered until the steward ticks one, and no client is sent.
    assert all(
        w == {"insert": False, "update": False, "delete": False} for w in mapping["writes"].values()
    )
    assert all("sap-client" not in r["options"] for r in gateway.requests)
