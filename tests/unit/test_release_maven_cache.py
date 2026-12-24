# Copyright (c) 2026 Kenneth Stott
# Canary: a6967f9d-b5d4-434d-a6d8-951a81d8f700
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every packaging job that runs Maven caches the Maven repository, keyed on the poms it builds.

Packaging dry run 48420799558 failed in "Packages / Build JDBC driver": Maven Central answered
HTTP 429 for maven-failsafe-plugin, because the job resolved every plugin and dependency afresh
(REQ-1989: a packaging defect is a fix job on main). These guards walk the release workflow
(build-dmg.yml) through every reusable workflow and local composite action it calls, find each
job that runs Maven, and require that job to restore and save ~/.m2/repository under a key that
hashes the pom files that job builds."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
ENTRY = REPO / ".github" / "workflows" / "build-dmg.yml"
_MVN = re.compile(r"(^|[\s;&|(])(mvn|\./mvnw)\s")
_POM_ARG = re.compile(r"-f\s+(\S*pom\.xml)")
_SCRIPT = re.compile(r"(scripts/[\w./-]+\.sh)")


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def _called_workflows(entry: Path) -> list[Path]:
    """The entry workflow and every local reusable workflow reached from it."""
    seen: list[Path] = []
    todo = [entry]
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.append(path)
        for job in (_load(path).get("jobs") or {}).values():
            uses = job.get("uses", "")
            if uses.startswith("./.github/workflows/"):
                todo.append(REPO / uses[2:])
    return seen


def _maven_poms(text: str) -> set[str] | None:
    """The poms a run text builds with Maven, or None when it runs no Maven.

    A Maven run through a repository script counts; a script names its project by mount or
    working directory rather than -f, so its pom is the one beside the sources it mounts."""
    if _MVN.search(text):
        return set(_POM_ARG.findall(text))
    for script in _SCRIPT.findall(text):
        body = (REPO / script).read_text()
        if _MVN.search(body):
            poms = set(_POM_ARG.findall(body))
            for mount in re.findall(r"\$root/([\w-]+):/src", body):
                poms.add(f"{mount}/pom.xml")
            return poms
    return None


def _step_maven_poms(step: dict) -> set[str] | None:
    """The poms a step builds, following a local composite action into its own steps."""
    found: set[str] | None = None
    if "run" in step:
        found = _maven_poms(step["run"])
    uses = step.get("uses", "")
    if uses.startswith("./.github/actions/"):
        action = _load(REPO / uses[2:] / "action.yml")
        for inner in action.get("runs", {}).get("steps", []):
            poms = _step_maven_poms(inner)
            if poms is not None:
                found = (found or set()) | poms
    return found


def _maven_jobs() -> list[tuple[str, str, dict, set[str]]]:
    jobs = []
    for path in _called_workflows(ENTRY):
        for name, job in (_load(path).get("jobs") or {}).items():
            poms: set[str] | None = None
            for step in job.get("steps", []):
                found = _step_maven_poms(step)
                if found is not None:
                    poms = (poms or set()) | found
            if poms is not None:
                jobs.append((path.name, name, job, poms))
    return jobs


def _cache_keys(job: dict) -> list[str]:
    """The cache key text of every step in the job that restores and saves ~/.m2/repository."""
    keys = []
    saved = {
        (step["with"]["path"], step["with"]["key"])
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("actions/cache/save@")
    }
    for step in job.get("steps", []):
        uses = step.get("uses", "")
        with_ = step.get("with") or {}
        if uses.startswith("actions/setup-java@") and with_.get("cache") == "maven":
            keys.append(str(with_.get("cache-dependency-path", "")))
        elif re.match(r"actions/cache@", uses) and "~/.m2/repository" in str(with_.get("path", "")):
            keys.append(str(with_.get("key", "")))
        elif uses.startswith("actions/cache/restore@") and "~/.m2/repository" in with_["path"]:
            if (with_["path"], with_["key"]) in saved:
                keys.append(with_["key"])
    return keys


def test_the_release_workflow_has_maven_jobs():
    names = {(wf, job) for wf, job, _, _ in _maven_jobs()}
    assert ("release-packages.yml", "build-jdbc") in names
    assert ("release-prebuilt.yml", "download-plugins") in names


@pytest.mark.parametrize(
    ("workflow", "job", "spec", "poms"),
    [pytest.param(*entry, id=f"{entry[0]}:{entry[1]}") for entry in _maven_jobs()],
)
def test_every_maven_job_caches_the_repository_on_its_poms(workflow, job, spec, poms):
    keys = _cache_keys(spec)
    assert keys, f"{workflow}:{job} runs Maven without caching ~/.m2/repository"
    assert poms, f"{workflow}:{job} runs Maven on no pom the guard can name"
    for pom in poms:
        assert any(pom in key for key in keys), (
            f"{workflow}:{job} builds {pom} but its Maven cache key does not hash it: {keys}"
        )


def _dockerfile_runs_maven(path: Path) -> bool:
    return any(
        _MVN.search(line.removeprefix("RUN "))
        for line in path.read_text().splitlines()
        if line.startswith("RUN ")
    )


def _docker_maven_steps() -> list[tuple[str, str, dict, dict]]:
    """Every release docker/build-push-action step whose Dockerfile runs Maven."""
    found = []
    for path in _called_workflows(ENTRY):
        for name, job in (_load(path).get("jobs") or {}).items():
            for step in job.get("steps", []):
                if not step.get("uses", "").startswith("docker/build-push-action@"):
                    continue
                with_ = step.get("with") or {}
                dockerfile = (
                    REPO / with_["file"]
                    if "file" in with_
                    else REPO / with_.get("context", ".") / "Dockerfile"
                )
                if _dockerfile_runs_maven(dockerfile):
                    found.append((path.name, name, job, with_))
    return found


def test_the_release_workflow_has_docker_maven_builds():
    assert ("release-publish.yml", "publish-zaychik-image") in {
        (w, j) for w, j, _, _ in _docker_maven_steps()
    }


@pytest.mark.parametrize(
    ("workflow", "job", "spec", "with_"),
    [pytest.param(*entry, id=f"{entry[0]}:{entry[1]}") for entry in _docker_maven_steps()],
)
def test_every_docker_maven_build_has_a_persistent_cache(workflow, job, spec, with_):
    where = f"{workflow}:{job}"
    assert str(with_.get("cache-from", "")).startswith("type=gha"), (
        f"{where}: lacks cache-from type=gha"
    )
    # Off a tag only: no other ref can read a tag's entry (test_actions_cache_handover.py).
    assert str(with_.get("cache-to", "")).startswith(
        ("type=gha", "${{ github.ref_type != 'tag' && 'type=gha,")
    ), f"{where}: lacks cache-to type=gha"
    assert "mode=max" in str(with_["cache-to"]), (
        f"{where}: cache-to must be mode=max to keep Maven layers"
    )
    assert any(
        str(step.get("uses", "")).startswith("docker/setup-buildx-action@")
        for step in spec["steps"]
    ), f"{where}: the gha cache needs a buildx builder"


def _run_docker_builds(text: str) -> list[Path]:
    """The Dockerfile of every `docker build` / `docker buildx build` command in a run text."""
    found = []
    for line in text.replace("\\\n", " ").splitlines():
        if line.lstrip().startswith("#"):
            continue
        match = re.search(r"\bdocker\s+(?:buildx\s+)?build\s+(.*)", line)
        if not match:
            continue
        file_arg = re.search(r"(?:^|\s)(?:-f|--file)[\s=](\S+)", match.group(1))
        context = match.group(1).split()[-1]
        found.append(REPO / file_arg.group(1) if file_arg else REPO / context / "Dockerfile")
    return found


def _run_docker_maven_builds() -> list[tuple[str, str, Path]]:
    """Every release job that builds a Dockerfile running Maven with a bare docker build."""
    found = []
    for path in _called_workflows(ENTRY):
        for name, job in (_load(path).get("jobs") or {}).items():
            for step in job.get("steps", []):
                for dockerfile in _run_docker_builds(step.get("run", "")):
                    if dockerfile.is_file() and _dockerfile_runs_maven(dockerfile):
                        found.append((path.name, name, dockerfile))
    return found


def test_no_release_job_builds_a_maven_dockerfile_without_the_layer_cache():
    """Build Provisa Packages run 51221218493 (release 520): "Pull core Docker images (amd64)"
    built ./zaychik with a bare `docker build`, so its `mvn go-offline` layer asked Maven Central
    for every plugin afresh and was refused with HTTP 429 for maven-dependency-plugin 3.11.0. A
    release job builds a Dockerfile that runs Maven only through docker/build-push-action, whose
    gha layer cache (test_every_docker_maven_build_has_a_persistent_cache) keeps the resolved
    plugins between runs."""
    bare = _run_docker_maven_builds()
    assert not bare, f"bare docker builds of a Dockerfile that runs Maven: {bare}"


def test_the_release_core_image_jobs_build_zaychik_through_the_layer_cache():
    names = {(w, j) for w, j, _, _ in _docker_maven_steps()}
    assert {
        ("release-prebuilt.yml", "pull-images-core"),
        ("release-prebuilt.yml", "pull-images-core-amd64"),
    } <= names


def test_docker_maven_builds_sharing_a_cache_scope_build_one_platform():
    """A gha cache scope holds one manifest: an arm64 and an amd64 build writing one scope would
    each overwrite the other's layers, and each would miss and ask Maven Central again."""
    platforms: dict[str, set[str]] = {}
    for workflow, job, _, with_ in _docker_maven_steps():
        scope = re.search(r"scope=([^,\s]+)", str(with_.get("cache-to", "")))
        assert scope, f"{workflow}:{job}: cache-to names no scope"
        platforms.setdefault(scope.group(1), set()).add(str(with_.get("platforms", "")))
    shared = {scope: p for scope, p in platforms.items() if len(p) > 1}
    assert not shared, f"one gha scope written for several platforms: {shared}"
