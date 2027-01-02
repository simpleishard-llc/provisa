# Copyright (c) 2026 Kenneth Stott
# Canary: 248ea8fb-a398-4f0b-ab4f-40de9220c693
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An update of a table keeps every setting it leaves out, its modeling role and history first
(REQ-1320, REQ-1361); clearing one is an explicit value. Through the admin API as a client sends
it, and through a remote source's refresh, which states only what the source decides."""

# Requirements: REQ-1320, REQ-1361

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select, update

from provisa.api import app as appmod
from provisa.api.admin.schema import admin_schema  # before ``plane`` replaces the pool it takes
from provisa.core.schema_org import registered_tables, table_columns
from provisa.entities.crosswalk import COLUMNS as CROSSWALK_COLUMNS
from tests.unit.gate_identity import serve_every_column
from tests.unit.test_data_steward_domain_scope import (  # the real-database harness
    _info,
    plane,  # noqa: F401  (fixture)
)

UPDATE = (
    "mutation Save($input: TableInput!) "
    "{ updateTable(input: $input) { success message code params } }"
)

COLUMNS = [
    {"name": "id", "visibleTo": [], "dataType": "varchar"},
    {"name": "email", "visibleTo": [], "dataType": "varchar"},
    {"name": "amount", "visibleTo": [], "dataType": "integer"},
]

#: Every stored setting of a table that an update may leave out, at a value that is no default.
TABLE_SETTINGS: dict[str, Any] = {
    "alias": "sales_orders",
    "description": "Orders.",
    "watermark_column": "id",
    "unique_constraints": [{"name": "uq", "columns": ["email"]}],
    "landing_filter": "amount > 0",
    "read_wait": 7,
    "freshness_gate": True,
    "log": {"kind": "usage", "describes": None, "mapping": {}},
    "load_protected": False,
    "off_peak_window": "01:00-05:00",
    "off_peak_tz": "UTC",
    "probe_query": "SELECT 1",
    "probe_type": "scalar",
    "mv_refresh_interval": 900,
    "mv_debounce_quiet": 2.0,
    "mv_debounce_max_delay": 9.0,
    "push_debounce_quiet": 3.0,
    "push_debounce_max_delay": 8.0,
    "mv_consistency": "distributed",
    "mv_hold_on_failing_checks": True,
    "mv_persist": "append",
    "mv_primary_key": ["id"],
    "mv_rebuild_every": 3600,
    "mv_calendar": "us",
    "mv_grain": "monthly",
    "mv_allowed_lateness": 4.0,
    "mv_expected_events": ["invoices"],
    "mv_business_day_grain": True,
    "modeling_role": "fact",
    "modeling_history": "snapshot",
    "enable_aggregates": False,
    "enable_group_by": True,
    "live": {
        "strategy": "poll",
        "watermark_column": "id",
        "poll_interval": 30,
        "kafka": None,
        "query_id": "q",
        "outputs": [
            {
                "type": "kafka",
                "topic": "t",
                "key_column": "id",
                "bootstrap_servers": "b:9092",
                "role": "sales_role",
            }
        ],
    },
    "delta": {
        "query": "SELECT {{fields}} FROM public.orders WHERE id > $wm",
        "apply": "append",
        "deletes": "none",
        "tombstone_column": None,
        "rebuild_every": 60,
    },
}

COLUMN_SETTINGS: dict[str, Any] = {
    "alias": "order_id",
    "description": "The order.",
    "path": "payload.id",
    "is_primary_key": True,
    "scope": "listed",
}

MASK = {"type": "constant", "pattern": None, "replace": None, "value": "x", "precision": None}


@pytest.fixture(autouse=True)
def _served(monkeypatch):
    """Every column is served here: which ones a caller may read is REQ-2152's own tests."""
    serve_every_column(monkeypatch)


@pytest.fixture
def editor(plane, monkeypatch):  # noqa: F811
    from provisa.api.admin import _table_ops

    async def _settled(*_a: Any) -> None:
        return None

    # The columns' types are stored; this store has no live source to settle them against.
    monkeypatch.setattr(_table_ops, "_settle_nested_columns", _settled)
    roles = dict(appmod.state.roles)
    roles["table_editor"] = {
        "capabilities": [
            "table_registration",
            "view_governance",
            "masking_config",
            "column_grant",
            "sensitive_data",
        ],
        "domain_access": ["sales"],
    }
    monkeypatch.setattr(appmod.state, "roles", roles, raising=False)
    return plane


async def _store(editor, table: dict[str, Any], column: dict[str, Any] | None = None) -> None:
    table_id = editor.ids["orders"]
    async with editor.db.acquire() as conn:
        if table:
            await conn.execute_core(
                update(registered_tables).where(registered_tables.c.id == table_id).values(**table)
            )
        if column:
            await conn.execute_core(
                update(table_columns)
                .where(table_columns.c.table_id == table_id, table_columns.c.column_name == "id")
                .values(**column)
            )


async def _row(editor) -> dict[str, Any]:
    async with editor.db.acquire() as conn:
        row = (
            await conn.execute_core(
                select(registered_tables).where(registered_tables.c.id == editor.ids["orders"])
            )
        ).one()
    return dict(row._mapping)


async def _column(editor, name: str = "id") -> dict[str, Any]:
    async with editor.db.acquire() as conn:
        row = (
            await conn.execute_core(
                select(table_columns).where(
                    table_columns.c.table_id == editor.ids["orders"],
                    table_columns.c.column_name == name,
                )
            )
        ).one()
    return dict(row._mapping)


async def _save(editor, *, table: str = "orders", **given: Any) -> Any:
    """The answer to the ``updateTable`` a client sends naming the table's address, its columns
    and ``given``, and nothing else."""
    from provisa.api.mcp.table_edit import read_table

    sent = {
        "version": (await read_table(editor.ids[table])).version,
        "sourceId": "pg",
        "domainId": "sales",
        "schemaName": "public",
        "tableName": "orders",
        "columns": COLUMNS,
        **given,
    }
    answer = await admin_schema.execute(
        UPDATE, variable_values={"input": sent}, context_value=_info("table_editor").context
    )
    for error in answer.errors or ():
        raise error.original_error or error
    assert answer.data is not None
    return answer.data["updateTable"]


async def _saved(editor, **given: Any) -> None:
    result = await _save(editor, **given)
    assert result["success"] is True, result


async def test_an_update_that_leaves_the_role_and_its_history_out_keeps_them(editor):
    await _store(editor, {"modeling_role": "dimension", "modeling_history": "scd2"})
    await _saved(editor, description="edited")
    row = await _row(editor)
    assert row["description"] == "edited"
    assert (row["modeling_role"], row["modeling_history"]) == ("dimension", "scd2")


async def test_a_role_and_history_given_as_null_are_cleared(editor):
    await _store(editor, {"modeling_role": "dimension", "modeling_history": "scd2"})
    await _saved(editor, modelingRole=None, modelingHistory=None)
    row = await _row(editor)
    assert (row["modeling_role"], row["modeling_history"]) == (None, None)


async def test_an_update_keeps_every_table_setting_it_leaves_out(editor):
    await _store(editor, TABLE_SETTINGS)
    await _saved(editor)
    row = await _row(editor)
    assert {name: row[name] for name in TABLE_SETTINGS} == TABLE_SETTINGS


async def test_an_update_keeps_every_column_setting_it_leaves_out(editor):
    await _store(editor, {}, {**COLUMN_SETTINGS, "masks": [{"to": None, "mask": MASK}]})
    await _saved(editor)
    after = await _column(editor)
    assert {name: after[name] for name in COLUMN_SETTINGS} == COLUMN_SETTINGS
    assert [(e["to"], e["mask"]) for e in after["masks"]] == [(None, MASK)]


async def test_an_update_keeps_a_columns_fake_it_leaves_out(editor):
    await _store(editor, {}, {"fake": "word()", "fake_stable": True})
    await _saved(editor)
    after = await _column(editor)
    assert (after["fake"], after["fake_stable"]) == ("word()", True)


async def test_a_columns_epoch_unit_is_kept_while_its_type_is(editor):
    await _store(editor, {}, {"data_type": "timestamp", "epoch_unit": "ms"})
    left_out = [{"name": c["name"], "visibleTo": []} for c in COLUMNS]
    await _saved(editor, columns=left_out)  # the type is left out too, and kept
    after = await _column(editor)
    assert (after["data_type"], after["epoch_unit"]) == ("timestamp", "ms")
    await _saved(editor)  # sends another type: the unit was the old one's
    after = await _column(editor)
    assert (after["data_type"], after["epoch_unit"]) == ("varchar", None)


async def test_a_measured_size_is_declared_only_when_the_save_says_so(editor):
    """REQ-826, A MEASURED SIZE CAN BE DECLARED: saving the column unchanged does not declare it."""
    from provisa.api.mcp.table_edit import read_table

    async def _measured() -> str | None:
        table = await read_table(editor.ids["orders"])
        return next(c.measured_type for c in table.columns if c.column_name == "id")

    def _id(**stated: Any) -> list[dict[str, Any]]:
        return [{**COLUMNS[0], "dataType": "numeric(38,2)", **stated}, *COLUMNS[1:]]

    await _store(editor, {}, {"data_type": "numeric(38,2)", "native_type": "numeric"})
    assert await _measured() == "numeric(38,2)"
    await _saved(editor, columns=_id())
    assert await _measured() == "numeric(38,2)"
    await _saved(editor, columns=_id(declareSize=True))
    assert await _measured() is None
    assert (await _column(editor))["data_type"] == "numeric(38,2)"
    await _saved(editor, columns=_id())
    assert await _measured() is None


async def test_declaring_a_size_the_type_does_not_give_is_refused_by_name(editor):
    result = await _save(
        editor, columns=[{**COLUMNS[0], "dataType": "numeric", "declareSize": True}, *COLUMNS[1:]]
    )
    assert (result["success"], result["code"]) == (False, "schema.declared_size_missing")
    assert result["params"] == {"column": "id"}


async def test_values_given_as_null_are_cleared(editor):
    await _store(
        editor,
        {"alias": "sales_orders", "description": "Orders.", "landing_filter": "amount > 0"},
        {"alias": "order_id", "description": "The order."},
    )
    await _saved(
        editor,
        alias=None,
        description=None,
        landingFilter=None,
        columns=[{**COLUMNS[0], "alias": None, "description": None}, *COLUMNS[1:]],
    )
    row, column = await _row(editor), await _column(editor)
    assert (row["alias"], row["description"], row["landing_filter"]) == (None, None, None)
    assert (column["alias"], column["description"]) == (None, None)


async def test_a_setting_that_takes_no_null_is_refused_by_name(editor):
    result = await _save(editor, enableAggregates=None)
    assert result["success"] is False
    assert (result["code"], result["params"]) == (
        "schema.table_setting_null",
        {"setting": "enableAggregates"},
    )


# --- REQ-2281 (amended 2026-12-24): the mark of an MDM mapping -------------------------------------

CANONICAL = [{"name": c, "visibleTo": [], "dataType": "varchar"} for c in CROSSWALK_COLUMNS]


async def test_the_mark_is_saved_with_the_table_and_kept_by_an_update_that_leaves_it_out(editor):
    await _saved(editor, columns=CANONICAL, mdmMapping=True)
    assert (await _row(editor))["mdm_mapping"] is True
    await _saved(editor, columns=CANONICAL, description="edited")
    assert (await _row(editor))["mdm_mapping"] is True
    await _saved(editor, columns=CANONICAL, mdmMapping=False)
    assert (await _row(editor))["mdm_mapping"] is False


async def test_the_mark_goes_by_the_names_sql_serves(editor):
    renamed = [{**CANONICAL[0], "name": "entity_type", "alias": "entity"}, *CANONICAL[1:]]
    await _saved(editor, columns=renamed, mdmMapping=True)
    assert (await _row(editor))["mdm_mapping"] is True


@pytest.mark.parametrize("missing", CROSSWALK_COLUMNS)
async def test_a_mark_on_a_table_missing_a_column_is_refused_naming_it(editor, missing):
    result = await _save(
        editor, columns=[c for c in CANONICAL if c["name"] != missing], mdmMapping=True
    )
    assert (result["success"], result["code"]) == (False, "entity.mdm_mapping_missing_column")
    assert result["params"] == {
        "table": "sales.orders",
        "missing": missing,
        "columns": "entity, master_id, source, table, columns, keys",
    }
    assert (await _row(editor))["mdm_mapping"] is False


async def test_a_marked_table_does_not_lose_a_canonical_column(editor):
    await _saved(editor, columns=CANONICAL, mdmMapping=True)
    result = await _save(editor, columns=CANONICAL[:-1])
    assert (result["code"], result["params"]["missing"]) == (
        "entity.mdm_mapping_missing_column",
        "keys",
    )


async def test_the_mark_takes_no_null(editor):
    result = await _save(editor, mdmMapping=None)
    assert (result["code"], result["params"]) == (
        "schema.table_setting_null",
        {"setting": "mdmMapping"},
    )


async def test_an_agent_that_edits_a_marked_table_sends_the_mark_back(editor):
    from provisa.api.mcp.table_edit import read_table

    await _saved(editor, columns=CANONICAL, mdmMapping=True)
    assert (await read_table(editor.ids["orders"])).mdm_mapping is True


# --- a view's definition: its SQL, or the metrics it is composed of -------------------------------

SPEC = {"metrics": ["revenue"], "dimensions": ["email"], "filters": []}
SQL = "SELECT id, email, amount FROM sales.invoices"


async def test_an_update_that_leaves_a_views_definition_out_keeps_it(editor, monkeypatch):
    from provisa.api.admin import _table_ops

    async def _typed(_conn: Any, _sql: str, columns: list) -> tuple[list, None]:
        return columns, None

    monkeypatch.setattr(_table_ops, "_ensure_view_column_types", _typed)
    await _store(editor, {"view_sql": SQL, "view_metrics": SPEC})
    await _saved(editor, description="edited")
    row = await _row(editor)
    assert (row["view_sql"], row["view_metrics"]) == (SQL, SPEC)
    # The table form sends the SQL the metrics were compiled to, as it read it.
    await _saved(editor, viewSql=SQL)
    assert (await _row(editor))["view_metrics"] == SPEC
    # SQL of its own is refused: the metrics write the view's (REQ-2281, A GENERATED VIEW'S SQL IS
    # NOT EDITED; tests/unit/test_generated_view_sql.py).
    other = "SELECT id, email, amount FROM sales.invoices WHERE amount > 1"
    refused = await _save(editor, viewSql=other)
    assert (refused["success"], refused["code"]) == (False, "schema.view_sql_from_metrics")
    row = await _row(editor)
    assert (row["view_sql"], row["view_metrics"]) == (SQL, SPEC)


async def test_metrics_given_to_a_view_replace_its_sql_with_what_they_compile_to(
    editor, monkeypatch
):
    from provisa.api.admin import _metric_views

    compiled = "SELECT email FROM sales.invoices GROUP BY email"

    async def _compile(_conn: Any, _spec: Any) -> str:
        return compiled

    monkeypatch.setattr(_metric_views, "compile_view_metrics_sql", _compile)
    await _store(editor, {"view_sql": SQL})
    await _saved(editor, viewMetrics=SPEC)
    row = await _row(editor)
    assert (row["view_sql"], row["view_metrics"]) == (compiled, SPEC)


# --- a remote source's refresh --------------------------------------------------------------------

#: What an admin sets on a remote table and its source says nothing about.
ADMIN_SET = {
    "alias": "people",
    "modeling_role": "dimension",
    "modeling_history": "scd2",
    "cache_ttl": 60,
    "landing_filter": "id > 0",
    "enable_group_by": True,
    "live": TABLE_SETTINGS["live"],
}


async def _remote_row(db, table_name: str) -> dict[str, Any]:
    async with db.acquire() as conn:
        row = (
            await conn.execute_core(
                select(registered_tables).where(registered_tables.c.table_name == table_name)
            )
        ).one()
    return dict(row._mapping)


async def _admin_sets(db, table_name: str) -> None:
    async with db.acquire() as conn:
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.table_name == table_name)
            .values(**ADMIN_SET, description="Ours.")
        )


async def test_a_graphql_sources_refresh_keeps_what_an_admin_set_on_its_table(editor):
    from provisa.api.admin.graphql_remote_router import _upsert_tables_to_semantic_layer
    from provisa.api.admin.read_rights import SERVICE_READER

    listed = [
        {
            "name": "staff",
            "description": "The remote's.",
            "columns": [{"name": "id", "type": "integer"}],
            "type_fields": ["id"],
        }
    ]
    await _upsert_tables_to_semantic_layer("pg", "sales", listed, editor.db, SERVICE_READER)
    assert (await _remote_row(editor.db, "staff"))["description"] == "The remote's."
    await _admin_sets(editor.db, "staff")
    await _upsert_tables_to_semantic_layer("pg", "sales", listed, editor.db, SERVICE_READER)
    row = await _remote_row(editor.db, "staff")
    assert {name: row[name] for name in ADMIN_SET} == ADMIN_SET
    assert row["description"] == "Ours."


async def test_a_grpc_sources_refresh_keeps_what_an_admin_set_on_its_table(editor):
    from types import SimpleNamespace

    from provisa.api.admin import grpc_remote_router as router

    query = SimpleNamespace(
        service="Staff",
        method="ListStaff",
        full_method_path="/hr.Staff/ListStaff",
        columns=[SimpleNamespace(name="id", type="integer", object_fields=[])],
        input_fields=[],
        by_keys={},
    )

    async def _refresh(registered: Any) -> None:
        async with editor.db.acquire() as conn:
            await router._register_schema("pg", [query], conn, "ns", "sales", registered)

    await _refresh(None)
    name = router.query_table_name("ns", query)
    await _admin_sets(editor.db, name)
    async with editor.db.acquire() as conn:
        table_id = (await _remote_row(editor.db, name))["id"]
        await conn.execute_core(
            update(table_columns)
            .where(table_columns.c.table_id == table_id)
            .values(alias="staff_id", masks=[{"to": None, "mask": {**MASK, "value": None}}])
        )
        registered = await router.registered_query_tables(conn, "pg")
    await _refresh(registered)
    row = await _remote_row(editor.db, name)
    assert {n: row[n] for n in ADMIN_SET} == ADMIN_SET
    assert row["description"] == "Ours."
    async with editor.db.acquire() as conn:
        column = (
            await conn.execute_core(
                select(table_columns).where(table_columns.c.table_id == table_id)
            )
        ).one()
    assert column.alias == "staff_id"
    assert [e["mask"] for e in column.masks] == [{**MASK, "value": None}]


LOG = {
    "kind": "query",
    "describes": "pg",
    "mapping": {
        "executed_at": "id",
        "statement_text": {"column": "email", "pattern": "^statement: (.*)$"},
    },
}


async def test_a_table_is_said_to_be_a_log_kept_when_left_out_and_cleared_by_null(editor):
    """REQ-2451: kind, describes and the mapping are the table's own."""
    await _saved(editor, log=LOG)
    assert (await _row(editor))["log"] == LOG
    await _saved(editor)
    assert (await _row(editor))["log"] == LOG
    await _saved(editor, log=None)
    assert (await _row(editor))["log"] is None


@pytest.mark.parametrize(
    ("given", "says"),
    [
        ({"describes": None}, "names the registered source it describes"),
        ({"describes": "nope"}, "no source nope is registered"),
        ({"mapping": {**LOG["mapping"], "db_user": "who"}}, "columns the table has not: who"),
        ({"mapping": {**LOG["mapping"], "colour": "id"}}, "a statement has no colour"),
    ],
)
async def test_a_log_a_table_cannot_be_is_refused_by_name(editor, given, says):
    result = await _save(editor, log={**LOG, **given})
    assert (result["success"], result["code"]) == (False, "schema.table_log_invalid")
    assert says in result["message"]
    assert (await _row(editor))["log"] is None
