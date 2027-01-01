# Copyright (c) 2026 Kenneth Stott
# Canary: 85db4343-c908-473d-b372-122dfbe2dc10
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""terraform/gcp-saas/front-door/cost_guard.py: nothing runs without the coordinator, and no VM past
its limit, whatever keeps it awake (maintainer 2026-12-11, after the sandbox VM billed around the
clock on four days)."""

from __future__ import annotations

import datetime
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

TF = Path(__file__).resolve().parents[2] / "terraform/gcp-saas"
_spec = importlib.util.spec_from_file_location("cost_guard", TF / "front-door/cost_guard.py")
assert _spec is not None and _spec.loader is not None
cg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cg)

NOW = 1_800_000_000.0
HOUR = 3600.0
CONFIG = {
    "project": "p",
    "front_door": "front-door",
    "coordinator": "coordinator",
    "daily_max_hours": {"coordinator": 8, "sandbox": 6},
    "other_max_hours": 4,
}


def _at(when: float) -> str:
    return datetime.datetime.fromtimestamp(when, datetime.timezone.utc).isoformat()


def _vm(
    name,
    up_hours,
    *,
    now=NOW,
    resumed=False,
    zone="z1",
    status="RUNNING",
    labels=None,
    scheduling=None,
):
    vm = {"name": name, "status": status, "zone": f"https://x/zones/{zone}", "labels": labels or {}}
    if scheduling is not None:
        vm["scheduling"] = scheduling
    came_up = _at(now - up_hours * HOUR)
    if resumed:
        vm |= {"lastStartTimestamp": _at(now - 90 * 24 * HOUR), "lastResumeTimestamp": came_up}
    else:
        vm["lastStartTimestamp"] = came_up
    return vm


@pytest.fixture
def api(monkeypatch):
    class Api:
        vms: list[dict] = []
        posts: list[str] = []
        refuse: set[str] = set()
        engines: dict[str, int] = {}
        coordinator = "RUNNING"
        #: VMs whose suspend (or, in stays_up, whose stop too) Google accepts and does not do.
        ignores_suspend: set[str] = set()
        stays_up: set[str] = set()
        woken: set[str] = set()

        def __call__(self, method, path):
            if method == "GET" and "/instances/" in path:
                name = path.rsplit("/", 1)[1]
                if name in self.woken:
                    return _vm(name, 0, now=cg.time.time())
                sent = {p.rsplit("/", 1)[1] for p in self.posts if f"/{name}/" in p}
                down = "stop" in sent or ("suspend" in sent and name not in self.ignores_suspend)
                return _vm(
                    name,
                    1,
                    status="TERMINATED" if down and name not in self.stays_up else "RUNNING",
                )
            if method == "GET":
                vms = list(self.vms)
                if not any(vm["name"] == "coordinator" for vm in vms):
                    vms.append(_vm("coordinator", 1, status=self.coordinator))
                return {"items": {"zones/z1": {"instances": vms}, "zones/z2": {"warning": {}}}}
            if any(name in path for name in self.refuse):
                raise OSError("refused")
            self.posts.append(path)
            return {}

        def engine(self, _config, method, path, body=None):
            if "engines" in self.refuse:
                raise OSError("refused")
            if method == "GET":
                return {
                    "items": [
                        {"metadata": {"name": name}, "spec": {"replicas": count}}
                        for name, count in self.engines.items()
                    ]
                }
            self.posts.append(f"{path} {body['spec']['replicas']}")
            return {}

    api = Api()
    api.vms, api.posts, api.refuse, api.engines = [], [], set(), {}
    api.ignores_suspend, api.stays_up, api.woken = set(), set(), set()
    clock = {"at": NOW}
    own = {
        **vars(cg.time),
        "monotonic": lambda: clock["at"],
        "time": lambda: clock["at"],
        "sleep": lambda s: clock.update(at=clock["at"] + s),
    }
    monkeypatch.setattr(cg, "time", SimpleNamespace(**own))
    monkeypatch.setattr(cg, "compute_api", api)
    monkeypatch.setattr(cg, "engine_api", api.engine)
    return api


@pytest.mark.parametrize("status", ["SUSPENDED", "TERMINATED", "STOPPED"])
def test_a_downed_coordinator_takes_the_sandbox_vm_and_the_engines_with_it(api, status):
    api.coordinator = status
    api.vms = [_vm("sandbox", 0.5, resumed=True)]
    api.engines = {"trino-shared-1": 1, "trino-other": 0}
    assert cg.guard(CONFIG, {}, NOW, dry_run=False)
    assert api.posts == [
        "/deployments/trino-shared-1/scale 0",
        "projects/p/zones/z1/instances/sandbox/suspend",
    ]


@pytest.mark.parametrize("status", ["RUNNING", "STAGING", "PROVISIONING", "SUSPENDING"])
def test_they_are_left_while_the_coordinator_is_not_down(api, status):
    api.coordinator = status
    api.vms = [_vm("sandbox", 0.5, resumed=True)]
    api.engines = {"trino-shared-1": 1}
    cg.guard(CONFIG, {}, NOW, dry_run=False)
    assert api.posts == []


def test_a_sandbox_vm_woken_just_before_the_coordinator_is_left(api):
    api.coordinator = "SUSPENDED"
    api.vms = [_vm("sandbox", 0.1, resumed=True)]
    cg.guard(CONFIG, {}, NOW, dry_run=False)
    assert api.posts == []


def test_an_engine_cluster_that_refuses_does_not_spare_the_vms(api):
    api.coordinator = "SUSPENDED"
    api.vms = [_vm("sandbox", 0.5, resumed=True)]
    api.refuse = {"engines"}
    assert not cg.guard(CONFIG, {}, NOW, dry_run=False)
    assert api.posts == ["projects/p/zones/z1/instances/sandbox/suspend"]


def test_a_vm_past_its_daily_hours_is_suspended(api):
    api.vms = [_vm("sandbox", 6.1, resumed=True)]
    assert cg.guard(CONFIG, {}, NOW, dry_run=False)
    assert api.posts == ["projects/p/zones/z1/instances/sandbox/suspend"]


def test_a_vm_inside_its_daily_hours_is_left(api):
    api.vms = [_vm("sandbox", 5.9, resumed=True), _vm("coordinator", 7.9)]
    cg.guard(CONFIG, {}, NOW, dry_run=False)
    assert api.posts == []


def test_hours_add_up_across_suspends(api):
    """Woken again and again, as a deploy retried all day did: no one run is long."""
    state: dict = {}
    now = NOW
    for _ in range(3):
        for up in (0.5, 1.0, 1.9):
            api.vms = [_vm("sandbox", up, now=now + up * HOUR, resumed=True)]
            cg.guard(CONFIG, state, now + up * HOUR, dry_run=False)
        now += 3 * HOUR
    # The stand-in coordinator is up throughout and meets its own limit: only the sandbox is read.
    assert not [p for p in api.posts if "/sandbox/" in p]  # 5.7 hours
    api.vms = [_vm("sandbox", 0.4, now=now, resumed=True)]
    cg.guard(CONFIG, state, now, dry_run=False)
    assert len([p for p in api.posts if "/sandbox/" in p]) == 1  # 6.1


def test_a_vm_woken_past_its_limit_is_suspended_again(api):
    state = {"sandbox": [[NOW - 7 * HOUR, NOW - HOUR]]}
    api.vms = [_vm("sandbox", 0.05, resumed=True)]
    cg.guard(CONFIG, state, NOW, dry_run=False)
    assert len(api.posts) == 1


def test_hours_older_than_a_day_no_longer_count(api):
    state = {"sandbox": [[NOW - 31 * HOUR, NOW - 25 * HOUR], [NOW - 26 * HOUR, NOW - 22 * HOUR]]}
    api.vms = [_vm("sandbox", 1, resumed=True)]
    cg.guard(CONFIG, state, NOW, dry_run=False)
    assert api.posts == []
    assert cg.ran(state["sandbox"], NOW) == pytest.approx(3 * HOUR, abs=1)


def test_time_run_while_the_guard_was_down_counts(api):
    api.vms = [_vm("sandbox", 20, resumed=True)]
    cg.guard(CONFIG, {}, NOW, dry_run=False)
    assert len(api.posts) == 1


def test_a_vm_nobody_listed_is_stopped_once_up_too_long(api):
    api.vms = [_vm("provisa-bench-x", 4.1, zone="us-east1-b"), _vm("provisa-bench-y", 3.9)]
    cg.guard(CONFIG, {}, NOW, dry_run=False)
    assert api.posts == ["projects/p/zones/us-east1-b/instances/provisa-bench-x/stop"]


BENCH_LABEL = {"purpose": "bench"}
# As the Compute API returns it: int64 seconds as a string.
SELF_DELETING = {"maxRunDuration": {"seconds": "28800"}, "instanceTerminationAction": "DELETE"}


def test_a_bench_vm_that_deletes_itself_at_its_own_limit_is_left(api):
    """Maintainer 2026-12-19: a bench run may outlast 4 h; its own max run duration still ends it."""
    api.vms = [_vm("provisa-bench-sf10", 6, labels=BENCH_LABEL, scheduling=SELF_DELETING)]
    assert cg.guard(CONFIG, {}, NOW, dry_run=False)
    assert api.posts == []


@pytest.mark.parametrize(
    ("labels", "scheduling"),
    [
        pytest.param({}, SELF_DELETING, id="no-label"),
        pytest.param({"purpose": "demo"}, SELF_DELETING, id="other-purpose"),
        pytest.param(BENCH_LABEL, None, id="no-scheduling"),
        pytest.param(BENCH_LABEL, {"instanceTerminationAction": "DELETE"}, id="no-max-run"),
        pytest.param(
            BENCH_LABEL,
            {"maxRunDuration": {"seconds": "28800"}, "instanceTerminationAction": "STOP"},
            id="stops-not-deletes",
        ),
        pytest.param(
            BENCH_LABEL,
            {"maxRunDuration": {"seconds": "28800"}},
            id="no-termination-action",
        ),
    ],
)
def test_a_bench_named_vm_without_the_label_and_a_self_delete_is_still_stopped(
    api, labels, scheduling
):
    api.vms = [_vm("provisa-bench-sf10", 4.1, labels=labels, scheduling=scheduling)]
    cg.guard(CONFIG, {}, NOW, dry_run=False)
    assert api.posts == ["projects/p/zones/z1/instances/provisa-bench-sf10/stop"]


def test_only_a_bench_name_earns_the_exemption(api):
    api.vms = [_vm("research-box", 4.1, labels=BENCH_LABEL, scheduling=SELF_DELETING)]
    cg.guard(CONFIG, {}, NOW, dry_run=False)
    assert api.posts == ["projects/p/zones/z1/instances/research-box/stop"]


def test_the_front_door_gke_nodes_and_vms_not_running_are_never_touched(api):
    api.vms = [
        _vm("front-door", 2000),
        _vm("gk3-engine-1", 50, labels={"goog-gke-node": ""}),
        _vm("sandbox", 50, status="SUSPENDED"),
    ]
    cg.guard(CONFIG, {}, NOW, dry_run=False)
    assert api.posts == []


def test_one_refused_call_is_reported_and_the_rest_still_made(api):
    api.vms = [_vm("sandbox", 7), _vm("coordinator", 9)]
    api.refuse = {"sandbox"}
    assert not cg.guard(CONFIG, {}, NOW, dry_run=False)
    assert api.posts == ["projects/p/zones/z1/instances/coordinator/suspend"]


def test_a_dry_run_changes_nothing(api):
    api.coordinator = "SUSPENDED"
    api.engines = {"trino-shared-1": 1}
    api.vms = [_vm("sandbox", 7)]
    assert cg.guard(CONFIG, {}, NOW, dry_run=True)
    assert api.posts == []


def test_the_hours_are_kept_between_runs(api, tmp_path, monkeypatch):
    (tmp_path / "c.json").write_text(json.dumps(CONFIG))
    monkeypatch.setattr(cg, "CONFIG_PATH", tmp_path / "c.json")
    monkeypatch.setattr(cg, "STATE_PATH", tmp_path / "state/state.json")
    clock = {"now": NOW}
    monkeypatch.setattr(cg.time, "time", lambda: clock["now"])
    api.vms = [_vm("sandbox", 3.5)]
    assert cg.main([]) == 0
    clock["now"] = NOW + 5 * HOUR
    api.vms = [_vm("sandbox", 3, now=clock["now"])]
    assert cg.main([]) == 0
    assert len(api.posts) == 1


def test_terraform_installs_it_on_a_timer_with_the_rights_it_needs():
    main = (TF / "main.tf").read_text()
    assert "front-door/cost_guard.py" in main
    assert "provisa-cost-guard.timer" in main
    role = main.split('resource "google_project_iam_custom_role" "front_door"')[1].split("\n}\n")[0]
    for permission in ("list", "stop", "suspend"):
        assert f'"compute.instances.{permission}"' in role
    stopper = (TF / "gke.tf").read_text().split('"kubernetes_role" "engine_stopper"')[1]
    assert '"deployments/scale"' in stopper.split("\n}\n")[0]


def _sandbox_posts(api):
    return [p.rsplit("/", 1)[1] for p in api.posts if "/sandbox/" in p]


def test_a_vm_that_does_not_suspend_is_stopped(api):
    """REQ-2006: from 2026-12-13 Google accepted the sandbox VM's suspends and did none of them."""
    api.vms, api.ignores_suspend = [_vm("sandbox", 7)], {"sandbox"}
    state: dict = {}

    assert cg.guard(CONFIG, state, NOW, dry_run=False)
    assert _sandbox_posts(api) == ["suspend", "stop"]

    api.posts.clear()
    api.vms = [_vm("sandbox", 7, now=NOW + HOUR)]
    assert cg.guard(CONFIG, state, NOW + HOUR, dry_run=False)
    assert _sandbox_posts(api) == ["stop"]  # not asked to suspend again that day


def test_a_vm_that_will_not_go_down_at_all_fails_the_run(api, caplog):
    api.vms, api.stays_up = [_vm("sandbox", 7)], {"sandbox"}

    assert not cg.guard(CONFIG, {}, NOW, dry_run=False)
    assert "STILL UP" in caplog.text


def test_a_vm_woken_again_while_it_was_watched_is_not_stopped(api):
    api.vms, api.woken = [_vm("sandbox", 7)], {"sandbox"}

    assert cg.guard(CONFIG, {}, NOW, dry_run=False)
    assert _sandbox_posts(api) == ["suspend"]
