# Copyright (c) 2026 Kenneth Stott
# Canary: 91c7e0a5-3b28-4d6f-a1e4-58f2b6d09c37
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A catalog is told by which rules the source rows of an entity's records belong to them, on the
published view holding those records (REQ-2375): counts and scores alone, no row's value, and no
table or column the catalog is not sent."""

# Requirements: REQ-2375, REQ-2152, REQ-1385

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime

import pytest

from provisa.api.metadata_export import publishing, record_rules
from provisa.api.metadata_export.atlas import GOVERNANCE_ATTRIBUTE, to_native_entities
from provisa.api.metadata_export.builder import build_snapshot
from provisa.api.metadata_export.collibra import RECORD_RULES_ATTRIBUTE, to_rows
from provisa.api.metadata_export.datahub import to_proposals
from provisa.api.metadata_export.model import MatchRule, MetadataSnapshot, RecordRules
from provisa.api.metadata_export.openlineage import to_events
from provisa.api.metadata_export.openmetadata import RECORD_RULES_PROPERTY, to_entities
from provisa.core.models import (
    Column,
    DataProduct,
    Domain,
    ProvisaConfig,
    Source,
    SourceType,
    Table,
)


WHEN = datetime(2026, 12, 31, tzinfo=UTC)


def _table(name: str, *columns: str) -> Table:
    return Table(
        source_id="wh",
        domain_id="sales",
        schema_name="public",
        table_name=name,
        columns=[Column(name=c, data_type="varchar", visible_to=["analyst"]) for c in columns],
    )


def _snapshot() -> MetadataSnapshot:
    config = ProvisaConfig(
        sources=[Source(id="wh", type=SourceType.postgresql, description="Warehouse")],
        domains=[Domain(id="sales", description="Sales")],
        tables=[_table("golden_customer", "hub_key", "name"), _table("users", "id", "email")],
        data_products=[
            DataProduct(
                id="customer_360",
                domain_id="sales",
                name="Customer 360",
                purpose="Unified customer view",
                tables=["wh.public.golden_customer", "wh.public.users"],
            )
        ],
        roles=[],
    )
    return build_snapshot(config, org_id="acme", dialect="postgres", contexts={})


def _explained() -> MetadataSnapshot:
    snapshot = _snapshot()
    golden, users = (
        next(t for t in snapshot.tables if t.ref.parts[-1] == n)
        for n in ("golden_customer", "users")
    )
    email = next(c.ref for c in users.columns if c.name == "email")
    rule = MatchRule(users.ref, email, "identifier", "email", 12, 0.9, 1.0)
    told = RecordRules(view=golden.ref, entity="customer", rules=(rule,))
    return dataclasses.replace(snapshot, record_rules=[told])


DOCUMENT = {
    "entity": "customer",
    "rules": [
        {
            "rule": "identifier",
            "table": "wh.public.users",
            "column": "wh.public.users.email",
            "keySpace": "email",
            "rows": 12,
            "minScore": 0.9,
            "maxScore": 1.0,
        }
    ],
}


def test_atlas_carries_the_rules_in_its_governance_document():
    documents = {
        e.attributes["qualifiedName"]: json.loads(e.attributes[GOVERNANCE_ATTRIBUTE])
        for e in to_native_entities(_explained())
        if e.kind == "table"
    }
    [golden] = [d for name, d in documents.items() if "golden_customer" in name]
    [users] = [d for name, d in documents.items() if "users" in name]
    assert golden["recordRules"] == DOCUMENT
    assert "recordRules" not in users


def test_collibra_carries_them_as_an_attribute():
    held = [
        r["attributes"][RECORD_RULES_ATTRIBUTE]
        for r in to_rows(_explained(), "c", "d")
        if RECORD_RULES_ATTRIBUTE in r.get("attributes", {})
    ]
    assert [json.loads(h[0]["value"]) for h in held] == [DOCUMENT]


def test_openlineage_carries_them_as_a_facet():
    text = json.dumps(to_events(_explained(), event_time=WHEN), default=str)
    assert text.count("provisa_record_rules") == 1
    assert "provisa_record_rules" not in json.dumps(
        to_events(_snapshot(), event_time=WHEN), default=str
    )


def test_datahub_carries_them_as_a_custom_property():
    held = [
        p.aspect["customProperties"]["provisaRecordRules"]
        for p in to_proposals(_explained())
        if "provisaRecordRules" in p.aspect.get("customProperties", {})
    ]
    assert [json.loads(h) for h in held] == [DOCUMENT]


def test_openmetadata_carries_them_as_a_declared_property():
    held = [
        e.body["extension"][RECORD_RULES_PROPERTY]
        for e in to_entities(_explained())
        if RECORD_RULES_PROPERTY in e.body.get("extension", {})
    ]
    assert [json.loads(h) for h in held] == [DOCUMENT]


ROW = {
    "source_table": "users",
    "decided_by": "email",
    "rung": "identifier",
    "rung_key_space": "email",
    "aliased": False,
    "matched_rows": 3,
    "least": 1.0,
    "greatest": 1.0,
}


@pytest.mark.parametrize(
    ("row", "placed"),
    [
        ({"decided_by": "phone"}, {"users": {2}}),  # a column the catalog is not sent
        ({}, {"users": {3}}),  # a table it is not sent
        ({}, {"users": {2, 3}}),  # a name two tables have
    ],
)
def test_a_place_the_catalog_is_not_sent_is_withheld_and_its_rule_told(row, placed):
    sent = {2: next(t for t in _snapshot().tables if t.ref.parts[-1] == "users")}
    told = record_rules._match_rule({**ROW, **row}, placed, sent)
    assert (told.table, told.column) == (None, None)
    assert (told.rule, told.key_space, told.rows) == ("identifier", "email", 3)


def test_a_rule_names_its_column_and_an_identifiers_kind_alone():
    sent = {2: next(t for t in _snapshot().tables if t.ref.parts[-1] == "users")}
    told = record_rules._match_rule(ROW, {"users": {2}}, sent)
    assert told.column is not None
    assert (told.rule, told.column.fqn(), told.key_space) == (
        "identifier",
        "wh.public.users.email",
        "email",
    )
    joined = {**ROW, "rung": "locator", "decided_by": None, "rung_key_space": "secret.user_ref"}
    told = record_rules._match_rule(joined, {"users": {2}}, sent)
    assert (told.rule, told.column, told.key_space) == ("identity_relationship", None, None)


ADOPTED = {"entity": "customer"}


class _Conn:
    def __init__(self, rows):
        self._rows = rows

    async def execute_core(self, _stmt):
        rows = self._rows
        return type("R", (), {"fetchall": lambda self: rows})()


class _Db:
    def __init__(self, rows):
        self._rows = rows

    def acquire(self):
        rows = self._rows

        class _Held:
            async def __aenter__(self):
                return _Conn(rows)

            async def __aexit__(self, *_):
                return None

        return _Held()


async def _entry(
    monkeypatch,
    served: dict[int, set[str]],
    adopted: dict | None = ADOPTED,
    *,
    refused: Exception | None = None,
    domains: tuple[str, ...] = ("sales",),
    sent: tuple[str, ...] = ("golden_customer", "users"),
) -> tuple[list[RecordRules], list]:
    """The rules told a catalog serving ``domains`` whose role is served ``served``, and the reads
    made as it."""
    import types

    from provisa.api.flight import catalog
    from provisa.api.mcp import entity_tools
    from provisa.entities import groundings, served as entity_served

    def registered(table_id: int, name: str, golden: dict | None) -> types.SimpleNamespace:
        return types.SimpleNamespace(
            id=table_id,
            source_id="wh",
            schema_name="public",
            table_name=name,
            golden_record=golden,
        )

    rows = [registered(1, "golden_customer", adopted), registered(2, "users", None)]
    state = types.SimpleNamespace(model_db=_Db(rows), tables=[])
    reads: list[tuple[str, str]] = []

    async def _sources(_conn, entity):
        assert entity == "customer"
        place = {"domain_id": "sales", "table_id": 2, "table_name": "users"}
        bill = {"domain_id": "billing", "table_id": 3, "table_name": "accounts"}
        return [
            *({**place, "column_name": c} for c in ("id", "email")),
            {**bill, "column_name": "mail"},
        ]

    async def _governed(sql, role):
        reads.append((sql, role))
        if refused is not None:
            raise refused
        name = "accounts" if "billing" in sql else "users"
        return [tuple({**ROW, "source_table": name}.values())]

    async def _built(_state, _kind):
        return {"sales", "billing"}

    monkeypatch.setattr(groundings, "entity_sources", _sources)
    monkeypatch.setattr(entity_tools, "_governed", _governed)
    monkeypatch.setattr(entity_tools, "_built", _built)
    monkeypatch.setattr(catalog, "role_visibility", lambda _s, _r: served)
    views = {
        (entity_served.LINKS, "sales"): 50,
        (entity_served.LINKS, "billing"): 53,
        (entity_served.VALUES, "customer"): 51,
        (entity_served.HUB, "customer"): 52,
    }
    monkeypatch.setattr(entity_served, "served_ids", lambda _tables: views)
    snapshot = _snapshot()
    snapshot.tables = [t for t in snapshot.tables if t.ref.parts[-1] in sent]

    async def _reads_everything(_state, _role):
        return lambda _table: None

    async def _no_profiles(_state, _snapshot, _role):
        return []

    monkeypatch.setattr(publishing, "role_reader", _reads_everything)
    monkeypatch.setattr(publishing, "role_reach", lambda _state, _role: lambda _domain: True)
    monkeypatch.setattr(publishing, "entry_profiles", _no_profiles)
    entry = await publishing.for_entry(state, snapshot, list(domains), "analyst")
    return entry.record_rules, reads


@pytest.mark.asyncio
async def test_the_rules_are_read_as_the_role_the_catalog_is_published_as(monkeypatch):
    told, reads = await _entry(monkeypatch, {2: {"email"}, 50: set(), 51: set(), 52: set()})
    [(sql, role)] = reads
    assert role == "analyst"
    assert "'email'" in sql and "'id'" not in sql  # only the columns it is served
    assert [(r.entity, r.view.parts[-1], r.unreadable) for r in told] == [
        ("customer", "golden_customer", None)
    ]
    assert [(r.rule, r.rows) for r in told[0].rules] == [("identifier", 3)]
    # The names are read through the hub: links and values have no relationship of their own.
    assert "ON h.hub_key = l.hub_key" in sql and "ON v.hub_key = h.hub_key" in sql


@pytest.mark.asyncio
async def test_a_role_served_no_link_table_is_told_nothing_and_reads_nothing(monkeypatch):
    assert await _entry(monkeypatch, {2: {"email"}}) == ([], [])


@pytest.mark.asyncio
async def test_a_catalog_sent_no_golden_record_makes_no_read(monkeypatch):
    assert await _entry(monkeypatch, {2: {"email"}, 50: set()}, adopted=None) == ([], [])


@pytest.mark.asyncio
async def test_a_golden_record_published_without_its_sources_still_says_its_rules(monkeypatch):
    served = {2: {"email"}, 50: set(), 51: set(), 52: set()}
    [told], _reads = await _entry(monkeypatch, served, sent=("golden_customer",))
    assert told.as_document() == {
        "entity": "customer",
        "rules": [
            {
                "rule": "identifier",
                "table": None,
                "column": None,
                "keySpace": "email",
                "rows": 3,
                "minScore": 1.0,
                "maxScore": 1.0,
            }
        ],
    }


@pytest.mark.asyncio
async def test_a_refused_read_is_the_views_outcome_and_not_the_publishs(monkeypatch):
    served = {2: {"email"}, 50: set(), 51: set(), 52: set()}
    [told], _reads = await _entry(monkeypatch, served, refused=PermissionError("not approved"))
    assert told.as_document() == {"entity": "customer", "unreadable": "not approved", "rules": []}


@pytest.mark.asyncio
async def test_a_catalog_is_told_no_rule_of_a_domain_it_does_not_serve(monkeypatch):
    """REQ-2122: the role reads billing's links and its column, and the entry serves sales alone."""
    served = {2: {"email"}, 3: {"mail"}, 50: set(), 51: set(), 52: set(), 53: set()}
    _told, reads = await _entry(monkeypatch, served)
    assert ["billing" in sql for sql, _role in reads] == [False]
    _told, reads = await _entry(monkeypatch, served, domains=("billing", "sales"))
    assert ["billing" in sql for sql, _role in reads] == [True, False]
    assert await _entry(monkeypatch, served, domains=("hr",)) == ([], [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [RuntimeError('relation "public.customers" does not exist'), TimeoutError("deadline")],
)
async def test_a_failed_read_is_kept_for_the_publish_to_report(monkeypatch, failure):
    served = {2: {"email"}, 50: set(), 51: set(), 52: set()}
    [told], _reads = await _entry(monkeypatch, served, refused=failure)
    assert told.failure == str(failure)
    # The catalog is told its rules are unread, and not what the source said.
    assert told.as_document() == {
        "entity": "customer",
        "unreadable": "the rules could not be read",
        "rules": [],
    }


@pytest.mark.parametrize(("related", "refused"), [(True, []), (False, ["V002", "V002"])])
def test_the_read_joins_only_as_the_registered_relationships_do(related, refused):
    """The validator holds the read to approved relationships as any statement (V002): a link table
    and a values table each reach the hub, and have none to each other."""
    from sqlglot import exp

    from provisa.compiler.sql_gen import CompilationContext, JoinMeta, TableMeta
    from provisa.compiler.stage2 import GovernanceContext
    from provisa.entities.build import HUB_COLUMNS, LINK_COLUMNS
    from provisa.entities.record_rules import rules_sql
    from tests.sql_text import validate_sql

    ctx, gov = CompilationContext(), GovernanceContext()
    columns = {
        "customer": [c for c, _ in HUB_COLUMNS],
        "customer__values": ["hub_key", "role", "key_space", "value", "source_ref", "reason"],
        "links": [c for c, _ in LINK_COLUMNS],
    }
    for i, (name, named) in enumerate(columns.items(), 1):
        ctx.tables[name] = TableMeta(
            table_id=i,
            field_name=name,
            type_name=name,
            source_id="s",
            catalog_name="s",
            schema_name="d",
            table_name=name,
            domain_id="d",
            source_type="postgresql",
        )
        gov.table_map[f"d.{name}"] = i
        gov.all_columns[i] = [(c, "varchar") for c in named]
        gov.visible_columns[i] = None
    if related:
        ctx.joins = {
            (name, "customer"): JoinMeta(
                source_column="hub_key",
                target_column="hub_key",
                source_column_type="varchar",
                target_column_type="varchar",
                target=ctx.tables["customer"],
                cardinality="many-to-one",
            )
            for name in ("links", "customer__values")
        }
    links, hub, values = (exp.table_(n, db="d") for n in ("links", "customer", "customer__values"))
    sql = rules_sql(links, (hub, values), "customer", {"users": {"email"}})
    role = {"id": "analyst", "capabilities": [], "domain_access": ["*"]}
    assert [v.code for v in validate_sql(sql, ctx, gov, role, [])] == refused
