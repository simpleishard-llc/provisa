# Copyright (c) 2026 Kenneth Stott
# Canary: 2bcf5bb4-32e8-4a0c-920c-e21c85ace0af
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2192 (amended 2026-11-30), REQ-1923: the SAP brand against a real S/4HANA Cloud OData V2
service, read only.

The service is API_SALES_ORDER_SRV in the SAP Business Accelerator Hub sandbox
(https://sandbox.api.sap.com/s4hanacloud/sap/opu/odata/sap/API_SALES_ORDER_SRV, its address on
api.sap.com), reached with the hub's API key in the APIKey header. The key is
PROVISA_SAP_SANDBOX_API_KEY: the main checkout's .env for a local run, the repository secret of
that name in CI (the warehouse lane). Without it the test fails, naming the variable; it never
skips.

The source is saved as the SAP form saves it -- an OData source whose hints name the brand, its
service picked from the system's catalog -- through the admin save path; its code is read by the
real Python reader and served by a real host process. The sandbox is never written to.
"""

# Requirements: REQ-2192, REQ-1923
from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

from provisa.codesource import source as code_source
from provisa.codesource import worker as w
from provisa.codesource.arrow_rows import row_schema, schema_text
from tests.fixtures.sap_gateway.vault import org_vault

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_sap_sandbox,
    pytest.mark.requires_warehouse,
]

KEY_VAR = "PROVISA_SAP_SANDBOX_API_KEY"
SYSTEM = "https://sandbox.api.sap.com/s4hanacloud"
SERVICE = f"{SYSTEM}/sap/opu/odata/sap/API_SALES_ORDER_SRV"
_SOURCE = "sap-sandbox"


@pytest.fixture
def api_key() -> str:
    key = os.environ.get(KEY_VAR, "")
    if not key.strip():
        pytest.fail(
            f"{KEY_VAR} is not set: the SAP Business Accelerator Hub sandbox's API key (the main "
            "checkout's .env locally, the repository secret of that name in CI)"
        )
    return key


@pytest.fixture
def saving(tmp_path, monkeypatch):
    from provisa.api.app import state
    from provisa.core import org_files
    from provisa.core.models import GraphQLRemoteConfig

    monkeypatch.setattr(org_files, "data_dir", lambda: tmp_path / "data")
    (tmp_path / "data" / "orgs" / "acme" / "code" / "builtin" / _SOURCE).mkdir(parents=True)
    ctx = code_source.Context(
        cache_root=tmp_path / "cache",
        registries=[],
        egress=[],
        admin_db=None,
        org_id="acme",
        model_db=None,
        bundles=tmp_path / "cache" / "code-bundles",
    )

    async def _context(_state):
        return ctx

    monkeypatch.setattr(code_source, "context_for", _context)
    monkeypatch.setattr(code_source, "_prepared", {})
    monkeypatch.setattr(state, "config", SimpleNamespace(graphql_remote=GraphQLRemoteConfig()))
    org_vault(monkeypatch)  # the key is read through the services (REQ-2267)
    yield ctx
    w.pool.stop_source(_SOURCE)


def _auth() -> dict:
    return {"type": "header", "header": "APIKey", "token": "${env:" + KEY_VAR + "}"}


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


async def test_the_sandbox_lists_its_services_and_reads_sales_orders(api_key, saving, monkeypatch):
    from provisa.api.admin import sap_source_admin as admin
    from provisa.api.admin._code_source_registration import record_code
    from provisa.api.admin.schema_common import _preset_odata_brand_if_needed

    # The catalog lists the sales order service, at the address the source reads.
    services = await admin.list_services(
        admin.SapServicesInput(
            system_url=SYSTEM, auth_type="header", header="APIKey", token="${env:" + KEY_VAR + "}"
        )
    )
    picked = next(s for s in services if s.name == "API_SALES_ORDER_SRV")
    assert picked.url == SERVICE

    form = SimpleNamespace(
        id=_SOURCE,
        type="odata",
        path=picked.url,
        federation_hints_json=json.dumps({"brand": "sap"}),
        mapping_json=json.dumps({"system_url": SYSTEM, "auth": _auth()}),
    )
    assert _preset_odata_brand_if_needed(form) is None
    mapping = json.loads(form.mapping_json)
    refusal = await record_code(_SOURCE, "odata", mapping, form.path, base_url=None)
    assert refusal is None, refusal and refusal.message
    source = SimpleNamespace(id=_SOURCE, type=SimpleNamespace(value="odata"), mapping=mapping)

    async def _sources(_state):
        return [source]

    monkeypatch.setattr("provisa.federation.registry_view.registered_sources", _sources)
    ready = await code_source.prepare(_SOURCE, "odata", mapping, saving)
    assert "A_SalesOrder" in {e.name for e in ready.manifest.exports if e.kind == "table"}
    # SAP's attributes seeded the settings: a sales order is created, changed and deleted.
    assert mapping["writes"]["A_SalesOrder"] == {"insert": True, "update": True, "delete": True}

    columns = ["SalesOrder", "SoldToParty", "TotalNetAmount", "TransactionCurrency"]
    first = _rows(ready, "A_SalesOrder", {"limit": 5, "columns": columns})
    assert 0 < len(first) <= 5
    assert all(r["SalesOrder"] for r in first)
    party = first[0]["SoldToParty"]
    filtered = _rows(
        ready,
        "A_SalesOrder",
        {
            "filters": [{"column": "SoldToParty", "op": "eq", "value": party}],
            "limit": 3,
            "columns": columns,
        },
    )
    assert filtered and all(r["SoldToParty"] == party for r in filtered)
