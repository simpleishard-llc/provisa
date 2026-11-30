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
