# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 83054e18-eeee-4a0a-ab67-396bc8bf563c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2242, REQ-2404: the compiled build's lane (compiled-build.yml) runs the whole unit suite on
the build and compares the SQL the two builds write; it cannot pass on modules loaded as Python, on
a build of other sources, or with a difference; and it holds no release."""

# Requirements: REQ-2242, REQ-2404, REQ-1989

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from importlib.machinery import EXTENSION_SUFFIXES
from pathlib import Path
from types import ModuleType

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[2]
_WORKFLOWS = _ROOT / ".github" / "workflows"


def _script(path: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(Path(path).stem, _ROOT / path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_BUILD = _script("scripts/build_sqlglot_compiled.py")
_BENCH = _script("scripts/bench_compile.py")
_GATE = _script("scripts/release_gate.py")
_LANE = yaml.safe_load((_WORKFLOWS / "compiled-build.yml").read_text())


def _runs(job: str) -> list[str]:
    return [" ".join(str(step.get("run", "")).split()) for step in _LANE["jobs"][job]["steps"]]


# --- the workflow --------------------------------------------------------------------------------


def test_the_lane_runs_every_shard_of_the_unit_suite_on_the_build() -> None:
    shard = _LANE["jobs"]["shard"]
    unit = yaml.safe_load((_WORKFLOWS / "unit-tests.yml").read_text())["jobs"]["shard"]
    assert shard["strategy"] == unit["strategy"]
    runs = _runs("shard")
    [placed] = [i for i, run in enumerate(runs) if "--install" in run]
    [tested] = [i for i, run in enumerate(runs) if "pytest" in run]
    assert "compiled_build_plugin.py" in runs[placed] and placed < tested
    assert "-p unit_shard -p compiled_build_plugin tests/unit " in runs[tested]
    # A selection, a deselection or a synced environment would not be the suite on the build.
    assert not {"-k", "-m", "--deselect", "--ignore"} & set(runs[tested].split())
    assert runs[tested].startswith("uv run --no-sync pytest ")
    env = shard["steps"][tested]["env"]
    assert env["PROVISA_COMPILED_BUILD"] == "${{ runner.temp }}/compiled-build"
    assert shard["needs"] == ["build", "plan", "rust-toolchain"]


def test_the_plain_builds_sql_is_written_before_the_compiled_build_is_in_place() -> None:
    runs = _runs("same-sql")
    [plain] = [i for i, run in enumerate(runs) if "--label plain" in run]
    [placed] = [i for i, run in enumerate(runs) if "--install" in run]
    [compiled] = [i for i, run in enumerate(runs) if "--label compiled" in run]
    [compared] = [i for i, run in enumerate(runs) if "bench_compile.py compare" in run]
    assert plain < placed < compiled < compared
    assert "jq -e '.compiled == false' plain.json" in runs[plain]
    assert "jq -e '.compiled == true' compiled.json" in runs[compiled]
    assert runs[compared].startswith("set -euo pipefail ")


def test_no_part_of_the_lane_may_fail_and_pass() -> None:
    for name, job in _LANE["jobs"].items():
        assert "continue-on-error" not in job, name
        assert [s for s in job["steps"] if "continue-on-error" in s] == [], name


def test_a_build_is_kept_under_the_key_it_is_made_from() -> None:
    steps = {step.get("name"): step for step in _LANE["jobs"]["build"]["steps"]}
    assert "build_sqlglot_compiled.py --key" in steps["The build's key"]["run"]
    for step in ("Restore the build", "Keep the build"):
        assert steps[step]["with"]["key"] == "${{ steps.key.outputs.key }}"
    missed = "steps.cache.outputs.cache-hit != 'true'"
    assert steps["Build"]["if"] == steps["Keep the build"]["if"] == missed


def test_the_lane_runs_on_request_on_any_branch() -> None:
    triggers = _LANE[True]
    assert "workflow_dispatch" in triggers and "workflow_call" in triggers
    focused = yaml.safe_load((_WORKFLOWS / "focused-tests.yml").read_text())
    asked = focused[True]["workflow_dispatch"]["inputs"]["include_compiled"]
    assert asked["type"] == "boolean" and asked["default"] is False
    job = focused["jobs"]["compiled"]
    assert job["uses"] == "./.github/workflows/compiled-build.yml"
    assert job["if"] == "inputs.include_compiled"
    # A called workflow is refused at start when it asks for more than its caller gives.
    assert job["permissions"] == _LANE["permissions"]


# --- the night -----------------------------------------------------------------------------------


def test_the_night_starts_the_lane_on_the_pinned_commit() -> None:
    [started] = [a for a in _GATE.nightly_dispatches("v0.1.0-alpha.9") if "compiled-build.yml" in a]
    assert started == "gh workflow run compiled-build.yml --ref nightly/main".split()


@pytest.mark.parametrize("state", ["completed failure u", "in_progress  u", "never run  "])
def test_the_lanes_red_is_shown_and_holds_no_release(
    state: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def run_state(workflow: str, branch: str, sha: str) -> str:
        return state if workflow == "compiled-build.yml" else "completed success u"

    monkeypatch.setattr(_GATE, "run_state", run_state)
    assert _GATE.main(["--ready", "--sha", "c0ffee"]) == 0
    written = capsys.readouterr().out
    assert f"| compiled build (holds no release) | `compiled-build.yml` | {state} |" in written
    for version in ("v0.1.0-alpha.9", "v0.1.0-beta.1", "v1.0.0"):
        assert "compiled-build.yml" not in _GATE.gates(version)


# --- the proof that it ran compiled --------------------------------------------------------------


def _built(root: Path, modules: list[str]) -> Path:
    """A build listing ``modules``."""
    root.mkdir()
    (root / _BUILD.MANIFEST).write_text(json.dumps({"key": "k", "modules": modules}))
    return root


def _pytest(tmp_path: Path, build: Path, workers: str) -> subprocess.CompletedProcess[str]:
    """One passing test that imports ``lane_source``, under the lane's plugin."""
    (tmp_path / "lane_source.py").write_text("")
    (tmp_path / "test_one.py").write_text(
        "def test_one():\n    import lane_source, _json\n    assert lane_source and _json\n"
    )
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    plugins = ["-p", "compiled_build_plugin", "-p", "no:cacheprovider", "-n", workers]
    return subprocess.run(
        [sys.executable, "-m", "pytest", *plugins, "-q", "test_one.py"],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": f"{_ROOT / 'scripts' / 'ci'}{os.pathsep}{tmp_path}",
            "PROVISA_COMPILED_BUILD": str(build),
        },
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def compiled_module() -> str:
    """A standard library module this interpreter loads from an extension file."""
    for name in ("_json", "_bisect", "_heapq", "_csv", "_queue"):
        spec = importlib.util.find_spec(name)
        if spec and str(spec.origin).endswith(tuple(EXTENSION_SUFFIXES)):
            return name
    import yaml._yaml

    return yaml._yaml.__name__


@pytest.mark.parametrize("workers", ["0", "2"])
def test_a_passing_run_fails_when_a_listed_module_was_loaded_as_python(
    workers: str, tmp_path: Path
) -> None:
    """Under xdist the module is loaded in a worker and never in the controller."""
    done = _pytest(tmp_path, _built(tmp_path / "build", ["lane_source"]), workers)
    assert "1 passed" in done.stdout
    assert "::error::loaded as Python, not compiled: lane_source" in done.stdout
    assert done.returncode == 1


def test_a_passing_run_fails_when_no_listed_module_was_loaded(tmp_path: Path) -> None:
    done = _pytest(tmp_path, _built(tmp_path / "build", ["lane_never_loaded"]), "2")
    assert "1 passed" in done.stdout
    assert "::error::no process held a compiled module" in done.stdout
    assert done.returncode == 1


def test_the_environment_check_imports_every_listed_module(
    tmp_path: Path, compiled_module: str, capsys: pytest.CaptureFixture[str]
) -> None:
    plugin = _script("scripts/ci/compiled_build_plugin.py")
    assert plugin.main([str(_built(tmp_path / "good", [compiled_module]))]) == 0
    assert plugin.main([str(_built(tmp_path / "bad", [compiled_module, "colorsys"]))]) == 1
    assert "::error::loaded as Python, not compiled: colorsys" in capsys.readouterr().out


# --- the build put in place ----------------------------------------------------------------------


def _checkout(root: Path) -> Path:
    """A checkout with the compiled modules, a module one of them imports and one none does."""
    for source in _BUILD.PROVISA_COMPILED:
        path = root / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("from provisa.transpiler import read\n")
    for name in ("read", "unread"):
        (root / "provisa" / "transpiler" / f"{name}.py").write_text("X = 1\n")
    return root


@pytest.mark.parametrize(
    "imported",
    [
        "from provisa.transpiler import read\n",
        "from provisa.transpiler.read import X\n",
        "from .read import X\n",
        "def late():\n    from provisa.transpiler.read import X\n    return X\n",
        "import provisa.transpiler.read\n",
    ],
)
def test_the_key_follows_every_module_the_compiler_reads_and_no_other(
    imported: str, tmp_path: Path
) -> None:
    root = _checkout(tmp_path)
    (root / "provisa" / "transpiler" / "sqlglot_ext.py").write_text(imported)
    for source in _BUILD.PROVISA_COMPILED:
        if source != "provisa/transpiler/sqlglot_ext.py":
            (root / source).write_text("")
    key = _BUILD.key(root)
    (root / "provisa" / "transpiler" / "unread.py").write_text("X = 2\n")
    assert _BUILD.key(root) == key
    (root / "provisa" / "transpiler" / "read.py").write_text("X = 2\n")
    assert _BUILD.key(root) != key


def test_the_build_is_put_in_place_only_over_the_sources_it_was_made_from(tmp_path: Path) -> None:
    root = _checkout(tmp_path / "checkout")
    built = tmp_path / "built"
    ext = EXTENSION_SUFFIXES[0]
    for name in ["sqlglot/parser.py", f"sqlglot/parser{ext}"]:
        (built / name).parent.mkdir(parents=True, exist_ok=True)
        (built / name).write_text("built")
    for source in _BUILD.PROVISA_COMPILED:
        stem = built / source.removesuffix(".py")
        stem.parent.mkdir(parents=True, exist_ok=True)
        for end in (ext, f"__mypyc{ext}", ".py"):
            stem.with_name(stem.name + end).write_text("built")
    (built / _BUILD.MANIFEST).write_text(json.dumps({"key": _BUILD.key(root), "modules": []}))
    cached = tmp_path / "uv-cache-parser.py"
    cached.write_text("plain")
    site = tmp_path / "site" / "sqlglot"
    site.mkdir(parents=True)
    os.link(cached, site / "parser.py")

    _BUILD.install(built, root, site)
    assert (site / "parser.py").read_text() == (site / f"parser{ext}").read_text() == "built"
    assert cached.read_text() == "plain"
    for source in _BUILD.PROVISA_COMPILED:
        stem = root / source.removesuffix(".py")
        assert stem.with_name(stem.name + ext).read_text() == "built"
        assert stem.with_name(f"{stem.name}__mypyc{ext}").read_text() == "built"
        assert (root / source).read_text() != "built"

    (root / _BUILD.PROVISA_COMPILED[0]).write_text("X = 3\n")
    with pytest.raises(SystemExit, match="not built from this checkout's sources"):
        _BUILD.install(built, root, site)


# --- the two builds' SQL -------------------------------------------------------------------------


def _measured(path: Path, digests: dict[str, dict[str, str]]) -> str:
    timings = {stage: {key: [1, 2] for key in keys} for stage, keys in digests.items()}
    path.write_text(json.dumps({"import_seconds": 1.0, "timings": timings, "digests": digests}))
    return str(path)


@pytest.mark.parametrize(
    ("compiled", "status", "named"),
    [
        ({"cypher": {"a": "1", "b": "2"}}, 0, None),
        ({"cypher": {"a": "1", "b": "X"}}, 1, "DIFFERS cypher: b"),
        ({"cypher": {"a": "X", "b": "X"}}, 1, "DIFFERS cypher: a"),
        ({"cypher": {"a": "1"}}, 1, "IN ONE LABEL ONLY cypher: b"),
        ({"cypher": {"a": "1", "b": "2"}, "more": {"c": "3"}}, 1, "IN ONE LABEL ONLY more: c"),
    ],
)
def test_any_difference_between_the_builds_fails_the_comparison(
    compiled: dict[str, dict[str, str]],
    status: int,
    named: str | None,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plain = _measured(tmp_path / "plain.json", {"cypher": {"a": "1", "b": "2"}})
    other = _measured(tmp_path / "compiled.json", compiled)
    assert _BENCH.main(["compare", plain, "--", other]) == status
    written = capsys.readouterr().out
    assert named is None or named in written
    assert ("DIFFERS" in written or "ONLY" in written) is (named is not None)


_RAISING = """
import sys
sys.path.insert(0, sys.argv[1])
import bench_compile
from provisa.core.pg_error import raising
from provisa.transpiler.transpile import transpile_to_duckdb
said = sys.argv[2]
sql = transpile_to_duckdb(f"SELECT {raising('22012', said)}", generated=True)
print(sql)
print(bench_compile._attempt(lambda: [sql])[1])
"""


def _raising_statement(message_sql: str) -> list[str]:
    """The SQL one process writes for a statement raising PostgreSQL's error, and its digest."""
    done = subprocess.run(
        [sys.executable, "-c", _RAISING, str(_ROOT / "scripts"), message_sql],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.splitlines()


def test_two_processes_of_one_build_write_a_raising_statement_alike() -> None:
    """Each build runs in a process of its own, and the mark Provisa raises with holds a secret of
    the process (REQ-2087): that alone is no difference between the builds."""
    (one, one_digest), (two, two_digest) = (_raising_statement("'by zero'") for _ in range(2))
    assert one != two
    assert one_digest == two_digest
    assert _raising_statement("'by nought'")[1] != one_digest
