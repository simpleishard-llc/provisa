# Copyright (c) 2026 Kenneth Stott
# Canary: 703ce91a-ccac-42d2-91c1-84cf2762ccaf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Hard limit on what the cloud deployment runs, whatever keeps it awake (maintainer 2026-12-11).

Nothing runs without the coordinator. The sandbox VM's idle suspend reads the coordinator's database
and the Trino engine's idle stop runs inside the coordinator, so either left up when the coordinator
went to sleep billed until it next woke (the sandbox VM 15 hours on 2026-12-02, the engine 7 on
2026-12-06). With the coordinator down, the sandbox VM is suspended and every engine is scaled to
zero: no request reaches either except through the coordinator.

No VM runs past its hours. Idle suspends decide whether a VM is in use; this does not ask. A VM with a limit of its own may
run so many hours in any 24; past it, it is suspended, and suspended again on every later run until
enough of those hours are more than 24 old. A request may wake it in between, for at most one
interval. Any other VM of the project, whoever made it, is stopped once it has been up for
``other_max_hours`` in one go. Never touched: the front door this runs on, GKE's nodes, which
its autoscaler would only make again, and a benchmark VM that ends itself (maintainer 2026-12-19): one
named ``provisa-bench-*``, labelled ``purpose=bench``, whose GCE max run duration deletes it, so it
still cannot outlive a limit of its own.

A suspend is not taken on trust. Google can accept one and then not do it (UNSUPPORTED_OPERATION,
hundreds of times from 2026-12-13 to 12-24, while the sandbox VM billed some 14 hours a day), so each
VM is watched until it is down; one that is still up is stopped, which ends its bill, and for the
next day it is stopped straight away.

Run by provisa-cost-guard.timer on the front door, apart from the proxy, so a fault in either leaves
the other working. ``--dry-run`` says what it would do and changes nothing.

stdlib only (python3.10 / ubuntu 22.04).
"""

import argparse
import datetime
import json
import logging
import ssl
import sys
import time
import urllib.request
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("cost-guard")

CONFIG_PATH = Path("/etc/provisa-front-door/cost-guard.json")
STATE_PATH = Path("/var/lib/provisa-cost-guard/state.json")
DAY = 24 * 3600
DOWN = ("SUSPENDED", "TERMINATED", "STOPPED")
# A demo request wakes the coordinator and the sandbox VM together, and the sandbox VM may be first.
WAKE_GRACE_SECONDS = 600
#: How long a suspend or stop may take before it has failed (a good suspend took 1 to 3 minutes).
DOWN_WAIT_SECONDS = 300.0
DOWN_POLL_SECONDS = 10.0
#: The state's key for the VMs whose suspend failed: name -> when. No VM name can hold a space.
REFUSED = "suspend refused"


def _token() -> str:
    request = urllib.request.Request(
        "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
        headers={"Metadata-Flavor": "Google"},
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read())["access_token"]


def compute_api(method: str, path: str) -> dict:
    request = urllib.request.Request(
        f"https://compute.googleapis.com/compute/v1/{path}",
        method=method,
        headers={"Authorization": f"Bearer {_token()}"},
    )
    if method == "POST":
        request.add_header("Content-Length", "0")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())


def engine_api(config: dict, method: str, path: str, body: dict | None = None) -> dict:
    """The engine cluster's Kubernetes API, as this VM's service account (gke.tf engine_stopper)."""
    request = urllib.request.Request(
        f"https://{config['engine_endpoint']}/apis/apps/v1/namespaces/{config['engine_namespace']}{path}",
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {_token()}",
            "Content-Type": "application/merge-patch+json",
        },
    )
    tls = ssl.create_default_context(cadata=config["engine_ca"])
    with urllib.request.urlopen(request, timeout=30, context=tls) as response:
        return json.loads(response.read())


def all_vms(project: str) -> list[dict]:
    """Every instance of the project, in every zone."""
    found: list[dict] = []
    page = ""
    while True:
        suffix = f"?pageToken={page}" if page else ""
        body = compute_api("GET", f"projects/{project}/aggregated/instances{suffix}")
        for scope in body["items"].values():
            found += scope.get("instances", [])
        page = body.get("nextPageToken", "")
        if not page:
            return found


def uptime(vm: dict, now: float) -> float:
    """Seconds since the VM last started or resumed (never resumed: no lastResumeTimestamp)."""
    up = [vm["lastStartTimestamp"]]
    if "lastResumeTimestamp" in vm:
        up.append(vm["lastResumeTimestamp"])
    return now - max(datetime.datetime.fromisoformat(t).timestamp() for t in up)


def ran(spans: list[list[float]], now: float) -> float:
    """Seconds of the spans [from, to] inside the last 24 hours."""
    return sum(max(0.0, end - max(start, now - DAY)) for start, end in spans)


def record(state: dict, name: str, up: float, now: float) -> list[list[float]]:
    """The VM's spans with the one it is in brought up to now. The span starts at the VM's own last
    start, so time it ran while this did not is counted too."""
    started = now - up
    spans = [s for s in state.get(name, []) if s[1] > now - DAY]
    # The same run as the last span's: its start, read back, differs only by the API's rounding.
    if spans and abs(spans[-1][0] - started) < 5:
        spans[-1][1] = now
    else:
        spans.append([started, now])
    state[name] = spans
    return spans


def take_down(path: str, verb: str, state: dict, now: float) -> bool:
    """Suspend or stop the VM at ``path`` and watch it until it is down; False if it stayed up."""
    name = path.rsplit("/", 1)[1]
    refused = state.setdefault(REFUSED, {})
    if verb == "suspend" and now - refused.get(name, 0.0) < DAY:
        verb = "stop"
    asked = time.time()
    compute_api("POST", f"{path}/{verb}")
    if went_down(path):
        return True
    vm = compute_api("GET", path)
    if vm["status"] == "RUNNING" and uptime(vm, time.time()) < time.time() - asked:
        return True  # it went down and a visitor has woken it since
    if verb == "suspend":
        refused[name] = now
        log.error("%s did not suspend in %.0fs; stopping it", name, DOWN_WAIT_SECONDS)
        compute_api("POST", f"{path}/stop")
        if went_down(path):
            return True
    log.error("%s is STILL UP and billing after a stop", name)
    return False


def went_down(path: str) -> bool:
    deadline = time.monotonic() + DOWN_WAIT_SECONDS
    while time.monotonic() < deadline:
        if compute_api("GET", path)["status"] in DOWN:
            return True
        time.sleep(DOWN_POLL_SECONDS)
    return False


def self_deleting_bench(vm: dict) -> bool:
    """A benchmark VM that GCE deletes at its own max run duration (maintainer 2026-12-19)."""
    scheduling = vm.get("scheduling", {})
    return (
        vm["name"].startswith("provisa-bench-")
        and vm.get("labels", {}).get("purpose") == "bench"
        and int(scheduling.get("maxRunDuration", {}).get("seconds", 0)) > 0
        and scheduling.get("instanceTerminationAction") == "DELETE"
    )


def decide(
    vm: dict, config: dict, state: dict, now: float, coordinator_down: bool
) -> tuple[str, str] | None:
    """What to do with a running VM: (Compute API verb, why), or None to leave it."""
    name = vm["name"]
    if name == config["front_door"] or "goog-gke-node" in vm.get("labels", {}):
        return None
    if self_deleting_bench(vm):
        return None
    up = uptime(vm, now)
    if name in config["daily_max_hours"]:
        limit = config["daily_max_hours"][name]
        hours = ran(record(state, name, up, now), now) / 3600
        if coordinator_down and up >= WAKE_GRACE_SECONDS:
            return "suspend", "the coordinator is down"
        if hours >= limit:
            return "suspend", f"ran {hours:.1f}h of the last 24h, limit {limit}h"
        return None
    limit = config["other_max_hours"]
    if up / 3600 >= limit:
        return "stop", f"up {up / 3600:.1f}h, limit {limit}h"
    return None


def stop_engines(config: dict, *, dry_run: bool) -> bool:
    """Scale every engine Deployment still wanting replicas to zero; False if any call failed."""
    ok = True
    for deployment in engine_api(config, "GET", "/deployments")["items"]:
        name = deployment["metadata"]["name"]
        if deployment["spec"]["replicas"] == 0:
            continue
        log.warning(
            "%sscale engine %s to zero: the coordinator is down", "would " if dry_run else "", name
        )
        if dry_run:
            continue
        try:
            engine_api(config, "PATCH", f"/deployments/{name}/scale", {"spec": {"replicas": 0}})
        except OSError as exc:
            log.error("scaling engine %s failed: %s", name, exc)
            ok = False
    return ok


def guard(config: dict, state: dict, now: float, *, dry_run: bool) -> bool:
    """Apply both rules to everything running; False if any call failed (the rest are still tried)."""
    ok = True
    vms = all_vms(config["project"])
    down = next(vm for vm in vms if vm["name"] == config["coordinator"])["status"] in DOWN
    if down:
        try:
            ok = stop_engines(config, dry_run=dry_run)
        except OSError as exc:
            log.error("listing the engines failed: %s", exc)
            ok = False
    for vm in vms:
        if vm["status"] != "RUNNING":
            continue
        verdict = decide(vm, config, state, now, down)
        if verdict is None:
            continue
        verb, why = verdict
        log.warning("%s%s %s: %s", "would " if dry_run else "", verb, vm["name"], why)
        if dry_run:
            continue
        zone = vm["zone"].rsplit("/", 1)[1]
        path = f"projects/{config['project']}/zones/{zone}/instances/{vm['name']}"
        try:
            ok = take_down(path, verb, state, now) and ok
        except OSError as exc:  # URLError and HTTPError among them
            log.error("%s %s failed: %s", verb, vm["name"], exc)
            ok = False
    return ok


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    state = json.loads(STATE_PATH.read_text(encoding="utf-8")) if STATE_PATH.exists() else {}
    ok = guard(config, state, time.time(), dry_run=args.dry_run)
    # Written beside and moved over, so a kill mid-write never leaves half a file.
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    beside = STATE_PATH.with_suffix(".new")
    beside.write_text(json.dumps(state), encoding="utf-8")
    beside.replace(STATE_PATH)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
