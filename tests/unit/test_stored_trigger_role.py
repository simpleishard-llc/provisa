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
nothing until it is enabled, which asks. What a trigger runs is the command it calls too, so
whatever stores another definition of that command asks the same. Each goes through its route
here, over the real store.
"""

# Requirements: REQ-1003, REQ-2054, REQ-1548, REQ-1919, REQ-2222

from __future__ import annotations

import copy
import types
from typing import Any

import pytest
import yaml
from sqlalchemy import delete, insert, update

from provisa.api.admin import actions_router
from provisa.api.admin.schema_mutation import Mutation
from provisa.api.errors import ApiError
from provisa.core import config_loader
from provisa.core.env_deploy import deploy_tree
from provisa.core.models import ScheduledTrigger
from provisa.core.repositories import function as function_repo
from provisa.core.repositories import scheduled_trigger as trigger_repo
from provisa.core.schema_org import scheduled_triggers, tracked_functions, tracked_webhooks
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


# -- the command a trigger runs ----------------------------------------------------------------

#: Each way a trigger runs the command, as its role.
CALLS: dict[str, dict[str, Any]] = {
    "by name": {"command": NAME, "args": {"subject": "orders"}},
    "in a call": {"sql": f"SELECT {NAME}('{{{{YYYY-MM-DD}}}}')"},
    "in a write": {"sql": f"INSERT INTO audit.d SELECT * FROM {NAME}('orders')"},
}


def _calling(call: str, role: str, **over: Any) -> dict[str, Any]:
    return {"id": "nightly", "cron": "0 2 * * *", "role": role, **CALLS[call], **over}


def _model(*triggers: dict[str, Any], **command: Any) -> str:
    """A configuration of the command ``orders_version`` and ``triggers``."""
    config = yaml.safe_load(_file(None))
    config["functions"][0] |= {"visible_to": ["steward", "owner"], **command}
    return yaml.safe_dump({**config, "scheduled_triggers": list(triggers)})


@pytest.fixture
def by_hand(runtime, monkeypatch):  # noqa: F811
    """The admin routes that save a command, each called by ``steward``."""
    from provisa.api.app import state

    role = {"capabilities": ["command_execution", "table_registration"], "domain_access": ["*"]}
    roles = {r: {"id": r, **role} for r in ("steward", "owner")}
    monkeypatch.setattr(state, "roles", roles, raising=False)
    monkeypatch.setattr(actions_router, "require_capability_request", lambda *_a, **_k: None)

    async def _raised(*_a: Any, **_k: Any) -> int:
        return 1

    monkeypatch.setattr("provisa.api.admin.request_queue.raise_request", _raised)

    async def _read() -> dict[str, Any]:
        async with runtime.model_db.acquire() as conn:
            row = await function_repo.get_function(conn, NAME)
        assert row is not None
        return {k: v for k, v in actions_router._row_to_function(row).items() if k != "productIds"}

    async def edit(**changed: Any) -> None:
        body = actions_router.FunctionInput(**{**await _read(), **changed})
        await actions_router.update_function(_person(), NAME, body)

    async def create(**changed: Any) -> None:
        body = actions_router.FunctionInput(**{**await _read(), **changed})
        await actions_router.delete_function(_person(), NAME)
        await actions_router.create_function(_person(), body)

    def _webhook(url: str) -> Any:
        arguments = [{"name": "subject", "type": "text"}]
        return actions_router.WebhookInput(
            name=NAME,
            url=url,
            domainId="sales",
            kind="query",
            arguments=arguments,
            visibleTo=["steward"],
        )

    async def create_webhook(url: str) -> None:
        await actions_router.create_webhook(_person(), _webhook(url))

    async def update_webhook(url: str) -> None:
        await actions_router.update_webhook(_person(), NAME, _webhook(url))

    return types.SimpleNamespace(
        update=edit, create=create, create_webhook=create_webhook, update_webhook=update_webhook
    )


async def _command(store: Any) -> dict[str, Any] | None:
    async with store.acquire() as conn:
        return await function_repo.get_function(conn, NAME)


async def test_a_trigger_runs_only_what_someone_of_its_role_stored(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    by_hand,
    monkeypatch,
):
    from provisa.api.app import state
    from provisa.api.data import action_exec
    from provisa.scheduler import trigger_runs

    await _trusted(db, config_doors, _model(_calling("by name", "owner")))
    try:
        await by_hand.update(functionName="w")
    except ApiError as refused:
        assert refused.code == "auth.role_not_assigned"

    ran: list[tuple[str, str]] = []

    async def _dispatch(fn: dict, _args: dict, _state: Any, role_id: str) -> list:
        ran.append((fn["function_name"], role_id))
        return []

    monkeypatch.setattr(action_exec, "dispatch_function", _dispatch)
    monkeypatch.setattr(state, "tracked_functions", {NAME: await _command(db)}, raising=False)
    [trigger] = await _held(db)
    await trigger_runs._run_command(trigger, {**trigger["args"]}, state)
    assert ran == [("v", "owner")]


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("way", ["update", "create"])
async def test_a_command_saved_by_hand_asks_for_the_role_it_runs_as(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    by_hand,
    way,
    call,
):
    save = getattr(by_hand, way)
    await _trusted(db, config_doors, _model(_calling(call, "owner")))
    held = await _command(db)
    with pytest.raises(ApiError) as refused:
        await save(functionName="w")
    assert (refused.value.status_code, refused.value.code) == (403, "auth.role_not_assigned")
    assert "owner" in refused.value.detail
    # Deleting it is the caller's own act, and leaves the trigger nothing to run.
    assert await _command(db) == (held if way == "update" else None)


@pytest.mark.parametrize("call", CALLS)
async def test_a_webhook_of_the_name_a_trigger_runs_asks_for_its_role(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    by_hand,
    call,
):
    await _trusted(db, config_doors, _model(_calling(call, "owner")))
    with pytest.raises(ApiError) as refused:
        await by_hand.create_webhook("https://x.example.com/w")
    assert refused.value.code == "auth.role_not_assigned"
    async with db.acquire() as conn:
        assert await function_repo.get_webhook(conn, NAME) is None


@pytest.mark.parametrize("call", CALLS)
async def test_a_webhook_a_trigger_runs_asks_for_its_role_once_it_changes(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    by_hand,
    call,
):
    await _trusted(db, config_doors, _model(_calling(call, "owner")))
    row = {"name": NAME, "domain_id": "sales", "kind": "query", "url": "https://x.example.com/v"}
    async with db.acquire() as conn:
        await conn.execute_core(delete(tracked_functions))
        await conn.execute_core(insert(tracked_webhooks).values(**row))
    with pytest.raises(ApiError) as refused:
        await by_hand.update_webhook("https://x.example.com/w")
    assert refused.value.code == "auth.role_not_assigned"
    async with db.acquire() as conn:
        held = await function_repo.get_webhook(conn, NAME)
    assert held is not None and held["url"] == row["url"]


@pytest.mark.parametrize("way", ["update", "create"])
@pytest.mark.parametrize(
    "trigger",
    [
        _calling("by name", "steward"),
        _calling("in a call", "steward"),
        _calling("by name", "owner", enabled=False),
        _trigger("sql", "owner"),
        _trigger("sql", "owner", sql="INSERT INTO audit.d SELECT 'orders_version'"),
    ],
    ids=["role held", "role held, in a call", "disabled", "runs another", "a text"],
)
async def test_a_command_is_saved_by_hand_as_before(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    by_hand,
    way,
    trigger,
):
    await _trusted(db, config_doors, _model(trigger))
    await getattr(by_hand, way)(functionName="w")
    saved = await _command(db)
    assert saved is not None and saved["function_name"] == "w"


async def test_a_trigger_whose_statement_is_refused_holds_up_no_command(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    by_hand,
):
    """It runs nothing: its every run is refused, as its storing is now."""
    await _trusted(db, config_doors, _model(_calling("in a call", "owner")))
    async with db.acquire() as conn:
        await conn.execute_core(update(scheduled_triggers).values(sql=f"SELECT {NAME}(now("))
    await by_hand.update(functionName="w")
    saved = await _command(db)
    assert saved is not None and saved["function_name"] == "w"


@pytest.mark.parametrize("call", CALLS)
async def test_what_says_nothing_of_the_run_asks_nobody(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    by_hand,
    call,
):
    # Stored by a load, and saved as the form reads it back.
    columns = [{"name": "version", "type": "text"}]
    await _trusted(db, config_doors, _model(_calling(call, "owner"), output_columns=columns))
    await by_hand.update(description="said better", visibleTo=["owner"])
    saved = await _command(db)
    assert saved is not None
    assert (saved["description"], saved["visible_to"]) == ("said better", ["owner"])


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("door", CONFIG_DOORS)
async def test_a_configuration_that_changes_it_asks_who_applies_it(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    door,
    call,
):
    text = _model(_calling(call, "owner"))
    await _trusted(db, config_doors, text)
    apply = getattr(config_doors, door)
    await apply(text)
    await apply(_model(_calling(call, "owner"), description="said better"))
    standing = config_doors.path.read_text()
    with pytest.raises(ApiError) as refused:
        await apply(_model(_calling(call, "owner"), function_name="w"))
    assert (refused.value.status_code, refused.value.code) == (403, "auth.role_not_assigned")
    saved = await _command(db)
    assert saved is not None and saved["function_name"] == "v"
    assert config_doors.path.read_text() == standing


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("door", CONFIG_DOORS)
async def test_a_configuration_asks_for_a_trigger_only_the_store_holds(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    door,
    call,
):
    await _trusted(db, config_doors, _model())
    async with db.acquire() as conn:
        await trigger_repo.create(conn, ScheduledTrigger(**_calling(call, "owner")))
    apply = getattr(config_doors, door)
    with pytest.raises(ApiError) as refused:
        await apply(_model(function_name="w"))
    assert refused.value.code == "auth.role_not_assigned"
    saved = await _command(db)
    assert saved is not None and saved["function_name"] == "v"
    assert config_doors.path.read_text() == _model()
    # One the same file disables runs nothing.
    await apply(_model(_calling(call, "owner", enabled=False), function_name="w"))


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("door", DOORS)
async def test_a_load_that_changes_it_asks_the_person_who_makes_it(
    moves,  # noqa: F811
    door,
    call,
):
    async def _brings(function_name: str) -> None:
        for store, runs in ((moves.prod, "v"), (moves.dev, function_name)):
            async with store.acquire() as conn:
                await conn.execute_core(delete(tracked_functions))
                row = {"name": NAME, "domain_id": "sales", "source_id": "pg", "function_name": runs}
                await conn.execute_core(insert(tracked_functions).values(**row))
        trigger = _calling(call, HELD_BY)
        await _hold(moves, trigger, copy.deepcopy(trigger))

    await _brings("v")
    await moves.through(door, NOT_HELD_BY)

    await _brings("w")
    before = await moves.model()
    with pytest.raises(ApiError) as refused:
        await moves.through(door, NOT_HELD_BY)
    assert (refused.value.status_code, refused.value.code) == (403, "auth.role_not_assigned")
    assert "trigger 'nightly'" in refused.value.detail and HELD_BY in refused.value.detail
    assert await moves.model() == before

    await moves.through(door, HELD_BY)
    landed = await _command(moves.prod)
    assert landed is not None and landed["function_name"] == "w"


# -- the commands that command calls -----------------------------------------------------------

OUTER, MIDDLE = "outer_version", "middle_version"


def _statement(name: str, sql: str, **over: Any) -> dict[str, Any]:
    return {
        "name": name,
        "domain_id": "sales",
        "source_id": "",
        "function_name": name,
        "returns": "",
        "kind": "query",
        "impl_kind": "statement",
        "arguments": [{"name": "subject", "type": "text"}],
        "visible_to": ["steward", "owner"],
        "binding": {"sql": sql},
        **over,
    }


def _reads(*names: str) -> str:
    """A statement command's SQL: the rows of each command of ``names``, given its argument."""
    calls = ", ".join(f"{name}({{{{subject}}}}) AS c{i}" for i, name in enumerate(names))
    return f"SELECT c0.* FROM {calls}"


#: The commands through which a trigger that calls ``OUTER`` calls ``NAME``.
CHAINS: dict[str, list[dict[str, Any]]] = {
    "one between": [_statement(OUTER, _reads(NAME))],
    "two between": [_statement(OUTER, _reads(MIDDLE)), _statement(MIDDLE, _reads(NAME))],
    "a cycle": [_statement(OUTER, _reads(MIDDLE)), _statement(MIDDLE, _reads(OUTER, NAME))],
    "an expression": [
        _statement(OUTER, f"SELECT {MIDDLE}({{{{subject}}}}) AS version"),
        _statement(MIDDLE, f"upper({NAME}({{subject}}))", impl_kind="sql_expression"),
    ],
}
#: Commands beside it that no run of a trigger that calls ``OUTER`` takes to ``NAME``.
APART: dict[str, list[dict[str, Any]]] = {
    "called by one no trigger runs": [
        _statement(OUTER, "SELECT {{subject}} AS version"),
        _statement(MIDDLE, _reads(NAME)),
    ],
    "named in a text": [_statement(OUTER, f"SELECT {{{{subject}}}} AS s, '{NAME}(1)' AS version")],
    "a column of its name": [_statement(OUTER, f"SELECT {{{{subject}}}} AS {NAME}")],
}


def _calling_outer(call: str, role: str, **over: Any) -> dict[str, Any]:
    trigger = _calling(call, role, **over)
    if "command" in trigger:
        return trigger | {"command": OUTER}
    return trigger | {"sql": trigger["sql"].replace(NAME, OUTER)}


def _with(others: list[dict[str, Any]], *triggers: dict[str, Any], **command: Any) -> str:
    """:func:`_model`, with the commands ``others`` beside ``NAME``."""
    config = yaml.safe_load(_model(*triggers, **command))
    return yaml.safe_dump({**config, "functions": [*config["functions"], *copy.deepcopy(others)]})


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("chain", CHAINS)
@pytest.mark.parametrize("way", ["update", "create"])
async def test_one_called_by_the_command_a_trigger_runs_asks_for_its_role_by_hand(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    by_hand,
    way,
    chain,
    call,
):
    await _trusted(db, config_doors, _with(CHAINS[chain], _calling_outer(call, "owner")))
    held = await _command(db)
    with pytest.raises(ApiError) as refused:
        await getattr(by_hand, way)(functionName="w")
    assert (refused.value.status_code, refused.value.code) == (403, "auth.role_not_assigned")
    assert "owner" in refused.value.detail
    assert await _command(db) == (held if way == "update" else None)


@pytest.mark.parametrize("chain", CHAINS)
@pytest.mark.parametrize("door", CONFIG_DOORS)
async def test_one_called_by_the_command_a_trigger_runs_asks_who_applies_a_configuration(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    door,
    chain,
):
    trigger = _calling_outer("by name", "owner")
    text = _with(CHAINS[chain], trigger)
    await _trusted(db, config_doors, text)
    apply = getattr(config_doors, door)
    await apply(text)
    await apply(_with(CHAINS[chain], trigger, description="said better"))
    standing = config_doors.path.read_text()
    with pytest.raises(ApiError) as refused:
        await apply(_with(CHAINS[chain], trigger, function_name="w"))
    assert (refused.value.status_code, refused.value.code) == (403, "auth.role_not_assigned")
    saved = await _command(db)
    assert saved is not None and saved["function_name"] == "v"
    assert config_doors.path.read_text() == standing


@pytest.mark.parametrize("chain", CHAINS)
@pytest.mark.parametrize("door", CONFIG_DOORS)
async def test_a_configuration_asks_through_commands_only_the_store_holds(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    door,
    chain,
):
    await _trusted(db, config_doors, _with(CHAINS[chain], _calling_outer("by name", "owner")))
    config_doors.path.write_text(_model())
    with pytest.raises(ApiError) as refused:
        await getattr(config_doors, door)(_model(function_name="w"))
    assert refused.value.code == "auth.role_not_assigned"
    saved = await _command(db)
    assert saved is not None and saved["function_name"] == "v"
    assert config_doors.path.read_text() == _model()


@pytest.mark.parametrize("chain", CHAINS)
@pytest.mark.parametrize("door", DOORS)
async def test_one_called_by_the_command_a_trigger_runs_asks_who_loads_it(
    moves,  # noqa: F811
    door,
    chain,
):
    await _bring(moves, CHAINS[chain], "v")
    await moves.through(door, NOT_HELD_BY)

    await _bring(moves, CHAINS[chain], "w")
    before = await moves.model()
    with pytest.raises(ApiError) as refused:
        await moves.through(door, NOT_HELD_BY)
    assert (refused.value.status_code, refused.value.code) == (403, "auth.role_not_assigned")
    assert "trigger 'nightly'" in refused.value.detail and HELD_BY in refused.value.detail
    assert await moves.model() == before

    await moves.through(door, HELD_BY)
    landed = await _command(moves.prod)
    assert landed is not None and landed["function_name"] == "w"


async def _bring(moves: Any, others: list[dict[str, Any]], runs: str) -> None:  # noqa: F811
    """prod and dev hold the trigger that calls ``OUTER`` and the commands ``others``; prod's
    ``NAME`` is the function v, dev's ``runs``."""
    for store, function_name in ((moves.prod, "v"), (moves.dev, runs)):
        named = {
            "name": NAME,
            "domain_id": "sales",
            "source_id": "pg",
            "function_name": function_name,
        }
        async with store.acquire() as conn:
            await conn.execute_core(delete(tracked_functions))
            for row in (named, *others):
                await conn.execute_core(insert(tracked_functions).values(**row))
    trigger = _calling_outer("by name", HELD_BY)
    await _hold(moves, trigger, copy.deepcopy(trigger))


@pytest.mark.parametrize("apart", APART)
async def test_one_no_trigger_reaches_asks_nobody_by_hand(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    by_hand,
    apart,
):
    await _trusted(db, config_doors, _with(APART[apart], _calling_outer("by name", "owner")))
    for way, function_name in (("update", "w"), ("create", "x")):
        await getattr(by_hand, way)(functionName=function_name)
        saved = await _command(db)
        assert saved is not None and saved["function_name"] == function_name


@pytest.mark.parametrize("apart", APART)
@pytest.mark.parametrize("door", CONFIG_DOORS)
async def test_one_no_trigger_reaches_asks_nobody_in_a_configuration(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    door,
    apart,
):
    trigger = _calling_outer("by name", "owner")
    await _trusted(db, config_doors, _with(APART[apart], trigger))
    await getattr(config_doors, door)(_with(APART[apart], trigger, function_name="w"))


@pytest.mark.parametrize("apart", APART)
@pytest.mark.parametrize("door", DOORS)
async def test_one_no_trigger_reaches_asks_nobody_in_a_load(moves, door, apart):  # noqa: F811
    await _bring(moves, APART[apart], "w")
    await moves.through(door, NOT_HELD_BY)
    landed = await _command(moves.prod)
    assert landed is not None and landed["function_name"] == "w"


@pytest.mark.parametrize(
    "trigger",
    [_calling_outer("by name", "steward"), _calling_outer("by name", "owner", enabled=False)],
    ids=["role held", "disabled"],
)
@pytest.mark.parametrize("chain", CHAINS)
async def test_one_called_by_the_command_a_trigger_runs_is_saved_as_before(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    by_hand,
    chain,
    trigger,
):
    await _trusted(db, config_doors, _with(CHAINS[chain], trigger))
    await by_hand.update(functionName="w")
    saved = await _command(db)
    assert saved is not None and saved["function_name"] == "w"


@pytest.mark.parametrize("chain", CHAINS)
async def test_what_says_nothing_of_the_run_of_one_called_asks_nobody(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    by_hand,
    chain,
):
    await _trusted(db, config_doors, _with(CHAINS[chain], _calling_outer("by name", "owner")))
    await by_hand.update(description="said better", visibleTo=["owner"])
    saved = await _command(db)
    assert saved is not None and saved["description"] == "said better"


@pytest.mark.parametrize("door", CONFIG_DOORS)
async def test_one_of_the_cycle_itself_asks_once_it_changes(config_doors, db, door):  # noqa: F811
    def _circle(sql: str) -> str:
        changed = _statement(NAME, sql)
        return _with(
            [_statement(OUTER, _reads(NAME))], _calling_outer("by name", "owner"), **changed
        )

    await _trusted(db, config_doors, _circle(_reads(OUTER)))
    apply = getattr(config_doors, door)
    await apply(_circle(_reads(OUTER)))
    with pytest.raises(ApiError) as refused:
        await apply(_circle(_reads(OUTER, NAME)))
    assert refused.value.code == "auth.role_not_assigned"
    saved = await _command(db)
    assert saved is not None and saved["binding"] == {"sql": _reads(OUTER)}


async def test_a_trigger_runs_only_what_someone_of_its_role_stored_through_another(
    config_doors,  # noqa: F811
    db,  # noqa: F811
    by_hand,
    monkeypatch,
):
    """The command it runs calls another, which runs as the trigger's role too."""
    import sqlglot

    from provisa.api.app import state
    from provisa.executor import function_dispatch
    from provisa.executor.result import QueryResult
    from provisa.pgwire import _pipeline
    from provisa.scheduler import trigger_runs

    outer = _statement(OUTER, f"SELECT * FROM {NAME}('orders')", arguments=[])
    trigger = _calling_outer("by name", "owner", args={})
    await _trusted(db, config_doors, _with([outer], trigger))
    try:
        await by_hand.update(functionName="w")
    except ApiError as refused:
        assert refused.code == "auth.role_not_assigned"

    ran: list[tuple[str, str | None]] = []

    async def _called(fn: dict, _args: dict, _state: Any, _payload: Any, session: Any) -> list:
        ran.append((fn["function_name"], session.role_id))
        return [{"version": "1"}]

    async def _govern(sql: str, role_id: str, **_kw: Any) -> Any:
        tree = sqlglot.parse_one(sql, read="postgres")
        assert await _pipeline._localize_inline_commands(tree, role_id, state)
        return types.SimpleNamespace(embedded=None)

    async def _execute(_plan: Any, _state: Any) -> Any:
        return QueryResult(rows=[], column_names=["version"])

    monkeypatch.setitem(function_dispatch._EXECUTORS, "source_procedure", _called)
    monkeypatch.setattr(_pipeline, "_govern_and_route", _govern)
    monkeypatch.setattr(_pipeline, "_execute_plan", _execute)
    async with db.acquire() as conn:
        commands = {n: await function_repo.get_function(conn, n) for n in (NAME, OUTER)}
    commands[OUTER] |= {"contract": {"broken": None}}  # type: ignore[operator]
    monkeypatch.setattr(state, "tracked_functions", commands, raising=False)
    [held] = await _held(db)
    await trigger_runs._run_command(held, {}, state)
    assert ran == [("v", "owner")]
