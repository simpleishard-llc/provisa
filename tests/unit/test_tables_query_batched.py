# Copyright (c) 2026 Kenneth Stott
# Canary: 1d6f0b9e-52c7-4a38-9e14-c08b7f35d2a6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Tables page's own query (TablesQuery) reads what its tables' fields need once per request,
not once per table (REQ-016): their sources (refreshPolicySummary), the data-quality checkers
(qualityCheckers) and the keys their views project. Read table by table, the
reload after a save of a model of about 330 tables took 9 to 15 s, with the Save button up.

Against a control plane of its own (embedded PostgreSQL), through the admin schema."""

# Requirements: REQ-016, REQ-1143, REQ-1443, REQ-1163, REQ-2141

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import event, insert, update

from provisa.api.admin import _table_ops, schema_helpers, schema_query
from provisa.api.admin.schema import admin_schema
from provisa.compiler.sql_types import TableMeta
from provisa.core.schema_org import domains, registered_tables, sources, table_columns
from provisa.dq.results import RESULT_FIELDS, results_sa_table
from provisa.dq.scan import ensure_relation
from provisa.federation.replica_hot import HotCounts

pytestmark = pytest.mark.unit

_DOCUMENT = (
    Path(__file__).resolve().parents[2] / "provisa-ui" / "src" / "hooks" / "admin.graphql"
).read_text()

#: One source type each, the tables spread over them.
_SOURCE_TYPES = ("postgresql", "iceberg", "mysql", "sqlite", "parquet")

_COLUMNS = (("id", "integer"), ("name", "text"))

_STEWARD = {
    "id": "steward",
    "capabilities": ["table_registration", "view_governance"],
    "domain_access": ["*"],
    "own_domain_access": ["*"],
    "acting_chain": ["steward"],
}


def _tables_query() -> str:
    """TablesQuery as the UI sends it, with the fragments it spreads."""
    definitions = re.split(r"(?m)^(?=(?:query|mutation|fragment|subscription) )", _DOCUMENT)
    named = {m.group(1): d for d in definitions if (m := re.match(r"\w+ (\w+)", d))}
    wanted, out = ["TablesQuery"], []
    while wanted:
        text = named.pop(wanted.pop(), None)
        if text is not None:
            out.append(text)
            wanted += re.findall(r"\.\.\.(\w+)", text)
    return "\n".join(out)


async def _plane(control_plane: Any, monkeypatch: pytest.MonkeyPatch, count: int) -> Any:
    """``count`` tables over five sources, every eleventh with no compiled TableMeta. Every tenth is
    a view projecting the key of the table before it (t10's name column retired, t30's table
    withdrawn), every twentieth of the view ten before it. Three checkers scan two tables."""
    import provisa.api.app as appmod
    from provisa.federation.engine import build_engine

    database = control_plane.org()
    rows: list[dict[str, Any]] = []
    metas: dict[str, TableMeta] = {}
    path_map: dict[str, dict[str, str]] = {}
    source_types = {f"s{i}": t for i, t in enumerate(_SOURCE_TYPES)}
    with database.engine.begin() as c:
        c.execute(insert(domains).values(id="sales"))
        for source_id, source_type in source_types.items():
            c.execute(insert(sources).values(id=source_id, type=source_type))
        c.execute(insert(sources).values(id="dq", type="soda"))
        for i in range(1, count + 1):
            view = i % 10 == 0
            row = {
                "id": i,
                "source_id": "s0" if view else f"s{i % len(source_types)}",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": f"t{i}",
                "cache_ttl": 60 if i % 3 == 0 else None,
                "replicate": {0: None, 1: 0, 2: 5, 3: -1}[i % 4],
                "view_sql": f"SELECT id, name FROM t{i - (10 if i % 20 == 0 else 1)}"
                if view
                else None,
            }
            c.execute(insert(registered_tables).values(**row, withdrawn=i == 29))
            columns = [
                {
                    "column_name": name,
                    "visible_to": ["analyst"],
                    "data_type": data_type,
                    "is_primary_key": name == "id" and not view,
                    "native_filter_type": None,
                }
                for name, data_type in _COLUMNS
            ]
            c.execute(
                insert(table_columns),
                [
                    {"table_id": i, **col, "retired": i == 10 and col["column_name"] == "name"}
                    for col in columns
                ],
            )
            rows.append({**row, "columns": columns})
            if i % 11:
                metas[f"sales__t{i}"] = TableMeta(
                    table_id=i,
                    field_name=f"sales__t{i}",
                    type_name=f"SalesT{i}",
                    source_id=row["source_id"],
                    catalog_name=row["source_id"],
                    schema_name="public",
                    table_name=f"t{i}",
                    domain_id="sales",
                )
                path_map[f"sales__t{i}"] = {
                    k: row[k] for k in ("domain_id", "schema_name", "table_name")
                }
        for n, target in enumerate((1, 1, 2)):
            c.execute(
                insert(registered_tables).values(
                    id=count + 1 + n,
                    source_id="dq",
                    domain_id="sales",
                    schema_name="main",
                    table_name=f"check{n}_dq",
                    alias=f"check{n}",
                    dq_contract=f"dataset: provisa/sales/t{target}\nchecks:\n  - row_count:\n",
                    cache_ttl=600,
                )
            )
    scanned = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    async with database.acquire() as conn:
        for n in range(3):
            await ensure_relation(conn, f"check{n}_dq")
        await conn.execute_core_many(
            results_sa_table("check0_dq").insert(),
            [
                {
                    **dict.fromkeys(RESULT_FIELDS),
                    "scan_id": "one",
                    "scan_time": scanned,
                    "check_name": check,
                    "outcome": outcome,
                }
                for check, outcome in (("row_count", "pass"), ("freshness", "warn"))
            ],
        )

    async def _pool() -> Any:
        return database

    for module in (schema_query, schema_helpers, _table_ops):
        monkeypatch.setattr(module, "_get_pool", _pool)
    context = SimpleNamespace(
        tables=metas,
        physical_to_sql={(m.table_id, name): name for m in metas.values() for name, _t in _COLUMNS},
    )
    for name, value in (
        ("model_db", database),
        ("openapi_specs", {}),
        ("api_endpoints", {}),
        ("graphql_remote_sources", {}),
        ("federation_engine", SimpleNamespace(engine=build_engine("duckdb"))),
        ("config", SimpleNamespace(graphql_remote=SimpleNamespace(max_rows=1000))),
        ("bitemporal_view_reads", {}),
        ("tables", rows),
        ("source_types", {**source_types, "dq": "soda"}),
        ("view_context", context),
        ("contexts", {"steward": context}),
        ("roles", {"steward": _STEWARD}),
        ("role_build_inputs", {"withdrawn_tables": []}),
        ("view_path_map", path_map),
        ("names_table", None),
        ("hot_counts", HotCounts(None)),
    ):
        monkeypatch.setattr(appmod.state, name, value, raising=False)
    return database


@contextmanager
def _statements(database: Any):
    """The statements run on ``database`` within the block."""
    ran: list[str] = []

    def _on(_conn, _cursor, statement, *_rest) -> None:
        ran.append(statement)

    event.listen(database.engine, "before_cursor_execute", _on)
    try:
        yield ran
    finally:
        event.remove(database.engine, "before_cursor_execute", _on)


@pytest.fixture
def planes(embedded_postgres: Any, control_plane_template: str) -> Iterator[Callable[[], Any]]:
    """A new control plane at each call, all dropped afterwards."""
    from tests.pg_control_plane import clone

    made: list[Any] = []

    def _new() -> Any:
        made.append(clone(embedded_postgres, control_plane_template))
        return made[-1]

    yield _new
    for plane in made:
        plane.close()


def _caller() -> dict[str, Any]:
    """The context of a request acting as the steward, in a deployment with no auth provider."""
    identity = SimpleNamespace(user_id="anonymous", roles=["steward"], acting_roles=["steward"])
    return {"request": SimpleNamespace(state=SimpleNamespace(identity=identity, role="steward"))}


async def _asked(context: dict[str, Any]) -> list[dict[str, Any]]:
    answered = await admin_schema.execute(_tables_query(), context_value=context)
    assert answered.errors is None, answered.errors
    assert answered.data is not None
    return answered.data["tables"]


@pytest.mark.parametrize("context", [{}, _caller()], ids=["process", "steward"])
async def test_the_statements_run_do_not_grow_with_the_tables(
    planes: Callable[[], Any], monkeypatch: pytest.MonkeyPatch, context: dict[str, Any]
) -> None:
    ran: dict[int, list[str]] = {}
    for count in (40, 120):
        database = await _plane(planes(), monkeypatch, count)
        with _statements(database) as ran[count]:
            answered = await _asked(context)
        assert len(answered) > count * 0.8
    assert len(ran[120]) == len(ran[40]), (len(ran[40]), len(ran[120]))


async def _alone(database: Any) -> list[dict[str, Any]]:
    """The ``tables`` answer with every table read by itself: nothing shared between them."""
    together = schema_query._fetch_table_with_columns

    async def _by_itself(conn: Any, row: Any, tables: Any, deploys: bool, _listing: Any) -> Any:
        return await together(conn, row, tables, deploys, None)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(schema_query, "_fetch_table_with_columns", _by_itself)
        with _statements(database) as ran:
            answered = await _asked(_caller())
    assert len(ran) > 5 * len(answered)  # each table did read its own
    return answered


async def test_the_answer_is_each_tables_own(
    planes: Callable[[], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    database = await _plane(planes(), monkeypatch, 40)
    answered = await _asked(_caller())
    assert answered == await _alone(database)

    # What the shared reads decide, on the tables that exercise them.
    by_name = {t["tableName"]: t for t in answered}
    assert "t29" not in by_name and "t11" not in by_name  # withdrawn; not served
    assert by_name["t1"]["dqDataset"] == "provisa/sales/t1"
    assert by_name["t1"]["graphqlFieldName"] == "sales__t1"
    assert [
        (c["tableName"], c["outcome"], c["scanTime"] is not None)
        for c in by_name["t1"]["qualityCheckers"]
    ] == [("check0", "warn", True), ("check1", None, False)]
    assert [c["tableName"] for c in by_name["t2"]["qualityCheckers"]] == ["check2"]
    assert by_name["t3"]["qualityCheckers"] == []
    assert (by_name["t1"]["timeTravel"], by_name["t2"]["timeTravel"]) == ("snapshot", None)
    assert all(t["refreshPolicySummary"] is not None for t in answered)
    # Views: over a table (t10), over a view (t20), over a withdrawn table (t30).
    for view, columns in (("t10", ["id"]), ("t20", ["id", "name"]), ("t30", ["id", "name"])):
        assert [(c["columnName"], c["isProjectedKey"]) for c in by_name[view]["columns"]] == [
            (c, c == "id") for c in columns
        ]


async def test_a_source_the_policy_cannot_read_fails_its_own_tables_alone(
    planes: Callable[[], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sources are read together, and a source whose type no policy knows is still an error of
    its tables' summaries, not of the others'."""
    database = await _plane(planes(), monkeypatch, 10)
    with database.engine.begin() as c:
        c.execute(update(sources).where(sources.c.id == "s1").values(type="nonesuch"))
    answered = await admin_schema.execute(
        "{ tables { sourceId refreshPolicySummary { text } } }", context_value=_caller()
    )
    assert answered.data is not None and answered.errors is not None
    unread = {t["sourceId"] for t in answered.data["tables"] if t["refreshPolicySummary"] is None}
    assert unread == {"s1"}
    assert len(answered.errors) == sum(t["sourceId"] == "s1" for t in answered.data["tables"])
    assert all("nonesuch" in str(e) for e in answered.errors)
