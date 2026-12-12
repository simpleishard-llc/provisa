# Copyright (c) 2026 Kenneth Stott
# Canary: c180923c-f688-4cde-8f04-c3880c0eccea
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2294: 'triggers' and 'bases' are kinds of the model URI grammar, and an object renamed or
moved between domains is exported with its previous URIs as aliases."""

# Requirements: REQ-2294, REQ-1385

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import insert

from provisa.api.metadata_export.atlas import to_entities, to_native_entities
from provisa.api.metadata_export.builder import build_snapshot
from provisa.api.metadata_export.collibra import to_rows
from provisa.api.metadata_export.datahub import to_proposals
from provisa.api.metadata_export.openlineage import to_events
from provisa.api.metadata_export.openmetadata import to_entities as to_openmetadata
from provisa.api.metadata_export.previous_uris import (
    advance,
    published_objects,
    with_previous_uris,
)
from provisa.core import model_uri
from provisa.core.models import (
    Cardinality,
    Column,
    DataProduct,
    Domain,
    ProvisaConfig,
    Relationship,
    Source,
    SourceType,
    Table,
)
from provisa.core.repositories import exported_uri
from provisa.core.repositories import source as source_repo
from provisa.core.schema_org import sources

SALES_ORDERS = "provisa://acme/sales/tables/orders"
NOW = datetime(2026, 12, 11, tzinfo=UTC)


def _table(name: str, *, alias=None, domain="sales", source="wh", amount_alias=None) -> Table:
    return Table(
        source_id=source,
        domain_id=domain,
        schema_name="public",
        table_name=name,
        alias=alias,
        columns=[
            Column(name="id", data_type="integer", visible_to=["admin"]),
            Column(name="amount", data_type="numeric", visible_to=["admin"], alias=amount_alias),
        ],
    )


def _snapshot(*tables: Table, unpublished: tuple[Table, ...] = (), relationships=()):
    first = tables[0]
    return build_snapshot(
        ProvisaConfig(
            sources=[
                Source(id=s, type=SourceType.postgresql, description="")
                for s in sorted({t.source_id for t in (*tables, *unpublished)})
            ],
            domains=[Domain(id="sales", description=""), Domain(id="finance", description="")],
            tables=[*tables, *unpublished],
            roles=[],
            relationships=list(relationships),
            data_products=[
                DataProduct(
                    id="prod",
                    domain_id=first.domain_id,
                    name="prod",
                    tables=[f"{t.source_id}.{t.schema_name}.{t.table_name}" for t in tables],
                )
            ],
        ),
        org_id="acme",
        dialect="postgres",
        contexts={},
    )


def _publish(held: dict[str, str], snapshot):
    """One publish: what is sent, and the record after it."""
    return with_previous_uris(snapshot, held), advance(held, published_objects(snapshot))


# --- the kinds ------------------------------------------------------------------------------


def test_a_trigger_and_a_basis_are_addressed_by_their_kind():
    assert model_uri.trigger_uri("acme", "nightly load") == "provisa://acme/triggers/nightly%20load"
    assert model_uri.basis_uri(None, "gdpr-art-6") == "provisa://bases/gdpr-art-6"


@pytest.mark.parametrize("word", ["triggers", "bases", "sales/triggers"])
@pytest.mark.asyncio
async def test_a_domain_is_refused_a_name_holding_a_reserved_kind(word, monkeypatch):
    from provisa.api.admin import capabilities, schema_mutation
    from provisa.api.admin.types import DomainInput

    monkeypatch.setattr(capabilities, "require_capability", lambda info, capability: None)
    result = await schema_mutation.Mutation().create_domain(None, DomainInput(id=word))
    assert (result.success, result.code) == (False, "schema.domain_reserved_word")
    assert result.params == {"domain": word, "reserved": word.rsplit("/", 1)[-1]}


# --- the aliases ----------------------------------------------------------------------------


def test_a_first_publish_has_no_previous_uri():
    sent, held = _publish({}, _snapshot(_table("orders")))
    assert sent.tables[0].previous_uris == ()
    assert held[SALES_ORDERS] == "table:wh.public.orders"


def test_a_renamed_table_and_its_parts_export_their_previous_uris():
    rel = Relationship(
        id="rel-1",
        source_table_id="orders",
        target_table_id="",
        source_column="id",
        target_column="",
        cardinality=Cardinality.many_to_one,
        target_function_name="lookup",
    )
    _, held = _publish({}, _snapshot(_table("orders"), relationships=[rel]))
    renamed = _table("orders", alias="Order", amount_alias="total")
    sent, held = _publish(held, _snapshot(renamed, relationships=[rel]))

    assert sent.tables[0].semantic_uri == "provisa://acme/sales/tables/Order"
    assert sent.tables[0].previous_uris == (SALES_ORDERS,)
    assert {c.name: c.previous_uris for c in sent.columns()} == {
        "id": (f"{SALES_ORDERS}#field:id",),
        "amount": (f"{SALES_ORDERS}#field:amount",),
    }
    assert sent.relationships[0].previous_uris == (f"{SALES_ORDERS}#rel:rel-1",)

    # The alias stands on every later publish, and a second rename adds to it.
    again, held = _publish(held, _snapshot(renamed, relationships=[rel]))
    assert again.tables[0].previous_uris == (SALES_ORDERS,)
    twice, _ = _publish(held, _snapshot(_table("orders", alias="Purchase")))
    assert twice.tables[0].previous_uris == (SALES_ORDERS, "provisa://acme/sales/tables/Order")


def test_a_table_and_its_product_moved_to_another_domain_export_their_previous_uris():
    _, held = _publish({}, _snapshot(_table("orders")))
    sent, _ = _publish(held, _snapshot(_table("orders", domain="finance")))
    assert sent.tables[0].semantic_uri == "provisa://acme/finance/tables/orders"
    assert sent.tables[0].previous_uris == (SALES_ORDERS,)
    assert sent.data_products[0].previous_uris == ("provisa://acme/sales/data-products/prod",)


def test_a_table_renamed_back_does_not_alias_its_own_name():
    _, held = _publish({}, _snapshot(_table("orders")))
    _, held = _publish(held, _snapshot(_table("orders", alias="Order")))
    sent, _ = _publish(held, _snapshot(_table("orders")))
    assert sent.tables[0].previous_uris == ("provisa://acme/sales/tables/Order",)


def test_a_name_another_table_took_is_that_tables_and_no_alias():
    _, held = _publish({}, _snapshot(_table("orders")))
    old = _table("orders", alias="OldOrders")
    taker = _table("orders_v2", alias="orders")
    # Held by a table the catalog is not sent: an alias would still name the wrong table.
    sent, _ = _publish(held, _snapshot(old, unpublished=(taker,)))
    assert sent.tables[0].previous_uris == ()
    sent, held = _publish(held, _snapshot(old, taker))
    assert [t.previous_uris for t in sent.tables] == [(), ()]
    assert held[SALES_ORDERS] == "table:wh.public.orders_v2"


def test_a_table_replatformed_to_another_source_keeps_its_aliases():
    _, held = _publish({}, _snapshot(_table("orders")))
    _, held = _publish(held, _snapshot(_table("orders", alias="Order")))
    sent, held = _publish(held, _snapshot(_table("ord", alias="Order", source="lake")))
    assert sent.tables[0].previous_uris == (SALES_ORDERS,)
    assert held[SALES_ORDERS] == "table:lake.public.ord"


@pytest.mark.asyncio
async def test_a_renamed_source_exports_its_previous_uri(control_plane):
    async with control_plane.org().acquire() as conn:
        await conn.execute_core(insert(sources).values(id="wh", type="postgresql"))
        _, held = _publish({}, _snapshot(_table("orders")))
        await exported_uri.record(conn, held)
        assert await source_repo.rename(conn, "wh", "warehouse")
        sent, _ = _publish(
            await exported_uri.load(conn), _snapshot(_table("orders", source="warehouse"))
        )
    assert sent.sources[0].previous_uris == ("provisa://acme/sources/wh",)
    assert sent.tables[0].previous_uris == ()


@pytest.mark.asyncio
async def test_the_record_round_trips_and_a_uri_names_its_latest_object(control_plane):
    async with control_plane.org().acquire() as conn:
        await exported_uri.record(conn, {"provisa://a/1": "table:x", "provisa://a/2": "table:y"})
        await exported_uri.record(conn, {"provisa://a/1": "table:y", "provisa://a/2": "table:y"})
        assert await exported_uri.load(conn) == {
            "provisa://a/1": "table:y",
            "provisa://a/2": "table:y",
        }


# --- what each catalog is sent --------------------------------------------------------------


@pytest.fixture
def renamed():
    _, held = _publish({}, _snapshot(_table("orders")))
    return _publish(held, _snapshot(_table("orders", alias="Order")))[0]


@pytest.mark.parametrize("entities", [to_entities, to_native_entities])
def test_atlas_carries_previous_uris_as_custom_attributes(renamed, entities):
    by_kind = {}
    for entity in entities(renamed):
        by_kind.setdefault(entity.kind, []).append(entity.payload().get("customAttributes"))
    assert by_kind["table"] == [{"provisaPreviousUri_1": SALES_ORDERS}]
    assert {"provisaPreviousUri_1": f"{SALES_ORDERS}#field:id"} in by_kind["column"]


def test_datahub_carries_previous_uris_beside_the_uri(renamed):
    (custom,) = [
        p.aspect["customProperties"]
        for p in to_proposals(renamed)
        if p.aspect_name == "datasetProperties"
    ]
    assert custom["provisaUri"] == "provisa://acme/sales/tables/Order"
    assert custom["provisaPreviousUris"] == SALES_ORDERS


def test_openlineage_carries_previous_uris_in_the_uri_facet(renamed):
    body = json.dumps([e.payload for e in to_events(renamed, event_time=NOW)])
    assert f'"previousUris": ["{SALES_ORDERS}"]' in body


def test_openmetadata_carries_previous_uris_in_the_extension(renamed):
    (table,) = [e for e in to_openmetadata(renamed) if e.kind == "table"]
    assert json.loads(table.body["extension"]["provisaPreviousUris"]) == [SALES_ORDERS]


def test_collibra_carries_one_attribute_value_per_previous_uri(renamed):
    attributes = {r["name"]: r.get("attributes", {}) for r in to_rows(renamed, "c", "d")}
    assert attributes["wh.public.orders"]["Provisa Previous URI"] == [{"value": SALES_ORDERS}]
    assert attributes["wh.public.orders.id"]["Provisa Previous URI"] == [
        {"value": f"{SALES_ORDERS}#field:id"}
    ]
