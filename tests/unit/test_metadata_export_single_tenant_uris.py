# Copyright (c) 2026 Kenneth Stott
# Canary: bd7342ba-071e-47f3-afec-a9170df9697a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A single-tenant deployment's exports name no org in any semantic URI (REQ-697, REQ-1649).

The snapshot keeps the real org id for what an adapter looks up or names by org; only the URIs
leave it out. The catalog targets that build a URI or match one by its prefix follow the
snapshot's own URIs."""

# Requirements: REQ-697, REQ-1385, REQ-1649

from __future__ import annotations

from dataclasses import asdict


from provisa.api.data.resolve import parse_address
from provisa.api.metadata_export import workbook as wb
from provisa.api.metadata_export.atlas import AtlasExport
from provisa.api.metadata_export.builder import build_snapshot
from provisa.api.metadata_export.collibra import CollibraExport
from provisa.api.metadata_export.datazone import DataZoneExport
from provisa.api.metadata_export.model import MetadataSnapshot
from provisa.api.metadata_export.openmetadata import to_term_plans
from provisa.api.metadata_export.provider import PublishResult
from provisa.core.models import (
    Cardinality,
    Column,
    Domain,
    MetadataExportTarget,
    Metric,
    ProvisaConfig,
    Relationship,
    RLSRule,
    Role,
    Source,
    SourceType,
    Table,
)
from tests.unit.product_members import with_members

ORG = "acme"


def _table(name: str, *, source_id: str = "wh", **kwargs) -> Table:
    return Table(
        source_id=source_id,
        domain_id="sales",
        schema_name="public",
        table_name=name,
        columns=[
            Column(name="id", data_type="integer", visible_to=["admin"]),
            Column(name="customer_id", data_type="integer", visible_to=["admin"]),
        ],
        **kwargs,
    )


def _config() -> ProvisaConfig:
    tables = [
        _table("orders"),
        _table("customers"),
        _table(
            "recent",
            source_id="__derived__",
            view_sql="SELECT orders.id, orders.customer_id FROM orders",
        ),
    ]
    return ProvisaConfig(
        sources=[Source(id="wh", type=SourceType.postgresql, description="warehouse")],
        domains=[Domain(id="sales", description="Sales")],
        tables=tables,
        relationships=[
            Relationship(
                id="rel-1",
                source_table_id="orders",
                target_table_id="customers",
                source_column="customer_id",
                target_column="id",
                cardinality=Cardinality.many_to_one,
            )
        ],
        metrics=[Metric(name="volume", expression="COUNT(orders.id)")],
        roles=[
            Role(id=role, capabilities=[], domain_access=["sales"], description=role)
            for role in ("admin", "clerk")
        ],
        rls_rules=[
            RLSRule(table_id="orders", role_id="clerk", filter="id = 1", description="own rows")
        ],
        data_products=with_members([], {"prod": tables}),
    )


def _glossary() -> dict:
    return {
        "terms": [
            {
                "id": 1,
                "name": "customer",
                "definition": "A buyer.",
                "is_abstract": False,
                "deprecated": False,
                "deprecation_asserted": False,
                "approved": True,
                "retired": False,
                "export_excluded": False,
                "calculation_method": None,
                "status_reason": None,
                "retire_on": None,
            }
        ],
        "refs": [
            {
                "term_id": 1,
                "column_name": "customer_id",
                "source_id": "wh",
                "schema_name": "public",
                "table_name": "orders",
            }
        ],
        "edges": [],
        "experts": [],
    }


def _snapshot(config: ProvisaConfig | None = None, **kwargs) -> MetadataSnapshot:
    return build_snapshot(
        config if config is not None else _config(),
        org_id=ORG,
        dialect="postgres",
        contexts={},
        glossary=_glossary(),
        **kwargs,
    )


def _uris(snapshot: MetadataSnapshot) -> set[str]:
    """Every semantic URI the snapshot states, a governance rule id's included."""
    found: set[str] = set()

    def walk(value) -> None:
        if isinstance(value, str):
            if "provisa://" in value:
                found.add(value[value.index("provisa://") :])
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple, set, frozenset)):
            for item in value:
                walk(item)

    walk(asdict(snapshot))
    return found


def test_a_single_tenant_snapshot_names_the_org_in_no_uri():
    snapshot = _snapshot(uri_org_id=None)
    assert snapshot.org_id == ORG  # what an adapter looks up by org
    orders = next(t for t in snapshot.tables if t.name == "orders")
    assert orders.semantic_uri == "provisa://sales/tables/orders"
    assert snapshot.sources[0].semantic_uri == "provisa://sources/wh"
    assert snapshot.domains[0].semantic_uri == "provisa://sales"
    assert snapshot.data_products[0].semantic_uri == "provisa://sales/data-products/prod"
    assert snapshot.glossary_terms[0].semantic_uri == "provisa://terms/customer"
    assert snapshot.relationships[0].semantic_uri.startswith("provisa://sales/tables/orders#rel:")
    assert "rls:provisa://sales/tables/orders:clerk" in {
        tag.rule_id for tag in snapshot.governance_tags
    }
    assert {uri for uri in _uris(snapshot) if uri.startswith(f"provisa://{ORG}")} == set()


def test_a_multitenant_snapshot_names_the_org_in_every_uri():
    uris = _uris(_snapshot(uri_org_id=ORG))
    assert uris
    assert {uri for uri in uris if not uri.startswith(f"provisa://{ORG}/")} == set()
    assert uris == _uris(_snapshot())  # the default names the org


def test_a_single_tenant_row_address_built_from_an_exported_uri_resolves():
    """The resolver reads a single-tenant address with no org segment (REQ-1365), so an exported
    URI naming the org would address a domain that does not exist."""
    orders = next(t for t in _snapshot(uri_org_id=None).tables if t.name == "orders")
    address = parse_address(f"{orders.semantic_uri}/pk=1", multitenant=False)
    assert (address.domain_id, address.table) == ("sales", "orders")


def test_the_derived_layers_source_names_the_org_only_where_the_snapshot_does():
    """The source a view is seated in is added by the snapshot, not by the builder (REQ-2119)."""
    single = {s.id: s.semantic_uri for s in _snapshot(uri_org_id=None).container_sources()}
    multi = {s.id: s.semantic_uri for s in _snapshot(uri_org_id=ORG).container_sources()}
    assert single["__derived__"] == "provisa://sources/__derived__"
    assert multi["__derived__"] == f"provisa://{ORG}/sources/__derived__"


def test_the_model_report_lists_a_single_tenant_orgs_tables_views_and_metrics():
    """The workbook matches the config's tables to the snapshot's by URI."""
    config = _config()
    snapshot = _snapshot(config, uri_org_id=None, data_products_only=False)
    rows = wb.sheet_rows(snapshot, config, withheld_definitions=frozenset(), profiles={}, inputs={})
    assert [row[0] for row in rows[wb.VIEWS]] == ["provisa://sales/tables/recent"]
    assert [row[0] for row in rows[wb.METRICS]] == ["provisa://metrics/volume"]


def _target(provider: str, **kwargs) -> MetadataExportTarget:
    return MetadataExportTarget(
        id="catalog", provider=provider, endpoint="https://catalog.example", **kwargs
    )


DEPARTED = {
    "provisa://terms/margin": ("term-margin", "margin"),
    "provisa://terms/customer": ("term-customer", "customer"),
    "provisa://sales/tables/orders": ("table-orders", "orders"),
}


def test_atlas_finds_a_single_tenant_orgs_departed_terms():
    export = AtlasExport(_target("atlas"))
    export.stored_bindings = DEPARTED
    assert export._departed_terms(_snapshot(uri_org_id=None)) == {
        "provisa://terms/margin": "term-margin"
    }


async def test_collibra_withdraws_a_single_tenant_orgs_departed_term(monkeypatch):
    from tests.unit.test_metadata_export_glossary_collibra import PROVISA_USER, _fake_target

    recorded = _fake_target(
        monkeypatch,
        community_exists=True,
        domain_exists=True,
        relations={
            "term-margin": [{"id": "rel-margin", "target": {"id": "x"}, "createdBy": PROVISA_USER}]
        },
    )
    export = CollibraExport(_target("collibra"))
    export.stored_bindings = DEPARTED
    result = await export.publish(_snapshot(uri_org_id=None))
    assert result.ok, result.errors
    assert recorded["withdrawn"] == ["rel-margin"]


def test_openmetadatas_role_groups_name_no_org_in_a_single_tenant_deployment():
    plans, errors = to_term_plans(_snapshot(uri_org_id=None))
    assert errors == []
    uris = {plan.term.semantic_uri for plan in plans}
    assert "provisa://terms/customer" in uris
    assert {uri for uri in uris if ORG in uri} == set()


class _Glossary:
    """DataZone's glossary calls, each recorded."""

    def __init__(self) -> None:
        self.relations: list[dict] = []

    def update_glossary_term(self, **params) -> dict:
        if "termRelations" in params:
            self.relations.append(params["termRelations"])
        # Live isA: a term of this org's that has since left the model.
        return {"id": params["identifier"], "termRelations": {"isA": ["term-margin"]}}


def test_datazone_binds_the_glossary_and_knows_its_own_terms_by_the_snapshots_uris():
    export = DataZoneExport(
        _target(
            "datazone",
            aws_region="us-east-1",
            datazone_domain_id="dzd-1",
            datazone_project_id="prj-1",
        )
    )
    export.stored_bindings = {**DEPARTED, "provisa://glossary": ("gls-1", "Provisa glossary")}
    client = _Glossary()
    result = PublishResult(provider_name="datazone")
    export._publish_glossary(client, _snapshot(uri_org_id=None), result)
    assert result.bindings["provisa://glossary"][0] == "gls-1"
    assert result.bindings["provisa://terms/customer"] == ("term-customer", "customer")
    # term-margin was Provisa's, so it is not carried as a steward's parent.
    assert client.relations == [{}]
