# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0d7f36-2c1e-4e8a-9f47-c83a6e19d250
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the workflows may ask of the Actions cache, which holds 10 GB for the whole repository.

Integration run 51464088022 failed with no failing test: its JDBC driver job saved a Maven
repository at 23:32:53, GitHub had evicted it by 23:40:52, and the core lane that restored it
failed on the miss. The store was over its limit, 7 GB of it one release tag's builds, which no
other ref can read. Two guards:

- what one job of a run hands to another is an artifact of the run. A job may look in the cache
  first, but when another job of its run is the one that saves the entry, a miss is answered by
  that run's artifact;
- a run on a tag saves no cache (GitHub gives an entry to its own ref, and to every ref only when
  it is the default branch's). It restores main's."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO / ".github" / "workflows"
_NOT_A_TAG = "github.ref_type != 'tag'"
_INPUT = re.compile(r"\$\{\{\s*inputs\.([\w-]+)\s*\}\}")


@dataclass(frozen=True)
class Step:
    """A step as one job runs it; ``scope`` is the step list its ids belong to."""

    scope: str
    body: dict
    inputs: dict

    @property
    def uses(self) -> str:
        return str(self.body.get("uses", ""))

    @property
    def condition(self) -> str:
        return " ".join(str(self.body.get("if", "")).split())

    def value(self, name: str) -> str:
        """A ``with`` value, the caller's inputs filled in."""
        text = str((self.body.get("with") or {}).get(name, ""))
        return _INPUT.sub(lambda m: str(self.inputs.get(m.group(1), m.group(0))), text)

    @property
    def entry(self) -> tuple[str, str]:
        return self.value("path"), self.value("key")


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def _bind(declared: dict | None, given: dict | None) -> dict:
    """Each input's value: the caller's, else its default. YAML booleans read as the expression's."""
    bound = {k: (v or {}).get("default", "") for k, v in (declared or {}).items()} | (given or {})
    return {k: str(v).lower() if isinstance(v, bool) else str(v) for k, v in bound.items()}


def _never(condition: str, inputs: dict, idle: set[str]) -> bool:
    """Whether a condition is false for these inputs: one of its && terms is. A term this cannot
    decide (an output, a value the caller computes) counts as possibly true."""
    for term in condition.removeprefix("${{").removesuffix("}}").split("&&"):
        term = term.strip()
        if match := re.fullmatch(r"inputs\.([\w-]+)(?:\s*(==|!=)\s*'([^']*)')?", term):
            value = inputs.get(match.group(1))
            if value is None or "${{" in value:
                continue
            if match.group(2) is None:
                holds = value not in ("", "false")
            else:
                holds = (value == match.group(3)) == (match.group(2) == "==")
            if not holds:
                return True
        elif match := re.fullmatch(r"steps\.([\w-]+)\.outputs\.[\w-]+\s*==\s*'[^']+'", term):
            if match.group(1) in idle:
                return True
    return False


def _steps(steps: list[dict], scope: str, inputs: dict) -> list[Step]:
    """The steps a job can run, each local action's in its place."""
    found: list[Step] = []
    idle: set[str] = set()
    for at, body in enumerate(steps):
        step = Step(scope, body, inputs)
        if _never(step.condition, inputs, idle):
            idle.add(str(body.get("id")))
            continue
        found.append(step)
        if step.uses.startswith("./.github/actions/"):
            action = _load(REPO / step.uses / "action.yml")
            given = {name: step.value(name) for name in body.get("with") or {}}
            found += _steps(
                action["runs"].get("steps") or [],
                f"{scope}/{at}:{step.uses}",
                _bind(action.get("inputs"), given),
            )
    return found


def _run_jobs(path: Path, prefix: str = "", given: dict | None = None) -> dict[str, list[Step]]:
    """Every job of one run of a workflow, the jobs of each workflow it calls included."""
    body = _load(path)
    on = body.get("on", body.get(True)) or {}
    called = (on.get("workflow_call") or {}) if isinstance(on, dict) else {}
    inputs = _bind(called.get("inputs"), given) if given is not None else {}
    jobs: dict[str, list[Step]] = {}
    for name, job in (body.get("jobs") or {}).items():
        where = f"{prefix}{path.name}:{name}"
        uses = str(job.get("uses", ""))
        if uses.startswith("./.github/workflows/"):
            jobs |= _run_jobs(REPO / uses, f"{where} > ", _bind(None, job.get("with")))
        else:
            jobs[where] = _steps(job.get("steps") or [], where, inputs)
    return jobs


def _restores(step: Step) -> bool:
    return bool(re.match(r"actions/cache(/restore)?@", step.uses))


def _saves(step: Step) -> bool:
    return bool(re.match(r"actions/cache(/save)?@", step.uses))


def _answers_a_miss(step: Step, restore: Step, uploaded: set[str]) -> bool:
    """Whether a step takes the run's artifact when ``restore`` found nothing."""
    if step.scope != restore.scope or not step.uses.startswith("actions/download-artifact@"):
        return False
    miss = f"steps.{restore.body.get('id')}.outputs.cache-hit != 'true'"
    return step.value("name") in uploaded and (not step.condition or miss in step.condition)


def _cache_handovers(jobs: dict[str, list[Step]]) -> list[str]:
    """Each restore that only another job of the same run can have filled, with no artifact of the
    run behind it."""
    bad = []
    for name, steps in jobs.items():
        others = [s for other, theirs in jobs.items() if other != name for s in theirs]
        saved_elsewhere = {s.entry for s in others if _saves(s)}
        saved_here = {s.entry for s in steps if _saves(s)}
        uploaded = {
            s.value("name") for s in others if s.uses.startswith("actions/upload-artifact@")
        }
        for step in steps:
            if not _restores(step) or step.entry in saved_here:
                continue
            if step.entry not in saved_elsewhere:
                continue
            if step.value("fail-on-cache-miss") == "True" or not any(
                _answers_a_miss(s, step, uploaded) for s in steps
            ):
                bad.append(f"{name}: {step.body.get('name')} ({step.entry[1]})")
    return bad


@pytest.mark.parametrize("path", sorted(WORKFLOWS.glob("*.yml")), ids=lambda p: p.name)
def test_no_job_depends_on_a_cache_another_job_of_its_run_saved(path):
    assert _cache_handovers(_run_jobs(path)) == []


def _fake_run(second: list[dict]) -> dict[str, list[Step]]:
    entry = {"path": "~/x", "key": "k"}
    first = [
        {"uses": "actions/cache/save@v4", "with": entry},
        {"uses": "actions/upload-artifact@v4", "with": {"name": "x", "path": "~/x"}},
    ]
    return {"first": _steps(first, "first", {}), "second": _steps(second, "second", {})}


def test_the_guard_tells_a_cache_hand_over_from_an_artifact_one():
    entry = {"path": "~/x", "key": "k"}
    restore = {"id": "r", "name": "R", "uses": "actions/cache/restore@v4", "with": entry}
    strict = restore | {"with": entry | {"fail-on-cache-miss": True}}
    download = {
        "if": "steps.r.outputs.cache-hit != 'true'",
        "uses": "actions/download-artifact@v4",
        "with": {"name": "x", "path": "~/x"},
    }
    save = {"uses": "actions/cache/save@v4", "with": entry}
    assert _cache_handovers(_fake_run([restore])) == ["second: R (k)"]
    assert _cache_handovers(_fake_run([strict, download])) == ["second: R (k)"]
    # An artifact no job of the run uploads answers nothing.
    other = download | {"with": {"name": "y", "path": "~/x"}}
    assert _cache_handovers(_fake_run([restore, other])) == ["second: R (k)"]
    assert _cache_handovers(_fake_run([restore, download])) == []
    # A job that saves the entry itself made it itself on a miss.
    assert _cache_handovers(_fake_run([restore, save])) == []


def test_the_guard_reads_the_jobs_of_a_called_workflow_and_an_actions_phase():
    jobs = _run_jobs(WORKFLOWS / "integration-suite.yml")
    prefix = "integration-suite.yml:lanes > integration-suite-lanes.yml:"
    saves = {name: {s.entry for s in steps if _saves(s)} for name, steps in jobs.items()}
    lane = next(name for name in jobs if name.startswith(f"{prefix}suite > lane.yml:"))
    bundles = {e for e in saves[f"{prefix}pgwire-bundles"] if "runtime_deps" in e[0]}
    assert bundles and not bundles & saves[lane]
    assert bundles <= {s.entry for s in jobs[lane] if _restores(s)}


# --- a tag's run saves nothing --------------------------------------------------------------------


def _tag_workflows() -> list[Path]:
    """The workflows a release starts on its tag (release-cut.yml)."""
    text = (WORKFLOWS / "release-cut.yml").read_text()
    on_tag = [line for line in text.splitlines() if '--ref "$VERSION"' in line]
    names = set(re.findall(r"gh workflow run (\S+\.yml)", "\n".join(on_tag)))
    for listed in re.findall(r"for workflow in ([^;$]+); do", text):
        names |= set(listed.split())
    # build-duckdb-extensions.yml runs on a tag only as the prebuilt leg's call (build-dmg.yml).
    assert {"build-dmg.yml", "build-pg-extensions.yml"} <= names
    return [WORKFLOWS / name for name in sorted(names)]


def _saves_on_a_tag(step: Step) -> bool:
    """Whether a step of a run on a tag writes a cache entry, by any action that can."""
    if _NOT_A_TAG in [term.strip() for term in step.condition.split("&&")]:
        return False
    off_on_a_tag = f"${{{{ {_NOT_A_TAG} }}}}"
    if step.uses.startswith("actions/cache/save@"):
        # own.sh answers false on a tag (test_pgwire_bundles_action.py).
        return step.condition != "steps.own.outputs.save == 'true'"
    if step.uses.startswith("actions/cache@"):
        return True
    if re.match(r"actions/setup-(java|node|python)@", step.uses):
        return step.value("cache") != ""
    if step.uses.startswith("astral-sh/setup-uv@"):
        return step.value("save-cache") != off_on_a_tag
    if step.uses.startswith("docker/setup-qemu-action@"):
        return step.value("cache-image") != off_on_a_tag
    if step.uses.startswith("docker/build-push-action@"):
        to = step.value("cache-to")
        return to != "" and not re.fullmatch(
            rf"\$\{{\{{ {re.escape(_NOT_A_TAG)} && '[^']+' \|\| '' \}}\}}", to
        )
    return False


@pytest.mark.parametrize("path", _tag_workflows(), ids=lambda p: p.name)
def test_a_run_on_a_tag_saves_no_cache(path):
    saving = [
        f"{job}: {step.body.get('name') or step.uses}"
        for job, steps in _run_jobs(path).items()
        for step in steps
        if _saves_on_a_tag(step)
    ]
    assert saving == []


@pytest.mark.parametrize("path", _tag_workflows(), ids=lambda p: p.name)
def test_what_a_tag_does_not_save_it_still_restores(path):
    """Every entry these workflows save on a branch is restored in the same job, on a tag too."""
    for job, steps in _run_jobs(path).items():
        restored = {
            s.value("path") for s in steps if _restores(s) and _NOT_A_TAG not in s.condition
        }
        for step in steps:
            if _saves(step):
                assert step.value("path") in restored, f"{job}: {step.body.get('name')}"


def test_setup_ui_restores_on_a_tag_the_entry_setup_node_saves_elsewhere():
    """setup-node cannot restore without saving, so on a tag its entry is restored by its own key."""
    steps = _load(REPO / ".github/actions/setup-ui/action.yml")["runs"]["steps"]
    cached, plain = [s for s in steps if str(s.get("uses", "")).startswith("actions/setup-node@")]
    assert cached["if"] == _NOT_A_TAG and cached["with"]["cache"] == "npm"
    assert plain["if"] == "github.ref_type == 'tag'" and "cache" not in plain["with"]
    assert cached["with"]["node-version-file"] == plain["with"]["node-version-file"]
    (restore,) = [s for s in steps if str(s.get("uses", "")).startswith("actions/cache/restore@")]
    assert restore["if"] == "github.ref_type == 'tag'"
    globs = ", ".join(f"'{g}'" for g in cached["with"]["cache-dependency-path"].split())
    assert f"hashFiles({globs})" in restore["with"]["key"]
