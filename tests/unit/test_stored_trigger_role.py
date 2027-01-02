# Copyright (c) 2026 Kenneth Stott
# Canary: 7f0b5f0e-5a0c-4b7e-9d0f-2c8f1f4a6d53
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A trigger that runs as a role is stored by someone who may act as it, whatever stores it (REQ-1003).

The form that makes a trigger asks its maker for the role it runs as. So does every load that
stores one: an import, its dry run, an uploaded configuration, and each way a model is brought into
an environment. One the store held as it is asks nobody, nor does one that is disabled: it runs
nothing until it is enabled, which asks. Each goes through its route here, over the real store.
"""

# Requirements: REQ-1003, REQ-2054, REQ-1548, REQ-1919, REQ-2222

from __future__ import annotations

import copy
import types
from typing import Any

import pytest
import yaml
from sqlalchemy import delete, insert

from provisa.api.admin.schema_mutation import Mutation
from provisa.api.errors import ApiError
from provisa.core import config_loader
from provisa.core.env_deploy import deploy_tree
from provisa.core.models import ScheduledTrigger
from provisa.core.repositories import scheduled_trigger as trigger_repo
from provisa.core.schema_org import scheduled_triggers
from tests.unit.test_freshness_contract_role import (  # noqa: F401 -- fixtures
    NAME,
    _file,
    _person,
    _trusted,
    config_doors,
    db,
    runtime,
)
from tests.unit.test_environment_materialize_right import (  # noqa: F401 -- fixtures
    DOORS,
    ORG,
    envs,
    moves,
)

CONFIG_DOORS = ["import", "dry_run", "put"]
RUNS: dict[str, dict[str, Any]] = {
    "sql": {"sql": "INSERT INTO audit.d SELECT 1"},
    "command": {"command": NAME, "args": {"subject": "orders"}},
}


def _trigger(kind: str, role: str, **over: Any) -> dict[str, Any]:
    return {"id": "nightly", "cron": "0 2 * * *", "role": role, **RUNS[kind], **over}


def _config(*triggers: dict[str, Any]) -> str:
    return yaml.safe_dump({**yaml.safe_load(_file(None)), "scheduled_triggers": list(triggers)})


async def _held(store: Any) -> list[dict[str, Any]]:
    async with store.acquire() as conn:
        return await trigger_repo.list_all(conn)


# -- a configuration, applied by ``steward`` ---------------------------------------------------


@pytest.mark.parametrize("kind", RUNS)
@pytest.mark.parametrize("door", CONFIG_DOORS)
async def test_a_configuration_that_brings_one_asks_who_applies_it(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    door,
    kind,
):
    apply = getattr(config_doors, door)
    with pytest.raises(ApiError) as refused:
        await apply(_config(_trigger(kind, "owner")))
    # As the form that makes a trigger refuses it.
    assert (refused.value.status_code, refused.value.code) == (403, "auth.role_not_assigned")
    assert "owner" in refused.value.detail
    assert await _held(db) == []
    assert config_doors.path.read_text() == "{}"  # nor is the file start-up reads

    await apply(_config(_trigger(kind, "steward")))
    assert [t["role"] for t in await _held(db)] == ([] if door == "dry_run" else ["steward"])


@pytest.mark.parametrize(
    "changed",
    [{"cron": "0 3 * * *"}, {"role": "other"}, {"sql": "INSERT INTO audit.d SELECT 2"}],
    ids=["when", "role", "statement"],
)
@pytest.mark.parametrize("door", CONFIG_DOORS)
async def test_one_the_store_holds_is_kept_and_asked_for_once_it_changes(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    door,
    changed,
):
    text = _config(_trigger("sql", "owner"))
    await _trusted(db, config_doors, text)
    apply = getattr(config_doors, door)
    await apply(text)
    with pytest.raises(ApiError) as refused:
        await apply(_config(_trigger("sql", "owner") | changed))
    assert refused.value.status_code == 403
    [held] = await _held(db)
    assert (held["cron"], held["role"], held["sql"]) == (
        "0 2 * * *",
        "owner",
        RUNS["sql"]["sql"],
    )
    assert config_doors.path.read_text() == text


@pytest.mark.parametrize("kind", RUNS)
@pytest.mark.parametrize("door", ["import", "put"])
async def test_a_disabled_one_is_asked_for_when_it_is_enabled(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    monkeypatch,
    door,
    kind,
):
    from provisa.api.app import state

    await getattr(config_doors, door)(_config(_trigger(kind, "owner", enabled=False)))
    assert [t["enabled"] for t in await _held(db)] == [False]

    with pytest.raises(ApiError):
        await getattr(config_doors, door)(_config(_trigger(kind, "owner")))

    monkeypatch.setattr("provisa.api.admin.schema_mutation.require_capability", lambda *_a: None)
    monkeypatch.setattr(state, "_scheduler", None, raising=False)
    info: Any = types.SimpleNamespace(context={"request": _person()})
    with pytest.raises(ApiError) as refused:
        await Mutation().toggle_scheduled_task(info, task_id="nightly", enabled=True)
    assert (refused.value.status_code, refused.value.code) == (403, "auth.role_not_assigned")
    assert [t["enabled"] for t in await _held(db)] == [False]


async def test_an_uploaded_configuration_is_asked_for_one_in_a_file_it_includes(
    config_doors,  # noqa: F811
    db,  # noqa: F811
):
    fragment = {"scheduled_triggers": [_trigger("sql", "owner")]}
    (config_doors.path.parent / "more.yaml").write_text(yaml.safe_dump(fragment))
    body = yaml.safe_load(_file(None)) | {"includes": ["more.yaml"]}
    with pytest.raises(ApiError) as refused:
        await config_doors.put(yaml.safe_dump(body))
    assert refused.value.status_code == 403
    assert await _held(db) == []
    assert config_doors.path.read_text() == "{}"


async def test_an_apply_nobody_makes_is_refused_one_the_store_did_not_hold(db):  # noqa: F811
    config = config_loader.parse_config_dict(yaml.safe_load(_config(_trigger("sql", "steward"))))
    async with db.acquire() as conn:
        with pytest.raises(PermissionError, match="nightly"):
            await config_loader.apply_config(config, conn)
    assert await _held(db) == []


# -- into an environment -----------------------------------------------------------------------

HELD_BY, NOT_HELD_BY = "sales_materializer", "manager"


async def _hold(
    moves: Any,  # noqa: F811
    held: dict | None,
    brought: dict | None,
) -> None:
    """prod holds the trigger ``held`` and dev ``brought``, each None for none."""
    for store, trigger in ((moves.prod, held), (moves.dev, brought)):
        async with store.acquire() as conn:
            await conn.execute_core(delete(scheduled_triggers))
            if trigger is not None:
                row = trigger_repo._values(ScheduledTrigger(**trigger))
                await conn.execute_core(insert(scheduled_triggers).values(**row))
    await moves.hold([], [])


CHANGES = {
    "a statement": (None, _trigger("sql", HELD_BY)),
    "a command": (None, _trigger("command", HELD_BY)),
    "what it runs": (
        _trigger("sql", HELD_BY),
        _trigger("sql", HELD_BY, sql="INSERT INTO audit.d SELECT 2"),
    ),
    "its role": (_trigger("sql", NOT_HELD_BY), _trigger("sql", HELD_BY)),
    "enabled": (_trigger("sql", HELD_BY, enabled=False), _trigger("sql", HELD_BY)),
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
    assert (refused.value.status_code, refused.value.code) == (403, "auth.role_not_assigned")
    assert "trigger 'nightly'" in refused.value.detail and HELD_BY in refused.value.detail
    assert refused.value.params == {"role_id": HELD_BY}
    assert await moves.model() == before

    await moves.through(door, HELD_BY)
    [landed] = await _held(moves.prod)
    assert (landed["role"], landed["enabled"]) == (HELD_BY, True)


@pytest.mark.parametrize(
    ("held", "brought"),
    [
        (_trigger("sql", HELD_BY), _trigger("sql", HELD_BY)),
        (_trigger("sql", HELD_BY), _trigger("sql", HELD_BY, name="Said better")),
        (_trigger("sql", HELD_BY), _trigger("sql", HELD_BY, enabled=False)),
        (None, _trigger("command", HELD_BY, enabled=False)),
    ],
    ids=["as it is", "its name", "disabled", "brought disabled"],
)
@pytest.mark.parametrize("door", DOORS)
async def test_one_that_starts_nothing_new_asks_nobody(moves, door, held, brought):  # noqa: F811
    await _hold(moves, held, brought)
    await moves.through(door, NOT_HELD_BY)
    [landed] = await _held(moves.prod)
    assert landed["enabled"] is brought.get("enabled", True)


async def test_a_load_nobody_makes_keeps_what_is_held_and_is_refused_the_rest(moves):  # noqa: F811
    same = _trigger("sql", HELD_BY)
    await _hold(moves, same, copy.deepcopy(same))
    tree = await moves.model(moves.dev)
    await deploy_tree(moves.prod, ORG, None, tree, ref="dev")
    await _hold(moves, None, same)
    with pytest.raises(PermissionError, match="nightly"):
        await deploy_tree(moves.prod, ORG, None, tree, ref="dev")
    assert await _held(moves.prod) == []
