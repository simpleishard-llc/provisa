# Copyright (c) 2026 Kenneth Stott
# Canary: 3cbb4d1b-9a52-42cf-ab45-3d2e45ca6ff5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""Every product uses every core it is given (REQ-2396, amended 2026-12-15).

Each product runs on the same cpuset (competitor_stack.CpuPlan), and uses all of it: automatically
where its runtime does so on its own (Hasura's GHC runtime with ``-N``, Constellation's), or by the
setting its own documentation gives (PostGraphile and Apollo Server: PM2 in cluster mode, one
instance a CPU, ``competitors/*/start.sh``, amended 2026-12-15 81c82cd1a7; Provisa: one worker
process a CPU). Before timing, a saturating warm-up proves it. ``Watch`` reads every task of the
product's cgroup from ``/proc/TGID/task/TID/stat`` while the warm-up runs: the CPU time each task
used and the logical CPU it ran on in each interval in which it used some. ``examine`` makes the
record by ``Profile.unit``. For a product that runs a process a CPU (``process``) the workers are its
processes: those busy, a twentieth of a CPU or more over the warm-up, and the CPUs they were seen on.
For a runtime that runs one process (``cpu``: GHC's, whose capabilities move between the OS threads
as calls into C block them, so no thread stands for a CPU) its time is put on the CPU each interval
ended on, and the workers are its CPUs; its capabilities are read back apart
(``ghc_capabilities``). ``require`` stops the run when a CPU of the cpuset had no busy worker on it,
naming the product and the CPU, or when fewer workers were busy than the product has CPUs: one event
loop that the scheduler moved over every CPU in turn is seen on each of them, yet uses one at a
time. A busy worker's task seen on a CPU outside
the cpuset (an io_uring polling thread, which the kernel may let run on any CPU) is kept in the record
and said in the cores line, by CPU and task name.

``line`` is the record as the line every report table gains (``under_tables``): the cpuset, whether
the product used it automatically or as configured, and the setting.
"""

# Requirements: REQ-2396

from __future__ import annotations

import ast
import os
import re
import threading
import time
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import TracebackType
from typing import Any

import competitor_check as cc

# A worker is busy when it used this share of one CPU over the warm-up, or more.
BUSY_SHARE = 0.05
# How often the tasks are read during the warm-up.
SAMPLE_S = 0.01


class CoresIdle(RuntimeError):
    """A product did not use every CPU it was given."""


# --------------------------------------------------------------------------------------------
# Reading the tasks
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Stat:
    """What one ``/proc/TID/stat`` says: the command, the state, the CPU ticks the task has used
    (user and system) and the logical CPU it last ran on."""

    comm: str
    state: str
    ticks: int
    processor: int


def parse_stat(text: str) -> Stat:
    """Field 2 is the command in parentheses, which may hold spaces and parentheses itself: the
    fields after it are split from its last ``)``. Field 3 is the state, 14 and 15 utime and stime,
    39 the processor."""
    head, _, rest = text.rpartition(") ")
    comm = head.partition(" (")[2]
    fields = rest.split()
    return Stat(comm, fields[0], int(fields[11]) + int(fields[12]), int(fields[36]))


@dataclass(frozen=True)
class Task:
    tid: int
    tgid: int
    stat: Stat


def _tgid(status: str) -> int:
    for line in status.splitlines():
        if line.startswith("Tgid:"):
            return int(line.split()[1])
    raise ValueError(f"a status with no Tgid line: {status[:200]!r}")


def read_tasks(cgroup: Path, proc: Path) -> dict[int, Task]:
    """Every thread of ``cgroup`` (its ``cgroup.threads``) as ``/proc`` has it now: its thread
    group from ``/proc/TID/status``, its own CPU time and CPU from ``/proc/TGID/task/TID/stat``
    (``/proc/TID/stat`` holds the whole group's time). A thread that ended between the listing and
    its reading has no entry left to read and is not in the result: it is not running, so it uses
    no CPU from here on."""
    out: dict[int, Task] = {}
    for word in (cgroup / "cgroup.threads").read_text().split():
        tid = int(word)
        try:
            tgid = _tgid((proc / word / "status").read_text())
            stat = parse_stat((proc / str(tgid) / "task" / word / "stat").read_text())
        except (FileNotFoundError, ProcessLookupError):
            continue
        out[tid] = Task(tid, tgid, stat)
    return out


@dataclass(frozen=True)
class Seen:
    """One task over the warm-up: the ticks it used and the CPUs it was seen running on."""

    tid: int
    tgid: int
    comm: str
    ticks: int
    cpus: frozenset[int]
    # the ticks it used in the intervals that ended with it last on each CPU
    per_cpu: tuple[tuple[int, int], ...] = ()


@dataclass
class _Held:
    tgid: int
    comm: str
    first: int
    last: int
    cpus: dict[int, int] = field(default_factory=dict)


class Watch:
    """The tasks of ``cgroup`` read every ``SAMPLE_S`` while the ``with`` block runs. A task is seen
    on a CPU when it used CPU since the reading before: the CPU it last ran on is one it ran on in
    that interval."""

    def __init__(self, cgroup: Path, proc: Path = Path("/proc"), every_s: float = SAMPLE_S) -> None:
        self.cgroup, self.proc, self.every_s = cgroup, proc, every_s
        self._held: dict[int, _Held] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._began = self._ended = 0.0
        self.samples = 0

    def sample(self) -> None:
        for tid, task in read_tasks(self.cgroup, self.proc).items():
            held = self._held.get(tid)
            if held is None:
                self._held[tid] = _Held(task.tgid, task.stat.comm, task.stat.ticks, task.stat.ticks)
                continue
            if task.stat.ticks > held.last:
                cpu = task.stat.processor
                held.cpus[cpu] = held.cpus.get(cpu, 0) + task.stat.ticks - held.last
            held.last = task.stat.ticks
            held.comm = task.stat.comm
        self.samples += 1

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.sample()
            self._stop.wait(self.every_s)

    def __enter__(self) -> Watch:
        self._began = time.monotonic()
        self.sample()
        self._thread = threading.Thread(target=self._loop, name="cores-watch", daemon=True)
        self._thread.start()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        assert self._thread is not None
        self._stop.set()
        self._thread.join()
        self.sample()
        self._ended = time.monotonic()

    @property
    def window_s(self) -> float:
        return self._ended - self._began

    def tasks(self) -> list[Seen]:
        return [
            Seen(
                tid,
                h.tgid,
                h.comm,
                h.last - h.first,
                frozenset(h.cpus),
                tuple(sorted(h.cpus.items())),
            )
            for tid, h in sorted(self._held.items())
        ]


# --------------------------------------------------------------------------------------------
# How each product uses its cores
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Profile:
    """``mode``: automatic (the product does so on its own) or configured (by ``setting``).
    ``unit``: what one worker is, a ``process`` or a ``cpu`` (its time on that CPU)."""

    mode: str
    setting: str
    unit: str


CONSTELLATION = Profile("automatic", "its runtime's own threads; no setting", "cpu")


def pm2_profile(instances: int, pool: int) -> Profile:
    """The Node servers (PostGraphile, Apollo Server) under PM2 in cluster mode: ``instances``
    processes sharing one port, each with a pool of ``pool`` connections."""
    return Profile(
        "configured",
        f"PM2 cluster mode (pm2-runtime, instances {instances} in pm2.config.cjs): {instances} "
        f"instances, one a CPU; pool {pool} each, {instances * pool} in all",
        "process",
    )


def provisa_profile(workers: int, pool: int) -> Profile:
    """Provisa's ``workers`` processes, each with a pool of ``pool`` connections to the source."""
    return Profile(
        "configured",
        f"PROVISA_WORKERS={workers}: one uvicorn worker process a CPU; pool {pool} each, "
        f"{workers * pool} in all",
        "process",
    )


def with_pool(profile: Profile, connections: int) -> Profile:
    """Hasura's ``profile`` with its one pool said in its setting (REQ-2396, amended 2026-12-15 by
    the lead): ``pool_settings.max_connections`` in its metadata."""
    return with_setting(profile, f"pool_settings.max_connections {connections}")


def with_setting(profile: Profile, said: str) -> Profile:
    """``profile`` with ``said`` after its setting: a product's pool beside how it uses its cores."""
    return replace(profile, setting=f"{profile.setting}; {said}")


def ghc_info(text: str) -> dict[str, str]:
    """The output of a GHC program's ``+RTS --info``: a Haskell list of string pairs, which reads
    as a Python literal."""
    return dict(ast.literal_eval(text.strip()))


def hasura_profile(info: Mapping[str, str], cpus: int) -> tuple[Profile, dict[str, str]]:
    """How Hasura's GHC runtime is given ``cpus`` capabilities, from its ``+RTS --info``: a bare
    ``-N`` among the options built into it is one capability a CPU of its affinity mask, which is
    the container's cpuset (automatic). Anything else is set by ``GHCRTS=-N<cpus>``, the
    environment variable GHC's runtime reads its options from, which comes after the built-in ones
    and so wins over them (configured). The environment to add is returned beside the profile."""
    if "thr" not in info["RTS way"]:
        raise CoresIdle(f"hasura's runtime is not threaded ({info['RTS way']}): it runs on one CPU")
    built_in = info.get("Flag -with-rtsopts", "")
    if "-N" in built_in.split():
        return Profile("automatic", f"GHC RTS -N, built in ({built_in})", "cpu"), {}
    said = f"built in: {built_in}" if built_in else "none built in"
    setting = f"GHCRTS=-N{cpus} (GHC RTS options {said})"
    return Profile("configured", setting, "cpu"), {"GHCRTS": f"-N{cpus}"}


def ghc_capabilities(text: str) -> int:
    """The capabilities a GHC program ran with, from the summary ``+RTS -s`` prints at its exit:
    ``TASKS: 6 (1 bound, 5 peak workers (5 total), using -N2)``."""
    found = re.search(r"using -N(\d+)", text)
    if found is None:
        raise ValueError(f"no 'using -N' in the runtime's summary: {text[-600:]!r}")
    return int(found.group(1))


def with_capabilities(profile: Profile, capabilities: int, cpus: int) -> Profile:
    """``profile`` with the capabilities read back said in its setting; other than ``cpus`` stops
    the run."""
    if capabilities != cpus:
        raise CoresIdle(
            f"hasura's runtime starts {capabilities} capabilities on its {cpus} CPUs "
            f"({profile.setting})"
        )
    said = f"{profile.setting}; {capabilities} capabilities, read back (+RTS -s)"
    return replace(profile, setting=said)


# --------------------------------------------------------------------------------------------
# The check
# --------------------------------------------------------------------------------------------


def cpuset_text(cpus: Iterable[int]) -> str:
    return ",".join(str(c) for c in sorted(cpus))


def examine(
    product: str,
    cpuset: Sequence[int],
    tasks: Iterable[Seen],
    window_s: float,
    profile: Profile,
    hz: int | None = None,
) -> dict[str, Any]:
    """The record of the warm-up: each worker (a process's tasks together, or a CPU with the time
    of every task put on it), the CPU seconds it used and the CPUs it was seen on; how many were busy, and the CPUs of ``cpuset``
    that no busy worker was seen on."""
    hz = hz or os.sysconf("SC_CLK_TCK")
    ticks: dict[int, int] = defaultdict(int)
    cpus: dict[int, set[int]] = defaultdict(set)
    names: dict[int, set[str]] = defaultdict(set)
    held = list(tasks)
    for t in held:
        if profile.unit == "cpu":  # every task's time, put on the CPU it ran on
            for cpu, used in t.per_cpu:
                ticks[cpu] += used
                cpus[cpu].add(cpu)
                names[cpu].add(t.comm)
            continue
        ticks[t.tgid] += t.ticks
        cpus[t.tgid] |= t.cpus
        names[t.tgid].add(t.comm)
    least = BUSY_SHARE * window_s * hz
    busy = [u for u in ticks if ticks[u] >= least]
    seen = set().union(*(cpus[u] for u in busy)) if busy else set()
    # the tasks of busy workers seen on a CPU the product was not given, by CPU
    outside: dict[str, list[str]] = defaultdict(list)
    for t in held:
        if profile.unit == "cpu" or t.tgid in busy:
            for cpu in sorted(t.cpus - set(cpuset)):
                outside[str(cpu)].append(t.comm)
    units = [
        {
            "id": u,
            "name": ",".join(sorted(names[u])),
            "cpu_s": ticks[u] / hz,
            "cpus": sorted(cpus[u]),
            "busy": u in busy,
        }
        for u in sorted(ticks, key=lambda u: -ticks[u])
    ]
    return {
        "product": product,
        "cpuset": cpuset_text(cpuset),
        "cpus": len(cpuset),
        "mode": profile.mode,
        "setting": profile.setting,
        "unit": profile.unit,
        "busy": len(busy),
        "idle": sorted(set(cpuset) - seen),
        "outside": {c: sorted(set(n)) for c, n in sorted(outside.items(), key=lambda i: int(i[0]))},
        "units": units,
        "window_s": window_s,
    }


def _counted(n: int, unit: str) -> str:
    if n == 1:
        return f"1 busy {unit}"
    return f"{n} busy {'processes' if unit == 'process' else unit + 's'}"


def require(record: Mapping[str, Any]) -> None:
    """Stop the run when the product left a CPU of its cpuset idle, by the product's name."""
    product, n, unit = record["product"], record["cpus"], record["unit"]
    idle, busy = record["idle"], _counted(record["busy"], unit)
    if idle:
        which = "CPU" if len(idle) == 1 else "CPUs"
        raise CoresIdle(
            f"{product} left {which} {cpuset_text(idle)} of its cpuset {record['cpuset']} idle in "
            f"the saturating warm-up: no busy {unit} of it ran there ({busy}, "
            f"{record['setting']})"
        )
    if record["busy"] < n:
        raise CoresIdle(
            f"{product} used {busy} for the {n} CPUs of its cpuset {record['cpuset']} in the "
            f"saturating warm-up: the others were idle ({record['setting']})"
        )


# --------------------------------------------------------------------------------------------
# The line under every table
# --------------------------------------------------------------------------------------------


def line(record: Mapping[str, Any]) -> str:
    said = (
        f"- Cores, {cc.LABEL[record['product']]}: CPUs {record['cpuset']} ({record['cpus']}); "
        f"{record['mode']}: {record['setting']}; {_counted(record['busy'], record['unit'])} "
        "in the warm-up"
    )
    outside = record["outside"]
    if outside:
        which = "CPU" if len(outside) == 1 else "CPUs"
        names = sorted({n for held in outside.values() for n in held})
        said += f"; also ran outside its cpuset: {which} {','.join(outside)} ({', '.join(names)})"
    return said


def of_part(part: Mapping[str, Any]) -> Mapping[str, Mapping[str, Any]]:
    """The cores a part of a run was proven on, by product."""
    return part["cores"]


def lines(records: Iterable[Mapping[str, Mapping[str, Any]]]) -> list[str]:
    """One line a product and cpuset over every part's records, in the products' order."""
    by: dict[tuple[str, str], str] = {}
    for held in records:
        for product, record in held.items():
            by.setdefault((product, record["cpuset"]), line(record))
    order = {p: i for i, p in enumerate(cc.PRODUCTS)}
    return [by[k] for k in sorted(by, key=lambda k: (order[k[0]], k[1]))]


def under_tables(out: Sequence[str], cores_lines: Sequence[str]) -> list[str]:
    """``out`` with ``cores_lines`` after each markdown table, a blank line before them; a table
    already followed by its own cores lines keeps those."""
    said: list[str] = []
    for i, text in enumerate(out):
        said.append(text)
        ends = text.startswith("|") and (i + 1 == len(out) or not out[i + 1].startswith("|"))
        if not ends:
            continue
        after = out[i + 1 : i + 3]
        if after[:1] == [""] and after[1:2] and after[1].startswith("- Cores, "):
            continue
        said += ["", *cores_lines]
    return said
