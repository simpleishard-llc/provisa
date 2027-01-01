# Copyright (c) 2026 Kenneth Stott
# Canary: 9b2e6d41-7c08-4a5f-8e13-d4f0a6c2b97e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Publishing a product sends its profile results to a catalog that takes table and column
profiles, as it sends its data-quality results (REQ-1953).

Each member's latest profile goes as the role the catalog is published as reads it (REQ-2152,
REQ-2180 A PROFILE SHOWN IS SANITIZED): a column that role is not served is not profiled, and a
masked one carries its counts and no value.
"""

# Requirements: REQ-1953, REQ-2180, REQ-2152

from __future__ import annotations

import dataclasses
import types

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from provisa.api.metadata_export import build_snapshot
from provisa.api.metadata_export import publishing
from provisa.api.metadata_export.datahub import dataset_urn, to_proposals
from provisa.api.metadata_export.model import ColumnProfile, MetadataSnapshot, TableProfile
from provisa.api.metadata_export.openmetadata import OpenMetadataExport, to_entities
from provisa.api.metadata_export.profiles import published_profiles, table_profile
from provisa.core.models import (
    Column,
    DataProduct,
    Domain,
    MetadataExportTarget,
    ProvisaConfig,
    Source,
    SourceType,
    Table,
)
from provisa.core.offer_profiles import Profile

TABLE_FQN = "wh.default.public.orders"
RUN_TIME = datetime(2026, 11, 20, 3, 0, tzinfo=UTC)
RUN_MS = int(RUN_TIME.timestamp() * 1000)


def _config() -> ProvisaConfig:
    return ProvisaConfig(
        sources=[Source(id="wh", type=SourceType.postgresql, description="Warehouse")],
        domains=[Domain(id="sales", description="Sales")],
        tables=[
            Table(
                source_id="wh",
                domain_id="sales",
                schema_name="public",
                table_name="orders",
                columns=[
                    Column(name="id", data_type="integer", visible_to=["analyst"]),
                    Column(name="email", data_type="varchar", visible_to=["analyst"]),
                ],
            )
        ],
        data_products=[
            DataProduct(
                id="customer_360",
                domain_id="sales",
                name="Customer 360",
                purpose="Unified customer view",
                tables=["wh.public.orders"],
            )
        ],
        roles=[],
    )


def _snapshot() -> MetadataSnapshot:
    return build_snapshot(_config(), org_id="acme", dialect="postgres", contexts={})


# The profile offer_profiles.latest returns, already sanitized for the reading role: ``email`` is
# masked to it (its values None, its counts kept), and ``secret`` names a column the catalog is not
# sent (a column of the profiled table the snapshot does not publish).
PROFILE = Profile(
    run={"run_id": "r7", "run_time": RUN_TIME.isoformat(), "row_count": 100, "status": "succeeded"},
    results={
        "columns": [
            {
                "column_name": "id",
                "physical_column": "id",
                "row_count": 100,
                "null_count": 0,
                "null_share": 0.0,
                "distinct_count": 100,
                "distinct_ratio": 1.0,
                "min_value": "1",
                "max_value": "100",
                "mean": 50.5,
                "stddev": 28.9,
                "variance": 833.25,
            },
            {
                "column_name": "email",
                "physical_column": "email",
                "row_count": 100,
                "null_count": 10,
                "null_share": 0.1,
                "distinct_count": 88,
                "distinct_ratio": None,
                "min_value": None,
                "max_value": None,
                "mean": None,
                "stddev": None,
                "variance": None,
            },
            {
                "column_name": "secret",
                "physical_column": "secret",
                "row_count": 100,
                "null_count": 0,
                "distinct_count": 3,
            },
        ],
        "frequent_values": [],
    },
)

EXPECTED = TableProfile(
    table=_snapshot().tables[0].ref,
    run_id="r7",
    run_time=RUN_TIME,
    row_count=100,
    columns=(
        ColumnProfile(
            name="id",
            row_count=100,
            null_count=0,
            null_share=0.0,
            distinct_count=100,
            distinct_ratio=1.0,
            min_value="1",
            max_value="100",
            mean=50.5,
            stddev=28.9,
            variance=833.25,
        ),
        ColumnProfile(
            name="email", row_count=100, null_count=10, null_share=0.1, distinct_count=88
        ),
    ),
)


def _profiled() -> MetadataSnapshot:
    snapshot = _snapshot()
    snapshot.profiles = [table_profile(snapshot.tables[0], PROFILE)]
    return snapshot


# -- what a catalog is sent ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_each_member_is_sent_its_latest_profile_as_the_role_reads_it():
    snapshot = _snapshot()
    asked: list[str] = []

    async def latest(table):
        asked.append(table.ref.fqn())
        return PROFILE

    assert await published_profiles(snapshot, latest) == [EXPECTED]
    assert asked == ["wh.public.orders"]


@pytest.mark.asyncio
async def test_a_member_with_no_profile_sends_none():
    async def latest(table):
        return None

    assert await published_profiles(_snapshot(), latest) == []


@pytest.mark.asyncio
async def test_a_table_in_no_product_is_not_profiled():
    snapshot = _snapshot()
    snapshot.tables = [dataclasses.replace(snapshot.tables[0], product_ids=())]

    async def latest(table):
        raise AssertionError(f"read the profile of {table.ref.fqn()}, a member of no product")

    assert await published_profiles(snapshot, latest) == []


def test_a_column_the_catalog_is_not_sent_is_not_profiled():
    snapshot = _snapshot()
    table = snapshot.tables[0]
    narrowed = dataclasses.replace(table, columns=[c for c in table.columns if c.name == "id"])
    assert [c.name for c in table_profile(narrowed, PROFILE).columns] == ["id"]


@pytest.mark.asyncio
async def test_a_profile_is_read_as_the_role_the_catalog_is_published_as(monkeypatch):
    from provisa.core import offer_profiles

    snapshot = _snapshot()
    conn = object()

    class _Db:
        @asynccontextmanager
        async def acquire(self):
            yield conn

    state = types.SimpleNamespace(model_db=_Db(), meta_roles={})
    calls: list[tuple[Any, ...]] = []

    async def _latest(c, s, table_id, roles):
        calls.append((c, s, table_id, roles))
        return PROFILE

    async def _ids(s):
        return {("wh", "public", "orders"): 7}

    monkeypatch.setattr(offer_profiles, "latest", _latest)
    monkeypatch.setattr(publishing, "_registered_ids", _ids)

    assert await publishing.entry_profiles(state, snapshot, "steward") == [EXPECTED]
    assert calls == [(conn, state, 7, frozenset({"steward"}))]


@pytest.mark.asyncio
async def test_an_entry_is_published_with_its_profiles(monkeypatch):
    snapshot = _snapshot()

    async def _reads_everything(state, role):
        return lambda table: None

    async def _profiles(state, published, role):
        assert role == "steward"
        assert [t.ref.fqn() for t in published.tables] == ["wh.public.orders"]
        return [EXPECTED]

    monkeypatch.setattr(publishing, "role_reader", _reads_everything)
    monkeypatch.setattr(publishing, "role_reach", lambda state, role: lambda domain_id: True)
    monkeypatch.setattr(publishing, "entry_profiles", _profiles)

    async def _ids(state):
        return {("wh", "public", "orders"): 7}

    async def _rules(state, published, role, ids):
        assert (role, ids) == ("steward", {("wh", "public", "orders"): 7})
        return []

    monkeypatch.setattr(publishing, "_registered_ids", _ids)
    monkeypatch.setattr(publishing, "entry_record_rules", _rules)

    entry = await publishing.for_entry(object(), snapshot, ["sales"], "steward")
    assert entry.profiles == [EXPECTED]


# -- OpenMetadata: the table-profile resource ------------------------------------------------------


def test_openmetadata_receives_the_table_and_column_profiles():
    entities = to_entities(_profiled())
    (profile,) = [e for e in entities if e.kind == "table_profile"]
    # After the table whose id addresses it.
    kinds = [e.kind for e in entities]
    assert kinds.index("table") < kinds.index("table_profile")
    assert profile.path == "/api/v1/tables/{id}/tableProfile"
    assert profile.for_table == TABLE_FQN
    assert profile.body == {
        "tableProfile": {"timestamp": RUN_MS, "columnCount": 2, "rowCount": 100},
        "columnProfile": [
            {
                "name": "id",
                "timestamp": RUN_MS,
                "valuesCount": 100,
                "nullCount": 0,
                "nullProportion": 0.0,
                "distinctCount": 100,
                "distinctProportion": 1.0,
                "min": "1",
                "max": "100",
                "mean": 50.5,
                "stddev": 28.9,
                "variance": 833.25,
            },
            # Masked to the catalog's role: its counts, no value.
            {
                "name": "email",
                "timestamp": RUN_MS,
                "valuesCount": 100,
                "nullCount": 10,
                "nullProportion": 0.1,
                "distinctCount": 88,
            },
        ],
    }


def test_openmetadata_receives_no_profile_for_a_member_never_profiled():
    assert [e for e in to_entities(_snapshot()) if e.kind == "table_profile"] == []


def _target() -> MetadataExportTarget:
    return MetadataExportTarget(
        id="catalog",
        provider="openmetadata",
        endpoint="https://catalog.example/",
        timeout_seconds=5,
    )


def _mock(monkeypatch, *, table_status: int = 200) -> list[tuple[str, Any]]:
    puts: list[tuple[str, Any]] = []

    async def _put(self, url: str, json: Any = None, headers: Any = None, params: Any = None):
        puts.append((url, json))
        request = httpx.Request("PUT", url)
        if "/assets/" in url:
            return httpx.Response(200, json={"status": "success"}, request=request)
        body = dict(json)
        if url.endswith("/tables"):
            if table_status >= 400:
                return httpx.Response(table_status, text="refused", request=request)
            body["id"] = "table-uuid-1"
            body["fullyQualifiedName"] = TABLE_FQN
        elif url.endswith("/users"):
            body["id"] = f"user-uuid-{json['name']}"
        return httpx.Response(200, json=body, request=request)

    async def _post(self, url: str, json: Any = None, headers: Any = None):
        return httpx.Response(200, json=dict(json), request=httpx.Request("POST", url))

    async def _get(self, url: str, params: Any = None, headers: Any = None):
        if url.endswith("/dataProducts/name/customer_360/assets"):
            return httpx.Response(200, json={"data": []}, request=httpx.Request("GET", url))
        return httpx.Response(404, text="not found", request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "put", _put)
    monkeypatch.setattr(httpx.AsyncClient, "post", _post)
    monkeypatch.setattr(httpx.AsyncClient, "get", _get)
    return puts


@pytest.mark.asyncio
async def test_publishing_sends_the_profile_to_the_tables_profile_resource(monkeypatch):
    puts = _mock(monkeypatch)

    result = await OpenMetadataExport(_target()).publish(_profiled())

    assert result.ok, result.errors
    sent = [(u, b) for u, b in puts if u.endswith("/tableProfile")]
    assert [u for u, _ in sent] == [
        "https://catalog.example/api/v1/tables/table-uuid-1/tableProfile"
    ]
    assert sent[0][1]["tableProfile"]["rowCount"] == 100
    assert result.published["table_profile"] == 1


@pytest.mark.asyncio
async def test_a_profile_whose_table_failed_is_reported_not_sent(monkeypatch):
    puts = _mock(monkeypatch, table_status=500)

    result = await OpenMetadataExport(_target()).publish(_profiled())

    assert not [u for u, _ in puts if u.endswith("/tableProfile")]
    assert any(
        e.message.startswith("table_profile ") and "was not upserted" in e.message
        for e in result.errors
    )


# -- DataHub: the datasetProfile aspect ------------------------------------------------------------


def test_datahub_receives_the_table_and_column_profiles():
    snapshot = _profiled()
    (proposal,) = [p for p in to_proposals(snapshot) if p.aspect_name == "datasetProfile"]
    assert proposal.entity_type == "dataset"
    assert proposal.urn == dataset_urn(snapshot.tables[0].ref)
    assert proposal.aspect == {
        "timestampMillis": RUN_MS,
        "columnCount": 2,
        "rowCount": 100,
        "fieldProfiles": [
            {
                "fieldPath": "id",
                "uniqueCount": 100,
                "uniqueProportion": 1.0,
                "nullCount": 0,
                "nullProportion": 0.0,
                "min": "1",
                "max": "100",
                "mean": "50.5",
                "stdev": "28.9",
            },
            # Masked to the catalog's role: its counts, no value.
            {"fieldPath": "email", "uniqueCount": 88, "nullCount": 10, "nullProportion": 0.1},
        ],
    }


def test_datahub_receives_no_profile_for_a_member_never_profiled():
    assert [p for p in to_proposals(_snapshot()) if p.aspect_name == "datasetProfile"] == []
