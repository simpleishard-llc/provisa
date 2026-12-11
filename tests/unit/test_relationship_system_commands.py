# Copyright (c) 2026 SimpleIsHard LLC
# Canary: ee1c6050-0273-4637-944e-212113b2bfb6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1008 (amended 2026-12-02): relationships created, changed and removed through the system
commands provisa.create_relationship, provisa.update_relationship and
provisa.remove_relationship, called as CALL on SQL and Cypher and as a tool on MCP.

Each hands the admin mutation the Relationships page sends (createRelationship,
updateRelationship, deleteRelationship) the same input on every surface, as the caller; asks
create_relationship first; and answers a refusal of the build by name. The admin mutations are
recorded here instead of run: tests/integration/test_relationship_system_commands_e2e.py runs
them.
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from provisa.api.errors import ApiError
from provisa.pgwire.client_statement import ClientStatement

_COMMANDS = (
    "provisa.create_relationship",
    "provisa.update_relationship",
    "provisa.remove_relationship",
)

#: The standard data_steward's own rights (core/standard_roles.yaml).
_DATA_STEWARD = ["glossary_rw", "create_relationship", "full_results"]

#: The registered tables, by address, and their virtual names.
_TABLES = {
    ("birds", "main", "sightings"): {"alias": None, "table_name": "sightings"},
    ("birds", "main", "birds"): {"alias": "aviary", "table_name": "birds"},
}


@pytest.fixture
def rels(monkeypatch):
    """A state granting the relationship commands to ``steward`` (data_steward's rights) and
    ``no_right`` (no right), the caller ``ada`` bound in org ``acme``; each admin mutation records
    what it was handed and answers ``answer``; a create or update that succeeds stores what it
    was handed, as the store does."""
    from provisa.api import relationship_commands
    from provisa.api.admin.schema_mutation import Mutation
    from provisa.core.builtin_commands import declared

    functions = {}
    for fn in declared():
        if fn["name"] in _COMMANDS:
            fn["visible_to"] = ["steward", "no_right"]
            functions[fn["name"]] = fn
    meta = {"domain_access": ["meta"]}
    roles = {
        "steward": {"id": "steward", "capabilities": list(_DATA_STEWARD), **meta},
        "no_right": {"id": "no_right", "capabilities": ["catalog_read"], **meta},
        "outsider": {
            "id": "outsider",
            "capabilities": ["command_execution", "create_relationship"],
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
    stored: dict[str, dict] = {}
    answer = {
        "result": SimpleNamespace(success=True, message="done", code="schema.done", params=None)
    }

    def caller(info) -> tuple:
        request = info.context["request"]
        return (request.state.identity.user_id, request.state.role, request.state.active_org_id)

    def kept(input) -> None:
        if (
            answer["result"].success
            and answer["result"].code != "schema.relationship_request_queued"
        ):
            # an update keeps the stored values the next surface starts from, and a kind given
            # none: the suggested kind on a create, the stored kind on an update
            prior = stored.get(input.id, {"values": {}, "kind": "related"})
            kind = prior["kind"] if input.relation_kind is None else input.relation_kind
            stored[input.id] = {"values": prior["values"], "name": input.alias, "kind": kind}

    async def create_relationship(_self, info, input):
        made.append(("create", caller(info), input))
        kept(input)
        return answer["result"]

    async def update_relationship(_self, info, input):
        made.append(("update", caller(info), input))
        kept(input)
        return answer["result"]

    async def delete_relationship(_self, info, id, **given):
        made.append(("delete", caller(info), id, given))
        return answer["result"]

    monkeypatch.setattr(Mutation, "create_relationship", create_relationship)
    monkeypatch.setattr(Mutation, "update_relationship", update_relationship)
    monkeypatch.setattr(Mutation, "delete_relationship", delete_relationship)

    async def _stored(_info, rel_id):
        held = stored.get(rel_id)
        # each call is handed its own copy, as each read of the store is
        return None if held is None else copy.deepcopy(held)

    async def _table_row(source_id, schema_name, table_name):
        return _TABLES.get((source_id, schema_name, table_name))

    monkeypatch.setattr(relationship_commands, "_stored", _stored)
    monkeypatch.setattr(relationship_commands, "_table_row", _table_row)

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


_CHANGE_ARGS = (
    "name",
    "source_table",
    "source_column",
    "target_table",
    "target_column",
    "kind",
    "settings",
    "target_function",
)

#: The argument names of each command, in order.
_ARGS = {
    "create_relationship": _CHANGE_ARGS,
    "update_relationship": _CHANGE_ARGS,
    "remove_relationship": ("name", "settings"),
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


_ADA = ("ada", "steward", "acme")

_SETTINGS = {"cardinality": "many-to-one", "alias": "SEEN"}


def _page_input(**over):
    """The RelationshipInput the Relationships page's Add form sends for sightings -> birds
    (RelationshipsPage handleAdd), its fields at the form's values."""
    from provisa.api.admin.types import RelationshipInput

    given = {
        "id": "bird_sightings",
        "source_table_id": "sightings",
        "target_table_id": "aviary",
        "source_column": "bird_id",
        "target_column": "id",
        "cardinality": "many-to-one",
        "materialize": False,
        "refresh_interval": 300,
        "target_function_name": None,
        "function_arg": None,
        "alias": "SEEN",
        "graphql_alias": None,
        "disable_cypher": False,
        "same_entity": False,
        "relation_kind": "related",
        "via_table": "",
        "via_source_column": "",
        "via_target_column": "",
        "via_type_column": None,
        "via_type_value": None,
        "via_label_source": "",
        "parameters": [],
        **over,
    }
    return RelationshipInput(**given)


#: The stored bird_sightings as the page's edit form sends it (RelationshipsPage formOf).
_STORED_VALUES = {
    "id": "bird_sightings",
    "sourceTableId": "sightings",
    "targetTableId": "aviary",
    "sourceColumn": "bird_id",
    "targetColumn": "id",
    "cardinality": "many-to-one",
    "materialize": False,
    "refreshInterval": 300,
    "targetFunctionName": None,
    "functionArg": None,
    "alias": "SEEN",
    "graphqlAlias": None,
    "disableCypher": False,
    "sameEntity": False,
    "relationKind": None,
    "viaTable": "",
    "viaSourceColumn": "",
    "viaTargetColumn": "",
    "viaTypeColumn": None,
    "viaTypeValue": None,
    "viaLabelSource": "",
    "parameters": [],
}


def _held(rels) -> None:
    rels.stored["bird_sightings"] = {
        "values": copy.deepcopy(_STORED_VALUES),
        "name": "SEEN",
        "kind": "related",
    }


def _row(status: str, name: str | None = "SEEN", kind: str | None = "related") -> dict:
    return {
        "id": "bird_sightings",
        "name": name,
        "kind": kind,
        "status": status,
        "message": "done",
        "code": "schema.done",
    }


_CREATE = (
    "bird_sightings",
    "birds.main.sightings",
    "bird_id",
    "birds.main.birds",
    "id",
    "related",
    json.dumps(_SETTINGS),
)


class TestCreate:
    async def test_every_surface_hands_create_relationship_the_input_the_page_sends(self, rels):
        answers = await _on_every_surface("create_relationship", "steward", rels.state, *_CREATE)
        assert answers == [[_row("created")]] * 3
        assert rels.made == [("create", _ADA, _page_input())] * 3

    async def test_settings_are_the_admin_inputs_other_fields_by_their_graphql_names(self, rels):
        from provisa.api.admin.types import RelationshipParameterInput

        settings = {
            **_SETTINGS,
            "graphqlAlias": "sightingsOf",
            "materialize": True,
            "refreshInterval": 60,
            "sameEntity": True,
            "parameters": [{"parameter": "region", "sourceColumn": "region"}],
        }
        await _sql(
            _call("create_relationship", *_CREATE[:6], json.dumps(settings)), "steward", rels.state
        )
        [(_, _, given)] = rels.made
        assert given == _page_input(
            graphql_alias="sightingsOf",
            materialize=True,
            refresh_interval=60,
            same_entity=True,
            parameters=[RelationshipParameterInput(parameter="region", source_column="region")],
        )

    async def test_no_kind_takes_the_suggested_kind_as_the_page_does(self, rels):
        [row] = await _cypher(
            _call("create_relationship", *_CREATE[:5], None, json.dumps(_SETTINGS)),
            "steward",
            rels.state,
        )
        [(_, _, given)] = rels.made
        assert given == _page_input(relation_kind=None)
        assert row == _row("created")

    async def test_a_code_resolver_function_is_the_target_in_place_of_a_table(self, rels):
        settings = {"cardinality": "one-to-many", "functionArg": "bird_id"}
        await _cypher(
            _call(
                "create_relationship",
                "bird_sightings",
                "birds.main.sightings",
                "bird_id",
                None,
                None,
                None,
                json.dumps(settings),
                "match_birds",
            ),
            "steward",
            rels.state,
        )
        [(_, _, given)] = rels.made
        assert given == _page_input(
            target_table_id="",
            target_column="",
            cardinality="one-to-many",
            target_function_name="match_birds",
            function_arg="bird_id",
            alias=None,
            relation_kind=None,
        )

    @pytest.mark.parametrize(
        ("args", "code", "named"),
        [
            (_CREATE[:6] + ('{"id": "x"}',), "commands.relationship_not_a_setting", "id"),
            (
                _CREATE[:6] + ('{"relationKind": "identity", "cardinality": "many-to-one"}',),
                "commands.relationship_not_a_setting",
                "relationKind",
            ),
            (
                _CREATE[:6] + ('{"cardinalty": "many-to-one"}',),
                "commands.relationship_settings_refused",
                "cardinalty",
            ),
            (
                _CREATE[:6] + ('{"cardinality": "many-to-one", "materialize": "yes"}',),
                "commands.relationship_settings_refused",
                "materialize",
            ),
            (_CREATE[:6] + ("{}",), "commands.relationship_settings_refused", "cardinality"),
            (_CREATE[:6] + ("[1]",), "commands.relationship_argument_not_object", "settings"),
            (_CREATE[:6] + ("{nope",), "commands.relationship_argument_not_json", "settings"),
            (
                ("bird_sightings", "birds.sightings") + _CREATE[2:],
                "commands.relationship_table_ref",
                "birds.sightings",
            ),
            (
                _CREATE + ("match_birds",),
                "commands.relationship_two_targets",
                "target_function",
            ),
        ],
    )
    async def test_arguments_are_refused_by_name_before_the_mutation(self, rels, args, code, named):
        with pytest.raises(ApiError) as refused:
            await _cypher(_call("create_relationship", *args), "steward", rels.state)
        assert refused.value.code == code
        assert named in refused.value.detail
        assert rels.made == [] and rels.stored == {}

    async def test_a_table_that_is_not_registered_is_refused_by_name(self, rels):
        args = ("bird_sightings", "birds.main.ghosts") + _CREATE[2:]
        with pytest.raises(ApiError) as refused:
            await _cypher(_call("create_relationship", *args), "steward", rels.state)
        assert refused.value.status_code == 404
        assert refused.value.code == "schema.table_not_found"
        assert refused.value.params["table"] == "birds.main.ghosts"
        assert rels.made == [] and rels.stored == {}

    async def test_a_relationship_the_build_refuses_is_refused_by_name_on_every_surface(self, rels):
        taken = "Relationship 'bird_sightings' already exists"
        rels.answer["result"] = SimpleNamespace(
            success=False,
            message=taken,
            code="schema.relationship_exists",
            params={"relationship": "bird_sightings"},
        )
        answers = await _on_every_surface("create_relationship", "steward", rels.state, *_CREATE)
        for refused in answers:
            assert isinstance(refused, ApiError), refused
            assert refused.status_code == 409
            assert refused.code == "commands.relationship_change_refused"
            assert refused.detail == taken
            assert refused.params["relationship"] == "bird_sightings"
            assert refused.params["reason_code"] == "schema.relationship_exists"
        assert rels.stored == {}

    async def test_a_relationship_queued_for_its_other_domain_answers_queued(self, rels):
        queued = "Queued as request #4."
        rels.answer["result"] = SimpleNamespace(
            success=True,
            message=queued,
            code="schema.relationship_request_queued",
            params={"id": 4, "required": 2},
        )
        [row] = await _cypher(_call("create_relationship", *_CREATE), "steward", rels.state)
        assert row == {
            "id": "bird_sightings",
            "name": None,
            "kind": None,
            "status": "queued",
            "message": queued,
            "code": "schema.relationship_request_queued",
        }
        assert rels.stored == {}


class TestUpdateAndRemove:
    async def test_update_changes_only_what_the_call_names_on_every_surface(self, rels):
        _held(rels)
        answers = await _on_every_surface(
            "update_relationship",
            "steward",
            rels.state,
            "bird_sightings",
            None,
            None,
            None,
            None,
            "identity",
            json.dumps({"alias": "SPOTTED", "sameEntity": True}),
        )
        assert answers == [[_row("updated", "SPOTTED", "identity")]] * 3
        assert [m[:2] for m in rels.made] == [("update", _ADA)] * 3
        given = rels.made[0][2]
        assert all(m[2] == given for m in rels.made)
        assert given == _page_input(alias="SPOTTED", same_entity=True, relation_kind="identity")

    async def test_update_without_a_kind_keeps_the_stored_kind(self, rels):
        _held(rels)
        await _sql(
            _call("update_relationship", "bird_sightings", None, None, None, "bird_ref"),
            "steward",
            rels.state,
        )
        [(_, _, given)] = rels.made
        assert given == _page_input(target_column="bird_ref", relation_kind=None)

    async def test_remove_hands_delete_relationship_its_name_and_inputs(self, rels):
        _held(rels)
        answers = await _on_every_surface(
            "remove_relationship",
            "steward",
            rels.state,
            "bird_sightings",
            json.dumps({"carryTags": True}),
        )
        assert answers == [[_row("removed")]] * 3
        assert rels.made == [("delete", _ADA, "bird_sightings", {"carry_tags": True})] * 3

    async def test_remove_takes_only_the_deletes_own_inputs(self, rels):
        _held(rels)
        with pytest.raises(ApiError) as refused:
            await _cypher(
                _call("remove_relationship", "bird_sightings", '{"carry": true}'),
                "steward",
                rels.state,
            )
        assert refused.value.code == "commands.relationship_settings_refused"
        assert "carry" in refused.value.detail
        assert rels.made == []

    @pytest.mark.parametrize("command", ["update_relationship", "remove_relationship"])
    async def test_a_relationship_that_is_not_there_is_refused_by_name(self, rels, command):
        with pytest.raises(ApiError) as refused:
            await _cypher(_call(command, "ghost"), "steward", rels.state)
        assert refused.value.status_code == 404
        assert refused.value.code == "schema.relationship_not_found"
        assert rels.made == []


_EVERY_CALL = [
    ("create_relationship", _CREATE),
    ("update_relationship", ("bird_sightings", None, None, None, None, "identity")),
    ("remove_relationship", ("bird_sightings",)),
]


class TestAdmission:
    @pytest.mark.parametrize(("command", "args"), _EVERY_CALL)
    async def test_a_role_not_granted_the_command_is_refused_and_nothing_changes(
        self, rels, command, args
    ):
        from provisa.api.mcp.command_tools import UnknownTool

        _held(rels)
        before = copy.deepcopy(rels.stored)
        in_sql, in_cypher, in_mcp = await _on_every_surface(command, "outsider", rels.state, *args)
        # SQL reads a call of a command the role may not use as no command at all
        assert in_sql is None
        assert isinstance(in_cypher, ApiError) and "Unknown command" in in_cypher.detail
        assert isinstance(in_mcp, UnknownTool)
        assert rels.made == [] and rels.stored == before

    @pytest.mark.parametrize(("command", "args"), _EVERY_CALL)
    async def test_granted_without_create_relationship_it_is_refused_and_nothing_changes(
        self, rels, command, args
    ):
        _held(rels)
        before = copy.deepcopy(rels.stored)
        for refused in await _on_every_surface(command, "no_right", rels.state, *args):
            assert isinstance(refused, ApiError), refused
            assert refused.status_code == 403
            assert refused.detail == "Missing capability: 'create_relationship'"
        assert rels.made == [] and rels.stored == before

    def test_each_is_granted_as_create_relationship_is_and_offered_on_every_protocol(self):
        from importlib import resources

        import yaml

        from provisa.core.builtin_commands import declared
        from provisa.core.command_bindings import binding_name

        standard = yaml.safe_load(
            resources.files("provisa.core").joinpath("standard_roles.yaml").read_text()
        )
        holders = sorted(
            r for r, d in standard.items() if "create_relationship" in d["capabilities"]
        )
        shipped = {f["name"]: f for f in declared()}
        for name in _COMMANDS:
            fn = shipped[name]
            assert fn["visible_to"] == holders == ["data_steward", "developer"]
            assert fn["system"] and fn["impl_kind"] == "builtin" and fn["domain_id"] == "meta"
            assert fn["kind"] == "mutation" and not fn["caller_scoped"]
            short = name.removeprefix("provisa.")
            assert binding_name(fn, "sql") == binding_name(fn, "cypher") == name
            assert binding_name(fn, "graphql") == binding_name(fn, "mcp") == f"provisa_{short}"

    def test_a_sql_call_is_read_as_the_command_it_calls(self, rels):
        from provisa.pgwire.function_call import detect_sql_function_call

        called = detect_sql_function_call(
            ClientStatement("CALL provisa.remove_relationship('bird_sightings')"),
            rels.state,
            "steward",
        )
        assert called == ("provisa.remove_relationship", ["bird_sightings"])


class TestStoredAsThePageSendsIt:
    async def test_a_stored_relationship_is_the_input_the_edit_form_sends(self, monkeypatch):
        """_stored reads the stored row as RelationshipsPage formOf holds it: tables by virtual
        name, a suggested kind as none, absent junction columns as empty text, parameters as a
        list."""
        from provisa.api import relationship_commands

        row = {
            "id": "bird_sightings",
            "source_table_id": 1,
            "target_table_id": 2,
            "via_table_id": None,
            "source_column": "bird_id",
            "target_column": "id",
            "cardinality": "many-to-one",
            "materialize": False,
            "refresh_interval": 300,
            "target_function_name": None,
            "function_arg": None,
            "alias": "SEEN",
            "graphql_alias": None,
            "disable_cypher": False,
            "same_entity": False,
            "relation_kind": "related",
            "relation_kind_confirmed": False,
            "via_source_column": None,
            "via_target_column": None,
            "via_type_column": None,
            "via_type_value": None,
            "via_label_source": None,
            "parameters": {},
            "cypher_type": "SEEN",
        }
        tables = [
            SimpleNamespace(id=1, _mapping={"alias": None, "table_name": "sightings"}),
            SimpleNamespace(id=2, _mapping={"alias": "aviary", "table_name": "birds"}),
        ]

        class Conn:
            async def execute_core(self, _statement):
                return SimpleNamespace(fetchall=lambda: tables)

        class Pool:
            def acquire(self):
                class Held:
                    async def __aenter__(self):
                        return Conn()

                    async def __aexit__(self, *_exc):
                        return False

                return Held()

        async def pool():
            return Pool()

        async def readable(_conn, _reader, _rel_id):
            return True

        async def get(_conn, _rel_id):
            return dict(row)

        monkeypatch.setattr("provisa.api.admin._table_ops._get_pool", pool)
        monkeypatch.setattr("provisa.api.admin.read_rights.relationship_readable", readable)
        monkeypatch.setattr("provisa.api.admin.read_rights.reader_for", lambda _info: None)
        monkeypatch.setattr("provisa.core.repositories.relationship.get", get)

        held = await relationship_commands._stored(None, "bird_sightings")
        assert held == {"values": _STORED_VALUES, "name": "SEEN", "kind": "related"}
        assert relationship_commands._relationship_input(held["values"]) == _page_input(
            relation_kind=None
        )
