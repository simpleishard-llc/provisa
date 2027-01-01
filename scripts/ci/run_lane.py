# Copyright (c) 2026 Kenneth Stott
# Canary: 141cb354-2666-496e-b9cf-511cf6417d5d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Run one CI lane, or one shard of it, of the container-backed suite.

The lanes are scripts/test-all's: each holds the tests whose session-provisioned services can live
together in one Docker host's memory. The large lanes are cut into file shards so each job fits a
runner and finishes in reasonable time; the shards partition the lane: each file runs in exactly
one shard. The core, isolated, bench and app lanes' shards are planned from each file's measured time
(lane_file_seconds.json, refreshed by lane_durations.py fold): as many shards as it takes for none
to hold more than its target (SHARD_TARGET_S), but never more than the runners a full run leaves
the lane (runner_share); a lane held to its share has its shards' target raised to what they hold
(shard_target_s). A core file that alone holds more than a core shard's
target runs in the core_long lane, a shard to itself. Every other lane is one fixed job, and a unit
test names one whose measured time is over 80 percent of its budget (overfull).

Usage: run_lane.py <lane> [--shard K/N] [extra pytest args...]
       run_lane.py --matrix <all | lane,lane,...>   (the CI suite matrix, as JSON)
"""

from __future__ import annotations

import argparse
import ast
import functools
import itertools
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

# The selectors scripts/test-all uses, by name. The base exclusions are folded in because a CLI -m
# replaces the ini addopts -m.
_BASE_NO_BENCH = (
    "not packaging and not cluster and not isolated and not requires_warehouse "
    "and not requires_vector and not demo_walk and not leak and not measure "
    "and not requires_alation"
)
_BASE = f"{_BASE_NO_BENCH} and not bench"
_KAFKA = "requires_kafka or requires_debezium"
_DATASTORE = "requires_elasticsearch or requires_sparql or requires_mongodb or requires_prometheus"
_HIVE_S3 = "requires_hive_s3"
# Container-backed paths. tests/unit runs in unit-tests.yml and is not repeated here.
_SUITE = ("tests/integration", "tests/steps")

# The longest one test may run in a lane. Generous: a heavy engine's provisioning happens inside its
# first test's setup.
TEST_TIMEOUT_S = 900
# How long before that bound a still-running test's stacks are written to the log.
STACKS_BEFORE_BOUND_S = 60
# The lane job's steps before and after its tests (setup, image cache, uploads), within its limit.
JOB_STEPS_S = 900


@dataclass(frozen=True)
class Lane:
    paths: tuple[str, ...]
    marker: str
    clear_addopts: bool = False
    ignore: tuple[str, ...] = ()
    #: The longest one test of the lane may run.
    bound: int = TEST_TIMEOUT_S


# ── Shards planned from measured time (REQ-1989) ───────────────────────────────────────────────
# Core 3/6 of release 509 never finished: every 6th file of the lane's paths gave it the three
# engine replays (text search, geometric, everyday functions), about 147 minutes of tests in a
# 150-minute job. A planned lane's files are dealt out by their measured seconds instead.
#: Seconds of test time per file of a lane, from its runs' junit (lane_durations.py fold).
DURATIONS = Path(__file__).with_name("lane_file_seconds.json")
#: What a file with no measurement is taken to cost: about the 90th percentile of the measured
#: core files (a new file's real time is folded in after its first run).
UNMEASURED_S = 120
#: The most measured test time a planned lane's shard is given. isolated, bench and app are planned
#: since their recorded time passed FIXED_SHARE of their budgets; each target keeps the budget the
#: lane had as a fixed one (60, 90 and 90 minutes, HEADROOM_S included).
SHARD_TARGET_S = {
    "core": 30 * 60,
    "core_long": 90 * 60,
    "isolated": 45 * 60,
    "bench": 75 * 60,
    "app": 75 * 60,
}
#: What a shard spends outside its test cases, so outside their junit times: pytest's start, its
#: collection and the session's own setup, 3 to 4 minutes in each core shard of runs 43237881694
#: and 43326911020. A shard's files hold its target less this.
SESSION_START_S = 5 * 60
#: The lanes whose measurements are another lane's: core_long runs core's selection.
MEASURED_AS = {"core_long": "core"}
#: A planned shard's lane budget (tests/lane_budget.py) is its target and this much more: a shard
#: that grows past it fails by name, with its durations, instead of running into its job limit.
HEADROOM_S = 15 * 60
#: The most of its budget a fixed lane's recorded time may take (overfull): one run of a lane has
#: been measured at 1.5 times another. A lane past it is given a SHARD_TARGET_S.
FIXED_SHARE = 0.8
#: The account's concurrent jobs: a full run's lanes must fit beside one another.
RUNNERS = 40
#: The warehouse lane's UI job, a job of a full run beside the live lanes themselves.
WAREHOUSE_UI_JOBS = 1
#: The order the planned lanes take the runners a full run leaves them: core_long's shards are its
#: files, one or two to a shard, and isolated, bench and app take two each, so they take theirs
#: first and core is packed into the rest.
PLANNED_ORDER = ("core_long", "isolated", "bench", "app", "core")


def measured_as(lane_name: str) -> str:
    """The lane whose measurements ``lane_name`` reads: its own, but for MEASURED_AS."""
    return MEASURED_AS[lane_name] if lane_name in MEASURED_AS else lane_name


def recorded_seconds(lane_name: str) -> dict[str, float]:
    """Each file's measured seconds in the lane whose selection ``lane_name`` runs."""
    return json.loads(DURATIONS.read_text())[measured_as(lane_name)]


def file_cost(file: str, seconds: dict[str, float]) -> float:
    """What the planner takes ``file`` to cost: its measured seconds, or UNMEASURED_S for a file
    not measured yet (REQ-1989). Every reader of the measurements takes a file's cost from here."""
    return seconds.get(file, UNMEASURED_S)


def capacity_s(lane_name: str) -> int:
    """The measured file time one shard of a planned lane holds: its target less its session start."""
    return SHARD_TARGET_S[lane_name] - SESSION_START_S


def _long_files() -> tuple[str, ...]:
    """The core files that alone hold more than a core shard can: core_long's."""
    seconds = recorded_seconds("core")
    return tuple(
        sorted(f for f, s in seconds.items() if s > capacity_s("core") and (REPO / f).is_file())
    )


CORE_LONG = _long_files()


# A demo's walk: its template built and its replicas landed, every tour step, then the close's
# grace and the reaper (scripts/ci/run_lane.py demo_walk).
DEMO_WALK_TIMEOUT_S = 3600

_CORE = f"{_BASE} and not ({_KAFKA} or requires_neo4j or {_DATASTORE}) and not e2e"
LANES: dict[str, Lane] = {
    "core": Lane(_SUITE, _CORE, ignore=CORE_LONG),
    "app": Lane(
        _SUITE,
        f"{_BASE} and not ({_KAFKA} or requires_neo4j or {_DATASTORE} or {_HIVE_S3}) and e2e",
    ),
    "hive_s3": Lane(_SUITE, f"{_BASE} and ({_HIVE_S3}) and e2e"),
    "kafka": Lane(_SUITE, f"{_BASE} and ({_KAFKA})"),
    "neo4j": Lane(_SUITE, f"{_BASE} and requires_neo4j and not ({_KAFKA})"),
    "datastores": Lane(_SUITE, f"{_BASE} and ({_DATASTORE}) and not ({_KAFKA} or requires_neo4j)"),
    # Every directory but tests/e2e, as test-all runs it: the isolated tests under tests/unit are
    # deselected by unit-tests.yml's addopts and run only here.
    # tests/smoke is the Smoke workflow's (REQ-1989): it needs the UI toolchain and a browser, which
    # no suite lane installs, and its own run keeps main startable.
    "isolated": Lane(
        ("tests",), "isolated", clear_addopts=True, ignore=("tests/e2e", "tests/smoke")
    ),
    "e2e": Lane(("tests/e2e",), "e2e and not cluster", clear_addopts=True),
    # REQ-2016: the tests that embed with a local sentence-transformers model (the vector extra,
    # with CPU-only torch): their own job installs it (scripts/ci/lanes/suite-prepare.sh vector), so no
    # other lane pays for torch.
    "vector": Lane(
        _SUITE,
        "requires_vector and not packaging and not cluster and not isolated "
        "and not requires_warehouse",
    ),
    "cluster": Lane(("tests/e2e/test_helm_minikube.py",), "cluster", clear_addopts=True),
    # REQ-2149: one server under a long mixed request loop and an org churn, its growth measured.
    # About half an hour, so it runs on demand and before a release, never in an "all" run (ON_DEMAND).
    "leak": Lane(_SUITE, "leak and not requires_warehouse", clear_addopts=True, bound=3600),
    # A measurement (the GraphQL explorer's query time): it says how long something takes, not
    # whether it works, so it runs only when named, never in an "all" run (ON_DEMAND).
    "measure": Lane(_SUITE, "measure and not requires_warehouse", clear_addopts=True),
    # REQ-1911: every benchmark feature end to end over the bench's own four sources (PostgreSQL,
    # ClickHouse, MongoDB, Neo4j) on a compose project of its own, which no other lane holds.
    "bench": Lane(_SUITE, f"{_BASE_NO_BENCH} and bench"),
    # Live cloud services: nightly and on demand, with the credentials from repo secrets. A live
    # test runs in CI only in a lane whose job declares its secrets and checks they are present
    # (integration-suite-lanes.yml), so what a lane runs is decided here, by marker, never by a
    # test skipping itself. The live Salesforce test is in no nightly lane: a cold run costs
    # about 2,450 API calls of an org allowed 15,000 a day. The live Microsoft 365 tests run only
    # in their own on-demand lane (microsoft_365), against the maintainer's tenant (maintainer
    # 2026-11-10); the warehouse lane, whose job holds no M365 secrets, leaves them out.
    # The live Google Workspace tests run only in their own on-demand lane (google_workspace),
    # against the maintainer's domain (maintainer 2026-11-26), never nightly.
    # The live QuickBooks test is in no CI lane at all: its sandbox company is the maintainer's own.
    # Nor is the live Shopify test: its dev store is the maintainer's own too.
    # Nor is the Purview end-to-end test: Purview is not tested against the real service (REQ-2119,
    # maintainer 2026-12-10), so no run creates or uses a Purview account.
    # Nor is the Alation end-to-end test: the project has no Alation instance yet (REQ-2330).
    "warehouse": Lane(
        ("tests/integration", "tests/steps"),
        "requires_warehouse and not requires_salesforce and not requires_athena and not requires_servicenow "
        "and not requires_microsoft_365 and not requires_google_workspace and not requires_quickbooks "
        "and not requires_shopify and not requires_polly_bakeoff and not requires_purview "
        "and not requires_alation",
        clear_addopts=True,
    ),
    # The live Salesforce org: on demand only (workflow_dispatch, include_salesforce), its own job.
    "salesforce": Lane(
        ("tests/integration", "tests/steps"), "requires_salesforce", clear_addopts=True
    ),
    # The live Amazon Athena account (REQ-1981): on demand only (include_athena), its own job.
    "athena": Lane(("tests/integration", "tests/steps"), "requires_athena", clear_addopts=True),
    # The live ServiceNow instance (REQ-1954): on demand only (include_servicenow), its own job.
    "servicenow": Lane(
        ("tests/integration", "tests/steps"), "requires_servicenow", clear_addopts=True
    ),
    # The live Microsoft 365 tenant (REQ-1923, REQ-1994): on demand only (include_microsoft_365),
    # its own job. The tests drive the loader directly, so the job runs them with no stack.
    "microsoft_365": Lane(
        ("tests/integration", "tests/steps"), "requires_microsoft_365", clear_addopts=True
    ),
    # The live Google Workspace domain (REQ-2280; maintainer 2026-11-26): on demand only
    # (include_google_workspace), its own job, like microsoft_365. A service account with
    # domain-wide delegation acts as the domain's test user; no stack is brought up.
    "google_workspace": Lane(
        ("tests/integration", "tests/steps"), "requires_google_workspace", clear_addopts=True
    ),
    # REQ-2006: a visitor's walk through one published demo, served from the bundle demo-bundles.yml
    # just built (PROVISA_TEST_DEMO_BUNDLES_DIR), before it is published: that job runs it with the
    # demo's node id. One test opens the demo's template, which lands its replicas first.
    "demo_walk": Lane(
        (
            "tests/integration/test_sandbox_visitor_walk.py",
            # REQ-2006: the supervised tier, two demos' bundles; run by a dispatch naming it.
            "tests/integration/test_sandbox_supervised.py",
        ),
        "demo_walk and not requires_warehouse",
        clear_addopts=True,
        bound=DEMO_WALK_TIMEOUT_S,
    ),
    # REQ-1989: the smoke check, run by smoke.yml on the branch a landing carries.
    "smoke": Lane(("tests/smoke",), "isolated", clear_addopts=True),
    # REQ-2012: Polly's model bake-off asks paid models real questions; on demand only, its own
    # workflow (polly-bakeoff.yml).
    "polly_bakeoff": Lane(
        ("tests/integration/test_polly_bakeoff_e2e.py",),
        "requires_polly_bakeoff",
        clear_addopts=True,
    ),
}
if CORE_LONG:
    # The core files a core shard cannot hold (job R509-T): core's own selection, in a lane of
    # their own with its own budget, until each is folded in under a core shard's target and
    # rejoins core.
    LANES["core_long"] = Lane(CORE_LONG, _CORE)


def lane_files(lane_name: str) -> list[str]:
    """Every test module the lane runs, sorted: its paths' files less its ignored ones, and, for a
    lane that runs only marked tests (isolated, bench, app), only the files that hold one."""
    lane = LANES[lane_name]
    return list(_selected_files(lane.paths, lane.ignore, lane.marker))


@functools.lru_cache(maxsize=None)
def _selected_files(
    paths: tuple[str, ...], ignore: tuple[str, ...], marker: str
) -> tuple[str, ...]:
    files = [f for f in test_files(paths) if not _under(f, ignore)]
    if _selected(marker, frozenset()):
        return tuple(files)  # it runs unmarked tests, so any file can hold one
    # A selected test carries a marker the expression asks for, so a file whose text marks nothing
    # with one holds none of the lane's tests, and is not parsed.
    asked = re.compile(rf"\bmark\.(?:{'|'.join(sorted(asked_markers(marker)))})\b")
    return tuple(
        f
        for f in files
        if asked.search((REPO / f).read_text())
        and any(_selected(marker, marks) for sets in test_markers(f).values() for marks in sets)
    )


def asked_markers(marker: str) -> set[str]:
    """The markers a ``-m`` expression asks for: its names under no ``not``."""
    found: set[str] = set()
    stack: list[ast.AST] = [ast.parse(marker, mode="eval")]
    while stack:
        node = stack.pop()
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            continue
        if isinstance(node, ast.Name):
            found.add(node.id)
        stack.extend(ast.iter_child_nodes(node))
    return found


def pack(files: list[str], seconds: dict[str, float], total: int) -> list[list[str]]:
    """``files`` dealt into ``total`` shards: longest first (equal times in path order), each to
    the shard with the least time so far (ties to the lower shard). A file with no measurement
    costs UNMEASURED_S. Each shard's files are in path order."""
    load = [0.0] * total
    shards: list[list[str]] = [[] for _ in range(total)]
    cost = {f: file_cost(f, seconds) for f in files}
    for f in sorted(files, key=lambda f: (-cost[f], f)):
        k = min(range(total), key=lambda i: (load[i], i))
        load[k] += cost[f]
        shards[k].append(f)
    return [sorted(s) for s in shards]


def shard_load(files: list[str], seconds: dict[str, float]) -> float:
    return sum(file_cost(f, seconds) for f in files)


def planned_shards(lane_name: str) -> int:
    """The fewest shards of the lane none of which holds more than it can (capacity_s): with its
    session start, no more than its target. A file that alone holds more cannot be planned: a core
    one goes to core_long (CORE_LONG); one over core_long's own capacity is refused, naming it.
    Never more than the lane's runner share: a full run fits the account's runners (RUNNERS), and
    a lane held to its share has its target raised to what its shards hold (shard_target_s)."""
    files, seconds = lane_files(lane_name), recorded_seconds(lane_name)
    target = capacity_s(lane_name)
    over = [f for f in files if file_cost(f, seconds) > target]
    if over:
        raise ValueError(
            f"lane {lane_name}: {', '.join(over)} alone hold(s) more than a shard's "
            f"{target // 60} minutes of tests"
        )
    total = max(1, -(-int(shard_load(files, seconds)) // target))
    while max(shard_load(s, seconds) for s in pack(files, seconds, total)) > target:
        total += 1
    return min(total, runner_share(lane_name))


def fixed_jobs() -> int:
    """The jobs of a full run beside the planned lanes' shards: every other suite lane "all" runs,
    the own jobs, every live lane and the warehouse lane's UI job."""
    unplanned = sum(
        shards
        for name, (shards, _) in SUITE.items()
        if name not in SHARD_TARGET_S and name not in ON_DEMAND
    )
    return unplanned + len(OWN_JOBS) + len(LIVE) + WAREHOUSE_UI_JOBS


def runner_share(lane_name: str) -> int:
    """The most shards a planned lane may take: the runners a full run leaves after the fixed jobs
    and the planned lanes before it (PLANNED_ORDER), less one for each planned lane after it. One
    that leaves a planned lane no runner is refused, naming it."""
    planned = [name for name in PLANNED_ORDER if name in LANES]
    free = RUNNERS - fixed_jobs()
    for name in planned[: planned.index(lane_name)]:
        free -= planned_shards(name)
    share = free - (len(planned) - planned.index(lane_name) - 1)
    if share < 1:
        raise ValueError(f"lane {lane_name}: a full run's other jobs take all {RUNNERS} runners")
    return share


def shard_target_s(lane_name: str) -> int:
    """The test time a planned lane's shard is given: its target (SHARD_TARGET_S), or, when the
    lane is held to its runner share and its shards hold more, their largest load and session
    start, in whole minutes."""
    files, seconds = lane_files(lane_name), recorded_seconds(lane_name)
    load = max(shard_load(s, seconds) for s in pack(files, seconds, planned_shards(lane_name)))
    held = SESSION_START_S + -(-int(load) // 60) * 60
    return max(SHARD_TARGET_S[lane_name], held)


def planned_timeout(lane_name: str) -> int:
    """A planned lane's job limit, minutes: its shard target and headroom (the lane budget), one
    test's bound, and the job's other steps."""
    return (shard_target_s(lane_name) + HEADROOM_S + TEST_TIMEOUT_S + JOB_STEPS_S) // 60


# The suite job's matrix: lane -> (file shards, timeout minutes), a fixed lane's here. cluster, warehouse and salesforce
# are their own jobs, not matrix entries. A planned lane's shards and limit come from its measured
# time and target (SHARD_TARGET_S), set where the module ends.
SUITE: dict[str, tuple[int, int]] = {
    "hive_s3": (1, 90),
    "kafka": (1, 90),
    "neo4j": (1, 90),
    "datastores": (1, 90),
    "e2e": (1, 120),
    "vector": (1, 90),
    "leak": (1, 75),
    "measure": (1, 60),
}

# Suite lanes a dispatch runs only when it names them: "all" leaves them out.
ON_DEMAND = ("leak", "measure")


# The lanes a dispatch of integration-suite.yml can run, beside the suite matrix: each its own job.
# A live lane runs only when the dispatch includes it (its include_<lane> input).
OWN_JOBS = ("cluster",)
LIVE = ("warehouse", "salesforce", "athena", "servicenow", "microsoft_365", "google_workspace")
# Lanes another workflow runs, with what they need that no integration-suite.yml dispatch has: a
# targeted run naming a test only they select is refused, saying where it runs.
ELSEWHERE = {
    "demo_walk": "demo-bundles.yml, against the demo bundle it has just built",
    "polly_bakeoff": "polly-bakeoff.yml",
    "smoke": "smoke.yml, where the UI toolchain and the browser are installed",
}

# Markers whose tests no CI lane runs, by the maintainer's choice (2026-11-10), each with where its
# tests run instead. The rule that every test has a lane (unselected) passes over a test carrying
# one of these, and over no other: a new test that no lane selects and none of these marks fails it.
NO_CI_LANE: dict[str, str] = {
    "packaging": "scripts/test-all, with TEST_ALL_PACKAGING=1 (its packaging lane)",
    "requires_quickbooks": "by hand, against the maintainer's own QuickBooks sandbox company",
    "requires_shopify": "by hand, against the maintainer's own Shopify dev store",
    "requires_fabric": "nowhere until the CI service principal has Admin on the Fabric workspace (maintainer 2026-11-11)",
    "requires_alation": "by hand, against an Alation instance (ALATION_* env): the project has none yet (REQ-2330)",
    "requires_purview": "nowhere: Purview is not tested against the real service (REQ-2119, maintainer 2026-12-10)",
}


def named_tests() -> list[str]:
    """The tests a targeted run names (PROVISA_LANE_TESTS: space-separated pytest node ids or
    files), or none for an ordinary run. A named file that does not exist is refused, so a typo
    cannot pass by running nothing."""
    named = os.environ.get("PROVISA_LANE_TESTS", "").split()
    missing = [t for t in named if not (REPO / t.split("::", 1)[0]).is_file()]
    if missing:
        raise ValueError(f"no such test file: {', '.join(missing)}")
    return named


# ── Which lanes select a named test ────────────────────────────────────────────────────────────
# Read from the test's source, never by collecting it: the plan job has only the standard library,
# and collecting tests/integration starts the test stack. A test's markers are its module's
# pytestmark, its class's and its own decorators'; a parameter marked with pytest.param(marks=...)
# -- in its own parametrize, or a fixture's params it uses -- is a variant of the test with those
# markers too. Each variant must be selected by a lane the run can run.


def _is_param(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "param"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "pytest"
    )


def _mark_names(node: ast.AST) -> set[str]:
    """The ``pytest.mark.<name>`` names under ``node``, but not those of a pytest.param's marks."""
    found: set[str] = set()
    stack = [node]
    while stack:
        current = stack.pop()
        if _is_param(current):
            continue
        if (
            isinstance(current, ast.Attribute)
            and isinstance(current.value, ast.Attribute)
            and current.value.attr == "mark"
            and isinstance(current.value.value, ast.Name)
            and current.value.value.id == "pytest"
        ):
            found.add(current.attr)
        stack.extend(ast.iter_child_nodes(current))
    return found


def _alternatives(marks: ast.AST) -> list[set[str]]:
    """The marker sets a pytest.param's ``marks=`` can be: each branch of a conditional."""
    if isinstance(marks, ast.IfExp):
        return _alternatives(marks.body) + _alternatives(marks.orelse)
    return [_mark_names(marks)]


def _values_variants(values: ast.AST) -> list[set[str]]:
    """The extra marker sets of a parametrize's or a fixture's values: one per distinct marking.
    An empty set is a value with no markers of its own."""
    variants: list[set[str]] = []
    elements = values.elts if isinstance(values, (ast.List, ast.Tuple)) else None
    params = [n for n in ast.walk(values) if isinstance(n, ast.Call) and _is_param(n)]
    for param in params:
        marked = [k.value for k in param.keywords if k.arg == "marks"]
        variants += _alternatives(marked[0]) if marked else [set()]
    if elements is not None and any(not _is_param(e) for e in elements):
        variants.append(set())
    if not params:
        variants.append(set())
    unique: list[set[str]] = []
    for v in variants:
        if v not in unique:
            unique.append(v)
    return unique


def _decorator_call(node: ast.AST, attr: str) -> ast.Call | None:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr == attr:
            return node
    return None


def _parametrize_variants(
    func: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[list[list[set[str]]], set[str]]:
    """Each parametrize decorator's value variants, and the argument names they parametrize: a
    parametrized argument is the parameter's value, not a fixture of that name."""
    axes: list[list[set[str]]] = []
    argnames: set[str] = set()
    for deco in func.decorator_list:
        call = _decorator_call(deco, "parametrize")
        if call is None or len(call.args) < 2:
            continue
        axes.append(_values_variants(call.args[1]))
        names = call.args[0]
        if isinstance(names, ast.Constant) and isinstance(names.value, str):
            argnames |= {n.strip() for n in names.value.split(",")}
        elif isinstance(names, (ast.List, ast.Tuple)):
            argnames |= {
                e.value
                for e in names.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)
            }
    return axes, argnames


def _fixture_params(module: ast.Module) -> tuple[dict[str, list[set[str]]], dict[str, list[str]]]:
    """Each module fixture's param variants (if it has params) and the fixtures it takes."""
    variants: dict[str, list[set[str]]] = {}
    takes: dict[str, list[str]] = {}
    for node in module.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for deco in node.decorator_list:
            call = _decorator_call(deco, "fixture")
            named = isinstance(deco, ast.Attribute) and deco.attr == "fixture"
            if call is None and not named:
                continue
            takes[node.name] = [a.arg for a in node.args.args]
            params = [k.value for k in (call.keywords if call else []) if k.arg == "params"]
            if params:
                variants[node.name] = _values_variants(params[0])
    return variants, takes


def _combine(base: set[str], axes: list[list[set[str]]]) -> list[frozenset[str]]:
    combos = []
    for picked in itertools.product(*axes) if axes else [()]:
        combo = frozenset(base.union(*picked))
        if combo not in combos:
            combos.append(combo)
    return combos


def test_markers(path: str) -> dict[str, list[frozenset[str]]]:
    """The tests of the module at ``path`` (``path::name`` or ``path::Class::name``), each with
    the marker sets its variants run with. A module that defines no test function of its own (a
    pytest-bdd steps module: its scenarios are generated) is one test, ``path``."""
    module = ast.parse((REPO / path).read_text(), filename=path)
    module_marks: set[str] = set()
    for node in module.body:
        if isinstance(node, (ast.Assign, ast.AugAssign)):
            targets_ = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in targets_):
                module_marks |= _mark_names(node.value)
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Attribute)
            and isinstance(node.value.func.value, ast.Name)
            and node.value.func.value.id == "pytestmark"
        ):
            module_marks |= _mark_names(node.value)
    fixture_variants, takes = _fixture_params(module)

    def used(names: list[str]) -> list[str]:
        seen: list[str] = []
        stack = list(names)
        while stack:
            name = stack.pop()
            if name in seen or name not in takes:
                continue
            seen.append(name)
            stack.extend(takes[name])
        return seen

    def variants(
        func: ast.FunctionDef | ast.AsyncFunctionDef, outer: set[str]
    ) -> list[frozenset[str]]:
        base = module_marks | outer | set().union(*map(_mark_names, func.decorator_list))
        axes, parametrized = _parametrize_variants(func)
        args = [a.arg for a in func.args.args if a.arg not in parametrized]
        axes += [fixture_variants[f] for f in used(args) if f in fixture_variants]
        return _combine(base, axes)

    tests: dict[str, list[frozenset[str]]] = {}
    for node in module.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test"
        ):
            tests[f"{path}::{node.name}"] = variants(node, set())
        if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            class_marks = set().union(*map(_mark_names, node.decorator_list))
            for item in node.body:
                if isinstance(item, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == "pytestmark" for t in item.targets
                ):
                    class_marks |= _mark_names(item.value)
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                    item.name.startswith("test")
                ):
                    tests[f"{path}::{node.name}::{item.name}"] = variants(item, class_marks)
    if not tests:
        tests[path] = [frozenset(module_marks)]
    return tests


def selects(lane_name: str, marks: frozenset[str]) -> bool:
    """Whether the lane's ``-m`` expression selects a test carrying ``marks``."""
    return _selected(LANES[lane_name].marker, marks)


def _selected(expression: str, marks: frozenset[str]) -> bool:
    class _Marks(dict):
        def __missing__(self, name: str) -> bool:
            return name in marks

    return bool(eval(expression, {"__builtins__": {}}, _Marks()))  # noqa: S307 - LANES' own


def _in_lane(lane_name: str, path: str) -> bool:
    lane = LANES[lane_name]
    return _under(path, lane.paths) and not _under(path, lane.ignore)


def routes(runnable: tuple[str, ...]) -> dict[str, list[str]]:
    """For a targeted run: each lane of ``runnable`` that selects a named test, with the named
    tests it runs. A named test of which a variant no runnable lane selects is refused, naming
    the test, its markers and the lanes that would select it."""
    planned: dict[str, list[str]] = {}
    unrunnable: list[str] = []
    for name in named_tests():
        path, _, rest = name.partition("::")
        found = test_markers(path)
        if rest:
            wanted = f"{path}::{rest.split('[', 1)[0]}"
            chosen = {k: v for k, v in found.items() if k == wanted or k.startswith(wanted + "::")}
            if not chosen and path in found:  # a steps module: its scenarios are generated
                chosen = found
            if not chosen:
                raise ValueError(f"no such test: {name}")
        else:
            chosen = found
        for test, marker_sets in chosen.items():
            for marks in marker_sets:
                lanes = [lane for lane in LANES if _in_lane(lane, path) and selects(lane, marks)]
                here = [lane for lane in lanes if lane in runnable]
                if not here:
                    need = (
                        ", ".join(
                            f"{lane} (run by {ELSEWHERE[lane]})" if lane in ELSEWHERE else lane
                            for lane in lanes
                        )
                        if lanes
                        else "no lane at all"
                    )
                    unrunnable.append(
                        f"{test} [{', '.join(sorted(marks)) or 'no markers'}] needs {need}"
                    )
                for lane in here:
                    if name not in planned.setdefault(lane, []):
                        planned[lane].append(name)
    if unrunnable:
        raise ValueError(
            "a targeted run must run every test it names; this one cannot run:\n  "
            + "\n  ".join(unrunnable)
            + "\n(a live lane runs when the dispatch includes it: include_<lane>)"
        )
    return planned


def unselected() -> list[str]:
    """Every test under the suite's paths (one variant of it) that no lane selects, with its
    markers: such a test runs in no CI job at all. A lane another workflow runs (ELSEWHERE) is a
    lane, so its tests are selected. A variant carrying a NO_CI_LANE marker runs elsewhere by
    choice, and is not named."""
    found = []
    for path in test_files(_SUITE):
        for test, marker_sets in test_markers(path).items():
            for marks in marker_sets:
                if marks & NO_CI_LANE.keys():
                    continue
                if not any(_in_lane(lane, path) and selects(lane, marks) for lane in LANES):
                    found.append(f"{test} [{', '.join(sorted(marks)) or 'no markers'}]")
    return found


def runnable_lanes() -> tuple[str, ...]:
    """The lanes a targeted run may route to: every suite lane and own job, whatever lanes the
    dispatch listed (it routes each named test to the lanes that select it), and each live lane
    the dispatch includes (PROVISA_INCLUDE_LIVE, comma-separated)."""
    included = [n.strip() for n in os.environ.get("PROVISA_INCLUDE_LIVE", "").split(",")]
    return (*SUITE, *OWN_JOBS, *(lane for lane in LIVE if lane in included))


def matrix(selection: str) -> dict:
    """The suite matrix for ``selection``: "all", or comma-separated lane names. A name that is
    no lane is refused, so a typo cannot dispatch an empty run that reports green. A targeted run
    (named_tests) is routed instead: each lane that selects a named test runs it, whatever lanes
    were listed, as one job, or in a planned lane as the fewest shards its named tests' measured
    time fits (targeted_shards); one naming a test no lane it can run selects is refused (routes). An untargeted "all" is refused while a test under the suite's
    paths is selected by no lane (unselected): it would pass by never running."""
    names = [n.strip() for n in selection.split(",") if n.strip()]
    targeted = bool(named_tests())
    if names == ["all"]:
        names = [name for name in SUITE if name not in ON_DEMAND]
        orphans = [] if targeted else unselected()
        if orphans:
            raise ValueError(
                "these tests are selected by no lane, so no CI run runs them:\n  "
                + "\n  ".join(orphans)
                + "\n(give each a lane in run_lane.py LANES, or, where the maintainer has chosen"
                " that it runs outside CI, a marker of NO_CI_LANE)"
            )
    if "core" in names and "core_long" in LANES and "core_long" not in names:
        # core_long is the core lane's own files that a core shard cannot hold: naming core runs
        # all of core.
        names.append("core_long")
    unknown = [n for n in names if n not in LANES]
    if unknown:
        raise ValueError(f"no such lane: {', '.join(unknown)}; lanes: {', '.join(sorted(LANES))}")
    include = []
    if targeted:
        routed = routes(runnable_lanes())
        names = [name for name in SUITE if name in routed]
    for name in names:
        if name not in SUITE:
            continue
        shards, timeout = SUITE[name]
        if targeted:
            shards = len(targeted_shards(name, routed[name]))
        if shards == 1:
            include.append({"lane": name, "shard": "", "timeout": timeout})
        else:
            include += [
                {"lane": name, "shard": f"{k}/{shards}", "timeout": timeout}
                for k in range(1, shards + 1)
            ]
    return {"include": include}


def test_files(paths: tuple[str, ...]) -> list[str]:
    """Every test module under ``paths``, sorted (pytest's own file patterns)."""
    found: set[str] = set()
    for path in paths:
        root = REPO / path
        if root.is_file():
            found.add(path)
            continue
        for pattern in ("test_*.py", "steps_*.py"):
            for f in root.rglob(pattern):
                found.add(str(f.relative_to(REPO)))
    return sorted(found)


def shard(files: list[str], index: int, total: int) -> list[str]:
    """Shard ``index`` (1-based) of ``total``: every total-th file starting at index-1."""
    if not 1 <= index <= total:
        raise ValueError(f"shard {index}/{total} is out of range")
    return files[index - 1 :: total]


def targeted_shards(lane_name: str, named: list[str]) -> list[list[str]]:
    """A targeted run's ``named`` tests of the lane, by shard. A planned lane's are dealt out by
    measured time as the whole lane is (pack): the fewest shards none of which holds more than a
    shard can (capacity_s), never more than the lane's own; a file's named tests stay together.
    41 named files run as one core job left 73 of 548 tests unstarted when its budget ran out (run
    52060431429). Any other lane's run is one job."""
    if lane_name not in SHARD_TARGET_S:
        return [named]
    by_file: dict[str, list[str]] = {}
    for test in named:
        by_file.setdefault(test.split("::", 1)[0], []).append(test)
    files, seconds = list(by_file), recorded_seconds(lane_name)
    most = max(1, min(len(files), SUITE[lane_name][0]))
    total = 1
    while total < most and max(
        shard_load(s, seconds) for s in pack(files, seconds, total)
    ) > capacity_s(lane_name):
        total += 1
    return [[t for f in part for t in by_file[f]] for part in pack(files, seconds, total)]


def targets(lane_name: str, shard_spec: str | None) -> list[str]:
    """What the lane (or its shard) hands pytest: the lane's paths, or the shard's files."""
    lane = LANES[lane_name]
    if named_tests():
        # A targeted run: only the named tests this lane selects. The plan refused every test the
        # dispatch cannot run (routes over runnable_lanes); a lane's own job does not carry the
        # dispatch's PROVISA_INCLUDE_LIVE, and is running, so it routes over every lane and takes
        # its share.
        named = routes(tuple(LANES)).get(lane_name, [])
        if shard_spec is None or lane_name not in SHARD_TARGET_S:
            return named
        index, total = (int(x) for x in shard_spec.split("/"))
        parts = targeted_shards(lane_name, named)
        if total != len(parts):
            raise ValueError(
                f"shard {shard_spec}: this targeted run of {lane_name} is {len(parts)} shards"
            )
        if not 1 <= index <= total:
            raise ValueError(f"shard {index}/{total} is out of range")
        return parts[index - 1]
    if shard_spec is None:
        return list(lane.paths)
    index, total = (int(x) for x in shard_spec.split("/"))
    if lane_name in SHARD_TARGET_S:
        if not 1 <= index <= total:
            raise ValueError(f"shard {index}/{total} is out of range")
        return pack(lane_files(lane_name), recorded_seconds(lane_name), total)[index - 1]
    return shard(test_files(lane.paths), index, total)


def budget_s(lane_name: str, job_minutes: int | None = None) -> int | None:
    """How long a suite lane's tests may start for (tests/lane_budget.py): its job limit less the
    job's other steps and one test's bound, so the last test started ends, and the lane fails with
    its report, before the job limit cancels it with none. None for a lane not in the suite matrix.

    ``job_minutes`` is the limit of a job a workflow planned itself (--job-minutes): the NixOS
    workflow raises each lane's limit for its guest, and a budget read from the suite's own limit
    stopped core 6/21 with 25 tests not run (run 45912217581)."""
    if lane_name not in SUITE:
        return None
    minutes = SUITE[lane_name][1] if job_minutes is None else job_minutes
    return minutes * 60 - JOB_STEPS_S - TEST_TIMEOUT_S


def overfull() -> list[str]:
    """Each suite lane of fixed shards whose recorded time, with its session's start, is over
    FIXED_SHARE of its budget: it is next to go red with nothing failing, as the isolated lane did
    with 228 of its 229 tests run (release 520, run 51362336062). A lane "all" runs with no
    recorded time is named too: nothing says it fits."""
    recorded = json.loads(DURATIONS.read_text())
    found = []
    for name, (shards, _) in SUITE.items():
        budget = budget_s(name)
        if name in SHARD_TARGET_S or budget is None:
            continue
        if measured_as(name) not in recorded:
            if name not in ON_DEMAND:
                found.append(f"{name}: no recorded time in {DURATIONS.name}")
            continue
        seconds = recorded_seconds(name)
        files = lane_files(name)
        load = max(shard_load(shard(files, k, shards), seconds) for k in range(1, shards + 1))
        held = SESSION_START_S + load
        if held > FIXED_SHARE * budget:
            found.append(
                f"{name}: a shard's recorded {held / 60:.0f} minutes is over {FIXED_SHARE:.0%} of "
                f"its {budget // 60}-minute budget; plan the lane (SHARD_TARGET_S)"
            )
    return found


def _under(path: str, roots: tuple[str, ...]) -> bool:
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def command(lane_name: str, shard_spec: str | None, extra: list[str]) -> list[str]:
    lane = LANES[lane_name]
    cmd = [sys.executable, "-m", "pytest", *targets(lane_name, shard_spec), "-m", lane.marker]
    if lane.clear_addopts:
        cmd += ["-o", "addopts="]
    cmd += [f"--ignore={path}" for path in lane.ignore]
    # Every test is bounded: one that waits past this fails by name with every thread's stack,
    # instead of holding the shard until the job's own timeout cancels it and its log is lost.
    bound = ["--timeout", str(lane.bound), "--timeout-method", "signal"]
    # The bound's own stacks are printed in pytest's final report, which a lane cancelled by its
    # job limit never reaches: the e2e lane spent seven 15-minute bounds in module teardowns and
    # was cancelled with no stack in its log. A test phase still running a minute before its
    # bound has every thread's stack written to the log at that moment.
    stacks = ["-o", f"faulthandler_timeout={lane.bound - STACKS_BEFORE_BOUND_S}"]
    # The lane's own time budget (PROVISA_LANE_DEADLINE, set by main for a suite lane).
    budget = ["-p", "tests.lane_budget"]
    return cmd + [
        "-ra",
        "-p",
        "no:cacheprovider",
        "--durations=50",
        *bound,
        *stacks,
        *budget,
        *extra,
    ]


def _junit_dir(extra: list[str]) -> Path | None:
    for i, arg in enumerate(extra):
        if arg == "--junitxml" and i + 1 < len(extra):
            return (REPO / extra[i + 1]).parent
        if arg.startswith("--junitxml="):
            return (REPO / arg.split("=", 1)[1]).parent
    return None


#: Beside a suite lane's junit: the files its shard ran, for lane_durations.py fold.
SHARD_FILES = "shard_files.json"


def write_shard_files(out: Path, lane_name: str, files: list[str], complete: bool) -> None:
    """What lane_durations.py folds in besides the junit: the shard's files (one with no test case
    in the junit ran none of the lane's tests: 0 seconds) and whether every test was started (a
    shard its budget stopped says nothing of the files it never reached)."""
    out.mkdir(parents=True, exist_ok=True)
    record = {"lane": lane_name, "files": files, "complete": complete}
    (out / SHARD_FILES).write_text(json.dumps(record, indent=1) + "\n")


def main(argv: list[str]) -> int:
    if argv[:1] == ["--matrix"]:
        import json

        print(json.dumps(matrix(argv[1] if len(argv) > 1 else "all")))
        return 0
    if argv[:1] == ["--has-targets"]:
        # A job of its own (cluster and each LIVE lane) runs when the run
        # names no tests (the whole lane) or names one the lane selects; otherwise it would collect
        # nothing, write no results and fail its required results upload.
        planned = not named_tests() or routes(runnable_lanes()).get(argv[1])
        print("true" if planned else "false")
        return 0
    parser = argparse.ArgumentParser()
    parser.add_argument("lane", choices=sorted(LANES))
    parser.add_argument("--shard", help="K/N: the Kth of N file shards of the lane")
    parser.add_argument(
        "--job-minutes",
        type=int,
        help="the job's limit when its workflow planned it, not the suite (budget_s)",
    )
    args, extra = parser.parse_known_args(argv)
    if named_tests() and not targets(args.lane, args.shard):
        print(f"targeted run: no named test is in lane {args.lane}; nothing to run", flush=True)
        return 0
    cmd = command(args.lane, args.shard, extra)
    env = os.environ.copy()
    budget = budget_s(args.lane, args.job_minutes)
    deadline = None
    if budget is not None:
        deadline = time.time() + budget
        env["PROVISA_LANE_DEADLINE"] = str(deadline)
        print(f"lane budget: tests start for {budget // 60} minutes", flush=True)
    print("+", " ".join(cmd), flush=True)
    code = subprocess.call(cmd, cwd=REPO, env=env)  # noqa: S603 - fixed argv
    out = _junit_dir(extra)
    if deadline is not None and out is not None and not named_tests():
        # Every suite lane's, fixed ones too: overfull reads their recorded time. A lane run whole is
        # handed its paths, so its files are named here.
        ran = targets(args.lane, args.shard) if args.shard else lane_files(args.lane)
        write_shard_files(out, args.lane, ran, time.time() < deadline)
    if code == 5 and named_tests():
        # The run was routed here because this lane's marker selects these tests (routes): a lane
        # that then collects none of them means their markers were read wrong, and they ran
        # nowhere. Never a pass with nothing run.
        print(
            f"targeted run: lane {args.lane} was routed {' '.join(targets(args.lane, args.shard))} "
            "but selected none of them: run_lane.py read their markers differently from pytest",
            flush=True,
        )
        return 1
    return code


# The planned lanes' matrix entries, from their measured time.
for _lane in PLANNED_ORDER:
    if _lane in LANES:
        SUITE[_lane] = (planned_shards(_lane), planned_timeout(_lane))
SUITE = {name: SUITE[name] for name in ("core", "core_long", *SUITE) if name in SUITE}


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
