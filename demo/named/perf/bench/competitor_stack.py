# Copyright (c) 2026 Kenneth Stott
# Canary: 2210ee57-541f-41bd-a316-3c23e0f9d34f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The competitors' stack on one Linux host with cgroup v2 (the Spot VM), for the runs that time
them (competitor_timing.py, feature_cost.py).

The bench PostgreSQL with the TLC months loaded, Hasura, PostGraphile and Apollo in a compose
project, and Provisa on the host in a cgroup of its own, each on a whole-core set of its own side of
the split (``CpuPlan``). A candidate is started in a configuration (configurations.py), which names
what is on in it: ``Stack.bring_up`` starts it, or starts it again from nothing in another one.
Where OpenTelemetry is on, every candidate that exports sends to one no-op OTLP receiver
(noop_otlp_receiver.py), so it pays for its export and for nothing past the wire. Provisa's cache is
an external Redis server in a container of its own, with its own memory limit (maintainer
2026-12-22): not the embedded one, whose work would be charged to Provisa's cgroup. Redis and the
receiver run on the services cores (``CpuPlan.services``), outside every candidate's cgroup: whole
cores of their own with ``--service-cores``, else the system's core. ``Stack.prove_cores`` proves, in a
saturating warm-up before anything is timed, that a candidate uses every CPU of its cpuset
(cores.py): a CPU left idle stops the run.
"""

# Requirements: REQ-2396, REQ-2403

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import httpx
import psycopg2

import competitor_check as cc
import competitor_limits as cl
import competitor_volume as cv
import configurations as cf
import cores

PROJECT = "provisa-benchtiming"
# The servers that run on Node, each under PM2 in cluster mode, one instance a CPU (start.sh).
NODE_SERVERS = cl.NODE_SERVERS
# Above every connection of the largest step: 16 workers' reads, engines and control planes, and
# the pools of the Node servers' processes, one a CPU each (PM2 cluster mode).
MAX_CONNECTIONS = 1000
# The OTLP receiver's service: the stock Python image runs the bench's own script.
RECEIVER, RECEIVER_IMAGE, RECEIVER_PORT = "otlp", "python:3.12.12-alpine", 4318
# Provisa's external cache (maintainer 2026-12-22), as soak_local.py runs it.
REDIS, REDIS_IMAGE, REDIS_PORT = "redis", "redis:7.4-alpine", 6379


# --------------------------------------------------------------------------------------------
# The core split
# --------------------------------------------------------------------------------------------


def _cpu_list(text: str) -> tuple[int, ...]:
    cpus: list[int] = []
    for part in text.strip().split(","):
        lo, _, hi = part.partition("-")
        cpus.extend(range(int(lo), int(hi or lo) + 1))
    return tuple(sorted(cpus))


def physical_cores(siblings: Iterable[str]) -> list[tuple[int, ...]]:
    """The host's physical cores, each as its hyperthreads, from every logical CPU's
    ``topology/thread_siblings_list``."""
    return sorted({_cpu_list(s) for s in siblings})


def read_siblings() -> list[str]:
    root = Path("/sys/devices/system/cpu")
    return [
        (cpu / "topology" / "thread_siblings_list").read_text()
        for cpu in sorted(root.glob("cpu[0-9]*"))
    ]


@dataclass(frozen=True)
class CpuPlan:
    system: tuple[int, ...]
    postgresql: tuple[int, ...]
    product: tuple[int, ...]
    harness: tuple[int, ...]
    # Redis and the OTLP receiver: cores of their own, or the system's
    services: tuple[int, ...]


def cpu_plan(
    cores: Sequence[tuple[int, ...]],
    postgresql: int,
    product: int,
    harness: int,
    services: int = 0,
) -> CpuPlan:
    """Whole physical cores for each part, in core order: one for the system (docker, sshd), then
    PostgreSQL's, the product's, the services' (Redis and the OTLP receiver) and the load
    generator's. With no services cores, Redis and the receiver run on the system's core."""
    need = 1 + postgresql + product + services + harness
    if len(cores) < need:
        raise ValueError(f"the split needs {need} physical cores, the host has {len(cores)}")

    def take(start: int, n: int) -> tuple[int, ...]:
        return tuple(sorted(c for core in cores[start : start + n] for c in core))

    system = take(0, 1)
    return CpuPlan(
        system,
        take(1, postgresql),
        take(1 + postgresql, product),
        take(1 + postgresql + product + services, harness),
        take(1 + postgresql + product, services) if services else system,
    )


def cpuset_text(cpus: Sequence[int]) -> str:
    return ",".join(str(c) for c in sorted(cpus))


# --------------------------------------------------------------------------------------------
# Placing and reading the stack
# --------------------------------------------------------------------------------------------


def pinned_services(services: Mapping[str, Any], plan: CpuPlan) -> dict[str, Any]:
    """competitor_limits.compose_services pinned: PostgreSQL on its cores, every competitor on the
    product cores (the same memory limit is already set on each)."""
    pinned = json.loads(json.dumps(services))
    for name, svc in pinned["services"].items():
        cores = plan.postgresql if name == "postgresql" else plan.product
        svc["cpuset"] = cpuset_text(cores)
    return pinned


def _sudo_write(path: Path, value: str) -> None:
    subprocess.run(
        ["sudo", "-n", "tee", str(path)],
        input=value,
        text=True,
        check=True,
        stdout=subprocess.DEVNULL,
    )


def freeze(path: Path, frozen: bool) -> None:
    _sudo_write(path / "cgroup.freeze", "1" if frozen else "0")


def cgroup_affinities(path: Path) -> dict[int, tuple[int, ...]]:
    import psutil

    pids = [int(p) for p in (path / "cgroup.procs").read_text().split()]
    return {pid: tuple(sorted(psutil.Process(pid).cpu_affinity())) for pid in pids}


def check_placement(
    plan: CpuPlan,
    containers: Mapping[str, str],
    product_cgroups: Mapping[str, Path],
) -> dict[str, Any]:
    """Read every placement back: each container's cpuset, every Provisa process's affinity and
    the load generator's own. A mismatch stops the run."""

    def cpus(name: str) -> tuple[int, ...]:
        if name == "postgresql":
            return plan.postgresql
        return plan.services if name in (REDIS, RECEIVER) else plan.product

    want = {name: cpuset_text(cpus(name)) for name in containers}
    got: dict[str, Any] = {
        name: cl._docker("inspect", "-f", "{{.HostConfig.CpusetCpus}}", c).strip()
        for name, c in containers.items()
    }
    provisa = product_cgroups.get("provisa")  # absent while another candidate runs alone
    if provisa is not None:
        got["provisa_processes"] = {
            str(pid): cpuset_text(cpus) for pid, cpus in cgroup_affinities(provisa).items()
        }
        if not got["provisa_processes"]:
            raise RuntimeError("placement is not the plan: no Provisa process in its cgroup")
    got["harness"] = cpuset_text(sorted(os.sched_getaffinity(0)))
    wrong = [f"{n} on {got[n]}, want {w}" for n, w in want.items() if got[n] != w]
    product = cpuset_text(plan.product)
    wrong += [
        f"provisa pid {pid} on {cpus}, want {product}"
        for pid, cpus in got.get("provisa_processes", {}).items()
        if cpus != product
    ]
    if got["harness"] != cpuset_text(plan.harness):
        wrong.append(f"harness on {got['harness']}, want {cpuset_text(plan.harness)}")
    if wrong:
        raise RuntimeError("placement is not the plan: " + "; ".join(wrong))
    return got


def wait_healthy(container: str, timeout: float = 600.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        state = cl._docker("inspect", "-f", "{{.State.Health.Status}}", container).strip()
        if state == "healthy":
            return
        if time.monotonic() >= deadline:
            raise RuntimeError(f"{container} is {state} {timeout:.0f} s after its restart")
        time.sleep(0.25)


def wait_answers(url: str, headers: Mapping[str, str], timeout: float = 120.0) -> None:
    """Until ``url`` answers a GraphQL request: how a product whose image can run no health check
    (Constellation's holds its one binary) is known to be up."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            resp = httpx.post(
                url, json={"query": "{ __typename }"}, headers=dict(headers), timeout=5.0
            )
            seen = f"HTTP {resp.status_code}: {resp.text[:300]}"
            if resp.status_code == 200 and "errors" not in resp.json():
                return
        except httpx.HTTPError as exc:
            seen = f"{type(exc).__name__}: {exc}"
        if time.monotonic() >= deadline:
            raise RuntimeError(f"{url} does not answer after {timeout:.0f} s: {seen}")
        time.sleep(0.05)


def wait_workers(base_url: str, expected: int, timeout: float = 600.0) -> None:
    """Until Provisa's /health reports every worker ready (REQ-1900)."""
    deadline = time.monotonic() + timeout
    seen: Any = None
    while time.monotonic() < deadline:
        try:
            seen = httpx.get(f"{base_url}/health", timeout=5.0).json()["workers"]
        except httpx.HTTPError as exc:
            seen = f"{type(exc).__name__}: {exc}"
        if isinstance(seen, dict) and seen["expected"] == expected and seen["ready"] >= expected:
            return
        time.sleep(0.25)
    raise RuntimeError(f"Provisa has not every worker ready after {timeout:.0f} s: {seen}")


def host_facts(plan: CpuPlan) -> dict[str, Any]:
    cpuinfo = Path("/proc/cpuinfo").read_text()
    model = re.search(r"^model name\s*:\s*(.+)$", cpuinfo, re.M)
    if model is None:
        raise RuntimeError("/proc/cpuinfo names no CPU model")
    return {
        "cpu_model": model.group(1),
        "kernel": os.uname().release,
        "logical_cpus": os.cpu_count(),
        "plan": asdict(plan),
        "commit": subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            cwd=str(cc.PERF),
        ).stdout.strip(),
    }


# --------------------------------------------------------------------------------------------
# The stack
# --------------------------------------------------------------------------------------------


def receiver_service(port: int, plan: CpuPlan) -> dict[str, Any]:
    """The OTLP receiver beside the candidates, on the services cores: its work is no
    candidate's."""
    script = "noop_otlp_receiver.py"
    return {
        "image": RECEIVER_IMAGE,
        "command": ["python", f"/bench/{script}", str(RECEIVER_PORT), "--host", "0.0.0.0"],
        "volumes": [f"{Path(__file__).resolve().parent / script}:/bench/{script}:ro"],
        "ports": [f"127.0.0.1:{port}:{RECEIVER_PORT}"],
        "cpuset": cpuset_text(plan.services),
        "labels": {"com.provisa.benchlimits": "1"},
        "healthcheck": {
            "test": ["CMD-SHELL", f"wget -qO /dev/null http://127.0.0.1:{RECEIVER_PORT}/received"],
            "interval": "2s",
            "timeout": "5s",
            "retries": 30,
        },
    }


def redis_service(port: int, plan: CpuPlan, mem_limit: str) -> dict[str, Any]:
    """Provisa's external Redis (maintainer 2026-12-22): a container of its own on the services
    cores with its own memory limit, kept in memory only."""
    return {
        "image": REDIS_IMAGE,
        "command": ["redis-server", "--save", "", "--appendonly", "no"],
        "ports": [f"127.0.0.1:{port}:{REDIS_PORT}"],
        "cpuset": cpuset_text(plan.services),
        "mem_limit": mem_limit,
        "labels": {"com.provisa.benchlimits": "1"},
        "healthcheck": {"test": ["CMD", "redis-cli", "ping"], "interval": "2s", "retries": 30},
    }


def redis_env(port: int) -> dict[str, str]:
    """Provisa's environment for the external Redis: the embedded one is turned off, since the
    isolated server turns it on."""
    return {"PROVISA_REDIS_EMBEDDED": "0", "REDIS_URL": f"redis://127.0.0.1:{port}/0"}


def configured_services(
    services: Mapping[str, Any],
    confs: Iterable[cf.Configuration],
    extra_env: Mapping[str, Mapping[str, str]] | None = None,
) -> dict[str, Any]:
    """``services`` with the environment of each container's configuration set on it, and what
    ``extra_env`` adds to a product's."""
    out = json.loads(json.dumps(services))
    for conf in confs:
        if conf.product != "provisa":
            url = f"http://{RECEIVER}:{RECEIVER_PORT}"
            environment = out["services"][conf.product]["environment"]
            environment.update(cf.environment(conf, url))
            environment.update((extra_env or {}).get(conf.product, {}))
    return out


class Stack:
    """The stack of one run, up while the ``with`` block runs and removed after it."""

    def __init__(self, args: argparse.Namespace, postgresql_settings: Sequence[str] = ()) -> None:
        """``postgresql_settings`` are added after ``cl.PG_SETTINGS`` (the later of two wins)."""
        self.postgresql_settings = tuple(postgresql_settings)
        self.out = Path(args.out)
        self.out.mkdir(parents=True, exist_ok=True)
        self._args = args
        self.plan = cpu_plan(
            physical_cores(read_siblings()),
            args.postgresql_cores,
            args.product_cores,
            args.harness_cores,
            args.service_cores,
        )
        self.redis_mem_limit: str = args.redis_mem_limit
        self.workers: int = args.provisa_workers or len(self.plan.product)
        self._mem_bytes = cl.parse_bytes(args.mem_limit)
        self._compose_path = self.out / "docker-compose.timing.yml"
        self._compose = ["docker", "compose", "-p", PROJECT, "-f", str(self._compose_path)]
        self.ports: dict[str, int] = {}
        self.loaded: dict[str, Any] = {}
        self.confs: dict[str, cf.Configuration] = {}  # the candidates that are up
        # environment a run adds to a product's configuration (a connection budget)
        self.extra_env: dict[str, dict[str, str]] = {}
        # settings a run puts on Provisa's source (its connection pool), which every other
        # product's pool totals (pool_total)
        self.provisa_source: dict[str, Any] = {}
        self.urls: dict[str, str] = {}
        self.cgroups: dict[str, Path] = {}
        self.provisa_starts: list[float] = []
        # The federation engine Provisa starts with (raw_sources.py starts it on PostgreSQL).
        self.engine = "duckdb"
        # The services more_services adds, each given a port of its own as the stack comes up.
        self.more_names: tuple[str, ...] = ()
        self.hung_stops = 0  # of the Provisa servers already taken down or restarted
        self._server: Any = None
        # each candidate's cores as its last saturating warm-up proved them (cores.py)
        self.cores: dict[str, dict[str, Any]] = {}
        self._hasura_info: dict[str, str] | None = None
        self._hasura_image: str | None = None
        # the capabilities Hasura's runtime starts with on each cpuset it was given, read back
        self._hasura_capabilities: dict[str, int] = {}

    # ---- up and down
    def __enter__(self) -> Stack:
        import local_proof as lp
        import tlc
        from provisa.core.port_lease import lease_ports

        os.sched_setaffinity(0, self.plan.harness)
        names = ["postgresql", RECEIVER, REDIS, *cc.PRODUCTS, *self.more_names]
        self.ports = dict(zip(names, lease_ports(len(names)), strict=True))
        self._write_compose()
        try:
            self._up("postgresql", RECEIVER, REDIS)
            began = time.perf_counter()
            cache = Path(self._args.cache_dir).expanduser()
            self.loaded = tlc.load(self.dsn, cache, months=self._args.months)
            self.execute(cf.feature_sql())
            seconds = time.perf_counter() - began
            (self.out / "load.json").write_text(json.dumps(self.loaded | {"seconds": seconds}))
            lp.control_plane_on_stack({"bench-postgresql": self.ports["postgresql"]})
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        for path in self.cgroups.values():
            if path.exists():  # a container that died took its cgroup with it
                freeze(path, False)
        self._stop_provisa()
        logs = subprocess.run(
            [*self._compose, "logs", "--no-color", "--tail", "400"],
            capture_output=True,
            text=True,
            check=False,
        )
        (self.out / "compose.log").write_text(logs.stdout + logs.stderr)
        subprocess.run([*self._compose, "down", "-v", "--remove-orphans"], check=False)

    def _write_compose(self) -> None:
        import yaml

        services = pinned_services(cl.compose_services(self.ports, self._args.mem_limit), self.plan)
        for setting in self.postgresql_settings:
            services["services"]["postgresql"]["command"] += ["-c", setting]
        services["services"][RECEIVER] = receiver_service(self.ports[RECEIVER], self.plan)
        services["services"][REDIS] = redis_service(
            self.ports[REDIS], self.plan, self.redis_mem_limit
        )
        services["services"].update(self.more_services())
        self.adjust_services(services["services"])
        conf = self.confs.get("constellation")
        if conf is not None:
            services["services"]["constellation"]["volumes"] = [
                f"{self._constellation_metadata(conf)}:/metadata:ro"
            ]
        configured = configured_services(services, self.confs.values(), self.extra_env)
        for name in NODE_SERVERS:
            if name in configured["services"]:
                env = configured["services"][name]["environment"]
                env["BENCH_POOL_MAX"] = str(self.node_pool())
        constellation = configured["services"].get("constellation")
        if constellation is not None:
            env = constellation["environment"]
            url = env["HASURA_GRAPHQL_DATABASE_URL"]
            env["HASURA_GRAPHQL_DATABASE_URL"] = constellation_url(url, self.pool_total())
        hasura = configured["services"].get("hasura")
        if hasura is not None:
            _, env = self.hasura_cores(hasura["image"])
            hasura["environment"].update(env)
        self._compose_path.write_text(yaml.safe_dump(configured, sort_keys=False))

    def _up(self, *services: str, recreate: bool = False) -> None:
        import local_proof as lp

        again = ["--force-recreate", "--no-deps"] if recreate else []
        lp.run([*self._compose, "up", "-d", "--build", "--wait", *again, *services])

    # ---- every core it is given (REQ-2396, amended 2026-12-15)
    def hasura_cores(self, image: str | None = None) -> tuple[cores.Profile, dict[str, str]]:
        """How Hasura's runtime is given the product's CPUs: from its image's ``+RTS --info``
        (read once), automatic when its built-in options hold a bare ``-N``, else ``GHCRTS``; then
        its capabilities read back on the product's cpuset with that environment (once a cpuset).
        Capabilities other than the CPUs stop the run."""
        if self._hasura_image is None:
            if image is None:
                raise RuntimeError(
                    "Hasura's runtime has not been read: its compose file is unwritten"
                )
            said = subprocess.run(
                ["docker", "run", "--rm", "--entrypoint", "graphql-engine", image]
                + ["+RTS", "--info", "-RTS"],
                capture_output=True,
                text=True,
                check=True,
            )
            self._hasura_image = image
            self._hasura_info = cores.ghc_info(said.stdout)
            (self.out / "hasura-rts-info.json").write_text(json.dumps(self._hasura_info, indent=1))
        assert self._hasura_info is not None
        cpus = cpuset_text(self.plan.product)
        profile, env = cores.hasura_profile(self._hasura_info, len(self.plan.product))
        if cpus not in self._hasura_capabilities:
            setting = [a for k, v in env.items() for a in ("-e", f"{k}={v}")]
            said = subprocess.run(
                ["docker", "run", "--rm", "--cpuset-cpus", cpus, *setting]
                + ["--entrypoint", "graphql-engine", self._hasura_image]
                + ["version", "+RTS", "-s", "-RTS"],
                capture_output=True,
                text=True,
                check=True,
            )
            self._hasura_capabilities[cpus] = cores.ghc_capabilities(said.stdout + said.stderr)
        return cores.with_capabilities(
            profile, self._hasura_capabilities[cpus], len(self.plan.product)
        ), env

    def pool_total(self) -> int:
        """The connections every product holds to the database in all (REQ-2396, amended
        2026-12-15 by the lead): Provisa's per-worker pool times its workers."""
        return pool_total(self.workers, self.provisa_source)

    def node_pool(self) -> int:
        """The pool of each instance of a Node server (REQ-2396, amended 81c82cd1a7): its instances,
        one a CPU, hold together the pool Provisa's workers hold together."""
        total, instances = self.pool_total(), len(self.plan.product)
        pool, left = divmod(total, instances)
        if left or not pool:
            raise ValueError(
                f"Provisa's {total} connections are no whole pool for {instances} Node instances"
            )
        return pool

    def core_profile(self, product: str) -> cores.Profile:
        if product == "provisa":
            return cores.provisa_profile(self.workers, provisa_pool(self.provisa_source))
        if product == "hasura":
            return cores.with_pool(self.hasura_cores()[0], self.pool_total())
        if product == "constellation":
            return cores.with_setting(cores.CONSTELLATION, f"pool_max_conns {self.pool_total()}")
        return cores.pm2_profile(len(self.plan.product), self.node_pool())

    def prove_cores(self, product: str, load: Callable[[], Mapping[str, Any]]) -> dict[str, Any]:
        """Run ``load``, a saturating warm-up of ``product`` alone that says what it sent, while
        every task of its cgroup is read; stop the run when it left a CPU of its cpuset idle. The
        record is kept in ``cores``, written to ``cores.json`` before the check, and returned."""
        with cores.Watch(self.cgroups[product]) as watch:
            sent = load()
        record = cores.examine(
            product, self.plan.product, watch.tasks(), watch.window_s, self.core_profile(product)
        ) | {"warm_up": dict(sent)}
        self.cores[product] = record
        path = self.out / "cores.json"
        held = json.loads(path.read_text()) if path.exists() else []
        path.write_text(json.dumps([*held, record], indent=1))
        print(cores.line(record), flush=True)
        cores.require(record)
        return record

    def saturate(
        self,
        product: str,
        binary: Path,
        sent: Sequence[Any],
        seconds: float,
        limit_s: float | None = None,
        grace_s: float | None = None,
    ) -> dict[str, Any]:
        """``prove_cores`` over a warm-up of ``sent`` (``loadgen.Sent``) played in a loop for
        ``seconds`` by the load generator ``binary`` over eight connections a CPU of the product,
        64 at least; ``limit_s`` and ``grace_s`` as ``loadgen.play`` takes them (its own when
        None)."""
        import loadgen

        connections = max(64, 8 * len(self.plan.product))
        url = self.url(product)
        timing = {
            "limit_s": loadgen.LIMIT_S if limit_s is None else limit_s,
            "grace_s": loadgen.LIMIT_S if grace_s is None else grace_s,
        }

        def load() -> dict[str, Any]:
            row, _ = loadgen.play(binary, url, sent, connections, 0.0, seconds, {}, **timing)
            said = {k: row[k] for k in ("requests", "errors", "error_samples")}
            return said | {"connections": connections, "seconds": seconds}

        return self.prove_cores(product, load)

    # ---- the candidates
    def bring_up(self, conf: cf.Configuration) -> None:
        """Start ``conf.product`` in ``conf``, from nothing: a container is created again, Provisa
        gets a control plane of its own, so nothing of an earlier configuration is left in it."""
        self.stop(conf.product)
        self.confs[conf.product] = conf
        if conf.product == "provisa":
            self._start_provisa(conf)
        else:
            self._write_compose()
            if conf.product == "postgraphile" and conf.governed:
                self.execute(cf.restricted_sql())  # PostGraphile reads the grants at its start
            self._up(conf.product, recreate=True)
            self.urls[conf.product] = f"http://127.0.0.1:{self.ports[conf.product]}"
            self.cgroups[conf.product] = cl.container_cgroup(self.container(conf.product))
            if conf.product == "hasura":
                self._apply_hasura_metadata(conf)
            if conf.product == "constellation":
                wait_answers(self.url(conf.product), cc.headers_for(conf.product))
        self.placement()

    def stop(self, product: str) -> None:
        """Take ``product`` down; nothing to do when it is not up."""
        if product not in self.confs:
            return
        del self.confs[product], self.urls[product]
        self.cores.pop(product, None)  # a product brought up again is proven again; one never was
        if product == "provisa":
            self._stop_provisa()
        else:
            del self.cgroups[product]
            subprocess.run([*self._compose, "rm", "-sfv", product], check=True)

    def restart(self, product: str) -> None:
        """The same configuration, its process started again with nothing in its caches."""
        if product == "provisa":
            before = self._server.hung_stops
            self._time_provisa(lambda: self._server.restart(timeout=900))
            self.hung_stops += self._server.hung_stops - before
            self.placement()
        else:
            cl._docker("restart", self.container(product))  # noqa: SLF001
            if product == "constellation":
                wait_answers(self.url(product), cc.headers_for(product))
            else:
                wait_healthy(self.container(product))

    def url(self, product: str) -> str:
        return self.urls[product].rstrip("/") + cc.GRAPHQL_PATH[product]

    def container(self, name: str) -> str:
        return f"{PROJECT}-{name}-1"

    def containers(self) -> dict[str, str]:
        return {p: self.container(p) for p in self.confs if p != "provisa"}

    def placement(self) -> dict[str, Any]:
        containers = {
            n: self.container(n) for n in ("postgresql", REDIS, RECEIVER, *self.containers())
        }
        return check_placement(self.plan, containers, self.cgroups)

    def postgresql_cgroup(self) -> Path:
        return cl.container_cgroup(self.container("postgresql"))

    def postgresql_cpu_seconds(self) -> float:
        """PostgreSQL's CPU: the bench database's and Provisa's control plane's, one server."""
        return cl.Cgroup("postgresql", self.postgresql_cgroup()).read().cpu_s

    def service_cpu_seconds(self, name: str) -> float:
        """The CPU of ``REDIS`` or ``RECEIVER``, from its container's cgroup."""
        return cl.Cgroup(name, cl.container_cgroup(self.container(name))).read().cpu_s

    def service_memory(self) -> dict[str, dict[str, int]]:
        """PostgreSQL's, Redis's and the receiver's memory: the most each container has held since
        it started (cgroup v2 ``memory.peak``) and what it holds now."""
        out = {}
        for name in ("postgresql", REDIS, RECEIVER):
            path = cl.container_cgroup(self.container(name))
            out[name] = {
                "peak_bytes": int((path / "memory.peak").read_text()),
                "current_bytes": int((path / "memory.current").read_text()),
            }
        return out

    def services(self) -> dict[str, dict[str, str]]:
        """Redis and the receiver as the setup states them."""
        cpus = cpuset_text(self.plan.services)
        return {
            REDIS: {"image": REDIS_IMAGE, "cpuset": cpus, "mem_limit": self.redis_mem_limit},
            RECEIVER: {"image": RECEIVER_IMAGE, "cpuset": cpus, "script": "noop_otlp_receiver.py"},
        }

    def cpu_seconds(self, product: str) -> float:
        return cl.Cgroup(product, self.cgroups[product]).read().cpu_s

    def settle(self, product: str, window_s: float = 2.0, timeout: float = 600.0) -> None:
        """Until ``product`` uses under a tenth of its CPUs: what a start leaves to do in the
        background is no request's cost."""
        most = len(self.plan.product) / 10
        deadline = time.monotonic() + timeout
        while True:
            before, began = self.cpu_seconds(product), time.monotonic()
            time.sleep(window_s)
            used = (self.cpu_seconds(product) - before) / (time.monotonic() - began)
            if used < most:
                return
            if time.monotonic() >= deadline:
                raise RuntimeError(f"{product} still uses {used:.2f} CPUs after {timeout:.0f} s")

    def run_alone(self, product: str) -> None:
        """Freeze every other candidate that is up."""
        for name, path in self.cgroups.items():
            freeze(path, name != product)

    def thaw(self) -> None:
        for path in self.cgroups.values():
            freeze(path, False)

    def _constellation_metadata(self, conf: cf.Configuration) -> Path:
        """The metadata directory of ``conf``: the sources of Hasura's metadata in ``conf``."""
        stock = json.loads(cc.HASURA_METADATA.read_text())
        root = (self.out / f"constellation-metadata-{conf.name}").resolve()
        (root / "databases").mkdir(parents=True, exist_ok=True)
        text = cf.constellation_databases(cf.hasura_metadata(stock, conf.governed))
        (root / "databases" / "databases.yaml").write_text(text)
        return root

    def _apply_hasura_metadata(self, conf: cf.Configuration) -> None:
        stock = json.loads(cc.HASURA_METADATA.read_text())
        path = self.out / f"hasura-metadata-{conf.name}.json"
        metadata = cf.hasura_metadata(stock, conf.governed)
        # the same connections in all as Provisa's workers (REQ-2396, amended 2026-12-15)
        info = metadata["sources"][0]["configuration"]["connection_info"]
        info["pool_settings"] = {"max_connections": self.pool_total()}
        self.declare_hasura(metadata, conf)
        path.write_text(json.dumps(metadata, indent=2))
        cc.apply_hasura_metadata(self.urls["hasura"], metadata_file=path)

    def declare_hasura(self, metadata: dict[str, Any], conf: cf.Configuration) -> None:
        """What a run's own stack adds to Hasura's metadata before it is applied."""

    def declare_provisa(self, config: dict[str, Any], conf: cf.Configuration) -> None:
        """What a run's own stack adds to Provisa's config before the server starts."""

    def adjust_services(self, services: dict[str, Any]) -> None:
        """What a run's own stack changes in the compose services, by name, before they are
        written."""

    def more_services(self) -> dict[str, Any]:
        """The services of ``more_names`` a run's own stack adds to the compose project, by name;
        none is started with the stack."""
        return {}

    # ---- Provisa, on the host
    def _start_provisa(self, conf: cf.Configuration) -> None:
        import local_proof as lp
        import yaml

        perf = yaml.safe_load((lp.PERF / "config.yaml").read_text())
        config = self.out / f"provisa-{conf.name}.yaml"
        declared = cf.provisa_config(perf, conf)
        for source in declared["sources"]:
            source.update(self.provisa_source)
        self.declare_provisa(declared, conf)
        config.write_text(yaml.safe_dump(declared, sort_keys=False))
        self._server = lp._proof_server_class()(  # noqa: SLF001
            f"benchtiming{os.getpid()}",
            engine=self.engine,
            control_plane="own",
            config=str(config),
            env={
                "PROVISA_BENCH_POSTGRESQL_HOST": "localhost",
                "PROVISA_BENCH_POSTGRESQL_PORT": str(self.ports["postgresql"]),
                **cf.environment(conf, self.receiver_url),
                **redis_env(self.ports[REDIS]),
                **self.extra_env.get("provisa", {}),
            },
        )
        # Provisa as its load-test deployment runs it (start-ui-install.sh, PROVISA_WORKERS): one
        # worker process a product CPU, each on its own SO_REUSEPORT socket on the HTTP port, the
        # uvicorn supervisor on a unix socket nobody dials (REQ-1900). uvicorn reads UVICORN_*.
        self._server._extra_env.update(  # noqa: SLF001
            {
                "UVICORN_WORKERS": str(self.workers),
                # As the shipped launch waits on a busy worker (docker-compose.app.yml says why).
                "UVICORN_TIMEOUT_WORKER_HEALTHCHECK": "120",
                "UVICORN_UDS": str(self._supervisor_socket()),
                "PROVISA_WORKERS": str(self.workers),
                "PROVISA_HTTP_LISTEN": f"127.0.0.1:{self._server.http_port}",
            }
        )
        self._time_provisa(lambda: self._server.start(timeout=900))
        self.urls["provisa"] = self._server.base_url

    def _supervisor_socket(self) -> Path:
        return self.out / "provisa-supervisor.sock"

    def _time_provisa(self, begin: Callable[[], None]) -> None:
        """Run ``begin``, which starts the server, until every worker answers. The server starts
        inside Provisa's cgroup (``cl.join_cgroup``), so every process of it begins there: memory
        is charged to the cgroup a process is in when it takes it, and a worker forked before its
        parent was moved in stayed outside (the nested smoke of 2026-12-16, pool 10)."""
        # uvicorn with one worker dies of its signal before it removes its socket, and with more it
        # fails to bind over the file: "Address already in use"
        self._supervisor_socket().unlink(missing_ok=True)
        # a new launch id a start, so each start applies the config (REQ-1900)
        self._server._extra_env["PROVISA_LAUNCH_ID"] = str(uuid.uuid4())  # noqa: SLF001
        path = cl.make_cgroup(PROJECT, self._mem_bytes, cpuset_text(self.plan.product))
        self.cgroups["provisa"] = path
        self._server.launch_prefix = cl.join_cgroup(path)
        began = time.perf_counter()
        begin()
        wait_workers(self._server.base_url, self.workers)
        self.provisa_starts.append(time.perf_counter() - began)

    def _stop_provisa(self) -> None:
        if self._server is None:
            return
        cgroup = self.cgroups.pop("provisa", None)
        if cgroup is not None:
            freeze(cgroup, False)  # a frozen process does not take its signal
        self._server.stop_process()
        self._server = None

    # ---- what it holds, read
    @property
    def dsn(self) -> str:
        port = self.ports["postgresql"]
        return f"postgresql://provisa:provisa@127.0.0.1:{port}/provisa_bench"

    @property
    def receiver_url(self) -> str:
        return f"http://127.0.0.1:{self.ports[RECEIVER]}"

    def execute(self, sql: str) -> None:
        conn = psycopg2.connect(self.dsn)
        try:
            with conn, conn.cursor() as cur:
                cur.execute(sql)
        finally:
            conn.close()

    def vacuum(self) -> None:
        """Every table's statistics and visibility map, so no run pays for an earlier load."""
        conn = psycopg2.connect(self.dsn)
        conn.autocommit = True  # VACUUM runs in no transaction
        try:
            with conn.cursor() as cur:
                cur.execute("VACUUM ANALYZE")
        finally:
            conn.close()

    def rows(self, sql: str) -> list[dict[str, Any]]:
        conn = psycopg2.connect(self.dsn)
        try:
            with conn.cursor() as cur:
                cur.execute(sql)
                assert cur.description is not None
                names = [c.name for c in cur.description]
                return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]
        finally:
            conn.close()

    def traces_received(self) -> int:
        """The trace exports the OTLP receiver has had, whoever sent them."""
        return httpx.get(f"{self.receiver_url}/received", timeout=10.0).json()["/v1/traces"]

    def queries_logged(self, product: str) -> int:
        """The statements in ``product``'s query log: Provisa's audit rows, the others' lines."""
        if product == "provisa":
            return audit_rows(self._server.plane.url)
        logs = subprocess.run(
            ["docker", "logs", self.container(product)], capture_output=True, text=True, check=True
        )
        return (logs.stdout + logs.stderr).count('"type":"query-log"')

    def pools(self) -> dict[str, str]:
        """Each product's connections to the database, as the setup states them."""
        total, instances = self.pool_total(), len(self.plan.product)
        each = provisa_pool(self.provisa_source)
        node = (
            f"PM2 cluster mode: {instances} instances, pool {self.node_pool()} each, {total} in all"
        )
        return {
            "provisa": f"{self.workers} workers, pool {each} each, {total} in all",
            "hasura": f"pool_settings.max_connections {total}",
            **dict.fromkeys(NODE_SERVERS, node),
            "constellation": f"pool_max_conns {total} in its database URL",
        }

    def facts(self) -> dict[str, Any]:
        return host_facts(self.plan) | {
            "pools": self.pools(),
            "services": self.services(),
            "cores": dict(self.cores),
            "placement": self.placement(),
            "trip_rows": cv.trip_rows(self.dsn),
            "load": self.loaded,
        }


def constellation_url(url: str, connections: int) -> str:
    """Constellation's database URL with a pool of ``connections`` (REQ-2396, amended 2026-12-16:
    every product's pool, Constellation's included, is the same total). It reads Hasura's metadata
    but not its ``pool_settings``: its connector's pool is pgx's, which takes its size from
    ``pool_max_conns`` in the URL (nhost/constellation 0.8.2 refuses ``pool_max_conns=0`` as "too
    small", so the parameter is read)."""
    if "?" in url:
        raise ValueError(f"{url}: Constellation's database URL already has parameters")
    return f"{url}?pool_max_conns={connections}"


def provisa_pool(source: Mapping[str, Any]) -> int:
    """Each of Provisa's workers' pool to the source: the size a run gives it, or Provisa's own
    default for a source's pool."""
    from provisa.core.sync_pool import SOURCE_POOL_MAX

    return int(source.get("pool_max", SOURCE_POOL_MAX))


def pool_total(workers: int, source: Mapping[str, Any]) -> int:
    """Provisa's connections to the source in all: its per-worker pool times its workers."""
    return workers * provisa_pool(source)


def audit_rows(control_plane_url: str) -> int:
    """The rows of every org's query audit log in a Provisa control plane."""
    conn = psycopg2.connect(re.sub(r"^postgresql\+\w+:", "postgresql:", control_plane_url))
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT quote_ident(table_schema) FROM information_schema.tables "
                "WHERE table_name = 'query_audit_log'"
            )
            schemas = [r[0] for r in cur.fetchall()]
            if not schemas:
                raise RuntimeError("the control plane has no query audit log table")
            counts = []
            for schema in schemas:
                cur.execute(f"SELECT count(*) FROM {schema}.query_audit_log")
                counts += [n for (n,) in cur.fetchall()]
            return sum(counts)
    finally:
        conn.close()


def add_arguments(run: argparse.ArgumentParser) -> None:
    """The options of a run on the stack: what is loaded and how the host is split."""
    run.add_argument("--out", required=True)
    run.add_argument("--mem-limit", required=True, help="each product's memory limit, e.g. 16g")
    run.add_argument("--months", nargs="+", required=True, metavar="YYYY-MM")
    run.add_argument("--cache-dir", default="~/.cache/provisa-bench-tlc")
    run.add_argument("--postgresql-cores", type=int, default=2)
    run.add_argument("--product-cores", type=int, default=2)
    run.add_argument("--harness-cores", type=int, default=3)
    run.add_argument(
        "--service-cores",
        type=int,
        default=0,
        help="whole cores for Redis and the OTLP receiver (default: the system's core)",
    )
    run.add_argument("--redis-mem-limit", default="2g", help="the external Redis's memory limit")
    run.add_argument("--product", action="append", choices=cc.PRODUCTS)
    run.add_argument(
        "--provisa-workers",
        type=int,
        help="Provisa's worker processes (default: one a product CPU)",
    )
