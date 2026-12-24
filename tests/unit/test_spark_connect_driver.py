# Copyright (c) 2026 Kenneth Stott
# Canary: 8d3f6a21-5e7c-4b90-b2d4-1a9c6e0f7b35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2272: a Spark source is a direct-driver source over Spark Connect
(provisa/executor/drivers/spark_connect.py). Its wire messages, and the driver against an
in-process server speaking the ExecutePlan method."""

from __future__ import annotations

import traceback
from concurrent import futures

import grpc
import pyarrow as pa
import pytest

from provisa.core.spark_cluster import _field, _fields
from provisa.transpiler.bind_style import INLINE, BoundStatement
from provisa.executor.drivers.spark_connect import (
    CLIENT_TYPE,
    EXECUTE_PLAN,
    SparkConnectDriver,
    SparkStatementFailed,
    arrow_batches,
    arrow_table,
    execute_request,
)


def _ipc(table: pa.Table) -> bytes:
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, table.schema) as writer:
        writer.write_table(table)
    return sink.getvalue().to_pybytes()


def _response(table: pa.Table) -> bytes:
    # ExecutePlanResponse.arrow_batch = 2 {row_count = 1 (varint), data = 2}
    return _field(2, b"\x08" + bytes([table.num_rows]) + _field(2, _ipc(table)))


def _decoded(request: bytes) -> dict:
    """The session, user, SQL and client type an ExecutePlanRequest carries."""
    found = {n: v for n, _w, v in _fields(request)}
    user = {n: v for n, _w, v in _fields(found[2])}
    relation = {n: v for n, _w, v in _fields({n: v for n, _w, v in _fields(found[3])}[1])}
    sql = {n: v for n, _w, v in _fields(relation[10])}
    return {
        "session": found[1].decode(),
        "user": user[1].decode(),
        "sql": sql[1].decode(),
        "client": found[4].decode(),
    }


def test_a_statement_is_the_sql_relation_at_the_plan_root():
    sent = _decoded(execute_request("s-1", "ana", "SELECT 1"))
    assert sent == {"session": "s-1", "user": "ana", "sql": "SELECT 1", "client": CLIENT_TYPE}


def test_the_answer_batches_read_as_one_table_in_order():
    first = pa.table({"id": [1, 2]})
    second = pa.table({"id": [3]})
    schema_only = _field(7, b"")  # ExecutePlanResponse.schema: no batch
    batches = arrow_batches([schema_only, _response(first), _response(second)])
    assert arrow_table(batches).column("id").to_pylist() == [1, 2, 3]


def test_an_answer_with_no_batch_is_no_table():
    assert arrow_table(arrow_batches([_field(14, b"")])) is None  # result_complete only


class _Cluster:
    """A Spark Connect server answering each statement from ``answers`` (SQL -> table, or None
    for a command, or an exception's message for a refusal)."""

    def __init__(self, answers: dict[str, pa.Table | None | str]) -> None:
        self.answers = answers
        self.seen: list[dict] = []
        self.metadata: list[dict] = []
        self.server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
        handler = grpc.method_handlers_generic_handler(
            "spark.connect.SparkConnectService",
            {
                "ExecutePlan": grpc.unary_stream_rpc_method_handler(
                    self._execute, request_deserializer=None, response_serializer=None
                )
            },
        )
        self.server.add_generic_rpc_handlers((handler,))
        self.port = self.server.add_insecure_port("127.0.0.1:0")

    def _execute(self, request: bytes, context: grpc.ServicerContext):
        sent = _decoded(request)
        self.seen.append(sent)
        self.metadata.append(dict(context.invocation_metadata()))
        answer = self.answers[sent["sql"]]
        if isinstance(answer, str):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, answer)
        if isinstance(answer, pa.Table):
            yield _response(answer)
        yield _field(14, b"")


@pytest.fixture
def cluster():
    served = _Cluster({"SELECT 1": pa.table({"1": [1]})})
    served.server.start()
    yield served
    served.server.stop(None)


async def _driver(cluster: _Cluster, params: str = "") -> SparkConnectDriver:
    driver = SparkConnectDriver()
    driver.configure({"cluster": f"sc://127.0.0.1:{cluster.port}/{params}"})
    await driver.connect("", 0, "", "", "")
    return driver


def test_the_method_is_spark_connects_execute_plan():
    assert EXECUTE_PLAN == "/spark.connect.SparkConnectService/ExecutePlan"


async def test_a_read_returns_the_clusters_rows(cluster):
    cluster.answers["SELECT id, name FROM sales.orders"] = pa.table(
        {"id": [1, 2], "name": ["a", "b"]}
    )
    driver = await _driver(cluster)
    result = await driver.execute(BoundStatement("SELECT id, name FROM sales.orders", (), None))
    assert result.column_names == ["id", "name"]
    assert [tuple(r) for r in result.rows] == [(1, "a"), (2, "b")]
    await driver.close()
    assert not driver.is_connected


async def test_one_session_for_every_statement_and_the_addresss_user(cluster):
    cluster.answers["SELECT 2"] = pa.table({"2": [2]})
    driver = await _driver(cluster, ";user_id=analyst")
    await driver.execute(BoundStatement("SELECT 2", (), None))
    assert {s["session"] for s in cluster.seen} == {cluster.seen[0]["session"]}
    assert {s["user"] for s in cluster.seen} == {"analyst"}
    await driver.close()


async def test_a_command_answers_no_rows(cluster):
    cluster.answers["INSERT INTO sales.orders VALUES (3)"] = None
    driver = await _driver(cluster)
    result = await driver.execute(BoundStatement("INSERT INTO sales.orders VALUES (3)", (), None))
    assert (result.rows, result.column_names) == ([], [])
    await driver.close()


async def test_a_refused_statement_names_the_cluster_and_its_words(cluster):
    cluster.answers["SELECT * FROM nowhere"] = (
        "[TABLE_OR_VIEW_NOT_FOUND] The table or view `nowhere` cannot be found."
    )
    driver = await _driver(cluster)
    with pytest.raises(SparkStatementFailed) as failed:
        await driver.execute(BoundStatement("SELECT * FROM nowhere", (), None))
    assert failed.value.code == "INVALID_ARGUMENT"
    assert f"127.0.0.1:{cluster.port}" in str(failed.value)
    assert "[TABLE_OR_VIEW_NOT_FOUND] `nowhere`" in str(failed.value)
    await driver.close()


@pytest.mark.parametrize(
    ("details", "said"),
    [
        (
            "[CAST_INVALID_INPUT] The value 'hidden' of the type \"STRING\" cannot be cast to"
            ' "INT" because it is malformed. SQLSTATE: 22018',
            "[CAST_INVALID_INPUT]",
        ),
        ("[USER_RAISED_EXCEPTION] hidden SQLSTATE: P0001", "the source refused the statement"),
        ("[HIDDEN] `hidden`", "the source refused the statement"),
        ("hidden", "the source refused the statement"),
        ("[UNRESOLVED_COLUMN.WITH_SUGGESTION] `hidden`", "[UNRESOLVED_COLUMN.WITH_SUGGESTION]"),
        (
            "[MISSING_CATALOG_ABILITY.PROCEDURES] Catalog `c` has none.",
            "[MISSING_CATALOG_ABILITY.PROCEDURES]",
        ),
    ],
)
async def test_a_refused_statement_is_told_by_its_class_and_no_value(cluster, details, said):
    sql = "SELECT CAST(note AS INT) FROM sales.people"
    cluster.answers[sql] = details
    driver = await _driver(cluster)
    with pytest.raises(SparkStatementFailed) as failed:
        await driver.execute(BoundStatement(sql, (), None))
    assert str(failed.value).endswith(f"answered INVALID_ARGUMENT: {said}")
    printed = "".join(traceback.format_exception(failed.value))
    assert "hidden" not in printed.lower()
    await driver.close()


def test_a_cluster_hint_that_is_no_spark_address_is_refused_at_configure():
    from provisa.core.spark_cluster import SparkClusterRefused

    with pytest.raises(SparkClusterRefused):
        SparkConnectDriver().configure({"cluster": "http://example.com"})


def test_the_driver_names_its_own_destination_and_inlines_values():

    assert SparkConnectDriver.names_own_destination is True
    assert SparkConnectDriver.bind_style is INLINE


async def test_a_statement_run_as_a_caller_carries_that_user(cluster):  # REQ-2275
    cluster.answers["OPTIMIZE sales.orders"] = None
    driver = await _driver(cluster, ";user_id=analyst")
    await driver.execute_as(BoundStatement("OPTIMIZE sales.orders", (), None), "ana@example.com")
    await driver.execute(BoundStatement("SELECT 1", (), None))  # every other is the source's own
    assert [s["user"] for s in cluster.seen] == ["analyst", "ana@example.com", "analyst"]
    await driver.close()
