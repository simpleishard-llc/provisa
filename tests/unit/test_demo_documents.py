# Copyright (c) 2026 Kenneth Stott
# Canary: a03a623b-1449-4fe9-ac38-1097a4c49b4c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: the default demo's documents (demo/files/documents) load into its reference library at
start, indexed and cited by the terms and tagged columns they explain, once however often it
starts; and every build of Provisa that ships the demo ships them. Against a real control plane
(embedded PostgreSQL) holding the shipped configuration; the domain tables, which an engine builds,
are covered by tests/integration/test_demo_context_pages_e2e.py."""

# Requirements: REQ-2282, REQ-1858

from __future__ import annotations

import shutil
from types import SimpleNamespace

import pytest
import yaml

from provisa.api import demo_context
from provisa.core.config_loader import apply_config, parse_config_dict, read_config_with_includes
from tests.unit.test_demo_class_grounding import _REPO, launched, plane  # noqa: F401 - fixtures

_DIRECTORY = _REPO / "demo" / "files" / "documents"
_TITLES = {"Shelter Policy", "Data Requirements", "Pet Classification Methodology"}


@pytest.fixture
async def demo(plane, monkeypatch):  # noqa: F811
    from provisa.reference_library import domain_tables

    config = _REPO / "config" / "provisa-install.yaml"
    async with plane.acquire() as conn:
        await apply_config(parse_config_dict(read_config_with_includes(config)), conn)
    refreshed: list[int] = []

    async def refresh(document_id, before):
        refreshed.append(document_id)

    monkeypatch.setattr(domain_tables, "refresh_document", refresh)
    return SimpleNamespace(model_db=plane, refreshed=refreshed)


async def _library(state) -> dict[str, tuple[int, str]]:
    from provisa.reference_library import store

    async with state.model_db.acquire() as conn:
        return {d.title: (d.id, d.index_status) for d in await store.documents(conn)}


async def test_the_documents_load_indexed_and_cited_once(demo):
    from provisa.reference_library import citations

    assert await demo_context.load_documents(demo, _DIRECTORY) == 3
    first = await _library(demo)
    assert set(first) == _TITLES
    assert {status for _, status in first.values()} == {"ready"}
    async with demo.model_db.acquire() as conn:
        cited = [c for id_, _ in first.values() for c in await citations.citing(conn, id_)]
    listed = demo_context.read_manifest(_DIRECTORY)
    assert len(cited) == sum(len(e["terms"]) + len(e.get("tags", [])) for e in listed)
    assert {c.state for c in cited} == {citations.CURRENT}

    assert await demo_context.load_documents(demo, _DIRECTORY) == 0
    assert await _library(demo) == first
    assert sorted(demo.refreshed) == sorted(id_ for id_, _ in first.values())


async def test_a_document_changed_by_a_release_replaces_the_one_loaded(demo, tmp_path):
    await demo_context.load_documents(demo, _DIRECTORY)
    first = await _library(demo)
    changed = tmp_path / "documents"
    shutil.copytree(_DIRECTORY, changed)
    policy = changed / "shelter-policy.md"
    policy.write_text(policy.read_text() + "\n## Visitors\n\nVisitors sign in at the desk.\n")
    assert await demo_context.load_documents(demo, changed) == 1
    assert await _library(demo) == first


async def test_a_role_is_shown_the_documents_of_its_domains(demo):
    from provisa.reference_library import store
    from provisa.reference_library.retrieve import readable

    await demo_context.load_documents(demo, _DIRECTORY)
    async with demo.model_db.acquire() as conn:
        documents = await store.documents(conn)
    config = parse_config_dict(read_config_with_includes(_REPO / "config" / "provisa-install.yaml"))
    [analyst] = [r for r in config.roles if r.id == "pet_analyst"]

    def shown(domains) -> set[str]:
        return {d.title for d in documents if readable(frozenset(domains), frozenset(d.domains))}

    assert shown(analyst.domain_access) == _TITLES
    assert shown({"pet-store"}) == _TITLES - {"Shelter Policy"}
    assert shown({"sales"}) == set()


def test_the_default_demo_and_a_named_demo_with_a_manifest_have_them(monkeypatch, tmp_path):
    """REQ-1858 (amended 2026-12-18): a named demo's documents are its own folder's, when it ships
    a manifest; the default demo's are beside the pet store's data."""
    source = SimpleNamespace(id="pet-store-sqlite", path=str(tmp_path / "files" / "x.sqlite"))
    config = SimpleNamespace(sources=[source])
    monkeypatch.setenv("PROVISA_DEMO", "true")
    monkeypatch.delenv("PROVISA_NAMED_DEMO_DIR", raising=False)
    assert demo_context.documents_directory(config) == tmp_path / "files" / "documents"
    assert demo_context.documents_directory(SimpleNamespace(sources=[])) is None
    named = tmp_path / "harbor"
    named.mkdir()
    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(named))
    assert demo_context.documents_directory(config) is None
    (named / "documents").mkdir()
    (named / "documents" / "documents.yaml").write_text("documents: []\n")
    assert demo_context.documents_directory(config) == named / "documents"
    monkeypatch.delenv("PROVISA_NAMED_DEMO_DIR")
    monkeypatch.setenv("PROVISA_DEMO", "false")
    assert demo_context.documents_directory(config) is None


_STARTHERE = _REPO / "demo" / "named" / "starthere"


@pytest.fixture
async def starthere(plane, monkeypatch):  # noqa: F811
    """The Start here demo's configuration loaded, as its template is (REQ-1858)."""
    from provisa.core.demo_bundles import store_namespaces
    from provisa.reference_library import domain_tables

    for name, value in store_namespaces(_STARTHERE).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(_STARTHERE))
    raw = read_config_with_includes(_STARTHERE / "config.yaml")
    raw["tag_assignments"] += [
        {
            "tag_id": "identifier",
            "object_type": "table",
            "table_ref": "inquiries-sqlite.default.users",
        },
        {"tag_id": "defined", "object_type": "term", "term": "referral"},
        {"tag_id": "defined", "object_type": "term", "term": "customer"},
    ]
    async with plane.acquire() as conn:
        await apply_config(parse_config_dict(raw), conn)

    async def refresh(document_id, before):
        return None

    monkeypatch.setattr(domain_tables, "refresh_document", refresh)
    return SimpleNamespace(model_db=plane)


async def test_a_named_demo_s_manifest_loads_its_documents_cited(starthere):
    """Start here's manifest, the pet store's data requirements, cited by its terms and tags."""
    from provisa.reference_library import citations

    directory = demo_context.manifest_directory(_STARTHERE)
    assert directory == _STARTHERE / "documents"
    assert await demo_context.load_documents(starthere, directory) == 1
    library = await _library(starthere)
    assert set(library) == {"Data Requirements"}
    [(document_id, _)] = library.values()
    async with starthere.model_db.acquire() as conn:
        cited = await citations.citing(conn, document_id)
    [entry] = demo_context.read_manifest(directory)
    assert len(cited) == len(entry["terms"]) + len(entry["tags"])
    assert {c.state for c in cited} == {citations.CURRENT}


async def test_a_manifest_tag_cites_a_table_a_term_or_an_entity(starthere, tmp_path):
    from provisa.reference_library import citations

    directory = tmp_path / "documents"
    directory.mkdir()
    (directory / "data-requirements.md").write_bytes(
        (_STARTHERE / "documents" / "data-requirements.md").read_bytes()
    )
    tags = [
        {"tag": "identifier", "table": "users", "section": "Customer Records"},
        {"tag": "defined", "term": "referral", "section": "Referral Records"},
        {"tag": "defined", "entity": "customer", "section": "Customer Records"},
    ]
    manifest = {
        "documents": [{"file": "data-requirements.md", "domains": ["pet-store"], "tags": tags}]
    }
    (directory / "documents.yaml").write_text(yaml.safe_dump(manifest))
    assert await demo_context.load_documents(starthere, directory) == 1
    [(document_id, _)] = (await _library(starthere)).values()
    async with starthere.model_db.acquire() as conn:
        cited = await citations.citing(conn, document_id)
    assert len(cited) == 3
    assert {c.citer_kind for c in cited} == {citations.TAG_ASSIGNMENT}


@pytest.mark.parametrize(
    ("tagged", "refused"),
    [
        ({"tag": "pii", "entity": "referral"}, "no entity 'referral' is declared"),
        ({"tag": "pii", "term": "vessel"}, "the glossary has no term 'vessel'"),
        ({"tag": "pii", "table": "vessels"}, "no table 'vessels' is registered"),
        ({"tag": "pii"}, "names nothing"),
        ({"tag": "pii", "table": "users", "term": "customer"}, "names table, term"),
    ],
)
async def test_a_manifest_tag_naming_nothing_held_is_refused_by_name(
    starthere, tmp_path, tagged, refused
):
    directory = tmp_path / "documents"
    directory.mkdir()
    (directory / "notes.md").write_text("# Notes\n\n## Customer Records\n\nWho asks.\n")
    entry = {
        "file": "notes.md",
        "domains": ["pet-store"],
        "tags": [{**tagged, "section": "Customer Records"}],
    }
    (directory / "documents.yaml").write_text(yaml.safe_dump({"documents": [entry]}))
    with pytest.raises(ValueError, match=refused):
        await demo_context.load_documents(starthere, directory)


async def test_a_template_is_prepared_with_its_demo_s_documents(monkeypatch, tmp_path):
    """REQ-1858: a template loads the documents its demo's folder ships, in its own org; a demo
    shipping none loads nothing, and a manifest refused leaves the template not ready by name."""
    from provisa.api import demo_templates
    from provisa.core.request_context import current_org

    loaded: list[tuple[str | None, object]] = []

    async def load(state, directory):
        loaded.append((current_org.get(), directory))
        return 1

    async def built(*_args):
        return []

    monkeypatch.setattr(demo_context, "load_documents", load)
    monkeypatch.setattr("provisa.reference_library.domain_tables.first_builds", built)
    monkeypatch.setattr(demo_templates, "template_seed", lambda _org: None)
    monkeypatch.setattr(demo_templates, "build_entities", built)
    monkeypatch.setattr(demo_templates, "entity_views_unbuilt", lambda _org: built())
    demo = SimpleNamespace(name="harbor", directory=tmp_path)
    assert await demo_templates.documents_template(demo, "sbxtplharbor") == []
    assert loaded == []
    (tmp_path / "documents").mkdir()
    (tmp_path / "documents" / "documents.yaml").write_text("documents: []\n")
    assert await demo_templates.documents_template(demo, "sbxtplharbor") == []
    assert loaded == [("sbxtplharbor", tmp_path / "documents")]

    async def refuse(state, directory):
        raise ValueError("notes.md: the glossary has no term 'vessel'")

    monkeypatch.setattr(demo_context, "load_documents", refuse)
    assert await demo_templates.documents_template(demo, "sbxtplharbor") == [
        "notes.md: the glossary has no term 'vessel'"
    ]


async def test_a_templates_documents_are_followed_by_its_library_tables_and_entities(
    monkeypatch, tmp_path
):
    """REQ-2281, REQ-2282: once a template's documents load, its library's tables are built and
    then its entities again, in its own org, so its record holds a build of the link view of each
    domain the documents reach (a text target the model declares only now). Built by nothing in
    the template, its sandbox was refused (hasuramigration: entity_links__store with no record,
    run 51095907360). Entities not built then leave the template not ready, by name."""
    from provisa.api import demo_templates
    from provisa.core.request_context import current_org
    from provisa.reference_library import domain_tables

    steps: list[tuple[str, str | None]] = []
    seed = object()

    async def load(state, directory):
        steps.append(("documents", current_org.get()))
        return 1

    async def library(state):
        steps.append(("library", current_org.get()))
        return []

    async def entities(config, org_id):
        assert config is seed
        steps.append(("entities", org_id))
        return unbuilt

    async def views_unbuilt(org_id):
        steps.append(("entity views", org_id))
        return held_unbuilt

    unbuilt: list[str] = []
    held_unbuilt: list[str] = []
    monkeypatch.setattr(demo_context, "load_documents", load)
    monkeypatch.setattr(domain_tables, "first_builds", library)
    monkeypatch.setattr(demo_templates, "template_seed", lambda _org: seed)
    monkeypatch.setattr(demo_templates, "build_entities", entities)
    monkeypatch.setattr(demo_templates, "entity_views_unbuilt", views_unbuilt)
    (tmp_path / "documents").mkdir()
    (tmp_path / "documents" / "documents.yaml").write_text("documents: []\n")
    demo = SimpleNamespace(name="harbor", directory=tmp_path)
    assert await demo_templates.documents_template(demo, "sbxtplharbor") == []
    assert steps == [
        ("documents", "sbxtplharbor"),
        ("library", "sbxtplharbor"),
        ("entities", "sbxtplharbor"),
        ("entity views", "sbxtplharbor"),
    ]
    held_unbuilt = ["view-entity_views.entity_links__store_824d80d7: no such table: sections"]
    assert await demo_templates.documents_template(demo, "sbxtplharbor") == held_unbuilt
    unbuilt = ["account: never"]
    assert await demo_templates.documents_template(demo, "sbxtplharbor") == ["account: never"]


async def test_a_templates_entity_views_not_built_are_named(monkeypatch):
    """REQ-2281: each entity view registered in the template, and only those, is judged by its
    record, in the template's org: a failed build is recorded on the view, not raised."""
    from provisa.api import app, demo_template_views, demo_templates
    from provisa.core.request_context import current_org
    from provisa.entities import served
    from provisa.mv.models import MVDefinition
    from provisa.mv.registry import MVRegistry

    registry = MVRegistry()
    link = served.link_table("store")
    for mv_id, view, entity in (
        (link.mv_id, link, (link.kind, link.key)),
        ("view-views.view_orders", None, None),
    ):
        registry.register(
            MVDefinition(
                id=mv_id,
                source_tables=[],
                target_catalog="mat_store",
                target_schema="views_store",
                target_table="t",
                sql="SELECT 1",
                view_schema=view.schema_name if view else "views",
                view_table=view.table_name if view else "view_orders",
                entity_view=entity,
            )
        )
    judged: list[tuple[set[str], str | None]] = []

    async def unbuilt(state, ids, unresolved):
        judged.append((ids, current_org.get()))
        return [f"{i}: stale" for i in sorted(ids)]

    monkeypatch.setattr(app, "state", SimpleNamespace(mv_registry=registry))
    monkeypatch.setattr(demo_template_views, "_unbuilt", unbuilt)
    assert await demo_templates.entity_views_unbuilt("sbxtplharbor") == [f"{link.mv_id}: stale"]
    assert judged == [({link.mv_id}, "sbxtplharbor")]


def test_every_build_that_ships_the_demo_ships_its_documents():
    """The image, the wheel and a cloud patch each name the demo's data file by file; the Windows
    installer copies demo/files whole."""
    for path, named in (
        ("Dockerfile", "COPY demo/files/documents/ ./config/demo/files/documents/"),
        ("scripts/build-wheel.sh", '"${REPO_ROOT}/demo/files/documents"'),
        ("pyproject.toml", '"_config/demo/files/documents/*"'),
        ("scripts/deploy-cloud.sh", "demo/files/inquiries.sqlite demo/files/documents"),
    ):
        assert named in (_REPO / path).read_text(), path


async def test_the_context_step_leaves_the_entities_to_the_first_build(demo, monkeypatch, tmp_path):
    """The demo's entity views get their first build after the schema build that registered
    them (provisa/api/app.py, entities.views.first_builds); the context step builds none itself."""
    from provisa.api import app
    from provisa.entities import views
    from provisa.entities.text import scope
    from provisa.vector import text_runtime

    built: list[str] = []
    refreshed: list[frozenset] = []

    async def build_entities(*args, **kwargs):
        built.append("entities")

    async def refresh_text(state, *, only):
        refreshed.append(only)

    async def no_targets(conn):
        return []

    async def no_scan(log):
        return None

    async def no_documents(state, directory):
        return 0

    monkeypatch.setattr(views, "refresh", build_entities)
    monkeypatch.setattr(views, "first_builds", build_entities)
    monkeypatch.setattr(text_runtime, "refresh_all", refresh_text)
    monkeypatch.setattr(scope, "load_targets", no_targets)
    monkeypatch.setattr(demo_context, "_scan_text", no_scan)
    monkeypatch.setattr(demo_context, "load_documents", no_documents)
    monkeypatch.setattr(demo_context, "documents_directory", lambda config: tmp_path)
    monkeypatch.setattr(app, "state", SimpleNamespace(config=None, model_db=demo.model_db))

    import logging

    await demo_context.load(logging.getLogger(__name__))
    assert refreshed == [frozenset(), frozenset()]
    assert built == []
