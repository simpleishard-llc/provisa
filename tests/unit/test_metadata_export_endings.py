# Copyright (c) 2026 Kenneth Stott
# Canary: 0d9c6b7e-3f12-4a85-b1e4-62c8f7a05d93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1387 (amended 2026-11-14, ENDINGS ARE PUBLISHED): a retired term, table or column stays in
each catalog that holds it, marked retired, its binding kept; no successor is inferred, and one is
named only when a person named it. A draft never publishes and ``export_excluded`` withholds."""

# Requirements: REQ-1387

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import insert

from provisa.api.metadata_export import endings, publishing
from provisa.api.metadata_export import builder, scope
from provisa.api.metadata_export.alation import column_object, table_object
from provisa.api.metadata_export.atlan import AtlanExport
from provisa.api.metadata_export.atlas import AtlasExport, to_native_entities
from provisa.api.metadata_export.collibra import DEPRECATED_STATUS, glossary_rows, to_rows
from provisa.api.metadata_export.datahub import DataHubExport, to_proposals
from provisa.api.metadata_export.model import (
    ENDING_PREFIX,
    GlossaryTermAsset,
    MetadataSnapshot,
)
from provisa.api.metadata_export.openlineage import to_events
from provisa.api.metadata_export.openmetadata import to_entities
from provisa.api.metadata_export.provider import PublishResult
from provisa.api.metadata_export.registry import _PROVIDERS, metadata_export, registered_providers
from provisa.core import model_change
from provisa.core.model_uri import term_uri
from provisa.core.models import (
    Column,
    DataProduct,
    Domain,
    ProvisaConfig,
    Role,
    Source,
    SourceType,
    Table,
)
from provisa.core.repositories import catalog_binding
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import source as source_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import domains, roles, sources
from tests.unit import test_metadata_export_bindings as vendors
from tests.unit import test_metadata_export_datazone as dz

ROLE = "seller"
NOTE = f"{ENDING_PREFIX} Moved to crm."
# The reason the store gives a column a registration left out.
DROPPED = f"{ENDING_PREFIX} dropped from the table's registration."


# --- the publish path, over a control plane -------------------------------------------------------


def _table(name: str, *columns: str) -> Table:
    return Table(
        source_id="wh",
        domain_id="sales",
        schema_name="public",
        table_name=name,
        description=f"The {name}.",
        columns=[
            Column(name=c, visible_to=[ROLE], data_type="integer", description=f"Its {c}.")
            for c in columns
        ],
    )


def _model(*tables: Table) -> ProvisaConfig:
    return ProvisaConfig(
        sources=[Source(id="wh", type=SourceType.postgresql, description="Warehouse")],
        domains=[Domain(id="sales", description="Sales")],
        tables=list(tables),
        roles=[Role(id=ROLE, description="Reads.", capabilities=[], domain_access=["*"])],
        data_products=[
            DataProduct(
                id="prod",
                domain_id="sales",
                name="prod",
                tables=[f"wh.public.{t.table_name}" for t in tables],
            )
        ],
    )


class _Catalog:
    """A catalog that takes and binds whatever it is sent, as every adapter does."""

    needs_export_views = False
    binds_products = True
    serves_data = False
    deprecates: frozenset = frozenset()

    def __init__(self) -> None:
        self.stored_bindings: dict = {}
        self.sent: list[MetadataSnapshot] = []

    async def publish(self, snapshot: MetadataSnapshot) -> PublishResult:
        self.sent.append(snapshot)
        result = PublishResult(provider_name="atlas")
        for asset in (
            *snapshot.sources,
            *snapshot.tables,
            *snapshot.columns(),
            *snapshot.glossary_terms,
        ):
            result.bindings[asset.semantic_uri] = (f"id:{asset.semantic_uri}", "key")
        return result


class _Org:
    """One organisation over the store: its model, its catalog, and a publish of it."""

    def __init__(self, db, monkeypatch) -> None:
        self.db = db
        self.catalog = _Catalog()
        self.tables = [_table("orders", "id", "amount"), _table("customers", "id")]
        seed = builder.build_snapshot(
            _model(*self.tables), org_id="acme", dialect="postgres", contexts={}
        )
        vendors._route_publish(monkeypatch, seed, db, {"catalog": self.catalog})

        async def model():
            return _model(*self.tables)

        monkeypatch.setattr(publishing, "_model_for_export", model)
        monkeypatch.setattr(publishing, "build_snapshot", builder.build_snapshot)

    async def publish(self) -> MetadataSnapshot:
        result = (await publishing.publish_snapshot("acme", trigger="manual"))["catalog"]
        assert result.ok, result.errors
        return self.catalog.sent[-1]

    async def bindings(self) -> dict:
        async with self.db.acquire() as conn:
            return await catalog_binding.load_bindings(conn, "catalog")

    async def term(self, name: str, *, approve: bool = True, domain: str = "sales") -> int:
        async with self.db.acquire() as conn:
            term_id = await glossary_repo.create_abstract_term(
                conn, name, definition=f"What {name} means.", domains={domain}
            )
            if approve:
                await glossary_repo.approve_term(conn, term_id, by="ada")
        return term_id

    async def retire(self, term_id: int, *, successor: int | None = None) -> None:
        async with self.db.acquire() as conn:
            await glossary_repo.retire_term(
                conn, term_id, reason="Moved to crm.", successor=successor, by="ada"
            )


@pytest.fixture
async def org(control_plane, monkeypatch):
    db = control_plane.org()
    made = _Org(db, monkeypatch)
    async with model_change.scope("save", actor=lambda: "ada"), db.acquire() as conn:
        await conn.execute_core(
            insert(sources).values(id="wh", type="postgresql", description="Warehouse")
        )
        for domain in ("sales", "finance"):
            await conn.execute_core(insert(domains).values(id=domain))
        await conn.execute_core(
            insert(roles).values(id=ROLE, capabilities=["usage"], domain_access=["*"])
        )
        for table in made.tables:
            await table_repo.upsert(conn, table)
    return made


def _terms(snapshot: MetadataSnapshot) -> dict[str, str]:
    return {t.name: t.status for t in snapshot.glossary_terms}


async def _table_id(conn, name: str) -> int:
    return next(r["id"] for r in await table_repo.list_all(conn) if r["table_name"] == name)


async def test_a_published_term_that_is_retired_stays_published_marked_and_bound(org):
    client = await org.term("client")
    assert _terms(await org.publish())["client"] == "approved"
    await org.retire(client)
    uri = term_uri(None, "client")
    # Twice: the binding the first publish kept is what the second finds it by.
    for _ in range(2):
        sent = await org.publish()
        (term,) = [t for t in sent.glossary_terms if t.name == "client"]
        assert (term.status, term.in_deprecation) == ("retired", True)
        assert term.deprecation_note("unstated") == NOTE  # no successor: none was named
        assert uri in await org.bindings()


async def test_a_retired_draft_never_publishes(org):
    """Its row says what a retired approved term's says, so what was published tells them apart."""
    draft = await org.term("prospect", approve=False)
    await org.publish()
    await org.retire(draft)
    for _ in range(2):
        assert "prospect" not in _terms(await org.publish())


async def test_a_retired_term_withheld_from_export_is_not_sent(org):
    client = await org.term("client")
    await org.publish()
    async with org.db.acquire() as conn:
        await glossary_repo.set_export_excluded(conn, client, True)
    await org.retire(client)
    assert "client" not in _terms(await org.publish())


async def test_the_successor_a_person_named_is_named(org):
    client, patron = await org.term("client"), await org.term("patron")
    await org.publish()
    await org.retire(client, successor=patron)
    sent = await org.publish()
    (term,) = [t for t in sent.glossary_terms if t.name == "client"]
    assert term.deprecation_note("unstated") == f"{NOTE} Replaced by patron."
    assert (patron, client, "REPLACES") in {
        (e.from_term_id, e.to_term_id, e.rel_type) for e in sent.glossary_edges
    }


async def test_a_draft_successor_is_not_named(org):
    """A draft never publishes, by its name in a note no more than as a term."""
    client, patron = await org.term("client"), await org.term("patron", approve=False)
    await org.publish()
    await org.retire(client, successor=patron)
    sent = await org.publish()
    (term,) = [t for t in sent.glossary_terms if t.name == "client"]
    assert term.deprecation_note("unstated") == NOTE
    assert sent.glossary_edges == []


async def test_a_term_in_service_keeps_its_entry_from_a_retired_one_of_its_name(org):
    """Term names are unique in a domain, a catalog's entry is the name's: the live term has it."""
    first = await org.term("client")
    await org.publish()
    await org.retire(first)
    await org.term("client", domain="finance")
    sent = await org.publish()
    assert [(t.name, t.status) for t in sent.glossary_terms] == [("client", "approved")]


async def test_a_restored_term_approved_again_is_sent_unmarked(org):
    client = await org.term("client")
    await org.publish()
    await org.retire(client)
    await org.publish()
    async with org.db.acquire() as conn:
        await glossary_repo.restore_term(conn, client, by="ada")
        await glossary_repo.approve_term(conn, client, by="ada")
    assert _terms(await org.publish())["client"] == "approved"


async def test_a_retired_table_stays_published_marked_and_bound(org):
    before = await org.publish()
    (orders,) = [t for t in before.tables if t.name == "orders"]
    async with org.db.acquire() as conn:
        await table_repo.delete(conn, await _table_id(conn, "orders"), reason="Moved to crm.")
    org.tables = org.tables[1:]
    for _ in range(2):
        sent = await org.publish()
        (table,) = [t for t in sent.tables if t.name == "orders"]
        assert (table.ref, table.semantic_uri) == (orders.ref, orders.semantic_uri)
        assert table.description == f"{NOTE}\n\nThe orders."
        assert [c.semantic_uri for c in table.columns] == [c.semantic_uri for c in orders.columns]
        # No product keeps it: it is published as retired, not as on offer.
        assert all(table.ref not in p.members for p in sent.data_products)
        held = await org.bindings()
        assert {orders.semantic_uri, *(c.semantic_uri for c in orders.columns)} <= set(held)


async def test_a_retired_table_no_catalog_holds_is_not_sent(org):
    async with org.db.acquire() as conn:
        await table_repo.delete(conn, await _table_id(conn, "orders"), reason="Moved to crm.")
    org.tables = org.tables[1:]
    assert [t.name for t in (await org.publish()).tables] == ["customers"]


async def test_a_retired_column_stays_published_marked_and_bound(org):
    await org.publish()
    org.tables[0] = _table("orders", "id")
    async with org.db.acquire() as conn:
        await table_repo.upsert(conn, org.tables[0])  # a column left out is retired (REQ-2248)
    for _ in range(2):
        sent = await org.publish()
        (orders,) = [t for t in sent.tables if t.name == "orders"]
        described = {c.name: c.description for c in orders.columns}
        assert described == {"id": "Its id.", "amount": f"{DROPPED}\n\nIts amount."}
        assert [c.name for c in orders.served_columns] == ["id"]
        (amount,) = [c for c in orders.columns if c.name == "amount"]
        assert amount.semantic_uri in await org.bindings()


async def test_the_tables_of_a_retired_source_keep_its_name_and_say_it_is_retired(org):
    """A retired source is kept under a key of its own; a catalog knows it by the id it had."""
    before = await org.publish()
    async with org.db.acquire() as conn:
        for name in ("orders", "customers"):
            await table_repo.delete(conn, await _table_id(conn, name), reason="Moved to crm.")
        assert await source_repo.delete(conn, "wh", reason="Moved to crm.")
    org.tables = []
    sent = await org.publish()
    assert {t.ref for t in sent.tables} == {t.ref for t in before.tables}
    (source,) = sent.sources
    assert (source.id, source.semantic_uri) == ("wh", before.sources[0].semantic_uri)
    assert source.description == f"{NOTE}\n\nWarehouse"


# --- who is sent it, and what promises it ---------------------------------------------------------


def _ended() -> MetadataSnapshot:
    """An organisation that retired the customers table of sales."""
    built = builder.build_snapshot(
        _model(_table("orders", "id"), _table("customers", "id")),
        org_id="acme",
        dialect="postgres",
        contexts={},
    )
    (customers,) = [t for t in built.tables if t.name == "customers"]
    return replace(
        built,
        tables=[t for t in built.tables if t is not customers],
        retired_tables=[replace(customers, ending=NOTE)],
    )


@pytest.mark.parametrize(("domain", "sent"), [("sales", ["customers"]), ("finance", [])])
def test_a_retired_table_goes_to_the_catalogs_of_its_domain(domain, sent):
    assert [t.name for t in scope.for_domains(_ended(), [domain]).retired_tables] == sent


@pytest.mark.parametrize(("reached", "sent"), [(True, ["customers"]), (False, [])])
def test_a_retired_table_is_sent_within_the_targets_roles_reach(reached, sent):
    scoped = scope.for_role(_ended(), lambda table: None, lambda domain: reached)
    assert [t.name for t in scoped.retired_tables] == sent


# --- what each adapter makes of it ----------------------------------------------------------------


def _sent(provider: str) -> MetadataSnapshot:
    """What a target of ``provider`` holding everything is sent: orders in service with amount
    retired, customers retired, client retired for customer."""
    built = builder.build_snapshot(
        _model(_table("orders", "id")), org_id="acme", dialect="postgres", contexts={}
    )
    stamp = {
        "retired": True,
        "status_reason": "Moved to crm.",
        "status_at": datetime(2026, 11, 1, tzinfo=UTC),
    }

    def column(name: str, **over) -> dict:
        return {
            "column_name": name,
            "data_type": "integer",
            "description": f"Its {name}.",
            "alias": None,
            "subtype": None,
            "is_primary_key": False,
            **over,
        }

    rows = endings.RetiredRows(
        tables=[
            {
                "source_id": "wh",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "customers",
                "alias": None,
                "description": "The customers.",
                "view_sql": None,
                "columns": [column("id")],
                "retired_columns": [],
                **stamp,
            }
        ],
        columns={("wh", "public", "orders"): [column("amount", **stamp)]},
        sources={
            "wh": {
                "id": "wh",
                "type": "postgresql",
                "description": "Warehouse",
                "database": None,
                "retired": False,
            }
        },
        domains={"sales": {"id": "sales", "description": "Sales", "retired": False}},
    )

    def term(term_id: int, name: str, status: str) -> GlossaryTermAsset:
        return GlossaryTermAsset(
            term_id=term_id,
            name=name,
            definition=f"What {name} means.",
            is_abstract=True,
            deprecated=False,
            status=status,
            grounding="not_grounded",
            status_reason="Moved to crm." if status == "retired" else None,
            semantic_uri=term_uri("acme", name),
            domains=("sales",),
        )

    client = term(1, "client", "retired")
    built = replace(
        built,
        glossary_terms=[term(2, "customer", "approved")],
        retired_terms=[client],
        retired_term_edges=[
            builder.GlossaryTermEdge(from_term_id=2, to_term_id=1, rel_type="REPLACES")
        ],
    )
    whole = endings.with_endings(
        built, rows, {client.semantic_uri: "term:1"}, {("wh", "public", "orders")}
    )
    exporter = _PROVIDERS[provider]
    held = _Catalog()
    held.serves_data, held.deprecates = exporter.serves_data, exporter.deprecates
    held.stored_bindings = {uri: ("id", "key") for uri in endings.ending_uris(whole)}
    return endings.for_target(whole, held)  # type: ignore[arg-type]


@pytest.mark.parametrize("provider", registered_providers())
def test_every_provider_is_sent_an_ending_it_can_mark(provider):
    """The registry is walked: a retired table or column reaches a provider with the note in its
    description, or with the ending its own deprecation states; one that serves data is sent
    neither (REQ-2248: a retired object is not served)."""
    sent = _sent(provider)
    (client,) = [t for t in sent.glossary_terms if t.name == "client"]
    assert client.in_deprecation and client.replaced_by == ("customer",)
    exporter = _PROVIDERS[provider]
    if exporter.serves_data:
        assert [(t.name, [c.name for c in t.columns]) for t in sent.tables] == [("orders", ["id"])]
        return
    (customers,) = [t for t in sent.tables if t.name == "customers"]
    (amount,) = [c for c in sent.columns() if c.name == "amount"]
    for asset in (customers, amount):
        assert asset.ending == NOTE
        native = asset.ref.kind in exporter.deprecates
        assert asset.description.startswith(ENDING_PREFIX) is not native


def test_atlas_notes_a_retired_table_and_column():
    described = {
        e.attributes["name"]: e.attributes["description"]
        for e in to_native_entities(_sent("atlas"))
        if e.kind in ("table", "column")
    }
    assert described["customers"] == f"{NOTE}\n\nThe customers."
    assert described["amount"] == f"{NOTE}\n\nIts amount."
    assert described["orders"] == "The orders."


def test_atlan_certifies_a_retired_table_and_column_deprecated():
    exporter = AtlanExport(vendors._config("atlan"))
    certified = {
        e.attributes["name"]: (
            e.attributes.get("certificateStatus"),
            e.attributes.get("certificateStatusMessage"),
        )
        for e in exporter._atlan_entities(_sent("atlan"))
        if e.kind in ("table", "column")
    }
    assert certified["customers"] == certified["amount"] == ("DEPRECATED", NOTE)
    assert certified["orders"] == (None, None)


@pytest.mark.parametrize(
    ("message", "stands"), [(NOTE, False), ("Ask finance before using this.", True)]
)
async def test_atlan_clears_only_its_own_certificate_from_a_restored_table(
    monkeypatch, message, stands
):
    monkeypatch.setattr(AtlanExport, "classification_merge", False)
    calls = vendors._mock_atlas(
        monkeypatch,
        live_attributes={"certificateStatus": "DEPRECATED", "certificateStatusMessage": message},
    )
    built = builder.build_snapshot(
        _model(_table("orders", "id")), org_id="acme", dialect="postgres", contexts={}
    )
    (table,) = built.tables
    exporter = AtlanExport(vendors._config("atlan"))
    exporter.stored_bindings = {table.semantic_uri: ("guid-1", "qn")}
    result = await exporter.publish(built)
    assert result.ok, result.errors
    bulk = next(body for url, body in calls["posts"] if url.endswith("/entity/bulk"))
    (sent,) = [
        e for e in bulk["entities"] if e["attributes"].get("provisaUri") == table.semantic_uri
    ]
    assert ("certificateStatus" in sent["attributes"]) is stands
    assert ("certificateStatusMessage" in sent["attributes"]) is stands


def test_datahub_deprecates_a_retired_table_and_term_and_notes_a_column():
    proposals = to_proposals(_sent("datahub"))
    notes = {
        p.urn: p.aspect["note"]
        for p in proposals
        if p.aspect_name == "deprecation" and p.aspect["deprecated"]
    }
    assert notes == {
        vendors._datahub_urn("wh.public.customers"): NOTE,
        "urn:li:glossaryTerm:provisa.acme.client": f"{NOTE} Replaced by customer.",
    }
    (schema,) = [
        p.aspect
        for p in proposals
        if p.aspect_name == "schemaMetadata" and p.asset.fqn() == "wh.public.orders"
    ]
    described = {f["fieldPath"]: f["description"] for f in schema["fields"]}
    assert described == {"id": "Its id.", "amount": f"{NOTE}\n\nIts amount."}


@pytest.mark.parametrize(
    ("actor", "lifted"), [("urn:li:corpuser:provisa", True), ("urn:li:corpuser:ada", False)]
)
async def test_datahub_lifts_only_its_own_deprecation_from_what_is_back_in_service(
    monkeypatch, actor, lifted
):
    posts = vendors._mock_datahub(monkeypatch)

    async def _get(self, url, params=None, headers=None):
        request = httpx.Request("GET", url)
        if "aspect=deprecation" not in url:
            return httpx.Response(404, request=request)
        aspect = {"deprecated": True, "note": NOTE, "actor": actor}
        return httpx.Response(200, json={"aspect": {"Deprecation": aspect}}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "get", _get)
    built = builder.build_snapshot(
        _model(_table("orders", "id")), org_id="acme", dialect="postgres", contexts={}
    )
    result = await DataHubExport(vendors._config("datahub")).publish(built)
    assert result.ok, result.errors
    written = [
        json.loads(p["proposal"]["aspect"]["value"])["deprecated"]
        for p in posts
        if p["proposal"]["aspectName"] == "deprecation"
    ]
    assert written == ([False] if lifted else [])


async def test_datahub_names_no_successor_for_a_renamed_term(monkeypatch):
    monkeypatch.setattr(DataHubExport, "tag_merge", False)
    posts = vendors._mock_datahub(monkeypatch)
    exporter = DataHubExport(vendors._config("datahub"))
    old = "urn:li:glossaryTerm:provisa.acme.buyer"
    exporter.stored_bindings = {term_uri("acme", "buyer"): (old, "term:2")}
    await exporter.publish(_sent("datahub"))
    (note,) = [
        json.loads(p["proposal"]["aspect"]["value"])["note"]
        for p in posts
        if p["proposal"]["aspectName"] == "deprecation" and p["proposal"]["entityUrn"] == old
    ]
    assert note.startswith("Renamed in the Provisa glossary.")
    assert "superseded" not in note and "urn:li:glossaryTerm" not in note


def test_collibra_notes_a_retired_table_and_column_and_obsoletes_a_term():
    sent = _sent("collibra")
    described = {
        r["name"]: r["attributes"]["Description"][0]["value"]
        for r in to_rows(sent, "Provisa", "Assets")
        if "Description" in r["attributes"]
    }
    assert described["wh.public.customers"] == f"{NOTE}\n\nThe customers."
    assert described["wh.public.orders.amount"] == f"{NOTE}\n\nIts amount."
    statuses = {r["name"]: r["status"]["name"] for r in glossary_rows(sent, "Provisa", "Glossary")}
    assert statuses["client"] == DEPRECATED_STATUS != statuses["customer"]


def test_openmetadata_notes_a_retired_table_and_column():
    tables = {
        e.body["name"]: e.body for e in to_entities(_sent("openmetadata")) if e.kind == "table"
    }
    assert tables["customers"]["description"] == f"{NOTE}\n\nThe customers."
    described = {c["name"]: c["description"] for c in tables["orders"]["columns"]}
    assert described == {"id": "Its id.", "amount": f"{NOTE}\n\nIts amount."}


def test_openlineage_notes_a_retired_table():
    events = to_events(_sent("openlineage"), event_time=datetime(2026, 11, 2, tzinfo=UTC))
    (facets,) = [
        e.payload["dataset"]["facets"]
        for e in events
        if e.kind == "dataset" and e.asset.fqn() == "wh.public.customers"
    ]
    assert facets["documentation"]["description"] == f"{NOTE}\n\nThe customers."


async def test_atlas_notes_a_retired_term_in_its_definition():
    """Atlas has no deprecation for a term, so beside the marker its definition says it."""
    (client,) = [t for t in _sent("atlas").glossary_terms if t.name == "client"]
    bodies: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"guid": "t-1", "examples": ["a steward's"]})
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={})

    exporter = AtlasExport(vendors._config("atlas"))
    exporter.stored_bindings = {client.semantic_uri: ("t-1", "client@provisa")}
    result = PublishResult(provider_name="atlas")
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        await exporter._upsert_term(http, {}, client, "g-1", "glossary", result, {})
    (body,) = bodies
    assert body["longDescription"] == f"{NOTE} Replaced by customer.\n\nWhat client means."
    assert body["shortDescription"] == "[DEPRECATED]"
    assert body["examples"] == ["a steward's"]


async def test_datazone_revises_a_retired_tables_asset_to_say_so(monkeypatch):
    import boto3
    from botocore.stub import Stubber

    client = boto3.client(
        "datazone",
        region_name="us-east-1",
        aws_access_key_id="AKIA-TEST",
        aws_secret_access_key="secret",
    )
    sent = _sent("datazone")
    (customers,) = [t for t in sent.tables if t.name == "customers"]
    sent = replace(sent, tables=[customers], data_products=[], glossary_terms=[])
    exporter = metadata_export(dz._target())
    monkeypatch.setattr(type(exporter), "_client", lambda self: client)
    exporter.stored_bindings = {customers.semantic_uri: ("asset-9", customers.semantic_uri)}
    with Stubber(client) as stub:
        dz._types_exist(stub)
        stub.add_response(
            "create_asset_revision",
            dz._asset("asset-9", "2", customers),
            {
                **dz.SCOPE,
                "identifier": "asset-9",
                "name": "customers",
                "description": f"{NOTE}\n\nThe customers.",
                "formsInput": dz.ANY,
            },
        )
        dz._listing(stub, "asset-9", "ASSET", "2")
        result = await exporter.publish(sent)
        stub.assert_no_pending_responses()
    assert result.ok, result.errors
    assert result.bindings[customers.semantic_uri][0] == "asset-9"


def test_alation_notes_a_retired_table_and_column():
    sent = _sent("alation")
    (customers,) = [t for t in sent.tables if t.name == "customers"]
    (orders,) = [t for t in sent.tables if t.name == "orders"]
    (amount,) = [c for c in orders.columns if c.name == "amount"]
    assert table_object(customers, "7").fields["description"] == f"{NOTE}\n\nThe customers."
    assert (
        column_object(orders, amount, "", "7", "1").fields["description"]
        == f"{NOTE}\n\nIts amount."
    )
