# Copyright (c) 2026 Kenneth Stott
# Canary: d0dcca86-a4a1-43e2-b4e2-8369385404ac
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""demo-bundles.yml: a demo changed on main is rebuilt and published alone, and nothing of it
goes into a release (REQ-2049)."""

# Requirements: REQ-2049

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
PGWIRE = "./.github/actions/pgwire-bundles"


def _load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


def test_a_push_to_main_touching_a_demo_or_a_dispatch_naming_one_starts_it():
    on = _load("demo-bundles.yml")[True]
    assert on["push"] == {"branches": ["main"], "paths": ["demo/named/**"]}
    assert on["workflow_dispatch"]["inputs"]["demo"]["required"] is True


def test_each_demo_is_built_by_the_action_and_published_with_the_runs_own_token():
    workflow = _load("demo-bundles.yml")
    assert workflow["permissions"] == {"contents": "read"}
    job = workflow["jobs"]["bundle"]
    assert job["permissions"] == {"contents": "read", "packages": "write"}
    assert job["strategy"]["matrix"]["demo"] == "${{ fromJSON(needs.plan.outputs.demos) }}"
    steps = job["steps"]
    build = next(s for s in steps if s.get("uses") == "./.github/actions/demo-bundle")
    assert build["with"] == {"demo": "${{ matrix.demo }}"}
    publish = next(s for s in steps if "demo_bundle.py push" in s.get("run", ""))
    assert publish["env"]["PROVISA_DEMO_REGISTRY_TOKEN"] == "${{ secrets.GHCR }}"
    assert publish["env"]["REGISTRY"] == "https://ghcr.io/simpleishard-llc"


def test_the_plan_builds_only_the_published_demos_a_push_changed():
    run = _load("demo-bundles.yml")["jobs"]["plan"]["steps"][-1]["run"]
    assert 'git diff --name-only "$BEFORE" "$GITHUB_SHA" -- demo/named/' in run
    assert "grep -qx 'published: true'" in run


def _demo_image_steps(steps: list[dict]) -> list[dict]:
    return [s for s in steps if "demo-bundle" in yaml.safe_dump(s)]


def test_no_release_or_image_build_carries_a_demo():
    """No release and no app image carries a demo. The demo image the sandbox and regions tiers
    run (REQ-2006, amended 2026-12-05: the demo tier is a container image) is the one image built
    with bundles: docker-image.yml builds it from docker/demo.Dockerfile on top of the app image,
    and its every step that names the bundles is that build."""
    for path in WORKFLOWS.glob("*.yml"):
        if path.name in ("demo-bundles.yml", "ci-leaf-check.yml", "docker-image.yml"):
            continue
        text = path.read_text()
        assert "demo_bundle.py" not in text and "demo-bundle" not in text, path.name
    assert "demo_bundle.py" not in (WORKFLOWS / "docker-image.yml").read_text()
    jobs = _load("docker-image.yml")["jobs"].values()
    [build] = [s for job in jobs for s in _demo_image_steps(job.get("steps", []))]
    assert "-f docker/demo.Dockerfile" in build["run"] and "provisa/provisa-demo:" in build["run"]
    assert "demo/named" not in (ROOT / "Dockerfile").read_text()
    demo_image = (ROOT / "docker" / "demo.Dockerfile").read_text()
    assert "FROM ${APP_IMAGE}" in demo_image and "demo/named" not in demo_image


def test_demo_jobs_restore_the_staged_pgwire_bundles_and_fetch_none_themselves():
    """Run 46896937727: every demo job fetched pgwire-shared-linux-x86_64 from Maven Central at
    once and was refused with HTTP 429. One job stages the bundles; each demo job needs it and
    restores them before its build and its walk, and no demo step runs the stager."""
    jobs = _load("demo-bundles.yml")["jobs"]
    prime = jobs["pgwire-bundles"]
    assert prime["needs"] == "plan"
    assert [s.get("with") for s in prime["steps"] if s.get("uses") == PGWIRE] == [
        {"phase": "prime"}
    ]
    bundle = jobs["bundle"]
    assert "pgwire-bundles" in bundle["needs"]
    steps = bundle["steps"]
    [restored] = [i for i, s in enumerate(steps) if s.get("uses") == PGWIRE]
    assert steps[restored]["with"] == {"phase": "restore"}
    build = next(i for i, s in enumerate(steps) if s.get("uses") == "./.github/actions/demo-bundle")
    walk = next(i for i, s in enumerate(steps) if s.get("name") == "Walk the bundle as a visitor")
    assert restored < build < walk
    for step in steps:
        run = step.get("run") or ""
        assert "stage_pgwire_bundles" not in run and "download_maven_bundle" not in run


def test_the_bundle_pins_the_action_keys_on_are_the_runtimes(tmp_path, monkeypatch):
    """The action reads the pins from pgwire_bundles.py without importing it; the launchers it
    checks are the ones BundleResolver looks for under ~/.cache/provisa/runtime_deps."""
    import os
    import subprocess

    from provisa.runtime_deps.pgwire_bundles import (
        BUNDLE_CONNECTOR,
        BundleResolver,
        bundle_spec_for,
    )

    action = yaml.safe_load((ROOT / PGWIRE.removeprefix("./") / "action.yml").read_text())
    [pins] = [s for s in action["runs"]["steps"] if s.get("id") == "pins"]
    script = pins["run"].split("<<'EOF'\n", 1)[1].rsplit("EOF", 1)[0]
    out = subprocess.run(
        ["python3", "-c", script],
        cwd=ROOT,
        env={**os.environ, "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    outputs = dict(line.split("=", 1) for line in out.splitlines())
    assert outputs["key"].startswith("pgwire-bundles-engine-v")
    monkeypatch.delenv("PROVISA_RUNTIME_DEPS_CACHE", raising=False)
    resolver = BundleResolver(cache_root=tmp_path / ".cache" / "provisa" / "runtime_deps")
    source_types = {c: t for t, c in BUNDLE_CONNECTOR.items()}
    expected = sorted(
        str(resolver.launcher_path(bundle_spec_for(t))) for t in source_types.values()
    )
    assert sorted(outputs["launchers"].split()) == expected
