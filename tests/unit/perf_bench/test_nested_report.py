# Copyright (c) 2026 Kenneth Stott
# Canary: 7bd305cb-cd12-41d1-8fa8-b3643923b6d5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The nested run's tables: the slower cases first with their cause, who served a form read from
the server's counts, and the stage that does the whole run in one command."""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import nested_report as nr  # noqa: E402


CORES = {
    "provisa": {
        "product": "provisa",
        "cpuset": "2,3,18,19",
        "cpus": 4,
        "mode": "configured",
        "setting": "PROVISA_WORKERS=4: one uvicorn worker process a CPU",
        "unit": "process",
        "busy": 4,
        "idle": [],
        "outside": {},
        "units": [],
        "window_s": 5.0,
    },
    "hasura": {
        "product": "hasura",
        "cpuset": "2,3,18,19",
        "cpus": 4,
        "mode": "automatic",
        "setting": "GHC RTS -N, built in (-N -I2)",
        "unit": "cpu",
        "busy": 4,
        "idle": [],
        "outside": {},
        "units": [],
        "window_s": 5.0,
    },
}
CORES_LINES = (
    "- Cores, Provisa: CPUs 2,3,18,19 (4); configured: PROVISA_WORKERS=4: one uvicorn worker "
    "process a CPU; 4 busy processes in the warm-up",
    "- Cores, Hasura v2 Community Edition: CPUs 2,3,18,19 (4); automatic: GHC RTS -N, built in "
    "(-N -I2); 4 busy cpus in the warm-up",
)


def _step(product: str, form: str, p50: float, cpu: tuple[float, float], **more: object) -> dict:
    served = {"rust": 10, "python_kept": 0, "compiled": 0, "compiled_for": {}, "not_kept": {}}
    memory = {"product": {"all": 2**21, "anonymous": 2**20}}
    return {
        "setup": "lean",
        "product": product,
        "form": form,
        "values_in": "variables",
        "clients": 1,
        "p50_ms": p50,
        "p95_ms": p50,
        "p99_ms": p50,
        "rps": 1000 / p50,
        "cpu_ms_per_request": {"product": cpu[0], "postgresql": cpu[1]},
        "served": served if product == "provisa" else None,
        "limited_by": [],
        "rows_mean": 1,
        "bytes_mean": 100,
        "by_rows": [],
        "memory_bytes": memory,
    } | more


def _written(tmp: Path, *steps: dict) -> str:
    body = {
        "steps": list(steps),
        "not_expressible": {"provisa/zone_aggregate": "no field"},
        "left_out": [],
    }
    body["cores"] = CORES
    (tmp / "nested-lean.json").write_text(json.dumps(body))
    return nr.report(tmp)


def test_the_slower_cases_come_first_with_what_costs_more(tmp_path: Path) -> None:
    said = _written(
        tmp_path,
        _step("provisa", "trip_zone_1", 3.0, (0.2, 2.5)),
        _step("hasura", "trip_zone_1", 2.0, (0.7, 1.0)),
        _step("provisa", "zone_trips_1", 1.0, (0.2, 0.1)),
        _step("hasura", "zone_trips_1", 2.0, (0.7, 0.1)),
    )
    first = said.split("\n## ")[0]
    assert first.startswith("## Where Provisa is slower (1 cases, 1 not taken apart)")
    assert "trip_zone_1" in first and "zone_trips_1" not in first
    assert "SQL: +1.50 ms of PostgreSQL's CPU" in first and "MISSING" in first
    assert "- provisa, zone_aggregate: no field" in said


def test_every_table_of_the_nested_run_states_each_products_cores(tmp_path: Path) -> None:
    """REQ-2396 (amended 2026-12-15): the cores line under every table of the report."""
    said = _written(
        tmp_path,
        _step("provisa", "zone_trips_1", 1.0, (0.2, 0.1)),
        _step("hasura", "zone_trips_1", 2.0, (0.7, 0.1)),
    )
    tables = said.count("\n|---")
    assert tables >= 5
    for line in CORES_LINES:
        assert said.count(line) == tables


def test_the_cause_names_requests_that_compiled() -> None:
    served = {"rust": 90, "python_kept": 0, "compiled": 10}
    p = _step("provisa", "f_1", 3.0, (5.0, 1.0), served=served)
    said = nr.cause(p, _step("hasura", "f_1", 2.0, (1.0, 1.0)))
    assert said == "server: +4.00 ms of CPU; 10 of 100 requests compiled"


def test_a_form_that_fails_is_in_the_tables_as_failing(tmp_path: Path) -> None:
    failed = {
        "setup": "lean",
        "product": "provisa",
        "form": "two_lists_10000",
        "values_in": "variables",
        "clients": 1,
        "failed": "HTTP 504",
    }
    said = _written(tmp_path, failed, _step("hasura", "two_lists_10000", 90.0, (1.0, 1.0)))
    assert "no answer: HTTP 504" in said
    assert "| two_lists_10000 | 1 | fails |" in said


def test_one_command_does_the_whole_nested_run(tmp_path: Path) -> None:
    """timing.sh with a stand-in for the VMs' script: the first VM's job has a step for each
    table, the second gets those tables and has the breakdown and its check."""
    stand_in, out = tmp_path / "spot", tmp_path / "out"
    stand_in.write_text(
        'while [ $# -gt 0 ]; do [ "$1" = --out ] && out=$2; [ "$1" = --also ] && also=$2; shift; done\n'
        'mkdir -p "$out/fetched/out/nested-lean"\n'
        'echo "{}" > "$out/fetched/out/nested-lean/nested-lean.json"\n'
        'echo "{}" > "$out/fetched/out/nested-lean/nested-statements.json"\n'
        'printf "nested-lean rc=0 end 1\\nnested-statements rc=1 end 2\\n" > "$out/fetched/out/rc"\n'
        '[ -z "${also:-}" ] || tar -tzf "$also" > "$out/sent"\n'
    )
    stand_in.write_text("#!/bin/bash\n" + stand_in.read_text())
    stand_in.chmod(0o755)
    asked = ["--ref", "abc", "--stages", "nested", "--product-ref", "def", "--product", "hasura"]
    env = os.environ | {"SPOT_BENCH": str(stand_in), "OUT": str(out)}
    subprocess.run(["bash", str(BENCH / "timing.sh"), *asked], check=True, env=env)
    for at, stage in ((out, "nested"), (out / "detail", "nested-detail")):
        job = (at / "timing-job.sh").read_text()
        assert f"STAGES={stage}\n" in job and "PRODUCT_REF=def" in job
        subprocess.run(["bash", "-n", str(at / "timing-job.sh")], check=True)
    sent = (out / "detail" / "sent").read_text()
    assert "nested-lean.json" in sent and "nested-statements.json" not in sent
    tables, detail = job.split("\n  nested)")[1].split("\n  nested-detail)")
    first = (out / "timing-job.sh").read_text().replace("\\", "")
    assert "PARTS=lean restricted audited compile flags statements" in first
    assert 'step "nested-$part"' in tables and 'step "nested-$part"' in detail
    for step in ("nested bench", "nested-slower", "nested-scaling", "nested-report"):
        assert f"step {step} " in detail


def test_one_vm_does_both_halves_when_both_are_asked_for(tmp_path: Path) -> None:
    """``--stages 'nested nested-detail'`` is one VM: its job takes the slower cases apart from the
    tables it has just made, leaves out one whose step failed, and plays no earlier run's cases."""
    stand_in, out = tmp_path / "spot", tmp_path / "out"
    stand_in.write_text(f'#!/bin/bash\necho "$@" >> {tmp_path}/calls\n')
    stand_in.chmod(0o755)
    asked = ["--ref", "abc", "--stages", "nested nested-detail", "--parts", "lean statements"]
    asked += ["--product", "hasura"]
    env = os.environ | {"SPOT_BENCH": str(stand_in), "OUT": str(out)}
    subprocess.run(["bash", str(BENCH / "timing.sh"), *asked], check=True, env=env)
    assert len((tmp_path / "calls").read_text().splitlines()) == 1
    home = tmp_path / "home"
    home.mkdir()
    # The steps run nothing but write what a part of the bench writes; the statements' step fails.
    (home / "step.sh").write_text(
        "OUT=~/out; mkdir -p $OUT; finish() { :; }\n"
        'step() { local rc=0; echo "$*" >> ~/steps\n'
        "  case $1 in nested-lean|nested-statements) mkdir -p $OUT/$1; echo {} > $OUT/$1/$1.json;; esac\n"
        "  [ $1 != nested-statements ] || rc=1\n"
        '  echo "$1 rc=$rc end 1" >> $OUT/rc; }\n'
    )
    job = ["bash", str(out / "timing-job.sh")]
    subprocess.run(job, check=True, env=os.environ | {"HOME": str(home), "REF": "abc"})
    steps = (home / "steps").read_text().splitlines()
    names = [s.split()[0] for s in steps]
    assert names == [
        *("setup", "profilers", "smoke-nested", "smoke-nested-scaling"),
        *("nested-lean", "nested-statements", "profilers", "nested-statements"),
        *("nested", "nested-slower", "nested-scaling", "nested-report"),
    ]
    assert "--parts restricted statements paths" in steps[2]
    assert "--cpus 1 2 " in steps[3]  # a start after a server of one worker
    assert [p.name for p in (home / "out" / "nested").iterdir()] == ["nested-lean.json"]
    assert not any("--earlier" in s or "carried" in s for s in steps)


def test_the_nested_parts_take_the_arguments_given_them(tmp_path: Path) -> None:
    """``--nested-args`` reach each part's step of the stage nested, after its own, so they win:
    a run with a request limit keeps a failed request in its step instead of ending the part."""
    out, home = tmp_path / "out", tmp_path / "home"
    home.mkdir()
    asked = ["--ref", "abc", "--stages", "nested", "--parts", "lean", "--product", "hasura"]
    asked += ["--nested-args", "--limit-s 30 --window-s 6"]
    env = os.environ | {"SPOT_BENCH": "true", "OUT": str(out)}
    subprocess.run(["bash", str(BENCH / "timing.sh"), *asked], check=True, env=env)
    (home / "step.sh").write_text('step() { echo "$*" >> ~/steps; }; finish() { :; }\n')
    job = ["bash", str(out / "timing-job.sh")]
    subprocess.run(job, check=True, env=os.environ | {"HOME": str(home), "REF": "abc"})
    steps = {s.split()[0]: s for s in (home / "steps").read_text().splitlines()}
    assert steps["nested-lean"].endswith("--parts lean --window-s 4 --limit-s 30 --window-s 6")
    assert "--limit-s" not in steps["smoke-nested"]


def test_the_table_of_cpus_is_a_stage_of_its_own(tmp_path: Path) -> None:
    out, home = tmp_path / "out", tmp_path / "home"
    home.mkdir()
    asked = ["--ref", "abc", "--stages", "nested-scaling", "--product", "hasura"]
    env = os.environ | {"SPOT_BENCH": "true", "OUT": str(out)}
    subprocess.run(["bash", str(BENCH / "timing.sh"), *asked], check=True, env=env)
    (home / "step.sh").write_text('step() { echo "$1" >> ~/steps; }; finish() { :; }\n')
    job = ["bash", str(out / "timing-job.sh")]
    subprocess.run(job, check=True, env=os.environ | {"HOME": str(home), "REF": "abc"})
    steps = (home / "steps").read_text().split()
    assert steps == ["setup", "smoke-nested-scaling", "nested-scaling"]


def _timing(tmp_path: Path, *asked: str) -> subprocess.CompletedProcess[str]:
    env = os.environ | {"SPOT_BENCH": "true", "OUT": str(tmp_path / "out")}
    command = ["bash", str(BENCH / "timing.sh"), "--ref", "abc", *asked]
    return subprocess.run(command, capture_output=True, text=True, env=env, check=False)


def test_a_nested_stage_names_what_provisa_is_compared_with(tmp_path: Path) -> None:
    refused = _timing(tmp_path, "--stages", "nested-index")
    assert refused.returncode == 2 and "--product postgraphile" in refused.stdout
    for stage in ("nested", "nested-detail"):
        alone = _timing(tmp_path, "--stages", stage, "--product", "postgraphile")
        assert alone.returncode == 2 and "of Hasura alone" in alone.stdout
    asked = ("--stages", "nested-index", "--product", "postgraphile", "--product", "hasura")
    assert _timing(tmp_path, *asked).returncode == 0
    job = (tmp_path / "out" / "timing-job.sh").read_text()
    assert "PRODUCTS=\\ --product\\ postgraphile\\ --product\\ hasura\n" in job


def test_before_and_after_has_the_servers_cpu(tmp_path: Path) -> None:
    before = tmp_path / "before"
    before.mkdir()
    _written(
        before,
        _step("provisa", "two_lists_1000", 449.0, (365.0, 412.0)),
        _step("hasura", "two_lists_1000", 10.0, (1.5, 9.0)),
    )
    _written(
        tmp_path,
        _step("provisa", "two_lists_1000", 9.0, (0.25, 8.0)),
        _step("hasura", "two_lists_1000", 10.0, (1.5, 9.0)),
    )
    said = nr.report(tmp_path, before=before)
    table = said.split("## Before and after")[1].split("\n## ")[0]
    assert "Before server CPU ms" in table and "Now server CPU ms" in table
    assert "| 449 | 2 | 365 | 9.00 | 111 | 0.25 | 10.00 | 100 | 1.50 |" in table


def _job_steps(tmp_path: Path, stage: str, *more: str) -> list[str]:
    out, home = tmp_path / "out", tmp_path / "home"
    home.mkdir(parents=True)
    asked = ["--ref", "abc", "--stages", stage, "--product", "hasura", "--product", "apollo"]
    env = os.environ | {"SPOT_BENCH": "true", "OUT": str(out)}
    subprocess.run(["bash", str(BENCH / "timing.sh"), *asked, *more], check=True, env=env)
    (home / "step.sh").write_text('step() { echo "$*" >> ~/steps; }; finish() { :; }\n')
    job = ["bash", str(out / "timing-job.sh")]
    subprocess.run(job, check=True, env=os.environ | {"HOME": str(home), "REF": "abc"})
    return (home / "steps").read_text().splitlines()


def _names(steps: list[str]) -> list[str]:
    return [s.split()[0] for s in steps]


def test_the_rounds_without_the_index_are_a_vm_of_their_own(tmp_path: Path) -> None:
    """Lead decision 2026-12-15 (nested-bench-rerun): the rounds without the child keys' indexes
    run on a VM of their own, three of them, so no case is left undecided for want of rounds.
    cloud.provisa.dev's cost guard stops a VM after 4 hours (2026-12-21), so the many parents and
    the table by CPUs are VMs of their own too, and --rounds plays some of the rounds."""
    indexed = _job_steps(tmp_path / "a", "nested-index")
    assert _names(indexed) == ["setup", "indexed-1", "indexed-2", "indexed-3"]
    assert not any("--no-child-index" in s for s in indexed)
    assert "--parts lean plans reader" in indexed[1]
    assert all("--parts lean --gate-draws 1" in s for s in indexed[2:])
    without = _job_steps(tmp_path / "b", "nested-no-index")
    assert _names(without) == ["setup", "no-index-1", "no-index-2", "no-index-3"]
    assert all("--no-child-index" in s for s in without[1:])
    assert "--parts lean plans reader --gate-draws 2" in without[1]
    assert all("--parts lean --gate-draws 1" in s for s in without[2:])
    some = _job_steps(tmp_path / "c", "nested-no-index", "--rounds", "2 3")
    assert _names(some) == ["setup", "no-index-2", "no-index-3"]
    wide = _job_steps(tmp_path / "d", "nested-index-wide")
    assert _names(wide) == ["setup", "indexed-wide", "scaling-1", "scaling-2", "scaling-3"]
    assert "--parts wide plans aggregate pools" in wide[1]
    wide_without = _job_steps(tmp_path / "e", "nested-no-index-wide")
    assert _names(wide_without) == ["setup", "no-index-wide"]
    assert "--no-child-index" in wide_without[1] and "--parts wide plans" in wide_without[1]


def _git(at: Path, *args: str) -> str:
    asked = ["git", "-C", str(at), "-c", "user.name=t", "-c", "user.email=t@t", *args]
    return subprocess.run(asked, check=True, capture_output=True, text=True).stdout.strip()


def test_the_product_of_another_commit_keeps_none_of_the_bench_commit_s_files(
    tmp_path: Path,
) -> None:
    """``--product-ref``: the product's files are those of the product's commit alone. A module
    the bench's commit added under provisa/ is gone, so nothing imports it (2026-12-21: the
    518 product with main's bench failed at ``bigquery_lists.quantified``)."""
    repo, home = tmp_path / "src", tmp_path / "home"
    (repo / "provisa").mkdir(parents=True)
    (repo / "rust").mkdir()
    (home / "out").mkdir(parents=True)
    _git(tmp_path, "init", "-q", str(repo))
    for name in ("pyproject.toml", "uv.lock", "rust/lib.rs", "provisa/old.py"):
        (repo / name).write_text("product\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "product")
    product = _git(repo, "rev-parse", "HEAD")
    (repo / "provisa" / "new.py").write_text("bench\n")
    (repo / "provisa" / "old.py").write_text("bench\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "bench")
    (home / "step.sh").write_text("step() { :; }; finish() { :; }\n")
    job = BENCH / "timing-job.sh"
    script = f'STAGES= ; source "{job}"; cd "{repo}"; product_of {product}'
    env = os.environ | {"HOME": str(home), "REF": "abc"}
    subprocess.run(["bash", "-c", script], check=True, env=env)
    assert sorted(p.name for p in (repo / "provisa").iterdir()) == ["old.py"]
    assert (repo / "provisa" / "old.py").read_text() == "product\n"
    assert (home / "out" / "product.sha").read_text().strip() == product
