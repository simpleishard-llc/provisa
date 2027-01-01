# Copyright (c) 2026 Kenneth Stott
# Canary: b08f4e2b-22f8-4b96-bff9-30dcc8838d4d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: the REAL DuckDB `airport` extension reads a GOVERNED table from Provisa (REQ-1120).

Provisa SERVES the airport Flight protocol (provisa/api/airport). This test boots a real
Provisa app (uvicorn, sample_config, isolated PG) with PROVISA_AIRPORT_PORT set, then from an
in-process DuckDB with Query.Farm's `airport` extension:

    SET allow_extension_repositories = 'allowed';
    CREATE EXTENSION REPOSITORY IF NOT EXISTS query_farm
        WITH PREFIX 'https://duckdb-extensions.query.farm';
    INSTALL airport FROM query_farm; LOAD airport FROM query_farm;
    CREATE SECRET (TYPE airport, auth_token '<role>', scope 'grpc://localhost:<port>');
    ATTACH 'grpc://localhost:<port>' AS provisa (TYPE AIRPORT);
    SELECT ... FROM provisa."sales_analytics"."customers";

Governance proof (server-side): sample_config declares an RLS rule on `orders` for `analyst`
(``region = current_setting('provisa.user_region')``). The airport transport supplies no session
var, so the governed pipeline resolves the predicate to NULL — the documented deny-by-default —
and `analyst` reads ZERO order rows while `admin` (no RLS on orders) reads them all. The DuckDB
call runs in a subprocess bounded by a hard wall-clock timeout so an airport protocol mismatch
fails fast instead of hanging the suite.

This is the counterpart to test_airport_source_e2e.py, which drives Provisa as an airport
CLIENT; here Provisa is the airport SERVER.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from tests.launched_server import launch_server

import pytest

pytestmark = [pytest.mark.integration]

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SAMPLE_CONFIG = _REPO_ROOT / "tests" / "fixtures" / "sample_config.yaml"
_ORG = "airport_svc"

# Semantic identifiers the governed pipeline advertises for sample_config's
# domain "sales-analytics" (domain_to_sql_name → "sales_analytics").
_SCHEMA = "sales_analytics"
_TABLE = "customers"

# Shares the server-side pushdown-trace file path from the fixture to the tests.
_STATE: dict = {}


def _free_port() -> int:
    from provisa.core.port_lease import lease_port

    return lease_port()


def _tcp_reachable(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


@pytest.fixture(scope="module")
def airport_server_port():
    """Boot a Provisa app with the airport Flight service enabled; yield its port."""
    http_port = _free_port()
    flight_port = _free_port()
    airport_port = _free_port()

    import tempfile

    pushdown_log = tempfile.NamedTemporaryFile(  # noqa: SIM115
        prefix="airport_pushdown_", suffix=".sql", delete=False
    )
    pushdown_log.close()
    _STATE["pushdown_log"] = pushdown_log.name

    env = {
        **os.environ,
        "PG_PASSWORD": os.environ.get("PG_PASSWORD") or "provisa",
        "PROVISA_CONFIG": str(_SAMPLE_CONFIG),
        # Its own org, config REPLACED not merged (same isolation as isolated_server.IsolatedServer):
        # on the shared default org this server inherited whatever an earlier in-process test
        # registered (config/provisa.yaml's r2-orders `orders` beside sample_config's sales-pg
        # `orders`), and startup failed "Ambiguous table name 'orders'" — only when run after it.
        "ORG_ID": _ORG,
        "FLIGHT_PORT": str(flight_port),
        "PROVISA_AIRPORT_PORT": str(airport_port),
        # Source-side pushdown trace — the server appends each translated pushdown SQL here so the
        # test can prove the SOURCE received the WHERE/projection (not just DuckDB re-filtering).
        "PROVISA_AIRPORT_PUSHDOWN_LOG": pushdown_log.name,
        # PYTHONPATH → import the worktree's provisa (with the airport service) in the subprocess.
        "PYTHONPATH": str(_REPO_ROOT),
    }

    logf = tempfile.NamedTemporaryFile(  # noqa: SIM115
        prefix="airport_server_", suffix=".log", delete=False
    )
    proc = launch_server(
        [sys.executable, "-m", "uvicorn", "main:app", "--host", "0.0.0.0", f"--port={http_port}"],
        cwd=str(_REPO_ROOT),
        env=env,
        stdout=logf,
        stderr=subprocess.STDOUT,
    )

    def _log_tail() -> str:
        logf.flush()
        with open(logf.name) as fh:
            return "".join(fh.readlines()[-40:])

    def _server_state() -> str:
        # Said by every client failure: whether this module's server is still running, how it
        # ended if not (a negative code is the signal), what it last wrote, and who holds the
        # port it was given.
        code = proc.poll()
        held = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{airport_port}", "-sTCP:LISTEN"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
        return (
            f"server pid {proc.pid}: {'running' if code is None else f'exited, code {code}'}; "
            f"listeners on {airport_port}:\n{held or '(none)'}\nlast output:\n{_log_tail()}"
        )

    _STATE["server_state"] = _server_state

    try:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            # Ready when the app answers on its HTTP port too: the Airport listener binds before
            # uvicorn binds HTTP, and a server whose HTTP bind then fails exits a moment later.
            if (
                _tcp_reachable("localhost", airport_port)
                and _tcp_reachable("localhost", http_port)
                and proc.poll() is None
            ):
                break
            if proc.poll() is not None:
                raise RuntimeError(
                    f"Provisa app exited early (code {proc.returncode}):\n{_log_tail()}"
                )
            time.sleep(1)
        else:
            raise RuntimeError(
                f"airport server did not bind localhost:{airport_port} within 90s:\n{_log_tail()}"
            )
        yield airport_port
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        import asyncio

        from tests.integration.isolated_server import drop_org_schema

        asyncio.run(drop_org_schema(_ORG))
        os.unlink(logf.name)
        os.unlink(pushdown_log.name)


# Runs in a bounded subprocess (subprocess.run(timeout=...)) so a hung airport handshake can
# never hang the suite. Prints one JSON line: {"columns": [...], "rows": [[...], ...]}.
_CLIENT_SCRIPT = r"""
import json
import sys

import duckdb

port = int(sys.argv[1])
role = sys.argv[2]
schema = sys.argv[3]
table = sys.argv[4]

conn = duckdb.connect()
# DuckDB 2.0's airport is Query.Farm's, from its own extension repository.
conn.execute("SET allow_extension_repositories = 'allowed'")
conn.execute(
    "CREATE EXTENSION REPOSITORY IF NOT EXISTS query_farm "
    "WITH PREFIX 'https://duckdb-extensions.query.farm'"
)
conn.execute("INSTALL airport FROM query_farm")
conn.execute("LOAD airport FROM query_farm")
loc = f"grpc://localhost:{port}"
conn.execute(
    "CREATE SECRET airport_sec (TYPE airport, auth_token ?, scope ?)", [role, loc]
)
conn.execute(f"ATTACH '{loc}' AS provisa (TYPE AIRPORT)")

rel = conn.execute(f'SELECT * FROM provisa."{schema}"."{table}" ORDER BY id')
columns = [d[0] for d in rel.description]
rows = rel.fetchall()
print(json.dumps({"columns": columns, "rows": rows}, default=str))
"""


def _run_airport_client(port: int, role: str, schema: str, table: str) -> dict:
    result = subprocess.run(
        [sys.executable, "-c", _CLIENT_SCRIPT, str(port), role, schema, table],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, (
        f"airport client subprocess failed (role={role}):\n"
        f"stdout={result.stdout}\nstderr={result.stderr}\n{_STATE['server_state']()}"
    )
    return json.loads(result.stdout.strip().splitlines()[-1])


# Runs an arbitrary sequence of statements through the real DuckDB airport client. The final
# statement, if it is a query, is fetched and returned; otherwise just executed. Bounded subprocess.
_SQL_CLIENT_SCRIPT = r"""
import json
import sys

import duckdb

port = int(sys.argv[1])
role = sys.argv[2]
fetch = sys.argv[3] == "1"
stmts = json.loads(sys.argv[4])

conn = duckdb.connect()
# DuckDB 2.0's airport is Query.Farm's, from its own extension repository.
conn.execute("SET allow_extension_repositories = 'allowed'")
conn.execute(
    "CREATE EXTENSION REPOSITORY IF NOT EXISTS query_farm "
    "WITH PREFIX 'https://duckdb-extensions.query.farm'"
)
conn.execute("INSTALL airport FROM query_farm")
conn.execute("LOAD airport FROM query_farm")
loc = f"grpc://localhost:{port}"
conn.execute("CREATE SECRET airport_sec (TYPE airport, auth_token ?, scope ?)", [role, loc])
conn.execute(f"ATTACH '{loc}' AS provisa (TYPE AIRPORT)")

rel = None
for s in stmts:
    rel = conn.execute(s)
if fetch and rel is not None:
    columns = [d[0] for d in rel.description]
    rows = rel.fetchall()
    print(json.dumps({"columns": columns, "rows": rows}, default=str))
else:
    print(json.dumps({"columns": [], "rows": []}, default=str))
"""


def _run_sql(port: int, role: str, stmts: list[str], *, fetch: bool = True) -> dict:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            _SQL_CLIENT_SCRIPT,
            str(port),
            role,
            "1" if fetch else "0",
            json.dumps(stmts),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, (
        f"airport SQL client failed (role={role}, stmts={stmts}):\n"
        f"stdout={result.stdout}\nstderr={result.stderr}\n{_STATE['server_state']()}"
    )
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_admin_reads_governed_table_via_duckdb_airport(airport_server_port):
    """The real DuckDB airport extension ATTACHes Provisa and reads governed rows (admin)."""
    out = _run_airport_client(airport_server_port, "org_admin", _SCHEMA, _TABLE)
    assert "email" in out["columns"], out["columns"]  # admin-only column visible
    assert {"id", "name", "region"}.issubset(set(out["columns"])), out["columns"]
    assert len(out["rows"]) > 0, "expected governed customer rows"


def test_governance_rls_applied_analyst_gets_zero_order_rows(airport_server_port):
    """Server-side RLS governance: analyst's orders are row-filtered to empty (deny-by-default)
    while admin reads all orders — through the real DuckDB airport client."""
    admin_orders = _run_airport_client(airport_server_port, "org_admin", _SCHEMA, "orders")
    analyst_orders = _run_airport_client(
        airport_server_port, "sales_analytics_analyst", _SCHEMA, "orders"
    )
    # analyst can still read a non-RLS table — proving the role isn't globally broken.
    analyst_customers = _run_airport_client(
        airport_server_port, "sales_analytics_analyst", _SCHEMA, _TABLE
    )

    assert len(admin_orders["rows"]) > 0, "admin should read order rows"
    assert len(analyst_orders["rows"]) == 0, (
        f"RLS should deny all analyst order rows, got {len(analyst_orders['rows'])}"
    )
    assert len(analyst_orders["rows"]) < len(admin_orders["rows"])
    assert len(analyst_customers["rows"]) > 0, "analyst should read non-RLS customers"


def _read_pushdown_trace() -> str:
    path = _STATE.get("pushdown_log")
    assert path, "pushdown trace path not set by fixture"
    with open(path, encoding="utf-8") as fh:
        return fh.read()


# ---------------------------------------------------------------- Increment 2: pushdown
def test_predicate_pushdown_filters_at_source(airport_server_port):
    """A WHERE predicate is pushed to the SOURCE (not just re-applied by DuckDB).

    Proof of source-side application: the server records the translated pushdown SQL it submitted
    to the governed pipeline; the recorded SQL must carry the WHERE. Also asserts the returned
    rows are correctly filtered."""
    out = _run_sql(
        airport_server_port,
        "org_admin",
        [f"""SELECT id, region FROM provisa."{_SCHEMA}"."{_TABLE}" WHERE region = 'us-east'"""],
    )
    # Every returned row matches the predicate.
    region_idx = out["columns"].index("region")
    assert out["rows"], "expected at least one us-east customer"
    assert all(r[region_idx] == "us-east" for r in out["rows"]), out["rows"]
    # Source-side proof: the server pushed a WHERE on region to the governed pipeline.
    trace = _read_pushdown_trace()
    assert '"region" = ' in trace and "us-east" in trace, trace
    assert "WHERE" in trace, trace
    # REQ-913: the constant is bound beside the statement, never written into its text.
    assert "'us-east'" not in trace, trace


def test_projection_pushdown_selects_only_requested_columns(airport_server_port):
    """A projection is pushed to the SOURCE: the server's scan SELECTs only the requested columns."""
    out = _run_sql(
        airport_server_port,
        "org_admin",
        [f"""SELECT id, name FROM provisa."{_SCHEMA}"."{_TABLE}" ORDER BY id"""],
    )
    assert set(out["columns"]) == {"id", "name"}, out["columns"]
    trace = _read_pushdown_trace()
    # The source-side SELECT projected specific columns (id, name), not SELECT *.
    assert '"id"' in trace and '"name"' in trace, trace


# ---------------------------------------------------------------- Increment 4: governed DML
def test_governed_insert_roundtrip_via_airport(airport_server_port):
    """INSERT through the airport do_exchange path lands via the governed write pipeline and is
    then readable back through the governed read path — same catalog, governance intact."""
    # A high, fixed id unused by the fixture data; the session DB snapshot is restored at teardown.
    row_id = 987654
    _run_sql(
        airport_server_port,
        "org_admin",
        [
            f"""INSERT INTO provisa."{_SCHEMA}"."{_TABLE}" (id, name, email, region)
                VALUES ({row_id}, 'Airport Insert', 'ai@example.com', 'ap-1')"""
        ],
        fetch=False,
    )
    back = _run_sql(
        airport_server_port,
        "org_admin",
        [f'SELECT id, name, region FROM provisa."{_SCHEMA}"."{_TABLE}" WHERE id = {row_id}'],
    )
    assert len(back["rows"]) == 1, back
    name_idx = back["columns"].index("name")
    assert back["rows"][0][name_idx] == "Airport Insert", back["rows"][0]


def test_governed_update_roundtrip_via_airport(airport_server_port):
    """UPDATE via the airport do_exchange PK-identity path lands through the governed write pipeline
    and is visible on read-back. DuckDB echoes the advertised rowid (JSON-encoded PK) for the
    affected row; the server forms a governed WHERE id = <pk>."""
    row_id = 987655
    _run_sql(
        airport_server_port,
        "org_admin",
        [
            f"""INSERT INTO provisa."{_SCHEMA}"."{_TABLE}" (id, name, email, region)
                VALUES ({row_id}, 'Update Me', 'um@example.com', 'up-1')"""
        ],
        fetch=False,
    )
    _run_sql(
        airport_server_port,
        "org_admin",
        [f"""UPDATE provisa."{_SCHEMA}"."{_TABLE}" SET region = 'up-2' WHERE id = {row_id}"""],
        fetch=False,
    )
    back = _run_sql(
        airport_server_port,
        "org_admin",
        [f'SELECT id, region FROM provisa."{_SCHEMA}"."{_TABLE}" WHERE id = {row_id}'],
    )
    assert len(back["rows"]) == 1, back
    region_idx = back["columns"].index("region")
    assert back["rows"][0][region_idx] == "up-2", back["rows"][0]


def test_governed_delete_roundtrip_via_airport(airport_server_port):
    """DELETE via the airport do_exchange PK-identity path removes the row through the governed
    write pipeline; the row is gone on read-back."""
    row_id = 987656
    _run_sql(
        airport_server_port,
        "org_admin",
        [
            f"""INSERT INTO provisa."{_SCHEMA}"."{_TABLE}" (id, name, email, region)
                VALUES ({row_id}, 'Delete Me', 'dm@example.com', 'del-1')"""
        ],
        fetch=False,
    )
    _run_sql(
        airport_server_port,
        "org_admin",
        [f'DELETE FROM provisa."{_SCHEMA}"."{_TABLE}" WHERE id = {row_id}'],
        fetch=False,
    )
    back = _run_sql(
        airport_server_port,
        "org_admin",
        [f'SELECT id FROM provisa."{_SCHEMA}"."{_TABLE}" WHERE id = {row_id}'],
    )
    assert back["rows"] == [], back


def test_update_denied_for_non_visible_row_is_governed_noop(airport_server_port):
    """Governance on the write path: analyst's RLS hides all `orders` rows, so it obtains no rowid
    for any order and an analyst UPDATE targeting one is a governed no-op — admin sees the row
    unchanged (the row identity is only ever a PK the role's RLS already let it read)."""
    admin_before = _run_sql(
        airport_server_port,
        "org_admin",
        [f'SELECT id, status FROM provisa."{_SCHEMA}"."orders" ORDER BY id LIMIT 1'],
    )
    assert admin_before["rows"], admin_before
    oid = admin_before["rows"][0][admin_before["columns"].index("id")]
    status_before = admin_before["rows"][0][admin_before["columns"].index("status")]

    # analyst attempts to mutate that order — RLS denies row visibility, so nothing changes.
    _run_sql(
        airport_server_port,
        "sales_analytics_analyst",
        [f"""UPDATE provisa."{_SCHEMA}"."orders" SET status = 'hacked' WHERE id = {oid}"""],
        fetch=False,
    )

    admin_after = _run_sql(
        airport_server_port,
        "org_admin",
        [f'SELECT status FROM provisa."{_SCHEMA}"."orders" WHERE id = {oid}'],
    )
    assert admin_after["rows"], admin_after
    assert admin_after["rows"][0][0] == status_before, admin_after
    assert admin_after["rows"][0][0] != "hacked"


# ---------------------------------------------------------------- definitions are refused
def _refused_sql(port: int, role: str, stmt: str) -> str:
    """Run ``stmt`` through the real DuckDB airport client, expecting it to fail; its stderr."""
    result = subprocess.run(
        [sys.executable, "-c", _SQL_CLIENT_SCRIPT, str(port), role, "0", json.dumps([stmt])],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode != 0, f"{stmt!r} was accepted:\nstdout={result.stdout}"
    return result.stderr


_HOW = "is not available here: create it in the model"


@pytest.mark.parametrize(
    "stmt,kind",
    [
        ("CREATE SCHEMA provisa.airport_ddl_test", "CREATE SCHEMA"),
        (
            f'CREATE TABLE provisa."{_SCHEMA}"."ap_created" (x INTEGER, label VARCHAR)',
            "CREATE TABLE",
        ),
        (f'DROP TABLE provisa."{_SCHEMA}"."{_TABLE}"', "DROP TABLE"),
        (f'ALTER TABLE provisa."{_SCHEMA}"."{_TABLE}" ADD COLUMN extra INTEGER', "ALTER TABLE"),
    ],
)
def test_a_definition_through_airport_is_refused_naming_where_it_is_made(
    airport_server_port, stmt, kind
):
    """Nothing is defined through a query protocol (provisa/compiler/definitions.py): the airport
    DDL actions answer the same refusal, in the same words, as a definition statement on any
    other surface. (They used to create a domain, and a physical table registered in the
    model.)"""
    stderr = _refused_sql(airport_server_port, "org_admin", stmt)
    assert f"{kind} {_HOW}" in stderr, stderr


def test_the_refused_definitions_changed_nothing(airport_server_port):
    """After the refusals: the catalog still has the table that DROP and ALTER named, with the
    columns it had, and no table or schema the CREATEs named."""
    for stmt in (
        "CREATE SCHEMA provisa.airport_ddl_test",
        f'CREATE TABLE provisa."{_SCHEMA}"."ap_created" (x INTEGER, label VARCHAR)',
        f'DROP TABLE provisa."{_SCHEMA}"."{_TABLE}"',
        f'ALTER TABLE provisa."{_SCHEMA}"."{_TABLE}" ADD COLUMN extra INTEGER',
    ):
        _refused_sql(airport_server_port, "org_admin", stmt)
    seen = _run_sql(
        airport_server_port,
        "org_admin",
        [
            "SELECT table_schema, table_name, column_name FROM information_schema.columns "
            "WHERE table_catalog = 'provisa'"
        ],
    )
    held = {(r[0], r[1]) for r in seen["rows"]}
    columns = {r[2] for r in seen["rows"] if (r[0], r[1]) == (_SCHEMA, _TABLE)}
    assert (_SCHEMA, _TABLE) in held, sorted(held)
    assert "extra" not in columns and "id" in columns, sorted(columns)
    assert (_SCHEMA, "ap_created") not in held
    assert "airport_ddl_test" not in {schema for schema, _table in held}


# ---------------------------------------------------------------- Increment 3: transactions
def test_transaction_create_and_status(airport_server_port):
    """create_transaction mints an identifier; get_transaction_status reports it active — verified
    directly against the Flight action (the shape the DuckDB extension consumes around DML)."""
    import msgpack
    import pyarrow.flight as fl

    client = fl.connect(f"grpc://localhost:{airport_server_port}")
    opts = fl.FlightCallOptions(headers=[(b"authorization", b"org_admin")])

    created = list(client.do_action(fl.Action("create_transaction", b""), opts))
    body = created[0].body.to_pybytes()
    tx = msgpack.unpackb(body, raw=False)
    assert isinstance(tx.get("identifier"), str) and tx["identifier"], tx

    req = msgpack.packb({"transaction_id": tx["identifier"]})
    status = list(client.do_action(fl.Action("get_transaction_status", req), opts))
    st = msgpack.unpackb(status[0].body.to_pybytes(), raw=False)
    assert st["exists"] is True, st
    assert st["status"] == "active", st

    # An unknown transaction id reports not-exists (not an error).
    req2 = msgpack.packb({"transaction_id": "does-not-exist"})
    st2 = msgpack.unpackb(
        list(client.do_action(fl.Action("get_transaction_status", req2), opts))[
            0
        ].body.to_pybytes(),
        raw=False,
    )
    assert st2["exists"] is False, st2


def test_column_statistics_refused_by_protocol_error(airport_server_port):
    """column_statistics is refused with a Flight protocol error (governed catalog has no stats)."""
    import pyarrow.flight as fl

    client = fl.connect(f"grpc://localhost:{airport_server_port}")
    opts = fl.FlightCallOptions(headers=[(b"authorization", b"org_admin")])
    with pytest.raises(fl.FlightError) as exc:
        list(client.do_action(fl.Action("column_statistics", b"\x80"), opts))
    assert "column_statistics" in str(exc.value) or "statistics" in str(exc.value).lower()


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
