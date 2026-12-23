# Copyright (c) 2026 Kenneth Stott
# Canary: 3c1f7a52-9e0d-4b6a-8f21-6d5e2a7c4b19
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404 (amended 2026-12-23): a source read only through the compiled adapter is in use. A
server whose nested read is answered by the adapter alone, for several periods of the indexes'
schedule, keeps reading the list per row of its parent by the child's index: no statement it sends
is grouped, and each costs PostgreSQL no more than twice what the same per-row statement costs
run ad hoc.

The statements and their times are those the source logged."""

# Requirements: REQ-2404

from __future__ import annotations

import re
import statistics
import tempfile
import time
from pathlib import Path

import httpx
import psycopg
import pytest
import yaml

from tests.embedded_pg import DATABASE, PASSWORD, ROLE, start_local_postgres

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

_ADMIN = "org_admin"
#: The schedule's period, in minutes: six seconds.
_MINUTES = "0.1"
_PERIOD_S = 6.0
_REGIONS = 1000
#: Every statement logged with its time, each line led by the client's application name.
_LOGGED = {"log_min_duration_statement": "0", "log_line_prefix": "'%a|'"}
_AD_HOC = "adhoc"
#: How the statement reads a list: per row of its parent.
_PER_ROW = "LATERAL"
_QUERY = "query($r: String!) { customers(where: {region: {eq: $r}}) { id orders { id } } }"
_EXECUTED = re.compile(
    r"(?ms)^(?P<app>[^|\n]*)\|LOG:  duration: (?P<ms>[\d.]+) ms  (?:execute [^:\n]*|statement): (?P<sql>.*?)"
    r"(?:^[^|\n]*\|DETAIL:  [Pp]arameters: (?P<params>[^\n]*)\n)?(?=^[^|\n]*\||\Z)"
)


def _table(name: str, columns: dict[str, str]) -> dict:
    return {
        "source_id": "shop_pg",
        "domain_id": "shop",
        "schema": "public",
        "table": name,
        "columns": [
            {
                "name": column,
                "data_type": kind,
                "is_primary_key": column == "id",
                "visible_to": [_ADMIN],
            }
            for column, kind in columns.items()
        ],
    }


def _config(pg) -> dict:
    return {
        "federation_engine": "pg",
        "auth": {
            "provider": "none",
            "assignments_source": "provisa",
            "default_assignments": [{"domain_id": "*", "role_id": _ADMIN}],
        },
        "naming": {"domain_prefix": False, "rules": []},
        "cache": {"enabled": False},
        "domains": [{"id": "shop", "description": "Shop"}],
        "roles": [],
        "sources": [
            {
                "id": "shop_pg",
                "type": "postgresql",
                "host": "127.0.0.1",
                "port": pg.port,
                "database": DATABASE,
                "username": ROLE,
                "password": PASSWORD,
                "replicate": -1,
            }
        ],
        "tables": [
            _table("customers", {"id": "integer", "region": "varchar"}),
            _table("orders", {"id": "integer", "customer_id": "integer"}),
        ],
        "relationships": [
            {
                "id": "customers-orders",
                "source_table_id": "customers",
                "target_table_id": "orders",
                "source_column": "id",
                "target_column": "customer_id",
                "cardinality": "one-to-many",
                "graphql_alias": "orders",
            }
        ],
    }


@pytest.fixture(scope="module")
def stack():
    from tests.integration.isolated_server import IsolatedServer

    source = start_local_postgres(settings=_LOGGED)
    try:
        store = start_local_postgres(fdws=True)
        try:
            with psycopg.connect(source.dsn(), autocommit=True) as conn:
                for statement in (
                    "CREATE TABLE customers (id int PRIMARY KEY, region text)",
                    "CREATE TABLE orders (id int PRIMARY KEY, customer_id int)",
                    # 20 customers a region, 50 orders a customer: a grouped read scans a million.
                    f"INSERT INTO customers SELECT g, 'r' || g % {_REGIONS}"
                    " FROM generate_series(0, 19999) g",
                    "INSERT INTO orders SELECT g, g % 20000 FROM generate_series(1, 1000000) g",
                    "CREATE INDEX ON customers (region)",
                    "CREATE INDEX ON orders (customer_id)",
                    "ANALYZE",
                ):
                    conn.execute(statement)  # pyright: ignore[reportArgumentType]
            with tempfile.TemporaryDirectory() as workdir:
                path = Path(workdir) / "config.yaml"
                path.write_text(yaml.safe_dump(_config(source)))
                server = IsolatedServer(
                    "adapter_reads_answered",
                    engine="pg",
                    config=str(path),
                    control_plane="own",
                    app="tests.kept_reads_main:app",
                    env={
                        "PROVISA_MATERIALIZE_URL": store.dsn(),
                        "PROVISA_ENGINE_URL": store.dsn(),
                        "PROVISA_SOURCE_INDEXES_MINUTES": _MINUTES,
                        "PROVISA_AUDIT_QUERY_LOG": "false",
                        "OTEL_SDK_DISABLED": "true",
                    },
                )
                try:
                    server.start()
                    yield server, source
                finally:
                    server.stop_process()
        finally:
            store.stop()
    finally:
        source.stop()


def _served(srv) -> int:
    return httpx.get(f"{srv.base_url}/test/state", timeout=30).json()["served"]


def _ask(srv, n: int) -> None:
    response = httpx.post(
        f"{srv.base_url}/data/graphql",
        json={"query": _QUERY, "variables": {"r": f"r{n % _REGIONS}"}},
        headers={"X-Provisa-Role": _ADMIN},
        timeout=120,
    )
    assert response.status_code == 200, f"{response.text}\n{srv.dump_stderr_debug()[-6000:]}"
    payload = response.json()
    assert "errors" not in payload, f"{payload}\n{srv.dump_stderr_debug()[-6000:]}"
    customers = payload["data"]["customers"]
    assert len(customers) == 20 and all(len(c["orders"]) == 50 for c in customers), payload


def _executed(pg, since: int) -> list[re.Match]:
    """Each statement ``pg`` ran since byte ``since`` of its log: who sent it, its time, its text
    and its parameters."""
    with (pg.root / "postgres.log").open("rb") as held:
        held.seek(since)
        said = held.read().decode(errors="replace")
    return [m for m in _EXECUTED.finditer(said) if "orders" in m["sql"]]


def _log_size(pg) -> int:
    return (pg.root / "postgres.log").stat().st_size


def _kept_per_row(srv, pg) -> None:
    """Ask until the adapter answers without a break, by a statement that reads per row."""
    deadline, since, n = time.monotonic() + 180, None, 0
    while since is None or time.monotonic() - since < 2:
        assert time.monotonic() < deadline, srv.dump_stderr_debug()[-8000:]
        mark, served = _log_size(pg), _served(srv)
        _ask(srv, n)
        n += 1
        sent = _executed(pg, mark)
        steady = _served(srv) > served and all(_PER_ROW in m["sql"] for m in sent)
        if not steady:
            since = None
        elif since is None:
            since = time.monotonic()


def _ad_hoc_ms(pg, statement: re.Match) -> float:
    """The median time PostgreSQL takes to run ``statement`` parsed afresh each time."""
    assert statement["params"], statement.group(0)[:3000]
    values = [
        v.encode() for v in re.findall(r"\$\d+ = '((?:[^']|'')*)'", statement["params"] or "")
    ]
    values = [v.replace(b"''", b"'") for v in values]
    with psycopg.connect(pg.dsn(), autocommit=True, application_name=_AD_HOC) as conn:
        mark = _log_size(pg)
        for _ in range(30):
            result = conn.pgconn.exec_params(statement["sql"].strip().encode(), values)
            assert result.status == psycopg.pq.ExecStatus.TUPLES_OK, result.error_message
    times = [float(m["ms"]) for m in _executed(pg, mark) if m["app"] == _AD_HOC]
    assert len(times) >= 30, times
    return statistics.median(times)


def test_a_nested_read_served_only_by_the_adapter_stays_per_row(stack):
    srv, source = stack
    _kept_per_row(srv, source)
    mark, began = _log_size(source), time.time()
    # Until the adapter alone has answered for longer than two periods of the schedule: two of
    # its reads, at least, came with no compile asking of the source between them, the second of
    # which quiets a source nothing counted as answered.
    deadline = time.monotonic() + 12 * _PERIOD_S
    asked, python, alone_since = 0, 0, time.monotonic()
    while time.monotonic() - alone_since < 2.5 * _PERIOD_S:
        assert time.monotonic() < deadline, (asked, python)
        served = _served(srv)
        _ask(srv, asked)
        asked += 1
        if _served(srv) == served:
            python += 1
            alone_since = time.monotonic()
    time.sleep(0.5)  # the source log's last lines
    sent = [m for m in _executed(source, mark) if m["app"] != _AD_HOC]
    assert sent, "the source was sent nothing"
    grouped = [m["sql"] for m in sent if _PER_ROW not in m["sql"]]
    assert not grouped, f"{len(grouped)} of {len(sent)} statements grouped:\n{grouped[0][:3000]}"
    # Nothing ended what the adapter keeps: no source's facts were dropped.
    moves = [
        m for at, m in httpx.get(f"{srv.base_url}/test/moves", timeout=30).json() if at >= began
    ]
    assert not moves, (asked, python, moves[-4:])
    sent_ms = statistics.median(float(m["ms"]) for m in sent)
    ad_hoc = _ad_hoc_ms(source, sent[-1])
    assert sent_ms <= 2 * ad_hoc, (sent_ms, ad_hoc)
