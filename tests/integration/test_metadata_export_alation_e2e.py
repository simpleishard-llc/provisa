# Copyright (c) 2026 Kenneth Stott
# Canary: f296cfd4-bcba-4623-9824-98ea6af769e3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2330 e2e: a Provisa server publishes its model to a real Alation instance.

Given an Alation instance, when the model is exported to it, then its tables, columns and
descriptions appear in Alation. The target is saved and published through the admin API, and the
virtual data sources, tables, columns, governance tags and lineage are read back through Alation's
own API, not through the adapter.

Create, test, destroy (REQ-254): the org is named for the run, so every data source and dataflow
the publish makes is the run's alone. Teardown runs however the test ends: it takes the run's
objects off their tags, deletes its dataflows and data sources, reads the instance again and fails
if any is still there.

The instance is the one ALATION_URL names, signed in to as the user ALATION_USER_ID with
ALATION_REFRESH_TOKEN. Without them the test fails, never skips. The project has no Alation
instance yet, so the test carries requires_alation, a marker no CI lane selects
(scripts/ci/run_lane.py NO_CI_LANE), and the provider is marked beta until a run passes.
"""

# Requirements: REQ-2330, REQ-2119, REQ-254

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import quote

import httpx
import pytest

from tests.integration.metadata_export_server import (
    ORDERS_AMOUNT_DESCRIPTION,
    SCHEMA,
    SOURCE,
    VIEW,
    publish,
    published_server,
    refused,
)
from tests.workflow_log import masked

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_alation,
    pytest.mark.asyncio(loop_scope="session"),
]

_SETTINGS = ("ALATION_URL", "ALATION_USER_ID", "ALATION_REFRESH_TOKEN")
_JOB_SECONDS = 300
_PAGE = 100


def _settings() -> dict[str, str]:
    missing = [name for name in _SETTINGS if not os.environ.get(name)]
    assert not missing, f"the Alation e2e needs {', '.join(missing)}"
    return {name: os.environ[name] for name in _SETTINGS}


@contextmanager
def _alation(settings: dict[str, str]) -> Iterator[httpx.Client]:
    """A client of the instance, signed in."""
    with httpx.Client(base_url=settings["ALATION_URL"].rstrip("/"), timeout=60) as http:
        made = http.post(
            "/integration/v1/createAPIAccessToken/",
            json={
                "refresh_token": settings["ALATION_REFRESH_TOKEN"],
                "user_id": int(settings["ALATION_USER_ID"]),
            },
        )
        made.raise_for_status()
        http.headers["TOKEN"] = masked(made.json()["api_access_token"])
        yield http


def _listed(http: httpx.Client, path: str, **params: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    while True:
        page = http.get(path, params={**params, "limit": _PAGE, "skip": len(items)})
        page.raise_for_status()
        if not page.json():
            return items
        items.extend(page.json())


def _data_sources(http: httpx.Client, org: str) -> dict[str, dict[str, Any]]:
    """The run's virtual data sources, by the Provisa source each holds."""
    listed = http.get(
        "/integration/v1/datasource/",
        params={"include_undeployed": "true", "include_hidden": "true"},
    )
    listed.raise_for_status()
    prefix = f"Provisa/{org}/"
    return {
        d["title"].removeprefix(prefix): d for d in listed.json() if d["title"].startswith(prefix)
    }


def _dataflows(http: httpx.Client, org: str) -> dict[str, Any]:
    found = http.get(
        "/integration/v2/dataflow/",
        params={"keyField": "external_id", "external_id__startswith": f"api/provisa/{org}/"},
    )
    found.raise_for_status()
    return found.json()


def _objects(http: httpx.Client, data_source: int) -> set[tuple[str, int]]:
    """The tables and columns of a data source, as a tag names them."""
    tables = _listed(http, "/integration/v2/table/", ds_id=data_source)
    columns = _listed(http, "/integration/v2/column/", ds_id=data_source)
    return {("table", t["id"]) for t in tables} | {("attribute", c["id"]) for c in columns}


def _tagged(http: httpx.Client) -> dict[str, set[tuple[str, int]]]:
    """What carries each provisa_* tag of the instance."""
    held = {}
    for tag in _listed(http, "/integration/tag/"):
        if tag["name"].startswith("provisa_"):
            rows = _listed(http, f"/integration/tag/{quote(tag['name'], safe='')}/subject/")
            held[tag["name"]] = {(r["subject"]["otype"], int(r["subject"]["id"])) for r in rows}
    return held


def _finish(http: httpx.Client, response: httpx.Response) -> None:
    response.raise_for_status()
    deadline = time.monotonic() + _JOB_SECONDS
    while True:
        job = http.get(
            "/api/v1/bulk_metadata/job/", params={"id": response.json()["job_id"]}
        ).raise_for_status()
        if job.json()["status"] != "running":
            assert job.json()["status"] == "successful", job.text
            return
        assert time.monotonic() < deadline, job.text
        time.sleep(1)


def _tear_down(settings: dict[str, str], org: str) -> list[str]:
    """Delete everything the run published, every delete attempted; what failed, then what the
    instance still holds of the run's."""
    problems: list[str] = []
    with _alation(settings) as http:
        sources = _data_sources(http, org)
        ours = {("data", int(d["id"])) for d in sources.values()}
        for source in sources.values():
            ours |= _objects(http, source["id"])
        for name, subjects in _tagged(http).items():
            for otype, oid in subjects & ours:
                gone = http.delete(
                    f"/integration/tag/{quote(name, safe='')}/subject/{otype}/{oid}/"
                )
                if gone.is_error:
                    problems.append(f"untag {otype} {oid} from {name}: {gone.text[:300]}")
        flows = [f["external_id"] for f in _dataflows(http, org)["dataflow_objects"]]
        if flows:
            try:
                _finish(
                    http,
                    http.request(
                        "DELETE",
                        "/integration/v2/dataflow/",
                        params={"keyField": "external_id"},
                        json=flows,
                    ),
                )
            except (httpx.HTTPError, AssertionError) as exc:
                problems.append(f"delete dataflows {flows}: {exc}")
        for source in sources.values():
            gone = http.delete(f"/integration/v1/datasource/{source['id']}/")
            if gone.is_error:
                problems.append(f"delete data source {source['title']}: {gone.text[:300]}")
        problems += [f"left: data source {name}" for name in _data_sources(http, org)]
        left = _dataflows(http, org)["dataflow_objects"]
        problems += [f"left: dataflow {f['external_id']}" for f in left]
    return problems


@pytest.fixture(scope="module")
async def published():
    """The run's model published, as Alation then holds it; deleted and read back after."""
    settings = _settings()
    org = f"mdx_alation_{uuid.uuid4().hex[:8]}"
    try:
        async with published_server(org) as client:
            result = await publish(
                client,
                {
                    "provider": "alation",
                    "endpoint": settings["ALATION_URL"],
                    "auth_mode": "basic",
                    "username": settings["ALATION_USER_ID"],
                    "token": settings["ALATION_REFRESH_TOKEN"],
                    "timeout_seconds": _JOB_SECONDS,
                },
            )
        with _alation(settings) as http:
            sources = _data_sources(http, org)
            held = {}
            for name, source in sources.items():
                tables = {
                    t["id"]: t for t in _listed(http, "/integration/v2/table/", ds_id=source["id"])
                }
                for table in tables.values():
                    held[(name, table["name"])] = {**table, "columns": {}}
                for column in _listed(http, "/integration/v2/column/", ds_id=source["id"]):
                    owner = tables[column["table_id"]]["name"]
                    held[(name, owner)]["columns"][column["name"]] = column
            yield result, sources, held, _tagged(http), _dataflows(http, org)
    finally:
        problems = _tear_down(settings, org)
        assert not problems, "the run left the Alation instance unclean (REQ-254):\n" + "\n".join(
            problems
        )


async def test_the_publish_reports_no_refusal(published):
    result = published[0]
    assert result["ok"], refused(result)


async def test_each_source_is_a_virtual_data_source_with_its_description(published):
    source = published[1][SOURCE]
    assert source["is_virtual"] is True
    assert "Sales warehouse" in source["description"]


async def test_the_tables_columns_and_descriptions_appear_in_alation(published):
    held = published[2]
    orders, customers = held[(SOURCE, "orders")], held[(SOURCE, "customers")]
    assert orders["schema_name"] == SCHEMA
    # Alation keeps a description as rich text, so it is read for the text it holds.
    assert "Orders placed" in orders["description"]
    assert "Customers of the shop" in customers["description"]
    assert set(orders["columns"]) == {"id", "customer_id", "amount", "region", "ssn", "margin"}
    assert ORDERS_AMOUNT_DESCRIPTION in orders["columns"]["amount"]["description"]
    assert "Full name" in customers["columns"]["name"]["description"]
    (view,) = [t for (_, name), t in held.items() if name == VIEW]
    assert view["table_type"] == "VIEW" and set(view["columns"]) == {"id", "net"}


async def test_the_governance_signals_are_tags_on_what_they_govern(published):
    held, tags = published[2], published[3]
    orders = held[(SOURCE, "orders")]
    assert ("attribute", orders["columns"]["ssn"]["id"]) in tags["provisa_masked"]
    assert ("table", orders["id"]) in tags["provisa_rls_restricted"]


async def test_the_views_column_lineage_is_in_alation(published):
    flows = published[4]
    (flow,) = flows["dataflow_objects"]
    assert flow["external_id"].endswith(f".{VIEW}")
    ends = {
        (source["key"].split(".")[-2], target["key"].split(".")[-1])
        for path in flows["paths"]
        for source in path[0]
        for target in path[-1]
    }
    assert ("orders", "net") in ends
