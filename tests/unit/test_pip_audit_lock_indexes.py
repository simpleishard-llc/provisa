# Copyright (c) 2026 Kenneth Stott
# Canary: 11b39e7a-52b3-4791-b6a7-b81d9fa5197e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The pip-audit scans of uv.lock see every index the lock uses, and audit every package.

pip-audit installs the exported pins in a venv of its own from PyPI unless told otherwise, so a
package the lock takes from another [[tool.uv.index]] (Linux torch==2.15.0+cpu from pytorch-cpu)
fails the install. PyPI's JSON API skips local versions with exit 0, so the scans query OSV and
pass the report through scripts/ci/pip_audit_gate.py, which fails on any skipped dependency.
"""

from __future__ import annotations

import importlib.util
import json
import tomllib
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]

# (workflow, job) of every pip-audit run over the uv.lock export.
LOCK_AUDITS = [
    (".github/workflows/release-packages.yml", "provisa-sbom"),
    (".github/workflows/cve-audit.yml", "pip-audit"),
]


def _lock_indexes() -> set[str]:
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text())
    return {index["url"] for index in pyproject["tool"]["uv"]["index"]}


def _job(workflow: str, job: str) -> dict:
    return yaml.safe_load((REPO / workflow).read_text())["jobs"][job]


def _audit_run(workflow: str, job: str) -> str:
    runs = [s["run"] for s in _job(workflow, job)["steps"] if "pip-audit " in s.get("run", "")]
    assert len(runs) == 1, f"{workflow} {job}: expected one pip-audit step"
    return runs[0]


def _gate():
    spec = importlib.util.spec_from_file_location(
        "pip_audit_gate", REPO / "scripts/ci/pip_audit_gate.py"
    )
    assert spec is not None and spec.loader is not None
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    return gate


def test_every_lock_audit_is_listed():
    """Every workflow step that pip-audits the uv.lock export is one of LOCK_AUDITS."""
    found = set()
    for path in sorted((REPO / ".github/workflows").glob("*.yml")):
        for name, job in (yaml.safe_load(path.read_text()).get("jobs") or {}).items():
            for step in job.get("steps", []):
                if "pip-audit " in step.get("run", "") and "requirements-audit.txt" in step["run"]:
                    found.add((str(path.relative_to(REPO)), name))
    assert found == set(LOCK_AUDITS)


def test_the_lock_takes_linux_torch_from_an_extra_index():
    assert "https://download.pytorch.org/whl/cpu" in _lock_indexes()
    assert 'version = "2.15.0+cpu"' in (REPO / "uv.lock").read_text()


@pytest.mark.parametrize(("workflow", "job"), LOCK_AUDITS)
def test_the_lock_audit_sees_every_index_the_lock_uses(workflow, job):
    tokens = _audit_run(workflow, job).split()
    extra = {tokens[i + 1] for i, t in enumerate(tokens) if t == "--extra-index-url"}
    assert extra == _lock_indexes()
    assert "--index-url" not in tokens, "PyPI stays the primary index, as in the lock"


@pytest.mark.parametrize(("workflow", "job"), LOCK_AUDITS)
def test_the_lock_audit_queries_osv_and_gates_its_report(workflow, job):
    run = _audit_run(workflow, job)
    tokens = run.split()
    assert tokens[tokens.index("-s") + 1] == "osv", "PyPI's JSON API skips local versions"
    assert "-f json" in run and "set -o pipefail" in run
    report = run.split("tee ", 1)[1].split()[0]
    assert f"tee {report} || status=$?" in run, "pip-audit's exit status is kept for the gate"
    assert f'scripts/ci/pip_audit_gate.py {report} "$status"' in run
    assert "|| true" not in run and "continue-on-error" not in str(_job(workflow, job))


def test_the_gate_fails_a_skipped_dependency():
    report = {
        "dependencies": [
            {"name": "numpy", "version": "2.3.0", "vulns": []},
            {"name": "torch", "skip_reason": "Dependency not found on PyPI: torch (2.15.0+cpu)"},
        ],
        "fixes": [],
    }
    problems = _gate().violations(report, 0, {})
    assert len(problems) == 1 and problems[0].startswith("torch: skipped")


def test_the_gate_fails_an_empty_report():
    assert _gate().violations({"dependencies": [], "fixes": []}, 0, {})


def test_the_gate_passes_a_fully_audited_report(tmp_path, monkeypatch):
    report = {"dependencies": [{"name": "torch", "version": "2.15.0+cpu", "vulns": []}]}
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    gate = _gate()
    monkeypatch.setattr(gate, "ACCEPTED", {})
    assert gate.main([str(path), "0"]) == 0


def _locked_version(package: str) -> str:
    [version] = [
        p["version"]
        for p in tomllib.loads((REPO / "uv.lock").read_text())["package"]
        if p["name"] == package
    ]
    return version


def test_the_gate_passes_the_lock_report_with_its_accepted_advisories(tmp_path):
    """The lock's report, one unfixed finding per ACCEPTED advisory at its locked version, passes."""
    gate = _gate()
    report = {
        "dependencies": [
            {
                "name": package,
                "version": _locked_version(package),
                "vulns": [_vuln(advisory, []) for advisory in ids],
            }
            for package, ids in gate.ACCEPTED.items()
        ]
    }
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    assert gate.main([str(path), "1"]) == 0


def _vuln(vid: str, fix: list[str], aliases: tuple[str, ...] = ()) -> dict:
    return {"id": vid, "fix_versions": fix, "aliases": list(aliases), "description": "x"}


def _report(*vulns: dict) -> dict:
    return {"dependencies": [{"name": "orjson", "version": "3.11.9", "vulns": list(vulns)}]}


_ACCEPT = {"orjson": {"PYSEC-2026-4403": "no fixed release; not reached"}}


def test_the_gate_passes_an_accepted_advisory_with_no_fix():
    report = _report(_vuln("PYSEC-2026-4403", [], ("CVE-2026-111182",)))
    assert _gate().violations(report, 1, _ACCEPT) == []


def test_the_gate_accepts_an_advisory_by_alias():
    report = _report(_vuln("GHSA-8w9h-qcf8-jg86", [], ("PYSEC-2026-4403",)))
    assert _gate().violations(report, 1, _ACCEPT) == []


def test_the_gate_fails_an_advisory_not_accepted():
    report = _report(_vuln("PYSEC-2026-4403", []), _vuln("PYSEC-2026-9999", []))
    [problem] = _gate().violations(report, 1, _ACCEPT)
    assert "PYSEC-2026-9999" in problem and "not in ACCEPTED" in problem


def test_the_gate_fails_an_accepted_advisory_once_a_fix_exists():
    [problem] = _gate().violations(_report(_vuln("PYSEC-2026-4403", ["3.14.0"])), 1, _ACCEPT)
    assert "fixed in ['3.14.0']: upgrade" in problem


def test_the_gate_fails_an_accepted_entry_no_finding_matches():
    [problem] = _gate().violations(_report(), 0, _ACCEPT)
    assert problem == "ACCEPTED names orjson PYSEC-2026-4403, which no finding matches"


@pytest.mark.parametrize("status", [1, 2])
def test_the_gate_fails_an_audit_that_failed(status):
    """Exit 1 with no finding, or any status but 0 and 1, is pip-audit failing, not a finding."""
    problems = _gate().violations(_report(), status, {})
    assert problems and "pip-audit exited" in problems[0]


def test_every_accepted_advisory_has_no_fix_and_a_reason():
    """ACCEPTED holds only advisories no release fixes, each with its reachability stated."""
    for package, ids in _gate().ACCEPTED.items():
        assert package == package.lower(), package
        for advisory, why in ids.items():
            assert "No fixed release" in why and len(why) > 40, (package, advisory)
