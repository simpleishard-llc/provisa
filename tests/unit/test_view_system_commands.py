# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7e4d12-6c3a-4f8e-a915-2e8d6c4b7a50
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2447: views created, changed and removed through the system commands provisa.create_view,
provisa.update_view and provisa.remove_view, called as CALL on SQL and Cypher and as a tool on MCP.

Each hands the admin mutation the Views page's save sends (registerTable, updateTable,
deleteTable) the same input on every surface, as the caller; asks create_view first; and answers
a refusal of the build by name. The admin mutations are recorded here instead of run:
tests/integration/test_view_system_commands_e2e.py runs them and reads the view back.
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest
import strawberry

from provisa.api.errors import ApiError
from provisa.pgwire.client_statement import ClientStatement

_COMMANDS = ("provisa.create_view", "provisa.update_view", "provisa.remove_view")

#: The standard developer's own rights (core/standard_roles.yaml).
_DEVELOPER = ["catalog_read", "create_view", "create_relationship", "environment_owned_management"]

_SQL = "SELECT name FROM pets WHERE species = 'dog'"


@pytest.fixture
def views(monkeypatch):
    """A state granting the view commands to ``builder`` (developer's rights) and ``no_right``
    (no right), the caller ``ada`` bound in org ``acme``; each admin mutation records what it was
    handed and answers ``answer``."""
    from provisa.api import table_commands
    from provisa.api.admin.schema_mutation import Mutation
    from provisa.core.builtin_commands import declared

    functions = {}
    for fn in declared():
        if fn["name"] in _COMMANDS:
            fn["visible_to"] = ["builder", "no_right"]
            functions[fn["name"]] = fn
    meta = {"domain_access": ["meta"]}
    roles = {
        "builder": {"id": "builder", "capabilities": list(_DEVELOPER), **meta},
        "no_right": {"id": "no_right", "capabilities": ["catalog_read"], **meta},
        "outsider": {
            "id": "outsider",
            "capabilities": ["command_execution", "create_view"],
            **meta,
        },
    }
    state = SimpleNamespace(
        tracked_functions=functions,
        tracked_webhooks={},
        undefined_commands={},
        ruled_columns={},
        meta_roles={},
        role_chains={},
        rls_contexts={},
        model_stamp="stamp",
        admin_db=None,
        roles=roles,
        contexts={r: SimpleNamespace(tables={}) for r in roles},
        org_registry={},
    )
    monkeypatch.setattr("provisa.api.app.state", state)
    monkeypatch.setattr("provisa.audit.pipeline.enqueue_audit", lambda *a, **k: None)

    made: list[tuple] = []
    answer = {
        "result": SimpleNamespace(success=True, message="done", code="schema.done", params=None)
    }

    def caller(info) -> tuple:
        request = info.context["request"]
        return (request.state.identity.user_id, request.state.role, request.state.active_org_id)

    async def register_table(_self, info, input):
        made.append(("register", caller(info), input))
        return answer["result"]

    async def update_table(_self, info, input):
        made.append(("update", caller(info), input))
        return answer["result"]

    async def delete_table(_self, info, id):
        made.append(("delete", caller(info), id))
        return answer["result"]

    monkeypatch.setattr(Mutation, "register_table", register_table)
    monkeypatch.setattr(Mutation, "update_table", update_table)
    monkeypatch.setattr(Mutation, "delete_table", delete_table)

    stored: dict[tuple[str, str, str], tuple[int, object]] = {}

    async def _stored(_request, source_id, schema_name, table_name):
        held = stored.get((source_id, schema_name, table_name))
        return None if held is None else (held[0], copy.deepcopy(held[1]))

    monkeypatch.setattr(table_commands, "_stored", _stored)

    from provisa.audit.context import audit_identity_scope
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org("acme")
    with audit_identity_scope("ada", "mcp"):
        yield SimpleNamespace(state=state, made=made, answer=answer, stored=stored)
    reset_current_org(token)


def _quoted(value: str | None, quote: str) -> str:
    """``value`` as a string literal: SQL doubles a quote inside one, Cypher escapes it."""
    return "null" if value is None else "'" + value.replace("'", quote) + "'"


def _call(command: str, *args: str | None, quote: str = "''") -> str:
    return f"CALL provisa.{command}({', '.join(_quoted(a, quote) for a in args)})"


def _cypher_call(command: str, *args: str | None) -> str:
    return _call(command, *args, quote="\\'")


async def _sql(statement: str, role: str, state) -> list[dict] | None:
    from provisa.pgwire.function_call import maybe_invoke_registered_function

    result = await maybe_invoke_registered_function(ClientStatement(statement), role, state)
    if result is None:
        return None
    return [dict(zip(result.column_names, row)) for row in result.rows]


async def _cypher(statement: str, role: str, state) -> list[dict]:
    from provisa.api.data.action_exec import run_cypher_call
    from provisa.cypher.command_call import parse_command_call

    call = parse_command_call(statement, {})
    assert call is not None, statement
    _cols, rows = await run_cypher_call(call, state, role)
    return rows


async def _mcp(command: str, role: str, state, arguments: dict) -> list[dict]:
    from provisa.api.mcp import command_tools

    given = {k: v for k, v in arguments.items() if v is not None}
    return (await command_tools.call(state, role, f"provisa_{command}", given))["rows"]


_ARGS = {
    "create_view": ("name", "domain", "sql", "description", "columns"),
    "update_view": ("name", "domain", "sql", "description", "columns"),
    "remove_view": ("name",),
}


async def _on_every_surface(command: str, role: str, state, *args: str | None) -> list:
    """The command called on SQL, Cypher and MCP, each answer (or refusal) in that order."""
    arguments = dict(zip(_ARGS[command], args))
    answers = []
    for run in (
        lambda: _sql(_call(command, *args), role, state),
        lambda: _cypher(_cypher_call(command, *args), role, state),
        lambda: _mcp(command, role, state, arguments),
    ):
        try:
            answers.append(await run())
        except Exception as exc:  # noqa: BLE001 -- each surface's refusal is compared below
            answers.append(exc)
    return answers


_ADA = ("ada", "builder", "acme")
_ADDRESS = ("__derived__", "views", "shortlist")


def _row(status: str, domain: str = "pet_store") -> dict:
    return {
        "name": "shortlist",
        "domain": domain,
        "status": status,
        "message": "done",
        "code": "schema.done",
    }


def _page_input(**over):
    """The TableInput the Views page's save sends for the view shortlist (SqlPage
    handleSaveView): source __derived__, schema views, table and alias the view's name."""
    from provisa.api.admin.types import TableInput

    given = {
        "source_id": "__derived__",
        "domain_id": "pet_store",
        "schema_name": "views",
        "table_name": "shortlist",
        "alias": "shortlist",
        "view_sql": _SQL,
        "columns": [],
        **over,
    }
    return TableInput(**given)


class TestCreate:
    async def test_every_surface_hands_register_table_the_views_page_input(self, views):
        answers = await _on_every_surface(
            "create_view", "builder", views.state, "shortlist", "pet_store", _SQL
        )
        assert answers == [[_row("created")]] * 3
        assert views.made == [("register", _ADA, _page_input())] * 3

    async def test_description_and_columns_are_the_pages_own_fields(self, views):
        from provisa.api.admin.types import ColumnInput

        await _sql(
            _call(
                "create_view",
                "shortlist",
                "pet_store",
                _SQL,
                "Dogs shortlisted",
                json.dumps([{"name": "name", "visibleTo": ["analyst"]}]),
            ),
            "builder",
            views.state,
        )
        [(_, _, given)] = views.made
        assert given == _page_input(
            description="Dogs shortlisted",
            columns=[ColumnInput(name="name", visible_to=["analyst"])],
        )

    async def test_no_materialized_view_is_asked_for(self, views):
        await _sql(_call("create_view", "shortlist", "pet_store", _SQL), "builder", views.state)
        [(_, _, given)] = views.made
        # left out, as the page leaves it out: the save registers the view unmaterialized
        assert given.materialize is strawberry.UNSET

    @pytest.mark.parametrize(
        ("columns", "code"),
        [
            ("[{nope", "commands.table_argument_not_json"),
            ('{"name": "id"}', "commands.table_argument_not_list"),
            ('[{"name": "id"}]', "commands.table_settings_refused"),
        ],
    )
    async def test_columns_are_refused_by_name_before_the_mutation(self, views, columns, code):
        with pytest.raises(ApiError) as refused:
            await _cypher(
                _cypher_call("create_view", "shortlist", "pet_store", _SQL, None, columns),
                "builder",
                views.state,
            )
        assert refused.value.code == code
        assert views.made == []

    async def test_a_view_the_page_refuses_is_refused_by_name_on_every_surface(self, views):
        refusal = "view 'shortlist': its definition writes (DELETE), and a view only reads"
        views.answer["result"] = SimpleNamespace(
            success=False, message=refusal, code=None, params=None
        )
        answers = await _on_every_surface(
            "create_view", "builder", views.state, "shortlist", "pet_store", "DELETE FROM pets"
        )
        for refused in answers:
            assert isinstance(refused, ApiError), refused
            assert refused.status_code == 409
            assert refused.code == "commands.view_change_refused"
            assert refused.detail == refusal
            assert refused.params["view"] == "shortlist"

    async def test_a_view_the_page_queues_answers_queued(self, views):
        views.answer["result"] = SimpleNamespace(
            success=True,
            message="request queued",
            code="schema.creation_request_queued",
            params=None,
        )
        [row] = await _sql(
            _call("create_view", "shortlist", "pet_store", _SQL), "builder", views.state
        )
        assert row["status"] == "queued"


class TestUpdateAndRemove:
    async def test_update_changes_only_what_the_call_names(self, views):
        views.stored[_ADDRESS] = (7, _page_input(description="Dogs"))
        new_sql = "SELECT name FROM pets WHERE species = 'cat'"
        answers = await _on_every_surface(
            "update_view", "builder", views.state, "shortlist", None, new_sql
        )
        assert answers == [[_row("updated")]] * 3
        assert (
            views.made == [("update", _ADA, _page_input(description="Dogs", view_sql=new_sql))] * 3
        )

    async def test_update_moves_the_view_to_the_domain_named(self, views):
        views.stored[_ADDRESS] = (7, _page_input())
        [row] = await _sql(_call("update_view", "shortlist", "kennel"), "builder", views.state)
        assert row == _row("updated", "kennel")
        [(_, _, given)] = views.made
        assert given == _page_input(domain_id="kennel")

    async def test_remove_hands_delete_table_the_views_id(self, views):
        views.stored[_ADDRESS] = (7, _page_input())
        answers = await _on_every_surface("remove_view", "builder", views.state, "shortlist")
        assert answers == [[_row("removed")]] * 3
        assert views.made == [("delete", _ADA, 7)] * 3

    @pytest.mark.parametrize("command", ["update_view", "remove_view"])
    async def test_a_view_that_is_not_there_is_refused_by_name(self, views, command):
        with pytest.raises(ApiError) as refused:
            await _cypher(_cypher_call(command, "ghost"), "builder", views.state)
        assert refused.value.status_code == 404
        assert refused.value.code == "schema.view_not_found"
        assert views.made == []


_EVERY_CALL = [
    ("create_view", ("shortlist", "pet_store", _SQL)),
    ("update_view", ("shortlist", None, _SQL)),
    ("remove_view", ("shortlist",)),
]


class TestAdmission:
    @pytest.mark.parametrize(("command", "args"), _EVERY_CALL)
    async def test_a_role_not_granted_the_command_is_refused_and_nothing_changes(
        self, views, command, args
    ):
        from provisa.api.mcp.command_tools import UnknownTool

        views.stored[_ADDRESS] = (7, _page_input())
        in_sql, in_cypher, in_mcp = await _on_every_surface(command, "outsider", views.state, *args)
        assert in_sql is None
        assert isinstance(in_cypher, ApiError) and "Unknown command" in in_cypher.detail
        assert isinstance(in_mcp, UnknownTool)
        assert views.made == []

    @pytest.mark.parametrize(("command", "args"), _EVERY_CALL)
    async def test_granted_without_create_view_it_is_refused_and_nothing_changes(
        self, views, command, args
    ):
        views.stored[_ADDRESS] = (7, _page_input())
        for refused in await _on_every_surface(command, "no_right", views.state, *args):
            assert isinstance(refused, ApiError), refused
            assert refused.status_code == 403
            assert refused.detail == "Missing capability: 'create_view'"
        assert views.made == []

    def test_each_is_granted_as_create_view_is_and_offered_on_every_protocol(self):
        from importlib import resources

        import yaml

        from provisa.core.builtin_commands import declared
        from provisa.core.command_bindings import binding_name

        standard = yaml.safe_load(
            resources.files("provisa.core").joinpath("standard_roles.yaml").read_text()
        )
        holders = sorted(r for r, d in standard.items() if "create_view" in d["capabilities"])
        shipped = {f["name"]: f for f in declared()}
        for name in _COMMANDS:
            fn = shipped[name]
            assert fn["visible_to"] == holders == ["developer", "sandbox"]
            assert fn["system"] and fn["impl_kind"] == "builtin" and fn["domain_id"] == "meta"
            assert fn["kind"] == "mutation" and not fn["caller_scoped"]
            short = name.removeprefix("provisa.")
            assert binding_name(fn, "sql") == binding_name(fn, "cypher") == name
            assert binding_name(fn, "graphql") == binding_name(fn, "mcp") == f"provisa_{short}"

    def test_each_names_a_builtin_provisa_ships(self):
        from provisa.core.builtin_commands import check

        for name in _COMMANDS:
            check(name, {"callable": name})
