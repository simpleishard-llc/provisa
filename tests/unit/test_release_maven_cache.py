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
import subprocess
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


def _effective_steps(steps: list[dict]) -> list[dict]:
    """A job's steps, each local composite action's own in its place."""
    found = []
    for step in steps:
        found.append(step)
        uses = str(step.get("uses", ""))
        if uses.startswith("./.github/actions/"):
            action = _load(REPO / uses[2:] / "action.yml")
            found += _effective_steps(action.get("runs", {}).get("steps") or [])
    return found


def _built_dockerfile(step: dict) -> Path | None:
    """The Dockerfile a docker/build-push-action step builds."""
    if not str(step.get("uses", "")).startswith("docker/build-push-action@"):
        return None
    with_ = step.get("with") or {}
    if "file" in with_:
        return REPO / with_["file"]
    return REPO / with_.get("context", ".") / "Dockerfile"


_ZAYCHIK_ACTION = "./.github/actions/zaychik-image"


def test_zaychik_is_the_one_image_of_the_repository_whose_build_runs_maven():
    """Another Dockerfile that runs Maven needs its image kept by content as zaychik's is, before
    a release builds it. The app image takes the pgwire bundles its job staged, and the engine
    image the release's plugins tarball: neither runs Maven."""
    tracked = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "*Dockerfile*"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    assert [d for d in tracked if _dockerfile_runs_maven(REPO / d)] == ["zaychik/Dockerfile"]


def test_every_release_job_that_ships_zaychik_gets_it_by_its_content():
    """Run 51543637352 (release 521): "Pull core Docker images (amd64)" built an unchanged zaychik/
    on the tag, whose run reads no branch's layer cache, and Maven Central answered 429. Each job
    that ships the image takes it from the action, which pulls the tag of zaychik/'s content and
    builds only an absent one (test_ci_workflow_structure.py)."""
    getting = {
        (path.name, name)
        for path in _called_workflows(ENTRY)
        for name, job in (_load(path).get("jobs") or {}).items()
        for step in job.get("steps", [])
        if step.get("uses") == _ZAYCHIK_ACTION and step["with"]["phase"] == "keep"
    }
    assert getting == {
        ("release-prebuilt.yml", "pull-images-core"),
        ("release-prebuilt.yml", "pull-images-core-amd64"),
        ("release-publish.yml", "publish-zaychik-image"),
    }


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


def _docker_maven_builds() -> list[tuple[str, str, str]]:
    """Every release job that builds a Dockerfile running Maven itself, by docker/build-push-action
    or a docker build of its own, in the job or in an action it uses."""
    found = []
    for path in _called_workflows(ENTRY):
        for name, job in (_load(path).get("jobs") or {}).items():
            for step in _effective_steps(job.get("steps", [])):
                built = _run_docker_builds(step.get("run", ""))
                if (pushed := _built_dockerfile(step)) is not None:
                    built.append(pushed)
                found += [
                    (path.name, name, str(dockerfile.relative_to(REPO)))
                    for dockerfile in built
                    if dockerfile.is_file() and _dockerfile_runs_maven(dockerfile)
                ]
    return found


def test_no_release_job_builds_a_maven_dockerfile_itself():
    """Build Provisa Packages run 51221218493 (release 520): "Pull core Docker images (amd64)"
    built ./zaychik with a bare `docker build` and Maven Central refused it with HTTP 429 for
    maven-dependency-plugin 3.11.0. Its layer cache did not help 521, whose tag could not read it
    (run 51543637352). Only the action's image.sh builds it, when its content has no tag."""
    assert _docker_maven_builds() == []


def test_the_guard_reads_a_build_action_and_a_bare_build():
    assert _built_dockerfile(
        {"uses": "docker/build-push-action@v6", "with": {"context": "./zaychik"}}
    ) == (REPO / "zaychik/Dockerfile")
    assert _run_docker_builds("docker build -t x ./zaychik") == [REPO / "zaychik/Dockerfile"]
    assert _dockerfile_runs_maven(REPO / "zaychik/Dockerfile")
