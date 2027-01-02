# Copyright (c) 2026 Kenneth Stott
# Canary: 0ad5be25-f565-4450-bed8-051e1d0608b8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Who the approval hook is asked as, where rows are read outside the request that asked for them
(REQ-203): the person a live query, a kept mutation or a background task is for, else a system
reader by name. A read that names nobody is refused and never asked for."""

# Requirements: REQ-203, REQ-286, REQ-1942

from __future__ import annotations

import ast
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest

import provisa
from provisa.audit.context import audit_identity_scope, current_audit_identity
from provisa.auth.approval_hook import ApprovalResponse
from provisa.core.request_context import reset_current_org, set_current_org
from provisa.entitlements.runtime import EntitlementRequest, bound_request_scope
from provisa.executor.result import QueryResult
from tests.unit.live_engine_doubles import ORG, make_engine, make_pool_with_conn, spec
from tests.unit.test_approval_hook_holds import _PATHS, _install, two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_write_admission import grants_over

_READ = "SELECT id FROM sales.orders"
_EVERY_ROW = [(1, "east", "a"), (2, "west", "b"), (3, "east", "c")]


class _PerUser:
    """A policy that names users: alice's rows are the east's, bob's the west's, anyone else's
    every row. ``denied`` are refused."""

    def __init__(self) -> None:
        self.asked: list = []
        self.denied: set[str] = set()

    async def evaluate(self, request):
        self.asked.append(request)
        of = {"alice@x": "region = 'east'", "bob@x": "region = 'west'"}
        return ApprovalResponse(request.user not in self.denied, "said so", of.get(request.user))

    @property
    def users(self) -> set[str]:
        return {request.user for request in self.asked}


@pytest.fixture
def orders(two, monkeypatch):  # noqa: F811
    """``sales.orders`` holding three rows, which a governed statement is answered from."""
    db = duckdb.connect()
    db.execute("CREATE SCHEMA sales")
    db.execute("CREATE TABLE sales.orders (id INTEGER, region VARCHAR, note VARCHAR)")
    db.executemany("INSERT INTO sales.orders VALUES (?, ?, ?)", _EVERY_ROW)

    async def _run(plan, state=None):
        if plan.kept is not None:
            from provisa.pgwire.kept_mutations import keep

            return await keep(plan.kept, two.state)
        answer = db.cursor().execute(plan.sql)
        return QueryResult(rows=answer.fetchall(), column_names=[c[0] for c in answer.description])

    monkeypatch.setattr(two.mod, "_execute_plan", _run)
    two.hook = _install(two.state, _PerUser())
    token = set_current_org(ORG)
    yield two
    reset_current_org(token)


async def _ids(sql: str = _READ, role: str = "analyst", **how) -> list[int]:
    from provisa.pgwire import _pipeline

    plan = await _pipeline._govern_and_route(sql, role, **how)
    return sorted(row[0] for row in (await _pipeline._execute_plan(plan)).rows)


# --- a live query ---------------------------------------------------------------------------------


@pytest.fixture
def live(orders, monkeypatch):
    """A live engine on the server's own kind of scheduler, polling ``sales.orders`` each second."""
    from provisa.live import engine as engine_module
    from provisa.live import governed, watermark
    from provisa.scheduler.jobs import new_scheduler

    marks: dict = {}

    async def _get(_conn, query_id, output):
        return marks.get((query_id, output))

    async def _set(_conn, query_id, output, value):
        marks[(query_id, output)] = value

    monkeypatch.setattr(watermark, "get_watermark", _get)
    monkeypatch.setattr(watermark, "set_watermark", _set)
    monkeypatch.setattr(governed, "table_meta", lambda _tid: SimpleNamespace())
    monkeypatch.setattr(governed, "table_ref", lambda _meta: '"sales"."orders"')
    monkeypatch.setattr("provisa.entitlements.runtime.request_mask", lambda *_a: None)

    @asynccontextmanager
    async def started(mode: str, **how):
        scheduler = new_scheduler()
        scheduler.start()
        engine = make_engine(make_pool_with_conn(SimpleNamespace()), scheduler, started=True)
        try:
            engine.reconcile([spec(watermark_column="id", poll_interval=1, mode=mode, **how)])
            yield engine
        finally:
            await engine.stop()
            scheduler.shutdown(wait=False)

    return SimpleNamespace(started=started, module=engine_module, hook=orders.hook)


async def _subscribed(engine, user: str):
    """``user``'s subscription, opened inside their request as the SSE route opens it."""
    from provisa.live.governed import subscriber_key

    person = EntitlementRequest(user, SimpleNamespace(), "h")
    with audit_identity_scope(user, "http"), bound_request_scope(person):
        key = subscriber_key("analyst")
        return key, await engine.subscribe("q1", key)


async def _next_ids(queue) -> list[int]:
    return sorted(row["id"] for row in await asyncio.wait_for(queue.get(), 15))


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["append", "replace"])
async def test_a_live_querys_polls_ask_as_its_subscriber(live, mode):
    async with live.started(mode) as engine:
        _key, alices = await _subscribed(engine, "alice@x")
        _key, bobs = await _subscribed(engine, "bob@x")
        assert await _next_ids(alices) == [1, 3]
        assert await _next_ids(bobs) == [2]
    assert live.hook.users == {"alice@x", "bob@x"}
    assert len(live.hook.asked) >= 4, "the polls were not asked for"


@pytest.mark.asyncio
async def test_a_person_denied_after_subscribing_is_sent_nothing_more(live):
    async with live.started("replace") as engine:
        key, queue = await _subscribed(engine, "alice@x")
        live.hook.denied = {"alice@x"}
        asked = len(live.hook.asked)
        for _ in range(100):
            if len(live.hook.asked) > asked:
                break
            await asyncio.sleep(0.05)
        await engine._poll("q1", f"sse:{key.digest}")
        assert queue.empty()
    assert live.hook.users == {"alice@x"}


@pytest.mark.asyncio
async def test_a_key_that_holds_a_person_asks_as_that_person(live):
    from provisa.live.governed import GovernanceKey, governed_rows

    person = EntitlementRequest("alice@x", SimpleNamespace(), "h")
    rows = await governed_rows(_READ, GovernanceKey(ORG, "analyst", (), person))
    assert sorted(r["id"] for r in rows) == [1, 3]
    assert live.hook.users == {"alice@x"}


@pytest.mark.asyncio
async def test_where_no_sign_in_is_configured_the_polls_ask_as_the_subscription_did(live):
    from provisa.live.governed import subscriber_key

    async with live.started("replace") as engine:
        with audit_identity_scope("anonymous", "http"):
            queue = await engine.subscribe("q1", subscriber_key("analyst"))
        assert await _next_ids(queue) == [1, 2, 3]
    assert live.hook.users == {"anonymous"}


@pytest.mark.asyncio
async def test_a_live_querys_configured_output_asks_as_the_system(live, monkeypatch):
    sent: asyncio.Queue = asyncio.Queue()

    class _Sink:
        def __init__(self, **_how) -> None: ...

        async def send(self, rows) -> None:
            sent.put_nowait(rows)

        async def close(self) -> None: ...

    monkeypatch.setattr(live.module, "KafkaSinkOutput", _Sink)
    output = {"bootstrap_servers": "b:9092", "topic": "t", "role": "analyst"}
    with audit_identity_scope("alice@x", "http"):  # whoever's request saved the model
        async with live.started("replace", kafka_outputs=(output,)):
            assert await _next_ids(sent) == [1, 2, 3]
    assert live.hook.users == {"system:live-output"}


# --- a mutation a Reversible environment keeps -----------------------------------------------------


@pytest.fixture
def reversible(orders, monkeypatch):
    """``orders`` in a Reversible environment; ``kept`` is what its change log was given."""
    import provisa.api.app as app
    from provisa.core import env_changes, environments, request_context

    table = orders.state.tables[0]
    table["columns"][0]["is_primary_key"] = True
    table["write_grants"] = list(grants_over("analyst", ["id", "region", "note"]).values())
    table.update(write_ops=["insert", "update", "delete"], write_returns_rows=True)
    table["write_refused_forms"] = []
    role = orders.state.roles["analyst"]
    role["capabilities"] = [*(role.get("capabilities") or []), "write"]
    runtime = SimpleNamespace(mutation_handling="reversible", kept={1})
    orders.state._active_runtime = lambda: runtime
    orders.state.pg_source_enums = {}
    orders.kept = []

    async def _keep(_conn, _schema, _table_id, _types, op, rows, *, by):
        orders.kept.append((op, rows))
        return len(rows)

    async def _rebuilt() -> None:
        return None

    @asynccontextmanager
    async def _acquire():
        yield object()

    orders.state.tenant_db = SimpleNamespace(
        acquire=_acquire, capabilities=SimpleNamespace(dialect="postgresql")
    )
    monkeypatch.setattr(env_changes, "keep", _keep)
    monkeypatch.setattr(app, "_rebuild_schemas", _rebuilt)
    monkeypatch.setattr(environments, "org_schema", lambda _org, _env: "org_env")
    monkeypatch.setattr(request_context, "active_env", lambda: "dev")
    return orders


_KEPT = {
    "UPDATE sales.orders SET note = 'x' WHERE id > 0": (
        "upsert",
        [{"id": 1, "region": "east", "note": "x"}, {"id": 3, "region": "east", "note": "x"}],
    ),
    "DELETE FROM sales.orders WHERE id > 0": ("delete", [{"id": 1}, {"id": 3}]),
}


@pytest.mark.parametrize("sql", list(_KEPT))
def test_a_mutation_kept_over_pgwire_is_asked_for_once_as_its_person(reversible, monkeypatch, sql):
    from provisa.core.connection_loop import connection_loop
    from provisa.pgwire.server import ProvisaSession

    monkeypatch.setattr(ProvisaSession, "_finalize_audit", lambda *_a, **_k: None)
    with connection_loop():
        session = ProvisaSession()
        session.role_id, session.user_id, session.org_id = "analyst", "alice@x", ORG
        session.env = "prod"
        session.execute_sql(sql)
    assert reversible.kept == [_KEPT[sql]]
    assert [(a.user, a.operation) for a in reversible.hook.asked] == [("alice@x", "mutation")]


@pytest.mark.asyncio
@pytest.mark.parametrize("sql", list(_KEPT))
async def test_a_kept_mutation_is_asked_for_once_over_http(reversible, sql):
    with audit_identity_scope("alice@x", "http"):
        plan = await reversible.mod._govern_and_route(sql, "analyst")
        await reversible.mod._execute_plan(plan)
    assert reversible.kept == [_KEPT[sql]]
    assert [(a.user, a.operation) for a in reversible.hook.asked] == [("alice@x", "mutation")]


@pytest.mark.asyncio
async def test_a_kept_mutation_the_hook_denies_reads_and_keeps_nothing(reversible):
    reversible.hook.denied = {"alice@x"}
    with audit_identity_scope("alice@x", "pgwire"):
        with pytest.raises(reversible.mod.ApprovalDenied):
            await reversible.mod._govern_and_route(next(iter(_KEPT)), "analyst")
    assert reversible.kept == []


# --- pgwire: what runs after a statement is planned ------------------------------------------------


def test_everything_a_pgwire_statement_runs_is_its_sessions_person(orders):
    from provisa.core.connection_loop import connection_loop
    from provisa.pgwire.server import ProvisaSession, _run_with_org

    with connection_loop() as cl:
        session = ProvisaSession()
        session.role_id, session.user_id, session.org_id = "analyst", "alice@x", ORG
        session.env = "prod"
        read = session._with_org(lambda: cl.run(_run_with_org(session, _ids())))
    assert read == [1, 3]
    assert orders.hook.users == {"alice@x"}


# --- a read for nobody is a named system reader's -------------------------------------------------


async def _view_rows(_p, monkeypatch, read):
    from provisa.mv import governed_build

    async def _planned(_state, mv, **_how):
        return await _p.mod._govern_and_route(_READ, "analyst", building=mv.id)

    monkeypatch.setattr(governed_build, "_governed_plan", _planned)
    monkeypatch.setattr(governed_build, "require_built_here", lambda _mv: None)
    read.extend(r["id"] for r in await governed_build.view_build_rows(_VIEW, None))


async def _view_statement(_p, monkeypatch, read):
    from provisa.mv import governed_build

    monkeypatch.setattr(governed_build, "require_built_here", lambda _mv: None)
    monkeypatch.setattr(governed_build, "_governed_plan", _reads_then_stops(read))
    with pytest.raises(_Stop):
        await governed_build.view_build_sql(_VIEW, None)


async def _view_shape(_p, monkeypatch, read):
    from provisa.mv import governed_build

    monkeypatch.setattr(governed_build, "_governed_plan", _reads_then_stops(read))
    with pytest.raises(_Stop):
        await governed_build.view_shape_sql(_VIEW, None)


async def _view_change(_p, monkeypatch, read):
    from provisa.codesource import commands
    from provisa.core import region_admin
    from provisa.executor import function_dispatch
    from provisa.mv.change_refresh import call_change

    cursor = SimpleNamespace(name="since", shape=None)
    export = SimpleNamespace(name="changed", parameters=[cursor])
    kept = SimpleNamespace(manifest=None, export=export, command={}, tables=[])
    monkeypatch.setattr(commands, "contract", lambda *_a: ([], []))
    monkeypatch.setattr(region_admin, "session_vars", lambda _state: {})
    monkeypatch.setattr(function_dispatch, "dispatch_function", _reads_then_stops(read))
    with pytest.raises(_Stop):
        await call_change(_p.state, kept, None)


async def _profiler(_p, monkeypatch, read):
    from provisa.profiler import source

    monkeypatch.setattr(source, "run_source", _reads_then_stops(read))
    with pytest.raises(_Stop):
        await source._scheduled_run("p", ORG)


async def _fake_checks(_p, monkeypatch, read):
    from provisa.fakes import adequacy

    monkeypatch.setattr(adequacy, "run_org", _reads_then_stops(read))
    with pytest.raises(_Stop):
        await adequacy.scheduled_run(ORG)


async def _measurement(_p, monkeypatch, read):
    from provisa.fakes import checks, kinds, measured
    from provisa.security.masking import MaskingRule, MaskType

    rule = MaskingRule(mask_type=MaskType.fake, fake={})
    _p.state.masking_rules = {(1, "analyst"): {"id": (rule, "integer")}}
    _p.state.org_id = ORG
    monkeypatch.setattr(kinds, "parse", lambda _fake: None)
    monkeypatch.setattr(checks, "family", lambda _dtype: "number")
    monkeypatch.setattr(measured, "needs", lambda _kind: True)
    monkeypatch.setattr(measured, "_measure_wanted", _reads_then_stops(read))
    with pytest.raises(_Stop):
        await measured.measure_model(_p.state)


async def _reconcile(_p, monkeypatch, read):
    from provisa.api.metadata_export import publishing

    monkeypatch.setattr(publishing, "publish_snapshot", _reads_then_stops(read))
    with pytest.raises(_Stop):
        await publishing.reconcile_entry(ORG, "atlas")


async def _drain(_p, monkeypatch, read):
    from provisa.api.metadata_export import publishing

    _p.state.tenant_db = make_pool_with_conn(SimpleNamespace())
    monkeypatch.setattr(publishing, "drain", _reads_then_stops(read))
    with pytest.raises(_Stop):
        await publishing.drain_org(ORG)


async def _demo(_p, monkeypatch, read):
    from provisa.api import demo_synthetic

    monkeypatch.setattr(demo_synthetic, "_profile_prod", _reads_then_stops(read))
    with pytest.raises(_Stop):
        await demo_synthetic.prepare(ORG, Path("/none"), ["test"], exporting=False, created=[])


class _Stop(Exception):
    """The read the entry point makes was made; nothing after it is this test's."""


def _reads_then_stops(read: list):
    async def work(*_args, **_named):
        assert current_audit_identity() is None, "the system's own work is audited as a person's"
        read.extend(await _ids())
        raise _Stop

    return work


_VIEW = SimpleNamespace(id="view-v", region=None)

_SYSTEM_READERS = {
    "a view's rows": (_view_rows, "system:view-refresh"),
    "a view's build statement": (_view_statement, "system:view-refresh"),
    "a view's shape": (_view_shape, "system:view-refresh"),
    "a view's changes": (_view_change, "system:view-refresh"),
    "a Data Profiler's schedule": (_profiler, "system:profiler"),
    "the scheduled checks of fakes": (_fake_checks, "system:fake-checks"),
    "a model build's measurement": (_measurement, "system:model-build"),
    "a scheduled publish to a catalog": (_reconcile, "system:metadata-export"),
    "a publish of what changed": (_drain, "system:metadata-export"),
    "a demo template's data": (_demo, "system:demo-data"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("started_by", ["nobody", "alice@x"])
@pytest.mark.parametrize("work", list(_SYSTEM_READERS))
async def test_the_systems_own_reads_are_asked_for_by_name(orders, monkeypatch, work, started_by):
    """Whoever's request set the work off: its rows are not that person's alone."""
    run, name = _SYSTEM_READERS[work]
    read: list[int] = []
    if started_by == "nobody":
        await run(orders, monkeypatch, read)
    else:
        with audit_identity_scope(started_by, "http"):
            await run(orders, monkeypatch, read)
            assert current_audit_identity().user_id == started_by
    assert sorted(read) == [1, 2, 3]
    assert orders.hook.users == {name}


# --- the services a code source's call asks ---------------------------------------------------------


@pytest.mark.parametrize(
    "held, grant_role, preflight, asked",
    [
        ("alice@x", None, False, "alice@x"),
        ("system:view-refresh", None, False, "system:view-refresh"),
        ("alice@x", "analyst", False, "system:build-check"),
        ("alice@x", None, True, "system:build-check"),
    ],
)
def test_a_dq_read_is_the_calls_persons(orders, monkeypatch, held, grant_role, preflight, asked):
    from provisa.audit.context import AuditIdentity, SystemReader, reader_scope
    from provisa.codesource import services, worker
    from provisa.dq import service

    read: list[int] = []

    async def _answer(_grant, role, _method, _sub, _span) -> bytes:
        read.extend(await _ids(role=role))
        return b"{}"

    monkeypatch.setattr(service, "answer", _answer)
    grant = services.ServiceGrant(org_id=ORG, source_id="code", role=grant_role)
    token = services.issue(grant)
    calling = SimpleNamespace(_services_token=token)
    reader = SystemReader(held) if held.startswith("system:") else AuditIdentity(held, "http")
    acting = worker.current_acting_role.set("analyst")
    try:
        with reader_scope(reader):
            worker.Worker._call_frame(calling, 1, "e", "query", (), (), None)
    finally:
        worker.current_acting_role.reset(acting)
    if preflight:
        worker._preflights[(token, 1)] = ("view-v", ())
    status, _kind, _body = services.answer(
        "GET", f"/{token}/dq/dataset/orders", headers={services.CALL_HEADER: "1"}
    )
    assert status == 200
    assert orders.hook.users == {asked}
    assert read == ([1, 3] if asked == "alice@x" else [1, 2, 3])


# --- work a request leaves running ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_background_work_a_request_starts_asks_as_its_person(orders):
    from provisa.core.connection_loop import spawn_background

    got: list[int] = []

    async def left_running() -> None:
        got.extend(await _ids())

    with audit_identity_scope("alice@x", "http"):
        started = spawn_background(left_running(), name="left-running")
    await asyncio.wrap_future(started)
    assert got == [1, 3]
    assert orders.hook.users == {"alice@x"}


@pytest.mark.asyncio
async def test_a_streamed_answer_asks_as_its_person(orders):
    """Each item is read on a task of its own, as a server pulls a streamed body."""

    async def body():
        for _ in range(2):
            yield await _ids()

    with audit_identity_scope("alice@x", "http"):
        stream = body()
        got = [await asyncio.create_task(anext(stream)) for _ in range(2)]
    assert got == [[1, 3], [1, 3]]
    assert orders.hook.users == {"alice@x"}


# --- a path nobody listed -------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("user", [None, "", "  "])
@pytest.mark.parametrize("path", list(_PATHS))
async def test_a_read_that_names_nobody_is_refused_not_asked_for(orders, path, user):
    from provisa.audit.context import ReaderNotNamed

    with pytest.raises(ReaderNotNamed):
        if user is None:
            await _PATHS[path](orders, _READ)
        else:
            with audit_identity_scope(user, "http"):
                await _PATHS[path](orders, _READ)
    assert orders.hook.asked == []


@pytest.mark.asyncio
async def test_a_command_that_names_nobody_is_refused_not_asked_for(orders):
    from provisa.api.data.action_exec import _require_approval
    from provisa.audit.context import ReaderNotNamed

    role = {"id": "analyst", "capabilities": [], "domain_access": ["*"]}
    with pytest.raises(ReaderNotNamed):
        await _require_approval({"name": "ship"}, {}, orders.state, "analyst", role)
    assert orders.hook.asked == []


@pytest.mark.asyncio
async def test_where_no_hook_is_set_nobody_need_be_named(orders):
    _install(orders.state, None)
    assert await _ids() == [1, 2, 3]


def _calls(name: str) -> dict[str, list[ast.Call]]:
    """Each call of ``name`` in the package, by the file it is in."""
    package = Path(provisa.__file__).parent
    found: dict[str, list[ast.Call]] = {}
    for path in sorted(package.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call):
                said = getattr(node.func, "id", None) or getattr(node.func, "attr", "")
                if said == name:
                    found.setdefault(path.relative_to(package).as_posix(), []).append(node)
    return found


def test_the_hook_is_asked_as_who_is_bound_and_no_one_else():
    asked = _calls("ApprovalRequest")
    wire = asked.pop("auth/approval_hook.py")  # the gRPC form of a request already made
    assert [ast.unparse(c.func) for c in wire] == ["approval_pb2.ApprovalRequest"]
    assert set(asked) == {"api/data/action_exec.py", "pgwire/_pipeline.py"}
    for call in (c for calls in asked.values() for c in calls):
        (user,) = [k.value for k in call.keywords if k.arg == "user"]
        assert ast.unparse(user) == "asking_user()"


def test_only_a_kept_mutations_read_is_not_asked_for_again():
    def said(name: str) -> dict[str, list[str]]:
        """What each file's calls of ``name`` give as ``approved``."""
        given = {
            path: [ast.unparse(k.value) for c in calls for k in c.keywords if k.arg == "approved"]
            for path, calls in _calls(name).items()
        }
        return {path: values for path, values in given.items() if values}

    # A statement Provisa wrote goes by one function, which hands on what its caller says.
    assert said("_govern_and_route") == {"pgwire/own_statement.py": ["approved"]}
    assert said("govern_own_statement") == {"pgwire/kept_mutations.py": ["True"]}
