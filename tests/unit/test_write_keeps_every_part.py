# Copyright (c) 2026 Kenneth Stott
# Canary: b7d25e90-4c18-4a6f-93ed-5f0a81c7d326
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An UPDATE or DELETE reaches its source with every condition it is written with, or is refused
naming the part that does not (REQ-2074). Each statement is sent over HTTP, pgwire, Flight and MCP
to a real DuckDB file, whose rows are then read back."""

# Requirements: REQ-2074

from __future__ import annotations

from typing import Any

import adbc_driver_flightsql.dbapi as flightsql
import adbc_driver_manager
import pytest
import sqlglot

from provisa.compiler.definitions import NotAvailableHere
from tests.unit.test_sql_endpoint_governance import sql_client  # noqa: F401  # a fixture
from tests.unit.test_statements_served_over_http import (
    _Fronts,
    fronts,  # noqa: F401  # a fixture
    org,  # noqa: F401  # a fixture
)

_T = "public.people"
_ONE = "(SELECT 1 AS id)"
_JOINED = "a table joined to the one it writes"
_OUTER = "a RIGHT, FULL or NATURAL join in its "

#: Statements holding a part that is not carried, and the part the refusal names.
_REFUSED = {
    f"DELETE FROM {_T} AS a JOIN {_ONE} AS b ON a.id = b.id": _JOINED,
    f"DELETE FROM {_T} AS a LEFT JOIN {_ONE} AS b ON a.id = b.id WHERE b.id IS NULL": _JOINED,
    f"DELETE FROM {_T} AS a NATURAL JOIN {_ONE} AS b": _JOINED,
    f"DELETE FROM {_T} AS a, {_ONE} AS b WHERE a.id = b.id": _JOINED,
    f"DELETE FROM {_T} AS a CROSS JOIN LATERAL (SELECT 1 WHERE a.id = 1) AS b": _JOINED,
    f"DELETE a FROM {_T} AS a JOIN {_ONE} AS b ON a.id = b.id": "DELETE naming its tables before FROM",
    f"DELETE FROM {_T} AS a USING {_ONE} AS b RIGHT JOIN {_ONE} AS c ON b.id = c.id "
    "WHERE a.id = c.id": f"{_OUTER}USING",
    f"DELETE FROM {_T} AS a USING {_ONE} AS b NATURAL JOIN {_ONE} AS c WHERE a.id = b.id": (
        f"{_OUTER}USING"
    ),
    f"DELETE FROM {_T} ORDER BY id LIMIT 1": "ORDER BY",
    f"DELETE FROM {_T} WHERE id > 0 LIMIT 1": "LIMIT",
    f"DELETE FROM {_T} WHERE id > 0 FETCH FIRST 1 ROW ONLY": "LIMIT",
    f"DELETE FROM {_T} WHERE id IN (SELECT 1 UNION ALL SELECT 2) LIMIT 1": "LIMIT",
    f"DELETE FROM ONLY {_T}": "ONLY",
    f"DELETE FROM {_T} TABLESAMPLE (10)": "TABLESAMPLE",
    f"DELETE FROM {_T} PARTITION (p0)": "PARTITION",
    f"DELETE FROM {_T} FOR SYSTEM_TIME AS OF '2020-01-01'": "AS OF",
    f"WITH w AS (DELETE FROM {_T} AS a JOIN {_ONE} AS b ON a.id = b.id RETURNING a.id) "
    "SELECT id FROM w": _JOINED,
    f"UPDATE {_T} AS a JOIN {_ONE} AS b ON a.id = b.id SET region = 'new'": _JOINED,
    f"UPDATE {_T} AS a, {_ONE} AS b SET region = 'new' WHERE a.id = b.id": _JOINED,
    f"UPDATE {_T} AS a SET region = 'new' FROM {_ONE} AS b FULL JOIN {_ONE} AS c ON b.id = c.id "
    "WHERE a.id = c.id": f"{_OUTER}FROM",
    f"UPDATE {_T} SET region = 'new' ORDER BY id LIMIT 1": "ORDER BY",
    f"UPDATE {_T} SET region = 'new' WHERE id > 0 LIMIT 1": "LIMIT",
    f"UPDATE ONLY {_T} SET region = 'new'": "ONLY",
    f"UPDATE {_T} TABLESAMPLE (10) SET region = 'new'": "TABLESAMPLE",
    f"UPDATE {_T} PARTITION (p0) SET region = 'new'": "PARTITION",
    # On a table it reads: without the part that table matches more rows, which are written.
    f"DELETE FROM {_T} AS a USING ONLY {_T} AS b WHERE a.id = b.id": "ONLY on 'people'",
    f"DELETE FROM {_T} WHERE id IN (SELECT id FROM ONLY {_T})": "ONLY on 'people'",
    f"WITH k AS (SELECT id FROM ONLY {_T}) DELETE FROM {_T} AS a USING k WHERE a.id = k.id": (
        "ONLY on 'people'"
    ),
    f"WITH k AS (SELECT id FROM ONLY {_T}), w AS (DELETE FROM {_T} AS a USING k "
    "WHERE a.id = k.id RETURNING a.id) SELECT id FROM w": "ONLY on 'people'",
    f"DELETE FROM {_T} WHERE id IN (SELECT id FROM {_T} FOR SYSTEM_TIME AS OF '2020-01-01')": (
        "AS OF on 'people'"
    ),
    f"DELETE FROM {_T} WHERE id IN (SELECT id FROM {_T} TABLESAMPLE SYSTEM (10))": (
        "TABLESAMPLE on 'people'"
    ),
    f"DELETE FROM {_T} WHERE id IN (SELECT id FROM {_T} PARTITION (p0))": "PARTITION",
    f"UPDATE {_T} AS a SET region = 'new' FROM ONLY {_T} AS b WHERE a.id = b.id": (
        "ONLY on 'people'"
    ),
    f"MERGE INTO ONLY {_T} AS a USING {_ONE} AS b ON a.id = b.id WHEN MATCHED THEN DELETE": (
        "ONLY on 'people'"
    ),
    f"MERGE INTO {_T} AS a USING ONLY {_T} AS b ON a.id = b.id WHEN MATCHED THEN DELETE": (
        "ONLY on 'people'"
    ),
}

#: Statements that read beyond the table they write, served: each writes the row of id 1 alone.
_DELETES = [
    f"DELETE FROM {_T} AS a USING {_ONE} AS b WHERE a.id = b.id",
    f"DELETE FROM {_T} AS a USING {_ONE} AS b JOIN {_T} AS c ON c.id = b.id WHERE a.id = b.id",
    f"DELETE FROM {_T} AS a USING {_ONE} AS b, {_T} AS c WHERE a.id = b.id AND c.id = b.id",
    f"DELETE FROM {_T} AS a USING (SELECT id FROM {_T} ORDER BY id LIMIT 1) AS k WHERE a.id = k.id",
    f"WITH k AS {_ONE} DELETE FROM {_T} AS a USING k WHERE a.id = k.id",
    f"WITH k AS {_ONE} DELETE FROM {_T} WHERE id IN (SELECT id FROM k)",
    f"DELETE FROM {_T} WHERE id IN (SELECT min(id) FROM {_T})",
    f"DELETE FROM {_T} WHERE id = 1 RETURNING id",
]
_UPDATES = [
    f"UPDATE {_T} AS a SET region = 'new' FROM {_ONE} AS b WHERE a.id = b.id",
    f"UPDATE {_T} AS a SET region = 'new' FROM {_ONE} AS b JOIN {_T} AS c ON c.id = b.id "
    "WHERE a.id = b.id",
    f"UPDATE {_T} AS a SET region = 'new' FROM (SELECT id FROM {_T} ORDER BY id LIMIT 1) AS k "
    "WHERE a.id = k.id",
    f"WITH k AS {_ONE} UPDATE {_T} AS a SET region = 'new' FROM k WHERE a.id = k.id",
    f"UPDATE {_T} SET region = 'new' WHERE id IN (SELECT min(id) FROM {_T})",
    f"UPDATE {_T} SET region = 'new' WHERE id = 1 RETURNING id",
]


async def _held(fronts: _Fronts) -> list[tuple[int, str]]:  # noqa: F811
    status, body = await fronts.http("whole", f"SELECT id, region FROM {_T} ORDER BY id")
    assert status == 200, body
    return [(row["id"], row["region"]) for row in body["data"]["sql"]]


def _flight_update(uri: str, sql: str) -> Any:
    headers = {"adbc.flight.sql.rpc.call_header.x-provisa-role": "whole"}
    with (
        flightsql.connect(uri, db_kwargs=headers) as conn,
        adbc_driver_manager.AdbcStatement(conn.adbc_connection) as asked,
    ):
        asked.set_sql_query(sql)
        return asked.execute_update()


async def _over_flight(fronts: _Fronts, sqls: list[str]) -> list[Any]:  # noqa: F811
    import asyncio

    from provisa.api.flight.server import ProvisaFlightServer

    server = ProvisaFlightServer(fronts.state, location="grpc://127.0.0.1:0")

    def ask() -> list[Any]:
        said: list[Any] = []
        for sql in sqls:
            try:
                said.append(_flight_update(f"grpc://127.0.0.1:{server.port}", sql))
            except Exception as exc:  # the client raises its own classes
                said.append(exc)
        return said

    try:
        return await asyncio.to_thread(ask)
    finally:
        await asyncio.to_thread(server.shutdown)


async def test_http_refuses_a_part_that_is_not_carried(fronts):  # noqa: F811
    before, wrong = await _held(fronts), []
    for sql, part in _REFUSED.items():
        status, body = await fronts.http("whole", sql)
        if (status, body.get("code")) != (400, "data.write_form_not_supported") or (
            "'people' does not take " not in body["detail"] or part not in body["detail"]
        ):
            wrong.append((sql, status, body))
    assert await _held(fronts) == before
    assert wrong == []


@pytest.mark.parametrize("prepare", [False, True], ids=["simple", "extended"])
async def test_pgwire_refuses_a_part_that_is_not_carried(fronts, prepare):  # noqa: F811
    before = await _held(fronts)
    said = await fronts.pgwire("whole", list(_REFUSED), prepare=prepare)
    assert await _held(fronts) == before
    assert [
        (sql, answer)
        for (sql, part), answer in zip(_REFUSED.items(), said, strict=True)
        if getattr(answer, "sqlstate", None) != "0A000" or part not in str(answer)
    ] == []


async def test_flight_refuses_a_part_that_is_not_carried(fronts):  # noqa: F811
    before = await _held(fronts)
    said = await _over_flight(fronts, list(_REFUSED))
    assert await _held(fronts) == before
    assert [
        (sql, answer)
        for (sql, part), answer in zip(_REFUSED.items(), said, strict=True)
        if not isinstance(answer, Exception) or part not in str(answer)
    ] == []


async def test_mcp_refuses_a_part_that_is_not_carried(fronts):  # noqa: F811
    from provisa.api.mcp import tools

    before, wrong = await _held(fronts), []
    for sql, part in _REFUSED.items():
        try:
            wrong.append((sql, await tools.run_sql(fronts.state, "whole", sql)))
        except NotAvailableHere as refused:
            if part not in str(refused):
                wrong.append((sql, refused))
    assert await _held(fronts) == before
    assert wrong == []


@pytest.mark.parametrize("sql", [*_DELETES, *_UPDATES])
async def test_a_write_that_reads_other_relations_writes_the_rows_they_match(fronts, sql):  # noqa: F811
    before = await _held(fronts)
    assert len(before) == 3
    status, body = await fronts.http("whole", sql)
    assert status == 200, body
    changed = [] if sql in _DELETES else [(1, "new")]
    assert await _held(fronts) == [*changed, *before[1:]]


@pytest.mark.parametrize(
    "write",
    [
        "DELETE FROM t USING (SELECT 1 AS id WHERE false) AS b",
        "DELETE FROM t AS a JOIN (SELECT 1 AS id) AS b ON a.id = b.id",
        "DELETE FROM t WHERE id > 0 LIMIT 1",
        "UPDATE t SET id = 9 FROM (SELECT 1 AS id WHERE false) AS b",
        "UPDATE t AS a JOIN (SELECT 1 AS n) AS b ON a.id = b.n SET id = 9",
        "UPDATE t SET id = 9 ORDER BY id LIMIT 1",
    ],
)
async def test_a_temporary_table_write_keeps_every_part_or_is_refused(fronts, write):  # noqa: F811
    made, refused, held = await fronts.pgwire(
        "whole",
        [
            f"CREATE TEMP TABLE t AS SELECT id FROM {_T}",
            write,
            "SELECT id FROM t ORDER BY id",
        ],
    )
    assert made == []
    assert held == [(1,), (2,), (3,)]
    assert getattr(refused, "sqlstate", None) == "0A000", refused


@pytest.mark.parametrize(
    ("sql", "form"),
    [
        ("DELETE FROM orders AS a USING gone AS b", "DELETE ... USING"),
        ("UPDATE orders AS a SET region = 'x' FROM gone AS b", "UPDATE ... FROM"),
    ],
)
def test_a_kept_write_that_reads_another_relation_is_refused_by_name(sql, form):
    from provisa.pgwire.kept_mutations import _reads

    with pytest.raises(PermissionError) as refused:
        _reads(sqlglot.parse_one(sql, read="postgres"), ["id", "region"], ["id"])
    assert str(refused.value).startswith(f"{form} is not kept in an environment's change log")


def test_a_truncate_of_only_the_table_named_is_sent_as_one(fronts):  # noqa: F811
    """Sent without ONLY, PostgreSQL would empty the tables that inherit from it too."""
    from provisa.compiler.sql_rewrite import normalized_tables

    tree = sqlglot.parse_one(f"TRUNCATE ONLY {_T}", read="postgres")
    sent = normalized_tables(tree, fronts.state.contexts["whole"])
    assert sent.sql(dialect="postgres") == 'TRUNCATE TABLE ONLY "shop"."public"."people"'


# --- ORDER BY and LIMIT on a source whose own SQL takes them ----------------------------------------


def _gov(**fields: Any) -> Any:
    from provisa.compiler.stage2 import GovernanceContext
    from provisa.core.source_type_descriptor import declared
    from tests.write_governance import grants_over

    kind = fields.pop("source_type", "mysql")
    gov = GovernanceContext(
        role_id="writer",
        can_write=True,
        table_map={"sales.orders": 1},
        all_columns={1: [("id", "integer"), ("region", "varchar"), ("pay", "integer")]},
        write_grants={1: grants_over("writer", ("id", "region"))},
        rls_rules={1: "region = 'east'"},  # pyright: ignore[reportArgumentType]
        pk_columns={1: ["id"]},
        write_ops={1: frozenset({"insert", "update", "delete"})},
        write_returns_rows={1: True},
        write_refused_forms={1: frozenset({"with_write"})},
        visible_columns={1: frozenset({"id", "region"})},
    )
    if kind in declared("write_row_bounds"):
        gov.write_row_bounds = {1: declared("write_row_bounds")[kind]}
    for name, value in fields.items():
        setattr(gov, name, value)
    return gov


def _sent(sql: str, gov: Any) -> str:
    from provisa.compiler.served_statements import refuse_unserved
    from provisa.compiler.stage2 import govern, refuse_row_bounds

    tree = sqlglot.parse_one(sql, read="postgres")
    refuse_unserved(tree)
    refuse_row_bounds(tree, gov)
    return govern(tree, gov).sql(dialect="postgres")


@pytest.mark.parametrize("source_type", ["mysql", "mariadb", "tidb", "cockroachdb"])
@pytest.mark.parametrize("write", ["DELETE FROM sales.orders", "UPDATE sales.orders SET id = 5"])
def test_a_source_that_takes_order_by_and_limit_is_sent_them_with_the_row_rule(source_type, write):
    sent = _sent(f"{write} WHERE id > 1 ORDER BY id DESC LIMIT 2", _gov(source_type=source_type))
    assert """"region" = 'east'""" in sent and "id > 1" in sent, sent
    assert sent.endswith("ORDER BY id DESC LIMIT 2"), sent


def test_a_source_that_takes_a_limit_alone_is_refused_the_order_by():
    gov = _gov(source_type="singlestore")
    assert _sent("DELETE FROM sales.orders LIMIT 2", gov).endswith("LIMIT 2")
    with pytest.raises(NotAvailableHere, match="with ORDER BY"):
        _sent("DELETE FROM sales.orders ORDER BY id LIMIT 2", _gov(source_type="singlestore"))


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM sales.orders WHERE id IN (SELECT id FROM sales.orders) LIMIT 1",
        "DELETE FROM sales.orders AS a USING (SELECT 1 AS id) AS b WHERE a.id = b.id LIMIT 1",
        "UPDATE sales.orders SET region = (SELECT 'x') LIMIT 1",
        "DELETE FROM sales.orders ORDER BY (SELECT 1)",
        "WITH k AS (SELECT 1) DELETE FROM sales.orders LIMIT 1",
        "WITH w AS (DELETE FROM sales.orders RETURNING id LIMIT 1) SELECT id FROM w",
    ],
)
def test_a_write_carried_by_its_keys_takes_no_order_by_or_limit(sql):
    with pytest.raises(NotAvailableHere, match="with (ORDER BY|LIMIT)"):
        _sent(sql, _gov())


@pytest.mark.parametrize("bound", ["ORDER BY pay LIMIT 1", "ORDER BY id, abs(pay)"])
def test_an_order_by_reads_no_column_the_role_is_not_served(bound):
    with pytest.raises(PermissionError, match="pay"):
        _sent(f"DELETE FROM sales.orders {bound}", _gov())


def test_an_order_by_reads_a_masked_column_as_its_mask():
    from provisa.security.masking import MaskingRule, MaskType

    rule = MaskingRule(mask_type=MaskType.constant, value="***")
    sent = _sent(
        "DELETE FROM sales.orders ORDER BY region LIMIT 1",
        _gov(masking_rules={(1, "region"): (rule, "varchar")}),
    )
    assert "ORDER BY '***'" in sent, sent


def test_a_write_cut_in_two_steps_takes_no_limit():
    """A rule of the grant that reads another source has the write carried by its keys."""
    from provisa.pgwire.keyed_writes import split

    tree = sqlglot.parse_one("DELETE FROM sales.orders AS orders WHERE id > 1 LIMIT 1")
    with pytest.raises(NotAvailableHere, match="with LIMIT"):
        split(tree, ["id"])


@pytest.mark.parametrize(
    ("bound", "named"), [("ORDER BY id LIMIT 1", "ORDER BY"), ("LIMIT 1", "LIMIT")]
)
def test_a_kept_write_takes_no_order_by_or_limit(bound, named):
    from provisa.pgwire.kept_mutations import _reads

    tree = sqlglot.parse_one(f"DELETE FROM orders {bound}", read="postgres")
    with pytest.raises(PermissionError, match=f"DELETE ... {named} is not kept"):
        _reads(tree, ["id", "region"], ["id"])
