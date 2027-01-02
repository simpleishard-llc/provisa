# Copyright (c) 2026 Kenneth Stott
# Canary: b7c1f0a2-1c8e-4c55-9d0b-6b1f6a0c7e93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-205: a save of a command that calls a stored procedure writes nothing startup could not read
back, keeps the procedure's shape from the source's catalog alone, and reads that catalog only when
the routine it calls changes."""

# Requirements: REQ-205, REQ-870

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from provisa.api.admin import actions_router
from provisa.api.admin.introspect import DiscoveredRoutine, RoutineArg
from provisa.api.errors import ApiError
from provisa.core.config_loader import (
    apply_config,
    dry_run_config,
    parse_config_dict,
    seed_config,
)
from provisa.core.env_deploy import DeployError, deploy_tree
from provisa.core.env_project import COMMANDS_DIR, kind_path, project
from provisa.core.models import Function, ProvisaConfig, Source
from provisa.core.procedure import ProcedureParameter, procedure_binding
from provisa.core.repositories import function as function_repo
from provisa.core.store_config import store_model
from provisa.executor.function_dispatch import dispatch_function
from provisa.executor.pool import SourcePool
from provisa.executor.result import QueryResult
from provisa.otel_compat import MemoryUdfTraceSink
from provisa.transpiler.bind_style import QMARK
from tests.unit.test_mask_rules import plane  # noqa: F401 -- the fixture

_PARAMETERS = (
    ProcedureParameter("order_id", "in", "integer"),
    ProcedureParameter("total", "out", "numeric"),
)
_ARGUMENTS = [{"name": "order_id", "type": "Int"}]
_HOSTILE = {"procedure": [{"name": "order_id", "mode": "in", "type": "int); DROP TABLE x --"}]}


def _routine(name: str = "close_order") -> DiscoveredRoutine:
    return DiscoveredRoutine(
        schema_name="shop",
        routine_name=name,
        kind="mutation",
        returns_setof=False,
        arguments=[RoutineArg("order_id", "Int")],
        procedure=_PARAMETERS,
    )


@pytest.fixture
async def saved(plane, monkeypatch):  # noqa: F811
    """A procedure's command ``close_order`` and a function's ``read_order``, stored; the source's
    listing, which a test may make fail."""
    from provisa.api import app

    monkeypatch.setattr(app.state, "source_types", {"pg": "postgresql"}, raising=False)
    monkeypatch.setattr(app.state, "source_pools", MagicMock(), raising=False)
    monkeypatch.setattr(app, "_rebuild_schemas", AsyncMock())
    listing = AsyncMock(return_value=[_routine(), _routine("other")])
    monkeypatch.setattr("provisa.api.admin.introspect.native_routines", listing)
    given: dict[str, Any] = {
        "source_id": "pg",
        "schema_name": "shop",
        "returns": "",
        "domain_id": "sales",
        "arguments": _ARGUMENTS,
        "visible_to": ["clerk", "analyst"],
    }
    async with plane.acquire() as conn:
        await function_repo.upsert_function(
            conn,
            Function(
                name="close_order",
                function_name="close_order",
                binding=procedure_binding(_PARAMETERS),
                **given,
            ),
        )
        await function_repo.upsert_function(
            conn, Function(name="read_order", function_name="read_order", kind="query", **given)
        )
    return plane, listing


async def _stored(plane, name: str = "close_order") -> dict:  # noqa: F811
    async with plane.acquire() as conn:
        await store_model(conn)  # what startup and an export read
        found = await function_repo.get_function(conn, name)
    assert found is not None
    return found


def _body(name: str = "close_order", **over: Any) -> actions_router.FunctionInput:
    """The form's save: the command as it was read, with what the steward changed."""
    given = {
        "name": name,
        "sourceId": "pg",
        "schemaName": "shop",
        "functionName": name,
        "domainId": "sales",
        "arguments": _ARGUMENTS,
        "visibleTo": ["clerk"],
        "kind": "mutation",
        "binding": procedure_binding(_PARAMETERS),
    }
    return actions_router.FunctionInput(**{**given, **over})


async def _refused(call) -> ApiError:
    with pytest.raises(ApiError) as refused:
        await call
    assert refused.value.status_code == 422
    return refused.value


async def test_a_procedure_is_not_reclassified_as_a_query(saved):
    plane, _listing = saved  # noqa: F811
    for kind in ("query", "banana"):
        body = actions_router.KindInput(kind=kind)
        refused = await _refused(
            actions_router.reclassify_function(MagicMock(), "close_order", body)
        )
        assert refused.code == "actions.definition_refused"
        assert (await _stored(plane))["kind"] == "mutation"


async def test_an_edit_does_not_make_a_procedure_a_query(saved):
    plane, _listing = saved  # noqa: F811
    for over in ({}, {"functionName": "other"}):
        body = _body(kind="query", **over)
        refused = await _refused(actions_router.update_function(MagicMock(), "close_order", body))
        assert refused.code == "actions.definition_refused"
        assert (await _stored(plane))["kind"] == "mutation"


async def test_an_edit_of_a_kind_no_command_has_is_refused(saved):
    plane, _listing = saved  # noqa: F811
    body = _body("read_order", kind="banana", binding={})
    await _refused(actions_router.update_function(MagicMock(), "read_order", body))
    assert (await _stored(plane, "read_order"))["kind"] == "query"


@pytest.mark.parametrize("kind", ["query", "mutation"])
@pytest.mark.parametrize("name", ["close_order", "read_order"])
async def test_a_binding_the_caller_wrote_is_refused_before_anything_is_written(saved, name, kind):
    """For a procedure's command and a function's alike: the routine is the stored one, but the
    binding is not."""
    plane, listing = saved  # noqa: F811
    listing.return_value = []
    before = await _stored(plane, name)
    body = _body(name, binding=_HOSTILE, kind=kind)
    refused = await _refused(actions_router.update_function(MagicMock(), name, body))
    assert refused.code == "actions.procedure_not_listed"
    assert await _stored(plane, name) == before


async def test_a_binding_the_caller_wrote_is_replaced_by_the_catalogs(saved):
    plane, _listing = saved  # noqa: F811
    await actions_router.update_function(MagicMock(), "close_order", _body(binding=_HOSTILE))
    assert (await _stored(plane))["binding"] == procedure_binding(_PARAMETERS)


@pytest.mark.parametrize("sent", [{}, {"binding": {}}], ids=["as it was read", "no binding"])
async def test_a_grant_is_revoked_while_the_source_is_unreachable(saved, sent):
    plane, listing = saved  # noqa: F811
    listing.side_effect = ConnectionError("the source is unreachable")
    await actions_router.update_function(MagicMock(), "close_order", _body(**sent))
    stored = await _stored(plane)
    assert stored["visible_to"] == ["clerk"]
    assert stored["binding"] == procedure_binding(_PARAMETERS)
    await actions_router.update_function(
        MagicMock(), "read_order", _body("read_order", kind="query", binding={})
    )
    assert (await _stored(plane, "read_order"))["visible_to"] == ["clerk"]


@pytest.mark.parametrize(
    "change",
    [
        {"functionName": "other"},
        {"schemaName": "public"},
        {"arguments": []},
        {"binding": _HOSTILE},
    ],
)
async def test_an_edit_that_changes_the_routine_reads_the_source(saved, change):
    plane, listing = saved  # noqa: F811
    listing.side_effect = ConnectionError("the source is unreachable")
    before = await _stored(plane)
    with pytest.raises(ConnectionError):
        await actions_router.update_function(MagicMock(), "close_order", _body(**change))
    assert await _stored(plane) == before


async def test_an_unchanged_procedures_arguments_keep_their_types(saved):
    """Its argument's default is the steward's; its type is the catalog's."""
    plane, listing = saved  # noqa: F811
    listing.side_effect = ConnectionError("the source is unreachable")
    sent = [{"name": "order_id", "type": "String", "default": 7}]
    await actions_router.update_function(MagicMock(), "close_order", _body(arguments=sent))
    (argument,) = (await _stored(plane))["arguments"]
    assert (argument["type"], argument["default"]) == ("Int", 7)


async def test_a_command_declared_to_return_nothing_is_saved_as_one(saved):
    plane, _listing = saved  # noqa: F811
    await actions_router.update_function(MagicMock(), "close_order", _body(outputColumns=[]))
    assert (await _stored(plane))["output_columns"] == []


async def test_a_registration_startup_could_not_read_is_refused(saved):
    """A VOID command that names a return."""
    plane, _listing = saved  # noqa: F811
    body = _body("void_one", functionName="other", outputColumns=[], returnSchema={"type": "array"})
    await _refused(actions_router.create_function(MagicMock(), body))
    async with plane.acquire() as conn:
        assert await function_repo.get_function(conn, "void_one") is None


# -- a command a configuration brings ---------------------------------------------------------------

#: The organization the test's store is of.
ORG = "default"
_SP_EXECUTESQL = {
    "name": "run_any",
    "schema_name": "dbo",
    "function_name": "sp_executesql",
    "arguments": [{"name": "stmt", "type": "String"}],
    "binding": {"procedure": [{"name": "stmt", "mode": "in", "type": "nvarchar(max)"}]},
}
_NEW_ORDER = {
    "name": "new_order",
    "schema_name": "shop",
    "function_name": "close_order",
    "arguments": [{"name": "order_id", "type": "String"}],
    "binding": _HOSTILE,
}
#: The connection the stored source has; a configuration that gives another reaches another database.
_AS_STORED = {"id": "ms", "type": "sqlserver", "host": "h", "port": 1433, "database": "d"}


class _Called:
    """A connected driver that keeps the calls it is handed."""

    bind_style = QMARK

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def call_procedure(self, call: Any) -> QueryResult:
        self.calls.append(call.statement(QMARK).text)
        return QueryResult(rows=[], column_names=[])


@pytest.fixture
async def loading(plane, monkeypatch):  # noqa: F811
    """The store with a connected SQL Server source ``ms``; what its catalog lists, which a test
    may make fail; and its driver."""
    from provisa.api import app
    from provisa.core.repositories import source as source_repo

    pool, driver = SourcePool(), _Called()
    await pool.add_driver("ms", cast(Any, driver), "tsql", made_at=0)
    monkeypatch.setattr(app.state, "source_types", {"ms": "sqlserver"}, raising=False)
    monkeypatch.setattr(app.state, "source_pools", pool, raising=False)
    listing = AsyncMock(return_value=[_routine()])
    monkeypatch.setattr("provisa.api.admin.introspect.native_routines", listing)
    async with plane.acquire() as conn:
        await source_repo.upsert(conn, Source.model_validate(_AS_STORED))
    return plane, listing, driver


def _config(command: dict, **source: Any) -> ProvisaConfig:
    given = {"source_id": "ms", "returns": "", "domain_id": "sales", "visible_to": ["clerk"]}
    return parse_config_dict(
        {
            "sources": [{**_AS_STORED, **source}],
            "domains": [{"id": "sales"}],
            "tables": [],
            "roles": [],
            "functions": [{**given, **command}],
        }
    )


async def _applied(plane, command: dict, **source: Any) -> None:  # noqa: F811
    async with plane.acquire() as conn:
        await apply_config(_config(command, **source), conn)


async def _call(stored: dict, pool: SourcePool, **args: Any) -> None:
    state = SimpleNamespace(
        roles={"clerk": {"id": "clerk", "capabilities": []}},
        source_pools=pool,
        source_types={"ms": "sqlserver"},
        udf_trace_sink=MemoryUdfTraceSink(),
        minted_sessions=[],
    )
    await dispatch_function(stored, args, state, "clerk")


async def test_a_configuration_naming_a_system_routine_is_refused(loading):
    plane, _listing, _driver = loading  # noqa: F811
    with pytest.raises(ValueError, match="'run_any'.*dbo.sp_executesql"):
        await _applied(plane, _SP_EXECUTESQL)
    async with plane.acquire() as conn:
        assert await function_repo.get_function(conn, "run_any") is None
        with pytest.raises(ValueError, match="dbo.sp_executesql"):
            await dry_run_config(_config(_SP_EXECUTESQL), conn, None, AsyncMock())


async def test_the_databases_own_schema_is_refused_with_its_source_unread(loading):
    plane, listing, _driver = loading  # noqa: F811
    listing.side_effect = ConnectionError("the source is unreachable")
    with pytest.raises(ValueError, match="sys.sp_executesql is the database's own"):
        await _applied(plane, {**_SP_EXECUTESQL, "schema_name": "sys"})
    async with plane.acquire() as conn:
        with pytest.raises(ValueError, match="the database's own"):  # a first start
            await seed_config(_config({**_SP_EXECUTESQL, "schema_name": "sys"}), conn)


async def test_a_configurations_binding_is_replaced_by_the_catalogs(loading):
    plane, _listing, _driver = loading  # noqa: F811
    await _applied(plane, _NEW_ORDER)
    stored = await _stored(plane, "new_order")
    assert stored["binding"] == procedure_binding(_PARAMETERS)
    assert [(a["name"], a["type"]) for a in stored["arguments"]] == [("order_id", "Int")]


async def test_a_source_that_cannot_be_read_does_not_stop_the_load(loading):
    """Its command is kept, and refused until the catalog lists its procedure."""
    from provisa.api import app

    plane, listing, driver = loading  # noqa: F811
    listing.side_effect = ConnectionError("the source is unreachable")
    await _applied(plane, _SP_EXECUTESQL)
    await _applied(plane, _NEW_ORDER)
    unlisted, order = await _stored(plane, "run_any"), await _stored(plane, "new_order")
    pool = app.state.source_pools
    for stored, given in ((unlisted, {"stmt": "SELECT 1"}), (order, {"order_id": "7"})):
        with pytest.raises(ConnectionError):
            await _call(stored, pool, **given)
    listing.side_effect = None
    with pytest.raises(ApiError) as refused:
        await _call(unlisted, pool, stmt="SELECT 1")
    assert (refused.value.status_code, refused.value.code) == (422, "actions.procedure_not_listed")
    assert driver.calls == []
    await _call(order, pool, order_id="7")
    ((called),) = driver.calls
    assert "[shop].[close_order]" in called and "DROP" not in called


async def test_a_call_reads_the_catalog_once_for_a_connection(loading):
    from provisa.api import app

    plane, listing, driver = loading  # noqa: F811
    await _applied(plane, _NEW_ORDER)
    order = await _stored(plane, "new_order")
    listing.reset_mock()
    for _ in range(2):
        await _call(order, app.state.source_pools, order_id=7)
    assert (listing.await_count, len(driver.calls)) == (1, 2)


async def test_a_source_the_load_reconnects_is_not_judged_by_its_old_connection(loading):
    plane, listing, _driver = loading  # noqa: F811
    listing.return_value = []
    await _applied(plane, _NEW_ORDER, host="another")
    listing.assert_not_awaited()
    assert (await _stored(plane, "new_order"))["binding"] == _HOSTILE


async def test_a_first_start_keeps_the_command_its_call_refuses(loading):
    """A seed precedes its connections."""
    from provisa.api import app

    plane, listing, driver = loading  # noqa: F811
    async with plane.acquire() as conn:
        assert await seed_config(_config(_SP_EXECUTESQL), conn)
    listing.assert_not_awaited()
    with pytest.raises(ApiError) as refused:
        await _call(await _stored(plane, "run_any"), app.state.source_pools, stmt="SELECT 1")
    assert refused.value.code == "actions.procedure_not_listed"
    assert driver.calls == []


async def _deployed(plane, command: dict) -> None:  # noqa: F811
    """A deploy, a merge, a pull and an undo load a tree by one way (``env_deploy.land``)."""
    from provisa.api import app

    runtime = app.state.org_registry.get(ORG)
    assert runtime is not None and runtime.source_pools is app.state.source_pools
    async with plane.acquire() as conn:
        tree = await project(conn, plane.search_path)
    (declared,) = _config(command).functions
    body = declared.model_dump(
        include={"source_id", "schema_name", "function_name", "visible_to", "domain_id"}
        | {"kind", "impl_kind", "binding", "returns"}
    )
    body["arguments"] = [a.stored() for a in declared.arguments]
    path = kind_path(COMMANDS_DIR, command["name"])
    await deploy_tree(plane, ORG, None, {**tree, path: body}, ref="test")


@pytest.mark.parametrize("load", [_applied, _deployed])
async def test_a_default_the_catalogs_type_does_not_take_is_refused(loading, load):
    plane, _listing, _driver = loading  # noqa: F811
    given = [{"name": "order_id", "type": "String", "default": "x"}]
    with pytest.raises((ValueError, DeployError), match="(?s)'new_order'.*order_id"):
        await load(plane, {**_NEW_ORDER, "arguments": given})
    async with plane.acquire() as conn:
        assert await function_repo.get_function(conn, "new_order") is None


async def test_a_tree_takes_the_catalogs_binding(loading):
    plane, _listing, _driver = loading  # noqa: F811
    await _deployed(plane, _NEW_ORDER)
    stored = await _stored(plane, "new_order")
    assert stored["binding"] == procedure_binding(_PARAMETERS)
    assert [(a["name"], a["type"]) for a in stored["arguments"]] == [("order_id", "Int")]


@pytest.mark.parametrize("reachable", [True, False])
async def test_a_tree_loaded_into_an_environment_is_held_to_the_catalog(loading, reachable):
    plane, listing, _driver = loading  # noqa: F811
    if reachable:
        with pytest.raises(DeployError, match="dbo.sp_executesql"):
            await _deployed(plane, _SP_EXECUTESQL)
    else:
        listing.side_effect = ConnectionError("the source is unreachable")
        await _deployed(plane, _SP_EXECUTESQL)
    async with plane.acquire() as conn:
        assert (await function_repo.get_function(conn, "run_any") is None) is reachable
