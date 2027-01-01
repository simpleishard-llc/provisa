# Copyright (c) 2026 Kenneth Stott
# Canary: 824599ba-c84c-4264-b4d9-4393ef72dd4e
#
# This source code is licensed under the Business Source License 1.1

"""A dedicated, isolated Provisa server subprocess for integration tests.

Some integration tests need a specific federation engine (e.g. Trino for the Arrow
Flight transport) or their own control-plane org — they must NOT share the global
in-process ``state`` singleton, ``org_default``, or a live demo server on :8000.
This spawns a self-contained ``uvicorn main:app`` subprocess with its own ORG_ID,
config-replace, auth disabled, and free ports, then tears it down (process killed,
org schema dropped, temp config removed) so the shared PG is left exactly as found.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import yaml

from tests.integration.mcp_pin import pinned_roles_of, principal_env, seat_principal
from tests.launched_server import launch_server
from tests.pg_control_plane import ControlPlane

_REPO_ROOT = Path(__file__).parents[2]


def _subprocess_coverage_env() -> dict:
    """Env that makes a spawned server subprocess measure its OWN line coverage.

    Only active when the parent test process is itself running under coverage —
    then COVERAGE_PROCESS_START points the subprocess at the coverage config and
    the site-packages ``.pth`` (installed by tests/conftest.py) fires
    ``coverage.process_startup()`` at interpreter start. With ``parallel = true``
    the subprocess writes its own ``.coverage.*`` that ``coverage combine`` merges,
    so out-of-process code (Bolt/Flight/gRPC/pgwire/governed pipeline) is counted."""
    try:
        import coverage

        if coverage.Coverage.current() is None:
            return {}
    except Exception:
        return {}
    return {"COVERAGE_PROCESS_START": str(_REPO_ROOT / "pyproject.toml")}


def audited_route_reason(server: "IsolatedServer", noted: str) -> str | None:
    """The newest route reason in the server's audit log that starts with ``noted``, waiting for
    the writer (it inserts in batches)."""
    import sqlalchemy as sa

    from provisa.core.database import create_engine_from_url

    url = server.plane.url if server.plane is not None else os.environ["TENANT_DATABASE_URL"]
    engine = create_engine_from_url(url)
    query = sa.text(
        f"SELECT route_reason FROM org_{server.org_id}.query_audit_log "
        "WHERE route_reason LIKE :noted ORDER BY id DESC LIMIT 1"
    )
    deadline = time.monotonic() + 60
    try:
        while True:
            with engine.connect() as conn:
                reason = conn.execute(query, {"noted": f"{noted}%"}).scalar()
            if reason is not None or time.monotonic() > deadline:
                return reason
            time.sleep(0.5)
    finally:
        engine.dispose()


def free_port() -> int:
    """A port this process never issues again. Pinned, not transient: the server binds its ports
    long after they are leased (five are leased before the process even starts), and a transient
    lease is reissued while still unbound once the block's cursor wraps — which handed one server's
    pgwire port to its own HTTP listener (REQ-1910 span-count e2e, two servers in one module)."""
    from provisa.core.port_lease import lease_ports

    return lease_ports(1)[0]


async def drop_org_schema(org_id: str) -> None:
    """Drop org_<id> (+ its mv_cache) so the shared PG is left as found."""
    import asyncpg

    conn = await asyncpg.connect(
        host=os.environ.get("PG_HOST", "localhost"),
        port=int(os.environ.get("PG_PORT", "5432")),
        user=os.environ.get("PG_USER", "provisa"),
        password=os.environ.get("PG_PASSWORD", "provisa"),
        database=os.environ.get("PG_DATABASE", "provisa"),
        timeout=15,
    )
    try:
        # Drop every schema the server derives from the org (org_<id>, plus _mv_cache /
        # _gql_cache and any other suffix) so the shared PG is left exactly as found.
        rows = await conn.fetch(
            "SELECT nspname FROM pg_namespace WHERE nspname = $1 OR nspname LIKE $2",
            f"org_{org_id}",
            f"org_{org_id}_%",
        )
        names = [row["nspname"] for row in rows]
        if not names:
            return

        # Callers reach here only after ``IsolatedServer.stop_process()``, so the server that owned
        # these schemas is gone. Anything still holding a lock on them is a backend that outlived
        # its client — pgbouncer keeps server-side connections in its pool after the client
        # disconnects, and DROP SCHEMA ... CASCADE waits on their locks with NO timeout, hanging the
        # whole pytest session at teardown (observed: 58 minutes, released only by SIGINT).
        # Terminate exactly those backends. The stack is per-session (see tests/itest_stack.py), so
        # every other backend on this PG belongs to this same session's already-stopped server.
        await conn.execute(
            """
            SELECT pg_terminate_backend(l.pid)
            FROM pg_locks l
            JOIN pg_class c ON c.oid = l.relation
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = ANY($1::text[]) AND l.pid <> pg_backend_pid()
            """,
            names,
        )
        # A blocker that reappears after the terminate must fail loudly rather than wait forever;
        # an unbounded lock wait here is what turned a passing run into a hung session.
        await conn.execute("SET lock_timeout = '30s'")
        for name in names:
            await conn.execute(f'DROP SCHEMA IF EXISTS "{name}" CASCADE')
    finally:
        await conn.close()


#: The configuration each (org, control plane) store was last seeded from by a server here.
_SEEDED_BY_SERVER: dict[tuple[str, str], str] = {}


def _first_start(org_id: str, tenant_url: str, config_text: str) -> None:
    """Make a server's start its deployment's first start unless the org's store was seeded from
    this same configuration: then the server is another instance, or a restart, of that one
    deployment. A first start empties the model store
    (tests.boot_seeds_its_own_deployment.empty_org_model), from sync code that may run inside a
    test's event loop: on a thread of its own."""
    if _SEEDED_BY_SERVER.get((org_id, tenant_url)) == config_text:
        return
    _SEEDED_BY_SERVER[(org_id, tenant_url)] = config_text
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    from tests import boot_seeds_its_own_deployment as first_start

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, first_start.empty_org_model(org_id, tenant_url)).result()
    # An in-process boot of the same org that follows seeds again: the store is no longer its.
    first_start._SEEDED_FROM.pop(org_id, None)  # noqa: SLF001


def _keep_log(path: Path, org_id: str) -> None:
    """Copy a launch's stderr where the run keeps its results, when it names such a place
    (``PROVISA_TEST_SERVER_LOG_DIR``; the CI lanes do, and upload it), before it is removed: a
    lane's failure otherwise carries only the tail its assertion quoted (as WorkerBoot keeps its)."""
    kept = os.environ.get("PROVISA_TEST_SERVER_LOG_DIR")
    if kept and path.exists():
        Path(kept).mkdir(parents=True, exist_ok=True)
        shutil.copy(path, Path(kept) / f"isolated-{org_id}-{path.name}")


class IsolatedServer:
    """Manages one isolated Provisa server subprocess. ``start()`` blocks until the
    HTTP /health (and, if requested, the Arrow Flight port) is reachable."""

    # A command the server's command is started under, which then becomes it (``exec``): the
    # benchmarks start the server inside its cgroup with it, so no process of it begins outside.
    launch_prefix: tuple[str, ...] = ()

    def __init__(
        self,
        org_id: str,
        *,
        engine: str = "trino",
        await_flight: bool = False,
        await_grpc: bool = False,
        enable_bolt: bool = False,
        enable_pgwire: bool = False,
        config: str = "config/provisa.yaml",
        control_plane: str | ControlPlane = "postgres",
        materialize_store_url: str | None = None,
        app: str = "main:app",
        factory: bool = False,
        health: str = "/health",
        loop: str = "auto",
        env: dict[str, str] | None = None,
        auth: dict | None = None,
    ) -> None:
        self.org_id = org_id
        # The server's ``auth`` config block. None keeps the unsecured default below; a test of
        # a secured deployment passes the block an operator would write.
        self._auth = auth
        # Extra environment for the server process, applied last (a test that measures the
        # server's own telemetry overrides OTEL_SDK_DISABLED here).
        self._extra_env = dict(env or {})
        # The ASGI app and uvicorn --loop. main:app installs uvloop itself (REQ-1867); a test that
        # needs asyncio's own loops passes tests.integration.stdlib_loop_app:app with loop=asyncio.
        self._app = app
        # ``factory``: ``app`` names a function that returns the app (uvicorn --factory), as the
        # sandbox machine's supervisor is started (provisa/sandbox_supervisor.py deployment_app).
        # ``health``: the path that answers once it serves (the supervisor's is /live).
        self._factory = factory
        self._health = health
        self._loop = loop
        self._engine = engine
        self._await_flight = await_flight
        self._await_grpc = await_grpc
        self._enable_bolt = enable_bolt
        self._enable_pgwire = enable_pgwire
        self._config = config
        # A ControlPlane is another server's own plane, shared: another instance of that
        # deployment. This server runs on it and leaves it to its owner to drop.
        if isinstance(control_plane, ControlPlane):
            self.plane: ControlPlane | None = control_plane
            self._drops_plane = False
        elif control_plane in ("postgres", "own"):
            self.plane = None
            self._drops_plane = control_plane == "own"
        else:
            raise ValueError(
                f"control_plane is 'postgres', 'own' or a ControlPlane, not {control_plane!r}"
            )
        self._control_plane = control_plane
        self._owns_plane = control_plane != "postgres"
        self._materialize_store_url = materialize_store_url
        self.http_port = free_port()
        self.flight_port = free_port()
        self.bolt_port = free_port() if enable_bolt else 0
        self.pgwire_port = free_port() if enable_pgwire else 0
        self.grpc_port = free_port()
        self._proc: subprocess.Popen | None = None
        self._cfg_path: str | None = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.http_port}"

    @property
    def request_timeout(self) -> float:
        """The server's own per-request budget, resolved the way the server resolves it
        (``provisa.api.app_loaders``: $PROVISA_REQUEST_TIMEOUT, else the config's
        ``server.limits.request_timeout``, else 60s). A test client that waits this long plus a
        response margin fails only when the server itself would have given up."""
        env = os.environ.get("PROVISA_REQUEST_TIMEOUT")
        if env:
            return float(env)
        base = Path(self._config)
        if not base.is_absolute():
            base = _REPO_ROOT / base
        with open(base) as f:
            cfg = yaml.safe_load(f)
        limits = (cfg.get("server") or {}).get("limits") or {}
        return float(limits.get("request_timeout", 60))

    def _write_config(self) -> str:
        # A temp copy of the base config with auth disabled (provider: none → unsecured dev
        # mode) so tests reach admin/Flight/Bolt endpoints without credentials.
        base = Path(self._config)
        if not base.is_absolute():
            base = _REPO_ROOT / base
        with open(base) as f:
            cfg = yaml.safe_load(f)
        if self._auth is None:
            cfg.setdefault("auth", {})["provider"] = "none"
        else:
            cfg["auth"] = self._auth
        if self._materialize_store_url is not None:
            cfg["materialize_store_url"] = self._materialize_store_url
        # In a directory of its own, beside what the base config's directory declares beside it.
        from provisa.core.demo_bundles import link_declared

        directory = Path(tempfile.mkdtemp(prefix="isolated-server-config-"))
        link_declared(base.parent, directory)
        path = directory / base.name
        with open(path, "w") as f:
            yaml.safe_dump(cfg, f)
        return str(path)

    def _control_plane_env(self) -> dict:
        """Env overriding the control-plane store. ``own`` (REQ-2014) gives the server a PostgreSQL
        database of its own cloned from the test template (tests/pg_control_plane.py), dropped by
        ``stop_process``, and uses embedded redis; a ControlPlane given is another server's own, used
        the same way and left to its owner to drop. ``postgres`` uses the session's shared one."""
        if not self._owns_plane:
            return {}
        from tests.pg_control_plane import fresh_control_plane

        if self.plane is None:  # a restart keeps the control plane it had (see restart)
            self.plane = fresh_control_plane()
        return {
            "TENANT_DATABASE_URL": self.plane.url,
            "PLATFORM_DATABASE_URL": self.plane.url,
            "PROVISA_REDIS_EMBEDDED": "1",
        }

    # A deadline for a loaded machine, not a retry: test lanes run side by side, and a server that
    # is booting rather than broken still says why in its stderr when the deadline passes.
    @property
    def engine(self) -> str:
        """The federation engine the server runs on."""
        return self._engine

    def start(self, *, timeout: float = 300.0) -> None:
        self._cfg_path = self._write_config()
        if not self._owns_plane:
            # REQ-1919: a configuration seeds the model store once, at a deployment's first start.
            # A server on a configuration other than the one its org's store was seeded from is a
            # new deployment, so its start is a first start: the org's model is emptied and seeded
            # from this server's configuration. One on the same configuration is another instance,
            # or a restart, of that deployment and keeps the store as it is.
            _first_start(
                self.org_id,
                {**os.environ, **self._extra_env}["TENANT_DATABASE_URL"],
                Path(self._cfg_path).read_text(),
            )
        env = {
            **os.environ,
            **self._control_plane_env(),
            **_subprocess_coverage_env(),
            "ORG_ID": self.org_id,
            "PROVISA_ENGINE": self._engine,
            "PROVISA_CONFIG": self._cfg_path,
            "PROVISA_IDP": "",
            "PG_PASSWORD": os.environ.get("PG_PASSWORD", "provisa"),
            "FLIGHT_PORT": str(self.flight_port),
            "GRPC_PORT": str(self.grpc_port),
            "PROVISA_PGWIRE_PORT": str(self.pgwire_port),
            "PROVISA_BOLT_PORT": str(self.bolt_port),
            "OTEL_SDK_DISABLED": "true",
            # Its own trace folder: every server compacts its folder every minute, and servers
            # sharing one compacted each other's files.
            "PROVISA_TELEMETRY_DIR": tempfile.mkdtemp(prefix="isolated-server-telemetry-"),
            # REQ-2075: the roles this server's MCP agent may act as (tests/integration/mcp_pin).
            "PROVISA_MCP_ROLE": pinned_roles_of(self._cfg_path),
            # REQ-1105: and the principal it acts for, seated below once the server is up.
            **principal_env(),
            **self._extra_env,
        }
        if self._materialize_store_url is not None:
            # $PROVISA_MATERIALIZE_URL outranks the config's materialize_store_url, and the test
            # session exports a Postgres default — so a requested store must be set here too, or the
            # server silently runs on the session's Postgres store instead.
            env["PROVISA_MATERIALIZE_URL"] = self._materialize_store_url
        if self._engine == "trino" and not self._owns_plane:
            # This app subprocess runs on the bare host, but Trino runs inside the compose
            # network's container — see trino_system_catalogs.engine_visible_address(). Without
            # these, the JDBC catalog Trino registers dials the app's own host-published Postgres
            # address, which resolves to nothing inside the Trino container.
            env.setdefault("PROVISA_ENGINE_CONTROL_PLANE_HOST", "postgres")
            env.setdefault("PROVISA_ENGINE_CONTROL_PLANE_PORT", "5432")
            env.setdefault("PROVISA_ENGINE_OTEL_S3_ENDPOINT", "http://minio:9000")
        self._stderr_file = tempfile.NamedTemporaryFile(
            prefix="isolated-server-", suffix=".stderr", delete=False
        )
        self._proc = launch_server(
            [
                *self.launch_prefix,
                sys.executable,
                "-m",
                "uvicorn",
                self._app,
                *(["--factory"] if self._factory else []),
                f"--loop={self._loop}",
                "--host",
                "127.0.0.1",
                f"--port={self.http_port}",
            ],
            cwd=str(_REPO_ROOT),
            env=env,
            stdout=subprocess.DEVNULL,
            # Capture stderr to a file (not a PIPE — a healthy long-running server
            # would fill the pipe buffer and deadlock) so an early exit surfaces WHY.
            stderr=self._stderr_file,
        )
        deadline = time.monotonic() + timeout
        while True:
            if self._proc.poll() is not None:
                self._stderr_file.flush()
                _err = Path(self._stderr_file.name).read_text(errors="replace")
                raise RuntimeError(
                    f"isolated server exited early (code {self._proc.returncode}):\n{_err[-3000:]}"
                )
            try:
                with urllib.request.urlopen(f"{self.base_url}{self._health}", timeout=3):
                    break
            except Exception:
                if time.monotonic() >= deadline:
                    # What the server said is read before stop_process removes the file: a
                    # server that hangs at boot says why in its log, as one that exits does.
                    _err = self.dump_stderr_debug()
                    self.stop_process()
                    raise RuntimeError(
                        f"isolated server did not become healthy in time:\n{_err[-3000:]}"
                    )
                time.sleep(1)
        # REQ-1105: the principal a loopback MCP call acts for is an account in the org, in the
        # control plane the server created at its start (tests/integration/mcp_pin).
        seat_principal(env["PLATFORM_DATABASE_URL"])
        if self._await_flight:
            self._await_port(self.flight_port, deadline, "Arrow Flight")
        if self._enable_bolt:
            self._await_port(self.bolt_port, deadline, "Bolt")
        if self._enable_pgwire:
            self._await_port(self.pgwire_port, deadline, "pgwire")
        if self._await_grpc:
            self._await_port(self.grpc_port, deadline, "gRPC")

    def _await_port(self, port: int, deadline: float, label: str) -> None:
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    return
            except OSError:
                if self._proc is not None and self._proc.poll() is not None:
                    raise RuntimeError(f"isolated server exited before {label} bind")
                time.sleep(1)
        self.stop_process()
        raise RuntimeError(f"isolated server {label} port never bound")

    def await_first_builds(self, *, role: str = "org_admin", timeout: float = 600.0) -> None:
        """Build every enabled materialized view never built, as a demo's setup refreshes one: it
        is read from its stored rows alone, so until then a read of it is refused (REQ-1922). One
        that fails is asked for again, as a view over another not built yet needs; one never built
        by the deadline raises, with what it last failed on."""
        deadline = time.monotonic() + timeout

        def ask(query: str, **variables: str) -> dict:
            request = urllib.request.Request(
                f"{self.base_url}/admin/graphql",
                data=json.dumps({"query": query, "variables": variables}).encode(),
                headers={"Content-Type": "application/json", "X-Provisa-Role": role},
            )
            left = max(1.0, deadline - time.monotonic())
            with urllib.request.urlopen(request, timeout=left) as resp:
                body = json.loads(resp.read())
            assert not body.get("errors"), body
            return body["data"]

        while True:
            views = ask("{ mvList { id enabled lastRefreshAt lastError } }")["mvList"]
            waiting = [v for v in views if v["enabled"] and v["lastRefreshAt"] is None]
            if not waiting:
                return
            if time.monotonic() >= deadline:
                failed = {v["id"]: v["lastError"] for v in waiting if v["lastError"]}
                raise RuntimeError(
                    f"no first build of {[v['id'] for v in waiting]}: {failed or 'timed out'}\n"
                    f"{self.dump_stderr_debug()[-20000:]}"
                )
            for view in waiting:
                ask(
                    "mutation ($id: String!) { refreshMv(mvId: $id) { success message } }",
                    id=view["id"],
                )
            time.sleep(1)

    def dump_stderr_debug(self) -> str:
        if self._stderr_file is None:
            return ""
        self._stderr_file.flush()
        from pathlib import Path

        return Path(self._stderr_file.name).read_text(errors="replace")

    def restart(self, *, timeout: float = 300.0) -> None:
        """Stop the server and start it again on the same control plane and data: a deployment's
        restart, or a sandbox tier waking from idle."""
        if self._proc is not None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=10)
            except Exception:
                self._proc.kill()
            self._proc = None
        _sf = getattr(self, "_stderr_file", None)
        if _sf is not None:
            _sf.close()
            _keep_log(Path(_sf.name), self.org_id)
            Path(_sf.name).unlink(missing_ok=True)
            self._stderr_file = None
        self.start(timeout=timeout)

    def stop_process(self) -> None:
        if self._proc is not None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=10)
            except Exception:
                self._proc.kill()
            self._proc = None
        if self._cfg_path is not None:
            shutil.rmtree(Path(self._cfg_path).parent)
            self._cfg_path = None
        if self._drops_plane and self.plane is not None:
            self.plane.close()
            self.plane = None
        _sf = getattr(self, "_stderr_file", None)
        if _sf is not None:
            _sf.close()
            _keep_log(Path(_sf.name), self.org_id)
            Path(_sf.name).unlink(missing_ok=True)
            self._stderr_file = None
