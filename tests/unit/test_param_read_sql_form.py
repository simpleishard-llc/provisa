# Copyright (c) 2026 Kenneth Stott
# Canary: 2b7e4d19-6c5a-4f03-8d1e-9a3f0c6b5e82
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A read with its table on has no SQL function form (REQ-1986, ONE FIELD).

Its one SQL form is its parameterized table, each argument bound by equality. ``fn(...)`` in a
statement is refused by name, pointing at the table, and never rewritten; pg_proc and
information_schema list no function for it; the SQL command listing leaves it out. Called on its
own (REST, MCP), it is read as ``SELECT * FROM <table> WHERE <parameter> = $n``. A read returning
a base type (BASE OBJECTS) keeps its own form.
"""

# Requirements: REQ-1986

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import sqlglot

from provisa.compiler.operation_function import OperationFunctionRefused, expand
from tests.unit.test_operation_functions import _GET_PET, _state
from provisa.pgwire.client_statement import ClientStatement

_TABLE_READ = {**_GET_PET, "exposed_as_table": True}
_BASE_READ = {**_GET_PET, "exposed_as_table": False}


def _expanded(sql: str, command: dict, role: str = "analyst") -> tuple[bool, str]:
    tree = sqlglot.parse_one(sql, read="postgres")
    changed = expand(tree, sql, role, _state({"get_pet": command}))
    return changed, tree.sql(dialect="postgres")


# --- a call in SQL is refused by name, pointing at the table ------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id FROM get_pet(5)",
        "SELECT g.id FROM pets.pet_list AS l, get_pet(l.id) AS g",
        "SELECT get_pet(5)",
    ],
)
def test_a_call_of_a_read_with_its_table_on_is_refused_pointing_at_the_table(sql):
    with pytest.raises(OperationFunctionRefused) as refused:
        _expanded(sql, _TABLE_READ)
    said = str(refused.value)
    assert "'get_pet' is no SQL function" in said
    assert 'SELECT * FROM pets.pet_by_id WHERE "_nf_petId" = <petId> AND "_nf_lang" = <lang>' in (
        said
    )


def test_a_role_that_may_not_call_it_reads_it_as_a_name_never_registered():
    changed, sql = _expanded("SELECT id FROM get_pet(5)", _TABLE_READ, role="visitor")
    assert changed is False
    assert "pet_by_id" not in sql


def test_a_base_object_read_keeps_its_function_form():
    changed, sql = _expanded("SELECT id FROM get_pet(5)", _BASE_READ)
    assert changed is True
    assert '"pets"."pet_by_id" AS _op WHERE "_op"."_nf_petId" = 5' in sql


# --- not listed as a SQL function -----------------------------------------------------------------


def test_the_sql_command_listing_leaves_it_out_and_other_languages_keep_it():
    from provisa.api.data.action_exec import list_visible_commands, usable_commands

    state = _state({"get_pet": _TABLE_READ})
    assert "get_pet" not in usable_commands(state, "analyst")
    assert [c["name"] for c in list_visible_commands(state, "analyst", "sql")] == []
    assert "get_pet" in usable_commands(state, "analyst", language="cypher")
    assert [c["name"] for c in list_visible_commands(state, "analyst", "mcp")] == ["get_pet"]


def test_the_sql_command_listing_keeps_a_base_object_read():
    from provisa.api.data.action_exec import list_visible_commands, usable_commands

    state = _state({"get_pet": _BASE_READ})
    assert "get_pet" in usable_commands(state, "analyst")
    assert [c["name"] for c in list_visible_commands(state, "analyst", "sql")] == ["get_pet"]


def test_a_standalone_pgwire_call_is_not_taken_as_a_command():
    """Not a command in SQL, so the pipeline sees the call and refuses it by name."""
    from provisa.pgwire.function_call import detect_sql_function_call

    state = _state({"get_pet": _TABLE_READ})
    assert (
        detect_sql_function_call(ClientStatement("SELECT * FROM get_pet(5)"), state, "analyst")
        is None
    )
    base = _state({"get_pet": _BASE_READ})
    assert detect_sql_function_call(
        ClientStatement("SELECT * FROM get_pet(5)"), base, "analyst"
    ) == (
        "get_pet",
        [5],
    )


def _session_catalog(command: dict):
    from provisa.pgwire.catalog_populate import _build_catalog_db

    state = MagicMock()
    state.multitenancy = False
    ctx = MagicMock()
    ctx.tables = {}
    state.contexts = {"analyst": ctx}
    state.schema_build_cache = {"column_types": {}}
    state.tracked_functions = {"get_pet": command}
    return _build_catalog_db("analyst", state)


def test_the_session_catalog_lists_no_function_for_it():
    db = _session_catalog(_TABLE_READ)
    assert db.execute("SELECT proname FROM _pg_proc WHERE proname = 'get_pet'").fetchall() == []
    assert db.execute("SELECT 1 FROM _is_routines WHERE routine_name = 'get_pet'").fetchall() == []
    assert db.execute("SELECT 1 FROM _is_parameters").fetchall() == []


def test_the_session_catalog_lists_a_base_object_read_as_a_function():
    db = _session_catalog(_BASE_READ)
    assert db.execute("SELECT proname FROM _pg_proc WHERE proname = 'get_pet'").fetchall() == [
        ("get_pet",)
    ]


def test_the_control_plane_catalog_views_list_no_function_for_it():
    from provisa.api._pg_catalog_views import _is_parameters, _is_routines, _pg_proc

    exclusion = (
        "WHERE NOT ((f.impl_kind = 'source_operation' AND f.kind = 'query' AND "
        "COALESCE(f.returns, '') <> '') AND COALESCE(f.exposed_as_table, FALSE))"
    )
    for view in (_pg_proc(), _is_routines(), _is_parameters()):
        assert exclusion in view


# --- called on its own: read as its table -------------------------------------------------------


def test_a_call_on_its_own_reads_its_table_with_each_argument_bound_by_equality():
    from provisa.executor.operation_call import statement

    assert statement(_TABLE_READ, ["petId", "lang"], _state({}), "analyst") == (
        'SELECT * FROM "pets"."pet_by_id" AS _op '
        'WHERE "_op"."_nf_petId" = $1 AND "_op"."_nf_lang" = $2'
    )


def test_a_base_object_read_on_its_own_is_still_read_as_sql_calls_it():
    from provisa.executor.operation_call import statement

    assert statement(_BASE_READ, ["petId"], None, "analyst") == (
        'SELECT * FROM GET_PET("petId" => $1)'
    )


class _Captured(Exception):
    """What the optimization stage was handed: the test ends there."""


@pytest.mark.asyncio
async def test_run_reads_the_table_through_the_pipeline_with_the_arguments_bound(monkeypatch):
    import provisa.api.app as app_mod
    from provisa.executor import operation_call
    from provisa.pgwire import _pipeline

    state = _state({"get_pet": _TABLE_READ})
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    captured: dict = {}

    async def _route(exec_sql, governed_sql, gov_ctx, ctx, state, **kwargs):
        captured.update(exec_sql=exec_sql, nf_args=kwargs.get("nf_args"))
        raise _Captured

    with patch.object(_pipeline, "_optimize_and_route", new=AsyncMock(side_effect=_route)):
        with pytest.raises(_Captured):
            await operation_call.run(_TABLE_READ, {"petId": 9, "lang": None}, state, "analyst")
    assert captured["nf_args"] == {"petId": 9}
    assert "_nf_" not in captured["exec_sql"]
