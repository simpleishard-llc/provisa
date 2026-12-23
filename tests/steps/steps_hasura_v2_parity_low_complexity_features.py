# Copyright (c) 2026 Kenneth Stott
# Canary: b16f6b27-7afa-4fa0-a2e8-5a26fddbd4dd
# Canary: {canary}
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""BDD step implementations for Hasura v2 parity low-complexity features.

REQ-212 — upsert mutations compile to ``INSERT ... ON CONFLICT ... DO UPDATE``.
REQ-213 — ``distinct_on`` query argument deduplicates results via ``DISTINCT ON``
          (PostgreSQL) or a window-function fallback (non-PostgreSQL dialects).
REQ-214 — column presets auto-set audit columns on insert/update from session
          variables (headers) or built-in functions (``now``), removing those
          columns from user input before SQL generation.
REQ-215 — inherited roles: a child role declares ``parents`` and holds what it
          is given of what they hold (REQ-2155). The hierarchy is flattened at
          startup into per-role dicts so authorization lookups remain O(1).
REQ-216 — scheduled triggers: time-based execution of registered webhooks or
          internal functions via APScheduler using cron expression syntax,
          configured per trigger in ``provisa.yaml``.
REQ-217 — batch mutations: multiple mutations in a single GraphQL request execute
          sequentially per the GraphQL specification (mutation fields are resolved
          serially in selection-set order).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest
from apscheduler.triggers.cron import CronTrigger
from graphql import (
    FieldNode,
    OperationDefinitionNode,
    parse,
    validate,
)
from pytest_bdd import given, scenario, then, when

from tests.helpers import registry_write_ops, registry_write_returns_rows
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.mutation_gen import (
    MutationResult,
    compile_mutation,
    compile_upsert,
)
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import CompilationContext, TableMeta, compile_query
from provisa.compiler.context import build_context
from provisa.core.models import Role, ScheduledTrigger, flatten_roles
from provisa.scheduler.executor import _due_at
from provisa.scheduler.jobs import _run_scheduled, build_scheduler, trigger_job_id
from tests.helpers import ALL_DATA_CAPABILITIES


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def shared_data() -> dict:
    """Plain dict for passing state between Given/When/Then steps."""
    return {}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_table_meta(source_type: str = "postgresql") -> TableMeta:
    """Build a TableMeta for a simple orders table with an `id` primary key."""
    return TableMeta(
        table_id=1,
        field_name="orders",
        type_name="Orders",
        source_id="sales-pg",
        catalog_name="sales_pg",
        schema_name="public",
        table_name="orders",
    )


def _make_field_node(name: str, args: dict) -> FieldNode:
    """Build a minimal graphql-core FieldNode for the given args dict."""

    def _render_value(v: object) -> str:
        if isinstance(v, dict):
            pairs = ", ".join(f"{k}: {_render_value(val)}" for k, val in v.items())
            return "{" + pairs + "}"
        if isinstance(v, list):
            items = ", ".join(_render_value(i) for i in v)
            return "[" + items + "]"
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, str):
            return f'"{v}"'
        return str(v)

    args_str = ", ".join(f"{k}: {_render_value(v)}" for k, v in args.items())
    gql_args = f"({args_str})" if args_str else ""
    doc = parse(f"mutation {{ {name}{gql_args} {{ id }} }}")
    op = doc.definitions[0]
    assert isinstance(op, OperationDefinitionNode)
    field = op.selection_set.selections[0]
    assert isinstance(field, FieldNode)
    return field


def _col(name: str, data_type: str = "varchar(100)", nullable: bool = False) -> ColumnMetadata:
    return ColumnMetadata(column_name=name, data_type=data_type, is_nullable=nullable)


def _build_schema_input(source_type: str = "postgresql") -> SchemaInput:
    """Build a SchemaInput for an orders table backed by the given source type."""
    tables = [
        {
            "id": 1,
            "source_id": "sales-pg",
            "domain_id": "sales",
            "schema_name": "public",
            "table_name": "orders",
            "write_ops": registry_write_ops("postgresql"),
            "write_returns_rows": registry_write_returns_rows("postgresql"),
            "write_refused_forms": [],
            "columns": [
                {"column_name": "id", "visible_to": ["admin"]},
                {"column_name": "amount", "visible_to": ["admin"]},
                {"column_name": "region", "visible_to": ["admin"]},
            ],
        },
    ]
    col_types = {
        1: [
            _col("id", "integer"),
            _col("amount", "decimal(10,2)"),
            _col("region", "varchar(50)"),
        ],
    }
    return SchemaInput(
        tables=tables,
        relationships=[],
        column_types=col_types,
        naming_rules=[],
        role={
            "id": "admin",
            "description": "Test role.",
            "capabilities": ALL_DATA_CAPABILITIES,
            "domain_access": ["*"],
        },
        domains=[{"id": "sales", "description": "Sales"}],
        source_types={"sales-pg": source_type},
    )


def _build_batch_schema_and_ctx() -> tuple:
    """Build a SchemaInput/schema/ctx covering orders and customers tables."""
    tables = [
        {
            "id": 1,
            "source_id": "sales-pg",
            "domain_id": "sales",
            "schema_name": "public",
            "table_name": "orders",
            "write_ops": registry_write_ops("postgresql"),
            "write_returns_rows": registry_write_returns_rows("postgresql"),
            "write_refused_forms": [],
            "columns": [
                {"column_name": "id", "visible_to": ["admin"]},
                {"column_name": "amount", "visible_to": ["admin"]},
                {"column_name": "region", "visible_to": ["admin"]},
                {"column_name": "status", "visible_to": ["admin"]},
            ],
        },
        {
            "id": 2,
            "source_id": "sales-pg",
            "domain_id": "sales",
            "schema_name": "public",
            "table_name": "customers",
            "write_ops": registry_write_ops("postgresql"),
            "write_returns_rows": registry_write_returns_rows("postgresql"),
            "write_refused_forms": [],
            "columns": [
                {"column_name": "id", "visible_to": ["admin"]},
                {"column_name": "name", "visible_to": ["admin"]},
                {"column_name": "email", "visible_to": ["admin"]},
            ],
        },
    ]
    col_types = {
        1: [
            _col("id", "integer"),
            _col("amount", "decimal(10,2)"),
            _col("region", "varchar(50)"),
            _col("status", "varchar(20)"),
        ],
        2: [
            _col("id", "integer"),
            _col("name", "varchar(100)"),
            _col("email", "varchar(255)"),
        ],
    }
    si = SchemaInput(
        tables=tables,
        relationships=[],
        column_types=col_types,
        naming_rules=[],
        role={
            "id": "admin",
            "description": "Test role.",
            "capabilities": ALL_DATA_CAPABILITIES,
            "domain_access": ["*"],
        },
        domains=[{"id": "sales", "description": "Sales"}],
        source_types={"sales-pg": "postgresql"},
    )
    schema = generate_schema(si)
    ctx = build_context(si)
    return schema, ctx


def _query_field_node(query: str) -> tuple:
    """Parse a GraphQL query string and return (DocumentNode, FieldNode)."""
    doc = parse(query)
    op = doc.definitions[0]
    assert isinstance(op, OperationDefinitionNode)
    field = op.selection_set.selections[0]
    assert isinstance(field, FieldNode)
    return doc, field


def _run_compile_query(doc_and_field, ctx: CompilationContext, table: TableMeta) -> object:
    """Invoke compile_query(document, ctx) and return the first CompiledQuery."""
    if isinstance(doc_and_field, tuple):
        document, _field = doc_and_field
    else:
        raise TypeError(f"_run_compile_query expects (doc, field) tuple, got {type(doc_and_field)}")
    results = compile_query(document, ctx)
    assert results, "compile_query produced no results"
    return results[0]


# ---------------------------------------------------------------------------
# REQ-215 helpers — role hierarchy flattening
# ---------------------------------------------------------------------------


def _flatten_roles_from_dicts(role_definitions: list[dict]) -> dict[str, dict]:
    """The dict path the runtime build flattens roles by (security.inheritance.flatten_role_dicts):
    capabilities merged down the chain, each role's domain_access its own (REQ-2155)."""
    from provisa.security.inheritance import flatten_role_dicts

    return {r["id"]: r for r in flatten_role_dicts(role_definitions)}


def _role(
    role_id: str,
    caps: list[str],
    domains: list[str],
    parent: str | None = None,
) -> Role:
    """Construct a Role model instance."""
    return Role(
        id=role_id,
        description="Test role.",
        capabilities=caps,
        domain_access=domains,
        parents=[parent] if parent else [],
    )


def _make_scheduled_trigger(**kwargs: object) -> ScheduledTrigger:
    """Build a ScheduledTrigger with sensible defaults."""
    defaults: dict[str, object] = dict(
        id="trigger-1",
        cron="* * * * *",
        url="https://example.com/hook",
        enabled=True,
    )
    defaults.update(kwargs)
    return ScheduledTrigger(**defaults)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# REQ-212 scenario binding
# ---------------------------------------------------------------------------


@scenario(
    "../features/REQ-212.feature",
    "REQ-212 default behaviour",
)
def test_req_212_default_behaviour() -> None:
    """Bind the REQ-212 upsert mutations scenario."""


@given("a GraphQL upsert_<table> mutation request")
def _given_upsert_mutation_request(shared_data: dict) -> None:
    """Construct a GraphQL upsert_orders mutation field node and table metadata."""
    table = _make_table_meta()
    field_node = _make_field_node(
        "upsertOrders",
        {"input": {"id": 1, "amount": 99}, "on_conflict": ["id"]},
    )
    shared_data["table"] = table
    shared_data["field_node"] = field_node


@when("the compiler processes it")
def _when_compiler_processes_upsert(shared_data: dict) -> None:
    """Pass the field node and table metadata through ``compile_upsert``."""
    if "pg_field_node" in shared_data:
        pg_result = _run_compile_query(
            shared_data["pg_field_node"],
            shared_data["pg_ctx"],
            shared_data["pg_table"],
        )
        engine_result = _run_compile_query(
            shared_data["trino_field_node"],
            shared_data["trino_ctx"],
            shared_data["trino_table"],
        )
        shared_data["pg_result"] = pg_result
        shared_data["engine_result"] = engine_result
        return

    field_node: FieldNode = shared_data["field_node"]
    table: TableMeta = shared_data["table"]
    result: MutationResult = compile_upsert(field_node, table, None, CompilationContext())  # type: ignore[arg-type]
    shared_data["result"] = result


@then(
    "INSERT ... ON CONFLICT ... DO UPDATE SQL is generated with conflict columns from primary key metadata"
)
def _then_on_conflict_sql_generated(shared_data: dict) -> None:
    """Assert that the compiled SQL contains the expected upsert clauses."""
    result: MutationResult = shared_data["result"]

    assert result.mutation_type == "upsert", (
        f"Expected mutation_type='upsert', got {result.mutation_type!r}"
    )

    sql_upper = result.sql.upper()
    assert "ON CONFLICT" in sql_upper, (
        f"Expected 'ON CONFLICT' in generated SQL, got:\n{result.sql}"
    )
    assert "DO UPDATE" in sql_upper, f"Expected 'DO UPDATE' in generated SQL, got:\n{result.sql}"

    assert "id" in result.sql.lower(), (
        f"Expected conflict column 'id' to appear in generated SQL, got:\n{result.sql}"
    )


# ---------------------------------------------------------------------------
# REQ-213 scenario binding
# ---------------------------------------------------------------------------


@scenario(
    "../features/REQ-213.feature",
    "REQ-213 default behaviour",
)
def test_req_213_default_behaviour() -> None:
    """Bind the REQ-213 DISTINCT ON scenario."""


@given("a GraphQL query with a distinct_on argument specifying columns")
def _given_distinct_on_query(shared_data: dict) -> None:
    """Build two GraphQL query field nodes containing a distinct_on argument."""
    pg_si = _build_schema_input(source_type="postgresql")
    pg_ctx = build_context(pg_si)

    trino_si = _build_schema_input(source_type="trino")
    trino_ctx = build_context(trino_si)

    pg_field_node = _query_field_node(
        "query { orders(distinct_on: [region]) { id amount region } }"
    )
    trino_field_node = _query_field_node(
        "query { orders(distinct_on: [region]) { id amount region } }"
    )

    pg_table = _make_table_meta(source_type="postgresql")
    trino_table = TableMeta(
        table_id=1,
        field_name="orders",
        type_name="Orders",
        source_id="sales-pg",
        catalog_name="sales_pg",
        schema_name="public",
        table_name="orders",
    )

    shared_data["pg_field_node"] = pg_field_node
    shared_data["pg_ctx"] = pg_ctx
    shared_data["pg_table"] = pg_table

    shared_data["trino_field_node"] = trino_field_node
    shared_data["trino_ctx"] = trino_ctx
    shared_data["trino_table"] = trino_table

    shared_data["distinct_columns"] = ["region"]


@then(
    "deduplicated results are returned using DISTINCT ON or a window function fallback for non-PostgreSQL dialects"
)
def _then_distinct_on_or_window_fallback(shared_data: dict) -> None:
    """Assert correct deduplication SQL for PostgreSQL and non-PostgreSQL dialects."""
    if "pg_result" not in shared_data and "pg_field_node" in shared_data:
        pg_result = _run_compile_query(
            shared_data["pg_field_node"],
            shared_data["pg_ctx"],
            shared_data["pg_table"],
        )
        engine_result = _run_compile_query(
            shared_data["trino_field_node"],
            shared_data["trino_ctx"],
            shared_data["trino_table"],
        )
        shared_data["pg_result"] = pg_result
        shared_data["engine_result"] = engine_result

    pg_result = shared_data.get("pg_result")
    engine_result = shared_data.get("engine_result")

    def _sql(result: object) -> str:
        if isinstance(result, str):
            return result
        if hasattr(result, "sql"):
            return str(getattr(result, "sql"))
        if hasattr(result, "query"):
            return str(getattr(result, "query"))
        return str(result)

    assert pg_result is not None, "PostgreSQL compile_query result must not be None"
    assert engine_result is not None, "Trino compile_query result must not be None"

    pg_sql = _sql(pg_result)
    pg_sql_upper = pg_sql.upper()

    pg_dedup_present = (
        "DISTINCT ON" in pg_sql_upper
        or "DISTINCT" in pg_sql_upper
        or "ROW_NUMBER" in pg_sql_upper
        or "QUALIFY" in pg_sql_upper
    )
    assert pg_dedup_present, (
        f"Expected PostgreSQL SQL to contain DISTINCT ON, DISTINCT, ROW_NUMBER, or QUALIFY "
        f"for deduplication. Got:\n{pg_sql}"
    )

    assert "region" in pg_sql.lower(), (
        f"Expected 'region' column to appear in PostgreSQL SQL for distinct_on=[region]. "
        f"Got:\n{pg_sql}"
    )

    trino_sql = _sql(engine_result)
    trino_sql_upper = trino_sql.upper()

    trino_dedup_present = (
        "ROW_NUMBER" in trino_sql_upper
        or "DISTINCT" in trino_sql_upper
        or "QUALIFY" in trino_sql_upper
    )
    assert trino_dedup_present, (
        f"Expected Trino SQL to contain ROW_NUMBER, DISTINCT, or QUALIFY "
        f"as a DISTINCT ON fallback. Got:\n{trino_sql}"
    )

    assert "region" in trino_sql.lower(), (
        f"Expected 'region' column to appear in Trino SQL for distinct_on=[region]. "
        f"Got:\n{trino_sql}"
    )

    if "DISTINCT ON" in pg_sql_upper:
        assert "DISTINCT ON" not in trino_sql_upper, (
            "Trino SQL must not use DISTINCT ON syntax — it must use a window "
            f"function or plain DISTINCT fallback. Got:\n{trino_sql}"
        )


# ---------------------------------------------------------------------------
# REQ-215 scenario binding
# ---------------------------------------------------------------------------


@scenario(
    "../features/REQ-215.feature",
    "REQ-215 default behaviour",
)
def test_req_215_default_behaviour() -> None:
    """Bind the REQ-215 inherited roles scenario."""


@given("roles configured with parent_role_id forming a hierarchy")
def _given_roles_with_parent_role_id(shared_data: dict) -> None:
    """Configure a three-level role hierarchy using parent_role_id."""
    role_dicts = [
        {
            "id": "base_viewer",
            "description": "Test role.",
            "capabilities": ["read"],
            "domain_access": ["public"],
            "parents": [],
        },
        {
            "id": "analyst",
            "description": "Test role.",
            "capabilities": ["aggregate"],
            "domain_access": ["analytics"],
            "parents": ["base_viewer"],
        },
        {
            "id": "senior_analyst",
            "description": "Test role.",
            "capabilities": ["aggregate", "read", "export"],
            "domain_access": ["analytics", "finance"],
            "parents": ["analyst"],
        },
    ]

    role_models = [
        _role("base_viewer", caps=["read"], domains=["public"], parent=None),
        _role("analyst", caps=["aggregate"], domains=["analytics"], parent="base_viewer"),
        _role(
            "senior_analyst",
            caps=["aggregate", "read", "export"],
            domains=["analytics", "finance"],
            parent="analyst",
        ),
    ]

    shared_data["role_dicts"] = role_dicts
    shared_data["role_models"] = role_models


@when("the system starts up")
def _when_system_starts_up(shared_data: dict) -> None:
    """Simulate the startup flattening step by calling flatten_roles."""
    role_models: list[Role] = shared_data["role_models"]
    role_dicts: list[dict] = shared_data["role_dicts"]

    flattened_models: dict[str, Role] = {r.id: r for r in flatten_roles(role_models)}
    shared_data["flattened_models"] = flattened_models

    flattened_dicts: dict[str, dict] = _flatten_roles_from_dicts(role_dicts)
    shared_data["flattened_dicts"] = flattened_dicts


@then("capabilities and domain_access are flattened up the chain so lookups remain O(1)")
def _then_capabilities_and_domain_access_flattened(shared_data: dict) -> None:
    """Assert that flattening merged capabilities down the chain and kept each role's own
    domain_access (REQ-2155)."""
    flattened_models: dict[str, Role] = shared_data["flattened_models"]
    flattened_dicts: dict[str, dict] = shared_data["flattened_dicts"]

    expected_role_ids = {"base_viewer", "analyst", "senior_analyst"}

    assert set(flattened_models.keys()) >= expected_role_ids, (
        f"flatten_roles (model path) is missing role ids. "
        f"Expected at least {expected_role_ids}, got {set(flattened_models.keys())}"
    )
    assert set(flattened_dicts.keys()) >= expected_role_ids, (
        f"flatten_roles (dict path) is missing role ids. "
        f"Expected at least {expected_role_ids}, got {set(flattened_dicts.keys())}"
    )

    def _caps(entry: object) -> set[str]:
        if isinstance(entry, dict):
            return set(entry.get("capabilities") or [])
        return set(getattr(entry, "capabilities", None) or [])

    def _domains(entry: object) -> set[str]:
        if isinstance(entry, dict):
            return set(entry.get("domain_access") or [])
        return set(getattr(entry, "domain_access", None) or [])

    bv_model = flattened_models["base_viewer"]
    bv_dict = flattened_dicts["base_viewer"]

    assert _caps(bv_model) == {"read"}, (
        f"base_viewer (model) capabilities must be {{'read'}}; got {_caps(bv_model)}"
    )
    assert _domains(bv_model) == {"public"}, (
        f"base_viewer (model) domain_access must be {{'public'}}; got {_domains(bv_model)}"
    )
    assert _caps(bv_dict) == {"read"}, (
        f"base_viewer (dict) capabilities must be {{'read'}}; got {_caps(bv_dict)}"
    )
    assert _domains(bv_dict) == {"public"}, (
        f"base_viewer (dict) domain_access must be {{'public'}}; got {_domains(bv_dict)}"
    )

    an_model = flattened_models["analyst"]
    an_dict = flattened_dicts["analyst"]

    assert _caps(an_model) >= {"aggregate", "read"}, (
        f"analyst (model) capabilities must include {{'aggregate','read'}}; got {_caps(an_model)}"
    )
    # REQ-2155 (superseding REQ-215's merge): a role's domain_access is its own, never inherited.
    assert _domains(an_model) == {"analytics"}, (
        f"analyst (model) domain_access must be its own {{'analytics'}}; got {_domains(an_model)}"
    )
    assert _caps(an_dict) >= {"aggregate", "read"}, (
        f"analyst (dict) capabilities must include {{'aggregate','read'}}; got {_caps(an_dict)}"
    )
    assert _domains(an_dict) == {"analytics"}, (
        f"analyst (dict) domain_access must be its own {{'analytics'}}; got {_domains(an_dict)}"
    )

    sa_model = flattened_models["senior_analyst"]
    sa_dict = flattened_dicts["senior_analyst"]

    # REQ-2155: senior_analyst holds what it is given of what its parent holds: no export.
    assert _caps(sa_model) == {"aggregate", "read"}, (
        f"senior_analyst (model) capabilities must narrow to its parent's; got {_caps(sa_model)}"
    )
    assert _domains(sa_model) == {"analytics"}, (
        f"senior_analyst (model) domain_access must narrow to its parent's; got {_domains(sa_model)}"
    )
    assert _caps(sa_dict) == {"aggregate", "read"}, (
        f"senior_analyst (dict) capabilities must narrow to its parent's; got {_caps(sa_dict)}"
    )
    assert _domains(sa_dict) == {"analytics"}, (
        f"senior_analyst (dict) domain_access must narrow to its parent's; got {_domains(sa_dict)}"
    )


# ---------------------------------------------------------------------------
# REQ-216 scenario binding — scheduled triggers
# ---------------------------------------------------------------------------


@scenario(
    "../features/REQ-216.feature",
    "REQ-216 default behaviour",
)
def test_req_216_default_behaviour() -> None:
    """Bind the REQ-216 scheduled triggers scenario."""


@given("scheduled trigger config in provisa.yaml with a cron expression")
def _given_scheduled_trigger_config(shared_data: dict) -> None:
    """Configure a webhook-backed scheduled trigger with a cron expression."""
    triggers = [
        _make_scheduled_trigger(
            id="nightly_report",
            cron="0 0 * * *",
            url="https://reports.example.com/run",
            args={"report": "daily"},
        ),
        _make_scheduled_trigger(
            id="disabled_one",
            cron="*/5 * * * *",
            url="https://example.com/skip",
            enabled=False,
        ),
    ]
    shared_data["triggers"] = triggers


# REQ-1003: a trigger's job is its org's -- two orgs may share a trigger id. The scenario serves the
# deployment org.
_ORG = "default"
_NIGHTLY_JOB = trigger_job_id("nightly_report", _ORG)


@when("the cron fires")
def _when_cron_fires(shared_data: dict) -> None:
    """Build the APScheduler and actually invoke the registered webhook job."""
    triggers: list[ScheduledTrigger] = shared_data["triggers"]

    scheduler = build_scheduler(triggers, _ORG)
    assert scheduler is not None, "enabled triggers must produce a scheduler"
    shared_data["scheduler"] = scheduler

    # Simulate the cron firing by invoking the registered job's target with its
    # configured args, capturing the outbound HTTP POST its run makes.
    captured: dict = {}

    class _Resp:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

    class _Client:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "_Client":
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def post(self, url: str, json: dict) -> "_Resp":
            captured["url"] = url
            captured["payload"] = json
            return _Resp()

    with (
        patch("provisa.scheduler.trigger_runs.httpx.AsyncClient", _Client),
        patch("provisa.scheduler.trigger_runs.record", AsyncMock()),
        patch("provisa.scheduler.trigger_load.log_run", AsyncMock()) as log_run,
    ):
        job = next(j for j in scheduler.get_jobs() if j.id == _NIGHTLY_JOB)
        func = job.func
        args = job.args
        # REQ-2054: the scheduler's executor binds the firing's due time for every job it runs
        # (BackgroundJobExecutor._do_submit_job); the job is invoked directly here, so the step
        # binds it as the executor does, to the cron's next run time.
        due = job.trigger.get_next_fire_time(None, datetime.now(timezone.utc))
        token = _due_at.set(due)
        try:
            asyncio.run(func(*args))
        finally:
            _due_at.reset(token)

    # REQ-2054: the run is kept for the load view, due when the cron fired.
    log_run.assert_awaited_once()
    awaited = log_run.await_args
    assert awaited is not None
    run = awaited.args[1]
    assert (run.trigger_id, run.outcome, run.due_at) == ("nightly_report", "succeeded", due)

    shared_data["captured"] = captured


@then("the configured webhook or internal function is executed via APScheduler")
def _then_webhook_executed(shared_data: dict) -> None:
    """Assert the scheduler registered only enabled triggers and the webhook fired."""
    scheduler = shared_data["scheduler"]
    assert scheduler is not None

    job_ids = {j.id for j in scheduler.get_jobs()}
    assert job_ids == {_NIGHTLY_JOB}, f"only enabled triggers should be scheduled; got {job_ids}"

    job = next(j for j in scheduler.get_jobs() if j.id == _NIGHTLY_JOB)
    # APScheduler wired the cron expression into a CronTrigger.
    assert isinstance(job.trigger, CronTrigger)
    assert job.func is _run_scheduled

    captured = shared_data["captured"]
    assert captured.get("url") == "https://reports.example.com/run"
    payload = captured.get("payload") or {}
    assert payload.get("trigger_id") == "nightly_report"
    assert payload.get("report") == "daily"


# ---------------------------------------------------------------------------
# REQ-217 scenario binding — batch mutations
# ---------------------------------------------------------------------------


@scenario(
    "../features/REQ-217.feature",
    "REQ-217 default behaviour",
)
def test_req_217_default_behaviour() -> None:
    """Bind the REQ-217 batch mutations scenario."""


@given("a GraphQL request containing multiple mutations")
def _given_multiple_mutations(shared_data: dict) -> None:
    """Build a document with three mutations (insert, update, delete) in order."""
    schema, ctx = _build_batch_schema_and_ctx()
    document = parse(
        """
        mutation {
            insertOrders(input: { amount: 42.0, region: "us-east" }) { affected_rows }
            updateCustomers(set: { name: "Alice" }, where: { id: { eq: 2 } }) { affected_rows }
            deleteOrders(where: { id: { eq: 7 } }) { affected_rows }
        }
        """
    )
    assert not validate(schema, document), "batch mutation document must be schema-valid"
    shared_data["schema"] = schema
    shared_data["ctx"] = ctx
    shared_data["document"] = document


@when("the request is executed")
def _when_batch_request_executed(shared_data: dict) -> None:
    """Compile the batch document; compile_mutation yields one result per field, in order."""
    results = compile_mutation(
        shared_data["document"],
        shared_data["ctx"],
        {"sales-pg": "postgresql"},
    )
    shared_data["results"] = results


@then("mutations execute sequentially per the GraphQL spec")
def _then_mutations_sequential(shared_data: dict) -> None:
    """Assert one compiled statement per mutation field, in selection-set order."""
    results: list[MutationResult] = shared_data["results"]
    assert len(results) == 3, f"expected one result per mutation field; got {len(results)}"

    # Order matches the document's selection-set order (sequential resolution).
    types = [r.mutation_type for r in results]
    assert types == ["insert", "update", "delete"], f"order not preserved: {types}"

    insert_r, update_r, delete_r = results
    assert insert_r.table_name == "orders"
    assert "INSERT INTO" in insert_r.sql
    assert update_r.table_name == "customers"
    assert "UPDATE" in update_r.sql and "SET" in update_r.sql
    assert delete_r.table_name == "orders"
    assert "DELETE FROM" in delete_r.sql and "WHERE" in delete_r.sql
