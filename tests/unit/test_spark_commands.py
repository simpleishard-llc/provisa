# Copyright (c) 2026 Kenneth Stott
# Canary: 9e4b2d68-0f71-4c5a-8b93-d2a6e7c1f504
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Spark cluster's procedures and maintenance statements, as commands (REQ-2275).

Each is offered only for the tables it applies to, with typed parameters; registered, it is a
mutation, granted and refused as any command; called, the statement itself runs on the cluster as
the caller."""

# Requirements: REQ-2275

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.api.errors import ApiError
from provisa.audit.context import audit_identity_scope
from provisa.executor import source_operation as ops
from provisa.executor.drivers.spark_connect import SparkStatementFailed
from provisa.executor.function_dispatch import dispatch_function
from provisa.executor.result import QueryResult
from provisa.transpiler.bind_style import BoundStatement
from tests.bound_statements import Handed

SRC = "lake"
NO_PROCEDURES = (
    "[MISSING_CATALOG_ABILITY.PROCEDURES] Catalog spark_catalog does not support procedures."
)


class _Driver:
    def __init__(self, pool: _Pool) -> None:
        self.pool = pool

    async def execute_as(self, statement: BoundStatement, caller: str) -> QueryResult:
        self.pool.callers.append(caller)
        return await self.pool.execute(SRC, statement)


class _Pool(Handed):
    """A connected Spark source: answers its catalog's statements, records every statement."""

    def __init__(self) -> None:
        #: Each table's provider; "view" for a view.
        self.tables = {"events": "iceberg", "orders": "delta", "plain": "parquet", "east": "view"}
        self.system: list[str] | None = ["expire_snapshots", "migrate", "rollback_to_snapshot"]
        self.own: dict[str, list[str]] | None = None
        self.refusal: str | None = None
        self.statements: list[str] = []
        self.callers: list[str] = []

    def has(self, source_id: str) -> bool:
        return source_id == SRC

    def get(self, _source_id: str) -> _Driver:
        return _Driver(self)

    def bind_style(self, _source_id: str):
        from provisa.transpiler.bind_style import INLINE

        return INLINE

    def dialect_for(self, _source_id: str) -> str:
        return "spark"

    def _listed(self, names: list[str] | None, namespace: str) -> QueryResult:
        if names is None:
            raise SparkStatementFailed("127.0.0.1:1", "INTERNAL", NO_PROCEDURES, "SHOW PROCEDURES")
        return QueryResult(
            rows=[("spark_catalog", [namespace], namespace, n) for n in names],
            column_names=["catalog", "namespace", "schema", "procedure_name"],
        )

    def _described(self, table: str) -> QueryResult:
        provider = self.tables[table]
        detail = ("Type", "VIEW", "") if provider == "view" else ("Provider", provider, "")
        return QueryResult(
            rows=[("id", "bigint", None), detail], column_names=["col_name", "data_type", "comment"]
        )

    async def execute(self, _source_id: str, statement: BoundStatement) -> QueryResult:
        sql = statement.text
        self.statements.append(sql)
        if sql.startswith("SHOW TABLES"):
            return QueryResult(
                rows=[("sales", t, False) for t in self.tables] + [("", "mine", True)],
                column_names=["namespace", "tableName", "isTemporary"],
            )
        if sql == "SHOW PROCEDURES IN `system`":
            return self._listed(self.system, "system")
        if sql.startswith("SHOW PROCEDURES"):
            return self._listed(None if self.own is None else list(self.own), "sales")
        if sql.startswith("DESCRIBE PROCEDURE"):
            assert self.own is not None
            lines = self.own[sql.rpartition("`.`")[2].rstrip("`")]
            return QueryResult(rows=[(line,) for line in lines], column_names=["procedure_desc"])
        if sql.startswith("DESCRIBE"):
            return self._described(sql.rpartition("`.`")[2].rstrip("`"))
        if self.refusal is not None:
            raise SparkStatementFailed("127.0.0.1:1", "INTERNAL", self.refusal, sql)
        return QueryResult(rows=[("done",)], column_names=["status"])

    @property
    def ran(self) -> list[str]:
        """The statements that are no read of the catalog."""
        return [s for s in self.statements if not s.startswith(("SHOW", "DESCRIBE"))]


@pytest.fixture
def state(monkeypatch) -> SimpleNamespace:
    st = SimpleNamespace(
        multitenancy=False, source_types={SRC: "spark"}, source_pools=_Pool(), tables=[]
    )
    monkeypatch.setattr("provisa.api.app.state", st)
    return st


async def _offered(state) -> dict[str, ops.Operation]:
    offered = await ops.offered_operations(state, SRC, "sales")
    assert offered is not None
    return {op.name: op for op in offered}


# --- what the source offers ------------------------------------------------------------------------


async def test_each_statement_is_offered_only_for_the_tables_it_applies_to(state):
    assert sorted(await _offered(state)) == [
        "expire_snapshots.events",
        "optimize.orders",
        "restore.orders",
        "rollback_to_snapshot.events",
        "vacuum.orders",
    ]


async def test_each_is_offered_with_its_typed_parameters(state):
    offered = await _offered(state)
    assert offered["optimize.orders"].comment == (
        "optimize(zorder_by ARRAY<STRING>, full BOOLEAN) on orders"
    )
    assert offered["vacuum.orders"].declared == (
        {"name": "retain_hours", "type": "integer", "default": None},
        {"name": "dry_run", "type": "boolean", "default": None},
    )
    assert [(a["name"], a["type"]) for a in offered["expire_snapshots.events"].declared] == [
        ("older_than", "timestamp"),
        ("retain_last", "integer"),
        ("max_concurrent_deletes", "integer"),
        ("stream_results", "boolean"),
        ("snapshot_ids", "json"),
        ("clean_expired_metadata", "boolean"),
    ]
    # A required one declares no default, so a call without it is refused.
    assert offered["rollback_to_snapshot.events"].declared == (
        {"name": "snapshot_id", "type": "bigint"},
    )


async def test_the_same_list_is_what_the_admin_api_offers(state, monkeypatch):
    from provisa.api.admin import schema_query

    monkeypatch.setattr(schema_query, "require_capability", lambda *_a: None)
    field = schema_query.Query.available_functions
    listed = await field(None, None, SRC, "sales")  # type: ignore[misc]
    assert sorted(f.name for f in listed) == sorted(await _offered(state))


async def test_only_the_procedures_the_cluster_has_are_offered(state):
    state.source_pools.system = ["rewrite_manifests"]
    offered = await _offered(state)
    assert "rewrite_manifests.events" in offered
    assert "expire_snapshots.events" not in offered


async def test_a_cluster_whose_catalog_holds_no_procedures_still_offers_deltas_statements(state):
    state.source_pools.tables = {"orders": "delta"}
    state.source_pools.system = None
    assert sorted(await _offered(state)) == ["optimize.orders", "restore.orders", "vacuum.orders"]


async def test_any_other_refusal_of_the_listing_is_not_taken_for_none(state, monkeypatch):
    monkeypatch.setattr(
        f"{__name__}.NO_PROCEDURES", "[INSUFFICIENT_PERMISSIONS] no access to sales"
    )
    with pytest.raises(SparkStatementFailed, match="INSUFFICIENT_PERMISSIONS"):
        await ops.offered_operations(state, SRC, "sales")


async def test_a_schemas_own_procedure_is_offered_with_the_parameters_the_catalog_states(state):
    # As Spark's DescribeProcedureCommand writes them, padded to columns.
    state.source_pools.own = {
        "purge": [
            "Procedure:   purge",
            "Description: removes old rows",
            "Parameters:  IN days   INT                 DEFAULT 7 'how many'",
            "             IN region STRING              'which'",
            "             IN opts   MAP<STRING, STRING> DEFAULT NULL",
        ],
        "nothing": ["Procedure:   nothing", "Description: null", "Parameters:  ()"],
        "unstated": ["Procedure:   unstated", "Description: null"],
    }
    offered = await _offered(state)
    assert offered["call.purge"].declared == (
        {"name": "region", "type": "text"},
        {"name": "days", "type": "integer", "default": None},
        {"name": "opts", "type": "json", "default": None},
    )
    assert offered["call.nothing"].declared == ()
    assert "call.unstated" not in offered  # its parameters are not known, so none can be declared


async def test_offering_runs_nothing_but_reads_of_the_catalog(state):
    await _offered(state)
    assert state.source_pools.ran == []


async def test_a_source_that_is_not_connected_offers_none(state):
    state.source_pools.has = lambda _source_id: False
    assert await ops.offered_operations(state, SRC, "sales") is None


# --- registering one -------------------------------------------------------------------------------


def _form(function_name: str):
    from provisa.api.admin.actions_router import FunctionInput

    return FunctionInput(
        name="tidy",
        sourceId=SRC,
        schemaName="sales",
        functionName=function_name,
        returns="something",
        kind="query",
        implKind="source_procedure",
        arguments=[{"name": "x", "type": "text"}],
        writesTable="sales.orders",
    )


async def test_a_schemas_own_procedure_keeps_the_table_it_is_said_to_write(state):
    from provisa.api.admin.actions_router import _as_source_operation

    state.source_pools.own = {"purge": ["Parameters:  ()"]}
    form = _form("call.purge")
    await _as_source_operation(form)
    assert (form.writesTable, form.arguments) == ("sales.orders", [])


async def test_registering_one_takes_what_it_is_from_the_cluster(state):
    from provisa.api.admin.actions_router import _as_source_operation

    form = _form("vacuum.orders")
    await _as_source_operation(form)
    assert (form.implKind, form.kind, form.returns, form.schemaName) == (
        "source_operation",
        "mutation",
        "",
        "sales",
    )
    assert form.arguments == [
        {"name": "retain_hours", "type": "integer", "default": None},
        {"name": "dry_run", "type": "boolean", "default": None},
    ]
    assert form.writesTable is None  # its own table, which every run of it follows
    # The one table is read, not every table of the schema.
    assert len([s for s in state.source_pools.statements if s.startswith("DESCRIBE")]) == 1


@pytest.mark.parametrize(
    "name",
    [
        "optimize.events",  # an Iceberg table
        "expire_snapshots.orders",  # a Delta table
        "optimize.gone",
        "migrate.events",  # it creates a table
        "call.purge",
        "my_proc",
    ],
)
async def test_one_the_cluster_does_not_offer_is_refused(state, name):
    from provisa.api.admin.actions_router import _as_source_operation

    with pytest.raises(ApiError) as refused:
        await _as_source_operation(_form(name))
    assert refused.value.code == "functions.operation_not_offered"


# --- running one -----------------------------------------------------------------------------------


async def _call(state, operation: str, args: dict) -> list[dict]:
    return await ops.call_operation(state, SRC, operation, args, "sales")


@pytest.mark.parametrize(
    ("operation", "args", "statement"),
    [
        ("optimize.orders", {}, "OPTIMIZE `sales`.`orders`"),
        (
            "optimize.orders",
            {"zorder_by": ["id", "a`b"], "full": True},
            "OPTIMIZE `sales`.`orders` FULL ZORDER BY (`id`, `a``b`)",
        ),
        ("vacuum.orders", {"dry_run": False}, "VACUUM `sales`.`orders`"),
        (
            "vacuum.orders",
            {"retain_hours": 200, "dry_run": True},
            "VACUUM `sales`.`orders` RETAIN 200 HOURS DRY RUN",
        ),
        (
            "restore.orders",
            {"version": "3"},  # GraphQL has no 64-bit integer: a bigint arrives as text
            "RESTORE TABLE `sales`.`orders` TO VERSION AS OF 3",
        ),
        (
            "restore.orders",
            {"timestamp": "2026-01-02 03:04:05"},
            "RESTORE TABLE `sales`.`orders` TO TIMESTAMP AS OF '2026-01-02 03:04:05+00:00'",
        ),
        (
            "rollback_to_snapshot.events",
            {"snapshot_id": 5},
            "CALL `system`.`rollback_to_snapshot`(`table` => '`sales`.`events`', "
            "`snapshot_id` => CAST('5' AS BIGINT))",
        ),
        (
            "expire_snapshots.events",
            {"older_than": "2026-01-02", "retain_last": None, "snapshot_ids": [1, 2]},
            "CALL `system`.`expire_snapshots`(`table` => '`sales`.`events`', "
            "`older_than` => TIMESTAMP '2026-01-02 00:00:00+00:00', "
            "`snapshot_ids` => ARRAY(CAST('1' AS BIGINT), CAST('2' AS BIGINT)))",
        ),
    ],
)
async def test_each_runs_its_statement_on_the_cluster(state, operation, args, statement):
    assert await _call(state, operation, args) == [{"status": "done"}]
    assert state.source_pools.ran == [statement]


async def test_a_schemas_own_procedure_is_called_by_name_with_its_typed_arguments(state):
    state.source_pools.own = {
        "purge": [
            "Parameters:  IN days INT                 DEFAULT 7",
            "             IN opts MAP<STRING, STRING> DEFAULT NULL",
        ]
    }
    await _call(state, "call.purge", {"opts": {"a": "it's"}})
    assert state.source_pools.ran == ["CALL `sales`.`purge`(`opts` => MAP('a', 'it\\'s'))"]


async def test_a_text_argument_stays_one_literal_whatever_it_holds(state):
    state.source_pools.system = ["rewrite_data_files"]
    await _call(state, "rewrite_data_files.events", {"where": "a = '{x}') ; DROP TABLE t --"})
    assert state.source_pools.ran == [
        "CALL `system`.`rewrite_data_files`(`table` => '`sales`.`events`', "
        "`where` => 'a = \\'{x}\\') ; DROP TABLE t --')"
    ]


@pytest.mark.parametrize(
    ("operation", "args", "said"),
    [
        ("vacuum.orders", {"retain_hours": "0 HOURS; DROP"}, "'retain_hours' takes a value of"),
        ("optimize.orders", {"zorder_by": "id"}, "'zorder_by' takes a value of"),
        ("optimize.orders", {"zorder_by": {"id": 1}}, "'zorder_by' takes a value of"),
        ("restore.orders", {}, "takes a version or a timestamp, one of the two"),
        (
            "restore.orders",
            {"version": 1, "timestamp": "2026-01-02"},
            "takes a version or a timestamp, one of the two",
        ),
        ("rollback_to_snapshot.events", {}, "argument 'snapshot_id' was not given"),
    ],
)
async def test_a_call_its_parameters_do_not_take_is_refused_before_it_is_sent(
    state, operation, args, said
):
    with pytest.raises(ApiError) as refused:
        await _call(state, operation, args)
    assert said in str(refused.value.detail)
    assert state.source_pools.ran == []


async def test_the_clusters_refusal_comes_back_as_it_stated_it(state):
    state.source_pools.refusal = "[DELTA_CANNOT_RESTORE_TABLE_VERSION] version 9"
    with pytest.raises(ApiError) as refused:
        await _call(state, "restore.orders", {"version": 9})
    assert (refused.value.status_code, refused.value.code) == (422, "functions.remote_refused")
    assert "DELTA_CANNOT_RESTORE_TABLE_VERSION" in str(refused.value.detail)


async def test_a_table_whose_format_changed_since_it_was_registered_is_not_run_on(state):
    state.source_pools.tables["orders"] = "parquet"
    with pytest.raises(ApiError) as refused:
        await _call(state, "optimize.orders", {})
    assert refused.value.code == "functions.operation_not_offered"
    assert state.source_pools.ran == []


async def test_it_runs_as_the_caller(state):
    with audit_identity_scope("ana@example.com", "http"):
        await _call(state, "optimize.orders", {})
    assert state.source_pools.callers == ["ana@example.com"]


async def test_what_follows_a_write_to_a_registered_table_follows_it(state, monkeypatch):
    written: list[dict] = []

    async def after(_state, **what) -> None:
        written.append(what)

    monkeypatch.setattr("provisa.api.data.table_written.after_table_written", after)
    state.tables = [
        {"id": 7, "source_id": SRC, "schema_name": "sales", "table_name": "orders"},
        {"id": 8, "source_id": SRC, "schema_name": "other", "table_name": "orders"},
    ]
    await _call(state, "restore.orders", {"version": 1})
    assert written == [{"table_id": 7, "table_name": "orders", "source_id": SRC}]
    await _call(state, "expire_snapshots.events", {})  # not registered: nothing is held of it
    assert len(written) == 1


# --- as a command ----------------------------------------------------------------------------------


def _command(**over) -> dict:
    return {
        "name": "tidy",
        "source_id": SRC,
        "schema_name": "sales",
        "function_name": "vacuum.orders",
        "impl_kind": "source_operation",
        "kind": "mutation",
        "arguments": [
            {"name": "retain_hours", "type": "integer", "default": None},
            {"name": "dry_run", "type": "boolean", "default": None},
        ],
        **over,
    }


def _held_by(state, role: str) -> None:
    fn = _command(writable_by=["dev"], visible_to=["dev"])
    state.tracked_functions = {fn["name"]: fn}
    state.roles = {
        role: {"id": role, "capabilities": ["write", "command_execution"], "domain_access": ["*"]}
    }


async def test_a_role_that_holds_the_command_runs_it(state):
    from provisa.api.data.action_exec import invoke_tracked_function

    _held_by(state, "dev")
    await invoke_tracked_function("tidy", {"retain_hours": 200}, state, "dev")
    assert state.source_pools.ran == ["VACUUM `sales`.`orders` RETAIN 200 HOURS"]


async def test_a_role_without_the_grant_is_refused(state):
    from provisa.api.data.action_exec import invoke_tracked_function

    _held_by(state, "guest")
    with pytest.raises(ApiError) as refused:
        await invoke_tracked_function("tidy", {}, state, "guest")
    assert (refused.value.status_code, refused.value.code) == (404, "functions.unknown_command")
    assert state.source_pools.statements == []


async def test_arguments_by_position_are_read_by_the_types_the_command_declares(state):
    """SQL passes a call's arguments as literals by position: a typed one is its text as written,
    a JSON one the JSON it spells."""
    fn = _command(
        function_name="expire_snapshots.events",
        arguments=[
            {"name": "older_than", "type": "timestamp", "default": None},
            {"name": "snapshot_ids", "type": "json", "default": None},
        ],
    )
    await dispatch_function(fn, {"a0": "2026-01-02", "a1": "[4]"}, state, "dev")
    assert state.source_pools.ran == [
        "CALL `system`.`expire_snapshots`(`table` => '`sales`.`events`', "
        "`older_than` => TIMESTAMP '2026-01-02 00:00:00+00:00', "
        "`snapshot_ids` => ARRAY(CAST('4' AS BIGINT)))"
    ]


def test_a_view_that_calls_one_is_refused():
    commands = {"tidy": _command()}
    with pytest.raises(ValueError, match="calls tidy, which writes"):
        ops.refuse_writes_in_definition("SELECT * FROM tidy(200, false)", commands, "view v")
