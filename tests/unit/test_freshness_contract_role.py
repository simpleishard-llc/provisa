# Copyright (c) 2026 Kenneth Stott
# Canary: 1c03e311-0f7d-457e-9da1-fb30d56b83c0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A freshness contract is stored by someone who may act as its role, whatever stores it (REQ-858).

The command is called as that role, so a load that brings a contract, or changes the command one is
on, asks the person who makes it; one the store held as it is asks nobody. A load nobody makes
keeps what the store held, and is refused the rest by name. Each goes through its route here, over
the real store.
"""

# Requirements: REQ-858, REQ-1003, REQ-1548, REQ-1919, REQ-2222

from __future__ import annotations

import copy
import types
from typing import Any

import pytest
import yaml
from sqlalchemy import delete, insert, select

from provisa.api.admin import import_router, settings_router
from provisa.api.admin.contract_right import contract_load_right
from provisa.api.admin.env_rights import EnvRights
from provisa.api.errors import ApiError
from provisa.core import config_loader, env_merge, freshness_contract
from provisa.core.env_deploy import deploy_tree
from provisa.core.freshness_contract import ContractNotAsked
from provisa.core.schema_org import tracked_functions, tracked_webhooks
from tests.unit.test_apply_writes_org_naming import (  # noqa: F401 -- fixtures
    _nothing,
    db,
    runtime,
)
from tests.unit.test_environment_materialize_right import (  # noqa: F401 -- fixtures
    DOORS,
    ORG,
    envs,
    moves,
)

NAME = "orders_version"
CONTRACT = {"min_interval": 60.0, "time_limit": 5.0, "role": "sales_materializer"}
HELD_BY, NOT_HELD_BY = "sales_materializer", "manager"

# -- the rule ----------------------------------------------------------------------------------


def _row(**kw: Any) -> dict[str, Any]:
    return {"id": 1, "name": NAME, "binding": {}, "freshness_contract": CONTRACT, **kw}


@pytest.mark.parametrize(
    ("held", "stored", "asked"),
    [
        (None, _row(), True),
        (_row(), _row(), False),
        (_row(), _row(id=7, description="said better"), False),
        (_row(), _row(binding={"sql": "SELECT 1"}), True),
        (_row(), _row(freshness_contract={**CONTRACT, "role": "other"}), True),
        (_row(freshness_contract=None), _row(), True),
        (_row(), _row(freshness_contract=None), False),
    ],
)
def test_what_a_store_did_not_hold_so_is_asked_for(held, stored, asked):
    seen: list[tuple[str, str]] = []
    freshness_contract.require_right(held, stored, lambda *of: seen.append(of))
    assert seen == ([(NAME, stored["freshness_contract"]["role"])] if asked else [])
    if asked:
        with pytest.raises(ContractNotAsked, match=NAME):
            freshness_contract.require_right(held, stored, None)
    else:
        freshness_contract.require_right(held, stored, None)


# -- into an environment -----------------------------------------------------------------------


async def _hold(moves: Any, held: dict | None, brought: dict | None) -> None:  # noqa: F811
    """prod holds the command ``held`` and dev ``brought``, each None for none."""
    for store, command in ((moves.prod, held), (moves.dev, brought)):
        async with store.acquire() as conn:
            for table in (tracked_functions, tracked_webhooks):
                await conn.execute_core(delete(table).where(table.c.name == NAME))
            if command is not None:
                table = tracked_webhooks if "url" in command else tracked_functions
                await conn.execute_core(insert(table).values(name=NAME, **command))
    await moves.hold([], [])


def _command(**kw: Any) -> dict[str, Any]:
    return {
        "domain_id": "sales",
        "kind": "query",
        "arguments": [{"name": "subject", "type": "text"}],
        "freshness_contract": CONTRACT,
        **kw,
    }


CHANGES = {
    "a command": (None, _command(source_id="pg", function_name="v")),
    "a webhook": (None, _command(url="https://x.example.com")),
    "its contract": (
        _command(source_id="pg", function_name="v", freshness_contract=None),
        _command(source_id="pg", function_name="v"),
    ),
    "what it runs": (
        _command(source_id="pg", function_name="v"),
        _command(source_id="pg", function_name="w"),
    ),
}


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("door", DOORS)
async def test_a_load_that_brings_one_asks_the_person_who_makes_it(
    moves,  # noqa: F811
    door,
    change,
):
    await _hold(moves, *CHANGES[change])
    before = await moves.model()
    with pytest.raises(ApiError) as refused:
        await moves.through(door, NOT_HELD_BY)
    assert refused.value.status_code == 403
    assert NAME in refused.value.detail and CONTRACT["role"] in refused.value.detail
    assert await moves.model() == before

    await moves.through(door, HELD_BY)
    [landed] = [b for p, b in (await moves.model()).items() if NAME in p]
    assert landed["freshness_contract"] == CONTRACT


@pytest.mark.parametrize("door", DOORS)
async def test_one_the_environment_holds_as_it_is_asks_nobody(moves, door):  # noqa: F811
    same = _command(source_id="pg", function_name="v")
    await _hold(moves, same, copy.deepcopy(same))
    await moves.through(door, NOT_HELD_BY)


async def test_a_load_nobody_makes_keeps_what_is_held_and_is_refused_the_rest(moves):  # noqa: F811
    same = _command(source_id="pg", function_name="v")
    await _hold(moves, same, copy.deepcopy(same))
    tree = await moves.model(moves.dev)
    await deploy_tree(moves.prod, ORG, None, tree, ref="dev")
    await _hold(moves, None, same)
    for load in (
        lambda: deploy_tree(moves.prod, ORG, None, tree, ref="dev"),
        lambda: env_merge.merge_model(moves.prod, ORG, "dev", None),
    ):
        with pytest.raises(ContractNotAsked, match=NAME):
            await load()
    assert not [p for p in await moves.model() if NAME in p]


def test_who_may_act_as_any_role_may_bring_any(monkeypatch):
    def right(identity: Any, roles: dict) -> Any:
        return contract_load_right(EnvRights(identity, roles))

    def person(role: str) -> Any:
        return types.SimpleNamespace(user_id="u1", roles=[role], acting_roles=[role])

    monkeypatch.setattr("provisa.api.app.state.auth_middleware_active", True, raising=False)
    roles = {"operator": {"id": "operator", "capabilities": ["cross_org"]}}
    right(person("operator"), roles)(NAME, "anything")
    right(person("anything:sales"), {})(NAME, "anything")
    for nobody in (None, person("other")):
        with pytest.raises(ApiError):
            right(nobody, roles)(NAME, "anything")


# -- a configuration ---------------------------------------------------------------------------


def _file(role: str | None, *, kind: str = "functions", runs: str = "v") -> str:
    command: dict[str, Any] = {
        "name": NAME,
        "domain_id": "sales",
        "kind": "query",
        "arguments": [{"name": "subject", "type": "text"}],
        "visible_to": ["steward"],
    }
    if kind == "functions":
        command |= {"source_id": "pg", "function_name": runs, "returns": ""}
    else:
        command["url"] = f"https://x.example.com/{runs}"
    if role is not None:
        command["freshness_contract"] = {**CONTRACT, "role": role}
    return yaml.safe_dump(
        {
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
            "domains": [{"id": "sales"}],
            "roles": [
                {"id": r, "description": r, "capabilities": [], "domain_access": ["*"]}
                for r in ("steward", "owner")
            ],
            "tables": [],
            kind: [command],
        }
    )


def _person(body: bytes = b"") -> Any:
    async def _body() -> bytes:
        return body

    identity = types.SimpleNamespace(
        user_id="ada", roles=["steward"], acting_roles=["steward"], derived_roles={}
    )
    return types.SimpleNamespace(
        body=_body,
        state=types.SimpleNamespace(
            identity=identity,
            active_org_id="acme",
            assignments=[types.SimpleNamespace(role_id="steward", domain_id="*")],
        ),
    )


@pytest.fixture
def config_doors(runtime, monkeypatch, tmp_path):  # noqa: F811
    """The ways a configuration is applied, each given its text; ``steward`` applies it."""
    path = tmp_path / "provisa.yaml"
    path.write_text("{}")
    monkeypatch.setattr(settings_router, "require_deployment_settings", lambda request: None)
    monkeypatch.setattr(settings_router, "config_path", lambda: path)
    monkeypatch.setattr(settings_router, "read_config", lambda: yaml.safe_load(path.read_text()))
    monkeypatch.setattr(settings_router, "_refuse_sensitive_changes", _nothing)
    monkeypatch.setattr(import_router, "has_capability_request", lambda request, right: True)
    monkeypatch.setattr(import_router, "require_roles_definable", _nothing)
    monkeypatch.setattr(import_router, "_require_residency_of_import", _nothing)
    monkeypatch.setattr("provisa.api.apply_dry_run.check_model_build", _nothing)

    async def _import(text: str, *, dry_run: bool = False) -> None:
        await import_router.apply_import(
            import_router.ImportApplyRequest(config_yaml=text, dry_run=dry_run), _person()
        )

    async def _dry_run(text: str) -> None:
        await _import(text, dry_run=True)

    async def _put(text: str) -> None:
        answer = await settings_router.upload_config(_person(text.encode()))
        assert answer["success"], answer["message"]

    return types.SimpleNamespace(path=path, **{"import": _import, "dry_run": _dry_run, "put": _put})


async def _stored(db: Any, kind: str) -> Any:  # noqa: F811
    table = tracked_functions if kind == "functions" else tracked_webhooks
    async with db.acquire() as conn:
        return (
            await conn.execute_core(select(table.c.freshness_contract).where(table.c.name == NAME))
        ).scalar()


@pytest.mark.parametrize("kind", ["functions", "webhooks"])
@pytest.mark.parametrize("door", ["import", "dry_run", "put"])
async def test_a_configuration_that_brings_one_asks_who_applies_it(
    config_doors,
    db,  # noqa: F811
    door,
    kind,
):
    apply = getattr(config_doors, door)
    with pytest.raises(ApiError) as refused:
        await apply(_file("owner", kind=kind))
    assert (refused.value.status_code, refused.value.code) == (403, "auth.role_not_assigned")
    assert await _stored(db, kind) is None
    assert config_doors.path.read_text() == "{}"  # nor is the file start-up reads

    await apply(_file("steward", kind=kind))
    kept = None if door == "dry_run" else {**CONTRACT, "role": "steward"}
    assert await _stored(db, kind) == kept


async def _trusted(db: Any, config_doors: Any, text: str) -> None:  # noqa: F811
    """The deployment's own file, as its first start reads it."""
    config_doors.path.write_text(text)
    async with db.acquire() as conn:
        assert await config_loader.seed_config(
            config_loader.parse_config_dict(yaml.safe_load(text)), conn
        )


@pytest.mark.parametrize("kind", ["functions", "webhooks"])
@pytest.mark.parametrize("door", ["import", "dry_run", "put"])
async def test_one_the_store_holds_is_kept_and_asked_for_once_its_command_changes(
    config_doors,
    db,  # noqa: F811
    door,
    kind,
):
    await _trusted(db, config_doors, _file("owner", kind=kind))
    apply = getattr(config_doors, door)
    await apply(_file("owner", kind=kind))
    with pytest.raises(ApiError) as refused:
        await apply(_file("owner", kind=kind, runs="w"))
    assert refused.value.status_code == 403
    assert config_doors.path.read_text() == _file("owner", kind=kind)


async def test_an_apply_nobody_makes_is_refused_one_the_store_did_not_hold(
    config_doors,
    db,  # noqa: F811
):
    config = config_loader.parse_config_dict(yaml.safe_load(_file("steward")))
    async with db.acquire() as conn:
        with pytest.raises(ContractNotAsked, match=NAME):
            await config_loader.apply_config(config, conn)
    assert await _stored(db, "functions") is None
