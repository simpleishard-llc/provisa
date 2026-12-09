# Copyright (c) 2026 Kenneth Stott
# Canary: ce6fb47b-813e-4fa6-ba48-d4436e5ff452
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2387: the demo's and the tests' PostgreSQL sources sign in to the control plane's database
as provisa_source, which db/source_login.sql creates, never as the control plane's own login. Run
on the embedded control plane as the native tier and the demo start it (control_plane_pg start
--init-sql db/init.sql, which applies the source_login.sql beside it at every start): the login
reads and writes what the sources need, including tables the control-plane login makes later, and
nothing of the control plane's own; its password is the data directory's, and the file refuses to
run without one. A data directory made before the login existed gains it at its next start, and a
rerun changes nothing. The compose stack applies the same file on first init and at every start
(docker-compose.core.yml's postgres-source-login), before the app signs in."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest
import yaml

from provisa.core import control_plane_pg as cp
from tests import source_login

_REPO = Path(__file__).resolve().parents[2]
_INIT_SQL = _REPO / "db" / "init.sql"
_SOURCE_LOGIN_SQL = _REPO / "db" / cp.SOURCE_LOGIN_SQL


@pytest.fixture(scope="module")
def plane(tmp_path_factory):
    # A short path: pgserver puts the socket in the data directory when its path fits a socket name.
    datadir = str(tmp_path_factory.mktemp("srclogin") / "cp")
    host, port, password = cp.start(datadir, str(_INIT_SQL))
    yield datadir, host, port, password
    cp.stop(datadir)


def _connect(plane, user: str, password: str) -> psycopg.Connection:
    _, host, port, _ = plane
    return psycopg.connect(host=host, port=port, user=user, password=password, dbname="provisa")


def _as_source(plane) -> psycopg.Connection:
    return _connect(plane, source_login.USER, cp.source_password(plane[0]))


def _as_control_plane(plane) -> psycopg.Connection:
    return _connect(plane, "provisa", plane[3])


def test_the_source_login_is_its_own_role_and_not_the_control_planes(plane):
    with _as_source(plane) as conn:
        user, superuser, createdb, createrole, bypassrls = conn.execute(
            "SELECT current_user, rolsuper, rolcreatedb, rolcreaterole, rolbypassrls "
            "FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
    assert user == source_login.USER == cp.SOURCE_ROLE
    assert user != "provisa"
    assert not (superuser or createdb or createrole or bypassrls)


def test_its_password_is_the_data_directorys_own_and_set_on_the_role(plane):
    datadir, _, _, password = plane
    kept = Path(datadir) / cp.SOURCE_PASSWORD_FILE
    source = cp.source_password(datadir)
    assert kept.read_text() == source and re.fullmatch(r"[0-9a-f]{48}", source)
    assert kept.stat().st_mode & 0o777 == 0o600
    assert source != password
    # Handed to init.sql's psql alone: this process's own environment is as it was.
    assert os.environ.get(cp.SOURCE_PASSWORD_ENV) != source
    with _as_control_plane(plane) as conn:
        (stored,) = conn.execute(
            "SELECT rolpassword FROM pg_authid WHERE rolname = %s", (source_login.USER,)
        ).fetchone()
    assert stored.startswith("SCRAM-SHA-256$")


def test_a_start_prints_the_source_password_for_the_launcher(plane, monkeypatch, capsys):
    datadir = plane[0]
    monkeypatch.setattr(sys, "argv", ["control_plane_pg", "start", datadir])
    cp.main()
    printed = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    assert printed["PG_SOURCE_PASSWORD"] == cp.source_password(datadir)
    assert printed["PG_PASSWORD"] == plane[3]


@pytest.mark.parametrize(
    "table", ["public.orders", "public.customers", "analytics.customer_segments", "pet_store.pets"]
)
def test_it_reads_the_demo_and_test_tables(plane, table):
    with _as_source(plane) as conn:
        (count,) = conn.execute(f"SELECT count(*) FROM {table}").fetchone()
    assert count > 0


def test_it_reads_the_demo_function_and_view(plane):
    with _as_source(plane) as conn:
        assert conn.execute("SELECT count(*) FROM sa__orders").fetchone()[0] > 0
        assert conn.execute("SELECT count(*) FROM get_customers_by_region(NULL)").fetchone()[0] > 0


def test_it_writes_the_demo_tables_through_their_sequences(plane):
    with _as_source(plane) as conn:
        with conn.transaction(force_rollback=True):
            (new_id,) = conn.execute(
                "INSERT INTO pet_store.pets (name, species, breed_name, price) "
                "VALUES ('Probe', 'cat', 'Siamese', 1.00) RETURNING id"
            ).fetchone()
            conn.execute("UPDATE pet_store.pets SET price = 2.00 WHERE id = %s", (new_id,))
            conn.execute("DELETE FROM pet_store.pets WHERE id = %s", (new_id,))
            conn.execute("UPDATE public.orders SET status = status WHERE id = 1")
            conn.execute(
                "UPDATE analytics.customer_segments SET score = score WHERE customer_id = 1"
            )


def test_a_table_the_control_plane_login_makes_later_is_the_sources_too(plane):
    with _as_control_plane(plane) as conn:
        conn.execute("CREATE TABLE public.made_later (id serial PRIMARY KEY, note text)")
    try:
        with _as_source(plane) as conn:
            conn.execute("INSERT INTO public.made_later (note) VALUES ('a')")
            assert conn.execute("SELECT note FROM public.made_later").fetchall() == [("a",)]
    finally:
        with _as_control_plane(plane) as conn:
            conn.execute("DROP TABLE public.made_later")


def test_a_schema_a_test_makes_is_opened_by_the_shared_grants(plane):
    with _as_control_plane(plane) as conn:
        conn.execute("CREATE SCHEMA test_made")
        for statement in source_login.grant_statements("test_made"):
            conn.execute(statement)
        conn.execute("CREATE TABLE test_made.marks (id int PRIMARY KEY)")
    try:
        with _as_source(plane) as conn:
            conn.execute("INSERT INTO test_made.marks VALUES (1)")
            assert conn.execute("SELECT id FROM test_made.marks").fetchall() == [(1,)]
    finally:
        with _as_control_plane(plane) as conn:
            conn.execute("DROP SCHEMA test_made CASCADE")


@pytest.mark.parametrize(
    "sql",
    [
        # The Iceberg JDBC catalog's metadata (db/init.sql) is the control plane's.
        "SELECT count(*) FROM public.iceberg_tables",
        # A schema the control plane makes for itself (an org's) is not a source's.
        "SELECT count(*) FROM org_probe.settings",
    ],
)
def test_it_reaches_nothing_of_the_control_planes_own(plane, sql):
    with _as_control_plane(plane) as conn:
        conn.execute("CREATE SCHEMA IF NOT EXISTS org_probe")
        conn.execute("CREATE TABLE IF NOT EXISTS org_probe.settings (k text)")
    with _as_source(plane) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(sql)


def test_the_source_login_file_refuses_to_run_without_the_source_password(plane):
    """No fallback: the database is not initialized with a source login it has no password for."""
    from pixeltable_pgserver.postgres_server import POSTGRES_BIN_PATH

    _, host, port, password = plane
    with _as_control_plane(plane) as conn:
        conn.autocommit = True
        conn.execute("DROP DATABASE IF EXISTS refusal")
        conn.execute("CREATE DATABASE refusal OWNER provisa")
    env = {k: v for k, v in os.environ.items() if k != cp.SOURCE_PASSWORD_ENV}
    env["PGPASSWORD"] = password
    done = subprocess.run(
        [
            str(POSTGRES_BIN_PATH / "psql"),
            "-X",
            "-v",
            "ON_ERROR_STOP=1",
            "-h",
            host,
            "-p",
            str(port),
            "-U",
            "provisa",
            "-d",
            "refusal",
            "-f",
            str(_SOURCE_LOGIN_SQL),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode != 0
    assert "PROVISA_SOURCE_PG_PASSWORD is not set" in done.stderr


def _run_source_login(plane, database: str, *variables: str) -> subprocess.CompletedProcess:
    """db/source_login.sql run by its own caller's command line, on ``database``, with the source
    login's password set and the psql ``variables`` given."""
    from pixeltable_pgserver.postgres_server import POSTGRES_BIN_PATH

    _, host, port, password = plane
    with _as_control_plane(plane) as conn:
        conn.autocommit = True
        conn.execute(f"DROP DATABASE IF EXISTS {database}")
        conn.execute(f"CREATE DATABASE {database} OWNER provisa")
    env = {
        **os.environ,
        "PGPASSWORD": password,
        cp.SOURCE_PASSWORD_ENV: cp.source_password(plane[0]),
    }
    return subprocess.run(
        [
            str(POSTGRES_BIN_PATH / "psql"),
            "-X",
            "-v",
            "ON_ERROR_STOP=1",
            *(arg for v in variables for arg in ("-v", v)),
            "-h",
            host,
            "-p",
            str(port),
            "-U",
            "provisa",
            "-d",
            database,
            "-f",
            str(_SOURCE_LOGIN_SQL),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_source_login_file_refuses_to_run_without_its_schemas(plane):
    """No fallback: the schemas the login is given are its caller's (psql variable
    source_schemas); the file names none of its own."""
    done = _run_source_login(plane, "no_schemas")
    assert done.returncode != 0
    assert "source_schemas is not set" in done.stderr


def test_a_schema_that_does_not_exist_fails_the_run(plane):
    """No schema is skipped: one the database lacks fails the run by name."""
    done = _run_source_login(plane, "missing_schema", "source_schemas=public,no_such_schema")
    assert done.returncode != 0
    assert 'schema "no_such_schema" does not exist' in done.stderr


# --- a data directory made before the source login existed -----------------------------------------


def _grants(conn: psycopg.Connection) -> list[tuple]:
    """The source login's attributes, the ACLs of the demo schemas and their objects, and the
    default privileges: what db/source_login.sql sets."""
    return conn.execute(
        """
        SELECT 'role', rolname, rolsuper::text || rolcreatedb::text || rolcanlogin::text
          FROM pg_roles WHERE rolname = %(user)s
        UNION ALL
        SELECT 'rel', n.nspname || '.' || c.relname, coalesce(c.relacl::text, '')
          FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname IN ('public', 'analytics', 'pet_store') AND c.relkind IN ('r', 'v', 'S')
        UNION ALL
        SELECT 'nsp', nspname, coalesce(nspacl::text, '')
          FROM pg_namespace WHERE nspname IN ('public', 'analytics', 'pet_store')
        UNION ALL
        SELECT 'default', d.defaclobjtype::text || coalesce(n.nspname, ''), d.defaclacl::text
          FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid = d.defaclnamespace
        ORDER BY 1, 2
        """,
        {"user": source_login.USER},
    ).fetchall()


def _start(datadir: str, init_sql: Path) -> subprocess.CompletedProcess:
    """A start as the launcher runs it: its own process (pgserver keeps one handle per data
    directory a process has started, so a stopped one is started again from a new process)."""
    return subprocess.run(
        [sys.executable, "-m", "provisa.core.control_plane_pg", "start", datadir]
        + ["--init-sql", str(init_sql)],
        capture_output=True,
        text=True,
        check=False,
    )


def _started(datadir: str) -> tuple[str, str, int, str]:
    done = _start(datadir, _INIT_SQL)
    assert done.returncode == 0, done.stderr
    printed = dict(line.split("=", 1) for line in done.stdout.splitlines())
    return datadir, printed["PG_HOST"], int(printed["PG_PORT"]), printed["PG_PASSWORD"]


@pytest.fixture(scope="module")
def old_plane(tmp_path_factory):
    """A data directory as one made before the source login existed: its database initialized by
    db/init.sql alone, then stopped. The next start is the one under test."""
    datadir = str(tmp_path_factory.mktemp("oldplane") / "cp")
    host, port, password = cp.start(datadir)
    cp.apply_sql(datadir, str(_INIT_SQL))
    with psycopg.connect(
        host=host, port=port, user="provisa", password=password, dbname="provisa"
    ) as conn:
        assert conn.execute(
            "SELECT count(*) FROM pg_roles WHERE rolname = %s", (source_login.USER,)
        ).fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM pet_store.pets").fetchone()[0] > 0
    cp.stop(datadir)
    yield _started(datadir)
    cp.stop(datadir)


def test_an_existing_data_directory_gains_the_source_login_at_its_next_start(old_plane):
    with _as_source(old_plane) as conn:
        assert conn.execute("SELECT current_user").fetchone() == (source_login.USER,)
        for table in ("public.orders", "analytics.customer_segments", "pet_store.pets"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] > 0
        with conn.transaction(force_rollback=True):
            (new_id,) = conn.execute(
                "INSERT INTO pet_store.pets (name, species, breed_name, price) "
                "VALUES ('Probe', 'cat', 'Siamese', 1.00) RETURNING id"
            ).fetchone()
            conn.execute("DELETE FROM pet_store.pets WHERE id = %s", (new_id,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT count(*) FROM public.iceberg_tables")


def test_a_table_made_after_it_gains_the_login_is_the_sources_too(old_plane):
    with _as_control_plane(old_plane) as conn:
        conn.execute("CREATE TABLE pet_store.made_later (id int PRIMARY KEY)")
    try:
        with _as_source(old_plane) as conn:
            conn.execute("INSERT INTO pet_store.made_later VALUES (1)")
            assert conn.execute("SELECT id FROM pet_store.made_later").fetchall() == [(1,)]
    finally:
        with _as_control_plane(old_plane) as conn:
            conn.execute("DROP TABLE pet_store.made_later")


def test_a_rerun_changes_nothing(old_plane):
    datadir = old_plane[0]
    with _as_control_plane(old_plane) as conn:
        first = _grants(conn)
    assert ("role", source_login.USER, "falsefalsetrue") in first
    cp.stop(datadir)
    restarted = _started(datadir)
    with _as_control_plane(restarted) as conn:
        assert _grants(conn) == first
    with _as_source(restarted) as conn:
        assert conn.execute("SELECT count(*) FROM pet_store.pets").fetchone()[0] > 0


def test_a_start_fails_when_the_source_login_cannot_be_applied(tmp_path, old_plane):
    """No fallback: an init file with no source login beside it fails the start."""
    alone = tmp_path / "init.sql"
    alone.write_text(_INIT_SQL.read_text())
    done = _start(old_plane[0], alone)
    assert done.returncode != 0
    assert "FileNotFoundError" in done.stderr and str(tmp_path / cp.SOURCE_LOGIN_SQL) in done.stderr


# --- the compose stack's wiring -----------------------------------------------------------------


def _services(name: str) -> dict:
    return yaml.safe_load((_REPO / name).read_text())["services"]


#: The schemas db/init.sql makes for the demo's and the tests' sources.
_SOURCE_SCHEMAS = "source_schemas=public,analytics,pet_store"


def test_compose_applies_the_source_login_on_first_init_after_init_sql():
    postgres = _services("docker-compose.core.yml")["postgres"]
    volumes = postgres["volumes"]
    init = volumes.index("./db/init.sql:/docker-entrypoint-initdb.d/init.sql:ro")
    login = volumes.index(
        "./db/source_login_initdb.sh:/docker-entrypoint-initdb.d/source_login.sh:ro"
    )
    assert "./db/source_login.sql:/source_login.sql:ro" in volumes
    # The entrypoint runs its scripts in name order: init.sql makes the schemas the login is given.
    assert init < login and "init.sql" < "source_login.sh"
    # The first-init script applies the file with the schemas compose gives it, the same value
    # postgres-source-login passes at every start.
    assert postgres["environment"]["PROVISA_SOURCE_LOGIN_SCHEMAS"] == _SOURCE_SCHEMAS
    script = (_REPO / "db" / "source_login_initdb.sh").read_text()
    assert '-v "$PROVISA_SOURCE_LOGIN_SCHEMAS" -f /source_login.sql' in script
    assert "ON_ERROR_STOP=1" in script


def test_compose_applies_the_source_login_at_every_start_before_the_app_signs_in():
    core = _services("docker-compose.core.yml")
    job = core["postgres-source-login"]
    assert job["image"] == core["postgres"]["image"]
    assert job["depends_on"] == {"postgres": {"condition": "service_healthy"}}
    assert job["volumes"] == ["./db/source_login.sql:/source_login.sql:ro"]
    command = job["command"]
    assert command[0] == "psql" and "ON_ERROR_STOP=1" in command
    assert command[command.index("-h") + 1] == "postgres"
    assert command[command.index("-U") + 1] == "provisa"
    assert command[command.index("-f") + 1] == "/source_login.sql"
    assert _SOURCE_SCHEMAS in command
    assert command[command.index(_SOURCE_SCHEMAS) - 1] == "-v"
    assert job["environment"]["PROVISA_SOURCE_PG_PASSWORD"].startswith(
        "${PROVISA_SOURCE_PG_PASSWORD:?"
    )
    assert job["environment"]["PGPASSWORD"].startswith("${PROVISA_PG_PASSWORD:?")
    app = _services("docker-compose.app.yml")["provisa"]
    assert app["depends_on"]["postgres-source-login"] == {
        "condition": "service_completed_successfully"
    }


def test_init_sql_leaves_the_source_login_to_its_own_file():
    assert "provisa_source" not in "\n".join(
        line for line in _INIT_SQL.read_text().splitlines() if not line.startswith("--")
    )
    assert "CREATE ROLE provisa_source" in _SOURCE_LOGIN_SQL.read_text()
