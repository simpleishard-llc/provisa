# Copyright (c) 2026 Kenneth Stott
# Canary: d80fa6aa-a22a-4643-a021-971ef43463f1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1008 (amended 2026-12-02): tables registered, changed and removed through the system
commands provisa.register_table, provisa.update_table and provisa.remove_table, called as CALL on
SQL and Cypher and as a tool on MCP.

Each hands the admin mutation the Register Table form sends (registerTable, updateTable,
deleteTable) the same input on every surface, as the caller; asks table_registration first; and
answers a refusal of the build by name. The admin mutations are recorded here instead of run:
tests/integration/test_table_system_commands_e2e.py runs them.
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from provisa.api.errors import ApiError
from provisa.pgwire.client_statement import ClientStatement

_COMMANDS = ("provisa.register_table", "provisa.update_table", "provisa.remove_table")

#: The standard source_admin's own rights (core/standard_roles.yaml).
_SOURCE_ADMIN = ["catalog_read", "source_registration", "table_registration", "lineage_report"]


@pytest.fixture
def tables(monkeypatch):
    """A state granting the table commands to ``loader`` (source_admin's rights) and
    ``no_right`` (no right), the caller ``ada`` bound in org ``acme``; each admin mutation records
    what it was handed and answers ``answer``."""
    from provisa.api import table_commands
    from provisa.api.admin.schema_mutation import Mutation
    from provisa.core.builtin_commands import declared

    functions = {}
    for fn in declared():
        if fn["name"] in _COMMANDS:
            fn["visible_to"] = ["loader", "no_right"]
            functions[fn["name"]] = fn
    meta = {"domain_access": ["meta"]}
    roles = {
        "loader": {"id": "loader", "capabilities": list(_SOURCE_ADMIN), **meta},
        "no_right": {"id": "no_right", "capabilities": ["catalog_read"], **meta},
        "outsider": {
            "id": "outsider",
            "capabilities": ["command_execution", "table_registration"],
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
        # AppState.org_registry: no org model built, so client_text renames nothing.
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
        # each call is handed its own copy, as each read of the store is
        return None if held is None else (held[0], copy.deepcopy(held[1]))

    monkeypatch.setattr(table_commands, "_stored", _stored)

    from provisa.audit.context import audit_identity_scope
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org("acme")
    with audit_identity_scope("ada", "mcp"):
        yield SimpleNamespace(state=state, made=made, answer=answer, stored=stored)
    reset_current_org(token)


def _quoted(value: str | None) -> str:
    return "null" if value is None else "'" + value.replace("'", "''") + "'"


def _call(command: str, *args: str | None) -> str:
    return f"CALL provisa.{command}({', '.join(_quoted(a) for a in args)})"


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


#: The argument names of each command, in order.
_ARGS = {
    "register_table": (
        "source_id",
        "schema_name",
        "table_name",
        "domain_id",
        "columns",
        "settings",
    ),
    "update_table": ("source_id", "schema_name", "table_name", "domain_id", "columns", "settings"),
    "remove_table": ("source_id", "schema_name", "table_name"),
}


async def _on_every_surface(command: str, role: str, state, *args: str | None) -> list:
    """The command called on SQL, Cypher and MCP, each answer (or refusal) in that order."""
    statement = _call(command, *args)
    arguments = dict(zip(_ARGS[command], args))
    answers = []
    for run in (
        lambda: _sql(statement, role, state),
        lambda: _cypher(statement, role, state),
        lambda: _mcp(command, role, state, arguments),
    ):
        try:
            answers.append(await run())
        except Exception as exc:  # noqa: BLE001 -- each surface's refusal is compared below
            answers.append(exc)
    return answers


_ADA = ("ada", "loader", "acme")

_COLUMNS = [
    {"name": "id", "visibleTo": ["analyst", "loader"], "description": "Bird id"},
    {"name": "name", "visibleTo": ["loader"], "alias": "bird_name"},
]


def _row(status: str) -> dict:
    return {
        "source_id": "birds",
        "schema_name": "main",
        "table_name": "birds",
        "status": status,
        "message": "done",
        "code": "schema.done",
    }


def _form_input(**over):
    """The TableInput the Register Table form sends for the birds table."""
    from provisa.api.admin.types import ColumnInput, TableInput

    given = {
        "source_id": "birds",
        "domain_id": "sales",
        "schema_name": "main",
        "table_name": "birds",
        "columns": [
            ColumnInput(name="id", visible_to=["analyst", "loader"], description="Bird id"),
            ColumnInput(name="name", visible_to=["loader"], alias="bird_name"),
        ],
        **over,
    }
    return TableInput(**given)


class TestRegister:
    async def test_every_surface_hands_register_table_the_same_input_as_the_caller(self, tables):
        answers = await _on_every_surface(
            "register_table",
            "loader",
            tables.state,
            "birds",
            "main",
            "birds",
            "sales",
            json.dumps(_COLUMNS),
            None,
        )
        assert answers == [[_row("registered")]] * 3
        assert tables.made == [("register", _ADA, _form_input())] * 3

    async def test_settings_are_the_admin_inputs_other_fields_by_their_graphql_names(self, tables):
        from provisa.api.admin.types import RootFieldsInput

        settings = {
            "alias": "aviary",
            "description": "Birds seen",
            "cacheTtl": 300,
            "rowMaterialize": False,
            "watermarkColumn": "id",
            "rootFields": {"selectByPk": "aviaryByPk"},
            "uniqueConstraints": [{"name": "uq_name", "columns": ["name"]}],
        }
        await _sql(
            _call(
                "register_table",
                "birds",
                "main",
                "birds",
                "sales",
                json.dumps(_COLUMNS),
                json.dumps(settings),
            ),
            "loader",
            tables.state,
        )
        [(_, _, given)] = tables.made
        from provisa.api.admin.types import UniqueConstraintInput

        assert given == _form_input(
            alias="aviary",
            description="Birds seen",
            cache_ttl=300,
            row_materialize=False,
            watermark_column="id",
            root_fields=RootFieldsInput(select_by_pk="aviaryByPk"),
            unique_constraints=[UniqueConstraintInput(name="uq_name", columns=["name"])],
        )

    @pytest.mark.parametrize(
        ("columns", "settings", "code", "named"),
        [
            (_COLUMNS, {"sourceId": "x"}, "commands.table_not_a_setting", "sourceId"),
            (_COLUMNS, {"columns": []}, "commands.table_not_a_setting", "columns"),
            (_COLUMNS, {"domainId": "x"}, "commands.table_not_a_setting", "domainId"),
            (_COLUMNS, {"cacheTTL": 5}, "commands.table_settings_refused", "cacheTTL"),
            (_COLUMNS, {"cacheTtl": "soon"}, "commands.table_settings_refused", "cacheTtl"),
            ([{"name": "id"}], None, "commands.table_settings_refused", "visibleTo"),
            ([{"name": "id", "visibleTo": [], "colour": 1}], None, None, "colour"),
            ({"name": "id"}, None, "commands.table_argument_not_list", "columns"),
            (_COLUMNS, [1], "commands.table_argument_not_object", "settings"),
        ],
    )
    async def test_arguments_are_refused_by_name_before_the_mutation(
        self, tables, columns, settings, code, named
    ):
        with pytest.raises(ApiError) as refused:
            await _cypher(
                _call(
                    "register_table",
                    "birds",
                    "main",
                    "birds",
                    "sales",
                    json.dumps(columns),
                    None if settings is None else json.dumps(settings),
                ),
                "loader",
                tables.state,
            )
        assert refused.value.code == (code or "commands.table_settings_refused")
        assert named in refused.value.detail
        assert tables.made == []

    async def test_text_that_is_not_json_is_refused_by_name(self, tables):
        with pytest.raises(ApiError) as refused:
            await _cypher(
                _call("register_table", "birds", "main", "birds", "sales", "[{nope"),
                "loader",
                tables.state,
            )
        assert refused.value.code == "commands.table_argument_not_json"
        assert refused.value.params["argument"] == "columns"
        assert tables.made == []

    async def test_a_table_the_build_refuses_is_refused_by_name_on_every_surface(self, tables):
        clash = (
            "Name 'birds' is already used in domain 'sales' from other.main — effective name "
            "(alias or table_name) must be unique."
        )
        tables.answer["result"] = SimpleNamespace(
            success=False, message=clash, code=None, params=None
        )
        answers = await _on_every_surface(
            "register_table",
            "loader",
            tables.state,
            "birds",
            "main",
            "birds",
            "sales",
            json.dumps(_COLUMNS),
        )
        for refused in answers:
            assert isinstance(refused, ApiError), refused
            assert refused.status_code == 409
            assert refused.code == "commands.table_change_refused"
            assert refused.detail == clash
            assert refused.params["table"] == "birds.main.birds"


class TestUpdateAndRemove:
    async def test_update_changes_only_what_the_call_names(self, tables):
        tables.stored[("birds", "main", "birds")] = (
            7,
            _form_input(description="Birds", cache_ttl=60),
        )
        answers = await _on_every_surface(
            "update_table",
            "loader",
            tables.state,
            "birds",
            "main",
            "birds",
            None,
            json.dumps([{"name": "name", "description": "What it is called"}]),
            json.dumps({"description": "Owls", "rowMaterialize": True}),
        )
        assert answers == [[_row("updated")]] * 3
        assert [m[:2] for m in tables.made] == [("update", _ADA)] * 3
        given = tables.made[0][2]
        assert all(m[2] == given for m in tables.made)
        expected = _form_input(description="Owls", cache_ttl=60, row_materialize=True)
        expected.columns[1].description = "What it is called"
        assert given == expected

    async def test_update_moves_the_table_to_the_domain_named(self, tables):
        tables.stored[("birds", "main", "birds")] = (7, _form_input())
        await _sql(_call("update_table", "birds", "main", "birds", "zoo"), "loader", tables.state)
        [(_, _, given)] = tables.made
        assert given == _form_input(domain_id="zoo")

    async def test_update_of_a_column_the_table_has_not_is_refused_by_name(self, tables):
        tables.stored[("birds", "main", "birds")] = (7, _form_input())
        with pytest.raises(ApiError) as refused:
            await _cypher(
                _call(
                    "update_table",
                    "birds",
                    "main",
                    "birds",
                    None,
                    json.dumps([{"name": "wingspan", "description": "x"}]),
                ),
                "loader",
                tables.state,
            )
        assert refused.value.code == "commands.table_unknown_column"
        assert refused.value.params["column"] == "wingspan"
        assert tables.made == []

    async def test_remove_hands_delete_table_the_tables_id(self, tables):
        tables.stored[("birds", "main", "birds")] = (7, _form_input())
        answers = await _on_every_surface(
            "remove_table", "loader", tables.state, "birds", "main", "birds"
        )
        assert answers == [[_row("removed")]] * 3
        assert tables.made == [("delete", _ADA, 7)] * 3

    @pytest.mark.parametrize("command", ["update_table", "remove_table"])
    async def test_a_table_that_is_not_there_is_refused_by_name(self, tables, command):
        with pytest.raises(ApiError) as refused:
            await _cypher(_call(command, "birds", "main", "ghost"), "loader", tables.state)
        assert refused.value.status_code == 404
        assert refused.value.code == "schema.table_not_found"
        assert tables.made == []


_EVERY_CALL = [
    ("register_table", ("birds", "main", "birds", "sales", json.dumps(_COLUMNS))),
    ("update_table", ("birds", "main", "birds", None, None, '{"description": "x"}')),
    ("remove_table", ("birds", "main", "birds")),
]


class TestAdmission:
    @pytest.mark.parametrize(("command", "args"), _EVERY_CALL)
    async def test_a_role_not_granted_the_command_is_refused_and_nothing_changes(
        self, tables, command, args
    ):
        from provisa.api.mcp.command_tools import UnknownTool

        tables.stored[("birds", "main", "birds")] = (7, _form_input())
        in_sql, in_cypher, in_mcp = await _on_every_surface(
            command, "outsider", tables.state, *args
        )
        # SQL reads a call of a command the role may not use as no command at all
        assert in_sql is None
        assert isinstance(in_cypher, ApiError) and "Unknown command" in in_cypher.detail
        assert isinstance(in_mcp, UnknownTool)
        assert tables.made == []

    @pytest.mark.parametrize(("command", "args"), _EVERY_CALL)
    async def test_granted_without_table_registration_it_is_refused_and_nothing_changes(
        self, tables, command, args
    ):
        tables.stored[("birds", "main", "birds")] = (7, _form_input())
        for refused in await _on_every_surface(command, "no_right", tables.state, *args):
            assert isinstance(refused, ApiError), refused
            assert refused.status_code == 403
            assert refused.detail == "Missing capability: 'table_registration'"
        assert tables.made == []

    def test_each_is_granted_as_table_registration_is_and_offered_on_every_protocol(self):
        from importlib import resources

        import yaml

        from provisa.core.builtin_commands import declared
        from provisa.core.command_bindings import binding_name

        standard = yaml.safe_load(
            resources.files("provisa.core").joinpath("standard_roles.yaml").read_text()
        )
        holders = sorted(
            r for r, d in standard.items() if "table_registration" in d["capabilities"]
        )
        shipped = {f["name"]: f for f in declared()}
        for name in _COMMANDS:
            fn = shipped[name]
            assert fn["visible_to"] == holders == ["source_admin"]
            assert fn["system"] and fn["impl_kind"] == "builtin" and fn["domain_id"] == "meta"
            assert fn["kind"] == "mutation" and not fn["caller_scoped"]
            short = name.removeprefix("provisa.")
            assert binding_name(fn, "sql") == binding_name(fn, "cypher") == name
            assert binding_name(fn, "graphql") == binding_name(fn, "mcp") == f"provisa_{short}"

    def test_a_sql_call_is_read_as_the_command_it_calls(self, tables):
        from provisa.pgwire.function_call import detect_sql_function_call

        called = detect_sql_function_call(
            ClientStatement("CALL provisa.remove_table('birds', 'main', 'birds')"),
            tables.state,
            "loader",
        )
        assert called == ("provisa.remove_table", ["birds", "main", "birds"])
