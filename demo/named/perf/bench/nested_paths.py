# Copyright (c) 2026 Kenneth Stott
# Canary: 7c5af964-5887-4a29-8ac7-e896f2f0b136
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""Where the time of a slower case goes, from the socket to the database and back (REQ-2404, as
amended 2026-12-13: wherever Provisa is the slower, what is in the path and whether it can become
compiled code).

``profile`` plays the case again under two sampling profilers: ``perf`` over the cgroup of the
product, which sees every thread and library, and ``py-spy`` in each worker, which says what the
Python threads run. ``breakdown`` puts both on one request: the CPU it takes in the product (read
from the cgroup) shared out to the steps by the samples, the statements' own time alone in
PostgreSQL, and what is left of the request, which is waiting. Each step has its language, and each
Python step the verdict of ``PYTHON_STEPS``: whether it can be compiled, as what, and what it
would save. Python that no row of that table names has no verdict, so the breakdown does not count
as complete (nested_report.py ``slower``).
"""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import re
import shutil
import subprocess
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

RUST, PYTHON, C, LINUX, POSTGRESQL = "Rust", "Python", "C", "Linux", "PostgreSQL"
WAITING = "waiting"
# The compiled path's own thread of a worker, and the threads it hands long answers to.
COMPILED_THREADS = ("provisa-http", "tokio-rt-worker")

_JSON = re.compile(r"json_encoder|itoa|ryu|dtoa")
_LIBPQ = re.compile(r"libpq")
_MEMORY = re.compile(r"^(libc[.-]|ld-|\[vdso\]|libpthread)")

JSON_STEP = "write the answer's JSON from the rows"
ADAPTER_STEP = "read the HTTP request, find the kept read, bind its values, send the answer"
ROWS_STEP = "send the statement and read its rows (libpq)"
MEMORY_STEP = "copy and allocate memory (libc), for the two Rust steps"
KERNEL_STEP = "sockets, wake-ups and memory pages (kernel)"
OBJECTS_STEP = "take the GIL and release Python objects on the compiled path's thread"
POLLING_STEP = "kernel threads that poll each uvloop event loop's io_uring queue"
OTHER_THREADS = "threads of libraries (gRPC, Flight, DuckDB) beside the requests"


@dataclass(frozen=True)
class PythonStep:
    """Python a request may run, by the source files it is in, and the verdict on it."""

    step: str
    files: re.Pattern[str]
    compiled_as: str  # what it can become: "Rust", "C (mypyc)", or "nothing"
    cheaper: str
    why: str


def _files(pattern: str) -> re.Pattern[str]:
    return re.compile(rf"(^|/)({pattern})")


BACKGROUND = "the event loop and the workers' background tasks"
# Less of the product's CPU than this may be Python that py-spy caught none of.
UNSEEN = 0.03

# Read from the innermost frame out: the first row that names a frame's file takes the sample.
PYTHON_STEPS = (
    PythonStep(
        "take each request's record off the audit queue, meter it and write it",
        _files(r"provisa/audit/"),
        "Rust",
        "Rust",
        "the queue is compiled already (rust/ops/audit); the writer's thread still wakes for it, "
        "with the audit log off too, and inserts from Python",
    ),
    PythonStep(
        "keep a read: compile it again with probe values to prove what may be bound",
        _files(r"provisa/api/http_graphql\.py"),
        "nothing",
        "fewer runs, not faster ones",
        "it runs once a document and worker; keeping one plan for every value of a limit or a "
        "date (perf/plan-per-shape) takes most of its runs away",
    ),
    PythonStep(
        "parse, validate and print the GraphQL document",
        _files(r"graphql/(language|validation|execution|utilities|type|pyutils)/|graphql/graphql"),
        "Rust",
        "Rust",
        "a Rust GraphQL parser reads the document in microseconds; graphql-core cannot be compiled "
        "with mypyc as it stands. A kept plan avoids it already",
    ),
    PythonStep(
        "rewrite and print SQL (sqlglot)",
        _files(r"sqlglot/"),
        "C (mypyc)",
        "C (mypyc)",
        "sqlglot ships compiled modules (sqlglotc); what is left here is the part that is not",
    ),
    PythonStep(
        "compile GraphQL to SQL, apply the role's rules, route",
        _files(r"provisa/(compiler|transpiler|security|federation|pgwire|core|cache/key)"),
        "C (mypyc)",
        "C (mypyc)",
        "typed Python over sqlglot's nodes: mypyc keeps one implementation; a Rust port would "
        "carry the whole compiler. A kept plan avoids it",
    ),
    PythonStep(
        "look up, read and write the response cache",
        _files(r"provisa/cache/|redis/|fakeredis/"),
        "Rust",
        "Rust",
        "the key is the kept plan's and the value is the answer's bytes: the compiled adapter can "
        "look it up before it runs the statement",
    ),
    PythonStep(
        "run the statement and stream its rows from Python",
        _files(r"provisa/executor/|psycopg|provisa/api/data/|provisa/_encoders|provisa/encoders"),
        "Rust",
        "Rust",
        "the compiled path does this step already (rust/ops/pgexec and the JSON encoder); the "
        "request has to be one it serves",
    ),
    PythonStep(
        "know the caller and its role",
        _files(r"provisa/auth/"),
        "Rust",
        "Rust",
        "the compiled path does this step already for every request it serves",
    ),
    PythonStep(
        "carry the HTTP request through the Python web server",
        _files(
            r"uvicorn/|starlette/|fastapi/|anyio/|httptools|pydantic|email/|http/|urllib/|json/|"
            r"provisa/api/|provisa/observability/|contextlib|typing_extensions"
        ),
        "Rust",
        "Rust",
        "the compiled listener (rust/ops/http_graphql) replaces it for every request it serves",
    ),
    PythonStep(
        "read and write the control plane",
        _files(r"sqlalchemy/|asyncpg/|provisa/control_plane"),
        "nothing",
        "no conversion",
        "background work, not on a request's path: reads of the model's version and settings",
    ),
    PythonStep(
        BACKGROUND,
        _files(
            r"asyncio/|uvloop|selectors|threading\.py|concurrent/|multiprocessing/|queue\.py|"
            r"opentelemetry/|^trace/__init__|logging/|apscheduler/|importlib|<frozen|weakref|runpy|"
            r"server_probe/|<string>|functools|contextvars|copy\.py|re/|ssl\.py|socket\.py"
        ),
        "nothing",
        "no conversion",
        "it wakes whether or not a request comes; the compiled path does not pass through it",
    ),
    PythonStep(
        "Python's standard library, for a caller the sample does not show",
        re.compile(r"^[a-z_]+\.py$"),
        "nothing",
        "no conversion",
        "helpers of the steps above: they go with the step that calls them",
    ),
)
NO_VERDICT = "Python with no verdict"

SETTLING = PythonStep(
    "give the compiled path's connections back and settle its log, meters and spans",
    _files(r"provisa/api/http_graphql\.py"),
    "Rust",
    "Rust",
    "the compiled path keeps the records already; a pool it owns would need no thread of Python's",
)
# What runs on a timer or on a message between workers, whatever files its innermost frames are in.
_TIMED = re.compile(
    r"provisa/scheduler/|graph_session_cache|flight/relay|platform_state/nodes|_Serving\._look"
)
_SETTLING = re.compile(r"_Serving\.(_tend|_settle)\b")

_FRAME = re.compile(r"\(([^()]+?)(?::\d+)?\)$")


def python_step(stack: str) -> PythonStep | None:
    """The step of one py-spy stack (``outer;...;inner``)."""
    if _TIMED.search(stack):
        return next(s for s in PYTHON_STEPS if s.step == BACKGROUND)
    if _SETTLING.search(stack):
        return SETTLING
    for frame in reversed(stack.split(";")):
        file = _FRAME.search(frame.strip())
        if file is None:
            continue
        for step in PYTHON_STEPS:
            if step.files.search(file.group(1)):
                return step
    return None


def read_spy(lines: Iterable[str]) -> Counter[str]:
    """py-spy's raw output as samples by step, with the unnamed stacks under ``NO_VERDICT``."""
    out: Counter[str] = Counter()
    for line in lines:
        stack, _, count = line.rstrip().rpartition(" ")
        if not stack:
            continue
        step = python_step(stack)
        name = step.step if step else f"{NO_VERDICT}: {stack.rsplit(';', 1)[-1]}"
        out[name] += int(count)
    return out


@dataclass(frozen=True)
class Sampled:
    thread: str
    library: str
    symbol: str
    count: int


def read_perf(lines: Iterable[str]) -> list[Sampled]:
    """``perf report -F sample,comm,dso,symbol -t '|'`` as samples."""
    out = []
    for line in lines:
        if not line.strip() or line.startswith("#"):
            continue
        count, thread, library, symbol = (part.strip() for part in line.split("|", 3))
        out.append(Sampled(thread, library, re.sub(r"^\[[.k]\] ", "", symbol), int(count)))
    return out


def compiled_step(s: Sampled) -> tuple[str, str]:
    """The step and language of a sample of the compiled path's thread."""
    if s.library.startswith("["):
        return (MEMORY_STEP, C) if s.library == "[vdso]" else (KERNEL_STEP, LINUX)
    if _LIBPQ.search(s.library):
        return ROWS_STEP, C
    if s.library.startswith("_encoders"):
        return (JSON_STEP, RUST) if _JSON.search(s.symbol) else (ADAPTER_STEP, RUST)
    if _MEMORY.search(s.library):
        return MEMORY_STEP, C
    return OBJECTS_STEP, C


def shares(samples: Iterable[Sampled], spied: Mapping[str, int]) -> dict[tuple[str, str], float]:
    """Each step's share of the product's CPU. The Python threads' part is told apart by what
    py-spy saw in them."""
    counted: Counter[tuple[str, str]] = Counter()
    python = 0
    for s in samples:
        if s.thread in COMPILED_THREADS:
            counted[compiled_step(s)] += s.count
        elif s.thread.startswith("iou-sqp"):
            counted[POLLING_STEP, LINUX] += s.count
        elif s.thread.startswith(("python", "uvicorn", "Thread-")):
            python += s.count
        else:
            counted[OTHER_THREADS, C] += s.count
    total = sum(counted.values()) + python
    if not total:
        raise ValueError("perf took no sample of the product")
    out = {key: n / total for key, n in counted.items()}
    seen = sum(spied.values())
    if not seen and python / total <= UNSEEN:
        return out | ({(BACKGROUND, PYTHON): python / total} if python else {})
    if python and not seen:
        raise ValueError("the Python threads used CPU and py-spy saw none of it")
    for name, n in spied.items():
        out[name, PYTHON] = python / total * n / seen
    return out


def verdict(step: str) -> dict[str, str] | None:
    for known in (*PYTHON_STEPS, SETTLING):
        if known.step == step:
            return {
                "compiled_as": known.compiled_as,
                "cheaper": known.cheaper,
                "why": known.why,
            }
    return None


def breakdown(
    mean_ms: float,
    cpu_ms: Mapping[str, float],
    by_step: Mapping[tuple[str, str], float],
    alone: Mapping[str, float],
    asks_database: bool = True,
) -> list[dict[str, Any]]:
    """The mean request's steps in milliseconds. ``alone`` is its statements' mean alone in
    PostgreSQL and the same with them prepared, whose difference is parsing and planning. A
    step's time is the CPU it holds; what a request takes beside the steps is waiting: for a CPU,
    a connection, a thread or the network. A statement that runs on two CPUs, or streams while
    the server encodes, overlaps the steps beside it, and then nothing is left for waiting."""
    steps = []
    for (name, language), share in sorted(by_step.items(), key=lambda kv: -kv[1]):
        ms = share * cpu_ms["product"]
        row: dict[str, Any] = {"step": name, "language": language, "ms": ms, "cpu_ms": ms}
        if language == PYTHON:
            row["verdict"] = verdict(name)
            row["saves_ms"] = ms if row["verdict"] and _converts(row["verdict"]) else 0.0
        steps.append(row)
    if not asks_database:  # answered from the response cache
        alone = {"mean_ms": 0.0, "prepared_mean_ms": 0.0}
    planning = max(0.0, alone["mean_ms"] - alone["prepared_mean_ms"])
    in_database = {"parse and plan the statement": planning}
    in_database["run the statement"] = alone["mean_ms"] - planning
    for name, ms in in_database.items():
        cpu = cpu_ms["postgresql"] * ms / alone["mean_ms"] if ms else 0.0
        steps.append({"step": name, "language": POSTGRESQL, "ms": ms, "cpu_ms": cpu})
    waiting = mean_ms - sum(s["ms"] for s in steps)
    steps.append({"step": WAITING, "language": "", "ms": max(0.0, waiting), "cpu_ms": 0.0})
    return steps


def settled(row: Mapping[str, Any], mix: str) -> dict[str, Any]:
    """A stored breakdown as the tables of today read it: Python that had no verdict when it was
    sampled takes the one its frame has now, and the statements of a mix take PostgreSQL's CPU
    for the requests that were played. (A few of its draws alone in PostgreSQL are not the mix:
    one long read among them moves their mean.)"""
    if "failed" in row:
        return dict(row)
    by: dict[tuple[str, str], dict[str, Any]] = {}
    database = sum(s["ms"] for s in row["steps"] if s["language"] == POSTGRESQL)
    for s in (dict(s) for s in row["steps"] if s["step"] != WAITING):
        if s["step"].startswith(NO_VERDICT):
            known = python_step(s["step"])
            if known is not None:
                s |= {"step": known.step, "verdict": verdict(known.step)}
                s["saves_ms"] = s["ms"] if _converts(s["verdict"]) else 0.0
        if row["form"] == mix and s["language"] == POSTGRESQL and database:
            s["ms"] = s["cpu_ms"] = s["ms"] / database * row["cpu_ms_per_request"]["postgresql"]
        held = by.setdefault((s["step"], s["language"]), s)
        if held is not s:
            for figure in ("ms", "cpu_ms", "saves_ms"):
                held[figure] += s[figure]
    waiting = max(0.0, row["mean_ms"] - sum(s["ms"] for s in by.values()))
    rest = {"step": WAITING, "language": "", "ms": waiting, "cpu_ms": 0.0}
    return dict(row) | {"steps": [*by.values(), rest]}


def _converts(said: Mapping[str, str]) -> bool:
    return said["compiled_as"] != "nothing"


def missing(steps: Sequence[Mapping[str, Any]]) -> list[str]:
    """What a breakdown lacks: steps in the database, a time on each, and a verdict on every
    Python step."""
    out = [f"{s['step']}: no time" for s in steps if s.get("ms") is None or "cpu_ms" not in s]
    if not any(s["language"] == POSTGRESQL for s in steps):
        out.append("no step in PostgreSQL")
    out += [
        f"{s['step']}: no verdict on compiling it"
        for s in steps
        if s["language"] == PYTHON and not s.get("verdict")
    ]
    return out


# --------------------------------------------------------------------------------------------
# The profilers
# --------------------------------------------------------------------------------------------

HERTZ = 997
SPY_HERTZ = 200


def tools() -> tuple[str, str]:
    found = shutil.which("perf"), shutil.which("py-spy")
    if not all(found):
        raise RuntimeError(f"the breakdown needs perf and py-spy on the host, found {found}")
    return str(found[0]), str(found[1])


class Profile:
    """One profiler over the product's cgroup for ``seconds``, beside a step that is playing:
    ``perf``, or py-spy in every process. They take turns: perf's samples are of a server nothing
    else disturbs. py-spy reads without stopping the process; a pause by ptrace sets the kernel's
    io_uring threads of every event loop spinning, which is no request's CPU."""

    def __init__(self, cgroup: Path, out: Path) -> None:
        self._perf, self._spy = tools()
        self._cgroup, self._out = cgroup, out
        self._data = out / "perf.data"
        self._running: list[subprocess.Popen[bytes]] = []
        self._raw: list[Path] = []

    def start_perf(self, seconds: float) -> None:
        group = str(self._cgroup.relative_to("/sys/fs/cgroup"))
        record = ["sudo", "-n", self._perf, "record", "-q", "-F", str(HERTZ), "-e", "cpu-clock"]
        record += ["-a", "-G", group, "-o", str(self._data), "--", "sleep", f"{seconds:.1f}"]
        self._running = [subprocess.Popen(record, stderr=subprocess.DEVNULL)]

    def start_spy(self, seconds: float) -> None:
        self._running, self._raw = [], []
        for pid in (self._cgroup / "cgroup.procs").read_text().split():
            raw = self._out / f"spy-{pid}.raw"
            raw.unlink(missing_ok=True)
            self._raw.append(raw)
            spy = ["sudo", "-n", self._spy, "record", "--pid", pid, "--rate", str(SPY_HERTZ)]
            spy += ["--nonblocking"]
            spy += ["--duration", str(max(1, round(seconds))), "--format", "raw", "-o", str(raw)]
            self._running.append(
                subprocess.Popen(spy, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            )

    def read_spy(self) -> Counter[str]:
        for p in self._running:
            p.wait()
        spied: Counter[str] = Counter()
        for raw in self._raw:
            if raw.exists():  # a worker that ran no Python in the window leaves no file
                spied.update(read_spy(raw.read_text().splitlines()))
                subprocess.run(["sudo", "-n", "rm", "-f", str(raw)], check=True)
        return spied

    def read_perf(self) -> list[Sampled]:
        for p in self._running:
            p.wait()
        if self._running[0].returncode:
            raise RuntimeError(f"perf record failed with exit code {self._running[0].returncode}")
        report = ["sudo", "-n", self._perf, "report", "-i", str(self._data), "--no-children"]
        report += ["--sort", "comm,dso,symbol", "-F", "sample,comm,dso,symbol", "-t", "|"]
        said = subprocess.run(
            [*report, "--stdio"], capture_output=True, text=True, check=True
        ).stdout
        subprocess.run(["sudo", "-n", "rm", "-f", str(self._data)], check=True)
        return read_perf(said.splitlines())
