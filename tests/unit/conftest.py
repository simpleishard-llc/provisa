# Copyright (c) 2026 Kenneth Stott
# Canary: 5f5ea307-3022-45ba-ba17-362aaf04e7e3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Fixtures for tests/unit only (tests/conftest.py holds the suite-wide ones).

Unit tests run as work for the deployment's own org (REQ-1266).

The product binds an org at every entrypoint -- the boot, each request, each protocol session,
each background job -- and refuses a per-org read with none bound. A unit test calls below those
entrypoints, so it stands in for one: each test runs with the deployment org bound, as the boot
binds it.

That binding is the test harness's, not the product's, so it must never hide an entrypoint that
forgets to bind. A test marked ``@pytest.mark.unbound`` runs with nothing bound: the entrypoint
binders are proven under it (each binds by itself), and so are the refusals.
"""

from __future__ import annotations


# The request-deadline clock a test moves itself (tests/deadline_clock.py).
from tests.deadline_clock import deadline_clock  # noqa: F401

# No test leaves a request deadline live for the tests after it (tests/live_deadlines.py).
from tests.live_deadlines import _no_test_leaves_a_request_live  # noqa: F401

# A process holding more descriptors than select() can take (tests/many_descriptors.py).
from tests.many_descriptors import every_low_descriptor_taken  # noqa: F401

# The one way a test launches the process in a region (tests/region_launch.py).
from tests.region_launch import region_launch  # noqa: F401

# The one launch guard and the one process-mode guard, shared with the integration lane
# (tests/region_launch.py). The launch guard is imported first so it is torn down last.
from tests.region_launch import _no_test_leaves_the_launch_changed  # noqa: F401
from tests.region_launch import _no_test_leaves_the_process_mode_changed  # noqa: F401

# No test leaves uvicorn's loggers changed for the tests after it (tests/uvicorn_loggers.py).
from tests.uvicorn_loggers import _no_test_leaves_the_uvicorn_loggers_changed  # noqa: F401

# No test leaves a product module bound to its stand-in state (tests/stand_in_state.py).
from tests.stand_in_state import pytest_runtest_teardown  # noqa: F401


import sys  # noqa: E402
from contextlib import nullcontext  # noqa: E402

import pytest  # noqa: E402


@pytest.fixture(scope="session")
def embedded_postgres():
    """A Postgres of this session's own (tests/embedded_pg.py): the pgserver wheel's server on a
    leased 127.0.0.1 port. A unit test that needs Postgres uses this, never whatever answers on the
    machine's 5432 — other jobs start and stop that one, and a parallel worker shares it."""
    from tests.embedded_pg import start_local_postgres

    # wal_level logical: a PostgreSQL source's change feed is read from a logical replication
    # slot (REQ-929, test_pg_logical_change_feed.py); a cluster of its own per test would be one
    # more server per worker.
    pg = start_local_postgres(settings={"wal_level": "logical"})
    yield pg
    pg.stop()


@pytest.fixture(scope="session")
def embedded_postgres_fdw():
    """A Postgres of this session's own with the product's FDW set (postgres_fdw and the rest of
    the provisa-pg-ext bundle): the same server run from a private copy of pgserver's install with
    that bundle staged into it (tests/embedded_pg.py private_pginstall). No container: the copy
    is built once per machine from the installed wheels."""
    from tests.embedded_pg import start_local_postgres

    pg = start_local_postgres(fdws=True)
    yield pg
    pg.stop()


@pytest.fixture(scope="session")
def control_plane_template(embedded_postgres):
    """The worker's control-plane template database (tests/pg_control_plane.py), built once."""
    from tests.pg_control_plane import build_template

    return build_template(embedded_postgres)


@pytest.fixture
async def source_pools():
    """The source pools a test opens, appended by it: closed when it ends, so their sessions do not
    stay on the worker's PostgreSQL until its last test."""
    pools = []
    yield pools
    for pool in pools:
        await pool.close_all()


@pytest.fixture
def no_access_stamps(monkeypatch):
    """A test whose control plane is a stand-in has no access stamps for a wire sign-in to keep.
    What a connection does with them is held in test_wire_standing.py, on a control plane."""
    monkeypatch.setattr("provisa.auth.standing.begin", lambda _state: None)


@pytest.fixture
def no_other_workers(monkeypatch):
    """Setup on a stand-in control plane, which holds no announcement to other workers and no
    worker to wait for: that sign-in was announced is appended to what this yields. What the
    others do with it is held in test_setup_sign_in_every_worker.py, on a control plane."""
    from provisa.auth import sign_in_turned_on

    announced: list[object] = []

    async def _announce(state) -> None:
        announced.append(state)

    monkeypatch.setattr(sign_in_turned_on, "announce", _announce)
    monkeypatch.setattr(sign_in_turned_on, "KNOWN_WITHIN_S", 0.0)
    return announced


@pytest.fixture
def exact_decimals(monkeypatch):
    """The setting on (REQ-2171): each decimal of an answer is the string of its exact digits. Off,
    the default, it is the JSON number of them."""
    monkeypatch.setenv("PROVISA_EXACT_DECIMALS", "true")


@pytest.fixture
def control_plane(embedded_postgres, control_plane_template):
    """A control plane of this test's own (REQ-2014: PostgreSQL only): a database cloned from the
    worker's template -- the platform registry and org ``default`` laid out -- dropped afterwards.
    ``.platform`` and ``.org(org_id)`` are its handles, ``.url`` its SQLAlchemy URL."""
    from tests.pg_control_plane import clone

    plane = clone(embedded_postgres, control_plane_template)
    yield plane
    plane.close()


class StoodInPass:
    """What the stood-in build's after-answer pass does (``model_builds.after``): each phase is
    recorded in ``ran`` with the build stamp of the build it ran for, after the test's own step
    for that phase (``before[phase]``, an async callable: a gate to hold it, a failure to raise)."""

    def __init__(self) -> None:
        self.ran: list[tuple[str, int]] = []
        self.before: dict = {}

    def settle(self, timeout: float = 30.0) -> None:
        """Wait until no runtime's pass is running or pending."""
        from provisa.api import build_after_answer

        while True:
            with build_after_answer._guard:
                workers = list(build_after_answer._draining.values())
            if not workers:
                return
            for worker in workers:
                worker.result(timeout)


@pytest.fixture
def model_builds(monkeypatch, rebuild_recorder):
    """Every call for a schema build made during the test (``rebuild_recorder``), with the model
    build itself stood in for: it reads the stamps a build is loaded at, enters every phase in
    order, installs the stamps on the runtime and publishes its after-answer pass, as
    ``app._rebuild_schemas_impl`` does, and compiles nothing. The entry (``app._rebuild_schemas``:
    its turn, its cause, its record, the watcher's stamp check, the start of the pass) and the
    pass's runner (``build_after_answer``) are the real ones, so a test asserts how many builds
    a write caused, by whom and with which phases, and what ran after the answer -- by counting,
    never by seconds (REQ-1914). ``.after`` is the stood-in pass (:class:`StoodInPass`)."""
    import asyncio

    import provisa.api.app as app
    from provisa.api import build_after_answer, rebuild_trace
    from provisa.api.org_runtime import runtime_key
    from provisa.core import config_stamp
    from provisa.core.connection_loop import is_connection_loop
    from provisa.core.request_context import current_env, require_current_org

    stood_in = StoodInPass()
    monkeypatch.setattr(build_after_answer, "_latest", {})
    monkeypatch.setattr(build_after_answer, "_draining", {})

    def _step(phase: str, built_at: int):
        async def run() -> None:
            if phase in stood_in.before:
                await stood_in.before[phase]()
            stood_in.ran.append((phase, built_at))

        return run

    async def _build(raw_config=None, *, announce=True, converge=True):
        del raw_config, announce, converge
        if app.state.model_db is None:
            return
        build = rebuild_trace.this_build()
        runtime = app.state._active_runtime()
        stamps: dict[str, int] = {}
        for phase in rebuild_trace.PHASES:
            build.phase(phase)
            if phase == rebuild_trace.STAMP_READ:
                stamps = await app.read_build_stamps(app.state.model_db)
                build.stamps(
                    loaded={
                        config_stamp.MODEL: runtime.model_stamp,
                        config_stamp.BUILD: runtime.build_stamp,
                    },
                    read={k: stamps[k] for k in (config_stamp.MODEL, config_stamp.BUILD)},
                )
        runtime.publish_model()  # what is set from here on is the model in force's
        runtime.model_stamp = stamps[config_stamp.MODEL]
        runtime.build_stamp = stamps[config_stamp.BUILD]
        after = build_after_answer.Pass(
            record=rebuild_trace.AfterAnswer(
                runtime=runtime_key(require_current_org(), current_env.get()),
                org_id=build.org_id,
                env=build.env,
                cause=build.cause,
                stamps=build.read_stamps,
            ),
            steps={
                phase: _step(phase, stamps[config_stamp.BUILD])
                for phase in rebuild_trace.AFTER_PHASES
            },
        )
        build.after = after.record
        runs_it_here = not is_connection_loop(asyncio.get_running_loop())
        build_after_answer.publish(after, claimed=runs_it_here)
        if runs_it_here:
            await build_after_answer.run(after, before=rebuild_trace.WARM_UP)

    monkeypatch.setattr(app, "_rebuild_schemas_impl", _build)
    rebuild_recorder.after = stood_in
    yield rebuild_recorder
    stood_in.settle()


# The org a fresh AppState serves (AppState._org_id) -- used when the app module is not loaded.
_DEPLOYMENT_ORG = "default"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "unbound: run with no org bound -- for the entrypoints that bind one themselves and for "
        "the refusal of work bound to none (REQ-1266)",
    )
    config.addinivalue_line(
        "markers",
        "source_watch: watch the control plane for changed sources as a worker does "
        "(provisa.core.source_watch), not as the only one of its control plane",
    )
    config.addinivalue_line(
        "markers",
        "real_role_probe: record a role-probing event through security.role_probe.record itself, "
        "not the unit stand-in (REQ-2076)",
    )


@pytest.fixture(autouse=True)
def _no_otel_log_pipeline_outlives_its_test():
    """A test that builds an app without running its lifespan installs the app's OTLP log
    pipeline (setup_otel at create_app) and never reaches the lifespan's shutdown_otel: its root
    handler and exporter thread would ship every later test's log records over HTTP. It is shut
    down here, as the lifespan would."""
    yield
    otel = sys.modules.get("provisa.api.otel_setup")
    if otel is not None and otel._log_provider is not None:
        otel.shutdown_otel()


@pytest.fixture(autouse=True)
def _no_runner_freezes_the_test_process(monkeypatch: pytest.MonkeyPatch):
    """A replica runner's first idle pass freezes the heap once per process (REQ-1911). In a test
    worker that would change process-wide GC state for every later test, so the freeze counts as
    done here; the test of the freeze itself clears the flag and records the call instead."""
    from provisa.federation import replica_runner

    monkeypatch.setattr(replica_runner, "_boot_builds_frozen", True)


@pytest.fixture(autouse=True)
def _no_unit_test_dials_a_pgwire_server(monkeypatch: pytest.MonkeyPatch):
    """A replica prepares its server's catalog by connecting to the server's port. A unit test's
    stand-in server listens nowhere, and its port (the default 5433) may be held by a real
    adapter on this machine -- a test once sent its catalog query to one. So the real
    preparation is refused in this lane: a test that reaches it gives its replica a
    ``prepare_catalog``. The real function stays reachable as ``_prepare_catalog.real`` for the
    tests of the function itself."""
    replica = sys.modules.get("provisa.federation.pgwire_replica")
    if replica is None:
        import provisa.federation.pgwire_replica as replica

    real = getattr(replica._prepare_catalog, "real", replica._prepare_catalog)

    def _refused(ports, password):
        raise AssertionError(
            f"a unit test let a replica dial a real pgwire port ({ports}): give the "
            "ConnectorReplica a prepare_catalog"
        )

    _refused.real = real  # type: ignore[attr-defined]
    monkeypatch.setattr(replica, "_prepare_catalog", _refused)
    yield


@pytest.fixture(autouse=True)
def _deployment_org_bound(request: pytest.FixtureRequest, monkeypatch):
    # ``monkeypatch`` is set up before this fixture and so torn down after it: what it replaced is
    # put back below while the org is still bound.
    if request.node.get_closest_marker("unbound") is not None:
        yield
        return
    from provisa.core.request_context import reset_current_org, set_current_org

    app = sys.modules.get("provisa.api.app")
    org_id = app.state.org_id if app is not None else _DEPLOYMENT_ORG
    token = set_current_org(org_id)
    # REQ-1992: the deployment org's folder, as its runtime's build makes it ready on a node.
    from provisa.core import org_files

    org_files.folder(org_id).mkdir(parents=True, exist_ok=True)
    yield
    # A routed AppState attribute monkeypatch replaced is put back while the org is bound; the
    # org is unbound however that goes, so no later test runs in it.
    try:
        monkeypatch.undo()
    finally:
        reset_current_org(token)


@pytest.fixture(autouse=True)
def _no_test_reads_the_config_another_test_held():
    """The API layer holds the platform config it last read until the file is loaded or written
    (provisa.api.app ``_read_platform_config``): a process has one PROVISA_CONFIG. A test points
    it at a file of its own, and putting the variable back is neither, so the next test built its
    engine from that file. Each test starts with nothing held, and reads the config it runs on."""
    app = sys.modules.get("provisa.api.app")
    if app is not None:
        app._platform_config_held = None


@pytest.fixture(autouse=True)
def _a_deployment_of_one_organization_unless_said():
    """The API layer says at import whether the deployment holds many organizations
    (provisa.api.app), and what a held organization's member may save asks it (REQ-1557:
    provisa.core.env_reference_guard). A unit test that never imports the API layer is a
    single-organization install, said here; a test of a server of many organizations says so
    itself. What the API layer says, when a test imports it meanwhile, is left as it said it."""
    from provisa.core import secrets_providers

    if secrets_providers._many_organisations is not None:
        yield
        return

    def _one_organization() -> bool:
        return False

    secrets_providers._many_organisations = _one_organization
    yield
    if secrets_providers._many_organisations is _one_organization:
        secrets_providers._many_organisations = None


@pytest.fixture(autouse=True)
def _redactor_forgets_what_a_test_resolved():
    """A secret, an environment value given a credential field (REQ-1557) or a credential the
    server obtained (REQ-2087) is matched by central redaction from its first use. A test's are forgotten
    when it ends, so the value one test resolved is not redacted from another's text."""
    from provisa.security import redaction

    before = redaction._state
    yield
    redaction._state = before


#: What a schema build says each entity table was copied from (provisa.api._entity_tables), and what
#: a runtime no build has served holds of each.
_NO_ENTITY_INPUTS: dict = {
    "entity_link_inputs": [],
    "entity_value_inputs": {},
    "entity_held_inputs": [],
    "entity_held_whole": frozenset(),
}


@pytest.fixture(autouse=True)
def _a_worker_forgets_what_a_test_gave_its_runtimes():
    """REQ-1914: a source's version on this worker only rises, as its control plane's does. Each
    test has a control plane of its own and they share the process's runtimes, so a source saved
    in one test would stay ahead of the model of every later one. A test's are forgotten when it
    ends.

    So are the entity tables' inputs (REQ-203, REQ-2281) a test's build or the test itself set:
    they name tables by the ids of that test's control plane, and a later test's table of the same
    id would be governed as an entity's."""

    def _runtimes() -> list:
        app = sys.modules.get("provisa.api.app")
        return [] if app is None else list(app.state.org_registry._runtimes.values())

    before = {id(rt): (rt.source_versions_now, rt.sources_watch) for rt in _runtimes()}
    inputs = {id(rt): {name: getattr(rt, name) for name in _NO_ENTITY_INPUTS} for rt in _runtimes()}
    yield
    for rt in _runtimes():
        rt.source_versions_now, rt.sources_watch = before.get(id(rt), ({}, None))
        for name, none in _NO_ENTITY_INPUTS.items():
            held = inputs[id(rt)][name] if id(rt) in inputs else type(none)()
            if getattr(rt, name) != held:
                setattr(rt, name, held)


@pytest.fixture(autouse=True)
def _the_one_worker_of_its_control_plane(request):
    """REQ-1914: a worker watches its control plane for the sources another one moves, on a thread
    of its own (``core.source_watch``). A unit test's control plane has one worker, or is no
    database: here every change is known as this worker makes it.
    ``@pytest.mark.source_watch`` watches for real."""
    if request.node.get_closest_marker("source_watch") is not None:
        from provisa.core import source_watch

        yield
        source_watch.stop()
        source_watch.reopen()
        return

    class _Alone:
        def __init__(self) -> None:
            self.readers: list = []

        def of(self, reader, _db) -> "_Alone":
            if not any(r is reader for r in self.readers):
                self.readers.append(reader)
            return self

        def raise_versions(self, versions) -> None:
            for reader in self.readers:
                reader.raise_source_versions(versions)

        def in_force(self) -> bool:
            return True

        def retire(self, _reader) -> None:
            return None

        async def until_known(self, _version) -> None:
            return None

        async def stored_versions(self, _known) -> dict:
            return {}

        def one_at_a_time(self, _name):
            return nullcontext()

    patcher = pytest.MonkeyPatch()
    patcher.setattr("provisa.core.source_watch.watch", _Alone().of)
    yield
    patcher.undo()


@pytest.fixture(autouse=True)
def _domain_policy_forgets_what_a_test_configured():
    """A config load or a runtime build sets the naming policy of the org it runs in
    (``domain_policy.configure``), and every unit test runs in the deployment org
    (``_deployment_org_bound``). A test that loaded a configuration with ``naming.use_domains:
    false`` left that org single-domain, and a later test in the same worker registering domain
    ``sales`` was refused. Each test's policies are put back when it ends."""
    from provisa.core import domain_policy

    before = dict(domain_policy._policies)
    yield
    domain_policy._policies.clear()
    domain_policy._policies.update(before)


@pytest.fixture(autouse=True)
def _role_probe_events(request):
    """REQ-2076: a role named that the caller does not hold is recorded through the admin plane
    (security.role_probe.record), which a unit test's state does not have. Here the events are
    collected instead, for a test to read; tests/unit/test_role_probe.py tests the recording
    itself (``@pytest.mark.real_role_probe``)."""
    events: list = []
    # Its own patcher: a test that undoes its ``monkeypatch`` (a wire fixture wanting the real
    # streams) must not bring the admin-plane recording back with it.
    patcher = pytest.MonkeyPatch()
    if request.node.get_closest_marker("real_role_probe") is None:
        from provisa.security import role_probe

        async def _collect(probe):
            events.append(probe)
            return role_probe.suspension(probe)

        patcher.setattr(role_probe, "record", _collect)
    yield events
    patcher.undo()
