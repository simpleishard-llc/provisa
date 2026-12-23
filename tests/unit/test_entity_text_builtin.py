# Copyright (c) 2026 Kenneth Stott
# Canary: df82a360-ac41-460c-ba94-61a9a1bbea7e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-02) BUILT-IN TEXT ENTITIES: with no entity made first, a scan of prose
makes Person and Organization (and Place, Product) rows from the names the model finds, each
linked to its mention in the text's domain link table; the hub rows are the distinct normalized
names, merged by the normal build, keyed as the mentions are; the hubs are served in the Entities
domain like any entity's.

The model's detections are stubbed (no staged model); the build runs on DuckDB."""

# Requirements: REQ-2282

from __future__ import annotations

import duckdb
import pytest
from sqlglot import exp

from provisa.entities import served
from tests.unit._entity_view_rows import view_row
from provisa.entities.build import MAX_ROUNDS, BuildTargets, Resolution, transpiled
from provisa.entities.model import ENTITIES_DOMAIN_ID
from provisa.entities.normalize import normalize_expr
from provisa.entities.text import patterns as pl
from provisa.entities.text.analyzer import Analyzer
from provisa.entities.text.builtin import BY_ENTITY, BY_KEY, TERM_BASE, TYPES, served_rows
from provisa.entities.text.matcher import Detected
from provisa.entities.text.mentions import TextRow, link_rows
from provisa.entities.text.ner import (
    IGNORE,
    REVIEW,
    TypeSetting,
    added_mentions,
    parse_settings,
)
from provisa.entities.text.scope import ScanTarget
from tests.helpers import finishing

_TEXT = "Ada Lovelace met Acme Corp. in London about the Widget Pro, in French, on Jan 5."
_SPANS = [
    Detected("Ada Lovelace", "PERSON", 0.95, (0, 12)),
    Detected("Acme Corp.", "ORG", 0.9, (0, 10)),
    Detected("London", "GPE", 0.88, (0, 6)),
    Detected("Widget Pro", "PRODUCT", 0.7, (0, 10)),
    Detected("French", "NORP", 0.8, (0, 6)),
    Detected("Jan 5", "DATE", 0.99, (0, 5)),
]
_TARGET = ScanTarget(5, "pg", "public", "notes", "sales", "body")
TARGETS = BuildTargets(
    obs_ref=lambda domain: exp.table_(f"obs_{domain}", quoted=True),
    veto_ref=lambda domain: exp.table_(f"vetoes_{domain}", quoted=True),
    aliases_ref=lambda domain: exp.table_(f"aliases_{domain}", quoted=True),
    hub_table=lambda entity: exp.table_(f"hub_{entity}", quoted=True),
    link_table=lambda domain: exp.table_(f"links_{domain}", quoted=True),
    stage_table=lambda name: exp.table_(f"stage_{name}", quoted=True),
    values_table=lambda entity: exp.table_(f"values_{entity}", quoted=True),
    weights_table=lambda domain: exp.table_(f"weights_{domain}", quoted=True),
    blocks_table=lambda domain: exp.table_(f"blocks_{domain}", quoted=True),
)


class _Detector:
    fingerprint = "test model 1"

    def detect(self, text: str) -> list[Detected]:
        return [d for d in _SPANS if d.text in text]


@pytest.fixture
def con():
    c = duckdb.connect()
    yield c
    c.close()


def _normalize(con, entity: str, surface: str) -> str | None:
    rules = BY_ENTITY[entity].name_rules
    [sql] = transpiled([exp.select(normalize_expr(exp.Literal.string(surface), rules))], "duckdb")
    [(value,)] = con.execute(sql).fetchall()
    return value


def _build_hub(con, entity: str, found: list[tuple[str, str]]) -> list[tuple]:
    """One refresh of a built-in entity, as the runner runs it: no groundings, its approved names
    its only observations."""
    resolution = Resolution(
        BY_ENTITY[entity].as_entity(), [], [], TARGETS, [], now="2026-12-02 10:00:00", found=found
    )
    statements = resolution.setup()
    while statements is not None:
        for sql in transpiled(statements, "duckdb"):
            con.execute(sql)
        for _ in range(MAX_ROUNDS):
            for sql in transpiled(resolution.step(), "duckdb"):
                con.execute(sql)
            [(moved,)] = con.execute(transpiled([resolution.changed()], "duckdb")[0]).fetchall()
            for sql in transpiled(resolution.advance(), "duckdb"):
                con.execute(sql)
            if int(moved) == 0:
                break
        statements = resolution.next_stage()
    for sql in transpiled(finishing(resolution), "duckdb"):
        con.execute(sql)
    return con.execute(
        f'SELECT hub_key, display_name, norm_name FROM "hub_{entity}" ORDER BY norm_name'
    ).fetchall()


def _scan(con, settings):
    analyzer = Analyzer(pl.build([], [], []), _Detector(), settings)
    scanned = analyzer(_TEXT, None)
    normalized = {
        (p.entity, p.surface): _normalize(con, p.entity, p.surface) for p in scanned.proposals
    }
    mentions = [*scanned.mentions, *added_mentions(scanned.proposals, normalized)]
    rows = link_rows(_TARGET, [(TextRow(_TEXT, "ck-1"), mentions)], now="2026-12-02 10:00:00")
    return scanned, normalized, rows


def test_with_no_entity_defined_a_scan_makes_text_entity_rows_with_mention_links(con):
    scanned, normalized, rows = _scan(con, parse_settings(None, []))
    # Each type handled add (the default for person, organization, place and product) offers its
    # names; the group type is ignored and the date is a value type.
    assert sorted(p.entity for p in scanned.proposals) == [
        "text_organization",
        "text_person",
        "text_place",
        "text_product",
    ]
    linked = {(kind, key) for kind, key, *_ in rows}
    for p in scanned.proposals:
        # The approved names are the hub's observations; each hub row is keyed as its mention.
        hub = _build_hub(con, p.entity, [(normalized[(p.entity, p.surface)], p.surface)])
        [(key, display, norm)] = hub
        assert (display, norm) == (p.surface, normalized[(p.entity, p.surface)])
        assert (f"text:entity:{p.entity}", key) in linked
    # The organization's name is folded by the organization rules (legal suffix, punctuation).
    assert normalized[("text_organization", "Acme Corp.")] == "acme"
    assert normalized[("text_person", "Ada Lovelace")] == "ada lovelace"
    # Each mention row is of the scanned text column, scored by the model's confidence.
    person = next(r for r in rows if r[0] == "text:entity:text_person")
    assert (person[2], person[3], person[4], person[5]) == ("notes.body", "notes", "body", _TEXT)
    assert person[10] == 0.95


def test_equal_names_found_twice_merge_into_one_hub_row(con):
    hub = _build_hub(
        con,
        "text_organization",
        [("acme", "Acme Corp."), ("acme", "ACME Corp"), ("globex", "Globex")],
    )
    assert [norm for _k, _d, norm in hub] == ["acme", "globex"]
    assert hub[0][0] == pl.hub_key("text_organization", "acme")


def test_an_ignored_type_keeps_no_mention_and_review_links_none_until_approved(con):
    types = dict(parse_settings(None, []).types)
    types["person"] = TypeSetting(IGNORE)
    types["organization"] = TypeSetting(REVIEW)
    settings = parse_settings(
        {"types": {k: {"handling": s.handling} for k, s in types.items()}}, []
    )
    scanned, _normalized, rows = _scan(con, settings)
    assert "text_person" not in {p.entity for p in scanned.proposals}
    [org] = [p for p in scanned.proposals if p.entity == "text_organization"]
    assert org.handling == REVIEW
    kinds = {kind for kind, *_ in rows}
    assert "text:entity:text_person" not in kinds
    assert "text:entity:text_organization" not in kinds
    assert "text:entity:text_place" in kinds


class _CompanyDetector:
    fingerprint = "test model 1"

    def detect(self, text: str) -> list[Detected]:
        return [Detected("Acme Corp", "ORG", 0.9, (0, 9)), Detected("Globex", "ORG", 0.81, (0, 6))]


def test_resolve_against_links_a_matching_mention_to_the_table_entitys_row():
    company = pl.EntityValues("company", rows=(("k-acme", "acme corp", "Acme Corp"),))
    settings = parse_settings(
        {"types": {"organization": {"handling": "add", "resolve_against": "company"}}},
        ["company"],
    )
    analyzer = Analyzer(pl.build([company], [], []), _CompanyDetector(), settings)
    scanned = analyzer("Acme Corp met Globex.", None)
    # Acme Corp is a company row; Globex matches none, so it stays a text-only organization row.
    assert [(m.key.entity, m.key.key) for m in scanned.mentions] == [("company", "k-acme")]
    assert [(p.entity, p.surface) for p in scanned.proposals] == [("text_organization", "Globex")]


def test_built_in_hubs_are_served_in_the_entities_domain_numbered_apart_from_terms():
    rows = served_rows()
    assert [r["name"] for r in rows] == [t.entity for t in TYPES]
    # REQ-2281 (amended 2026-12-01): each built-in entity's hub and values table is a registered
    # view of the Entities domain, its stored name apart from any term-based entity's.
    views = [v for t in TYPES for v in (served.hub_table(t.entity), served.values_table(t.entity))]
    assert len({v.table_name for v in views}) == 2 * len(TYPES)
    assert all(v.domain_id == ENTITIES_DOMAIN_ID for v in views)
    assert served.hub_table("text_person").table_name != served.hub_table("person").table_name
    assert all(t.term_id >= TERM_BASE for t in TYPES)
    ids = {(v.kind, v.key): 1000 + i for i, v in enumerate(views)}
    rels = served.relationships(rows, [], registered=[], naming_rules=[], ids=ids, tables={})
    # Each values table relates to its hub; no source table is related (no groundings).
    assert sorted(r["id"] for r in rels) == sorted(
        served.values_relationship_id(t.entity) for t in TYPES
    )


def test_a_built_in_name_is_reserved():
    from provisa.entities.text.builtin import is_builtin

    assert is_builtin("text_organization") and not is_builtin("organization")
    assert BY_KEY["organization"].entity == "text_organization"


def _build_served_model(monkeypatch, tables: list[dict], relationships: list[dict]) -> None:
    """The schema build (``app_loaders._build_and_register_schemas``) over ``tables``, unprefixed
    domain names (the default), as a rebuild after an entity change runs it."""
    import provisa.api.app as appmod
    from provisa.api import app_loaders
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.core import domain_policy
    from provisa.core.models import DERIVED_SOURCE_ID

    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    state = appmod.state
    for name in ("roles", "schemas", "contexts", "rls_contexts", "table_path_maps", "proto_files"):
        monkeypatch.setattr(state, name, {}, raising=False)
    monkeypatch.setattr(state, "graphql_remote_sources", {}, raising=False)
    monkeypatch.setattr(state, "source_types", {DERIVED_SOURCE_ID: "duckdb"}, raising=False)
    monkeypatch.setattr(state, "source_catalogs", {DERIVED_SOURCE_ID: "derived"}, raising=False)
    for t in tables:
        t.setdefault("governance", "pre-approved")
        t.setdefault("write_ops", [])
        t.setdefault("write_returns_rows", True)
        t.setdefault("write_refused_forms", [])
    app_loaders._build_and_register_schemas(
        roles=[
            {
                "id": "r",
                "description": "Test role.",
                "capabilities": ["usage"],
                "domain_access": [ENTITIES_DOMAIN_ID],
            }
        ],
        tables=tables,
        relationships=relationships,
        col_types_converted={
            t["id"]: [
                ColumnMetadata(column_name=c["column_name"], data_type="varchar", is_nullable=True)
                for c in t["columns"]
            ]
            for t in tables
        },
        naming_rules=[],
        domains=[{"id": ENTITIES_DOMAIN_ID}],
        domain_prefix=False,
        kafka_physical={},
        tracked_functions=[],
        tracked_webhooks=[],
        gql_object_cols={},
        rls_rules=[],
        metrics=[],
        withdrawn_tables=[],
        withdrawn_relationships=[],
    )


@pytest.mark.parametrize("gql", ["snake", "apollo_graphql"])
def test_every_built_values_table_is_served_under_its_own_sql_name(monkeypatch, gql):
    # Integration run 46922495885 (GraphQL convention snake): with the built-in entities' values
    # tables built beside party's, each ``<entity>__values`` table took SQL name 'values' (the
    # part after '__', read as a domain prefix) and the build refused the model,
    # NamesClashRefused.
    from provisa.api.app import state
    from provisa.compiler import naming
    from provisa.compiler.names_table import build_model_names

    # Restored after the test: the deployment's conventions are module state.
    monkeypatch.setattr(naming, "_gql_convention", naming._gql_convention)
    monkeypatch.setattr(naming, "_sql_convention", naming._sql_convention)
    naming.configure(gql=gql, sql="snake")

    rows = [*served_rows(), {"name": "party", "term_id": 3}]
    # REQ-2281 (amended 2026-12-01): each hub and values table a registered view, served under
    # its alias (its model name), related by its registration's id.
    views = [v for r in rows for v in (served.hub_table(r["name"]), served.values_table(r["name"]))]
    tables = [view_row(v, 1000 + i, ["r"]) for i, v in enumerate(views)]
    rels = served.relationships(
        rows,
        [],
        registered=[],
        naming_rules=[],
        ids=served.served_ids(tables),
        tables={t["id"]: t for t in tables},
    )
    _build_served_model(monkeypatch, tables, rels)
    from provisa.api.app_loaders import whole_model_context

    model_input, context = whole_model_context(state, tables, [])
    names = build_model_names(context, model_input, "refuse")
    sql = {t["alias"]: names.sql_address(t["id"])[1] for t in tables}
    assert sql == {name: naming.apply_sql_name(name) for name in sql}
    assert sql["party__values"] != sql["text_person__values"]
