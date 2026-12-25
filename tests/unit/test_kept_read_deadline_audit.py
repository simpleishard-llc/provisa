# Copyright (c) 2026 Kenneth Stott
# Canary: 0b6a4f0e-6d1c-4c7a-9a53-2e8d1f7c5b94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: a kept read whose client leaves is handed to Python with that as its failure. The
source is not asked again for a client that is gone, and the request is recorded as one of Python's
own whose client left (REQ-074, REQ-1386)."""

# Requirements: REQ-2404, REQ-074, REQ-1386

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from provisa.api import http_graphql
from provisa.core import handed_failure, request_deadline
from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit.test_duckdb_engine_reads_kept import _JOINED, _ROWS, _until_kept
from tests.unit.test_duckdb_engine_reads_kept import _launched as _duckdb_launched
from tests.unit.test_http_graphql_adapter import (
    _PYTHONS,
    READS,
    Records,
    _connect,
    _kept,
    _launched,
    _query_log,
    _state,
    _until,
    postgres,  # noqa: F401 -- the module's fixture
)

#: Every read of ``orders`` is counted as it begins, in a sequence, which no rollback takes back,
#: and then runs far longer than any request here waits.
_SLOW_ORDERS = """
CREATE SEQUENCE public.begun;
CREATE FUNCTION public.begins() RETURNS boolean LANGUAGE plpgsql VOLATILE SECURITY DEFINER AS $$
BEGIN
    PERFORM nextval('public.begun');
    PERFORM pg_sleep(60);
    RETURN true;
END $$;
ALTER TABLE public.orders RENAME TO orders_kept;
CREATE VIEW public.orders AS SELECT * FROM public.orders_kept WHERE public.begins();
"""
_ORDERS_AGAIN = """
DROP VIEW public.orders;
ALTER TABLE public.orders_kept RENAME TO orders;
DROP FUNCTION public.begins();
DROP SEQUENCE public.begun;
"""


@pytest.fixture(scope="module")
def server(postgres):  # noqa: F811
    with _launched(postgres, "provisa_kept_left") as boot:
        yield boot


@pytest.fixture(scope="module")
def duckdb_server(postgres, tmp_path_factory):  # noqa: F811
    places = tmp_path_factory.mktemp("places") / "places.sqlite"
    with _duckdb_launched(postgres, "provisa_kept_left_duckdb", places) as boot:
        yield boot


@contextmanager
def _slow_orders(dsn: str) -> Iterator[Callable[[], int]]:
    """Gives how many reads of ``orders`` have begun."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(_SLOW_ORDERS)

        def begun() -> int:
            row = conn.execute("SELECT last_value, is_called FROM public.begun").fetchone()
            assert row is not None
            return row[0] if row[1] else 0

        try:
            yield begun
        finally:
            conn.execute(_ORDERS_AGAIN)


def _leaves(
    boot: WorkerBoot,
    records: Records,
    asked: dict[str, Any],
    begun: Callable[[], int],
    headers: dict[str, str],
) -> tuple[int, list[int]]:
    """A client that leaves once its read has begun: how many reads its request began in all, and
    the statuses it was recorded with."""
    records.settled()
    before, body, logged = begun(), json.dumps(asked).encode(), len(boot.log_text())
    sent = {"X-Provisa-Role": "analyst", "Content-Type": "application/json", **headers}
    lines = "".join(f"{name}: {value}\r\n" for name, value in sent.items())
    with _connect(boot) as sock:
        sock.sendall(
            f"POST /data/graphql HTTP/1.1\r\nHost: 127.0.0.1\r\n{lines}"
            f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )
        _until(lambda: begun() == before + 1)

    def statuses() -> list[int]:
        return [row["status_code"] for row in records.rest()]

    # The request's own record is its last, written once its reads are over.
    deadline = time.monotonic() + 20
    while 504 not in statuses():
        said = [line for line in boot.log_text()[logged:].splitlines() if "/test/" not in line]
        assert time.monotonic() < deadline, (statuses(), begun() - before, said)
        time.sleep(0.2)
    return begun() - before, statuses()


def test_a_source_is_not_read_again_for_a_client_that_left(server, postgres):  # noqa: F811
    query, *_ = READS["rows"]
    _query_log(server, True)
    records = Records(server)
    _kept(server, query)
    with _slow_orders(postgres.dsn(server.database)) as begun:
        kept = _leaves(server, records, {"query": query}, begun, {})
        pythons = _leaves(server, records, {"query": query}, begun, _PYTHONS)
    assert kept == pythons
    assert kept[0] == 1
    assert _state(server)["passed"]["its client left"] == 1


def test_the_engine_does_not_run_the_read_again_for_a_client_that_left(duckdb_server):
    _query_log(duckdb_server, True)
    records = Records(duckdb_server)
    _until_kept(duckdb_server, _JOINED, {"n": 1})
    asked = {"query": _JOINED, "variables": {"n": _ROWS}}

    def begun() -> int:
        return _state(duckdb_server)["duckdb_runs"]

    kept = _leaves(duckdb_server, records, asked, begun, {})
    pythons = _leaves(duckdb_server, records, asked, begun, _PYTHONS)
    assert kept == pythons
    assert kept[0] == 1


def test_no_read_before_the_one_its_client_left_during_is_begun_again(monkeypatch):
    """Its client left during the request's second read: Python begins neither."""
    failure = (1, "left", "", "", [], None)
    adapter = SimpleNamespace(take_failure=lambda named: failure)
    monkeypatch.setattr(http_graphql, "_serving", SimpleNamespace(adapter=adapter))
    with request_deadline.request("graphql") as request:
        http_graphql._bind_failure("named")
        with pytest.raises(TimeoutError, match=request_deadline.CLIENT_DISCONNECTED):
            handed_failure.raise_for_read()
        assert request.client_left


def test_a_client_that_left_ends_the_whole_request():
    """The error a read meets inside a budget of its own is the request's: its client left, which
    its transport ends without a word (``client_left``), and nothing is left to time out."""
    with request_deadline.request("graphql") as request, request_deadline.within(1.0) as tighter:
        assert request_deadline.current() is tighter is not request
        said = tighter.left()
        assert request.client_left and tighter.client_left
        assert not isinstance(said, request_deadline.RequestTimedOut)
        assert str(said) == f"request cancelled: {request_deadline.CLIENT_DISCONNECTED}"
