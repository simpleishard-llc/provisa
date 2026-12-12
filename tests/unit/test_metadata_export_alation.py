# Copyright (c) 2026 Kenneth Stott
# Canary: 88a383a1-c1d9-4680-ab17-b66e596015b2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2330: the Alation export target, against a stand-in that keeps Alation's documented rules.

The stand-in holds data sources, schemas, tables, columns, tags and dataflows, and answers as the
public API reference says each call does: a POST sets a field it leaves out to its default, a PATCH
keeps it, both answer with a job whose refusals sit inside a successful result, a listing is paged.
It shapes requests; it is no proof that Alation itself accepts them, which is the end-to-end test's
(tests/integration/test_metadata_export_alation_e2e.py)."""

# Requirements: REQ-2330, REQ-1071, REQ-1389

from __future__ import annotations

import json
import re
from dataclasses import replace
from typing import Any
from urllib.parse import unquote

import httpx
import pytest

from provisa.api.metadata_export import metadata_export
from provisa.api.metadata_export.model import EnvironmentStage
from provisa.core.models import MetadataExportTarget
from tests.integration.metadata_export_fixture import MASK_PATTERN, RLS_FILTER, governed_snapshot

pytestmark = pytest.mark.unit

_DEFAULTS = {"title": "", "description": "", "custom_fields": []}


def target(**fields: Any) -> MetadataExportTarget:
    settings = {"auth_mode": "api_key", "api_key": "access-token", **fields}
    return MetadataExportTarget(
        id="catalog",
        provider="alation",
        endpoint="https://alation.example",
        timeout_seconds=5,
        **settings,
    )


def _names(key: str) -> list[str]:
    """The parts of an object key: period-separated, a part with a period in it in quotes."""
    return [
        quoted.replace('\\"', '"') if quoted else plain.replace('\\"', '"')
        for quoted, plain in re.findall(r'"((?:[^"\\]|\\.)*)"(?:\.|$)|([^.]+)(?:\.|$)', key)
    ]


class Alation:
    """An Alation instance, as far as the export reaches it."""

    def __init__(self) -> None:
        self.ids = iter(range(1, 10_000))
        self.sources: dict[int, dict[str, Any]] = {}
        self.objects: dict[str, dict[int, dict[str, Any]]] = {
            "schema": {},
            "table": {},
            "column": {},
        }
        self.tags: dict[str, set[tuple[str, int]]] = {}
        self.dataflows: dict[str, dict[str, Any]] = {}
        self.paths: list[Any] = []
        self.jobs: dict[int, dict[str, Any]] = {}
        self.refuse: set[str] = set()
        self.calls: list[tuple[str, str, Any]] = []
        self.tokens: set[str] = set()

    def named(self, kind: str, *names: str) -> dict[str, Any]:
        (row,) = [o for o in self.objects[kind].values() if o["path"] == list(names)]
        return row

    def _job(self, errors: list[str]) -> httpx.Response:
        job_id = next(self.ids)
        self.jobs[job_id] = {"reads": 0, "errors": errors}
        return httpx.Response(202, json={"job_id": job_id})

    def _job_status(self, job_id: int) -> httpx.Response:
        job = self.jobs[job_id]
        job["reads"] += 1
        if job["reads"] == 1:
            return httpx.Response(200, json={"status": "running", "msg": "", "result": None})
        result = {"error_objects": job["errors"], "error": ""}
        return httpx.Response(
            200,
            json={"status": "successful", "msg": "Job finished", "result": json.dumps(result)},
        )

    def _create(self, kind: str, data_source: int, sent: list[dict[str, Any]]) -> httpx.Response:
        errors = []
        for item in sent:
            source, *path = _names(item["key"])
            if path[-1] in self.refuse:
                errors.append(f"Key: {item['key']}. refused")
                continue
            assert int(source) == data_source
            row = {**_DEFAULTS, **item, "id": next(self.ids), "name": path[-1], "path": path}
            row["ds_id"] = data_source
            if kind == "table":
                assert any(s["name"] == path[0] for s in self.objects["schema"].values())
                row["schema_name"] = path[0]
            if kind == "column":
                row["table_id"] = self.named("table", *path[:2])["id"]
            self.objects[kind][row["id"]] = row
        return self._job(errors)

    def _tagged(self, request: httpx.Request, path: str, body: Any) -> httpx.Response:
        if path == "/integration/tag/":
            return httpx.Response(200, json=self._page(request, [{"name": n} for n in self.tags]))
        name, _, rest = path.removeprefix("/integration/tag/").partition("/subject/")
        name = unquote(name)
        if request.method == "POST":
            self.tags.setdefault(name, set()).add((body["otype"], body["oid"]))
            return httpx.Response(200, json={"name": name})
        if request.method == "DELETE":
            otype, oid, _ = rest.split("/")
            self.tags[name].remove((otype, int(oid)))
            return httpx.Response(204)
        subjects = [{"subject": {"otype": t, "id": i}} for t, i in sorted(self.tags[name])]
        return httpx.Response(200, json=self._page(request, subjects))

    @staticmethod
    def _page(request: httpx.Request, rows: list[Any]) -> list[Any]:
        # Pages of two, whatever was asked: an instance may cap its page size.
        skip = int(request.url.params["skip"])
        return rows[skip : skip + 2]

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode().split("?")[0]
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, path, body))
        if path == "/integration/v1/createAPIAccessToken/":
            assert body == {"refresh_token": "refresh", "user_id": 7}
            return httpx.Response(200, json={"api_access_token": "made-from-refresh"})
        self.tokens.add(request.headers["TOKEN"])
        if path == "/api/v1/bulk_metadata/job/":
            return self._job_status(int(request.url.params["id"]))
        if path.startswith("/integration/v1/datasource/"):
            if request.method == "GET":
                return httpx.Response(200, json=list(self.sources.values()))
            if request.method == "POST":
                row = {**body, "id": next(self.ids)}
                self.sources[row["id"]] = row
                return httpx.Response(201, json=row)
            row = self.sources[int(path.split("/")[-2])]
            row.update(body)
            return httpx.Response(200, json=row)
        if path.startswith("/integration/tag/"):
            return self._tagged(request, path, body)
        if path == "/integration/v2/dataflow/":
            self.dataflows.update({d["external_id"]: d for d in body["dataflow_objects"]})
            self.paths = body["paths"]
            return self._job([])
        kind = path.removeprefix("/integration/v2/").rstrip("/")
        data_source = int(request.url.params["ds_id"])
        if request.method == "GET":
            rows = [o for o in self.objects[kind].values() if o["ds_id"] == data_source]
            return httpx.Response(200, json=self._page(request, rows))
        if request.method == "POST":
            return self._create(kind, data_source, body)
        for item in body:
            self.objects[kind][item["id"]].update(item)
        return self._job([])


def serve(monkeypatch: pytest.MonkeyPatch, catalog: Alation) -> None:
    """Every httpx client of the export answered by ``catalog``, its jobs polled without waiting."""
    from provisa.api.metadata_export.alation import AlationExport

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(catalog.handle), **kw)
    )
    monkeypatch.setattr(AlationExport, "poll_seconds", 0.0)


@pytest.fixture
def catalog(monkeypatch) -> Alation:
    instance = Alation()
    serve(monkeypatch, instance)
    return instance


def _described():
    snapshot = governed_snapshot()
    orders = next(t for t in snapshot.tables if t.name == "orders")
    orders.description = "Orders placed"
    return snapshot


async def test_the_models_tables_columns_and_descriptions_appear_in_alation(catalog):
    result = await metadata_export(target()).publish(_described())
    assert result.ok, result.errors
    (source,) = catalog.sources.values()
    assert source["title"] == "Provisa/acme/wh" and source["is_virtual"] is True
    assert source["description"] == "Warehouse"
    assert {tuple(t["path"]) for t in catalog.objects["table"].values()} == {
        ("public", "orders"),
        ("public", "customers"),
        ("public", "order_totals"),
    }
    assert catalog.named("table", "public", "orders")["description"] == "Orders placed"
    amount = catalog.named("column", "public", "orders", "amount")
    assert amount["description"] == "Order total in cents"
    assert amount["column_type"] == "numeric"
    assert result.published["table"] == 3 and result.published["column"] == 9


async def test_a_second_publish_updates_in_place_and_keeps_what_a_steward_wrote(catalog):
    first = await metadata_export(target()).publish(_described())
    orders = catalog.named("table", "public", "orders")
    orders["title"], orders["custom_fields"] = "Steward's title", [{"field_id": 10001}]
    orders["description"] = "edited in Alation"
    before = {kind: set(rows) for kind, rows in catalog.objects.items()}
    catalog.calls.clear()

    again = metadata_export(target())
    again.stored_bindings = first.bindings
    result = await again.publish(_described())

    assert result.ok, result.errors
    assert {kind: set(rows) for kind, rows in catalog.objects.items()} == before
    assert len(catalog.sources) == 1
    assert orders["title"] == "Steward's title"
    assert orders["custom_fields"] == [{"field_id": 10001}]
    assert orders["description"] == "Orders placed"
    # Nothing is created, deleted or re-tagged when nothing changed; the dataflow is restated.
    assert {(m, p) for m, p, _ in catalog.calls if m in ("POST", "DELETE")} == {
        ("POST", "/integration/v2/dataflow/")
    }


async def test_a_data_source_is_found_by_its_binding_after_a_steward_renames_it(catalog):
    first = await metadata_export(target()).publish(_described())
    (source,) = catalog.sources.values()
    source["title"] = "Sales warehouse"
    again = metadata_export(target())
    again.stored_bindings = first.bindings
    assert (await again.publish(_described())).ok
    assert len(catalog.sources) == 1 and source["title"] == "Sales warehouse"


async def test_governance_and_environment_tags_are_synced_and_a_persons_are_kept(catalog):
    snapshot = replace(_described(), environment=EnvironmentStage(name="prod", stage="production"))
    result = await metadata_export(target()).publish(snapshot)
    assert result.ok, result.errors
    orders = ("table", catalog.named("table", "public", "orders")["id"])
    ssn = ("attribute", catalog.named("column", "public", "orders", "ssn")["id"])
    assert catalog.tags["provisa_masked"] == {ssn}
    assert catalog.tags["provisa_rls_restricted"] == {orders}
    assert orders in catalog.tags["provisa_stage:production"]
    assert len(catalog.tags["provisa_environment:prod"]) == 3

    catalog.tags["reviewed"] = {ssn}
    elsewhere = ("attribute", 9_999)
    catalog.tags["provisa_masked"].add(elsewhere)
    unmasked = replace(snapshot, governance_tags=[])
    assert (await metadata_export(target()).publish(unmasked)).ok
    assert catalog.tags["provisa_masked"] == {elsewhere}
    assert catalog.tags["provisa_rls_restricted"] == set()
    assert catalog.tags["reviewed"] == {ssn}


async def test_nothing_sent_carries_a_rule_body(catalog):
    await metadata_export(target()).publish(_described())
    sent = json.dumps([body for _, _, body in catalog.calls])
    assert json.dumps(MASK_PATTERN)[1:-1] not in sent and RLS_FILTER not in sent


async def test_column_lineage_is_a_dataflow_of_the_derived_table(catalog):
    await metadata_export(target()).publish(_described())
    (flow,) = catalog.dataflows.values()
    assert flow["external_id"] == "api/provisa/acme/wh.public.order_totals"
    assert "orders.amount * 2" in flow["content"]
    (source,) = catalog.sources
    key = f"{source}.public."
    assert [
        [{"otype": "column", "key": f"{key}orders.amount"}],
        [{"otype": "dataflow", "key": flow["external_id"]}],
        [{"otype": "column", "key": f"{key}order_totals.net"}],
    ] in catalog.paths


async def test_an_object_the_job_refuses_is_reported_and_not_bound(catalog):
    catalog.refuse = {"margin"}
    snapshot = _described()
    result = await metadata_export(target()).publish(snapshot)
    messages = [e.message for e in result.errors]
    assert any("margin. refused" in m for m in messages)
    assert "wh.public.orders.margin" in {e.asset.fqn() for e in result.errors}
    margin = next(c for c in snapshot.columns() if c.name == "margin")
    assert margin.semantic_uri not in result.bindings
    assert result.published["column"] == 8


async def test_a_readdressed_table_is_new_and_the_old_one_names_its_successor(catalog):
    snapshot = _described()
    first = await metadata_export(target()).publish(snapshot)
    orders = next(t for t in snapshot.tables if t.name == "orders")
    (source,) = catalog.sources
    old = catalog.named("table", "public", "orders")
    old["path"], old["name"] = ["public", "old_orders"], "old_orders"
    bindings = {**first.bindings, orders.semantic_uri: (str(old["id"]), f"{source}.public.old")}
    again = metadata_export(target())
    again.stored_bindings = bindings
    result = await again.publish(snapshot)
    assert result.ok, result.errors
    new = catalog.named("table", "public", "orders")
    assert result.bindings[orders.semantic_uri] == (str(new["id"]), f"{source}.public.orders")
    assert old["description"] == f"Superseded by {source}.public.orders ({orders.semantic_uri})."


async def test_two_virtual_data_sources_of_one_title_are_refused_by_name(catalog):
    for number in (501, 502):
        catalog.sources[number] = {"id": number, "title": "Provisa/acme/wh", "is_virtual": True}
    result = await metadata_export(target()).publish(_described())
    assert ["501" in e.message and "502" in e.message for e in result.errors] == [True]
    assert not catalog.objects["table"]


async def test_a_real_data_source_of_the_same_title_is_never_written(catalog):
    catalog.sources[501] = {"id": 501, "title": "Provisa/acme/wh", "is_virtual": False}
    assert (await metadata_export(target()).publish(_described())).ok
    assert len(catalog.sources) == 2
    assert all(t["ds_id"] != 501 for t in catalog.objects["table"].values())


def test_a_name_with_a_period_or_a_quote_is_written_as_alation_reads_it():
    from provisa.api.metadata_export.alation import object_key

    assert object_key("7", "HR.2017", "Employees", "First Name") == (
        '7."HR.2017".Employees.First Name'
    )
    assert object_key("3", "CORP_DW", 'REP"CLIENT') == '3.CORP_DW.REP\\"CLIENT'


async def test_an_access_token_is_sent_as_it_is(catalog):
    await metadata_export(target()).health()
    assert catalog.tokens == {"access-token"}


async def test_basic_makes_the_access_token_from_the_users_refresh_token(catalog):
    signed = target(auth_mode="basic", username="7", token="refresh")
    await metadata_export(signed).health()
    assert catalog.tokens == {"made-from-refresh"}


async def test_a_user_name_where_the_id_belongs_is_reported_and_nothing_is_sent(catalog):
    signed = target(auth_mode="basic", username="ada", token="refresh")
    result = await metadata_export(signed).publish(_described())
    assert ["'ada'" in e.message for e in result.errors] == [True]
    assert catalog.calls == []


@pytest.mark.parametrize("fields", [{"auth_mode": "bearer"}, {"auth_mode": "basic"}])
def test_a_sign_in_alation_does_not_take_is_refused_when_saved(fields):
    with pytest.raises(ValueError, match="signs in to Alation"):
        target(**fields)
