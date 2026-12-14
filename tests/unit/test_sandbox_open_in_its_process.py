# Copyright (c) 2026 Kenneth Stott
# Canary: 2af983a7-d8cc-4ead-8b9c-37509d7d539b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A sandbox is opened across its template's process and its own (REQ-2006, amended 2026-11-30).

Under process-per-sandbox the open reaches the demo's template process (the UI server routes it
there). That process asks the supervisor for the sandbox's own process and, while it starts, writes
the sandbox's DuckDB file from the template's data and closes it; only then does the sandbox's own
process build the sandbox's runtime and finish the open; the visitor's token comes back through the template's process. A DuckDB file is
never open in two processes at the same time.

Both processes are this one here: what each "is" is its ``PROVISA_SANDBOX_ORG``, switched to the
sandbox's while the sandbox's process serves a call (through the real internal routes, over ASGI).
Whether the file is closed is asked of another, real, process: DuckDB refuses a second process a
file one has open."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from provisa.api import (
    demo_replicas,
    demo_sandbox,
    demo_sandbox_router,
    demo_warmup,
    sandbox_process,
)
from provisa.api.demo_templates import PublishedDemo
from provisa.api.errors import ApiError
from provisa.api.sandbox_tier import own_org, template_org_id
from provisa.core.sandbox_pg_budget import CHILD_POOL_FLOOR, child_connections
from provisa.federation.materialize_broker import copy_schema
from provisa.sandbox_supervisor import OPEN_KEY_ENV, Supervisor

DEMO_NAME = "worldcup"
TEMPLATE = template_org_id(DEMO_NAME)
SANDBOX = "sbx0123456789ab"
PORT = 8123
#: How the template's process and the sandbox's came up, as the supervisor says it.
TEMPLATE_START = {"waited_s": 1.5, "start_s": 41.0, "ready_at": 1_790_000_000.0}
SANDBOX_START = {"waited_s": 0.0, "start_s": 38.0, "ready_at": 1_790_000_050.0}
KEY = "the-supervisors-key"


def _closed_in_every_process(path: Path) -> bool:
    """Whether another process can open ``path``: DuckDB refuses it while any process has it open."""
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            "import duckdb, sys; duckdb.connect(sys.argv[1]).close()",
            str(path),
        ],
        capture_output=True,
    )
    return done.returncode == 0


class _Request:
    """The visitor's request, still connected."""

    def __init__(self) -> None:
        self.app = object()
        self.headers: dict[str, str] = {}

    async def body(self) -> bytes:
        return b""

    async def receive(self) -> dict:
        await asyncio.sleep(3600)
        raise AssertionError("the wait for a disconnect is bounded")


class _Conn:
    def advisory_lock(self, key: int) -> "_Conn":
        return self

    async def __aenter__(self) -> "_Conn":
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    async def execute_core(self, statement: Any) -> Any:
        class _Rows:
            def scalar_one(self) -> int:
                return 0  # no sandbox open: a place is free

        return _Rows()


class _Pool:
    def acquire(self) -> _Conn:
        return _Conn()


def _child_app() -> FastAPI:
    """A sandbox process's API, as far as its internal routes and its refusals' shape."""
    app = FastAPI()
    app.include_router(sandbox_process.router)

    @app.exception_handler(ApiError)
    async def _refused(_request: Any, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            {"detail": exc.detail, "code": exc.code, "params": exc.params},
            status_code=exc.status_code,
        )

    return app


@pytest.fixture
def tier(monkeypatch, tmp_path):
    """The template's process of a supervised sandbox tier, and what each step of an open did, in
    which process, in order."""
    monkeypatch.setenv("PROVISA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PROVISA_SANDBOX_TIER", "true")
    monkeypatch.setenv("PROVISA_SANDBOX_SUPERVISOR_URL", "http://supervisor.test:9300")
    monkeypatch.setenv("PROVISA_SANDBOX_ORG", TEMPLATE)
    monkeypatch.setenv(OPEN_KEY_ENV, KEY)
    # Each process keeps its trace records in a folder of its own (sandbox_supervisor).
    telemetry = tmp_path / "telemetry"
    monkeypatch.setenv("PROVISA_TELEMETRY_DIR", str(telemetry / TEMPLATE))

    stores = tmp_path / "stores"
    stores.mkdir()
    template_file, sandbox_file = stores / "template.duckdb", stores / "sandbox.duckdb"
    with duckdb.connect(str(template_file)) as con:
        con.execute("CREATE SCHEMA replicas")
        con.execute("CREATE TABLE replicas.matches AS SELECT 1 AS id, 'BRA' AS home")

    events: list[tuple[str, str | None]] = []
    seen: dict[str, Any] = {"fail_finish": False, "fail_prepare": False, "ahead": None}
    asked = threading.Event()
    demo = PublishedDemo(name=DEMO_NAME, title="World Cup", directory=tmp_path / "demo" / "v1")

    async def _ready_demo(name, org_id):
        return demo

    async def _prepare(demo_, org_id, person, *, environments_rows):
        # The template's data, into the sandbox's file: every write of the real open is a
        # copy_schema, which closes the files it opened.
        seen["environments_rows"] = environments_rows
        # The sandbox's own process starts beside this copy, never after it.
        assert await asyncio.to_thread(asked.wait, 10), "its process was not asked for meanwhile"
        if seen["fail_prepare"]:
            raise RuntimeError("its file could not be written")
        await asyncio.to_thread(
            copy_schema, str(template_file), "replicas", str(sandbox_file), "replicas"
        )
        events.append(("file written", own_org()))
        return [{"mv_id": "mv_standings", "row_count": 32}]

    async def _start(org_id, demo):
        assert demo == DEMO_NAME
        # The supervisor starts the sandbox's process at the first ask, and answers its port at
        # every later one (the warm-up's).
        if "started" not in seen:
            seen["started"] = True
            events.append(("process started", org_id))
            asked.set()
        else:
            events.append(("process asked for", org_id))
        return sandbox_process.Started(PORT, SANDBOX_START, TEMPLATE_START)

    async def _call(port, path, body):
        # The sandbox's own process serves it: its PROVISA_SANDBOX_ORG is the sandbox's.
        assert port == PORT
        if path == sandbox_process.OPEN_PATH:
            closed = _closed_in_every_process(sandbox_file)
            events.append(("file closed" if closed else "file open", None))
        monkeypatch.setenv("PROVISA_SANDBOX_ORG", SANDBOX)
        monkeypatch.setenv("PROVISA_TELEMETRY_DIR", str(telemetry / SANDBOX))
        try:
            transport = httpx.ASGITransport(app=_child_app(), raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://child") as client:
                answer = await client.post(
                    path, json=body, headers={sandbox_process.KEY_HEADER: os.environ[OPEN_KEY_ENV]}
                )
        finally:
            monkeypatch.setenv("PROVISA_SANDBOX_ORG", TEMPLATE)
            monkeypatch.setenv("PROVISA_TELEMETRY_DIR", str(telemetry / TEMPLATE))
        if answer.status_code != 200:
            raise sandbox_process._refusal(f"the sandbox process on port {port}", answer)
        return answer.json()

    async def _claim(demo_name):
        assert demo_name == DEMO_NAME
        return seen["ahead"]

    async def _stop(org_id):
        events.append(("process stopped", org_id))

    async def _carried(org_id, mv_ids):
        events.append(("carried read", own_org()))
        return [{"mv_id": mv_id, "row_count": 32} for mv_id in mv_ids]

    async def _finish(demo_, org_id, person, kind, *, carried, rows_copied):
        # Its runtime opens its file: only once the template's process has closed it.
        with duckdb.connect(str(sandbox_file)) as con:
            rows = con.execute("SELECT count(*) FROM replicas.matches").fetchone()
        events.append(("runtime built", own_org()))
        seen.update(finish=(demo_, org_id, person, kind, carried, rows_copied, rows))
        if seen["fail_finish"]:
            raise RuntimeError("its runtime could not be built")
        return "pat-of-the-visitor" if kind == demo_sandbox.VISITOR else None

    async def _reap(org_id):
        events.append(("reaped", org_id))

    def _warm_tour(app, org_id, demo_name, headers):
        events.append(("tour warming", own_org()))
        seen["warm"] = (org_id, demo_name, headers)

    monkeypatch.setattr(demo_sandbox, "new_sandbox_org_id", lambda: SANDBOX)
    monkeypatch.setattr(demo_sandbox, "_ready_demo", _ready_demo)
    monkeypatch.setattr(demo_sandbox, "_prepare", _prepare)
    monkeypatch.setattr(demo_sandbox, "_finish", _finish)
    monkeypatch.setattr(demo_sandbox, "reap", _reap)
    value = demo_sandbox.settings_registry.value
    monkeypatch.setattr(
        demo_sandbox.settings_registry,
        "value",
        lambda key: 10 if key == "sandbox.max_concurrent" else value(key),
    )
    monkeypatch.setattr("provisa.api.admin.orgs_router._admin_pool", lambda: _Pool())
    monkeypatch.setattr(sandbox_process, "start", _start)
    monkeypatch.setattr(sandbox_process, "call", _call)
    monkeypatch.setattr(sandbox_process, "claim", _claim)
    monkeypatch.setattr(sandbox_process, "stop", _stop)
    monkeypatch.setattr(demo_replicas, "carried_view_builds", _carried)
    monkeypatch.setattr(demo_warmup, "warm_tour", _warm_tour)
    return events, seen, demo


@pytest.mark.asyncio
async def test_the_file_is_written_and_closed_before_the_sandboxs_process_builds_its_runtime(tier):
    events, seen, demo = tier
    await demo_sandbox_router.open_demo(DEMO_NAME, _Request())  # type: ignore[arg-type]

    assert events == [
        ("process started", SANDBOX),
        ("file written", TEMPLATE),
        ("file closed", None),
        ("carried read", SANDBOX),
        ("runtime built", SANDBOX),
        ("process asked for", SANDBOX),
        ("tour warming", SANDBOX),
    ]
    # Its environments' rows were written into its file by the template's process too.
    assert seen["environments_rows"] is True
    finished_demo, org_id, person, kind, carried, rows_copied, rows = seen["finish"]
    assert (finished_demo, org_id, person, kind) == (
        demo,
        SANDBOX,
        demo_sandbox.visitor_user_id(SANDBOX),
        demo_sandbox.VISITOR,
    )
    assert carried == [{"mv_id": "mv_standings", "row_count": 32}]
    assert rows_copied is True
    assert rows == (1,)  # the template's rows, in the sandbox's file


def _refresh_records(folder: Path) -> list[tuple[str, str]]:
    """The refresh records (REQ-862) landed in the telemetry folder ``folder``: trace and org."""
    from provisa.observability import native_traces

    return [
        (r["trace_id"], r["tenant_id"])
        for r in native_traces.refresh_records(str(folder / "parquet" / "traces"), ["mv_v"])
    ]


def _carry_refresh(path: Path, trace_id: str) -> None:
    """A bundle carrying, in ``path``, the record of one refresh of view ``view-v`` (REQ-862), as
    the build's setup server landed it."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    from provisa.observability import native_traces
    from provisa.observability.ops_schema import MV_REFRESH_LINEAGE_SPAN, trace_row

    record = trace_row(
        trace_id=trace_id,
        span_id="cd" * 8,
        parent_span_id=None,
        name=MV_REFRESH_LINEAGE_SPAN,
        kind=1,
        attributes={
            "mv.id": "view-v",
            "mv.target_table": "mv_v",
            "lineage.definition_version": "sha256:d",
        },
        resource_attributes={"service.name": "provisa"},
        scope_name="provisa",
        start_ns=1_790_000_000 * 1_000_000_000,
        end_ns=1_790_000_000 * 1_000_000_000 + 1,
        status_code=0,
        status_message=None,
    )
    path.parent.mkdir(parents=True)
    pq.write_table(
        pa.Table.from_pylist(
            [{**record, "tenant_id": "default"}], schema=native_traces.TRACES_SCHEMA
        ),
        path,
    )


@pytest.mark.asyncio
async def test_the_refreshes_its_history_carries_land_in_the_sandboxs_own_folder(tier, tmp_path):
    """REQ-862: the records of the refreshes that built the demo's views' history are landed by the
    sandbox's own process, in the telemetry folder its ops view reads; landed by its template's
    process they were in the template's folder, and the sandbox's tour read no refresh."""
    _events, _seen, demo = tier
    _carry_refresh(
        demo.directory / demo_replicas.SEED_DIR / demo_replicas.REFRESHES_STORE, "ab" * 16
    )

    await demo_sandbox.open_sandbox(DEMO_NAME, kind=demo_sandbox.VISITOR)

    telemetry = tmp_path / "telemetry"
    assert _refresh_records(telemetry / SANDBOX) == [("ab" * 16, SANDBOX)]
    assert _refresh_records(telemetry / TEMPLATE) == []


@pytest.mark.asyncio
async def test_a_regional_sandboxs_refreshes_land_in_its_own_folder(tier, tmp_path, monkeypatch):
    """REQ-862, REQ-2068: on the regions tier each region's seed carries the records of the
    refreshes that built the views' history it keeps; the sandbox's own process lands every
    region's in its own telemetry folder, which its ops view reads. Its views and their history
    are copied region by region (demo_region_seed.copy_to_sandbox), never by the copy that lands a
    demo in no regions' records, and its ops view once read no refresh."""
    from provisa.api import demo_region_seed

    monkeypatch.setattr(demo_region_seed, "regional", lambda: True)
    _events, _seen, demo = tier
    for region, trace in (("ledger", "ab" * 16), ("warehouse", "ef" * 16)):
        seed = demo_region_seed.seed_dir(demo.directory, region)
        _carry_refresh(seed / demo_replicas.REFRESHES_STORE, trace)

    await demo_sandbox.open_sandbox(DEMO_NAME, kind=demo_sandbox.VISITOR)

    telemetry = tmp_path / "telemetry"
    assert sorted(_refresh_records(telemetry / SANDBOX)) == [
        ("ab" * 16, SANDBOX),
        ("ef" * 16, SANDBOX),
    ]
    assert _refresh_records(telemetry / TEMPLATE) == []


@pytest.mark.asyncio
async def test_the_visitors_token_reaches_the_visitor_through_the_templates_process(tier):
    events, seen, _demo = tier
    answer = await demo_sandbox_router.open_demo(DEMO_NAME, _Request())  # type: ignore[arg-type]

    assert answer == {"org_id": SANDBOX, "demo": DEMO_NAME, "token": "pat-of-the-visitor"}
    # And its tour is warmed in its own process, with that token.
    assert seen["warm"] == (
        SANDBOX,
        DEMO_NAME,
        {"Authorization": "Bearer pat-of-the-visitor"},
    )


@pytest.mark.asyncio
async def test_an_open_says_in_one_line_the_time_of_each_stage_in_every_process(tier, caplog):
    """REQ-2006: how long a demo took to open is read from one line of the server's log: its
    template's process, every stage in it, the sandbox's own process and every stage there."""
    caplog.set_level("WARNING", logger="provisa.api.demo_sandbox")
    await demo_sandbox.open_sandbox(DEMO_NAME, kind=demo_sandbox.VISITOR)
    (line,) = [m for m in caplog.messages if f"{SANDBOX} of {DEMO_NAME} opened in " in m]
    said = [
        "its template's process ready ",
        "(waited 1.5s to start, started in 41.0s)",
        "its demo's readiness ",
        "a place ",
        "its own process ",
        "(waited 0.0s to start, started in 38.0s)",
        "its open, in its own process ",
        "(the refreshes that built its views' history ",
    ]
    at = [line.find(part) for part in said]
    assert -1 not in at and at == sorted(at), line


@pytest.mark.asyncio
async def test_the_templates_process_forgets_the_sandbox_once_its_own_process_has_it(
    tier, monkeypatch
):
    from provisa.core import env_repo

    # What the template's process held for the sandbox while it prepared it, beside its own.
    monkeypatch.setattr(
        env_repo,
        "_rendered",
        {(SANDBOX, "prod"): {}, (SANDBOX, "test"): {}, (TEMPLATE, "prod"): {}},
    )
    await demo_sandbox.open_sandbox(DEMO_NAME, kind=demo_sandbox.VISITOR)

    assert list(env_repo._rendered) == [(TEMPLATE, "prod")]


@pytest.mark.asyncio
async def test_an_open_its_process_could_not_finish_stops_the_process_before_it_is_reaped(tier):
    events, seen, _demo = tier
    seen["fail_finish"] = True

    with pytest.raises(sandbox_process.SandboxProcessFailed):
        await demo_sandbox.open_sandbox(DEMO_NAME, kind=demo_sandbox.VISITOR)

    assert events[-4:] == [
        ("runtime built", SANDBOX),
        ("process stopped", SANDBOX),
        ("process stopped", SANDBOX),
        ("reaped", SANDBOX),
    ]


@pytest.mark.asyncio
async def test_an_open_whose_file_could_not_be_written_leaves_no_process(tier):
    """Its own process was starting meanwhile: it is stopped once asked for, and again once that
    ask is answered, so one the supervisor read after the first stop is not left running."""
    events, seen, _demo = tier
    seen["fail_prepare"] = True

    with pytest.raises(RuntimeError, match="its file could not be written"):
        await demo_sandbox.open_sandbox(DEMO_NAME, kind=demo_sandbox.VISITOR)

    assert events == [
        ("process started", SANDBOX),
        ("process stopped", SANDBOX),
        ("process stopped", SANDBOX),
        ("reaped", SANDBOX),
    ]


@pytest.mark.asyncio
async def test_an_open_takes_the_sandbox_whose_process_was_started_ahead(tier, monkeypatch):
    """REQ-2006: its process started with its template's, the open is of that sandbox."""
    events, seen, _demo = tier
    seen["ahead"] = SANDBOX
    monkeypatch.setattr(demo_sandbox, "new_sandbox_org_id", lambda: "sbxfedcba987654")
    opened = await demo_sandbox.open_sandbox(DEMO_NAME, kind=demo_sandbox.VISITOR)
    assert opened.org_id == SANDBOX
    assert events[0] == ("process started", SANDBOX)
    assert not [event for event in events if event[0] == "process stopped"]


@pytest.mark.asyncio
async def test_an_open_refused_before_its_place_leaves_no_process_started_ahead(tier, monkeypatch):
    events, seen, _demo = tier
    seen["ahead"] = "sbxa4ead0000000"

    async def _refused(name, org_id):
        raise ApiError(503, "sandbox.demo_not_ready", "still being prepared", demo=name)

    monkeypatch.setattr(demo_sandbox, "_ready_demo", _refused)
    with pytest.raises(ApiError):
        await demo_sandbox.open_sandbox(DEMO_NAME, kind=demo_sandbox.VISITOR)
    assert events == [("process stopped", "sbxa4ead0000000")]


@pytest.mark.asyncio
async def test_an_open_reaching_any_process_but_its_templates_is_refused(tier, monkeypatch):
    events, _seen, _demo = tier
    monkeypatch.setenv("PROVISA_SANDBOX_ORG", template_org_id("another"))

    with pytest.raises(ApiError) as refused:
        await demo_sandbox.open_sandbox(DEMO_NAME, kind=demo_sandbox.VISITOR)

    assert refused.value.code == "sandbox.wrong_process"
    assert events == [("reaped", SANDBOX)]  # nothing written, no process started


@pytest.mark.asyncio
async def test_without_a_supervisor_the_open_is_whole_in_one_process(tier, monkeypatch):
    events, _seen, _demo = tier
    monkeypatch.delenv("PROVISA_SANDBOX_SUPERVISOR_URL")
    monkeypatch.delenv("PROVISA_SANDBOX_ORG")
    built: list[str] = []

    async def _build(demo_, org_id, person, kind):
        built.append(org_id)
        return "pat-of-the-visitor"

    monkeypatch.setattr(demo_sandbox, "_build", _build)
    opened = await demo_sandbox.open_sandbox(DEMO_NAME, kind=demo_sandbox.VISITOR)

    assert built == [SANDBOX]
    assert opened.token == "pat-of-the-visitor"
    assert events == []  # no process started, nothing asked of one


async def _post(path: str, body: dict, headers: dict[str, str]) -> httpx.Response:
    transport = httpx.ASGITransport(app=_child_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://child") as client:
        return await client.post(path, json=body, headers=headers)


@pytest.mark.asyncio
async def test_the_internal_routes_refuse_a_request_without_the_supervisors_key(tier, monkeypatch):
    events, _seen, demo = tier
    monkeypatch.setenv("PROVISA_SANDBOX_ORG", SANDBOX)
    body = {
        "org_id": SANDBOX,
        "demo": sandbox_process.demo_body(demo),
        "person": "p",
        "kind": demo_sandbox.VISITOR,
        "carried": [],
    }
    for path in (sandbox_process.OPEN_PATH, sandbox_process.WARM_PATH):
        assert (await _post(path, body, {})).status_code == 404
        wrong = {sandbox_process.KEY_HEADER: "a-guess"}
        assert (await _post(path, body, wrong)).status_code == 404
    assert events == []


@pytest.mark.asyncio
async def test_the_internal_routes_refuse_any_sandbox_but_the_processs_own(tier, monkeypatch):
    events, _seen, demo = tier
    keyed = {sandbox_process.KEY_HEADER: KEY}
    body = {
        "org_id": SANDBOX,
        "demo": sandbox_process.demo_body(demo),
        "person": "p",
        "kind": demo_sandbox.VISITOR,
        "carried": [],
        "headers": {},
    }
    for process in (TEMPLATE, "sbxfedcba987654"):
        monkeypatch.setenv("PROVISA_SANDBOX_ORG", process)
        for path in (sandbox_process.OPEN_PATH, sandbox_process.WARM_PATH):
            answer = await _post(path, body, keyed)
            assert answer.status_code == 421
            assert answer.json()["code"] == "sandbox.wrong_process"
    assert events == []


def test_the_file_check_sees_a_file_another_process_holds(tmp_path):
    """The check the order rests on: a file this process holds open is refused to another."""
    path = tmp_path / "held.duckdb"
    con = duckdb.connect(str(path))
    try:
        assert not _closed_in_every_process(path)
    finally:
        con.close()
    assert _closed_in_every_process(path)


def test_each_supervisor_gives_its_children_a_key_of_its_own():
    async def _probe(port: int) -> bool:
        return True

    def _supervisor() -> Supervisor:
        return Supervisor(
            lambda org, port: ["true"],
            range(9400, 9402),
            _probe,
            admit=lambda org: None,
            max_children=2,
            telemetry_root=Path("/nonexistent/telemetry"),  # no child is started
            pg_connections=2 * child_connections(CHILD_POOL_FLOOR),
            starts_at_once=2,
            env={},
        )

    first, second = _supervisor()._env[OPEN_KEY_ENV], _supervisor()._env[OPEN_KEY_ENV]
    assert len(first) >= 32
    assert first != second
