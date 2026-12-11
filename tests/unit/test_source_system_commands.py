# Copyright (c) 2026 Kenneth Stott
# Canary: f07d60c5-5f04-4cbf-a67c-7fa815b502cb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1008 (amended 2026-12-02): sources registered, changed and removed through the system
commands provisa.register_source, provisa.update_source and provisa.remove_source, called as CALL
on SQL and Cypher and as a tool on MCP.

Each hands the admin mutation the Sources page sends (createSource, updateSource, deleteSource) the
same input on every surface, as the caller; asks source_registration first; refuses a credential
given as a literal by name; and answers a refusal of the build by name. The admin mutations are
recorded here instead of run: tests/integration/test_source_system_commands_e2e.py runs them.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from provisa.api.errors import ApiError
from provisa.pgwire.client_statement import ClientStatement

_COMMANDS = ("provisa.register_source", "provisa.update_source", "provisa.remove_source")

#: The standard source_admin's own rights (core/standard_roles.yaml).
_SOURCE_ADMIN = ["catalog_read", "source_registration", "table_registration", "lineage_report"]


@pytest.fixture
def sources(monkeypatch):
    """A state granting the source commands to ``loader`` (source_admin's rights) and
    ``no_right`` (no right), the caller ``ada`` bound in org ``acme``; each admin mutation records
    what it was handed and answers ``answer``."""
    from provisa.api import source_commands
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
            "capabilities": ["command_execution", "source_registration"],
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
    # what a MutationResult carries (client text is decided where the mutation answers)
    answer = {
        "result": SimpleNamespace(success=True, message="done", code="schema.done", params=None)
    }

    def caller(info) -> tuple:
        request = info.context["request"]
        return (request.state.identity.user_id, request.state.role, request.state.active_org_id)

    async def create_source(_self, info, input):
        made.append(("create", caller(info), input))
        return answer["result"]

    async def update_source(_self, info, input):
        made.append(("update", caller(info), input))
        return answer["result"]

    async def delete_source(_self, info, id):
        made.append(("delete", caller(info), id))
        return answer["result"]

    monkeypatch.setattr(Mutation, "create_source", create_source)
    monkeypatch.setattr(Mutation, "update_source", update_source)
    monkeypatch.setattr(Mutation, "delete_source", delete_source)

    stored: dict[str, dict] = {}

    async def _stored(source_id):
        return stored.get(source_id)

    monkeypatch.setattr(source_commands, "_stored", _stored)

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
    "register_source": ("source_id", "type", "settings", "secrets"),
    "update_source": ("source_id", "settings", "secrets"),
    "remove_source": ("source_id",),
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


def _sqlite_row(source_id: str, **over) -> dict:
    """A stored SQLite source as sources holds it."""
    return {
        "id": source_id,
        "type": "sqlite",
        "host": "",
        "port": 0,
        "database": "",
        "username": "",
        "password_ref": "",
        "path": "/data/birds.sqlite",
        "description": "Birds",
        "mapping": {},
        "federation_hints": {"region": "us-east-1"},
        "change_signal": "ttl",
        "load_protected": False,
        "off_peak_window": None,
        "off_peak_tz": "UTC",
        "cache_enabled": True,
        "cache_ttl": 60,
        "replicate": None,
        "max_live_concurrency": None,
        "sentinel_path": None,
        "download_from": None,
        "freshness_gate": False,
        "cdc": None,
        **over,
    }


class TestRegister:
    async def test_every_surface_hands_create_source_the_same_input_as_the_caller(self, sources):
        from provisa.api.admin.types import SourceInput

        settings = json.dumps({"path": "/data/birds.sqlite", "description": "Birds"})
        answers = await _on_every_surface(
            "register_source", "loader", sources.state, "birds", "sqlite", settings, None
        )
        row = {
            "id": "birds",
            "type": "sqlite",
            "status": "registered",
            "message": "done",
            "code": "schema.done",
        }
        assert answers == [[row], [row], [row]]
        expected = SourceInput(
            id="birds", type="sqlite", path="/data/birds.sqlite", description="Birds"
        )
        assert sources.made == [("create", _ADA, expected)] * 3

    async def test_a_secret_reference_is_stored_as_typed_where_the_type_places_it(self, sources):
        await _sql(
            _call(
                "register_source",
                "pg",
                "postgresql",
                json.dumps({"host": "db", "port": 5432, "database": "d", "username": "u"}),
                json.dumps({"password": "${secret:PG_PASSWORD}"}),
            ),
            "loader",
            sources.state,
        )
        await _sql(
            _call(
                "register_source",
                "lake",
                "duckdb",
                json.dumps(
                    {"path": "s3://b/x.parquet", "federationHintsJson": {"access_key_id": "AK"}}
                ),
                json.dumps({"secret_access_key": "${env:S3_SECRET}"}),
            ),
            "loader",
            sources.state,
        )
        (_, _, pg), (_, _, lake) = sources.made
        assert pg.password == "${secret:PG_PASSWORD}" and pg.port == 5432
        assert json.loads(lake.federation_hints_json) == {
            "access_key_id": "AK",
            "secret_access_key": "${env:S3_SECRET}",
        }

    @pytest.mark.parametrize(
        ("source_type", "settings", "field"),
        [
            ("postgresql", {"host": "db", "password": "hunter2"}, "password"),
            ("postgresql", {"host": "db", "password": "${secret:PG}"}, "password"),
            (
                "duckdb",
                {"path": "s3://b/x", "federationHintsJson": {"secret_access_key": "hunter2"}},
                "secret_access_key",
            ),
        ],
    )
    async def test_a_secret_given_in_settings_is_refused_by_name_on_every_surface(
        self, sources, source_type, settings, field
    ):
        answers = await _on_every_surface(
            "register_source", "loader", sources.state, "s", source_type, json.dumps(settings)
        )
        for refused in answers:
            assert isinstance(refused, ApiError), refused
            assert refused.code == "commands.source_literal_secret"
            assert refused.params["field"] == field
            assert "hunter2" not in refused.detail
        assert sources.made == []

    @pytest.mark.parametrize(
        ("secrets", "code"),
        [
            ({"host": "DB"}, "commands.source_not_a_secret_field"),
            ({"password": "PG_PASSWORD"}, "commands.source_secret_not_a_reference"),
            ({"password": "hunter 2!"}, "commands.source_secret_not_a_reference"),
            ({"password": "${secret:PG} ${secret:PG2}"}, "commands.source_secret_not_a_reference"),
            ({"password": "x${secret:PG}"}, "commands.source_secret_not_a_reference"),
            ({"password": "${user:PG}"}, "commands.source_secret_not_a_reference"),
            ({"password": 7}, "commands.source_secret_not_a_reference"),
        ],
    )
    async def test_secrets_names_secret_fields_and_references_only(self, sources, secrets, code):
        with pytest.raises(ApiError) as refused:
            await _cypher(
                _call("register_source", "pg", "postgresql", None, json.dumps(secrets)),
                "loader",
                sources.state,
            )
        assert refused.value.code == code
        assert "hunter" not in refused.value.detail
        assert sources.made == []

    @pytest.mark.parametrize(
        ("settings", "code"),
        [
            ('{"id": "other"}', "commands.source_not_a_setting"),
            ('{"type": "duckdb"}', "commands.source_not_a_setting"),
            ('{"cdc": {}}', "commands.source_not_a_setting"),
            ('{"hostname": "db"}', "commands.source_unknown_setting"),
            ('{"mappingJson": "text"}', "commands.source_argument_not_object"),
            ("[1]", "commands.source_argument_not_object"),
            ("{nope", "commands.source_argument_not_json"),
        ],
    )
    async def test_settings_are_the_admin_inputs_fields_by_name(self, sources, settings, code):
        with pytest.raises(ApiError) as refused:
            await _cypher(
                _call("register_source", "s", "sqlite", settings), "loader", sources.state
            )
        assert refused.value.code == code
        assert sources.made == []

    async def test_a_type_registered_through_its_own_route_is_refused_naming_it(self, sources):
        with pytest.raises(ApiError) as refused:
            await _cypher(_call("register_source", "gh", "github"), "loader", sources.state)
        assert refused.value.code == "commands.source_type_not_by_command"
        assert refused.value.params["type"] == "github"
        with pytest.raises(ApiError) as unknown:
            await _cypher(_call("register_source", "x", "no_such_type"), "loader", sources.state)
        assert unknown.value.code == "commands.source_type_unknown"
        assert sources.made == []

    async def test_a_source_the_build_refuses_is_refused_by_name_on_every_surface(self, sources):
        sources.answer["result"] = SimpleNamespace(
            success=False,
            message="Source 'birds': connection validation failed: no such file",
            code="schema.source_connection_failed",
            params={"source": "birds"},
        )
        answers = await _on_every_surface(
            "register_source", "loader", sources.state, "birds", "sqlite", '{"path": "/nope"}'
        )
        for refused in answers:
            assert isinstance(refused, ApiError), refused
            assert refused.status_code == 409
            assert refused.detail == "Source 'birds': connection validation failed: no such file"
            assert refused.params["reason_code"] == "schema.source_connection_failed"


class TestUpdateAndRemove:
    async def test_update_changes_only_what_the_call_names(self, sources):
        sources.stored["birds"] = _sqlite_row("birds", password_ref="${secret:OLD}")
        settings = json.dumps(
            {"description": "Owls", "federationHintsJson": {"region": None, "endpoint": "e"}}
        )
        answers = await _on_every_surface(
            "update_source", "loader", sources.state, "birds", settings, None
        )
        row = {
            "id": "birds",
            "type": "sqlite",
            "status": "updated",
            "message": "done",
            "code": "schema.done",
        }
        assert answers == [[row], [row], [row]]
        (kind, who, given), *rest = sources.made
        assert kind == "update" and who == _ADA and rest == [sources.made[0]] * 2
        assert given.description == "Owls"
        assert given.path == "/data/birds.sqlite" and given.cache_ttl == 60
        assert given.password == "${secret:OLD}"
        assert json.loads(given.federation_hints_json) == {"endpoint": "e"}

    async def test_update_names_a_new_secret_by_reference(self, sources):
        sources.stored["pg"] = _sqlite_row("pg", type="postgresql", federation_hints={})
        await _cypher(
            _call("update_source", "pg", None, '{"password": "${secret:NEW_PW}"}'),
            "loader",
            sources.state,
        )
        [(_, _, given)] = sources.made
        assert given.password == "${secret:NEW_PW}"
        with pytest.raises(ApiError, match="password is a secret"):
            await _cypher(
                _call("update_source", "pg", '{"password": "x"}'), "loader", sources.state
            )
        assert len(sources.made) == 1

    async def test_remove_hands_delete_source_the_id(self, sources):
        sources.stored["birds"] = _sqlite_row("birds")
        answers = await _on_every_surface("remove_source", "loader", sources.state, "birds")
        row = {
            "id": "birds",
            "type": "sqlite",
            "status": "removed",
            "message": "done",
            "code": "schema.done",
        }
        assert answers == [[row], [row], [row]]
        assert sources.made == [("delete", _ADA, "birds")] * 3

    @pytest.mark.parametrize(("command", "args"), [("update_source", ()), ("remove_source", ())])
    async def test_a_source_that_is_not_there_is_refused_by_name(self, sources, command, args):
        with pytest.raises(ApiError) as refused:
            await _cypher(_call(command, "ghost", *args), "loader", sources.state)
        assert refused.value.status_code == 404
        assert refused.value.code == "schema.source_not_found"
        assert sources.made == []


_EVERY_CALL = [
    ("register_source", ("birds", "sqlite", '{"path": "/data/birds.sqlite"}')),
    ("update_source", ("birds", '{"description": "x"}')),
    ("remove_source", ("birds",)),
]


class TestAdmission:
    @pytest.mark.parametrize(("command", "args"), _EVERY_CALL)
    async def test_a_role_not_granted_the_command_is_refused_and_nothing_changes(
        self, sources, command, args
    ):
        from provisa.api.mcp.command_tools import UnknownTool

        sources.stored["birds"] = _sqlite_row("birds")
        in_sql, in_cypher, in_mcp = await _on_every_surface(
            command, "outsider", sources.state, *args
        )
        # SQL reads a call of a command the role may not use as no command at all
        assert in_sql is None
        assert isinstance(in_cypher, ApiError) and "Unknown command" in in_cypher.detail
        assert isinstance(in_mcp, UnknownTool)
        assert sources.made == []

    @pytest.mark.parametrize(("command", "args"), _EVERY_CALL)
    async def test_granted_without_source_registration_it_is_refused_and_nothing_changes(
        self, sources, command, args
    ):
        sources.stored["birds"] = _sqlite_row("birds")
        for refused in await _on_every_surface(command, "no_right", sources.state, *args):
            assert isinstance(refused, ApiError), refused
            assert refused.status_code == 403
            assert refused.detail == "Missing capability: 'source_registration'"
        assert sources.made == []

    def test_each_is_granted_to_source_admin_and_offered_on_every_protocol(self):
        from importlib import resources

        import yaml

        from provisa.core.builtin_commands import declared
        from provisa.core.command_bindings import binding_name

        standard = yaml.safe_load(
            resources.files("provisa.core").joinpath("standard_roles.yaml").read_text()
        )
        holders = sorted(
            r for r, d in standard.items() if "source_registration" in d["capabilities"]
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

    def test_a_sql_call_is_read_as_the_command_it_calls(self, sources):
        from provisa.pgwire.function_call import detect_sql_function_call

        called = detect_sql_function_call(
            ClientStatement(
                "CALL provisa.register_source('birds', 'sqlite', '{\"path\": \"/x\"}')"
            ),
            sources.state,
            "loader",
        )
        assert called == ("provisa.register_source", ["birds", "sqlite", '{"path": "/x"}'])
        # a CALL of anything else is not a command call
        assert (
            detect_sql_function_call(ClientStatement("CALL other_proc(1)"), sources.state, "loader")
            is None
        )
