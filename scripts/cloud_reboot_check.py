# Copyright (c) 2026 Kenneth Stott
# Canary: 0192f0e8-d151-4674-b16d-bfa5a851b6ec
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Check that cloud.provisa.dev came back by itself after a reboot of either machine (REQ-2006).

Read only: it opens no sandbox, restarts nothing and writes nothing on either machine. It asks
each published demo's status (GET <site>/public/demos/<name>/status, which opens nothing) until
every one says ready or the time runs out, then reads each machine over ``gcloud compute ssh``:
its systemd units, its app containers, and on the sandbox VM its demo stores. It exits 1 naming
everything that did not come back, 0 when all did.

The published demos are the repo's: both sandbox tiers' lists
(packaging/linux/demo-stores/*-tier-bundles) with ``published: true`` in their demo.yaml, the rule
terraform's sandbox VM applies.

Usage:
    .venv/bin/python scripts/cloud_reboot_check.py [--site URL] [--timeout SECONDS]
        [--coordinator NAME] [--sandbox NAME] [--zone ZONE] [--project PROJECT]
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

REPO = Path(__file__).resolve().parents[1]
BUNDLE_LISTS = ("sandbox-tier-bundles", "regions-tier-bundles")
POLL_S = 10.0
#: Where the sandbox VM keeps its demo bundles (packaging/linux/demo-stores/demo-stores.env), and
#: the demo image's record of their versions there (provisa.core.demo_image.RECORD).
BUNDLES_DIR = "/root/.provisa/sandbox-data/demo-bundles"
RECORD = "demo-image.json"


@dataclass(frozen=True)
class Machine:
    """One cloud VM: the units that must be active, those that must not have failed, and the app
    containers that must be running and not unhealthy."""

    name: str
    active: tuple[str, ...]
    not_failed: tuple[str, ...]
    containers: tuple[str, ...]
    demo_stores: bool = False


def machines(coordinator: str, sandbox: str) -> list[Machine]:
    return [
        Machine(
            coordinator,
            active=("docker.service", "provisa.service"),
            not_failed=(),
            containers=(
                "compose-provisa-1",
                "compose-provisa-ui-1",
                "compose-redis-1",
                "compose-minio-1",
            ),
        ),
        Machine(
            sandbox,
            active=("docker.service", "provisa.service"),
            # Oneshot (REQ-2006): inactive once it has started every demo's stores, failed when
            # one did not start.
            not_failed=("provisa-demo-stores.service",),
            containers=(
                "compose-provisa-sandbox-1",
                "compose-provisa-sandbox-regions-1",
                "compose-provisa-sandbox-regions-warehouse-1",
                "compose-region-pg-eu-1",
                "compose-region-pg-us-1",
            ),
            demo_stores=True,
        ),
    ]


def published_demos(repo: Path = REPO) -> list[str]:
    """Every demo either sandbox tier offers that is published, in the lists' order."""
    names: list[str] = []
    for listed in BUNDLE_LISTS:
        text = (repo / "packaging/linux/demo-stores" / listed).read_text()
        for name in (n.strip() for n in text.split(",")):
            if not name or name in names:
                continue
            demo_yaml = (repo / "demo/named" / name / "demo.yaml").read_text()
            if re.search(r"(?m)^published: true$", demo_yaml):
                names.append(name)
    return names


# -- the demos --------------------------------------------------------------------------------------

#: What GET <site>/public/demos/<name>/status answered: its HTTP status and its body.
Fetch = Callable[[str], tuple[int, str]]


def http_get(url: str) -> tuple[int, str]:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=60) as answer:
            return answer.status, answer.read().decode(errors="replace")
    except urllib.error.HTTPError as refused:
        return refused.code, refused.read().decode(errors="replace")
    except (urllib.error.URLError, TimeoutError, ConnectionError) as unreachable:
        return 0, f"unreachable: {unreachable}"


def is_ready(status: int, body: str) -> bool:
    if status != 200:
        return False
    try:
        answer = json.loads(body)
    except json.JSONDecodeError:
        return False
    return isinstance(answer, dict) and answer.get("ready") is True


def wait_for_demos(
    site: str,
    names: list[str],
    timeout_s: float,
    fetch: Fetch = http_get,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, str]:
    """Ask each demo's status until every one is ready or ``timeout_s`` has passed; the demos not
    ready, each with what its status last answered."""
    deadline = clock() + timeout_s
    waiting = {name: "not asked" for name in names}
    while True:
        for name in list(waiting):
            status, body = fetch(f"{site}/public/demos/{name}/status")
            if is_ready(status, body):
                del waiting[name]
                print(f"demo {name}: ready", flush=True)
            else:
                waiting[name] = f"HTTP {status}: {' '.join(body.split())[:300]}"
        if not waiting or clock() >= deadline:
            return waiting
        sleep(POLL_S)


# -- the machines -----------------------------------------------------------------------------------


def remote_command(machine: Machine) -> str:
    """The read-only shell the machine runs: one section per question, each line tab-separated."""
    units = " ".join((*machine.active, *machine.not_failed))
    lines = [
        "echo '## units'",
        f'for u in {units}; do printf \'%s\\t%s\\n\' "$u" "$(systemctl is-active "$u")"; done',
        "echo '## containers'",
        "sudo docker inspect -f "
        "'{{.Name}}\t{{.State.Status}}\t{{if .State.Health}}{{.State.Health.Status}}"
        "{{else}}-{{end}}\t{{.RestartCount}}' "
        f"{' '.join(machine.containers)} 2>/dev/null || true",
    ]
    if machine.demo_stores:
        lines += [
            "echo '## demo stores'",
            "sudo docker ps -a --filter label=com.provisa.demo.shared=true --format "
            "'{{.Names}}\t{{.State}}\t{{.Status}}\t"
            '{{.Label "com.docker.compose.project"}}\t{{.Label "com.provisa.demo.shared"}}\'',
            "sudo docker ps -a --filter label=com.provisa.demo --format "
            "'{{.Names}}\t{{.State}}\t{{.Status}}\t"
            '{{.Label "com.docker.compose.project"}}\t{{.Label "com.provisa.demo.shared"}}\'',
            "echo '## image'",
            # Root's: the bundles directory is under /root. The versions the stores were started
            # from: the demo image's record, as its demo stores unit copied it.
            f"sudo cat {BUNDLES_DIR}/{RECORD}",
        ]
    return "\n".join(lines)


@dataclass
class Report:
    """What one machine answered, section by section."""

    sections: dict[str, list[str]] = field(default_factory=dict)


def parse(output: str) -> Report:
    report = Report()
    current: list[str] | None = None
    for line in output.splitlines():
        if line.startswith("## "):
            current = report.sections.setdefault(line[3:].strip(), [])
        elif current is not None and line.strip():
            current.append(line.rstrip("\r"))
    return report


def machine_problems(machine: Machine, report: Report) -> list[str]:
    """Everything on ``machine`` that did not come back, each named."""
    problems: list[str] = []
    units = dict(line.split("\t", 1) for line in report.sections.get("units", []) if "\t" in line)
    for unit in machine.active:
        state = units.get(unit, "not reported")
        if state != "active":
            problems.append(f"{machine.name}: unit {unit} is {state}")
    for unit in machine.not_failed:
        state = units.get(unit, "not reported")
        if state == "failed":
            problems.append(f"{machine.name}: unit {unit} failed")
    seen: dict[str, list[str]] = {}
    for line in report.sections.get("containers", []):
        name, *rest = line.split("\t")
        seen[name.lstrip("/")] = rest
    for container in machine.containers:
        if container not in seen:
            problems.append(f"{machine.name}: container {container} does not exist")
            continue
        state, health, _restarts = (seen[container] + ["", "", ""])[:3]
        if state != "running":
            problems.append(f"{machine.name}: container {container} is {state}")
        elif health == "unhealthy":
            problems.append(f"{machine.name}: container {container} is unhealthy")
    if machine.demo_stores:
        problems += _demo_store_problems(machine.name, report)
    return problems


def served_versions(report: Report) -> dict[str, set[str]]:
    """Each demo's version the image's record names, as the machine printed it."""
    printed = "\n".join(report.sections.get("image", []))
    if not printed:
        return {}
    return {name: {version} for name, version in json.loads(printed)["demos"].items()}


def _demo_store_problems(machine: str, report: Report) -> list[str]:
    served = served_versions(report)
    problems: list[str] = []
    if not served:
        problems.append(
            f"{machine}: no {RECORD} in {BUNDLES_DIR}: the demo image's bundles are not there"
        )
    listed: set[str] = set()
    for line in report.sections.get("demo stores", []):
        container, state, status, project, shared = (line.split("\t") + [""] * 5)[:5]
        if container in listed:
            continue
        listed.add(container)
        if "unhealthy" in status or state == "restarting":
            problems.append(f"{machine}: demo store {container} is {status}")
        if shared == "true":
            # The shared stores are left running once a demo started them; every published demo
            # has been prepared by now.
            if state != "running":
                problems.append(f"{machine}: shared demo store {container} is {state}")
            continue
        version = _own_version(project, served)
        if version is not None and version[1] not in served.get(version[0], set()):
            problems.append(
                f"{machine}: demo store {container} is left from {version[0]} {version[1]}, "
                "a version nothing serves"
            )
    return problems


def _own_version(project: str, served: dict[str, set[str]]) -> tuple[str, str] | None:
    """The demo and version a demo's own compose project (provisa-demo-<name>-<version>) is of."""
    for name in sorted(served, key=len, reverse=True):
        prefix = f"provisa-demo-{name}-"
        if project.startswith(prefix):
            return name, project[len(prefix) :]
    return None


#: Runs the shell on a machine; what it printed.
Remote = Callable[[str, str], str]


def gcloud_remote(zone: str, project: str) -> Remote:
    def run(machine: str, command: str) -> str:
        done = subprocess.run(
            [
                "gcloud",
                "compute",
                "ssh",
                machine,
                "--zone",
                zone,
                "--project",
                project,
                "--command",
                command,
            ],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if done.returncode != 0:
            raise RuntimeError(
                f"ssh failed ({done.returncode}): {' '.join(done.stderr.split())[-300:]}"
            )
        return done.stdout

    return run


def check(
    site: str,
    timeout_s: float,
    names: list[str],
    targets: list[Machine],
    remote: Remote,
    fetch: Fetch = http_get,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Everything that did not come back: each demo not ready, then each machine's problems."""
    problems = [
        f"demo {name} not ready after {timeout_s:g}s: {last}"
        for name, last in wait_for_demos(site, names, timeout_s, fetch, clock, sleep).items()
    ]
    for machine in targets:
        try:
            output = remote(machine.name, remote_command(machine))
        except (RuntimeError, subprocess.TimeoutExpired) as unreachable:
            problems.append(f"{machine.name}: not read: {unreachable}")
            continue
        problems += machine_problems(machine, parse(output))
    return problems


def main(argv: list[str]) -> int:
    # The module's docstring, above: present wherever this script runs.
    parser = argparse.ArgumentParser(description=cast(str, __doc__).split("\n\n")[0])
    parser.add_argument("--site", default="https://cloud.provisa.dev")
    parser.add_argument("--timeout", type=float, default=1800.0)
    parser.add_argument("--coordinator", default="provisa-saas-coordinator")
    parser.add_argument("--sandbox", default="provisa-saas-sandbox")
    parser.add_argument("--zone", default="us-central1-a")
    parser.add_argument("--project", default="provisa-test-473")
    args = parser.parse_args(argv)
    names = published_demos()
    print(f"checking {len(names)} published demos at {args.site}", flush=True)
    problems = check(
        args.site.rstrip("/"),
        args.timeout,
        names,
        machines(args.coordinator, args.sandbox),
        gcloud_remote(args.zone, args.project),
    )
    for problem in problems:
        print(f"NOT BACK: {problem}", file=sys.stderr)
    if problems:
        return 1
    print("every published demo, unit and container came back")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
