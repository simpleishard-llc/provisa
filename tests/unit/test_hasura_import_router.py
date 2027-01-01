# Copyright (c) 2026 Kenneth Stott
# Canary: 4a7d81f3-2ce6-4d70-9b45-6c0f1d9a3e28
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The interactive Hasura v2 / DDN importer (REQ-1483).

What is pinned here is the two-step contract the admin UI depends on: preview converts and writes
NOTHING, apply loads exactly the YAML it was handed. Plus the staging rules that let one uploaded
file reach converters that read directories.
"""

from __future__ import annotations

import base64
import io
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import yaml

from provisa.api.admin import import_router as ir
from provisa.api.errors import ApiError
from provisa.import_shared.upload import DDN, HASURA_V2, UploadError, detect_flavor, staged_upload
from tests.bound_statements import Handed

# A consolidated v2 export: exactly what `export_metadata` returns, which is what an administrator
# has on hand when they are not zipping a metadata directory.
V2_DOCUMENT = {
    "version": 3,
    "sources": [
        {
            "name": "pg1",
            "kind": "postgres",
            "configuration": {
                "connection_info": {
                    "database_url": "postgres://u:p@db.example.com:5432/shop",
                }
            },
            "tables": [
                {
                    "table": {"schema": "public", "name": "orders"},
                    "select_permissions": [
                        {"role": "customer", "permission": {"columns": ["id", "total"]}}
                    ],
                }
            ],
        }
    ],
    "query_collections": [{"name": "allowed-queries"}],
}


def _request(caps: tuple[str, ...] = ("org_settings",)):
    return SimpleNamespace(
        state=SimpleNamespace(
            identity=SimpleNamespace(user_id="admin@example.com", roles=list(caps))
        )
    )


def _preview_req(doc, filename="metadata.yaml", **kw):
    return ir.ImportPreviewRequest(
        filename=filename,
        content_b64=base64.b64encode(yaml.dump(doc).encode()).decode(),
        **kw,
    )


def _grant(monkeypatch, caps: set[str]) -> None:
    """The gate resolves capabilities through the app state; give it a fixed answer."""
    import provisa.api.admin.capabilities as capmod

    monkeypatch.setattr(capmod, "_resolved_capabilities", lambda _identity, _state: caps)


@pytest.mark.asyncio
async def test_preview_converts_a_consolidated_v2_document(monkeypatch):
    _grant(monkeypatch, {"org_settings"})
    resp = await ir.preview_import(_preview_req(V2_DOCUMENT), _request())

    assert resp.flavor == HASURA_V2
    assert resp.summary.sources == 1
    assert resp.summary.source_ids == ["pg1"]
    assert resp.summary.tables == 1
    assert "customer" in resp.summary.role_ids
    parsed = yaml.safe_load(resp.config_yaml)
    assert [s["id"] for s in parsed["sources"]] == ["pg1"]


@pytest.mark.asyncio
async def test_preview_reports_export_sections_it_cannot_convert(monkeypatch):
    _grant(monkeypatch, {"org_settings"})
    resp = await ir.preview_import(_preview_req(V2_DOCUMENT), _request())
    assert "query_collections" in {w.category for w in resp.warnings}


@pytest.mark.asyncio
async def test_preview_accepts_the_api_envelope(monkeypatch):
    """`export_metadata` wraps the metadata in {resource_version, metadata}; both forms convert."""
    _grant(monkeypatch, {"org_settings"})
    resp = await ir.preview_import(
        _preview_req({"resource_version": 7, "metadata": V2_DOCUMENT}), _request()
    )
    assert resp.summary.source_ids == ["pg1"]


@pytest.mark.asyncio
async def test_preview_rejects_an_upload_it_cannot_read(monkeypatch):
    _grant(monkeypatch, {"org_settings"})
    req = ir.ImportPreviewRequest(
        filename="metadata.yaml", content_b64=base64.b64encode(b"[1, 2, 3]").decode()
    )
    with pytest.raises(ApiError) as exc:
        await ir.preview_import(req, _request())
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_preview_requires_an_import_right(monkeypatch):
    """REQ-1327: the page and its preview open to a holder of any right an imported object asks;
    a right no imported object asks is refused, naming the ones that would do."""
    _grant(monkeypatch, {"observability"})
    with pytest.raises(ApiError) as exc:
        await ir.preview_import(_preview_req(V2_DOCUMENT), _request(("observability",)))
    assert exc.value.status_code == 403 and exc.value.code == "import.right_required"
    assert "table_registration" in str(exc.value.detail)
    _grant(monkeypatch, {"table_registration"})
    resp = await ir.preview_import(_preview_req(V2_DOCUMENT), _request(("table_registration",)))
    assert resp.summary.source_ids == ["pg1"]


@pytest.mark.parametrize(
    ("object_type", "right"),
    [
        ("product", "data_product_rw"),
        ("term", "glossary_rw"),
        ("document", "glossary_rw"),
        ("section", "glossary_rw"),
        ("rls_rule", "masking_config"),
        ("role", "user_management"),
        ("agent", "agent_rw"),
        ("domain", "org_settings"),
        ("table", "table_registration"),
        ("column", "table_registration"),
        ("metric", "table_registration"),
        ("relationship", "table_registration"),
        ("source", "table_registration"),
        ("command", "table_registration"),
    ],
)
def test_a_tag_asks_the_right_of_the_object_it_is_on(monkeypatch, object_type, right):
    """As the tag form asks it, of the document as written and of it as parsed."""
    from provisa.core.config_loader import parse_config_dict

    written = {"tag_assignments": [{"tag_id": "reviewed", "object_type": object_type}]}
    parsed = parse_config_dict({"sources": [], "tables": [], "domains": [], "roles": [], **written})
    every = set(ir.IMPORT_RIGHTS)
    for held, admitted in (({right}, True), (every, True), (every - {right}, False)):
        _grant(monkeypatch, held)
        for ask in (
            lambda: ir._require_section_rights_as_written(_request(), written),
            lambda: ir._require_section_rights(_request(), parsed),
        ):
            if admitted:
                ask()
                continue
            with pytest.raises(ApiError) as refused:
                ask()
            assert refused.value.params == {"sections": "tag_assignments", "rights": right}


def test_the_import_page_opens_on_the_orgs_object_rights_never_the_platforms():
    """The platform holds no data capability, so its pair opens no import."""
    assert set(ir.IMPORT_RIGHTS) == {
        "source_registration",
        "org_settings",
        "user_management",
        "data_product_rw",
        "glossary_rw",
        "table_registration",
        "create_relationship",
        "masking_config",
        "query_development",  # REQ-1327: an imported trigger
        "column_grant",  # REQ-2278: an imported hide column rule
        "agent_rw",  # REQ-2465: an imported agent
    }


def test_every_section_an_apply_writes_names_its_own_right():
    """An apply writes every model section (store_config.MODEL_SECTIONS), the naming keys as the
    org's settings (REQ-1919) and the naming rules;
    each must name the right that object's own admin edit asks, or it would go unchecked."""
    from provisa.core.store_config import MODEL_SECTIONS

    assert set(ir.SECTION_RIGHTS) == {*MODEL_SECTIONS, "naming", "naming.rules"}
    assert ir.SECTION_RIGHTS["stores"] == ("platform_settings", "cross_org")


@pytest.mark.asyncio
async def test_preview_never_writes(monkeypatch):
    """The whole point of the split: nothing reaches the org until apply is called."""
    _grant(monkeypatch, {"org_settings"})
    called: list[str] = []
    monkeypatch.setattr(
        "provisa.core.config_loader.apply_config",
        lambda *a, **k: called.append("apply_config"),
    )
    await ir.preview_import(_preview_req(V2_DOCUMENT), _request())
    assert called == []


class _NoRows:
    def fetchall(self) -> list:
        return []


class _FakeConn:
    async def execute_core(self, _statement: object) -> _NoRows:
        return _NoRows()  # the org holds no column transform and no code command (REQ-2516)

    async def fetch(self, _sql: str) -> list[dict]:
        return [{"kind": "model", "stamp": 1}]  # config_stamp.read_on


class _FakePool:
    def __init__(self) -> None:
        self.conn = _FakeConn()

    def acquire(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _cm():
            yield self.conn

        return _cm()


def _wire_apply(monkeypatch) -> dict:
    """Stand in for the org runtime, recording the settled apply sequence."""
    seen: dict = {"order": []}

    async def _apply_config(config, conn, engine, *, naming_by, contract_right):  # noqa: ARG001
        seen["order"].append("apply_config")
        seen["config"] = config

    def _register(engine, sources, catalog_names, *, made_at):  # noqa: ARG001
        seen["order"].append("catalogs issued")
        seen["catalog_names"] = catalog_names

    async def _pools(config, *, made_at):  # noqa: ARG001
        seen["order"].append("pools")

    async def _pk():
        seen["order"].append("pk")

    async def _rebuild():
        seen["order"].append("rebuild")

    async def _declare_text(state):  # noqa: ARG001
        seen["order"].append("text embeddings")  # REQ-2282
        return False  # what is imported here tags no column natural_language

    import provisa.api.app as app_mod
    import provisa.api.app_loaders as loaders
    import provisa.api.startup_seed as seed
    import provisa.core.config_loader as cl

    monkeypatch.setattr(cl, "apply_config", _apply_config)
    monkeypatch.setattr(cl, "register_sources", _register)

    from contextlib import asynccontextmanager

    import provisa.core.secrets_store as secrets_store

    @asynccontextmanager
    async def _no_vault():  # the imported sources name no stored secret
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _no_vault)
    monkeypatch.setattr(loaders, "_build_source_pools_and_enums", _pools)
    monkeypatch.setattr(
        loaders, "_populate_source_catalog_names", lambda c: seen["order"].append("catalogs")
    )
    monkeypatch.setattr(seed, "_resolve_pk_from_sources", _pk)

    async def _count(_state, _db, *_known):
        seen["order"].append("moves counted")  # REQ-1914: before a catalog or pool follows one

    monkeypatch.setattr("provisa.api.org_runtime.count_source_moves", _count)

    async def _residency(request, conn, config):  # noqa: ARG001
        seen["order"].append("residency")  # REQ-1921: judged before anything is loaded

    monkeypatch.setattr(ir, "_require_residency_of_import", _residency)

    # REQ-1327: an imported role is judged against the org's roles and domains as stored; this org
    # holds the standard roles and no domain yet (test_config_import_roles_checked covers the rule).
    import provisa.core.repositories.domain as domain_repo
    import provisa.core.repositories.role as role_repo
    from provisa.core.db import standard_role_dicts

    async def _stored_roles(conn):  # noqa: ARG001
        return standard_role_dicts()

    async def _stored_domains(conn, retired=False):  # noqa: ARG001
        return []

    monkeypatch.setattr(role_repo, "list_all", _stored_roles)
    monkeypatch.setattr(domain_repo, "list_all", _stored_domains)
    import provisa.api.admin.capabilities as capmod

    monkeypatch.setattr(capmod, "allowed_domains_request", lambda request: None)  # noqa: ARG005
    monkeypatch.setattr(app_mod, "_rebuild_schemas", _rebuild)
    # REQ-2282: which columns are tagged is read from the org's store; test_mail_prose_by_default
    # covers it on a real one.
    monkeypatch.setattr("provisa.vector.text_runtime.configuration_applied", _declare_text)
    # REQ-2185: the term-embedding trigger reads the org's vector model; its own tests cover it.
    monkeypatch.setattr("provisa.api.admin.reference_library_router.embed_terms", AsyncMock())
    monkeypatch.setattr(app_mod.state, "tenant_db", _FakePool(), raising=False)
    monkeypatch.setattr(app_mod.state, "model_db", app_mod.state.tenant_db, raising=False)
    monkeypatch.setattr(app_mod.state, "federation_engine", None, raising=False)
    monkeypatch.setattr(app_mod.state, "source_catalogs", {"pg1": "org_7_pg1"}, raising=False)
    return seen


CONFIG_YAML = yaml.dump(
    {
        "sources": [{"id": "pg1", "type": "postgresql", "host": "db", "database": "shop"}],
        "domains": [{"id": "default"}],
        "tables": [],
        "roles": [
            {
                "id": "customer",
                "description": "Test role.",
                "capabilities": [],
                "domain_access": ["default"],
            }
        ],
    }
)


# What CONFIG_YAML declares asks: sources, a domain and a role (REQ-1327).
CONFIG_RIGHTS = {"source_registration", "org_settings", "user_management"}


@pytest.mark.asyncio
async def test_apply_runs_the_settled_sequence(monkeypatch):
    _grant(monkeypatch, CONFIG_RIGHTS)
    seen = _wire_apply(monkeypatch)
    import provisa.security.sensitive as sensitive

    async def _no_changes(conn, config):  # the config touches no sensitive column
        return []

    monkeypatch.setattr(sensitive, "config_changes", _no_changes)

    resp = await ir.apply_import(ir.ImportApplyRequest(config_yaml=CONFIG_YAML), _request())

    # Catalog names FIRST — sources must register under the org's own engine catalogs (REQ-1266).
    # REQ-1921: the residency of what it declares is judged before anything is applied. REQ-1919:
    # an import is an explicit one-time seed — the apply adds and updates and removes nothing, and
    # the catalogs of the sources it declares are issued after it. REQ-2282: its natural_language
    # columns are declared searchable once the schemas are rebuilt.
    assert seen["order"] == [
        "residency",
        "catalogs",
        "apply_config",
        "moves counted",
        "catalogs issued",
        "pools",
        "pk",
        "rebuild",
        "text embeddings",
    ]
    assert seen["catalog_names"] == {"pg1": "org_7_pg1"}
    assert resp.summary.source_ids == ["pg1"]


@pytest.mark.asyncio
async def test_an_import_offers_no_replace(monkeypatch):
    """REQ-1919: an import is always a merge. The request has no replace field and the answer
    reports none."""
    assert "replace" not in ir.ImportApplyRequest.model_fields
    assert "replace" not in ir.ImportApplyResponse.model_fields


async def test_apply_rejects_an_invalid_config(monkeypatch):
    # REQ-1557: the rights of what the document declares are asked before it is read further.
    _grant(monkeypatch, {"source_registration"})
    _wire_apply(monkeypatch)
    with pytest.raises(ApiError) as exc:
        await ir.apply_import(ir.ImportApplyRequest(config_yaml="sources: [{}]"), _request())
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_apply_refuses_a_variable_the_deployment_has_not_set_by_its_name(monkeypatch):
    """A converted handler URL reads a variable the report names to set before applying (REQ-417);
    applied unset, the import is refused naming it, not answered with a server error."""
    _grant(monkeypatch, CONFIG_RIGHTS)  # REQ-1557: asked before anything is resolved
    _wire_apply(monkeypatch)
    monkeypatch.delenv("PROVISA_TEST_UNSET_HANDLER", raising=False)
    config = yaml.safe_load(CONFIG_YAML)
    config["sources"][0]["host"] = "${env:PROVISA_TEST_UNSET_HANDLER}"
    with pytest.raises(ApiError) as exc:
        await ir.apply_import(ir.ImportApplyRequest(config_yaml=yaml.dump(config)), _request())
    assert exc.value.status_code == 400
    assert "PROVISA_TEST_UNSET_HANDLER" in str(exc.value.detail)


@pytest.mark.asyncio
async def test_apply_requires_each_declared_objects_own_right(monkeypatch):
    """REQ-1327: org_settings covers the domain but not the sources or the role, so the apply is
    refused naming both, and nothing is applied; holding all three admits it."""
    seen = _wire_apply(monkeypatch)
    _grant(monkeypatch, {"org_settings"})
    with pytest.raises(ApiError) as exc:
        await ir.apply_import(ir.ImportApplyRequest(config_yaml=CONFIG_YAML), _request())
    assert exc.value.status_code == 403 and exc.value.code == "import.rights_required"
    assert exc.value.params == {
        "sections": "sources, roles",
        "rights": "source_registration, user_management",
    }
    assert "apply_config" not in seen["order"]

    import provisa.security.sensitive as sensitive

    async def _no_changes(conn, config):
        return []

    monkeypatch.setattr(sensitive, "config_changes", _no_changes)
    _grant(monkeypatch, CONFIG_RIGHTS)
    resp = await ir.apply_import(ir.ImportApplyRequest(config_yaml=CONFIG_YAML), _request())
    assert resp.summary.source_ids == ["pg1"] and "apply_config" in seen["order"]


@pytest.mark.asyncio
async def test_apply_requires_an_import_right(monkeypatch):
    _grant(monkeypatch, {"observability"})
    with pytest.raises(ApiError) as exc:
        await ir.apply_import(ir.ImportApplyRequest(config_yaml=CONFIG_YAML), _request())
    assert exc.value.status_code == 403 and exc.value.code == "import.right_required"


def _zip(entries: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, body in entries.items():
            z.writestr(name, body)
    return buf.getvalue()


def test_staged_zip_descends_the_wrapper_directory():
    """The DDN parser names subgraphs from the first path component under the root."""
    data = _zip({"my-project/app/models/Orders.hml": "kind: Model\ndefinition:\n  name: Orders\n"})
    with staged_upload("project.zip", data) as staged:
        assert staged.flavor == DDN
        assert staged.root is not None
        assert (staged.root / "app" / "models" / "Orders.hml").exists()


def test_staged_zip_detects_hasura_v2_layout():
    data = _zip({"metadata/tables.yaml": "- table:\n    schema: public\n    name: orders\n"})
    with staged_upload("metadata.zip", data) as staged:
        assert staged.flavor == HASURA_V2
        assert staged.document is None


def test_staged_upload_refuses_an_entry_that_escapes():
    data = _zip({"../evil.yaml": "x: 1"})
    with pytest.raises(UploadError, match="escapes"):
        with staged_upload("evil.zip", data):
            pass


def test_staged_upload_refuses_a_non_archive():
    with pytest.raises(UploadError, match="not a readable zip"):
        with staged_upload("metadata.zip", b"not a zip"):
            pass


def test_staged_upload_refuses_empty():
    with pytest.raises(UploadError, match="empty"):
        with staged_upload("metadata.yaml", b""):
            pass


def test_single_hml_stages_as_a_ddn_project():
    with staged_upload("Orders.hml", b"kind: Model\ndefinition:\n  name: Orders\n") as staged:
        assert staged.flavor == DDN
        assert staged.root is not None
        assert list(staged.root.glob("*.hml"))


def test_detect_flavor_rejects_an_unrecognized_directory(tmp_path: Path):
    (tmp_path / "readme.txt").write_text("nothing to convert")
    with pytest.raises(UploadError):
        detect_flavor(tmp_path)


@pytest.mark.asyncio
async def test_preview_converts_a_ddn_project(monkeypatch):
    _grant(monkeypatch, {"org_settings"})
    hml = (
        "kind: DataConnectorLink\n"
        "version: v1\n"
        "definition:\n"
        "  name: pgconn\n"
        "  url:\n"
        "    singleUrl:\n"
        "      value: http://connector:8080\n"
    )
    data = _zip({"proj/app/connector.hml": hml})
    req = ir.ImportPreviewRequest(filename="proj.zip", content_b64=base64.b64encode(data).decode())
    resp = await ir.preview_import(req, _request())
    assert resp.flavor == DDN
    assert "pgconn" in resp.summary.source_ids


@pytest.mark.asyncio
async def test_an_apply_changing_a_sensitive_columns_hiding_needs_the_right(monkeypatch):
    """REQ-1943: a configuration that sets a sensitive column's fake, mask or grants is applied
    only by a holder of sensitive_data."""
    _grant(monkeypatch, CONFIG_RIGHTS)
    seen = _wire_apply(monkeypatch)
    import provisa.security.sensitive as sensitive

    async def _changes(conn, config):
        return ["customers.email (fake)"]

    monkeypatch.setattr(sensitive, "config_changes", _changes)
    with pytest.raises(ApiError) as exc:
        await ir.apply_import(ir.ImportApplyRequest(config_yaml=CONFIG_YAML), _request())
    assert exc.value.status_code == 403
    assert "sensitive_data" in exc.value.detail and "customers.email (fake)" in exc.value.detail
    assert "apply_config" not in seen["order"]


class _UnreachedPool(Handed):
    async def add(self, *_a, **_k):
        raise ConnectionError("not reached")

    async def close_all(self):
        pass


@pytest.mark.asyncio
async def test_preview_reports_what_was_carried_mapped_and_left_to_redo(monkeypatch):
    """REQ-417: the preview says what each object became -- carried as, mapped to a better
    Provisa feature (why), or redo by hand (what)."""
    import provisa.executor.pool as pool_mod

    _grant(monkeypatch, {"org_settings"})
    monkeypatch.setattr(pool_mod, "SourcePool", _UnreachedPool)
    doc = Path(__file__).resolve().parents[1] / "fixtures/hasura_v2_outfitters/metadata.json"
    req = ir.ImportPreviewRequest(
        filename="metadata.json", content_b64=base64.b64encode(doc.read_bytes()).decode()
    )
    resp = await ir.preview_import(req, _request())
    assert "orders.items" in {i.item for i in resp.carried if i.category == "relationships"}
    assert {"refund_order", "order_placed", "support_lead"} <= {i.item for i in resp.mapped}
    assert all(i.detail for i in resp.mapped)
    redo = {w.category for w in resp.warnings}
    assert {"sources", "computed_fields", "functions"} <= redo


@pytest.mark.asyncio
async def test_preview_refuses_an_include_outside_the_upload_by_name(monkeypatch):
    """An uploaded project's ``!include`` of a server file is refused with its catalogued code."""
    _grant(monkeypatch, {"org_settings"})
    data = _zip(
        {
            "metadata/databases/databases.yaml": yaml.dump(
                [
                    {
                        "name": "default",
                        "kind": "postgres",
                        "tables": "!include default/tables/tables.yaml",
                    }
                ]
            ),
            "metadata/databases/default/tables/tables.yaml": "- !include /etc/hosts\n",
        }
    )
    req = ir.ImportPreviewRequest(
        filename="metadata.zip", content_b64=base64.b64encode(data).decode()
    )
    with pytest.raises(ApiError) as exc:
        await ir.preview_import(req, _request())
    assert exc.value.status_code == 400
    assert exc.value.code == "import.include_outside_upload"
    assert exc.value.params == {"path": "/etc/hosts"}


@pytest.mark.asyncio
async def test_preview_refuses_a_filter_operator_it_has_no_sql_for_by_name(monkeypatch):
    _grant(monkeypatch, {"org_settings"})
    doc = yaml.safe_load(yaml.dump(V2_DOCUMENT))
    perm = doc["sources"][0]["tables"][0]["select_permissions"][0]["permission"]
    perm["filter"] = {"id": {"_x */ OR TRUE /*": 1}}
    with pytest.raises(ApiError) as exc:
        await ir.preview_import(_preview_req(doc), _request())
    assert exc.value.code == "import.filter_operator_refused"
    assert exc.value.params == {"operator": "_x */ OR TRUE /*"}
