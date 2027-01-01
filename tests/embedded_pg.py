# Copyright (c) 2026 Kenneth Stott
# Canary: 22212ef7-ecc7-4ad8-a069-abdd0193e9d0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An embedded Postgres for tests: the pgserver wheel's PostgreSQL, on a plain TCP address.

pgserver is a product dependency (the desktop profile and the embedded engine run on it). This
module runs its server the way a test reaches a real one: on ``127.0.0.1`` and a leased port, with
the ``provisa`` role and database the docker stack has. pgserver's own ``get_server`` listens on a
Unix socket only; this starts the same binaries with ``pg_ctl`` and a TCP listener instead. The
binaries are only run, never written to. The data is throwaway, so durability is off (fsync,
synchronous_commit, full_page_writes).

A test that needs Postgres gets its own server here rather than whatever listens on the machine's
5432, which other jobs start and stop.

A test that needs the FDW set (``start_local_postgres(fdws=True)``) runs from a PRIVATE copy of
pgserver's ``pginstall`` with the provisa-pg-ext wheel's bundle (postgres_fdw, file_fdw,
sqlite_fdw, pg_duckdb, ...) staged into it by ``provisa.pg_extensions.staging``, as the product
stages it; ``mongo_fdw=True`` adds mongo_fdw, built by scripts/build_mongo_fdw.sh. The copy is
cached under ``~/.cache/provisa-test-pg``; the venv's own pgserver package is never written to.

A server does not outlive the process that started it. A session ended by a signal (a stopped job,
a runner's timeout) runs no teardown, and its server kept running, holding the machine's shared
memory until no further one could start. A watcher beside each server (``end_with_this_process``)
stops it once its starter is gone, and releases what it held. Behind that, for a starter killed
before its server was up or a watcher killed too, each server's directory records its starter's
pid (``owner.pid``), and every start first stops the servers whose starter is gone; a running
session's is left alone.

Every server's directory is under one root of the machine's (``RUN_ROOT``), whatever the session's
temporary directory. Each session had its own (agents and CI jobs set TMPDIR apart): a reaper saw
only the orphans of sessions sharing its directory, and a session's directory removed with its
orphans' directories removed the one record of the System V semaphore sets a killed postmaster
leaves (pg_shared_memory) -- about 5,000 sets, from some 230 killed servers, until no server on the
machine could start ("could not create semaphores"). A directory stays until it is reaped, its sets
released with it.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from provisa.core.pg_shared_memory import release_segment

ROLE = "provisa"
PASSWORD = "provisa"
DATABASE = "provisa"

_PREFIX = "pv-pg-"
_OWNER = "owner.pid"
#: Where every embedded server's directory is, for every session on the machine (module docstring).
RUN_ROOT = Path.home() / ".cache" / "provisa-test-pg" / "run"

_SETTINGS = {
    "fsync": "off",
    "synchronous_commit": "off",
    "full_page_writes": "off",
    "max_connections": "300",
    # The zone a session reads a timestamptz back in: UTC, as the postgres image the docker stack and
    # CI run is. pgserver's initdb takes the machine's, so a test on a laptop read 04:00-04:00 for
    # 08:00+00:00 where CI reads the latter.
    "timezone": "UTC",
}


_REPO = Path(__file__).resolve().parent.parent
_CACHE = Path(os.environ.get("PROVISA_FDW_CACHE", Path.home() / ".cache" / "provisa-fdw"))
#: The PostgreSQL mongo_fdw is built against: pgserver's major, its minor ABI-compatible within 16.
_PG_VERSION = "16.11"


def _build_pg_source() -> Path:
    """PostgreSQL built from source once (cached under the FDW cache, restart-safe): the
    ``pg_config`` scripts/build_mongo_fdw.sh builds against. Returns its prefix."""
    prefix = _CACHE / f"pg{_PG_VERSION.replace('.', '')}"
    if (prefix / "bin" / "pg_config").exists():
        return prefix
    _CACHE.mkdir(parents=True, exist_ok=True)
    src = _CACHE / f"postgresql-{_PG_VERSION}"
    if not src.exists():
        tarball = _CACHE / f"postgresql-{_PG_VERSION}.tar.bz2"
        url = (
            f"https://ftp.postgresql.org/pub/source/v{_PG_VERSION}/postgresql-{_PG_VERSION}.tar.bz2"
        )
        subprocess.run(["curl", "-fsSL", "-o", str(tarball), url], check=True)
        subprocess.run(["tar", "xj", "-C", str(_CACHE), "-f", str(tarball)], check=True)
    with open(_CACHE / "build.log", "w") as log:
        for cmd in (
            ["./configure", "--without-icu", "--without-readline", "--without-zlib",
             "--without-gssapi", f"--prefix={prefix}"],
            ["make", f"-j{os.cpu_count() or 2}"],
            ["make", "install"],
        ):  # fmt: skip
            subprocess.run(cmd, cwd=src, check=True, stdout=log, stderr=log)
    return prefix


def _build_mongo_fdw(bundle: Path) -> None:
    """mongo_fdw and its driver libraries as a bundle tree at ``bundle``, its own manifest rows
    included (scripts/build_mongo_fdw.sh with OUT)."""
    _build_pg_source()
    bundle.mkdir(parents=True)
    (bundle / "manifest.json").write_text('{"artifacts": []}')
    log = bundle.parent / "mongo_fdw.log"
    with open(log, "w") as out:
        done = subprocess.run(
            ["bash", str(_REPO / "scripts" / "build_mongo_fdw.sh")],
            env={**os.environ, "OUT": str(bundle)},
            stdout=out,
            stderr=subprocess.STDOUT,
            check=False,
        )
    if done.returncode != 0:
        tail = log.read_text(errors="replace")[-4000:]
        raise RuntimeError(
            f"build_mongo_fdw.sh failed (exit {done.returncode}); log {log}:\n{tail}"
        )


def private_pginstall(*, mongo_fdw: bool = False) -> Path:
    """A private pginstall: pgserver's own files (as its wheel installed them, so nothing copied
    into the venv comes along) with the provisa-pg-ext wheel's FDW bundle staged into it as the
    product stages it -- and, with ``mongo_fdw``, mongo_fdw (REQ-1177's conformance target, not in
    the product's set) built and staged too. Built once per (pgserver, provisa-pg-ext, platform,
    mongo_fdw build script) under ``~/.cache/provisa-test-pg``, under an exclusive lock so
    concurrent sessions build it once. The venv's pgserver package is never written to."""
    import fcntl
    import hashlib
    import importlib.metadata as metadata

    from provisa.pg_extensions.staging import (
        bundle_platform,
        stage_bundled_pg_extensions,
        stage_pg_extension_bundle,
    )

    key = (
        f"pgserver-{metadata.version('pixeltable-pgserver')}_pgext-{metadata.version('provisa-pg-ext')}"
        f"_{bundle_platform()}"
    )
    if mongo_fdw:
        script = (_REPO / "scripts" / "build_mongo_fdw.sh").read_bytes()
        key += f"_mongo-{hashlib.sha256(script).hexdigest()[:12]}"
    home = Path.home() / ".cache" / "provisa-test-pg" / key
    home.mkdir(parents=True, exist_ok=True)
    site = home / "site"
    pginstall = site / "pixeltable_pgserver" / "pginstall"
    with open(home / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not (home / ".complete").exists():
            for stale in (site, home / "mongo_fdw"):  # an earlier build that did not complete
                if stale.exists():
                    shutil.rmtree(stale)
            # The wheel's own layout: its binaries load their bundled libraries relative to
            # themselves (pixeltable_pgserver/.dylibs on macOS, pixeltable_pgserver.libs on Linux).
            dist = metadata.distribution("pixeltable-pgserver")
            for f in dist.files or []:
                if Path(f).parts[0].startswith("pixeltable_pgserver"):
                    out = site / f
                    out.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(dist.locate_file(f), out)
            stage_bundled_pg_extensions(pginstall)
            if mongo_fdw:
                _build_mongo_fdw(home / "mongo_fdw")
                stage_pg_extension_bundle(home / "mongo_fdw", pginstall)
            (home / ".complete").touch()
    return pginstall


def _bin(name: str, pginstall: Path | None = None) -> str:
    """``name`` from ``pginstall`` (the private FDW install), else from pgserver's own."""
    if pginstall is not None:
        return str(pginstall / "bin" / name)
    from pixeltable_pgserver.utils import POSTGRES_BIN_PATH

    return str(POSTGRES_BIN_PATH / name)


@dataclass
class LocalPostgres:
    """A running embedded Postgres on ``127.0.0.1:port`` (see the module docstring)."""

    port: int
    root: Path
    # Server settings over the defaults this session's clusters run with (e.g. wal_level).
    settings: dict[str, str] = field(default_factory=dict)
    # The private FDW install it runs from (private_pginstall), or None for pgserver's own.
    pginstall: Path | None = None

    @property
    def data(self) -> Path:
        return self.root / "data"

    def url(self, database: str = DATABASE, *, driver: str = "psycopg") -> str:
        return f"postgresql+{driver}://{ROLE}:{PASSWORD}@127.0.0.1:{self.port}/{database}"

    def dsn(self, database: str = DATABASE) -> str:
        """A libpq DSN (asyncpg, psycopg, postgres_fdw) for ``database`` as the ``provisa`` role."""
        return f"postgresql://{ROLE}:{PASSWORD}@127.0.0.1:{self.port}/{database}"

    def restart(self, *, preload: tuple[str, ...]) -> None:
        """Restart with ``shared_preload_libraries`` set to ``preload`` (pg_duckdb loads only so)."""
        self._ctl("stop", "-m", "fast")
        self._start(preload)

    def stop(self) -> None:
        self._ctl("stop", "-m", "fast")
        shutil.rmtree(self.root)

    def _ctl(self, *args: str) -> None:
        subprocess.run(
            [_bin("pg_ctl", self.pginstall), "-D", str(self.data), "-w", *args],
            check=True,
            capture_output=True,
        )

    def _start(self, preload: tuple[str, ...]) -> None:
        settings = {
            **_SETTINGS,
            **self.settings,
            **({"shared_preload_libraries": ",".join(preload)} if preload else {}),
        }
        options = " ".join(f"-c {k}={v}" for k, v in settings.items())
        started = subprocess.run(
            [
                _bin("pg_ctl", self.pginstall),
                "-D",
                str(self.data),
                "-l",
                str(self.root / "postgres.log"),
                "-w",
                "-o",
                f"-h 127.0.0.1 -p {self.port} -k {self.data} {options}",
                "start",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if started.returncode != 0:
            log = (self.root / "postgres.log").read_text(errors="replace")
            raise RuntimeError(
                f"embedded Postgres did not start on 127.0.0.1:{self.port}:\n{log[-4000:]}"
            )


def fresh_name(label: str) -> str:
    """A database name no other call gives. A file's module fixture is set up again on the same
    worker, and so on the same server, when the worker ran another file's tests in between (xdist's
    worksteal), while sessions of the first set-up may still be open."""
    return f"{label}_{uuid.uuid4().hex[:8]}"


@contextmanager
def own_database(pg: LocalPostgres, label: str, options: str = "") -> Iterator[str]:
    """The name of a new database on ``pg``, made with ``options`` and dropped at the end."""
    import psycopg

    name = fresh_name(label)
    with psycopg.connect(pg.dsn(), autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}" {options}'.encode())
    try:
        yield name
    finally:
        with psycopg.connect(pg.dsn(), autocommit=True) as admin:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)'.encode())


def _running(pid: int, since: float) -> bool:
    """Whether the process that recorded itself at ``since`` (the record's mtime) still runs. A
    directory now outlives a restart of the machine, and a pid recorded before it may name another
    process since: one started after the record is not the one that wrote it."""
    import psutil

    try:
        return psutil.Process(pid).create_time() <= since + 1
    except psutil.NoSuchProcess:
        return False
    except psutil.AccessDenied:
        return True  # another user's process: running, and not this one's to judge


#: A directory with no recorded starter is an orphan once it is this old: a starter records itself
#: the moment it has made its directory, so only one made before starters recorded themselves (or
#: whose starter died between the two) has none, and it is never claimed again.
OWNERLESS_AFTER_SECONDS = 24 * 60 * 60


def _record_owner(root: Path) -> None:
    """Record this process as ``root``'s starter. Written beside the record and moved onto it whole:
    another worker's reaper reads the record without waiting for its writer, and one written in
    place was read empty (``int('')`` errored that reaper's whole session)."""
    fd, partial = tempfile.mkstemp(prefix=f".{_OWNER}.", dir=root)
    with os.fdopen(fd, "w") as record:
        record.write(str(os.getpid()))
    os.replace(partial, root / _OWNER)


def _orphaned(root: Path) -> bool:
    owner = root / _OWNER
    if owner.is_file():
        try:
            pid = int(owner.read_text())
        except ValueError:
            # Not a pid: a record a starter died writing, from before records were written whole
            # (_record_owner). It names no starter, so it is judged as no record is, by age below.
            pass
        else:
            return not _running(pid, owner.stat().st_mtime)
    return time.time() - root.stat().st_mtime > OWNERLESS_AFTER_SECONDS


#: Held while a starter reaps. Every pytest worker reaps at its own start, and two reaping the same
#: orphan at once failed: one stopped the server, and the other's ``pg_ctl stop`` found no PID file,
#: or found the data directory half removed (a whole xdist worker's session fixture errored).
#: Outside the ``pv-pg-*`` glob.
_REAP_LOCK = "pv-pg.reap.lock"


def _postmaster(data: Path) -> tuple[int, float] | None:
    """The pid ``data``'s postmaster recorded, and when it recorded it; None when it recorded
    none: no file, or one a machine that went down had not written out (empty), whose postmaster
    went with it."""
    pid_file = data / "postmaster.pid"
    if not pid_file.exists():
        return None
    recorded = pid_file.read_text().splitlines()
    return (int(recorded[0]), pid_file.stat().st_mtime) if recorded else None


@contextmanager
def reaping() -> Iterator[Callable[[], None]]:
    """The machine's one reaper (``_REAP_LOCK``), for as long as it is held: gives what reaps. No
    other process reaps meanwhile, so an orphan made while it is held stays as it was left until
    the holder reaps it. Every start reaps, so none may be made by the holder: it would wait for
    itself."""
    RUN_ROOT.mkdir(parents=True, exist_ok=True)
    with open(RUN_ROOT / _REAP_LOCK, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield _reap


def _stop_orphans() -> None:
    """Stop every embedded server whose starter is gone, and remove its directory (``_reap``), one
    reaper at a time (``reaping``), so a directory is reaped whole by one of them."""
    with reaping() as reap:
        reap()


def _reap() -> None:
    """Stop and remove each orphan, for the holder of ``reaping``: one whose recorded starter is
    not running, and one with no recorded starter older than ``OWNERLESS_AFTER_SECONDS``. One
    whose starter runs is left alone."""
    # This session's temporary directory too: where servers were started before RUN_ROOT.
    for root in [
        *RUN_ROOT.glob(f"{_PREFIX}*"),
        *Path(tempfile.gettempdir()).glob(f"{_PREFIX}*"),
    ]:
        try:
            if not _orphaned(root):
                continue
        except FileNotFoundError:
            # A live starter's own stop removed it between the glob and this look: not an
            # orphan, and already gone.
            continue
        _stop_server(root / "data")
        shutil.rmtree(root)


def _stop_server(data: Path) -> None:
    """Stop ``data``'s server at once, and release the shared memory and semaphores it held."""
    postmaster = _postmaster(data)
    # A postmaster that is gone (killed with its PID file left behind) is already stopped;
    # pg_ctl refuses to stop it, and there is nothing to stop.
    if postmaster is not None and _running(*postmaster):
        subprocess.run(
            [_bin("pg_ctl"), "-D", str(data), "-w", "stop", "-m", "immediate"],
            check=True,
            capture_output=True,
        )
    # A killed one left its System V segment, recorded only in its directory: released before
    # that goes, or it is held until the machine restarts (pg_shared_memory).
    release_segment(data)


#: How long a server whose starter is gone has for its fast stop, before it is stopped at once.
_FAST_STOP_SECONDS = 10

# Kept so that a watcher still running is not reported as an abandoned process.
_watchers: list[subprocess.Popen] = []

#: The watcher while its launcher lives: an interpreter with nothing imported, one per server. It
#: ends when the server's directory goes, as its launcher's own stop leaves it. A postmaster that
#: is gone does not end it: a restart stops one and starts another. Adopted by another process, its
#: launcher is gone: compared with the pid given, so one that ended before this ran is seen too.
_WATCH = """
import os, sys, time
launcher, data = int(sys.argv[1]), sys.argv[2]
while os.getppid() == launcher:
    if not os.path.exists(data):
        sys.exit()
    time.sleep(0.5)
os.execv(sys.executable, [sys.executable, "-m", "tests.embedded_pg", *sys.argv[2:]])
"""


def end_with_this_process(data: Path, *remove: Path) -> None:
    """Have the server running on ``data`` stopped, and what it held of the machine's released,
    once this process is gone, however it ends; ``remove`` names directories to remove with it.
    What the watcher prints, should it fail, is in ``<data>.watcher.log``."""
    _watchers[:] = [one for one in _watchers if one.poll() is None]
    with open(f"{data}.watcher.log", "w") as log:
        _watchers.append(
            subprocess.Popen(
                [sys.executable, "-I", "-S", "-c", _WATCH, str(os.getpid()), str(data)]
                + [str(one) for one in remove],
                cwd=_REPO,
                # Of its own: a signal to the launcher's group, or a reader of its output waiting
                # for every writer to end, does not concern it.
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
            )
        )


def _end_abandoned(data: Path, *remove: Path) -> None:
    """What the watcher does once its launcher is gone. The machine's one reaper meanwhile: a start
    elsewhere may be reaping the same directory."""
    with reaping():
        if not data.exists():
            return  # that start reaped it first
        postmaster = _postmaster(data)
        if postmaster is not None and _running(*postmaster):
            stop = [_bin("pg_ctl"), "-D", str(data), "-w", "stop", "-m", "fast"]
            # Its result decides nothing: a server still up after it is stopped at once, next.
            subprocess.run([*stop, "-t", str(_FAST_STOP_SECONDS)], check=False)
        _stop_server(data)
        for one in remove:
            shutil.rmtree(one)


def start_local_postgres(
    port: int | None = None,
    *,
    preload: tuple[str, ...] = (),
    settings: dict[str, str] | None = None,
    fdws: bool = False,
    mongo_fdw: bool = False,
) -> LocalPostgres:
    """Init a fresh cluster in a directory of its own and start it on ``127.0.0.1:port`` (a
    leased port when none is given), with ``preload`` as its ``shared_preload_libraries`` and
    ``settings`` over the session's defaults. With ``fdws``, it runs from a private install with
    the product's FDW bundle staged, and with ``mongo_fdw`` mongo_fdw too
    (:func:`private_pginstall`)."""
    from provisa.core.port_lease import lease_port

    _stop_orphans()
    root = Path(tempfile.mkdtemp(prefix=_PREFIX, dir=RUN_ROOT))
    _record_owner(root)
    pg = LocalPostgres(
        port=lease_port() if port is None else port,
        root=root,
        settings=dict(settings or {}),
        pginstall=private_pginstall(mongo_fdw=mongo_fdw) if fdws or mongo_fdw else None,
    )
    subprocess.run(
        [
            _bin("initdb", pg.pginstall),
            "-D",
            str(pg.data),
            "-U",
            "postgres",
            "--auth=trust",
            "-E",
            "UTF8",
        ],
        check=True,
        capture_output=True,
    )
    pg._start(preload)
    end_with_this_process(pg.data, root)
    psql = [_bin("psql", pg.pginstall), "-h", "127.0.0.1", "-p", str(pg.port), "-U", "postgres"]
    for sql in (
        f"CREATE ROLE {ROLE} LOGIN SUPERUSER PASSWORD '{PASSWORD}'",
        f"CREATE DATABASE {DATABASE} OWNER {ROLE}",
    ):
        subprocess.run([*psql, "-v", "ON_ERROR_STOP=1", "-c", sql], check=True, capture_output=True)
    return pg


if __name__ == "__main__":
    _end_abandoned(*map(Path, sys.argv[1:]))
