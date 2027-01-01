# Copyright (c) 2026 Kenneth Stott
# Canary: 9b2e6c41-7d3f-4a85-b0e1-5c8f2a6d4e17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-205 (amended 2026-12-05): a query-kind command is a read field, not an action field.

A GraphQL query may hold read-command fields (provisa.list_metrics, served as
m__provisaListMetrics) and table fields together: each root field is answered by its own path --
the command call for a command field, the one compiled pipeline for a table field -- and merged
into one ``data`` object in document order, a field refused by name placed in ``errors`` with its
path. Such a query is never kept as a compiled plan (REQ-1877), which holds table fields only.
Only a mutation command is an action field, and a mutation still may not mix action fields with
table mutations."""

# Requirements: REQ-205, REQ-1877

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import orjson
import pytest
from graphql import parse, validate

from provisa.api.data import endpoint, mutations
from provisa.api.errors import ApiError
from provisa.compiler import naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput, build_table_path_map, generate_schema
from tests.role_state import RoleState
from tests.unit.json_encoder.rows import field_answer

ROLE = "analyst"
COMMAND_FIELD = "m__provisaListMetrics"
TABLE_FIELD = "s__petInquiries"
_DOMAINS = [{"id": "shelter", "description": "Shelter"}, {"id": "meta", "description": "Meta"}]
_ROLES = {
    ROLE: {
        "id": ROLE,
        "capabilities": ["usage", "catalog_read", "command_execution"],
        "domain_access": ["shelter", "meta"],
    }
}
_COLUMNS = {"id": "integer", "species": "varchar"}
_LOCALES = Path(__file__).resolve().parents[2] / "provisa-ui" / "src" / "i18n" / "locales"


def _list_metrics() -> dict:
    """provisa.list_metrics as the system commands ship it, granted to the role."""
    from provisa.core.builtin_commands import declared

    (fn,) = [f for f in declared() if f["name"] == "provisa.list_metrics"]
    fn["visible_to"] = [ROLE]
    return fn


def _si(fn: dict) -> SchemaInput:
    return SchemaInput(
        tables=[
            {
                "id": 1,
                "source_id": "pg1",
                "domain_id": "shelter",
                "schema_name": "public",
                "table_name": "pet_inquiries",
                "columns": [{"column_name": c, "visible_to": [ROLE]} for c in _COLUMNS],
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
        ],
        relationships=[],
        column_types={
            1: [
                ColumnMetadata(column_name=c, data_type=t, is_nullable=c != "id")
                for c, t in _COLUMNS.items()
            ]
        },
        naming_rules=[],
        role=_ROLES[ROLE],
        domains=_DOMAINS,
        functions=[fn],
        webhooks=[],
        metrics=[],
        domain_prefix=True,
    )


class _PlanRecorder:
    """A PlanRequest stand-in: records what the request would keep as a compiled plan."""

    def __init__(self) -> None:
        self.recorded: list = []

    def compiled(self, directives, build):
        prepared = build()
        self.recorded.append(prepared)
        return prepared


@pytest.fixture
def model(monkeypatch):
    """The role's state with provisa.list_metrics and one table; the command call and the table
    pipeline each record what reached them."""
    naming.configure(gql="apollo_graphql", sql="snake")
    fn = _list_metrics()
    si = _si(fn)
    state = RoleState(
        schemas={ROLE: generate_schema(si)},
        contexts={ROLE: build_context(si)},
        rls_contexts={ROLE: RLSContext(rules={})},
        table_path_maps={ROLE: build_table_path_map(si)},
        roles=_ROLES,
        # Registered under its GraphQL field name too, as app_loaders registers it.
        tracked_functions={fn["name"]: fn, COMMAND_FIELD: fn},
        tracked_webhooks={},
        settings_overrides={},
    )
    calls: list[str] = []
    command_rows = [{"name": "inquiries", "description": None}]

    async def invoke(name, args, _state, role_id, *, capped=True):
        assert role_id == ROLE
        calls.append(f"command:{name}")
        if getattr(invoke, "refuse", False):
            raise ApiError(404, "schema.metric_not_found", "Metric 'x' not found", metric="x")
        return command_rows

    async def execute_one_field(compiled, ctx, _state, role_id, output_format, **_kwargs):
        assert output_format == "json"
        calls.append(f"table:{compiled.root_field}")
        return compiled.root_field, field_answer([{"id": 1, "species": "cat"}]), None, None

    monkeypatch.setattr(mutations, "invoke_tracked_function", invoke)
    monkeypatch.setattr(endpoint, "_execute_one_field", execute_one_field)
    from tests.unit.test_graphql_plan_cache import streamed_by_field

    streamed_by_field(monkeypatch)
    return SimpleNamespace(state=state, calls=calls, invoke=invoke, command_rows=command_rows)


def _query(model, text: str, plan_request=None):
    document = parse(text)
    assert [e.message for e in validate(model.state.schemas[ROLE], document)] == []
    return asyncio.run(
        endpoint._handle_query(
            document,
            model.state.contexts[ROLE],
            model.state,
            None,
            _ROLES[ROLE],
            "json",
            ROLE,
            cache_ttl=None,
            cache_opt_in=False,
            debug_trace=False,
            plan_request=plan_request,
            directives=None,
        )
    )


def test_a_query_mixing_list_metrics_with_a_table_field_answers_both(model):
    plans = _PlanRecorder()
    response = _query(
        model, f"{{ {COMMAND_FIELD} {TABLE_FIELD} {{ id species }} }}", plan_request=plans
    )
    assert response.status_code == 200
    body = json.loads(bytes(response.body))
    assert body == {
        "data": {
            COMMAND_FIELD: model.command_rows,
            TABLE_FIELD: [{"id": 1, "species": "cat"}],
        }
    }
    assert list(body["data"]) == [COMMAND_FIELD, TABLE_FIELD]
    assert model.calls == [f"command:{COMMAND_FIELD}", f"table:{TABLE_FIELD}"]
    # REQ-1877: never kept, since a kept plan holds the table field only.
    assert plans.recorded == []


def test_the_merged_answer_follows_document_order(model):
    response = _query(model, f"{{ {TABLE_FIELD} {{ id }} {COMMAND_FIELD} }}")
    body = orjson.loads(bytes(response.body))
    assert list(body["data"]) == [TABLE_FIELD, COMMAND_FIELD]
    assert model.calls == [f"table:{TABLE_FIELD}", f"command:{COMMAND_FIELD}"]


def test_a_refused_command_field_is_null_with_its_error_and_the_table_field_still_answers(
    model,
):
    model.invoke.refuse = True
    response = _query(model, f"{{ {COMMAND_FIELD} {TABLE_FIELD} {{ id species }} }}")
    body = orjson.loads(bytes(response.body))
    assert body["data"] == {COMMAND_FIELD: None, TABLE_FIELD: [{"id": 1, "species": "cat"}]}
    assert body["errors"] == [
        {
            "message": "Metric 'x' not found",
            "path": [COMMAND_FIELD],
            "extensions": {"code": "schema.metric_not_found", "params": {"metric": "x"}},
        }
    ]


def test_a_refused_command_fields_error_is_told_as_a_client_is_told_it(model, monkeypatch):
    """REQ-2087: the field's error rides a 200, so its message and params are the client text --
    a secret in the refusal reaches the client as the bare marker."""
    from provisa.api.engine_error_names import client_text
    from provisa.core.secrets import resolve_secrets
    from provisa.security import redaction

    variable, secret = "J_MIXED_FIELD_SECRET", "s3cr3t-mixed-field-pw"
    redaction.reset()
    monkeypatch.setenv(variable, secret)
    assert resolve_secrets(f"${{env:{variable}}}", credential=True) == secret
    detail = f"Metric 'x' not found at {secret}"

    async def refuse(name, args, _state, role_id, *, capped=True):
        raise ApiError(404, "schema.metric_not_found", detail, metric=secret)

    monkeypatch.setattr(mutations, "invoke_tracked_function", refuse)
    try:
        response = _query(model, f"{{ {COMMAND_FIELD} {TABLE_FIELD} {{ id }} }}")
        told = client_text(detail)
    finally:
        redaction.reset()
    body = orjson.loads(bytes(response.body))
    assert told == f"Metric 'x' not found at {redaction.CLIENT_MARKER}"
    assert body["errors"] == [
        {
            "message": told,
            "path": [COMMAND_FIELD],
            "extensions": {
                "code": "schema.metric_not_found",
                "params": {"metric": redaction.CLIENT_MARKER},
            },
        }
    ]
    assert secret not in json.dumps(body)


def test_a_table_only_query_is_still_kept_as_a_plan(model):
    plans = _PlanRecorder()
    _query(model, f"{{ {TABLE_FIELD} {{ id }} }}", plan_request=plans)
    assert len(plans.recorded) == 1
    assert [c.root_field for c in plans.recorded[0]] == [TABLE_FIELD]


def test_a_mutation_command_mixed_with_a_table_mutation_is_refused():
    document = parse(
        "mutation { refundOrder(id: 1) insertShelterPetInquiries(objects: []) { affectedRows } }"
    )
    state = SimpleNamespace(
        tracked_functions={"refundOrder": {"kind": "mutation"}}, tracked_webhooks={}
    )
    with pytest.raises(ApiError) as refused:
        asyncio.run(mutations._handle_mutation(document, None, state, None, ROLE))
    assert refused.value.code == "data.mixed_action_table_mutation"
    assert refused.value.detail == "Cannot mix action fields with table mutations"


def test_an_unknown_command_field_is_named_a_command_not_an_action():
    document = parse("{ noSuchCommand }")
    (sel,) = document.definitions[0].selection_set.selections  # type: ignore[attr-defined]
    state = SimpleNamespace(tracked_functions={}, tracked_webhooks={})
    with pytest.raises(ApiError) as refused:
        asyncio.run(mutations._execute_action_field("noSuchCommand", sel, state, None))
    assert refused.value.code == "data.unknown_command_field"
    assert refused.value.detail == "Unknown command field: 'noSuchCommand'"


@pytest.mark.parametrize("locale", sorted(p.name for p in _LOCALES.iterdir() if p.is_dir()))
def test_the_catalogs_have_no_read_command_action_wording(locale):
    """The mixed-query refusal is gone and the unknown-field error names a command; only the
    mutation refusal keeps "action" (an action field is a mutation command)."""
    path = _LOCALES / locale / "serverErrors.json"
    data = json.loads(path.read_text())["serverErrors"]["data"]
    assert "mixed_action_and_table_queries" not in data
    assert "unknown_action_field" not in data
    assert "{{field}}" in data["unknown_command_field"]
    assert "mixed_action_table_mutation" in data
