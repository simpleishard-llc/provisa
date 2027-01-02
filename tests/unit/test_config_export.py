# Copyright (c) 2026 Kenneth Stott
# Canary: c4ef2498-46a3-4b2a-bdd0-4785f52d04be
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""The model as it stands, written as a configuration (REQ-164, REQ-1919): the deployment file's
settings with every model section taken from the model store, so the export reflects the store —
admin-created views/MVs, relationships, roles, row filters, domains and sources included.
"""

from __future__ import annotations

import contextlib
from unittest.mock import AsyncMock, patch

import pytest
import yaml

pytestmark = [pytest.mark.asyncio(loop_scope="session")]


class _FakePool:
    def __init__(self, conn):
        self._conn = conn

    @contextlib.asynccontextmanager
    async def acquire(self):
        yield self._conn


async def _run(
    *,
    base,
    tables,
    rels=None,
    roles=None,
    rls=None,
    domains=None,
    metrics=None,
    data_products=None,
    sources=None,
    member_ids=None,
    glossary_terms=None,
):
    from provisa.api.admin import config_export

    conn = object()
    # One ExitStack rather than one `with` of every patch: CPython 3.12's compiler crashes
    # (SIGSEGV) on a with-statement of this many context managers in an async function.
    with contextlib.ExitStack() as stack:
        if base is not None:  # else the deployment's file, as config_path names it
            stack.enter_context(patch.object(config_export, "deployment_file", lambda: base))
        held = stack.enter_context(pytest.MonkeyPatch.context())
        held.setattr("provisa.api.app.state.model_db", _FakePool(conn))
        stack.enter_context(
            patch("provisa.core.repositories.table.list_all", AsyncMock(return_value=tables))
        )
        stack.enter_context(
            patch(
                "provisa.core.repositories.relationship.list_all",
                AsyncMock(return_value=rels or []),
            )
        )
        stack.enter_context(
            patch("provisa.core.repositories.role.list_all", AsyncMock(return_value=roles or []))
        )
        stack.enter_context(
            patch("provisa.core.repositories.rls.list_all", AsyncMock(return_value=rls or []))
        )
        stack.enter_context(
            patch(
                "provisa.core.repositories.domain.list_all", AsyncMock(return_value=domains or [])
            )
        )
        # REQ-1317
        stack.enter_context(
            patch(
                "provisa.core.repositories.metric.list_all", AsyncMock(return_value=metrics or [])
            )
        )
        # REQ-1634
        stack.enter_context(
            patch(
                "provisa.core.repositories.data_product.list_all",
                AsyncMock(return_value=data_products or []),
            )
        )
        # REQ-1634: the stored membership relation — the fake connection holds none, so the test
        # names a product's members here (empty unless given).
        stack.enter_context(
            patch(
                "provisa.core.repositories.data_product.member_table_ids",
                AsyncMock(return_value=member_ids or []),
            )
        )
        stack.enter_context(
            patch(
                "provisa.core.repositories.data_product.member_command_names",
                AsyncMock(return_value=[]),
            )
        )
        stack.enter_context(
            patch(
                "provisa.core.repositories.data_product_offer.list_offers",
                AsyncMock(return_value=[]),
            )
        )
        # REQ-1919: every other section the store holds — none, unless a test gives some.
        stack.enter_context(
            patch(
                "provisa.core.repositories.source.list_all", AsyncMock(return_value=sources or [])
            )
        )
        stack.enter_context(
            patch("provisa.core.repositories.region.list_stores", AsyncMock(return_value=[]))
        )
        stack.enter_context(
            patch("provisa.core.repositories.region.list_regions", AsyncMock(return_value=[]))
        )
        stack.enter_context(
            patch("provisa.core.repositories.function.list_functions", AsyncMock(return_value=[]))
        )
        stack.enter_context(
            patch("provisa.core.repositories.function.list_webhooks", AsyncMock(return_value=[]))
        )
        stack.enter_context(
            patch(
                "provisa.core.repositories.scheduled_trigger.list_all", AsyncMock(return_value=[])
            )
        )
        stack.enter_context(
            patch("provisa.core.repositories.tag.list_all", AsyncMock(return_value=[]))
        )
        stack.enter_context(
            patch("provisa.core.repositories.calendar.list_all", AsyncMock(return_value=[]))
        )
        stack.enter_context(
            patch("provisa.core.repositories.tag.list_assignments", AsyncMock(return_value=[]))
        )
        # REQ-2281 (amended 2026-12-03): the terms a configuration declares, each with its entity
        # block when it is an entity — none, unless a test gives some.
        stack.enter_context(
            patch(
                "provisa.core.store_config._glossary_terms",
                AsyncMock(return_value=glossary_terms or []),
            )
        )
        stack.enter_context(
            patch("provisa.core.store_config._naming_rules", AsyncMock(return_value=[]))
        )
        stack.enter_context(
            patch("provisa.core.store_config._class_terms", AsyncMock(return_value={}))
        )
        stack.enter_context(
            patch("provisa.core.repositories.kafka_source.list_specs", AsyncMock(return_value=[]))
        )
        # REQ-2221
        stack.enter_context(
            patch("provisa.core.repositories.connector.list_all", AsyncMock(return_value=[]))
        )
        # REQ-2278
        stack.enter_context(
            patch("provisa.core.repositories.column_rule.list_all", AsyncMock(return_value=[]))
        )
        # REQ-2465
        stack.enter_context(
            patch("provisa.core.repositories.agent.list_all", AsyncMock(return_value=[]))
        )
        # REQ-1327: the org states no naming of its own.
        stack.enter_context(
            patch("provisa.core.org_settings.stored_org_naming", AsyncMock(return_value={}))
        )
        return await config_export.build_live_config()


async def test_created_view_appears_in_tables():
    # The concrete complaint: a materialized view created in the UI is absent from the on-disk file.
    base = {"server": {"port": 8000}, "sources": [{"id": "pg", "password": "secret"}], "tables": []}
    view_row = {
        "id": 42,
        "source_id": "__derived__",
        "schema_name": "org_x_mv_cache",
        "table_name": "test",
        "copied_tags": None,
        "source_tags": None,
        "withdrawn": False,  # NOT NULL in the store
        "view_sql": "SELECT * FROM pet_store.users",
        "materialize": True,
        "domain_id": "pet-store",
        "columns": [{"column_name": "id", "data_type": "integer", "visible_to": []}],
        "created_at": "2026-07-13",  # internal — must be dropped
    }
    cfg = await _run(base=base, tables=[view_row])

    assert len(cfg["tables"]) == 1
    t = cfg["tables"][0]
    assert t["table"] == "test" and t["schema"] == "org_x_mv_cache"  # renamed
    assert t["view_sql"].startswith("SELECT") and t["materialize"] is True
    assert "id" not in t and "created_at" not in t  # internal bookkeeping stripped


async def test_settings_come_from_the_file_and_sources_from_the_store():
    """REQ-1919: the store alone owns the model, sources included — the file's own sources are
    not the export's; its settings are. A credential is the reference the store holds."""
    base = {
        "server": {"port": 8000},
        "sources": [{"id": "from-file", "password": "secret"}],
        "auth": {"provider": "oidc"},
    }
    stored = {
        "id": "pg",
        "type": "postgresql",
        "host": "db",
        "port": 5432,
        "database": "shop",
        "password_ref": "${secret:pg}",
        "federation_hints": {},
        "mapping": {},
    }
    cfg = await _run(base=base, tables=[], sources=[stored])
    assert [s["id"] for s in cfg["sources"]] == ["pg"]
    assert cfg["sources"][0]["password"] == "${secret:pg}"
    assert cfg["auth"] == {"provider": "oidc"}
    assert cfg["server"] == {"port": 8000}


async def test_a_declared_entity_is_exported():
    """REQ-2281 (amended 2026-12-03): an entity in service is written as a configuration declares
    it -- the entity block of its term, in the export's glossary terms. No separate entities
    section exists."""
    term = {
        "name": "party",
        "domains": ["sales"],
        "entity": {
            "groundings": [
                {"table": "customers", "column": "id", "role": "key"},
                # REQ-2281 (amended 2026-12-03, column aliases): a delimited alias's separator.
                {"table": "customers", "column": "nicknames", "role": "alias", "separator": ";"},
            ],
            "closed": True,
        },
    }
    cfg = await _run(base={"tables": []}, tables=[], glossary_terms=[term])
    assert cfg["glossary_terms"] == [term]
    assert "entities" not in cfg


async def test_data_products_projected_from_live_state():  # REQ-1634
    row = {
        "id": "customer_360",
        "domain_id": "sales",
        "name": "Customer 360",
        "purpose": "Unified customer view",
        "support_contact": "data-team@example.com",
    }
    # A stored row has every column; a draft with no successor writes none of the status fields.
    stored = {**row, "status": "draft", "successor_id": None, "questions": []}
    cfg = await _run(base={"tables": []}, tables=[], data_products=[stored])
    assert cfg["data_products"] == [row]


async def test_quoted_name_flattened_to_plain_strings():
    # DB rows carry SQLAlchemy quoted_name (str subclass) in keys AND values; yaml.dump would emit
    # !!python/object/apply:sqlalchemy.sql.elements.quoted_name tags. They must be plain strings.
    from sqlalchemy.sql.elements import quoted_name

    domain_row = {quoted_name("id", None): quoted_name("pet-store", None), "description": None}
    cfg = await _run(base={"tables": []}, tables=[], domains=[domain_row])

    text = yaml.dump(cfg, default_flow_style=False, sort_keys=False)
    assert "!!python/object" not in text
    assert "quoted_name" not in text
    assert cfg["domains"][0] == {"id": "pet-store"}  # None dropped, quoted_name → str


async def test_relationships_project_to_schema_and_resolve_table_ids():
    # The DB stores relationships with integer *_table_id and control-plane-only columns; the config
    # uses table NAMES and a narrow field set. Both must be reconciled or every relationship shows as
    # changed (and the config would not round-trip).
    tables = [
        {
            "id": 35,
            "source_id": "pg",
            "schema_name": "public",
            "table_name": "pets",
            "copied_tags": None,
            "source_tags": None,
            "withdrawn": False,  # NOT NULL in the store
            "domain_id": "d",
            "columns": [],
        },
        {
            "id": 37,
            "source_id": "pg",
            "schema_name": "public",
            "table_name": "orders",
            "copied_tags": None,
            "source_tags": None,
            "withdrawn": False,  # NOT NULL in the store
            "domain_id": "d",
            "columns": [],
        },
    ]
    rels = [
        {
            "id": "pets-to-orders",
            "cardinality": "one-to-many",
            "relation_kind": "related",  # REQ-2371
            "relation_kind_confirmed": False,
            "source_table_id": 35,  # int in DB → must resolve to "pets"
            "target_table_id": 37,  # → "orders"
            "source_column": "id",
            "target_column": "pet_id",
            # DB-only columns that must NOT leak into the config:
            "disable_cypher": False,
            "materialize": False,
            "version": 1,
            "refresh_interval": 300,
        }
    ]
    cfg = await _run(base={"tables": []}, tables=tables, rels=rels)
    r = cfg["relationships"][0]
    assert r["source_table_id"] == "pets" and r["target_table_id"] == "orders"
    for db_only in ("disable_cypher", "materialize", "version", "refresh_interval"):
        assert db_only not in r
    # REQ-2371: an unconfirmed suggestion is not written; loading suggests it again.
    assert "relation_kind" not in r and "relation_kind_confirmed" not in r
    confirmed = [{**rels[0], "relation_kind": "identity", "relation_kind_confirmed": True}]
    r = (await _run(base={"tables": []}, tables=tables, rels=confirmed))["relationships"][0]
    assert r["relation_kind"] == "identity" and "relation_kind_confirmed" not in r


async def test_table_id_resolves_to_alias_when_set():
    # The config references a table by its VIRTUAL name: alias when set, else table_name (matches the
    # loader's find_by_table_name). Resolving to table_name instead made every aliased relationship
    # diff (e.g. file 'pet_by_status' vs current 'find_pets_by_status').
    tables = [
        {
            "id": 1,
            "source_id": "api",
            "schema_name": "public",
            "table_name": "find_pets_by_status",
            "copied_tags": None,
            "source_tags": None,
            "withdrawn": False,  # NOT NULL in the store
            "alias": "pet_by_status",
            "domain_id": "pet-store",
            "columns": [],
        }
    ]
    rels = [
        {
            "id": "r",
            "source_table_id": 1,
            "target_table_id": 1,
            "source_column": "id",
            "target_column": "id",
            "cardinality": "many-to-one",
            "relation_kind": "related",  # REQ-2371
            "relation_kind_confirmed": False,
        }
    ]
    cfg = await _run(base={"tables": []}, tables=tables, rels=rels)
    assert cfg["relationships"][0]["source_table_id"] == "pet_by_status"  # alias, not table_name


async def test_seeded_tables_are_not_exported_but_the_relationships_to_them_are():
    # meta/ops (and provisa-internal-schema) tables are seeded in every store, so the file does
    # not hold them; a relationship to one is the model's and is exported (REQ-1634): applied,
    # its name resolves to the seeded table.
    tables = [
        {
            "id": 1,
            "source_id": "pg",
            "schema_name": "public",
            "table_name": "pets",
            "copied_tags": None,
            "source_tags": None,
            "withdrawn": False,  # NOT NULL in the store
            "domain_id": "pet-store",
            "columns": [],
        },
        {
            "id": 9,
            "source_id": "sys",
            "schema_name": "org_x",
            "table_name": "meta_v",
            "copied_tags": None,
            "source_tags": None,
            "withdrawn": False,  # NOT NULL in the store
            "domain_id": "meta",
            "columns": [],
        },
    ]
    rels = [
        {
            "id": "ok",
            "source_table_id": 1,
            "target_table_id": 1,
            "source_column": "id",
            "target_column": "id",
            "cardinality": "many-to-one",
            "relation_kind": "related",  # REQ-2371
            "relation_kind_confirmed": False,
        },
        {
            "id": "to-seeded",
            "source_table_id": 1,
            "target_table_id": 9,
            "source_column": "id",
            "target_column": "id",
            "cardinality": "many-to-one",
            "relation_kind": "related",  # REQ-2371
            "relation_kind_confirmed": False,
        },
    ]
    cfg = await _run(base={"tables": []}, tables=tables, rels=rels)
    assert [t["table"] for t in cfg["tables"]] == ["pets"]
    assert [r["id"] for r in cfg["relationships"]] == ["ok", "to-seeded"]
    assert cfg["relationships"][1]["target_table_id"] == "meta_v"


async def test_a_data_product_keeps_its_seeded_members():  # REQ-1634
    tables = [
        {
            "id": 1,
            "source_id": "pg",
            "schema_name": "public",
            "table_name": "pets",
            "copied_tags": None,
            "source_tags": None,
            "withdrawn": False,  # NOT NULL in the store
            "domain_id": "pet-store",
            "columns": [],
        },
        {
            "id": 5,
            "source_id": "graphql-demo",
            "schema_name": "graphql",
            "table_name": "assignments",
            "copied_tags": None,
            "source_tags": None,
            "withdrawn": False,  # NOT NULL in the store
            "domain_id": "shelter",
            "columns": [],
        },
    ]
    stored = {
        "id": "workforce_ops",
        "domain_id": "shelter",
        "name": "Workforce Ops",
        "successor_id": None,
        "questions": [],  # NOT NULL in the store
    }
    cfg = await _run(base={"tables": []}, tables=tables, data_products=[stored], member_ids=[5, 1])
    assert cfg["data_products"][0]["tables"] == ["assignments", "pets"]
    assert [t["table"] for t in cfg["tables"]] == ["pets"]


async def test_internal_meta_ops_excluded():
    # meta/ops domains + their tables are seeded internally and never in the file — excluding them
    # keeps the current's scope matching the file so they don't show as spurious additions.
    domains = [
        {"id": "pet-store", "description": "Pet store"},
        {"id": "meta", "description": "System metadata"},
        {"id": "ops", "description": "Operational telemetry"},
    ]
    tables = [
        {
            "id": 1,
            "source_id": "pg",
            "schema_name": "public",
            "table_name": "pets",
            "copied_tags": None,
            "source_tags": None,
            "withdrawn": False,  # NOT NULL in the store
            "domain_id": "pet-store",
            "columns": [],
        },
        {
            "id": 2,
            "source_id": "sys",
            "schema_name": "org_x_meta",
            "table_name": "m",
            "copied_tags": None,
            "source_tags": None,
            "withdrawn": False,  # NOT NULL in the store
            "domain_id": "meta",
            "columns": [],
        },
    ]
    cfg = await _run(base={"tables": []}, tables=tables, domains=domains)
    assert [d["id"] for d in cfg["domains"]] == ["pet-store"]
    assert [t["table"] for t in cfg["tables"]] == ["pets"]


async def test_normalize_config_is_order_independent():
    # The same content in different section/key/entity order normalizes to an identical structure —
    # this is what makes the diff show only real changes, not reordering.
    from provisa.api.admin.config_export import normalize_config

    a = {"domains": [{"id": "b"}, {"id": "a"}], "server": {"port": 8000, "host": "x"}}
    b = {"server": {"host": "x", "port": 8000}, "domains": [{"id": "a"}, {"id": "b"}]}
    assert normalize_config(a) == normalize_config(b)


async def test_config_diff_uses_boot_snapshot_as_baseline():
    # The diff baseline is the boot snapshot (state at startup, incl runtime-derived entities), NOT
    # the file — so runtime-derived relationships don't show; only changes since startup do.
    from provisa.api.admin import config_export

    class _State:
        config_boot_snapshot = "domains: []\nrelationships:\n- id: derived\n"

    with (
        patch.object(config_export, "read_config", lambda: {"should": "not be used"}),
        patch.object(
            config_export,
            "build_live_config",
            AsyncMock(return_value={"domains": [], "relationships": [{"id": "derived"}]}),
        ),
        patch("provisa.api.app.state", _State()),
    ):
        diff = await config_export.config_diff()
    # original is the snapshot verbatim, not the file.
    assert diff["original"] == "domains: []\nrelationships:\n- id: derived\n"
    assert "should" not in diff["original"]


async def test_config_diff_falls_back_to_file_without_snapshot():
    from provisa.api.admin import config_export

    class _State:
        config_boot_snapshot = None

    with (
        patch.object(config_export, "read_config", lambda: {"domains": []}),
        patch.object(config_export, "build_live_config", AsyncMock(return_value={"domains": []})),
        patch("provisa.api.app.state", _State()),
    ):
        diff = await config_export.config_diff()
    assert "domains" in diff["original"]  # from the file


async def test_make_config_patch_is_git_apply_compatible():
    from provisa.api.admin import config_export

    class _State:
        config_boot_snapshot = "a: 1\nb: 2\n"

    with patch("provisa.api.app.state", _State()):
        patch_text = config_export.make_config_patch("a: 1\nb: 3\nc: 4\n")
    # git-style headers + a hunk; applying it to the baseline yields the revised.
    assert patch_text.startswith("--- a/")
    assert "+++ b/" in patch_text
    assert "-b: 2" in patch_text and "+b: 3" in patch_text and "+c: 4" in patch_text
    assert patch_text.endswith("\n")


async def test_make_config_patch_empty_when_unchanged():
    from provisa.api.admin import config_export

    class _State:
        config_boot_snapshot = "a: 1\n"

    with patch("provisa.api.app.state", _State()):
        assert config_export.make_config_patch("a: 1\n") == ""


async def test_config_diff_returns_both_sides_normalized():
    from provisa.api.admin import config_export

    original = {"domains": [{"id": "b"}, {"id": "a"}]}
    with (
        patch.object(config_export, "read_config", lambda: original),
        patch.object(
            config_export,
            "build_live_config",
            AsyncMock(return_value={"domains": [{"id": "a"}, {"id": "b"}]}),
        ),
    ):
        diff = await config_export.config_diff()
    # Same content, different order → identical normalized YAML on both sides (no phantom diff).
    assert diff["original"] == diff["current"]


async def test_yaml_serialization_round_trips():
    from provisa.api.admin import config_export

    with patch.object(
        config_export, "build_live_config", AsyncMock(return_value={"tables": [{"table": "t"}]})
    ):
        text = await config_export.build_live_config_yaml()
    assert yaml.safe_load(text) == {"tables": [{"table": "t"}]}


async def test_column_primary_key_flag_rides_the_projection():  # REQ-1652
    # The key is resolved into the registration tables, never restated in YAML; the DB-truth publish
    # path builds its snapshot through this projection, and dropping it published every table
    # key-less -- Snowflake Horizon then withheld every FOREIGN KEY as "not the primary key".
    base = {"server": {"port": 8000}, "sources": [{"id": "pg"}], "tables": []}
    row = {
        "id": 7,
        "source_id": "pg",
        "schema_name": "public",
        "table_name": "pets",
        "copied_tags": None,
        "source_tags": None,
        "withdrawn": False,  # NOT NULL in the store
        "domain_id": "pet-store",
        "columns": [
            {
                "column_name": "id",
                "data_type": "integer",
                "visible_to": [],
                "is_primary_key": True,
                "is_foreign_key": False,
            },
            {
                "column_name": "name",
                "data_type": "text",
                "visible_to": [],
                "is_primary_key": False,
                "is_foreign_key": False,
            },
        ],
    }
    cfg = await _run(base=base, tables=[row])
    cols = {c["name"]: c for c in cfg["tables"][0]["columns"]}
    assert cols["id"]["is_primary_key"] is True
    # A column that is not a key says nothing (the default is left out of the written file).
    assert "is_primary_key" not in cols["name"]
    assert "is_foreign_key" not in cols["id"]  # derived from relationships, not part of the model


async def test_junction_relationship_projects_its_via_declaration():  # REQ-1586, REQ-1652
    tables = [
        {
            "id": 35,
            "source_id": "pg",
            "schema_name": "public",
            "table_name": "pets",
            "copied_tags": None,
            "source_tags": None,
            "withdrawn": False,  # NOT NULL in the store
            "domain_id": "d",
            "columns": [],
        },
        {
            "id": 36,
            "source_id": "pg",
            "schema_name": "public",
            "table_name": "pet_companions",
            "copied_tags": None,
            "source_tags": None,
            "withdrawn": False,  # NOT NULL in the store
            "domain_id": "d",
            "columns": [],
        },
    ]
    rels = [
        {
            "id": "pets-littermate",
            "cardinality": "one-to-many",
            "relation_kind": "related",  # REQ-2371
            "relation_kind_confirmed": False,
            "source_table_id": 35,
            "target_table_id": 35,
            "source_column": "id",
            "target_column": "id",
            "via_table_id": 36,  # int in DB → the config names the junction
            "via_source_column": "pet_id",
            "via_target_column": "companion_pet_id",
            "via_type_column": "relation_type",
            "via_type_value": "littermate",
            "via_label_source": "column",
        }
    ]
    cfg = await _run(base={"tables": []}, tables=tables, rels=rels)
    r = cfg["relationships"][0]
    assert r["via_table"] == "pet_companions"
    assert (r["via_source_column"], r["via_target_column"]) == ("pet_id", "companion_pet_id")
    assert (r["via_type_column"], r["via_type_value"], r["via_label_source"]) == (
        "relation_type",
        "littermate",
        "column",
    )
    assert "via_table_id" not in r


async def test_a_role_with_empty_lists_exports_a_config_the_loader_accepts():
    """The config schema requires a role's capability and domain lists: an empty one is exported as
    an empty list, not dropped. The reserved administrative roles (org_admin, platform_admin) are the
    deployment's own and no configuration may define them, so they are not exported (REQ-1919)."""
    from provisa.core.models import Role

    cfg = await _run(
        base={},
        tables=[],
        roles=[
            {
                "id": "platform_admin",
                "description": "Test role.",
                "capabilities": ["platform_settings", "cross_org"],
                "domain_access": [],
            },
            {
                "id": "bare",
                "description": "Test role.",
                "capabilities": [],
                "domain_access": ["sales"],
            },
        ],
    )
    assert cfg["roles"] == [
        {"id": "bare", "description": "Test role.", "capabilities": [], "domain_access": ["sales"]}
    ]
    for role in cfg["roles"]:
        Role.model_validate(role)


async def test_a_syncing_entry_round_trips_through_config_export_and_import():  # REQ-2247
    """An entry's type, direction and export settings are written to the exported configuration
    and read back by the loader unchanged."""
    from provisa.core.models import CatalogConnection, MetadataExportConfig

    entries = [
        {
            "id": "dz",
            "type": "data_catalog",
            "direction": "export",
            "provider": "datazone",
            "aws_region": "us-east-1",
            "datazone_domain_id": "dzd_1",
            "aws_access_key_id": "${env:DZ_KEY}",
            "domains": ["sales"],
            "role": "steward",
            "datazone_project_id": "prj_1",
        },
        {
            "id": "uc",
            "type": "data_catalog",
            "direction": "both",
            "provider": "unity_catalog",
            "domains": ["sales"],
            "delta_share": True,
        },
        {"id": "terms", "type": "ontology", "direction": "import"},
        {"id": "own", "type": "custom", "direction": "both"},
    ]
    base = {"catalogs": entries, "metadata_export": {"reconcile_cron": "*/15 * * * *"}}
    cfg = await _run(base=base, tables=[])
    loaded = yaml.safe_load(yaml.safe_dump(cfg))

    def _held(entry: CatalogConnection) -> dict:
        dumped = entry.model_dump()
        return {
            k: v.get_secret_value() if hasattr(v, "get_secret_value") else v
            for k, v in dumped.items()
        }

    back = [_held(CatalogConnection.model_validate(e)) for e in loaded["catalogs"]]
    assert back == [_held(CatalogConnection.model_validate(e)) for e in entries]
    assert [(e["type"], e["direction"]) for e in back] == [
        ("data_catalog", "export"),
        ("data_catalog", "both"),
        ("ontology", "import"),
        ("custom", "both"),
    ]
    assert (back[0]["role"], back[0]["datazone_project_id"], back[1]["delta_share"]) == (
        "steward",
        "prj_1",
        True,
    )
    assert MetadataExportConfig.model_validate(loaded["metadata_export"]).reconcile_cron == (
        "*/15 * * * *"
    )


async def test_a_file_with_includes_is_written_whole_and_reads_back_its_model_once(
    tmp_path, monkeypatch
):  # REQ-1669, REQ-1919
    """The start reads the deployment's file with its ``includes:`` fragments spliced in. The
    written model states every section a fragment contributed, so it names no fragment (read
    again, one would add its commands a second time) and states the fragment's settings itself."""
    from provisa.api.admin import _config_io, config_export
    from provisa.core.config_loader import read_config_with_includes

    fragment = tmp_path / "fragment.yaml"
    fragment.write_text(
        yaml.safe_dump(
            {
                "mail": {"provider": "smtp", "host": "mail.example"},
                "functions": [{"name": "add_pet", "source_id": "", "function_name": "add_pet"}],
            }
        )
    )
    deployment = tmp_path / "config.yaml"
    deployment.write_text(yaml.safe_dump({"server": {"port": 8000}, "includes": [str(fragment)]}))
    monkeypatch.setattr(_config_io, "_config_path", lambda: deployment)

    cfg = await _run(base=None, tables=[])
    assert "includes" not in cfg
    assert cfg["mail"] == {"provider": "smtp", "host": "mail.example"}
    assert cfg["server"] == {"port": 8000}

    written = tmp_path / "written.yaml"
    written.write_text(config_export._dump(config_export._as_file(cfg)))
    assert read_config_with_includes(written)["functions"] == []
