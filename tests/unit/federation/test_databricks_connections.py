# Copyright (c) 2026 Kenneth Stott
# Canary: 0f1382dd-9aa7-4e53-87b3-5e41e0a4685e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Databricks runtime runs each statement on a connection of its own (REQ-987, REQ-1882,
REQ-1905), against the real connector and a local server speaking its Thrift protocol.

The connector holds one lock for each request of a connection, so statements that overlap on one
keep their rows apart, but each waits for the other's requests; and a request the deadline cuts
short leaves its bytes in the connection's buffer, in front of the next statement's."""

# Requirements: REQ-987, REQ-1882, REQ-1905

from __future__ import annotations

import gc
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pyarrow as pa
import pytest
from databricks.sql.backend import thrift_backend
from databricks.sql.exc import DatabaseError, RequestError
from databricks.sql.thrift_api.TCLIService import TCLIService, ttypes
from thrift.protocol.TBinaryProtocol import TBinaryProtocol
from thrift.transport.TTransport import TMemoryBuffer

from provisa.core import request_deadline
from provisa.core.connection_loop import connection_loop
from provisa.federation import databricks_runtime as dbr
from provisa.federation.databricks_backend import DatabricksBackend

_ROWS = 6
_SCHEMA = pa.schema([("v", pa.string())])
_OK = ttypes.TStatus(ttypes.TStatusCode.SUCCESS_STATUS)


class _Warehouse:
    def __init__(self) -> None:
        self.n = 0
        self.lock = threading.Lock()
        self.ops: dict[bytes, list[Any]] = {}
        self.sessions: list[bytes] = []
        self.closed: list[bytes] = []
        self.ran: list[tuple[bytes, str]] = []
        self.held: dict[str, tuple[threading.Event, threading.Event]] = {}

    def _id(self) -> bytes:
        with self.lock:
            self.n += 1
            return self.n.to_bytes(16, "big")

    def OpenSession(self, req: Any) -> Any:
        guid = self._id()
        self.sessions.append(guid)
        return ttypes.TOpenSessionResp(
            status=_OK,
            serverProtocolVersion=ttypes.TProtocolVersion.SPARK_CLI_SERVICE_PROTOCOL_V6,
            sessionHandle=ttypes.TSessionHandle(ttypes.THandleIdentifier(guid, guid)),
        )

    def CloseSession(self, req: Any) -> Any:
        self.closed.append(req.sessionHandle.sessionId.guid)
        return ttypes.TCloseSessionResp(status=_OK)

    def ExecuteStatement(self, req: Any) -> Any:
        self.ran.append((req.sessionHandle.sessionId.guid, req.statement))
        if req.statement in self.held:
            reached, go = self.held[req.statement]
            reached.set()
            go.wait(20)
        guid = self._id()
        self.ops[guid] = [req.statement, 0]
        if "nowhere" in req.statement:
            refused = ttypes.TStatus(ttypes.TStatusCode.ERROR_STATUS, errorMessage="no such table")
            return ttypes.TExecuteStatementResp(status=refused)
        handle = ttypes.TOperationHandle(
            ttypes.THandleIdentifier(guid, guid), ttypes.TOperationType.EXECUTE_STATEMENT, True
        )
        status = ttypes.TGetOperationStatusResp(
            status=_OK, operationState=ttypes.TOperationState.FINISHED_STATE
        )
        return ttypes.TExecuteStatementResp(
            status=_OK,
            operationHandle=handle,
            directResults=ttypes.TSparkDirectResults(
                operationStatus=status, resultSetMetadata=self._meta()
            ),
        )

    def _meta(self) -> Any:
        col = ttypes.TColumnDesc(
            columnName="v",
            position=1,
            typeDesc=ttypes.TTypeDesc(
                [ttypes.TTypeEntry(ttypes.TPrimitiveTypeEntry(ttypes.TTypeId.STRING_TYPE))]
            ),
        )
        return ttypes.TGetResultSetMetadataResp(
            status=_OK,
            schema=ttypes.TTableSchema([col]),
            resultFormat=ttypes.TSparkRowSetType.ARROW_BASED_SET,
            lz4Compressed=False,
            arrowSchema=_SCHEMA.serialize().to_pybytes(),
        )

    def FetchResults(self, req: Any) -> Any:
        op = self.ops[req.operationHandle.operationId.guid]
        at, op[1] = op[1], op[1] + 1
        batch = pa.record_batch([[f"{op[0]}#{at}"]], schema=_SCHEMA)
        return ttypes.TFetchResultsResp(
            status=_OK,
            hasMoreRows=op[1] < _ROWS,
            results=ttypes.TRowSet(
                startRowOffset=at,
                rows=[],
                arrowBatches=[ttypes.TSparkArrowBatch(batch.serialize().to_pybytes(), 1)],
            ),
            resultSetMetadata=self._meta(),
        )

    def CancelOperation(self, req: Any) -> Any:
        return ttypes.TCancelOperationResp(status=_OK)

    def CloseOperation(self, req: Any) -> Any:
        return ttypes.TCloseOperationResp(status=_OK)


@pytest.fixture
def warehouse(monkeypatch: pytest.MonkeyPatch) -> Any:
    made = _Warehouse()
    processor = TCLIService.Processor(made)

    class _Http(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True

        def do_POST(self) -> None:
            asked = TMemoryBuffer(self.rfile.read(int(self.headers["Content-Length"])))
            answer = TMemoryBuffer()
            try:
                processor.process(TBinaryProtocol(asked), TBinaryProtocol(answer))
            except (
                Exception
            ):  # allow-ble: a request that is not one is refused, as the service does
                self.send_response(400)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(answer.getvalue())))
            self.end_headers()
            self.wfile.write(answer.getvalue())

        def log_message(self, format: str, *args: Any) -> None:
            del format, args

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Http)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    import provisa.federation.databricks_tls as tls

    monkeypatch.setattr(
        tls,
        "databricks_tls_kwargs",
        lambda: {
            "_connection_uri": f"http://127.0.0.1:{server.server_port}/sql",
            "enable_telemetry": False,
        },
    )
    monkeypatch.setattr(dbr, "_ARROW_CHUNK_ROWS", 1)
    yield made
    for _reached, go in made.held.values():
        go.set()
    server.shutdown()
    server.server_close()


@pytest.fixture
def runtime(warehouse: _Warehouse) -> Any:
    rt = dbr.DatabricksFederationRuntime(url="databricks://token:t@127.0.0.1?http_path=/sql")
    yield rt
    for _reached, go in warehouse.held.values():
        go.set()
    rt.close()


def _want(sql: str) -> list[str]:
    return [f"{sql}#{i}" for i in range(_ROWS)]


def _streamed(rt: Any, sql: str) -> list[str]:
    _schema, batches = rt.run_arrow_stream(sql)
    return [v for b in batches for v in b.column(0).to_pylist()]


def test_overlapping_reads_each_get_their_own_rows(runtime) -> None:
    sqls = [f"SELECT {i}" for i in range(80)]
    with ThreadPoolExecutor(16) as pool:
        assert list(pool.map(lambda s: _streamed(runtime, s), sqls)) == [_want(s) for s in sqls]


def test_interleaved_streams(runtime) -> None:
    _s, a = runtime.run_arrow_stream("SELECT a")
    _s, b = runtime.run_arrow_stream("SELECT b")
    got = [(x.column(0)[0].as_py(), y.column(0)[0].as_py()) for x, y in zip(a, b)]
    assert got == list(zip(_want("SELECT a"), _want("SELECT b")))


def test_a_read_is_answered_while_the_warehouse_works_on_another(warehouse, runtime) -> None:
    reached, go = threading.Event(), threading.Event()
    warehouse.held["SELECT slow"] = (reached, go)
    with ThreadPoolExecutor(2) as pool:
        slow = pool.submit(_streamed, runtime, "SELECT slow")
        assert reached.wait(10)
        quick = pool.submit(_streamed, runtime, "SELECT quick")
        try:
            assert quick.result(timeout=5) == _want("SELECT quick")
        finally:
            go.set()
        assert slow.result(timeout=10) == _want("SELECT slow")


_CUT = "SELECT 'cut'"


@pytest.fixture
def cut(monkeypatch: pytest.MonkeyPatch) -> str:
    """A statement whose request is written and, once, not sent before its deadline passes: the
    watchdog's raise lands between the two."""
    client = thrift_backend.databricks.sql.auth.thrift_http_client.THttpClient
    real = client.flush
    left = [_CUT.encode()]

    def flush(self: Any) -> None:
        if left and left[0] in self._THttpClient__wbuf.getvalue():
            left.clear()
            for _ in range(2000):
                time.sleep(0.005)
        real(self)

    monkeypatch.setattr(client, "flush", flush)
    return _CUT


def _never_sent(warehouse: _Warehouse) -> None:
    """The cut statement did not run after its request had failed, and its session was closed."""
    assert [sql for _session, sql in warehouse.ran] == ["SELECT next"]
    assert warehouse.closed == warehouse.sessions[:1]


def test_a_read_is_not_answered_with_one_the_deadline_cut(warehouse, runtime, cut) -> None:
    with request_deadline.within(0.3), pytest.raises(TimeoutError):
        runtime.run_arrow(cut)
    assert runtime.run_arrow("SELECT next").column(0).to_pylist() == _want("SELECT next")
    _never_sent(warehouse)


def test_a_read_is_not_answered_with_a_landing_the_deadline_cut(
    warehouse, runtime, cut, monkeypatch
) -> None:
    from provisa.federation import databricks_store

    monkeypatch.setattr(
        databricks_store, "land_databricks_native", lambda cur, **_kw: cur.execute(cut)
    )
    columns, rows = [("id", "integer")], [{"id": 1}]
    with connection_loop() as loop, request_deadline.within(0.3), pytest.raises(RequestError):
        loop.run(runtime.land_table(schema="s", table="t", columns=columns, rows=rows))
    assert runtime.run_arrow("SELECT next").column(0).to_pylist() == _want("SELECT next")
    _never_sent(warehouse)


def _checked_out(rt: Any) -> int:
    return int(rt._pool.counts()["checked_out"])


def test_a_read_to_its_end_gives_its_connection_to_the_next(warehouse, runtime) -> None:
    runtime.run_arrow("SELECT a")
    _streamed(runtime, "SELECT b")
    assert len({session for session, _sql in warehouse.ran}) == 1
    assert _checked_out(runtime) == 0


@pytest.mark.parametrize("begun", [True, False], ids=["part-read", "never-begun"])
def test_a_stream_left_before_its_end_gives_its_connection_back(
    warehouse, runtime, begun: bool
) -> None:
    _schema, batches = runtime.run_arrow_stream("SELECT a")
    if begun:
        next(batches)
    del batches
    gc.collect()
    assert _checked_out(runtime) == 0
    assert _streamed(runtime, "SELECT b") == _want("SELECT b")
    assert warehouse.closed == []


def test_a_refused_statement_keeps_its_connection(warehouse, runtime) -> None:
    with pytest.raises(DatabaseError):
        runtime.run_arrow_stream("SELECT nowhere")
    assert _checked_out(runtime) == 0
    assert warehouse.closed == []


def test_a_cache_session_has_a_connection_of_its_own(warehouse, runtime, monkeypatch) -> None:
    backend = DatabricksBackend.__new__(DatabricksBackend)
    monkeypatch.setattr(backend, "_runtime_for", lambda _state: runtime, raising=False)
    monkeypatch.setattr(backend, "mv_store_broker", lambda _state: None, raising=False)
    _schema, batches = runtime.run_arrow_stream("SELECT a")
    with backend.isolated_sync(None) as session:
        session.execute("INSERT INTO cached VALUES (1)")
    assert [v for b in batches for v in b.column(0).to_pylist()] == _want("SELECT a")
    assert len({session_id for session_id, _sql in warehouse.ran}) == 2
    assert _checked_out(runtime) == 0


def test_closing_the_runtime_closes_every_session(warehouse, runtime) -> None:
    _schema, batches = runtime.run_arrow_stream("SELECT a")
    runtime.run_arrow("SELECT b")
    list(batches)
    runtime.close()
    assert sorted(warehouse.closed) == sorted(warehouse.sessions)
    assert len(warehouse.sessions) == 2
