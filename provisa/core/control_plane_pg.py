# Copyright (c) 2026 Kenneth Stott
# Canary: 5a3c0301-fbd7-4107-a066-0003bbc24fcc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Boot the embedded control-plane PostgreSQL for the native (no-Docker) desktop tier.

Backed by pgserver (pixeltable-pgserver's bundled PostgreSQL 16.11 binaries), separate from the
dedicated telemetry instance (see ``provisa.observability.telemetry_pg``). The instance is
persistent (``cleanup_mode=None``): it keeps running after this process exits and
a later call to the same data dir reuses it. Requires a pgserver-capable
interpreter (cpython <= 3.12 today).

``reset`` drops the ``provisa`` database so the next ``start`` rebuilds it at the current schema
(V1 has no migrations), and ``dump-table``/``apply`` carry one table's rows across that wipe — which
is how the demo keeps its org settings while everything else is rebuilt from config.

``start`` ensures a ``provisa`` role + ``provisa`` database, applies ``db/init.sql``
once and ``db/source_login.sql`` at every start, and prints the connection coordinates the
backend needs as shell-eval lines (unix-socket host + port, the role's password, and the source
login's password):

    PG_HOST=/Users/me/.provisa/control-pg
    PG_PORT=5432
    PG_PASSWORD=<the data directory's own>
    PG_SOURCE_PASSWORD=<the data directory's own>

The source login (REQ-2387). ``db/source_login.sql``, kept beside ``db/init.sql``, creates
``provisa_source``, the login the demo's PostgreSQL sources connect as, never the control plane's
own, with its grants. ``start`` applies it whenever it is given the init file, on a fresh database
and on one made before the login existed alike (the file is idempotent), so an existing data
directory gains the login on its next start. Its password is generated for the data directory
too and kept in it (``provisa_source.password``, mode 600): ``start`` hands it to the file as
``PROVISA_SOURCE_PG_PASSWORD``, which sets it on the role at every start, as the control plane's
is. The launcher exports it as ``PROVISA_SOURCE_PG_PASSWORD``, which the demo config signs its
sources in with.

Who may connect. pgserver initialises every data directory with ``trust`` authentication. On
macOS and Linux it listens on a unix socket alone, inside the data directory (mode 700), so only
the account that owns the directory reaches it: socket connections stay ``trust``. On Windows it
listens on TCP 127.0.0.1, which every local account reaches, so ``start`` turns every ``host``
line of ``pg_hba.conf`` to ``scram-sha-256`` and gives the roles a password generated for the data
directory, kept in it (``provisa.password``, mode 600). Both are applied at every start, so a data
directory made before keeps working. Run as root, pgserver hands the socket directory to every
account (mode 777); ``start`` refuses that.

Usage:
    python -m provisa.core.control_plane_pg start <datadir> [--init-sql db/init.sql]
    python -m provisa.core.control_plane_pg stop  <datadir>
    python -m provisa.core.control_plane_pg reset <datadir>
    python -m provisa.core.control_plane_pg dump-table <datadir> --table T --out FILE [--without KEY]...
    python -m provisa.core.control_plane_pg apply <datadir> --file FILE
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from provisa.security.redaction import note_live_credential


def _server(datadir: str):
    import pixeltable_pgserver  # lazy — optional dep; ImportError signals "not available"

    pgdata = Path(datadir)
    pgdata.parent.mkdir(
        parents=True, exist_ok=True
    )  # pgserver refuses a pgdata whose parent is missing
    return pixeltable_pgserver.get_server(pgdata, cleanup_mode=None)


class EmbeddedPostgresAsRoot(PermissionError):
    """The embedded postgres would be started by root."""

    def __init__(self) -> None:
        super().__init__(
            "The embedded PostgreSQL is not started as root: run as root, it opens its socket "
            "directory to every account on the machine. Start Provisa as the user who owns it."
        )


#: The roles' password, generated for the data directory and kept in it.
PASSWORD_FILE = "provisa.password"

#: The source login (REQ-2387): db/source_login.sql creates it; its password is the data
#: directory's own.
SOURCE_ROLE = "provisa_source"
SOURCE_PASSWORD_FILE = "provisa_source.password"
#: Where db/source_login.sql reads the source login's password from.
SOURCE_PASSWORD_ENV = "PROVISA_SOURCE_PG_PASSWORD"
#: The source login's file, beside the init file (db/): the login of the database init.sql makes.
SOURCE_LOGIN_SQL = "source_login.sql"
#: The schemas db/init.sql makes for the sources, given to the source login (its psql variable
#: source_schemas).
SOURCE_SCHEMAS = "public,analytics,pet_store"


def _refuse_root() -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        raise EmbeddedPostgresAsRoot()


def _noted(password: str) -> str:
    """``password``, a login of the embedded server, matched by central redaction (REQ-2087)."""
    return note_live_credential("embedded_pg", password, holder=password, platform=True)


def _password(datadir: str) -> str | None:
    path = Path(datadir) / PASSWORD_FILE
    return _noted(path.read_text().strip()) if path.exists() else None


def source_password(datadir: str) -> str:
    """The source login's password: the data directory's own, generated on its first start."""
    path = Path(datadir) / SOURCE_PASSWORD_FILE
    if path.exists():
        return _noted(path.read_text().strip())
    password = _noted(secrets.token_hex(24))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as out:
        out.write(password)
    return password


@contextmanager
def _source_password_env(password: str) -> Iterator[None]:
    """db/source_login.sql, run by psql as a subprocess, reads the source login's password from the
    environment (``\\getenv``); this process's own environment is restored after."""
    before = os.environ.get(SOURCE_PASSWORD_ENV)
    os.environ[SOURCE_PASSWORD_ENV] = password
    try:
        yield
    finally:
        if before is None:
            os.environ.pop(SOURCE_PASSWORD_ENV, None)
        else:
            os.environ[SOURCE_PASSWORD_ENV] = before


def _apply_source_login(srv, init_sql: str, password: str) -> None:
    """The source login of the database ``init_sql`` made: ``source_login.sql`` beside it, run at
    every start (idempotent). A database made before the login existed gains it here; one that has
    it keeps it signing in with the directory's password. A failing statement fails the start."""
    sql = (Path(init_sql).parent / SOURCE_LOGIN_SQL).read_text()
    with _source_password_env(password):
        srv.psql(
            f"\\set ON_ERROR_STOP on\n\\set source_schemas {SOURCE_SCHEMAS}\n\\c provisa\n{sql}"
        )


@contextmanager
def _signed_in(password: str | None) -> Iterator[None]:
    """psql and pg_dump, which pgserver runs as subprocesses, sign in with ``password`` (needed
    once the TCP lines ask for it); this process's own environment is restored after."""
    before = os.environ.get("PGPASSWORD")
    if password is not None:
        os.environ["PGPASSWORD"] = password
    try:
        yield
    finally:
        if before is None:
            os.environ.pop("PGPASSWORD", None)
        else:
            os.environ["PGPASSWORD"] = before


_HOST_TRUST = re.compile(r"^(\s*host(?:ssl|nossl|gssenc|nogssenc)?\s.*\s)trust(\s*)$", re.MULTILINE)


def _require_passwords(srv, datadir: str, password: str) -> None:
    """Every TCP connection proves the password (``scram-sha-256``); socket connections, reachable
    by the directory's owner alone, stay ``trust``. The password is set on both roles before the
    rule changes, so the sign-in that follows already has it. Idempotent."""
    path = Path(datadir) / PASSWORD_FILE
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as out:
            out.write(password)
    for role in (srv.postgres_user, "provisa"):
        if "1" in srv.psql(f"SELECT 1 FROM pg_roles WHERE rolname='{role}'"):
            srv.psql(f"ALTER ROLE \"{role}\" PASSWORD '{password}'")
        else:
            srv.psql(f"CREATE ROLE \"{role}\" LOGIN SUPERUSER PASSWORD '{password}'")
    hba = Path(datadir) / "pg_hba.conf"
    text = hba.read_text()
    hardened = _HOST_TRUST.sub(r"\1scram-sha-256\2", text)
    if hardened != text:
        hba.write_text(hardened)
        srv.psql("SELECT pg_reload_conf()")


def _stage_bundled_extensions() -> None:
    """REQ-1158: stage the PyPI-delivered provisa-pg-ext FDW/extension bundle into the SHARED pgserver
    ``pginstall`` so the pg federation engine (PgFederationRuntime), which connects to this same
    embedded Postgres, can ``CREATE EXTENSION`` sqlite_fdw/pg_duckdb/... offline — no github.com round
    trip. pgserver has one install dir for all data dirs, so staging here reaches every instance.

    Best-effort by DESIGN, not silent error-swallowing: only the embedded/air-gapped tier ships the
    provisa-pg-ext wheel; a BYO-Postgres deployment supplies its own FDWs, so an absent wheel is a
    no-op. But if the wheel IS installed yet lacks this platform's bundle, staging fails LOUD
    (BundledPgExtensionsMissing) — a packaging defect must not be papered over."""
    try:
        import provisa_pg_ext  # type: ignore[import-not-found]  # noqa: F401 — presence probe for the optional wheel
    except ModuleNotFoundError:
        return  # BYO / non-embedded tier: FDWs come from the system Postgres, not the wheel
    from pixeltable_pgserver.utils import POSTGRES_BIN_PATH

    from provisa.pg_extensions.staging import stage_bundled_pg_extensions

    stage_bundled_pg_extensions(POSTGRES_BIN_PATH.parent)  # pginstall


@contextmanager
def _postmaster_environment() -> Iterator[None]:
    """REQ-1494: the environment a postmaster started here needs for PL/Python, when the bundle
    staged it -- the running interpreter's home and import paths, so the pg engine's fake functions
    import provisa and faker. pgserver passes the caller's environment to pg_ctl, so it is set for
    the start alone and restored after: this process's own environment is not changed."""
    from pixeltable_pgserver.utils import POSTGRES_BIN_PATH

    pkglib = POSTGRES_BIN_PATH.parent / "lib" / "postgresql"
    if not any(pkglib.glob("plpython3.*")):
        yield
        return
    from provisa.pg_extensions.staging import plpython_environment

    added = plpython_environment()
    before = {k: os.environ.get(k) for k in added}
    os.environ.update(added)
    try:
        yield
    finally:
        for k, v in before.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# REQ-1900: every worker process of a `uvicorn --workers N` server keeps its own tenant and platform
# pools, listener and telemetry connections on this server. PostgreSQL's stock ceiling of 100 is
# reached at a worker per core ("sorry, too many clients already", and the workers die at boot);
# 1000 covers 16+ workers at their full pool size. The slots cost shared memory only when sized,
# on the order of tens of megabytes.
MAX_CONNECTIONS = 1000


def _ensure_connection_capacity(srv, datadir: str) -> None:
    """Raise the embedded server's ``max_connections`` to :data:`MAX_CONNECTIONS` if it is lower.

    ``max_connections`` is fixed at server start, so a change is written with ALTER SYSTEM and the
    server restarted once (``pg_ctl restart`` reuses the options of the running postmaster,
    including the socket directory pgserver chose). A server already at capacity is not touched."""
    from pixeltable_pgserver.pgexec import pgexec

    shown = srv.psql("SHOW max_connections")
    current = next(int(tok) for tok in shown.split() if tok.isdigit())
    if current >= MAX_CONNECTIONS:
        return
    srv.psql(f"ALTER SYSTEM SET max_connections = {MAX_CONNECTIONS}")
    pgexec("pg_ctl", ["-D", datadir, "-w", "restart", "-m", "fast"])


def start(datadir: str, init_sql: str | None = None) -> tuple[str, int, str]:
    """Ensure a persistent control-plane postgres with a ``provisa`` role and
    ``provisa`` database, apply ``init_sql`` once and its source login (``source_login.sql`` beside
    it, REQ-2387) at every start, and return ``(host, port, password)`` for an asyncpg connection
    (a unix socket, or TCP 127.0.0.1 on Windows). The source login's password is
    :func:`source_password`."""
    _refuse_root()
    _stage_bundled_extensions()  # REQ-1158: make the PyPI-delivered FDWs loadable by the pg fed engine
    password = _password(datadir) or _noted(secrets.token_hex(24))
    with _signed_in(password):
        with _postmaster_environment():
            srv = _server(datadir)
            _ensure_connection_capacity(srv, datadir)
        _require_passwords(srv, datadir, password)
        source = source_password(datadir)
        fresh = "1" not in srv.psql("SELECT 1 FROM pg_database WHERE datname='provisa'")
        if fresh:
            srv.psql("CREATE DATABASE provisa OWNER provisa")
        # Apply the base schema exactly once, on first database creation. The backend's
        # own init is idempotent, but seeding here means the pool comes up on a ready DB.
        if fresh and init_sql:
            sql = Path(init_sql).read_text()
            srv.psql(f"\\c provisa\n{sql}")
        if init_sql:
            _apply_source_login(srv, init_sql, source)
        host, port = _address(srv.get_postmaster_info())
    return host, port, password


def _address(info) -> tuple[str, int]:
    """Where the server listens, from its postmaster.pid: the unix socket directory and port where
    it has one, else its TCP host and port (Windows has no unix sockets; pgserver listens on TCP)."""
    if info.port is None:
        raise RuntimeError("the control-plane postgres reports no port in its postmaster.pid")
    host = info.socket_dir if info.socket_dir is not None else info.hostname
    if host is None:
        raise RuntimeError(
            "the control-plane postgres reports neither a socket directory nor a host"
        )
    return str(host), int(info.port)


def stop(datadir: str) -> None:
    """Actually stop the postgres process running against ``datadir``.

    NOT ``_server(datadir).cleanup()`` — this module always constructs with ``cleanup_mode=None``
    (see ``start``'s own docstring: the instance is deliberately PERSISTENT across process exits),
    and pgserver's own ``_cleanup()`` returns immediately, before ever touching the process, when
    ``cleanup_mode is None``. That made this a silent no-op: a caller doing ``stop()`` then
    ``rm -rf datadir`` (start-ui-install.sh's demo-reset block, which must guarantee a genuinely
    fresh control plane every boot, never an updated one) got a postgres process that kept running
    against a now-deleted directory. Confirmed live, repeatedly, in one session: the NEXT boot's
    fresh ``initdb`` hit pgserver's ``assert not proc.is_running()`` because the orphaned process
    was still alive, so the boot silently fell back to reusing it — with whatever stale schema/rows
    it had before the "reset" that was supposed to remove it.

    Runs ``pg_ctl stop`` directly against the data directory (the same call pgserver's own
    ``cleanup_mode='stop'`` path makes internally, just not gated on ``cleanup_mode``), then
    SIGKILLs by the PID in ``postmaster.pid`` as a last resort if pg_ctl can't reach it (e.g. a
    stale pid file pointing at a process pg_ctl itself doesn't trust).
    """
    import signal
    import subprocess

    from pixeltable_pgserver.pgexec import pgexec

    pgdata = Path(datadir)
    pidfile = pgdata / "postmaster.pid"
    if not pidfile.exists():
        return  # nothing running against this data dir
    try:
        pgexec("pg_ctl", ["-D", str(pgdata), "-w", "stop", "-m", "immediate"])
    except subprocess.CalledProcessError:
        pid_line = pidfile.read_text().splitlines()[0].strip()
        try:
            os.kill(int(pid_line), signal.SIGKILL)
        except (ValueError, ProcessLookupError):
            pass  # already gone, or the pid file was never a real pid
        # A killed postmaster leaves its System V segment, and a caller that removes the data
        # directory next removes the only record of it (pg_shared_memory).
        _await_exit(pid_line)
        from provisa.core.pg_shared_memory import release_segment

        release_segment(pgdata)


def _await_exit(pid_line: str, timeout: float = 10.0) -> None:
    """Wait for the process ``pid_line`` names to be gone (a SIGKILL is not instant)."""
    import time

    try:
        pid = int(pid_line)
    except ValueError:
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)


def reset(datadir: str) -> None:
    """Drop the ``provisa`` database so the next :func:`start` rebuilds it at the current schema.

    V1 has no migrations, so a pristine start means a pristine database — this is the PostgreSQL
    analogue of deleting the sqlite control-plane files. Open backends are terminated first: a
    connection left by a previous run would otherwise hold DROP DATABASE off.
    """
    _refuse_root()
    with _signed_in(_password(datadir)):
        srv = _server(datadir)
        srv.psql(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='provisa' "
            "AND pid <> pg_backend_pid()"
        )
        srv.psql("DROP DATABASE IF EXISTS provisa")


def _has_table(srv, table: str) -> bool:
    # Check the "provisa" database exists BEFORE \c-ing into it: a first-ever boot (no prior
    # start()) or one right after reset() has no "provisa" database yet, and `\c provisa` failing
    # mid-script makes psql exit non-zero on a piped/non-tty invocation (confirmed live) — turning
    # dump_table's own documented "a fresh install has nothing to retain, which is a fact about
    # the plane rather than a failure" into an uncaught CalledProcessError instead.
    if "1" not in srv.psql("SELECT 1 FROM pg_database WHERE datname='provisa'"):
        return False
    return "1" in srv.psql(
        f"\\c provisa\nSELECT 1 FROM information_schema.tables WHERE table_name='{table}' LIMIT 1"
    )


def _without_keys(sql: str, keys: Iterable[str]) -> str:
    """``sql``, a table's rows as pg_dump writes them (one INSERT a line), less the rows whose
    first column is one of ``keys``."""
    left_out = tuple(f"VALUES ('{key}', " for key in keys)
    return "".join(
        line
        for line in sql.splitlines(keepends=True)
        if not (line.startswith("INSERT INTO ") and any(row in line for row in left_out))
    )


def dump_table(datadir: str, table: str, out: str, without: Iterable[str] = ()) -> bool:
    """Write every schema's rows of *table* to *out* as INSERTs, returning whether anything was written.

    Used to carry a table across :func:`reset`. A control plane that has never held the table yields
    ``False`` and no file — a fresh install has nothing to retain, which is a fact about the plane
    rather than a failure. The rows keyed by one of ``without`` stay behind.
    """
    import subprocess

    from pixeltable_pgserver.utils import POSTGRES_BIN_PATH  # the bundled binaries, no PATH lookup

    _refuse_root()
    with _signed_in(_password(datadir)):
        srv = _server(datadir)
        if not _has_table(srv, table):
            return False
        uri = srv.get_uri(database="provisa")
        sql = subprocess.check_output(
            [
                str(POSTGRES_BIN_PATH / "pg_dump"),
                uri,
                "--data-only",
                "--inserts",
                "--on-conflict-do-nothing",
                f"--table=*.{table}",
            ]
        )
    Path(out).write_text(_without_keys(sql.decode(), without))
    return True


def apply_sql(datadir: str, path: str) -> None:
    """Run a SQL file against the ``provisa`` database — the restore half of :func:`dump_table`."""
    _refuse_root()
    with _signed_in(_password(datadir)):
        srv = _server(datadir)
        srv.psql(f"\\c provisa\n{Path(path).read_text()}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Embedded control-plane postgres (native tier).")
    parser.add_argument("command", choices=["start", "stop", "reset", "dump-table", "apply"])
    parser.add_argument("datadir")
    parser.add_argument(
        "--init-sql",
        default=None,
        help="schema applied once on first DB creation; the source_login.sql beside it every start",
    )
    parser.add_argument(
        "--table", default=None, help="dump-table: the table to carry across a reset"
    )
    parser.add_argument("--out", default=None, help="dump-table: file the INSERTs are written to")
    parser.add_argument(
        "--without", action="append", default=[], help="dump-table: a row's key to leave behind"
    )
    parser.add_argument("--file", default=None, help="apply: SQL file to run against the database")
    args = parser.parse_args()
    if args.command == "start":
        # The call stands alone on its line: a failed start's traceback quotes it, and a credential
        # word assigned on the line it quotes (``password = start(...)``) is a credential position
        # to redaction (REQ-2087), which hides the traceback's every literal, the missing file's
        # name included.
        started = start(args.datadir, args.init_sql)
        host, port, password = started
        print(f"PG_HOST={host}")
        print(f"PG_PORT={port}")
        print(f"PG_PASSWORD={password}")
        print(f"PG_SOURCE_PASSWORD={source_password(args.datadir)}")
    elif args.command == "stop":
        stop(args.datadir)
    elif args.command == "reset":
        reset(args.datadir)
    elif args.command == "dump-table":
        if not args.table or not args.out:
            parser.error("dump-table needs --table and --out")
        dumped = dump_table(args.datadir, args.table, args.out, args.without)
        print("DUMPED=1" if dumped else "DUMPED=0")
    else:
        if not args.file:
            parser.error("apply needs --file")
        apply_sql(args.datadir, args.file)


if __name__ == "__main__":
    main()
