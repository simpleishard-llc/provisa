# Copyright (c) 2026 Kenneth Stott
# Canary: 70152430-1279-4c74-b23e-769f467bfac3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""End-to-end DuckDB `ATTACH ... TYPE postgres` against the Provisa pgwire server (REQ-883).

This is the live-client verification REQ-883 lists as REMAINING: a real DuckDB
engine speaks libpq to the running ProvisaServer and reads a governed table. It
exercises, in one flow, the capability set DuckDB's `postgres` extension drives:

  (1) libpq startup + auth handshake (trust mode here)
  (2) catalog introspection over pg_namespace/pg_class/pg_attribute/pg_type/... —
      answered by the real catalog route, on a real control plane holding the model
  (3) the bulk read path: DuckDB wraps the scan as
      `COPY (SELECT ...) TO STDOUT (FORMAT binary)` and decodes the PG binary
      COPY stream using the OIDs the catalog reported — so a type/OID mismatch
      surfaces as a DuckDB decode error, not a silent wrong value
  (4) BEGIN/COMMIT/SET TRANSACTION accepted as no-ops (no real isolation)
  (5) SINGLE-STREAM scan only — ctid parallelism is a non-goal (PGW-023): the
      catalog reports relpages/reltuples ~ 0 so DuckDB never elects it.

The catalog is REAL (the model of SchemaInput, on a control plane's meta views: REQ-2190). Only
the two data-execution seams
(`plan_pgwire_sql` → DIRECT, `_execute_plan` → rows) are stubbed, because a live
Trino/RDBMS source is not available in unit-tier CI; the wire, catalog, and
binary-COPY encoder under test are all real.
"""

from __future__ import annotations

import socket
import threading
import time
from datetime import date, datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest

pytestmark = [pytest.mark.integration]

duckdb = pytest.importorskip("duckdb", reason="duckdb required for ATTACH e2e")

from tests.helpers import registry_write_ops, registry_write_returns_rows  # noqa: E402
from provisa.compiler.introspect import ColumnMetadata  # noqa: E402  # imports follow the duckdb importorskip guard
from provisa.compiler import naming as _naming  # noqa: E402  # imports follow the duckdb importorskip guard
from provisa.compiler.schema_gen import SchemaInput  # noqa: E402  # imports follow the duckdb importorskip guard
from provisa.compiler.context import build_context  # noqa: E402  # imports follow the duckdb importorskip guard
from provisa.executor.result import QueryResult  # noqa: E402  # imports follow the duckdb importorskip guard
from provisa.pgwire import catalog  # noqa: E402  # imports follow the duckdb importorskip guard
from provisa.pgwire.server import ProvisaConnection, ProvisaServer  # noqa: E402  # imports follow the duckdb importorskip guard
from tests.integration.conftest import no_replica_routes  # noqa: E402
from tests.pg_control_plane import fresh_control_plane  # noqa: E402
from tests.unit.pgwire.catalog_plane import Plane, plane_engine  # noqa: E402
from tests.role_state import with_surfaces  # noqa: E402
from tests.bound_statements import handed  # noqa: E402


# --- the governed table DuckDB will discover and scan --------------------------

_TABLES = [
    {
        "id": 1,
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema_name": "public",
        "table_name": "orders",
        "write_ops": registry_write_ops("postgresql"),
        "write_returns_rows": registry_write_returns_rows("postgresql"),
        "write_refused_forms": [],
        "columns": [
            {"column_name": "id", "visible_to": ["admin"]},
            {"column_name": "amount", "visible_to": ["admin"]},
            {"column_name": "region", "visible_to": ["admin", "clerk"]},
        ],
    },
    {
        "id": 2,
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema_name": "public",
        "table_name": "payments",
        "write_ops": registry_write_ops("postgresql"),
        "write_returns_rows": registry_write_returns_rows("postgresql"),
        "write_refused_forms": [],
        "columns": [
            {"column_name": "price", "visible_to": ["admin"]},
            {"column_name": "day", "visible_to": ["admin"]},
            {"column_name": "made_at", "visible_to": ["admin"]},
        ],
    },
]

_COL_TYPES: dict[int, list[ColumnMetadata]] = {
    1: [
        ColumnMetadata(column_name="id", data_type="integer", is_nullable=False),
        ColumnMetadata(column_name="amount", data_type="double", is_nullable=True),
        ColumnMetadata(column_name="region", data_type="varchar", is_nullable=True),
    ],
    2: [
        ColumnMetadata(column_name="price", data_type="decimal(10,2)", is_nullable=True),
        ColumnMetadata(column_name="day", data_type="date", is_nullable=True),
        ColumnMetadata(column_name="made_at", data_type="timestamp", is_nullable=True),
    ],
}

# The rows the stubbed scan returns — DuckDB must decode these from binary COPY.
_ROWS = [(1, 10.5, "west"), (2, 20.0, "east"), (3, 30.25, None)]
_COL_NAMES = ["id", "amount", "region"]
_COL_WIRE_TYPES = ["INTEGER", "DOUBLE", "VARCHAR"]

# The rows of the types that have a binary form of their own, never their text (REQ-2498).
_PAYMENTS = [
    (Decimal("1234.50"), date(2024, 3, 1), datetime(2024, 3, 1, 12, 0, 0, 7)),
    (Decimal("-0.01"), date(1969, 12, 31), datetime(1999, 12, 31, 23, 59, 59)),
    (None, None, None),
]
_PAYMENT_TYPES = ["DECIMAL(10,2)", "DATE", "TIMESTAMP"]


def _free_port() -> int:
    from provisa.core.port_lease import lease_port

    return lease_port()


# ``admin`` is served every column of ``orders``, ``clerk`` its ``region`` alone.
_ROLES = {
    role_id: {
        "description": "Test role.",
        "id": role_id,
        "capabilities": ["usage"],
        "domain_access": ["*"],
    }
    for role_id in ("admin", "clerk")
}


def _context_of(role: dict):
    return build_context(
        SchemaInput(
            tables=_TABLES,
            relationships=[],
            column_types=_COL_TYPES,
            naming_rules=[],
            role=dict(role),
            domains=[{"id": "sales", "graphql_alias": None}],
        )
    )


def _build_state():
    _naming.configure(gql="snake")
    state = with_surfaces(no_replica_routes(MagicMock()))
    state.contexts = {role_id: _context_of(role) for role_id, role in _ROLES.items()}
    state.rls_contexts = {}
    state.roles = {role_id: dict(role) for role_id, role in _ROLES.items()}
    # The registry a server loads, whose visible_to governance serves a role its columns by: since
    # DuckDB 2.0.1 a scan with an ORDER BY is described before its COPY, and a Describe is governed
    # by the pipeline itself, not by the seams below.
    state.tables = _TABLES
    state.schema_build_cache = {"column_types": _COL_TYPES, "tables": [], "domains": []}
    # As the real state: the org this deployment serves, which a sign-in without a credential's own
    # org is served in and every request span names (REQ-1266). Left to the mock, the span recorder
    # refuses it and the connection ends after its first answer.
    state.org_id = "default"
    # Trust mode: password ignored, username -> role_id.
    state.admin_db = None  # no control plane: no debug-trace settings to read (REQ-1910)
    state.auth_config = {"provider": "none"}
    state.auth_middleware_active = False
    state.masking_rules = {}
    state.source_types = {"sales-pg": "postgresql"}
    state.source_dialects = {"sales-pg": "postgres"}
    state.source_pools = handed(MagicMock())
    state.source_pools.has.return_value = False
    state.source_pools.source_ids = ["sales-pg"]
    state.server_limits = {}
    state.engine_conn = None
    state.schema_boot_id = "test-boot"
    state.schema_version = 1
    # A single-tenant deployment (a bare MagicMock attribute would read as multitenant).
    state.multitenancy = False

    from provisa.compiler.compiled_query_cache import CompiledQueryCache

    state.compiled_query_cache = CompiledQueryCache()
    state.routing_cache = CompiledQueryCache()
    return state


@pytest.fixture()
def pgwire_port(recorder_left_on):
    """Live ProvisaServer with a real catalog + stubbed data-execution seams, its request spans
    recorded by the span recorder as a served process's are (REQ-2442)."""
    import provisa.pgwire.server as _srv
    from provisa.pgwire import _pipeline as _pl
    from provisa.transpiler.router import Route

    state = _build_state()

    async def _fake_plan(sql: str, role_id: str, *, as_of=None, parsed=None):
        return _pl._Plan(
            approval_asked=False,
            read_table_ids=(),
            route=Route.DIRECT,
            sql=sql,
            source_id="sales-pg",
            dialect="postgres",
        )

    async def _fake_govern(
        statement, role_id: str, params=None, wire_formats=None, *, deliver, as_of=None
    ):
        sql = statement.text
        return _pl._Plan(
            approval_asked=False,
            read_table_ids=(),
            route=Route.DIRECT,
            sql=sql,
            source_id="sales-pg",
            dialect="postgres",
        )

    async def _fake_execute_plan(plan, _state=None):
        if "orders" in plan.sql:
            return QueryResult(rows=_ROWS, column_names=_COL_NAMES, column_types=_COL_WIRE_TYPES)
        if "payments" in plan.sql:
            return QueryResult(
                rows=_PAYMENTS,
                column_names=["price", "day", "made_at"],
                column_types=_PAYMENT_TYPES,
            )
        # Any other statement the extension sends that the catalog does not answer (its enum
        # probe, a constant SELECT ... LIMIT 0) is answered as an engine would answer it: with
        # the statement's own columns, so every statement of a batch returns its result set.
        cur = duckdb.connect().execute(plan.sql)
        return QueryResult(
            rows=cur.fetchall(),
            column_names=[d[0] for d in cur.description],
            column_types=[str(d[1]) for d in cur.description],
        )

    async def _fake_execute_sql(sql: str, role_id: str):
        return QueryResult(rows=_ROWS, column_names=_COL_NAMES, column_types=_COL_WIRE_TYPES)

    port = _free_port()
    conn = ProvisaConnection()
    server = ProvisaServer(("127.0.0.1", port), conn)

    # The server thread has no asyncio loop; the COPY/pipeline seams need one.
    import asyncio

    loop = asyncio.new_event_loop()
    loop_thread = threading.Thread(target=loop.run_forever, daemon=True)
    loop_thread.start()

    held = fresh_control_plane()
    with (
        patch.object(catalog, "_read_meta", Plane(plane_engine(held)).read),
        patch("provisa.api.app.state", state),
        patch.object(_srv, "state", state, create=True),
        patch.object(_pl, "plan_pgwire_sql", _fake_plan),
        patch.object(_pl, "govern_pgwire_plan", _fake_govern),
        patch.object(_pl, "_execute_plan", _fake_execute_plan),
        patch.object(_pl, "execute_pgwire_sql", _fake_execute_sql),
    ):
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        # Poll until the server thread actually accepts a connection. A fixed sleep under-provisions
        # under full-suite load (the in-process server thread starves for the GIL), so the DuckDB
        # client would attach before the catalog/COPY path is serving — surfacing as
        # "table does not exist" or a truncated binary-COPY "out of buffer" decode.
        _deadline = time.time() + 30
        while time.time() < _deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError(f"pgwire server did not accept connections on {port} within 30s")
        try:
            yield port, state
        finally:
            server.shutdown()
            loop.call_soon_threadsafe(loop.stop)
            held.close()


def _attach(port: int, user: str = "admin"):
    con = duckdb.connect()
    con.execute("INSTALL postgres")
    con.execute("LOAD postgres")
    dsn = f"host=127.0.0.1 port={port} dbname=provisa user={user} password=x"
    con.execute(f"ATTACH '{dsn}' AS prov (TYPE postgres, READ_ONLY)")
    return con


# --- capability (1)+(2): ATTACH completes, DuckDB discovers the table ----------


def test_attach_and_discover_table(pgwire_port):
    port, _ = pgwire_port
    con = _attach(port)
    tables = con.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_catalog = 'prov' AND table_name = 'orders'"
    ).fetchall()
    con.close()
    assert ("orders",) in tables


# --- capability (2)+(3): scan reads rows and decodes binary COPY correctly ------


def test_scan_reads_rows(pgwire_port):
    port, _ = pgwire_port
    con = _attach(port)
    rows = con.execute("SELECT id, amount, region FROM prov.sales.orders ORDER BY id").fetchall()
    con.close()
    assert rows == _ROWS


def test_scan_types_survive_binary_copy(pgwire_port):
    """int4/float8/varchar + a NULL must round-trip through the PG binary COPY encoder.

    Selects all columns in stub order so the binary-COPY field count matches; the
    point under test is the per-type encoding, not projection pushdown.
    """
    port, _ = pgwire_port
    con = _attach(port)
    rows = con.execute("SELECT id, amount, region FROM prov.sales.orders ORDER BY id").fetchall()
    con.close()
    assert [r[0] for r in rows] == [1, 2, 3]  # int4 survived
    assert sum(r[1] for r in rows) == pytest.approx(60.75)  # float8 survived
    assert rows[2][2] is None  # the region NULL survived as NULL, not ""


def test_scan_reads_numeric_dates_and_timestamps(pgwire_port):
    """Each arrives in PostgreSQL's binary form of the type the catalog declares, which is what
    DuckDB decodes it by (REQ-2498)."""
    port, _ = pgwire_port
    con = _attach(port)
    rows = con.execute("SELECT price, day, made_at FROM prov.sales.payments").fetchall()
    con.close()
    assert rows == _PAYMENTS


def test_a_role_without_the_columns_is_refused_and_recorded(pgwire_port):
    """The scan the admin reads is refused a role that is served ``region`` alone, naming the
    columns it is not served (V003, REQ-039), and the refusal is recorded against a table the
    record can name (REQ-1386)."""
    from provisa.audit import pipeline as audit_pipeline
    from provisa.audit.query_log import qualified_table_names

    port, state = pgwire_port
    recorded = []

    def _record(pending, status_code, _state=None, **_outcome):
        recorded.append((pending, status_code))

    con = _attach(port, user="clerk")
    with patch.object(audit_pipeline, "enqueue_audit", _record):
        with pytest.raises(duckdb.Error, match="V003") as refused:
            con.execute(
                "SELECT * FROM postgres_query('prov', "
                "'SELECT id, amount, region FROM sales.orders ORDER BY id')"
            ).fetchall()
    con.close()
    assert "Column 'id' is not visible" in str(refused.value)
    assert "Column 'amount' is not visible" in str(refused.value)
    assert "Column 'region'" not in str(refused.value)
    denials = [(pending, status) for pending, status in recorded if pending.kind == "denial"]
    assert denials, "the refusal was not recorded"
    for pending, status in denials:
        assert (pending.role_id, pending.surface, status) == ("clerk", "pgwire", 403)
        assert qualified_table_names(pending.table_ids, state.tables) == ["sales-pg.public.orders"]


# --- capability (4): transaction control accepted as no-ops ---------------------


def test_transaction_control_accepted_as_noops(pgwire_port):
    """BEGIN ... REPEATABLE READ READ ONLY / COMMIT / ROLLBACK are accepted, no isolation.

    DuckDB's postgres extension opens a read transaction around its scans; the
    server must accept these verbs without error even though it provides no real
    snapshot isolation (REQ-883 cap 4). Driven straight to the pgwire side via
    postgres_execute so the assertion is on the server, not DuckDB's own state.
    """
    port, _ = pgwire_port
    con = _attach(port)
    for stmt in (
        "BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY",
        "COMMIT",
        "BEGIN",
        "ROLLBACK",
    ):
        con.execute(f"CALL postgres_execute('prov', '{stmt}')")  # raises if the server errors
    con.close()


# --- capability (5): single-stream — DuckDB must not see ctid parallelism -------


def test_catalog_reports_zero_pages_for_single_stream(pgwire_port):
    """PGW-023 non-goal: relpages/reltuples ~ 0 so DuckDB never elects ctid parallel scan.

    Asserted against the catalog the server serves (not via a DuckDB COPY, which
    would re-project pg_class through the row stub); this is the exact pg_class
    row DuckDB's postgres extension reads to decide parallelism.
    """
    from provisa.pgwire.catalog_populate import _build_catalog_db

    _, state = pgwire_port
    db = _build_catalog_db("admin", state)
    rows = db.execute("SELECT relname, relpages FROM pg_class").fetchall()
    db.close()
    assert rows, "catalog served pg_class"
    # The catalog advertises no physical page counts for ANY relation, so DuckDB's
    # postgres extension never elects ctid page-range parallelism — single stream.
    assert all((r[1] or 0) == 0 for r in rows)
