# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0b7c92-3a1d-4f68-9c47-d2b8e6a1f035
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A refused write is in the audit log, as a refused read is (REQ-1386).

The deployment and the clients are test_write_admission_every_surface's: there each write below is
refused; here each refusal is one 403 row of ``query_audit_log``, the rows ``policy_denials``
reports, naming the role, the transport and the table. ``region_only`` holds the write right and no
delete grant; ``east_reader`` holds no write right; ``east_writer`` may write only its own rows.
"""

# Requirements: REQ-039, REQ-868, REQ-1386, REQ-2074

from __future__ import annotations

import time

import pytest
import sqlalchemy as sa

from tests.integration.test_write_admission_every_surface import (
    _SEED,
    _SURFACES,
    _copy_in,
    _http,
    _pgwire,
    _sql_http,
    server,  # noqa: F401 - the module's fixture
    source,  # noqa: F401 - the module's fixture
)

pytestmark = [pytest.mark.integration]

#: The transport each surface's rows name.
_TRANSPORT = {
    "sql_http": "http",
    "pgwire": "pgwire",
    "mcp": "mcp",
    "cypher_http": "http",
    "bolt": "bolt",
    "graphql": "http",
}


class _Log:
    """The deployment's audit log, from its last mark."""

    def __init__(self, engine: sa.Engine) -> None:
        self._engine = engine
        with engine.connect() as conn:
            self._schema = conn.execute(
                sa.text(
                    "SELECT table_schema FROM information_schema.tables "
                    "WHERE table_name = 'query_audit_log' AND table_schema LIKE 'org%'"
                )
            ).scalar_one()
            self._table = conn.execute(
                sa.text(
                    f'SELECT id FROM "{self._schema}".registered_tables '
                    "WHERE table_name = 'orders'"
                )
            ).scalar_one()
        self._since = 0
        self.mark()

    def mark(self) -> None:
        """Read the log from here on."""
        self._since = max((row[0] for row in self._rows()), default=self._since)

    def _rows(self) -> list[tuple]:
        with self._engine.connect() as conn:
            return [
                tuple(row)
                for row in conn.execute(
                    sa.text(
                        "SELECT id, role_id, source, table_ids, status_code "
                        f'FROM "{self._schema}".query_audit_log WHERE id > :since ORDER BY id'
                    ),
                    {"since": self._since},
                )
            ]

    def denials(self, want: int) -> list[tuple[str, str, bool]]:
        """Each denial since the last mark: its role, its transport, and whether it names the
        table. The writer has its own thread, so the log is read until it holds ``want`` and has
        been still for a second."""
        ends = time.monotonic() + 30
        still_since, last = time.monotonic(), self._rows()
        while time.monotonic() < ends:
            time.sleep(0.1)
            now = self._rows()
            if now != last:
                still_since, last = time.monotonic(), now
            enough = sum(row[4] == 403 for row in now) >= want
            if enough and time.monotonic() - still_since > 1:
                break
        return [(role, by, self._names(ids)) for _, role, by, ids, status in last if status == 403]

    def _names(self, table_ids) -> bool:
        return [int(i) for i in table_ids] == [self._table]


@pytest.fixture
def log(server):  # noqa: F811
    engine = sa.create_engine(server.url, isolation_level="AUTOCOMMIT")
    yield _Log(engine)
    engine.dispose()


@pytest.mark.parametrize("surface", sorted(_SURFACES))
def test_each_refused_write_is_one_denial(server, source, log, surface):  # noqa: F811
    s, by = _SURFACES[surface], _TRANSPORT[surface]
    for role, write in (
        ("east_reader", lambda: s.insert(server, "east_reader", 10, "east")),
        ("east_reader", lambda: s.set_region(server, "east_reader", 1, "changed")),
        ("east_reader", lambda: s.delete(server, "east_reader", 1)),
        # no grant to delete, whatever else it may write
        ("region_only", lambda: s.delete(server, "region_only", 2)),
        # a row outside the filter its grant holds
        ("east_writer", lambda: s.insert(server, "east_writer", 30, "west")),
    ):
        log.mark()
        accepted, answer = write()
        assert not accepted, answer
        assert log.denials(1) == [(role, by, True)], answer
    assert source() == _SEED


@pytest.mark.parametrize("surface", sorted(_SURFACES))
def test_an_admitted_write_is_no_denial(server, source, log, surface):  # noqa: F811
    accepted, answer = _SURFACES[surface].insert(server, "org_admin", 10, "north")
    assert accepted, answer
    assert log.denials(0) == []


def test_a_refused_read_is_one_denial(server, log):  # noqa: F811
    """What a write's refusal is recorded as."""
    accepted, answer = _sql_http(server, "east_reader", "SELECT * FROM duckdb_secrets()")
    assert not accepted, answer
    assert [(role, by) for role, by, _ in log.denials(1)] == [("east_reader", "http")]


def test_a_mutation_refused_when_compiled_is_one_denial(server, source, log):  # noqa: F811
    mutation = "mutation { s__deleteOrders(where: {id: {eq: 2}}) { affected_rows } }"
    status, answer = _http(server, "region_only", "POST", "/data/compile", {"query": mutation})
    assert status == 403 and "not permitted to delete" in answer, (status, answer)
    assert log.denials(1) == [("region_only", "http", True)]


def test_a_write_refused_on_the_extended_protocol_is_one_denial(server, source, log):  # noqa: F811
    """Refused at its Describe, which governs it; its Execute never runs."""
    import psycopg

    with _pgwire(server, "region_only") as conn:
        with pytest.raises(psycopg.Error, match="not permitted to delete"):
            conn.execute("DELETE FROM sales.orders WHERE id = %s", (2,), prepare=True)
    assert log.denials(1) == [("region_only", "pgwire", True)]
    assert source() == _SEED


@pytest.mark.parametrize(
    "role,line,refusal",
    [
        ("east_reader", "50\teast", "'write' right"),  # before any data is asked for
        ("east_writer", "53\twest", "outside role 'east_writer'"),  # over the rows it was sent
    ],
)
def test_a_refused_bulk_load_is_one_denial(server, source, log, role, line, refusal):  # noqa: F811
    import psycopg

    with pytest.raises(psycopg.Error, match=refusal):
        _copy_in(server, role, [line])
    assert log.denials(1) == [(role, "pgwire", True)]
    assert source() == _SEED


def _flight_sql(boot, role: str):
    import adbc_driver_flightsql.dbapi as flightsql

    return flightsql.connect(
        f"grpc://127.0.0.1:{boot.ports['flight']}",
        db_kwargs={"adbc.flight.sql.rpc.call_header.x-provisa-role": role},
        autocommit=True,
    )


def _flight_update(boot, role: str) -> None:
    with _flight_sql(boot, role) as conn, conn.cursor() as cur:
        cur.adbc_statement.set_sql_query("DELETE FROM sales.orders WHERE id = 2")
        cur.adbc_statement.execute_update()


def _flight_ingest(boot, role: str) -> None:
    import pyarrow as pa

    rows = pa.table({"id": pa.array([40], pa.int64()), "region": ["west"]})
    with _flight_sql(boot, role) as conn, conn.cursor() as cur:
        cur.adbc_ingest("orders", rows, mode="append", db_schema_name="sales")


def _flight_graphql(boot, role: str) -> None:
    import json

    import pyarrow.flight as fl

    query = "mutation { s__deleteOrders(where: {id: {eq: 2}}) { affected_rows } }"
    client = fl.connect(f"grpc://127.0.0.1:{boot.ports['flight']}")
    try:
        client.do_get(fl.Ticket(json.dumps({"query": query, "role": role}).encode())).read_all()
    finally:
        client.close()


def _airport_insert(boot, role: str) -> None:
    import pyarrow as pa
    import pyarrow.flight as fl

    rows = pa.table({"id": pa.array([41], pa.int64()), "region": ["west"]})
    client = fl.connect(f"grpc://127.0.0.1:{boot.ports['airport']}")
    options = fl.FlightCallOptions(
        headers=[
            (b"authorization", f"Bearer {role}".encode()),
            (b"airport-operation", b"insert"),
            (b"airport-flight-path", b"sales/orders"),
        ]
    )
    try:
        writer, reader = client.do_exchange(fl.FlightDescriptor.for_path("orders"), options)
        writer.begin(rows.schema)
        writer.write_table(rows)
        writer.done_writing()
        reader.read_all()
        writer.close()
    finally:
        client.close()


@pytest.mark.parametrize(
    "write,by",
    [
        (_flight_update, "flight"),
        (_flight_ingest, "flight"),
        (_flight_graphql, "flight"),
        (_airport_insert, "airport"),
    ],
    ids=["flight_sql_update", "flight_sql_ingest", "flight_graphql", "airport"],
)
def test_a_refused_write_over_arrow_flight_is_one_denial(server, source, log, write, by):  # noqa: F811
    role = "region_only"
    with pytest.raises(Exception, match="not permitted|write access|does not permit"):  # noqa: B017
        write(server, role)
    assert log.denials(1) == [(role, by, True)]
    assert source() == _SEED
