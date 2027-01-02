# Copyright (c) 2026 Kenneth Stott
# Canary: 4ed0507f-e3ca-4f4c-bec0-585c0984235e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An explicit apply of a configuration writes the naming keys it declares into the org's own
settings, and only those (REQ-1919, APPLY WRITES THE DECLARED NAMING). One that states no domain
mode is applied under the org's own (REQ-1919, A FILE THAT STATES NO DOMAIN MODE).

Both doors, PUT /admin/config and the import's apply, run the real apply on a real control plane;
what follows it (engine catalogs, pools, the schema build) is stood in for."""

# Requirements: REQ-1919, REQ-1327, REQ-2222, REQ-2410

from __future__ import annotations

import types
from typing import Any, cast

import pytest
import yaml
from sqlalchemy import select

from provisa.api import app_loaders, startup_seed
from provisa.api.admin import import_router, settings_router
from provisa.api.app import AppState
from provisa.api.errors import ApiError
from provisa.api.org_runtime import OrgRuntime
from provisa.compiler import naming
from provisa.core import config_loader, domain_policy, secrets_store
from provisa.core.db import STANDARD_ROLE_RIGHTS
from provisa.core.org_settings import own_domain_policy, read_org_overrides, write_org_overrides
from provisa.core.request_context import (
    current_env,
    current_org,
    register_org_overrides_provider,
    reset_current_env,
    reset_current_org,
    set_current_env,
    set_current_org,
)
from provisa.core.schema_org import org_settings, registered_tables
from tests.unit.gate_identity import grant

ORG = "acme"
OFF = {"use_domains": False, "default_domain": "default", "convention": "hasura_graphql"}


async def _nothing(*_a: Any, **_kw: Any) -> None:
    return None


class _Bound:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc: object) -> None:
        return None


@pytest.fixture
def db(control_plane):
    return control_plane.org()


@pytest.fixture
def runtime(db, monkeypatch):
    """A worker serving ``acme``, whose requests are bound to it."""
    rt = OrgRuntime(org_id=ORG)
    rt.model_db = rt.tenant_db = db
    state = AppState()
    state.org_registry.set(ORG, rt)
    monkeypatch.setattr("provisa.api.app.state", state)
    monkeypatch.setattr("provisa.api.app._load_and_build", _nothing)
    monkeypatch.setattr("provisa.api.app._rebuild_schemas", _nothing)
    monkeypatch.setattr(config_loader, "register_sources", lambda *a, **k: None)
    monkeypatch.setattr(secrets_store, "bound_to_request_org", _Bound)
    monkeypatch.setattr(app_loaders, "_populate_source_catalog_names", lambda config: None)
    monkeypatch.setattr(app_loaders, "_build_source_pools_and_enums", _nothing)
    monkeypatch.setattr(startup_seed, "_resolve_pk_from_sources", _nothing)
    monkeypatch.setattr(startup_seed, "_track_config_foreign_keys", _nothing)
    monkeypatch.setattr("provisa.api.admin.glossary_router.embed_terms", _nothing)
    monkeypatch.setattr("provisa.core.request_context._org_overrides_provider", None)
    register_org_overrides_provider(lambda: rt.settings_overrides)
    # The importer holds no platform right, and no file here declares what asks one.
    monkeypatch.setattr(import_router, "platform_rights", lambda identity: set())
    domain_policy.set_scope_resolver(current_org.get)
    token = set_current_org(ORG)
    grant(monkeypatch, *STANDARD_ROLE_RIGHTS["org_admin"], state=state)
    yield rt
    reset_current_org(token)
    domain_policy.reset_all()


def _request(body: bytes = b"", user: str = "ada") -> Any:
    async def _body() -> bytes:
        return body

    # The organization's administrator, whose role the ``runtime`` fixture installs.
    held = ["test_role"]
    identity = types.SimpleNamespace(user_id=user, roles=held, acting_roles=held)
    return types.SimpleNamespace(
        body=_body, state=types.SimpleNamespace(identity=identity, role="test_role")
    )


async def _put(text: str, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(settings_router, "require_deployment_settings", lambda request: None)
    monkeypatch.setattr(settings_router, "config_path", lambda: tmp_path / "provisa.yaml")
    monkeypatch.setattr(settings_router, "_require_trigger_roles", lambda request, body: None)
    monkeypatch.setattr(settings_router, "_refuse_sensitive_changes", _nothing)
    answer = await settings_router.upload_config(_request(text.encode()))
    if not answer["success"]:
        raise RuntimeError(answer["message"])


async def _import(text: str, monkeypatch, tmp_path, *, dry_run: bool = False) -> Any:
    monkeypatch.setattr(import_router, "has_capability_request", lambda request, right: True)
    monkeypatch.setattr(import_router, "require_roles_definable", _nothing)
    monkeypatch.setattr(import_router, "_require_residency_of_import", _nothing)
    return await import_router.apply_import(
        import_router.ImportApplyRequest(config_yaml=text, dry_run=dry_run), _request()
    )


DOORS = pytest.mark.parametrize("door", [_put, _import], ids=["put", "import"])


def _file(naming: dict | None, *table_domains: str) -> str:
    raw: dict[str, Any] = {
        "sources": [
            {
                "id": "pg",
                "type": "postgresql",
                "host": "db",
                "port": 5432,
                "database": "shop",
                "username": "u",
                "password": "p",
            }
        ],
        "domains": [
            {"id": d} for d in table_domains if d and (naming or {}).get("use_domains", True)
        ],
        "roles": [],
        "tables": [
            {
                "source_id": "pg",
                "domain_id": domain,
                "schema": "public",
                "table": f"t_{domain}",
                "columns": [{"name": "id", "data_type": "integer", "visible_to": []}],
            }
            for domain in table_domains
        ],
    }
    if naming is not None:
        raw["naming"] = naming
    return yaml.safe_dump(raw)


async def _org_has(rt: OrgRuntime, db, naming: dict) -> None:
    await write_org_overrides(db, {"naming": naming}, updated_by="grace")
    rt.settings_overrides = await read_org_overrides(db)
    domain_policy.configure(*own_domain_policy(rt.settings_overrides))


async def _naming_row(db) -> tuple[dict, str]:
    async with db.acquire() as conn:
        row = (
            await conn.execute_core(
                select(org_settings.c.value, org_settings.c.updated_by).where(
                    org_settings.c.key == "naming"
                )
            )
        ).one()
    return row.value, row.updated_by


async def _table_domains(db) -> set[str]:
    async with db.acquire() as conn:
        return {
            r.domain_id
            for r in await conn.execute_core(
                select(registered_tables.c.domain_id).where(registered_tables.c.source_id == "pg")
            )
        }


@DOORS
async def test_a_file_with_domains_on_turns_them_on(runtime, db, monkeypatch, tmp_path, door):
    """The declared key is written; the default domain and the convention it does not declare keep
    the org's values. This worker serves the org under them at once."""
    await _org_has(runtime, db, OFF)
    await door(_file({"use_domains": True}, "sales", "hr"), monkeypatch, tmp_path)

    assert await _naming_row(db) == ({**OFF, "use_domains": True}, "ada")
    assert await _table_domains(db) == {"sales", "hr"}
    assert domain_policy.snapshot() == (True, "default")
    assert runtime.settings_overrides["naming"] == {**OFF, "use_domains": True}


@pytest.mark.parametrize("env", [None, "branch"])
async def test_the_reload_is_the_deployment_orgs_and_the_apply_the_acting_orgs(
    runtime, db, monkeypatch, tmp_path, env
):
    """PUT reloads the deployment's configuration, which binds the stores of the org it runs in
    (``_init_control_planes``): never the acting org's, nor its environment's, whose members and
    model would be the deployment org's from then on (REQ-1266, REQ-1919)."""
    from provisa.api import app

    serving = runtime
    if env is not None:
        serving = OrgRuntime(org_id=ORG, env=env)
        serving.model_db = serving.tenant_db = db
        app.state.org_registry.set(app.runtime_key(ORG, env), serving)
    deployments = cast(Any, object())
    reloaded: list[tuple] = []

    async def _reload(path: str) -> None:
        reloaded.append((current_org.get(), current_env.get()))
        app.state.model_db = deployments

    monkeypatch.setattr("provisa.api.app._load_and_build", _reload)
    await _org_has(serving, db, {"use_domains": True})
    token = set_current_env(env)
    try:
        await _put(_file(None, "sales"), monkeypatch, tmp_path)
        assert (current_org.get(), current_env.get()) == (ORG, env)
    finally:
        reset_current_env(token)

    assert reloaded == [(app.state.org_id, None)]
    assert app.state._default_runtime().model_db is deployments
    assert serving.model_db is db
    assert await _table_domains(db) == {"sales"}


@DOORS
async def test_a_declared_convention_is_written_and_the_mode_kept(
    runtime, db, monkeypatch, tmp_path, door
):
    await _org_has(runtime, db, OFF)
    await door(
        _file({"convention": "apollo_graphql", "relay_pagination": True}), monkeypatch, tmp_path
    )

    assert await _naming_row(db) == ({**OFF, "convention": "apollo_graphql"}, "ada")
    assert domain_policy.snapshot() == (False, "default")


@DOORS
@pytest.mark.parametrize("naming", [None, {"rules": []}])
async def test_a_file_declaring_no_key_the_org_owns_writes_none(
    runtime, db, monkeypatch, tmp_path, door, naming
):
    await _org_has(runtime, db, OFF)
    await door(_file(naming), monkeypatch, tmp_path)

    assert await _naming_row(db) == (OFF, "grace")
    assert domain_policy.snapshot() == (False, "default")


@DOORS
async def test_domains_off_registers_under_the_default_domain_the_org_keeps(
    runtime, db, monkeypatch, tmp_path, door
):
    """The file names no default domain, so its table naming no domain goes to the org's."""
    await _org_has(runtime, db, {"use_domains": True, "default_domain": "shop"})
    text = _file({"use_domains": False}, "")
    await door(text, monkeypatch, tmp_path)

    assert await _naming_row(db) == ({"use_domains": False, "default_domain": "shop"}, "ada")
    assert await _table_domains(db) == {"shop"}


@DOORS
async def test_a_refused_apply_leaves_the_orgs_naming(runtime, db, monkeypatch, tmp_path, door):
    """Domains are not turned off while a table sits outside the default domain (REQ-2400): the
    refusal names it, and the naming written in the same transaction goes with it."""
    await _org_has(runtime, db, {"use_domains": True})
    await door(_file({"use_domains": True}, "sales"), monkeypatch, tmp_path)
    before = await _naming_row(db)

    with pytest.raises((RuntimeError, ApiError)) as refused:
        await door(_file({"use_domains": False}), monkeypatch, tmp_path)

    if isinstance(refused.value, ApiError):
        assert (refused.value.status_code, refused.value.code) == (400, "import.refused")
    assert "public.t_sales='sales'" in str(getattr(refused.value, "detail", refused.value))
    assert await _naming_row(db) == before
    assert domain_policy.snapshot() == (True, "default")


def _refusal_text(refused: pytest.ExceptionInfo[Exception]) -> str:
    return str(getattr(refused.value, "detail", refused.value))


async def _dry_run(text: str, monkeypatch, tmp_path) -> Any:
    monkeypatch.setattr("provisa.api.apply_dry_run.check_model_build", _nothing)
    return await _import(text, monkeypatch, tmp_path, dry_run=True)


#: Every door that judges an apply, the dry run among them.
JUDGES = pytest.mark.parametrize("door", [_put, _import, _dry_run], ids=["put", "import", "dry"])


@JUDGES
@pytest.mark.parametrize("naming", [None, {"convention": "apollo_graphql"}])
async def test_domains_off_refuses_a_table_a_file_stating_no_mode_places_elsewhere(
    runtime, db, monkeypatch, tmp_path, door, naming
):
    """REQ-1919, A FILE THAT STATES NO DOMAIN MODE: it is applied under the org's own. Every table
    outside the one domain is named, with what to do about it, and nothing is written."""
    await _org_has(runtime, db, OFF)
    with pytest.raises((RuntimeError, ApiError)) as refused:
        await door(_file(naming, "sales", "default", "hr"), monkeypatch, tmp_path)

    if isinstance(refused.value, ApiError):
        assert (refused.value.status_code, refused.value.code) == (400, "import.refused")
    text = _refusal_text(refused)
    assert "table pg.t_sales='sales'" in text
    assert "table pg.t_hr='hr'" in text
    assert "t_default" not in text
    assert "domain map" in text
    assert "use_domains: true" in text
    assert await _table_domains(db) == set()
    assert await _naming_row(db) == (OFF, "grace")
    assert domain_policy.snapshot() == (False, "default")


@DOORS
@pytest.mark.parametrize("naming", [None, {"relay_pagination": True}, {"default_domain": "shop"}])
async def test_domains_off_registers_a_file_stating_no_mode_in_the_orgs_one_domain(
    runtime, db, monkeypatch, tmp_path, door, naming
):
    """A table naming the org's one domain, and one naming none, both sit in it."""
    own = {"use_domains": False, "default_domain": "shop"}
    await _org_has(runtime, db, own)
    await door(_file(naming, "shop", ""), monkeypatch, tmp_path)

    assert await _table_domains(db) == {"shop"}
    assert (await _naming_row(db))[0] == own
    assert domain_policy.snapshot() == (False, "shop")


@JUDGES
async def test_domains_on_refuses_by_name_a_table_a_file_stating_no_mode_places_nowhere(
    runtime, db, monkeypatch, tmp_path, door
):
    await _org_has(runtime, db, {"use_domains": True})
    with pytest.raises((RuntimeError, ApiError)) as refused:
        await door(_file(None, "sales", ""), monkeypatch, tmp_path)

    if isinstance(refused.value, ApiError):
        assert (refused.value.status_code, refused.value.code) == (
            422,
            "schema.table_domain_required",
        )
    assert "Table 't_' names no domain" in _refusal_text(refused)
    assert await _table_domains(db) == set()


def _ddn_document(domain_map: dict[str, str]) -> str:
    """The document a DDN upload of one subgraph, holding a model and a command, converts to."""
    from provisa.ddn.mapper import convert_hml
    from provisa.ddn.models import DDNCommand, DDNConnector, DDNMetadata, DDNModel, DDNObjectType
    from provisa.import_shared.document import config_document

    metadata = DDNMetadata(
        connectors=[DDNConnector(name="pg", subgraph="music")],
        object_types=[DDNObjectType(name="Album", subgraph="music", fields={"id": "Int!"})],
        models=[
            DDNModel(
                name="Albums",
                subgraph="music",
                object_type="Album",
                connector_name="pg",
                collection="albums",
            )
        ],
        commands=[
            DDNCommand(name="top", subgraph="music", connector_name="pg", command_type="query")
        ],
        subgraphs={"music"},
    )
    return yaml.safe_dump(config_document(convert_hml(metadata, domain_map=domain_map)))


async def test_a_ddn_import_into_an_org_with_domains_off_applies_through_a_domain_map(
    runtime, db, monkeypatch, tmp_path
):
    """Its subgraphs are domains, so it is refused as converted, the command with the table; the
    remedy the refusal names moves both."""
    # What a conversion leaves for the deployment to supply: its generated password reference, and
    # the control plane's address that the document states by default.
    monkeypatch.setenv("DB_PASSWORD", "p")
    monkeypatch.setenv("PLATFORM_DATABASE_URL", "postgresql://u:p@db/platform")
    await _org_has(runtime, db, OFF)
    with pytest.raises(ApiError) as refused:
        await _import(_ddn_document({}), monkeypatch, tmp_path)
    assert (refused.value.status_code, refused.value.code) == (400, "import.refused")
    assert "table pg.albums='music', function top='music'" in _refusal_text(refused)

    await _import(_ddn_document({"music": "default"}), monkeypatch, tmp_path)
    assert await _table_domains(db) == {"default"}


async def test_a_dry_run_judges_the_build_under_the_declared_naming_and_saves_none(
    runtime, db, monkeypatch, tmp_path
):
    from provisa.api.app_schema_build import org_domain_prefix

    await _org_has(runtime, db, OFF)
    seen: list[tuple] = []

    async def _build(conn, config) -> None:
        seen.append((domain_policy.snapshot(), naming.active_gql_convention(), org_domain_prefix()))

    monkeypatch.setattr("provisa.api.apply_dry_run.check_model_build", _build)
    declared = {"use_domains": True, "convention": "apollo_graphql", "domain_prefix": True}
    await _import(_file(declared, "sales"), monkeypatch, tmp_path, dry_run=True)

    assert seen == [((True, "default"), "apollo_graphql", True)]
    assert await _naming_row(db) == (OFF, "grace")
    assert domain_policy.snapshot() == (False, "default")
    assert naming.active_gql_convention() == "hasura_graphql"


@pytest.mark.parametrize("dry_run", [False, True])
async def test_an_import_with_a_naming_block_needs_org_settings(runtime, db, monkeypatch, dry_run):
    """Every other right does not do: the refusal names the block and the right, and writes
    nothing. The same file with no naming block is not refused for it."""
    await _org_has(runtime, db, OFF)
    monkeypatch.setattr(
        import_router, "has_capability_request", lambda request, right: right != "org_settings"
    )
    request = import_router.ImportApplyRequest(
        config_yaml=_file({"use_domains": True}), dry_run=dry_run
    )
    with pytest.raises(ApiError) as refused:
        await import_router.apply_import(request, _request())

    assert (refused.value.status_code, refused.value.code) == (403, "import.rights_required")
    assert refused.value.params == {"sections": "naming", "rights": "org_settings"}
    assert await _naming_row(db) == (OFF, "grace")
    import_router._require_section_rights_as_written(
        cast(Any, _request()), yaml.safe_load(_file(None))
    )


def test_a_conversion_declares_only_the_naming_it_decided():
    """A converted upload states no convention and no domain mode, so its document declares none:
    the defaults would be written over the org's own."""
    from provisa.core.models import NamingConfig, ProvisaConfig
    from provisa.import_shared.document import config_document

    model = {"sources": [], "domains": [], "tables": [], "roles": []}
    silent = ProvisaConfig(**model, naming=NamingConfig(relay_pagination=False))
    relay = ProvisaConfig(**model, naming=NamingConfig(relay_pagination=True))
    assert "naming" not in config_document(silent)
    assert config_document(relay)["naming"] == {"relay_pagination": True}


#: What the deployment's file states: no org below states the same, and only ``relay_pagination``,
#: which no org owns, is the file's to write into an export.
DEPLOYMENT = {
    "use_domains": True,
    "default_domain": "filedomain",
    "convention": "postgraphile_graphql",
    "sql_convention": "apollo_graphql",
    "domain_prefix": True,
    "relay_pagination": True,
}

ORGS = [
    pytest.param(OFF, id="domains-off"),
    pytest.param({**OFF, "default_domain": "shop"}, id="domains-off-own-default"),
    pytest.param({"use_domains": True, "domain_prefix": False}, id="domains-on"),
    pytest.param({"convention": "snake", "sql_convention": "snake"}, id="conventions-only"),
    pytest.param(None, id="nothing-stated"),
]


async def _org_with_a_table(rt: OrgRuntime, db, naming: dict | None, monkeypatch, tmp_path) -> None:
    """The org ``naming`` describes, holding one table, on a node whose file states DEPLOYMENT."""
    from provisa.api.admin import config_export

    monkeypatch.setattr(config_export, "deployment_file", lambda: {"naming": DEPLOYMENT})
    if naming is not None:
        await _org_has(rt, db, naming)
    mode = (naming or {}).get("use_domains")
    declared = None if mode is None else {"use_domains": mode}
    await _put(_file(declared, "" if mode is False else "sales"), monkeypatch, tmp_path)


@pytest.mark.parametrize("naming", ORGS)
async def test_an_export_states_the_orgs_own_naming_and_no_other(
    runtime, db, monkeypatch, tmp_path, naming
):
    """The keys the org states, at its values; none of the deployment file's for the keys an org
    owns. The file's own keys, which no apply writes into an org, stay."""
    from provisa.api.admin.config_export import build_addressed_config_yaml, build_live_config_yaml

    await _org_with_a_table(runtime, db, naming, monkeypatch, tmp_path)

    expected = {**(naming or {}), "relay_pagination": True, "rules": []}
    assert yaml.safe_load(await build_live_config_yaml())["naming"] == expected
    assert yaml.safe_load(await build_addressed_config_yaml())["naming"] == expected


@DOORS
@pytest.mark.parametrize("naming", ORGS)
async def test_an_export_applied_back_leaves_the_orgs_naming(
    runtime, db, monkeypatch, tmp_path, door, naming
):
    from provisa.api.admin.config_export import build_live_config_yaml

    await _org_with_a_table(runtime, db, naming, monkeypatch, tmp_path)
    before = (await read_org_overrides(db), domain_policy.snapshot(), await _table_domains(db))
    exported = await build_live_config_yaml()

    await door(exported, monkeypatch, tmp_path)

    after = (await read_org_overrides(db), domain_policy.snapshot(), await _table_domains(db))
    assert after == before
    assert after[0] == ({} if naming is None else {"naming": naming})
    assert await build_live_config_yaml() == exported


async def test_a_domain_left_from_before_domains_were_turned_off_is_in_no_export(
    runtime, db, monkeypatch, tmp_path
):
    """Turning domains off deletes none (REQ-2400), and a file that turns them off and lists one
    is refused (REQ-474): the export lists none, so it applies. The readers of the store's model,
    which no file rule judges, still read it."""
    from sqlalchemy import insert

    from provisa.api.admin import ossie_router
    from provisa.api.admin.config_export import build_live_config_yaml
    from provisa.api.metadata_export.publishing import _model_for_export
    from provisa.core.schema_org import domains

    await _org_with_a_table(runtime, db, OFF, monkeypatch, tmp_path)
    async with db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="old"))
    monkeypatch.setattr(ossie_router, "require_org_settings", lambda request: None)

    exported = await build_live_config_yaml()
    assert yaml.safe_load(exported)["domains"] == []
    await _import(exported, monkeypatch, tmp_path)
    assert await read_org_overrides(db) == {"naming": OFF}

    assert [d.id for d in (await _model_for_export()).domains] == ["old"]
    ossie = await ossie_router.download_ossie(_request())
    assert len(yaml.safe_load(ossie.body)["datasets"]) == 1


async def test_an_upload_the_next_start_would_stop_on_is_refused_and_not_written(
    runtime, monkeypatch, tmp_path
):
    """REQ-2410: High security with an explicit Best effort audit failure level."""
    for name in ("SECURITY_MODE", "AUDIT_FAILURE_LEVEL", "AUDIT_QUERY_LOG"):
        monkeypatch.delenv(f"PROVISA_{name}", raising=False)
    text = yaml.safe_dump(
        {
            "security": {"mode": "high"},
            "audit": {"failure_level": "best_effort"},
            **{part: [] for part in ("sources", "domains", "roles", "tables")},
        }
    )
    with pytest.raises(ApiError) as err:
        await _put(text, monkeypatch, tmp_path)
    assert err.value.params["reason"] == "high_security_audit"
    assert list(tmp_path.iterdir()) == []


async def test_an_upload_whose_include_cannot_be_read_says_so_and_is_not_written(
    runtime, monkeypatch, tmp_path
):
    with pytest.raises(RuntimeError, match="absent.yaml"):
        await _put(yaml.safe_dump({"includes": ["absent.yaml"]}), monkeypatch, tmp_path)
    assert list(tmp_path.iterdir()) == []
