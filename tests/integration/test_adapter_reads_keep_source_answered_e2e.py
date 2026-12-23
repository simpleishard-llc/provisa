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
is grouped, and PostgreSQL reads of the child only the rows the answers hold, by its index, where
the grouped form scans the whole of it.

The statements are those the source logged, and the rows those it counted
(``pg_stat_user_tables``): neither depends on how fast the machine is."""

# Requirements: REQ-2404

from __future__ import annotations

import re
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
#: 200 customers a region and 50 orders a customer. A grouped read of so many scans the orders; of
#: a region of 20 customers PostgreSQL reads them by the index in either form, the same rows.
_REGIONS, _CUSTOMERS, _ORDERS = 100, 20_000, 1_000_000
_IN_REGION = _CUSTOMERS // _REGIONS
_OF_CUSTOMER = _ORDERS // _CUSTOMERS
_ROWS_A_READ = _IN_REGION * _OF_CUSTOMER
#: The longest a PostgreSQL session keeps what it counted to itself: ten seconds idle, one at work.
_COUNTED_S = 11.0
#: Every statement logged, each line led by the client's application name.
_LOGGED = {"log_min_duration_statement": "0", "log_line_prefix": "'%a|'"}
#: How the statement reads a list: per row of its parent.
_PER_ROW = "LATERAL"
_QUERY = "query($r: String!) { customers(where: {region: {eq: $r}}) { id orders { id } } }"
_EXECUTED = re.compile(
    r"(?ms)^[^|\n]*\|LOG:  duration: [\d.]+ ms  (?:execute [^:\n]*|statement): (?P<sql>.*?)"
    r"(?=^[^|\n]*\||\Z)"
)
#: The grouped form of the read, as the server states it of a source it knows no index of.
_GROUPED = """
WITH c AS (SELECT * FROM customers WHERE region = 'r1')
SELECT c.id, o.read FROM c LEFT JOIN (
  SELECT customer_id, json_agg(json_build_object('id', id)) AS read FROM orders
  WHERE customer_id IN (SELECT id FROM c) GROUP BY customer_id
) o ON o.customer_id = c.id
"""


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
                    f"INSERT INTO customers SELECT g, 'r' || g % {_REGIONS}"
                    f" FROM generate_series(0, {_CUSTOMERS - 1}) g",
                    f"INSERT INTO orders SELECT g, g % {_CUSTOMERS}"
                    f" FROM generate_series(1, {_ORDERS}) g",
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
    assert len(customers) == _IN_REGION, len(customers)
    assert all(len(c["orders"]) == _OF_CUSTOMER for c in customers), customers[0]


def _executed(pg, since: int) -> list[str]:
    """Each statement of the orders ``pg`` ran since byte ``since`` of its log."""
    with (pg.root / "postgres.log").open("rb") as held:
        held.seek(since)
        said = held.read().decode(errors="replace")
    return [m["sql"] for m in _EXECUTED.finditer(said) if '"orders"' in m["sql"]]


def _counted(pg) -> tuple[int, int]:
    """How many rows of the orders ``pg`` has counted as read: by scans of the whole table, and by
    its indexes."""
    with psycopg.connect(pg.dsn(), autocommit=True) as conn:
        row = conn.execute(
            "SELECT seq_tup_read, idx_tup_fetch FROM pg_stat_user_tables WHERE relname = 'orders'"
        ).fetchone()
    assert row is not None
    return row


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
        steady = _served(srv) > served and all(_PER_ROW in sql for sql in sent)
        if not steady:
            since = None
        elif since is None:
            since = time.monotonic()


def _grouped_scans(pg) -> None:
    """Of this data, the grouped form is one the count of the rows read tells apart."""
    with psycopg.connect(pg.dsn(), autocommit=True) as conn:
        plan = "\n".join(row[0] for row in conn.execute(f"EXPLAIN {_GROUPED}"))  # pyright: ignore[reportArgumentType]
    assert "Seq Scan on orders" in plan, plan


def test_a_nested_read_served_only_by_the_adapter_stays_per_row(stack):
    srv, source = stack
    _grouped_scans(source)
    _kept_per_row(srv, source)
    mark, began = _log_size(source), time.time()
    # Until the adapter alone has answered for longer than two periods of the schedule: two of
    # its reads, at least, came with no compile asking of the source between them, the second of
    # which quiets a source nothing counted as answered. A read that goes to Python starts that
    # over, so the wait has an end, and what was sent by then says why.
    started = alone_since = time.monotonic()
    deadline = started + 12 * _PERIOD_S
    asked, python, alone_s = 0, 0, 0.0
    before, counted_from = None, mark
    while alone_s < 2.5 * _PERIOD_S and time.monotonic() < deadline:
        # What the source read before the adapter answered alone is counted by now. Nothing stops
        # asking meanwhile: a source nobody reads goes quiet.
        if before is None and time.monotonic() - started >= _COUNTED_S:
            before, counted_from = _counted(source), _log_size(source)
        served = _served(srv)
        _ask(srv, asked)
        asked += 1
        if _served(srv) == served:
            python += 1
            alone_since = time.monotonic()
        alone_s = time.monotonic() - alone_since
    assert before is not None
    moves = [
        m for at, m in httpx.get(f"{srv.base_url}/test/moves", timeout=30).json() if at >= began
    ]
    time.sleep(_COUNTED_S)  # the source's last counts, and its log's last lines
    after = _counted(source)
    sent, counted = _executed(source, mark), _executed(source, counted_from)
    scanned, fetched = (now - then for now, then in zip(after, before, strict=True))
    read = f"{scanned} rows scanned, {fetched} by index, {len(counted)} of {len(sent)} statements"
    assert counted, "the source was sent nothing"
    grouped = [sql for sql in sent if _PER_ROW not in sql]
    assert not grouped, (
        f"{len(grouped)} of {len(sent)} statements grouped ({read}):\n{grouped[0][:3000]}"
    )
    # Nothing ended what the adapter keeps: no source's facts were dropped.
    assert not moves, (asked, python, moves[-4:])
    assert alone_s >= 2.5 * _PERIOD_S, (asked, python, alone_s)
    # Each statement read the rows of its answer by the index, and no other. Those sent just before
    # the first count may be in the second one alone.
    assert scanned == 0, read
    assert len(counted) * _ROWS_A_READ <= fetched <= len(sent) * _ROWS_A_READ, read
