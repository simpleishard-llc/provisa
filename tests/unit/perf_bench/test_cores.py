# Copyright (c) 2026 Kenneth Stott
# Canary: e98fe144-04a8-4317-8e27-0b8af0aa19b0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""Every product uses every core it is given (REQ-2396, amended 2026-12-15): the per-task reading
of /proc during the saturating warm-up, the check that stops a run on a CPU left idle, how Hasura's
runtime is set, the Node servers' cluster, and the cores line under every table."""

# Requirements: REQ-2396

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import competitor_check as cc  # noqa: E402
import cores  # noqa: E402

HZ = 100


def _stat(tid: int, comm: str, state: str, ticks: int, cpu: int) -> str:
    """A /proc/TID/stat line: utime is field 14, stime 15, processor 39."""
    fields = [state, "1", "1", "1", "0", "-1", "0", "0", "0", "0", "0", str(ticks), "0"]
    fields += ["0"] * 23 + [str(cpu)] + ["0"] * 13
    return f"{tid} ({comm}) " + " ".join(fields) + "\n"


class FakeProc:
    """A cgroup's cgroup.threads and the /proc entries of its tasks, changed between samples."""

    def __init__(self, root: Path) -> None:
        self.cgroup = root / "cgroup"
        self.proc = root / "proc"
        self.cgroup.mkdir()
        self.proc.mkdir()

    def tasks(self, *tasks: tuple[int, int, str, str, int, int]) -> None:
        """Each task as (tid, tgid, comm, state, ticks, cpu). As Linux has it, ``/proc/TID/stat``
        holds the ticks of the task's whole thread group, ``/proc/TGID/task/TID/stat`` its own."""
        (self.cgroup / "cgroup.threads").write_text("".join(f"{t[0]}\n" for t in tasks))
        group: dict[int, int] = {}
        for _, tgid, _, _, ticks, _ in tasks:
            group[tgid] = group.get(tgid, 0) + ticks
        for tid, tgid, comm, state, ticks, cpu in tasks:
            d = self.proc / str(tid)
            d.mkdir(exist_ok=True)
            (d / "stat").write_text(_stat(tid, comm, state, group[tgid], cpu))
            (d / "status").write_text(f"Name:\t{comm}\nTgid:\t{tgid}\nPid:\t{tid}\n")
            own = self.proc / str(tgid) / "task" / str(tid)
            own.mkdir(parents=True, exist_ok=True)
            (own / "stat").write_text(_stat(tid, comm, state, ticks, cpu))


def test_a_stat_line_is_read_past_a_command_name_with_spaces_and_parentheses() -> None:
    stat = cores.parse_stat(_stat(7, "node (worker) 2", "R", 41, 5))
    assert stat == cores.Stat("node (worker) 2", "R", 41, 5)


def _watched(
    fake: FakeProc, rounds: list[list[tuple[int, int, str, str, int, int]]]
) -> cores.Watch:
    watch = cores.Watch(fake.cgroup, proc=fake.proc)
    for tasks in rounds:
        fake.tasks(*tasks)
        watch.sample()
    return watch


def test_a_task_is_seen_on_the_cpu_it_ran_on_only_while_it_used_cpu(tmp_path: Path) -> None:
    fake = FakeProc(tmp_path)
    watch = _watched(
        fake,
        [
            [(10, 10, "node", "S", 100, 0), (11, 10, "node", "S", 5, 1)],
            [(10, 10, "node", "S", 150, 2), (11, 10, "node", "S", 5, 3)],
            [(10, 10, "node", "S", 200, 3), (11, 10, "node", "S", 5, 3)],
        ],
    )
    seen = {t.tid: t for t in watch.tasks()}
    assert seen[10].cpus == frozenset({2, 3})
    assert seen[10].ticks == 100
    assert seen[10].tgid == 10
    # it used no CPU in the window: the CPU it last ran on before it says nothing
    assert seen[11].cpus == frozenset()
    assert seen[11].ticks == 0


def test_a_thread_is_read_by_its_own_ticks_not_its_process_s(tmp_path: Path) -> None:
    """``/proc/TID/stat`` of a thread holds its whole process's CPU time: read alone, one thread
    that did all the work makes every idle sibling look busy."""
    fake = FakeProc(tmp_path)
    watch = _watched(
        fake,
        [
            [(30, 30, "ghc_worker", "R", 0, 0), (31, 30, "ghc_worker", "S", 0, 1)],
            [(30, 30, "ghc_worker", "R", 400, 0), (31, 30, "ghc_worker", "S", 0, 1)],
        ],
    )
    seen = {t.tid: t for t in watch.tasks()}
    assert seen[30].ticks == 400
    assert seen[31].ticks == 0
    assert seen[31].cpus == frozenset()


def test_a_busy_worker_seen_outside_its_cpuset_is_in_the_record_and_the_line(
    tmp_path: Path,
) -> None:
    """A thread of the product's that ran on a CPU outside its cpuset (an io_uring poller the
    kernel lets run anywhere) is named with the CPUs, in the record and in the cores line."""
    first = [(600 + c, 600 + c, "python", "R", 0, c) for c in range(2)]
    first += [(610, 600, "iou-sqp-600", "R", 0, 7)]
    then = [(600 + c, 600 + c, "python", "R", 60, c) for c in range(2)]
    then += [(610, 600, "iou-sqp-600", "R", 50, 7)]
    record = _record(tmp_path, [first, then], (0, 1), NODE)
    assert record["outside"] == {"7": ["iou-sqp-600"]}
    cores.require(record)  # what ran outside is said, the run goes on
    assert cores.line(record).endswith(
        "; 2 busy processes in the warm-up; also ran outside its cpuset: CPU 7 (iou-sqp-600)"
    )


def _record(
    tmp_path: Path,
    rounds: list[list[tuple[int, int, str, str, int, int]]],
    cpuset: tuple[int, ...],
    profile: cores.Profile,
    window_s: float = 1.0,
) -> dict:
    watch = _watched(FakeProc(tmp_path), rounds)
    return cores.examine("postgraphile", cpuset, watch.tasks(), window_s, profile, HZ)


NODE = cores.Profile("configured", "Node cluster module (cluster.mjs)", "process")


def test_one_node_process_a_cpu_uses_every_cpu_and_passes(tmp_path: Path) -> None:
    first = [(100 + c, 100 + c, "node", "R", 0, c) for c in range(4)]
    then = [(100 + c, 100 + c, "node", "R", 60, c) for c in range(4)]
    record = _record(tmp_path, [first, then], (0, 1, 2, 3), NODE)
    assert record["idle"] == []
    assert record["busy"] == 4
    assert record["mode"] == "configured"
    cores.require(record)  # does not raise


def test_one_node_process_moved_over_every_cpu_still_stops_the_run(tmp_path: Path) -> None:
    """A single event loop the scheduler moved across all four CPUs is seen on each of them, yet it
    uses one at a time: fewer busy processes than CPUs stops the run, by the product's name."""
    rounds = [
        [(100, 100, "node", "R", 60 * i, i % 4), (101, 100, "node", "S", 0, 0)] for i in range(5)
    ]
    record = _record(tmp_path, rounds, (0, 1, 2, 3), NODE)
    assert record["busy"] == 1
    with pytest.raises(cores.CoresIdle, match=r"postgraphile .*1 busy process.* 4 CPUs"):
        cores.require(record)


def test_a_cpu_no_busy_task_ran_on_stops_the_run_by_name(tmp_path: Path) -> None:
    first = [(200 + c, 200 + c, "node", "R", 0, c) for c in range(4)]
    then = [(200 + c, 200 + c, "node", "R", 60, c if c != 3 else 2) for c in range(4)]
    record = _record(tmp_path, [first, then], (0, 1, 2, 3), NODE)
    assert record["idle"] == [3]
    with pytest.raises(cores.CoresIdle, match=r"postgraphile left CPU 3 .*idle"):
        cores.require(record)


def test_a_runtime_of_one_process_is_counted_by_the_cpus_its_time_ran_on(tmp_path: Path) -> None:
    """Hasura's capabilities move between hundreds of OS threads as its calls into libpq block
    them, so no thread is busy alone (the smoke of 2026-12-15 saw 775, none past 0.09 s): its time
    is put on the CPU each interval ended on, and the CPUs are what is counted."""
    profile = cores.Profile("automatic", "GHC RTS -N (built in)", "cpu")
    # forty threads on four CPUs, each running every interval: each thread is under the busy
    # share of a ten-second window, the CPUs are well past it
    rounds = [
        [(300 + t, 300, "ghc_worker", "S", 3 * i, t % 4) for t in range(40)] for i in range(8)
    ]
    record = _record(tmp_path, rounds, (0, 1, 2, 3), profile, window_s=10.0)
    assert all(u["cpu_s"] == 2.1 for u in record["units"])
    assert record["busy"] == 4
    assert record["idle"] == []
    assert sorted(u["id"] for u in record["units"]) == [0, 1, 2, 3]
    cores.require(record)


def test_a_runtime_of_one_process_on_fewer_cpus_names_the_idle_one(tmp_path: Path) -> None:
    profile = cores.Profile("automatic", "GHC RTS -N (built in)", "cpu")
    first = [(300 + t, 300, "ghc_worker", "R", 0, t % 3) for t in range(6)]
    then = [(300 + t, 300, "ghc_worker", "R", 20, t % 3) for t in range(6)]
    record = _record(tmp_path, [first, then], (0, 1, 2, 3), profile)
    with pytest.raises(cores.CoresIdle, match=r"postgraphile left CPU 3 "):
        cores.require(record)


def test_a_task_under_the_busy_share_is_not_a_worker(tmp_path: Path) -> None:
    """A helper that ran a little on every CPU does not make up for the workers missing."""
    first = [(400, 400, "node", "R", 0, 0), (401, 401, "node", "R", 0, 1)]
    then = [(400, 400, "node", "R", 60, 0), (401, 401, "node", "R", 2, 1)]
    record = _record(tmp_path, [first, then], (0, 1), NODE)
    assert record["busy"] == 1
    assert record["idle"] == [1]


GHC_INFO = """ [("GHC RTS", "YES")
 ,("GHC version", "9.10.1")
 ,("RTS way", "rts_thr")
 ,("Flag -with-rtsopts", "%s")
 ]
"""


def test_hasura_with_a_bare_n_in_its_built_in_options_is_automatic() -> None:
    info = cores.ghc_info(GHC_INFO % "-N -I2 -T -qn2 --nonmoving-gc")
    profile, env = cores.hasura_profile(info, 8)
    assert profile.mode == "automatic"
    assert "-N" in profile.setting and "built in" in profile.setting
    assert profile.unit == "cpu"
    assert env == {}


@pytest.mark.parametrize("opts", ["-N2 -I2", "-I2 -T"])
def test_hasura_without_n_for_its_cpus_is_set_by_ghcrts(opts: str) -> None:
    profile, env = cores.hasura_profile(cores.ghc_info(GHC_INFO % opts), 8)
    assert env == {"GHCRTS": "-N8"}
    assert profile.mode == "configured"
    assert profile.setting.startswith("GHCRTS=-N8")


def test_hasura_on_a_runtime_that_is_not_threaded_stops_the_run() -> None:
    info = cores.ghc_info((GHC_INFO % "-N").replace("rts_thr", "rts_v"))
    with pytest.raises(cores.CoresIdle, match="not threaded"):
        cores.hasura_profile(info, 8)


def _passed(product: str, cpuset: tuple[int, ...], profile: cores.Profile) -> dict:
    return {
        "product": product,
        "cpuset": ",".join(map(str, cpuset)),
        "cpus": len(cpuset),
        "mode": profile.mode,
        "setting": profile.setting,
        "unit": profile.unit,
        "busy": len(cpuset),
        "idle": [],
        "outside": {},
        "units": [],
        "window_s": 5.0,
    }


def test_the_cores_line_names_the_cpuset_how_it_is_used_and_the_setting() -> None:
    line = cores.line(_passed("postgraphile", (4, 5, 20, 21), NODE))
    assert line == (
        "- Cores, PostGraphile v5: CPUs 4,5,20,21 (4); configured: Node cluster module "
        "(cluster.mjs); 4 busy processes in the warm-up"
    )


def test_every_table_gets_the_cores_lines_once_and_a_table_with_its_own_keeps_them() -> None:
    lines = ["- Cores, Provisa: x"]
    out = ["## A", "", "| a |", "|---|", "| 1 |", "## B", "", "| b |", "|---|"]
    out += ["", "- Cores, Provisa: own", "## C", "text"]
    said = cores.under_tables(out, lines)
    assert said == [
        "## A",
        "",
        "| a |",
        "|---|",
        "| 1 |",
        "",
        "- Cores, Provisa: x",
        "## B",
        "",
        "| b |",
        "|---|",
        "",
        "- Cores, Provisa: own",
        "## C",
        "text",
    ]


def test_the_lines_of_several_parts_are_one_line_a_product_and_cpuset() -> None:
    hasura = cores.Profile("automatic", "GHC RTS -N (built in)", "cpu")
    records = [
        {"provisa": _passed("provisa", (4, 5), NODE), "hasura": _passed("hasura", (4, 5), hasura)},
        {"provisa": _passed("provisa", (4, 5), NODE)},
    ]
    lines = cores.lines(records)
    assert [line.split(":")[0] for line in lines] == [
        "- Cores, Provisa",
        "- Cores, Hasura v2 Community Edition",
    ]


def test_a_part_without_its_cores_stops_the_report() -> None:
    with pytest.raises(KeyError):
        cores.lines([cores.of_part({"steps": []})])


def test_the_node_servers_run_under_pm2_cluster_mode_one_instance_a_cpu() -> None:
    """REQ-2396, amended 81c82cd1a7: pm2-runtime with -i the CPUs of the cpuset, each instance's
    pool the bench's BENCH_POOL_MAX, nothing restarted behind the bench's back."""
    for name in ("postgraphile", "apollo"):
        package = json.loads((cc.COMPETITORS / name / "package.json").read_text())
        assert package["dependencies"]["pm2"] == "7.1.4", name
        start = (cc.COMPETITORS / name / "start.sh").read_text()
        assert "BENCH_INSTANCES=$(nproc)" in start, name
        # a -i beside the file reaches the app as its arguments: the count is the file's
        assert "exec node_modules/.bin/pm2-runtime start pm2.config.cjs\n" in start, name
        config = (cc.COMPETITORS / name / "pm2.config.cjs").read_text()
        assert 'exec_mode: "cluster"' in config and "autorestart: false" in config, name
        assert "instances = Number(process.env.BENCH_INSTANCES)" in config, name
        assert "pm2.config.cjs" in (cc.COMPETITORS / name / "Dockerfile").read_text(), name
        assert ': "${BENCH_POOL_MAX:?' in start, name
        assert not (cc.COMPETITORS / name / "cluster.mjs").exists(), name
    # the postgraphile CLI would parse pm2-runtime's own arguments: the app is a library server
    graphile_app = (cc.COMPETITORS / "postgraphile" / "pm2.config.cjs").read_text()
    assert 'script: "server.mjs"' in graphile_app
    graphile_server = (cc.COMPETITORS / "postgraphile" / "server.mjs").read_text()
    assert "postgraphile(preset).createServ(grafserv)" in graphile_server
    server = (cc.COMPETITORS / "apollo" / "server.mjs").read_text()
    assert "new PrismaPg({ connectionString, max: poolMax })" in server
    graphile = (cc.COMPETITORS / "postgraphile" / "graphile.config.mjs").read_text()
    assert "poolConfig: { max: poolMax }" in graphile


def test_the_pm2_setting_names_cluster_mode_and_the_instances() -> None:
    profile = cores.pm2_profile(4, 10)
    assert profile == cores.Profile(
        "configured",
        "PM2 cluster mode (pm2-runtime, instances 4 in pm2.config.cjs): 4 instances, one a CPU; "
        "pool 10 each, 40 in all",
        "process",
    )


def test_the_record_round_trips_as_json(tmp_path: Path) -> None:
    first = [(500 + c, 500 + c, "node", "R", 0, c) for c in range(2)]
    then = [(500 + c, 500 + c, "node", "R", 60, c) for c in range(2)]
    record = _record(tmp_path, [first, then], (0, 1), NODE)
    assert json.loads(json.dumps(record)) == record


def test_the_cores_stage_smokes_every_product_then_the_two_nested_forms(tmp_path: Path) -> None:
    """``timing.sh --stages cores``: one VM, the flat timing's smoke over the four products, each
    proven before it is timed, then two_lists and parents_children at 16 clients against the
    same products: Apollo Server with Prisma is one of the nested comparison's too."""
    out, home = tmp_path / "out", tmp_path / "home"
    home.mkdir()
    products = [
        a for p in ("provisa", "hasura", "postgraphile", "apollo") for a in ("--product", p)
    ]
    asked = ["--ref", "abc", "--stages", "cores", *products]
    env = os.environ | {"SPOT_BENCH": "true", "OUT": str(out)}
    subprocess.run(["bash", str(BENCH / "timing.sh"), *asked], check=True, env=env)
    (home / "step.sh").write_text('step() { echo "$* |$PRODUCTS" >> ~/steps; }; finish() { :; }\n')
    job = ["bash", str(out / "timing-job.sh")]
    subprocess.run(job, check=True, env=os.environ | {"HOME": str(home), "REF": "abc"})
    steps = (home / "steps").read_text().splitlines()
    assert [s.split()[0] for s in steps] == ["setup", "cores-timing", "cores-nested"]
    timing, nested = steps[1].split(" |"), steps[2].split(" |")
    assert timing[0].startswith("cores-timing bench competitor_timing.py cores-timing ")
    assert timing[1].split() == products
    assert nested[0].startswith("cores-nested bench nested_bench.py cores-nested ")
    assert "--parts lean wide --forms two_lists" in nested[0]
    assert "--clients 16" in nested[0]
    assert nested[1].split() == [
        "--product",
        "hasura",
        "--product",
        "postgraphile",
        "--product",
        "apollo",
    ]


def _job_steps(tmp_path: Path, stage: str, products: list[str]) -> list[list[str]]:
    """The steps ``timing.sh --stages STAGE`` with ``products`` runs, each its words and then the
    products it was given."""
    out, home = tmp_path / "out", tmp_path / "home"
    home.mkdir()
    asked = ["--ref", "abc", "--stages", stage, *products]
    env = os.environ | {"SPOT_BENCH": "true", "OUT": str(out)}
    subprocess.run(["bash", str(BENCH / "timing.sh"), *asked], check=True, env=env)
    (home / "step.sh").write_text('step() { echo "$* |$PRODUCTS" >> ~/steps; }; finish() { :; }\n')
    job = ["bash", str(out / "timing-job.sh")]
    subprocess.run(job, check=True, env=os.environ | {"HOME": str(home), "REF": "abc"})
    return [line.split(" |") for line in (home / "steps").read_text().splitlines()]


def _as_args(*names: str) -> list[str]:
    return [a for p in names for a in ("--product", p)]


def test_constellation_is_proven_in_the_cores_stage_and_left_out_of_the_nested_part(
    tmp_path: Path,
) -> None:
    """Constellation plays the flat timing, so its cores are proven there; the nested comparison is
    with ``nf.COMPETITORS`` alone, so the nested part is given the products without it."""
    products = _as_args("provisa", "hasura", "constellation")
    steps = _job_steps(tmp_path, "cores", products)
    assert [s[0].split()[0] for s in steps] == ["setup", "cores-timing", "cores-nested"]
    assert steps[1][1].split() == products
    assert steps[2][1].split() == _as_args("hasura")


def test_the_nested_smoke_leaves_constellation_out(tmp_path: Path) -> None:
    steps = _job_steps(tmp_path, "nested-smoke", _as_args("provisa", "constellation", "apollo"))
    nested = [s for s in steps if s[0].split()[0] != "setup"]
    assert nested and all(s[1].split() == _as_args("apollo") for s in nested)


def test_hasura_s_capabilities_are_read_from_its_runtime_summary() -> None:
    summary = "  TASKS: 6 (1 bound, 5 peak workers (5 total), using -N2)\n\n  SPARKS: 0\n"
    assert cores.ghc_capabilities(summary) == 2
    with pytest.raises(ValueError, match="using -N"):
        cores.ghc_capabilities("  TASKS: 3 (1 bound, 2 peak workers)\n")


def test_capabilities_other_than_its_cpus_stop_the_run() -> None:
    profile = cores.Profile("automatic", "GHC RTS -N, built in (-N -I0)", "cpu")
    said = cores.with_capabilities(profile, 4, 4)
    assert said.setting == "GHC RTS -N, built in (-N -I0); 4 capabilities, read back (+RTS -s)"
    assert said.mode == "automatic"
    with pytest.raises(cores.CoresIdle, match="16 capabilities on its 4 CPUs"):
        cores.with_capabilities(profile, 16, 4)
