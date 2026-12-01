# Copyright (c) 2026 Kenneth Stott
# Canary: aecedda9-f2e3-454d-b673-05f798b911fa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Flight RPC that fails with anything but a Flight error is a server defect: the server logs it
with its traceback before pyarrow answers the client. Before, the traceback went only to the
client (as the ADBC Flight SQL driver's "Detail: Python exception") and server.log had nothing
(REQ-2167: the Flight SQL conformance run's 'NoneType' object is not iterable)."""

# Requirements: REQ-2167

from __future__ import annotations

import logging

import pyarrow as pa
import pyarrow.flight as flight
import pytest

from provisa.api.flight.server import ProvisaFlightServer, _logs_unexpected


def _server() -> ProvisaFlightServer:
    server = ProvisaFlightServer.__new__(ProvisaFlightServer)
    server._as_catalog_role = lambda _context, body: body(None)  # type: ignore[method-assign]
    return server


class _NoHeaders:
    """A call that presents no headers: no minted token (REQ-2270), so get_flight_info answers it
    as the catalog role the stubbed _as_catalog_role names."""

    def get_middleware(self, _key):
        return None


def test_an_unexpected_failure_is_logged_with_its_traceback(caplog):
    def _fails(_descriptor, _role):
        raise TypeError("'NoneType' object is not iterable")

    server = _server()
    server._flight_info = _fails  # type: ignore[method-assign]
    with caplog.at_level(logging.ERROR, logger="provisa.api.flight.server"):
        with pytest.raises(flight.FlightServerError, match="'NoneType' object is not iterable"):
            server.get_flight_info(_NoHeaders(), flight.FlightDescriptor.for_command(b"cmd"))
    (record,) = [r for r in caplog.records if r.name == "provisa.api.flight.server"]
    assert "get_flight_info" in record.getMessage()
    assert record.exc_info is not None and record.exc_info[0] is TypeError


def test_a_flight_error_is_the_answer_and_not_logged(caplog):
    def _not_found(_descriptor, _role):
        raise flight.FlightServerError("Table not found: d.t")

    server = _server()
    server._flight_info = _not_found  # type: ignore[method-assign]
    with caplog.at_level(logging.ERROR, logger="provisa.api.flight.server"):
        with pytest.raises(flight.FlightServerError):
            server.get_flight_info(_NoHeaders(), flight.FlightDescriptor.for_path("d", "t"))
    assert [r for r in caplog.records if r.name == "provisa.api.flight.server"] == []


def _deep_failure(depth: int) -> None:
    """A failure raised ``depth`` distinct frames down, as one deep in the query pipeline is: each
    frame its own function, so the traceback repeats none of them."""
    namespace: dict = {}
    source = "def f0():\n    raise RuntimeError(\"engine 'duckdb' cannot reach source type 'derived'\")\n"
    for i in range(1, depth):
        source += f"def f{i}():\n    return f{i - 1}()\n"
    exec(compile(source, "provisa/pgwire/_pipeline.py", "exec"), namespace)
    namespace[f"f{depth - 1}"]()


class _DeepFailure(flight.FlightServerBase):
    @_logs_unexpected
    def get_flight_info(self, context, descriptor):
        try:
            _deep_failure(150)
        except RuntimeError as exc:
            raise RuntimeError(str(exc)) from exc


def test_a_deep_failure_reaches_the_client_as_its_message():
    """pyarrow answers a raw Python exception with its whole traceback, chained causes included,
    in the response's metadata: one from deep in the query pipeline passed gRPC's metadata limit,
    and the client was told RESOURCE_EXHAUSTED in place of the failure (demo-bundles run
    46449017574, provisioning). The client is answered the message alone; the server log keeps the
    traceback."""
    server = _DeepFailure("grpc://127.0.0.1:0")
    try:
        client = flight.connect(f"grpc://127.0.0.1:{server.port}")
        with pytest.raises(flight.FlightServerError) as raised:
            client.get_flight_info(flight.FlightDescriptor.for_command(b"cmd"))
        client.close()
    finally:
        server.shutdown()
    said = str(raised.value)
    assert "engine 'duckdb' cannot reach source type 'derived'" in said, said
    assert "metadata size" not in said and "Traceback" not in said, said[:500]


@pytest.mark.parametrize(
    ("failure", "answer"),
    [
        (KeyError("t"), "_NotFound"),
        (ValueError("bad"), "_Invalid"),
        (TypeError("x"), "FlightServerError"),
    ],
)
def test_an_unexpected_failure_keeps_the_status_of_its_kind(failure, answer):
    """A KeyError is still answered NOT_FOUND and a ValueError INVALID_ARGUMENT (pyarrow's status
    for each), anything else UNKNOWN (a FlightServerError's), each with its own message."""
    from provisa.api.flight.server import _answer_unexpected

    answered = _answer_unexpected(failure)
    assert type(answered).__name__ == answer
    assert str(answered) == str(failure)


def test_an_unexpected_failure_s_message_is_capped():
    from provisa.api.flight import server as flight_server

    answered = flight_server._answer_unexpected(RuntimeError("x" * 50_000))
    assert len(str(answered)) <= flight_server._FLIGHT_ERROR_MAX_LEN + len("...(truncated)")


def _one_batch_then(failure: Exception):
    """A lazy result that yields one batch and then fails: the failure is raised after do_get has
    returned, while pyarrow drains the stream for the client."""
    yield pa.RecordBatch.from_pylist([{"x": 1}], schema=_SCHEMA)
    try:
        _deep_failure(150)
    except RuntimeError as exc:
        raise failure from exc


_SCHEMA = pa.schema([("x", pa.int64())])


class _FailsMidStream(flight.FlightServerBase):
    """do_get answers through ProvisaFlightServer's own lazy-stream path (_license_stream_gen), as
    a streamed query does: its rows are pulled only after do_get has returned."""

    def __init__(self, location: str, failure: Exception) -> None:
        super().__init__(location)
        self._failure = failure

    @_logs_unexpected
    def do_get(self, context, ticket):
        return ProvisaFlightServer._license_stream_gen(
            _server(), _SCHEMA, _one_batch_then(self._failure), "analyst"
        )


def _read_mid_stream_failure(failure: Exception) -> tuple[Exception, int]:
    """What a client reading the stream is told, and the rows it read before."""
    server = _FailsMidStream("grpc://127.0.0.1:0", failure)
    rows = 0
    try:
        client = flight.connect(f"grpc://127.0.0.1:{server.port}")
        reader = client.do_get(flight.Ticket(b"t"))
        with pytest.raises((flight.FlightError, pa.ArrowException)) as raised:
            for chunk in reader:
                rows += chunk.data.num_rows
        client.close()
    finally:
        server.shutdown()
    return raised.value, rows


@pytest.mark.parametrize(
    ("failure", "expected", "status"),
    [
        (flight.FlightServerError("Query exceeded its deadline of 30s"), True, flight.FlightError),
        (
            RuntimeError("engine 'duckdb' cannot reach source type 'derived'"),
            False,
            flight.FlightError,
        ),
        (ValueError("column 'x' is not a number"), False, pa.ArrowInvalid),
        (KeyError("orders"), False, pa.ArrowKeyError),
    ],
    ids=["flight-error", "unexpected", "value-error", "key-error"],
)
def test_a_failure_mid_stream_reaches_the_client_as_its_message(caplog, failure, expected, status):
    """A failure raised while the client drains a lazy stream (after do_get returned) is answered
    as do_get's own failures are (_answer_unexpected): its message and its kind's status, none of
    its traceback. Before, the failure's whole traceback passed gRPC's metadata limit and the
    client read RESOURCE_EXHAUSTED. An unexpected one is logged once, with its traceback,
    server-side; a Flight error is the answer and is not logged."""
    with caplog.at_level(logging.ERROR, logger="provisa.api.flight.server"):
        said, rows = _read_mid_stream_failure(failure)
    message = str(said)
    assert rows == 1
    assert isinstance(said, status), message[:500]
    assert str(failure).strip("'") in message, message[:500]
    assert "metadata size" not in message, message[:500]
    # None of the failure's own frames: pyarrow adds only the frame it caught the answer in.
    assert "_deep_failure" not in message and "_one_batch_then" not in message, message[:500]
    assert "f149" not in message and "RuntimeError" not in message, message[:500]
    if status is flight.FlightError:
        assert "Traceback" not in message, message[:500]
    logged = [r for r in caplog.records if r.name == "provisa.api.flight.server"]
    if expected:
        assert logged == []
    else:
        (record,) = logged
        assert "do_get stream" in record.getMessage()
        assert record.exc_info is not None and record.exc_info[0] is type(failure)
