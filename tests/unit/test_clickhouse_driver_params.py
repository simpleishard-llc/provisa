# Copyright (c) 2026 Kenneth Stott
# Canary: d77b53bb-d930-484f-b021-4450c6cee1e1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ClickHouseDriver.execute() sends a statement's values beside it: the DIRECT terminal writes
the statement for clickhouse-connect's client-side ``%(pN)s`` binding (REQ-913, its literal ``%``
doubled), and the driver hands the client the text and ``{"pN": value}`` as written. Confirmed
live (federated_join via GraphQL, perf-bench): a placeholder that reached the wire unbound was a
ClickHouse syntax error.
"""

from __future__ import annotations

import asyncio

import pyarrow as pa

from provisa.executor.drivers.clickhouse import ClickHouseDriver
from provisa.transpiler.bind_style import CLICKHOUSE_CONNECT
from tests.bound_statements import authored, bound


def _clickhouse(sql: str, values: list):
    """``sql`` written for clickhouse-connect, as the DIRECT terminal writes it."""
    return bound(sql, values, style=CLICKHOUSE_CONNECT, dialect="clickhouse")


#: A server new enough to write every type as Arrow (REQ-2194).
_SERVER_VERSION = "26.8.46.6"


def _context(query=None, parameters=None, **_kw):
    """clickhouse-connect's own query context, as the client makes it for a statement."""
    from clickhouse_connect.driver.query import QueryContext

    return QueryContext(query=query or "", parameters=parameters)


def _arrow(rows, cols) -> pa.Table:
    """The table the server's Arrow output reads as for ``rows`` under ``cols`` (REQ-2194)."""
    columns = list(zip(*rows)) if rows else [[] for _ in cols]
    return pa.table({c: pa.array(list(v)) for c, v in zip(cols, columns)})


class _FakeClient:
    server_version = _SERVER_VERSION

    def __init__(self, rows=None, cols=None):
        self._rows = rows or []
        self._cols = cols or []
        self.last_sql: str | None = None
        self.last_parameters = None

    create_query_context = staticmethod(_context)

    def query_arrow(self, sql, parameters=None, settings=None, use_strings=None):
        self.last_sql = sql
        self.last_parameters = parameters
        return _arrow(self._rows, self._cols)

    def close(self):
        pass


def _make_driver(rows=None, cols=None) -> tuple[ClickHouseDriver, _FakeClient]:
    from provisa.core.sync_pool import BlockingPool

    driver = ClickHouseDriver()
    client = _FakeClient(rows=rows, cols=cols)
    # the driver's pool, holding this one client
    driver._pool = BlockingPool(
        lambda: client,
        lambda c: c.close(),
        minsize=1,
        maxsize=1,
        wait_s=5.0,
        name="clickhouse:test",
    )
    return driver, client


class TestClickHouseDriverParameterSubstitution:
    def test_no_params_passed_as_is(self):
        driver, client = _make_driver(rows=[(42,)], cols=["n"])
        result = asyncio.run(driver.execute(authored("SELECT 42 AS n", "clickhouse")))
        assert result.rows == [(42,)]
        assert result.column_names == ["n"]
        assert client.last_sql == "SELECT 42 AS n"
        assert client.last_parameters is None

    def test_a_parameter_is_written_as_the_clients_named_placeholder_and_bound(self):
        driver, client = _make_driver(rows=[("x",)], cols=["v"])
        asyncio.run(driver.execute(_clickhouse("SELECT $1 AS v", ["x"])))
        assert client.last_sql == "SELECT %(p1)s AS v"
        assert client.last_parameters == {"p1": "x"}

    def test_multiple_params_all_bound(self):
        driver, client = _make_driver(rows=[], cols=["a", "b"])
        asyncio.run(driver.execute(_clickhouse("SELECT $1, $2", ["lo", "hi"])))
        assert client.last_sql == "SELECT %(p1)s, %(p2)s"
        assert client.last_parameters == {"p1": "lo", "p2": "hi"}

    def test_a_tenth_parameter_is_not_taken_for_the_first(self):
        """$10 is written as its own placeholder, never as $1 followed by a 0."""
        driver, client = _make_driver(rows=[], cols=["a"])
        params = list(range(10))  # 10 values -> $1..$10
        asyncio.run(driver.execute(_clickhouse("SELECT $1, $10", params)))
        assert client.last_sql == "SELECT %(p1)s, %(p10)s"
        assert client.last_parameters is not None
        assert client.last_parameters["p1"] == 0
        assert client.last_parameters["p10"] == 9

    def test_a_literal_percent_is_doubled_for_the_clients_formatting(self):
        driver, client = _make_driver(rows=[], cols=["v"])
        asyncio.run(driver.execute(_clickhouse("SELECT $1 AS v WHERE 'a%' LIKE 'a%'", ["x"])))
        assert client.last_sql == "SELECT %(p1)s AS v WHERE 'a%%' LIKE 'a%%'"


class TestClickHouseDriverSessions:
    """One clickhouse-connect client is one session and a session runs one query at a time
    (REQ-1882): each in-flight request checks out its own client, and the pool bounds them."""

    @staticmethod
    def _driver(monkeypatch, max_pool: int):
        import threading

        import clickhouse_connect

        opened: list = []
        lock = threading.Lock()

        class _Session:
            server_version = _SERVER_VERSION
            server_settings: dict = {}

            def __init__(self) -> None:
                self.in_flight = 0
                self.overlapped = False
                self.closed = False

            create_query_context = staticmethod(_context)

            def query_arrow(self, sql, parameters=None, settings=None, use_strings=None):
                import time

                with lock:
                    self.in_flight += 1
                    self.overlapped = self.overlapped or self.in_flight > 1
                time.sleep(0.05)
                with lock:
                    self.in_flight -= 1
                return _arrow([(1,)], ["n"])

            def close(self):
                self.closed = True

        def _get_client(**kwargs):
            session = _Session()
            with lock:
                opened.append(session)
            return session

        monkeypatch.setattr(clickhouse_connect, "get_client", _get_client)
        driver = ClickHouseDriver()
        asyncio.run(driver.connect("h", 8123, "default", "u", "p", min_pool=1, max_pool=max_pool))
        return driver, opened

    def test_concurrent_requests_never_share_a_session(self, monkeypatch):
        import threading

        driver, opened = self._driver(monkeypatch, max_pool=3)
        start = threading.Barrier(9)
        errors: list[BaseException] = []

        def _request() -> None:
            try:
                start.wait(timeout=10)
                assert asyncio.run(
                    driver.execute(authored("SELECT 1 AS n", "clickhouse"))
                ).rows == [(1,)]
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_request) for _ in range(9)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        assert not errors, errors[:1]
        assert not any(s.overlapped for s in opened), "two requests ran on one session at once"
        assert 1 <= len(opened) <= 3, f"the pool opened {len(opened)} sessions for max_pool=3"

    def test_close_closes_every_session(self, monkeypatch):
        driver, opened = self._driver(monkeypatch, max_pool=2)
        asyncio.run(driver.execute(authored("SELECT 1 AS n", "clickhouse")))
        asyncio.run(driver.close())
        assert opened and all(s.closed for s in opened) and not driver.is_connected


def test_a_pooled_client_names_no_server_session(monkeypatch):
    """A ClickHouse session admits one statement at a time and is released a moment after its
    answer is read; a pooled client goes to the next request at once. Every client the driver
    opens -- pooled, and the cancel's own -- names no session (#134, #189)."""
    import asyncio

    import clickhouse_connect

    from provisa.executor.drivers.clickhouse import ClickHouseDriver

    asked: list[dict] = []

    class _Client:
        server_version = _SERVER_VERSION
        server_settings: dict = {}

        def command(self, *_a, **_k):
            return None

        def close(self):
            return None

    def _get_client(**kwargs):
        asked.append(kwargs)
        return _Client()

    monkeypatch.setattr(clickhouse_connect, "get_client", _get_client)
    driver = ClickHouseDriver()
    asyncio.run(driver.connect("h", 8123, "default", "u", "p", min_pool=2, max_pool=2))
    driver._kill_query("abc")  # noqa: SLF001

    assert len(asked) == 3
    for kwargs in asked:
        assert kwargs["autogenerate_session_id"] is False
        assert "session_id" not in kwargs


class TestServerVersionAtConnect:
    """DIRECT results are read as Arrow, and a ClickHouse server before 26 refuses UUID in Arrow
    output: an older server is refused at connect, by name and with its version (REQ-2194)."""

    @staticmethod
    def _connect(monkeypatch, version: str | None) -> list:
        import clickhouse_connect

        opened: list = []

        class _Client:
            def __init__(self) -> None:
                self.server_version = version
                self.server_settings: dict = {}
                self.closed = False

            def close(self):
                self.closed = True

        def _get_client(**_kwargs):
            client = _Client()
            opened.append(client)
            return client

        monkeypatch.setattr(clickhouse_connect, "get_client", _get_client)
        driver = ClickHouseDriver()
        asyncio.run(driver.connect("h", 8123, "default", "u", "p", min_pool=1, max_pool=2))
        return opened

    def test_a_server_older_than_26_is_refused_by_name_with_its_version(self, monkeypatch):
        import pytest

        from provisa.executor.drivers.clickhouse import ClickHouseServerTooOld

        with pytest.raises(ClickHouseServerTooOld) as refused:
            self._connect(monkeypatch, "24.3.18.7")
        message = str(refused.value)
        assert "ClickHouse server 24.3.18.7 is older than 26" in message
        assert "ClickHouse 26 or later" in message
        assert "UUID" in message

    def test_the_refused_client_is_closed(self, monkeypatch):
        import clickhouse_connect
        import pytest

        from provisa.executor.drivers.clickhouse import ClickHouseServerTooOld

        made: list = []

        class _Client:
            server_version = "25.12.1.1"

            def __init__(self) -> None:
                self.closed = False

            def close(self):
                self.closed = True

        def _get_client(**_kwargs):
            made.append(_Client())
            return made[-1]

        monkeypatch.setattr(clickhouse_connect, "get_client", _get_client)
        with pytest.raises(ClickHouseServerTooOld, match="ClickHouse server 25.12.1.1"):
            asyncio.run(ClickHouseDriver().connect("h", 8123, "default", "u", "p"))
        assert made and all(c.closed for c in made)

    def test_a_server_without_a_readable_version_is_refused(self, monkeypatch):
        import pytest

        from provisa.executor.drivers.clickhouse import ClickHouseServerTooOld

        with pytest.raises(ClickHouseServerTooOld, match="no readable version"):
            self._connect(monkeypatch, None)

    def test_a_26_server_connects(self, monkeypatch):
        opened = self._connect(monkeypatch, "26.10.12.13")
        assert opened and not any(c.closed for c in opened)
