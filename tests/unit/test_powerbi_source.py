# Copyright (c) 2026 Kenneth Stott
# Canary: 4f8e2c1a-7b36-4d59-91a0-c6d3e8b5f270
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2495: the Power BI source reads its workspaces, semantic models (tables, columns, measures
with their DAX, relationships), reports, dashboards and activity log through the REST, admin
scanner and Fabric APIs as a service principal, against a recorded API fixture."""

# Requirements: REQ-2495
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from provisa.discovery.bi_model import Backing
from provisa.powerbi import api
from provisa.powerbi.code_source import (
    ACTIVITY_LOG,
    ACTIVITY_TABLE,
    ConfigRefused,
    configuration,
    declared_secrets,
    load_config,
    write_code,
)
from provisa.powerbi.scan import TABLES, backing, snapshot

RECORDING = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "powerbi" / "recorded_api.json").read_text()
)
API = "https://api.powerbi.com/v1.0/myorg"
FABRIC = "https://api.fabric.microsoft.com/v1"
TOKEN_URL = "https://login.microsoftonline.com/contoso.onmicrosoft.com/oauth2/v2.0/token"
NOW = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)


class Replay:
    """The recorded API, answering each documented call; it notes every call it answers."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.scopes: list[str] = []
        self.hosts: list[str] = []
        self.continued: list[str] = []
        self._status = iter(RECORDING["scanStatus"])
        self._pages = {day: iter(pages) for day, pages in RECORDING["activityevents"].items()}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        path = request.url.path
        self.calls.append((request.method, path))
        self.hosts.append(request.url.host)
        if url.startswith(TOKEN_URL):
            form = parse_qs(request.content.decode())
            assert form["grant_type"] == ["client_credentials"]
            assert form["client_secret"] == ["s3cret"]
            self.scopes.append(form["scope"][0])
            return httpx.Response(200, json=RECORDING["token"])
        assert request.headers["Authorization"] == "Bearer recorded-token"
        if path.endswith("/admin/workspaces/getInfo"):
            assert json.loads(request.content) == {"workspaces": [RECORDING["workspace_id"]]}
            query = parse_qs(urlsplit(url).query)
            assert query["datasetSchema"] == ["True"] and query["datasetExpressions"] == ["True"]
            return httpx.Response(202, json=RECORDING["getInfo"])
        if "/admin/workspaces/scanStatus/" in path:
            return httpx.Response(200, json=next(self._status))
        if "/admin/workspaces/scanResult/" in path:
            return httpx.Response(200, json=RECORDING["scanResult"])
        if path.endswith("/getDefinition"):
            assert parse_qs(urlsplit(url).query)["format"] == ["TMSL"]
            return httpx.Response(202, headers=RECORDING["getDefinition"]["accepted"])
        if path.endswith("/result"):
            return httpx.Response(200, json=RECORDING["getDefinition"]["result"])
        if "/v1/operations/" in path:
            return httpx.Response(200, json=RECORDING["getDefinition"]["operation"])
        if path.endswith("/admin/activityevents"):
            query = parse_qs(urlsplit(url).query)
            if "continuationToken" in query:
                self.continued.append(request.url.query.decode())
                return httpx.Response(200, json=next(self._pages["2026-12-25"]))
            day = query["startDateTime"][0].strip("'")[:10]
            assert query["endDateTime"][0] == f"'{day}T23:59:59.999Z'"
            return httpx.Response(200, json=next(self._pages[day]))
        raise AssertionError(f"no recorded answer for {request.method} {url}")


def _settings() -> api.Settings:
    return api.Settings(
        api_url=API,
        fabric_url=FABRIC,
        token_url=TOKEN_URL,
        client_id="app-id",
        client_secret="s3cret",
        workspaces=(RECORDING["workspace_id"],),
        activity_days=2,
    )


async def _read() -> tuple[Replay, object]:
    replay = Replay()
    waits: list[float] = []

    async def pause(seconds: float) -> None:
        waits.append(seconds)

    async with httpx.AsyncClient(transport=httpx.MockTransport(replay)) as client:
        result, definitions, events = await api.read(client, _settings(), NOW, pause)
    return replay, snapshot("pbi", result, definitions, events)


@pytest.mark.asyncio
async def test_signs_in_as_the_service_principal_for_power_bi_and_fabric() -> None:
    replay, _snap = await _read()
    assert replay.scopes == [api.POWER_BI_SCOPE, api.FABRIC_SCOPE]


@pytest.mark.asyncio
async def test_scanner_is_started_followed_and_fetched() -> None:
    replay, _snap = await _read()
    paths = [p for _m, p in replay.calls]
    scan_status = [p for p in paths if "/scanStatus/" in p]
    assert len(scan_status) == 2  # Running, then Succeeded
    assert any(p.endswith("/scanResult/e7d03602-4873-4760-b37e-1563ef5358e3") for p in paths)


@pytest.mark.asyncio
async def test_the_activity_logs_next_page_is_asked_for_at_the_sources_own_address() -> None:
    """Power BI names it at a regional host. The token is sent as it was given (it is
    percent-encoded already), quoted, and with no date range."""
    replay, snap = await _read()
    first = RECORDING["activityevents"]["2026-12-25"][0]
    assert "analysis.windows.net" in first["continuationUri"]
    assert set(replay.hosts) == {
        "login.microsoftonline.com",
        "api.powerbi.com",
        "api.fabric.microsoft.com",
    }
    (query,) = replay.continued
    assert query.replace("%27", "'") == f"continuationToken='{first['continuationToken']}'"
    assert len(snap.rows["activity_events"]) == 3


@pytest.mark.asyncio
async def test_every_table_is_served() -> None:
    _replay, snap = await _read()
    assert set(snap.rows) == set(TABLES)
    for name, rows in snap.rows.items():
        columns = {c for c, _ in TABLES[name][0]}
        for row in rows:
            assert set(row) == columns, name


@pytest.mark.asyncio
async def test_workspaces_models_reports_and_dashboards() -> None:
    _replay, snap = await _read()
    assert [w["name"] for w in snap.rows["workspaces"]] == ["Sales Analytics"]
    assert [m["name"] for m in snap.rows["semantic_models"]] == ["Sales Model"]
    assert [r["name"] for r in snap.rows["reports"]] == ["Revenue by Customer"]
    assert snap.rows["reports"][0]["semantic_model_id"] == RECORDING["dataset_id"]
    assert [d["name"] for d in snap.rows["dashboards"]] == ["Sales Overview"]


@pytest.mark.asyncio
async def test_tables_columns_and_measures_with_their_dax() -> None:
    _replay, snap = await _read()
    tables = {t["name"]: t for t in snap.rows["model_tables"]}
    assert set(tables) == {"Sales", "Customers", "Targets"}
    assert (tables["Sales"]["backing_server"], tables["Sales"]["backing_table"]) == (
        "sql.contoso.com",
        "Sales",
    )
    assert tables["Targets"]["unresolved"] == "its source expression names no database table"
    columns = {(c["table_name"], c["name"]): c for c in snap.rows["model_columns"]}
    assert columns[("Customers", "Customer Name")]["source_column"] == "name"
    assert columns[("Customers", "Customer Name")]["description"] == "The customer's legal name"
    measures = {m["name"]: m for m in snap.rows["measures"]}
    assert measures["Total Revenue"]["expression"] == "SUM(Sales[Amount])"
    assert measures["Total Revenue"]["description"] == "Revenue from every order line"


@pytest.mark.asyncio
async def test_relationships_from_the_tmsl_definition() -> None:
    _replay, snap = await _read()
    rels = {r["name"]: r for r in snap.rows["relationships"]}
    sales = rels["5c4a3b2e-1d0f-4e9a-8b7c-6d5e4f3a2b1c"]
    assert (sales["from_table"], sales["to_table"], sales["cardinality"]) == (
        "Sales",
        "Customers",
        "many-to-one",
    )
    assert sales["is_active"] is True
    assert rels["Sales-Targets"]["is_active"] is False


@pytest.mark.asyncio
async def test_activity_log_read_day_by_day_and_page_by_page() -> None:
    _replay, snap = await _read()
    events = snap.rows["activity_events"]
    assert [e["user_id"] for e in events] == [
        "john@contoso.com",
        "ana@contoso.com",
        "ana@contoso.com",
    ]
    assert {e["activity"] for e in events} == {"ViewReport", "ViewDashboard"}


@pytest.mark.asyncio
async def test_models_for_discovery() -> None:
    _replay, snap = await _read()
    (model,) = snap.models
    assert model.source_id == "pbi" and model.name == "Sales Model"
    customers = model.table("Customers")
    assert customers is not None
    # Read through the model's shared expression Customers_Shared.
    assert customers.backing == Backing(
        "Sql.Database", "sql.contoso.com", "SalesDB", "dbo", "Customers"
    )
    assert {m.name for m in model.measures} == {"Total Revenue", "Revenue YoY", "Order Count"}
    assert [(r.from_table, r.to_table) for r in model.relationships] == [
        ("Sales", "Customers"),
        ("Sales", "Targets"),
    ]


def test_a_native_query_names_no_table() -> None:
    expression = 'let Source = Value.NativeQuery(Sql.Database("s", "d"), "select 1") in Source'
    assert backing(expression, {}) == "its source is a native query, which names no one table"


def test_a_failed_scan_is_refused_by_name() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/getInfo"):
            return httpx.Response(202, json={"id": "s1", "status": "NotStarted"})
        return httpx.Response(200, json={"id": "s1", "status": "Failed"})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            await api.scan(client, _settings(), "t", _no_pause)

    import asyncio

    with pytest.raises(api.PowerBIRefused, match="scan s1 ended Failed"):
        asyncio.run(run())


async def _no_pause(_seconds: float) -> None:
    return None


def test_activity_days_are_those_power_bi_keeps() -> None:
    with pytest.raises(ValueError, match="Power BI keeps 1 to 28 days"):
        api.Settings(API, FABRIC, TOKEN_URL, "a", "s", ("w",), 29)


_MAPPING = {
    "fabric_url": FABRIC,
    "auth": {
        "type": "oauth2_client_credentials",
        "token_url": TOKEN_URL,
        "client_id": "app-id",
        "client_secret": "${secret:PBI_SECRET}",
    },
    "workspaces": [RECORDING["workspace_id"]],
    "activity_days": 7,
}


def test_the_client_secret_is_a_declared_secret_never_written(tmp_path: Path) -> None:
    config = configuration("pbi", API + "/", _MAPPING)
    assert declared_secrets("pbi", _MAPPING["auth"]) == {"credential": "${secret:PBI_SECRET}"}
    write_code(tmp_path, "pbi", config)
    written = (tmp_path / "powerbi_source.json").read_text()
    assert "PBI_SECRET" not in written
    assert load_config(tmp_path)["auth"]["client_secret"] == {"$secret": "credential"}
    assert load_config(tmp_path)["api_url"] == API
    assert (tmp_path / "powerbi_source.py").is_file()


def test_a_secret_given_as_a_value_is_refused() -> None:
    from provisa.codesource.bundle import BundleRefused

    with pytest.raises(BundleRefused):
        configuration("pbi", API, {**_MAPPING, "auth": {**_MAPPING["auth"], "client_secret": "x"}})


def test_signing_in_is_a_service_principal() -> None:
    with pytest.raises(ConfigRefused, match="service principal"):
        configuration("pbi", API, {**_MAPPING, "auth": {"type": "bearer", "token": "${env:T}"}})


def test_the_activity_table_is_a_usage_log_keeping_the_power_bi_user() -> None:
    from provisa.core.table_log import TableLog

    log = TableLog(**ACTIVITY_LOG)
    assert log.kind == "usage"
    assert log.mapping["end_user"] == "user_id"
    columns = [c for c, _ in TABLES[ACTIVITY_TABLE][0]]
    assert log.columns() <= set(columns)
