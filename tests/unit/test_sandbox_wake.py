# Copyright (c) 2026 Kenneth Stott
# Canary: f5ce79d4-fdc6-4e4e-bf50-2f291e33e695
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The UI server starts the sandbox tier's VM when a request for the tier finds it down
(REQ-2006): the VM powers itself off when no demo sandbox has been used for a while."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from provisa import sandbox_wake

INSTANCE = "projects/p/zones/z/instances/provisa-saas-sandbox"


@pytest.fixture(autouse=True)
def _no_use_seen(monkeypatch):
    """This process has seen no sandbox request and no open: an open another test made in this
    worker is not use of this test's tier."""
    from provisa.api import demo_sandbox

    monkeypatch.setattr(demo_sandbox, "_last_used", None)
    monkeypatch.setattr(demo_sandbox, "_opening", 0)
    # Nor has it seen the VM resume: a resume another test staged is not this test's.
    monkeypatch.setattr(sandbox_wake, "_resumed", None)


@pytest.fixture
def compute(monkeypatch):
    """A Compute Engine API and metadata server in one MockTransport; ``state`` is the
    instance's status, ``calls`` every request made."""
    state = {"status": "TERMINATED"}
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.url.host == "metadata.google.internal":
            assert request.headers["Metadata-Flavor"] == "Google"
            return httpx.Response(200, json={"access_token": "tok"})
        assert request.headers["Authorization"] == "Bearer tok"
        if request.method == "POST":
            return httpx.Response(200, json={})
        return httpx.Response(200, json={"status": state["status"]})

    monkeypatch.setattr(
        sandbox_wake, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    monkeypatch.setattr(sandbox_wake, "_last_call", float("-inf"))
    return state, calls


def test_a_stopped_vm_is_started_once_and_a_running_one_left_alone(compute):
    state, calls = compute
    assert asyncio.run(sandbox_wake.wake(INSTANCE)) == "TERMINATED"
    assert f"POST /compute/v1/{INSTANCE}/start" in calls
    calls.clear()
    asyncio.run(sandbox_wake.wake(INSTANCE))
    assert not [c for c in calls if c.startswith("POST")], "started again within the debounce"
    state["status"] = "RUNNING"
    sandbox_wake._last_call = float("-inf")
    calls.clear()
    assert asyncio.run(sandbox_wake.wake(INSTANCE)) == "RUNNING"
    assert not [c for c in calls if c.startswith("POST")]


def test_a_vm_found_stopping_is_started_once_it_is_down(compute, monkeypatch):
    state, calls = compute
    monkeypatch.setattr(sandbox_wake, "_STOPPING_POLL_S", 0.0)
    state["status"] = "STOPPING"

    async def visit():
        found = await sandbox_wake.wake(INSTANCE)
        # The visitor is answered at once; a second request meanwhile adds no second follower.
        await sandbox_wake.wake(INSTANCE)
        (follower,) = sandbox_wake._followers
        await asyncio.sleep(0.05)
        assert not [c for c in calls if c.startswith("POST")], "started while still stopping"
        state["status"] = "TERMINATED"
        await asyncio.wait_for(follower, 5)
        return found

    assert asyncio.run(visit()) == "STOPPING"
    assert [c for c in calls if c.startswith("POST")] == [f"POST /compute/v1/{INSTANCE}/start"]
    assert not sandbox_wake._followers


def test_a_suspended_vm_is_resumed(compute):
    state, calls = compute
    state["status"] = "SUSPENDED"
    asyncio.run(sandbox_wake.wake(INSTANCE))
    assert f"POST /compute/v1/{INSTANCE}/resume" in calls


def _ui(monkeypatch, instance, tmp_path):
    import provisa.ui_server as ui_server

    (tmp_path / "index.html").write_text("<html></html>")  # a built UI: requests reach the proxy
    monkeypatch.setattr(ui_server, "STATIC_DIR", tmp_path)

    async def _timeout():
        return 5.0

    monkeypatch.setattr(ui_server, "SANDBOX_API_URL", "http://127.0.0.1:9")  # nothing listens
    monkeypatch.setattr(ui_server, "proxy_timeout_s", _timeout)
    monkeypatch.setattr(sandbox_wake, "SANDBOX_INSTANCE", instance)
    return TestClient(ui_server.app)


def test_a_demo_opened_while_the_tiers_vm_is_down_starts_it(monkeypatch, compute, tmp_path):
    response = _ui(monkeypatch, INSTANCE, tmp_path).post("/public/demos/weblogs")
    assert response.status_code == 503
    assert response.json()["code"] == "sandbox.starting"
    assert response.headers["Retry-After"] == "60"
    assert f"POST /compute/v1/{INSTANCE}/start" in compute[1]


def test_a_vm_that_cannot_be_started_is_a_502(monkeypatch, tmp_path):
    async def _refused(instance):
        raise RuntimeError("start: 403 forbidden")

    client = _ui(monkeypatch, INSTANCE, tmp_path)
    monkeypatch.setattr(sandbox_wake, "wake", _refused)
    assert client.post("/public/demos/weblogs").status_code == 502


def test_with_the_tier_on_this_node_nothing_is_started(monkeypatch, tmp_path):
    def _never(instance):
        raise AssertionError("no VM to start")

    client = _ui(monkeypatch, None, tmp_path)
    monkeypatch.setattr(sandbox_wake, "wake", _never)
    assert client.post("/public/demos/weblogs").status_code == 502


def _control_plane(monkeypatch, open_at=None, tiers=None):
    """The control plane the idle stop reads: the last request to an open sandbox
    (``open_at``, None when none is open) and each tier's recorded last use (``tiers``, by
    tier). What a tier records is written into ``tiers``, which is returned."""
    from provisa.api.admin import orgs_router

    recorded: dict = dict(tiers or {})

    class _Rows:
        def __init__(self, value):
            self._value = value

        def scalar_one(self):
            return self._value

    class _Conn:
        async def execute_core(self, stmt):
            table = stmt.get_final_froms()[0].name
            if table == "demo_sandboxes":
                return _Rows(open_at)
            assert table == "sandbox_tier_use", table
            return _Rows(max(recorded.values(), default=None))

        async def upsert(self, table, values, *, index_elements):
            assert table.name == "sandbox_tier_use" and index_elements == ["tier"]
            recorded[values["tier"]] = values["last_used_at"]

    class _Held:
        async def __aenter__(self):
            return _Conn()

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(
        orgs_router, "_admin_pool", lambda: type("P", (), {"acquire": lambda s: _Held()})()
    )
    return recorded


def _idle_case(monkeypatch, latest):
    from datetime import UTC, datetime, timedelta

    from provisa.api import demo_sandbox
    from provisa.scheduler import jobs

    stopped: list[str] = []

    async def _stop(instance):
        stopped.append(instance)

    async def _last_active():
        return None if latest is None else datetime.now(UTC) - timedelta(seconds=latest)

    _control_plane(monkeypatch)
    monkeypatch.setattr(sandbox_wake, "SANDBOX_INSTANCE", INSTANCE)
    monkeypatch.setattr(sandbox_wake, "suspend", _stop)
    monkeypatch.setattr(demo_sandbox, "last_active", _last_active)
    monkeypatch.setenv("PROVISA_SANDBOX_IDLE_STOP_SECONDS", "1800")
    return (
        stopped,
        jobs.stop_idle_sandbox_vm,
        lambda ago: datetime.now(UTC) - timedelta(seconds=ago),
    )


def test_the_tier_stops_its_vm_once_no_sandbox_has_been_used_for_the_idle_window(monkeypatch):
    stopped, job, ago = _idle_case(monkeypatch, latest=1900)
    asyncio.run(job(since=ago(7200)))
    assert stopped == [INSTANCE]


def test_a_sandbox_used_within_the_window_keeps_the_vm_up(monkeypatch):
    stopped, job, ago = _idle_case(monkeypatch, latest=600)
    asyncio.run(job(since=ago(7200)))
    assert stopped == []


def test_a_vm_just_started_is_given_the_whole_window(monkeypatch):
    """Counted from when the tier started when no open sandbox was reached since: the request
    that woke the VM has not opened its sandbox yet."""
    stopped, job, ago = _idle_case(monkeypatch, latest=None)
    asyncio.run(job(since=ago(300)))
    assert stopped == []
    stopped, job, ago = _idle_case(monkeypatch, latest=9000)
    asyncio.run(job(since=ago(300)))
    assert stopped == []
    asyncio.run(job(since=ago(1900)))
    assert stopped == [INSTANCE]


def test_the_idle_vm_is_suspended_not_stopped(compute):
    """Suspended, the VM resumes with its servers and their built templates as they were, in
    seconds; stopped, it booted every server again and seeded each demo's template anew (about
    eight minutes on cloud, 2026-11-28)."""
    _state, calls = compute
    asyncio.run(sandbox_wake.suspend(INSTANCE))
    assert calls[-1] == f"POST /compute/v1/{INSTANCE}/suspend"


def _clocks(monkeypatch, wall: float, mono: float) -> None:
    monkeypatch.setattr(sandbox_wake, "_wall", lambda: wall)
    monkeypatch.setattr(sandbox_wake, "_monotonic", lambda: mono)


def test_a_resume_is_seen_by_the_wall_clock_running_ahead_of_the_monotonic(monkeypatch):
    monkeypatch.setattr(sandbox_wake, "_clocks", None)
    monkeypatch.setattr(sandbox_wake, "_resumed", None)
    _clocks(monkeypatch, 1_000_000.0, 50.0)
    assert sandbox_wake.resumed_at() is None
    # A minute later on both clocks: running, not suspended.
    _clocks(monkeypatch, 1_000_060.0, 110.0)
    assert sandbox_wake.resumed_at() is None
    # Three hours on the wall clock, a minute on the monotonic: suspended between the two looks.
    _clocks(monkeypatch, 1_010_860.0, 170.0)
    resumed = sandbox_wake.resumed_at()
    assert resumed is not None and resumed.timestamp() == 1_010_860.0
    # And remembered at the next look.
    _clocks(monkeypatch, 1_010_920.0, 230.0)
    assert sandbox_wake.resumed_at() == resumed


def test_a_vm_just_resumed_is_given_the_whole_window(monkeypatch):
    """Every use recorded before the suspend is older than the window, and the request that
    resumed the VM has not reached its sandbox yet: the resume counts as a start, so the VM is not
    suspended again under the visitor who woke it."""
    stopped, job, ago = _idle_case(monkeypatch, latest=9000)
    monkeypatch.setattr(sandbox_wake, "resumed_at", lambda: ago(60))
    asyncio.run(job(since=ago(20000)))
    assert stopped == []
    monkeypatch.setattr(sandbox_wake, "resumed_at", lambda: ago(1900))
    asyncio.run(job(since=ago(20000)))
    assert stopped == [INSTANCE]


def test_an_empty_instance_names_no_vm(monkeypatch):
    """The compose passes the variable on every node, empty where the tier runs on the node."""
    import importlib

    monkeypatch.setenv("PROVISA_SANDBOX_INSTANCE", "")
    try:
        assert importlib.reload(sandbox_wake).SANDBOX_INSTANCE is None
    finally:
        monkeypatch.delenv("PROVISA_SANDBOX_INSTANCE")
        importlib.reload(sandbox_wake)


def test_a_tier_that_never_comes_up_is_named_failed_not_starting(monkeypatch, compute, tmp_path):
    """REQ-2006: the VM up and the tier refusing every connection is a tier that cannot start (the
    regions tier's crash loop). Past what a cold start takes, the visitor is told it failed; a
    request it answers starts the count again."""
    state, _calls = compute
    state["status"] = "RUNNING"
    sandbox_wake._refused.clear()
    now = {"t": 1000.0}
    monkeypatch.setattr(sandbox_wake.time, "monotonic", lambda: now["t"])
    client = _ui(monkeypatch, INSTANCE, tmp_path)

    assert client.post("/public/demos/retail").json()["code"] == "sandbox.starting"
    now["t"] += sandbox_wake.FAILED_AFTER_S - 1
    assert client.post("/public/demos/retail").json()["code"] == "sandbox.starting"
    now["t"] += 2
    failed = client.post("/public/demos/retail")
    assert failed.status_code == 503
    assert failed.json()["code"] == "sandbox.failed_to_start"

    sandbox_wake.answered("http://127.0.0.1:9")
    assert client.post("/public/demos/retail").json()["code"] == "sandbox.starting"


def test_the_count_starts_when_the_vm_was_last_found_down(monkeypatch, compute, tmp_path):
    state, _calls = compute
    sandbox_wake._refused.clear()
    now = {"t": 1000.0}
    monkeypatch.setattr(sandbox_wake.time, "monotonic", lambda: now["t"])
    client = _ui(monkeypatch, INSTANCE, tmp_path)
    client.post("/public/demos/retail")  # TERMINATED: started
    now["t"] += sandbox_wake.FAILED_AFTER_S + 1
    state["status"] = "STAGING"
    assert client.post("/public/demos/retail").json()["code"] == "sandbox.starting"
    state["status"] = "RUNNING"
    now["t"] += 1
    assert client.post("/public/demos/retail").json()["code"] == "sandbox.starting"


def test_a_refusal_long_after_the_last_starts_a_new_count(monkeypatch, compute, tmp_path):
    state, _calls = compute
    state["status"] = "RUNNING"
    sandbox_wake._refused.clear()
    now = {"t": 1000.0}
    monkeypatch.setattr(sandbox_wake.time, "monotonic", lambda: now["t"])
    client = _ui(monkeypatch, INSTANCE, tmp_path)
    client.post("/public/demos/retail")
    now["t"] += sandbox_wake.REFUSAL_GAP_S + 1
    assert client.post("/public/demos/retail").json()["code"] == "sandbox.starting"


def test_a_vm_building_ahead_is_not_stopped(monkeypatch):
    """REQ-2006: the tier builds its templates ahead only while it is up, and its VM stopped once
    no sandbox had been used, whatever was still being built: of 28 demos, 17 had never been
    reached. The window is counted from when the last build ended."""
    from datetime import UTC, datetime, timedelta

    from provisa.api import demo_templates
    from provisa.scheduler import jobs

    stopped: list[str] = []

    async def _stop(instance):
        stopped.append(instance)

    _control_plane(monkeypatch)
    monkeypatch.setattr(sandbox_wake, "SANDBOX_INSTANCE", INSTANCE)
    monkeypatch.setattr(sandbox_wake, "suspend", _stop)
    monkeypatch.setenv("PROVISA_SANDBOX_IDLE_STOP_SECONDS", "1800")
    since = datetime.now(UTC) - timedelta(hours=5)

    monkeypatch.setattr(demo_templates, "building_ahead", lambda: True)
    asyncio.run(jobs.stop_idle_sandbox_vm(since=since))
    assert stopped == []

    monkeypatch.setattr(demo_templates, "building_ahead", lambda: False)
    asyncio.run(jobs.stop_idle_sandbox_vm(since=since))
    assert stopped == [INSTANCE]


def test_a_template_whose_stores_went_down_is_retired(monkeypatch):
    """REQ-2006: the provisioning template polled its warehouse for hours after the node took it
    down (1032 PoolTimeouts in a morning), on the worker visitors' opens run on."""
    from types import SimpleNamespace

    from provisa.api import app, demo_templates
    from provisa.scheduler import jobs

    gone: list[str] = []
    unscheduled: list[str] = []
    held = {"sbxtplup": ["sbxtplup"], "sbxtpldown": ["sbxtpldown"], "sbxtplcold": []}
    demos = {
        name: SimpleNamespace(name=name, template_org=f"sbxtpl{name}", stores_ready=name == "up")
        for name in ("up", "down", "cold")
    }
    monkeypatch.setattr(demo_templates, "published_demos", lambda: demos)
    monkeypatch.setattr(
        app.state,
        "org_registry",
        SimpleNamespace(env_keys=lambda org: held[org], invalidate_org=gone.append),
    )
    monkeypatch.setattr(jobs, "unschedule_org", lambda sched, org: unscheduled.append(org))
    assert demo_templates.retire_templates_without_stores() == ["down"]
    assert gone == ["sbxtpldown"] and unscheduled == ["sbxtpldown"]


def _no_sandbox_open(monkeypatch, open_at=None, tiers=None):
    """The control plane holds no open sandbox (max(last_active_at) is NULL) unless ``open_at``,
    and the use other tiers recorded, ``tiers`` (``_control_plane``); the VM's stops are
    recorded, and what each tier records. The job's ``since`` -- when the tier started -- is long
    past the idle window."""
    from datetime import UTC, datetime, timedelta

    from provisa.api import demo_templates

    stopped: list[str] = []

    async def _stop(instance):
        stopped.append(instance)

    recorded = _control_plane(monkeypatch, open_at, tiers)
    monkeypatch.setattr(sandbox_wake, "SANDBOX_INSTANCE", INSTANCE)
    monkeypatch.setattr(sandbox_wake, "suspend", _stop)
    monkeypatch.setattr(demo_templates, "building_ahead", lambda: False)
    monkeypatch.setenv("PROVISA_SANDBOX_IDLE_STOP_SECONDS", "1800")
    return stopped, datetime.now(UTC) - timedelta(hours=2), recorded


def test_a_vm_is_not_stopped_while_a_demo_is_being_opened(monkeypatch):
    """REQ-2006: on alpha.498 the tier stopped its own VM at 11:27 and 12:08 while a visitor's
    open waited for its demo's stores: the visitor before had closed their sandbox and it was
    reaped, so no sandbox was open, and the window was counted from when the tier started. The
    churn and opioids opens then met a VM going down (sandbox.starting for six minutes), and the
    insurance open was cut off (500)."""
    from provisa.api import demo_sandbox
    from provisa.scheduler import jobs

    stopped, since, _ = _no_sandbox_open(monkeypatch)
    monkeypatch.setattr(demo_sandbox, "_last_used", None)
    with demo_sandbox.an_open():
        asyncio.run(jobs.stop_idle_sandbox_vm(since=since))
    assert stopped == []


def test_a_sandbox_reaped_since_it_was_used_still_counts_as_use(monkeypatch):
    """A sandbox closed and reaped a minute ago was used a minute ago: its row is gone, but the
    window is counted from its last request, not from when the tier started."""
    from provisa.api import demo_sandbox
    from provisa.scheduler import jobs

    stopped, since, _ = _no_sandbox_open(monkeypatch)
    monkeypatch.setattr(demo_sandbox, "_last_used", None)
    monkeypatch.setattr(demo_sandbox, "_touched", {})
    demo_sandbox.used()
    asyncio.run(jobs.stop_idle_sandbox_vm(since=since))
    assert stopped == []


def test_with_no_open_and_no_use_in_the_window_the_vm_is_stopped(monkeypatch):
    from provisa.api import demo_sandbox
    from provisa.scheduler import jobs

    stopped, since, _ = _no_sandbox_open(monkeypatch)
    monkeypatch.setattr(demo_sandbox, "_last_used", None)
    with demo_sandbox.an_open():
        pass
    from datetime import UTC, datetime, timedelta

    monkeypatch.setattr(demo_sandbox, "_last_used", datetime.now(UTC) - timedelta(hours=1))
    asyncio.run(jobs.stop_idle_sandbox_vm(since=since))
    assert stopped == [INSTANCE]


def test_an_open_sandbox_keeps_the_vm_up_however_long_since_its_last_request(monkeypatch):
    """REQ-2006: a sandbox is open until it is reaped (sandbox.idle_ttl, an hour, with no request),
    and the VM stopped after half an hour with no request: a visitor who came back to their open
    sandbox met the tier starting again (sandbox.starting). Stopped only once none is open."""
    from datetime import UTC, datetime, timedelta

    from provisa.scheduler import jobs

    stopped, since, _ = _no_sandbox_open(
        monkeypatch, open_at=datetime.now(UTC) - timedelta(minutes=45)
    )
    asyncio.run(jobs.stop_idle_sandbox_vm(since=since))
    assert stopped == []


def test_another_tiers_use_keeps_the_vm_up(monkeypatch):
    """REQ-2006, REQ-2068: every sandbox tier on the VM stops it when idle. On 2026-11-03 20:40 and
    2026-11-04 02:27 tiers that had served no request stopped it (two stop calls in the same
    millisecond) under a visitor walking demos on another, whose use was in that tier's process
    alone: the opioids and groupexposure opens met sandbox.starting."""
    from datetime import UTC, datetime, timedelta

    from provisa.scheduler import jobs

    stopped, since, _ = _no_sandbox_open(
        monkeypatch, tiers={"us": datetime.now(UTC) - timedelta(minutes=1)}
    )
    asyncio.run(jobs.stop_idle_sandbox_vm(since=since))
    assert stopped == []


def test_a_tier_records_its_own_use_for_the_others(monkeypatch):
    """A tier's last request to a sandbox is recorded under its region, where the other tiers on
    the VM count it; with every tier idle past the window, the VM is stopped."""
    from datetime import UTC, datetime, timedelta

    from provisa.api import demo_sandbox
    from provisa.api.demo_region_seed import here
    from provisa.scheduler import jobs

    stopped, since, recorded = _no_sandbox_open(
        monkeypatch, tiers={"us": datetime.now(UTC) - timedelta(hours=3)}
    )
    last = datetime.now(UTC) - timedelta(minutes=40)
    monkeypatch.setattr(demo_sandbox, "_last_used", last)
    asyncio.run(jobs.stop_idle_sandbox_vm(since=since))
    assert recorded[here()] == last
    assert stopped == [INSTANCE]
