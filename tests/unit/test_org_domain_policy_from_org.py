# Copyright (c) 2026 Kenneth Stott
# Canary: 61a1ac42-7d8a-4cd5-ae8f-1de9fb3dd252
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An org's domain policy (use_domains, default_domain) is its own settings only (REQ-1327).

The deployment's configuration file reaches the org it seeds as that org's ``naming`` settings
row, written at the seed. After that no boot, org build, settings reload or switch reads the
file's naming block for an org: one that set no domain mode has none, on every node. An explicit
apply writes the naming its file declares there too (test_apply_writes_org_naming)."""

# Requirements: REQ-1327, REQ-1266, REQ-1919, REQ-2400

from __future__ import annotations

import ast
import types
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from sqlalchemy import insert

from provisa.api import model_reload, startup_seed
from provisa.api.app import AppState
from provisa.api.org_runtime import OrgRuntime
from provisa.core import domain_policy
from provisa.core.config_loader import store_config
from provisa.core.models import ProvisaConfig
from provisa.core.org_settings import read_org_overrides, write_org_overrides
from provisa.core.request_context import current_org, reset_current_org, set_current_org
from provisa.core.schema_org import domains

ORG = "acme"
#: The file's naming, which no org that did not seed from it may read.
FILE = {"use_domains": False, "default_domain": "filedomain"}
UNSET = (None, "default")


@pytest.fixture(autouse=True)
def bound_org():
    """Org ``acme`` bound, with the policy keyed by it as the API layer keys it."""
    domain_policy.set_scope_resolver(current_org.get)
    token = set_current_org(ORG)
    yield
    reset_current_org(token)
    domain_policy.reset_all()


@pytest.fixture
def db(control_plane):
    return control_plane.org()


@pytest.fixture
def runtime(db, monkeypatch, tmp_path):
    """A worker serving ``acme``, on a node whose file states a domain mode."""
    rt = OrgRuntime(org_id=ORG)
    rt.model_db = rt.tenant_db = db
    state = AppState()
    state.org_registry.set(ORG, rt)
    # startup_seed keeps the state it was imported with: imported first, then given this one too.
    monkeypatch.setattr("provisa.api.app.state", state)
    monkeypatch.setattr(startup_seed, "state", state)

    async def _rebuild(**_kw: Any) -> None:
        return None

    monkeypatch.setattr("provisa.api.app._rebuild_schemas", _rebuild)
    # The node's file itself, not a stand-in ``read_config``: a router first imported while that
    # function is replaced binds the stand-in for the rest of the process.
    node_file = tmp_path / "provisa.yaml"
    node_file.write_text(yaml.safe_dump({"naming": FILE}))
    monkeypatch.setenv("PROVISA_CONFIG", str(node_file))
    return rt


def test_the_nodes_file_is_stated_without_replacing_its_reader(runtime):
    """``settings_router`` binds the reader when it is first imported, so one replaced here would
    outlive the test and have later saves write this file's content over another's."""
    from provisa.api.admin import _config_io, settings_router

    assert _config_io.read_config.__module__ == _config_io.__name__
    assert settings_router.read_config is _config_io.read_config
    assert settings_router.read_config() == {"naming": FILE}


@pytest.mark.parametrize(
    ("overrides", "policy"),
    [
        ({}, UNSET),
        ({"naming": {"convention": "snake"}}, UNSET),
        ({"naming": {"use_domains": True}}, (True, "default")),
        ({"naming": {"use_domains": False, "default_domain": "shop"}}, (False, "shop")),
    ],
)
def test_the_policy_is_read_from_the_orgs_settings(overrides, policy):
    from provisa.core.org_settings import own_domain_policy

    assert own_domain_policy(overrides) == policy


@pytest.mark.parametrize("left", [None, {"convention": "snake"}])
async def test_a_reload_of_an_org_that_cleared_its_mode_reads_none_from_the_file(runtime, db, left):
    await write_org_overrides(db, {"naming": {"use_domains": True}}, updated_by="ada")
    await model_reload.reload_org_settings(runtime)
    assert domain_policy.snapshot() == (True, "default")

    await write_org_overrides(db, {"naming": left}, updated_by="ada")
    await model_reload.reload_org_settings(runtime)
    assert domain_policy.snapshot() == UNSET


async def test_clearing_the_mode_through_the_switch_reads_none_from_the_file(
    runtime, db, monkeypatch
):
    from provisa.api.admin import settings_router

    monkeypatch.setattr(settings_router, "require_org_settings", lambda request: None)
    await write_org_overrides(db, {"naming": {"use_domains": True}}, updated_by="ada")
    domain_policy.configure(True, "default")

    async def _json() -> dict:
        return {"use_domains": None}

    request = types.SimpleNamespace(
        json=_json, state=types.SimpleNamespace(identity=types.SimpleNamespace(user_id="ada"))
    )
    await settings_router.set_domain_policy(cast(Any, request))

    assert domain_policy.snapshot() == UNSET
    assert await read_org_overrides(db) == {}


async def test_an_org_with_domains_on_runs_on_a_node_whose_file_turns_them_off(db):
    """The store's model is the org's, under the org's mode: the file's mode does not judge it."""
    domain_policy.configure(True, "default")
    async with db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="sales"))
        raw = {"sources": [], "domains": [], "tables": [], "roles": [], "naming": FILE}
        config = await store_config(raw, conn)
    assert [d.id for d in config.domains] == ["sales"]


async def test_an_apply_leaves_the_orgs_policy_its_own(runtime, monkeypatch):
    """The mode an apply registers under is its transaction's alone: the org's is read from its
    settings (test_apply_writes_org_naming has the mode each file is registered under)."""
    from provisa.api import app_loaders
    from provisa.core import config_loader, secrets_store

    seen: list[tuple[bool | None, str]] = []

    async def _apply(config, conn, engine, *, naming_by, contract_right) -> list[str]:
        domain_policy.configure(False, "applied")
        seen.append(domain_policy.snapshot())
        return []

    async def _nothing(*_a: Any, **_kw: Any) -> None:
        return None

    class _Bound:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr(
        "provisa.api.app.state",
        types.SimpleNamespace(
            model_db=runtime.model_db,
            federation_engine=None,
            source_catalogs={},
            _active_runtime=lambda: runtime,
        ),
    )
    monkeypatch.setattr(config_loader, "apply_config", _apply)
    monkeypatch.setattr(config_loader, "register_sources", lambda *a, **k: None)
    monkeypatch.setattr(secrets_store, "bound_to_request_org", _Bound)
    monkeypatch.setattr(app_loaders, "_populate_source_catalog_names", lambda config: None)
    monkeypatch.setattr(app_loaders, "_build_source_pools_and_enums", _nothing)
    monkeypatch.setattr(startup_seed, "_resolve_pk_from_sources", _nothing)
    monkeypatch.setattr(startup_seed, "_track_config_foreign_keys", _nothing)
    monkeypatch.setattr("provisa.api.admin.glossary_router.embed_terms", _nothing)
    domain_policy.configure(True, "default")

    config = ProvisaConfig.model_validate({"sources": [], "domains": [], "tables": [], "roles": []})
    await app_loaders.apply_configuration(config, applied_by="ada")

    assert seen == [(False, "applied")]
    assert domain_policy.snapshot() == (True, "default")


async def test_the_setup_choice_is_written_as_the_orgs_own(runtime, db):
    """Setup runs on a store its first start has already seeded, which no later load of the file
    writes: the domain mode chosen there is stored as the org's, beside what the seed wrote."""
    from provisa.api.setup_router import _store_domain_choice

    await write_org_overrides(
        db, {"naming": {"use_domains": False, "convention": "snake"}}, updated_by="platform"
    )
    await _store_domain_choice(db, True, "default")
    assert await read_org_overrides(db) == {"naming": {"convention": "snake", "use_domains": True}}


_APP = Path(__file__).resolve().parents[2] / "provisa/api/app.py"


@pytest.mark.parametrize("function", ["_load_and_build", "_build_org_runtime"])
def test_boot_and_org_build_configure_the_policy_from_the_orgs_settings_only(function):
    """Every configure in the boot and in an org's build takes ``own_domain_policy``, and one
    comes before the store's model is read, which is read under the org's mode."""
    build = next(
        node
        for node in ast.walk(ast.parse(_APP.read_text()))
        if isinstance(node, ast.AsyncFunctionDef) and node.name == function
    )
    calls = [node for node in ast.walk(build) if isinstance(node, ast.Call)]
    configures = [c for c in calls if ast.unparse(c.func) == "domain_policy.configure"]
    assert configures
    for call in configures:
        assert len(call.args) == 1, ast.unparse(call)
        assert ast.unparse(call.args[0]).startswith("*own_domain_policy("), ast.unparse(call)
    reads = [c.lineno for c in calls if ast.unparse(c.func) in ("store_raw", "store_config")]
    assert reads and min(c.lineno for c in configures) < min(reads)
