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

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from provisa.api.admin import actions_router
from provisa.api.admin.introspect import DiscoveredRoutine, RoutineArg
from provisa.api.errors import ApiError
from provisa.core.models import Function
from provisa.core.procedure import ProcedureParameter, procedure_binding
from provisa.core.repositories import function as function_repo
from provisa.core.store_config import store_model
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
